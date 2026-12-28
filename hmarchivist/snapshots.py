"""`admin.backup`: a WAL-safe snapshot on request (hmkit contract/spec.md §8, contract 1.3).

**What a snapshot is.** `hmarchivist.db` through SQLite's online backup API, as one self-contained
`.db` file. A plain copy of a WAL database during a write opens fine and is missing the last
transactions (hmkit blocks/backup.md). Only the database: the inbox originals under /data are read
by zerobyte directly after the 201, and the /archive tree is the household's synced documents
folder, backed up as files. Copying either here would back every file up twice.

**On request, never on a timer.** HMC calls POST and then runs zerobyte, in that order, so the copy
that leaves the box is never older than the snapshot inside it. Standalone, the operator's timer
runs `python -m hmarchivist.snapshots snapshot` ahead of their own backup. There is no scheduler.

**Written aside, fsynced, renamed.** HMC starts zerobyte on the 201, so a 201 for a half-written
file is a corrupt backup with a success recorded against it. The temporary name starts with a dot
and never matches NAME_RE, so a crash leaves nothing listed, pruned or fetchable.

**A name that is unique, listable and never reused** (hmkit blocks/backup.md, hmtree 2.12.0): the
trigger is in the name (a SQLite file has no manifest to carry it), a second snapshot in one second
takes `-2`, the pattern matches that suffix, the next suffix is one past the highest present (never
a freed one), and the list sorts by mtime, not by name.

**Retention is short and the app's**: the newest `keep()` (default 3), deleted after a successful
snapshot, never before. A `migration` snapshot, taken before a pending schema migration, is outside
the count: it is the rollback for one upgrade, and the next routine snapshot must not delete it.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import threading
import time
from pathlib import Path

KEEP_DEFAULT = 3
TRIGGERS = ("hmc", "admin", "cli", "migration")
STAMP = "%Y%m%d-%H%M%S"
# The id is a file name and comes from a URL: matching this generated shape (a subset of the
# contract's [A-Za-z0-9._-]{1,64}) is what stops `../../etc/passwd`.
NAME_RE = re.compile(r"^hmarchivist-(?P<stamp>\d{8}-\d{6})(?:-(?P<n>\d{1,4}))?-(?P<trigger>hmc|admin|cli|migration)\.db$")

# ONE SNAPSHOT AT A TIME. HMC's nightly call, the CLI and a migration can meet; the second gets a
# 409 (contract §8) instead of two copies written beside each other.
_running = threading.Lock()


class Busy(Exception):
    """Another snapshot is being written."""


def folder_for(data_dir: str | Path) -> Path:
    """`/data/backups` in the container (`storage.snapshots`): inside `storage.data`, which HMC
    mounts the inner path over, so the host side stays flat and nothing is backed up twice."""
    return Path(os.environ.get("HMARCHIVIST_BACKUP_DIR") or Path(data_dir) / "backups")


def keep() -> int:
    try:
        return max(1, int(os.environ.get("HMARCHIVIST_BACKUP_KEEP", KEEP_DEFAULT)))
    except ValueError:
        return KEEP_DEFAULT


def _fsync_path(path: Path, flags: int = os.O_RDONLY) -> None:
    fd = os.open(path, flags)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _next_name(folder: Path, stamp: str, trigger: str) -> str:
    used = [int(m.group("n") or 1) for n in os.listdir(folder)
            if (m := NAME_RE.match(n)) and m.group("stamp") == stamp]
    n = f"-{max(used) + 1}" if used else ""
    return f"hmarchivist-{stamp}{n}-{trigger}.db"


def create(db_file: str | Path, folder: str | Path, trigger: str) -> dict:
    """Take one snapshot. Raises `Busy` while another is being written."""
    if trigger not in TRIGGERS:
        raise ValueError(f"unknown trigger {trigger!r}")
    if not _running.acquire(blocking=False):
        raise Busy("a snapshot is already being written")
    try:
        return _create(Path(db_file), Path(folder), trigger)
    finally:
        _running.release()


def _create(db_file: Path, folder: Path, trigger: str) -> dict:
    folder.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime(STAMP, time.gmtime())
    tmp = folder / f".writing-{stamp}-{os.getpid()}.db.part"
    try:
        src = sqlite3.connect(f"file:{db_file}?mode=ro", uri=True, timeout=30)
        try:
            dst = sqlite3.connect(tmp)
            try:
                src.backup(dst)
                ok = dst.execute("PRAGMA quick_check").fetchone()[0]
                # One self-contained file: a WAL copy would put `-wal` and `-shm` beside it.
                dst.execute("PRAGMA journal_mode=DELETE")
            finally:
                dst.close()
        finally:
            src.close()
        if ok != "ok":
            raise sqlite3.DatabaseError(f"snapshot failed quick_check: {ok}")
        os.chmod(tmp, 0o600)
        _fsync_path(tmp)
        while True:
            name = _next_name(folder, stamp, trigger)
            try:
                # link, not replace: it refuses an existing name instead of overwriting it.
                os.link(tmp, folder / name)
                break
            except FileExistsError:
                continue
        _fsync_path(folder)
    finally:
        tmp.unlink(missing_ok=True)
    st = (folder / name).stat()
    prune(folder)
    return {"id": name, "created": int(st.st_mtime), "bytes": st.st_size, "trigger": trigger}


def listing(folder: str | Path) -> list[dict]:
    """Newest first, by mtime: `-10` sorts before `-9` as text."""
    folder = Path(folder)
    if not folder.is_dir():
        return []
    out = []
    for n in os.listdir(folder):
        m = NAME_RE.match(n)
        if not m:
            continue
        try:
            st = (folder / n).stat()
        except OSError:
            continue
        out.append((st.st_mtime_ns, len(n), n,
                    {"id": n, "created": int(st.st_mtime), "bytes": st.st_size, "trigger": m.group("trigger")}))
    out.sort(key=lambda r: r[:3], reverse=True)
    return [r[3] for r in out]


def prune(folder: str | Path) -> int:
    """Keep the newest `keep()` routine snapshots; `migration` ones are outside the count."""
    removed = 0
    for s in [s for s in listing(folder) if s["trigger"] != "migration"][keep():]:
        try:
            (Path(folder) / s["id"]).unlink()
            removed += 1
        except OSError:
            pass
    return removed


def path_of(folder: str | Path, snap_id: str) -> Path | None:
    if not NAME_RE.match(snap_id or ""):
        return None
    p = Path(folder) / snap_id
    return p if p.is_file() else None


def before_migration(db_file: str | Path) -> None:
    """The rollback for one upgrade: called by `db.connect` when a database that already holds a
    schema is about to be migrated. Waits for a running snapshot rather than skipping, because
    this one is not optional."""
    db_file = Path(db_file)
    with _running:
        _create(db_file, folder_for(db_file.parent), "migration")


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv != ["snapshot"]:
        print("usage: python -m hmarchivist.snapshots snapshot", file=sys.stderr)
        return 2
    data = Path(os.environ.get("HMARCHIVIST_DATA", "/data"))
    db_file = data / "hmarchivist.db"
    # A snapshot of a database the app never created reads as a backup and holds nothing.
    if not db_file.is_file():
        print(f"no database at {db_file}; is HMARCHIVIST_DATA set?", file=sys.stderr)
        return 1
    try:
        r = create(db_file, folder_for(data), "cli")
    except (Busy, OSError, sqlite3.Error) as e:
        print(f"snapshot failed: {e}", file=sys.stderr)
        return 1
    print(json.dumps(r))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
