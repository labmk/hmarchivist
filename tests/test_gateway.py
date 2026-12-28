"""The generative calls go to HMC's AI gateway (contract 2.19, 2.20) and nowhere else: this app holds
no provider key and no provider request code."""
import pytest

from hmarchivist import hmai, models, settings

VALUE = {"backend": "anthropic", "model": "m", "purpose": "text.extract"}


class Gate:
    """A stand-in for hmai.Gateway: records each call and answers with what it was given."""

    def __init__(self, answers=None, error=None):
        self.calls, self.answers, self.error = [], list(answers or []), error

    def run(self, purpose, input, job, rung="basic"):
        self.calls.append((purpose, job, input, rung))
        if self.error:
            raise self.error
        return self.answers.pop(0)

    def climb(self, purpose, input, job, check):
        return hmai.Gateway.climb(self, purpose, input, job, check)


def _answer(output, model="anthropic/claude-x", nxt=None):
    return {"output": output, "model": model, "rung": "basic", "usage": {"in": 10, "out": 4}, "next": nxt}


@pytest.fixture
def gate(monkeypatch):
    def install(**kw):
        g = Gate(**kw)
        monkeypatch.setattr(models, "_GATE", [g])
        return g
    return install


def test_a_call_sends_its_purpose_job_and_input_and_reports_the_model_and_tokens(gate):
    g = gate(answers=[_answer('{"folder": "Bank"}')])
    use = {}
    got = models._generate(VALUE, "p", [b"\x89PNG.."], use, job="doc:abc")
    assert got == {"folder": "Bank"}
    assert g.calls == [("text.extract", "doc:abc", {"prompt": "p", "images": [b"\x89PNG.."], "format": "json"}, "basic")]
    assert (use["tokens_in"], use["tokens_out"], use["model"]) == (10, 4, "anthropic/claude-x")


def test_a_rejected_answer_climbs_to_the_next_rung_with_the_same_job(gate):
    g = gate(answers=[_answer('{"map": {}}', nxt="advanced"), _answer('{"map": {"A": "B"}}', "openai/big")])
    use = {}
    got = models.ask({**VALUE, "purpose": "text.ask"}, "p", use, job="layout:1",
                     check=lambda a: "" if a["map"] else "no folder placed")
    assert got == {"map": {"A": "B"}} and use["model"] == "openai/big"
    assert [c[3] for c in g.calls] == ["basic", "next"] and {c[1] for c in g.calls} == {"layout:1"}


@pytest.mark.parametrize("error, expect", [
    (hmai.Unusable("empty answer"), "empty answer"),
    (hmai.LadderEnd("no rung left"), "no rung left"),
    (hmai.Unavailable("HMC unreachable: refused"), "unreachable"),
    (hmai.Refused("no key"), "refused the call")])
def test_a_gateway_failure_is_the_existing_unavailable_path(gate, error, expect):
    gate(error=error)
    with pytest.raises(models.Unavailable, match=expect) as e:
        models._generate(VALUE, "p", None, job="doc:abc")
    assert not isinstance(e.value, models.Off)


def test_a_purpose_set_to_none_in_hmc_is_off_not_failed(gate):
    gate(error=hmai.NoModel("no_model"))
    with pytest.raises(models.Off):
        models._generate(VALUE, "p", None, job="doc:abc")


def test_a_gateway_with_no_url_or_key_is_unavailable(monkeypatch):
    monkeypatch.setattr(models, "_GATE", [])
    monkeypatch.setenv("HMARCHIVIST_HMC_URL", "http://hmc.invalid")
    monkeypatch.delenv("HMARCHIVIST_HMC_APP_KEY", raising=False)
    with pytest.raises(models.Unavailable, match="HMARCHIVIST_HMC_APP_KEY"):
        models.gateway()
    monkeypatch.setenv("HMARCHIVIST_HMC_APP_KEY", "key-invented")
    assert models.gateway().url == "http://hmc.invalid"


def test_the_purpose_value_names_its_purpose_and_carries_no_key():
    from hmarchivist import runtime
    runtime.use({"ai_text": {"backend": "openai", "model": "m"}, "ai_embed": {"backend": "openai", "model": "e"}})
    assert models.purpose("text.extract") == {"backend": "openai", "model": "m", "purpose": "text.extract"}
    assert models.purpose("embed.text") == {"backend": "openai", "model": "e", "purpose": "embed.text"}
    runtime.reset()


def test_generative_purposes_take_every_backend_and_vectors_only_the_two_that_serve_them():
    items = settings.declared()
    for key in ("ai_text", "ai_vision", "ai_ask"):
        assert items[key]["choices"] == ["ollama", "openai", "anthropic", "gemini"]
    assert items["ai_embed"]["choices"] == ["ollama", "openai"]
    assert settings._purpose_ok({"backend": "anthropic", "model": "claude-x"}, "ai_vision")
    assert not settings._purpose_ok({"backend": "anthropic", "model": "claude-x"}, "ai_embed")
    assert not [s for s in settings.items() if s["type"] == "secret" and (s.get("ref") or "").startswith("llm")]
