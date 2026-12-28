"""docs/user.md, "Migration": a proposed layout. A model sees the old tree's names only and proposes the
areas and where each old folder of levels 1 to 3 goes; an accepted row files its folder's documents
without reading them."""
import pytest
from conftest import auth, household

import fake
from hmarchivist import menu, migrate, models, proposal, runtime, store
from test_layout import old  # noqa: F401

GOV = auth("hmc")
BOSS = auth("boss")
ASK = {"backend": "ollama", "model": "fake-ask", "endpoint": None}


def _on(monkeypatch, answer):
    """text.ask and text.extract on; the ask answers `answer(prompt)`, and every read is counted."""
    runtime.use({"ai_text": {"backend": "ollama", "model": "fake", "endpoint": None}, "ai_ask": ASK},
                household({"anna": "Anna"}))
    asked, reads = [], []
    monkeypatch.setattr(models, "ask", lambda value, prompt, use=None, job="", check=None: asked.append(prompt) or answer(prompt))
    monkeypatch.setattr(models, "_generate", lambda *a, **k: reads.append(1) or fake.model(*a, **k))
    return asked, reads


def test_the_digest_has_a_row_per_folder_of_three_levels_with_deeper_ones_summed(client):
    root = client.app.state.root
    for p in ("loose.pdf", "A/x.pdf", "A/B/y.pdf", "A/B/C/z.pdf", "A/B/C/D/E/deep.pdf", "A/B/C/D/more.txt",
              "F/G/w.txt"):
        (root / p).parent.mkdir(parents=True, exist_ok=True)
        (root / p).write_bytes(fake.pdf([f"invented {p}"]))
    store.scan(client.conn, root)
    rows = {r["path"]: r for r in proposal.digest(client.conn)}
    assert set(rows) == {"", "A", "A/B", "A/B/C", "F", "F/G"}
    assert rows["A/B/C"]["files"] == 3 and set(rows["A/B/C"]["exts"]) == {"pdf", "txt"}
    assert rows["F"]["files"] == 0 and rows[""]["names"] == ["loose.pdf"]
    assert proposal.row_of("A/B/C/D/E/deep.pdf") == "A/B/C" and proposal.row_of("loose.pdf") == ""
    text = proposal.prompt(list(rows.values()))
    assert "(top) | 1 | pdf | loose.pdf" in text and "Sehr geehrte" not in text   # names, never contents


@pytest.mark.parametrize("answer, why", [
    ({"areas": ["Bank"], "map": {"Nowhere": "Bank"}}, "placed no old folder: not an old folder"),
    ({"areas": ["Bank"], "map": {"A": "Bank/../x"}}, "climbs out"),
    ({"areas": ["Bank", ""], "map": {}}, "not a folder name"),
    ({"areas": ["Bank"], "map": {"A": "Bank//x"}}, "not a folder name"),
    ({"areas": [], "map": {}}, "no areas"),
    ({"areas": ["Bank"]}, "no map"),
])
def test_check_refuses_a_bad_answer(answer, why):
    with pytest.raises(models.Unavailable, match=why):
        proposal.check(answer, {"", "A", "A/B"})


def test_check_takes_the_top_and_sub_folders():
    got = proposal.check({"areas": ["Bank", "Bank", "Wohnung"], "map": {"(top)": "Wohnung", "A/B": "Bank/Musterbank/2024"},
                          "why": {"A/B": "  bank   statements "}}, {"", "A", "A/B"})
    assert got["areas"] == ["Bank", "Wohnung"] and got["map"] == {"": "Wohnung", "A/B": "Bank/Musterbank/2024"}
    assert got["why"] == {"A/B": "bank statements"} and got["dropped"] == []


def test_one_bad_row_is_dropped_and_an_unlisted_area_is_added():
    """The live failure: the model used an area in a target without listing it, and the whole answer was lost."""
    got = proposal.check({"areas": ["Bank"], "map": {"A": "Contracts/Phone", "A/B": "Bank/../x", "Nowhere": "Bank",
                                                     "(top)": "Bank"}}, {"", "A", "A/B"})
    assert got["areas"] == ["Bank", "Contracts"] and got["added"] == ["Contracts"]
    assert got["map"] == {"A": "Contracts/Phone", "": "Bank"}
    assert [p for p, _ in got["dropped"]] == ["A/B", "Nowhere"]
    fixed = proposal.check({"map": {"A": "Contracts", "A/B": "Bank"}}, {"A", "A/B"}, ["Bank"])
    assert fixed["map"] == {"A/B": "Bank"} and "in no area" in fixed["dropped"][0][1] and fixed["added"] == []


