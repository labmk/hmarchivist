"""The mail server a printer sends its scans to (hmkit blocks/plugins.md, "Mail server"; docs/architecture.md).

A scanner can mail a PDF but cannot sign in anywhere, so the archive answers SMTP itself and files what
arrives like any other mail. The listener sits behind the reverse proxy, which ends TLS and prefixes each
connection with a PROXY protocol header (the device validates the wildcard certificate Traefik holds). Reasons
for the shape:

- **PROXY header or nothing.** A client that does not open with one is dropped, so a login never crosses the
  network in clear: the port is not an open SMTP relay a neighbour on the LAN could try a password on, and
  `auth_require_tls` can be off only because of this. `HMARCHIVIST_SMTP_TRUSTED` (CIDRs) narrows which
  peer may send the header at all; the peer is the TCP peer, never the address the header claims.
- **One account, the household's.** The address is `archivist@<domain>` (HMC's host without its first label),
  the only login and the only recipient: a printer or a person sends to it and signs in with it. The admin sets
  the password and can show it again in HMC (it is sealed, `plugins.put_secret`), because a printer's form is
  filled in by hand long after the password was made. A wrong login waits a moment before the answer, without
  blocking the loop, so a guess costs time.
- **Nothing secret in a log line.** aiosmtpd logs every client line at INFO, and `AUTH PLAIN <base64>` carries
  the password, so its logger is held at WARNING; this module logs the peer and counts, never a credential.
- **The answer is 250 once the files are stored**, and 451 when storing failed so the device retries. A
  message with nothing to file (no PDF or picture) is still 250: the device would only send it again.

The listener runs in the poller container beside the bot and the mail loop (poller.Service), on its own
thread and event loop; each message and each login check opens its own SQLite connection."""
from __future__ import annotations

import asyncio
import hmac
import ipaddress
import json
import logging
import os
import re
import socket
import sqlite3
import time
import warnings
from pathlib import Path

from aiosmtpd.controller import Controller
from aiosmtpd.smtp import SMTP, AuthResult, LoginPassword

from . import db, errors, mail, plugins, runtime, seal, sso, store

log = logging.getLogger("hmarchivist.smtpd")

ON, PASSWORD, HOST = ("mailserver." + k for k in ("on", "password", "host"))
CONCERNS, BY, LAST = ("mailserver." + k for k in ("concerns", "by", "last"))
USER = "archivist"
PORT = 465                     # what the device connects to: Traefik's `smtps` entrypoint, not this process's port
LISTEN_PORT = 2525             # this process's, where Traefik sends the proxied connection
PROXY_TIMEOUT = 10             # s to wait for the PROXY header before the connection is dropped
FAIL_DELAY = 2.0               # s a wrong login waits before its 535
MIN_PASSWORD, MAX_PASSWORD = 8, 128
_PASSWORD = re.compile(r"[\x21-\x7e]+")     # printable ASCII without a space: typed on a printer's keyboard


# --- the account and the settings -----------------------------------------------------------------

def address() -> str:
    """The one address: the login and the recipient. Without a domain (HMC on an address, not a name) the
    bare user."""
    d = runtime.domain()
    return f"{USER}@{d}" if d else USER


def host_of(conn: sqlite3.Connection) -> str:
    """The name the device connects to: the stored one, else `scan.<domain>`."""
    d = runtime.domain()
    return plugins.get(conn, HOST) or (f"scan.{d}" if d else "")


def password_of(conn: sqlite3.Connection) -> str | None:
    return plugins.secret(conn, PASSWORD)


def state(conn: sqlite3.Connection) -> str:
    """`no password yet` while there is none (the server cannot accept anyone), else `on` or `off`."""
    if not plugins.get(conn, PASSWORD):
        return "no password yet"
    return "on" if plugins.get(conn, ON) == "1" else "off"


def concerns_of(conn: sqlite3.Connection) -> list[str] | None:
    raw = plugins.get(conn, CONCERNS)
    return json.loads(raw) if raw else None


def check_password(plain: str) -> str:
    """The password as typed, or 400: what a printer's keyboard can type, long enough to resist a guess."""
    if not MIN_PASSWORD <= len(plain) <= MAX_PASSWORD or not _PASSWORD.fullmatch(plain):
        raise errors.Invalid(f"the password is {MIN_PASSWORD} to {MAX_PASSWORD} letters, digits or signs, no spaces")
    return plain


