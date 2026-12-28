"""The menu on files and folders ("right click menu everywhere incl File explorer -
introducing basic new folder / cut / copy / paste / delete actions on the folders and files"), and the
Rules page keeping its place."""
import time

from conftest import auth

import fake
from hmarchivist import clip, layout, migrate, store
from test_layout import old  # noqa: F401

BOSS = auth("boss")


def _setup(c):
    layout.create(c.conn, c.root, "Archiv")
    for p in ("Archiv/Apartment/Garage/Vertrag.pdf", "Archiv/Apartment/Garage/2024/Rechnung.pdf"):
        f = c.root / p
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(fake.letter("Stadtwerke Musterstadt", f.stem, "2024-01-01", "x", kind="contract"))
    (c.root / "Archiv/Apartment/Keller").mkdir()
    store.scan(c.conn, c.root)


def _iid(c, path):
    return c.conn.execute("SELECT id FROM item WHERE path = ? AND state != 'gone'", (path,)).fetchone()[0]


def act(c, **f):
    return c.post("/files/act", headers=BOSS, data=f)


def test_copy_and_cut_a_file_and_a_folder(old):  # noqa: F811
    c = old
    _setup(c)
    iid = _iid(c, "Archiv/Apartment/Garage/Vertrag.pdf")
    r = act(c, do="paste", op="copy", kind="file", src=str(iid), into="Archiv/Apartment/Keller",
            back="files?path=Archiv/Apartment")
    assert r.status_code == 200 and "Copied" in r.text and 'data-path="Archiv/Apartment/Keller"' in r.text
    new = c.conn.execute("SELECT * FROM item WHERE path = 'Archiv/Apartment/Keller/Vertrag.pdf'").fetchone()
    old_row = store.item(c.conn, iid)
    assert new["state"] == "filed" and new["counterparty"] == old_row["counterparty"] and new["id"] != iid
    assert (c.root / "Archiv/Apartment/Garage/Vertrag.pdf").is_file()   # a copy leaves the original
    act(c, do="paste", op="cut", kind="file", src=str(iid), into="Archiv/Apartment/Keller")
    assert store.item(c.conn, iid)["path"] == "Archiv/Apartment/Keller/Vertrag 2.pdf"
    # A folder copied: its documents come with what was read from them, so nothing is read again.
    act(c, do="paste", op="copy", kind="folder", src="Archiv/Apartment/Garage", into="Archiv/Apartment/Keller")
    assert (c.root / "Archiv/Apartment/Keller/Garage/2024/Rechnung.pdf").is_file()
    assert c.conn.execute("SELECT state FROM item WHERE path = 'Archiv/Apartment/Keller/Garage/2024/Rechnung.pdf'"
                          ).fetchone()[0] == "filed"
    # Cut: the folder moves with everything in it.
    r = act(c, do="paste", op="cut", kind="folder", src="Archiv/Apartment/Keller/Garage", into="Archiv/Work")
    assert "Folder moved" in r.text and (c.root / "Archiv/Work/Garage/2024/Rechnung.pdf").is_file()
    assert _iid(c, "Archiv/Work/Garage/2024/Rechnung.pdf")
    # Make subfolder (0.21.0): an area goes into another, its kinds follow; a folder does not go into itself.
    r = act(c, do="paste", op="cut", kind="folder", src="Archiv/Work", into="Archiv/Apartment")
    assert "Folder moved" in r.text and (c.root / "Archiv/Apartment/Work/Garage/2024/Rechnung.pdf").is_file()
    assert not (c.root / "Archiv/Apartment/Work" / layout.MARK).exists()
    assert not c.conn.execute("SELECT 1 FROM area WHERE id = 'work'").fetchone()
    assert c.conn.execute("SELECT area, sub FROM place WHERE kind = 'payslip'").fetchone()[:] == (
        "apartment", "Work/{person}/{sender}")
    assert "Not done" in act(c, do="paste", op="cut", kind="folder", src="Archiv/Bank", into="Wohnen").text
    assert "Not done" in act(c, do="paste", op="cut", kind="folder", src="Archiv/Apartment/Garage",
                             into="Archiv/Apartment/Garage/2024").text


