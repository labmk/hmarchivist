"""Mail intake (docs/architecture.md, "Telegram and mail"): presets, sealing, a poll through a fake IMAP
server, UIDVALIDITY, the sender list, the household's mailboxes in HMC's Plugins, and that a password is in no
page, row, error or log."""
import logging
import threading
import time

import pytest
from conftest import auth

import fake_imap as fi
import fake_telegram as ft
from hmarchivist import db, errors, mail, poller, runtime, seal, store

A = auth("anna")
B = auth("ben")
BOSS = auth("boss")
GOV = auth("hmc")
KEY = "k" * 32
BOXES = "/api/menu/plugins/mail"


@pytest.fixture
def srv(client, monkeypatch):
    monkeypatch.setenv("HMARCHIVIST_SEAL_KEY", KEY)
    server = fi.Server()
    monkeypatch.setattr(mail, "connect_imap", server.open)
    client.server = server
    return client


def add(c, owner="anna", preset="posteo", **kw) -> int:
    args = dict(login="archive@example.test", password=fi.PASSWORD, host="", port="", folder="", senders="")
    args.update(kw)
    return mail.add(c.conn, owner, preset, args["login"], args["password"], args["host"], args["port"],
                    args["folder"], args["senders"])


def poll(c, mid: int, now: int | None = None) -> dict:
    mb = c.conn.execute("SELECT * FROM mailbox WHERE id = ?", (mid,)).fetchone()
    return mail.poll_mailbox(c.conn, c.data_dir, mb, now=now)


def row(c, mid: int):
    return c.conn.execute("SELECT * FROM mailbox WHERE id = ?", (mid,)).fetchone()


def filed(c):
    return c.conn.execute("SELECT * FROM item WHERE via = 'mail' ORDER BY id").fetchall()


# --- presets --------------------------------------------------------------------------------------

@pytest.mark.parametrize("preset, host", [
    ("posteo", "posteo.de"), ("gmail", "imap.gmail.com"), ("gmx", "imap.gmx.net"), ("webde", "imap.web.de"),
    ("mailboxorg", "imap.mailbox.org"), ("icloud", "imap.mail.me.com"), ("yahoo", "imap.mail.yahoo.com")])
def test_a_preset_names_its_server(preset, host):
    assert mail.resolve(preset) == (host, 993)


def test_host_and_port_can_be_overridden_and_other_needs_a_host():
    assert mail.resolve("posteo", "Mail.Example.test", "1993") == ("mail.example.test", 1993)
    assert mail.resolve("other", "imap.example.test") == ("imap.example.test", 993)
    for bad in (lambda: mail.resolve("other"), lambda: mail.resolve("posteo", "not a host"),
                lambda: mail.resolve("posteo", "", "70000"), lambda: mail.resolve("posteo", "", "x"),
                lambda: mail.resolve("nothing")):
        with pytest.raises(errors.Invalid):
            bad()


def test_every_preset_and_a_server_of_ones_own_are_allowed_up_to_a_limit(srv):
    assert add(srv, preset="other", host="imap.example.test") and add(srv, host="mail.example.test", port="1993")
    srv.conn.execute("DELETE FROM mailbox")
    for n in range(mail.MAX_MAILBOXES):
        add(srv, login=f"box{n}@example.test")
    with pytest.raises(errors.Invalid, match="at most 20 mailboxes"):
        add(srv)


def test_outlook_is_shown_as_unsupported_with_its_reason():
    for call in (lambda: mail.resolve("outlook"), lambda: mail.resolve("other", "outlook.office365.com"),
                 lambda: mail.resolve("other", "imap-mail.outlook.com")):
        with pytest.raises(errors.Invalid, match="2024-09-16"):
            call()


# --- sealing ---------------------------------------------------------------------------------------

