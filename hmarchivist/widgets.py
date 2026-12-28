"""Widgets (contract 2.22, vendor/hmkit/contract/spec.md §11 `widgets`): the archive's cards for HMC's
feed. Each is left out when it has nothing to say:

- `to-check`, a `stat`, `personal`: what waits for a person, the badge's own count.
- `recent`, a `list`, `private` (it names documents): the last documents that came in and were filed.
  Files found in the tree are left out: a first scan would push everything else off the card.

The GET changes nothing.
"""
from __future__ import annotations

import datetime as dt
import sqlite3

from . import i18n, store

ROWS = 5
REFRESH = 900


def _title(key: str) -> dict:
    return {lang: t[key] for lang, t in i18n.tables().items() if key in t}


def _row(r) -> dict:
    folder = (r["path"] or "").rpartition("/")[0]
    sub = " · ".join(p for p in (r["counterparty"], folder) if p)
    return {"text": (r["title"] or r["filename"])[:80], **({"sub": sub[:80]} if sub else {}),
            "at": dt.datetime.fromtimestamp(r["filed_at"], dt.timezone.utc).isoformat(), "uri": store.uri(r["id"])}


def cards(conn: sqlite3.Connection) -> dict:
    out = []
    if n := len(store.badge(conn)):
        out.append({"id": "to-check", "title": _title("widget.to_check"), "template": "stat",
                    "data": {"value": str(n)}, "sensitivity": "personal", "refresh": REFRESH})
    marks = ",".join("?" * len(store.INTAKE))
    rows = conn.execute(f"SELECT id, title, filename, counterparty, path, filed_at FROM item WHERE state = 'filed' "
                        f"AND filed_at IS NOT NULL AND via IN ({marks}) ORDER BY filed_at DESC, id DESC LIMIT ?",
                        (*store.INTAKE, ROWS)).fetchall()
    if rows:
        out.append({"id": "recent", "title": _title("widget.recent"), "template": "list",
                    "data": {"rows": [_row(r) for r in rows]}, "sensitivity": "private", "refresh": REFRESH})
    return {"cards": out}
