"""The mail server a printer sends scans to (smtpd.py, hmkit blocks/plugins.md, "Mail server"): a connection
without the proxy's PROXY header is dropped, the login and the password are the stored ones, a message's
attachments are filed as `mail` by the admin who saved the settings, the one recipient is the household's
archivist address, and the password the admin sets is sealed, shown on request and in no log line. A real listener on a free port, driven with smtplib behind a hand-made PROXY v2 header."""
import base64
import email.message
import json
import logging
import socket
import smtplib
import threading
import time

import pytest
from conftest import auth

import fake_imap as fi
from hmarchivist import poller, runtime, smtpd, store

GOV = {**auth("hmc"), "X-HM-Actor": "boss"}
SETTINGS = "/api/menu/plugins/mail-server/settings"
SHOW = "/api/menu/plugins/mail-server/show"
ADDR = "archivist@example.test"
PW = "Scan-me-1234"
STATE = "/api/menu/plugins/mail-server"
SIG = b"\r\n\r\n\x00\r\nQUIT\n"


def proxy_header(src: str = "192.0.2.40") -> bytes:
    """A PROXY protocol v2 header for a TCP over IPv4 connection, as Traefik sends it."""
    ip = lambda a: bytes(int(x) for x in a.split("."))
    return SIG + b"\x21\x11" + (12).to_bytes(2, "big") + ip(src) + ip("192.0.2.10") + (50000).to_bytes(2, "big") \
        + (2525).to_bytes(2, "big")


class Via(smtplib.SMTP):
    """smtplib behind the proxy: the PROXY header goes out before anything else."""

    def _get_socket(self, host, port, timeout):
        s = socket.create_connection((host, port), timeout)
        s.sendall(proxy_header())
        return s


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Box:
    def __init__(self, client, woke):
        self.client, self.woke, self.port, self.server = client, woke, free_port(), None

    def start(self, **kw):
        self.server = smtpd.Server(self.client.data_dir / "hmarchivist.db", self.client.data_dir, self.woke.set,
                                   port=self.port, **kw)
        self.server.start()
        assert self.server._controller, "the listener did not start"

    def configure(self, **settings):
        """The admin's one step in HMC: Settings, switched on with a password; the password comes back."""
        body = {"on": True, "password": PW, **settings}
        assert self.client.post(SETTINGS, headers=GOV, json=body).status_code == 200
        return body["password"]

    def smtp(self, login: str | None = ADDR, password: str | None = None) -> Via:
        s = Via("127.0.0.1", self.port, local_hostname="printer.test", timeout=10)
        if password is not None:
            s.login(login, password)
        return s

    def items(self):
        return self.client.conn.execute("SELECT * FROM item ORDER BY id").fetchall()


@pytest.fixture
def box(client, monkeypatch):
    monkeypatch.setattr(smtpd, "FAIL_DELAY", 0)
    monkeypatch.setattr(runtime, "domain", lambda: "example.test")
    monkeypatch.setenv("HMARCHIVIST_SEAL_KEY", "k" * 32)
    b = Box(client, threading.Event())
    yield b
    if b.server:
        b.server.stop()


def scan(sender="printer@printer.test", name="Scan.pdf", salt=0) -> bytes:
    return fi.pdf_mail(sender, name, salt)


def raw_reply(port: int, first: bytes, wait: float = 5) -> bytes:
    """Everything the server says to a client that sends `first` and then listens until it closes."""
    with socket.create_connection(("127.0.0.1", port), 5) as s:
        s.settimeout(wait)
        s.sendall(first)
        out = b""
        try:
            while chunk := s.recv(1024):
                out += chunk
        except TimeoutError:
            out += b"<timeout>"
        return out


# --- the PROXY header -----------------------------------------------------------------------------

def test_a_connection_without_the_proxy_header_is_dropped_before_any_greeting(box):
    box.configure()
    box.start()
    assert raw_reply(box.port, b"EHLO printer.test\r\n") == b""
    assert raw_reply(box.port, proxy_header() + b"QUIT\r\n").startswith(b"220")