def test_sealing_round_trip_and_refusal_without_a_key(client, monkeypatch):
    monkeypatch.setenv("HMARCHIVIST_SEAL_KEY", KEY)
    sealed = seal.seal(fi.PASSWORD)
    assert fi.PASSWORD not in sealed and seal.unseal(sealed) == fi.PASSWORD and seal.ready()
    monkeypatch.delenv("HMARCHIVIST_SEAL_KEY")
    assert not seal.ready()
    with pytest.raises(seal.Missing):
        seal.seal("x")
    with pytest.raises(errors.Invalid, match="sealing key"):
        add(client)
    assert client.conn.execute("SELECT count(*) FROM mailbox").fetchone()[0] == 0
    monkeypatch.setenv("HMARCHIVIST_SEAL_KEY", "short")
    assert not seal.ready()


def test_the_database_never_holds_the_password_in_the_clear(srv):
    mid = add(srv)
    assert row(srv, mid)["password"] != fi.PASSWORD
    srv.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert fi.PASSWORD.encode() not in (srv.data_dir / "hmarchivist.db").read_bytes()


def test_a_changed_key_says_so_instead_of_a_bad_password(srv, monkeypatch):
    mid = add(srv)
    monkeypatch.setenv("HMARCHIVIST_SEAL_KEY", "z" * 32)
    out = poll(srv, mid)
    assert "sealing key changed" in out["error"] and srv.server.sessions == []


# --- a poll ----------------------------------------------------------------------------------------------

def two_messages(srv):
    srv.server.put(1, fi.pdf_mail("sender@bank.example", "Kontoauszug.pdf"))
    srv.server.put(2, fi.mail("other@shop.example", "Tabelle", ("daten.csv", "text/csv", b"a,b\n1,2\n", "attachment")))


def test_a_poll_files_the_pdf_as_the_owner_and_never_touches_the_mailbox(srv):
    two_messages(srv)
    mid = add(srv, senders="")
    out = poll(srv, mid)
    assert out == {"filed": 1, "duplicate": 0, "skipped": 0, "more": False}
    r, = filed(srv)
    assert (r["via"], r["added_by"], r["sender"], r["filename"], r["state"]) == (
        "mail", "anna", "sender@bank.example", "Kontoauszug.pdf", "waiting")
    assert (srv.data_dir / "inbox" / r["sha256"]).read_bytes() == ft.PDF + b"\x00"
    ev = srv.conn.execute("SELECT type, via, person FROM events").fetchall()
    assert [tuple(x) for x in ev] == [("added", "mail", "anna")]
    mb = row(srv, mid)
    assert (mb["last_uid"], mb["uidvalidity"], mb["last_error"], mb["check_now"]) == (2, 1, None, 0) and mb["last_poll"]
    s = srv.server.sessions[0]
    assert (s.host, s.port, s.readonly) == ("posteo.de", 993, True)
    assert set(srv.server.commands) <= {"LOGIN", "SELECT", "UID SEARCH", "UID FETCH", "LOGOUT"}
    assert srv.server.commands[-1] == "LOGOUT"      # even a poll that read a message logs out


def test_a_second_poll_takes_only_what_is_new(srv):
    two_messages(srv)
    mid = add(srv)
    poll(srv, mid)
    srv.server.put(3, fi.pdf_mail("sender@bank.example", "Mahnung.pdf", salt=3))
    assert poll(srv, mid)["filed"] == 1
    assert srv.server.sessions[1].fetched == [3] and ("UID", "3:*") in srv.server.sessions[1].searches
    assert poll(srv, mid)["filed"] == 0 and srv.server.sessions[2].fetched == []     # the quirk: the last one comes back
    assert len(filed(srv)) == 2


def test_the_first_look_takes_only_the_last_week(srv):
    srv.server.put(1, fi.pdf_mail("old@bank.example", "alt.pdf", salt=1), age_days=40)
    srv.server.put(2, fi.pdf_mail("old@bank.example", "auch alt.pdf", salt=2), age_days=9)
    srv.server.put(3, fi.pdf_mail("new@bank.example", "neu.pdf", salt=3), age_days=2)
    mid = add(srv)
    poll(srv, mid)
    assert [r["filename"] for r in filed(srv)] == ["neu.pdf"]
    assert row(srv, mid)["last_uid"] == 3


