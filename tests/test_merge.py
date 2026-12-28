"""Merging folders: "merge folders by simply pulling one folder over another in
the target layout ... propose a name and possibility to change. Same functionality in File explorer"."""
import pytest
from conftest import auth

import fake
from hmarchivist import errors, layout, migrate, notes, store
from test_layout import old  # noqa: F401
from test_pages import no_inline

BOSS = auth("boss")


def _files(c, *paths):
    for p in paths:
        f = c.root / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(fake.letter("Stadtwerke Musterstadt", f.stem, "2024-01-01", "x", kind="contract"))
    store.scan(c.conn, c.root)


def test_a_folder_merges_into_another_and_takes_the_new_name(old):  # noqa: F811
    c = old
    layout.create(c.conn, c.root, "Archiv")
    _files(c, "Archiv/Apartment/Garage/Vertrag.pdf", "Archiv/Apartment/Garage/2024/Rechnung.pdf",
           "Archiv/Apartment/Keller/Vertrag.pdf")
    store.rule_add(c.conn, "boss", "Stadtwerke Musterstadt", "Archiv/Apartment/Garage")
    new = layout.merge(c.conn, c.root, "Archiv/Apartment/Garage", "Archiv/Apartment/Keller", "Nebenraeume")
    assert new == "Archiv/Apartment/Nebenraeume"
    assert not (c.root / "Archiv/Apartment/Garage").exists()
    held = sorted(str(p.relative_to(c.root)) for p in (c.root / new).rglob("*.pdf"))
    assert held == [f"{new}/2024/Rechnung.pdf", f"{new}/Vertrag 2.pdf", f"{new}/Vertrag.pdf"]   # a clash numbered
    paths = {r["path"] for r in c.conn.execute("SELECT path FROM item WHERE path LIKE 'Archiv/Apartment/%'")}
    assert paths == set(held)
    assert [r["folder"] for r in c.conn.execute("SELECT folder FROM rule WHERE counterparty LIKE 'Stadtwerke%'")] == [new]
    assert not c.conn.execute("SELECT 1 FROM folder WHERE path LIKE 'Archiv/Apartment/Garage%'").fetchone()
    assert store.items(c.conn, "Nebenraeume", None, None, None, None, 10)   # the index carries the new path


def test_an_area_merged_away_hands_over_its_kinds_and_mapping(old):  # noqa: F811
    c = old
    layout.create(c.conn, c.root, "Archiv")
    migrate.start(c.conn)
    migrate.set_map(c.conn, {"map.Finanzen": ["bank", "bank/Konto"], "map.Wohnen": "apartment"}, "boss")
    kinds = [r["kind"] for r in c.conn.execute("SELECT kind FROM place WHERE area = 'bank'")]
    assert kinds
    new = migrate.merge(c.conn, c.root, "bank", "apartment", "")   # the planned sub folder is made first
    assert new == "Archiv/Apartment" and not (c.root / "Archiv/Bank").exists()
    assert not c.conn.execute("SELECT 1 FROM area WHERE id = 'bank'").fetchone()
    assert set(kinds) <= {r["kind"] for r in c.conn.execute("SELECT kind FROM place WHERE area = 'apartment'")}
    got = {t["top"]: t["targets"] for t in migrate.tops(c.conn)}
    assert got["Finanzen"] == [("apartment", ""), ("apartment", "Konto")]
    # Into a sub folder of another area: the targets go below it.
    migrate.set_map(c.conn, {"map.Gesundheit": "health"}, "boss")
    migrate.merge(c.conn, c.root, "health", "work/Gesundheit", "")
    assert {t["top"]: t["targets"] for t in migrate.tops(c.conn)}["Gesundheit"] == [("work", "Gesundheit")]


def test_merging_refuses_what_must_stay(old):  # noqa: F811
    c = old
    layout.create(c.conn, c.root, "Archiv")
    (c.root / "Archiv/Apartment/Garage").mkdir()
    for src, dst in (("Archiv", "Wohnen"), ("Archiv/Apartment", "Archiv/Apartment/Garage"),
                     ("Archiv/Apartment/Garage", "Archiv/Apartment"), ("Archiv/Apartment", "Archiv/Apartment")):
        with pytest.raises(errors.Invalid):
            layout.merge(c.conn, c.root, src, dst)
    with pytest.raises(errors.NotFound):
        layout.merge(c.conn, c.root, "Archiv/Apartment/Garage", "Archiv/Nowhere")


def test_the_explorer_and_the_mapper_merge(old):  # noqa: F811
    c = old
    layout.create(c.conn, c.root, "Archiv")
    _files(c, "Archiv/Apartment/Garage/Vertrag.pdf")
    (c.root / "Archiv/Apartment/Keller").mkdir()
    store.scan(c.conn, c.root)
    page = c.get("/ops", headers=BOSS).text
    assert 'data-path="Archiv/Apartment/Garage"' in page and 'class="grip"' in page
    no_inline(page)
    r = c.post("/files/merge", headers=BOSS, data={"path": "Archiv/Apartment/Garage", "into": "Archiv/Apartment/Keller",
                                                  "name": "Keller"})
    assert r.status_code == 200 and "Folders merged" in r.text
    assert (c.root / "Archiv/Apartment/Keller/Vertrag.pdf").is_file()
    assert c.conn.execute("SELECT state FROM folder_note WHERE path = 'Archiv/Apartment/Keller'").fetchone()[0] == "wanted" \
        or not notes.eligible(c.conn, "Archiv/Apartment/Keller")
    r = c.post("/files/merge", headers=BOSS, data={"path": "Archiv/Apartment/Keller", "into": "Archiv/Apartment"})
    assert "Not merged" in r.text
    migrate.start(c.conn)
    migrate.set_map(c.conn, {"map.Wohnen": "travel"}, "boss")
    assert migrate.merge(c.conn, c.root, "travel", "apartment", "Home") == "Archiv/Home"
    assert {t["top"]: t["targets"] for t in migrate.tops(c.conn)}["Wohnen"] == [("apartment", "")]
    assert (c.root / "Archiv/Home/Keller/Vertrag.pdf").is_file()