MAP = {"Finanzen": "Bank", "Finanzen/Bank Musterbank": "Bank/Musterbank",
       "Finanzen/Versicherung": "Insurance", "Finanzen/Versicherung/Beispiel Versicherung": "Insurance/Beispiel",
       "Wohnen": "Wohnung", "Wohnen/Stadtwerke Musterstadt": "Wohnung/Stadtwerke",
       "Gesundheit": "Health", "Gesundheit/Praxis Beispiel": "Health/Praxis"}


def test_accept_all_then_a_run_files_mapped_folders_without_reading(old, monkeypatch):  # noqa: F811
    c = old
    asked, reads = _on(monkeypatch, lambda p: {"areas": ["Bank", "Insurance", "Wohnung", "Health"], "map": MAP})
    r = c.post("/api/menu/proposal/ask", headers=GOV, json={})
    assert r.status_code == 200 and proposal.job(c.conn)["state"] == "asking"
    assert c.post("/api/menu/proposal/ask", headers=GOV, json={}).status_code == 400   # once at a time
    assert proposal.run_one(c.conn) and not proposal.run_one(c.conn)
    assert len(asked) == 1 and "Kontoauszug" in asked[0]   # a file name, as the operator allowed
    items = c.get("/api/menu/proposal", headers=GOV).json()["items"]
    assert len(items) == len(proposal.digest(c.conn)) == len(MAP)   # one row per folder of levels 1 to 3
    assert all(i["actions"] == ["accept", "skip"] and "state" not in i["facts"] for i in items)
    assert "8 folders, 4 areas (ollama/fake-ask)" in c.get("/api/menu/migration", headers=GOV).json()["values"]["proposal"]
    praxis = store.folder_id("Gesundheit/Praxis Beispiel")
    assert c.post("/api/menu/proposal/accept-all", headers=GOV, json={}).json()["message"] == "8 folders accepted."
    assert c.post(f"/api/menu/proposal/{praxis}/skip", headers=GOV, json={}).status_code == 200
    # Open lists the open rows only, All every row; a decided row offers Undo
    assert c.get("/api/menu/proposal?filter=open", headers=GOV).json()["items"] == []
    every = {i["title"]: i for i in c.get("/api/menu/proposal?filter=all", headers=GOV).json()["items"]}
    assert every["Gesundheit/Praxis Beispiel"]["actions"] == ["undo"] and len(every) == len(MAP)
    assert every["Gesundheit/Praxis Beispiel"]["facts"]["state"] == "skipped"
    wohnen = store.folder_id("Wohnen")
    assert c.post(f"/api/menu/proposal/{wohnen}/undo", headers=GOV, json={}).status_code == 200
    assert [i["title"] for i in c.get("/api/menu/proposal", headers=GOV).json()["items"]] == ["Wohnen"]
    # Accept saves what the row's field says: an edited target makes the row `changed`
    assert c.post(f"/api/menu/proposal/{wohnen}/accept", headers=GOV, json={"target": "Nowhere/x"}).status_code == 400
    assert c.post(f"/api/menu/proposal/{wohnen}/accept", headers=GOV, json={"target": "Wohnung/Alt"}).status_code == 200
    assert {r["path"]: r["state"] for r in proposal.rows(c.conn)}["Wohnen"] == "changed"
    assert c.post(f"/api/menu/proposal/{wohnen}/change", headers=GOV, json={"target": "Wohnung"}).status_code == 404
    assert c.post("/api/menu/layout", headers=GOV, json={"folder": "Archiv"}).status_code == 200
    assert sorted(r["path"] for r in c.conn.execute("SELECT path FROM area")) == [
        "Archiv/Bank", "Archiv/Health", "Archiv/Insurance", "Archiv/Wohnung"]
    assert c.conn.execute("SELECT area FROM place WHERE kind = 'statement'").fetchone()["area"] == "bank"   # a standard name keeps its template
    assert c.post("/api/menu/proposal/accept-all", headers=GOV, json={}).status_code == 400   # the layout is made
    migrate.start(c.conn)
    while migrate.step(c.conn, c.root) is not None:
        pass
    dst = {m["src"]: (m["state"], m["dst"]) for m in migrate.recent(c.conn, limit=50)}
    assert dst["Finanzen/Bank Musterbank/Auszug.pdf"] == ("kept", "Archiv/Bank/Musterbank/Auszug.pdf")
    assert dst["Finanzen/Versicherung/Beispiel Versicherung/2025-12-01 Beispiel Versicherung Beitrag.pdf"] == (
        "kept", "Archiv/Insurance/Beispiel/2025-12-01 Beispiel Versicherung Beitrag.pdf")
    assert dst["Wohnen/Zaehler.xlsx"] == ("kept", "Archiv/Wohnung/Alt/Zaehler.xlsx")
    # The skipped row is placed per file as before: the one model read of the whole run.
    assert dst["Gesundheit/Praxis Beispiel/2026-03-04 Praxis Beispiel Rechnung (Anna).pdf"][0] == "copied"
    assert len(reads) == 1
    k = migrate.counts(c.conn)
    assert k["kept"] + k["duplicate"] == k["total"] - 1 and k["pending"] == 0


