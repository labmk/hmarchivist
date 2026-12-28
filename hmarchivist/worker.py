"""The reading queue (docs/architecture.md, "Reading and filing"): one item at a time, oldest first, in a
thread of its own with its own SQLite connection. When nothing waits, it gives one found PDF its
text layer, then gives one filed item its routing vector (`embed.text`, hmarchivist/routing.py), and it
looks at the tree every `scan_minutes`.

A file a person put into the layout by hand is read where it lies (`store.read_here`, the watcher).

An item goes waiting → reading → filed, or → failed with the reason; a failed item keeps its file
in /data/inbox and is the badge's only item. One left in `reading` by a restart waits again.
"""
from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from pathlib import Path

from . import db, filing, layout, migrate, models, notes, ocr, persons, proposal, reader, routing, settings, store

log = logging.getLogger("hmarchivist.worker")
IDLE = 2.0   # s between looks at an empty queue
EMBED_BACKOFF = 60.0   # s to leave a sick embedder alone, so a down model is not asked every IDLE


def read_one(conn, root: Path, data_dir: Path) -> int | None:
    """Read and file the oldest waiting item; its id, or None when nothing waits."""
    with db.tx(conn):
        row = conn.execute("SELECT * FROM item WHERE state = 'waiting' ORDER BY id LIMIT 1").fetchone()
        if not row:
            return None
        conn.execute("UPDATE item SET state = 'reading' WHERE id = ?", (row["id"],))
    iid = row["id"]
    try:
        data = (store.inbox_dir(data_dir) / row["sha256"]).read_bytes()
        answer, model, text = read(conn, data, row["mime"], row["hint"], row["filename"])
        store.file_item(conn, root, data_dir, iid, answer, model, text)
    except (reader.Unreadable, models.Unavailable, OSError) as e:
        log.warning("item %s not filed: %s", iid, e)
        store.fail(conn, iid, str(e))
    except Exception as e:   # a bug here must not leave the item in `reading` for good
        log.exception("item %s", iid)
        store.fail(conn, iid, f"internal error: {type(e).__name__}")
    return iid


def read(conn, data: bytes, mime: str, hint: str | None, filename: str) -> tuple[dict, str | None, str | None]:
    """(answer, model label, text) for one document's bytes: a PDF's text layer, else its pages or the
    picture, read by the purpose's model. Backend none answers `other` and reads nothing."""
    text = images = None
    if mime == "application/pdf":
        text = reader.pdf_text(data)
        if text is None:
            images = reader.pdf_pages(data, reader.OCR_SIDE)
    else:
        images = [reader.fit(data, reader.OCR_SIDE)]
    if images and models.purpose("text.extract").get("backend", "none") != "none":
        text = _ocr(conn, images)   # read here, so the scan need not leave the house
    if text is not None:
        images = None
    elif images:
        images = [reader.fit(i) for i in images]   # what a vision model is shown
    value = models.purpose("text.extract" if text is not None else "vision.extract")
    if value.get("backend", "none") == "none":
        return {"kind": "other", "confidence": 0.0}, None, text
    cands = filing.candidates(store.folders(conn), (text or "") + " " + filename)
    use: dict = {}
    try:   # the job is the document's hash: HMC meters its calls, and a read again reuses it
        raw = models.extract(value, hint, cands, persons.names(conn), text=text, images=images, use=use,
                             job="doc:" + hashlib.sha256(data).hexdigest())
    except models.Off:   # HMC's model for the purpose went off since the value was pulled
        return {"kind": "other", "confidence": 0.0}, None, text
    return filing.normalise(raw, cands, lambda name: persons.resolve(conn, name)), use.get("model") or models.label(value), text


def _ocr(conn, images: list[bytes]) -> str | None:
    """The pages' text by the `ocr` purpose, or None when it is off or found too few words
    (a photo of a thing, not a letter): then `vision.extract` reads the pictures."""
    try:
        t = ocr.text(models.purpose("ocr"), images)
    except ocr.Off:
        return None
    except Exception as e:   # a page the engine chokes on: the pictures go to vision.extract
        log.warning("ocr failed: %s", type(e).__name__)
        return None
    return t if len("".join(t.split())) >= reader.MIN_CHARS * len(images) else None


