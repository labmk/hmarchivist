"""The people the documents are about (docs/architecture.md, "People"; contract 2.8 `people`).

The model names whoever a document is about, a child or a parent included, also someone HMC's household
does not hold yet. The name is kept as a `person` row, `proposed` until HMC's operator decides: bound to
a household person, or "not a person" (`ignored`). The document is filed under the name at once.

`item.person` stays the local name as text: file names (`filing.name`) and the layout's `{person}` read
it. A rename therefore rewrites the item, the file name that carries ` (Old)` and the folder named by
`{person}`, in that order, and a merge is a rename into the survivor's name.

Why the key is folded: the same human is "Anna Muster", "MUSTER ANNA" and "Mrs Anna Muster" on three
letters. The rules are hmtrip's (`people.normalise`, `strip_honorific`), copied and not imported, since
an app does not import another app.
"""
from __future__ import annotations

import logging
import re
import sqlite3
import time
import unicodedata
from pathlib import Path

from . import errors, filing, layout, runtime, store
from .db import tx

log = logging.getLogger("hmarchivist.persons")
LABEL = "documents"   # what the contract's `count` counts
MAX_NAME = 60
MAX_WORDS = 5   # a longer "name" is a sentence the model made up
STATES = ("proposed", "bound", "ignored")
# Titles a letter prints and nobody thinks of as part of a name; dropped before the name is kept.
HONORIFICS = {"mr", "mrs", "ms", "miss", "mx", "dr", "prof", "sr", "sra", "srta", "herr", "frau", "mme",
              "mlle", "sig", "sig.ra", "г-н", "г-жа"}
# What a model answers for "nobody": never a person, whatever the case.
NOBODY = {"null", "none", "n/a", "na", "unknown", "unbekannt", "нет", "-"}


def strip_honorific(name: str) -> str:
    """"Mrs Anna Muster" -> "Anna Muster": leading titles only, a word in the middle is part of the name."""
    words = str(name or "").split()
    while words and words[0].strip(".,").casefold() in HONORIFICS:
        words.pop(0)
    return " ".join(words) or str(name or "").strip()


def fold(name: str) -> str:
    """A name as a comparable key: accents stripped, order ignored, one-letter parts dropped, any
    script's letters kept (hmtrip's first version split on [^A-Za-z] and folded Cyrillic to nothing). A
    name that folds to nothing keeps itself, casefolded, so it still matches itself."""
    text = unicodedata.normalize("NFKD", strip_honorific(name))
    text = "".join(c for c in text if not unicodedata.combining(c))
    parts = [p for p in "".join(c if c.isalpha() else " " for c in text.lower()).split() if len(p) > 1]
    return " ".join(sorted(parts)) or " ".join(str(name or "").split()).casefold()


def clean(name: str | None) -> str:
    """A name as it is kept: no title, no character a file name cannot carry, one space between words."""
    return filing.clean(strip_honorific(" ".join(str(name or "").split())))[:MAX_NAME].strip()


def sync(conn: sqlite3.Connection) -> None:
    """Every household person has a bound row, under the name the app already used for them: a proposed
    (or ignored) name that folds to a household display binds to it. A bound row is never touched, so a
    name HMC changes does not rename a file."""
    have = {r["handle"] for r in conn.execute("SELECT handle FROM person WHERE handle IS NOT NULL")}
    todo = [(h["handle"], clean(h.get("display")) or h["handle"]) for h in runtime.household()
            if h.get("handle") and h["handle"] not in have]
    if not todo:
        return
    now = int(time.time())
    with tx(conn):
        for handle, name in todo:
            r = conn.execute("SELECT id, handle FROM person WHERE key = ?", (fold(name),)).fetchone()
            if r and r["handle"] is None:
                conn.execute("UPDATE person SET handle = ?, state = 'bound' WHERE id = ?", (handle, r["id"]))
                continue
            if r:   # two household people with one display: the second is told apart by its handle
                name = f"{name} {handle}"
            conn.execute("INSERT OR IGNORE INTO person (name, key, handle, state, created) VALUES (?, ?, ?, 'bound', ?)",
                         (name, fold(name), handle, now))