def test_a_connection_that_sends_nothing_is_dropped_when_the_header_times_out(box, monkeypatch):
    monkeypatch.setattr(smtpd, "PROXY_TIMEOUT", 0.5)
    box.start()
    t = time.monotonic()
    assert raw_reply(box.port, b"") == b"" and time.monotonic() - t < 4


def test_only_a_trusted_peer_may_send_the_header(box):
    box.start(trusted="10.0.0.0/8")
    assert raw_reply(box.port, proxy_header() + b"QUIT\r\n") == b""   # 127.0.0.1 is not in it
    box.server.stop()
    box.start(trusted="10.0.0.0/8, 127.0.0.0/8")
    assert raw_reply(box.port, proxy_header() + b"QUIT\r\n").startswith(b"220")
    box.server.stop()
    box.start(trusted="not-a-network")   # a typo trusts nobody, it does not open the port
    assert raw_reply(box.port, proxy_header() + b"QUIT\r\n") == b""


# --- login, and what the server is while it is off -------------------------------------------------

def test_the_right_password_files_a_pdf_as_mail_by_the_admin_who_saved(box):
    password = box.configure()
    box.start()
    s = box.smtp(ADDR, password)
    s.sendmail("printer@printer.test", [ADDR], scan())
    s.quit()
    (item,) = box.items()
    assert (item["via"], item["added_by"], item["sender"], item["filename"], item["state"]) == \
        ("mail", "boss", "printer@printer.test", "Scan.pdf", "waiting")
    assert sorted(json.loads(item["concerns"])) == ["anna", "ben", "boss"]   # nobody ticked: everyone
    assert box.woke.is_set()
    last = box.client.get(STATE, headers=GOV).json()["values"]["last"]
    assert "printer@printer.test" in last and "filed 1" in last


def test_a_message_is_filed_for_the_people_ticked(box):
    password = box.configure(concerns=["anna"])
    box.start()
    box.smtp(ADDR, password).sendmail("printer@printer.test", [ADDR], scan())
    assert json.loads(box.items()[0]["concerns"]) == ["anna"]


def test_a_wrong_password_or_login_is_535_and_the_address_or_the_bare_user_gets_in(box):
    password = box.configure()
    box.start()
    for login, pw in ((ADDR, password + "x"), ("other@example.test", password), (ADDR, "")):
        with pytest.raises(smtplib.SMTPAuthenticationError) as e:
            box.smtp(login, pw)
        assert e.value.smtp_code == 535
    box.smtp("Archivist@Example.test", password).quit()
    box.smtp("archivist", password).quit()


def test_a_wrong_login_waits_before_it_is_answered_without_holding_the_others(box, monkeypatch):
    password = box.configure()
    monkeypatch.setattr(smtpd, "FAIL_DELAY", 0.6)
    box.start()
    slow = box.smtp()
    t = time.monotonic()
    waiting = threading.Thread(target=lambda: pytest.raises(smtplib.SMTPAuthenticationError, slow.login, ADDR, "nope-nope"))
    waiting.start()
    time.sleep(0.1)
    quick = time.monotonic()
    box.smtp(ADDR, password).quit()   # another connection is served while the first one waits
    assert time.monotonic() - quick < 0.5
    waiting.join()
    assert time.monotonic() - t >= 0.6


def test_off_or_without_a_password_every_login_is_535_and_every_mail_554(box):
    def refused(password):
        with pytest.raises(smtplib.SMTPAuthenticationError) as e:
            box.smtp(ADDR, password)
        assert e.value.smtp_code == 535
        s = box.smtp()
        s.ehlo()
        assert s.mail("a@b.test")[0] == 554   # unauthenticated too, not a request to sign in
        s.close()

    box.start()
    refused("whatever")   # never set up
    assert box.client.post(SETTINGS, headers=GOV, json={"on": False, "password": PW}).status_code == 200
    refused(PW)           # a password, the switch off
    assert box.client.get(STATE, headers=GOV).json()["values"]["state"] == "off"


def test_switching_it_off_ends_a_session_that_was_already_in(box):
    password = box.configure()
    box.start()
    s = box.smtp(ADDR, password)
    assert box.client.post(SETTINGS, headers=GOV, json={"on": False}).status_code == 200
    assert s.mail("a@b.test")[0] == 554


