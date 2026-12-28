"""docs/architecture.md, "Layout and migration": a fresh archive gets the layout, folders renamed or made by hand
are followed, and an old tree moves into a layout beside it and is zipped away at the person's finish."""
import os
import zipfile
from pathlib import Path

import pytest
from conftest import auth, household

import fake
from hmarchivist import layout, menu, migrate, models, refile, runtime, store, worker

A = auth("anna")
BOSS = {**auth("boss"), "Content-Type": "application/json"}


def _model_on(c, monkeypatch):
    monkeypatch.setattr(models, "_generate", fake.model)
    runtime.use({"ai_text": {"backend": "ollama", "model": "fake", "endpoint": None}}, household({"anna": "Anna"}))


@pytest.fixture
def fresh(client, monkeypatch):
    _model_on(client, monkeypatch)
    client.root = client.app.state.root
    assert layout.fresh(client.conn, client.root)
    store.scan(client.conn, client.root)
    return client


@pytest.fixture
def old(client, monkeypatch):
    """An invented old tree, plus a statement, a copy of one file and a spreadsheet."""
    _model_on(client, monkeypatch)
    root = client.root = client.app.state.root
    fake.build(root)
    (root / "Finanzen/Bank Musterbank/Auszug.pdf").write_bytes(
        fake.letter("Musterbank", "Kontoauszug Mai", "2025-05-31", "x", kind="statement"))
    first = root / "Finanzen/Bank Musterbank/2026-01-03 Musterbank Kontoauszug Januar.pdf"
    (root / "Wohnen/Kopie.pdf").write_bytes(first.read_bytes())
    (root / "Wohnen/Zaehler.xlsx").write_bytes(b"not a document the reader opens")
    store.scan(client.conn, root)
    return client


def send(c, data: bytes):
    r = c.post("/api/hm/ingest", headers=A, files={"file": ("scan.pdf", data, "application/pdf")})
    assert r.status_code == 201
    while worker.read_one(c.conn, c.root, c.data_dir) is not None:
        pass
    return store.item(c.conn, store.parse_uri(r.json()["from"]["uri"]))


def test_a_fresh_archive_gets_the_layout_and_files_by_template(fresh):
    assert (fresh.root / "Bank" / layout.MARK).read_text().strip() == "bank"
    assert not layout.fresh(fresh.conn, fresh.root)   # once
    # A sender seen once files into the area; the second makes its folder (0.15.0, the 73-Bank folder).
    i = send(fresh, fake.letter("Musterbank", "Kontoauszug", "2026-10-31", "x", kind="statement"))
    assert i["path"] == "Bank/2026-10-31 Musterbank Kontoauszug.pdf"
    i = send(fresh, fake.letter("Musterbank", "Kontoauszug", "2026-11-30", "x", kind="statement"))
    assert i["path"] == "Bank/Musterbank/2026/2026-11-30 Musterbank Kontoauszug.pdf"
    i = send(fresh, fake.letter("Kita Sonnenschein", "Elternbrief", "2026-09-01", "x", person="Anna", kind="kita"))
    assert i["path"].startswith("Children/Anna/Kita/")
    i = send(fresh, fake.letter("Grundschule", "Zeugnis", "2026-07-01", "x", kind="school"))   # whose? unknown
    assert i["path"].startswith("_Inbox/2026/")
    assert not any(".hmarchivist" in f["path"] for f in store.folders(fresh.conn))


def test_a_folder_renamed_by_hand_is_followed(fresh):
    i = send(fresh, fake.letter("Musterbank", "Kontoauszug", "2026-10-31", "x", kind="statement"))
    store.rule_add(fresh.conn, "anna", "Beispielbank", "Bank/Beispielbank")
    os.rename(fresh.root / "Bank", fresh.root / "Konten")
    out = store.scan(fresh.conn, fresh.root)
    assert out["areas_renamed"] == 1 and out["moved"] == 0 and out["gone"] == 0
    assert store.item(fresh.conn, i["id"])["path"].startswith("Konten/")
    assert store.rules(fresh.conn)[0]["folder"] == "Konten/Beispielbank"
    j = send(fresh, fake.letter("Musterbank", "Kontoauszug", "2026-11-30", "x", kind="statement"))
    assert j["path"].startswith("Konten/Musterbank/2026/")


