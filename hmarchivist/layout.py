"""The folder layout (docs/architecture.md, "Layout and migration"): a fixed set of top folders, each kind of
document filed into one of them by a path template, so a fresh archive is structured from the first
document and never has to be learned.

The folders are the configuration. Each top folder of the layout carries a marker file naming its
area, so a folder renamed on a phone or a laptop is found again under its new name at the next look,
and the rules, the items and the templates follow it. A top folder someone creates is marked as a new
area at that look; documents reach it by a rule or by the nearest documents, and a kind can be
pointed at it on the Rules page.
"""
from __future__ import annotations

import os
import re
import shutil
import sqlite3
import time
from pathlib import Path

from . import errors, filing, settings, tree
from .db import tx

MARK = ".hmarchivist-area"   # a dot file: tree.walk never lists it, sync carries it along with the folder

# (area id, folder name). English by default; renaming a folder is how a household changes it.
# Learned from the household's own tree ("learn from current docs structure
# and make the default new structure fitting the purpose, with for example Auto, Apartment in
# focus"): it is kept by what a paper is about, the flat, the car, the contracts, the bank, the
# state, and not by kind of paper. Counted 2026-12-07 on the live tree, names not recorded: about
# 500 files in contracts, 430 government, 400 bank, 400 tax, 230 utilities, 140 the flat, 120
# travel; the rest under each person's own folder. The first version (0.08.0) had Housing,
# no Auto, no Contracts and no Investments.
AREAS = (("apartment", "Apartment"), ("auto", "Auto"), ("contracts", "Contracts"), ("bank", "Bank"),
         ("investments", "Investments"), ("taxes", "Taxes"), ("authorities", "Authorities"),
         ("ids", "IDs"), ("insurance", "Insurance"), ("health", "Health"), ("children", "Children"),
         ("work", "Work"), ("purchases", "Purchases"), ("travel", "Travel"), ("manuals", "Manuals"))
# kind -> (area id, sub path). {sender}, {person} and {year} are the document's; a kind not here
# (letter, other) and a template whose sender or person is unknown go to the unsorted folder.
PLACES = {
    "housing": ("apartment", "{sender}"),
    "utility": ("apartment", "Utilities/{sender}/{year}"),
    "vehicle": ("auto", "{sender}"),
    "contract": ("contracts", "{sender}"),
    "statement": ("bank", "{sender}/{year}"),
    "tax": ("taxes", "{year}"),
    "payslip": ("work", "{person}/{sender}"),
    "employment": ("work", "{person}/{sender}"),
    "authority": ("authorities", "{sender}"),
    "id": ("ids", "{person}"),
    "insurance": ("insurance", "{sender}"),
    "medical": ("health", "{person}"),
    "kita": ("children", "{person}/Kita"),
    "school": ("children", "{person}/School/{year}"),
    "schedule": ("children", "{person}/School/{year}"),
    "invoice": ("purchases", "{year}"),
    "receipt": ("purchases", "{year}"),
    "booking": ("travel", "{year}"),
    "manual": ("manuals", ""),
}
FIELDS = ("sender", "person", "year")
_FIELD = re.compile(r"\{([a-z]+)\}")
_ID = re.compile(r"[^a-z0-9]+")


def root(conn: sqlite3.Connection) -> str | None:
    """The layout's folder relative to the archive ('' is the archive itself), or None: no layout."""
    r = conn.execute("SELECT root FROM layout WHERE id = 1").fetchone()
    return r["root"] if r else None


def inside(rel: str, base: str) -> bool:
    return not base or rel == base or rel.startswith(base + "/")


def unsorted(conn: sqlite3.Connection) -> str:
    """The unsorted folder, inside the layout when there is one."""
    u = settings.value(settings.UNSORTED)
    base = root(conn)
    return f"{base}/{u}" if base else u


