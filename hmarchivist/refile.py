"""Filing again: a folder made or described later ("Auto") gets the documents
already filed elsewhere that belong in it.

Every filed document keeps what was read from it (kind, sender, date, person, title, summary, text),
so placing it again needs no model: `store.where` runs on those fields with today's rules, layout
templates and folder descriptions. Check lists the moves and moves nothing; a person ticks them off
and presses Move. A document a person placed (`filed_by` person) or one found in the tree as it was
(`tree`: the old tree, which the migration copies) is never proposed, and a move into the unsorted
folder is not one either: a filed document that today's rules cannot place stays where it is. Nor is
a move that a person's own placement of the same sender for the same person contradicts (0.15.0).

The check sees the archive as it is before any move, so a young described folder takes every
document it matches, not only the first `notes.YOUNG`.
"""
from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from . import layout, store, tree
from .db import tx

MOVABLE = ("model", "rule", "unsorted")   # filed_by values the app chose


def _answer(r: sqlite3.Row) -> dict:
    return {"kind": r["kind"], "counterparty": r["counterparty"], "title": r["title"], "summary": r["summary"],
            "date": r["doc_date"], "person": r["person"], "language": r["language"], "confidence": r["confidence"]}


def check(conn: sqlite3.Connection) -> int:
    """Replace the list of proposed moves; how many there are."""
    base = layout.root(conn)
    unsorted = layout.unsorted(conn)
    rows = conn.execute(f"SELECT * FROM item WHERE state = 'filed' AND path IS NOT NULL AND filed_by IN "
                        f"({','.join('?' * len(MOVABLE))}) ORDER BY path", MOVABLE).fetchall()
    found = []
    for r in rows:
        if base is not None and not layout.inside(r["path"], base):
            continue
        folder, by, how = store.where(conn, r["id"], _answer(r), r["text"])
        here = r["path"].rsplit("/", 1)[0] if "/" in r["path"] else ""
        if by == "unsorted" or folder == unsorted or folder.startswith(unsorted + "/") or folder == here:
            continue
        # A person put one of this sender's elsewhere (Part 3): only a rule added by hand, a person's
        # later and explicit choice, moves it anyway.
        manual = by == "rule" and (store.rule_for(conn, r["counterparty"], r["person"]) or {"source": ""})["source"] == "manual"
        if not manual and store.contradicted(conn, r, folder):
            continue
        found.append((r["id"], r["path"], folder, by, how))
    now = int(time.time())
    with tx(conn):
        conn.execute("DELETE FROM refile")
        conn.executemany("INSERT INTO refile (item, src, dst, by, how, at) VALUES (?, ?, ?, ?, ?, ?)",
                         [(*f, now) for f in found])
    return len(found)


def proposed(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM refile ORDER BY dst, src")]


def discard(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM refile")


def apply(conn: sqlite3.Connection, root: Path, who: str, ids: list[int]) -> int:
    """Move these proposals' documents and take them off the list; how many moved. One moved or renamed
    since the check stays where it is. The rest stay proposed: HMC's menu moves one at a time, or all."""
    moved = 0
    for p in [p for p in proposed(conn) if p["item"] in set(ids)]:
        r = conn.execute("SELECT * FROM item WHERE id = ?", (p["item"],)).fetchone()
        if not r or r["state"] != "filed" or r["path"] != p["src"]:
            continue
        rel = tree.move(root, p["src"], p["dst"], p["src"].rsplit("/", 1)[-1])
        here = p["src"].rsplit("/", 1)[0] if "/" in p["src"] else ""
        with tx(conn):
            conn.execute("UPDATE item SET path = ?, filed_by = ? WHERE id = ?", (rel, p["by"], p["item"]))
            store._history(conn, p["item"], who, "filed again", f"{p['src']} → {rel} ({p['how']})")
            store._index(conn, store.item(conn, p["item"]))
            store._upsert_folder(conn, p["dst"])
            conn.execute("UPDATE folder SET files = files + 1 WHERE path = ?", (p["dst"],))   # until the next look
            conn.execute("UPDATE folder SET files = max(files - 1, 0) WHERE path = ?", (here,))
        moved += 1
    conn.executemany("DELETE FROM refile WHERE item = ?", [(i,) for i in ids])
    return moved
