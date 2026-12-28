"""Routing to other apps (docs/architecture.md, "Routing"; hmkit contract/spec.md §10, §11).

HMC copies a document to hmfin, hmbi or hmtrip by its own rulesets, with this app as the source.
The app does two things for it: it keeps a vector per filed document (`embed.text`), and it answers
`classify` with a score per ruleset, which HMC measures against a threshold. HMC stays model-free and
this app never calls another app (hmkit blocks/federation.md).

The math is the reference one of hmkit's tools/mock-hmc (`demo_classify_*`), on real vectors:

- zero-shot: `max_i cos(v, p_i) - cos(v, o)`, `p_i` the ruleset's prompts, `o` the fixed text "a document";
- few-shot: `v . example_centroid - v . other_centroid`;
- combined: each margin divided by its spread (population stdev over the training items).

Every vector here is a unit vector, so a dot product is a cosine. A score only means something on the
model and basis it was measured on, so the basis is issued once by this app (the source) and HMC sends it
back unchanged; a supplied basis is never replaced by this app's own examples (spec.md §11).
"""
from __future__ import annotations

import importlib.util
import math
import re
import sqlite3
import statistics
import struct
from pathlib import Path

from . import models, mount, settings, store

# The kit's own validator, so this app refuses a request exactly as HMC, contract-check and the mock do.
# Loaded by path: the image carries that one file (Dockerfile), and nothing else of the kit.
_PATH = Path(__file__).resolve().parent.parent / "vendor" / "hmkit" / "tools" / "hmcontract.py"
_spec = importlib.util.spec_from_file_location("hmcontract", _PATH)
hc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(hc)

EMBED_CHARS = 4000    # characters of a document's text that are embedded (docs/architecture.md, "Reading and filing")
EMBED_FLOOR = 250     # halving a refused text stops here: the filing fields alone always fit
OTHER = "a document"  # the background every app computes the same way (spec.md §11, embed.text)
SAMPLE = 500          # documents that make the "other" centroid of a few-shot basis
PROMPT_CACHE = 1024
_PROMPTS: dict[tuple[str, str], list[float]] = {}   # (model, text) -> unit vector; a prompt is asked often


# --- vectors ----------------------------------------------------------------------------------

def pack(vec: list[float]) -> bytes:
    return struct.pack(f"<{len(vec)}f", *vec)


def unpack(blob: bytes, dim: int) -> list[float]:
    return list(struct.unpack(f"<{dim}f", blob))


def dot(a, b) -> float:
    return math.sumprod(a, b)


def centroid(vecs: list[list[float]]) -> list[float]:
    """The mean of unit vectors, scaled to length 1; zeros when there is none (or they cancel)."""
    if not vecs:
        return []
    mean = [sum(c) / len(vecs) for c in zip(*vecs)]
    norm = math.sqrt(dot(mean, mean))
    return [x / norm for x in mean] if norm > 1e-12 else [0.0] * len(mean)


def document_text(r) -> str:
    """What is embedded: the filing fields, then the first 4000 characters of the text. A document
    with no text layer (a scan, a found file never read) says only where it sits and what it is called."""
    head = "\n".join(p for p in (r["title"], r["counterparty"], r["kind"], r["summary"]) if p)
    body = (r["text"] or "")[:EMBED_CHARS].strip()
    if not body:
        body = "\n".join(p for p in (r["path"], r["filename"]) if p)
    return f"{head}\n{body}".strip()


