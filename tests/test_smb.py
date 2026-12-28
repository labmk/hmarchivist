"""The SMB share (smbshare.py): the account line Samba reads follows the admin's switch and password, a file
that has stopped changing is filed as `smb` and deleted, and what the archive cannot file stays and is counted."""
import json
import os
import time

import pytest
from conftest import auth

import fake_imap as fi
from hmarchivist import runtime, smbshare

GOV = {**auth("hmc"), "X-HM-Actor": "boss"}
STATE = "/api/menu/plugins/smb"
SETTINGS = "/api/menu/plugins/smb/settings"
SHOW = "/api/menu/plugins/smb/show"
PW = "Share-pass-42"
OLD = time.time() - 3600


@pytest.fixture
def share(client, monkeypatch):
    monkeypatch.setattr(runtime, "domain", lambda: "example.test")
    monkeypatch.setenv("HMARCHIVIST_SEAL_KEY", "k" * 32)
    return client


def on(client, **body):
    r = client.post(SETTINGS, headers=GOV, json={"on": True, "password": PW, **body})
    assert r.status_code == 200, r.text
    return client


def drop(client, name: str, data: bytes, mtime: float = OLD):
    p = smbshare.inbox(client.data_dir) / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    os.utime(p, (mtime, mtime))
    return p


def pdf(salt=0) -> bytes:
    return fi.PDF + bytes([salt])


def line(client) -> list[str]:
    return smbshare.passdb(client.data_dir).read_text().rstrip("\n").split(":")


# --- the account line ----------------------------------------------------------------------------------

def test_md4_and_the_nt_hash_match_their_published_values():
    assert smbshare._md4(b"").hex() == "31d6cfe0d16ae931b73c59d7e0c089c0"
    assert smbshare._md4(b"abc").hex() == "a448017aaf21d8525fc10ae87aa6729d"
    assert smbshare._md4(b"1234567890" * 8).hex() == "e33b4ddc9c38f2199c3e7b164fcc0536"
    assert smbshare.nt_hash("password") == "8846F7EAEE8FB117AD06BDD830B7586C"


def test_the_account_follows_the_switch_and_the_password(share):
    on(share)
    name, _, lm, nt, flags, lct, _ = line(share)
    assert (name, lm, nt, flags) == ("archivist", "X" * 32, smbshare.nt_hash(PW), "[U          ]")
    assert lct.startswith("LCT-") and oct(smbshare.passdb(share.data_dir).stat().st_mode & 0o777) == "0o600"
    assert PW not in smbshare.passdb(share.data_dir).read_text()
    assert share.post(SETTINGS, headers=GOV, json={"on": False}).status_code == 200
    assert line(share)[3:5] == [smbshare.nt_hash(PW), "[DU         ]"]
    assert share.post(SETTINGS, headers=GOV, json={"on": True, "password": "Another-one-7"}).status_code == 200
    assert line(share)[3:5] == [smbshare.nt_hash("Another-one-7"), "[U          ]"]


def test_without_a_password_the_account_is_disabled_and_holds_no_hash(share):
    conn = share.conn
    smbshare.write_account(conn, share.data_dir)
    assert line(share)[3:5] == ["X" * 32, "[DU         ]"]
    assert smbshare.inbox(share.data_dir).is_dir()


# --- the settings --------------------------------------------------------------------------------------

def test_on_needs_a_password_and_a_bad_value_is_400_with_nothing_written(share):
    assert share.post(SETTINGS, headers=GOV, json={"on": True}).status_code == 400
    on(share, concerns=["ben"])
    before = share.conn.execute("SELECT key, value FROM plugin WHERE key LIKE 'smb.%' ORDER BY key").fetchall()
    for bad in ({"host": "not a host"}, {"password": "short"}, {"password": "has a space"}, {"on": "yes"}):
        assert share.post(SETTINGS, headers=GOV, json={"host": "nas.example.test", **bad}).status_code == 400, bad
    assert share.conn.execute("SELECT key, value FROM plugin WHERE key LIKE 'smb.%' ORDER BY key").fetchall() == before


def test_show_answers_the_stored_password_once_and_400_without_one(share):
    assert share.post(SHOW, headers=GOV, json={}).status_code == 400
    on(share)
    r = share.post(SHOW, headers=GOV, json={})
    assert r.status_code == 200 and r.json()["password"] == PW and r.headers["cache-control"] == "no-store"
    assert share.post(SETTINGS, headers=GOV, json={"password": ""}).status_code == 200   # empty keeps
    assert share.post(SHOW, headers=GOV, json={}).json()["password"] == PW
    assert PW not in str(share.get(STATE, headers=GOV).json()) + str(share.get("/api/menu", headers=GOV).json())


def test_the_page_says_what_to_type_into_a_device(share):
    v = share.get(STATE, headers=GOV).json()["values"]
    assert v == {"state": "no password yet", "share": "\\\\scan.example.test\\archivist", "user": "archivist",
                 "concerns": "everyone", "waiting": "0 files", "last": "none yet"}
    on(share, host="nas.example.test", concerns=["anna"])
    v = share.get(STATE, headers=GOV).json()["values"]
    assert v["state"] == "on" and v["share"] == "\\\\nas.example.test\\archivist" and v["concerns"] == "anna"
    assert share.get("/api/menu/plugins", headers=GOV).json()["values"]["smb"] == "on"


