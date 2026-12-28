"""Moving an old tree into the layout (docs/architecture.md, "Layout and migration").

The layout is made in a folder beside the old tree. Start lists every old file; the worker then copies
one at a time, when no new document waits: read by the model with its old path as the hint, filed by
rule, template, the nearest documents already in the layout, or the unsorted folder, and named as a
new document is. The old file stays where it is, so nothing is lost while the household checks the
new folders. A file the reader cannot open (a spreadsheet, a broken PDF) is copied as it is into
`<unsorted>/From old folders/<its old folder>`; one whose bytes are already in the layout is not
copied twice.

The mapper (docs/architecture.md, "Layout and migration"): a person points each old top folder at one area
of the layout. A file from a mapped folder goes into that area, before any rule or template: by its
kind's template when the kind lives in that area, else into the old sub folders below the top one.
Each such copy is a person's placement (an example, store.learn). An unmapped folder is placed per
document, as above. The migration of 2026-11-28 made `Apartment/73-Bank` from one misread sender on
a file from `apt_a13/Contract`: its old folder said where it belonged, and nothing asked it.

Finish is the person's: the old folders go into one zip in /data/exports, the zip is checked (every
file in it, every CRC good), then the old folders are removed and the layout's folders move up into
the archive's top, where they were meant to be. Resilio keeps a removed file in its own archive for
its retention period; the zip is this app's copy.
"""
from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import time
import zipfile
from pathlib import Path

from . import errors, filing, layout, models, notes, reader, settings, store, tree
from .db import tx

log = logging.getLogger("hmarchivist.migrate")
READABLE = ("application/pdf", "image/jpeg", "image/png")
KEPT = "From old folders"
OTHER = "Other"   # an old folder of this name is copied as it is: the person put there what is not worth reading
STORED = (".pdf", ".jpg", ".jpeg", ".png", ".heic", ".zip", ".gz", ".mp4", ".mov", ".docx", ".xlsx", ".pptx")
RETRY = 300   # s before a migration asks a model that did not answer again


def job(conn: sqlite3.Connection) -> dict | None:
    r = conn.execute("SELECT * FROM move_job WHERE id = 1").fetchone()
    return dict(r) if r else None


