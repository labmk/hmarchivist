"""Widgets (contract 2.22 §11, hmarchivist/widgets.py), checked by hmcontract's own validator: the
badge's count, and the last documents that came in, never the ones found in the tree."""
from conftest import auth
from hmcontract import widgets_errors

import fake
from hmarchivist import store
from test_flow import arch, run  # noqa: F401

A = auth("anna")


def test_the_last_filed_and_what_waits(arch):  # noqa: F811
    assert arch.get("/.well-known/hm-app.json").json()["widgets"] == "api/hm/widgets"
    before = arch.get("/api/hm/widgets", headers=A).json()
    assert widgets_errors(before) == [] and "recent" not in [c["id"] for c in before["cards"]]
    for name, data in (("a.pdf", fake.letter("Bank Musterbank", "Kontoauszug", "2026-01-31", "Finanzen")),
                       ("x.pdf", b"%PDF-1.4 broken")):
        arch.post("/api/hm/ingest", headers=A, files={"file": (name, data, "application/pdf")})
    run(arch)
    body = arch.get("/api/hm/widgets", headers=A).json()
    assert widgets_errors(body) == []
    cards = {c["id"]: c for c in body["cards"]}
    assert cards["to-check"]["data"]["value"] == str(len(store.badge(arch.conn)))
    assert cards["to-check"]["sensitivity"] == "personal"
    recent = cards["recent"]
    assert recent["sensitivity"] == "private", "it names documents"
    assert [r["uri"] for r in recent["data"]["rows"]] == [store.uri(r[0]) for r in arch.conn.execute(
        "SELECT id FROM item WHERE via = 'ingest' AND state = 'filed'")]
