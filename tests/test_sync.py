"""The carried copy (contract 2.25 §16: hmarchivist/carried.py, idempotency.py, stage.py, sync.py) and the
views of documents and rules (views.py). Invented data."""
import hashlib
import time
import uuid

import hmcontract as hc
import pytest
from conftest import AUD, JWKS, auth
from fastapi.testclient import TestClient

import fake
from hmarchivist import carried, stage, store
from hmarchivist.main import create_app
from test_flow import A, arch, run, send  # noqa: F401  (arch is a fixture)

RULE, ITEM, STAGE = "/api/hm/items/rule", "/api/hm/items/item", "/api/hm/stage"


def walk(client, since=None, limit=2, sub="anna"):
    params, out = {"limit": limit} | ({} if since is None else {"since": since}), []
    while True:
        r = client.get("/api/hm/sync", params=params, headers=auth(sub))
        assert r.status_code == 200, r.text
        body = r.json()
        assert hc.sync_page_errors(body, "hmarchivist", ["rule"]) == []
        out += body["changes"]
        if body["next"] is None:
            assert len({c["uri"] for c in out}) == len(out)   # one entry per item
            return body["as_of"], out
        params = {"after": body["next"], "limit": limit}


def rule(client, sender="Nordlicht Energie", folder="Haus/Strom", **headers):
    r = client.post(RULE, headers={**A, **headers}, json={"sender": sender, "folder": folder})
    assert r.status_code == 201, r.text
    return r


def put(client, data, uid=None, sha=None, mime="application/pdf", sub="anna"):
    uid = uid or str(uuid.uuid4())
    return uid, client.put(f"{STAGE}/{uid}", headers=auth(sub), files={"file": ("brief.pdf", data, mime)},
                           data={"sha256": sha or hashlib.sha256(data).hexdigest()})


def test_the_views_and_the_sync_are_declared_and_validate(client):
    doc = client.get("/.well-known/hm-app.json").json()
    views = client.get("/api/hm/views", headers=A).json()
    assert doc["sync"] == {"url": "api/hm/sync", "kinds": ["rule"], "stage": "api/hm/stage"}
    assert hc.validate(doc) == [] and hc.views_errors(views, doc) == [] and hc.sync_doc_errors(doc, views) == []
    for path in ("/api/hm/views", "/api/hm/sync", "/api/hm/documents", "/api/hm/rules"):
        assert client.get(path).status_code == 401, path


def test_a_snapshot_holds_every_rule_as_its_detail_path_answers_it(client):
    ids = [rule(client, s).json()["id"] for s in ("Nordlicht", "Zahnarzt Weber", "Stadtwerke")]
    _, changes = walk(client)
    assert {c["uri"] for c in changes} == {f"hm://hmarchivist/rule/{i}" for i in ids}
    for c in changes:
        assert client.get(f"/api/hm/rules/{c['item']['id']}", headers=A).json() == c["item"]
        got = client.get("/api/hm/resolve", params={"uri": c["uri"]}, headers=A)
        assert got.json()["label"] == c["item"]["sender"] and got.json()["kind"] == "rule"
    first = client.get("/api/hm/rules?limit=2", headers=A).json()
    rest = client.get(f"/api/hm/rules?limit=2&after={first['next']}", headers=A).json()
    assert [i["id"] for i in first["items"] + rest["items"]] == ids[::-1] and rest["next"] is None


def test_changes_carry_only_what_moved(client):
    rid = rule(client).json()["id"]
    other = rule(client, "Stadtwerke").json()["id"]
    at, _ = walk(client)
    client.conn.execute("UPDATE rule SET hits = hits + 1, last_hit = 5")   # as every filing does
    client.conn.execute("UPDATE rule SET active = active")
    store.add(client.conn, client.data_dir, "anna", fake.pdf(["Ein Brief"]), "b.pdf", "application/pdf", None, "ui")
    assert walk(client, at) == (at, [])   # a document is not walked and does not move the cursor
    client.conn.execute("UPDATE rule SET folder = 'Haus' WHERE id = ?", (rid,))   # as the worker does
    client.conn.execute("DELETE FROM rule WHERE id = ?", (other,))
    _, changes = walk(client, at)
    assert changes[0]["item"]["folder"] == "Haus" and changes[1]["uri"].endswith(f"/{other}") and changes[1]["deleted"]
    assert len(walk(client)[1]) == 1   # a snapshot has no tombstones


