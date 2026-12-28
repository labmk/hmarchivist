"""docs/architecture.md, "Routing": routing vectors, `classify`, `file`.

A fake embedder stands in for the model: a bag of hashed words, so a text about statements is near a
prompt about statements, deterministically and without a model. The reference math is recomputed here from
the vectors the app stored, so a score is checked against its definition and not against itself.
"""
import hashlib
import html
import json
import re
import sys
from pathlib import Path

import pytest
from conftest import auth, configure

import fake
from hmarchivist import models, mount, routing, settings, store, worker
from hmarchivist.main import _ascii_name
from test_flow import A, arch, run, send  # noqa: F401  (arch is a fixture)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "vendor" / "hmkit" / "tools"))
import hmcontract as hc  # noqa: E402  the kit's validators, to judge what the app answers

GOV = {**auth("hmc"), "Content-Type": "application/json"}
BOSS = {**auth("boss"), "Content-Type": "application/json"}
MODEL = "ollama/fake-embed"
DIM = 32


def fake_embed(value, text):
    v = [0.0] * DIM
    for w in re.findall(r"\w+", text.lower()):
        h = hashlib.sha256(w.encode()).digest()
        for k in range(DIM):
            v[k] += h[k] / 127.5 - 1
    return models.unit(v)


def set_embed(c, backend="ollama", model="fake-embed"):
    body = {"backend": backend} if backend == "none" else {"backend": backend, "model": model, "endpoint": None}
    configure(ai_embed=body)


def embed_all(c):
    n = 0
    while routing.embed_one(c.conn):
        n += 1
    return n


DOCS = [("Musterbank", "Kontoauszug Dezember", "Finanzen/Bank Musterbank", "statement"),
        ("Musterbank", "Kontoauszug November", "Finanzen/Bank Musterbank", "statement"),
        ("Grundschule Am Park", "Elternbrief Ausflug", "Schule/Grundschule Am Park", "school"),
        ("Stadtwerke Musterstadt", "Jahresabrechnung Strom", "Wohnen/Stadtwerke Musterstadt", "invoice"),
        ("Beispiel Versicherung", "Police Hausrat", "Finanzen/Versicherung/Beispiel Versicherung", "insurance")]


@pytest.fixture
def routed(arch, monkeypatch):  # noqa: F811
    """Five filed documents plus the four found in the tree, every one with a vector."""
    monkeypatch.setattr(models, "embed", fake_embed)
    set_embed(arch)
    arch.uris = {}
    for sender, subject, folder, kind in DOCS:
        arch.uris[subject] = send(arch, fake.letter(sender, subject, "2026-11-02", folder, kind=kind)).json()["from"]["uri"]
    run(arch)
    assert embed_all(arch) == 9
    return arch


def post(c, body, headers=GOV):
    return c.post("/api/hm/classify", headers=headers, content=json.dumps(body))


def vec_of(c, uri):
    r = c.conn.execute("SELECT dim, data FROM vector WHERE item_id = ?", (store.parse_uri(uri),)).fetchone()
    return routing.unpack(r["data"], r["dim"])


def zs(c, uri, prompts):
    other = fake_embed(None, routing.OTHER)
    return max(routing.dot(vec_of(c, uri), fake_embed(None, p)) for p in prompts) - routing.dot(vec_of(c, uri), other)


def pages(c, rules, limit, basis=None):
    out, after = [], None
    while True:
        body = {"all": True, "rulesets": rules, "limit": limit, "after": after, **({"basis": basis} if basis else {})}
        r = post(c, body)
        assert r.status_code == 200, r.text
        j = r.json()
        out.append(j)
        basis = basis or j["basis"]
        after = j["next"]
        if after is None:
            return out


# --- the vectors ------------------------------------------------------------------------------

def test_the_settings_declare_embed_text(client):
    s = {x["key"]: x for x in settings.items()}["ai_embed"]
    assert (s["type"], s["ref"], s["choices"], s["default"]) == ("purpose", "ai/embed.text", ["ollama", "openai"],
                                                                {"backend": "none"})
    set_embed(client, "openai", "text-embedding-3-small")
    assert settings.value("ai_embed")["model"] == "text-embedding-3-small"
    configure(ai_embed={"backend": "onnx", "model": "x"})   # HMC checks types only: the code does not take it
    assert settings.value("ai_embed") == {"backend": "none"}


def test_the_document_text_is_the_filing_fields_then_the_text(routed):
    row = routed.conn.execute("SELECT * FROM item WHERE id = ?", (store.parse_uri(routed.uris["Police Hausrat"]),)).fetchone()
    t = routing.document_text(row)
    assert t.startswith("Police Hausrat\nBeispiel Versicherung\ninsurance\nPolice Hausrat from Beispiel Versicherung.\n")
    assert "SUBJECT: Police Hausrat" in t
    long = dict(row) | {"text": "x" * 9000}
    assert t.count("x") == 0 and routing.document_text(long).endswith("x" * 4000) and "x" * 4001 not in routing.document_text(long)
    found = routed.conn.execute("SELECT * FROM item WHERE via = 'existing' ORDER BY id LIMIT 1").fetchone()
    assert found["text"] is None
    assert routing.document_text(found).endswith(f"{found['path']}\n{found['filename']}")