def check_sub(sub: str) -> str:
    """A template's sub path: safe parts, only the known fields."""
    sub = (sub or "").strip().strip("/")
    if not sub:
        return ""
    bad = [f for f in _FIELD.findall(sub) if f not in FIELDS]
    if bad:
        raise errors.Invalid(key="err.unknown_field", bad=bad[0], fields=", ".join("{" + f + "}" for f in FIELDS))
    parts = [p.strip() for p in sub.split("/")]
    if any(not p or p.startswith(".") or p == ".." or filing.clean(_FIELD.sub("x", p)) != _FIELD.sub("x", p)
           for p in parts):
        raise errors.Invalid(key="err.sub_path")
    if len(parts) > 3:
        raise errors.Invalid(key="err.sub_depth")
    return "/".join(parts)


def _mark(d: Path, area: str) -> None:
    (d / MARK).write_text(area + "\n", encoding="utf-8")


def _marked(d: Path) -> str | None:
    try:
        v = (d / MARK).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return v if re.fullmatch(r"[a-z0-9-]{1,40}", v) else None


def has_files(archive: Path, base: str = "") -> bool:
    """True if any visible file is in `base` of the archive (a fresh one has none)."""
    d = tree.resolve(archive, base) if base else archive
    for _, dirnames, filenames in os.walk(d):
        dirnames[:] = [n for n in dirnames if not tree.skipped(n)]
        if any(not tree.skipped(n) for n in filenames):
            return True
    return False


def create(conn: sqlite3.Connection, archive: Path, base: str,
           areas: list[tuple[str, str]] | None = None) -> dict:
    """Make the layout in `base` ('' the archive itself): the area folders with their markers and the
    default templates. The archive itself only while it holds no file; an existing tree gets its
    layout in a folder beside it and moves in by migration. `areas` (id, name) replaces the standard
    ones (a proposed layout, proposal.make); a kind's template is kept only where its area is one of them."""
    areas = list(areas or AREAS)
    if root(conn) is not None:
        raise errors.Invalid(key="err.layout_exists")
    base = "/".join(filing.clean(p) for p in (base or "").strip("/").split("/") if p.strip())
    if base.startswith("."):
        raise errors.Invalid(key="err.folder_name_bad")
    if not base and has_files(archive):
        raise errors.Invalid(key="err.archive_has_files")
    if base and (archive / base).is_dir() and has_files(archive, base):
        raise errors.Invalid(key="err.base_has_files", base=base)
    d = tree.resolve(archive, base) if base else archive
    d.mkdir(parents=True, exist_ok=True)
    with tx(conn):
        conn.execute("INSERT INTO layout (id, root, created_at) VALUES (1, ?, ?)", (base, int(time.time())))
        for aid, name in areas:
            (d / name).mkdir(exist_ok=True)
            _mark(d / name, aid)
            conn.execute("INSERT INTO area (id, path, missing) VALUES (?, ?, 0)", (aid, f"{base}/{name}" if base else name))
        ids = {aid for aid, _ in areas}
        for kind, (aid, sub) in PLACES.items():
            if aid in ids:
                conn.execute("INSERT INTO place (kind, area, sub) VALUES (?, ?, ?)", (kind, aid, sub))
    return state(conn)


def fresh(conn: sqlite3.Connection, archive: Path) -> bool:
    """A fresh install: an empty archive gets the layout in itself before the first document."""
    if root(conn) is not None or has_files(archive):
        return False
    archive.mkdir(parents=True, exist_ok=True)
    create(conn, archive, "")
    return True


def _repath(conn, old: str, new: str) -> None:
    """Everything that names a folder follows `old` → `new`: items, rules, areas, the folder list."""
    n = len(old)
    for table, col, extra in (("item", "path", " AND state != 'gone'"), ("rule", "folder", ""),
                              ("area", "path", ""), ("folder", "path", ""), ("migration", "dst", "")):
        conn.execute(f"UPDATE {table} SET {col} = ? || substr({col}, ?) WHERE ({col} = ? OR substr({col}, 1, ?) = ?)"
                     + extra, (new, n + 1, old, n + 1, old + "/"))
    from .store import _index   # store imports this module
    for r in conn.execute("SELECT * FROM item WHERE path = ? OR substr(path, 1, ?) = ?",
                          (new, len(new) + 1, new + "/")).fetchall():
        _index(conn, r)   # the index carries the path's words