def test_an_empty_first_look_does_not_make_the_whole_history_new_later(srv):
    srv.server.put(1, fi.pdf_mail("old@bank.example", "alt.pdf", salt=1), age_days=60)
    mid = add(srv)
    poll(srv, mid)
    assert filed(srv) == [] and row(srv, mid)["last_uid"] == 1
    poll(srv, mid)
    assert filed(srv) == [] and srv.server.sessions[1].fetched == []


def test_a_changed_uidvalidity_starts_over_from_the_last_week(srv):
    srv.server.put(1, fi.pdf_mail("a@bank.example", "eins.pdf", salt=1), age_days=1)
    mid = add(srv)
    poll(srv, mid)
    assert row(srv, mid)["uidvalidity"] == 1
    # the server rebuilt the folder: new validity, UIDs renumbered, history old and new
    srv.server.validity = 2
    srv.server.messages = {}
    srv.server.put(1, fi.pdf_mail("a@bank.example", "uralt.pdf", salt=7), age_days=30)
    srv.server.put(2, fi.pdf_mail("a@bank.example", "zwei.pdf", salt=8), age_days=3)
    srv.server.put(3, fi.pdf_mail("a@bank.example", "drei.pdf", salt=9), age_days=0.5)
    out = poll(srv, mid)
    assert out["filed"] == 2
    assert sorted(r["filename"] for r in filed(srv)) == ["drei.pdf", "eins.pdf", "zwei.pdf"]
    mb = row(srv, mid)
    assert (mb["uidvalidity"], mb["last_uid"]) == (2, 3)


def test_a_poll_that_fails_halfway_resumes_where_it_stopped(srv, monkeypatch):
    for i in range(1, 4):
        srv.server.put(i, fi.pdf_mail("a@bank.example", f"{i}.pdf", salt=i))
    mid = add(srv)
    real = store.add
    n = []

    def flaky(*a, **k):
        n.append(1)
        if len(n) == 2:
            raise OSError("disk went away")
        return real(*a, **k)
    monkeypatch.setattr(store, "add", flaky)
    assert "error" in poll(srv, mid)
    assert row(srv, mid)["last_uid"] == 1 and row(srv, mid)["last_error"]
    monkeypatch.setattr(store, "add", real)
    assert poll(srv, mid)["filed"] == 2 and row(srv, mid)["last_error"] is None
    assert len(filed(srv)) == 3


def test_the_sender_list_keeps_other_mail_out(srv):
    srv.server.put(1, fi.pdf_mail("teacher@school.example", "elternbrief.pdf", salt=1))
    srv.server.put(2, fi.pdf_mail("Parent@Example.test", "anmeldung.pdf", salt=2))
    srv.server.put(3, fi.pdf_mail("promo@spam.example", "angebot.pdf", salt=3))
    mid = add(srv, senders="@school.example, parent@example.test")
    out = poll(srv, mid)
    assert out["filed"] == 2 and out["skipped"] == 1
    assert sorted(r["filename"] for r in filed(srv)) == ["anmeldung.pdf", "elternbrief.pdf"]
    assert row(srv, mid)["last_uid"] == 3


def test_sender_matching_and_normalising():
    assert mail.normalise_senders(" A@B.test ; @School.Example\nshop.example ") == "a@b.test,@school.example,shop.example"
    for bad in ("not an address", "a@", "x" * 300 + "@b.test"):
        with pytest.raises(errors.Invalid):
            mail.normalise_senders(bad)
    assert mail.sender_allowed("", "anyone@x.test")
    assert mail.sender_allowed("shop.example", "a@shop.example") and not mail.sender_allowed("shop.example", "a@evil.test")
    assert not mail.sender_allowed("a@b.test", "c@b.test")


def test_what_is_a_document_is_judged_by_bytes_and_size(srv):
    logo, photo = ft.picture("red", "PNG", (8, 8)), ft.picture("blue", "JPEG", (900, 900))
    assert len(logo) < mail.SMALL_INLINE
    srv.server.put(1, fi.mail("a@b.test", "gemischt",
                              ("logo.png", "image/png", logo, "inline"),
                              ("scan", "application/octet-stream", ft.PDF + b"1", "attachment"),
                              ("foto.jpg", "image/jpeg", photo, "attachment"),
                              ("notes.txt", "text/plain", b"hello", "attachment")))
    mid = add(srv)
    assert poll(srv, mid)["filed"] == 2
    assert sorted((r["filename"], r["mime"]) for r in filed(srv)) == [("foto.jpg", "image/jpeg"), ("scan", "application/pdf")]


