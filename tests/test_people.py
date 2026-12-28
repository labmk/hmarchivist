"""docs/architecture.md, "People": the model names anyone a document is about, the name is a person
proposed to HMC, and a rename, a binding or an ignore rewrites every place the name is written
(contract 2.8 `people`). Every name here is invented."""
import json

import pytest
from conftest import auth, household

import fake
import hmcontract as hc
from hmarchivist import layout, models, persons, runtime, store, worker

A = auth("anna")
GOV = {**auth("hmc"), "Content-Type": "application/json"}
BOSS = {**auth("boss"), "Content-Type": "application/x-www-form-urlencoded"}


@pytest.fixture
def arch(client, monkeypatch):
    """An empty archive with the layout, the fake model and a household of Anna, ben and boss."""
    monkeypatch.setattr(models, "_generate", fake.model)
    runtime.use({"ai_text": {"backend": "ollama", "model": "fake", "endpoint": None}}, household({"anna": "Anna Muster"}))
    client.root = client.app.state.root
    assert layout.fresh(client.conn, client.root)
    store.scan(client.conn, client.root)
    return client


def file_letter(c, person: str | None, n: int = 1, sender: str = "Praxis Beispiel"):
    for k in range(n):
        data = fake.letter(sender, f"Befund {person} {k}", f"2026-03-0{k + 1}", "x", person=person, kind="medical")
        c.post("/api/hm/ingest", headers=A, files={"file": ("scan.pdf", data, "application/pdf")})
    while worker.read_one(c.conn, c.root, c.data_dir) is not None:
        pass


def names(c):
    return [(r["person"], r["path"]) for r in c.conn.execute(
        "SELECT person, path FROM item WHERE via = 'ingest' ORDER BY id")]


def people(c, headers=GOV):
    r = c.get("/api/hm/people", headers=headers)
    assert r.status_code == 200
    assert hc.people_errors(r.json()) == []
    return {p["name"]: p for p in r.json()["people"]}


def put(c, pid, **body):
    return c.put(f"/api/hm/people/{pid}", headers=GOV, content=json.dumps(body))


def test_a_name_nobody_knows_is_proposed_and_the_document_is_filed_under_it(arch):
    file_letter(arch, "Lena Beispiel")
    (who, path), = names(arch)
    assert who == "Lena Beispiel" and path.endswith("(Lena Beispiel).pdf") and "Lena Beispiel/" in path
    found = people(arch)
    assert found["Lena Beispiel"]["state"] == "proposed" and found["Lena Beispiel"]["handle"] is None
    assert found["Lena Beispiel"]["count"] == 1
    assert found["Anna Muster"]["state"] == "bound" and found["Anna Muster"]["handle"] == "anna"
    assert {"ben", "boss"} <= set(found)   # every household person is there, bound


def test_the_same_person_written_differently_is_one_person(arch):
    file_letter(arch, "Anna Muster")
    file_letter(arch, "MUSTER Anna", sender="Praxis Zwei")
    file_letter(arch, "Mrs Anna Muster", sender="Praxis Drei")
    assert {w for w, _ in names(arch)} == {"Anna Muster"}
    assert people(arch)["Anna Muster"]["count"] == 3 and len(people(arch)) == 3   # Anna, ben, boss
    assert persons.fold("Mme Élodie Dupont") == persons.fold("DUPONT Elodie")
    assert persons.fold("Иван Петров") == persons.fold("Петров Иван") != ""


def test_no_person_for_nobody_a_company_or_a_sentence(arch):
    for raw in (None, "", "null", "Musterbank AG und Partner Gesellschaft mbH Filiale Nord", 7):
        assert persons.resolve(arch.conn, raw) is None
    assert [p for p in people(arch) if p not in ("Anna Muster", "ben", "boss")] == []


def test_rename_follows_the_item_the_file_and_the_folder(arch):
    file_letter(arch, "Lena Beispiel", n=2)
    before = names(arch)
    pid = people(arch)["Lena Beispiel"]["id"]
    assert put(arch, pid, name="Lena Muster").json()["name"] == "Lena Muster"
    after = names(arch)
    assert {w for w, _ in after} == {"Lena Muster"}
    assert all("Lena Muster/" in p and p.endswith("(Lena Muster).pdf") for _, p in after)
    assert len(before) == len(after) == 2 and all((arch.root / p).is_file() for _, p in after)
    assert not (arch.root / before[0][1].rsplit("/", 1)[0]).exists()   # the old folder went
    assert people(arch)["Lena Muster"]["count"] == 2
    # a find of the old spelling now is a new person: the old name was given up
    assert persons.resolve(arch.conn, "Lena Beispiel") == "Lena Beispiel"


def test_a_name_is_refused_when_empty_or_taken(arch):
    file_letter(arch, "Lena Beispiel")
    found = people(arch)
    pid = found["Lena Beispiel"]["id"]
    assert put(arch, pid, name="  ").status_code == 400
    assert put(arch, pid, name="MUSTER anna").status_code == 400
    assert put(arch, pid, name="Anna Muster").status_code == 400
    assert put(arch, pid, name=3).status_code == 400
    assert put(arch, "999", name="x").status_code == 404
    assert put(arch, "p1", name="x").status_code == 404
    assert people(arch)["Lena Beispiel"]["id"] == pid


