"""Mailboxes as an input (docs/architecture.md, "Telegram and mail"): attachments that are documents, filed like any upload.

IMAP with a password, polled by the poller container every 5 minutes (a separate loop from
Telegram's, so a slow mail server never delays a chat). Read-only by construction: the folder is
opened with `select(readonly=True)` and a message is fetched with BODY.PEEK, so the mailbox is never
changed, not even a read flag. The app never deletes, moves or marks anything in a person's mail.

Where it resumes: `uidvalidity` + `last_uid`. New messages are the UIDs above `last_uid`. When the
server's UIDVALIDITY differs from the stored one (the first poll, or a mailbox rebuilt on the server),
its old UIDs mean nothing and the whole folder would look new, so only the last 7 days are taken and
the position restarts there. A person adding a mailbox does not get ten years of mail filed.

A password never leaves this module in the clear except to `imaplib`: it is sealed in the database
(`seal.py`), and an error text is masked before it is stored, shown or logged.
"""
from __future__ import annotations

import email
import email.policy
import email.utils
import imaplib
import json
import logging
import re
import sqlite3
import ssl
import threading
import time
from pathlib import Path

from . import db, errors, i18n, logscrub, reader, seal, store

log = logging.getLogger("hmarchivist.mail")

EVERY = 300                    # s between polls of one mailbox
TICK = 10                      # s between looks for a mailbox that is due (or asked for)
FRESH_DAYS = 7                 # a new or rebuilt mailbox takes only this much history
TIMEOUT = 60                   # s for each IMAP operation
MAX_ATTACHMENT = 50 * 1024 * 1024
MAX_MESSAGE = 90 * 1024 * 1024  # an encoded 50 MB attachment plus its mail; larger is skipped, not fetched
MAX_PER_POLL = 100             # messages per poll; the rest follows at the next tick
MAX_MAILBOXES = 20             # for the instance: the household's admin sets them up (hmkit blocks/plugins.md)
GOOD_WITHIN = 15 * 60          # s: polled this recently, without an error, is a green light
SMALL_INLINE = 30_000          # bytes: an inline picture below this is a logo or a tracking pixel
ACCEPTS = ("application/pdf", "image/jpeg", "image/png")

# preset -> (label, host, port, what the person must do first). The hosts are the providers' own
# documentation as of docs/user.md, "Mail providers"; `other` takes whatever the admin types: the archive
# connects wherever it is told, which is why a mailbox is set up in HMC by an admin and not by a person.
PRESETS = {
    "posteo": ("Posteo", "posteo.de", 993, ""),
    "gmail": ("Gmail", "imap.gmail.com", 993,
              "Needs an app password (2-Step Verification on); a Workspace admin may block them."),
    "gmx": ("GMX", "imap.gmx.net", 993, "Switch IMAP on in GMX's settings first."),
    "webde": ("web.de", "imap.web.de", 993, "Switch IMAP on in web.de's settings first."),
    "mailboxorg": ("mailbox.org", "imap.mailbox.org", 993, ""),
    "icloud": ("iCloud", "imap.mail.me.com", 993, "Needs an app-specific password."),
    "yahoo": ("Yahoo", "imap.mail.yahoo.com", 993, "Needs an app password."),
    "other": ("Other", "", 993, "Type the server's host and port."),
}
# Shown, never saved: Microsoft removed password sign-in for IMAP on consumer accounts on 2024-09-16.
NOT_SUPPORTED = {
    "outlook": ("Outlook.com, Hotmail, Live",
                "Microsoft ended password sign-in for IMAP on 2024-09-16; it needs OAuth2 with an app registered "
                "by the operator, which this version does not support. Forward the mail to another address."),
}
_OUTLOOK_HOSTS = re.compile(r"(^|\.)(outlook\.com|office365\.com|hotmail\.com|live\.com)$", re.I)
_HOST = re.compile(r"^(?=.{1,253}$)([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)(\.[A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$")
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


class MailError(Exception):
    pass


# --- the form -----------------------------------------------------------------------------------

