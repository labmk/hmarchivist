"""A new folder's description: what belongs in it, so it can be filed into.

A folder made by a person ("Auto") has no documents yet, so the nearest documents never choose it:
a car repair bill went to "Purchases", where the bills like it already were. So when a scan finds a
folder that was not there before, the text model writes a short description of it from its name and
its neighbours, and the person accepts it as written or edited (the File explorer and the badge say one
waits). Only an accepted description files anything. A folder renamed in the app is described again.

An accepted description places a document while its folder holds fewer than `YOUNG` files, after the
rule and the layout's template and before the nearest documents: once it holds that many, the nearest
documents choose it on their own. It needs `MATCH` of the description's words in the document, and
only words that are rare in the archive count (in at most `COMMON` of the filed documents), so "Rechnung"
or "Kunde" never pull every bill into the new folder.
"""
from __future__ import annotations

import sqlite3
import time

from . import errors, filing, layout, models

YOUNG = 5          # files in the folder before the nearest documents take over (store.NEIGHBOURS)
MATCH = 2          # rare description words a document must carry
COMMON = 0.05      # a word in more of the filed documents than this says nothing about one folder
FLOOR = 20         # ... but a small archive's few documents of a kind are not "common"
MAX_TEXT = 400     # characters of a description
HEAD = 2_500       # characters of a document's text compared, as the model is shown (models.PROMPT_TEXT)
LANGUAGES = {"de": "German", "en": "English", "ru": "Russian", "fr": "French", "es": "Spanish", "it": "Italian",
             "nl": "Dutch", "pl": "Polish", "uk": "Ukrainian", "tr": "Turkish"}

PROMPT = """A household keeps its documents in a folder tree. A person just made the folder below.
Write what belongs in it, so documents can be filed there: one or two sentences in {language},
the language the documents are written in, naming the kinds of documents and the typical senders, with the words such
documents carry, in that language (for a car: insurance, workshop, inspection, registration, fuel, leasing).
Answer one JSON object, nothing else: {{"description": "..."}}

The new folder: {path}
Its parent: {parent}
The folders beside it: {siblings}
"""


def _language(conn: sqlite3.Connection) -> str:
    """The language most filed documents were read in: a description's words are
    matched against the documents' text, and "Auto" let the model write English for a German archive,
    so none of its words ("car", "workshop") was in any document. The folder names when none is known."""
    r = conn.execute("SELECT language, COUNT(*) n FROM item WHERE state = 'filed' AND language IS NOT NULL "
                     "GROUP BY language ORDER BY n DESC, language LIMIT 1").fetchone()
    code = (r["language"] or "").lower()[:2] if r else ""
    return LANGUAGES.get(code, code) if code else "the language of the folder names"


def eligible(conn: sqlite3.Connection, path: str) -> bool:
    """A person's folder inside the layout (or the tree when there is none), not the unsorted one."""
    unsorted = layout.unsorted(conn)
    if path == unsorted or path.startswith(unsorted + "/"):
        return False
    base = layout.root(conn)
    return not base or path.startswith(base + "/")


def found(conn: sqlite3.Connection, before: set[str], after: list[str]) -> None:
    """Called by the scan with the folder paths it knew and the ones it found: each new eligible folder
    waits for a description; a description whose folder is gone goes with it. The first scan (nothing
    known yet) learns the tree and asks for nothing."""
    gone = [p for (p,) in conn.execute("SELECT path FROM folder_note") if p not in set(after)]
    for p in gone:
        conn.execute("DELETE FROM folder_note WHERE path = ?", (p,))
    if not before:
        return
    now = int(time.time())
    for p in after:
        if p not in before and eligible(conn, p):
            conn.execute("INSERT OR IGNORE INTO folder_note (path, state, at) VALUES (?, 'wanted', ?)", (p, now))


def want(conn: sqlite3.Connection, path: str) -> None:
    """A folder made in the app waits for its description at once."""
    if eligible(conn, path):
        conn.execute("INSERT OR IGNORE INTO folder_note (path, state, at) VALUES (?, 'wanted', ?)", (path, int(time.time())))


