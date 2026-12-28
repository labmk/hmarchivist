"""docs/architecture.md, "Layout and migration": the banner above the board, the estimate, the Other folder
copied unread, and the two restarts. The old tree is invented (tests/fake.py)."""
from urllib.parse import unquote

import pytest
from conftest import auth

import fake
from hmarchivist import layout, migrate, models, store, worker
from test_layout import old  # noqa: F401

A = auth("anna")
BOSS = auth("boss")
FORM = {**BOSS, "Content-Type": "application/x-www-form-urlencoded"}


def run(c):
    while migrate.step(c.conn, c.root) is not None:
        pass


def begin(c):
    layout.create(c.conn, c.root, "Archiv")
    migrate.start(c.conn)
    run(c)


def test_a_folder_called_other_is_copied_unread_whatever_its_case(old, monkeypatch):  # noqa: F811
    c = old
    (c.root / "Wohnen/other/Misc").mkdir(parents=True)
    (c.root / "Wohnen/other/Misc/Brief.pdf").write_bytes(fake.letter("Stadtwerke", "Brief", "2025-01-01", "x", person="Lena Beispiel"))
    (c.root / "Wohnen/other/Flyer.pdf").write_bytes(fake.letter("Beispiel Versicherung", "Flyer", "2025-02-01", "x"))
    store.scan(c.conn, c.root)
    asked = []
    monkeypatch.setattr(models, "_generate", lambda *a, **k: asked.append(a) or fake.model(*a, **k))
    begin(c)
    done = {m["src"]: m for m in migrate.recent(c.conn, limit=50)}
    assert done["Wohnen/other/Misc/Brief.pdf"]["dst"] == "Archiv/Other/Misc/Brief.pdf"
    assert done["Wohnen/other/Flyer.pdf"]["dst"] == "Archiv/Other/Flyer.pdf"
    assert done["Wohnen/other/Flyer.pdf"]["state"] == "kept"
    assert (c.root / "Archiv/Other/Misc/Brief.pdf").is_file() and (c.root / "Wohnen/other/Misc/Brief.pdf").is_file()
    row = c.conn.execute("SELECT person, filed_by, model FROM item WHERE path = 'Archiv/Other/Misc/Brief.pdf'").fetchone()
    assert row["person"] is None and row["filed_by"] == "person" and row["model"] is None
    assert not any("Lena" in str(a) or "Brief" in str(a) for a in asked)   # never shown to the model
    assert c.conn.execute("SELECT count(*) FROM person WHERE name = 'Lena Beispiel'").fetchone()[0] == 0
    assert migrate.in_other("a/Other/b.pdf") == [] and migrate.in_other("a/Others/b.pdf") is None
    assert migrate.in_other("Other.pdf") is None   # a file, not a folder


def test_the_estimate_waits_for_thirty_minutes_and_twenty_reads(old):  # noqa: F811
    c = old
    layout.create(c.conn, c.root, "Archiv")
    migrate.start(c.conn)
    migrate.step(c.conn, c.root)   # one file read: far from enough
    assert migrate.estimate(c.conn) is None
    pending = c.conn.execute("SELECT count(*) FROM migration WHERE state = 'pending'").fetchone()[0]
    assert pending > 0
    # 20 read files measured at 2 min each is 40 min; the pending ones are read or copied by their kind
    for i in range(20):
        c.conn.execute("INSERT INTO item (sha256, path, filename, mime, size, state, via, added_by, added_at) "
                       "VALUES (?, ?, 'x.pdf', 'application/pdf', 1, 'filed', 'existing', 'x', 0)", (f"{i:064d}", f"Zeta/x{i}.pdf"))
        iid = c.conn.execute("SELECT max(id) FROM item").fetchone()[0]
        c.conn.execute("INSERT INTO migration (item_id, src, sha256, state, took_ms) VALUES (?, ?, ?, 'copied', 120000)",
                       (iid, f"Zeta/x{i}.pdf", f"{i:064d}"))
    e = migrate.estimate(c.conn)
    assert e and e["read"] + e["copy"] == c.conn.execute("SELECT count(*) FROM migration WHERE state = 'pending'").fetchone()[0]
    read_ms = c.conn.execute("SELECT sum(took_ms) * 1.0 / count(*) FROM migration WHERE state = 'copied' AND took_ms IS NOT NULL").fetchone()[0]
    kept_ms = c.conn.execute("SELECT sum(took_ms) * 1.0 / count(*) FROM migration WHERE state = 'kept' AND took_ms IS NOT NULL").fetchone()[0]
    assert abs(e["seconds"] - (e["read"] * read_ms + e["copy"] * (kept_ms or migrate.COPY_MS)) / 1000) <= 1
    assert e["read"] > 0 and 100 < read_ms <= 120000   # the mean of 20 two-minute reads and the one real turn
    assert migrate.left(3600 * 5 + 1) == ("hours", 6) and migrate.left(3600 * 47) == ("hours", 47)
    assert migrate.left(3600 * 49) == ("days", 3) and migrate.left(1) == ("hours", 1)
    page = c.get("/ops", headers=BOSS).text
    assert "mig-est" in page and ("h left" in page or "days left" in page)


