"""A stand-in IMAP server for the tests: replaces `mail.connect_imap`, so nothing touches the network.

It keeps the facts the poller depends on (UIDVALIDITY, UIDs, dates, the `UID n:*` quirk of returning
the last message when none is newer) and records every command, so a test can prove the mailbox was
only ever read.
"""
from __future__ import annotations

import email.message
import imaplib
import re
import time

from fake_telegram import PDF, picture

PASSWORD = "Sup3r-Secret-Pw"   # invented, for tests only


def mail(sender: str, subject: str, *files: tuple[str, str, bytes, str], body: str = "Hallo, anbei.") -> bytes:
    """A message; each file is (filename, 'type/subtype', bytes, disposition)."""
    m = email.message.EmailMessage()
    m["From"], m["To"], m["Subject"] = f"Someone <{sender}>", "archive@example.test", subject
    m.set_content(body)
    for name, ctype, data, disp in files:
        main, sub = ctype.split("/")
        m.add_attachment(data, maintype=main, subtype=sub, filename=name, disposition=disp)
    return m.as_bytes()


def pdf_mail(sender: str, name: str = "Rechnung.pdf", salt: int = 0) -> bytes:
    return mail(sender, "Rechnung", (name, "application/pdf", PDF + bytes([salt]), "attachment"))


class Server:
    def __init__(self):
        self.messages: dict[int, tuple[bytes, float]] = {}   # uid -> (raw, arrival)
        self.validity = 1
        self.login_error: str | None = None
        self.connect_error: Exception | None = None
        self.sessions: list["Session"] = []

    def put(self, uid: int, raw: bytes, age_days: float = 0.1) -> None:
        self.messages[uid] = (raw, time.time() - age_days * 86400)

    def open(self, host: str, port: int) -> "Session":
        if self.connect_error:
            raise self.connect_error
        s = Session(self, host, port)
        self.sessions.append(s)
        return s

    @property
    def commands(self) -> list[str]:
        return [c for s in self.sessions for c in s.commands]


class Session:
    def __init__(self, server: Server, host: str, port: int):
        self.server, self.host, self.port = server, host, port
        self.commands: list[str] = []
        self.fetched: list[int] = []
        self.searches: list[tuple] = []
        self.readonly = None

    def login(self, user, password):
        self.commands.append("LOGIN")
        if self.server.login_error:
            raise imaplib.IMAP4.error(self.server.login_error.replace("{pw}", password))
        assert password == PASSWORD, "the poller must hand imaplib the unsealed password"
        return "OK", [b"logged in"]

    def select(self, folder, readonly=False):
        self.commands.append("SELECT")
        self.readonly = readonly
        assert readonly is True, "a mailbox is never opened for writing"
        self.folder = folder
        return "OK", [str(len(self.server.messages)).encode()]

    def response(self, name):
        if name == "UIDVALIDITY":
            return name, [str(self.server.validity).encode()]
        if name == "UIDNEXT":
            return name, [str(max(self.server.messages or {0: 0}) + 1).encode()]
        return name, [None]

    def uid(self, command, *args):
        cmd = command.upper()
        msgs = self.server.messages
        if cmd == "SEARCH":
            self.commands.append("UID SEARCH")
            crit = [a for a in args if a is not None]
            self.searches.append(tuple(crit))
            if crit[0] == "SINCE":
                d = time.mktime(time.strptime(crit[1], "%d-%b-%Y"))
                got = [u for u, (_, t) in msgs.items() if t >= d]
            elif crit[0] == "UID":
                lo = int(crit[1].split(":")[0])
                got = [u for u in msgs if u >= lo] or ([max(msgs)] if msgs else [])   # the IMAP quirk
            else:
                got = list(msgs)
            return "OK", [" ".join(str(u) for u in sorted(got)).encode()]
        if cmd == "FETCH":
            self.commands.append("UID FETCH")
            uid, what = int(args[0]), args[1]
            raw = msgs[uid][0]
            if "RFC822.SIZE" in what:
                size = getattr(self.server, "sizes", {}).get(uid, len(raw))
                return "OK", [f"{uid} (UID {uid} RFC822.SIZE {size})".encode()]
            assert what == "(BODY.PEEK[])", "a fetch must not set the read flag"
            self.fetched.append(uid)
            return "OK", [(f"{uid} (UID {uid} BODY[] {{{len(raw)}}}".encode(), raw), b")"]
        raise AssertionError(f"the poller must only read, not {cmd}")

    def logout(self):
        self.commands.append("LOGOUT")
        return "BYE", [b"bye"]
