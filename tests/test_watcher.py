"""docs/architecture.md, "Learning": the watcher. A file a person moved or put into the layout on a
synced device is their placement: an example, never proposed to move, and read where it lies."""
import os

import pytest
from conftest import auth

import fake
from hmarchivist import layout, refile, store, worker
from test_layout import _model_on, send

A = auth("anna")


@pytest.fixture
def fresh(client, monkeypatch):
    _model_on(client, monkeypatch)
    client.root = client.app.state.root
    assert layout.fresh(client.conn, client.root)
    store.scan(client.conn, client.root)
    return client


def _read_here(c):
    n = 0
    while store.read_here(c.conn, c.root, lambda d, m, f: worker.read(c.conn, d, m, None, f)) is not None:
        n += 1
    return n


def _examples(c):
    return [dict(r) for r in c.conn.execute("SELECT folder, source, sender, kind FROM example ORDER BY id")]


def test_a_file_put_into_the_layout_is_read_where_it_lies(fresh):
    d = fresh.root / "Bank" / "Musterbank"
    d.mkdir(parents=True)
    (d / "scan from the phone.pdf").write_bytes(
        fake.letter("Musterbank", "Kontoauszug", "2026-10-31", "x", kind="statement"))
    out = store.scan(fresh.conn, fresh.root)
    assert (out["added"], out["by_person"]) == (1, 1)
    assert _read_here(fresh) == 1
    i = fresh.conn.execute("SELECT * FROM item WHERE path LIKE 'Bank/Musterbank/%'").fetchone()
    assert i["path"] == "Bank/Musterbank/scan from the phone.pdf"          # neither moved nor renamed
    assert (i["filed_by"], i["counterparty"], i["kind"], i["read_here"]) == ("person", "Musterbank", "statement", 0)
    assert _examples(fresh) == [{"folder": "Bank/Musterbank", "source": "added", "sender": "musterbank",
                                 "kind": "statement"}]
    assert _read_here(fresh) == 0                                            # once


def test_a_file_moved_by_hand_is_a_person_s_placement_and_never_proposed(fresh):
    i = send(fresh, fake.letter("Musterbank", "Kontoauszug", "2026-10-31", "x", kind="statement"))
    assert i["filed_by"] != "person"
    other = fresh.root / "Bank" / "Sparbuch"
    other.mkdir(parents=True)
    os.rename(fresh.root / i["path"], other / "auszug.pdf")
    out = store.scan(fresh.conn, fresh.root)
    assert (out["moved"], out["by_person"]) == (1, 1)
    again = store.item(fresh.conn, i["id"])
    assert (again["path"], again["filed_by"]) == ("Bank/Sparbuch/auszug.pdf", "person")
    assert _examples(fresh) == [{"folder": "Bank/Sparbuch", "source": "moved", "sender": "musterbank",
                                 "kind": "statement"}]
    refile.check(fresh.conn)
    assert not refile.proposed(fresh.conn)


def test_a_rename_in_place_or_a_move_into_unsorted_teaches_nothing(fresh):
    i = send(fresh, fake.letter("Musterbank", "Kontoauszug", "2026-10-31", "x", kind="statement"))
    here = fresh.root / i["path"]
    os.rename(here, here.with_name("renamed.pdf"))
    unsorted = fresh.root / layout.unsorted(fresh.conn)
    unsorted.mkdir(parents=True, exist_ok=True)
    j = send(fresh, fake.letter("Stadtwerke", "Abschlag", "2026-10-01", "x", kind="utility"))
    os.rename(fresh.root / j["path"], unsorted / "later.pdf")
    out = store.scan(fresh.conn, fresh.root)
    assert (out["moved"], out["by_person"]) == (2, 0)
    assert not _examples(fresh)


def test_a_move_in_the_app_is_an_example_too(fresh):
    i = send(fresh, fake.letter("Musterbank", "Kontoauszug", "2026-10-31", "x", kind="statement"))
    (fresh.root / "Bank" / "Sparbuch").mkdir(parents=True)
    r = fresh.post(f"/api/items/{i['id']}/move", headers={**A, "Content-Type": "application/json"},
                   json={"folder": "Bank/Sparbuch"})
    assert r.status_code == 200, r.text
    assert [e["source"] for e in _examples(fresh)] == ["app"]


def test_the_first_scan_takes_nothing_as_a_person_s(client, monkeypatch):
    _model_on(client, monkeypatch)
    root = client.app.state.root
    fake.build(root)
    out = store.scan(client.conn, root)
    assert out["added"] > 0 and out["by_person"] == 0
    assert not client.conn.execute("SELECT 1 FROM item WHERE read_here = 1").fetchone()
