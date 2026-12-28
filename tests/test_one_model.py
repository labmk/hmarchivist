"""docs/architecture.md, "Learning": one placement model, from what is already filed. Rules come from
two consistent placements by a person, keyed by sender and person; File again proposes nothing a
person's placement contradicts; a described folder shows on Rules."""

from conftest import auth

import fake
from hmarchivist import notes, refile, store
from test_layout import send
from test_watcher import fresh  # noqa: F401

A = auth("anna")


def test_one_move_proposes_no_rule_and_moves_nothing_after_it(fresh):  # noqa: F811
    # The Siemens case (2026-11-28): one letter moved to another person's folder pulled every other.
    a = send(fresh, fake.letter("Beispiel Werk AG", "Lohn Januar", "2026-01-28", "x", kind="payslip"))
    b = send(fresh, fake.letter("Beispiel Werk AG", "Lohn Februar", "2026-02-28", "x", kind="payslip"))
    (fresh.root / "Work" / "Ben").mkdir(parents=True)
    store.move(fresh.conn, fresh.root, "anna", a["id"], "Work/Ben")
    assert store.rules(fresh.conn) == []
    refile.check(fresh.conn)
    assert b["id"] not in {m["item"] for m in refile.proposed(fresh.conn)}


def test_a_person_s_placement_stops_file_again_from_moving_the_sender_elsewhere(fresh):  # noqa: F811
    a = send(fresh, fake.letter("Beispiel Werkstatt", "Rechnung", "2026-10-02", "x", kind="invoice"))
    b = send(fresh, fake.letter("Beispiel Werkstatt", "Rechnung 2", "2026-10-09", "x", kind="invoice"))
    store.move(fresh.conn, fresh.root, "anna", a["id"], "Purchases")
    (fresh.root / "Car").mkdir()
    store.scan(fresh.conn, fresh.root)
    notes.want(fresh.conn, "Car")
    notes.accept(fresh.conn, "Car", "Werkstatt Rechnung Inspektion Reifen", "anna")
    assert store.contradicted(fresh.conn, store.item(fresh.conn, b["id"]), "Car")
    refile.check(fresh.conn)
    assert refile.proposed(fresh.conn) == []


def test_a_described_folder_shows_in_its_details(fresh):  # noqa: F811
    (fresh.root / "Werkstatt").mkdir()   # not a default area name: "Auto" is one now
    store.scan(fresh.conn, fresh.root)
    notes.want(fresh.conn, "Werkstatt")
    notes.accept(fresh.conn, "Werkstatt", "Werkstatt Inspektion Reifen", "anna")
    d = fresh.get("/ops/details", params={"path": "Werkstatt"}, headers=A).json()
    assert d["state"] == "accepted" and d["description"] == "Werkstatt Inspektion Reifen"
