"""docs/architecture.md, "Learning": reading the old tree where it lies. A file found again keeps its
reading, a stranded one gets it back once, and Read folders queues files that no one has read."""
import os

import pytest
from conftest import auth

import fake
from hmarchivist import store, worker
from test_layout import _model_on

GOV = {**auth("hmc"), "Content-Type": "application/json"}


@pytest.fixture
def old(client, monkeypatch):
    _model_on(client, monkeypatch)
    client.root = client.app.state.root
    return client


def _put(c, path: str, body: bytes) -> None:
    f = c.root / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(body)


def _statement(n: str = "x") -> bytes:
    return fake.letter("Musterbank", "Kontoauszug " + n, "2025-05-31", "x", kind="statement")


def _read(c) -> int:
    n = 0
    while store.read_here(c.conn, c.root, lambda d, m, f: worker.read(c.conn, d, m, None, f)) is not None:
        n += 1
    return n


def _row(c, path: str):
    return c.conn.execute("SELECT * FROM item WHERE path = ?", (path,)).fetchone()


def _history(c, iid: int) -> list[tuple[str, str]]:
    return [(r["actor"], r["what"]) for r in c.conn.execute("SELECT * FROM history WHERE item_id = ? ORDER BY id", (iid,))]


def test_a_file_found_again_keeps_its_reading(old):
    _put(old, "Alt/Bank/Auszug.pdf", _statement())
    store.scan(old.conn, old.root)
    old.conn.execute("UPDATE item SET read_here = 2")
    assert _read(old) == 1
    i = _row(old, "Alt/Bank/Auszug.pdf")
    assert i["kind"] == "statement"
    os.remove(old.root / "Alt/Bank/Auszug.pdf")
    assert store.scan(old.conn, old.root)["gone"] == 1
    _put(old, "Alt/Neu/Kopie vom Auszug.pdf", _statement())
    out = store.scan(old.conn, old.root)
    assert (out["back"], out["added"]) == (1, 0)
    again = store.item(old.conn, i["id"])
    assert (again["state"], again["path"], again["filename"], again["kind"], again["counterparty"]) == (
        "filed", "Alt/Neu/Kopie vom Auszug.pdf", "Kopie vom Auszug.pdf", "statement", i["counterparty"])
    assert _history(old, i["id"])[-1] == ("tree", "back")
    assert not old.conn.execute("SELECT 1 FROM example").fetchone()
    assert old.conn.execute("SELECT 1 FROM item_fts WHERE item_fts MATCH 'Kopie'").fetchone()


def test_a_stranded_reading_is_restored_once(old):
    _put(old, "Alt/Bank/Auszug.pdf", _statement())
    store.scan(old.conn, old.root)
    old.conn.execute("UPDATE item SET read_here = 2")
    _read(old)
    gone = _row(old, "Alt/Bank/Auszug.pdf")
    # the state before the fix: the reading sits on a gone row, a filed row of the same bytes has none
    old.conn.execute("UPDATE item SET state = 'gone', path = NULL WHERE id = ?", (gone["id"],))
    old.conn.execute("INSERT INTO item (sha256, path, filename, mime, size, mtime, state, via, added_by, added_at) "
                     "VALUES (?, 'Alt/Bank/Drei.pdf', 'Drei.pdf', 'application/pdf', 1, 1, 'filed', 'existing', "
                     "'tree', 1)", (gone["sha256"],))
    stranded = _row(old, "Alt/Bank/Drei.pdf")
    old.conn.execute("INSERT INTO vector (item_id, model, dim, data) VALUES (?, 'm', 1, x'00000000')", (stranded["id"],))
    assert stranded["kind"] is None
    assert store.restore_readings(old.conn) == 1
    s = store.item(old.conn, stranded["id"])
    assert (s["kind"], s["counterparty"], s["summary"]) == (gone["kind"], gone["counterparty"], gone["summary"])
    assert s["text"] == gone["text"]
    assert not old.conn.execute("SELECT 1 FROM vector WHERE item_id = ?", (s["id"],)).fetchone()
    assert _history(old, s["id"])[-1] == ("auto", "reading restored")
    assert store.item(old.conn, gone["id"])["state"] == "gone"
    assert store.restore_readings(old.conn) == 0   # once


