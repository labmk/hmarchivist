"""The model calls, through the purposes (hmkit contract/spec.md §10).

HMArchive asks for a purpose, never a model: HMC's Models section holds each purpose's
`{backend, model, endpoint}` and HMArchive pulls it (hmarchivist/settings.py, hmarchivist/runtime.py),
to know whether the purpose is off. A generative call (`text.extract`, `vision.extract`, `text.ask`)
goes to HMC's AI gateway (contract 2.19, `hmarchivist/hmai.py`): HMC picks the model, climbs its ladder
(2.20), holds the provider keys and meters the call; HMArchive holds no provider key and no provider
code. The embedding goes there too (contract 2.21, `/_hmc/ai/embed`). `none` is the default and means a
document is filed into the unsorted folder under its original name (docs/architecture.md, "Reading and
filing").

Two purposes read: `text.extract` for a PDF that has a text layer, `vision.extract` for a scan or a
photographed page. Both answer the same JSON, which `hmarchivist/filing.py` checks. A third,
`embed.text`, turns a document or a prompt into a vector for HMC's routing (`hmarchivist/routing.py`).
A fourth, `text.ask`, proposes a layout from the old tree's names (`hmarchivist/proposal.py`).
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import time

from . import hmai, settings

log = logging.getLogger(__name__)

# Characters of the text in the prompt: the header of the first page (sender, date, subject) is what
# names and files a document (operator request). On the server's CPU the text model reads 24 tokens a
# second: 8,000 characters were 2,748 tokens and 117 s before the first word of the answer
# (2026-11-27), so the first page's head alone is about a third of that.
PROMPT_TEXT = 2_500


class Unavailable(Exception):
    """The model did not answer, or answered something that is not what was asked."""


class Off(Unavailable):
    """HMC holds no model for the purpose (`none`): the caller does what it does for a purpose that is off."""


class TooLong(Unavailable):
    """The model refused the input as longer than its context (the gateway's 413)."""


_GATE: list = []   # the gateway client, made on first use from HMARCHIVIST_HMC_URL and HMARCHIVIST_HMC_APP_KEY


def gateway() -> hmai.Gateway:
    """The client of HMC's AI gateway (contract 2.19). For: HMC holds every provider key and picks the
    model, so this app holds neither and a model change is made once, in HMC's Models."""
    if not _GATE:
        try:
            _GATE.append(hmai.from_env("HMARCHIVIST"))
        except KeyError as e:
            raise Unavailable(f"HMC's AI gateway is not configured: {e.args[0]} is not set") from None
    return _GATE[0]


def purpose(name: str) -> dict:
    """The purpose's value, its name under `purpose`."""
    return {**settings.value(settings.PURPOSES[name][0]), "purpose": name}


def label(value: dict) -> str | None:
    """`<backend>/<model>`, the id a note carries; None when the purpose is off."""
    return None if value.get("backend", "none") == "none" else f"{value['backend']}/{value['model']}"


def used() -> dict:
    """Which model each purpose used, for the plan and the report (journey.md §3)."""
    return {p: label(purpose(p)) for p in settings.PURPOSES}


def _object(r: dict) -> dict:
    """The JSON object in a gateway answer; Unavailable when it is anything else."""
    try:
        got = json.loads(r["output"])
    except (ValueError, KeyError, TypeError):
        raise Unavailable(f"{r.get('model')} answered something that is not JSON") from None
    if not isinstance(got, dict):
        raise Unavailable(f"{r.get('model')} answered something that is not a JSON object")
    return got


def _generate(value: dict, prompt: str, images: list[bytes] | None, use: dict | None = None,
              job: str = "", check=None) -> dict:
    """One call asking for JSON through HMC's gateway; the parsed object. `job` names the work item
    (HMC meters the calls of one job as one). `check(answer)` returns "" to accept or a few words
    naming what is wrong: HMC then climbs its ladder to a stronger model. `use` adds up what the call
    took and names the model that answered (`use["model"]`). Raises Off when the purpose is off,
    else Unavailable."""
    gate = gateway()
    inp = {"prompt": prompt, "images": images or [], "format": "json"}
    name, job = value["purpose"], (job or value["purpose"])[:128]
    t0 = time.monotonic()
    try:
        if check is None:
            r = gate.run(name, inp, job)
        else:
            got = gate.climb(name, inp, job, lambda a: _judge(a, check))
            r = got["answer"]
            if r is None:
                raise Unavailable(got["why"] or "no model gave a usable answer")
    except hmai.NoModel:
        raise Off(f"no model for {name}: set one in HMC's Models") from None
    except hmai.Refused as e:
        log.warning("HMC's gateway refused %s: %s", name, e)
        raise Unavailable(f"HMC's gateway refused the call: {e}") from None
    except hmai.Error as e:   # Unusable, LadderEnd, Unavailable: the item waits for a person or fails with this
        raise Unavailable(str(e)) from None
    if use is not None:
        u = r.get("usage") or {}
        use["calls"] = use.get("calls", 0) + 1
        use["tokens_in"] = use.get("tokens_in", 0) + int(u.get("in") or 0)
        use["tokens_out"] = use.get("tokens_out", 0) + int(u.get("out") or 0)
        use["seconds"] = round(use.get("seconds", 0.0) + time.monotonic() - t0, 3)
        use["model"] = r.get("model")
    return _object(r)


def _judge(r: dict, check) -> str:
    try:
        return check(_object(r)) or ""
    except Unavailable as e:
        return str(e)


PROMPT = """You file one household document into the household's folder tree and answer one JSON
object, nothing else. Use null for anything the document does not show; never invent a value.

{{
  "kind": one of {kinds}; "statement" is only a bank, card, depot or loan account's list of
    bookings or balance, "id" a passport, ID card, residence permit, visa, driving licence or a
    birth or marriage certificate, never a statement even when an office or a bank issued it,
    "authority" is a letter from a government office or agency,
    "employment" an employment contract or a letter from an employer that is not a payslip,
    "kita" anything from a child's nursery or day care, "housing" the flat itself (lease,
    landlord, property manager, service charges), "utility" a bill or contract for power, gas,
    water, internet or phone, "vehicle" anything about a car (registration, inspection, car
    insurance, the garage),
  "title": a short subject in the document's language, at most 6 words, no date, no counterparty,
  "counterparty": who sent or issued it (a company, an office, a school, a doctor), short form,
  "date": the document's own date "YYYY-MM-DD" (issue date, not a due date),
  "person": the one human the document is about, by name as written (a child, a parent or anyone),
    in the exact form of one of {people} when it is one of them; null for no one or for a company,
  "folder": exactly one of the folders below, the one a careful person would file it in,
  "new_folder": only if no folder fits but a child of one would: "<one of the folders>/<new name>",
  "summary": one sentence of at most 15 words, what the document is and what it asks for,
  "language": the document's language as a two-letter code,
  "confidence": 0 to 1, how sure you are of the folder
}}

The folders at the top of the tree:
{top}
"""
# Everything above is the same for every document of one household, and everything below differs
# (on the migration's pace): the model server reuses the work on a prompt's
# opening text from the call before, and on the server's CPU it read prompts at about 29 tokens a second,
# three quarters of a call. The hint came third and the deeper folders before the text, so only the
# first 56 tokens were ever reused. Same words, same answer asked for; only the order moved.
PROMPT_DOC = """
The deeper folders that may fit this document:
{deep}

The person who sent it said it is: {hint}.
"""


def prompt(hint: str | None, folders: list[str], people: list[str], text: str | None) -> str:
    top = [f for f in folders if "/" not in f]
    deep = [f for f in folders if "/" in f]
    out = PROMPT.format(kinds=", ".join(f'"{k}"' for k in settings.KINDS),
                        people=", ".join(people) or "(nobody named)", top="\n".join(top) or "(none yet)")
    out += PROMPT_DOC.format(deep="\n".join(deep) or "(none)", hint=hint or "not said")
    if text is not None:
        out += "\nThe document's text:\n" + text[:PROMPT_TEXT]
    return out


def extract(value: dict, hint: str | None, folders: list[str], people: list[str], text: str | None = None,
            images: list[bytes] | None = None, use: dict | None = None, job: str = "") -> dict:
    """The model's reading of one document: `text` for text.extract, `images` (rendered pages)
    for vision.extract. `job` is the document's hash. Raises Off when the purpose is off, else
    Unavailable; the caller marks the item failed with the reason."""
    return _generate(value, prompt(hint, folders, people, text), images, use, job)


def ask(value: dict, prompt: str, use: dict | None = None, job: str = "", check=None) -> dict:
    """One `text.ask` call: the JSON object the prompt asks for; `check` as `_generate`'s.
    Raises Unavailable."""
    return _generate(value, prompt, None, use, job, check)


def embed(value: dict, text: str) -> list[float]:
    """One `embed.text` call through HMC's gateway (contract 2.21): the unit vector of `text` on the
    purpose's model. Normalised again here, so a dot product of two is their cosine whatever answered.
    The text's hash names the job on HMC's meter. Raises Off, TooLong or Unavailable."""
    if value.get("backend") not in ("ollama", "openai"):
        raise Unavailable(f"backend {value.get('backend')!r} is not served by the gateway")
    try:
        got = gateway().embed("embed.text", [text], job="embed:" + hashlib.sha256(text.encode()).hexdigest()[:32])
    except hmai.NoModel as e:
        raise Off(str(e)) from None
    except hmai.TooLong as e:
        raise TooLong(f"{label(value)}: {e}") from None
    except hmai.Error as e:
        raise Unavailable(f"{label(value)} did not answer: {e}") from None
    try:
        return unit(got["vectors"][0], got.get("model") or label(value))
    except (KeyError, IndexError, TypeError) as e:
        raise Unavailable(f"{label(value)} answered something that is not an embedding") from e


def unit(vec, who: str = "the model") -> list[float]:
    """`vec` scaled to length 1; Unavailable for anything that is not a finite, nonzero list of numbers."""
    try:
        v = [float(x) for x in vec]
        norm = math.sqrt(sum(x * x for x in v))
    except (TypeError, ValueError, OverflowError) as e:
        raise Unavailable(f"{who} answered something that is not an embedding") from e
    if not v or not math.isfinite(norm) or norm == 0:
        raise Unavailable(f"{who} answered an empty or zero embedding")
    return [x / norm for x in v]