def test_a_skipped_sub_folder_under_an_accepted_one_is_read(old, monkeypatch):  # noqa: F811
    """A level-1 row maps its own files only: the sub folder below follows its own row."""
    c = old
    _, reads = _on(monkeypatch, lambda p: {"areas": ["Bank"], "map": {"Finanzen": "Bank"}})
    proposal.request(c.conn)
    proposal.run_one(c.conn)
    assert proposal.accept_all(c.conn) == 1
    proposal.make(c.conn, c.root, "Archiv")
    assert migrate.direct(c.conn, "Finanzen/Bank Musterbank/Auszug.pdf") is None
    assert {r["top"] for r in c.conn.execute("SELECT top FROM migration_map")} == {"Finanzen/."}


def test_a_failed_answer_is_said_and_nothing_is_made_without_an_accepted_row(old, monkeypatch):  # noqa: F811
    c = old
    _on(monkeypatch, lambda p: {"areas": ["Bank"], "map": {"../etc": "Bank"}})
    proposal.request(c.conn)
    proposal.run_one(c.conn)
    words = c.get("/api/menu/migration", headers=GOV).json()["values"]["proposal"]
    assert words.startswith("failed: ") and "not an old folder" in words
    assert c.post("/api/menu/proposal/discard", headers=GOV, json={}).status_code == 200
    proposal.make(c.conn, c.root, "Archiv")   # no proposal: the standard areas
    assert c.conn.execute("SELECT count(*) FROM area").fetchone()[0] == 15


def test_a_large_tree_is_asked_top_folder_by_top_folder(client, monkeypatch):
    rows = [{"path": p, "files": 1, "exts": ["pdf"], "names": ["x" * 80]} for p in
            ["A", *(f"A/{i}" for i in range(150)), "B", *(f"B/{i}" for i in range(150))]]
    monkeypatch.setattr(proposal, "PROMPT_MAX", 2_000)

    def answer(value, prompt, use=None):
        fixed = "exactly these" in prompt
        paths = [ln.split(" | ")[0] for ln in prompt.split("\n") if " | " in ln and not ln.startswith("Each")]
        return {"areas": ["Eins"] if not fixed else ["ignored"], "map": {p: "Eins" for p in paths}}
    calls = []
    monkeypatch.setattr(models, "ask", lambda v, p, use=None, job="", check=None: calls.append(p) or answer(v, p))
    areas, m, _ = proposal.ask(ASK, rows)
    assert areas == ["Eins"] and len(m) == len(rows) and len(calls) == 3 == proposal.calls(rows)
    assert "exactly these, no others: Eins" in calls[1]


def test_a_request_says_each_step_and_the_board_shows_where_it_is(old, monkeypatch):  # noqa: F811
    c = old
    _on(monkeypatch, lambda p: {"areas": ["Bank"], "map": {"Finanzen": "Bank", "Wohnen": "Wohnung"},
                                "why": {"Finanzen": "money"}})
    proposal.request(c.conn)
    assert c.get("/api/menu/migration", headers=GOV).json()["values"]["proposal"].startswith(
        "asking the model: waiting for the worker, ")
    page = c.get("/ops", headers=BOSS).text
    assert 'data-state="asking"' in page and "<progress" in page
    proposal.run_one(c.conn)
    items = {i["title"]: i for i in c.get("/api/menu/proposal", headers=GOV).json()["items"]}
    assert items["Finanzen"]["note"] == "money" and items["Wohnen"]["facts"]["target"] == "Wohnung"
    assert 'data-state="none"' in c.get("/ops", headers=BOSS).text
    ids = [n["id"] for g in c.get("/api/menu", headers=GOV).json()["children"] for n in g.get("children", [])]
    assert "migration/proposal-log" not in ids and c.get("/api/menu/proposal/log", headers=GOV).status_code == 404



