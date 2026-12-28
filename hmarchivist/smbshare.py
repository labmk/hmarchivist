"""The SMB share a scanner or a person drops files into (hmkit blocks/plugins.md; docs/architecture.md, "SMB share").

A scanner's "scan to network folder" writes a file into a share and knows nothing else, so the archive
watches the share and files what lands in it. The host's Samba serves one share, `archivist`, into this
app's data volume (`smb/inbox`), with its smbpasswd backend pointed at `smb/smbpasswd`, a file this module
writes. Reasons for the shape:

- **The app holds the switch and the password.** The admin sets them in HMC; this module writes the
  account line, disabled (`D`) while the share is off or has no password. Samba reads the file at each
  login, so a change applies at the next one and the host keeps no password of its own.
- **The file holds the NT hash only.** SMB authenticates with MD4 of the password, so the line is
  password-equivalent and kept 0600; the LM column is all `X` (none). The password itself is sealed in
  the `plugin` table, for Show password.
- **A file is picked up once it has stopped changing** (`STABLE` seconds since its last write), so a
  scan still being written is left alone. It is filed as `smb` and deleted. A type the archive cannot
  file (only PDF, JPEG and PNG) stays and is counted on the page, so nothing goes away unseen.

The loop runs in the poller container beside the bot, the mailboxes and the mail server, on a thread with
its own SQLite connection."""
from __future__ import annotations

import json
import logging
import os
import struct
import threading
import time
from pathlib import Path

from . import db, errors, plugins, runtime, seal, smtpd, sso, store, tree

log = logging.getLogger("hmarchivist.smbshare")

ON, PASSWORD, HOST = ("smb." + k for k in ("on", "password", "host"))
CONCERNS, BY, LAST = ("smb." + k for k in ("concerns", "by", "last"))
USER = SHARE = "archivist"
ACCEPTS = ("application/pdf", "image/jpeg", "image/png")
STABLE = 15        # s since a file's last write before it is picked up
TICK = 10          # s between looks at the share
MAX_FILE = 100 * 1024 * 1024


# --- where -------------------------------------------------------------------------------------------

def inbox(data_dir: Path) -> Path:
    return Path(data_dir) / "smb" / "inbox"


def passdb(data_dir: Path) -> Path:
    return Path(data_dir) / "smb" / "smbpasswd"


# --- the settings --------------------------------------------------------------------------------------

def host_of(conn) -> str:
    """The name a device connects to: the stored one, else the mail server's (both reach this host)."""
    return plugins.get(conn, HOST) or smtpd.host_of(conn)


def unc(conn) -> str:
    host = host_of(conn)
    return f"\\\\{host}\\{SHARE}" if host else ""


def state(conn) -> str:
    if not plugins.get(conn, PASSWORD):
        return "no password yet"
    return "on" if plugins.get(conn, ON) == "1" else "off"


def password_of(conn) -> str | None:
    return plugins.secret(conn, PASSWORD)


def concerns_of(conn) -> list[str] | None:
    raw = plugins.get(conn, CONCERNS)
    return json.loads(raw) if raw else None


def last_of(conn) -> dict | None:
    raw = plugins.get(conn, LAST)
    return json.loads(raw) if raw else None


def save(conn, data_dir: Path, body: dict, by: str) -> None:
    """The settings form, checked whole before anything is written; an empty password keeps the stored one.
    The account line follows the stored values at once."""
    on, host, password, chosen = (body.get(k) for k in ("on", "host", "password", "concerns"))
    if on is not None and not isinstance(on, bool):
        raise errors.Invalid("on is true or false")
    if host is not None:
        host = str(host).strip().lower()
        if host and not smtpd.mail._HOST.match(host):
            raise errors.Invalid("that is not a host name")
    password = smtpd.check_password(str(password)) if password not in (None, "") else None
    if on and not password and not plugins.get(conn, PASSWORD):
        raise errors.Invalid("set a password to switch the share on")
    if password and not seal.ready():
        raise errors.Invalid(key="err.mail_seal_missing")
    known = [h["handle"] for h in runtime.household() if h.get("handle")]
    picked = [h for h in dict.fromkeys(chosen) if h in known] if isinstance(chosen, list) else None
    with db.tx(conn):
        if on is not None:
            plugins.put(conn, ON, "1") if on else plugins.drop(conn, ON)
        if host is not None:
            plugins.put(conn, HOST, host) if host else plugins.drop(conn, HOST)
        if password:
            plugins.put_secret(conn, PASSWORD, password)
        if picked is not None:
            plugins.put(conn, CONCERNS, json.dumps(picked)) if picked and set(picked) != set(known) \
                else plugins.drop(conn, CONCERNS)
        plugins.put(conn, BY, by)
    write_account(conn, data_dir)


# --- the account line ----------------------------------------------------------------------------------