def sync(conn: sqlite3.Connection, archive: Path) -> dict:
    """Find the areas again by their markers (a folder renamed by hand), mark a new top folder as a
    new area, and note an area whose folder is gone. Runs before each look at the tree, so a rename
    rewrites the paths and the look finds every file where the record says it is."""
    base = root(conn)
    if base is None:
        return {}
    d = tree.resolve(archive, base) if base else archive
    if not d.is_dir():
        return {}
    u = settings.value(settings.UNSORTED)
    areas = {r["id"]: r for r in conn.execute("SELECT * FROM area")}
    seen, renamed, added = set(), 0, 0
    with tx(conn):
        for entry in sorted(d.iterdir()):
            if not entry.is_dir() or tree.skipped(entry.name) or entry.name == u:
                continue
            rel = f"{base}/{entry.name}" if base else entry.name
            aid = _marked(entry)
            if aid in areas and aid not in seen:
                seen.add(aid)
                if areas[aid]["path"] != rel:
                    _repath(conn, areas[aid]["path"], rel)
                    renamed += 1
                conn.execute("UPDATE area SET path = ?, missing = 0 WHERE id = ?", (rel, aid))
                continue
            stem = _ID.sub("-", entry.name.lower()).strip("-")[:30] or "area"
            aid, n = stem, 1
            while aid in areas:
                n += 1
                aid = f"{stem}-{n}"
            try:
                _mark(entry, aid)
            except OSError:
                continue
            conn.execute("INSERT INTO area (id, path, missing) VALUES (?, ?, 0)", (aid, rel))
            areas[aid] = {"id": aid, "path": rel}
            seen.add(aid)
            added += 1
        for aid in set(areas) - seen:
            conn.execute("UPDATE area SET missing = 1 WHERE id = ?", (aid,))
    return {"renamed": renamed, "added": added, "missing": len(set(areas) - seen)}


def _sender_known(conn: sqlite3.Connection, folder: str, counterparty: str, iid: int | None) -> bool:
    """A sender folder is made only for a sender the archive already knows (0.15.0): its folder is
    there, or another document has the same sender. The migration's template made `Apartment/73-Bank`
    from one misread sender on a VR-Bank land charge (2026-11-28); a first sighting files into the
    area itself, where a person sees it, and the second makes the folder."""
    if conn.execute("SELECT 1 FROM folder WHERE path = ?", (folder,)).fetchone():
        return True
    return conn.execute("SELECT 1 FROM item WHERE lower(counterparty) = lower(?) AND id != ? AND state != 'gone' "
                        "LIMIT 1", (counterparty, iid or 0)).fetchone() is not None


def target(conn: sqlite3.Connection, answer: dict, iid: int | None = None) -> str | None:
    """The folder a read document files into by its kind's template, or None (no layout, no template
    for the kind, its area gone, or a field the template needs unknown). A template with {sender}
    stops at the area for a sender seen once (_sender_known); `iid` is the document itself, which
    does not count."""
    if root(conn) is None:
        return None
    r = conn.execute("SELECT p.sub, a.path FROM place p JOIN area a ON a.id = p.area "
                     "WHERE p.kind = ? AND a.missing = 0", (answer.get("kind"),)).fetchone()
    if not r:
        return None
    values = {"sender": filing.clean(answer.get("counterparty")), "person": filing.clean(answer.get("person")),
              "year": (answer.get("date") or time.strftime("%Y"))[:4]}
    sub = r["sub"]
    for f in _FIELD.findall(sub):
        if not values.get(f):
            return None
        sub = sub.replace("{" + f + "}", values[f])
    if "{sender}" in r["sub"]:
        upto = r["sub"].split("/")
        upto = upto[:next(i for i, part in enumerate(upto) if "{sender}" in part) + 1]
        sender_dir = "/".join([r["path"]] + sub.split("/")[:len(upto)])
        if not _sender_known(conn, sender_dir, answer.get("counterparty") or "", iid):
            return r["path"]
    return f"{r['path']}/{sub}" if sub else r["path"]


