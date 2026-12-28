"""The proposed layout (docs/architecture.md, "Layout and migration"): before a migration, a model reads
the old tree's names and proposes the area folders and where each old folder goes.

Only names go out: folder paths, file counts, the commonest extensions and a few file names, never a
file's contents, through HMC's routed `text.ask`, which may be a cloud model.
The answer is one row per old folder of levels 1 to 3, the root folder's own files included; a folder
deeper than level 3 belongs to its level-3 ancestor's row. The person accepts, changes or skips each
row, or all at once: Accept takes the target as the person left it in the row's field.

An accepted row is a folder mapping (migration_map, `by` = 'proposal') that files the folder's
documents without reading them, the path migrate.direct() takes ("kept as it was"); Read folders
can read them later. A row of level 1 or 2 maps its folder's own files (`<path>/.`), so a skipped sub
folder below an accepted one is still placed per file; a row of level 3 maps everything below it.

The request shows where it is: the job's phase and its call n of m; each step (the tree read, each call
sent and answered, each row dropped and why) goes to the app's log. One bad row of an answer drops that row
only; an area the model used in a target without listing it is added, as it meant it.

The household goes out too, by display name: who is an adult and who a child, with their age where HMC
holds a birth date (contract 2.11: under 18 is a child; without one, `sign_in` false, contract 2.1), and on each row the person a path segment names by the start of their name ("ann" is
Anna). For: without it the model guessed from folder names alone and filed a parent's folders under
the children and one child's under another's.
"""
from __future__ import annotations

import datetime
import hashlib
import logging
import re
import sqlite3
import time
from collections import Counter
from pathlib import Path

from . import errors, filing, layout, migrate, models, runtime, settings, store
from .db import tx

log = logging.getLogger("hmarchivist.proposal")
LEVELS = 3
SAMPLES = 5            # file names per row in the prompt
EXTS = 3               # extensions per row
ADULT = 18             # years: a younger person is a child (contract 2.11 birth_date)
PROMPT_MAX = 24_000    # characters of rows in one prompt; a larger tree is asked one top folder at a time
STATES = ("proposed", "accepted", "changed", "skipped")
ROOT = "(top)"         # how the root folder's own files are named to the model and in the menu

PROMPT = """You propose a new folder layout for a household's document archive and answer one JSON
object, nothing else. You see only folder paths, how many files each holds, the commonest file
extensions and a few file names; never a document's contents.

Answer {{"areas": [area name], "map": {{"<old path>": "<area name>/<sub folder>"}}, "why": {{"<old path>": "a few words"}}}}:
  "areas": {areas},
  "map": for each old path listed below, where its files go: an area name from "areas", optionally
    followed by "/" and one to three sub folder names; keep a sub folder the old tree already has when
    it is meaningful (a sender, a person, a year). Use exactly the old paths as listed; leave out a
    path you cannot place.
  "why": for each path you placed, a few words on what its names suggest.

The household's people: adults {adults}; children {children}. A folder named by a person's name, the start
of it or a nickname is that person's, never another's; a row may say whose it is. An adult's folder,
or one named for a parent (mama, papa, mother), never goes under a children's area: such papers go
under the area for what they are, with the person as a sub folder.

Write every area name, every new sub folder name and every "why" in {language}, whatever language the
old names are in. A sub folder name you keep from the old tree (a sender, a person, a year) stays as written.

Each row is: old path | files | extensions | sample file names [| person: whose it is]. {root} is
the files lying directly at the top of the old tree. A row's files include those in its folders deeper than three levels.

{rows}
"""
AREAS_FREE = ("8 to 16 top folders a careful person would keep, named by what the papers are about "
              "(the flat, the car, the bank, taxes, health, each child)")
AREAS_FIXED = "exactly these, no others: {names}"


def _old(conn: sqlite3.Connection) -> list[str]:
    """The old files' paths: every filed one outside the layout's folder (all of them before a layout)."""
    base = layout.root(conn)
    return [r["path"] for r in conn.execute("SELECT path FROM item WHERE state = 'filed' AND path IS NOT NULL "
                                            "ORDER BY path")
            if base is None or not layout.inside(r["path"], base)]


def row_of(src: str) -> str:
    """The row an old file belongs to: its own folder up to level 3, '' for a file lying at the top."""
    return "/".join(src.split("/")[:-1][:LEVELS])


