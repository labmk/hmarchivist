"""Telegram intake (docs/architecture.md, "Telegram and mail", hmkit blocks/telegram.md): parse, the household's chats
approved in HMC's Plugins, the whole intake through a fake Bot API, albums, the digest, the token, the off switch and
the log scrub. No network, no real token: `fake_telegram.TOKEN` is a synthetic stand-in."""
import io
import logging
import re
import threading
import time

import pytest
from conftest import auth, configure

import fake_telegram as ft
from hmarchivist import db, logscrub, plugins, poller, runtime, store, telegram

A = auth("anna")
GOV = auth("hmc")
CHATS = "/api/menu/plugins/telegram/chats"
T = int(time.time())   # the clock the tests pass in (and move forward), so nothing sleeps


@pytest.fixture
def tg(client, monkeypatch):
    """A client whose admin has stored the (synthetic) bot token in Plugins, and a fake Bot API behind it."""
    monkeypatch.delenv("HMARCHIVIST_TELEGRAM_BOT", raising=False)
    monkeypatch.delenv("HMARCHIVIST_TELEGRAM_TOKEN", raising=False)
    monkeypatch.setenv("HMARCHIVIST_SEAL_KEY", "k" * 32)
    api = ft.FakeApi()
    monkeypatch.setattr(telegram, "_http", api)
    assert client.post("/api/menu/plugins/telegram/token", headers=GOV, json={"token": ft.TOKEN}).status_code == 200
    client.api = api
    client.bot = telegram.Bot(ft.TOKEN, client.conn)
    return client


def link(c, chat: int = 7001, who: str = "anna", concerns: list[str] | None = None):
    """A chat writes and waits; the admin `who` approves it in HMC (X-HM-Actor): it files as `who`."""
    feed(c, ft.message(chat, text="/start"))
    assert telegram.work_once(c.conn, c.data_dir, c.bot, now=T) == 1
    c.conn.execute("DELETE FROM tg_reply")   # the answer to a waiting chat is not what the caller tests
    r = c.post(f"{CHATS}/{chat}/approve", headers={**GOV, "X-HM-Actor": who},
               json={} if concerns is None else {"concerns": concerns})
    assert r.status_code == 200, r.text


def feed(c, *updates, now: int = T):
    c.api.updates = list(updates)
    telegram.poll_once(c.conn, c.bot, timeout=0)
    c.conn.execute("UPDATE tg_job SET at = ?", (now,))


def run(c, now: int = T) -> int:
    n = 0
    while telegram.work_once(c.conn, c.data_dir, c.bot, now=now):
        n += 1
    return n


def items(c):
    return c.conn.execute("SELECT * FROM item WHERE via = 'bot' ORDER BY id").fetchall()


# --- parse ----------------------------------------------------------------------------------

def test_parse_prefers_the_document_and_takes_the_largest_photo():
    both = ft.message(document=ft.doc("d1", "a.pdf"), photo=ft.photo(("p-small", 10), ("p-big", 900), ("p-mid", 50)))
    assert telegram.parse(both).file["id"] == "d1"
    only = telegram.parse(ft.message(photo=ft.photo(("p-small", 10), ("p-big", 900), ("p-mid", 50))))
    assert only.file["id"] == "p-big" and only.file["kind"] == "photo"
    m = telegram.parse(ft.message(text="hello", who={"id": 1, "username": "someone"}))
    assert m.file is None and m.sender == "@someone" and m.chat_type == "private"
    assert telegram.parse({"update_id": 1, "edited_message": {}}) is None
    assert telegram.parse(ft.message(group="g1", caption="x")).group == "g1"


def test_updates_are_recorded_once_with_the_offset_in_the_same_transaction(tg):
    ups = [ft.message(text="a"), ft.message(text="b"), ft.message(text="c", chat_type="group", chat=-5)]
    assert telegram.record_updates(tg.conn, ups, now=T) == 2      # a group's message is never queued
    off = tg.conn.execute("SELECT next_offset FROM tg_state").fetchone()[0]
    assert off == max(u["update_id"] for u in ups) + 1
    assert telegram.record_updates(tg.conn, ups, now=T) == 0      # a batch received again adds nothing
    assert tg.conn.execute("SELECT count(*) FROM tg_job").fetchone()[0] == 2

    class Boom(Exception):
        pass
    with pytest.raises(Boom):                                     # a failure rolls the offset back too
        with db.tx(tg.conn):
            tg.conn.execute("UPDATE tg_state SET next_offset = 9999")
            raise Boom()
    assert tg.conn.execute("SELECT next_offset FROM tg_state").fetchone()[0] == off