def set_places(conn: sqlite3.Connection, form: dict) -> None:
    """The Rules page's table: `area.<kind>` (an area id, or '' for unsorted) and `sub.<kind>`."""
    ids = {r["id"] for r in conn.execute("SELECT id FROM area")}
    rows = []
    for kind in settings.KINDS:
        aid = (form.get(f"area.{kind}") or "").strip()
        if aid and aid not in ids:
            raise errors.Invalid(key="err.named_not_layout_folder", name=kind)
        try:
            sub = check_sub(form.get(f"sub.{kind}", ""))
        except errors.Invalid as e:
            raise errors.Invalid(key="err.named_why", name=kind, why=e)
        rows.append((kind, aid or None, sub))
    with tx(conn):
        conn.execute("DELETE FROM place")
        conn.executemany("INSERT INTO place (kind, area, sub) VALUES (?, ?, ?)", [r for r in rows if r[1]])


def rename(conn: sqlite3.Connection, archive: Path, path: str, name: str) -> str:
    """Rename one folder of the archive from the app: the folder on disk and every path under it."""
    path = path.strip("/")
    name = filing.clean(name)
    if not path or not name or name.startswith("."):
        raise errors.Invalid(key="err.rename_need")
    src = tree.resolve(archive, path)
    if not src.is_dir():
        raise errors.NotFound()
    new = f"{path.rsplit('/', 1)[0]}/{name}" if "/" in path else name
    dst = tree.resolve(archive, new)
    if dst.exists():
        raise errors.Invalid(key="err.already_there", name=name)
    base = root(conn)
    if base and path == base:
        raise errors.Invalid(key="err.layout_root_rename")
    with tx(conn):
        os.rename(src, dst)
        _repath(conn, path, new)
    return new


def area_of(conn: sqlite3.Connection, path: str) -> tuple[str, str] | None:
    """(area id, the sub folder below it or '') for a folder inside an area, else None."""
    for r in conn.execute("SELECT id, path FROM area"):
        if path == r["path"] or path.startswith(r["path"] + "/"):
            return r["id"], path[len(r["path"]) + 1:]
    return None