def test_every_filed_item_gets_a_unit_vector_and_a_new_model_makes_them_again(routed):
    rows = routed.conn.execute("SELECT * FROM vector").fetchall()
    assert len(rows) == 9 and {r["model"] for r in rows} == {MODEL} and {r["dim"] for r in rows} == {DIM}
    v = routing.unpack(rows[0]["data"], DIM)
    assert abs(routing.dot(v, v) - 1) < 1e-5
    assert routing.coverage(routed.conn, MODEL) == {"model": MODEL, "total": 9, "scored": 9, "missing": 0}
    set_embed(routed, model="second")
    assert routing.coverage(routed.conn, "ollama/second")["scored"] == 0   # the old vectors are ignored
    assert embed_all(routed) == 9
    rows = routed.conn.execute("SELECT model FROM vector").fetchall()
    assert len(rows) == 9 and {r["model"] for r in rows} == {"ollama/second"}   # replaced, never two per item


def test_off_embeds_nothing(arch, monkeypatch):  # noqa: F811
    calls = []
    monkeypatch.setattr(models, "embed", lambda v, t: calls.append(t))
    send(arch, fake.letter("A", "B", "2026-01-01", "Finanzen"))
    run(arch)
    assert routing.embed_one(arch.conn) is None and calls == []
    assert routing.coverage(arch.conn, None)["scored"] == 0


def test_only_a_filed_item_is_embedded(arch, monkeypatch):  # noqa: F811
    monkeypatch.setattr(models, "embed", fake_embed)
    set_embed(arch)
    send(arch, fake.letter("A", "B", "2026-01-01", "Finanzen"))   # waiting
    assert embed_all(arch) == 4   # the four found files, not the one waiting
    run(arch)
    assert embed_all(arch) == 1


def test_a_deleted_item_takes_its_vector(routed):
    uri = routed.uris["Police Hausrat"]
    assert routed.delete(f"/api/hm/resolve?uri={uri}", headers=A).status_code == 204
    assert routed.conn.execute("SELECT COUNT(*) FROM vector").fetchone()[0] == 8


def test_the_worker_embeds_when_idle_and_leaves_a_sick_model_alone(arch, monkeypatch):  # noqa: F811
    calls = []
    monkeypatch.setattr(models, "embed", lambda v, t: (calls.append(t), fake_embed(v, t))[1])
    set_embed(arch)
    w = worker.Worker(arch.data_dir / "hmarchivist.db", arch.root, arch.data_dir)
    while w._embed(arch.conn):
        pass
    assert routing.coverage(arch.conn, MODEL)["scored"] == 4 and len(calls) == 4

    def down(v, t):
        calls.append("down")
        raise models.Unavailable("no answer")
    monkeypatch.setattr(models, "embed", down)
    send(arch, fake.letter("A", "B", "2026-01-01", "Finanzen"))
    run(arch)
    n = len(calls)
    assert w._embed(arch.conn) is False and len(calls) == n + 1
    assert w._embed(arch.conn) is False and len(calls) == n + 1   # backed off: not asked again at once
    w._embed_at = 0
    monkeypatch.setattr(models, "embed", fake_embed)
    assert w._embed(arch.conn) is True


def test_a_text_over_the_context_is_halved_not_retried_forever(arch, monkeypatch):  # noqa: F811
    lengths = []

    def small(v, t):
        lengths.append(len(t))
        if len(t) > 300:
            raise models.TooLong("over")
        return fake_embed(v, t)
    monkeypatch.setattr(models, "embed", small)
    set_embed(arch)
    arch.conn.execute("UPDATE item SET text = ? WHERE id = (SELECT MIN(id) FROM item)", ("x " * 5000,))
    assert embed_all(arch) == 4
    assert lengths[0] > 300 and lengths[1] == lengths[0] // 2 and max(lengths[-3:]) <= 300

    def never(v, t):
        raise models.TooLong("over")
    monkeypatch.setattr(models, "embed", never)
    arch.conn.execute("DELETE FROM vector")
    with pytest.raises(models.TooLong):
        routing.embed_one(arch.conn)


def test_embed_goes_through_the_gateway_and_maps_its_refusals(monkeypatch):
    from hmarchivist import hmai
    seen, answer = [], {}

    class Gate:
        def embed(self, purpose, texts, job):
            seen.append((purpose, texts, job))
            if isinstance(answer["now"], Exception):
                raise answer["now"]
            return answer["now"]
    monkeypatch.setattr(models, "gateway", lambda: Gate())
    answer["now"] = {"vectors": [[3.0, 4.0]], "model": "ollama/m"}
    assert models.embed({"backend": "ollama", "model": "m"}, "hi") == [0.6, 0.8]
    assert seen[-1][:2] == ("embed.text", ["hi"]) and seen[-1][2].startswith("embed:")
    for err, want in ((hmai.TooLong("long"), models.TooLong), (hmai.NoModel("off"), models.Off),
                      (hmai.Unavailable("down"), models.Unavailable)):
        answer["now"] = err
        with pytest.raises(want):
            models.embed({"backend": "openai", "model": "e"}, "hi")
    answer["now"] = {"vectors": [[0, 0]]}
    with pytest.raises(models.Unavailable):
        models.embed({"backend": "ollama", "model": "m"}, "hi")
    with pytest.raises(models.Unavailable):
        models.embed({"backend": "onnx", "model": "m"}, "hi")