def test_any_sender_may_mail_but_only_to_the_archivist_and_one_recipient(box):
    password = box.configure()
    box.start()
    s = box.smtp(ADDR, password)
    assert s.mail("someone@elsewhere.test")[0] == 250
    assert s.rcpt("other@example.test")[0] == 550
    assert s.rcpt("<Archivist@example.test>")[0] == 250 and s.rcpt(ADDR)[0] == 452
    s.close()


# --- what a message does ---------------------------------------------------------------------------

def test_a_message_with_nothing_to_file_is_still_250_and_counted(box):
    password = box.configure()
    box.start()
    m = email.message.EmailMessage()
    m["From"], m["To"], m["Subject"] = "printer@printer.test", "a@example.test", "Status page"
    m.set_content("Nothing attached.")
    box.smtp(ADDR, password).sendmail("printer@printer.test", [ADDR], m.as_bytes())
    assert box.items() == []
    assert "nothing to file" in box.client.get(STATE, headers=GOV).json()["values"]["last"]


def test_the_same_scan_twice_is_filed_once(box):
    password = box.configure()
    box.start()
    for _ in range(2):
        box.smtp(ADDR, password).sendmail("printer@printer.test", [ADDR], scan())
    assert len(box.items()) == 1
    assert "1 already there" in box.client.get(STATE, headers=GOV).json()["values"]["last"]


def test_a_store_failure_is_451_so_the_device_retries(box, monkeypatch):
    password = box.configure()
    box.start()

    def broken(*a, **k):
        raise OSError("disk full: /data/secret-path")
    monkeypatch.setattr(store, "add", broken)
    s = box.smtp(ADDR, password)
    with pytest.raises(smtplib.SMTPDataError) as e:
        s.sendmail("printer@printer.test", [ADDR], scan())
    assert e.value.smtp_code == 451
    last = box.client.get(STATE, headers=GOV).json()["values"]["last"]
    assert "failed (OSError)" in last and "secret-path" not in last


# --- the password -----------------------------------------------------------------------------------

def test_the_password_is_sealed_shown_on_request_and_a_new_one_replaces_it(box):
    old = box.configure()
    row = box.client.conn.execute("SELECT value FROM plugin WHERE key = 'mailserver.password'").fetchone()[0]
    assert old not in row
    r = box.client.post(SHOW, headers=GOV, json={})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store" and r.json()["password"] == old
    assert old not in str(box.client.get(STATE, headers=GOV).json()) + str(box.client.get("/api/menu", headers=GOV).json())
    assert box.client.post(SETTINGS, headers=GOV, json={"password": "", "on": True}).status_code == 200   # empty keeps
    assert box.client.post(SHOW, headers=GOV, json={}).json()["password"] == old
    new = "Another-pass-9"
    assert box.client.post(SETTINGS, headers=GOV, json={"password": new}).status_code == 200
    box.start()
    with pytest.raises(smtplib.SMTPAuthenticationError):
        box.smtp(ADDR, old)
    box.smtp(ADDR, new).quit()


def test_show_without_a_password_is_400(box):
    assert box.client.post(SHOW, headers=GOV, json={}).status_code == 400


def test_the_password_is_in_no_log_line_even_at_debug(box, caplog):
    caplog.set_level(logging.DEBUG)
    password = box.configure()
    box.start()
    plain = base64.b64encode(b"\0" + ADDR.encode() + b"\0" + password.encode()).decode()
    s = box.smtp()
    s.ehlo()
    assert s.docmd("AUTH PLAIN " + plain)[0] == 235   # the password inline, the line aiosmtpd logs at INFO
    s.close()
    s = box.smtp()
    s.ehlo()
    s.user, s.password = ADDR, password
    assert s.auth("LOGIN", s.auth_login)[0] == 235
    s.close()
    with pytest.raises(smtplib.SMTPAuthenticationError):
        box.smtp(ADDR, password + "x")
    text = caplog.text
    assert text and password not in text and plain not in text and base64.b64encode(password.encode()).decode() not in text
    assert "AUTH PLAIN" not in text and "AUTH LOGIN" not in text