def resolve(preset: str, host: str = "", port: str | int | None = None) -> tuple[str, int]:
    """The server a form names: the preset's host and port, each overridable. Raises Invalid with the
    words the person needs (an unsupported provider says why)."""
    if preset in NOT_SUPPORTED:
        raise errors.Invalid(key=f"err.mail_{preset}", name=NOT_SUPPORTED[preset][0])
    if preset not in PRESETS:
        raise errors.Invalid(key="err.mail_choose")
    host = (host or "").strip().lower() or PRESETS[preset][1]
    if not host:
        raise errors.Invalid(key="err.mail_host_needed")
    if _OUTLOOK_HOSTS.search(host):
        raise errors.Invalid(key="err.mail_outlook", name=NOT_SUPPORTED["outlook"][0])
    if not _HOST.match(host):
        raise errors.Invalid(key="err.mail_host_bad")
    try:
        p = int(str(port).strip()) if port not in (None, "") else PRESETS[preset][2]
    except ValueError:
        raise errors.Invalid(key="err.mail_port_nan") from None
    if not 1 <= p <= 65535:
        raise errors.Invalid(key="err.mail_port_range")
    return host, p


def normalise_senders(raw: str) -> str:
    """Allowed senders as `a@b.c` or `@b.c` or `b.c`, lower case, comma separated; may be empty."""
    out = []
    for t in re.split(r"[\s,;]+", (raw or "").strip().lower()):
        if not t:
            continue
        if not re.fullmatch(r"([a-z0-9._%+-]+@|@)?[a-z0-9.-]+\.[a-z]{2,}", t) or len(t) > 254:
            raise errors.Invalid(key="err.mail_sender_bad", what=repr(t[:40]))
        out.append(t)
    if len(out) > 20:
        raise errors.Invalid(key="err.mail_senders_max")
    return ",".join(dict.fromkeys(out))


def sender_allowed(senders: str, address: str) -> bool:
    """No list means every sender. An entry is a full address, `@domain` or `domain`."""
    if not senders:
        return True
    a = (address or "").strip().lower()
    dom = a.rpartition("@")[2]
    return any(e == a or e.lstrip("@") == dom for e in senders.split(","))


def _fields(login: str, password: str, folder: str) -> tuple[str, str, str]:
    """The login, password and folder a form names, checked; an empty one is left empty for the caller."""
    login, folder = (login or "").strip(), (folder or "").strip()
    if login and (len(login) > 254 or re.search(r"[\x00-\x1f]", login)):
        raise errors.Invalid(key="err.mail_user_needed")
    if password and (len(password) > 256 or re.search(r"[\x00-\x1f]", password)):
        raise errors.Invalid(key="err.mail_password_needed")
    if folder and (len(folder) > 100 or re.search(r"[\x00-\x1f]", folder)):
        raise errors.Invalid(key="err.mail_folder_bad")
    return login, password or "", folder


def add(conn: sqlite3.Connection, added_by: str, preset: str, login: str, password: str, host: str = "",
        port: str | int | None = None, folder: str = "", senders: str = "",
        concerns: list[str] | None = None) -> int:
    """Save the household's mailbox with the password sealed; `added_by` is the admin who acted in HMC.
    Refuses without a sealing key. Every preset and Other are allowed: the person adding is an admin, which
    is why a server of one's own is no longer a thing to hold back. `concerns`: whom its documents are
    about (runtime.household_concerns), the admin when none."""
    if not seal.ready():
        raise errors.Invalid(key="err.mail_seal_missing")
    host, p = resolve(preset, host, port)
    login, password, folder = _fields(login, password, folder)
    if not login:
        raise errors.Invalid(key="err.mail_user_needed")
    if not password:
        raise errors.Invalid(key="err.mail_password_needed")
    if conn.execute("SELECT count(*) FROM mailbox").fetchone()[0] >= MAX_MAILBOXES:
        raise errors.Invalid(key="err.mail_max", n=MAX_MAILBOXES)
    cur = conn.execute(
        "INSERT INTO mailbox (owner, preset, host, port, login, password, folder, senders, created_at, concerns) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (added_by, preset, host, p, login, seal.seal(password), folder or "INBOX", normalise_senders(senders),
         int(time.time()), json.dumps(concerns or [added_by])))
    return cur.lastrowid


