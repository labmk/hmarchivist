"""docs/architecture.md, "Verify": the whole flow on an invented tree, with the fake model."""
import os

import pytest
from conftest import auth, configure, household

import fake
from hmarchivist import models, reader, runtime, store, worker

A = auth("anna")
JSON = {**A, "Content-Type": "application/json"}


@pytest.fixture
def arch(client, monkeypatch):
    root = client.app.state.root
    fake.build(root)
    store.scan(client.conn, root)
    monkeypatch.setattr(models, "_generate", fake.model)
    runtime.use({"ai_text": {"backend": "ollama", "model": "fake", "endpoint": None}}, household({"anna": "Anna"}))
    client.root = root
    return client


def send(c, data: bytes, name: str = "scan.pdf", hint: str | None = None):
    files = {"file": (name, data, "application/pdf")}
    return c.post("/api/hm/ingest", headers=A, files=files, data={"hint": hint} if hint else {})


def run(c):
    while worker.read_one(c.conn, c.root, c.data_dir) is not None:
        pass


def teach(c, folder: str, sender: str, n: int = store.VOTES) -> None:
    """`n` earlier letters from `sender` already in `folder`, scanned and their text read, so the
    nearest documents can agree on it (store.near_folder)."""
    d = c.root / folder
    d.mkdir(parents=True, exist_ok=True)
    for k in range(n):
        (d / f"2025-0{k + 1}-15 {sender} Schreiben {k}.pdf").write_bytes(
            fake.letter(sender, f"Schreiben {k}", f"2025-0{k + 1}-15", folder))
    store.scan(c.conn, c.root)
    while store.index_text_one(c.conn, c.root, reader.pdf_text) is not None:
        pass


def test_scan_learns_the_tree_and_skips_sync_files(arch):
    folders = [f["path"] for f in store.folders(arch.conn)]
    assert "Finanzen/Bank Musterbank" in folders and not any(".sync" in f for f in folders)
    found = arch.get("/api/items?via=existing", headers=A).json()["items"]
    assert len(found) == 4 and all(i["state"] == "filed" for i in found)
    assert {i["doc_date"] for i in found} >= {"2026-01-03", "2026-03-04"}
    assert not any(i["path"].endswith(".!sync") for i in found)


def test_upload_is_read_named_and_filed(arch):
    teach(arch, "Wohnen/Stadtwerke Musterstadt", "Stadtwerke Musterstadt")
    r = send(arch, fake.letter("Stadtwerke Musterstadt", "Jahresabrechnung", "2026-11-02",
                               "Wohnen/Stadtwerke Musterstadt", person="Anna"), hint="invoice")
    assert r.status_code == 201
    uri = r.json()["from"]["uri"]
    run(arch)
    i = arch.get(f"/api/items/{store.parse_uri(uri)}", headers=A).json()
    assert i["state"] == "filed" and i["filed_by"] == "model"
    assert i["path"] == "Wohnen/Stadtwerke Musterstadt/2026-11-02 Stadtwerke Musterstadt Jahresabrechnung (Anna).pdf"
    assert (arch.root / i["path"]).is_file()
    assert not (arch.data_dir / "inbox" / i["sha256"]).exists()
    assert i["targets"] == []   # a letter has no route by default
    assert arch.get(f"/api/items/{i['id']}/file", headers=A).content.startswith(b"%PDF")


def test_the_same_bytes_twice_are_one_item(arch):
    data = fake.letter("Praxis Beispiel", "Befund", "2026-10-01", "Gesundheit/Praxis Beispiel")
    first, again = send(arch, data), send(arch, data)
    assert first.status_code == 201 and again.status_code == 200 and again.json()["duplicate"]
    assert again.json()["from"]["uri"] == first.json()["from"]["uri"]