def renamed(conn: sqlite3.Connection, old: str, new: str) -> None:
    """A folder renamed in the app is described again: its name is what the
    description is written from, so the old one may no longer fit. It files nothing until a person
    accepts the new one. The folders under it keep theirs."""
    conn.execute("UPDATE OR REPLACE folder_note SET path = ? || substr(path, ?) WHERE path LIKE ?",
                 (new, len(old) + 1, old + "/%"))
    conn.execute("DELETE FROM folder_note WHERE path = ?", (old,))
    if eligible(conn, new):
        conn.execute("INSERT OR REPLACE INTO folder_note (path, state, at) VALUES (?, 'wanted', ?)", (new, int(time.time())))


def propose_one(conn: sqlite3.Connection) -> str | None:
    """Ask the text model for the oldest wanted description; the folder's path, or None when none
    waits or the model is off. Raises models.Unavailable when it does not answer."""
    r = conn.execute("SELECT path FROM folder_note WHERE state = 'wanted' ORDER BY at, path LIMIT 1").fetchone()
    if not r:
        return None
    value = models.purpose("text.extract")
    if value.get("backend", "none") == "none":
        return None
    path = r["path"]
    parent = path.rsplit("/", 1)[0] if "/" in path else ""
    sib = [p for (p,) in conn.execute("SELECT path FROM folder WHERE depth = ? AND path != ? ORDER BY path LIMIT 40",
                                       (path.count("/") + 1, path)) if (p.rsplit("/", 1)[0] if "/" in p else "") == parent]
    prompt = PROMPT.format(path=path, parent=parent or "(top level)", siblings=", ".join(sib) or "(none)",
                           language=_language(conn))
    try:
        out = models._generate(value, prompt, None, job="folder:" + path)
    except models.Off:
        return None
    text = str(out.get("description") or "").strip()[:MAX_TEXT]
    conn.execute("UPDATE folder_note SET state = ?, text = ?, at = ? WHERE path = ? AND state = 'wanted'",
                 ("proposed" if text else "wanted", text or None, int(time.time()), path))
    return path


def _rare(conn: sqlite3.Connection, text: str) -> str:
    """The description's words that are rare in the archive, space separated."""
    total = conn.execute("SELECT COUNT(*) FROM item WHERE state = 'filed'").fetchone()[0]
    out = []
    for w in sorted(filing.words(text)):
        n = conn.execute("SELECT COUNT(*) FROM item_fts WHERE item_fts MATCH ?", (f'text : "{w}"',)).fetchone()[0]
        if n <= max(FLOOR, total * COMMON):
            out.append(w)
    return " ".join(out)


def accept(conn: sqlite3.Connection, path: str, text: str, who: str) -> dict:
    """The person's description, as proposed or edited: from now on it files documents."""
    text = " ".join((text or "").split())[:MAX_TEXT]
    if not text:
        raise errors.Invalid(key="err.describe_empty")
    if not conn.execute("SELECT 1 FROM folder_note WHERE path = ?", (path,)).fetchone():
        raise errors.NotFound(key="err.no_description")
    conn.execute("UPDATE folder_note SET state = 'accepted', text = ?, words = ?, by = ?, at = ? WHERE path = ?",
                 (text, _rare(conn, text), who, int(time.time()), path))
    return get(conn, path)


def get(conn: sqlite3.Connection, path: str) -> dict | None:
    r = conn.execute("SELECT * FROM folder_note WHERE path = ?", (path,)).fetchone()
    return dict(r) if r else None


def waiting(conn: sqlite3.Connection) -> list[dict]:
    """Descriptions a person has to accept, oldest first."""
    return [dict(r) for r in conn.execute("SELECT * FROM folder_note WHERE state = 'proposed' ORDER BY at, path")]


def place(conn: sqlite3.Connection, text: str) -> str | None:
    """The young described folder this text belongs in: the one whose rare words it carries most,
    at least MATCH of them; None when none does or two tie."""
    have = filing.words(text[:HEAD])
    best: list[tuple[int, str]] = []
    for r in conn.execute("SELECT n.path, n.words FROM folder_note n LEFT JOIN folder f ON f.path = n.path "
                          "WHERE n.state = 'accepted' AND COALESCE(f.files, 0) < ?", (YOUNG,)):
        hits = len(have & set((r["words"] or "").split()))
        if hits >= MATCH:
            best.append((hits, r["path"]))
    best.sort(reverse=True)
    if not best or (len(best) > 1 and best[0][0] == best[1][0]):
        return None
    return best[0][1]