def _md4(data: bytes) -> bytes:
    """RFC 1320. hashlib's md4 is OpenSSL's legacy provider, absent from the image, and NTLM needs nothing else."""
    f = lambda x, y, z: (x & y) | (~x & z)
    g = lambda x, y, z: (x & y) | (x & z) | (y & z)
    h = lambda x, y, z: x ^ y ^ z
    rol = lambda v, s: ((v << s) | (v >> (32 - s))) & 0xFFFFFFFF
    msg = data + b"\x80" + b"\x00" * ((55 - len(data)) % 64) + struct.pack("<Q", len(data) * 8)
    a, b, c, d = 0x67452301, 0xEFCDAB89, 0x98BADCFE, 0x10325476
    for i in range(0, len(msg), 64):
        x = struct.unpack("<16I", msg[i:i + 64])
        aa, bb, cc, dd = a, b, c, d
        for k in range(16):
            s = (3, 7, 11, 19)[k % 4]
            a, b, c, d = d, rol((a + f(b, c, d) + x[k]) & 0xFFFFFFFF, s), b, c
        for k in range(16):
            s = (3, 5, 9, 13)[k % 4]
            j = (k % 4) * 4 + k // 4
            a, b, c, d = d, rol((a + g(b, c, d) + x[j] + 0x5A827999) & 0xFFFFFFFF, s), b, c
        for k in range(16):
            s = (3, 9, 11, 15)[k % 4]
            j = (0, 8, 4, 12, 2, 10, 6, 14, 1, 9, 5, 13, 3, 11, 7, 15)[k]
            a, b, c, d = d, rol((a + h(b, c, d) + x[j] + 0x6ED9EBA1) & 0xFFFFFFFF, s), b, c
        a, b, c, d = (a + aa) & 0xFFFFFFFF, (b + bb) & 0xFFFFFFFF, (c + cc) & 0xFFFFFFFF, (d + dd) & 0xFFFFFFFF
    return struct.pack("<4I", a, b, c, d)


def nt_hash(password: str) -> str:
    return _md4(password.encode("utf-16-le")).hex().upper()


def account_line(password: str | None, enabled: bool, now: int | None = None) -> str:
    """One smbpasswd line (Samba's smbpasswd(5)): name, uid, LM hash (none), NT hash, flags, last change.
    Without a password, or switched off, the account is disabled and holds no hash."""
    nt = nt_hash(password) if password else "X" * 32
    flags = "[U          ]" if enabled and password else "[DU         ]"
    return f"{USER}:{os.getuid()}:{'X' * 32}:{nt}:{flags}:LCT-{(now or int(time.time())):08X}:\n"


def write_account(conn, data_dir: Path) -> None:
    """The password file Samba reads, written whole and renamed into place, 0600; the inbox made if missing."""
    try:
        password = password_of(conn)
    except seal.Unreadable:
        password = None
    line = account_line(password, state(conn) == "on")
    target = passdb(data_dir)
    inbox(data_dir).mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(line)
    os.replace(tmp, target)


# --- the pickup ----------------------------------------------------------------------------------------

def _skipped(name: str) -> bool:
    """A file a client is still writing or keeps for itself: hidden, Office's lock files, partial downloads."""
    return name.startswith((".", "~$")) or name.lower().endswith((".tmp", ".part", ".crdownload"))


def files(data_dir: Path) -> list[Path]:
    root = inbox(data_dir)
    if not root.is_dir():
        return []
    return sorted(p for p in root.rglob("*") if p.is_file() and not _skipped(p.name)
                  and not any(_skipped(part) for part in p.relative_to(root).parts[:-1]))


def waiting(data_dir: Path) -> tuple[int, int]:
    """Files in the share, and how many of them are of a type the archive cannot file."""
    found = files(data_dir)
    return len(found), sum(1 for p in found if tree.mime_of(p.name) not in ACCEPTS)


def pickup(conn, data_dir: Path, wake=None, now: float | None = None) -> int:
    """Each file that has stopped changing and that the archive can file: filed as `smb`, then deleted. Off,
    nothing is touched. Returns how many were filed."""
    if state(conn) != "on":
        return 0
    now = time.time() if now is None else now
    by = plugins.get(conn, BY) or sso.GOVERNOR_SUB
    concerns = runtime.household_concerns(concerns_of(conn))
    filed = already = 0
    error = None
    for path in files(data_dir):
        try:
            st = path.stat()
            mime = tree.mime_of(path.name)
            if mime not in ACCEPTS or now - st.st_mtime < STABLE or not 0 < st.st_size <= MAX_FILE:
                continue
            _, was = store.add(conn, data_dir, by, path.read_bytes(), path.name, mime, None, "smb", None, concerns)
            path.unlink()
            already += was
            filed += not was
        except OSError as e:
            # the type only: a file name is a person's data and has no place in a log line or the menu
            error = type(e).__name__
            log.error("a file in the share was not filed: %s", error)
    if filed or already or error:
        plugins.put(conn, LAST, json.dumps({"at": int(now), "filed": filed, "already": already, "error": error}))
        log.info("the share: %d filed, %d already there", filed, already)
    if filed and wake:
        wake()
    return filed


class Loop:
    """The share's loop, in a thread of its own with its own SQLite connection. It writes the account line
    once at start, so a file lost or a deploy key changed is put right without a save."""

    def __init__(self, path: Path, data_dir: Path, wake=None):
        self.path, self.data_dir, self.wake = Path(path), Path(data_dir), wake
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="hmarchivist-smb", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)

    def _run(self) -> None:
        if not db.wait_for_schema(self.path, self._stop):
            return
        conn = db.connect(self.path, migrate_schema=False)
        try:
            write_account(conn, self.data_dir)
        except Exception:
            log.exception("the share's account line")
        while not self._stop.is_set():
            try:
                pickup(conn, self.data_dir, self.wake)
            except Exception:
                log.exception("the share loop")
            self._stop.wait(TICK)