def test_a_huge_message_is_not_fetched(srv):
    srv.server.put(1, fi.pdf_mail("a@b.test", "riesig.pdf"))
    srv.server.sizes = {1: mail.MAX_MESSAGE + 1}
    mid = add(srv)
    out = poll(srv, mid)
    assert out["skipped"] == 1 and srv.server.sessions[0].fetched == [] and row(srv, mid)["last_uid"] == 1
    assert "not taken" in row(srv, mid)["last_note"]


def test_a_broken_message_is_passed_over_not_fetched_forever(srv, monkeypatch):
    srv.server.put(1, fi.pdf_mail("a@b.test", "kaputt.pdf"))
    monkeypatch.setattr(mail, "attachments", lambda raw, uid: (_ for _ in ()).throw(ValueError("garbled")))
    mid = add(srv)
    assert poll(srv, mid)["skipped"] == 1 and row(srv, mid)["last_uid"] == 1


def test_a_folder_with_spaces_is_quoted_and_a_missing_one_is_an_error(srv, monkeypatch):
    mid = add(srv, folder="Archiv 2026")
    poll(srv, mid)
    assert srv.server.sessions[0].folder == '"Archiv 2026"'

    def nofolder(self, folder, readonly=False):
        return "NO", [b"[NONEXISTENT] Unknown Mailbox"]
    monkeypatch.setattr(fi.Session, "select", nofolder)
    assert "Archiv 2026" in poll(srv, mid)["error"]


# --- errors and the light ------------------------------------------------------------------------------

def test_a_login_the_server_refuses_is_stored_and_the_password_is_masked(srv, caplog):
    srv.server.login_error = f"[AUTHENTICATIONFAILED] Invalid credentials for archive@example.test pw={{pw}}"
    mid = add(srv)
    with caplog.at_level(logging.DEBUG):
        out = poll(srv, mid)
    err = row(srv, mid)["last_error"]
    assert err == out["error"] and "AUTHENTICATIONFAILED" in err
    assert fi.PASSWORD not in err and fi.PASSWORD not in caplog.text
    assert fi.PASSWORD not in repr(srv.conn.execute("SELECT * FROM mailbox").fetchall()[0]["last_error"])


def test_a_dead_server_is_an_error_and_the_next_good_poll_clears_it(srv):
    mid = add(srv)
    srv.server.connect_error = TimeoutError("timed out")
    assert "TimeoutError" in poll(srv, mid)["error"] and mail.status(row(srv, mid))[0] == "bad"
    srv.server.connect_error = None
    poll(srv, mid)
    assert row(srv, mid)["last_error"] is None and mail.status(row(srv, mid))[0] == "good"


def test_error_text_hides_secrets_urls_and_tokens():
    e = ValueError(f"imaps://anna:hunter22@imap.example.test failed, bot{ft.TOKEN} {fi.PASSWORD}")
    out = mail.masked(e, fi.PASSWORD)
    assert "hunter22" not in out and fi.PASSWORD not in out and ft.TOKEN not in out and "<cred>@" in out


def test_the_light_by_state():
    now = int(time.time())
    base = dict(last_error=None, last_poll=None, last_note=None)
    assert mail.status(base, now)[0] == "fair"
    assert mail.status({**base, "last_poll": now - 30}, now)[0] == "good"
    assert mail.status({**base, "last_poll": now - mail.GOOD_WITHIN - 60}, now)[0] == "bad"
    state, words = mail.status({**base, "last_poll": now, "last_error": "OSError: refused"}, now)
    assert state == "bad" and "refused" in words


def test_poll_due_looks_at_the_mailboxes_that_are_due_or_asked_for(srv):
    mid = add(srv)
    now = int(time.time())
    assert mail.poll_due(srv.conn, srv.data_dir, now=now) == 1          # never polled
    assert mail.poll_due(srv.conn, srv.data_dir, now=now + 10) == 0     # polled just now
    mail.check_now(srv.conn, mid)
    assert mail.poll_due(srv.conn, srv.data_dir, now=now + 20) == 1     # asked for
    assert mail.poll_due(srv.conn, srv.data_dir, now=now + 20 + mail.EVERY) == 1   # five minutes on