def test_unsure_or_unknown_folder_goes_to_inbox_and_names_still_apply(arch):
    send(arch, fake.letter("Firma Unbekannt", "Angebot", "2026-09-09", "Nirgendwo", confidence=0.95))
    send(arch, fake.letter("Firma Zweifel", "Mahnung", "2026-09-10", "Finanzen", confidence=0.3))
    run(arch)
    paths = sorted(i["path"] for i in arch.get("/api/items?via=ingest", headers=A).json()["items"])
    assert paths == ["_Inbox/2026/2026-09-09 Firma Unbekannt Angebot.pdf",
                     "_Inbox/2026/2026-09-10 Firma Zweifel Mahnung.pdf"]


def test_a_document_unlike_any_filed_goes_to_the_unsorted_folder(arch):
    """The model's own folder choice places nothing (docs/architecture.md, "Reading and filing"): a sender the archive
    has not seen four times lands in the unsorted folder, still copied by its kind."""
    store.set_route(arch.conn, "school", "hmbi")
    send(arch, fake.letter("Grundschule Am Park", "Elternbrief", "2026-09-01", "Schule/Grundschule Am Park/Briefe",
                           confidence=0.95, kind="school"))
    run(arch)
    i = arch.get("/api/items?via=ingest", headers=A).json()["items"][0]
    assert i["path"].startswith("_Inbox/2026/") and i["filed_by"] == "unsorted" and i["targets"][0]["app"] == "hmbi"


def test_three_of_five_near_documents_are_not_enough(arch):
    teach(arch, "Gesundheit/Praxis Beispiel", "Praxis Beispiel", n=store.VOTES - 2)
    send(arch, fake.letter("Praxis Beispiel", "Befund", "2026-05-06", "Gesundheit/Praxis Beispiel"))
    run(arch)
    i = arch.get("/api/items?via=ingest", headers=A).json()["items"][0]
    assert i["filed_by"] == "unsorted"


def test_backend_none_files_by_original_name(client):
    configure(unsorted_folder="Eingang")
    client.post("/api/hm/ingest", headers=A, files={"file": ("Brief vom Amt.pdf", fake.letter("x", "y", "2026-01-01", "z"),
                                                             "application/pdf")})
    root = client.app.state.root
    while worker.read_one(client.conn, root, client.data_dir) is not None:
        pass
    i = client.get("/api/items", headers=A).json()["items"][0]
    assert i["filed_by"] == "unsorted" and i["path"].startswith("Eingang/") and i["path"].endswith("/Brief vom Amt.pdf")


def test_two_moves_make_a_rule_and_the_rule_beats_the_model(arch):
    # 0.15.0: one move made a rule keyed by the sender alone; a letter moved once to
    # another person's folder then pulled every other after it. Now two moves of one sender, for one person.
    store.set_route(arch.conn, "insurance", "hmfin")

    def move_next(subject, date):
        send(arch, fake.letter("Beispiel Versicherung AG", subject, date, "Finanzen", kind="insurance"))
        run(arch)
        i = arch.get("/api/items?via=ingest", headers=A).json()["items"][0]
        return i, arch.post(f"/api/items/{i['id']}/move", headers=JSON,
                            json={"folder": "Finanzen/Versicherung/Beispiel Versicherung"}).json()
    i, moved = move_next("Beitragsrechnung", "2026-05-01")
    assert i["targets"] == [{"app": "hmfin", "hint": "insurance", "state": "expected"}]
    assert moved["filed_by"] == "person" and (arch.root / moved["path"]).is_file() and not moved["rule"]
    assert not (arch.root / i["path"]).exists()
    assert arch.get("/api/rules", headers=A).json()["rules"] == []
    _, moved = move_next("Beitragsrechnung Juni", "2026-06-01")
    assert moved["rule"]
    rules = arch.get("/api/rules", headers=A).json()["rules"]
    assert [(r["counterparty"], r["folder"], r["source"], r["person"]) for r in rules] == [
        ("Beispiel Versicherung AG", "Finanzen/Versicherung/Beispiel Versicherung", "learned", "")]
    # The next letter from the same sender, however the model places it, follows the rule.
    send(arch, fake.letter("BEISPIEL VERSICHERUNG AG", "Nachtrag", "2026-07-01", "Wohnen", kind="insurance"))
    run(arch)
    nxt = arch.get("/api/items?via=ingest", headers=A).json()["items"][0]
    assert nxt["filed_by"] == "rule" and nxt["folder"] == "Finanzen/Versicherung/Beispiel Versicherung"
    assert arch.get("/api/rules", headers=A).json()["rules"][0]["hits"] == 1