def test_read_on_request_learns_nothing_and_keeps_the_name(old):
    _put(old, "Alt/Bank/Auszug.pdf", _statement())
    _put(old, "Alt/Bank/Brief.pdf", _statement("b"))
    store.scan(old.conn, old.root)
    old.conn.execute("UPDATE item SET read_here = 2 WHERE path = 'Alt/Bank/Auszug.pdf'")
    i = _row(old, "Alt/Bank/Auszug.pdf")
    old.conn.execute("INSERT INTO vector (item_id, model, dim, data) VALUES (?, 'm', 1, x'00000000')", (i["id"],))
    assert _read(old) == 1
    i = _row(old, "Alt/Bank/Auszug.pdf")
    assert (i["kind"], i["read_here"], i["filename"]) == ("statement", 0, "Auszug.pdf")
    assert _history(old, i["id"])[-1] == ("auto", "read on request")
    assert not old.conn.execute("SELECT 1 FROM example").fetchone()
    assert not old.conn.execute("SELECT 1 FROM vector WHERE item_id = ?", (i["id"],)).fetchone()
    assert _row(old, "Alt/Bank/Brief.pdf")["kind"] is None   # not asked for, not read


def test_read_folders_says_what_waits_and_what_is_queued(old):
    _put(old, "Alt/Bank/Auszug.pdf", _statement())
    _put(old, "Alt/Bank/Jahr/Auszug 2.pdf", _statement("2"))
    _put(old, "Alt/Haus/Zaehler.pdf", _statement("3"))
    _put(old, "Lose.pdf", _statement("4"))
    store.scan(old.conn, old.root)
    old.conn.execute("UPDATE item SET kind = 'letter' WHERE path = 'Alt/Haus/Zaehler.pdf'")
    node = next(n for n in old.get("/api/menu", headers=GOV).json()["children"] if n["id"] == "read")
    assert node["kind"] == "facts" and "actions" not in node      # the tree alone chooses (no list)
    facts = lambda: old.get("/api/menu/read", headers=GOV).json()["values"]
    assert facts() == {"folders": "3", "unread": "3", "queued": "0"}   # Alt, Alt/Bank, Alt/Bank/Jahr; Lose.pdf too
    assert old.post("/api/menu/read-folders", headers=GOV, json={"folders": ["Alt/Bank"]}).status_code == 200
    assert facts()["queued"] == "1"
    assert _read(old) == 1
    assert old.get("/api/menu/read", headers={**auth("anna"), "Content-Type": "application/json"}).status_code == 403


def test_read_all_and_stop_all_queue_every_folder(old):
    old.conn.execute("DROP TABLE settings")   # gone in a live archive once HMC holds the values
    _put(old, "Alt/Bank/Auszug.pdf", _statement())
    _put(old, "Alt/Haus/Zaehler.pdf", _statement("3"))
    _put(old, "Neu/Post/Brief.pdf", _statement("4"))
    store.scan(old.conn, old.root)
    node = next(n for n in old.get("/api/menu", headers=GOV).json()["children"] if n["id"] == "read")
    assert [(c["id"], c["path"], "confirm" in c) for c in node["commands"]] == [
        ("choose", "api/menu/read-folders", False),
        ("read-all", "api/menu/read-all", False), ("stop-all", "api/menu/stop-all", False)]
    queued = lambda: old.conn.execute("SELECT count(*) FROM item WHERE read_here = 2").fetchone()[0]
    r = old.post("/api/menu/read-all", headers=GOV, json={})
    assert r.status_code == 200 and r.json()["message"] == "3 files queued to be read."
    assert queued() == 3
    bar = lambda: [w for w in old.get("/api/hm/work", headers=auth("anna")).json()["work"] if w["label"] == "Reading chosen folders"]
    assert bar() == [{"label": "Reading chosen folders", "done": 0, "total": 3, "href": "/_hmc/routing/activity"}]
    old.conn.execute("UPDATE item SET read_here = 0 WHERE path = 'Alt/Bank/Auszug.pdf'")   # one read
    assert bar()[0]["done"] == 1
    r = old.post("/api/menu/stop-all", headers=GOV, json={})
    assert r.json()["message"] == "2 files taken off the queue." and queued() == 0
    assert bar() == []
    assert old.post("/api/menu/read-all", headers={**auth("anna"), "Content-Type": "application/json"},
                    json={}).status_code == 403