# --- the household's chats ----------------------------------------------------------------------

def test_a_chat_that_writes_waits_and_is_told_and_files_nothing(tg):
    tg.api.add_file("f1", ft.PDF)
    feed(tg, ft.message(chat=8002, document=ft.doc("f1", "a.pdf")), ft.message(chat=8002, text="hi"))
    run(tg)
    telegram.flush_replies(tg.conn, tg.bot, now=T + 60)
    assert items(tg) == [] and len(tg.api.sent) == 1 and tg.api.sent[0]["chat_id"] == 8002
    assert "approves it in HMC" in tg.api.sent[0]["text"] and "getFile" not in tg.api.calls
    chat, = tg.get(CHATS, headers=GOV).json()["items"]
    assert (chat["id"], chat["title"], chat["facts"]["state"], chat["actions"]) == (
        "8002", "Ann Example", "waiting", ["approve", "revoke"])
    # contract 2.14: HMC's Attention shows the waiting chat, linked to the Chats list; a person cannot read it
    assert tg.get("/api/hm/attention", headers=GOV).json() == {"items": [
        {"id": "chat:8002", "text": "Telegram chat Ann Example wrote and waits for approval.", "node": "plugins/telegram/chats"}]}
    assert tg.get("/api/hm/attention").status_code == 401
    telegram.revoke(tg.conn, 8002)
    assert tg.get("/api/hm/attention", headers=GOV).json() == {"items": []}
    for n in range(telegram.MAX_WAITING + 2):   # a stranger cannot fill the list: the oldest waiting goes
        telegram.note_waiting(tg.conn, 9000 + n, f"x{n}", now=T + n)
    waiting = {c["chat_id"] for c in telegram.chats(tg.conn)}
    assert len(waiting) == telegram.MAX_WAITING and {9000, 9001}.isdisjoint(waiting) and 9021 in waiting


def test_an_approved_chat_files_as_the_admin_who_approved_it_about_whom_they_chose(tg):
    runtime.use(runtime.STATE.settings, runtime.people(),
                runtime.people() + [{"handle": "kid", "display": "Kid", "sign_in": False}])
    node = next(n for n in tg.get("/api/menu", headers=GOV).json()["children"] if n["id"] == "plugins")
    approve = next(a for n in node["children"] if n["id"] == "plugins/telegram"
                   for c in n["children"] if c["id"] == "plugins/telegram/chats" for a in c["actions"] if a["id"] == "approve")
    assert approve["form"][0]["type"] == "set" and approve["form"][0]["choices_labels"]["kid"] == "Kid"
    link(tg, who="boss", concerns=["anna", "kid", "nobody"])
    assert telegram.person_of(tg.conn, 7001) == "boss" and telegram.concerns_of(tg.conn, 7001) == ["anna", "kid"]
    tg.api.add_file("f1", ft.PDF)
    feed(tg, ft.message(document=ft.doc("f1", "Elternbrief.pdf")))
    run(tg)
    row, = items(tg)
    assert (row["added_by"], row["concerns"]) == ("boss", '["anna", "kid"]')
    chat, = tg.get(CHATS, headers=GOV).json()["items"]
    assert chat["facts"]["state"] == "approved" and chat["facts"]["concerns"] == "anna, Kid"
    assert chat["actions"] == ["concerns", "revoke"]
    assert tg.post(f"{CHATS}/7001/concerns", headers=GOV, json={"concerns": ["kid"]}).status_code == 200
    assert telegram.concerns_of(tg.conn, 7001) == ["kid"] and telegram.person_of(tg.conn, 7001) == "boss"
    assert tg.post(f"{CHATS}/1/approve", headers=GOV, json={}).status_code == 404


