"""The carried copy (contract spec.md §16, 2.25): a phone keeps the household's sender rules and works
on them without a connection (docs/architecture.md, "The carried copy").

**One revision log** (`sync_log`), a row per item: `uri` is `<kind>/<id>` (the app's name is the
install's, so the hm:// uri is drawn when it is answered).

- **Documents have revisions too**, though only rules are walked: `If-Match` and `ETag` hold for every
  action of an app that declares `sync`.
- **A row says that an item moved, never how.** The walk reads the rule as it is then; one that is gone is
  answered as a tombstone.
- **Triggers** write the rows, because the worker and the poller are other connections and write the same
  tables. Each fires only when a value the item shows really changed.
- **A restore** puts the file back with the app stopped, so nothing here is told of it. Two facts stand
  in: a cursor this database never handed out (`sync_cursor`) is 410, and every start moves the counter
  to the clock (`install`), so a revision number is never used again for something else.
"""
from __future__ import annotations

import hashlib
import sqlite3
import time

from fastapi.responses import JSONResponse

from . import errors, mount, views
from .db import tx

KINDS = ["rule"]
SYNC_MAX = 500


def declaration() -> dict:
    """hm-app.json `sync`."""
    return {"url": "api/hm/sync", "kinds": KINDS, "stage": "api/hm/stage"}


# --- the triggers ---------------------------------------------------------------------------------

def _bump(kind: str, row: str) -> str:
    """Delete and insert, never INSERT OR REPLACE: inside a trigger the conflict clause of the statement
    that fired it wins."""
    return (f"BEGIN DELETE FROM sync_log WHERE uri = '{kind}/' || {row}.id; INSERT INTO sync_log (uri, at) "
            f"VALUES ('{kind}/' || {row}.id, CAST(strftime('%s', 'now') AS INTEGER)); END")


def _triggers() -> dict[str, str]:
    out = {}
    for kind, cols in (("item", views.ITEM_COLUMNS), ("rule", views.RULE_COLUMNS)):
        changed = " OR ".join(f"OLD.{c} IS NOT NEW.{c}" for c in cols)
        out[f"sync_{kind}_ai"] = f"AFTER INSERT ON {kind} {_bump(kind, 'NEW')}"
        out[f"sync_{kind}_au"] = f"AFTER UPDATE OF {', '.join(cols)} ON {kind} WHEN {changed} {_bump(kind, 'NEW')}"
        out[f"sync_{kind}_ad"] = f"AFTER DELETE ON {kind} {_bump(kind, 'OLD')}"
    return out


TRIGGERS = _triggers()


