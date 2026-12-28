"""`admin.backup` (hmkit contract/spec.md §8, contract 1.3).

HMC's own token (sub "hmc") takes a snapshot, nobody else's: an admin's own token is refused, as on
every route HMC calls for a person (HMC#557, 1.02.0).
The snapshot is the database through the online backup API, written aside and renamed before the
201, named so that a same-second second one is listed, pruned and fetchable (blocks/backup.md).
"""
import json
import sqlite3
import time

import pytest

from conftest import auth
from hmarchivist import db, snapshots

URL = "/api/admin/hmc/backup"
JSON = {"Content-Type": "application/json"}


def hdr(sub, **extra):
    return {**auth(sub), **extra}


def folder(client):
    return client.data_dir / "backups"


def test_the_document_declares_backup_and_storage(client):
    doc = client.get("/.well-known/hm-app.json").json()
    assert doc["admin"]["backup"] == "api/admin/hmc/backup"
    assert doc["storage"] == {"data": "/data", "snapshots": "/data/backups"}


def test_anonymous_is_refused(client):
    assert client.get(URL).status_code == 401
    assert client.post(URL, json={}).status_code == 401


def test_the_governor_snapshots(client):
    r = client.get(URL, headers=auth("hmc"))
    assert r.status_code == 200 and r.json() == {"keep": 3, "snapshots": []}
    r = client.post(URL, headers=hdr("hmc"), json={})
    assert r.status_code == 201
    snap = r.json()
    assert snap["trigger"] == "hmc" and snap["bytes"] > 0
    assert snapshots.NAME_RE.match(snap["id"])
    # 201 means the file is on disk and complete; nothing half-written is left beside it.
    assert [p.name for p in folder(client).iterdir()] == [snap["id"]]
    assert client.get(URL, headers=auth("hmc")).json()["snapshots"] == [snap]


def test_the_snapshot_is_a_whole_database(client):
    client.conn.execute("INSERT INTO folder (path, depth, seen) VALUES ('probe', 1, 0)")
    snap = client.post(URL, headers=hdr("hmc"), json={}).json()
    r = client.get(f"{URL}/{snap['id']}", headers=auth("hmc"))
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/octet-stream"
    assert "attachment" in r.headers["content-disposition"]
    out = client.data_dir / "got.db"
    out.write_bytes(r.content)
    c = sqlite3.connect(f"file:{out}?mode=ro&immutable=1", uri=True)
    assert c.execute("SELECT path FROM folder WHERE path='probe'").fetchone() == ("probe",)
    assert c.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    c.close()


def test_a_person_is_403_even_an_admin(client):
    for who in ("anna", "boss"):
        assert client.get(URL, headers=auth(who)).status_code == 403
        assert client.post(URL, headers=hdr(who), json={}).status_code == 403
        assert client.get(f"{URL}/x.db", headers=auth(who)).status_code == 403
    assert not folder(client).exists()


def test_a_write_needs_json(client):
    r = client.post(URL, headers=hdr("hmc", **{"Content-Type": "text/plain"}), content=b"{}")
    assert r.status_code == 415
    r = client.post(URL, headers=auth("hmc"), data={"a": "b"})   # a cross-site form
    assert r.status_code == 415
    assert not folder(client).exists()


def test_a_second_snapshot_while_one_runs_is_409(client):
    assert snapshots._running.acquire(blocking=False)
    try:
        assert client.post(URL, headers=hdr("hmc"), json={}).status_code == 409
    finally:
        snapshots._running.release()
    assert client.post(URL, headers=hdr("hmc"), json={}).status_code == 201


def test_an_unknown_or_hostile_id_is_404(client):
    h = auth("hmc")
    assert client.get(f"{URL}/hmarchivist-20260101-000000-hmc.db", headers=h).status_code == 404
    assert client.get(f"{URL}/..%2Fhmarchivist.db", headers=h).status_code == 404
    assert client.get(f"{URL}/..", headers=h).status_code in (404, 405)
    assert snapshots.path_of(folder(client), "../hmarchivist.db") is None
    assert snapshots.path_of(folder(client), "hmarchivist-20260101-000000-hmc.db/../../x") is None


