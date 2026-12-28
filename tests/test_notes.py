"""A new folder's description (notes.py): proposed by the model, accepted by a person, filed into."""
import pytest
from conftest import auth, configure

import fake
from hmarchivist import models, notes, store, worker
from test_flow import A, run, send, teach

BOSS = {**auth("boss"), "Content-Type": "application/json"}
CAR = "Auto: Rechnungen der Werkstatt, Inspektion, Kfz-Versicherung, Zulassung und Tankbelege."


@pytest.fixture
def arch(client, monkeypatch):
    root = client.app.state.root
    fake.build(root)
    store.scan(client.conn, root)
    asked = []

    def gen(value, prompt, images, use=None, job="", check=None):
        if "A person just made the folder" in prompt:
            asked.append(prompt)
            return {"description": CAR}
        return fake.model(value, prompt, images, use, job, check)
    monkeypatch.setattr(models, "_generate", gen)
    configure(ai_text={"backend": "ollama", "model": "fake", "endpoint": None})
    client.root, client.asked = root, asked
    return client


def test_the_first_scan_asks_for_nothing_and_a_new_folder_waits(arch):
    assert notes.waiting(arch.conn) == [] and arch.conn.execute("SELECT COUNT(*) FROM folder_note").fetchone()[0] == 0
    (arch.root / "Auto").mkdir()
    store.scan(arch.conn, arch.root)
    assert notes.get(arch.conn, "Auto")["state"] == "wanted"
    assert notes.propose_one(arch.conn) == "Auto"
    n = notes.get(arch.conn, "Auto")
    assert n["state"] == "proposed" and n["text"] == CAR and "Auto" in arch.asked[0]
    assert "folder:Auto" in store.badge(arch.conn)
    d = arch.get("/ops/details", params={"path": "Auto"}, headers=A).json()
    assert d["state"] == "proposed" and "Kfz-Versicherung" in d["description"] and d["files"] == 0


def test_the_description_is_asked_in_the_language_the_documents_are_in(arch):
    """A German archive's folder "Auto" got an English description, whose words no document carried."""
    (arch.root / "Auto").mkdir()
    store.scan(arch.conn, arch.root)
    notes.propose_one(arch.conn)
    assert "the language of the folder names" in arch.asked[-1]
    send(arch, fake.letter("Werkstatt Meier", "Inspektion", "2026-11-20", "Einkauf"))
    run(arch)
    (arch.root / "Boot").mkdir()
    store.scan(arch.conn, arch.root)
    notes.propose_one(arch.conn)
    assert "sentences in German," in arch.asked[-1] and "Boot" in arch.asked[-1]


def test_a_proposed_description_files_nothing_until_accepted(arch):
    teach(arch, "Einkauf", "Werkstatt Meier")
    (arch.root / "Auto").mkdir()
    store.scan(arch.conn, arch.root)
    notes.propose_one(arch.conn)
    letter = lambda s: fake.letter("Werkstatt Meier", s, "2026-11-20", "Einkauf") + b""
    send(arch, letter("Inspektion Kfz"))
    run(arch)
    assert arch.conn.execute("SELECT path FROM item WHERE title = 'Inspektion Kfz'").fetchone()[0].startswith("Einkauf/")
    # The person accepts it, edited: "Werkstatt" and "Inspektion" are its words now.
    notes.accept(arch.conn, "Auto", CAR + " Werkstatt Meier.", "anna")
    assert "folder:Auto" not in store.badge(arch.conn)
    send(arch, letter("Inspektion Kfz zweite"))
    run(arch)
    path = arch.conn.execute("SELECT path FROM item WHERE title = 'Inspektion Kfz zweite'").fetchone()[0]
    assert path.startswith("Auto/")
    assert "described folder" in arch.conn.execute(
        "SELECT detail FROM history WHERE what = 'filed' ORDER BY id DESC LIMIT 1").fetchone()[0]


def test_a_grown_folder_is_left_to_the_nearest_documents(arch, monkeypatch):
    (arch.root / "Auto").mkdir()
    store.scan(arch.conn, arch.root)
    notes.propose_one(arch.conn)
    notes.accept(arch.conn, "Auto", CAR, "anna")
    assert notes.place(arch.conn, "Werkstatt Inspektion Zulassung") == "Auto"
    arch.conn.execute("UPDATE folder SET files = ? WHERE path = 'Auto'", (notes.YOUNG,))
    assert notes.place(arch.conn, "Werkstatt Inspektion Zulassung") is None
    assert notes.place(arch.conn, "nur Zulassung") is None   # one word is not enough


def test_accept_over_http_and_a_rename_asks_again(arch):
    r = arch.post("/files/new", headers=A, data={"path": "", "name": "Auto"})
    assert r.status_code in (200, 303)
    assert notes.get(arch.conn, "Auto")["state"] == "wanted"
    notes.propose_one(arch.conn)
    r = arch.post("/files/describe", headers=A, data={"path": "Auto", "text": "Alles zum Auto, Werkstatt."})
    assert r.status_code in (200, 303) and notes.get(arch.conn, "Auto")["state"] == "accepted"
    assert notes.get(arch.conn, "Auto")["by"] == "anna"
    arch.post("/files/rename", headers=A, data={"path": "Auto", "name": "Fahrzeug"})
    assert notes.get(arch.conn, "Auto") is None and notes.get(arch.conn, "Fahrzeug")["state"] == "wanted"
    assert notes.place(arch.conn, "Alles zum Auto, Werkstatt.") is None   # nothing files until accepted again
    with pytest.raises(Exception):
        notes.accept(arch.conn, "Fahrzeug", "   ", "anna")


def test_the_unsorted_folder_and_a_gone_folder_get_no_description(arch):
    unsorted = store.layout.unsorted(arch.conn)
    (arch.root / unsorted / "2031").mkdir(parents=True)
    (arch.root / "Auto").mkdir()
    store.scan(arch.conn, arch.root)
    assert notes.get(arch.conn, f"{unsorted}/2031") is None and notes.get(arch.conn, "Auto")
    (arch.root / "Auto").rmdir()
    store.scan(arch.conn, arch.root)
    assert notes.get(arch.conn, "Auto") is None