def merge(conn: sqlite3.Connection, archive: Path, src: str, dst: str, name: str = "") -> str:
    """Merge the folder `src` into `dst` and name the result `name` ("merge
    folders by simply pulling one folder over another ... propose a name and possibility to change").
    Every file moves to the same place under `dst` (a clash gets a free name), then everything that
    names `src` follows: rules, the folder list, examples, the migration's copies and mapping, and the
    kinds filed into it when it was an area. `src` goes; `dst` is renamed last and described again,
    since what it holds changed. A file that cannot be moved puts every moved one back."""
    src, dst = src.strip("/"), dst.strip("/")
    if not removable(conn, src):
        raise errors.Invalid(key="err.folder_stays")
    if not dst or dst == src or dst.startswith(src + "/") or src.startswith(dst + "/"):
        raise errors.Invalid(key="err.merge_self")
    a, b = tree.resolve(archive, src), tree.resolve(archive, dst)
    if not a.is_dir() or not b.is_dir():
        raise errors.NotFound()
    moves: list[tuple[Path, Path]] = []
    from .store import _index, _upsert_folder   # store imports this module
    try:
        with tx(conn):
            for here, dirs, files in os.walk(a):
                dirs.sort()
                rel = os.path.relpath(here, a)
                to = b if rel == "." else b / rel
                to.mkdir(parents=True, exist_ok=True)
                for f in sorted(files):
                    if f == MARK:
                        continue
                    n = tree.free_name(to, f)
                    os.rename(Path(here) / f, to / n)
                    moves.append((Path(here) / f, to / n))
                    old = f"{src}/{f}" if rel == "." else f"{src}/{rel}/{f}"
                    new = f"{dst}/{n}" if rel == "." else f"{dst}/{rel}/{n}"
                    conn.execute("UPDATE item SET path = ?, filename = CASE WHEN filename = ? THEN ? ELSE filename END "
                                 "WHERE path = ? AND state != 'gone'", (new, f, n, old))
            x = (src, len(src) + 1, src + "/")
            n = len(src)
            for table, col in (("rule", "folder"), ("example", "folder"), ("migration", "dst"), ("migration", "src")):
                conn.execute(f"UPDATE {table} SET {col} = ? || substr({col}, ?) WHERE {_under(col)}", (dst, n + 1) + x)
            for table in ("migration_map", "migration_kind"):   # an old folder merged: what it was said to be follows
                conn.execute(f"UPDATE OR IGNORE {table} SET top = ? || substr(top, ?) WHERE {_under('top')}", (dst, n + 1) + x)
                conn.execute(f"DELETE FROM {table} WHERE {_under('top')}", x)
            for r in conn.execute(f"SELECT path FROM folder WHERE {_under('path')}", x).fetchall():
                conn.execute("DELETE FROM folder WHERE path = ?", (r["path"],))
                _upsert_folder(conn, dst + r["path"][n:])
            conn.execute(f"DELETE FROM folder_note WHERE {_under('path')}", x)
            was, into = area_of(conn, src), area_of(conn, dst)
            if was and into:
                old_id, old_sub = was
                new_id, new_sub = into
                if not old_sub:   # an area merged away: its kinds and mapping go to the target
                    conn.execute("UPDATE place SET area = ?, sub = CASE WHEN ? = '' THEN sub WHEN sub = '' THEN ? "
                                 "ELSE ? || '/' || sub END WHERE area = ?", (new_id, new_sub, new_sub, new_sub, old_id))
                for r in conn.execute("SELECT * FROM migration_map WHERE area = ?", (old_id,)).fetchall():
                    if old_sub and r["sub"] != old_sub and not r["sub"].startswith(old_sub + "/"):
                        continue
                    rest = r["sub"][len(old_sub):].lstrip("/") if old_sub else r["sub"]
                    sub = "/".join(p for p in (new_sub, rest) if p)
                    conn.execute("DELETE FROM migration_map WHERE top = ? AND area = ? AND sub = ?",
                                 (r["top"], r["area"], r["sub"]))
                    conn.execute("INSERT OR IGNORE INTO migration_map (top, area, sub, pos, by, at) VALUES (?, ?, ?, ?, ?, ?)",
                                 (r["top"], new_id, sub, r["pos"], r["by"], r["at"]))
                if not old_sub:
                    conn.execute("DELETE FROM area WHERE id = ?", (old_id,))
            for r in conn.execute("SELECT * FROM item WHERE (path = ? OR substr(path, 1, ?) = ?) AND state != 'gone'",
                                  (dst, len(dst) + 1, dst + "/")).fetchall():
                _index(conn, r)   # the index carries the path's words
    except Exception:
        for frm, to in reversed(moves):
            os.rename(to, frm)
        raise
    for here, _, files in os.walk(a, topdown=False):   # empty folders and the marker; a file that came meanwhile stays
        if MARK in files:
            os.remove(Path(here) / MARK)
        try:
            os.rmdir(here)
        except OSError:
            pass
    name = filing.clean(name or "")
    if name and name != dst.rsplit("/", 1)[-1]:
        dst = rename(conn, archive, dst, name)
    return dst


def _under(col: str) -> str:
    return f"({col} = ? OR substr({col}, 1, ?) = ?)"


def removable(conn: sqlite3.Connection, path: str) -> bool:
    """A folder the menu offers to remove: not the archive's top, the layout's folder or the unsorted one."""
    path = path.strip("/")
    base, u = root(conn), unsorted(conn)
    return bool(path) and path != base and path != u and not u.startswith(path + "/")