def names(conn: sqlite3.Connection) -> list[str]:
    """The names the model may use: everyone known that is not ignored (the household first, found ones after)."""
    sync(conn)
    return [r["name"] for r in conn.execute(
        "SELECT name FROM person WHERE state != 'ignored' ORDER BY state = 'bound' DESC, name COLLATE NOCASE")]


def resolve(conn: sqlite3.Connection, raw) -> str | None:
    """The local name for a name the model read off a document, or None for no person: nobody, a
    company-sized string, or a name an operator said is no person. A name nobody has met becomes a
    `proposed` person and its own name is used, so the document is filed at once."""
    name = clean(raw if isinstance(raw, str) else None)
    if (len(name) < 2 or not any(c.isalpha() for c in name) or len(name.split()) > MAX_WORDS
            or name.casefold() in NOBODY):
        return None
    sync(conn)
    key = fold(name)
    r = conn.execute("SELECT name, state FROM person WHERE key = ?", (key,)).fetchone() or conn.execute(
        "SELECT p.name, p.state FROM person_alias a JOIN person p ON p.id = a.person_id WHERE a.key = ?", (key,)).fetchone()
    if r is None:
        with tx(conn):
            conn.execute("INSERT OR IGNORE INTO person (name, key, state, created) VALUES (?, ?, 'proposed', ?)",
                         (name, key, int(time.time())))
        r = conn.execute("SELECT name, state FROM person WHERE key = ?", (key,)).fetchone()
    return None if r["state"] == "ignored" else r["name"]


def listing(conn: sqlite3.Connection) -> list[dict]:
    """Contract 2.8 Person: `id` (string), `name`, `handle`, `state`, `count` (items naming them). The
    ones waiting for a decision come first."""
    sync(conn)
    counts = {r[0]: r[1] for r in conn.execute(
        "SELECT person, count(*) FROM item WHERE person IS NOT NULL AND state != 'gone' GROUP BY person")}
    rows = conn.execute("SELECT * FROM person ORDER BY state = 'proposed' DESC, state = 'ignored', name COLLATE NOCASE")
    return [{"id": str(r["id"]), "name": r["name"], "handle": r["handle"], "state": r["state"],
             "count": counts.get(r["name"], 0)} for r in rows]


def get(conn: sqlite3.Connection, pid) -> sqlite3.Row:
    if not isinstance(pid, (str, int)) or not str(pid).isascii() or not str(pid).isdigit():
        raise errors.NotFound()
    r = conn.execute("SELECT * FROM person WHERE id = ?", (int(pid),)).fetchone()
    if not r:
        raise errors.NotFound()
    return r


def one(conn: sqlite3.Connection, pid) -> dict:
    pid = str(get(conn, pid)["id"])
    return next(p for p in listing(conn) if p["id"] == pid)


# --- what a name is written into ----------------------------------------------------------------

def _folders(conn: sqlite3.Connection, name: str) -> list[str]:
    """The folders a template names by `{person}` that carry `name`, deepest first so a parent is renamed
    after its children and no path goes stale on the way."""
    found: set[str] = set()
    for p in conn.execute("SELECT p.sub, a.path FROM place p JOIN area a ON a.id = p.area WHERE a.missing = 0"):
        segs = [s for s in p["sub"].split("/") if s]
        base = p["path"].count("/") + 1
        for i, seg in enumerate(segs):
            if seg != "{person}":
                continue
            # The folder list lags a file just put into a new folder until the next look at the tree, so
            # the folders of this person's own files count too.
            dirs = {f["path"] for f in conn.execute("SELECT path FROM folder WHERE depth = ? AND substr(path, 1, ?) = ?",
                                                    (base + i + 1, len(p["path"]) + 1, p["path"] + "/"))}
            for r in conn.execute("SELECT path FROM item WHERE person = ? AND state = 'filed' AND path IS NOT NULL "
                                  "AND substr(path, 1, ?) = ?", (name, len(p["path"]) + 1, p["path"] + "/")):
                up = r["path"].split("/")[:base + i + 1]
                if len(up) == base + i + 1:
                    dirs.add("/".join(up))
            for d in dirs:
                parts = d.split("/")
                if parts[base + i] == name and all(
                        s.startswith("{") or parts[base + j] == s for j, s in enumerate(segs[:i])):
                    found.add("/".join(parts[:base + i + 1]))
    return sorted(found, key=lambda x: (-x.count("/"), x))


