"""The app's plugin values (contract 2.12, hmkit blocks/plugins.md): what the household's admin sets up in HMC's
page of this app under Plugins and the app keeps in its own `plugin` table.

A plugin belongs to the instance, not to a person, so its value is one row here and not a setting HMC
holds: the code that uses a value is the code that can tell whether it is right (the menu checks a token's
shape before it is stored). A secret is sealed with the deploy's key (`seal.py`) and is write-only: nothing
here hands it to a page or to the menu, only to the module that calls the service with it. Without a sealing
key a secret is refused, never stored in the clear."""
from __future__ import annotations

import sqlite3
import time

from . import errors, seal


def get(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT value FROM plugin WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None


def put(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO plugin (key, value, at) VALUES (?, ?, ?) "
                 "ON CONFLICT(key) DO UPDATE SET value = excluded.value, at = excluded.at",
                 (key, value, int(time.time())))


def drop(conn: sqlite3.Connection, key: str) -> None:
    conn.execute("DELETE FROM plugin WHERE key = ?", (key,))


def secret(conn: sqlite3.Connection, key: str) -> str | None:
    """The unsealed secret, or None when none is stored. A row the key no longer opens raises
    seal.Unreadable: the caller says so, it is not the same as none."""
    sealed = get(conn, key)
    return seal.unseal(sealed) if sealed else None


def put_secret(conn: sqlite3.Connection, key: str, plain: str) -> None:
    """Store a secret sealed; refused without a sealing key, because a secret stored in the clear is the
    thing sealing exists to avoid."""
    if not seal.ready():
        raise errors.Invalid(key="err.mail_seal_missing")
    put(conn, key, seal.seal(plain))