def edit(conn: sqlite3.Connection, mid: int, preset: str = "", login: str = "", password: str = "", host: str = "",
         port: str | int | None = None, folder: str = "", senders: str | None = None,
         concerns: list[str] | None = None) -> None:
    """Change a mailbox with the create form, every field optional: an empty one keeps what is stored. An
    empty password keeps the sealed one; an empty host and port keep the stored ones, or the new preset's
    when the preset changes. `senders` None keeps the list and `-` empties it (an empty form field cannot say
    "no restriction" and "unchanged" both). A different server, login or folder starts the mailbox over
    (its stored position belonged to the old one) and asks the poller to look."""
    mb = conn.execute("SELECT * FROM mailbox WHERE id = ?", (mid,)).fetchone()
    if mb is None:
        raise errors.NotFound()
    if password and not seal.ready():
        raise errors.Invalid(key="err.mail_seal_missing")
    login, password, folder = _fields(login, password, folder)
    if preset and preset != mb["preset"]:
        h, p = resolve(preset, host, port)
    else:
        h, p = resolve(mb["preset"], host or mb["host"], port or mb["port"])
    preset = preset or mb["preset"]
    login, folder = login or mb["login"], folder or mb["folder"]
    keep = senders is None or not senders.strip()
    list_ = mb["senders"] if keep else "" if senders.strip() == "-" else normalise_senders(senders)
    moved = (h, p, login, folder) != (mb["host"], mb["port"], mb["login"], mb["folder"])
    conn.execute("UPDATE mailbox SET preset = ?, host = ?, port = ?, login = ?, password = ?, folder = ?, senders = ?, "
                 "concerns = ?, check_now = 1" + (", uidvalidity = NULL, last_uid = 0, last_error = NULL" if moved else "")
                 + " WHERE id = ?",
                 (preset, h, p, login, seal.seal(password) if password else mb["password"], folder, list_,
                  json.dumps(concerns) if concerns else mb["concerns"], mid))


def concerns_of(mb) -> list[str]:
    """Whom a mailbox's documents are about, the owner when the row names none."""
    return json.loads(mb["concerns"]) if mb["concerns"] else [mb["owner"]]


