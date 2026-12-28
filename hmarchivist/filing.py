"""Where a document goes and what it is called (docs/architecture.md, "Reading and filing").

Pure functions over the learned folder list and the model's answer, so a test checks every
decision without a model or a tree. The tree itself is touched only by `tree.py`.
"""
from __future__ import annotations

import datetime as dt
import re
import unicodedata

from .settings import KINDS

CANDIDATES = 40      # folders shown to the model besides every top-level one
SURE = 0.6           # below this the document goes to the unsorted folder
NEW_FOLDER = 0.8     # a new child folder is made only this sure
MAX_NAME = 120       # characters of a file name, extension included
_BAD = re.compile(r'[/\\:*?"<>|\x00-\x1f\x7f]')
_WORD = re.compile(r"[^\W_]{3,}", re.UNICODE)
# Words that say nothing about where a document belongs.
_STOP = frozenset("""und der die das den dem des mit von für fur bei zum zur ein eine einer the and for
with from you your our ihr ihre sie wir uns auf aus nach über uber vom pdf jpg png scan img datei
document dokument seite page gmbh ag kg mbh""".split())


def words(text: str | None) -> set[str]:
    """Lower-case words of three letters or more, accents folded, stop words dropped."""
    if not text:
        return set()
    t = unicodedata.normalize("NFKD", text.lower())
    t = "".join(c for c in t if not unicodedata.combining(c))
    return {w for w in _WORD.findall(t) if w not in _STOP and not w.isdigit()}


def key(counterparty: str | None) -> str:
    """A counterparty's rule key: its words, sorted, so "Stadtwerke Musterstadt GmbH" and
    "STADTWERKE MUSTERSTADT" are one rule."""
    return " ".join(sorted(words(counterparty)))


def candidates(folders: list[dict], text: str, limit: int = CANDIDATES) -> list[str]:
    """Every top-level folder, then the `limit` deeper folders sharing most words with the text.
    A folder's words are its path's and those of the counterparties seen in its file names."""
    want = words(text[:20_000])
    top = sorted(f["path"] for f in folders if f["depth"] == 1)
    scored = []
    for f in folders:
        if f["depth"] == 1:
            continue
        have = words(f["path"].replace("/", " ")) | set(f.get("words", "").split())
        n = len(want & have)
        if n:
            scored.append((-n, -f["depth"], f["path"]))
    return top + [p for _, _, p in sorted(scored)[:limit]]


def clean(part: str | None) -> str:
    """One name component: forbidden characters out, whitespace collapsed, no leading dot."""
    s = _BAD.sub(" ", part or "")
    s = " ".join(s.split()).strip(" .")
    return s


def name(doc_date: str | None, counterparty: str | None, title: str | None, person: str | None,
         ext: str, fallback: str) -> str:
    """`YYYY-MM-DD Counterparty Title (Person).ext`; the parts that are unknown are left out, and a
    document with none of them keeps its original name."""
    parts = [p for p in (doc_date, clean(counterparty), clean(title)) if p]
    if len(parts) <= (1 if doc_date else 0):
        stem = clean(fallback.rsplit(".", 1)[0]) or "document"
        parts = [doc_date, stem] if doc_date else [stem]
    stem = " ".join(parts)
    if clean(person):
        stem += f" ({clean(person)})"
    room = MAX_NAME - len(ext) - 1
    return stem[:room].rstrip(" .") + "." + ext


def numbered(filename: str, n: int) -> str:
    stem, _, ext = filename.rpartition(".")
    return f"{stem} {n}.{ext}"


def date(value) -> str | None:
    """An ISO date the model gave, if it is one and not in the future."""
    try:
        d = dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        return None
    return d.isoformat() if dt.date(1900, 1, 1) <= d <= dt.date.today() + dt.timedelta(days=366) else None


def _num(v) -> float:
    try:
        return max(0.0, min(1.0, float(v)))
    except (TypeError, ValueError):
        return 0.0


def _rel(path) -> str | None:
    """A folder path relative to the archive root, or None if it is not a safe one."""
    if not isinstance(path, str):
        return None
    parts = [clean(p) for p in path.strip().strip("/").split("/")]
    if not parts or any(not p or p.startswith(".") or p in ("..",) for p in parts):
        return None
    return "/".join(parts)


def normalise(raw: dict, cands: list[str], person=lambda name: None) -> dict:
    """The model's answer, checked: unknown kinds become `other`, the folder must be a candidate
    (or a new child of one, when sure enough). `person` turns the name the model read into the local
    name of a person (hmarchivist/persons.py `resolve`: a known name, a new proposed one, or None for
    nobody and for a name said to be no person); the default knows nobody."""
    kind = raw.get("kind") if raw.get("kind") in KINDS else "other"
    conf = _num(raw.get("confidence"))
    folder = _rel(raw.get("folder"))
    if folder not in cands:
        folder = None
    new = _rel(raw.get("new_folder"))
    if new and conf >= NEW_FOLDER and "/" in new and new.rsplit("/", 1)[0] in cands:
        folder = new
    who = person(raw.get("person"))
    return {"kind": kind, "title": clean(raw.get("title"))[:80] or None,
            "counterparty": clean(raw.get("counterparty"))[:60] or None,
            "date": date(raw.get("date")), "person": who, "folder": folder,
            "summary": (str(raw.get("summary") or "").strip()[:400]) or None,
            "language": str(raw.get("language") or "")[:8] or None, "confidence": conf}


def place(answer: dict, rule_folder: str | None, near_folder: str | None, unsorted: str,
          layout_folder: str | None = None) -> tuple[str, str]:
    """(folder, filed_by): a rule wins, then the layout's template for the kind (0.08.0), then the folder
    the nearest documents agree on, else the unsorted folder by year. The model's own folder choice places nothing: on the real tree it was right for 2
    of 36 documents and as sure of the wrong ones (docs/architecture.md, "Reading and filing"). `model` as filed_by means
    "placed beside similar documents" since 0.07.0, so the column's CHECK needs no rebuild."""
    if rule_folder:
        return rule_folder, "rule"
    if layout_folder:   # the column's CHECK predates the layout; history says "layout"
        return layout_folder, "model"
    if near_folder:
        return near_folder, "model"
    year = (answer.get("date") or dt.date.today().isoformat())[:4]
    return f"{unsorted}/{year}", "unsorted"