# --- the contract document --------------------------------------------------------------------

def test_the_document_declares_routing_and_validates(client):
    doc = client.get("/.well-known/hm-app.json").json()
    assert doc["contract"] == "2.25" and doc["classify"] == "api/hm/classify" and doc["file"] == "api/hm/file" and doc["attention"] == "api/hm/attention"
    assert "embed.text" in doc["ai"]["purposes"]
    assert hc.validate(doc) == [] and hc.routing_doc_errors(doc) == [] and hc.settings_errors({"schema": "hm-settings/1", "settings": doc["settings"]}) == [] and doc["managed_by"] == "hmc"
    assert "schema" not in doc["admin"] and "config" not in doc["admin"] and "users" not in doc["admin"]


# --- classify ---------------------------------------------------------------------------------

def test_single_zero_shot_is_max_prompt_cosine_over_a_document(routed):
    uri, prompts = routed.uris["Kontoauszug Dezember"], ["Kontoauszug Saldo", "bank statement"]
    r = post(routed, {"uri": uri, "rulesets": [{"id": "bank", "prompts": prompts}]})
    assert r.status_code == 200 and set(r.json()) == {"scores", "model"} and r.json()["model"] == MODEL
    assert r.json()["scores"]["bank"] == pytest.approx(zs(routed, uri, prompts), abs=1e-6)
    assert hc.classify_errors(r.json(), ["bank"]) == []
    other = post(routed, {"uri": routed.uris["Elternbrief Ausflug"], "rulesets": [{"id": "bank", "prompts": prompts}]})
    assert other.json()["scores"]["bank"] == pytest.approx(zs(routed, routed.uris["Elternbrief Ausflug"], prompts), abs=1e-6)


def test_prompt_vectors_are_cached_per_model(routed, monkeypatch):
    routing._PROMPTS.clear()
    seen = []
    monkeypatch.setattr(models, "embed", lambda v, t: (seen.append(t), fake_embed(v, t))[1])
    rules = [{"id": "bank", "prompts": ["Kontoauszug"]}]
    post(routed, {"uri": routed.uris["Police Hausrat"], "rulesets": rules})
    post(routed, {"uri": routed.uris["Police Hausrat"], "rulesets": rules})
    assert seen == ["Kontoauszug", routing.OTHER]
    set_embed(routed, model="second")   # another model's prompt vectors are another thing: asked again
    embed_all(routed)
    seen.clear()
    post(routed, {"uri": routed.uris["Police Hausrat"], "rulesets": rules})
    assert seen == ["Kontoauszug", routing.OTHER]


def test_paged_all_zero_shot_matches_single_and_covers_the_app(routed):
    rules = [{"id": "bank", "prompts": ["Kontoauszug Saldo"]}, {"id": "school", "prompts": ["Elternbrief Schule"]}]
    got = pages(routed, rules, 2)
    assert len(got) == 5 and [p["next"] for p in got][-1] is None and got[0]["next"] == str(got[0]["items"][-1]["from"]["uri"].rsplit("/", 1)[1])
    items = [i for p in got for i in p["items"]]
    assert len(items) == 9 and len({i["from"]["uri"] for i in items}) == 9
    ids = [int(i["from"]["uri"].rsplit("/", 1)[1]) for i in items]
    assert ids == sorted(ids)   # the app's stable id order, strictly after the last id
    assert all((p["total"], p["scored"], p["missing"], p["model"]) == (9, 9, 0, MODEL) for p in got)
    assert all(p["basis"] == got[0]["basis"] for p in got)
    assert set(got[0]["basis"]) == {"bank", "school"} and got[0]["basis"]["bank"] == {
        "model": MODEL, "method": "zero-shot", "scales": {}}
    for p in got:
        assert hc.classify_all_errors(p, ["bank", "school"], app="hmarchivist") == []
    by_uri = {i["from"]["uri"]: i for i in items}
    uri = routed.uris["Kontoauszug November"]
    one = post(routed, {"uri": uri, "rulesets": rules}).json()["scores"]
    assert one == by_uri[uri]["scores"]   # single and all answer the same score
    assert by_uri[uri]["sha256"] == routed.conn.execute("SELECT sha256 FROM item WHERE id = ?", (store.parse_uri(uri),)).fetchone()[0]
    assert by_uri[uri]["labels"] == ["statement"] and by_uri[routed.uris["Police Hausrat"]]["labels"] == ["insurance"]
    # a found file has no kind
    assert any("labels" not in i for i in items)
    # an empty final page is valid
    last = post(routed, {"all": True, "rulesets": rules, "after": str(max(ids))}).json()
    assert last["items"] == [] and last["next"] is None and last["scored"] == 9


