"""The archive's record: items in, read, filed into the tree, found again.

One household, one archive: every enabled person sees every item, and each item keeps who added
it and how it came. A duplicate is a duplicate for the household (same bytes already held), and
HMC's receipt for it names the item already there (spec.md §11).
"""
from __future__ import annotations

import collections
import hashlib
import json
import os
import re
import sqlite3
import time
from pathlib import Path

from . import errors, filing, layout, mount, notes, reader, settings, tree
from .db import tx

_ID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")   # spec.md §11, the id of a uri
INTAKE = ("ingest", "ui", "bot", "mail", "smb")       # filed by the app; `existing` was found in the tree
TEXT_MAX = 20_000                              # characters of a document's text kept for search


def uri(id_: int) -> str:
    return f"hm://{mount.NAME}/item/{id_}"


def parse_uri(value: str) -> int:
    """`hm://<this install>/item/<id>` → id; 400 for anything else, including another app's."""
    parts = (value or "").split("/")
    if len(parts) != 5 or parts[:3] != ["hm:", "", mount.NAME] or not _ID.match(parts[4]):
        raise errors.Invalid("not an hmarchivist uri")
    if parts[3] != "item" or not parts[4].isdigit():
        raise errors.NotFound()   # well formed, but no item of ours: the same 404 as gone
    return int(parts[4])


def inbox_dir(data_dir: Path) -> Path:
    d = Path(data_dir) / "inbox"
    d.mkdir(parents=True, exist_ok=True)
    return d


def label(row) -> str:
    if row["title"] and row["doc_date"]:
        return f"{row['title']}, {row['doc_date']}"
    return row["title"] or row["filename"]