def install(conn: sqlite3.Connection) -> int:
    """(Re)create the triggers, then give every item made before them its first row. At every start
    (main.create_app), outside db.MIGRATIONS: a migration that rebuilds a table drops its triggers.
    Answers the rows added."""
    added = 0
    with tx(conn):
        # Milliseconds: the counter falls behind the clock again long before the next start.
        now = int(time.time() * 1000)
        if not conn.execute("UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = 'sync_log'", (now,)).rowcount:
            conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('sync_log', ?)", (now,))
        for name, body in TRIGGERS.items():
            conn.execute(f"DROP TRIGGER IF EXISTS {name}")
            conn.execute(f"CREATE TRIGGER {name} {body}")
        for kind in ("item", "rule"):
            added += conn.execute(
                f"INSERT INTO sync_log (uri, at) SELECT '{kind}/' || id, ? FROM {kind} WHERE '{kind}/' || id NOT IN "
                "(SELECT uri FROM sync_log) ORDER BY id", (now // 1000,)).rowcount
    return added


# --- the walk -------------------------------------------------------------------------------------

def scope() -> str:
    """The rules are the household's: every person who may open the app sees them all."""
    return hashlib.sha256(b"household").hexdigest()[:32]


def _num(v: str | None, name: str) -> int | None:
    if v is None:
        return None
    if not (v.isascii() and v.isdigit() and len(v) < 19):
        raise ValueError(f"malformed {name}")
    return int(v)


def _cursor(v: str) -> tuple[int, int, int | None]:
    parts = v.split(".")
    if len(parts) != 3 or not parts[0] or not parts[1]:
        raise ValueError("malformed after")
    return _num(parts[0], "after"), _num(parts[1], "after"), _num(parts[2] or None, "after")


def walk(conn: sqlite3.Connection, since: str | None, after: str | None, limit: str) -> tuple[int, dict]:
    """(status, body) of `GET <sync>` (§16), on a connection of the caller's own. The cursor carries the
    walk's `as_of`, the last revision read and `since`. The log keeps its rows for good, so only a cursor
    from before a restore is 410. `as_of` counts the rules' revisions only, so a document filed does not
    move it."""
    try:
        n = _num(limit, "limit")
        if not 1 <= n <= SYNC_MAX:
            raise ValueError(f"limit: 1 to {SYNC_MAX}")
        as_of, last, since_n = _cursor(after) if after is not None else (None, 0, _num(since, "since"))
    except ValueError as e:
        return 400, {"error": str(e)}
    if after is None:
        conn.execute("INSERT OR IGNORE INTO sync_cursor SELECT COALESCE(MAX(rev), 0) FROM sync_log WHERE uri LIKE 'rule/%'")
    conn.execute("BEGIN")   # the log and the rules it names are read from one moment
    try:
        if as_of is None:
            as_of = conn.execute("SELECT MAX(as_of) FROM sync_cursor").fetchone()[0]
        for c in (as_of, since_n):
            if c and not conn.execute("SELECT 1 FROM sync_cursor WHERE as_of = ?", (c,)).fetchone():
                return 410, {"error": "a cursor this log never handed out: walk a snapshot"}
        rows = conn.execute("SELECT rev, uri FROM sync_log WHERE rev <= ? AND rev > ? AND uri LIKE 'rule/%' "
                            "ORDER BY rev LIMIT ?", (as_of, max(last, since_n or 0), n + 1)).fetchall()
        more, rows = len(rows) > n, rows[:n]
        held = {i["id"]: i for i in views.some(conn, "rule", [int(r["uri"].split("/")[1]) for r in rows])}
        changes = []
        for r in rows:
            item = held.get(r["uri"].split("/")[1])
            if item is not None:
                changes.append({"uri": uri(r["uri"]), "rev": r["rev"], "item": item, "resources": []})
            elif since_n is not None:
                changes.append({"uri": uri(r["uri"]), "rev": r["rev"], "deleted": True})
    finally:
        conn.execute("COMMIT")
    return 200, {"as_of": as_of, "scope": scope(), "changes": changes,
                 "next": f"{as_of}.{rows[-1]['rev']}.{'' if since_n is None else since_n}" if more else None}


def uri(held: str) -> str:
    return f"hm://{mount.NAME}/{held}"


# --- the write headers ----------------------------------------------------------------------------

def rev(conn: sqlite3.Connection, kind: str, id_) -> int | None:
    row = conn.execute("SELECT rev FROM sync_log WHERE uri = ?", (f"{kind}/{id_}",)).fetchone()
    return row and row[0]


def etag(conn: sqlite3.Connection, kind: str, id_) -> dict:
    return {"ETag": f'"{rev(conn, kind, id_)}"'}


def guard(conn: sqlite3.Connection, header: str | None, kind: str, id_: str) -> JSONResponse | None:
    """`If-Match` of an item action (§16 Writes): None to go on, else the refusal, nothing written.
    An item that never was is 404, with or without the header."""
    if not (id_.isascii() and id_.isdigit() and len(id_) < 19):
        raise errors.NotFound()
    want = None
    if header is not None:
        v = header.strip()
        if not (len(v) > 2 and v[0] == v[-1] == '"' and v[1:-1].isascii() and v[1:-1].isdigit()):
            return JSONResponse({"error": 'If-Match: a quoted revision, "<rev>"'}, status_code=400)
        want = int(v[1:-1])
    at, now = rev(conn, kind, id_), views.some(conn, kind, [int(id_)])
    if not now:
        if want is None or at is None:
            raise errors.NotFound()
        stone = {"uri": uri(f"{kind}/{id_}"), "rev": at, "deleted": True}
        return JSONResponse({"error": "deleted since it was read", "tombstone": stone}, status_code=410)
    if want is None or want == at:
        return None
    return JSONResponse({"error": "changed since it was read", "rev": at, "current": now[0]}, status_code=412,
                        headers={"ETag": f'"{at}"'})