def test_the_model_writes_in_the_interface_language_unless_overridden():
    """The model's own words (areas, new sub folders, reasons) in the household's language, or the
    override in Settings; English when neither is set; names kept from the old tree stay as written."""
    rows = [{"path": "Steuer", "files": 3, "exts": ["pdf"], "names": ["Bescheid.pdf"]}]
    runtime.use({"language": "ru"})
    assert "every \"why\" in Russian" in proposal.prompt(rows) and "stays as written" in proposal.prompt(rows)
    runtime.use({"language": "ru", "model_language": "de"})
    assert "in German" in proposal.prompt(rows)
    runtime.use({"model_language": "xx"})                    # a value outside the choices reads as unset
    assert "in English" in proposal.prompt(rows)
    runtime.use({"language": "de"})
    assert menu.language_words() == "German (as the interface)"


def test_the_model_knows_the_households_adults_and_children_and_whose_a_folder_is():
    """A child is a person who never signs in (contract 2.1); a folder named by the start of a first
    name is that person's, a family name or a word like "pers" names nobody."""
    runtime.use({}, None, [{"handle": "anna", "display": "Anna Muster", "sign_in": True},
                           {"handle": "ben", "display": "Ben Muster", "sign_in": True},
                           {"handle": "cleo", "display": "Cleo Muster", "sign_in": False}])
    rows = [{"path": p, "files": 1, "exts": ["pdf"], "names": ["a.pdf"]}
            for p in ("health/ann", "health/ann/Dental", "insurance/SBK_Cleo", "Cleo2020", "muster", "ben/pers")]
    text = proposal.prompt(rows)
    assert "adults Anna Muster, Ben Muster; children Cleo Muster" in text
    assert "never goes under a children's area" in text
    assert "health/ann | 1 | pdf | a.pdf | person: Anna Muster" in text
    assert "health/ann/Dental | 1 | pdf | a.pdf | person: Anna Muster" in text
    assert "SBK_Cleo | 1 | pdf | a.pdf | person: Cleo Muster" in text and "Cleo2020 | 1 | pdf | a.pdf | person: Cleo" in text
    assert "muster | 1 | pdf | a.pdf\n" in text and "ben/pers | 1 | pdf | a.pdf | person: Ben Muster" in text
    runtime.use({}, [{"handle": "anna", "display": "Anna"}])   # an HMC before 2.1: no sign_in, all adults
    assert "adults Anna; children none known" in proposal.prompt(rows)


def test_a_birth_date_decides_adult_or_child_and_the_age_goes_out():
    """2.11: under 18 is a child whatever sign-in says; without a date, sign-in decides as before."""
    import datetime
    runtime.use({}, None, [{"handle": "anna", "display": "Anna Muster", "sign_in": True, "birth_date": "1980-05-02"},
                           {"handle": "dora", "display": "Dora Muster", "sign_in": True, "birth_date": "2014-03-01"},
                           {"handle": "eli", "display": "Eli Muster", "sign_in": False, "birth_date": "2000-01-01"},
                           {"handle": "finn", "display": "Finn Muster", "sign_in": False, "birth_date": None}])
    adults, children = proposal.people(datetime.date(2026, 3, 1))
    assert adults == [("Anna Muster", 45), ("Eli Muster", 26)]
    assert children == [("Dora Muster", 12), ("Finn Muster", None)]
    assert proposal.age("2014-03-02", datetime.date(2026, 3, 1)) == 11 and proposal.age("junk") is None
    assert proposal.unborn() == (1, 4)
    text = proposal.prompt([{"path": "dora", "files": 1, "exts": ["pdf"], "names": ["a.pdf"]}])
    assert "children Dora Muster (age " in text and "Finn Muster;" not in text
    assert "dora | 1 | pdf | a.pdf | person: Dora Muster" in text