def test_few_shot_uses_this_apps_own_examples_and_skips_foreign_ones(routed):
    ex = [routed.uris["Kontoauszug Dezember"], "hm://hmfoto/photo/3", "hm://hmarchivist/item/99999"]
    rules = [{"id": "bank", "examples": ex}]
    got = pages(routed, rules, 200)[0]
    b = got["basis"]["bank"]
    assert b["method"] == "few-shot" and b["scales"] == {} and b["model"] == MODEL
    assert len(b["example_centroid"]) == len(b["other_centroid"]) == DIM
    assert b["example_centroid"] == pytest.approx(vec_of(routed, routed.uris["Kontoauszug Dezember"]), abs=1e-6)
    assert abs(routing.dot(b["other_centroid"], b["other_centroid"]) - 1) < 1e-6
    v = vec_of(routed, routed.uris["Kontoauszug November"])
    want = routing.dot(v, b["example_centroid"]) - routing.dot(v, b["other_centroid"])
    mine = next(i for i in got["items"] if i["from"]["uri"] == routed.uris["Kontoauszug November"])
    assert mine["scores"]["bank"] == pytest.approx(want, abs=1e-6)
    assert hc.classify_all_errors(got, ["bank"], app="hmarchivist") == []


def test_combined_divides_each_margin_by_its_spread(routed):
    ex = [routed.uris["Kontoauszug Dezember"], routed.uris["Kontoauszug November"]]
    rules = [{"id": "bank", "prompts": ["Kontoauszug Saldo"], "examples": ex}]
    got = pages(routed, rules, 200)[0]
    b = got["basis"]["bank"]
    assert b["method"] == "combined" and set(b["scales"]) == {"zero_shot", "few_shot"} and all(x > 0 for x in b["scales"].values())
    uri = routed.uris["Jahresabrechnung Strom"]
    v = vec_of(routed, uri)
    fs = routing.dot(v, b["example_centroid"]) - routing.dot(v, b["other_centroid"])
    want = fs / b["scales"]["few_shot"] + zs(routed, uri, ["Kontoauszug Saldo"]) / b["scales"]["zero_shot"]
    assert next(i for i in got["items"] if i["from"]["uri"] == uri)["scores"]["bank"] == pytest.approx(want, abs=1e-5)
    assert post(routed, {"uri": uri, "rulesets": rules}).json()["scores"]["bank"] == pytest.approx(want, abs=1e-5)


def test_examples_without_prompts_or_prompts_alone_never_fabricate(routed):
    r = post(routed, {"uri": routed.uris["Police Hausrat"], "rulesets": [{"id": "x", "examples": ["hm://hmfoto/photo/3"]}]})
    assert r.status_code == 409 and r.json()["code"] == "no_examples"
    r = post(routed, {"all": True, "rulesets": [{"id": "x", "examples": ["hm://hmfoto/photo/3"], "prompts": ["Police"]}]})
    assert r.status_code == 200 and r.json()["basis"]["x"]["method"] == "zero-shot"   # no usable example: from the prompts


def test_a_supplied_basis_is_echoed_and_used_not_replaced(routed):
    ex = [routed.uris["Kontoauszug Dezember"], routed.uris["Kontoauszug November"]]
    rules = [{"id": "bank", "prompts": ["Kontoauszug Saldo"], "examples": ex}]
    first = pages(routed, rules, 200)[0]
    basis = first["basis"]
    # the target app holds none of the examples: it must score against the source's centroids all the same
    rules_at_target = [{"id": "bank", "prompts": ["Kontoauszug Saldo"], "examples": ["hm://hmfoto/photo/1"]}]
    again = post(routed, {"all": True, "rulesets": rules_at_target, "basis": basis}).json()
    assert again["basis"] == basis and again["items"] == first["items"]
    uri = routed.uris["Police Hausrat"]
    one = post(routed, {"uri": uri, "rulesets": rules_at_target, "basis": basis}).json()
    assert one["basis"] == basis and one["model"] == MODEL
    assert one["scores"] == next(i for i in first["items"] if i["from"]["uri"] == uri)["scores"]
    assert hc.classify_errors(one, ["bank"]) == []
    # paged with a supplied basis equals the issuing call, page by page
    assert [i for p in pages(routed, rules_at_target, 3, basis) for i in p["items"]] == first["items"]


def test_a_basis_of_another_model_or_size_is_refused(routed):
    rules = [{"id": "bank", "prompts": ["Kontoauszug"]}]
    uri = routed.uris["Police Hausrat"]
    r = post(routed, {"uri": uri, "rulesets": rules, "basis": {"bank": {"model": "ollama/other", "method": "zero-shot", "scales": {}}}})
    assert r.status_code == 409 and r.json()["code"] == "basis_model_mismatch"
    short = {"bank": {"model": MODEL, "method": "few-shot", "scales": {}, "example_centroid": [1.0, 0.0], "other_centroid": [0.0, 1.0]}}
    assert post(routed, {"uri": uri, "rulesets": rules, "basis": short}).status_code == 400
    assert post(routed, {"all": True, "rulesets": rules, "basis": short}).status_code == 400


