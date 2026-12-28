"""docs/architecture.md, "Layout and migration": the migration mapper. An old top folder pointed at an area sends
its files there, by the kind's template when the kind lives there, else into its old sub folders."""

import pytest
from conftest import auth

import fake
from hmarchivist import errors, layout, migrate, store
from test_layout import old  # noqa: F401
from test_pages import no_inline

BOSS = auth("boss")


def _run(c):
    while migrate.step(c.conn, c.root) is not None:
        pass


def test_a_mapped_old_folder_goes_to_its_area(old):  # noqa: F811
    c = old
    (c.root / "Wohnen/Stadtwerke Musterstadt/Vertrag.pdf").write_bytes(
        fake.letter("Stadtwerke Musterstadt", "Vertrag", "2024-01-01", "x", kind="contract"))
    (c.root / "Finanzen/Bank Musterbank/Brief.pdf").write_bytes(
        fake.letter("Musterbank", "Brief", "2024-02-01", "x", kind="letter"))
    store.scan(c.conn, c.root)
    layout.create(c.conn, c.root, "Archiv")
    migrate.start(c.conn)
    assert {t["top"] for t in migrate.tops(c.conn)} == {"Finanzen", "Gesundheit", "Wohnen"}
    assert migrate.set_map(c.conn, {"map.Wohnen": "apartment", "map.Finanzen": "bank", "map.Gesundheit": ""}, "boss") == 2
    _run(c)
    dst = {m["src"]: m["dst"] for m in migrate.recent(c.conn, limit=50)}
    # The kind lives in the mapped area: its template, here {sender}, decides below it (seen once: the area).
    assert dst["Wohnen/Stadtwerke Musterstadt/Vertrag.pdf"].startswith("Archiv/Apartment/")
    # Another kind, or none read: the old sub folders below the top one.
    assert dst["Finanzen/Bank Musterbank/Brief.pdf"].startswith("Archiv/Bank/Bank Musterbank/")
    assert dst["Wohnen/Zaehler.xlsx"] == "Archiv/Apartment/Zaehler.xlsx"
    # Unmapped: placed per document as before.
    assert not dst["Gesundheit/Praxis Beispiel/2026-03-04 Praxis Beispiel Rechnung (Anna).pdf"].startswith("Archiv/Health/Praxis")
    ex = {r["folder"] for r in c.conn.execute("SELECT folder FROM example WHERE source = 'migration'")}
    assert "Archiv/Apartment" in ex and "Archiv/Bank/Bank Musterbank" in ex


def test_the_board_renders_old_data_and_saves_without_javascript(old):  # noqa: F811
    c = old
    layout.create(c.conn, c.root, "Archiv")
    migrate.start(c.conn)
    page = c.get("/ops", headers=BOSS).text
    assert "Old data" in page and 'name="omap.Wohnen"' in page and 'name="okind.Wohnen"' in page
    assert 'data-node="f:apartment|"' in page
    no_inline(page)
    r = c.post("/ops/save", headers=BOSS, data={"omap.Wohnen": "Apartment", "okind.Wohnen": "contract",
                                                "omap.Finanzen": ""})
    assert r.status_code == 200 and "Saved." in r.text
    assert [t["targets"] for t in migrate.tops(c.conn) if t["top"] == "Wohnen"] == [[("apartment", "")]]
    assert migrate.old_kind(c.conn, "Wohnen/a.pdf") == "contract"
    r = c.post("/ops/save", headers=BOSS, data={"omap.Wohnen": "Nowhere"})
    assert "not a folder of the layout" in r.text