def mailboxes(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM mailbox ORDER BY id").fetchall()


def delete(conn: sqlite3.Connection, mid: int) -> None:
    if conn.execute("DELETE FROM mailbox WHERE id = ?", (mid,)).rowcount == 0:
        raise errors.NotFound()


def check_now(conn: sqlite3.Connection, mid: int) -> None:
    """Ask the poller (another process) to look at this mailbox at its next tick."""
    if conn.execute("UPDATE mailbox SET check_now = 1 WHERE id = ?", (mid,)).rowcount == 0:
        raise errors.NotFound()


def status(mb, now: int | None = None, t=None) -> tuple[str, str]:
    """The traffic light of one mailbox: good = polled within 15 minutes without an error, bad = the
    error (or a poller that stopped), fair = never polled. `t` is the page's translator; the HMC menu
    and the tests ask without one and read English."""
    t = t or i18n.translator("en")
    now = int(time.time()) if now is None else now
    if mb["last_error"]:
        return "bad", t("mail.status.failed", why=mb["last_error"])
    if not mb["last_poll"]:
        return "fair", t("mail.status.never")
    age = now - mb["last_poll"]
    if age > GOOD_WITHIN:
        return "bad", t("mail.status.stale", min=age // 60)
    ago = t("mail.status.ago_s", n=age) if age < 120 else t("mail.status.ago_min", n=age // 60)
    return "good", ago + (f": {mb['last_note']}" if mb["last_note"] else "")


# --- one poll -----------------------------------------------------------------------------------------

def masked(e: BaseException | str, *secrets: str) -> str:
    """An error as text that is safe to store, show and log: any secret removed, userinfo in a URL
    and tokens scrubbed, one short line."""
    text = ", ".join(a.decode("utf-8", "replace") if isinstance(a, bytes) else str(a) for a in e.args) \
        if isinstance(e, BaseException) and e.args else str(e)
    for s in secrets:
        if s and len(s) >= 3:
            text = text.replace(s, "<hidden>")
    text = logscrub.scrub(" ".join(text.split()))[:240]
    return f"{type(e).__name__}: {text}" if isinstance(e, BaseException) else text


def connect_imap(host: str, port: int):
    """The one function that opens a socket (tests replace it). Certificate and host name are checked."""
    return imaplib.IMAP4_SSL(host, port, ssl_context=ssl.create_default_context(), timeout=TIMEOUT)


def _quote(folder: str) -> str:
    return '"' + folder.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _imap_date(ts: int) -> str:
    t = time.gmtime(ts)
    return f"{t.tm_mday:02d}-{_MONTHS[t.tm_mon - 1]}-{t.tm_year}"   # English month names, whatever the locale


def _ok(res, what: str):
    typ, data = res
    if typ != "OK":
        raise MailError(f"{what}: {(data[0].decode('utf-8', 'replace') if data and isinstance(data[0], bytes) else typ)}")
    return data


def _uids(res) -> list[int]:
    data = _ok(res, "search")
    return sorted({int(x) for chunk in data if isinstance(chunk, bytes) for x in chunk.split()})


def _int_response(M, name: str) -> int | None:
    try:
        v = M.response(name)[1]
        return int(v[0]) if v and v[0] is not None else None
    except (ValueError, TypeError, IndexError):
        return None


def attachments(raw: bytes, uid: int) -> tuple[str, list[tuple[str, str, bytes]]]:
    """(the From address, [(filename, mime, bytes)]) of one message: its PDF, JPEG and PNG parts,
    judged by their bytes. A small inline picture (a logo, a tracking pixel) is not a document."""
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    sender = email.utils.parseaddr(str(msg.get("From") or ""))[1].lower()
    out = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        data = part.get_payload(decode=True)
        if not data or len(data) > MAX_ATTACHMENT:
            continue
        mime = reader.sniff(data)
        if mime not in ACCEPTS:
            continue
        disposition = (part.get_content_disposition() or "").lower()
        if mime.startswith("image/") and disposition != "attachment" and len(data) < SMALL_INLINE:
            continue
        name = part.get_filename() or f"mail-{uid}-{len(out) + 1}" + {"application/pdf": ".pdf", "image/jpeg": ".jpg",
                                                                        "image/png": ".png"}[mime]
        out.append((name, mime, data))
    return sender, out


def poll_mailbox(conn: sqlite3.Connection, data_dir: Path, mb, wake=None, now: int | None = None,
                 connect=None) -> dict:
    """Look at one mailbox once; the result is stored on its row. Never raises."""
    connect = connect or connect_imap
    now = int(time.time()) if now is None else now
    password, filed, dup, skipped, more = "", 0, 0, 0, False
    try:
        password = seal.unseal(mb["password"])
        sub = mb["owner"]   # the admin who added it: the handle its documents are added by; not checked
        # against HMC's people, the mailbox is the household's and goes on when its adder leaves
        M = connect(mb["host"], mb["port"])
        try:
            M.login(mb["login"], password)
            _ok(M.select(_quote(mb["folder"]), readonly=True), f"folder {mb['folder']}")
            validity = _int_response(M, "UIDVALIDITY")
            last = mb["last_uid"]
            if validity != mb["uidvalidity"]:
                # first look, or the server renumbered: only the last week, and the position restarts
                since = _uids(M.uid("SEARCH", None, "SINCE", _imap_date(now - FRESH_DAYS * 86400)))
                nxt = _int_response(M, "UIDNEXT")
                top = (nxt - 1) if nxt else max(_uids(M.uid("SEARCH", None, "ALL")) or [0])
                last = (since[0] - 1) if since else top
                conn.execute("UPDATE mailbox SET uidvalidity = ?, last_uid = ? WHERE id = ?", (validity, last, mb["id"]))
            new = [u for u in _uids(M.uid("SEARCH", None, "UID", f"{last + 1}:*")) if u > last]
            more = len(new) > MAX_PER_POLL
            for uid in new[:MAX_PER_POLL]:
                n = _message(conn, data_dir, M, mb, sub, uid)
                filed += n[0]
                dup += n[1]
                skipped += n[2]
                conn.execute("UPDATE mailbox SET last_uid = ? WHERE id = ?", (uid, mb["id"]))
        finally:
            try:
                M.logout()
            except Exception:
                pass
        note = ", ".join(x for x in (f"{filed} filed" if filed else "", f"{dup} already there" if dup else "",
                                     f"{skipped} message{'s' if skipped != 1 else ''} not taken" if skipped else "") if x)
        conn.execute("UPDATE mailbox SET last_poll = ?, last_error = NULL, last_note = ?, check_now = ? WHERE id = ?",
                     (now, note or None, 1 if more else 0, mb["id"]))
        if filed and wake:
            wake()
        return {"filed": filed, "duplicate": dup, "skipped": skipped, "more": more}
    except (imaplib.IMAP4.error, OSError, MailError, seal.Unreadable, seal.Missing, EOFError, ssl.SSLError) as e:
        err = masked(e, password, mb["login"])
    except Exception as e:   # a bug must not stop the loop or stop being visible
        log.exception("mailbox %s", mb["id"])
        err = masked(e, password)
    log.warning("mailbox %s: %s", mb["id"], err)
    conn.execute("UPDATE mailbox SET last_poll = ?, last_error = ?, check_now = 0 WHERE id = ?", (now, err, mb["id"]))
    return {"error": err}


def _message(conn, data_dir: Path, M, mb, sub: str, uid: int) -> tuple[int, int, int]:
    """One message: (filed, already there, not taken). A message that cannot be read is not taken, and
    the position moves past it, or one bad message would be fetched for ever."""
    size = 0
    for chunk in _ok(M.uid("FETCH", str(uid), "(RFC822.SIZE)"), "fetch"):
        m = re.search(rb"RFC822\.SIZE (\d+)", chunk if isinstance(chunk, bytes) else b"")
        size = int(m.group(1)) if m else size
    if size > MAX_MESSAGE:
        return 0, 0, 1
    raw = next((c[1] for c in _ok(M.uid("FETCH", str(uid), "(BODY.PEEK[])"), "fetch") if isinstance(c, tuple)), b"")
    try:
        sender, files = attachments(raw, uid)
    except Exception as e:
        log.warning("message %s unreadable: %s", uid, masked(e))
        return 0, 0, 1
    if not sender_allowed(mb["senders"], sender):
        return 0, 0, 1 if files else 0
    filed = dup = 0
    for name, mime, data in files:
        _, was = store.add(conn, data_dir, sub, data, name, mime, None, "mail", sender, concerns_of(mb))
        dup += was
        filed += not was
    return filed, dup, 0


def poll_due(conn: sqlite3.Connection, data_dir: Path, wake=None, now: int | None = None, connect=None) -> int:
    """Poll every mailbox that is due or was asked for; how many were looked at."""
    now = int(time.time()) if now is None else now
    n = 0
    for mb in conn.execute("SELECT * FROM mailbox WHERE check_now = 1 OR last_poll IS NULL OR last_poll <= ? ORDER BY id",
                           (now - EVERY,)).fetchall():
        poll_mailbox(conn, data_dir, mb, wake, now, connect)
        n += 1
    return n


class Loop:
    """The mail loop, in a thread of its own with its own SQLite connection: never the Telegram thread,
    so a mail server that takes a minute to answer delays no chat."""

    def __init__(self, path: Path, data_dir: Path, wake=None):
        self.path, self.data_dir, self.wake = Path(path), Path(data_dir), wake
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="hmarchivist-mail", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=10)

    def _run(self) -> None:
        if not db.wait_for_schema(self.path, self._stop):
            return
        conn = db.connect(self.path, migrate_schema=False)
        while not self._stop.is_set():
            try:
                poll_due(conn, self.data_dir, self.wake)
            except Exception:
                log.exception("mail loop")
            self._stop.wait(TICK)