def test_read_offers_the_whole_tree_with_its_files_and_reads_what_is_ticked(old):
    _put(old, "Alt/Bank/Jahr/Monat/Auszug.pdf", _statement())
    _put(old, "Alt/Bank/Jahr/Monat/Auszug 2.pdf", _statement("2"))
    _put(old, "Alt/Haus/Zaehler.pdf", _statement("3"))
    store.scan(old.conn, old.root)
    old.conn.execute("UPDATE item SET kind = 'letter' WHERE path = 'Alt/Haus/Zaehler.pdf'")   # read before
    node = next(n for n in old.get("/api/menu", headers=GOV).json()["children"] if n["id"] == "read")
    cmd = node["commands"][0]
    assert (cmd["label"]["en"], cmd["open"]) == ("Read", True)    # drawn open, Read all and Stop all beside it
    tree = cmd["form"][0]
    assert tree["type"] == "set" and tree["tree"] is True
    # every folder and every file, read or not
    assert tree["choices"] == ["Alt", "Alt/Bank", "Alt/Bank/Jahr", "Alt/Bank/Jahr/Monat",
                               "Alt/Bank/Jahr/Monat/Auszug 2.pdf", "Alt/Bank/Jahr/Monat/Auszug.pdf",
                               "Alt/Haus", "Alt/Haus/Zaehler.pdf"]
    labels = tree["choices_labels"]
    assert labels["Alt"] == "Alt (3, 2 to read)" and labels["Alt/Haus"] == "Haus (1)"
    assert labels["Alt/Haus/Zaehler.pdf"] == "Zaehler.pdf · letter" and labels["Alt/Bank/Jahr/Monat/Auszug.pdf"] == "Auszug.pdf · to read"
    queued = lambda: old.conn.execute("SELECT count(*) FROM item WHERE read_here = 2").fetchone()[0]
    # a folder's tick is its own files (contract 2.17): Bank holds none, Monat two
    r = old.post("/api/menu/read-folders", headers=GOV, json={"folders": ["Alt/Bank"]})
    assert r.status_code == 200 and r.json()["message"] == "0 files from 1 ticks queued to be read." and queued() == 0
    r = old.post("/api/menu/read-folders", headers=GOV, json={"folders": ["Alt/Bank/Jahr/Monat", "Alt/Haus"]})
    assert r.json()["message"] == "3 files from 2 ticks queued to be read." and queued() == 3
    assert old.post("/api/menu/stop-all", headers=GOV, json={}).status_code == 200 and queued() == 0
    # one file, read before: read again, its reading replaced
    r = old.post("/api/menu/read-folders", headers=GOV, json={"folders": ["Alt/Haus/Zaehler.pdf"]})
    assert r.json()["message"] == "1 files from 1 ticks queued to be read." and queued() == 1
    tree = next(n for n in old.get("/api/menu", headers=GOV).json()["children"] if n["id"] == "read")["commands"][0]["form"][0]
    assert tree["choices_labels"]["Alt/Haus/Zaehler.pdf"] == "Zaehler.pdf · queued"
    assert old.get("/api/menu/read", headers=GOV).json()["values"]["queued"] == "1"
    assert _read(old) == 1 and _row(old, "Alt/Haus/Zaehler.pdf")["kind"] == "statement"
    assert old.post("/api/menu/read-folders", headers=GOV, json={"folders": ["Nowhere"]}).status_code == 400
    assert old.post("/api/menu/read-folders", headers=GOV, json={"folders": []}).status_code == 400
    assert queued() == 0