def users(conn: sqlite3.Connection, path: str) -> dict:
    """What names the folder or one under it: the rules, and the kinds whose area it is."""
    a = (path, len(path) + 1, path + "/")
    rules = [dict(r) for r in conn.execute(f"SELECT * FROM rule WHERE {_under('folder')} ORDER BY counterparty", a)]
    kinds = [r["kind"] for r in conn.execute(
        f"SELECT p.kind FROM place p JOIN area ar ON ar.id = p.area WHERE {_under('ar.path')} ORDER BY p.kind", a)]
    return {"rules": rules, "kinds": kinds}


def remove(conn: sqlite3.Connection, archive: Path, path: str, to: str) -> dict:
    """Remove an empty folder from the app. Its rules move to `to`, or go
    when `to` is empty; the kinds filed into it move with them when `to` is an area, else to the
    unsorted folder. A folder that still holds a document is refused: removing one from here would
    delete family files, and moving them is the person's choice, made one by one in the File explorer."""
    path, to = path.strip("/"), (to or "").strip("/")
    if not removable(conn, path):
        raise errors.Invalid(key="err.folder_stays")
    src = tree.resolve(archive, path)
    if not src.is_dir():
        raise errors.NotFound()
    a = (path, len(path) + 1, path + "/")
    held = conn.execute(f"SELECT count(*) FROM item WHERE state != 'gone' AND {_under('path')}", a).fetchone()[0]
    held += sum(1 for _, _, files in os.walk(src) for f in files if not tree.skipped(f))
    if held:
        raise errors.Invalid(key="err.holds_docs")
    if to and (to == path or to.startswith(path + "/") or not tree.resolve(archive, to).is_dir()):
        raise errors.Invalid(key="err.rules_need_folder")
    used = users(conn, path)
    target = conn.execute("SELECT id FROM area WHERE path = ?", (to,)).fetchone() if to else None
    with tx(conn):
        if to:
            conn.execute(f"UPDATE rule SET folder = ? WHERE {_under('folder')}", (to,) + a)
        else:
            conn.execute(f"DELETE FROM rule WHERE {_under('folder')}", a)
        gone = [r["id"] for r in conn.execute(f"SELECT id FROM area WHERE {_under('path')}", a)]
        for aid in gone:
            if target:
                conn.execute("UPDATE place SET area = ?, sub = '' WHERE area = ?", (target["id"], aid))
            else:
                conn.execute("DELETE FROM place WHERE area = ?", (aid,))
            conn.execute("DELETE FROM area WHERE id = ?", (aid,))
        for table in ("folder", "folder_note"):
            conn.execute(f"DELETE FROM {table} WHERE {_under('path')}", a)
        shutil.rmtree(src)
    return {"rules": len(used["rules"]), "kinds": len(used["kinds"]), "to": to}


def make(conn: sqlite3.Connection, archive: Path, parent: str, name: str) -> str:
    """A new folder under `parent`; at the layout's top it is a new area at once."""
    parent, name = parent.strip("/"), filing.clean(name)
    if not name or name.startswith("."):
        raise errors.Invalid(key="err.folder_name_needed")
    rel = f"{parent}/{name}" if parent else name
    d = tree.resolve(archive, rel)
    if d.exists():
        raise errors.Invalid(key="err.already_there", name=name)
    d.mkdir(parents=True)
    with tx(conn):
        from .store import _upsert_folder
        _upsert_folder(conn, rel)
    if root(conn) is not None and parent == root(conn):
        sync(conn, archive)
    return rel


