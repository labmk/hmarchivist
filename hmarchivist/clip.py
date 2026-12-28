"""The right-click menu's actions on files and folders (0.20.0: "basic new folder
/ cut / copy / paste / delete actions on the folders and files"). Cut and paste of a file is
store.move, a person's correction like any other; the rest is here.

Delete moves into the app's own trash (`<data>/trash/<when>-<random>/<path>`), not out of existence: the
archive is the family's only copy and Resilio carries a deletion to every device. The trash is
emptied after TRASH_DAYS, at the next delete."""
from __future__ import annotations

import os
import secrets
import shutil
import sqlite3
import time
from pathlib import Path

from . import errors, filing, layout, store, tree
from .db import tx

TRASH_DAYS = 30


def _cols(conn: sqlite3.Connection) -> list[str]:
    return [r["name"] for r in conn.execute("PRAGMA table_info(item)") if r["name"] != "id"]


def _clone(conn: sqlite3.Connection, r: sqlite3.Row, rel: str, by: str) -> int:
    """A new item row for a copied file: everything read from it is the same, the path is not."""
    cols = _cols(conn)
    vals = [dict(r)[c] for c in cols]
    vals[cols.index("path")] = rel
    vals[cols.index("filename")] = rel.rsplit("/", 1)[-1]
    vals[cols.index("added_by")] = by
    vals[cols.index("added_at")] = int(time.time())
    cur = conn.execute(f"INSERT INTO item ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", vals)
    nid = cur.lastrowid
    store._history(conn, nid, by, "copied", f"from {r['path']}")
    store._index(conn, store.item(conn, nid))
    return nid


def _folder(root: Path, path: str) -> str:
    path = "/".join(filing.clean(p) for p in (path or "").strip("/").split("/") if p.strip())
    try:
        d = tree.resolve(root, path)
    except tree.Unsafe:
        raise errors.Invalid(key="err.not_archive_folder")
    if not d.is_dir():
        raise errors.NotFound()
    return path


def copy_item(conn: sqlite3.Connection, root: Path, by: str, iid: int, into: str) -> str:
    r = store.item(conn, iid)
    if r["state"] != "filed" or not r["path"]:
        raise errors.Conflict(key="err.copy_filed")
    into = _folder(root, into)
    data = tree.resolve(root, r["path"]).read_bytes()
    rel = tree.put(root, into, r["filename"], data)
    with tx(conn):
        _clone(conn, r, rel, by)
        store._upsert_folder(conn, into)
    return rel


def _check_folder(conn: sqlite3.Connection, root: Path, src: str, into: str) -> tuple[str, str, Path]:
    src, into = src.strip("/"), _folder(root, into)
    if not layout.removable(conn, src):
        raise errors.Invalid(key="err.folder_stays_put")
    if into == src or into.startswith(src + "/"):
        raise errors.Invalid(key="err.folder_into_itself")
    a = tree.resolve(root, src)
    if not a.is_dir():
        raise errors.NotFound()
    return src, into, a


def move_folder(conn: sqlite3.Connection, root: Path, src: str, into: str) -> str:
    """Cut and paste of a folder: it moves under `into` with everything in it. An area stays at the
    layout's top (its marker would make it an area again wherever it went): merge it instead."""
    src, into, a = _check_folder(conn, root, src, into)
    area = conn.execute("SELECT id FROM area WHERE path = ?", (src,)).fetchone()
    at = layout.area_of(conn, into)
    if area and not at:
        raise errors.Invalid(key="err.layout_top_into")
    parent = src.rsplit("/", 1)[0] if "/" in src else ""
    if parent == into:
        return src
    name = tree.free_name(tree.resolve(root, into), a.name)
    new = f"{into}/{name}" if into else name
    with tx(conn):
        os.rename(a, tree.resolve(root, new))
        layout._repath(conn, src, new)
        if area:   # Make subfolder (0.21.0): the area becomes a folder of another; its kinds and mapping follow
            (tree.resolve(root, new) / layout.MARK).unlink(missing_ok=True)
            below = "/".join(p for p in (at[1], name) if p)
            for table in ("place", "migration_map"):
                conn.execute(f"UPDATE OR IGNORE {table} SET area = ?, sub = CASE WHEN sub = '' THEN ? ELSE ? || '/' || sub "
                             f"END WHERE area = ?", (at[0], below, below, area["id"]))
            conn.execute("DELETE FROM migration_map WHERE area = ?", (area["id"],))
            conn.execute("DELETE FROM place WHERE area = ?", (area["id"],))
            conn.execute("DELETE FROM area WHERE id = ?", (area["id"],))
    return new