def test_revoke_asks_for_its_word_and_the_chat_waits_again_when_it_writes(tg):
    link(tg)
    assert tg.post(f"{CHATS}/7001/revoke", headers=GOV, json={}).status_code == 400
    assert telegram.person_of(tg.conn, 7001) == "anna"
    assert tg.post(f"{CHATS}/7001/revoke", headers=GOV, json={"confirm": "revoke"}).status_code == 200
    assert telegram.person_of(tg.conn, 7001) is None and tg.get(CHATS, headers=GOV).json() == {"items": []}
    feed(tg, ft.message(text="hello again"))
    run(tg)
    assert [c["state"] for c in telegram.chats(tg.conn)] == ["waiting"]


def test_a_persons_own_link_becomes_an_approved_chat_of_the_household(tmp_path, monkeypatch):
    """The upgrade: a row of the old per-person link keeps filing as that person, its link codes go."""
    import sqlite3
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS[:23])   # before 24, the household chats
    c = db.connect(tmp_path / "old.db")
    c.execute("INSERT INTO tg_chat (chat_id, username, linked_at, concerns) VALUES (7001, 'anna', 100, '[\"anna\", \"kid\"]')")
    monkeypatch.undo()
    db.migrate(c)
    row = c.execute("SELECT * FROM tg_chat").fetchone()
    assert (row["name"], row["state"], row["added_by"], row["concerns"], row["linked_at"]) == (
        "anna", "approved", "anna", '["anna", "kid"]', 100)
    assert telegram.person_of(c, 7001) == "anna"
    with pytest.raises(sqlite3.OperationalError):
        c.execute("SELECT * FROM tg_link")


def test_a_person_never_reaches_the_chats(tg):
    assert tg.get(CHATS, headers=A).status_code == 403
    assert tg.post(f"{CHATS}/7001/revoke", headers={**A, "Content-Type": "application/json"}, json={}).status_code == 403


# --- intake ------------------------------------------------------------------------------------

def test_a_document_is_downloaded_filed_as_the_person_and_answered_once(tg):
    link(tg)
    tg.api.sent.clear()
    tg.api.add_file("f1", ft.PDF)
    feed(tg, ft.message(document=ft.doc("f1", "Rechnung Strom.pdf")))
    assert run(tg) == 1
    row, = items(tg)
    assert (row["via"], row["state"], row["added_by"], row["sender"]) == ("bot", "waiting", "anna", "Ann Example")
    assert row["filename"] == "Rechnung Strom.pdf"
    assert (tg.data_dir / "inbox" / row["sha256"]).read_bytes() == ft.PDF
    ev = tg.conn.execute("SELECT type, via, person FROM events").fetchall()
    assert [tuple(e) for e in ev] == [("added", "bot", "anna")]
    assert telegram.flush_replies(tg.conn, tg.bot, now=T + telegram.QUIET - 1) == 0     # not quiet yet
    assert tg.api.sent == []
    assert telegram.flush_replies(tg.conn, tg.bot, now=T + telegram.QUIET) == 1
    assert "1 filed into the archive" in tg.api.sent[0]["text"] and "Rechnung Strom.pdf" in tg.api.sent[0]["text"]
    assert telegram.flush_replies(tg.conn, tg.bot, now=T + 999) == 0                   # answered once


def test_twenty_files_get_one_digest(tg):
    link(tg)
    tg.api.sent.clear()
    ups = []
    for i in range(4):
        tg.api.add_file(f"f{i}", ft.PDF + bytes([i]))
        ups.append(ft.message(document=ft.doc(f"f{i}", f"scan {i}.pdf")))
    feed(tg, *ups)
    assert run(tg) == 4
    assert telegram.flush_replies(tg.conn, tg.bot, now=T + 60) == 1
    assert len(tg.api.sent) == 1 and tg.api.sent[0]["text"].startswith("<b>4 filed into the archive</b>")


def test_a_photo_takes_its_largest_size_and_the_caption_names_it(tg):
    link(tg)
    big, small = ft.picture("red", size=(60, 40)), ft.picture("red", size=(6, 4))
    tg.api.add_file("p-s", small)
    tg.api.add_file("p-l", big)
    feed(tg, ft.message(photo=ft.photo(("p-s", len(small)), ("p-l", len(big))), caption="Zahnarzt Beleg"))
    run(tg)
    row, = items(tg)
    assert row["mime"] == "image/jpeg" and row["size"] == len(big) and row["filename"] == "Zahnarzt Beleg.jpg"