def _carry(old: str) -> re.Pattern:
    """The part of a file name that carries the person: ` (Old)`, then the copy number and extension."""
    return re.compile(r" \(" + re.escape(old) + r"\)( \d+)?(\.[A-Za-z0-9]{1,8})?$")


def _rewrite(conn: sqlite3.Connection, root: Path, sub: str, old: str, new: str | None) -> list[str]:
    """Every place `old` is written becomes `new` (None: dropped, for a name that is no person). The
    folder first, then each item on its own: a failed rename leaves that item as it was, and what could not
    be done is returned, in words, for the caller to say. Rules and examples carry the name too."""
    problems: list[str] = []
    if new:
        for path in _folders(conn, old):
            try:
                try:
                    layout.rename(conn, root, path, new)
                except errors.Invalid:   # the folder of that name is there already: the two become one
                    layout.merge(conn, root, path, path.rsplit("/", 1)[0] + "/" + new if "/" in path else new)
            except (errors.Invalid, errors.NotFound, OSError) as x:
                problems.append(f"{path}: {x}")
    carry = _carry(old)
    for r in conn.execute("SELECT id, path, state FROM item WHERE person = ?", (old,)).fetchall():
        try:
            if r["state"] == "filed" and r["path"]:
                fname = r["path"].rsplit("/", 1)[-1]
                to = carry.sub(lambda m: (f" ({new})" if new else "") + (m[1] or "") + (m[2] or ""), fname)
                if to != fname and len(to) <= filing.MAX_NAME:
                    store.rename(conn, root, "persons", r["id"], to)
            with tx(conn):
                conn.execute("UPDATE item SET person = ? WHERE id = ?", (new, r["id"]))
                store._history(conn, r["id"], "persons", "person", f"{old} → {new or 'nobody'}")
        except (errors.Invalid, errors.Conflict, errors.NotFound, OSError) as x:
            problems.append(f"{r['path'] or r['id']}: {x}")
    with tx(conn):
        conn.execute("UPDATE example SET person = ? WHERE person = ?", (new, old))
        if new:
            conn.execute("UPDATE OR IGNORE rule SET person = ? WHERE person = ?", (new, old))
        conn.execute("DELETE FROM rule WHERE person = ?", (old,))   # what a merge left: the survivor's own wins
    for p in problems:
        log.warning("person %s → %s: %s", old, new, p)
    return problems


# --- the changes a person or HMC makes ----------------------------------------------------------

def rename(conn: sqlite3.Connection, root: Path, pid, name: str) -> list[str]:
    """The local name changes, and so does everything that carries it. Refused when empty or another
    person's (by its key, so "MUSTER Anna" is "Anna Muster"). The problems met on the way, in words."""
    r = get(conn, pid)
    new = clean(name)
    if not new:
        raise errors.Invalid(key="err.person_name_needed")
    other = conn.execute("SELECT 1 FROM person WHERE id != ? AND (key = ? OR name = ?)", (r["id"], fold(new), new)).fetchone()
    if other:
        raise errors.Invalid(key="err.person_name_taken", name=new)
    if new == r["name"]:
        return []
    problems = _rewrite(conn, root, "persons", r["name"], new)
    with tx(conn):
        conn.execute("UPDATE person SET name = ?, key = ? WHERE id = ?", (new, fold(new), r["id"]))
    return problems