def test_retention_keeps_three_and_deletes_after_success(client):
    ids = []
    for _ in range(5):
        ids.append(client.post(URL, headers=hdr("hmc"), json={}).json()["id"])
        time.sleep(0.01)       # distinct mtimes
    got = [s["id"] for s in client.get(URL, headers=auth("hmc")).json()["snapshots"]]
    assert got == ids[:1:-1]     # the newest three, newest first
    assert sorted(p.name for p in folder(client).iterdir()) == sorted(got)


def test_a_failed_snapshot_deletes_nothing(client, monkeypatch):
    for _ in range(3):
        client.post(URL, headers=hdr("hmc"), json={})
        time.sleep(0.01)
    before = sorted(p.name for p in folder(client).iterdir())
    real = snapshots._fsync_path

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(snapshots, "_fsync_path", boom)
    assert client.post(URL, headers=hdr("hmc"), json={}).status_code == 500
    monkeypatch.setattr(snapshots, "_fsync_path", real)
    assert sorted(p.name for p in folder(client).iterdir()) == before   # nothing pruned, no .part left


def test_same_second_names_are_listed_and_a_freed_suffix_is_not_reused(client, monkeypatch):
    monkeypatch.setenv("HMARCHIVIST_BACKUP_KEEP", "2")
    monkeypatch.setattr(snapshots.time, "strftime", lambda *_a: "20261009-120000")
    f, dbf = folder(client), client.data_dir / "hmarchivist.db"
    ids = []
    for _ in range(3):
        ids.append(snapshots.create(dbf, f, "cli")["id"])
        time.sleep(0.01)
    assert ids == ["hmarchivist-20261009-120000-cli.db", "hmarchivist-20261009-120000-2-cli.db",
                   "hmarchivist-20261009-120000-3-cli.db"]
    assert [s["id"] for s in snapshots.listing(f)] == ids[:0:-1]
    nxt = snapshots.create(dbf, f, "cli")["id"]
    assert nxt == "hmarchivist-20261009-120000-4-cli.db"
    assert [s["id"] for s in snapshots.listing(f)] == [nxt, ids[2]]


def test_a_migration_snapshot_is_outside_the_count(tmp_path, monkeypatch):
    monkeypatch.setenv("HMARCHIVIST_BACKUP_KEEP", "1")
    path = tmp_path / "hmarchivist.db"
    db.connect(path).close()
    assert snapshots.listing(tmp_path / "backups") == []     # a fresh database has nothing to lose
    # A pending migration: the code knows one more schema than the database.
    monkeypatch.setattr(db, "MIGRATIONS", db.MIGRATIONS + ["CREATE TABLE later (n INTEGER);"])
    db.connect(path).close()
    assert [s["trigger"] for s in snapshots.listing(tmp_path / "backups")] == ["migration"]
    for _ in range(2):
        time.sleep(0.01)
        snapshots.create(path, tmp_path / "backups", "cli")
    assert sorted(s["trigger"] for s in snapshots.listing(tmp_path / "backups")) == ["cli", "migration"]
    # Taken from the old schema: the rollback has no `later` table.
    mig = snapshots.listing(tmp_path / "backups")
    old = next(s for s in mig if s["trigger"] == "migration")
    c = sqlite3.connect(f"file:{tmp_path / 'backups' / old['id']}?mode=ro&immutable=1", uri=True)
    assert c.execute("SELECT name FROM sqlite_master WHERE name='later'").fetchone() is None
    c.close()


def test_the_cli(client, monkeypatch, capsys):
    monkeypatch.setenv("HMARCHIVIST_DATA", str(client.data_dir))
    assert snapshots.main(["snapshot"]) == 0
    out = capsys.readouterr().out
    r = json.loads(out)
    assert r["trigger"] == "cli" and snapshots.path_of(folder(client), r["id"])
    assert snapshots.main([]) == 2
    monkeypatch.setenv("HMARCHIVIST_DATA", str(client.data_dir / "nowhere"))
    assert snapshots.main(["snapshot"]) == 1