def digest(conn: sqlite3.Connection) -> list[dict]:
    """One row per old folder of levels 1 to 3 (and the top's own files): its path, its files (deeper
    folders summed into their level-3 ancestor), the commonest extensions and a few file names."""
    rows: dict[str, dict] = {}
    for src in _old(conn):
        parts = src.split("/")
        for d in range(1, min(len(parts) - 1, LEVELS) + 1):   # every folder on the way has a row
            rows.setdefault("/".join(parts[:d]), {"files": 0, "exts": Counter(), "names": []})
        r = rows.setdefault(row_of(src), {"files": 0, "exts": Counter(), "names": []})
        r["files"] += 1
        name = parts[-1]
        r["exts"][name.rsplit(".", 1)[-1].lower() if "." in name else "(none)"] += 1
        if len(r["names"]) < SAMPLES:
            r["names"].append(name)
    return [{"path": p, "files": r["files"], "exts": [e for e, _ in r["exts"].most_common(EXTS)], "names": r["names"]}
            for p, r in sorted(rows.items(), key=lambda x: x[0].casefold())]


def age(born, today: datetime.date | None = None) -> int | None:
    """Whole years since a household birth date (contract 2.11, `YYYY-MM-DD`), None while unset or unreadable."""
    try:
        b = datetime.date.fromisoformat(born)
    except (TypeError, ValueError):
        return None
    t = today or datetime.date.today()
    return t.year - b.year - ((t.month, t.day) < (b.month, b.day))


def people(today: datetime.date | None = None) -> tuple[list[tuple[str, int | None]], list[tuple[str, int | None]]]:
    """The household's adults and children as (display name, age). A birth date decides (contract 2.11:
    under 18 is a child); without one, a person who never signs in is a child (contract 2.1). The people
    list standing in for an older HMC carries neither: all adults."""
    adults: list[tuple[str, int | None]] = []
    children: list[tuple[str, int | None]] = []
    for h in runtime.household():
        name = (h.get("display") or h.get("handle") or "").strip()
        if name:
            a = age(h.get("birth_date"), today)
            child = a < ADULT if a is not None else h.get("sign_in") is False
            (children if child else adults).append((name, a))
    return adults, children


def unborn() -> tuple[int, int]:
    """(people without a birth date, people) in the household: what Propose layout would guess at."""
    h = runtime.household()
    return sum(1 for p in h if age(p.get("birth_date")) is None), len(h)


def _ages(people: list[tuple[str, int | None]]) -> str:
    return ", ".join(n + (f" (age {a})" if a is not None else "") for n, a in people) or "none known"


def whose(path: str, names: list[str]) -> str | None:
    """The one person a segment of `path` names, the deepest such segment first: a word of three letters
    or more that the person's first name starts with, or that starts with it ("Ann", "SBK_Anna",
    "Anna2020"). A family name names nobody: three people may share it, and "pers" is no Person."""
    first = {n: (re.findall(r"[^\W\d_]+", n.casefold()) or [""])[0] for n in names}
    for seg in reversed(path.split("/")):
        for t in (w for w in re.findall(r"[^\W\d_]+", seg.casefold()) if len(w) >= 3):
            hit = {n for n, f in first.items() if len(f) >= 3 and (f.startswith(t) or t.startswith(f))}
            if len(hit) == 1:
                return hit.pop()
    return None


def lines(rows: list[dict], names: list[str] | None = None) -> str:
    def one(r: dict) -> str:
        who = whose(r["path"], names or [])
        return (f"{r['path'] or ROOT} | {r['files']} | {', '.join(r['exts'])} | {'; '.join(r['names'])}"
                + (f" | person: {who}" if who else ""))
    return "\n".join(one(r) for r in rows)


def prompt(rows: list[dict], areas: list[str] | None = None) -> str:
    """The request: the model's own words in the interface language (settings.model_language), names
    kept from the old tree as they are, and the household's adults and children."""
    adults, children = people()
    return PROMPT.format(areas=AREAS_FIXED.format(names=", ".join(areas)) if areas else AREAS_FREE,
                         root=ROOT, rows=lines(rows, [n for n, _ in adults + children]),
                         language=settings.model_language(), adults=_ages(adults), children=_ages(children))


def _name(s) -> str:
    """One folder name from the model: as a name is cleaned; empty, '..' or a dot name refused."""
    if not isinstance(s, str):
        raise models.Unavailable("the model named a folder with something that is not text")
    c = filing.clean(s)
    if not c or c != s.strip() or c.startswith(".") or "/" in s:
        raise models.Unavailable(f"the model named a folder {s!r}, which is not a folder name")
    return c