def test_a_photo_without_a_caption_gets_a_plain_name(tg):
    link(tg)
    tg.api.add_file("p1", ft.picture("blue"))
    feed(tg, ft.message(photo=ft.photo(("p1", 500))))
    run(tg)
    assert re.fullmatch(r"telegram-\d+\.jpg", items(tg)[0]["filename"])


def test_the_document_wins_when_a_message_has_both(tg):
    link(tg)
    tg.api.add_file("d1", ft.PDF)
    tg.api.add_file("p1", ft.picture("green"))
    feed(tg, ft.message(document=ft.doc("d1", "orig.pdf"), photo=ft.photo(("p1", 400))))
    run(tg)
    assert [r["mime"] for r in items(tg)] == ["application/pdf"] and "getFile" in tg.api.calls
    assert tg.api.calls.count("getFile") == 1


def test_the_same_file_twice_is_one_item_and_the_digest_says_so(tg):
    link(tg)
    tg.api.sent.clear()
    tg.api.add_file("f1", ft.PDF)
    feed(tg, ft.message(document=ft.doc("f1", "a.pdf")), ft.message(document=ft.doc("f1", "b.pdf")))
    run(tg)
    assert len(items(tg)) == 1
    telegram.flush_replies(tg.conn, tg.bot, now=T + 60)
    text = tg.api.sent[0]["text"]
    assert "1 filed into the archive" in text and "1 already in the archive" in text


def test_a_file_over_twenty_megabytes_is_refused_with_words(tg):
    link(tg)
    tg.api.sent.clear()
    tg.api.add_file("huge", ft.PDF, size=telegram.MAX_FILE + 1)
    tg.api.add_file("huge2", ft.PDF + b"2")
    feed(tg, ft.message(document=ft.doc("huge", "Scan gross.pdf", size=telegram.MAX_FILE + 1)),    # known from the message
        ft.message(document=ft.doc("huge2", "Scan zwei.pdf", size=100)))
    tg.api.sizes["huge2"] = telegram.MAX_FILE + 5                                                  # known only from getFile
    run(tg)
    assert items(tg) == [] and tg.api.calls.count("getFile") == 1   # the first never asked Telegram
    telegram.flush_replies(tg.conn, tg.bot, now=T + 60)
    text = tg.api.sent[0]["text"]
    assert "20 MB" in text and "Scan gross.pdf" in text and "Scan zwei.pdf" in text


def test_telegram_saying_the_file_is_too_big_is_the_same_answer(tg):
    link(tg)
    tg.api.sent.clear()
    tg.api.add_file("f1", ft.PDF)
    tg.api.fail["getFile"] = (400, "Bad Request: file is too big")
    feed(tg, ft.message(document=ft.doc("f1", "x.pdf")))
    run(tg)
    telegram.flush_replies(tg.conn, tg.bot, now=T + 60)
    assert items(tg) == [] and "20 MB" in tg.api.sent[0]["text"]


def test_other_types_are_named_and_not_taken(tg):
    link(tg)
    tg.api.sent.clear()
    tg.api.add_file("t1", b"just words, not a document")
    feed(tg, ft.message(document=ft.doc("t1", "notes.txt", "text/plain")))
    run(tg)
    telegram.flush_replies(tg.conn, tg.bot, now=T + 60)
    assert items(tg) == [] and "notes.txt" in tg.api.sent[0]["text"] and "only PDF, JPEG and PNG" in tg.api.sent[0]["text"]


def test_a_mislabelled_file_is_judged_by_its_bytes(tg):
    link(tg)
    tg.api.add_file("m1", ft.PDF)
    feed(tg, ft.message(document=ft.doc("m1", "scan", "application/octet-stream")))
    run(tg)
    assert items(tg)[0]["mime"] == "application/pdf" and items(tg)[0]["filename"] == "scan.pdf"


def test_a_text_message_gets_the_short_help_and_nothing_is_filed(tg):
    link(tg)
    tg.api.sent.clear()
    feed(tg, ft.message(text="what do you do?"))
    run(tg)
    telegram.flush_replies(tg.conn, tg.bot, now=T + 60)
    text = tg.api.sent[0]["text"]
    assert items(tg) == [] and "PDF, JPEG or PNG" in text and "identity documents" in text


