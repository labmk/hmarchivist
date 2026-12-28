"""Operations (docs/user.md, "Operations"): the board's backend. Old data → Kind enriches every
copy with a kind, the loose files of an old folder map on their own, a kind's place is learned from
moves (yellow) until a person keeps it, and a migration can be stopped, reset or its layout destroyed."""
import pytest
from conftest import auth

import fake
from hmarchivist import board, errors, layout, migrate, store
from test_layout import fresh, old  # noqa: F401
from test_mapper import _run

BOSS = auth("boss")


def _dst(c):
    return {m["src"]: m for m in migrate.recent(c.conn, limit=100)}


def _kind_of_copy(c, src):
    m = _dst(c)[src]
    return c.conn.execute("SELECT kind FROM item WHERE id = ?", (m["new_id"],)).fetchone()[0]


def test_an_old_folder_copied_straight_still_gets_a_kind(old):  # noqa: F811
    """"the data is getting enriched by a kind attribute on the way then. This way
    we keep speed when subfolders go to subfolders still keeping categorization of all data"."""
    c = old
    (c.root / "Wohnen/Stadtwerke Musterstadt/2024").mkdir(parents=True)
    (c.root / "Wohnen/Stadtwerke Musterstadt/2024/Abschlag.pdf").write_bytes(
        fake.letter("Stadtwerke Musterstadt", "Abschlag", "2024-01-01", "x", kind="invoice"))
    store.scan(c.conn, c.root)
    layout.create(c.conn, c.root, "Archiv")
    migrate.start(c.conn)
    migrate.link(c.conn, "Wohnen/Stadtwerke Musterstadt", "apartment/Strom", "boss", True)
    migrate.set_kind(c.conn, "Wohnen/Stadtwerke Musterstadt", "contract", "boss")
    # Gesundheit goes straight to Health: its kind is the one Health holds (medical).
    migrate.link(c.conn, "Gesundheit/Praxis Beispiel", "health/Praxis", "boss", True)
    _run(c)
    d = _dst(c)
    assert d["Wohnen/Stadtwerke Musterstadt/2024/Abschlag.pdf"]["dst"] == "Archiv/Apartment/Strom/2024/Abschlag.pdf"
    assert _kind_of_copy(c, "Wohnen/Stadtwerke Musterstadt/2024/Abschlag.pdf") == "contract"   # not read: said
    praxis = next(s for s in d if s.startswith("Gesundheit/Praxis Beispiel/"))
    assert d[praxis]["state"] == "kept" and _kind_of_copy(c, praxis) == "medical"
    assert layout.kind_of(c.conn, "Archiv/Work/Anna") is None   # payslip and employment both: not one


def test_old_data_to_a_kind_overrides_what_the_model_read(old):  # noqa: F811
    c = old
    (c.root / "Wohnen/Brief.pdf").write_bytes(fake.letter("Hausverwaltung Beispiel", "Brief", "2024-02-01", "x",
                                                          kind="letter"))
    store.scan(c.conn, c.root)
    layout.create(c.conn, c.root, "Archiv")
    migrate.start(c.conn)
    migrate.set_kind(c.conn, "Wohnen", "housing", "boss")
    _run(c)
    assert _kind_of_copy(c, "Wohnen/Brief.pdf") == "housing"
    assert _dst(c)["Wohnen/Brief.pdf"]["dst"].startswith("Archiv/Apartment/")   # housing's template: Apartment/{sender}
    with pytest.raises(errors.Invalid):
        migrate.set_kind(c.conn, "Wohnen", "recipe", "boss")
    with pytest.raises(errors.Invalid):
        migrate.set_kind(c.conn, "Nowhere", "contract", "boss")