def test_malformed_queries_are_400_and_an_unknown_cursor_410(client):
    rule(client)
    at, _ = walk(client)
    for bad in ({"since": "x"}, {"after": "1.2"}, {"after": ".."}, {"limit": "0"}, {"limit": "501"}):
        assert client.get("/api/hm/sync", params=bad, headers=A).status_code == 400, bad
    assert client.get("/api/hm/sync", params={"since": at + 1}, headers=A).status_code == 410
    for bad in ("documents?limit=0", "documents?after=x", "documents?state=gone", "documents?kind=x", "rules?after=-1"):
        assert client.get(f"/api/hm/{bad}", headers=A).status_code == 400, bad


def test_after_a_restore_an_earlier_cursor_is_410_whatever_was_written_since(client, tmp_path):
    rid = rule(client).json()["id"]
    kept, _ = walk(client)
    other = tmp_path / "restored"
    other.mkdir()
    client.conn.execute("VACUUM INTO ?", (str(other / "hmarchivist.db"),))
    client.conn.execute("UPDATE rule SET folder = 'Weg' WHERE id = ?", (rid,))
    lost, _ = walk(client, kept)
    time.sleep(0.05)
    app = create_app(other, JWKS, AUD, worker=False)
    with TestClient(app) as c:
        assert c.get("/api/hm/sync", params={"since": lost}, headers=A).status_code == 410
        app.state.conn.execute("UPDATE rule SET folder = 'Neu' WHERE id = ?", (rid,))
        at, changes = walk(c, kept)   # the copy already knew this one
        assert len(changes) == 1 and at > lost
        assert c.get("/api/hm/sync", params={"since": lost}, headers=A).status_code == 410


def test_rows_from_before_the_log_get_theirs_at_the_next_start(client):
    rule(client)
    store.add(client.conn, client.data_dir, "anna", fake.pdf(["Ein Brief"]), "b.pdf", "application/pdf", None, "ui")
    for name in carried.TRIGGERS:
        client.conn.execute(f"DROP TRIGGER {name}")
    client.conn.execute("DELETE FROM sync_log")
    assert carried.install(client.conn) == 2 and carried.install(client.conn) == 0
    assert len(walk(client)[1]) == 1


def test_the_write_headers(client):
    r, again = (rule(client, **{"Idempotency-Key": "one"}) for _ in range(2))
    assert r.json() == again.json() and client.conn.execute("SELECT count(*) FROM rule").fetchone()[0] == 1
    assert client.post(RULE, headers={**A, "Idempotency-Key": "one"}, json={"sender": "x", "folder": "y"}).status_code == 409
    path, tag = f"{RULE}/{r.json()['id']}", r.headers["etag"]
    assert r.headers["location"] == f"hm://hmarchivist/rule/{r.json()['id']}"
    e = client.patch(path, headers={**A, "If-Match": tag}, json={"active": False})
    assert e.json()["active"] is False and e.json()["folder"] == "Haus/Strom" and e.headers["etag"] != tag
    late = client.patch(path, headers={**A, "If-Match": tag}, json={"folder": "late"})
    assert late.status_code == 412 and late.json()["current"] == e.json() and late.headers["etag"] == e.headers["etag"]
    for bad in ({"active": 1}, {"folder": " / "}, {"sender": "x"}):
        assert client.patch(path, headers=A, json=bad).status_code == 400, bad
    assert client.patch(path, headers={**A, "If-Match": "3"}, json={}).status_code == 400
    assert client.patch(path, headers=A, content='{"active": true}').status_code == 415
    assert client.delete(path, headers={**A, "If-Match": e.headers["etag"]}).status_code == 204
    gone = client.delete(path, headers={**A, "If-Match": e.headers["etag"]})
    assert gone.status_code == 410 and gone.json()["tombstone"]["deleted"] is True
    assert client.delete(path, headers=A).status_code == client.patch(f"{RULE}/x", headers=A, json={}).status_code == 404


def test_a_folder_a_person_names_makes_a_learned_rule_theirs(client):
    rid = rule(client).json()["id"]
    client.conn.execute("UPDATE rule SET source = 'learned'")
    same = client.patch(f"{RULE}/{rid}", headers=A, json={"folder": "Haus/Strom", "active": False})
    assert same.json()["source"] == "learned"
    assert client.patch(f"{RULE}/{rid}", headers=A, json={"folder": "Haus"}).json()["source"] == "manual"