def test_a_group_message_is_never_queued_or_answered(tg):
    feed(tg, ft.message(chat=-9, chat_type="supergroup", text="/start abc"))
    assert tg.conn.execute("SELECT count(*) FROM tg_job").fetchone()[0] == 0
    run(tg)
    assert tg.api.sent == []


def test_an_album_is_one_drop_and_one_item(tg):
    link(tg)
    tg.api.sent.clear()
    shots = [ft.picture(c) for c in ("red", "green", "blue")]
    ups = []
    for i, data in enumerate(shots):
        tg.api.add_file(f"a{i}", data)
        ups.append(ft.message(photo=ft.photo((f"a{i}", len(data))), group="album-1",
                              caption="Mietvertrag Seiten" if i == 0 else None))
    feed(tg, *ups, now=T)
    assert telegram.work_once(tg.conn, tg.data_dir, tg.bot, now=T + telegram.GROUP_QUIET - 1) == 0   # still arriving
    assert run(tg, now=T + telegram.GROUP_QUIET) == 1                                                   # handled together
    row, = items(tg)
    assert row["mime"] == "application/pdf" and row["filename"] == "Mietvertrag Seiten.pdf"
    from pypdf import PdfReader
    assert len(PdfReader(io.BytesIO((tg.data_dir / "inbox" / row["sha256"]).read_bytes())).pages) == 3
    telegram.flush_replies(tg.conn, tg.bot, now=T + 60)
    assert "1 filed into the archive" in tg.api.sent[0]["text"]


def test_an_album_of_documents_keeps_each_one(tg):
    link(tg)
    ups = []
    for i in range(2):
        tg.api.add_file(f"d{i}", ft.PDF + bytes([i]))
        ups.append(ft.message(document=ft.doc(f"d{i}", f"teil{i}.pdf"), group="album-2"))
    feed(tg, *ups)
    assert run(tg, now=T + 10) == 1
    assert sorted(r["filename"] for r in items(tg)) == ["teil0.pdf", "teil1.pdf"]


def test_a_failed_job_is_marked_and_the_queue_goes_on(tg, monkeypatch):
    link(tg)
    tg.api.add_file("f1", ft.PDF)
    feed(tg, ft.message(document=ft.doc("f1", "a.pdf")))
    monkeypatch.setattr(store, "add", lambda *a, **k: (_ for _ in ()).throw(OSError("disk full")))
    run(tg)
    job = tg.conn.execute("SELECT state, error FROM tg_job WHERE state != 'done'").fetchone()
    assert job["state"] == "failed" and "disk full" in job["error"]
    assert tg.conn.execute("SELECT outcome FROM tg_reply").fetchone()[0] == "failed"


def test_finished_jobs_are_pruned_after_three_days(tg):
    link(tg)
    telegram.prune(tg.conn, now=T + 4 * 86400)
    assert tg.conn.execute("SELECT count(*) FROM tg_job").fetchone()[0] == 0


# --- the digest ----------------------------------------------------------------------------------

def test_digest_is_html_with_every_value_escaped():
    rows = [{"outcome": "filed", "name": "Tom & <Jerry> Rechnung.pdf"}, {"outcome": "filed", "name": "b.pdf"}]
    text = telegram.digest(rows)
    assert text.startswith("<b>2 filed into the archive</b>") and "Tom &amp; &lt;Jerry&gt; Rechnung.pdf" in text
    assert not re.search(r"<(?!/?(b|code)>)", text)           # only <b> and <code>
    assert telegram.digest(rows[:1]).startswith("<b>1 filed into the archive</b>")


def test_digest_lists_few_names_and_fits_a_message():
    rows = [{"outcome": "filed", "name": f"{i} " + "x" * 200 + ".pdf"} for i in range(300)]
    text = telegram.digest(rows)
    assert "<b>300 filed" in text and "and 280 more" in text and len(text) <= 4096


def test_digest_mixes_what_happened_in_one_answer():
    text = telegram.digest([{"outcome": "filed", "name": "a.pdf"}, {"outcome": "toobig", "name": "big.pdf"},
                            {"outcome": "unsupported", "name": "n.txt"}, {"outcome": "duplicate", "name": "d.pdf"}])
    for part in ("1 filed into the archive", "20 MB", "only PDF, JPEG and PNG", "1 already in the archive"):
        assert part in text