def _event(conn, type_: str, row, person: str, via: str) -> None:
    conn.execute("INSERT INTO events (at, type, sha256, uri, label, person, via) VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (int(time.time()), type_, row["sha256"], uri(row["id"]), label(row), person, via))


def _history(conn, item_id: int, actor: str, what: str, detail: str = "") -> None:
    conn.execute("INSERT INTO history (item_id, at, actor, what, detail) VALUES (?, ?, ?, ?, ?)",
                 (item_id, int(time.time()), actor, what, detail))


def example(conn, iid: int, folder: str, source: str, by: str) -> None:
    """A placement a person made (docs/architecture.md, "Learning"): the folder and what was
    read from the document then. Kept when the document is read again or moved by the app later."""
    r = item(conn, iid)
    conn.execute("INSERT INTO example (item, folder, source, sender, person, kind, by, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                 (iid, folder, source, filing.key(r["counterparty"]) or None, r["person"], r["kind"], by, int(time.time())))
    if r["kind"]:
        layout.learn_place(conn, r["kind"])


def _folder_of(path: str) -> str:
    return path.rsplit("/", 1)[0] if "/" in path else ""


def _index(conn, row) -> None:
    """The item's row in the full-text index, rebuilt from the item."""
    conn.execute("DELETE FROM item_fts WHERE rowid = ?", (row["id"],))
    if row["state"] == "gone":
        return
    conn.execute("INSERT INTO item_fts (rowid, filename, path, title, counterparty, summary, text) "
                 "VALUES (?, ?, ?, ?, ?, ?, ?)",
                 (row["id"], row["filename"], (row["path"] or "").replace("/", " "), row["title"] or "",
                  row["counterparty"] or "", row["summary"] or "", row["text"] or ""))


def item(conn: sqlite3.Connection, iid: int) -> sqlite3.Row:
    r = conn.execute("SELECT * FROM item WHERE id = ?", (iid,)).fetchone()
    if not r:
        raise errors.NotFound()
    return r


def routes(conn: sqlite3.Connection) -> dict[str, str]:
    """`kind -> app`: where a kind of document is copied, set by linking it on the board (empty at first)."""
    return {r["kind"]: r["app"] for r in conn.execute("SELECT kind, app FROM route ORDER BY kind")}


def route_states(conn: sqlite3.Connection) -> dict[str, str | None]:
    """`kind -> state` of each route's kind rule in HMC (contract 2.5), None until HMC says."""
    return {r["kind"]: r["state"] for r in conn.execute("SELECT kind, state FROM route")}


def report_states(conn: sqlite3.Connection, rules: list[dict]) -> None:
    """HMC's `POST kinds`: every kind rule of this app and its state. A route HMC does not list (its
    app does not take uploads yet) has no rule there, so it has no state."""
    said = {(r["kind"], r["app"]): r["state"] for r in rules}
    with tx(conn):
        for r in conn.execute("SELECT kind, app FROM route").fetchall():
            conn.execute("UPDATE route SET state = ? WHERE kind = ?", (said.get((r["kind"], r["app"])), r["kind"]))


def set_route(conn: sqlite3.Connection, kind: str, app: str | None) -> None:
    """A kind has one app: a new link replaces the old one; `None` removes it. HMC reads the pair as a kind
    rule and copies nothing until a person starts it there."""
    if kind not in settings.KINDS:
        raise errors.Invalid(key="err.not_kind")
    with tx(conn):
        if app:
            conn.execute("INSERT INTO route (kind, app) VALUES (?, ?) ON CONFLICT(kind) DO UPDATE SET app = excluded.app, "
                         "state = CASE WHEN route.app = excluded.app THEN route.state END", (kind, app))
        else:
            conn.execute("DELETE FROM route WHERE kind = ?", (kind,))


def targets(conn: sqlite3.Connection, kind: str | None) -> list[dict]:
    """Where a copy of this kind is expected (docs/architecture.md, "Routing"). `expected` until HMC's
    routing reports real copies."""
    app = routes(conn).get(kind or "")
    return [{"app": app, "hint": kind, "state": "expected"}] if app else []


def item_json(conn: sqlite3.Connection, r, history: bool = False) -> dict:
    out = {k: r[k] for k in ("id", "sha256", "path", "filename", "mime", "size", "state", "error", "via",
                             "hint", "sender", "added_by", "added_at", "filed_at", "kind", "title",
                             "counterparty", "doc_date", "person", "summary", "language", "confidence",
                             "model", "filed_by")}
    out["uri"] = uri(r["id"])
    out["label"] = label(r)
    out["folder"] = r["path"].rsplit("/", 1)[0] if r["path"] and "/" in r["path"] else ("" if r["path"] else None)
    out["targets"] = targets(conn, r["kind"])
    if history:
        out["history"] = [dict(h) for h in conn.execute(
            "SELECT at, actor, what, detail FROM history WHERE item_id = ? ORDER BY id", (r["id"],))]
    return out


# --- intake ----------------------------------------------------------------------------------

def add(conn: sqlite3.Connection, data_dir: Path, sub: str, data: bytes, filename: str, mime: str,
        hint: str | None, via: str, sender: str | None = None,
        concerns: list[str] | None = None, attach=None) -> tuple[sqlite3.Row, bool]:
    """A new document, waiting to be read; or the item already holding these bytes. `concerns`: the
    household handles of the connection it came through (mail, Telegram), stored as given. `attach(uri)`
    runs in the same write (a phone's staged file, stage.py)."""
    sha = hashlib.sha256(data).hexdigest()
    with tx(conn):
        dup = conn.execute("SELECT * FROM item WHERE sha256 = ? AND state != 'gone' ORDER BY id LIMIT 1",
                           (sha,)).fetchone()
        if dup:
            if attach:
                attach(uri(dup["id"]))
            return dup, True
        path = inbox_dir(data_dir) / sha
        if not path.exists():
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, path)
        cur = conn.execute(
            "INSERT INTO item (sha256, filename, mime, size, state, via, hint, sender, added_by, added_at, concerns) "
            "VALUES (?, ?, ?, ?, 'waiting', ?, ?, ?, ?, ?, ?)",
            (sha, filing.clean(filename) or "document", mime, len(data), via, hint, sender, sub, int(time.time()),
             json.dumps(concerns) if concerns else None))
        row = item(conn, cur.lastrowid)
        _history(conn, row["id"], sub, "added", via)
        _index(conn, row)
        _event(conn, "added", row, sub, via)
        if attach:
            attach(uri(row["id"]))
    return row, False


def remove(conn: sqlite3.Connection, root: Path, data_dir: Path, sub: str, iid: int, via: str) -> None:
    """Undo (spec.md §11 `DELETE resolve`) or the app's own delete: an item the app filed goes, file
    and row. An item found in the tree is a person's file, never deleted by the app (403)."""
    r = item(conn, iid)
    if r["via"] not in INTAKE:
        raise errors.Forbidden(key="err.tree_file")
    with tx(conn):
        conn.execute("DELETE FROM item WHERE id = ?", (iid,))
        conn.execute("DELETE FROM item_fts WHERE rowid = ?", (iid,))
        conn.execute("DELETE FROM history WHERE item_id = ?", (iid,))
        _event(conn, "removed", r, sub, via)
    if r["path"] and r["state"] == "filed":
        try:
            tree.resolve(root, r["path"]).unlink(missing_ok=True)
        except (tree.Unsafe, OSError):
            pass
    if not conn.execute("SELECT 1 FROM item WHERE sha256 = ? AND state IN ('waiting', 'reading', 'failed')",
                        (r["sha256"],)).fetchone():
        (inbox_dir(data_dir) / r["sha256"]).unlink(missing_ok=True)


# --- filing ----------------------------------------------------------------------------------

def folders(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT path, depth, files, words FROM folder ORDER BY path")]


def rule_for(conn: sqlite3.Connection, counterparty: str | None, person: str | None = None) -> sqlite3.Row | None:
    """The active rule for a sender: the one for the document's person first, then the one for
    everyone (0.15.0). With a layout beside an old tree, a rule into the old tree is not used: nothing
    new is filed where the migration is moving out of."""
    k = filing.key(counterparty)
    if not k:
        return None
    r = conn.execute("SELECT * FROM rule WHERE key = ? AND person IN (?, '') AND active = 1 "
                     "ORDER BY person = '' LIMIT 1", (k, person or "")).fetchone()
    base = layout.root(conn)
    return r if r and (base is None or layout.inside(r["folder"], base)) else None


AGREE = 2   # a person's placements of one sender for one person, in one folder, that make a rule


def learn(conn: sqlite3.Connection, iid: int, who: str) -> sqlite3.Row | None:
    """One placement model (docs/architecture.md, "Learning"): the last AGREE examples of this item's
    sender for its person, when they name one folder, make or move the learned rule for that sender and
    person. One move is not enough: a Siemens letter moved once to Work/Helena made a rule that pulled
    all 185 of them out of Work/Mikolas/Siemens AG (2026-11-28). A rule added by hand is never changed."""
    r = item(conn, iid)
    k, person = filing.key(r["counterparty"]), r["person"] or ""
    if not k:
        return None
    last = [x["folder"] for x in conn.execute(
        "SELECT folder FROM example WHERE sender = ? AND COALESCE(person, '') = ? ORDER BY id DESC LIMIT ?",
        (k, person, AGREE))]
    if len(last) < AGREE or len(set(last)) != 1:
        return None
    conn.execute(
        "INSERT INTO rule (key, person, counterparty, folder, source, active, hits, created_by, created_at) "
        "VALUES (?, ?, ?, ?, 'learned', 1, 0, ?, ?) ON CONFLICT(key, person) DO UPDATE SET folder = excluded.folder, "
        "active = 1, created_by = excluded.created_by WHERE rule.source = 'learned'",
        (k, person, r["counterparty"], last[0], who, int(time.time())))
    return conn.execute("SELECT * FROM rule WHERE key = ? AND person = ?", (k, person)).fetchone()


def contradicted(conn: sqlite3.Connection, r, folder: str) -> bool:
    """True when a person placed a document of this sender, for this person, somewhere else than
    `folder`: File again proposes no move a person's own placement argues against (Part 3)."""
    k = filing.key(r["counterparty"])
    if not k:
        return False
    return conn.execute("SELECT 1 FROM example WHERE sender = ? AND COALESCE(person, '') = ? AND folder != ? LIMIT 1",
                        (k, r["person"] or "", folder)).fetchone() is not None


NEIGHBOURS = 5   # nearest filed documents asked
VOTES = 4        # of them that must share a folder. Leave-one-out on the real tree (500 documents with a
                 # text layer): 4 of 5 placed 35% at 89% the exact folder, 97% the right top folder;
                 # 3 of 5 placed 58% at 73%. A wrong folder costs more than the unsorted one.
_NEAR_WORD = re.compile(r"[^\W_]{4,}", re.UNICODE)


def near_folder(conn: sqlite3.Connection, iid: int, text: str, unsorted: str, need: int = VOTES) -> tuple[str | None, int]:
    """(folder, votes): the folder that at least `need` of the NEIGHBOURS filed documents most like this
    text share (BM25 over their text layers), else (None, the best count). The unsorted folder and
    documents at the tree's root never vote."""
    counts = collections.Counter(w.lower() for w in _NEAR_WORD.findall(text[:4000]))
    if not counts:
        return None, 0
    q = "text : (" + " OR ".join(f'"{w}"' for w, _ in counts.most_common(40)) + ")"
    base = layout.root(conn) or ""
    rows = conn.execute(
        "SELECT i.path FROM item_fts JOIN item i ON i.id = item_fts.rowid WHERE item_fts MATCH ? "
        "AND i.state = 'filed' AND i.id != ? AND instr(substr(i.path, ?), '/') > 0 AND i.path NOT LIKE ? "
        "AND substr(i.path, 1, ?) = ? ORDER BY bm25(item_fts) LIMIT ?",
        (q, iid, len(base) + 2 if base else 1, unsorted + "/%", len(base) + 1 if base else 0,
         base + "/" if base else "", NEIGHBOURS)).fetchall()
    if not rows:
        return None, 0
    folder, n = collections.Counter(r[0].rsplit("/", 1)[0] for r in rows).most_common(1)[0]
    return (folder if n >= need else None), n


def where(conn: sqlite3.Connection, iid: int, answer: dict, text: str | None) -> tuple[str, str, str]:
    """(folder, filed_by, how) for a read document: a rule, the layout's template, the nearest
    documents, or the unsorted folder. A scan has no text layer, so its reading (title, counterparty,
    summary) stands in for it."""
    rule = rule_for(conn, answer.get("counterparty"), answer.get("person"))
    unsorted = layout.unsorted(conn)
    planned = None if rule else layout.target(conn, answer, iid)
    said = " ".join(str(answer.get(k) or "") for k in ("counterparty", "title", "summary"))
    # A young folder a person described (notes.py) before the nearest documents: they are all
    # elsewhere, which is why it was made.
    young = None if rule or planned else notes.place(conn, said + " " + (text or ""))
    near, votes = (None, 0) if rule or planned or young else near_folder(conn, iid, text or said, unsorted)
    folder, by = filing.place(answer, rule["folder"] if rule else None, young or near, unsorted, planned)
    how = ("rule" if rule else "layout" if planned else "described folder" if young
           else f"{by}, {votes} of {NEIGHBOURS} near")
    return folder, by, how


def file_item(conn: sqlite3.Connection, root: Path, data_dir: Path, iid: int, answer: dict,
              model: str | None, text: str | None) -> sqlite3.Row:
    """Put a read item into the tree, where `where` says."""
    r = item(conn, iid)
    folder, by, how = where(conn, iid, answer, text)
    rule = rule_for(conn, answer.get("counterparty"), answer.get("person")) if by == "rule" else None
    ext = tree.EXT.get(r["mime"]) or (r["filename"].rsplit(".", 1)[-1].lower() if "." in r["filename"] else "bin")
    name = filing.name(answer.get("date"), answer.get("counterparty"), answer.get("title"),
                       answer.get("person"), ext, r["filename"])
    data = (inbox_dir(data_dir) / r["sha256"]).read_bytes()
    rel = tree.put(root, folder, name, data)
    now = int(time.time())
    with tx(conn):
        conn.execute(
            "UPDATE item SET path = ?, mtime = ?, state = 'filed', error = NULL, filed_at = ?, kind = ?, title = ?, "
            "counterparty = ?, doc_date = ?, person = ?, summary = ?, language = ?, confidence = ?, model = ?, "
            "filed_by = ?, text = ? WHERE id = ?",
            (rel, int(tree.resolve(root, rel).stat().st_mtime), now, answer.get("kind"), answer.get("title"),
             answer.get("counterparty"), answer.get("date"), answer.get("person"), answer.get("summary"),
             answer.get("language"), answer.get("confidence"), model, by, (text or "")[:TEXT_MAX], iid))
        if rule:
            conn.execute("UPDATE rule SET hits = hits + 1, last_hit = ? WHERE id = ?", (now, rule["id"]))
        _history(conn, iid, "auto", "filed", f"{rel} ({how})")
        row = item(conn, iid)
        _index(conn, row)
    if not conn.execute("SELECT 1 FROM item WHERE sha256 = ? AND state IN ('waiting', 'reading', 'failed')",
                        (r["sha256"],)).fetchone():
        (inbox_dir(data_dir) / r["sha256"]).unlink(missing_ok=True)
    return row


def fail(conn: sqlite3.Connection, iid: int, reason: str) -> None:
    with tx(conn):
        conn.execute("UPDATE item SET state = 'failed', error = ? WHERE id = ?", (reason[:300], iid))
        _history(conn, iid, "auto", "failed", reason[:300])


def move(conn: sqlite3.Connection, root: Path, sub: str, iid: int, folder: str) -> dict:
    """A person moves one item. That is the correction: an example, and with the one before it for the
    same sender and person in the same folder, a rule (learn)."""
    r = item(conn, iid)
    if r["state"] != "filed" or not r["path"]:
        raise errors.Conflict(key="err.move_filed")
    folder = "/".join(filing.clean(p) for p in folder.strip("/").split("/") if p.strip())
    try:
        tree.resolve(root, folder)
    except tree.Unsafe:
        raise errors.Invalid(key="err.not_archive_folder")
    if not folder:
        raise errors.Invalid(key="err.folder_needed")
    rel = tree.move(root, r["path"], folder, r["path"].rsplit("/", 1)[-1])
    now = int(time.time())
    with tx(conn):
        conn.execute("UPDATE item SET path = ?, filed_by = 'person' WHERE id = ?", (rel, iid))
        _history(conn, iid, sub, "moved", f"{r['path']} → {rel}")
        example(conn, iid, folder, "app", sub)
        made = learn(conn, iid, sub)
        _upsert_folder(conn, folder)
        row = item(conn, iid)
        _index(conn, row)
    return {**item_json(conn, row), "rule": bool(made)}


def rename(conn: sqlite3.Connection, root: Path, sub: str, iid: int, filename: str) -> dict:
    r = item(conn, iid)
    if r["state"] != "filed" or not r["path"]:
        raise errors.Conflict(key="err.rename_filed")
    old_ext = r["path"].rsplit(".", 1)[-1] if "." in r["path"].rsplit("/", 1)[-1] else ""
    new = filing.clean(filename)
    if not new:
        raise errors.Invalid(key="err.name_needed")
    if old_ext and not new.lower().endswith("." + old_ext.lower()):
        new += "." + old_ext
    folder = r["path"].rsplit("/", 1)[0] if "/" in r["path"] else ""
    rel = tree.move(root, r["path"], folder, new)
    with tx(conn):
        conn.execute("UPDATE item SET path = ? WHERE id = ?", (rel, iid))
        _history(conn, iid, sub, "renamed", f"{r['path']} → {rel}")
        row = item(conn, iid)
        _index(conn, row)
    return item_json(conn, row)


def _upsert_folder(conn, path: str) -> None:
    parts = path.split("/")
    for i in range(1, len(parts) + 1):
        conn.execute("INSERT OR IGNORE INTO folder (path, depth, files, words, seen) VALUES (?, ?, 0, '', ?)",
                     ("/".join(parts[:i]), i, int(time.time())))


# --- rules -----------------------------------------------------------------------------------

def rules(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM rule ORDER BY active DESC, hits DESC, id")]


def _rule_folder(folder: str | None) -> str:
    return "/".join(filing.clean(p) for p in (folder or "").strip("/").split("/") if p.strip())


def rule_add(conn: sqlite3.Connection, sub: str, counterparty: str, folder: str) -> dict:
    k = filing.key(counterparty)
    folder = _rule_folder(folder)
    if not k or not folder:
        raise errors.Invalid(key="err.rule_need")
    with tx(conn):
        conn.execute("INSERT INTO rule (key, counterparty, folder, source, active, hits, created_by, created_at) "
                     "VALUES (?, ?, ?, 'manual', 1, 0, ?, ?) ON CONFLICT(key, person) DO UPDATE SET "
                     "folder = excluded.folder, source = 'manual', active = 1",
                     (k, filing.clean(counterparty), folder, sub, int(time.time())))
    return dict(conn.execute("SELECT * FROM rule WHERE key = ? AND person = ''", (k,)).fetchone())


def rule_set(conn: sqlite3.Connection, rid: int, active: bool | None, folder: str | None = None) -> dict:
    """A person pauses or uses a rule, or names another folder; None leaves a value as it is. A folder a
    person names makes the rule theirs, so learning does not move it back."""
    if folder is not None and not (folder := _rule_folder(folder)):
        raise errors.Invalid(key="err.folder_needed")
    with tx(conn):
        if not conn.execute(
                "UPDATE rule SET active = COALESCE(?, active), source = CASE WHEN folder != COALESCE(?, folder) "
                "THEN 'manual' ELSE source END, folder = COALESCE(?, folder) WHERE id = ?",
                (None if active is None else int(active), folder, folder, rid)).rowcount:
            raise errors.NotFound()
    return dict(conn.execute("SELECT * FROM rule WHERE id = ?", (rid,)).fetchone())


def rule_delete(conn: sqlite3.Connection, rid: int) -> None:
    with tx(conn):
        if not conn.execute("DELETE FROM rule WHERE id = ?", (rid,)).rowcount:
            raise errors.NotFound()


# --- the tree --------------------------------------------------------------------------------

def scan(conn: sqlite3.Connection, root: Path) -> dict:
    """Bring the record in line with the tree (docs/architecture.md, "Learning"): a known path whose
    size and mtime are unchanged is skipped; a moved file is found by its sha256; a new one is
    indexed as `existing`, unless it is bytes the record already read and lost track of (a `gone` row
    with the same sha256): that row comes back with its reading; a file no longer there is `gone`.

    The watcher (docs/architecture.md, "Learning"): a file moved to another folder of the
    layout by hand (on a synced device) is a person's placement, `filed_by` person and an example;
    a file a person put into a layout folder after the first scan is read where it lies
    (`read_here`, worker.read_here_one). The first scan learns the tree and takes nothing as a
    person's. A move inside the old tree or into the unsorted folder teaches nothing."""
    t0 = time.monotonic()
    root.mkdir(parents=True, exist_ok=True)
    areas = layout.sync(conn, root)   # a layout folder renamed by hand: its paths follow before the walk
    found, files = tree.walk(root)
    now = int(time.time())
    by_path = {r["path"]: r for r in conn.execute("SELECT * FROM item WHERE state = 'filed' AND path IS NOT NULL")}
    seen, new = set(), []
    for rel, size, mtime in files:
        r = by_path.get(rel)
        seen.add(rel)
        if r and r["size"] == size and r["mtime"] == mtime:
            continue
        try:
            sha = tree.sha256_file(tree.resolve(root, rel))
        except (OSError, tree.Unsafe):
            continue
        new.append((rel, size, mtime, sha, r))
    missing = {p: r for p, r in by_path.items() if p not in seen}
    last = conn.execute("SELECT at FROM scan WHERE id = 1").fetchone()
    watching = bool(last and last["at"])
    added = moved = gone = placed = back = 0
    with tx(conn):
        for rel, size, mtime, sha, r in new:
            if r:   # same path, other bytes: the file was replaced in place
                conn.execute("UPDATE item SET sha256 = ?, size = ?, mtime = ? WHERE id = ?", (sha, size, mtime, r["id"]))
                continue
            was = next((m for p, m in missing.items() if m["sha256"] == sha), None)
            if was:
                del missing[was["path"]]
                conn.execute("UPDATE item SET path = ?, mtime = ?, size = ? WHERE id = ?", (rel, mtime, size, was["id"]))
                _history(conn, was["id"], "tree", "moved", f"{was['path']} → {rel}")
                if _folder_of(rel) != _folder_of(was["path"]) and notes.eligible(conn, _folder_of(rel)):
                    conn.execute("UPDATE item SET filed_by = 'person' WHERE id = ?", (was["id"],))
                    example(conn, was["id"], _folder_of(rel), "moved", "tree")
                    learn(conn, was["id"], "tree")
                    placed += 1
                _index(conn, item(conn, was["id"]))
                moved += 1
                continue
            name = rel.rsplit("/", 1)[-1]
            lost = conn.execute("SELECT id FROM item WHERE state = 'gone' AND sha256 = ? "
                                "ORDER BY kind IS NOT NULL DESC, id DESC LIMIT 1", (sha,)).fetchone()
            if lost:   # found again where it never was: its reading stays, and teaches nothing
                conn.execute("UPDATE item SET path = ?, filename = ?, size = ?, mtime = ?, state = 'filed' "
                             "WHERE id = ?", (rel, name, size, mtime, lost["id"]))
                _history(conn, lost["id"], "tree", "back", rel)
                _index(conn, item(conn, lost["id"]))
                back += 1
                continue
            here = watching and "/" in rel and notes.eligible(conn, _folder_of(rel))
            cur = conn.execute(
                "INSERT INTO item (sha256, path, filename, mime, size, mtime, state, via, added_by, added_at, "
                "filed_at, filed_by, title, doc_date, read_here) VALUES (?, ?, ?, ?, ?, ?, 'filed', 'existing', "
                "'tree', ?, ?, ?, ?, ?, ?)",
                (sha, rel, name, tree.mime_of(name), size, mtime, now, now, "person" if here else "tree",
                 _title_of(name), _date_of(name), int(here)))
            placed += here
            _index(conn, item(conn, cur.lastrowid))
            added += 1
        for p, r in missing.items():
            conn.execute("UPDATE item SET state = 'gone' WHERE id = ?", (r["id"],))
            _history(conn, r["id"], "tree", "gone", p)
            conn.execute("DELETE FROM item_fts WHERE rowid = ?", (r["id"],))
            gone += 1
        before = {p for (p,) in conn.execute("SELECT path FROM folder")}
        conn.execute("DELETE FROM folder")
        notes.found(conn, before, [f["path"] for f in found])
        for f in found:
            conn.execute("INSERT INTO folder (path, depth, files, words, seen) VALUES (?, ?, ?, ?, ?)",
                         (f["path"], f["depth"], f["files"], f["words"], now))
        took = round(time.monotonic() - t0, 3)
        conn.execute("INSERT INTO scan (id, at, took, files, error) VALUES (1, ?, ?, ?, NULL) ON CONFLICT(id) DO "
                     "UPDATE SET at = excluded.at, took = excluded.took, files = excluded.files, error = NULL",
                     (now, took, len(files)))
    return {"files": len(files), "folders": len(found), "added": added, "moved": moved, "gone": gone,
            "back": back, "by_person": placed, "took": took,
            "areas_renamed": areas.get("renamed", 0)}


_DATE = re.compile(r"^(\d{4})[-_.](\d{2})[-_.](\d{2})")


def _date_of(name: str) -> str | None:
    m = _DATE.match(name)
    return filing.date(f"{m[1]}-{m[2]}-{m[3]}") if m else None


def _title_of(name: str) -> str:
    stem = name.rsplit(".", 1)[0]
    return _DATE.sub("", stem).strip(" -_") or stem


def index_text_one(conn: sqlite3.Connection, root: Path, read_text) -> int | None:
    """Give one found PDF its text layer for search (cheap, no model); its id, or None when none
    waits. `text` is '' once looked at, so a PDF without a layer is not opened again."""
    r = conn.execute("SELECT * FROM item WHERE via = 'existing' AND state = 'filed' AND text IS NULL "
                     "AND mime = 'application/pdf' ORDER BY id LIMIT 1").fetchone()
    if not r:
        return None
    try:
        text = read_text(tree.resolve(root, r["path"]).read_bytes()) or ""
    except Exception:   # an unreadable PDF is still a file in the archive
        text = ""
    with tx(conn):
        conn.execute("UPDATE item SET text = ? WHERE id = ?", (text[:TEXT_MAX], r["id"]))
        _index(conn, item(conn, r["id"]))
    return r["id"]


def restore_readings(conn: sqlite3.Connection) -> int:
    """Give a filed item with no reading the reading of a `gone` row of the same bytes (a file the
    tree lost track of and found again before `scan` brought the row back). Once at start, and
    idempotent: an item that has its `kind` is not touched, the `gone` row stays as it is. The
    vector goes, so the next embedding carries the kind, counterparty and summary. Returns how many."""
    n = 0
    with tx(conn):
        for r in conn.execute("SELECT id, sha256 FROM item WHERE state = 'filed' AND kind IS NULL "
                              "ORDER BY id").fetchall():
            old = conn.execute("SELECT * FROM item WHERE state = 'gone' AND kind IS NOT NULL AND sha256 = ? "
                               "ORDER BY id DESC LIMIT 1", (r["sha256"],)).fetchone()
            if not old:
                continue
            conn.execute(
                "UPDATE item SET kind = ?, title = ?, counterparty = ?, doc_date = ?, person = ?, summary = ?, "
                "language = ?, confidence = ?, model = ?, text = CASE WHEN COALESCE(text, '') = '' THEN ? "
                "ELSE text END WHERE id = ?",
                (old["kind"], old["title"], old["counterparty"], old["doc_date"], old["person"], old["summary"],
                 old["language"], old["confidence"], old["model"], old["text"], r["id"]))
            conn.execute("DELETE FROM vector WHERE item_id = ?", (r["id"],))
            _history(conn, r["id"], "auto", "reading restored", f"from item {old['id']}")
            _index(conn, item(conn, r["id"]))
            n += 1
    return n


def read_here(conn: sqlite3.Connection, root: Path, read) -> int | None:
    """Read one file where it lies (the watcher, 0.14.0): what was read is kept; the file is neither moved
    nor renamed. `read_here = 1` is a file a person put into the layout, so its placement is an
    example; `2` is a file asked for from Read folders (menu.py), in the old tree, where the
    placement is nothing to learn from: no example, no rule. Its id, or None when none waits. `read(data, mime, filename)` is worker.read; it
    raises models.Unavailable to leave the file waiting, reader.Unreadable to give up on it."""
    r = conn.execute("SELECT * FROM item WHERE read_here IN (1, 2) AND state = 'filed' ORDER BY id LIMIT 1").fetchone()
    if not r:
        return None
    try:
        answer, model, text = read(tree.resolve(root, r["path"]).read_bytes(), r["mime"], r["filename"])
    except (OSError, tree.Unsafe, reader.Unreadable) as e:
        with tx(conn):
            conn.execute("UPDATE item SET read_here = 0 WHERE id = ?", (r["id"],))
            _history(conn, r["id"], "auto", "not read", str(e)[:300])
        return r["id"]
    with tx(conn):
        conn.execute(
            "UPDATE item SET read_here = 0, kind = ?, title = COALESCE(?, title), counterparty = ?, "
            "doc_date = COALESCE(?, doc_date), person = ?, summary = ?, language = ?, confidence = ?, model = ?, "
            "text = ? WHERE id = ?",
            (answer.get("kind"), answer.get("title"), answer.get("counterparty"), answer.get("date"),
             answer.get("person"), answer.get("summary"), answer.get("language"), answer.get("confidence"), model,
             (text or "")[:TEXT_MAX], r["id"]))
        if r["read_here"] == 1:
            example(conn, r["id"], _folder_of(r["path"]), "added", "tree")
            learn(conn, r["id"], "tree")
            _history(conn, r["id"], "auto", "read", f"where a person put it: {_folder_of(r['path'])}")
        else:
            _history(conn, r["id"], "auto", "read on request", _folder_of(r["path"]))
        conn.execute("DELETE FROM vector WHERE item_id = ?", (r["id"],))   # embedded again, now with its reading
        _index(conn, item(conn, r["id"]))
    return r["id"]


def folder_id(path: str) -> str:
    """A folder's id in the menu: a short hash of its path, stable while the path is."""
    return hashlib.sha256(path.encode()).hexdigest()[:12]


def archive_tree(conn: sqlite3.Connection) -> tuple[list[dict], list[dict]]:
    """Read folders' tree: every folder holding filed files (path, files, unread, queued, counting
    everything beneath) and every filed file (path, kind, queued), each sorted by path."""
    folders: dict[str, dict] = {}
    files = []
    for r in conn.execute("SELECT path, kind, read_here FROM item WHERE state = 'filed' ORDER BY path"):
        files.append({"path": r["path"], "kind": r["kind"], "queued": r["read_here"] == 2})
        parts = r["path"].split("/")[:-1]
        for d in ("/".join(parts[:n]) for n in range(1, len(parts) + 1)):
            f = folders.setdefault(d, {"path": d, "files": 0, "unread": 0, "queued": 0})
            f["files"] += 1
            f["unread"] += r["kind"] is None
            f["queued"] += r["read_here"] == 2
    return [f for _, f in sorted(folders.items())], files


def read_paths(conn: sqlite3.Connection, paths: list[str]) -> tuple[int, int]:
    """Queue what each tick of Read folders' tree names: a folder's own files (contract 2.17: its sub
    folders are ticks of their own), or one file. Read or not: a file read before is read again, its
    reading replaced. (ticks, files); a path that is no folder or file of the tree is Invalid, and
    nothing is queued."""
    folders, files = archive_tree(conn)
    dirs, docs = {f["path"] for f in folders}, {f["path"] for f in files}
    chosen = list(dict.fromkeys(paths))
    if not chosen or any(p not in dirs and p not in docs for p in chosen):
        raise errors.Invalid(key="err.not_archive_folder")
    n = 0
    with tx(conn):
        before = _queue_left(conn)
        for p in chosen:
            if p in docs:
                n += conn.execute("UPDATE item SET read_here = 2 WHERE state = 'filed' AND read_here = 0 AND path = ?",
                                  (p,)).rowcount
            else:
                n += conn.execute("UPDATE item SET read_here = 2 WHERE state = 'filed' AND read_here = 0 "
                                  "AND path LIKE ? ESCAPE '\\' AND path NOT LIKE ? ESCAPE '\\'",
                                  (_esc(p) + "/%", _esc(p) + "/%/%")).rowcount
        _batch(conn, before, n)
    return len(chosen), n


def read_unread(conn: sqlite3.Connection) -> int:
    """Read all: every filed file nobody has read, queued to be read where it lies."""
    with tx(conn):
        before = _queue_left(conn)
        n = conn.execute("UPDATE item SET read_here = 2 WHERE state = 'filed' AND kind IS NULL AND read_here = 0").rowcount
        _batch(conn, before, n)
        return n


def stop_reading(conn: sqlite3.Connection) -> int:
    """Stop all: every file queued from Read folders back off the queue, read before or not."""
    with tx(conn):
        _batch(conn, 0, 0)
        return conn.execute("UPDATE item SET read_here = 0 WHERE state = 'filed' AND read_here = 2").rowcount


def _queue_left(conn: sqlite3.Connection) -> int:
    return conn.execute("SELECT COUNT(*) FROM item WHERE state = 'filed' AND read_here = 2").fetchone()[0]


def _batch(conn: sqlite3.Connection, before: int, added: int) -> None:
    """The Read folders batch the work strip counts against: what is queued now joins the batch still
    being read, or starts a new one when the queue was empty."""
    r = conn.execute("SELECT total FROM read_batch WHERE id = 1").fetchone()
    total = (r["total"] if r and before else 0) + added
    conn.execute("INSERT INTO read_batch (id, total) VALUES (1, ?) "
                 "ON CONFLICT(id) DO UPDATE SET total = excluded.total", (total,))


def browse(conn: sqlite3.Connection, root: Path, path: str) -> dict:
    """One folder of the tree: its subfolders with their file counts, and its files' items."""
    path = path.strip("/")
    try:
        d = tree.resolve(root, path)
    except tree.Unsafe:
        raise errors.Invalid(key="err.not_archive_folder")
    if not d.is_dir():
        raise errors.NotFound()
    prefix = path + "/" if path else ""
    depth = path.count("/") + 2 if path else 1
    subs = [{"path": r["path"], "name": r["path"].rsplit("/", 1)[-1], "files": r["files"],
             "total": _under(conn, r["path"])}
            for r in conn.execute("SELECT * FROM folder WHERE depth = ? AND path LIKE ? ESCAPE '\\' ORDER BY path",
                                  (depth, _esc(prefix) + "%"))]
    items = [item_json(conn, r) for r in conn.execute(
        "SELECT * FROM item WHERE state = 'filed' AND path LIKE ? ESCAPE '\\' AND path NOT LIKE ? ESCAPE '\\' "
        "ORDER BY path", (_esc(prefix) + "%", _esc(prefix) + "%/%"))]
    return {"path": path, "folders": subs, "items": items}


def _under(conn: sqlite3.Connection, path: str) -> int:
    """How many files a folder and the folders in it hold."""
    return conn.execute("SELECT COALESCE(SUM(files), 0) FROM folder WHERE path = ? OR path LIKE ? ESCAPE '\\'",
                        (path, _esc(path) + "/%")).fetchone()[0]


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# --- lists and search -------------------------------------------------------------------------

def _fts(q: str) -> str:
    """A person's words as an FTS5 query: every word must match, as a prefix. A number typed in one
    piece also finds it printed in blocks of four, and one typed in blocks finds it in one piece:
    an IBAN or account number is printed either way, and the text index splits at the spaces."""
    terms = [t for t in re.findall(r"\w+", q, re.UNICODE)]
    words = " ".join(f'"{t}"*' for t in terms)
    joined = "".join(terms)
    if len(joined) < 8 or not re.search(r"\d", joined) or not joined.isalnum():
        return words
    if len(terms) > 1:
        return f'({words}) OR "{joined}"*'
    blocks = " ".join(f'"{joined[i:i + 4]}"' for i in range(0, len(joined), 4))
    return f'{words} OR ({blocks})'


def items(conn: sqlite3.Connection, q: str = "", kind: str | None = None, via: str | None = None,
          state: str | None = None, before: int | None = None, limit: int = 100) -> list[dict]:
    return [item_json(conn, r) for r in item_rows(conn, q, kind, via, state, before, limit)]


def item_rows(conn: sqlite3.Connection, q: str = "", kind: str | None = None, via: str | None = None,
              state: str | None = None, before: int | None = None, limit: int = 100) -> list[sqlite3.Row]:
    sql, args = "SELECT i.* FROM item i", []
    where = ["i.state != 'gone'"] if state != "gone" else []
    # an old file already copied into the layout is listed once, as its copy
    where.append("NOT EXISTS (SELECT 1 FROM migration m WHERE m.item_id = i.id AND m.state IN ('copied', 'duplicate', 'kept'))")
    if q and _fts(q):
        sql += " JOIN item_fts f ON f.rowid = i.id"
        where.append("item_fts MATCH ?")
        args.append(_fts(q))
    for col, v in (("kind", kind), ("via", via), ("state", state)):
        if v:
            where.append(f"i.{col} = ?")
            args.append(v)
    if before:
        where.append("i.id < ?")
        args.append(before)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY i.id DESC LIMIT ?"
    args.append(max(1, min(limit, 500)))
    return conn.execute(sql, args).fetchall()


def search(conn: sqlite3.Connection, q: str, limit: int) -> list[dict]:
    """spec.md §11 `search`: matches only, never a guess."""
    return [{"from": {"app": mount.NAME, "uri": i["uri"], "label": i["label"]},
             "snippet": (i["path"] or i["filename"])[:120]} for i in items(conn, q, limit=limit)]


# --- the pages' lists -------------------------------------------------------------------------

# an old file already copied into the layout is listed once, as its copy (item_rows)
_ONCE = "NOT EXISTS (SELECT 1 FROM migration m WHERE m.item_id = i.id AND m.state IN ('copied', 'duplicate', 'kept'))"
# what a person has to say something about: a document that could not be read, or found no folder
_ASKS = "(i.state = 'failed' OR (i.state = 'filed' AND i.filed_by = 'unsorted'))"


def seen(conn: sqlite3.Connection, col: str) -> list[str]:
    """The persons, or the kinds, the archive's documents have."""
    assert col in ("person", "kind")
    return [r[0] for r in conn.execute(f"SELECT DISTINCT {col} FROM item WHERE state = 'filed' AND {col} IS NOT NULL AND {col} != '' ORDER BY {col}")]


def filed(conn: sqlite3.Connection) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM item i WHERE i.state = 'filed' AND {_ONCE}").fetchone()[0]


def newest(conn: sqlite3.Connection, person: str | None, kind: str | None, by_date: bool, before: int, limit: int) -> list[dict]:
    """The latest arrivals, or by the date on the document. `before`: the last id seen, or by date how many were seen."""
    where, args = ["i.state != 'gone'", _ONCE], []
    for col, v in (("person", person), ("kind", kind)):
        if v:
            where.append(f"i.{col} = ?")
            args.append(v)
    if before and not by_date:
        where.append("i.id < ?")
        args.append(before)
    order = "COALESCE(i.doc_date, '') DESC, i.id DESC" if by_date else "i.id DESC"
    return [item_json(conn, r) for r in conn.execute(
        f"SELECT i.* FROM item i WHERE {' AND '.join(where)} ORDER BY {order} LIMIT ? OFFSET ?", (*args, limit, before if by_date else 0))]


def review_count(conn: sqlite3.Connection) -> int:
    return conn.execute(f"SELECT COUNT(*) FROM item i WHERE {_ASKS} AND {_ONCE}").fetchone()[0] + len(notes.waiting(conn))


REVIEW_VOTES = 2   # of NEIGHBOURS: fewer than filing asks for (VOTES), because here a person says yes


def review(conn: sqlite3.Connection, limit: int) -> list[dict]:
    """The documents that wait for an answer, newest first, each with the folder its likeliest neighbours are in."""
    out = []
    for r in conn.execute(f"SELECT i.* FROM item i WHERE {_ASKS} AND {_ONCE} ORDER BY i.id DESC LIMIT ?", (limit,)).fetchall():
        out.append(item_json(conn, r) | {"near": likeliest(conn, r)})
    return out


def likeliest(conn: sqlite3.Connection, r: sqlite3.Row) -> str | None:
    """The folder of the documents most like this one, for a person to say yes to; None for an unread one."""
    said = " ".join(str(r[k] or "") for k in ("counterparty", "title", "summary"))
    return near_folder(conn, r["id"], r["text"] or said, layout.unsorted(conn), REVIEW_VOTES)[0] if r["state"] == "filed" else None


def find(conn: sqlite3.Connection, q: str, limit: int = 40) -> tuple[list[dict], list[dict], list[dict]]:
    """(folders by name, documents by name, sender or summary, documents by a word in their text), each at most
    `limit`; a document is in one list only."""
    words = [w.casefold() for w in q.split()]
    folders_ = [{"path": f["path"], "name": f["path"].replace("/", " / "), "total": _under(conn, f["path"])} for f in folders(conn)
                if words and all(w in f["path"].rsplit("/", 1)[-1].casefold() for w in words)][:limit]
    fts = _fts(q)
    if not fts:
        return folders_, [], []
    ask = ("SELECT i.*, snippet(item_fts, 5, '', '', ' … ', 14) AS snippet FROM item_fts JOIN item i ON i.id = item_fts.rowid "
           f"WHERE item_fts MATCH ? AND i.state != 'gone' AND {_ONCE} ORDER BY i.id DESC LIMIT ?")
    names = [item_json(conn, r) for r in conn.execute(ask, (f"{{filename path title counterparty summary}} : ({fts})", limit))]
    had = {i["id"] for i in names}
    texts = [item_json(conn, r) | {"snippet": " ".join((r["snippet"] or "").split())} for r in conn.execute(ask, (fts, limit + len(had))) if r["id"] not in had]
    return folders_, names, texts[:limit]


def resolve(conn: sqlite3.Connection, value: str) -> dict:
    if m := re.fullmatch(rf"hm://{re.escape(mount.NAME)}/rule/([0-9]{{1,18}})", value or ""):
        rule = conn.execute("SELECT counterparty FROM rule WHERE id = ?", (int(m[1]),)).fetchone()
        if rule is None:
            raise errors.NotFound()
        return {"uri": value, "label": rule["counterparty"], "url": "rules", "kind": "rule"}
    r = item(conn, parse_uri(value))
    return {"uri": value, "label": label(r), "url": f"items/{r['id']}", "kind": "item"}


def badge(conn: sqlite3.Connection) -> list[str]:
    """spec.md §11 `badge`: only what a person has to act on, a document that could not be read and a
    new folder's description to accept (notes.py). Filing needs nobody (docs/architecture.md, "Quality rules")."""
    return ([f"failed:{r[0]}" for r in conn.execute("SELECT id FROM item WHERE state = 'failed' ORDER BY id LIMIT 5000")]
            + [f"folder:{n['path']}" for n in notes.waiting(conn)])


def work(conn: sqlite3.Connection, t) -> list[dict]:
    """The work strip: the intake being read (from the oldest item waiting or being read to the newest) and
    the Read folders queue (against its batch, `_batch`), each a bar while it has anything left. Both
    feed routing, so each bar links to HMC's Routing page."""
    out = []
    m, done, total = conn.execute(
        "SELECT m, SUM(state NOT IN ('waiting', 'reading')), COUNT(*) FROM item, "
        "(SELECT MIN(id) AS m FROM item WHERE state IN ('waiting', 'reading')) WHERE m IS NOT NULL AND id >= m").fetchone()
    if m is not None:
        out.append({"label": t("work.reading"), "done": done, "total": total, "href": ROUTING})
    if left := _queue_left(conn):
        r = conn.execute("SELECT total FROM read_batch WHERE id = 1").fetchone()
        batch = max(r["total"] if r else 0, left)
        out.append({"label": t("work.folders"), "done": batch - left, "total": batch, "href": ROUTING})
    return out


ROUTING = "/_hmc/routing/activity"   # HMC's Activity view; HMC's own prefix, the one root-relative path a mounted app may use


def overview(conn: sqlite3.Connection) -> dict:
    counts = {r[0]: r[1] for r in conn.execute("SELECT state, COUNT(*) FROM item GROUP BY state")}
    s = conn.execute("SELECT * FROM scan WHERE id = 1").fetchone()
    return {"items": counts, "folders": conn.execute("SELECT COUNT(*) FROM folder").fetchone()[0],
            "rules": conn.execute("SELECT COUNT(*) FROM rule WHERE active = 1").fetchone()[0],
            "scan": dict(s) if s else None}


EVENT_HOLD = 1800   # s an `added` event waits for its document's routing vector at most


def _held(conn, e, model: str) -> bool:
    """HMC scores an `added` event as it arrives. A document still waiting to be read, or read and not yet
    embedded, has no vector, so classify would answer `no_vectors` and HMC would skip it for good: the event
    waits until the vector exists. Bounded, so a sick embedder delays the feed and never stops it."""
    if e["type"] != "added" or time.time() - e["at"] > EVENT_HOLD:
        return False
    r = conn.execute("SELECT state, (SELECT 1 FROM vector WHERE item_id = item.id AND model = ?) AS v "
                     "FROM item WHERE id = ?", (model, int(e["uri"].rsplit("/", 1)[1]))).fetchone()
    return bool(r) and (r["state"] in ("waiting", "reading") or (r["state"] == "filed" and not r["v"]))


def events(conn: sqlite3.Connection, after: str | None, limit: int, embed_model: str | None = None) -> dict:
    """spec.md §11 `events`. The cursor is the last id; every event is kept (a household's
    uploads are few), so no cursor is ever too old. With `embed_model` (routing on) the feed stops
    at the first `added` event whose document has no vector yet: order is kept, nothing is skipped."""
    if after is None or after == "":
        start = 0
    elif after.isdigit():
        start = int(after)
        top = conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
        if start > top:
            raise errors.Invalid("a cursor this app never issued")
    else:
        raise errors.Invalid("a cursor this app never issued")
    rows = conn.execute("SELECT * FROM events WHERE id > ? ORDER BY id LIMIT ?",
                        (start, max(1, min(limit, 1000)))).fetchall()
    if embed_model:
        for k, e in enumerate(rows):
            if _held(conn, e, embed_model):
                rows = rows[:k]
                break
    out = []
    for r in rows:
        ev = {"id": str(r["id"]), "at": r["at"], "type": r["type"], "sha256": r["sha256"],
              "from": {"app": mount.NAME, "uri": r["uri"], "label": r["label"]},
              "person": r["person"], "via": r["via"]}
        if r["type"] == "added":   # spec.md §11 (2.4): the kind HMC's kind rules route by; a removal has none
            k = conn.execute("SELECT kind FROM item WHERE id = ?", (int(r["uri"].rsplit("/", 1)[1]),)).fetchone()
            if k and k["kind"] in settings.KINDS:
                ev["kind"] = k["kind"]
        out.append(ev)
    return {"events": out, "cursor": str(rows[-1]["id"] if rows else start)}


def kind_items(conn: sqlite3.Connection, kind: str, after: int, limit: int) -> dict:
    """spec.md §11 `kinds`, one kind: the filed items now of that kind, in id order, so HMC can copy
    the existing ones when a kind rule goes live. `next` is the last id when more remain."""
    rows = conn.execute("SELECT * FROM item WHERE state = 'filed' AND kind = ? AND id > ? ORDER BY id LIMIT ?",
                        (kind, after, limit + 1)).fetchall()
    more = len(rows) > limit
    rows = rows[:limit]
    return {"items": [{"from": {"app": mount.NAME, "uri": uri(r["id"]), "label": label(r)}, "sha256": r["sha256"]}
                      for r in rows],
            "next": str(rows[-1]["id"]) if more else None}