def test_the_adder_leaving_hmcs_people_does_not_stop_the_household_mailbox(srv):
    mid = add(srv, owner="boss")
    srv.server.put(1, fi.pdf_mail("sender@bank.example", "Kontoauszug.pdf"))
    runtime.use({}, [p for p in runtime.people() if p["handle"] != "boss"])   # HMC took the level away
    assert poll(srv, mid)["filed"] == 1 and filed(srv)[0]["added_by"] == "boss"


# --- HMC's Plugins -------------------------------------------------------------------------------------

def create(c, **kw):
    body = {"preset": "gmx", "login": "archive@example.test", "password": fi.PASSWORD, "senders": "@school.example", **kw}
    return c.post(BOXES, headers={**GOV, "X-HM-Actor": "boss"}, json=body)


def test_an_admin_adds_a_mailbox_in_hmc_sealed_for_the_household_and_asks_for_a_look(srv):
    runtime.use({}, runtime.people(), runtime.people() + [{"handle": "kid", "display": "Kid", "sign_in": False}])
    r = create(srv, preset="other", host="imap.example.test", port="1993", concerns=["kid", "nobody"])
    assert r.status_code == 200 and fi.PASSWORD not in r.text
    mb, = srv.conn.execute("SELECT * FROM mailbox").fetchall()
    assert (mb["owner"], mb["host"], mb["port"], mb["folder"], mb["senders"], mb["check_now"]) == (
        "boss", "imap.example.test", 1993, "INBOX", "@school.example", 1)
    assert seal.unseal(mb["password"]) == fi.PASSWORD and mail.concerns_of(mb) == ["kid"]
    item, = srv.get(BOXES, headers=GOV).json()["items"]
    assert item["title"] == "archive@example.test (imap.example.test)"
    assert item["facts"] == {"state": "Not looked at yet", "folder": "INBOX", "concerns": "Kid"}
    assert fi.PASSWORD not in str(item) and create(srv, concerns=[]).status_code == 200
    assert mail.concerns_of(row(srv, 2)) == [h["handle"] for h in runtime.household()]   # none chosen: everyone


def test_the_create_form_refuses_outlook_and_a_missing_key_with_words(srv, monkeypatch):
    r = create(srv, preset="outlook", login="a@outlook.com")
    assert r.status_code == 400 and "2024-09-16" in r.json()["message"]
    assert srv.conn.execute("SELECT count(*) FROM mailbox").fetchone()[0] == 0
    monkeypatch.delenv("HMARCHIVIST_SEAL_KEY")
    r = create(srv, preset="posteo")
    assert r.status_code == 400 and "sealing" in r.json()["message"] and srv.conn.execute("SELECT count(*) FROM mailbox").fetchone()[0] == 0


def test_edit_keeps_the_password_and_the_server_when_left_empty_and_starts_over_when_moved(srv):
    mid = add(srv, folder="Scans")
    srv.conn.execute("UPDATE mailbox SET uidvalidity = 7, last_uid = 9, check_now = 0")
    r = srv.post(f"{BOXES}/{mid}/edit", headers=GOV, json={"login": "", "password": "", "host": "", "senders": "@a.example"})
    assert r.status_code == 200
    mb = row(srv, mid)
    assert (mb["host"], mb["folder"], mb["senders"], mb["last_uid"], mb["check_now"]) == ("posteo.de", "Scans", "@a.example", 9, 1)
    assert seal.unseal(mb["password"]) == fi.PASSWORD and mail.concerns_of(mb) == ["anna"]
    srv.post(f"{BOXES}/{mid}/edit", headers=GOV, json={"password": "new-" + fi.PASSWORD, "folder": "Other", "senders": "-"})
    mb = row(srv, mid)
    assert seal.unseal(mb["password"]) == "new-" + fi.PASSWORD and (mb["senders"], mb["uidvalidity"], mb["last_uid"]) == ("", None, 0)
    srv.post(f"{BOXES}/{mid}/edit", headers=GOV, json={"preset": "gmx"})   # a new preset takes its own server
    assert (row(srv, mid)["host"], row(srv, mid)["preset"]) == ("imap.gmx.net", "gmx")
    assert srv.post(f"{BOXES}/99/edit", headers=GOV, json={}).status_code == 404