def test_classify_refuses_what_the_contract_refuses(routed):
    ok = {"uri": routed.uris["Police Hausrat"], "rulesets": [{"id": "bank", "prompts": ["Kontoauszug"]}]}
    assert post(routed, ok, {**auth("anna"), "Content-Type": "application/json"}).status_code == 403
    assert routed.post("/api/hm/classify", content=json.dumps(ok), headers={"Content-Type": "application/json"}).status_code == 401
    assert routed.post("/api/hm/classify", headers={**auth("hmc"), "Content-Type": "text/plain"}, content=json.dumps(ok)).status_code == 415
    assert routed.post("/api/hm/classify", headers=GOV, content=b"not json").status_code == 415
    for bad in ({}, {"uri": ok["uri"]}, {**ok, "all": True}, {"all": True, "rulesets": ok["rulesets"], "limit": 501},
                {"all": True, "rulesets": ok["rulesets"], "limit": 0}, {**ok, "rulesets": [{"id": "Bad Id", "prompts": ["x"]}]},
                {**ok, "rulesets": [{"id": "a"}]}, {**ok, "limit": 5}, {"all": True, "rulesets": ok["rulesets"], "after": "a/b"},
                {"all": True, "rulesets": ok["rulesets"], "after": "abc"}, {**ok, "extra": 1}, []):
        assert post(routed, bad).status_code == 400, bad
    assert hc.classify_request_errors(ok) == []
    assert routed.post("/api/hm/classify", headers=GOV, content=b"x" * (2 * 1024 * 1024 + 10)).status_code == 413


def test_unknown_gone_and_foreign_uris_are_404(routed):
    rules = [{"id": "bank", "prompts": ["Kontoauszug"]}]
    for uri in ("hm://hmarchivist/item/99999", "hm://hmfoto/photo/3", "hm://hmarchivist/document/1"):
        assert post(routed, {"uri": uri, "rulesets": rules}).status_code == 404, uri
    iid = routed.conn.execute("SELECT id FROM item WHERE via = 'existing' LIMIT 1").fetchone()[0]
    routed.conn.execute("UPDATE item SET state = 'gone' WHERE id = ?", (iid,))
    assert post(routed, {"uri": store.uri(iid), "rulesets": rules}).status_code == 404


def test_off_is_409(routed):
    set_embed(routed, "none")
    r = post(routed, {"uri": routed.uris["Police Hausrat"], "rulesets": [{"id": "bank", "prompts": ["Kontoauszug"]}]})
    assert r.status_code == 409
    assert post(routed, {"all": True, "rulesets": [{"id": "bank", "prompts": ["Kontoauszug"]}]}).status_code == 409


def test_no_vectors_reports_the_coverage(arch, monkeypatch):  # noqa: F811
    monkeypatch.setattr(models, "embed", fake_embed)
    set_embed(arch)
    rules = [{"id": "bank", "prompts": ["Kontoauszug"]}]
    r = post(arch, {"all": True, "rulesets": rules})
    assert r.status_code == 409 and r.json()["code"] == "no_vectors"
    assert (r.json()["model"], r.json()["total"], r.json()["scored"], r.json()["missing"]) == (MODEL, 4, 0, 4)
    assert hc.classify_no_vectors_errors(r.json()) == []
    # partial coverage answers 200 with the real counts, and a single item without one is 409
    routing.embed_one(arch.conn)
    r = post(arch, {"all": True, "rulesets": rules})
    assert r.status_code == 200 and (r.json()["total"], r.json()["scored"], r.json()["missing"]) == (4, 1, 3) and len(r.json()["items"]) == 1
    send(arch, fake.letter("A", "B", "2026-01-01", "Finanzen"))   # waiting: nothing to score yet
    waiting = store.uri(arch.conn.execute("SELECT MAX(id) FROM item").fetchone()[0])
    r = post(arch, {"uri": waiting, "rulesets": rules})
    assert r.status_code == 409 and r.json()["code"] == "no_vectors" and r.json()["total"] == 4
    assert post(arch, {"all": True, "rulesets": rules, "limit": 500}).json()["total"] == 4   # a waiting item is not yet part of the count


def test_a_model_that_does_not_answer_is_503_not_a_guess(routed, monkeypatch):
    routing._PROMPTS.clear()
    monkeypatch.setattr(models, "embed", lambda v, t: (_ for _ in ()).throw(models.Unavailable("down")))
    r = post(routed, {"uri": routed.uris["Police Hausrat"], "rulesets": [{"id": "bank", "prompts": ["Kontoauszug"]}]})
    assert r.status_code == 503


# --- file -------------------------------------------------------------------------------------

def test_file_serves_the_original_bytes_waiting_and_filed(arch):  # noqa: F811
    data = fake.letter("Müller & Söhne", "Rechnung Größe", "2026-11-02", "Finanzen", kind="invoice")
    sha = hashlib.sha256(data).hexdigest()
    r = send(arch, data, name="Rechnung Müller.pdf")
    uri = r.json()["from"]["uri"]
    ev = arch.get("/api/hm/events", headers=auth("hmc")).json()["events"][-1]
    assert ev["sha256"] == sha and ev["from"]["uri"] == uri
    for stage in ("waiting", "filed"):
        got = arch.get("/api/hm/file", params={"uri": uri}, headers=auth("hmc"))
        assert got.status_code == 200 and got.content == data, stage
        assert got.headers["X-HM-Sha256"] == sha and got.headers["content-type"] == "application/pdf"
        assert hc.file_errors(200, got.headers, got.content, ev["sha256"]) == []
        cd = got.headers["content-disposition"]
        assert cd.startswith('attachment; filename="') and cd.isascii()
        assert arch.get("/api/hm/file", params={"uri": uri}, headers=auth("hmc")).content == data   # repeatable
        if stage == "waiting":
            run(arch)
            assert arch.get(f"/api/items/{store.parse_uri(uri)}", headers=A).json()["state"] == "filed"