def test_a_folder_made_by_hand_is_an_area_a_kind_can_point_at(fresh):
    (fresh.root / "Car").mkdir()
    store.scan(fresh.conn, fresh.root)
    st = layout.state(fresh.conn)
    assert "car" in {a["id"] for a in st["areas"]}
    form = {f"area.{k}": p["area"] for k, p in st["places"].items()} | {f"sub.{k}": p["sub"] for k, p in st["places"].items()}
    form |= {"area.insurance": "car", "sub.insurance": "{sender}/{year}"}
    layout.set_places(fresh.conn, form)
    i = send(fresh, fake.letter("Beispiel Versicherung", "Beitrag", "2026-01-01", "x", kind="insurance"))
    assert i["path"].startswith("Car/2026-01-01")
    i = send(fresh, fake.letter("Beispiel Versicherung", "Beitrag", "2026-02-01", "x", kind="insurance"))
    assert i["path"].startswith("Car/Beispiel Versicherung/2026/")
    with pytest.raises(Exception):
        layout.set_places(fresh.conn, form | {"sub.tax": "{nope}"})


def test_renaming_and_making_folders_from_the_app(fresh):
    send(fresh, fake.letter("Musterbank", "Kontoauszug", "2026-10-31", "x", kind="statement"))
    r = fresh.post("/files/rename", headers=A, data={"path": "Bank", "name": "Geld"})
    assert r.status_code == 200 and (fresh.root / "Geld" / layout.MARK).is_file()
    assert layout.state(fresh.conn)["places"]["statement"]["area"] == "bank"
    assert any(a["path"] == "Geld" for a in layout.state(fresh.conn)["areas"])
    r = fresh.post("/files/new", headers=A, data={"path": "", "name": "Pets"})
    assert r.status_code == 200 and "pets" in {a["id"] for a in layout.state(fresh.conn)["areas"]}


def test_the_layout_page_renders(fresh):
    r = fresh.get("/rules", headers=A)
    assert r.status_code == 200 and "Bank" in r.text and "{sender}/{year}" in r.text


def test_migration_copies_into_the_layout_and_finish_zips_the_old_tree(old):
    c = old
    with pytest.raises(Exception):
        layout.create(c.conn, c.root, "")   # the archive holds files
    layout.create(c.conn, c.root, "Archiv")
    store.rule_add(c.conn, "anna", "Musterbank", "Finanzen/Bank Musterbank")   # into the old tree: not used
    n = migrate.start(c.conn)["pending"]
    assert n == 7
    with pytest.raises(Exception):
        migrate.finish(c.conn)
    while migrate.step(c.conn, c.root) is not None:
        pass
    k = migrate.counts(c.conn)
    assert k["pending"] == 0 and k["duplicate"] == 1 and k["kept"] == 1 and k["copied"] == 5
    st = {m["src"]: m for m in migrate.recent(c.conn, limit=50)}
    # The only Musterbank letter the fake model reads a sender from: seen once, it files into the area
    # (0.15.0); the migration mapper (Part 4) places by its old folder instead.
    assert st["Finanzen/Bank Musterbank/Auszug.pdf"]["dst"] == "Archiv/Bank/2025-05-31 Musterbank Kontoauszug Mai.pdf"
    assert st["Wohnen/Zaehler.xlsx"]["dst"] == "Archiv/_Inbox/From old folders/Wohnen/Zaehler.xlsx"
    assert (c.root / "Finanzen/Bank Musterbank/Auszug.pdf").is_file()   # the old file stays until finish
    listed = c.get("/api/items?limit=100", headers=A).json()["items"]
    assert all(i["path"].startswith("Archiv/") for i in listed) and len(listed) == 6
    assert c.get("/rules", headers=A).status_code == 200

    migrate.finish(c.conn)
    assert migrate.run_finish(c.conn, c.root, c.data_dir)
    j = migrate.job(c.conn)
    assert j["state"] == "finished", j["error"]
    with zipfile.ZipFile(c.data_dir / "exports" / j["zip"]) as z:
        names = z.namelist()
    assert j["zip_files"] == len(names) == 8 and "Wohnen/Zaehler.xlsx" in names
    assert not (c.root / "Finanzen").exists() and (c.root / ".sync" / "ID").is_file()
    assert layout.root(c.conn) == "" and not (c.root / "Archiv").exists()
    assert (c.root / "Bank/2025-05-31 Musterbank Kontoauszug Mai.pdf").is_file()
    out = store.scan(c.conn, c.root)
    assert out["added"] == 0 and out["gone"] == 0
    assert all((c.root / i["path"]).is_file() for i in c.get("/api/items?limit=100", headers=A).json()["items"])


