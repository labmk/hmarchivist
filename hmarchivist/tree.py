"""The folder tree on disk (docs/architecture.md, "Data and storage"): the only module that touches it.

The tree is shared with people and with sync (the household's is Resilio-synced), so the rules
are: never touch a dot file or sync's own files, never overwrite, write by temp file plus rename
in the target folder, and find a file again by its sha256 when someone moved it.
"""
from __future__ import annotations

import collections
import hashlib
import mimetypes
import os
import secrets
from pathlib import Path

from . import filing

SKIP_SUFFIX = (".!sync", ".tmp", ".part", ".crdownload")
MIMES = {"pdf": "application/pdf", "jpg": "image/jpeg", "jpeg": "image/jpeg", "png": "image/png",
         "heic": "image/heic", "txt": "text/plain", "md": "text/markdown"}
EXT = {"application/pdf": "pdf", "image/jpeg": "jpg", "image/png": "png", "image/heic": "heic"}
FOLDER_WORDS = 60   # most frequent file-name words kept per folder, for picking candidates


class Unsafe(Exception):
    """A path that would leave the archive root or name a hidden part."""


def skipped(name: str) -> bool:
    return name.startswith(".") or name.startswith("~$") or name.endswith(SKIP_SUFFIX)


def mime_of(name: str) -> str:
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return MIMES.get(ext) or mimetypes.guess_type(name)[0] or "application/octet-stream"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def resolve(root: Path, rel: str) -> Path:
    """`root/rel`, refused if any part is hidden or the result leaves the root."""
    parts = [p for p in rel.split("/") if p]
    if any(p in (".", "..") or p.startswith(".") for p in parts):
        raise Unsafe(rel)
    out = (root / Path(*parts)) if parts else root
    if os.path.commonpath([os.path.realpath(out), os.path.realpath(root)]) != os.path.realpath(root):
        raise Unsafe(rel)
    return out


def walk(root: Path):
    """(folders, files): every visible folder as {path, depth, files, words}, every visible file as
    (rel, size, mtime). Hidden folders and sync's own files are not part of the archive."""
    folders, files = [], []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not skipped(d))
        rel_dir = os.path.relpath(dirpath, root)
        rel_dir = "" if rel_dir == "." else rel_dir.replace(os.sep, "/")
        seen = [n for n in sorted(filenames) if not skipped(n)]
        count = collections.Counter()
        for n in seen:
            try:
                st = os.stat(os.path.join(dirpath, n))
            except OSError:
                continue
            files.append((f"{rel_dir}/{n}" if rel_dir else n, st.st_size, int(st.st_mtime)))
            count.update(filing.words(n.rsplit(".", 1)[0]))
        if rel_dir:
            folders.append({"path": rel_dir, "depth": rel_dir.count("/") + 1, "files": len(seen),
                            "words": " ".join(w for w, _ in count.most_common(FOLDER_WORDS))})
    return folders, files


def _place(src: Path, dst: Path) -> None:
    """`src` becomes `dst`, never over an existing file. A hard link refuses a taken name
    atomically; a file system without links gets a checked rename (a narrow race, not a loss)."""
    try:
        os.link(src, dst)
    except FileExistsError:
        raise
    except OSError:
        if dst.exists():
            raise FileExistsError(dst)
        os.rename(src, dst)
        return
    src.unlink()


def free_name(folder: Path, filename: str) -> str:
    """`filename`, or `name 2.ext`, `name 3.ext`… whichever is not taken in `folder`."""
    n, out = 1, filename
    while (folder / out).exists():
        n += 1
        out = filing.numbered(filename, n)
    return out


def put(root: Path, folder: str, filename: str, data: bytes) -> str:
    """Write `data` into `root/folder` under a free name; the relative path written. Temp file in
    the same folder, then a rename: sync never sees half a file under the real name."""
    d = resolve(root, folder)
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f".hmarchivist-{secrets.token_hex(6)}.tmp"
    with open(tmp, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    try:
        name = free_name(d, filename)
        _place(tmp, d / name)
    finally:
        tmp.unlink(missing_ok=True)
    return f"{folder}/{name}" if folder else name


def move(root: Path, rel: str, folder: str, filename: str) -> str:
    """Move `rel` to `folder/filename` (a free variant of it); the new relative path."""
    src = resolve(root, rel)
    d = resolve(root, folder)
    d.mkdir(parents=True, exist_ok=True)
    name = free_name(d, filename)
    if src.parent == d and src.name == name:
        return rel
    _place(src, d / name)
    return f"{folder}/{name}" if folder else name