def test_new_folder_and_delete_to_the_trash(old):  # noqa: F811
    c = old
    _setup(c)
    r = act(c, do="new", into="Archiv/Apartment", name="Dachboden", back="files?path=Archiv/Apartment")
    assert "Folder Dachboden made" in r.text and (c.root / "Archiv/Apartment/Dachboden").is_dir()
    iid = _iid(c, "Archiv/Apartment/Garage/Vertrag.pdf")
    r = act(c, do="delete", kind="file", src=str(iid), back="files?path=Archiv/Apartment/Garage")
    assert "trash for 30 days" in r.text and not (c.root / "Archiv/Apartment/Garage/Vertrag.pdf").exists()
    assert store.item(c.conn, iid)["state"] == "gone"
    data = c.app.state.data_dir
    assert list((data / "trash").glob("*/Archiv/Apartment/Garage/Vertrag.pdf"))
    r = act(c, do="delete", kind="folder", src="Archiv/Apartment/Garage", back="files?path=Archiv/Apartment/Garage")
    assert "Folder deleted with 1 document" in r.text and 'data-path="Archiv/Apartment"' in r.text   # back to the parent
    assert not (c.root / "Archiv/Apartment/Garage").exists()
    # A folder rules still file into is refused; so are the layout's top and the unsorted folder.
    store.rule_add(c.conn, "boss", "Musterbank", "Archiv/Apartment/Dachboden")
    assert "Not done" in act(c, do="delete", kind="folder", src="Archiv/Apartment/Dachboden").text
    assert "Not done" in act(c, do="delete", kind="folder", src="Archiv").text
    # The trash empties after 30 days.
    assert clip.purge(data, time.time() + 31 * 86400) == 2 and not list((data / "trash").iterdir())


def test_the_pages_carry_what_the_menu_needs(old):  # noqa: F811
    c = old
    _setup(c)
    page = c.get("/ops", headers=BOSS).text
    assert '<body data-base="" data-app="hmarchivist">' in page and 'data-path="Archiv/Apartment/Garage"' in page
    assert 'data-node="f:apartment|Garage"' in page and 'data-name="Garage"' in page
    assert '(1) files' in page   # the loose files of Garage beside its sub folder 2024, never listed
    assert 'Vertrag.pdf' not in page


def test_board_links_save_one_at_a_time_and_land_on_the_board(old):  # noqa: F811
    c = old
    layout.create(c.conn, c.root, "Archiv")
    migrate.start(c.conn)
    page = c.get("/ops", headers=BOSS).text
    assert 'id="board"' in page and 'class="rb board has-old"' in page and 'data-node="o:Wohnen"' in page
    r = c.post("/ops/link", headers=BOSS, data={"from": "o:Wohnen", "to": "f:apartment|"}, follow_redirects=False)
    assert r.headers["location"].endswith("#ops")
    assert c.conn.execute("SELECT area FROM migration_map WHERE top = 'Wohnen'").fetchone()[0] == "apartment"
    c.post("/ops/link", headers=BOSS, data={"from": "o:Wohnen", "to": "f:apartment|"})   # again: removed
    assert not c.conn.execute("SELECT 1 FROM migration_map WHERE top = 'Wohnen'").fetchone()
    assert "board.js" in page and "board.css" in page and 'data-action="/ops/link"' in page
    # The kit board says what it wants: on=1 twice leaves the link, on=0 takes it away, a second on=0 is nothing.
    for on, there in (("1", True), ("1", True), ("0", False), ("0", False)):
        c.post("/ops/link", headers=BOSS, data={"from": "o:Wohnen", "to": "f:apartment|", "on": on})
        assert bool(c.conn.execute("SELECT 1 FROM migration_map WHERE top = 'Wohnen'").fetchone()) is there
    c.post("/ops/link", headers=BOSS, data={"from": "o:Wohnen", "to": "k:contract"})
    assert migrate.old_kind(c.conn, "Wohnen/Mietvertrag.pdf") == "contract"
    r = c.post("/ops/link", headers=BOSS, data={"from": "k:letter", "to": "f:apartment|Post/{year}"})
    assert "letter files into Apartment/Post/{year}" in r.text
    assert c.conn.execute("SELECT area, sub, by FROM place WHERE kind = 'letter'").fetchone()[:] == (
        "apartment", "Post/{year}", "person")
    assert "Not linked" in c.post("/ops/link", headers=BOSS, data={"from": "k:letter", "to": "f:nowhere|"}).text
    # The label editor changes every kind filed by that template.
    c.post("/ops/template", headers=BOSS, data={"area": "apartment", "old": "Post/{year}", "new": "{year}/Post"})
    assert c.conn.execute("SELECT sub FROM place WHERE kind = 'letter'").fetchone()[0] == "{year}/Post"
    assert "Not saved" in c.post("/ops/template", headers=BOSS,
                                 data={"area": "apartment", "old": "{year}/Post", "new": "{colour}"}).text
    # New folder of the layout from the board.
    r = act(c, do="new", into="Archiv", name="Garten", back="")
    assert "Folder Garten made" in r.text and 'data-path="Archiv/Garten"' in r.text
    assert c.conn.execute("SELECT 1 FROM area WHERE path = 'Archiv/Garten'").fetchone()