def test_a_digest_that_cannot_be_sent_is_retried_then_dropped(tg):
    link(tg)
    tg.api.sent.clear()
    tg.api.add_file("f1", ft.PDF)
    feed(tg, ft.message(document=ft.doc("f1", "a.pdf")))
    run(tg)
    tg.api.fail["sendMessage"] = (502, "Bad Gateway")
    for i in range(3):
        telegram.flush_replies(tg.conn, tg.bot, now=T + 60 + i)
    assert tg.conn.execute("SELECT count(*) FROM tg_reply").fetchone()[0] == 0
    assert len(items(tg)) == 1                                  # the file was filed all the same


# --- the token and the off switch ------------------------------------------------------------------

TOKEN_FORM = "/api/menu/plugins/telegram/token"


def test_the_token_form_stores_it_sealed_and_never_reads_it_back(client, monkeypatch):
    monkeypatch.setenv("HMARCHIVIST_SEAL_KEY", "k" * 32)
    assert client.post(TOKEN_FORM, headers=GOV, json={"token": "not a token"}).status_code == 400
    assert client.post(TOKEN_FORM, headers=GOV, json={"token": ft.TOKEN}).status_code == 200
    assert plugins.get(client.conn, "telegram.token") != ft.TOKEN and telegram.bot_token(client.conn) == ft.TOKEN
    assert ft.TOKEN not in str(client.get(TOKEN_FORM, headers=GOV).json()) + str(
        client.get("/api/menu/plugins/telegram", headers=GOV).json()) + str(client.get("/api/menu", headers=GOV).json())
    assert client.post(TOKEN_FORM, headers=GOV, json={"token": "", "off": False}).status_code == 200   # empty keeps it
    assert telegram.bot_token(client.conn) == ft.TOKEN
    monkeypatch.delenv("HMARCHIVIST_SEAL_KEY")   # a secret is never stored in the clear
    assert client.post(TOKEN_FORM, headers=GOV, json={"token": "9" * 9 + ":" + "B" * 35}).status_code == 400


def test_the_token_comes_from_plugins_then_the_deploy_secret(client, monkeypatch):
    monkeypatch.delenv("HMARCHIVIST_TELEGRAM_BOT", raising=False)
    monkeypatch.setenv("HMARCHIVIST_TELEGRAM_TOKEN", "999999999:" + "B" * 35)
    assert telegram.bot_token(client.conn) == "999999999:" + "B" * 35
    monkeypatch.setenv("HMARCHIVIST_SEAL_KEY", "k" * 32)
    plugins.put_secret(client.conn, "telegram.token", ft.TOKEN)
    assert telegram.bot_token(client.conn) == ft.TOKEN


def test_the_off_switch_keeps_the_token_and_blocks_every_call(tg, monkeypatch):
    link(tg)
    tg.api.add_file("f1", ft.PDF)
    feed(tg, ft.message(document=ft.doc("f1", "a.pdf")))
    run(tg)
    assert telegram.flush_replies(tg.conn, tg.bot, now=T + 60) == 1   # sanity: on, it sends
    feed(tg, ft.message(text="hi"))
    run(tg)
    tg.api.calls.clear()
    assert tg.post(TOKEN_FORM, headers=GOV, json={"off": True}).status_code == 200
    assert tg.get(TOKEN_FORM, headers=GOV).json() == {"values": {"off": True}}
    assert telegram.bot_disabled(tg.conn) and telegram.bot_token(tg.conn) is None
    assert plugins.secret(tg.conn, "telegram.token") == ft.TOKEN        # kept, not cleared
    assert telegram.bot_for(tg.conn) is None and telegram.bot_username(tg.conn) is None
    assert telegram.Tokens(tg.conn).bot() is None
    bot = telegram.Bot(ft.TOKEN, tg.conn)       # a code path that forgot the gate
    for call in (lambda: bot.get_me(), lambda: bot.get_updates(0, 0), lambda: bot.send_message(1, "x"),
                 lambda: bot.fetch("f1"), lambda: telegram.poll_once(tg.conn, bot, 0)):
        with pytest.raises(telegram.BotOff):
            call()
    assert telegram.flush_replies(tg.conn, bot, now=T + 999) == 0               # held, not sent
    assert telegram.work_once(tg.conn, tg.data_dir, None) == 0
    assert tg.api.calls == [], "the off switch must make no request at all"
    assert "Switched off" in tg.get("/api/menu/plugins", headers=GOV).json()["values"]["telegram"]
    assert tg.post(TOKEN_FORM, headers=GOV, json={"off": False}).status_code == 200
    assert telegram.bot_token(tg.conn) == ft.TOKEN