def test_an_old_folder_with_several_targets_splits_by_kind_then_the_first(old):  # noqa: F811
    """#30: "contracts can be kids, work, apartment". The kind's template wins
    when it lives in a target; otherwise, with no description or neighbours pointing, the first."""
    c = old
    (c.root / "Wohnen/Stadtwerke Musterstadt/Vertrag.pdf").write_bytes(
        fake.letter("Stadtwerke Musterstadt", "Vertrag", "2024-01-01", "x", kind="contract"))
    (c.root / "Wohnen/Brief.pdf").write_bytes(fake.letter("Hausverwaltung Beispiel", "Brief", "2024-02-01", "x",
                                                          kind="letter"))
    (c.root / "Wohnen/Mietvertrag.pdf").write_bytes(fake.letter("Hausverwaltung Beispiel", "Mietvertrag", "2024-03-01",
                                                                "x", kind="housing"))
    store.scan(c.conn, c.root)
    layout.create(c.conn, c.root, "Archiv")
    migrate.start(c.conn)
    assert migrate.set_map(c.conn, {"map.Wohnen": ["work/Kinder", "apartment"], "map.Gesundheit": ["health/Anna"]},
                           "boss") == 2
    assert [t["targets"] for t in migrate.tops(c.conn) if t["top"] == "Wohnen"] == [[("work", "Kinder"), ("apartment", "")]]
    _run(c)
    dst = {m["src"]: m["dst"] for m in migrate.recent(c.conn, limit=50)}
    # Already sorted into a folder below the mapped one: kept as it was, under the first target
    # (no "disassembly into some other folders").
    assert dst["Wohnen/Stadtwerke Musterstadt/Vertrag.pdf"].startswith("Archiv/Work/Kinder/Stadtwerke Musterstadt/")
    assert dst["Wohnen/Brief.pdf"].startswith("Archiv/Work/Kinder/")                          # the first target
    assert dst["Wohnen/Mietvertrag.pdf"].startswith("Archiv/Apartment/")                       # loose: the kind's template (housing: Apartment)
    # A sub folder target, made by its first file, with the old sub folders below it.
    assert dst["Gesundheit/Praxis Beispiel/2026-03-04 Praxis Beispiel Rechnung (Anna).pdf"].startswith(
        "Archiv/Health/Anna/Praxis Beispiel/")
    assert "Anna" in migrate.subs(c.conn, {"id": "health", "path": "Archiv/Health"})


def test_the_form_takes_several_targets_and_a_new_sub_folder(old):  # noqa: F811
    c = old
    layout.create(c.conn, c.root, "Archiv")
    (c.root / "Archiv/Apartment/Garage").mkdir()
    store.scan(c.conn, c.root)
    migrate.start(c.conn)
    page = c.get("/ops", headers=BOSS).text
    assert 'data-node="f:apartment|Garage"' in page
    assert migrate.set_map(c.conn, {"map.Wohnen": ["apartment", "apartment/Garage"], "new.Wohnen": "apartment/Kinder",
                                    "new.Finanzen": "Bank/Konto"}, "boss") == 2
    got = {t["top"]: t["targets"] for t in migrate.tops(c.conn)}
    assert got["Wohnen"] == [("apartment", ""), ("apartment", "Garage"), ("apartment", "Kinder")]
    assert got["Finanzen"] == [("bank", "Konto")]   # the area by its name, as a person writes it
    page = c.get("/ops", headers=BOSS).text
    assert "f:apartment|Kinder" in page and 'value="Apartment; Apartment/Garage; Apartment/Kinder"' in page
    for bad in ({"new.Wohnen": "Nowhere/x"}, {"map.Wohnen": "apartment/../x"}, {"new.Wohnen": "Apartment"}):
        with pytest.raises(errors.Invalid):
            migrate.set_map(c.conn, bad, "boss")
    assert migrate.set_map(c.conn, {}, "boss") == 0   # nothing chosen: each document on its own


