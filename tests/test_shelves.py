"""Folders, Review and Move as the phone apps read and write them (hmarchivist/shelves.py). Invented data."""
import uuid

import pytest

from conftest import auth

import fake
from hmarchivist import i18n, store
from test_flow import A, JSON, arch, run, send, teach  # noqa: F401  (arch is a fixture)
from test_pages import item_id

BANK = "Finanzen/Bank Musterbank"


def get(c, route, **q):
    r = c.get(f"/api/hm/{route}", params=q, headers=A)
    assert r.status_code == 200, r.text
    return r.json()


def post(c, what, body, status=200, **headers):
    r = c.post(f"/api/hm/items/{what}", headers={**JSON, **headers}, json=body)
    assert r.status_code == status, r.text
    return r.json()


def test_a_folder_holds_folders_then_its_own_documents_page_by_page(arch):  # noqa: F811
    top = get(arch, "folders")
    money = next(f for f in top["folders"] if f["path"] == "Finanzen")
    assert money == {"path": "Finanzen", "name": "Finanzen", "total": 2} and top["total"] == sum(f["total"] for f in top["folders"])
    other = get(arch, "folders", path="Finanzen/Versicherung/Beispiel Versicherung")["documents"][0]["id"]
    post(arch, "move", {"ids": [other], "folder": BANK})
    assert {f["name"]: f["total"] for f in get(arch, "folders", path="Finanzen")["folders"]} == {"Bank Musterbank": 2, "Versicherung": 0}   # at once
    got = get(arch, "folders", path=BANK)
    assert got["name"] == "Bank Musterbank" and got["folders"] == [] and got["next"] is None and got["total"] == len(got["documents"])
    one = get(arch, "folders", path=BANK, limit=1)
    rest = get(arch, "folders", path=BANK, limit=1, after=one["next"])
    assert [d["id"] for d in one["documents"] + rest["documents"]] == [d["id"] for d in got["documents"]] and len(got["documents"]) == 2 and rest["next"] is None
    assert got["documents"][0]["picture"] == f"items/{got['documents'][0]['id']}/first-page"
    assert get(arch, "folders", path=BANK, kind="insurance")["documents"] == []


@pytest.mark.parametrize("path, status", [("Nirgends", 404), ("../..", 400)])
def test_a_folder_that_is_not_in_the_archive_is_refused(arch, path, status):  # noqa: F811
    assert arch.get("/api/hm/folders", params={"path": path}, headers=A).status_code == status


def test_only_a_person_of_the_household_reads_or_writes(arch):  # noqa: F811
    for path in ("folders", "folders/all", "review", "find"):
        assert arch.get(f"/api/hm/{path}").status_code == 401 and arch.get(f"/api/hm/{path}", headers=auth("stranger")).status_code == 403
    for what in ("folder", "about", "move", "trash"):
        assert arch.post(f"/api/hm/items/{what}", json={}).status_code == 401
        assert arch.post(f"/api/hm/items/{what}", headers=A, content="ids=1").status_code == 415


def test_review_asks_and_a_move_answers(arch):  # noqa: F811
    assert get(arch, "review") == {"count": 0, "documents": [], "folders": []}
    iid = str(item_id(arch))
    got = get(arch, "review")
    assert got["count"] == 1 and [(d["id"], d["likely"], d["state"]) for d in got["documents"]] == [(iid, None, "filed")]
    top = get(arch, "folders")
    assert top["asks"] == 1 and top["lost"]["total"] == top["lost"]["asks"] == 1
    assert top["lost"]["path"] not in [f["path"] for f in top["folders"]]
    assert post(arch, "move", {"ids": [iid], "folder": "Finanzen"}) == {"done": [iid], "refused": [], "asks": 0, "rule": []}
    assert get(arch, "folders/all")["recent"] == ["Finanzen"] and get(arch, "review")["count"] == 0
    assert arch.get("/api/hm/folders/all", headers=auth("ben")).json()["recent"] == []     # another person's own list


def test_the_second_same_answer_says_the_next_one_goes_alone(arch):  # noqa: F811
    first = str(item_id(arch))
    assert post(arch, "move", {"ids": [first], "folder": "Finanzen"})["rule"] == []
    send(arch, fake.letter("Beispiel Versicherung", "Nachtrag", "2026-04-01", "Finanzen", kind="insurance"))
    run(arch)
    second = next(i["id"] for i in arch.get("/api/items?via=ingest", headers=A).json()["items"] if str(i["id"]) != first)
    assert post(arch, "move", {"ids": [str(second)], "folder": "Finanzen"})["rule"] == ["Beispiel Versicherung"]