def state(conn: sqlite3.Connection) -> dict:
    base = root(conn)
    areas = [dict(r) | {"files": conn.execute(
        "SELECT count(*) FROM item WHERE state = 'filed' AND (path LIKE ? ESCAPE '\\')",
        (r["path"].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%",)).fetchone()[0],
        "kinds": [dict(p) for p in conn.execute("SELECT kind, sub FROM place WHERE area = ? ORDER BY kind", (r["id"],))]}
        for r in conn.execute("SELECT * FROM area ORDER BY path")]
    places = {r["kind"]: dict(r) for r in conn.execute("SELECT * FROM place")}
    return {"root": base, "areas": areas, "places": places}


# --- Operations (docs/user.md, "Operations"): the board's Kind → Folder links.

LEARN = 2   # person placements of one kind in one folder that make a learned place


def link_kind(conn: sqlite3.Connection, kind: str, area: str, sub: str = "", by: str = "person") -> None:
    """A kind files into `area` by `sub` (folder names and fields). A kind has one place: a new link
    replaces the old one."""
    if kind not in settings.KINDS:
        raise errors.Invalid(key="err.not_kind")
    if not conn.execute("SELECT 1 FROM area WHERE id = ?", (area,)).fetchone():
        raise errors.Invalid(key="err.not_layout_folder")
    sub = check_sub(sub)
    with tx(conn):
        conn.execute("INSERT INTO place (kind, area, sub, by) VALUES (?, ?, ?, ?) ON CONFLICT(kind) DO UPDATE SET "
                     "area = excluded.area, sub = excluded.sub, by = excluded.by", (kind, area, sub, by))


def unlink_kind(conn: sqlite3.Connection, kind: str) -> None:
    with tx(conn):
        conn.execute("DELETE FROM place WHERE kind = ?", (kind,))


def keep_kind(conn: sqlite3.Connection, kind: str) -> None:
    """A learned place a person keeps: green from now on, never learned over."""
    with tx(conn):
        conn.execute("UPDATE place SET by = 'person' WHERE kind = ?", (kind,))


def set_template(conn: sqlite3.Connection, area: str, old: str, new: str) -> int:
    """The label editor: every kind filed into `area` by `old` files by `new`; how many kinds."""
    new = check_sub(new)
    with tx(conn):
        return conn.execute("UPDATE place SET sub = ? WHERE area = ? AND sub = ?", (new, area, old)).rowcount


def learn_place(conn: sqlite3.Connection, kind: str) -> None:
    """A kind without a place takes the folder a person keeps putting it in ("If
    mapping was created automatically based on learning, mapping link shall be yellow"): at least LEARN
    placements in one folder of the layout, and two of every three of that kind's. A person's place is
    never changed; a learned one moves when the placements say so."""
    have = conn.execute("SELECT by FROM place WHERE kind = ?", (kind,)).fetchone()
    if have and have["by"] != "learned" or root(conn) is None:
        return
    counts: dict[str, int] = {}
    for r in conn.execute("SELECT folder FROM example WHERE kind = ?", (kind,)):
        counts[r["folder"]] = counts.get(r["folder"], 0) + 1
    if not counts:
        return
    folder, n = max(counts.items(), key=lambda x: (x[1], x[0]))
    at = area_of(conn, folder)
    if n < LEARN or n * 3 < sum(counts.values()) * 2 or not at:
        return
    try:
        sub = check_sub(at[1])
    except errors.Invalid:
        return
    conn.execute("INSERT INTO place (kind, area, sub, by) VALUES (?, ?, ?, 'learned') ON CONFLICT(kind) DO UPDATE "
                 "SET area = excluded.area, sub = excluded.sub WHERE place.by = 'learned'", (kind, at[0], sub))


def kind_of(conn: sqlite3.Connection, folder: str) -> str | None:
    """The kind filed into a folder: the one kind whose place holds it, the deepest template first.
    None when no kind or several equally do."""
    at = area_of(conn, folder)
    if not at:
        return None
    best: list[tuple[int, str]] = []
    for r in conn.execute("SELECT kind, sub FROM place WHERE area = ?", (at[0],)):
        parts = r["sub"].split("/") if r["sub"] else []
        fixed = "/".join(parts[:next((i for i, p in enumerate(parts) if _FIELD.search(p)), len(parts))])
        if not fixed or at[1] == fixed or at[1].startswith(fixed + "/"):
            best.append((len(fixed), r["kind"]))
    if not best:
        return None
    best.sort(reverse=True)
    return best[0][1] if len(best) == 1 or best[0][0] > best[1][0] else None