def test_binding_to_a_household_person_merges_into_it(arch):
    file_letter(arch, "Lena Beispiel")
    file_letter(arch, "Anna Muster")
    found = people(arch)
    out = put(arch, found["Lena Beispiel"]["id"], handle="anna")
    assert out.status_code == 200
    survivor = out.json()
    assert survivor["id"] == found["Anna Muster"]["id"] and survivor["name"] == "Anna Muster" and survivor["count"] == 2
    assert {w for w, _ in names(arch)} == {"Anna Muster"}
    assert "Lena Beispiel" not in people(arch)
    assert put(arch, found["Lena Beispiel"]["id"], name="x").status_code == 404   # that id is gone
    assert all((arch.root / p).is_file() and "(Anna Muster)" in p for _, p in names(arch))
    assert not (arch.root / "Health/Lena Beispiel").exists()   # the two folders became one
    assert {p.split("/")[1] for _, p in names(arch)} == {"Anna Muster"}


def test_a_name_joined_by_same_as_is_not_proposed_again(arch):
    file_letter(arch, "Anna Beispiel-Muster")
    put(arch, people(arch)["Anna Beispiel-Muster"]["id"], handle="anna")
    file_letter(arch, "Anna Beispiel-Muster")
    assert "Anna Beispiel-Muster" not in people(arch)
    assert {w for w, _ in names(arch)} == {"Anna Muster"}


def test_a_handle_outside_the_household_is_refused(arch):
    file_letter(arch, "Lena Beispiel")
    pid = people(arch)["Lena Beispiel"]["id"]
    assert put(arch, pid, handle="nobody").status_code == 400
    assert put(arch, pid, handle="").status_code == 400
    assert people(arch)["Lena Beispiel"]["state"] == "proposed"


def test_a_proposed_name_that_joins_the_household_binds_to_it(arch):
    file_letter(arch, "Ben Beispiel")
    assert people(arch)["Ben Beispiel"]["state"] == "proposed"
    mia = {"handle": "mia", "display": "BEISPIEL Mia", "email": None, "level": "user"}
    file_letter(arch, "Mia Beispiel", sender="Praxis Zwei")
    runtime.use({"ai_text": {"backend": "ollama", "model": "fake", "endpoint": None},},
                household({"anna": "Anna Muster"}) + [mia])
    found = people(arch)
    assert found["Mia Beispiel"]["handle"] == "mia" and found["Mia Beispiel"]["state"] == "bound"
    assert "BEISPIEL Mia" not in found and found["Ben Beispiel"]["state"] == "proposed"   # one row, the name documents carry


def test_ignoring_clears_the_items_and_stays_ignored(arch):
    file_letter(arch, "Acme Holding")
    pid = people(arch)["Acme Holding"]["id"]
    out = put(arch, pid, state="ignored").json()
    assert out["state"] == "ignored" and out["count"] == 0
    (who, path), = names(arch)
    assert who is None and "(Acme" not in path and (arch.root / path).is_file()
    file_letter(arch, "Acme Holding", sender="Praxis Zwei")
    assert [w for w, _ in names(arch)] == [None, None]
    assert put(arch, pid, state="proposed").json()["state"] == "proposed"
    file_letter(arch, "Acme Holding", sender="Praxis Drei")
    assert names(arch)[-1][0] == "Acme Holding"


def test_a_household_person_is_never_ignored_and_state_bound_is_not_asked(arch):
    pid = people(arch)["Anna Muster"]["id"]
    assert put(arch, pid, state="ignored").status_code == 400
    assert put(arch, pid, state="bound").status_code == 400
    assert put(arch, pid, state="nonsense").status_code == 400
    assert arch.put(f"/api/hm/people/{pid}", headers=GOV, content=b"[]").status_code == 400
    assert arch.put(f"/api/hm/people/{pid}", headers={**GOV, "Content-Type": "text/plain"}, content=b"{}").status_code == 415


def test_only_the_governor_reads_or_writes_people(arch):
    pid = people(arch)["Anna Muster"]["id"]
    assert arch.get("/api/hm/people", headers=A).status_code == 403
    assert arch.get("/api/hm/people").status_code == 401
    assert arch.put(f"/api/hm/people/{pid}", headers={**A, "Content-Type": "application/json"},
                    content=b"{}").status_code == 403


def test_the_prompt_offers_every_known_name_but_an_ignored_one(arch):
    file_letter(arch, "Lena Beispiel")
    file_letter(arch, "Acme Holding")
    put(arch, people(arch)["Acme Holding"]["id"], state="ignored")
    known = persons.names(arch.conn)
    assert "Lena Beispiel" in known and "Anna Muster" in known and "Acme Holding" not in known
    assert "Anna Muster" in models.prompt(None, [], known, None) and "Acme" not in models.prompt(None, [], known, None)


def test_the_board_has_a_persons_fold_an_admin_edits(arch):
    file_letter(arch, "Lena Beispiel")
    page = arch.get("/ops", headers=auth("boss")).text
    assert 'id="fold-persons"' in page and "Lena Beispiel" in page and "2 found" not in page
    pid = people(arch)["Lena Beispiel"]["id"]
    r = arch.post(f"/persons/{pid}", headers=BOSS, content="do=name&name=Lena+Muster", follow_redirects=False)
    assert r.status_code == 303 and "open=persons" in r.headers["location"]
    assert "Lena Muster" in people(arch)
    assert arch.post(f"/persons/{pid}", headers=BOSS, content="do=ignore", follow_redirects=False).status_code == 303
    assert people(arch)["Lena Muster"]["state"] == "ignored"
    assert arch.post(f"/persons/{pid}", headers={**auth("anna"), "Content-Type": BOSS["Content-Type"]},
                     content="do=undo").status_code == 403