def test_the_banner_is_the_admins_and_starts_the_migration(old):  # noqa: F811
    c = old
    page = c.get("/ops", headers=BOSS).text   # no layout yet: the advice names the proposal, nothing to start
    assert "Propose layout" in page and ">Start<" not in page
    layout.create(c.conn, c.root, "Archiv")
    page = c.get("/ops", headers=BOSS).text
    assert 'id="migration-banner"' in page and "folder called Other" in page and ">Start<" in page
    assert 'id="migration-banner"' not in c.get("/ops", headers=A).text
    assert c.post("/ops/migration/start", headers={**FORM, **A}, content="").status_code == 403
    r = c.post("/ops/migration/start", headers=FORM, content="", follow_redirects=False)
    assert r.status_code == 303 and migrate.job(c.conn)["state"] == "running"
    page = c.get("/ops", headers=BOSS).text
    assert "files copied" in page and "restart" not in page.lower()   # no restart while it runs
    migrate.pause(c.conn)
    page = c.get("/ops", headers=BOSS).text
    assert ">Resume<" in page and 'id="fold-restart"' in page
    # one row of buttons: Resume beside Restart, not a full-width Resume above it
    row = page.split('<div class="mig-actions">', 1)[1]
    assert row.index(">Resume<") < row.index('id="fold-restart"') < row.index("</details></div>")


def test_the_migration_facts_carry_the_estimate_and_removed_originals(old):  # noqa: F811
    c = old
    begin(c)
    vals = c.get("/api/menu/migration", headers={**auth("hmc")}).json()["values"]
    assert "estimate" in vals and vals["removed"] == "0"
    (c.root / "Wohnen/Kopie.pdf").unlink()
    store.scan(c.conn, c.root)
    assert migrate.removed_originals(c.conn) == 1
    assert c.get("/api/menu/migration", headers=auth("hmc")).json()["values"]["removed"] == "1"
    assert "1 originals removed" in c.get("/ops", headers=BOSS).text


# --- restart -----------------------------------------------------------------------------------

def _copies(c):
    return {m["src"]: m for m in c.conn.execute("SELECT * FROM migration")}


def test_a_restart_never_runs_while_the_migration_runs_or_before_it_exists(old):  # noqa: F811
    c = old
    layout.create(c.conn, c.root, "Archiv")
    with pytest.raises(Exception, match="no migration"):
        migrate.restart(c.conn, c.root, c.data_dir, "delta")
    migrate.start(c.conn)
    for mode in ("delta", "reread"):
        with pytest.raises(Exception, match="pause"):
            migrate.restart(c.conn, c.root, c.data_dir, mode)
    r = c.post("/api/menu/migration/restart", headers={**auth("hmc"), "Content-Type": "application/json"}, json={"mode": "delta"})
    assert r.status_code == 400 and "pause" in r.json()["message"]
    r = c.post("/ops/migration/restart", headers=FORM, content="mode=delta", follow_redirects=False)
    assert r.status_code == 303 and "pause" in unquote(r.headers["location"])
    migrate.pause(c.conn)
    with pytest.raises(Exception, match="choose"):
        migrate.restart(c.conn, c.root, c.data_dir, "nonsense")


def test_a_complete_re_read_undoes_every_copy_and_reads_everything_again(old):  # noqa: F811
    c = old
    begin(c)
    made = [m["dst"] for m in migrate.recent(c.conn, limit=50) if m["state"] in ("copied", "kept")]
    assert made and all((c.root / d).is_file() for d in made)
    migrate.pause(c.conn)
    plan = migrate.restart_plan(c.conn)
    assert plan["total"] == 7 and plan["copies"] == 7   # six files made, one already there
    out = migrate.restart(c.conn, c.root, c.data_dir, "reread")
    assert out["undone"] == 6 and out["pending"] == 7 and migrate.job(c.conn)["state"] == "running"
    assert not any((c.root / d).exists() for d in made)
    assert all((c.root / s).is_file() for s in _copies(c))   # the originals are untouched
    run(c)
    k = migrate.counts(c.conn)
    assert k["pending"] == 0 and k["copied"] == 5 and k["kept"] == 1 and k["duplicate"] == 1