def test_the_loose_files_of_an_old_folder_map_on_their_own(old):  # noqa: F811
    c = old
    layout.create(c.conn, c.root, "Archiv")
    migrate.start(c.conn)
    fin = next(t for t in migrate.tops(c.conn) if t["top"] == "Finanzen")
    assert "Finanzen" + migrate.LOOSE in migrate.keys(c.conn) or fin["loose"] == 0
    wohnen = next(t for t in migrate.tops(c.conn) if t["top"] == "Wohnen")
    assert wohnen["loose"] >= 2 and "Wohnen" + migrate.LOOSE in migrate.keys(c.conn)
    migrate.link(c.conn, "Wohnen" + migrate.LOOSE, "apartment/Lose", "boss", True)
    _run(c)
    d = _dst(c)
    assert d["Wohnen/Zaehler.xlsx"]["dst"] == "Archiv/Apartment/Lose/Zaehler.xlsx"
    assert not any(m["dst"] and m["dst"].startswith("Archiv/Apartment/Lose/") and m["src"].count("/") > 1
                   for m in d.values())   # files in its sub folders are not loose


def test_a_place_is_learned_from_moves_and_kept_by_a_person(fresh):  # noqa: F811
    from test_layout import send
    conn = fresh.conn
    layout.unlink_kind(conn, "letter")
    a = send(fresh, fake.letter("Beispiel Verein", "Einladung", "2026-01-01", "x", kind="letter"))
    b = send(fresh, fake.letter("Anderer Verein", "Rundbrief", "2026-02-01", "x", kind="letter"))
    (fresh.root / "Apartment/Post").mkdir(parents=True)
    store.move(conn, fresh.root, "anna", a["id"], "Apartment/Post")
    assert not conn.execute("SELECT 1 FROM place WHERE kind = 'letter'").fetchone()   # one move is not enough
    store.move(conn, fresh.root, "anna", b["id"], "Apartment/Post")
    p = conn.execute("SELECT area, sub, by FROM place WHERE kind = 'letter'").fetchone()
    assert tuple(p) == ("apartment", "Post", "learned")
    page = fresh.get("/ops", headers=BOSS).text
    assert 'class="node rb-node kind learned"' in page and ">Keep</button>" in page
    assert {"from": "k:letter", "to": "f:apartment|Post", "tone": "learned"} in board.build(conn)["links"]
    fresh.post("/ops/link", headers=BOSS, data={"keep": "letter"})
    assert conn.execute("SELECT by FROM place WHERE kind = 'letter'").fetchone()[0] == "person"
    # A person's place is never learned over.
    c2 = send(fresh, fake.letter("Dritter Verein", "Brief", "2026-03-01", "x", kind="letter"))
    d2 = send(fresh, fake.letter("Vierter Verein", "Brief", "2026-03-02", "x", kind="letter"))
    for i in (c2, d2):
        store.move(conn, fresh.root, "anna", i["id"], "Bank")
    assert tuple(conn.execute("SELECT area, sub FROM place WHERE kind = 'letter'").fetchone()) == ("apartment", "Post")