def test_file_serves_a_failed_item_and_a_found_file(arch):  # noqa: F811
    bad = b"%PDF-1.4 broken"
    uri = arch.post("/api/hm/ingest", headers=A, files={"file": ("x.pdf", bad, "application/pdf")}).json()["from"]["uri"]
    run(arch)
    assert arch.get(f"/api/items/{store.parse_uri(uri)}", headers=A).json()["state"] == "failed"
    assert arch.get("/api/hm/file", params={"uri": uri}, headers=auth("hmc")).content == bad
    found = arch.get("/api/items?via=existing", headers=A).json()["items"][0]
    got = arch.get("/api/hm/file", params={"uri": found["uri"]}, headers=auth("hmc"))
    assert got.content == (arch.root / found["path"]).read_bytes()
    assert got.headers["X-HM-Sha256"] == hashlib.sha256(got.content).hexdigest() == found["sha256"]


def test_file_refuses_and_hides_what_it_should(arch):  # noqa: F811
    uri = send(arch, fake.letter("A", "B", "2026-01-01", "Finanzen")).json()["from"]["uri"]
    path = "/api/hm/file"
    assert arch.get(path, params={"uri": uri}, headers=A).status_code == 403            # a person
    assert arch.get(path, params={"uri": uri}).status_code == 401                        # nobody
    for bad in ("hm://hmarchivist/item/99999", "hm://hmfoto/photo/3", "nonsense", "", "hm://hmarchivist/document/1"):
        assert arch.get(path, params={"uri": bad}, headers=auth("hmc")).status_code == 404, bad
    assert arch.delete(f"/api/hm/resolve?uri={uri}", headers=A).status_code == 204
    assert arch.get(path, params={"uri": uri}, headers=auth("hmc")).status_code == 404   # since removed


def test_the_header_name_is_ascii_without_quote_slash_or_control():
    assert _ascii_name('a"b/c\\d\n.pdf') == "a_b_c_d_.pdf" and _ascii_name("Ärger Größe.pdf") == "_rger_Gr__e.pdf"
    assert _ascii_name("äö") == "item" and _ascii_name("") == "item" and _ascii_name("äö", "document") == "document"


# --- the feed waits for the vector ------------------------------------------------------------

def test_an_added_event_waits_for_its_vector_only_while_routing_is_on(arch, monkeypatch):  # noqa: F811
    monkeypatch.setattr(models, "embed", fake_embed)
    hmc = auth("hmc")
    send(arch, fake.letter("A", "B", "2026-01-01", "Finanzen"))
    assert len(arch.get("/api/hm/events", headers=hmc).json()["events"]) == 1   # routing off: as before
    set_embed(arch)
    ev = arch.get("/api/hm/events", headers=hmc).json()
    assert ev == {"events": [], "cursor": "0"}   # waiting to be read: HMC would be told no_vectors
    run(arch)
    assert arch.get("/api/hm/events", headers=hmc).json()["events"] == []   # read, not yet embedded
    embed_all(arch)
    ev = arch.get("/api/hm/events", headers=hmc).json()
    assert [e["type"] for e in ev["events"]] == ["added"] and ev["cursor"] == ev["events"][-1]["id"]


def test_the_feed_keeps_its_order_and_a_late_event_is_released(arch, monkeypatch):  # noqa: F811
    monkeypatch.setattr(models, "embed", fake_embed)
    hmc = auth("hmc")
    set_embed(arch)
    u1 = send(arch, fake.letter("A", "Eins", "2026-01-01", "Finanzen")).json()["from"]["uri"]
    run(arch)
    embed_all(arch)
    u2 = send(arch, fake.letter("B", "Zwei", "2026-01-02", "Finanzen")).json()["from"]["uri"]
    arch.delete(f"/api/hm/resolve?uri={u1}", headers=A)   # a `removed` event after the held one
    ev = arch.get("/api/hm/events", headers=hmc).json()
    assert [e["type"] for e in ev["events"]] == ["added"] and ev["events"][0]["from"]["uri"] == u1   # u2 holds the rest back
    assert ev["cursor"] == ev["events"][0]["id"]
    assert arch.get("/api/hm/events", params={"after": ev["cursor"]}, headers=hmc).json()["events"] == []
    store.EVENT_HOLD, saved = 0, store.EVENT_HOLD
    try:
        late = arch.get("/api/hm/events", params={"after": ev["cursor"]}, headers=hmc).json()["events"]
    finally:
        store.EVENT_HOLD = saved
    assert [(e["type"], e["from"]["uri"]) for e in late] == [("added", u2), ("removed", u1)]   # never held forever


