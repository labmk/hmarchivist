"""HMC holds hmarchivist's settings and people and hmarchivist pulls them (hmkit contract/spec.md §4
App state, 2.0; hmarchivist#39). The client itself (hmarchivist/hmstate.py) is hmkit's, tested there
against mock-hmc; here are hmarchivist's readers of the copy, startup and hooks."""
import time

import pytest
from conftest import AUD, JWKS, household

from hmarchivist import runtime, settings
from hmarchivist.main import create_app


@pytest.fixture(autouse=True)
def _restore():
    runtime.reset()
    yield
    runtime.reset()


def test_readers_take_hmcs_copy_and_fall_back_to_the_declared_default():
    runtime.use({})   # before the first copy, or a key HMC holds nothing for
    assert settings.value("unsorted_folder") == "_Inbox" and settings.value("scan_minutes") == 10
    assert settings.value("ai_text") == {"backend": "none"}
    runtime.use({"unsorted_folder": "Eingang", "scan_minutes": 30,
                 "ai_text": {"backend": "ollama", "model": "m", "endpoint": None}})
    assert settings.value("unsorted_folder") == "Eingang" and settings.value("scan_minutes") == 30
    assert settings.value("ai_text")["backend"] == "ollama"


def test_a_value_the_code_does_not_accept_reads_as_the_default():
    runtime.use({"unsorted_folder": "a/b", "scan_minutes": 0, "ai_text": {"backend": "openai"},
                 "ai_vision": {"backend": "ollama", "model": "m", "x": 1}, "ai_ocr": {"backend": "ollama", "model": "m"}})
    assert settings.value("unsorted_folder") == "_Inbox" and settings.value("scan_minutes") == 10
    assert settings.value("ai_text") == {"backend": "none"} and settings.value("ai_vision") == {"backend": "none"}
    assert settings.value("ai_ocr") == {"backend": "none"}    # ocr is in process: only onnx
    runtime.use({"unsorted_folder": ".hidden", "scan_minutes": True})
    assert settings.value("unsorted_folder") == "_Inbox" and settings.value("scan_minutes") == 10


def test_the_declared_items_are_the_ones_admin_schema_served():
    assert [(s["key"], s["type"], s.get("ref")) for s in settings.items()] == [
        ("unsorted_folder", "string", None), ("scan_minutes", "int", None),
        ("language", "string", "hm/language"), ("model_language", "enum", None), ("ai_text", "purpose", "ai/text.extract"), ("ai_vision", "purpose", "ai/vision.extract"),
        ("ai_embed", "purpose", "ai/embed.text"), ("ai_ocr", "purpose", "ai/ocr"), ("ai_ask", "purpose", "ai/text.ask")]


def test_the_people_are_hmcs_list_and_the_names_come_from_it():
    runtime.use({}, household({"anna": "Anna"}))
    assert runtime.display("anna") == "Anna" and runtime.display("ben") == "ben" and runtime.display("zed") == "zed"
    assert runtime.names() == ["Anna", "ben", "boss"]
    assert runtime.enabled("anna") and not runtime.enabled("zed") and not runtime.enabled(None)


def test_before_the_first_copy_a_known_row_may_still_act():
    """A restart with HMC away must not stop the mailboxes and the chat (hmbi's display keys do the same)."""
    assert runtime.enabled("anna") and runtime.people() == [] and runtime.names() == []
    runtime.STATE = runtime.Fixed({}, [])
    runtime.STATE.version = None
    assert runtime.enabled("anna")


def test_the_first_copy_is_a_start_not_a_change(monkeypatch):
    seen, firsts = [], []
    monkeypatch.setattr(runtime, "_hooks", [lambda b, a: seen.append((b, a))])
    monkeypatch.setattr(runtime, "_first", [lambda: firsts.append(1)])
    st = runtime._Pulled("http://hmc.invalid", "hma_" + "k" * 43, "hmarchivist")
    answers = iter([(200, {"version": "1", "settings": {"x": 1}, "people": []}),
                    (200, {"version": "2", "settings": {"x": 2}, "people": []})])
    monkeypatch.setattr(st, "_call", lambda *a, **k: next(answers))
    st.refresh()
    assert seen == [] and firsts == [1] and not runtime.copied()
    st.refresh(wait=5)
    assert seen == [({"x": 1}, {"x": 2})] and firsts == [1]


def test_without_hmc_the_app_refuses_to_start(monkeypatch, tmp_path):
    monkeypatch.delenv("HMARCHIVIST_HMC_URL", raising=False)
    monkeypatch.delenv("HMARCHIVIST_HMC_APP_KEY", raising=False)
    with pytest.raises(RuntimeError):
        runtime.start()
    monkeypatch.delenv("HMARCHIVIST_HMC_JWKS", raising=False)
    monkeypatch.delenv("HMARCHIVIST_HMC_AUD", raising=False)
    with pytest.raises(SystemExit):
        create_app(tmp_path, None, None, worker=False)


def test_start_serves_without_waiting_for_hmc(monkeypatch):
    """HMC reads the document from the running app at every Update and answers app/state only
    once it declares settings: waiting for HMC first never came up (hmkit 6.16.2)."""
    monkeypatch.setenv("HMARCHIVIST_HMC_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("HMARCHIVIST_HMC_APP_KEY", "hma_" + "k" * 43)
    t0 = time.monotonic()
    runtime.start()
    assert time.monotonic() - t0 < 1 and not runtime.STATE.ready.is_set() and not runtime.copied()
    assert settings.value("scan_minutes") == 10


def test_the_document_declares_the_settings_and_no_admin_routes(tmp_path):
    runtime.use({})
    from fastapi.testclient import TestClient
    with TestClient(create_app(tmp_path, JWKS, AUD, worker=False)) as c:
        doc = c.get("/.well-known/hm-app.json").json()
    assert doc["settings"] == settings.items() and doc["managed_by"] == "hmc" and doc["contract"] == "2.25" and doc["profile"] == ["birth_date"]
    assert doc["admin"] == {"backup": "api/admin/hmc/backup"}