def test_a_rule_made_by_hand_for_another_folder_is_not_announced(arch):  # noqa: F811
    iid = str(item_id(arch))
    store.rule_add(arch.conn, "anna", "Beispiel Versicherung", BANK)
    assert post(arch, "move", {"ids": [iid], "folder": "Finanzen"})["rule"] == []


def test_the_likely_folder_is_the_one_of_similar_documents(arch):  # noqa: F811
    iid = item_id(arch)
    teach(arch, "Haus/Versicherung", "Beispiel Versicherung", store.REVIEW_VOTES)
    assert get(arch, "review")["documents"][0]["likely"] == "Haus/Versicherung"
    got = get(arch, "folders/all", document=iid)
    assert got["likely"] == "Haus/Versicherung" and "Haus/Versicherung" in [f["path"] for f in got["folders"]]
    house = next(f for f in got["folders"] if f["path"] == "Haus")
    assert house["total"] == next(f["total"] for f in get(arch, "folders")["folders"] if f["path"] == "Haus")
    post(arch, "move", {"ids": [str(iid)], "folder": "Haus/Versicherung"})
    assert get(arch, "folders/all", document=iid)["likely"] is None                        # it is there already


def test_a_new_folder_is_made_once_and_its_text_is_asked_for(arch):  # noqa: F811
    key = {"Idempotency-Key": str(uuid.uuid4())}
    made = post(arch, "folder", {"path": "Finanzen", "name": "Garten"}, 201, **key)
    assert made == {"path": "Finanzen/Garten", "name": "Garten", "total": 0} == post(arch, "folder", {"path": "Finanzen", "name": "Garten"}, 201, **key)
    r = arch.post("/api/hm/items/folder", headers={**JSON, "Accept-Language": "de"}, json={"path": "Finanzen", "name": "Garten"})
    assert r.status_code == 400 and r.json()["message"] == i18n.translator("de")("err.already_there", name="Garten")
    arch.conn.execute("UPDATE folder_note SET state = 'proposed', text = 'Pflanzen' WHERE path = 'Finanzen/Garten'")
    assert get(arch, "review") == {"count": 1, "documents": [], "folders": [{"path": "Finanzen/Garten", "text": "Pflanzen"}]}
    assert post(arch, "about", {"path": "Finanzen/Garten", "text": "Pflanzen und Werkzeug"}) == {"path": "Finanzen/Garten", "asks": 0}
    assert get(arch, "folders", path="Finanzen/Garten")["about"] == "Pflanzen und Werkzeug"
    post(arch, "about", {"path": "Nirgends", "text": "x"}, 404)


def test_several_move_or_go_to_the_trash_and_one_refusal_stops_nothing(arch):  # noqa: F811
    ids = [d["id"] for d in get(arch, "folders", path=BANK)["documents"]]
    got = post(arch, "move", {"ids": [*ids, "99999"], "folder": "Haus/Bank"})
    assert got["done"] == ids and [x["id"] for x in got["refused"]] == ["99999"]
    got = post(arch, "trash", {"ids": ids})
    assert got["done"] == ids and got["days"] == 30 and get(arch, "folders", path="Haus/Bank")["documents"] == []
    assert len([p for p in (arch.data_dir / "trash").rglob("*") if p.is_file()]) == len(ids)      # kept, not gone
    for bad in ({"ids": []}, {"ids": [1]}, {"ids": ["1' OR 1"]}, {"ids": ids, "folder": "x"}):
        post(arch, "trash", bad, 400)


def test_find_answers_folders_then_names_then_the_text(arch):  # noqa: F811
    item_id(arch)
    got = get(arch, "find", q="erfundenes")
    assert got["names"] == [] and "erfundenes Schreiben" in got["texts"][0]["snippet"]
    assert [f["path"] for f in get(arch, "find", q="musterbank")["folders"]] == [BANK]
    assert get(arch, "find", q=" ") == {"folders": [], "names": [], "texts": []}


def test_a_file_without_a_first_page_shows_no_broken_picture(arch):  # noqa: F811
    iid = item_id(arch)
    assert "first-page" in arch.get(f"/items/{iid}", headers=A).text
    small, full = (len(arch.get(f"/items/{iid}/first-page", params=q, headers=A).content) for q in ({"size": 200}, {}))
    assert small < full
    arch.conn.execute("UPDATE item SET mime = 'application/zip' WHERE id = ?", (iid,))
    assert "first-page" not in arch.get(f"/items/{iid}", headers=A).text and get(arch, "review")["documents"][0]["picture"] is None