def test_a_folder_the_app_cannot_write_stops_finish_before_the_zip(old, monkeypatch):
    c = old
    layout.create(c.conn, c.root, "Archiv")
    migrate.start(c.conn)
    while migrate.step(c.conn, c.root) is not None:
        pass
    stuck = c.root / "Wohnen"
    real = os.access
    monkeypatch.setattr(migrate.os, "access", lambda p, m: Path(p) != stuck and real(p, m))
    migrate.finish(c.conn)
    assert migrate.run_finish(c.conn, c.root, c.data_dir)
    j = migrate.job(c.conn)
    assert j["state"] == "failed" and "Wohnen" in j["error"] and "nothing was zipped" in j["error"]
    assert not list(migrate.exports(c.data_dir).iterdir())
    assert (c.root / "Finanzen").is_dir() and stuck.is_dir() and layout.root(c.conn) == "Archiv"
    monkeypatch.setattr(migrate.os, "access", real)
    migrate.finish(c.conn)
    assert menu.finish_words(migrate.job(c.conn)) == "finishing: waiting for the worker"
    assert migrate.run_finish(c.conn, c.root, c.data_dir)
    j = migrate.job(c.conn)
    assert j["state"] == "finished" and j["phase"] == "removing" and j["steps"] >= 2


def test_a_model_that_is_down_leaves_the_file_waiting(old, monkeypatch):
    c = old
    layout.create(c.conn, c.root, "Archiv")
    migrate.start(c.conn)

    def down(*a, **k):
        raise models.Unavailable("fake model did not answer")
    monkeypatch.setattr(models, "_generate", down)
    iid = migrate.step(c.conn, c.root)
    assert iid and c.conn.execute("SELECT state FROM migration WHERE item_id = ?", (iid,)).fetchone()[0] == "pending"
    assert migrate.step(c.conn, c.root) != iid   # the next one, not the same again at once


def test_a_new_top_folder_is_on_the_board_and_renames(fresh):
    (fresh.root / "Car").mkdir()
    store.scan(fresh.conn, fresh.root)
    page = fresh.get("/ops", headers=A).text
    assert 'data-node="f:car|"' in page and 'data-path="Car"' in page
    r = fresh.post("/files/rename", headers=A, data={"path": "Car", "name": "Vehicle"})
    assert "Folder renamed" in r.text and 'data-path="Vehicle"' in r.text


def test_removing_a_folder_moves_its_rules_and_kinds(fresh):
    (fresh.root / "Car").mkdir()
    store.scan(fresh.conn, fresh.root)
    store.rule_add(fresh.conn, "anna", "Beispiel Werkstatt", "Car")
    form = {f"area.{k}": (p["area"] or "") for k, p in layout.state(fresh.conn)["places"].items()}
    layout.set_places(fresh.conn, form | {"area.insurance": "car"})
    r = fresh.post("/files/remove", headers=A, data={"path": "Car", "to": "Purchases"})
    assert r.status_code == 200 and not (fresh.root / "Car").exists()
    assert store.rule_for(fresh.conn, "Beispiel Werkstatt")["folder"] == "Purchases"
    assert layout.state(fresh.conn)["places"]["insurance"]["area"] == "purchases"
    assert "car" not in {a["id"] for a in layout.state(fresh.conn)["areas"]}