def test_a_rule_for_one_person_leaves_another_s_letters_alone(arch):
    for k in range(2):
        send(arch, fake.letter("Beispiel Werk AG", f"Lohn {k}", f"2026-0{k + 1}-28", "Arbeit", person="Anna"))
        run(arch)
        i = arch.get("/api/items?via=ingest", headers=A).json()["items"][0]
        arch.post(f"/api/items/{i['id']}/move", headers=JSON, json={"folder": "Arbeit/Anna"})
    rules = arch.get("/api/rules", headers=A).json()["rules"]
    assert [(r["folder"], r["person"]) for r in rules] == [("Arbeit/Anna", "Anna")]
    send(arch, fake.letter("Beispiel Werk AG", "Lohn", "2026-03-28", "Arbeit", person="Ben"))
    run(arch)
    assert arch.get("/api/items?via=ingest", headers=A).json()["items"][0]["filed_by"] != "rule"


def test_rename_keeps_the_extension_and_never_overwrites(arch):
    teach(arch, "Gesundheit/Praxis Beispiel", "Praxis Beispiel")
    send(arch, fake.letter("Praxis Beispiel", "Rechnung", "2026-03-04", "Gesundheit/Praxis Beispiel", person="Anna"))
    run(arch)
    i = arch.get("/api/items?via=ingest", headers=A).json()["items"][0]
    # The tree already holds that exact name, so filing took the next free one.
    assert i["path"].endswith("Rechnung (Anna) 2.pdf")
    r = arch.post(f"/api/items/{i['id']}/rename", headers=JSON, json={"name": "Quittung Zahnarzt"}).json()
    assert r["path"] == "Gesundheit/Praxis Beispiel/Quittung Zahnarzt.pdf"


def test_files_moved_or_removed_by_hand_are_found_again(arch):
    send(arch, fake.letter("Musterbank AG", "Kontoauszug", "2026-02-03", "Finanzen/Bank Musterbank", kind="statement"))
    run(arch)
    i = arch.get("/api/items?via=ingest", headers=A).json()["items"][0]
    (arch.root / "Archiv").mkdir()
    os.rename(arch.root / i["path"], arch.root / "Archiv" / "auszug.pdf")
    (arch.root / "Wohnen/Stadtwerke Musterstadt/2026-02-01 Stadtwerke Musterstadt Abschlag.pdf").unlink()
    (arch.root / "Archiv" / "neu.pdf").write_bytes(fake.pdf(["a file a person put here"]))
    out = store.scan(arch.conn, arch.root)
    assert (out["moved"], out["gone"], out["added"]) == (1, 1, 1)
    again = arch.get(f"/api/items/{i['id']}", headers=A).json()
    assert again["path"] == "Archiv/auszug.pdf" and again["history"][-1]["what"] == "moved"
    assert arch.get("/api/items?state=gone", headers=A).json()["items"][0]["title"] == "Stadtwerke Musterstadt Abschlag"


def test_search_finds_by_words_in_the_text(arch):
    send(arch, fake.letter("Grundschule Am Park", "Klassenfahrt", "2026-04-01", "Schule/Grundschule Am Park"))
    run(arch)
    hits = arch.get("/api/hm/search?q=klassenf", headers=A).json()["rows"]
    assert len(hits) == 1 and hits[0]["from"]["uri"].startswith("hm://hmarchivist/item/")
    assert arch.get("/api/items?q=erfundenes+schreiben", headers=A).json()["items"]
    store.index_text_one(arch.conn, arch.root, worker._pdf_text)
    assert arch.get("/api/hm/search?q=invented", headers=A).json()["rows"]