def bind(conn: sqlite3.Connection, root: Path, pid, handle: str) -> tuple[dict, list[str]]:
    """Bind to a household handle. When another row holds it already, this one is merged into that one
    (its items take the survivor's name) and the survivor is answered; this row is gone, its name kept
    as the survivor's alias so a later document naming it is not proposed again."""
    r = get(conn, pid)
    sync(conn)
    known = {h.get("handle") for h in runtime.household()}
    if handle not in known and (refresh := getattr(runtime.STATE, "refresh", None)):
        # HMC adds the person and then asks us: our copy of the state may be a moment behind.
        try:
            refresh()
        except (OSError, RuntimeError):
            pass
        sync(conn)
        known = {h.get("handle") for h in runtime.household()}
    if handle not in known:
        raise errors.Invalid(key="err.person_handle")
    holder = conn.execute("SELECT * FROM person WHERE handle = ?", (handle,)).fetchone()
    if holder and holder["id"] == r["id"]:
        return one(conn, r["id"]), []
    if holder:
        problems = _rewrite(conn, root, "persons", r["name"], holder["name"])
        with tx(conn):
            conn.execute("DELETE FROM person WHERE id = ?", (r["id"],))
            conn.execute("UPDATE person_alias SET person_id = ? WHERE person_id = ?", (holder["id"], r["id"]))
            conn.execute("INSERT OR REPLACE INTO person_alias (key, person_id) VALUES (?, ?)", (r["key"], holder["id"]))
        return one(conn, holder["id"]), problems
    with tx(conn):
        conn.execute("UPDATE person SET handle = ?, state = 'bound' WHERE id = ?", (handle, r["id"]))
    return one(conn, r["id"]), []


def decide(conn: sqlite3.Connection, root: Path, pid, state: str) -> tuple[dict, list[str]]:
    """`ignored`: the name is no person; the items keep none (their file names lose it) and a later find of
    the name stays ignored. `proposed` undoes that. A household person is never ignored."""
    r = get(conn, pid)
    if state not in ("ignored", "proposed"):
        raise errors.Invalid(key="err.person_state")
    if r["handle"] is not None:
        raise errors.Invalid(key="err.person_bound")
    problems: list[str] = []
    if state == "ignored" and r["state"] != "ignored":
        problems = _rewrite(conn, root, "persons", r["name"], None)
    with tx(conn):
        conn.execute("UPDATE person SET state = ? WHERE id = ?", (state, r["id"]))
    return one(conn, r["id"]), problems


def change(conn: sqlite3.Connection, root: Path, pid, body: dict) -> tuple[dict, list[str]]:
    """`PUT <people>/<id>` (contract 2.8): any of `name`, `handle`, `state`, in that order, each checked
    before anything is done; the Person (the survivor after a merge) and the problems met."""
    r = get(conn, pid)
    name, handle, state = body.get("name"), body.get("handle"), body.get("state")
    if (name is not None and not isinstance(name, str)) or (handle is not None and not isinstance(handle, str)) \
            or (state is not None and state not in ("ignored", "proposed")):
        raise errors.Invalid(key="err.person_body")
    if handle is not None and not handle.strip():
        raise errors.Invalid(key="err.person_handle")
    if name is not None and not clean(name):
        raise errors.Invalid(key="err.person_name_needed")
    if name is not None and clean(name) != r["name"] and conn.execute(
            "SELECT 1 FROM person WHERE id != ? AND (key = ? OR name = ?)", (r["id"], fold(clean(name)), clean(name))).fetchone():
        raise errors.Invalid(key="err.person_name_taken", name=clean(name))
    problems: list[str] = []
    out = one(conn, r["id"])
    if name is not None:
        problems += rename(conn, root, r["id"], name)
        out = one(conn, r["id"])
    if state is not None and handle is None:
        out, more = decide(conn, root, r["id"], state)
        problems += more
    if handle is not None:
        out, more = bind(conn, root, r["id"], handle.strip())
        problems += more
    return out, problems