def test_check_now_and_remove_are_the_governors_and_remove_asks_for_its_word(srv):
    mid = add(srv)
    srv.conn.execute("UPDATE mailbox SET check_now = 0")
    assert srv.post(f"{BOXES}/{mid}/check", headers=GOV, json={}).status_code == 200
    assert row(srv, mid)["check_now"] == 1
    for who in (A, BOSS):   # a person's token, an admin's included, is no governor's: HMC is the only door
        assert srv.get(BOXES, headers=who).status_code == 403
        assert srv.post(f"{BOXES}/{mid}/remove", headers={**who, "Content-Type": "application/json"}, json={}).status_code == 403
    assert srv.post(f"{BOXES}/{mid}/remove", headers=GOV, json={}).status_code == 400
    assert srv.post(f"{BOXES}/{mid}/remove", headers=GOV, json={"confirm": "remove"}).status_code == 200
    assert row(srv, mid) is None


def test_a_mailbox_tags_what_it_files_with_whom_it_concerns(srv):
    runtime.use({}, runtime.people(), runtime.people() + [{"handle": "kid", "display": "Kid", "sign_in": False}])
    mid = add(srv)
    assert mail.concerns_of(row(srv, mid)) == ["anna"]   # a call that names none: the adder
    srv.conn.execute("UPDATE mailbox SET concerns = ?", ('["kid"]',))
    srv.server.put(1, fi.pdf_mail("sender@school.example", "Elternbrief.pdf"))
    poll(srv, mid)
    assert {r["concerns"] for r in srv.conn.execute("SELECT concerns FROM item WHERE via = 'mail'")} == {'["kid"]'}


def test_a_password_is_in_no_page_log_row_or_api_answer(srv, caplog):
    srv.server.login_error = "[AUTHENTICATIONFAILED] rejected {pw}"
    create(srv, preset="posteo")
    mid = srv.conn.execute("SELECT id FROM mailbox").fetchone()[0]
    with caplog.at_level(logging.DEBUG):
        poll(srv, mid)
        mail.poll_due(srv.conn, srv.data_dir)
    seen = [caplog.text, str(srv.get(BOXES, headers=GOV).json()), str(srv.get("/api/menu", headers=GOV).json()),
            str(srv.get("/api/menu/plugins", headers=GOV).json())]
    for who in (A, B, BOSS):
        for path in ("/rules", "/", "/files", "/account", "/api/rules", "/api/overview", "/settings"):
            seen.append(srv.get(path, headers=who).text)
    seen.append(repr([dict(r) for r in srv.conn.execute("SELECT id, owner, preset, host, login, last_error, last_note FROM mailbox")]))
    for text in seen:
        assert fi.PASSWORD not in text


# --- the loop -------------------------------------------------------------------------------------------

def test_the_mail_loop_polls_in_its_own_thread_and_stops(srv):
    mid = add(srv)
    srv.server.put(1, fi.pdf_mail("a@b.test", "schleife.pdf"))
    woke = threading.Event()
    loop = mail.Loop(srv.data_dir / "hmarchivist.db", srv.data_dir, wake=woke.set)
    loop.start()
    assert woke.wait(10), "the loop never polled"
    loop.stop()
    assert [r["filename"] for r in filed(srv)] == ["schleife.pdf"] and row(srv, mid)["last_error"] is None


def test_the_poller_service_runs_both_loops_and_stops_cleanly(tmp_path):
    db.connect(tmp_path / "hmarchivist.db").close()
    svc = poller.Service(tmp_path / "hmarchivist.db", tmp_path)
    svc.start()
    time.sleep(0.3)
    svc.stop()
    assert not svc.mail._thread.is_alive() and not any(t.is_alive() for t in svc.telegram._threads)