def test_the_environment_switch_blocks_the_bot_too(tg, monkeypatch):
    monkeypatch.setenv("HMARCHIVIST_TELEGRAM_BOT", "off")
    assert telegram.bot_disabled() and telegram.bot_token(tg.conn) is None
    with pytest.raises(telegram.BotOff):
        tg.bot.get_me()
    assert "Switched off" in telegram.status(tg.conn, tg.data_dir)[1]


def test_off_switch_loop_keeps_the_heartbeat(tg, monkeypatch):
    monkeypatch.setenv("HMARCHIVIST_TELEGRAM_BOT", "off")
    intake = telegram.Intake(tg.data_dir / "hmarchivist.db", tg.data_dir)
    intake.start()
    for _ in range(50):
        if telegram.alive(tg.data_dir):
            break
        time.sleep(0.1)
    intake.stop()
    assert telegram.alive(tg.data_dir) and tg.api.calls == []


# --- the light and the poller ------------------------------------------------------------------------

def light(c) -> tuple[str, str]:
    """Telegram's state, as HMC's Plugins shows its words (menu.py)."""
    state, words = telegram.status(c.conn, c.data_dir)
    assert c.get("/api/menu/plugins", headers=GOV).json()["values"]["telegram"].startswith(words)
    return state, words


def test_the_light_is_fair_without_a_token(client, monkeypatch):
    monkeypatch.delenv("HMARCHIVIST_TELEGRAM_TOKEN", raising=False)
    monkeypatch.delenv("HMARCHIVIST_TELEGRAM_BOT", raising=False)
    state, words = light(client)
    assert state == "fair" and "No bot token" in words


def test_the_light_follows_the_heartbeat_and_the_last_poll(tg):
    assert light(tg)[0] == "bad" and "not running" in light(tg)[1]        # a token, and nobody polling
    telegram.beat(tg.data_dir)
    assert light(tg)[0] == "good"
    tg.api.fail["getUpdates"] = (409, "Conflict: terminated by other getUpdates request")
    with pytest.raises(telegram.TelegramError) as e:
        telegram.poll_once(tg.conn, tg.bot, 0)
    telegram.note_error(tg.conn, e.value)
    state, words = light(tg)
    assert state == "bad" and "Conflict" in words
    tg.api.fail.clear()
    telegram.poll_once(tg.conn, tg.bot, 0)
    assert light(tg)[0] == "good"


def test_a_stale_heartbeat_is_not_alive(tmp_path):
    telegram.beat(tmp_path)
    assert telegram.alive(tmp_path)
    old = time.time() - telegram.STALE_AFTER - 5
    import os
    os.utime(telegram.heartbeat_path(tmp_path), (old, old))
    assert not telegram.alive(tmp_path)
    assert not telegram.alive(tmp_path / "nowhere")


def test_the_alive_probe_reads_the_heartbeat(tmp_path, monkeypatch):
    monkeypatch.setenv("HMARCHIVIST_DATA", str(tmp_path))
    assert poller.main(["--alive"]) == 1
    telegram.beat(tmp_path)
    assert poller.main(["--alive"]) == 0


def test_the_poller_waits_for_the_schema_and_never_creates_it(tmp_path):
    path = tmp_path / "hmarchivist.db"
    stop = threading.Event()
    assert not db.schema_ready(path) and not path.exists()
    stop.set()
    assert db.wait_for_schema(path, stop, every=0.01) is False and not path.exists()
    db.connect(path).close()
    assert db.schema_ready(path)
    assert db.wait_for_schema(path, threading.Event(), every=0.01) is True


def test_a_changed_token_starts_from_offset_zero_and_fetches_the_bot_name(tg):
    telegram.record_updates(tg.conn, [ft.message(text="x", update_id=777)], now=T)
    assert tg.conn.execute("SELECT next_offset FROM tg_state").fetchone()[0] == 778
    telegram.token_changed(tg.conn, tg.bot)
    row = tg.conn.execute("SELECT next_offset, bot FROM tg_state").fetchone()
    assert (row["next_offset"], row["bot"]) == (0, ft.BOT)
    telegram.token_changed(tg.conn, tg.bot)                       # unchanged: nothing asked again
    assert tg.api.calls.count("getMe") == 1