def test_the_menu_node_is_one_page_with_settings_and_show(share):
    on(share)
    plugins = next(n for n in share.get("/api/menu", headers=GOV).json()["children"] if n["id"] == "plugins")
    node = next(n for n in plugins["children"] if n["id"] == "plugins/smb")
    assert node["kind"] == "facts" and "children" not in node
    settings, show = node["commands"]
    assert settings["open"] is True and settings["label"] == {"en": "Save"}
    assert (show["id"], show["once"], show["path"]) == ("show", "password", "api/menu/plugins/smb/show")
    form = {i["key"]: i for i in settings["form"]}
    assert list(form) == ["on", "password", "host", "concerns"]
    assert form["on"]["default"] is True and form["password"]["type"] == "secret" and "default" not in form["password"]


def test_a_person_never_reaches_the_shares_routes(client):
    for who in ("anna", "boss"):
        for method, path in (("get", STATE), ("post", SETTINGS), ("post", SHOW)):
            assert getattr(client, method)(path, headers=auth(who)).status_code == 403


# --- the pickup ----------------------------------------------------------------------------------------

def test_a_settled_file_is_filed_as_smb_and_deleted(share):
    on(share, concerns=["anna"])
    p = drop(share, "Scan 001.pdf", pdf())
    woke = []
    assert smbshare.pickup(share.conn, share.data_dir, lambda: woke.append(1)) == 1
    assert not p.exists() and woke
    (item,) = share.conn.execute("SELECT * FROM item").fetchall()
    assert (item["via"], item["added_by"], item["filename"], item["state"]) == ("smb", "boss", "Scan 001.pdf", "waiting")
    assert json.loads(item["concerns"]) == ["anna"]
    assert "filed 1" in share.get(STATE, headers=GOV).json()["values"]["last"]


def test_a_scan_from_the_share_is_the_apps_to_delete(share):
    on(share)
    drop(share, "Scan 002.pdf", pdf(1))
    smbshare.pickup(share.conn, share.data_dir)
    (iid,) = share.conn.execute("SELECT id FROM item").fetchone()
    assert share.delete(f"/api/items/{iid}", headers={**auth("anna"), "Content-Type": "application/json"}).status_code == 204
    assert share.conn.execute("SELECT COUNT(*) FROM item").fetchone()[0] == 0


def test_a_file_still_being_written_and_a_hidden_one_wait(share):
    on(share)
    fresh = drop(share, "scan.pdf", pdf(1), mtime=time.time())
    hidden = drop(share, ".scan.pdf", pdf(2))
    lock = drop(share, "~$scan.pdf", pdf(3))
    assert smbshare.pickup(share.conn, share.data_dir) == 0
    assert fresh.exists() and hidden.exists() and lock.exists()
    assert smbshare.pickup(share.conn, share.data_dir, now=time.time() + smbshare.STABLE + 1) == 1
    assert not fresh.exists()


def test_a_type_it_cannot_file_stays_and_is_counted(share):
    on(share)
    odd = drop(share, "notes.docx", b"PK\x03\x04")
    drop(share, "sub/page.jpg", b"\xff\xd8\xff\xe0" + b"0" * 64)
    assert share.get(STATE, headers=GOV).json()["values"]["waiting"] == \
        "2 files, 1 of a type it cannot file (only PDF, JPEG, PNG)"
    smbshare.pickup(share.conn, share.data_dir)
    assert odd.exists()
    assert share.get(STATE, headers=GOV).json()["values"]["waiting"] == \
        "1 files, 1 of a type it cannot file (only PDF, JPEG, PNG)"


def test_off_nothing_is_touched(share):
    on(share)
    assert share.post(SETTINGS, headers=GOV, json={"on": False}).status_code == 200
    p = drop(share, "scan.pdf", pdf())
    assert smbshare.pickup(share.conn, share.data_dir) == 0 and p.exists()


def test_the_same_scan_twice_is_filed_once_and_both_leave_the_share(share):
    on(share)
    a, b = drop(share, "a.pdf", pdf()), drop(share, "b.pdf", pdf())
    assert smbshare.pickup(share.conn, share.data_dir) == 1
    assert not a.exists() and not b.exists()
    assert share.conn.execute("SELECT count(*) FROM item").fetchone()[0] == 1
    assert "1 already there" in share.get(STATE, headers=GOV).json()["values"]["last"]


def test_the_via_migration_keeps_every_row_and_then_takes_smb(tmp_path):
    """Migration 25 widens a CHECK in the schema text: a database holding items from before takes `smb` after,
    every row and every other CHECK intact."""
    import sqlite3
    from hmarchivist import db
    conn = sqlite3.connect(tmp_path / "old.db", isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE migrations (n INTEGER PRIMARY KEY)")
    saved = list(db.MIGRATIONS)
    db.MIGRATIONS[:] = saved[:24]
    try:
        db.migrate(conn)
        conn.execute("INSERT INTO events (at, type, uri, label, person, via) VALUES (1, 'added', 'u', 'l', 'p', 'mail')")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("INSERT INTO events (at, type, uri, label, person, via) VALUES (1, 'added', 'u', 'l', 'p', 'smb')")
        db.MIGRATIONS[:] = saved
        db.migrate(conn)
    finally:
        db.MIGRATIONS[:] = saved
    conn.execute("INSERT INTO events (at, type, uri, label, person, via) VALUES (2, 'added', 'u', 'l', 'p', 'smb')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO events (at, type, uri, label, person, via) VALUES (3, 'added', 'u', 'l', 'p', 'nfs')")
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO events (at, type, uri, label, person, via) VALUES (3, 'kept', 'u', 'l', 'p', 'smb')")
    assert [r["via"] for r in conn.execute("SELECT via FROM events ORDER BY at")] == ["mail", "smb"]
    assert "'smb'" in conn.execute("SELECT sql FROM sqlite_schema WHERE name = 'item'").fetchone()[0]
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