def target(value, areas: list[str], grow: bool = False) -> str:
    """`<area>` or `<area>/<sub>` with one to three sub folders, the area one of `areas`; with `grow` an
    area not in `areas` is added to it."""
    if not isinstance(value, str):
        raise models.Unavailable("the model gave a target that is not text")
    parts = value.strip().strip("/").split("/")
    if any(p.strip() == ".." for p in parts):
        raise models.Unavailable(f"the target {value!r} climbs out of the layout")
    parts = [_name(p) for p in parts]
    if parts[0] not in areas and grow:
        areas.append(parts[0])
    if parts[0] not in areas:
        raise models.Unavailable(f"the target {value!r} is in no area of the proposal")
    if len(parts) > 1 + LEVELS:
        raise models.Unavailable(f"the target {value!r} is deeper than {LEVELS} sub folders")
    return "/".join(parts)


def check(answer: dict, paths: set[str], areas: list[str] | None = None) -> dict:
    """The model's answer, checked: its areas (or `areas` when they were fixed), each known path's target
    and its few words. A row with an unknown path, '..' or a bad name is dropped with its reason; an area
    used in a target but not listed is added when the areas are free. No areas, no map or no row left
    refuses the whole answer (models.Unavailable)."""
    free = areas is None
    if free:
        got = answer.get("areas")
        if not isinstance(got, list) or not got:
            raise models.Unavailable("the model proposed no areas")
        areas = list(dict.fromkeys(_name(a) for a in got))
    else:
        areas = list(areas)
    listed = len(areas)
    m = answer.get("map")
    if not isinstance(m, dict):
        raise models.Unavailable("the model's answer has no map")
    words = answer.get("why") if isinstance(answer.get("why"), dict) else {}
    out, why, dropped = {}, {}, []
    for k, v in m.items():
        key = "" if k == ROOT else str(k).strip().strip("/")
        if key not in paths:
            dropped.append((str(k), "not an old folder"))
            continue
        try:
            out[key] = target(v, areas, grow=free)
        except models.Unavailable as e:
            dropped.append((key or ROOT, str(e)))
            continue
        w = words.get(k, words.get(key))
        if isinstance(w, str) and w.strip():
            why[key] = " ".join(w.split())[:200]
    if not out:
        raise models.Unavailable("the model placed no old folder" + (f": {dropped[0][1]}" if dropped else ""))
    return {"areas": areas, "map": out, "why": why, "dropped": dropped, "added": areas[listed:]}


def _why(answer: dict, paths: set[str], areas: list[str] | None) -> str:
    """What is wrong with the model's answer in a few words, "" when check() accepts it."""
    try:
        check(answer, paths, areas)
    except models.Unavailable as e:
        return str(e)
    return ""