# --- kind rules (contract 2.4 `kinds`) --------------------------------------------------------

def kinds(c, headers=None, **params):
    return c.get("/api/hm/kinds", params=params, headers=headers or auth("hmc"))


def test_kinds_answers_every_kind_with_its_suggestion_and_no_route_by_default(arch):  # noqa: F811
    doc = arch.get("/.well-known/hm-app.json").json()
    assert doc["kinds"] == "api/hm/kinds" and hc.validate(doc) == [] and hc.routing_doc_errors(doc) == []
    r = kinds(arch)
    assert r.status_code == 200 and hc.kinds_errors(r.json()) == []
    got = {k["kind"]: k for k in r.json()["kinds"]}
    assert list(got) == list(settings.KINDS) and len(got) == 21
    assert all(k["route"] == [] for k in got.values())
    assert got["statement"]["suggest"] == ["hmfin"] and got["booking"]["suggest"] == ["hmtrip"]
    assert got["kita"]["suggest"] == ["hmbi"] and got["letter"]["suggest"] == [] and got["other"]["suggest"] == []


def test_a_set_route_is_the_kinds_route_and_the_suggestion_stays(arch):  # noqa: F811
    store.set_route(arch.conn, "statement", "hmfin")
    store.set_route(arch.conn, "booking", "hmbi")
    got = {k["kind"]: k for k in kinds(arch).json()["kinds"]}
    assert got["statement"]["route"] == ["hmfin"] and got["statement"]["suggest"] == ["hmfin"]
    assert got["booking"]["route"] == ["hmbi"] and got["booking"]["suggest"] == ["hmtrip"]
    assert got["invoice"]["route"] == []


def test_hmc_reports_each_kind_rules_state_and_the_board_link_shows_it(arch):  # noqa: F811
    """Contract 2.5: HMC posts every kind rule and its state; the Kind -> App link is dashed amber
    while Trying or unreported, green once Live, grey when Stopped, and reset when its app changes."""
    from hmarchivist import board
    store.set_route(arch.conn, "statement", "hmfin")
    store.set_route(arch.conn, "booking", "hmtrip")
    tone = lambda k: next(l["tone"] for l in board.build(arch.conn)["links"]
                          if l["from"] == f"k:{k}" and l["to"].startswith("a:"))
    assert tone("statement") == tone("booking") == "trying"      # HMC has said nothing yet
    post = lambda body, h=None: arch.post("/api/hm/kinds", json=body, headers=h or auth("hmc"))
    rules = [{"kind": "statement", "app": "hmfin", "state": "live"}, {"kind": "booking", "app": "hmtrip", "state": "stopped"}]
    assert post({"rules": rules}).status_code == 204
    assert (tone("statement"), tone("booking")) == ("person", "off")
    assert post({"rules": [rules[0]]}).status_code == 204         # booking's rule is gone in HMC
    assert (tone("statement"), tone("booking")) == ("person", "trying")
    store.set_route(arch.conn, "statement", "hmfin")             # the same link again keeps its state
    assert tone("statement") == "person"
    store.set_route(arch.conn, "statement", "hmbi")              # another app: HMC has not seen it
    assert tone("statement") == "trying"
    assert post({"rules": [{**rules[0], "state": "Live"}]}).status_code == 400
    assert post({"rules": rules}, A).status_code == 403


def test_kinds_refuses_a_person_and_an_anonymous_call(arch):  # noqa: F811
    assert kinds(arch, headers=A).status_code == 403 and kinds(arch, headers=A, kind="statement").status_code == 403
    assert arch.get("/api/hm/kinds").status_code == 401


def test_a_kind_pages_its_filed_items_in_id_order(arch):  # noqa: F811
    uris = [send(arch, fake.letter("Musterbank", f"Kontoauszug {n}", "2026-11-02", "Finanzen/Bank", kind="statement"))
            .json()["from"]["uri"] for n in range(3)]
    send(arch, fake.letter("Grundschule Am Park", "Elternbrief", "2026-09-01", "Schule", kind="school"))
    assert kinds(arch, kind="statement").json() == {"items": [], "next": None}   # nothing is filed yet
    run(arch)
    seen, after = [], None
    for _ in range(5):
        r = kinds(arch, kind="statement", limit=2, **({"after": after} if after else {}))
        assert r.status_code == 200
        j = r.json()
        assert hc.kind_items_errors(j, mount.NAME, 2) == []
        seen += [i["from"]["uri"] for i in j["items"]]
        after = j["next"]
        if after is None:
            break
    assert seen == uris and all(i["sha256"] for i in j["items"])
    assert [i["from"]["uri"] for i in kinds(arch, kind="school").json()["items"]] != []
    assert kinds(arch, kind="letter").json() == {"items": [], "next": None}


def test_kinds_refuses_an_unknown_kind_and_bad_bounds(arch):  # noqa: F811
    for params in ({"kind": "nonsense"}, {"kind": "statement", "limit": 0}, {"kind": "statement", "limit": 501},
                   {"kind": "statement", "after": "x1"}, {"kind": "statement", "after": "-1"}):
        assert kinds(arch, **params).status_code == 400, params
    assert kinds(arch, kind="statement", limit=500).status_code == 200