def save(conn: sqlite3.Connection, body: dict, by: str) -> None:
    """The settings form. Every value is checked before one is written, so a refused save changes nothing. A
    key the body leaves out keeps its stored value, and so does an empty password; `by` is the admin whose name
    the documents are added by."""
    on, host, password, chosen = (body.get(k) for k in ("on", "host", "password", "concerns"))
    if on is not None and not isinstance(on, bool):
        raise errors.Invalid("on is true or false")
    if host is not None:
        host = str(host).strip().lower()
        if host and not mail._HOST.match(host):
            raise errors.Invalid("that is not a host name")
    password = check_password(str(password)) if password not in (None, "") else None
    if on and not password and not plugins.get(conn, PASSWORD):
        raise errors.Invalid("set a password to switch the mail server on")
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
            # a strict subset is stored; nobody ticked, or everybody, is "everyone", later members included
            plugins.put(conn, CONCERNS, json.dumps(picked)) if picked and set(picked) != set(known) \
                else plugins.drop(conn, CONCERNS)
        plugins.put(conn, BY, by)


def last_of(conn: sqlite3.Connection) -> dict | None:
    raw = plugins.get(conn, LAST)
    return json.loads(raw) if raw else None


def _record(conn: sqlite3.Connection, sender: str, filed: int, already: int, skipped: int, error: str | None) -> None:
    plugins.put(conn, LAST, json.dumps({"at": int(time.time()), "from": sender, "filed": filed, "already": already,
                                        "skipped": skipped, "error": error}))


# --- the listener -----------------------------------------------------------------------------------

def _networks(raw: str) -> list | None:
    """HMARCHIVIST_SMTP_TRUSTED as networks; None (any peer) only when the variable is empty. A list that
    names no valid network trusts nobody: a typo must not open what it was meant to narrow."""
    if not raw.strip():
        return None
    out = []
    for part in re.split(r"[\s,;]+", raw.strip()):
        try:
            out.append(ipaddress.ip_network(part, strict=False)) if part else None
        except ValueError:
            log.warning("HMARCHIVIST_SMTP_TRUSTED: %r is not a network, skipped", part[:40])
    return out


class Handler:
    """aiosmtpd's hooks. They run on the listener's loop; the database work (a scrypt check, a message's
    files) is short and opens its own connection."""

    def __init__(self, path: Path, data_dir: Path, wake=None, trusted: str = ""):
        self.path, self.data_dir, self.wake = Path(path), Path(data_dir), wake
        self.trusted = _networks(trusted)

    def _conn(self) -> sqlite3.Connection:
        return db.connect(self.path, migrate_schema=False)

    def off(self) -> bool:
        conn = self._conn()
        try:
            return state(conn) != "on"
        finally:
            conn.close()

    def _trusts(self, peer) -> bool:
        if self.trusted is None:
            return True
        try:
            ip = ipaddress.ip_address(peer[0])
        except (TypeError, ValueError, IndexError):
            return False
        ip = getattr(ip, "ipv4_mapped", None) or ip
        return any(ip in net for net in self.trusted)

    async def handle_PROXY(self, server, session, envelope, proxy_data) -> bool:
        if not proxy_data.valid:
            return False
        if not self._trusts(session.peer):
            log.warning("a connection from %s sent a PROXY header but is not trusted", session.peer[0])
            return False
        session.client = str(proxy_data.src_addr) if proxy_data.src_addr else None
        log.info("connection from %s", session.client or "an unknown address")
        return True

    def authenticate(self, server, session, envelope, mechanism, data) -> AuthResult:
        """The login (the address, or the bare user) and the password against the stored ones; both are always
        compared, so the answer's time does not say which was wrong. Off, or without a password, nobody gets in."""
        if not isinstance(data, LoginPassword):
            return AuthResult(success=False, handled=False)
        conn = self._conn()
        try:
            ok = state(conn) == "on"
            want = (password_of(conn) or "").encode() if ok else b""
        except Exception:
            ok, want = False, b""
        finally:
            conn.close()
        login = data.login.decode("utf-8", "replace").strip().lower()
        same = hmac.compare_digest(login.encode(), address().encode()) | hmac.compare_digest(login.encode(), USER.encode())
        ok = hmac.compare_digest(data.password, want) and same and ok and bool(want)
        if not ok:
            log.warning("a login was refused from %s", getattr(session, "client", None) or session.peer[0])
            return AuthResult(success=False, handled=False)
        # the session keeps the login, not the password
        return AuthResult(success=True, handled=True, auth_data=LoginPassword(data.login, b""))

    async def handle_RCPT(self, server, session, envelope, address_, rcpt_options) -> str:
        if envelope.rcpt_tos:
            return "452 4.5.3 one recipient only"
        if address_.strip("<> ").lower() not in (address(), USER):
            return f"550 5.1.1 only {address()} takes mail here"
        envelope.rcpt_tos.append(address_)
        envelope.rcpt_options.extend(rcpt_options)
        return "250 OK"

    async def handle_DATA(self, server, session, envelope) -> str:
        try:
            await asyncio.get_running_loop().run_in_executor(None, self._file, envelope.content, envelope.mail_from)
        except Exception as e:
            # the type only: a message, a path or a name has no place in a log line or the menu
            log.error("a message was not stored: %s", type(e).__name__)
            self._note(envelope.mail_from or "", 0, 0, 0, type(e).__name__)
            return "451 4.3.0 the message could not be stored, try again"
        return "250 OK message accepted"

    def _note(self, sender: str, filed: int, already: int, skipped: int, error: str | None) -> None:
        try:
            conn = self._conn()
            try:
                _record(conn, sender, filed, already, skipped, error)
            finally:
                conn.close()
        except Exception as e:
            log.error("the last message was not recorded: %s", type(e).__name__)

    def _file(self, raw: bytes, mail_from: str | None) -> None:
        """Each PDF and picture of the message is filed through the same door as the mailboxes; what the
        device sent is a message like any other, from its `From` header (the envelope's when it has none)."""
        conn = self._conn()
        try:
            by = plugins.get(conn, BY) or sso.GOVERNOR_SUB
            concerns = runtime.household_concerns(concerns_of(conn))
            sender, files = mail.attachments(raw, 0)
            sender = sender or (mail_from or "").lower()
            filed = already = 0
            for name, mime, data in files:
                _, was = store.add(conn, self.data_dir, by, data, name, mime, None, "mail", sender, concerns)
                already += was
                filed += not was
            _record(conn, sender, filed, already, 0 if files else 1, None)
        finally:
            conn.close()
        log.info("a message from %s: %s", sender, f"{filed} filed" if files else "nothing to file")
        if filed and self.wake:
            self.wake()