def test_the_in_process_intake_follows_the_poller_switch(tmp_path, monkeypatch):
    from conftest import AUD, JWKS
    from hmarchivist.main import create_app
    runtime.use({})
    monkeypatch.setenv("HMARCHIVIST_TELEGRAM_POLLER", "external")
    assert create_app(tmp_path / "a", JWKS, AUD, worker=True).state.intake is None
    monkeypatch.delenv("HMARCHIVIST_TELEGRAM_POLLER")
    assert create_app(tmp_path / "b", JWKS, AUD, worker=True).state.intake is not None
    assert create_app(tmp_path / "c", JWKS, AUD, worker=False).state.intake is None
    runtime.reset()


# --- the log scrub -----------------------------------------------------------------------------------

def test_scrub_hides_a_bot_token_and_secrets():
    url = f"https://api.telegram.org/bot{ft.TOKEN}/getMe"
    assert ft.TOKEN not in logscrub.scrub(f"HTTP Request: GET {url} 404") and "bot<redacted>" in logscrub.scrub(url)
    assert "hunter2hunter2" not in logscrub.scrub('{"password": "hunter2hunter2"}')
    assert "s3cretpass" not in logscrub.scrub("imap://anna:s3cretpass@imap.example.test/INBOX")
    assert logscrub.scrub("nothing to hide here") == "nothing to hide here"


def test_the_formatter_scrubs_every_line_including_tracebacks():
    out = io.StringIO()
    handler = logging.StreamHandler(out)
    handler.setFormatter(logscrub.ScrubbingFormatter("%(message)s"))
    log = logging.getLogger("scrub-test")
    log.propagate, log.handlers = False, [handler]
    try:
        raise RuntimeError(f"404 for https://api.telegram.org/bot{ft.TOKEN}/getUpdates")
    except RuntimeError:
        log.exception("poll failed %s", ft.TOKEN and f"bot{ft.TOKEN}")
    assert ft.TOKEN not in out.getvalue() and "bot<redacted>" in out.getvalue()


def test_install_puts_the_scrubber_on_the_root_handlers():
    root = logging.getLogger()
    handler = logging.StreamHandler(io.StringIO())
    root.addHandler(handler)
    try:
        logscrub.install()
        assert isinstance(handler.formatter, logscrub.ScrubbingFormatter)
    finally:
        root.removeHandler(handler)


def test_a_bot_error_never_carries_the_url(tg):
    tg.api.fail["getMe"] = (401, "Unauthorized")
    with pytest.raises(telegram.TelegramError) as e:
        tg.bot.get_me()
    assert ft.TOKEN not in str(e.value) and e.value.code == 401
    assert telegram.bot_username(tg.conn) is None


def test_the_bot_wears_the_apps_icon_once_per_token_and_photo(tg):
    """setMyProfilePhoto with the app's icon as a static JPG in multipart, when the poller first sees a
    token (enroll, or a bot connected before); not again for the same token and photo."""
    assert telegram.ensure_photo(tg.conn, tg.bot) is True
    (ctype, body), = tg.api.photos
    boundary = ctype.split("boundary=", 1)[1]
    assert body.startswith(f"--{boundary}\r\n".encode()) and body.endswith(f"--{boundary}--\r\n".encode())
    assert b'{"type": "static", "photo": "attach://icon"}' in body and b'name="icon"; filename="icon.jpg"' in body
    assert telegram.PHOTO.read_bytes() in body and telegram.PHOTO.read_bytes()[:3] == b"\xff\xd8\xff"   # a JPG
    assert telegram.ensure_photo(tg.conn, tg.bot) is False and len(tg.api.photos) == 1
    tg.api.fail["setMyProfilePhoto"] = (400, "Bad Request: photo is too big")
    tg.conn.execute("DELETE FROM plugin WHERE key = ?", (telegram.PHOTO_KEY,))
    with pytest.raises(telegram.TelegramError):
        telegram.ensure_photo(tg.conn, tg.bot)
    assert plugins.get(tg.conn, telegram.PHOTO_KEY) is None      # asked again when next seen