def test_undo_then_new_upload_gets_a_new_uri(arch):
    u1 = send(arch, fake.letter("A Firma", "Eins", "2026-01-01", "Finanzen")).json()["from"]["uri"]
    run(arch)
    path = arch.get(f"/api/items/{store.parse_uri(u1)}", headers=A).json()["path"]
    assert arch.delete(f"/api/hm/resolve?uri={u1}", headers=A).status_code == 204
    assert not (arch.root / path).exists()
    u2 = send(arch, fake.letter("B Firma", "Zwei", "2026-01-02", "Finanzen")).json()["from"]["uri"]
    assert u2 != u1
    ev = arch.get("/api/hm/events", headers=auth("hmc")).json()["events"]
    assert [(e["type"], e["via"]) for e in ev] == [("added", "ingest"), ("removed", "ingest"), ("added", "ingest")]


def test_a_found_file_is_never_deleted_by_the_app(arch):
    found = arch.get("/api/items?via=existing", headers=A).json()["items"][0]
    assert arch.delete(f"/api/items/{found['id']}", headers=JSON).status_code == 403
    assert (arch.root / found["path"]).is_file()


def test_unreadable_is_failed_and_on_the_badge(arch):
    r = arch.post("/api/hm/ingest", headers=A, files={"file": ("x.pdf", b"%PDF-1.4 broken", "application/pdf")})
    run(arch)
    iid = store.parse_uri(r.json()["from"]["uri"])
    assert arch.get(f"/api/items/{iid}", headers=A).json()["state"] == "failed"
    assert arch.get("/api/hm/badge", headers=A).json() == {"items": [f"failed:{iid}"]}


def test_browse_lists_folders_and_files(arch):
    top = arch.get("/api/folders", headers=A).json()
    assert [f["name"] for f in top["folders"]] == ["Finanzen", "Gesundheit", "Schule", "Wohnen"]
    fin = next(f for f in top["folders"] if f["name"] == "Finanzen")
    assert fin["total"] == 2
    bank = arch.get("/api/folders?path=Finanzen/Bank Musterbank", headers=A).json()
    assert len(bank["items"]) == 1 and bank["folders"] == []
    assert arch.get("/api/folders?path=../etc", headers=A).status_code == 400


def test_upload_button_is_via_ui_and_refuses_cross_site(arch):
    files = {"file": ("a.pdf", fake.letter("C", "D", "2026-01-01", "Finanzen"), "application/pdf")}
    assert arch.post("/api/items", headers={**A, "Sec-Fetch-Site": "cross-site"}, files=files).status_code == 403
    r = arch.post("/api/items", headers=A, files=files)
    assert r.status_code == 201
    assert arch.get("/api/hm/events", headers=auth("hmc")).json()["events"][-1]["via"] == "ui"


def test_a_local_model_is_shown_what_fits_its_context():
    """Test phase on real data: a 150 dpi PNG page overflowed Ollama's 4096-token default (its window is HMC's now)."""
    import io

    from PIL import Image

    from hmarchivist import reader
    buf = io.BytesIO()
    Image.new("RGB", (4032, 3024), "white").save(buf, "PNG")
    out = reader.fit(buf.getvalue())
    with Image.open(io.BytesIO(out)) as img:
        assert img.format == "JPEG" and max(img.size) == reader.MAX_SIDE
    with pytest.raises(reader.Unreadable):
        reader.fit(b"not a picture")
    assert len(models.prompt(None, [], [], "x" * 50_000)) < models.PROMPT_TEXT + 5_000


def _jpeg() -> bytes:
    import io

    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (3000, 2000), "white").save(buf, "JPEG")
    return buf.getvalue()


def _ocr_on(c):
    configure(ai_ocr={"backend": "onnx", "model": "ppocrv5-eslav", "endpoint": None},
              ai_vision={"backend": "openai", "model": "cloud", "endpoint": None})