def test_an_added_event_carries_the_kind_and_a_removed_one_does_not(arch):  # noqa: F811
    uri = send(arch, fake.letter("Musterbank", "Kontoauszug", "2026-11-02", "Finanzen/Bank", kind="statement")).json()["from"]["uri"]
    run(arch)
    body = arch.get("/api/hm/events", headers=auth("hmc")).json()
    assert hc.events_errors(body, mount.NAME) == []
    assert [(e["type"], e.get("kind")) for e in body["events"]] == [("added", "statement")]
    arch.delete(f"/api/hm/resolve?uri={uri}", headers=A)
    body = arch.get("/api/hm/events", params={"after": body["cursor"]}, headers=auth("hmc")).json()
    assert hc.events_errors(body, mount.NAME) == []
    assert [e["type"] for e in body["events"]] == ["removed"] and "kind" not in body["events"][0]


def test_an_item_without_a_kind_has_an_added_event_without_one(arch):  # noqa: F811
    send(arch, fake.letter("A", "B", "2026-01-01", "Finanzen"))
    ev = arch.get("/api/hm/events", headers=auth("hmc")).json()["events"][0]
    assert ev["type"] == "added" and "kind" not in ev


# --- the Rules page ---------------------------------------------------------------------------

def test_operations_shows_the_apps_and_the_vector_coverage(arch, monkeypatch):  # noqa: F811
    monkeypatch.setattr(models, "embed", fake_embed)
    store.set_route(arch.conn, "statement", "hmfin")
    page = arch.get("/ops", headers=A).text
    assert 'href="/_hmc/routing">Routing in HMC</a>' in page and 'data-node="a:hmfin"' in page
    assert "Routing vectors are off in HMC&#x27;s Models" in page and 'light fair' in page
    set_embed(arch)
    page = arch.get("/ops", headers=A).text
    assert f"0 of 4 documents have routing vectors ({MODEL})" in page and "light fair" in page
    embed_all(arch)
    page = arch.get("/ops", headers=A).text
    assert f"4 of 4 documents have routing vectors ({MODEL})" in page and "light good" in page


def link(c, a, z, **more):
    return c.post("/ops/link", headers=auth("boss"), data={"from": a, "to": z, **more}, follow_redirects=False)


def test_a_kind_linked_to_an_app_on_the_board_is_its_route(arch):  # noqa: F811
    page = arch.get("/ops", headers=A).text
    assert "Copied to" in page and 'data-accept="f: n: a:"' in page
    for app in ("hmfin", "hmtrip", "hmbi"):   # every suggested app is a node, so a first link can be drawn
        assert f'data-node="a:{app}"' in page
    assert 'class="node rb-node app suggest"' in page   # none routed: all dashed, offered
    assert link(arch, "k:statement", "a:hmfin").status_code == 303
    assert store.routes(arch.conn) == {"statement": "hmfin"}
    assert {k["kind"]: k["route"] for k in kinds(arch).json()["kinds"]}["statement"] == ["hmfin"]
    page = arch.get("/ops", headers=A).text
    assert '"from":"k:statement","to":"a:hmfin","tone":"trying"' in html.unescape(page)
    assert '<div class="node rb-node app" data-node="a:hmfin">' in page   # routed: solid
    link(arch, "k:statement", "a:hmbi")   # one app per kind: the new link replaces the old
    assert store.routes(arch.conn) == {"statement": "hmbi"}
    assert {k["kind"]: k["route"] for k in kinds(arch).json()["kinds"]}["statement"] == ["hmbi"]
    link(arch, "k:statement", "a:hmbi", on="1")   # the board's own on=1 twice leaves it
    assert store.routes(arch.conn) == {"statement": "hmbi"}
    link(arch, "k:statement", "a:hmbi")   # a second drag toggles it off
    assert store.routes(arch.conn) == {} and all(k["route"] == [] for k in kinds(arch).json()["kinds"])
    link(arch, "k:statement", "a:hmfin", on="0")   # nothing there: nothing to remove
    assert store.routes(arch.conn) == {}
    assert "not_linked" not in link(arch, "k:nonsense", "a:hmfin").headers["location"]
    assert store.routes(arch.conn) == {}


def test_a_route_is_set_by_an_admin_only_and_no_setting_names_it(arch):  # noqa: F811
    r = arch.post("/ops/link", headers=A, data={"from": "k:statement", "to": "a:hmfin"}, follow_redirects=False)
    assert r.status_code in (401, 403) and store.routes(arch.conn) == {}
    assert "routes" not in [s["key"] for s in settings.items()]


def test_the_board_shows_a_suggestion_as_a_dashed_hint_on_the_app(arch):  # noqa: F811
    page = arch.get("/ops", headers=A).text
    assert 'class="faint suggest"' in page and "booking, id" in page   # hmtrip's suggested kinds
    store.set_route(arch.conn, "booking", "hmtrip")
    page = arch.get("/ops", headers=A).text
    assert "booking, id" not in page and '>id</span>' in page   # the routed pair is no hint; `id` still is