def _pdf_text(data: bytes) -> str | None:
    try:
        return reader.pdf_text(data)
    except reader.Unreadable:
        return None


class Worker:
    def __init__(self, path: Path, root: Path, data_dir: Path):
        self.path, self.root, self.data_dir = path, root, data_dir
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._scanned = 0.0
        self.rescan = threading.Event()
        self._embed_at = 0.0

    def start(self) -> None:
        conn = db.connect(self.path)
        conn.execute("UPDATE item SET state = 'waiting' WHERE state = 'reading'")
        if n := store.restore_readings(conn):
            log.info("%s readings restored from the same bytes", n)
        self._thread = threading.Thread(target=self._loop, args=(conn,), name="hmarchivist-worker", daemon=True)
        self._thread.start()

    def wake(self, rescan: bool = False) -> None:
        if rescan:
            self.rescan.set()
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        if self._thread:
            self._thread.join(timeout=10)

    def _scan_due(self, conn) -> bool:
        every = settings.value(settings.SCAN_MINUTES) * 60
        return self.rescan.is_set() or time.monotonic() - self._scanned >= every or not self._scanned

    def _describe(self, conn) -> bool:
        """A new folder's proposed description, before the migration's next file: the person who
        made the folder is waiting to see it. A model that does not answer is left a minute."""
        if time.monotonic() < self._embed_at:
            return False
        try:
            return notes.propose_one(conn) is not None
        except models.Unavailable as e:
            log.warning("folder description: %s", e)
            self._embed_at = time.monotonic() + EMBED_BACKOFF
            return False

    def _read_here(self, conn) -> bool:
        """One file a person put into the layout, read where it lies (store.read_here). Nothing is read
        while the text model is off, and one that does not answer is left a minute."""
        if time.monotonic() < self._embed_at or models.purpose("text.extract").get("backend", "none") == "none":
            return False
        try:
            return store.read_here(conn, self.root, lambda data, mime, name: read(conn, data, mime, None, name)) is not None
        except models.Unavailable as e:
            log.warning("reading in place: %s", e)
            self._embed_at = time.monotonic() + EMBED_BACKOFF
            return False

    def _embed(self, conn) -> bool:
        """One document's vector; True when there may be another. A model that does not answer is left
        alone for a minute: one down for an hour must not be asked every two seconds."""
        if time.monotonic() < self._embed_at:
            return False
        try:
            return routing.embed_one(conn) is not None
        except models.Unavailable as e:
            log.warning("embedding: %s", e)
            self._embed_at = time.monotonic() + EMBED_BACKOFF
            return False

    def _loop(self, conn) -> None:
        # Below the pages in the CPU queue: on Linux a nice value is a thread's, and the threads it
        # starts (onnxruntime's pool) inherit it, so reading yields to a person waiting for a page.
        try:
            os.setpriority(os.PRIO_PROCESS, threading.get_native_id(), 10)
        except (AttributeError, OSError):
            pass
        while not self._stop.is_set():
            try:
                if self._scan_due(conn):
                    self.rescan.clear()
                    self._scanned = time.monotonic()
                    if layout.fresh(conn, self.root):
                        log.info("layout made in the empty archive")
                    log.info("scan: %s", store.scan(conn, self.root))
                    continue
                if read_one(conn, self.root, self.data_dir) is not None:
                    continue
                if self._read_here(conn):
                    continue
                if self._describe(conn):
                    continue
                if proposal.run_one(conn):
                    continue
                if migrate.run_finish(conn, self.root, self.data_dir):
                    continue
                if migrate.step(conn, self.root) is not None:
                    continue
                if store.index_text_one(conn, self.root, _pdf_text) is not None:
                    continue
                if self._embed(conn):
                    continue
            except Exception as e:   # one bad document or a sick disk must never stop the queue
                log.exception("worker")
                try:
                    conn.execute("INSERT INTO scan (id, error) VALUES (1, ?) ON CONFLICT(id) DO UPDATE SET "
                                 "error = excluded.error", (f"{type(e).__name__}: {e}"[:300],))
                except Exception:
                    pass
            self._wake.wait(IDLE)
            self._wake.clear()