def test_an_old_sub_folder_has_its_own_mapping_else_goes_with_its_folder(old):  # noqa: F811
    """"we need subfolders on the left side". The deepest mapped old folder
    decides; an unmapped sub folder goes with its top folder, its name kept below the target."""
    c = old
    (c.root / "Finanzen/Versicherung/2024/Police.pdf").parent.mkdir(parents=True)
    (c.root / "Finanzen/Versicherung/2024/Police.pdf").write_bytes(
        fake.letter("Versicherung Beispiel", "Police", "2024-01-01", "x", kind="letter"))
    store.scan(c.conn, c.root)
    layout.create(c.conn, c.root, "Archiv")
    migrate.start(c.conn)
    fin = next(t for t in migrate.tops(c.conn) if t["top"] == "Finanzen")
    assert [s["top"] for s in fin["subs"]] == ["Finanzen/Bank Musterbank", "Finanzen/Versicherung"]
    held = c.conn.execute("SELECT COUNT(*) FROM migration WHERE src LIKE 'Finanzen/Versicherung/%'").fetchone()[0]
    assert fin["subs"][1]["name"] == "Versicherung" and fin["subs"][1]["files"] == held > 1
    assert migrate.set_map(c.conn, {"map.Finanzen": "bank", "map.Finanzen/Versicherung": "apartment/Policen"},
                           "boss") == 2
    _run(c)
    dst = {m["src"]: m["dst"] for m in migrate.recent(c.conn, limit=50)}
    assert dst["Finanzen/Versicherung/2024/Police.pdf"].startswith("Archiv/Apartment/Policen/2024/")
    assert dst["Finanzen/Bank Musterbank/Auszug.pdf"].startswith("Archiv/Bank/")   # unmapped: with its folder


def test_the_mapper_folds_both_sides(old):  # noqa: F811
    c = old
    layout.create(c.conn, c.root, "Archiv")
    (c.root / "Archiv/Apartment/Garage").mkdir()
    store.scan(c.conn, c.root)
    migrate.start(c.conn)
    page = c.get("/ops", headers=BOSS).text
    assert 'data-node="o:Wohnen/Stadtwerke Musterstadt"' in page
    assert 'name="omap.Wohnen/Stadtwerke Musterstadt"' in page
    assert 'aria-label="Sub folders of Wohnen"></button>' in page          # V on an old folder with sub folders
    assert 'aria-label="Sub folders of Apartment"></button>' in page
    assert 'aria-label="Sub folders of Bank" hidden>' in page
    assert migrate.set_map(c.conn, {"map.Wohnen/Stadtwerke Musterstadt": "apartment/Garage"}, "boss") == 1
    assert next(t for t in migrate.tops(c.conn) if t["top"] == "Wohnen")["subs"][0]["targets"] == [("apartment", "Garage")]


def test_an_old_sub_folder_mapped_onto_a_sub_folder_is_copied_without_reading(old, monkeypatch):  # noqa: F811
    """"content of subfolders mapped to subfolders ... simply migrate". No model
    call; the folders below it kept."""
    c = old
    (c.root / "Wohnen/Stadtwerke Musterstadt/2024").mkdir(parents=True)
    (c.root / "Wohnen/Stadtwerke Musterstadt/2024/Abschlag.pdf").write_bytes(
        fake.letter("Stadtwerke Musterstadt", "Abschlag", "2024-01-01", "x", kind="invoice"))
    store.scan(c.conn, c.root)
    layout.create(c.conn, c.root, "Archiv")
    migrate.start(c.conn)
    migrate.set_map(c.conn, {"map.Wohnen/Stadtwerke Musterstadt": "apartment/Strom"}, "boss")
    import hmarchivist.worker as w
    real = w.read

    def only_others(conn, data, mime, hint, filename):
        assert "Stadtwerke Musterstadt" not in (hint or ""), "a file of the mapped sub folder was read"
        return real(conn, data, mime, hint, filename)
    monkeypatch.setattr(w, "read", only_others)
    _run(c)
    dst = {m["src"]: (m["dst"], m["state"]) for m in migrate.recent(c.conn, limit=50)}
    assert dst["Wohnen/Stadtwerke Musterstadt/2024/Abschlag.pdf"] == ("Archiv/Apartment/Strom/2024/Abschlag.pdf", "kept")
    assert all(d.startswith("Archiv/Apartment/Strom/") and st == "kept"
               for src, (d, st) in dst.items() if src.startswith("Wohnen/Stadtwerke Musterstadt/"))