def test_a_scan_is_read_here_and_goes_to_the_text_model(arch, monkeypatch):
    """With `ocr` set, a photographed letter's text goes to text.extract; no picture leaves."""
    from hmarchivist import ocr
    _ocr_on(arch)
    seen, calls = [], []
    monkeypatch.setattr(ocr, "text", lambda value, pages: seen.append([len(p) for p in pages])
                        or "Stadtwerke Musterstadt Jahresabrechnung Strom 2026 " * 4)
    monkeypatch.setattr(models, "_generate", lambda value, prompt, images, use=None, job="", check=None:
                        calls.append((value["model"], images)) or {"kind": "invoice", "counterparty": "Stadtwerke"})
    answer, label, text = worker.read(arch.conn, _jpeg(), "image/jpeg", None, "IMG_1.jpg")
    assert seen and calls == [("fake", None)] and label == "ollama/fake" and "Stadtwerke" in text


def test_a_scan_with_too_few_words_goes_to_the_vision_model(arch, monkeypatch):
    from hmarchivist import ocr
    _ocr_on(arch)
    calls = []
    monkeypatch.setattr(ocr, "text", lambda value, pages: "a b")
    monkeypatch.setattr(models, "_generate", lambda value, prompt, images, use=None, job="", check=None:
                        calls.append((value["model"], images)) or {"kind": "other"})
    worker.read(arch.conn, _jpeg(), "image/jpeg", None, "IMG_2.jpg")
    (model, images), = calls
    assert model == "cloud" and len(images) == 1
    from PIL import Image
    import io
    with Image.open(io.BytesIO(images[0])) as img:
        assert max(img.size) == reader.MAX_SIDE   # the vision model is shown the fitted picture


def test_ocr_off_or_its_model_missing_keeps_the_vision_path(arch, monkeypatch, tmp_path):
    from hmarchivist import ocr
    with pytest.raises(ocr.Off):
        ocr.engine({"backend": "none"})
    with pytest.raises(ocr.Off):
        ocr.engine({"backend": "onnx", "model": "tesseract-eng-rus"})
    monkeypatch.setattr(ocr, "MODELS", tmp_path)
    monkeypatch.setattr(ocr, "_failed", {})
    monkeypatch.setattr(ocr, "_load", lambda m: (_ for _ in ()).throw(ocr.Off(f"{m}: det.onnx missing")))
    with pytest.raises(ocr.Off):
        ocr.engine({"backend": "onnx", "model": "ppocrv5-eslav"})
    _ocr_on(arch)
    calls = []
    monkeypatch.setattr(models, "_generate", lambda value, prompt, images, use=None, job="", check=None:
                        calls.append(value["model"]) or {"kind": "other"})
    worker.read(arch.conn, _jpeg(), "image/jpeg", None, "IMG_3.jpg")
    assert calls == ["cloud"]


def test_the_prompt_opens_with_what_every_document_shares():
    """Two documents' prompts share everything up to their own folders, hint and text, so the
    model server reuses that work."""
    a = models.prompt("a scan", ["Bank", "Wohnen", "Wohnen/Heizung"], ["Anna"], "Heizung Wartung")
    b = models.prompt("a file that was kept in the folder Bank", ["Bank", "Wohnen", "Bank/Konto"], ["Anna"], "Konto")
    shared = len(__import__("os").path.commonprefix([a, b]))
    assert a[:shared].endswith("The folders at the top of the tree:\nBank\nWohnen\n\nThe deeper folders that may fit this document:\n")
    for p, mine in ((a, ("Wohnen/Heizung", "a scan", "Heizung Wartung")), (b, ("Bank/Konto", "kept in the folder Bank", "Konto"))):
        assert all(m in p[shared - 1:] for m in mine)


def test_the_prompt_carries_the_first_page_head_only():
    p = models.prompt(None, [], [], "Kopf " + "x" * 50_000)
    assert p.endswith("Kopf " + "x" * (models.PROMPT_TEXT - 5))