class _SMTP(SMTP):
    """aiosmtpd's server with the two answers its hooks cannot give."""

    async def push(self, status) -> None:
        # A wrong login waits before its 535. Here, not in the authenticator, which runs on the loop and
        # would hold every other connection with it.
        if str(status).startswith("535"):
            await asyncio.sleep(FAIL_DELAY)
        await super().push(status)

    async def smtp_MAIL(self, arg) -> None:
        # Off is 554 for every client, authenticated or not: without this an unauthenticated one would be
        # told to sign in (530) by a server that would refuse the login anyway.
        if self.event_handler.off():
            await self.push("554 5.3.2 the mail server is off")
            return
        await super().smtp_MAIL(arg)


class _Controller(Controller):
    def factory(self):
        with warnings.catch_warnings():
            # aiosmtpd warns that AUTH without TLS is unsafe; TLS ends at the proxy, and this refuses any
            # connection that did not come through it. The factory runs on the first connection, not at start().
            warnings.simplefilter("ignore")
            return _SMTP(self.handler, **self.SMTP_kwargs)

    def _trigger_server(self) -> None:
        # The default reads a greeting to prove the server answers; behind PROXY protocol that greeting comes
        # only after a header, so it would wait out its timeout at every start. Connecting runs the factory, and
        # five bytes that are no header make the server close its side at once: a connection that only hangs
        # up stays open until the header's timeout, and stop() waits for every open connection.
        host = self.hostname if self.hostname not in ("", "0.0.0.0") else "127.0.0.1"
        with socket.create_connection((host, self.port), 1.0) as s:
            s.sendall(b"hello")


class Server:
    """The listener, started and stopped with the poller's other loops (poller.Service)."""

    def __init__(self, path: Path, data_dir: Path, wake=None, port: int | None = None, trusted: str | None = None):
        self.port = int(os.environ.get("HMARCHIVIST_SMTP_PORT", LISTEN_PORT)) if port is None else port
        self.handler = Handler(path, data_dir, wake,
                               os.environ.get("HMARCHIVIST_SMTP_TRUSTED", "") if trusted is None else trusted)
        self._controller: _Controller | None = None

    def start(self) -> None:
        if not self.port:
            return    # HMARCHIVIST_SMTP_PORT=0: no mail server in this process
        # aiosmtpd logs each client line at INFO, and AUTH PLAIN's is the password in base64
        logging.getLogger("mail.log").setLevel(logging.WARNING)
        try:
            self._controller = _Controller(
                self.handler, hostname="0.0.0.0", port=self.port, proxy_protocol_timeout=PROXY_TIMEOUT,
                auth_required=True, auth_require_tls=False, authenticator=self.handler.authenticate,
                data_size_limit=mail.MAX_MESSAGE, timeout=300, ready_timeout=10)
            self._controller.start()
        except Exception:
            self._controller = None
            log.exception("the mail server could not listen on port %s", self.port)

    def stop(self) -> None:
        if self._controller:
            self._controller.stop()
            self._controller = None