def test_a_folder_with_documents_or_the_unsorted_one_is_not_removed(fresh):
    send(fresh, fake.letter("Musterbank", "Kontoauszug", "2026-10-31", "x", kind="statement"))
    fresh.post("/files/remove", headers=A, data={"path": "Bank", "to": ""})
    assert (fresh.root / "Bank").is_dir()
    u = layout.unsorted(fresh.conn)
    assert not layout.removable(fresh.conn, u) and not layout.removable(fresh.conn, "")
    (fresh.root / "Empty").mkdir()
    store.rule_add(fresh.conn, "anna", "Niemand", "Empty")
    fresh.post("/files/remove", headers=A, data={"path": "Empty", "to": ""})   # no choice made
    assert (fresh.root / "Empty").is_dir()
    fresh.post("/files/remove", headers=A, data={"path": "Empty", "to": "-"})
    assert not (fresh.root / "Empty").exists() and store.rule_for(fresh.conn, "Niemand") is None


def test_filing_again_proposes_the_moves_and_moves_only_the_ticked_ones(fresh):
    bill = send(fresh, fake.letter("Beispiel Werkstatt", "Rechnung Inspektion", "2026-10-02", "x", kind="invoice"))
    other = send(fresh, fake.letter("Beispiel Werkstatt", "Rechnung Reifen", "2026-10-09", "x", kind="invoice"))
    mine = send(fresh, fake.letter("Beispiel Werkstatt", "Rechnung Bremsen", "2026-10-12", "x", kind="invoice"))
    assert bill["path"].startswith("Purchases/2026/")
    store.move(fresh.conn, fresh.root, "anna", mine["id"], "Purchases")   # a person placed it: it stays
    (fresh.root / "Car").mkdir()
    store.scan(fresh.conn, fresh.root)
    store.rule_add(fresh.conn, "anna", "Beispiel Werkstatt", "Car")
    gov = {**auth("hmc"), "X-HM-Actor": "boss"}   # HMC's menu (menu.py, HMC#557)
    r = fresh.post("/api/menu/refile/check", headers=gov, json={})
    assert "2 documents would move" in r.json()["message"]
    listed = fresh.get("/api/menu/refile", headers=gov).json()["items"]
    assert {int(m["id"]) for m in listed} == {bill["id"], other["id"]}
    r = fresh.post(f"/api/menu/refile/{bill['id']}/move", headers=gov, json={})
    assert r.json()["message"] == "1 documents moved."
    moved = store.item(fresh.conn, bill["id"])
    assert moved["path"].startswith("Car/") and (fresh.root / moved["path"]).is_file()
    assert store.item(fresh.conn, other["id"])["path"] == other["path"]
    assert store.item(fresh.conn, mine["id"])["path"].startswith("Purchases/")
    assert [m["item"] for m in refile.proposed(fresh.conn)] == [other["id"]]   # the other one stays proposed
    assert fresh.conn.execute("SELECT actor FROM history WHERE item_id = ? AND what = 'filed again'",
                              (bill["id"],)).fetchone()[0] == "boss"           # X-HM-Actor, written as who did it
    assert fresh.post("/api/menu/refile/discard", headers=gov, json={}).status_code == 200
    assert refile.proposed(fresh.conn) == []
    assert fresh.post("/api/menu/refile/check", headers=gov, json={}).json()["message"].startswith("1 documents")
    assert fresh.post("/api/menu/refile/all", headers=gov, json={}).json()["message"] == "1 documents moved."