def test_stop_reset_and_destroy(old):  # noqa: F811
    c = old
    layout.create(c.conn, c.root, "Archiv")
    migrate.start(c.conn)
    migrate.link(c.conn, "Wohnen", "apartment", "boss", True)
    for _ in range(3):
        migrate.step(c.conn, c.root)
    copies = [r[0] for r in c.conn.execute("SELECT dst FROM migration WHERE dst IS NOT NULL AND state != 'duplicate'")]
    assert copies and all((c.root / p).is_file() for p in copies)
    with pytest.raises(errors.Invalid):   # running: stop first
        migrate.reset(c.conn, c.root, c.app.state.data_dir)
    gov = {**auth("hmc"), "X-HM-Actor": "boss"}   # HMC's menu (menu.py, HMC#557)
    steps = lambda: [x["id"] for x in next(n for n in c.get("/api/menu", headers=gov).json()["children"]
                                           if n["id"] == "migration")["commands"]]
    assert steps() == ["pause", "stop"]
    r = c.post("/api/menu/migration/stop", headers=gov, json={})
    assert r.json()["message"].startswith("Migration stopped")
    assert steps() == ["start", "reset", "destroy", "restart"]
    assert migrate.job(c.conn)["state"] == "stopped" and migrate.step(c.conn, c.root) is None
    r = c.post("/api/menu/migration/reset", headers=gov, json={})
    assert r.json()["message"].startswith("Migration reset")
    assert not any((c.root / p).exists() for p in copies)
    assert list((c.app.state.data_dir / "trash").glob("*/" + copies[0]))   # in the app's trash
    assert migrate.job(c.conn) is None and migrate.counts(c.conn)["total"] == 0
    assert (c.root / "Wohnen/Kopie.pdf").is_file()   # the old files are as they were
    assert c.conn.execute("SELECT 1 FROM migration_map WHERE top = 'Wohnen'").fetchone()   # the links stay
    # Destroy: a document that came in since is not a copy and moves to the unsorted folder.
    (c.root / "Archiv/Bank/Neu.pdf").write_bytes(fake.letter("Musterbank", "Neu", "2026-11-01", "x", kind="letter"))
    store.scan(c.conn, c.root)
    r = c.post("/api/menu/migration/destroy", headers=gov, json={})
    assert "New layout destroyed" in r.json()["message"] and "1 new documents moved" in r.json()["message"]
    assert not (c.root / "Archiv").exists() and layout.root(c.conn) is None
    assert (c.root / "_Inbox/Bank/Neu.pdf").is_file()
    assert steps() == ["propose", "layout"]   # Propose layout or Make the new layout, again
    assert "Old data" not in c.get("/ops", headers=BOSS).text
    assert not c.conn.execute("SELECT 1 FROM migration_map").fetchone()


def test_the_details_of_a_folder(old):  # noqa: F811
    c = old
    d = c.get("/ops/details", params={"path": "Finanzen"}, headers=BOSS).json()
    assert d["name"] == "Finanzen" and d["files"] >= 2 and d["folders"] >= 1 and d["created"] and d["modified"]
    assert c.get("/ops/details", params={"path": "../x"}, headers=BOSS).status_code == 400
    assert c.get("/ops/details", params={"path": "Nowhere"}, headers=BOSS).status_code == 404


def test_the_board_orders_folders_by_their_kinds(fresh):  # noqa: F811
    bd = board.build(fresh.conn)
    assert bd["kinds"] == sorted(bd["kinds"])
    names = [a["name"] for a in bd["areas"]]
    # Each folder near its kinds: authority, booking (Travel) come first, statement (Bank) late.
    assert names.index("Authorities") < names.index("Travel") < names.index("Bank")
    tpl = {t["sub"] for a in bd["areas"] for t in a["templates"]}
    assert "{sender}/{year}" in tpl and "{person}/School/{year}" in tpl


def test_a_filed_kind_reaches_its_app_from_the_folder(fresh):  # noqa: F811
    """A routed kind with a folder draws Folder -> App, one wire per folder and app; removing that wire
    stops every kind there going to the app. A kind with no folder keeps its own wire and is framed red."""
    conn = fresh.conn
    store.set_route(conn, "statement", "hmfin")
    p = conn.execute("SELECT area, sub FROM place WHERE kind = 'statement'").fetchone()
    folder = f"f:{p['area']}|{p['sub']}"
    links = board.build(conn)["links"]
    assert {"from": folder, "to": "a:hmfin", "tone": "trying"} in links
    assert not [l for l in links if l["from"] == "k:statement" and l["to"].startswith("a:")]
    layout.unlink_kind(conn, "letter")
    store.set_route(conn, "letter", "hmfin")
    assert {"from": "k:letter", "to": "a:hmfin", "tone": "trying"} in board.build(conn)["links"]
    page = fresh.get("/ops", headers=BOSS).text
    assert 'rb-node kind rb-warn" data-node="k:letter"' in page and 'rb-warn" data-node="k:statement"' not in page
    assert 'data-filter="Filter"' in page
    fresh.post("/ops/link", headers=BOSS, data={"from": folder, "to": "a:hmfin", "on": "0"})
    assert store.routes(conn) == {"letter": "hmfin"}
