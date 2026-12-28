"""HMArchive's settings: the `settings` items of the document (hmkit contract/spec.md §1, §4, §10).

HMC holds the values and HMArchive pulls them (hmarchivist/runtime.py, hmarchivist#39, contract
2.0); there is no table, no owner flag and no write path here. `value(key)` is the one reader:
HMC's value when the code accepts it, else the declared default, so a value outside what a type
can say (HMC checks types only) reads as unset rather than breaking a worker.
"""
from __future__ import annotations

from typing import Any

from . import runtime

BACKENDS = ("none", "onnx", "ollama", "openai", "anthropic", "gemini")  # spec.md §10
CHOICES = ["ollama", "openai", "anthropic", "gemini"]  # the backends HMC can run a generative purpose on

# purpose -> (key, label). docs/architecture.md "Reading and filing": a PDF with a text layer is read by
# text.extract, a scan or a picture by vision.extract.
PURPOSES = {
    "text.extract": ("ai_text", "Reading documents (text)"),
    "vision.extract": ("ai_vision", "Reading scans and photographed documents"),
    # Document vectors for HMC's routing (spec.md §10, §11 classify): off until HMC sets a model.
    "embed.text": ("ai_embed", "Routing copies to other apps (document vectors)"),
    # Scans read on this server, then by text.extract (ocr.py): off, a scan goes to vision.extract.
    "ocr": ("ai_ocr", "Reading scans on this server (OCR)"),
    # The old tree's names, never contents, for a proposed layout before a migration (proposal.py).
    "text.ask": ("ai_ask", "Proposing a layout from the old folder names"),
}
# ocr runs in process; vectors come from the two backends that serve embeddings; the rest over HTTP.
PURPOSE_CHOICES = {"ocr": ["onnx"], "embed.text": ["ollama", "openai"]}
OFF = {"backend": "none"}  # until HMC sets a model, a document is filed into the unsorted folder

UNSORTED = "unsorted_folder"
SCAN_MINUTES = "scan_minutes"
# The model's language (proposal.py): its own words, area names, new sub folders and reasons, are in the
# household's interface language unless overridden; a name kept from the old tree stays as written.
LANGUAGE = "language"            # the household's, HMC's hm/language, a two-letter code
MODEL_LANGUAGE = "model_language"
LANGUAGES = {"en": "English", "de": "German", "ru": "Russian", "uk": "Ukrainian", "hy": "Armenian",
             "fr": "French", "es": "Spanish", "it": "Italian"}
# housing (the flat: lease, landlord, service charges), utility (power, gas, internet, phone bills)
# and vehicle (registration, inspection, car insurance, the garage): 2.03.0, so the default layout's
# Apartment and Auto receive documents of their own (layout.AREAS).
KINDS = ("statement", "invoice", "receipt", "payslip", "employment", "contract", "insurance", "tax",
         "authority", "letter", "medical", "kita", "school", "id", "booking", "schedule", "manual",
         "housing", "utility", "vehicle", "other")
# SUGGEST is what the board shows as a dashed hint, never a route (spec.md §11 `kinds`). For: a default
# route would copy a household's documents to an app that nobody chose.
_SUGGEST_BY_APP = {"hmfin": ("statement", "invoice", "receipt", "payslip", "contract", "insurance", "tax",
                             "utility", "housing", "vehicle"),
                   "hmtrip": ("booking", "id"),
                   "hmbi": ("schedule", "school", "kita")}
SUGGEST_APPS = tuple(_SUGGEST_BY_APP)   # the apps the board offers before any is routed
SUGGEST = {k: [app for app, ks in _SUGGEST_BY_APP.items() if k in ks] for k in KINDS}
INTS = {SCAN_MINUTES: (1, 1440, 10)}


def items() -> list[dict]:
    """The `hm-settings/1` items the document declares (what `admin.schema` served until 1.00.0)."""
    s = [{"key": UNSORTED, "layer": "instance", "type": "string", "default": "_Inbox",
          "label": "Folder for what could not be placed", "group": "filing",
          "help": "A top-level folder; a document the model cannot place, or any document while "
                  "reading is off, is filed here under its year."},
         {"key": SCAN_MINUTES, "layer": "instance", "type": "int", "default": INTS[SCAN_MINUTES][2],
          "label": "Look at the folder tree every (minutes)", "group": "filing",
          "help": "Files moved, added or removed by hand (or by sync) are picked up at the next look, "
                  f"{INTS[SCAN_MINUTES][0]} to {INTS[SCAN_MINUTES][1]}."}]
    s.append({"key": LANGUAGE, "layer": "instance", "type": "string", "default": "en", "ref": "hm/language",
              "label": "Household language", "group": "ai"})
    s.append({"key": MODEL_LANGUAGE, "layer": "instance", "type": "enum", "default": "interface",
              "choices": ["interface", *LANGUAGES], "group": "ai", "label": "The model's language",
              "choices_labels": {"interface": "As the interface (the household language)", **LANGUAGES},
              "help": "Area names, new sub folders and reasons are written in it; a folder name kept "
                      "from the old tree stays as written."})
    for p, (key, label) in PURPOSES.items():
        s.append({"key": key, "layer": "instance", "type": "purpose", "ref": f"ai/{p}",
                  "choices": PURPOSE_CHOICES.get(p, CHOICES), "default": OFF, "label": label, "group": "ai"})
    return s


def declared() -> dict[str, dict]:
    return {s["key"]: s for s in items()}


def _purpose_ok(v: Any, key: str) -> bool:
    if not isinstance(v, dict) or set(v) - {"backend", "model", "endpoint"}:
        return False
    b = v.get("backend")
    ok = next((PURPOSE_CHOICES.get(p, CHOICES) for p, (k, _) in PURPOSES.items() if k == key), CHOICES)
    if b == "none":
        return v.get("model") is None
    return (b in ok and isinstance(v.get("model"), str) and bool(v["model"])
            and (v.get("endpoint") is None or isinstance(v["endpoint"], str)))


def value(key: str) -> Any:
    """HMC's value for a declared key, or its default (None for a secret) when HMC holds none or
    holds one the code does not accept."""
    s = declared()[key]
    v = runtime.value(key)
    t = s["type"]
    if t == "secret":
        return v.strip() if isinstance(v, str) and v.strip() else None
    if t == "int":
        lo, hi, _ = INTS[key]
        ok = type(v) is int and lo <= v <= hi
    elif t == "string":
        ok = isinstance(v, str) and (key != UNSORTED or (bool(v.strip()) and "/" not in v and not v.startswith(".")))
    elif t == "enum":
        ok = v in s["choices"]
    else:
        ok = _purpose_ok(v, key)
    return v if ok else s.get("default")


def model_language() -> str:
    """The language the model writes its own words in, as a name ("German"): the override, else the
    household's (hm/language), else English."""
    v = value(MODEL_LANGUAGE)
    code = value(LANGUAGE) if v == "interface" else v
    return LANGUAGES.get(code or "", "English")