def embed_one(conn: sqlite3.Connection) -> int | None:
    """Give one filed item a vector for the current `embed.text` model; its id, or None when nothing is
    left or the purpose is off. An item holding a vector of another model is picked again and the old
    one replaced: two models' vectors are never mixed (spec.md §10). Raises models.Unavailable."""
    value = models.purpose("embed.text")
    model = models.label(value)
    if model is None:
        return None
    r = conn.execute(
        "SELECT i.* FROM item i LEFT JOIN vector v ON v.item_id = i.id AND v.model = ? "
        "WHERE i.state = 'filed' AND v.item_id IS NULL ORDER BY i.id LIMIT 1",
        (model,)).fetchone()
    if not r:
        return None
    text = document_text(r)
    while True:
        try:
            vec = models.embed(value, text)
            break
        except models.TooLong:
            # A scan's text layer can be one token per character: bge-m3 on Ollama refused 3000 of
            # them as over its context and does not truncate, so the same item blocked every other.
            if len(text) <= EMBED_FLOOR:
                raise
            text = text[:max(EMBED_FLOOR, len(text) // 2)]
    try:
        conn.execute("INSERT OR REPLACE INTO vector (item_id, model, dim, data) VALUES (?, ?, ?, ?)",
                     (r["id"], model, len(vec), pack(vec)))
    except sqlite3.IntegrityError:   # the item was deleted while the model was thinking
        pass
    return r["id"]


def coverage(conn: sqlite3.Connection, model: str | None) -> dict:
    """Whole-app counts under `model` (spec.md §11): filed documents, and those with a vector of it."""
    total = conn.execute("SELECT COUNT(*) FROM item WHERE state = 'filed'").fetchone()[0]
    scored = conn.execute("SELECT COUNT(*) FROM item i JOIN vector v ON v.item_id = i.id AND v.model = ? "
                          "WHERE i.state = 'filed'", (model,)).fetchone()[0] if model else 0
    return {"model": model, "total": total, "scored": scored, "missing": total - scored}


def _vectors(conn, model: str, ids: list[int]) -> dict[int, list[float]]:
    out = {}
    for k in range(0, len(ids), 400):
        chunk = ids[k:k + 400]
        for r in conn.execute("SELECT item_id, dim, data FROM vector WHERE model = ? AND item_id IN "
                              f"({','.join('?' * len(chunk))})", (model, *chunk)):
            out[r["item_id"]] = unpack(r["data"], r["dim"])
    return out


def _spread(ids: list[int], n: int) -> list[int]:
    """`n` of `ids`, evenly spaced: the same ones every time, and not only the oldest."""
    if len(ids) <= n:
        return ids
    return [ids[k * len(ids) // n] for k in range(n)]


# --- scoring ----------------------------------------------------------------------------------

def _prompt(value: dict, model: str, text: str) -> list[float]:
    v = _PROMPTS.get((model, text))
    if v is None:
        v = models.embed(value, text)
        if len(_PROMPTS) >= PROMPT_CACHE:
            _PROMPTS.clear()
        _PROMPTS[(model, text)] = v
    return v


def zero_shot(v, prompts: list[list[float]], other: list[float]) -> float:
    return max(dot(v, p) for p in prompts) - dot(v, other)


def few_shot(v, entry: dict) -> float:
    return dot(v, entry["example_centroid"]) - dot(v, entry["other_centroid"])


def score(v, entry: dict, prompts, other) -> float:
    m = entry["method"]
    if m == "zero-shot":
        value = zero_shot(v, prompts, other)
    elif m == "few-shot":
        value = few_shot(v, entry)
    else:
        value = few_shot(v, entry) / entry["scales"]["few_shot"] + zero_shot(v, prompts, other) / entry["scales"]["zero_shot"]
    return round(value, 8)


def issue_basis(conn, model: str, rule: dict, prompts, other, scored: list[int], own: dict[int, list[float]]) -> dict | None:
    """This app's basis for one ruleset, or None when it has neither a usable example nor a prompt.
    Examples are only this app's own items with a vector; a uri it does not hold is skipped (spec.md §11)."""
    ex_ids = sorted({i for u in rule.get("examples", []) if (i := own_id(u)) in own})
    entry = {"model": model, "method": "zero-shot", "scales": {}}
    if ex_ids:
        chosen = set(ex_ids)
        rest = [i for i in scored if i not in chosen]
        pool = _spread(rest, SAMPLE)
        got = {**own, **_vectors(conn, model, [i for i in pool if i not in own])}
        ex_c = centroid([own[i] for i in ex_ids])
        if any(ex_c):   # examples that cancel out are no example
            entry.update(method="few-shot", example_centroid=ex_c,
                         other_centroid=centroid([got[i] for i in pool if i in got]) or [0.0] * len(ex_c))
            if prompts:
                train = ex_ids + _spread(rest, len(ex_ids))
                tv = {**got, **_vectors(conn, model, [i for i in train if i not in got])}
                zs = [zero_shot(tv[i], prompts, other) for i in train if i in tv]
                fs = [few_shot(tv[i], entry) for i in train if i in tv]
                sz, sf = statistics.pstdev(zs), statistics.pstdev(fs)
                if sz > 0 and sf > 0:
                    entry.update(method="combined", scales={"zero_shot": sz, "few_shot": sf})
                elif not sf > 0:   # the examples' few-shot margin has no spread: the prompts decide
                    entry = {"model": model, "method": "zero-shot", "scales": {}}
                # else the prompts' margin has none: the few-shot basis stands (a usable single method)
    if entry["method"] == "zero-shot" and not prompts:
        return None
    return entry


def own_id(uri) -> int | None:
    m = re.fullmatch(rf"hm://{mount.NAME}/item/(\d+)", uri) if isinstance(uri, str) else None
    return int(m.group(1)) if m and int(m.group(1)) <= 2 ** 63 - 1 else None


def classify(conn: sqlite3.Connection, body) -> tuple[int, dict]:
    """The `classify` route's answer to a body that already is JSON: (status, payload)."""
    if hc.classify_request_errors(body):   # details can carry a caller's uris: not echoed, not logged
        return 400, {"error": "invalid", "message": "invalid classify request"}
    value = models.purpose("embed.text")
    model = models.label(value)
    if model is None:
        return 409, {"error": "embed.text is off"}
    supplied = body.get("basis")
    if supplied is not None and any(e["model"] != model for e in supplied.values()):
        return 409, {"error": "basis model differs", "code": "basis_model_mismatch"}
    paged = body.get("all") is True
    after = body.get("after")
    if after is not None and not (after.isascii() and after.isdigit()):
        return 400, {"error": "invalid", "message": "after must be a numeric item id"}
    limit = body.get("limit", 200)
    one = None
    if not paged:
        one = own_id(body["uri"])
        row = conn.execute("SELECT state FROM item WHERE id = ?", (one,)).fetchone() if one else None
        if not row or row["state"] == "gone":
            return 404, {"error": "not_found"}
    cov = coverage(conn, model)
    d = conn.execute("SELECT dim FROM vector WHERE model = ? LIMIT 1", (model,)).fetchone()
    dim = d["dim"] if d else None
    if supplied is not None and dim is not None and any(
            e["method"] != "zero-shot" and len(e["example_centroid"]) != dim for e in supplied.values()):
        return 400, {"error": "invalid", "message": "basis dimension differs from the active model"}
    if paged:
        lo = min(int(after), 2 ** 63 - 1) if after is not None else 0
        rows = conn.execute(
            "SELECT i.*, v.dim, v.data FROM item i JOIN vector v ON v.item_id = i.id AND v.model = ? "
            "WHERE i.state = 'filed' AND i.id > ? ORDER BY i.id LIMIT ?", (model, lo, limit + 1)).fetchall()
        if cov["scored"] == 0:
            return 409, {"error": "no usable vectors", "code": "no_vectors", **cov}
    else:
        rows = conn.execute(
            "SELECT i.*, v.dim, v.data FROM item i JOIN vector v ON v.item_id = i.id AND v.model = ? "
            "WHERE i.id = ? AND i.state = 'filed'", (model, one)).fetchall()
        if not rows:
            return 409, {"error": "no usable vector", "code": "no_vectors", **cov}
    more = paged and len(rows) > limit
    rows = rows[:limit]
    vecs = {r["id"]: unpack(r["data"], r["dim"]) for r in rows}
    rules = body["rulesets"]
    try:
        other = None
        prompts = {}
        for rule in rules:
            need = supplied is None or supplied[rule["id"]]["method"] != "few-shot"
            prompts[rule["id"]] = [_prompt(value, model, p) for p in rule.get("prompts", [])] if need else []
        if any(prompts.values()):
            other = _prompt(value, model, OTHER)
        if any(len(p) != dim for ps in prompts.values() for p in ps) or (other and len(other) != dim):
            raise models.Unavailable(f"{model}: the prompt vectors and the document vectors differ in size")
        basis = supplied
        if basis is None:
            scored = [r[0] for r in conn.execute(
                "SELECT i.id FROM item i JOIN vector v ON v.item_id = i.id AND v.model = ? "
                "WHERE i.state = 'filed' ORDER BY i.id", (model,))]
            ids = sorted({i for rule in rules for u in rule.get("examples", []) if (i := own_id(u)) is not None})
            own = _vectors(conn, model, [i for i in ids if i in set(scored)])
            basis = {}
            for rule in rules:
                entry = issue_basis(conn, model, rule, prompts[rule["id"]], other, scored, own)
                if entry is None:
                    return 409, {"error": "no usable source examples or prompts", "code": "no_examples"}
                basis[rule["id"]] = entry
        scores = {r["id"]: {rule["id"]: score(vecs[r["id"]], basis[rule["id"]], prompts[rule["id"]], other)
                            for rule in rules} for r in rows}
    except (models.Unavailable, ValueError) as e:   # ValueError: a stored vector of another size
        return 503, {"error": "unavailable", "message": str(e)}
    if models.label(models.purpose("embed.text")) != model:   # changed while scoring: nothing is comparable
        return 409, {"error": "embedding model changed; measure again", "code": "basis_model_mismatch"}
    if not paged:
        out = {"scores": scores[one], "model": model}
        if supplied is not None:
            out["basis"] = basis
        return 200, out
    items = []
    for r in rows:
        it = {"from": {"app": mount.NAME, "uri": store.uri(r["id"]), "label": store.label(r)},
              "sha256": r["sha256"], "scores": scores[r["id"]]}
        if r["kind"] in settings.KINDS:   # every kind is an ingest hint: the item's label (1.49)
            it["labels"] = [r["kind"]]
        items.append(it)
    return 200, {"items": items, "model": model, "basis": basis,
                 "next": str(rows[-1]["id"]) if more else None, **{k: cov[k] for k in ("total", "scored", "missing")}}