def _old(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    base = layout.root(conn)
    return [r for r in conn.execute("SELECT id, path, sha256 FROM item WHERE state = 'filed' AND path IS NOT NULL "
                                    "ORDER BY path") if not layout.inside(r["path"], base)]


def counts(conn: sqlite3.Connection) -> dict:
    out = {s: 0 for s in ("pending", "copied", "duplicate", "kept", "failed")}
    out.update({r[0]: r[1] for r in conn.execute("SELECT state, count(*) FROM migration GROUP BY state")})
    out["total"] = sum(out.values())
    out["done"] = out["total"] - out["pending"]
    return out


def start(conn: sqlite3.Connection) -> dict:
    """List the old files (again: files found since are added) and let the worker copy them."""
    base = layout.root(conn)
    if not base:
        raise errors.Invalid("there is no layout beside an old tree to migrate into")
    j = job(conn)
    if j and j["state"] in ("finishing", "finished"):
        raise errors.Invalid("this migration is finished")
    now = int(time.time())
    with tx(conn):
        conn.executemany("INSERT OR IGNORE INTO migration (item_id, src, sha256, state) VALUES (?, ?, ?, 'pending')",
                         [(r["id"], r["path"], r["sha256"]) for r in _old(conn)])
        conn.execute("INSERT INTO move_job (id, state, started_at) VALUES (1, 'running', ?) ON CONFLICT(id) DO "
                     "UPDATE SET state = 'running', error = NULL", (now,))
    return counts(conn)


def pause(conn: sqlite3.Connection) -> None:
    with tx(conn):
        conn.execute("UPDATE move_job SET state = 'paused' WHERE id = 1 AND state = 'running'")


def stop(conn: sqlite3.Connection) -> None:
    """Stop (0.21.0): no more copies; what follows is Reset or Destroy, or Start again."""
    with tx(conn):
        conn.execute("UPDATE move_job SET state = 'stopped' WHERE id = 1 AND state IN ('running', 'paused', 'failed')")


def _undoable(conn: sqlite3.Connection) -> None:
    j = job(conn)
    if j and j["state"] in ("running", "finishing", "finished"):
        raise errors.Invalid("stop the migration first" if j["state"] == "running" else "this migration is finished")


def _undo_copy(conn: sqlite3.Connection, archive: Path, bin_: Path, copy, why: str) -> None:
    """One copy goes into the app's trash and its item is gone; the old file it came from is not touched."""
    try:
        f = tree.resolve(archive, copy["path"])
        if f.is_file():
            (bin_ / copy["path"]).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(f, bin_ / copy["path"])
    except tree.Unsafe:
        pass
    conn.execute("UPDATE item SET state = 'gone' WHERE id = ?", (copy["id"],))
    conn.execute("DELETE FROM example WHERE item = ?", (copy["id"],))
    store._history(conn, copy["id"], "migration", "deleted", f"{why} → the app's trash")
    store._index(conn, store.item(conn, copy["id"]))


def reset(conn: sqlite3.Connection, archive: Path, data_dir: Path) -> int:
    """Reset ("only migration progress get erased but not source data"): every copy
    goes into the app's trash, the old files are as before the start, and the mapping stays for the next
    Start. How many copies went."""
    _undoable(conn)
    from . import clip   # clip imports layout and store, as this module does
    bin_ = clip.trash_dir(data_dir)
    rows = conn.execute("SELECT m.item_id, i.id, i.path FROM migration m JOIN item i ON i.id = m.new_id "
                        "WHERE i.state != 'gone' AND i.path IS NOT NULL").fetchall()
    with tx(conn):
        for r in rows:
            _undo_copy(conn, archive, bin_, r, "the migration was reset")
        for r in conn.execute("SELECT item_id FROM migration").fetchall():
            old = store.item(conn, r["item_id"])
            if old["state"] == "filed":
                store._index(conn, old)   # searching finds the old file again
        conn.execute("DELETE FROM migration")
        conn.execute("DELETE FROM move_job WHERE id = 1")
    return len(rows)


# --- the estimate ("an estimate of how long the migration will take") --------

EST_MIN_MS = 30 * 60 * 1000   # running time measured before the estimate is shown: a few files say nothing
EST_MIN_READ = 20             # and files read by the model, the slow ones
COPY_MS = 500                 # a plain copy before any has been measured


def _will_read(conn: sqlite3.Connection, src: str, mime: str) -> bool:
    """True for a pending file the model will read: a readable kind, not in an Other folder, not mapped
    onto one sub folder, and a reading model set."""
    return mime in READABLE and in_other(src) is None and direct(conn, src) is None and ready(conn)


def estimate(conn: sqlite3.Connection) -> dict | None:
    """What is left, from the migration's own measured turns: pending files to be read times the mean of the
    read ones, plus pending files only copied times the mean of the copied ones. None until 30 minutes
    and 20 read files are measured, or when nothing is pending."""
    seen = {r["state"]: (r["n"], r["ms"]) for r in conn.execute(
        "SELECT state, count(*) n, sum(took_ms) ms FROM migration WHERE took_ms IS NOT NULL AND state IN "
        "('copied', 'kept') GROUP BY state")}
    read_n, read_ms = seen.get("copied", (0, 0))
    copy_n, copy_ms = seen.get("kept", (0, 0))
    if read_n < EST_MIN_READ or read_ms + copy_ms < EST_MIN_MS:
        return None
    reads = copies = 0
    for r in conn.execute("SELECT m.src, i.mime FROM migration m JOIN item i ON i.id = m.item_id WHERE m.state = 'pending'"):
        if _will_read(conn, r["src"], r["mime"]):
            reads += 1
        else:
            copies += 1
    if not reads and not copies:
        return None
    ms = reads * read_ms / read_n + copies * (copy_ms / copy_n if copy_n else COPY_MS)
    return {"seconds": int(ms / 1000), "read": reads, "copy": copies}


def left(seconds: int) -> tuple[str, int]:
    """("hours" | "days", n): under two days in hours, else in days, rounded up and never zero."""
    hours = max(1, -(-seconds // 3600))
    return ("hours", hours) if hours < 48 else ("days", -(-hours // 24))


# --- restart ------------------------------------------------------------

def _origin(conn: sqlite3.Connection, m: sqlite3.Row) -> str:
    """What became of the old file a migration row copied (or will): `same` (still there, same path and
    bytes), `changed` (moved, or its bytes changed: the scan gave the path to another item) or `removed`."""
    it = conn.execute("SELECT state, path, sha256 FROM item WHERE id = ?", (m["item_id"],)).fetchone()
    if it and it["state"] == "filed":
        return "same" if it["path"] == m["src"] and it["sha256"] == m["sha256"] else "changed"
    twin = conn.execute("SELECT 1 FROM item WHERE state = 'filed' AND path = ? AND id != ?", (m["src"], m["item_id"])).fetchone()
    return "changed" if twin else "removed"


def restart_plan(conn: sqlite3.Connection) -> dict:
    """What each restart would do, from the last look at the tree (a delta looks again first):
    `total` old files and `copies` made (Complete re-read reads every file and undoes every copy), and for
    Changes only `new` files, `changed` ones (copy undone, read again), `unchanged` copies kept,
    `removed` originals (copy kept) and `pending` ones still to do."""
    old = _old(conn)
    plan = {"total": len(old), "copies": 0, "new": 0, "changed": 0, "unchanged": 0, "removed": 0, "pending": 0}
    # _origin for every row from one read of the filed items: one query per row took 12 s at 7371 rows,
    # and the app's menu and the board's banner wait on this
    filed = {r["id"]: (r["path"], r["sha256"]) for r in conn.execute(
        "SELECT id, path, sha256 FROM item WHERE state = 'filed'")}
    paths: dict = {}
    for i, (path, _) in filed.items():
        paths.setdefault(path, set()).add(i)
    have = set()
    for m in conn.execute("SELECT * FROM migration"):
        have.add(m["item_id"])
        it = filed.get(m["item_id"])
        if it:
            origin = "same" if it == (m["src"], m["sha256"]) else "changed"
        else:
            origin = "changed" if paths.get(m["src"], set()) - {m["item_id"]} else "removed"
        copied = m["state"] in ("copied", "kept", "duplicate")
        plan["copies"] += copied
        if origin == "changed":
            plan["changed"] += 1
        elif origin == "removed":
            plan["removed"] += copied
        elif copied:
            plan["unchanged"] += 1
        else:
            plan["pending"] += 1
    plan["new"] = sum(1 for r in old if r["id"] not in have)
    return plan


def removed_originals(conn: sqlite3.Connection) -> int:
    """Copies whose original is gone from the old tree (not edited: that one is a changed file): the
    facts say so, since the copy is now the only one."""
    return sum(1 for m in conn.execute("SELECT * FROM migration WHERE state IN ('copied', 'kept', 'duplicate')")
               if _origin(conn, m) == "removed")


def restart(conn: sqlite3.Connection, archive: Path, data_dir: Path, mode: str) -> dict:
    """Restart a migration that is not running. `reread`: every copy undone (reset: the old files are
    untouched) and every old file pending, so the model reads them again. `delta`: the old tree is looked at
    again; a copy whose original is unchanged stays, a new file or a changed or moved one becomes pending (a
    changed one's copy is undone first), one whose original is gone keeps its copy. Then it runs."""
    j = job(conn)
    if not j:
        raise errors.Invalid(key="err.restart_none")
    if j["state"] == "running":
        raise errors.Invalid(key="err.restart_running")
    if j["state"] in ("finishing", "finished"):
        raise errors.Invalid(key="err.restart_finished")
    if mode not in ("reread", "delta"):
        raise errors.Invalid(key="err.restart_mode")
    if mode == "reread":
        undone = reset(conn, archive, data_dir)
        return {"mode": mode, "undone": undone, **start(conn)}
    store.scan(conn, archive)
    from . import clip   # clip imports layout and store, as this module does
    bin_ = clip.trash_dir(data_dir)
    undone = 0
    with tx(conn):
        for m in conn.execute("SELECT * FROM migration").fetchall():
            origin = _origin(conn, m)
            if origin == "same":
                if m["state"] == "failed":   # nothing changed, so a retry may do what failed
                    conn.execute("UPDATE migration SET state = 'pending', error = NULL, at = NULL WHERE item_id = ?", (m["item_id"],))
                continue
            copy = conn.execute("SELECT id, path FROM item WHERE id = ? AND state != 'gone' AND path IS NOT NULL",
                                (m["new_id"],)).fetchone() if m["new_id"] else None
            if origin == "removed" and (copy or m["state"] in ("copied", "kept", "duplicate")):
                continue   # the original is gone and the copy is all that is left
            if copy:
                _undo_copy(conn, archive, bin_, copy, "its original changed")
                undone += 1
            conn.execute("DELETE FROM migration WHERE item_id = ?", (m["item_id"],))
            old = conn.execute("SELECT * FROM item WHERE id = ?", (m["item_id"],)).fetchone()
            if old and old["state"] == "filed":
                store._index(conn, old)   # searching finds the old file again until its new copy is made
    return {"mode": mode, "undone": undone, **start(conn)}


def destroy(conn: sqlite3.Connection, archive: Path, data_dir: Path) -> dict:
    """Destroy the new layout: Reset, then the layout's folder into the app's trash and the layout
    forgotten (its folders, kinds, mapping). A document that came in since and was filed into the
    layout is not a copy: it moves to the unsorted folder at the archive's top, never into the trash."""
    _undoable(conn)
    base = layout.root(conn)
    if base is None:
        raise errors.Invalid("there is no layout")
    if not base:
        raise errors.Invalid("the layout is the archive itself: there is nothing beside it to go back to")
    copies = reset(conn, archive, data_dir)
    from . import clip
    u = settings.value(settings.UNSORTED)
    x = (base, len(base) + 1, base + "/")
    under = "(path = ? OR substr(path, 1, ?) = ?)"
    kept = 0
    with tx(conn):
        for r in conn.execute(f"SELECT id, path FROM item WHERE state != 'gone' AND {under}", x).fetchall():
            rel = r["path"][len(base) + 1:]
            folder = "/".join([u] + rel.split("/")[:-1])
            try:
                new = tree.move(archive, r["path"], folder, rel.rsplit("/", 1)[-1])
            except (OSError, tree.Unsafe):
                continue
            conn.execute("UPDATE item SET path = ? WHERE id = ?", (new, r["id"]))
            store._history(conn, r["id"], "migration", "moved", f"{r['path']} → {new}: the new layout was destroyed")
            store._upsert_folder(conn, folder)
            store._index(conn, store.item(conn, r["id"]))
            kept += 1
        d = tree.resolve(archive, base)
        if d.is_dir():
            bin_ = clip.trash_dir(data_dir) / base
            bin_.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(d, bin_)
        for table, col in (("folder", "path"), ("folder_note", "path"), ("rule", "folder"), ("example", "folder")):
            conn.execute(f"DELETE FROM {table} WHERE ({col} = ? OR substr({col}, 1, ?) = ?)", x)
        for table in ("migration_map", "migration_kind", "place", "area", "layout"):
            conn.execute(f"DELETE FROM {table}")
    return {"copies": copies, "kept": kept}


def _done(conn, iid: int, state: str, dst: str | None = None, new_id: int | None = None, error: str | None = None,
          took_ms: int | None = None):
    conn.execute("UPDATE migration SET state = ?, dst = ?, new_id = ?, error = ?, at = ?, took_ms = ? WHERE item_id = ?",
                 (state, dst, new_id, error, int(time.time()), took_ms, iid))
    if state in ("copied", "duplicate", "kept"):
        conn.execute("DELETE FROM item_fts WHERE rowid = ?", (iid,))   # searching finds the copy only


def _copy(conn, archive: Path, old: sqlite3.Row, data: bytes, folder: str, name: str, answer: dict,
          model: str | None, by: str, how: str, text: str | None) -> tuple[str, int]:
    rel = tree.put(archive, folder, name, data)
    st = tree.resolve(archive, rel).stat()
    now = int(time.time())
    cur = conn.execute(
        "INSERT INTO item (sha256, path, filename, mime, size, mtime, state, via, added_by, added_at, filed_at, "
        "filed_by, kind, title, counterparty, doc_date, person, summary, language, confidence, model, text) "
        "VALUES (?, ?, ?, ?, ?, ?, 'filed', 'existing', 'migration', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (old["sha256"], rel, rel.rsplit("/", 1)[-1], old["mime"], st.st_size, int(st.st_mtime), now, now, by,
         answer.get("kind"), answer.get("title") or old["title"], answer.get("counterparty"),
         answer.get("date") or old["doc_date"], answer.get("person"), answer.get("summary"), answer.get("language"),
         answer.get("confidence"), model, (text or old["text"] or "")[:store.TEXT_MAX]))
    nid = cur.lastrowid
    store._history(conn, nid, "migration", "filed", f"from {old['path']} ({how})")
    store._index(conn, store.item(conn, nid))
    store._upsert_folder(conn, folder)
    conn.execute("UPDATE folder SET files = files + 1 WHERE path = ?", (folder,))   # until the next look counts
    return rel, nid


def step(conn: sqlite3.Connection, archive: Path) -> int | None:
    """Copy one old file into the layout; its item id, or None when nothing is due."""
    j = job(conn)
    if not j or j["state"] != "running":
        return None
    m = conn.execute("SELECT * FROM migration WHERE state = 'pending' AND (at IS NULL OR at < ?) ORDER BY item_id "
                     "LIMIT 1", (int(time.time()) - RETRY,)).fetchone()
    if not m:
        if not conn.execute("SELECT 1 FROM migration WHERE state = 'pending'").fetchone():
            with tx(conn):
                conn.execute("UPDATE move_job SET state = 'paused' WHERE id = 1 AND state = 'running'")
        return None
    iid = m["item_id"]
    t0 = time.monotonic()
    took = lambda: int((time.monotonic() - t0) * 1000)   # noqa: E731 - measured at the _done that ends the turn
    old = store.item(conn, iid)
    if old["state"] != "filed" or old["path"] != m["src"]:
        with tx(conn):
            _done(conn, iid, "failed", error="the old file was moved or removed meanwhile")
        return iid
    base = layout.root(conn)
    twin = conn.execute("SELECT dst FROM migration WHERE sha256 = ? AND state IN ('copied', 'kept') LIMIT 1",
                        (m["sha256"],)).fetchone()
    dst = twin["dst"] if twin else next(
        (r["path"] for r in conn.execute("SELECT path FROM item WHERE sha256 = ? AND state = 'filed' AND id != ? "
                                         "AND path IS NOT NULL", (m["sha256"], iid)) if layout.inside(r["path"], base)),
        None)
    if dst:   # the same bytes are in the layout already
        with tx(conn):
            _done(conn, iid, "duplicate", dst=dst)
        return iid
    try:
        data = tree.resolve(archive, m["src"]).read_bytes()
    except (OSError, tree.Unsafe) as e:
        with tx(conn):
            _done(conn, iid, "failed", error=str(e)[:300])
        return iid
    answer, model, text, how = None, None, None, ""
    # The kind its old folder says (Old data → Kind), else the one filed where it lands: a copy that is
    # not read is still sorted by kind ("the data is getting enriched by a kind
    # attribute on the way ... keeping categorization of all data").
    said = old_kind(conn, m["src"])
    other = in_other(m["src"])
    if other is not None:   # the person said it is of no use to read: copied as it is, no person, no model
        folder = "/".join(p for p in (base, OTHER, *other) if p)
        with tx(conn):
            rel, nid = _copy(conn, archive, old, data, folder, old["filename"], _kind(conn, said, None), None, "person",
                             "kept as it was, from an Other folder", None)
            _done(conn, iid, "kept", dst=rel, new_id=nid, took_ms=took())
        return iid
    plain = direct(conn, m["src"])
    if plain:   # an old sub folder mapped onto one sub folder: where it goes is said, nothing to read
        with tx(conn):
            rel, nid = _copy(conn, archive, old, data, plain, old["filename"], _kind(conn, said, plain), None, "person",
                             "kept as it was, its sub folder mapped onto one", None)
            _done(conn, iid, "kept", dst=rel, new_id=nid, took_ms=took())
            store.example(conn, nid, plain, "migration", "migration")
        return iid
    if old["mime"] in READABLE:
        hint = "a file that was kept in the folder " + m["src"].rsplit("/", 1)[0] if "/" in m["src"] else None
        try:
            from .worker import read   # worker imports this module
            answer, model, text = read(conn, data, old["mime"], hint, old["filename"])
            if said and answer:
                answer["kind"] = said
        except reader.Unreadable:
            answer = None
        except models.Unavailable as e:   # the model is down: try this one again later, go on with the next
            with tx(conn):
                conn.execute("UPDATE migration SET at = ?, error = ? WHERE item_id = ?",
                             (int(time.time()), str(e)[:300], iid))
            return iid
    with tx(conn):
        to = mapped(conn, m["src"], answer if model else None, iid, text)
        if not to and said and (answer is None or model is None):   # only its kind is said: its folder's top
            to = home(conn, said)
        if to and (answer is None or model is None):   # the person said where its folder goes
            rel, nid = _copy(conn, archive, old, data, to, old["filename"], _kind(conn, said, to), None, "person",
                             f"kept as it was, mapped from {_top(m['src'])}", text)
            _done(conn, iid, "kept", dst=rel, new_id=nid, took_ms=took())
            store.example(conn, nid, to, "migration", "migration")
            return iid
        if answer is None or model is None:
            d = m["src"].rsplit("/", 1)[0] if "/" in m["src"] else ""
            folder = f"{layout.unsorted(conn)}/{KEPT}" + (f"/{d}" if d else "")
            rel, nid = _copy(conn, archive, old, data, folder, old["filename"], _kind(conn, said, None), None,
                             "unsorted", "kept as it was",
                             text)
            _done(conn, iid, "kept", dst=rel, new_id=nid, took_ms=took())
            return iid
        if to:
            folder, by, how = to, "person", f"mapped from {_top(m['src'])}"
        else:
            folder, by, how = store.where(conn, iid, answer, text)
        ext = old["filename"].rsplit(".", 1)[-1].lower() if "." in old["filename"] else "bin"
        name = filing.name(answer.get("date"), answer.get("counterparty"), answer.get("title"), answer.get("person"),
                           ext, old["filename"])
        rel, nid = _copy(conn, archive, old, data, folder, name, answer, model, by, how, text)
        _done(conn, iid, "copied", dst=rel, new_id=nid, took_ms=took())
        if to:
            store.example(conn, nid, rel.rsplit("/", 1)[0], "migration", "migration")
            store.learn(conn, nid, "migration")
    return iid


def in_other(src: str) -> list[str] | None:
    """The path below the first folder called Other (any case) in an old file's own folders, or None for a
    file outside one: `Papers/other/Misc/a.pdf` -> ["Misc"]. It keeps the folders under it, cleaned as a
    name is."""
    parts = src.split("/")[:-1]
    for i, p in enumerate(parts):
        if p.casefold() == OTHER.casefold():
            return [c for c in (filing.clean(x) for x in parts[i + 1:]) if c]
    return None


def _kind(conn, said: str | None, folder: str | None) -> dict:
    k = said or (layout.kind_of(conn, folder) if folder else None)
    return {"kind": k} if k else {}


def home(conn, kind: str) -> str | None:
    """The top of the folder a kind files into: where an unread file of that kind waits."""
    r = conn.execute("SELECT a.path FROM place p JOIN area a ON a.id = p.area WHERE p.kind = ? AND a.missing = 0",
                     (kind,)).fetchone()
    return r["path"] if r else None


def _top(src: str) -> str:
    return src.split("/", 1)[0] if "/" in src else ""


def tops(conn: sqlite3.Connection) -> list[dict]:
    """The old top folders with their files, those still waiting, the targets each is mapped to
    (`targets`, a list of (area id, sub folder or '') in the order given) and `subs`, its direct sub
    folders in the same shape, each its own key `<top>/<sub>` (#30: "subfolders on the left side")."""
    mapped: dict[str, list[tuple[str, str]]] = {}
    for r in conn.execute("SELECT top, area, sub FROM migration_map ORDER BY top, pos, rowid"):
        mapped.setdefault(r["top"], []).append((r["area"], r["sub"]))
    kinds = {r["top"]: r["kind"] for r in conn.execute("SELECT top, kind FROM migration_kind")}
    count: dict[str, list[int]] = {}
    loose: dict[str, list[int]] = {}
    rows = conn.execute("SELECT src, state = 'pending' waiting FROM migration").fetchall()
    if not rows and layout.root(conn) is not None:   # before Start: the old files as they are
        rows = [{"src": r["path"], "waiting": 1} for r in _old(conn)]
    for r in rows:
        parts = r["src"].split("/")
        for key in (parts[0], "/".join(parts[:2]) if len(parts) > 2 else None)[:len(parts) - 1]:
            if key:
                n = count.setdefault(key, [0, 0])
                n[0] += 1
                n[1] += r["waiting"]
        if 1 < len(parts) <= 3:   # lying in a top folder or in one of its sub folders
            n = loose.setdefault("/".join(parts[:-1]), [0, 0])
            n[0] += 1
            n[1] += r["waiting"]

    def one(key: str) -> dict:
        lo = loose.get(key, [0, 0])
        return {"top": key, "name": key.rsplit("/", 1)[-1], "files": count[key][0], "waiting": count[key][1],
                "targets": mapped.get(key, []), "kind": kinds.get(key), "loose": lo[0], "loose_waiting": lo[1],
                "loose_targets": mapped.get(key + LOOSE, []), "loose_kind": kinds.get(key + LOOSE)}
    out = []
    for key in sorted((k for k in count if "/" not in k), key=str.casefold):
        t = one(key)
        t["subs"] = [one(k) for k in sorted((k for k in count if k.startswith(key + "/")), key=str.casefold)]
        out.append(t)
    return out


def keys(conn: sqlite3.Connection) -> set[str]:
    """Every old folder the mapper offers: the top ones and their direct sub folders."""
    out = set()
    for t in tops(conn):
        for x in [t] + t["subs"]:
            out.add(x["top"])
            if x["loose"]:
                out.add(x["top"] + LOOSE)
    return out


def subs(conn: sqlite3.Connection, area: dict) -> list[str]:
    """The sub folders directly inside an area that the mapper offers as targets, with those already
    mapped to but not made yet (a "new" one is made by its first file)."""
    have = {r["path"][len(area["path"]) + 1:] for r in conn.execute(
        "SELECT path FROM folder WHERE substr(path, 1, ?) = ? AND instr(substr(path, ?), '/') = 0",
        (len(area["path"]) + 1, area["path"] + "/", len(area["path"]) + 2))}
    have |= {r["sub"] for r in conn.execute("SELECT sub FROM migration_map WHERE area = ? AND sub != ''", (area["id"],))}
    return sorted((s for s in have if s and not s.startswith(".")), key=str.casefold)


def _target(value: str, areas: dict[str, str], top: str) -> tuple[str, str]:
    """A mapper value, `<area id>` or `<area id>/<sub folder>`, checked."""
    aid, _, sub = value.strip().partition("/")
    if aid not in areas:
        raise errors.Invalid(key="err.named_not_layout_folder", name=top)
    parts = [filing.clean(p) for p in sub.strip().strip("/").split("/")] if sub.strip() else []
    if any(not p or p.startswith(".") or "{" in p for p in parts):
        raise errors.Invalid(key="err.top_sub_nofields", top=top)
    return aid, "/".join(parts)


def _new_sub(text: str, areas: dict[str, str], top: str) -> tuple[str, str] | None:
    """The page without JavaScript names a new sub folder as `<area>/<name>`, the area by its name."""
    if not (text or "").strip():
        return None
    area, _, sub = text.strip().strip("/").partition("/")
    by_name = {v.rsplit("/", 1)[-1].casefold(): k for k, v in areas.items()}
    aid = area if area in areas else by_name.get(area.strip().casefold())
    if not aid or not sub.strip():
        raise errors.Invalid(key="err.top_sub_form", top=top)
    return _target(f"{aid}/{sub.strip()}", areas, top)


def set_map(conn: sqlite3.Connection, form: dict, who: str) -> int:
    """The mapper's form: `map.<old folder>` = one or more targets (`_target`), none to place its
    documents one by one (or, for a sub folder, as its top folder's), and `new.<old folder>` a new sub
    folder. An old folder is a top one or `<top>/<sub>`. How many old folders are mapped."""
    areas = {r["id"]: r["path"] for r in conn.execute("SELECT id, path FROM area")}
    known = keys(conn)
    now = int(time.time())
    with tx(conn):
        for top in known:
            given = form.get(f"map.{top}") or []
            given = [given] if isinstance(given, str) else given
            targets = list(dict.fromkeys(_target(v, areas, top) for v in given if v.strip()))
            extra = _new_sub(form.get(f"new.{top}") or "", areas, top)
            if extra and extra not in targets:
                targets.append(extra)
            conn.execute("DELETE FROM migration_map WHERE top = ?", (top,))
            conn.executemany("INSERT INTO migration_map (top, area, sub, pos, by, at) VALUES (?, ?, ?, ?, ?, ?)",
                             [(top, aid, sub, i, who, now) for i, (aid, sub) in enumerate(targets)])
    return conn.execute("SELECT COUNT(DISTINCT top) FROM migration_map").fetchone()[0]


def merge(conn: sqlite3.Connection, archive: Path, src: str, dst: str, name: str) -> str:
    """The mapper's merge: two targets (`_target`), one dragged onto the other. A sub folder only
    mapped to, not made yet, is made first, so layout.merge has a folder on each side."""
    areas = {r["id"]: r["path"] for r in conn.execute("SELECT id, path FROM area")}
    paths = []
    for value in (src, dst):
        aid, sub = _target(value, areas, value)
        paths.append(f"{areas[aid]}/{sub}" if sub else areas[aid])
        tree.resolve(archive, paths[-1]).mkdir(parents=True, exist_ok=True)
    return layout.merge(conn, archive, paths[0], paths[1], name)


LOOSE = "/."   # `<old folder>/.`: the files lying in that folder itself, its "(n) files" row (0.21.0)


def _keys_of(src: str) -> list[tuple[str, int]]:
    """The old folder keys that may say where `src` goes, deepest first, each with its depth: the
    loose files of its own folder (`/.` for a file at the top), its level-3 folder, then its sub
    folder, then its top folder."""
    parts = src.split("/")
    out = [("/".join(parts[:-1]) + LOOSE, len(parts) - 1)] if len(parts) <= 3 else []
    if len(parts) > 3:   # a level-3 folder and everything below it, mapped by a proposed layout only
        out.append(("/".join(parts[:3]), 3))
    return out + [("/".join(parts[:d]), d) for d in ((2, 1) if len(parts) > 2 else (1,))]


def _rows(conn: sqlite3.Connection, src: str) -> tuple[list, int, bool]:
    """The targets of the deepest mapped old folder holding `src`, that folder's depth, and whether
    the mapping was its folder's loose files."""
    for key, depth in _keys_of(src):
        rows = conn.execute("SELECT a.id, a.path, m.sub FROM migration_map m JOIN area a ON a.id = m.area "
                            "WHERE m.top = ? AND a.missing = 0 ORDER BY m.pos, m.rowid", (key,)).fetchall()
        if rows:
            return rows, depth, key.endswith(LOOSE)
    return [], 0, False


def old_kind(conn: sqlite3.Connection, src: str) -> str | None:
    """The kind an old file's folder says it is (Old data → Kind), the deepest saying one first."""
    for key, _ in _keys_of(src):
        r = conn.execute("SELECT kind FROM migration_kind WHERE top = ?", (key,)).fetchone()
        if r:
            return r["kind"]
    return None


def set_kind(conn: sqlite3.Connection, key: str, kind: str | None, who: str) -> None:
    """Old data → Kind: every file from that old folder is of that kind (one per folder)."""
    if key not in keys(conn):
        raise errors.Invalid(key="err.not_old_folder")
    if kind and kind not in settings.KINDS:
        raise errors.Invalid(key="err.not_kind")
    with tx(conn):
        conn.execute("DELETE FROM migration_kind WHERE top = ?", (key,))
        if kind:
            conn.execute("INSERT INTO migration_kind (top, kind, by, at) VALUES (?, ?, ?, ?)",
                         (key, kind, who, int(time.time())))


def link(conn: sqlite3.Connection, key: str, target: str, who: str, add: bool) -> None:
    """Old data → Folder, one link added or removed (`target` as `_target`)."""
    if key not in keys(conn):
        raise errors.Invalid(key="err.not_old_folder")
    areas = {r["id"]: r["path"] for r in conn.execute("SELECT id, path FROM area")}
    aid, sub = _target(target, areas, key)
    with tx(conn):
        if not add:
            conn.execute("DELETE FROM migration_map WHERE top = ? AND area = ? AND sub = ?", (key, aid, sub))
            return
        pos = conn.execute("SELECT COALESCE(MAX(pos) + 1, 0) FROM migration_map WHERE top = ?", (key,)).fetchone()[0]
        conn.execute("INSERT OR IGNORE INTO migration_map (top, area, sub, pos, by, at) VALUES (?, ?, ?, ?, ?, ?)",
                     (key, aid, sub, pos, who, int(time.time())))


def direct(conn: sqlite3.Connection, src: str) -> str | None:
    """"for content of subfolders mapped to subfolders we may skip model way and
    simply migrate, since content placement already defined well by the mapping". An old sub folder
    mapped onto exactly one sub folder, or a proposed layout's accepted row: the folder its file goes
    to, its own folders kept below; None for any other file, which is read."""
    rows, depth, loose = _rows(conn, src)
    if len(rows) == 1 and loose:   # an old folder's loose files, pointed at one folder
        return f"{rows[0]['path']}/{rows[0]['sub']}" if rows[0]["sub"] else rows[0]["path"]
    # A level-3 folder (a proposed layout's row) keeps the folders below it, with or without a sub.
    if len(rows) != 1 or not (depth == 3 or (depth == 2 and rows[0]["sub"])):
        return None
    middle = [filing.clean(p) for p in src.split("/")[depth:-1]]
    return "/".join([f"{rows[0]['path']}/{rows[0]['sub']}"] + [p for p in middle if p])


def mapped(conn: sqlite3.Connection, src: str, answer: dict | None, iid: int, text: str | None = None) -> str | None:
    """The folder an old file goes to by its old folder's mapping, or None when it is not mapped: its old
    sub folder's when that one is mapped, else its top folder's.
    With several targets ("contracts can be kids, work, apartment"): the one
    holding the kind's template when the kind lives in one of them, then the one its words or its
    nearest documents point into, then the first given. Below the target go the old folders under the
    mapped one."""
    parts = src.split("/")
    rows, depth, _ = _rows(conn, src)
    if not rows:
        return None
    dirs = [f"{r['path']}/{r['sub']}" if r["sub"] else r["path"] for r in rows]
    middle = [p for p in (filing.clean(p) for p in parts[depth:-1]) if p]
    # A file already sorted into folders below the mapped one keeps them (travel
    # by year and destination "shall not be disassembly into some other folders"); the kind's
    # template only places a file lying loose in the mapped folder.
    if answer and not middle:
        planned = layout.target(conn, answer, iid)
        if planned and any(layout.inside(planned, d) for d in dirs):
            return planned
    if len(dirs) > 1 and (text or answer):
        said = " ".join(str((answer or {}).get(k) or "") for k in ("counterparty", "title", "summary"))
        hint = notes.place(conn, said + " " + (text or ""))
        if not hint:
            hint = store.near_folder(conn, iid, text or said, layout.unsorted(conn))[0]
        best = [d for d in dirs if hint and layout.inside(hint, d)]
        if best:
            dirs = best
    return "/".join([dirs[0]] + middle)


def ready(conn: sqlite3.Connection) -> bool:
    """A model is set for reading: without one every old file would be copied as it is."""
    return models.purpose("text.extract").get("backend", "none") != "none"


def recent(conn: sqlite3.Connection, state: str | None = None, limit: int = 12) -> list[dict]:
    sql = "SELECT * FROM migration WHERE state != 'pending'" + (" AND state = ?" if state else "")
    return [dict(r) for r in conn.execute(sql + " ORDER BY at DESC, item_id DESC LIMIT ?",
                                          ((state, limit) if state else (limit,)))]


def finish(conn: sqlite3.Connection) -> None:
    """The person's go: the worker zips, checks, removes and lifts at its next turn."""
    j = job(conn)
    if not j or j["state"] not in ("paused", "running", "failed"):
        raise errors.Invalid("start the migration first")
    if counts(conn)["pending"]:
        raise errors.Invalid("files are still waiting to be copied")
    with tx(conn):
        conn.execute("UPDATE move_job SET state = 'finishing', error = NULL, phase = NULL, step = NULL, steps = NULL "
                     "WHERE id = 1")


def exports(data_dir: Path) -> Path:
    d = data_dir / "exports"
    d.mkdir(exist_ok=True)
    return d


def _old_entries(archive: Path, base: str) -> list[Path]:
    top = base.split("/", 1)[0]
    return sorted(p for p in archive.iterdir() if not tree.skipped(p.name) and p.name != top)


def _unwritable(archive: Path, entries: list[Path], base: str) -> list[Path]:
    """The folders a finish must write and cannot: the archive, every old folder below it (removing a
    file is a write to its folder) and the layout's folder it lifts. A Resilio folder of mode 750 sets
    the ACL mask to r-x, which takes the app's rwx away."""
    dirs = [archive, tree.resolve(archive, base)]
    for e in entries:
        if e.is_dir() and not e.is_symlink():
            for dirpath, _, _ in os.walk(e):
                dirs.append(Path(dirpath))
    return [d for d in dirs if not os.access(d, os.W_OK | os.X_OK)]


def _progress(conn, phase: str, step: int, steps: int) -> None:
    with tx(conn):
        conn.execute("UPDATE move_job SET phase = ?, step = ?, steps = ? WHERE id = 1", (phase, step, steps))


def run_finish(conn: sqlite3.Connection, archive: Path, data_dir: Path) -> bool:
    """Do a finish that was asked for; True if one ran. Long (a zip of the whole old tree), so the
    worker reads no new document meanwhile; an error leaves every old file in place."""
    j = job(conn)
    if not j or j["state"] != "finishing":
        return False
    base = layout.root(conn)
    try:
        info = _zip_and_remove(conn, archive, data_dir, base)
    except Exception as e:
        log.exception("finish")
        with tx(conn):
            conn.execute("UPDATE move_job SET state = 'failed', error = ? WHERE id = 1", (f"{type(e).__name__}: {e}"[:300],))
        return True
    with tx(conn):
        conn.execute("UPDATE move_job SET state = 'finished', finished_at = ?, zip = ?, zip_files = ?, zip_bytes = ? "
                     "WHERE id = 1", (int(time.time()), info["zip"], info["files"], info["bytes"]))
    return True


def _zip_and_remove(conn, archive: Path, data_dir: Path, base: str) -> dict:
    entries = _old_entries(archive, base)
    stuck = _unwritable(archive, entries, base)
    if stuck:   # before the zip: a finish that stops halfway leaves half the old tree removed
        raise PermissionError(f"{len(stuck)} folder(s) not writable by the app, first "
                              f"{stuck[0].relative_to(archive).as_posix() or '/'}; nothing was zipped or removed")
    files = []
    for e in entries:
        if e.is_file():
            files.append(e)
            continue
        for dirpath, dirnames, filenames in os.walk(e):
            dirnames.sort()
            files.extend(Path(dirpath) / n for n in sorted(filenames))
    size = sum(f.stat().st_size for f in files)
    out = exports(data_dir)
    if shutil.disk_usage(out).free < size * 1.1 + 100_000_000:
        raise OSError(f"not enough room in /data for a zip of {size // 1_000_000} MB")
    name = time.strftime("old-folders-%Y-%m-%d-%H%M%S.zip")
    part = out / (name + ".part")
    shown = 0.0
    with zipfile.ZipFile(part, "w", allowZip64=True) as z:
        for i, f in enumerate(files):
            if time.monotonic() - shown > 2:
                _progress(conn, "zipping", i, len(files))
                shown = time.monotonic()
            arc = f.relative_to(archive).as_posix()
            z.write(f, arc, zipfile.ZIP_STORED if f.suffix.lower() in STORED else zipfile.ZIP_DEFLATED)
    _progress(conn, "checking", 0, len(files))
    with zipfile.ZipFile(part) as z:   # every file is in it and reads back whole, or nothing is removed
        if len(z.infolist()) != len(files) or z.testzip() is not None:
            raise OSError("the zip did not read back whole; nothing was removed")
    part.rename(out / name)
    for i, e in enumerate(entries):
        _progress(conn, "removing", i, len(entries))
        shutil.rmtree(e) if e.is_dir() and not e.is_symlink() else e.unlink()
    with tx(conn):
        for r in conn.execute("SELECT id, path FROM item WHERE state = 'filed' AND path IS NOT NULL").fetchall():
            if not layout.inside(r["path"], base):
                conn.execute("UPDATE item SET state = 'gone' WHERE id = ?", (r["id"],))
                store._history(conn, r["id"], "migration", "gone", f"{r['path']} (in {name})")
                conn.execute("DELETE FROM item_fts WHERE rowid = ?", (r["id"],))
        conn.execute("DELETE FROM folder WHERE NOT (path = ? OR substr(path, 1, ?) = ?)", (base, len(base) + 1, base + "/"))
    _lift(conn, archive, base)
    return {"zip": name, "files": len(files), "bytes": (out / name).stat().st_size}


def _lift(conn, archive: Path, base: str) -> None:
    """The layout's folders move up to the archive's top, and its own folder goes."""
    src = tree.resolve(archive, base)
    for child in sorted(src.iterdir()):
        if (archive / child.name).exists():   # only a hidden name can be taken now; leave that one
            continue
        with tx(conn):
            os.rename(child, archive / child.name)
            if not tree.skipped(child.name):
                layout._repath(conn, f"{base}/{child.name}", child.name)
    with tx(conn):
        conn.execute("DELETE FROM folder WHERE path = ?", (base,))
        conn.execute("UPDATE layout SET root = '' WHERE id = 1")
    try:
        src.rmdir()
    except OSError:
        pass
    p = src.parent
    while p != archive:   # a nested layout folder leaves its empty parents behind otherwise
        try:
            p.rmdir()
        except OSError:
            break
        p = p.parent


def delete_zip(data_dir: Path, conn: sqlite3.Connection) -> None:
    j = job(conn)
    if not j or not j["zip"]:
        raise errors.NotFound()
    (exports(data_dir) / j["zip"]).unlink(missing_ok=True)
    with tx(conn):
        conn.execute("UPDATE move_job SET zip = NULL WHERE id = 1")