def test_changes_only_keeps_copies_reads_new_and_changed_files_and_keeps_removed_originals(old):  # noqa: F811
    c = old
    begin(c)
    migrate.pause(c.conn)
    before = {m["src"]: dict(m) for m in _copies(c).values()}
    stay = before["Finanzen/Bank Musterbank/Auszug.pdf"]["dst"]
    # one new file, one edited in place, one moved, one removed
    (c.root / "Wohnen/Neu.pdf").write_bytes(fake.letter("Stadtwerke Musterstadt", "Neu", "2026-05-05", "x"))
    edited = c.root / "Schule/Grundschule Am Park/Notiz.pdf"
    edited.write_bytes(fake.letter("Grundschule", "Notiz alt", "2026-01-01", "x", kind="school"))
    store.scan(c.conn, c.root)
    first = migrate.restart(c.conn, c.root, c.data_dir, "delta")      # picks up Neu and Notiz
    run(c)
    migrate.pause(c.conn)
    edited.write_bytes(fake.letter("Grundschule", "Notiz neu", "2026-01-02", "x", kind="school"))
    (c.root / "Wohnen/Zaehler.xlsx").rename(c.root / "Wohnen/Zaehler2.xlsx")
    (c.root / "Wohnen/Kopie.pdf").unlink()
    store.scan(c.conn, c.root)
    plan = migrate.restart_plan(c.conn)
    assert plan["new"] == 0 and plan["changed"] == 2 and plan["removed"] == 1 and plan["unchanged"] == plan["copies"] - 3
    old_copy = {m["src"]: m["new_id"] for m in c.conn.execute("SELECT src, new_id FROM migration")}
    out = migrate.restart(c.conn, c.root, c.data_dir, "delta")
    assert first["undone"] == 0 and out["undone"] == 2
    run(c)
    rows = {m["src"]: m for m in c.conn.execute("SELECT * FROM migration")}
    assert (c.root / stay).is_file() and rows["Finanzen/Bank Musterbank/Auszug.pdf"]["dst"] == stay   # unchanged: not redone
    assert "Wohnen/Kopie.pdf" in rows and rows["Wohnen/Kopie.pdf"]["state"] == "duplicate"           # removed original keeps its record
    assert "Wohnen/Zaehler2.xlsx" in rows and "Wohnen/Zaehler.xlsx" not in rows                      # moved: copied again
    assert store.item(c.conn, old_copy["Wohnen/Zaehler.xlsx"])["state"] == "gone"   # that copy went to the trash
    assert rows["Wohnen/Zaehler2.xlsx"]["new_id"] != old_copy["Wohnen/Zaehler.xlsx"] and (c.root / rows["Wohnen/Zaehler2.xlsx"]["dst"]).is_file()
    assert "Notiz neu" in c.conn.execute("SELECT title FROM item WHERE path = ?", (rows["Schule/Grundschule Am Park/Notiz.pdf"]["dst"],)).fetchone()[0]
    assert migrate.counts(c.conn)["pending"] == 0 and migrate.removed_originals(c.conn) == 1
    assert (c.root / "Wohnen/Neu.pdf").is_file() and rows["Wohnen/Neu.pdf"]["state"] == "copied"


def test_the_restart_is_a_command_of_the_migration_node_and_a_button_on_the_board(old):  # noqa: F811
    c = old
    gov = {**auth("hmc"), "Content-Type": "application/json"}
    layout.create(c.conn, c.root, "Archiv")
    nodes = lambda: next(n for n in _walk(c.get("/api/menu", headers=gov).json()["children"]) if n["id"] == "migration")
    assert "restart" not in [x["id"] for x in nodes()["commands"]]   # nothing to restart before a start
    migrate.start(c.conn)
    assert "restart" not in [x["id"] for x in nodes()["commands"]]   # and not while it runs
    migrate.pause(c.conn)
    cmd = next(x for x in nodes()["commands"] if x["id"] == "restart")
    labels = cmd["form"][0]["choices_labels"]
    assert cmd["form"][0]["choices"] == ["delta", "reread"] and "7 files to read" in labels["delta"] and "7 files read again" in labels["reread"]
    assert c.post("/api/menu/migration/restart", headers=gov, json={"mode": "reread"}).status_code == 200
    assert migrate.job(c.conn)["state"] == "running"
    migrate.pause(c.conn)
    r = c.post("/ops/migration/restart", headers=FORM, content="mode=delta", follow_redirects=False)
    assert r.status_code == 303 and migrate.job(c.conn)["state"] == "running"
    assert c.post("/ops/migration/restart", headers={**FORM, **A}, content="mode=delta").status_code == 403


def _walk(nodes):
    for n in nodes:
        yield n
        yield from _walk(n.get("children", []))