# --- the settings -----------------------------------------------------------------------------------

def test_a_bad_value_is_400_with_nothing_written(box):
    box.configure(concerns=["ben"])
    before = box.client.conn.execute("SELECT key, value FROM plugin ORDER BY key").fetchall()
    for bad in ({"host": "not a host"}, {"host": "-x.test"}, {"password": "short"}, {"password": "has a space"},
                {"password": "x" * 129}, {"on": "yes"}):
        r = box.client.post(SETTINGS, headers=GOV, json={"host": "new.example.test", **bad})
        assert r.status_code == 400, bad
    assert box.client.conn.execute("SELECT key, value FROM plugin ORDER BY key").fetchall() == before


def test_on_needs_a_password(box):
    assert box.client.post(SETTINGS, headers=GOV, json={"on": True}).status_code == 400
    assert box.client.get(STATE, headers=GOV).json()["values"]["state"] == "no password yet"


def test_the_state_says_what_to_type_into_the_device(box):
    s = box.client.get(STATE, headers=GOV).json()["values"]
    assert s == {"state": "no password yet", "server": "scan.example.test, port 465, SSL/TLS",
                 "account": ADDR, "concerns": "everyone", "last": "none yet"}
    box.configure(host="print.example.test", concerns=["anna"])
    s = box.client.get(STATE, headers=GOV).json()["values"]
    assert s["state"] == "on" and s["server"] == "print.example.test, port 465, SSL/TLS" and s["concerns"] == "anna"
    assert box.client.get("/api/menu/plugins", headers=GOV).json()["values"]["mailserver"] == "on"


def test_settings_opens_on_the_stored_values(box):
    box.configure(concerns=["ben"])
    plugins = next(n for n in box.client.get("/api/menu", headers=GOV).json()["children"] if n["id"] == "plugins")
    node = next(n for n in plugins["children"] if n["id"] == "plugins/mail-server")
    form = {i["key"]: i for i in next(c for c in node["commands"] if c["id"] == "settings")["form"]}
    assert form["on"]["default"] is True and form["host"]["default"] == "scan.example.test"
    assert form["concerns"]["default"] == ["ben"] and "default" not in form["password"]


def test_a_person_never_reaches_the_mail_servers_routes(client):
    for who in ("anna", "boss"):
        for method, path in (("get", STATE), ("post", SETTINGS), ("post", SHOW)):
            assert getattr(client, method)(path, headers=auth(who)).status_code == 403
    assert client.post(SHOW, headers={**GOV, "Content-Type": "text/plain"}, content=b"{}").status_code == 415


# --- the service ------------------------------------------------------------------------------------

def test_the_poller_service_starts_the_listener_on_its_port_and_stops_it(client, monkeypatch):
    port = free_port()
    monkeypatch.setenv("HMARCHIVIST_SMTP_PORT", str(port))
    svc = poller.Service(client.data_dir / "hmarchivist.db", client.data_dir)
    svc.start()
    try:
        assert raw_reply(port, proxy_header() + b"QUIT\r\n").startswith(b"220")
    finally:
        svc.stop()
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", port), 1).close()


def test_port_zero_starts_no_listener(client):
    svc = poller.Service(client.data_dir / "hmarchivist.db", client.data_dir)   # conftest sets HMARCHIVIST_SMTP_PORT=0
    svc.start()
    svc.stop()
    assert svc.smtp._controller is None


def test_a_port_already_taken_is_logged_and_does_not_stop_the_service(client, caplog, monkeypatch):
    monkeypatch.setenv("AIOSMTPD_CONTROLLER_TIMEOUT", "1")   # aiosmtpd waits this long for a listener that cannot bind
    with socket.socket() as taken:
        taken.bind(("0.0.0.0", 0))
        taken.listen()
        s = smtpd.Server(client.data_dir / "hmarchivist.db", client.data_dir, port=taken.getsockname()[1])
        s.start()
    assert s._controller is None and "could not listen" in caplog.text
    s.stop()