def took(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s} s" if s < 60 else f"{s // 60} min {s % 60} s"


def _say(conn: sqlite3.Connection, line: str) -> None:
    """One step of the proposal, in the app's log: the menu shows the phase and the bar, not the steps."""
    log.info("proposed layout: %s", line)


def _phase(conn: sqlite3.Connection, phase: str, step: int, steps: int) -> None:
    with tx(conn):
        conn.execute("UPDATE proposal_job SET phase = ?, step = ?, steps = ? WHERE id = 1", (phase, step, steps))


def job(conn: sqlite3.Connection) -> dict | None:
    r = conn.execute("SELECT * FROM proposal_job WHERE id = 1").fetchone()
    return dict(r) if r else None


def request(conn: sqlite3.Connection) -> None:
    """Propose layout: the worker asks the model at its next turn."""
    if layout.root(conn) is not None:
        raise errors.Invalid("the new layout is made already: a proposal is made before it")
    if (job(conn) or {}).get("state") == "asking":
        raise errors.Invalid("the model is being asked already")
    if models.label(models.purpose("text.ask")) is None:
        raise errors.Invalid("no model for text.ask: set one in HMC's Models")
    now = int(time.time())
    with tx(conn):
        conn.execute("INSERT INTO proposal_job (id, state, at, started, phase, step, steps) VALUES "
                     "(1, 'asking', ?, ?, 'waiting for the worker', 0, 0) ON CONFLICT(id) DO UPDATE "
                     "SET state = 'asking', error = NULL, at = excluded.at, started = excluded.started, "
                     "phase = excluded.phase, step = 0, steps = 0", (now, now))
    _say(conn, "requested: the worker asks the model at its next turn")


def run_one(conn: sqlite3.Connection) -> bool:
    """The worker's turn: ask the model when a proposal was requested. True when it asked."""
    if (job(conn) or {}).get("state") != "asking":
        return False
    value = models.purpose("text.ask")
    start = time.monotonic()
    try:
        _phase(conn, "reading the old tree", 0, 0)
        rows = digest(conn)
        _say(conn, f"read the old tree: {len(rows)} folders of levels 1 to 3, {sum(r['files'] for r in rows)} files")
        areas, mapping, why = ask(value, rows, conn)
    except models.Unavailable as e:
        log.warning("proposed layout: %s", e)
        _say(conn, f"failed after {took(time.monotonic() - start)}: {e}")
        with tx(conn):
            conn.execute("UPDATE proposal_job SET state = 'failed', error = ?, at = ? WHERE id = 1",
                         (str(e)[:300], int(time.time())))
        return True
    save(conn, areas, mapping, models.label(value), why)
    _say(conn, f"done in {took(time.monotonic() - start)}: {len(areas)} areas, {len(mapping)} folders placed, "
               f"{len(rows) - len(mapping)} left for you to place or skip")
    return True


def calls(rows: list[dict]) -> int:
    """How many calls `ask` makes for these rows."""
    if len(lines(rows)) <= PROMPT_MAX:
        return 1
    tops = [r for r in rows if "/" not in r["path"]]
    under = [sum(1 for r in rows if r["path"].startswith(t["path"] + "/")) for t in tops if t["path"]]
    return 1 + sum(-(-n // 200) for n in under)


def _call(value: dict, rows: list[dict], areas: list[str] | None, conn, n: int, of: int) -> dict:
    """One call, its steps said with `conn`: what goes out, how long the answer took, what it held."""
    text = prompt(rows, areas)
    if conn is not None:
        _phase(conn, f"waiting for the answer to call {n} of {of}", n, of)
        _say(conn, f"call {n} of {of}: {len(rows)} folders, {len(text)} characters to {models.label(value)}")
    use: dict = {}
    t0 = time.monotonic()
    try:
        paths = {r["path"] for r in rows}
        # HMC climbs to a stronger model when the answer fails check(); the job is the prompt's hash
        got = check(models.ask(value, text, use, job="layout:" + hashlib.sha256(text.encode()).hexdigest(),
                               check=lambda a: _why(a, paths, areas)), paths, areas)
    except models.Unavailable as e:
        raise models.Unavailable(f"call {n} of {of}: {e}") from e
    if conn is not None:
        toks = f", {use['tokens_in']} tokens in, {use['tokens_out']} out" if use.get("tokens_in") else ""
        _say(conn, f"call {n} of {of}: answered in {took(time.monotonic() - t0)}{toks}: "
                   f"{len(got['map'])} of {len(rows)} folders placed")
        if areas is None:
            _say(conn, "areas: " + ", ".join(got["areas"]))
        for a in got["added"]:
            _say(conn, f"area {a} added: the model used it in a target without listing it")
        for path, why in got["dropped"]:
            _say(conn, f"dropped {path}: {why}")
    return got


def ask(value: dict, rows: list[dict], conn: sqlite3.Connection | None = None
        ) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """One call when the rows fit one prompt; else the top folders first, which fixes the areas, then
    one call per top folder for its deeper rows. The areas, each placed path's target and its few words;
    with `conn` each step is said in the log."""
    if not rows:
        raise models.Unavailable("there are no old folders to propose a layout for")
    of = calls(rows)
    if of == 1:
        got = _call(value, rows, None, conn, 1, 1)
        return got["areas"], got["map"], got["why"]
    tops = [r for r in rows if "/" not in r["path"]]
    got = _call(value, tops, None, conn, 1, of)
    areas, mapping, why, n = got["areas"], got["map"], got["why"], 1
    for t in tops:
        if not t["path"]:
            continue
        under = [r for r in rows if r["path"].startswith(t["path"] + "/")]
        for i in range(0, len(under), 200):   # a top folder larger than one prompt goes in parts
            n += 1
            part = _call(value, under[i:i + 200], areas, conn, n, of)
            mapping.update(part["map"])
            why.update(part["why"])
    return areas, mapping, why


def save(conn: sqlite3.Connection, areas: list[str], mapping: dict[str, str], model: str | None,
         why: dict[str, str] | None = None) -> None:
    """The proposal replaces any earlier one: a row per digest row, the unmapped ones skipped."""
    now = int(time.time())
    with tx(conn):
        conn.execute("DELETE FROM proposal")
        conn.execute("DELETE FROM proposal_area")
        conn.executemany("INSERT INTO proposal_area (name, pos) VALUES (?, ?)", [(a, i) for i, a in enumerate(areas)])
        conn.executemany("INSERT INTO proposal (path, files, target, state, model, at, why) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)",
                         [(r["path"], r["files"], mapping.get(r["path"], ""),
                           "proposed" if r["path"] in mapping else "skipped", model, now, (why or {}).get(r["path"]))
                          for r in digest(conn)])
        conn.execute("UPDATE proposal_job SET state = 'done', model = ?, error = NULL, at = ? WHERE id = 1", (model, now))


def areas(conn: sqlite3.Connection) -> list[str]:
    return [r["name"] for r in conn.execute("SELECT name FROM proposal_area ORDER BY pos")]


def rows(conn: sqlite3.Connection) -> list[dict]:
    return [dict(r) for r in conn.execute("SELECT * FROM proposal ORDER BY path COLLATE NOCASE")]


def _path(conn: sqlite3.Connection, rid: str) -> str:
    p = next((r["path"] for r in rows(conn) if store.folder_id(r["path"]) == rid), None)
    if p is None:
        raise errors.NotFound()
    return p


def _open(conn: sqlite3.Connection) -> None:
    if layout.root(conn) is not None:
        raise errors.Invalid("the new layout is made already: change where an old folder goes on the board")


def decide(conn: sqlite3.Connection, rid: str, what: str, value: str = "") -> str:
    """One row: `accept` its target, or `value` when the person edited it (the row is then `changed`),
    `skip` it, or `undo` a decision. Its path."""
    _open(conn)
    path = _path(conn, rid)
    with tx(conn):
        if what == "accept":
            old = conn.execute("SELECT target FROM proposal WHERE path = ?", (path,)).fetchone()["target"] or ""
            if value.strip() and value.strip().strip("/") != old:
                try:
                    to = target(value, areas(conn))
                except models.Unavailable:
                    raise errors.Invalid(f"a target is one of the areas ({', '.join(areas(conn))}), then up to "
                                         f"{LEVELS} sub folders: Area/Sub")
                conn.execute("UPDATE proposal SET state = 'changed', target = ? WHERE path = ?", (to, path))
            elif old:
                conn.execute("UPDATE proposal SET state = 'accepted' WHERE path = ?", (path,))
            else:
                raise errors.Invalid("this folder has no target: write one in its field")
        elif what == "skip":
            conn.execute("UPDATE proposal SET state = 'skipped' WHERE path = ?", (path,))
        elif what == "undo":
            conn.execute("UPDATE proposal SET state = 'proposed' WHERE path = ?", (path,))
        else:
            raise errors.NotFound()
    return path


def accept_all(conn: sqlite3.Connection) -> int:
    """Accept all: every open row with a target."""
    _open(conn)
    with tx(conn):
        return conn.execute("UPDATE proposal SET state = 'accepted' WHERE state = 'proposed' AND target != ''").rowcount


def discard(conn: sqlite3.Connection) -> None:
    with tx(conn):
        for t in ("proposal", "proposal_area", "proposal_job"):
            conn.execute(f"DELETE FROM {t}")


def taken(conn: sqlite3.Connection) -> list[dict]:
    return [r for r in rows(conn) if r["state"] in ("accepted", "changed")]


_ID = re.compile(r"[^a-z0-9]+")


def _ids(names: list[str]) -> list[tuple[str, str]]:
    """(area id, folder name) for the proposal's areas: a standard area's id when the name is one (so its
    kinds' templates hold), else one made from the name, unique and marker-safe."""
    std = {n.casefold(): i for i, n in layout.AREAS}
    out, seen = [], set()
    for n in names:
        base = std.get(n.casefold()) or _ID.sub("-", n.casefold()).strip("-")[:36] or "area"
        aid, k = base, 2
        while aid in seen:
            aid, k = f"{base}-{k}", k + 1
        seen.add(aid)
        out.append((aid, n))
    return out


def make(conn: sqlite3.Connection, archive: Path, base: str) -> dict:
    """Make the new layout: from the proposal once a row of it is accepted (its areas, each accepted row a
    folder mapping), else the standard areas."""
    picked = taken(conn)
    if not picked:
        return layout.create(conn, archive, base)
    ids = _ids(areas(conn))
    out = layout.create(conn, archive, base, ids)
    by_name = {n: i for i, n in ids}
    now = int(time.time())
    with tx(conn):
        for r in picked:
            area, _, sub = r["target"].partition("/")
            key = r["path"] if r["path"].count("/") == LEVELS - 1 else r["path"] + migrate.LOOSE
            conn.execute("INSERT OR REPLACE INTO migration_map (top, area, sub, pos, by, at) VALUES (?, ?, ?, 0, "
                         "'proposal', ?)", (key, by_name[area], sub, now))
    return out