def copy_folder(conn: sqlite3.Connection, root: Path, by: str, src: str, into: str) -> str:
    """Copy and paste of a folder: every file copied, each known document with what was read from it,
    so the copies are not read again. The area marker is not copied: a copy is a plain folder."""
    src, into = src.strip("/"), _folder(root, into)   # any folder may be copied, an area too
    a = tree.resolve(root, src)
    if not src or not a.is_dir():
        raise errors.NotFound()
    if into == src or into.startswith(src + "/"):
        raise errors.Invalid(key="err.folder_into_itself")
    name = tree.free_name(tree.resolve(root, into), a.name)
    new = f"{into}/{name}" if into else name
    with tx(conn):
        for here, dirs, files in os.walk(a):
            dirs.sort()
            rel = os.path.relpath(here, a)
            to = new if rel == "." else f"{new}/{rel}"
            tree.resolve(root, to).mkdir(parents=True, exist_ok=True)
            store._upsert_folder(conn, to)
            for f in sorted(files):
                if f == layout.MARK or tree.skipped(f):
                    continue
                old = f"{src}/{f}" if rel == "." else f"{src}/{rel}/{f}"
                shutil.copy2(Path(here) / f, tree.resolve(root, f"{to}/{f}"))
                r = conn.execute("SELECT * FROM item WHERE path = ? AND state = 'filed'", (old,)).fetchone()
                if r:
                    _clone(conn, r, f"{to}/{f}", by)
    return new


def trash_dir(data_dir: Path) -> Path:
    """One folder per deletion: two in one second must not land inside each other."""
    d = data_dir / "trash" / f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _trash(data_dir: Path, rel: str) -> Path:
    d = trash_dir(data_dir) / rel
    d.parent.mkdir(parents=True, exist_ok=True)
    return d


def purge(data_dir: Path, now: float | None = None) -> int:
    """Empty the trash of what was deleted more than TRASH_DAYS ago; how many deletions went."""
    t = data_dir / "trash"
    if not t.is_dir():
        return 0
    cut, n = (now or time.time()) - TRASH_DAYS * 86400, 0
    for d in t.iterdir():
        try:
            when = time.mktime(time.strptime(d.name[:15], "%Y%m%d-%H%M%S"))
        except ValueError:
            continue
        if when < cut:
            shutil.rmtree(d, ignore_errors=True)
            n += 1
    return n


def delete_item(conn: sqlite3.Connection, root: Path, data_dir: Path, by: str, iid: int) -> str:
    r = store.item(conn, iid)
    if not r["path"] or r["state"] == "gone":
        raise errors.Conflict(key="err.doc_not_in_archive")
    src = tree.resolve(root, r["path"])
    if src.exists():
        shutil.move(src, _trash(data_dir, r["path"]))
    with tx(conn):
        conn.execute("UPDATE item SET state = 'gone' WHERE id = ?", (iid,))
        store._history(conn, iid, by, "deleted", f"{r['path']} → the app's trash")
        store._index(conn, store.item(conn, iid))
    purge(data_dir)
    return r["path"]


def delete_folder(conn: sqlite3.Connection, root: Path, data_dir: Path, by: str, path: str) -> int:
    """A folder with everything in it to the trash; how many documents went. A folder rules or kinds
    still name is refused: where those go is the person's choice (Change folder, Remove)."""
    path = path.strip("/")
    if not layout.removable(conn, path):
        raise errors.Invalid(key="err.folder_stays")
    src = tree.resolve(root, path)
    if not src.is_dir():
        raise errors.NotFound()
    used = layout.users(conn, path)
    if used["rules"] or used["kinds"]:
        raise errors.Invalid(key="err.folder_in_use")
    x = (path, len(path) + 1, path + "/")
    under = "(path = ? OR substr(path, 1, ?) = ?)"
    shutil.move(src, _trash(data_dir, path))
    with tx(conn):
        ids = [r["id"] for r in conn.execute(f"SELECT id FROM item WHERE state != 'gone' AND {under}", x)]
        for iid in ids:
            conn.execute("UPDATE item SET state = 'gone' WHERE id = ?", (iid,))
            store._history(conn, iid, by, "deleted", f"with the folder {path} → the app's trash")
            store._index(conn, store.item(conn, iid))
        conn.execute(f"DELETE FROM folder WHERE {under}", x)
        conn.execute(f"DELETE FROM folder_note WHERE {under}", x)
        conn.execute(f"DELETE FROM area WHERE {under}", x)
    purge(data_dir)
    return len(ids)