def test_a_staged_file_becomes_a_document_once(client):
    data = fake.pdf(["Rechnung"])
    uid, r = put(client, data)
    assert r.status_code == 201 and r.json()["attached"] is None
    assert put(client, data, uid)[1].status_code == 200 and put(client, data + b"x", uid)[1].status_code == 409
    assert put(client, data, sha="0" * 64)[1].status_code == 400
    assert client.get(f"{STAGE}/{uid}", headers=auth("ben")).status_code == 404
    assert client.post(ITEM, headers=auth("ben"), json={"file": uid}).status_code == 400   # another's
    new = client.post(ITEM, headers={**A, "Idempotency-Key": "k"}, json={"file": uid})
    assert new.status_code == 201 and new.json()["state"] == "waiting" and new.json()["name"] == "brief.pdf"
    uri = f"hm://hmarchivist/item/{new.json()['id']}"
    assert new.headers["location"] == uri == client.get(f"{STAGE}/{uid}", headers=A).json()["attached"]
    assert client.post(ITEM, headers={**A, "Idempotency-Key": "k"}, json={"file": uid}).json() == new.json()
    assert client.post(ITEM, headers=A, json={"file": uid}).status_code == 409
    assert client.delete(f"{STAGE}/{uid}", headers=A).status_code == 409
    assert client.get("/" + new.json()["file"]["path"], headers=A).content == data
    assert not [p for p in (client.data_dir / "stages").rglob("*") if p.is_file()]
    uid, _ = put(client, data)   # the same bytes again are the document already held
    assert client.post(ITEM, headers=A, json={"file": uid}).json()["id"] == new.json()["id"]


def test_a_stage_that_does_not_fit_is_refused(client):
    uid, _ = put(client, b"hello", mime="text/plain")
    assert client.post(ITEM, headers=A, json={"file": uid}).status_code == 400
    assert client.delete(f"{STAGE}/{uid}", headers=A).status_code == 204
    uid, _ = put(client, fake.pdf(["alt"]))
    client.conn.execute("UPDATE stage SET put_at = put_at - ?", (stage.DAYS * 86400 + 1,))
    assert client.post(ITEM, headers=A, json={"file": uid}).status_code == 410
    assert stage.sweep(client.conn, client.data_dir) == 1
    assert client.get(f"{STAGE}/{uid}", headers=A).status_code == 404


def test_a_filed_document_is_moved_renamed_and_deleted(arch):  # noqa: F811
    r = send(arch, fake.letter("Praxis Beispiel", "Befund", "2026-10-01", "Gesundheit/Praxis Beispiel"))
    iid = store.parse_uri(r.json()["from"]["uri"])
    path = f"{ITEM}/{iid}"
    assert arch.patch(path, headers=A, json={"folder": "Haus"}).status_code == 400   # not read yet
    run(arch)
    got = arch.get(f"/api/hm/documents/{iid}", headers=A).json()
    assert got["state"] == "filed" and got["folder"] and got in arch.get("/api/hm/documents?state=filed", headers=A).json()["items"]
    tag = arch.patch(path, headers=A, json={"name": "Neu"}).headers["etag"]
    moved = arch.patch(path, headers={**A, "If-Match": tag}, json={"folder": "Finanzen/Versicherung"})
    assert moved.status_code == 200, moved.text
    assert moved.json()["folder"] == "Finanzen/Versicherung" and moved.json()["name"] == "Neu.pdf"
    assert arch.patch(path, headers={**A, "If-Match": tag}, json={"name": "x"}).status_code == 412
    assert arch.post(path, headers=A, json={}).status_code == 400   # it did not fail
    arch.conn.execute("UPDATE item SET state = 'failed', error = 'x' WHERE id = ?", (iid,))
    assert arch.post(path, headers=A, json={}).json()["state"] == "waiting"
    arch.conn.execute("UPDATE item SET state = 'filed', via = 'existing' WHERE id = ?", (iid,))
    assert arch.delete(path, headers=A).status_code == 400   # a file of the tree stays a person's
    arch.conn.execute("UPDATE item SET via = 'ui' WHERE id = ?", (iid,))
    assert arch.delete(path, headers=A).status_code == 204
    assert arch.get(f"/api/hm/documents/{iid}", headers=A).status_code == 404
