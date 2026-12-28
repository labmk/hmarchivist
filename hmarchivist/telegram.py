"""Telegram as an input, not a control panel (hmkit blocks/telegram.md; mechanics are hmbi's, in
sqlite3 and threads instead of SQLAlchemy and asyncio).

Receive, process, reply, and nothing else: a person sends a PDF, a JPEG, a PNG or a photo of a
document to the bot and it is filed like any upload (`store.add(..., via="bot")`). No verbs, no menu.

How the pieces fit, and why each is the way it is:

- **One gate.** `bot_token()` is the only place a token comes from, and it answers None while the bot
  is off: `HMARCHIVIST_TELEGRAM_BOT=off`, or the off switch of Plugins, Telegram in HMC. "Off" keeps
  the token (a credential someone entered by hand) and blocks every call: `Bot.call` checks the
  switch again, so a code path that forgets the gate still makes no request. A switch checked only by
  the poller lets replies through.
- **The poll loop only records.** One transaction saves a batch of updates as `tg_job` rows and the
  next offset, so a slow download cannot stall polling, a crash after the commit loses nothing, and a
  crash before it receives the same batch again into rows that already exist (UNIQUE `update_id`).
  A worker runs the jobs.
- **A chat is approved by the household's admin, not linked by a person.** The bot belongs to the
  instance (hmkit blocks/plugins.md): a private chat that writes is recorded `waiting` and told so,
  and the admin approves it in HMC (Plugins, Telegram) saying whom its documents concern. A group is
  never answered: whoever added the bot there would decide whose archive the room feeds. The rows are
  in the database because the poller container records and the web container's menu decides.
- **One reply per quiet chat, not one per file.** Every outcome is a `tg_reply` row; a digest is sent
  when the chat has been quiet for `QUIET` seconds. `digest()` is a plain function of those rows.
- **An album is one drop.** Messages with one `media_group_id` are held until the group is quiet,
  then handled together; its photos become one PDF, one item, instead of six unrelated pictures.
- **HTML, never Markdown, and every value escaped.** One unescaped `&` in a file name makes Telegram
  answer 400 and the message is lost without any error the person can see.

Documents transit Telegram's servers: docs/user.md, "Telegram and what it sees".
"""
from __future__ import annotations

import dataclasses
import hashlib
import html
import io
import json
import logging
import os
import sqlite3
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import db, errors, filing, logscrub, mount, plugins, reader, seal, store

log = logging.getLogger("hmarchivist.telegram")

API = "https://api.telegram.org"
# The bot wears the app's icon: the icon as Telegram takes a profile photo, a
# square JPG, and the plugin key holding "<token fingerprint>:<photo sha>" of the photo last set.
PHOTO = Path(__file__).with_name("static") / "bot.jpg"
PHOTO_KEY = "telegram.photo"
TOKEN_KEY = "telegram.token"      # the plugin row of the sealed token (plugins.py)
OFF_KEY = "telegram.off"          # "1" while the admin switched the bot off in Plugins
ENV_TOKEN = "HMARCHIVIST_TELEGRAM_TOKEN"   # the deploy secret, used when nothing else holds a token
MAX_FILE = 20 * 1024 * 1024    # what getFile hands a bot: a product limit, so the person is told
MAX_WAITING = 20               # chats that wrote and wait for approval; the oldest goes
QUIET = 20                     # s of silence before a chat gets its digest
GROUP_QUIET = 5                # s of silence before an album is handled
TOKEN_EVERY = 30               # s between re-reads of the token (the admin changes it under the loop)
POLL_TIMEOUT = 25              # s of long poll; the read timeout outlasts it
STALE_AFTER = 180              # s without a heartbeat before the poller counts as wedged
ACCEPTS = {"application/pdf": ".pdf", "image/jpeg": ".jpg", "image/png": ".png"}
MESSAGE_MAX = 3800             # of Telegram's 4096, leaving room for the closing line
NAMES_MAX = 20                 # file names listed in a digest before "and N more"


class TelegramError(Exception):
    """The Bot API said no, or did not answer. Never carries a URL, which holds the token."""

    def __init__(self, message: str, code: int = 0, parameters: dict | None = None):
        super().__init__(message)
        self.code, self.parameters = code, parameters or {}


class BotOff(TelegramError):
    """HMARCHIVIST_TELEGRAM_BOT=off: no call is made."""


class TooBig(Exception):
    pass


# --- the gate ---------------------------------------------------------------------------------

def bot_disabled(conn: sqlite3.Connection | None = None) -> bool:
    """True when the bot neither polls nor sends and keeps its token, so turning it back on is a switch,
    not re-entering a credential: HMARCHIVIST_TELEGRAM_BOT=off (every bot but
    hmeme's off for now, hmbi 1.15.0 has the same switch), or the admin's off switch in Plugins."""
    if os.environ.get("HMARCHIVIST_TELEGRAM_BOT", "").strip().lower() == "off":
        return True
    return conn is not None and plugins.get(conn, OFF_KEY) == "1"


def bot_token(conn: sqlite3.Connection) -> str | None:
    """The token every Telegram call uses; None while the bot is off or has none. The one the admin
    stored in Plugins, else the deploy secret."""
    if bot_disabled(conn):
        return None
    try:
        stored = plugins.secret(conn, TOKEN_KEY)
    except seal.Unreadable:
        stored = None
    if stored:
        return stored.strip() or None
    return os.environ.get(ENV_TOKEN, "").strip() or None


def poller_is_external() -> bool:
    """True when the poller runs in its own container (a wedged long poll against a third party must
    not take the web UI down). The web process then never polls: one `getUpdates` consumer per
    token, and a second one on the same token breaks the first. Unset means in-process, which is
    what a single-container run and the tests use."""
    return os.environ.get("HMARCHIVIST_TELEGRAM_POLLER", "").strip().lower() == "external"


def fingerprint(token: str | None) -> str | None:
    return hashlib.sha256(token.encode()).hexdigest()[:12] if token else None


# --- the Bot API ------------------------------------------------------------------------------

def _http(url: str, data: bytes | None = None, timeout: float = 30, content_type: str | None = None
          ) -> tuple[int, bytes]:
    """The one function that touches the network (tests replace it). The Bot API answers a failure
    with a JSON body, so an HTTP error is returned, not raised; a network error is a TelegramError
    that names the kind of failure and never the URL."""
    req = urllib.request.Request(url, data=data, method="POST" if data is not None else "GET",
                                 headers={"Content-Type": content_type} if content_type else {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except (urllib.error.URLError, OSError) as e:
        raise TelegramError(f"network error: {type(e).__name__}") from None


def _result(status: int, body: bytes):
    """The Bot API's answer: its `result`, or a TelegramError with its description."""
    try:
        data = json.loads(body)
    except ValueError:
        data = {}
    if not isinstance(data, dict) or not data.get("ok"):
        data = data if isinstance(data, dict) else {}
        raise TelegramError(str(data.get("description") or f"HTTP {status}"), int(data.get("error_code") or status),
                            data.get("parameters") or {})
    return data["result"]


class Bot:
    def __init__(self, token: str, conn: sqlite3.Connection | None = None):
        self.token, self.conn = token, conn

    def call(self, method: str, params: dict | None = None, timeout: float = 30):
        if bot_disabled(self.conn):   # the gate again: a path that forgot bot_token() still makes no request
            raise BotOff("the Telegram bot is off")
        status, body = _http(f"{API}/bot{self.token}/{method}", json.dumps(params or {}).encode(), timeout,
                             "application/json")
        return _result(status, body)

    def set_photo(self, jpg: bytes) -> None:
        """setMyProfilePhoto: a static photo is uploaded as a new file in multipart, named by attach://."""
        if bot_disabled(self.conn):
            raise BotOff("the Telegram bot is off")
        b = "hm" + hashlib.sha256(jpg).hexdigest()[:24]
        body = (f'--{b}\r\nContent-Disposition: form-data; name="photo"\r\n\r\n'
                + json.dumps({"type": "static", "photo": "attach://icon"})
                + f'\r\n--{b}\r\nContent-Disposition: form-data; name="icon"; filename="icon.jpg"\r\n'
                  f'Content-Type: image/jpeg\r\n\r\n').encode() + jpg + f"\r\n--{b}--\r\n".encode()
        _result(*_http(f"{API}/bot{self.token}/setMyProfilePhoto", body, 60, f"multipart/form-data; boundary={b}"))

    def get_me(self) -> dict:
        return self.call("getMe")


    def get_updates(self, offset: int, timeout: int = POLL_TIMEOUT) -> list[dict]:
        # The read timeout must outlast the long poll, or every quiet poll ends in an error.
        params = {"limit": 100, "timeout": timeout, "allowed_updates": ["message"]}
        if offset:
            params["offset"] = offset
        return self.call("getUpdates", params, timeout=timeout + 15)

    def send_message(self, chat_id: int, text: str) -> dict:
        return self.call("sendMessage", {"chat_id": chat_id, "text": text, "parse_mode": "HTML",
                                         "disable_web_page_preview": True})

    def fetch(self, file_id: str, size: int | None = None) -> bytes:
        """A file's bytes, or TooBig: getFile refuses what is over 20 MB, and a person is told."""
        if size and size > MAX_FILE:
            raise TooBig()
        try:
            info = self.call("getFile", {"file_id": file_id})
        except TelegramError as e:
            if "too big" in str(e).lower():
                raise TooBig() from None
            raise
        if (info.get("file_size") or 0) > MAX_FILE:
            raise TooBig()
        if not info.get("file_path"):
            raise TelegramError("no file path")
        if bot_disabled(self.conn):
            raise BotOff("the Telegram bot is off")
        status, body = _http(f"{API}/file/bot{self.token}/{info['file_path']}", None, 60)
        if status != 200:
            raise TelegramError(f"download answered HTTP {status}", status)
        if len(body) > MAX_FILE:
            raise TooBig()
        return body


def bot_for(conn: sqlite3.Connection) -> Bot | None:
    token = bot_token(conn)
    return Bot(token, conn) if token else None


class Tokens:
    """A thread's bot, re-read from the database every TOKEN_EVERY seconds: a token or a switch the admin
    changes in Plugins reaches the poller container without a restart (blocks/telegram.md, "Run the
    poller in its own container")."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self._bot, self._at, self._fp = None, -TOKEN_EVERY, None

    def bot(self) -> Bot | None:
        if time.monotonic() - self._at >= TOKEN_EVERY:
            self._at = time.monotonic()
            token = bot_token(self.conn)
            if fingerprint(token) != self._fp:
                self._fp, self._bot = fingerprint(token), Bot(token, self.conn) if token else None
        return self._bot


# --- one message, parsed ----------------------------------------------------------------------

@dataclasses.dataclass
class Msg:
    update_id: int
    message_id: int
    chat_id: int
    chat_type: str
    date: int
    sender: str
    text: str
    caption: str
    group: str | None
    file: dict | None       # {id, name, size, mime, kind: document|photo}


def parse(update: dict) -> Msg | None:
    """A Bot API update as a Msg; None for anything but a plain `message`. A document wins over a
    photo when a message has both (Telegram recompresses photos and strips what is evidence); a
    photo is its largest size."""
    m = update.get("message") if isinstance(update, dict) else None
    if not isinstance(m, dict) or not isinstance(m.get("chat"), dict) or "message_id" not in m:
        return None
    who = m.get("from") or {}
    name = " ".join(x for x in (who.get("first_name"), who.get("last_name")) if x) or (
        f"@{who['username']}" if who.get("username") else "Telegram")
    file = None
    doc, photos = m.get("document"), m.get("photo")
    if isinstance(doc, dict) and doc.get("file_id"):
        file = {"id": doc["file_id"], "name": doc.get("file_name") or "", "size": doc.get("file_size") or 0,
                "mime": doc.get("mime_type") or "", "kind": "document"}
    elif isinstance(photos, list) and photos:
        best = max((p for p in photos if isinstance(p, dict) and p.get("file_id")),
                   key=lambda p: (p.get("file_size") or 0, (p.get("width") or 0) * (p.get("height") or 0)), default=None)
        if best:
            file = {"id": best["file_id"], "name": "", "size": best.get("file_size") or 0, "mime": "image/jpeg",
                    "kind": "photo"}
    grp = m.get("media_group_id")
    return Msg(update_id=int(update.get("update_id") or 0), message_id=int(m["message_id"]),
               chat_id=int(m["chat"]["id"]), chat_type=str(m["chat"].get("type") or ""), date=int(m.get("date") or 0),
               sender=" ".join(name.split())[:80], text=str(m.get("text") or ""), caption=str(m.get("caption") or ""),
               group=str(grp) if grp else None, file=file)


# --- the poll loop's one write ------------------------------------------------------------------

def record_updates(conn: sqlite3.Connection, updates: list[dict], now: int | None = None) -> int:
    """Each private message as a job, and the next offset, in ONE transaction. A group's or a
    channel's message is never queued: the bot stays silent there rather than telling a room to wait. Returns the jobs queued."""
    now = int(time.time()) if now is None else now
    queued = 0
    with db.tx(conn):
        for u in updates:
            m = parse(u)
            if m is None or m.chat_type != "private":
                continue
            cur = conn.execute("INSERT OR IGNORE INTO tg_job (update_id, chat_id, grp, at, payload) VALUES (?, ?, ?, ?, ?)",
                               (m.update_id, m.chat_id, m.group, now, json.dumps(u["message"])))
            queued += cur.rowcount
        if updates:
            conn.execute("UPDATE tg_state SET next_offset = ? WHERE id = 1",
                         (max(int(u.get("update_id") or 0) for u in updates) + 1,))
        conn.execute("UPDATE tg_state SET polled_at = ?, error = NULL WHERE id = 1", (now,))
    return queued


def note_error(conn: sqlite3.Connection, e: Exception) -> None:
    """The last poll's failure, as text a person may read: the kind and the Bot API's own words,
    scrubbed (an error can repeat a URL)."""
    conn.execute("UPDATE tg_state SET error = ? WHERE id = 1",
                 (logscrub.scrub(f"{type(e).__name__}: {e}")[:300],))


def poll_once(conn: sqlite3.Connection, bot: Bot, timeout: int = POLL_TIMEOUT) -> int:
    offset = conn.execute("SELECT next_offset FROM tg_state WHERE id = 1").fetchone()[0]
    return record_updates(conn, bot.get_updates(offset, timeout))


def token_changed(conn: sqlite3.Connection, bot: Bot | None) -> None:
    """A different bot has its own update ids: the old offset could skip all of its messages, so a
    changed token starts from 0, and the new bot's name is fetched."""
    fp = fingerprint(bot.token if bot else None)
    row = conn.execute("SELECT bot_fp FROM tg_state WHERE id = 1").fetchone()
    if row["bot_fp"] == fp:
        return
    conn.execute("UPDATE tg_state SET next_offset = 0, bot = NULL, bot_fp = ?, error = NULL, polled_at = NULL "
                 "WHERE id = 1", (fp,))
    if bot:
        bot_username(conn, bot)


def ensure_photo(conn: sqlite3.Connection, bot: Bot | None) -> bool:
    """The bot wears the app's icon (PHOTO): set when the poller first sees a token, so at enroll and for
    a bot connected before, once per token and photo. Whether it was set now; a refusal raises
    TelegramError and is asked again when the token is next seen (a restart)."""
    if bot is None or not PHOTO.exists():
        return False
    jpg = PHOTO.read_bytes()
    mark = f"{fingerprint(bot.token)}:{hashlib.sha256(jpg).hexdigest()[:12]}"
    if plugins.get(conn, PHOTO_KEY) == mark:
        return False
    bot.set_photo(jpg)
    plugins.put(conn, PHOTO_KEY, mark)
    return True


def bot_username(conn: sqlite3.Connection, bot: Bot | None = None) -> str | None:
    """The bot's @name, kept with the token's fingerprint so a new token forgets it. The poller fetches
    it (`token_changed`)."""
    bot = bot or bot_for(conn)
    if bot is None:
        return None
    fp = fingerprint(bot.token)
    row = conn.execute("SELECT bot, bot_fp FROM tg_state WHERE id = 1").fetchone()
    if row["bot"] and row["bot_fp"] == fp:
        return row["bot"]
    try:
        name = bot.get_me().get("username")
    except TelegramError as e:
        log.warning("getMe failed: %s", e)
        return None
    if name:
        conn.execute("UPDATE tg_state SET bot = ?, bot_fp = ? WHERE id = 1", (name, fp))
    return name


# --- the household's chats -------------------------------------------------------------------------

def note_waiting(conn: sqlite3.Connection, chat_id: int, name: str, now: int | None = None) -> None:
    """A private chat that is not approved wrote: it is listed `waiting` for the admin (its name as Telegram
    calls the sender, when it last wrote). At most MAX_WAITING wait, the oldest first out, so a stranger
    writing to a public bot cannot fill the list. An approved chat stays as it is."""
    now = int(time.time()) if now is None else now
    with db.tx(conn):
        conn.execute("INSERT INTO tg_chat (chat_id, name, state, seen_at) VALUES (?, ?, 'waiting', ?) "
                     "ON CONFLICT(chat_id) DO UPDATE SET name = excluded.name, seen_at = excluded.seen_at "
                     "WHERE state = 'waiting'", (chat_id, name, now))
        conn.execute("DELETE FROM tg_chat WHERE state = 'waiting' AND chat_id NOT IN "
                     "(SELECT chat_id FROM tg_chat WHERE state = 'waiting' ORDER BY seen_at DESC, rowid DESC LIMIT ?)",
                     (MAX_WAITING,))


def approve(conn: sqlite3.Connection, chat_id: int, added_by: str, concerns: list[str] | None,
            now: int | None = None) -> None:
    """The admin approves the chat (or changes whom an approved one concerns): what it sends is filed as
    `added_by`, the admin who acted in HMC, about `concerns` (runtime.household_concerns)."""
    row = conn.execute("SELECT state FROM tg_chat WHERE chat_id = ?", (chat_id,)).fetchone()
    if row is None:
        raise errors.NotFound()
    now = int(time.time()) if now is None else now
    if row["state"] == "waiting":
        conn.execute("UPDATE tg_chat SET state = 'approved', added_by = ?, linked_at = ?, concerns = ? WHERE chat_id = ?",
                     (added_by, now, json.dumps(concerns or [added_by]), chat_id))
    else:
        conn.execute("UPDATE tg_chat SET concerns = ? WHERE chat_id = ?", (json.dumps(concerns or [added_by]), chat_id))


def revoke(conn: sqlite3.Connection, chat_id: int) -> None:
    """Forget the chat, waiting or approved. What it filed stays; a chat that writes again waits again."""
    if conn.execute("DELETE FROM tg_chat WHERE chat_id = ?", (chat_id,)).rowcount == 0:
        raise errors.NotFound()


def chats(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute("SELECT * FROM tg_chat ORDER BY state, seen_at DESC").fetchall()


def concerns_of(conn: sqlite3.Connection, chat_id: int) -> list[str]:
    """Whom an approved chat's documents are about, the admin who approved it when the row names none."""
    row = conn.execute("SELECT concerns, added_by FROM tg_chat WHERE chat_id = ?", (chat_id,)).fetchone()
    return json.loads(row["concerns"]) if row and row["concerns"] else [row["added_by"]] if row else []


def person_of(conn: sqlite3.Connection, chat_id: int) -> str | None:
    """The handle an approved chat files as (the admin who approved it), else None: a waiting chat files
    nothing. Not checked against HMC's people: the admin who approved it may have left, and the household's
    chat goes on (the instance owns the plugin, not the person)."""
    row = conn.execute("SELECT added_by FROM tg_chat WHERE chat_id = ? AND state = 'approved'", (chat_id,)).fetchone()
    return row["added_by"] if row else None


# --- words (HTML: only <b> and <code>, every value escaped) ---------------------------------------

def esc(v) -> str:
    return html.escape(str(v), quote=False)


HELP = ("Send me a document (PDF, JPEG or PNG) or a photo of one and it is filed into the archive. "
        "Send it as a <b>file</b> rather than a photo when the quality matters: Telegram shrinks photos. "
        "Keep identity documents (passport, ID card) out of this chat: Telegram's servers carry what is sent.")
UNLINKED = (f"This chat waits until the household's admin approves it in HMC: Apps, {html.escape(mount.DISPLAY)}, Plugins, "
            "Telegram. Send again afterwards.")


def digest(rows: list[dict]) -> str:
    """The one answer a chat gets after it went quiet: what was filed and what was not, as HTML.
    A plain function of the `tg_reply` rows (outcome, name), so a test needs no bot token."""
    by: dict[str, list[str]] = {}
    for r in rows:
        by.setdefault(r["outcome"], []).append(r["name"])
    out: list[str] = []

    def names(items: list[str]) -> str:
        shown = [f"• <code>{esc(n[:80])}</code>" for n in items[:NAMES_MAX] if n]
        more = len(items) - NAMES_MAX
        return "\n".join(shown) + (f"\nand {more} more" if more > 0 else "")

    if by.get("filed"):
        n = len(by["filed"])
        out.append(f"<b>{n} filed into the archive</b>\n{names(by['filed'])}".rstrip())
    if by.get("duplicate"):
        n = len(by["duplicate"])
        out.append(f"{n} already in the archive:\n{names(by['duplicate'])}")
    if by.get("toobig"):
        out.append("Too big for a bot to fetch (Telegram allows 20 MB). "
                   f"Upload in {html.escape(mount.DISPLAY)} instead:\n"
                   + names(by["toobig"]))
    if by.get("unsupported"):
        out.append("Not taken, only PDF, JPEG and PNG are:\n" + names(by["unsupported"]))
    if by.get("failed"):
        out.append("Could not be fetched, send again later:\n" + names(by["failed"]))
    if by.get("unlinked"):
        out.append(UNLINKED)
    if by.get("help") and not out:
        out.append(HELP)
    text = "\n\n".join(out) or HELP
    return text if len(text) <= MESSAGE_MAX else text[:MESSAGE_MAX].rsplit("\n", 1)[0] + "\n…"


def _reply_row(conn, chat_id: int, outcome: str, name: str = "", now: int | None = None) -> None:
    conn.execute("INSERT INTO tg_reply (chat_id, at, outcome, name) VALUES (?, ?, ?, ?)",
                 (chat_id, int(time.time()) if now is None else now, outcome, name))


def flush_replies(conn: sqlite3.Connection, bot: Bot | None, now: int | None = None) -> int:
    """Send the digest to every chat that has been quiet for QUIET seconds. A send that fails keeps
    its rows for two more tries (a network blip), then drops them: the files are filed either way,
    and the person sees them in the app. -> digests sent."""
    if bot is None:
        return 0
    now = int(time.time()) if now is None else now
    sent = 0
    for c in conn.execute("SELECT chat_id FROM tg_reply GROUP BY chat_id HAVING max(at) <= ?", (now - QUIET,)).fetchall():
        rows = [dict(r) for r in conn.execute("SELECT * FROM tg_reply WHERE chat_id = ? ORDER BY id", (c["chat_id"],))]
        ids = [r["id"] for r in rows]
        marks = ",".join("?" * len(ids))
        try:
            bot.send_message(c["chat_id"], digest(rows))
        except BotOff:
            return sent
        except TelegramError as e:
            log.warning("digest to a chat failed: %s", e)
            if e.code in (400, 403) or max(r["tries"] for r in rows) >= 2:   # blocked, or the text was refused
                conn.execute(f"DELETE FROM tg_reply WHERE id IN ({marks})", ids)
            else:
                conn.execute(f"UPDATE tg_reply SET tries = tries + 1 WHERE id IN ({marks})", ids)
            continue
        conn.execute(f"DELETE FROM tg_reply WHERE id IN ({marks})", ids)
        sent += 1
    return sent


# --- running the jobs ---------------------------------------------------------------------------

def next_batch(conn: sqlite3.Connection, now: int | None = None) -> list[sqlite3.Row]:
    """The next jobs to run: one message, or a whole album once it has been quiet for GROUP_QUIET
    seconds (its photos arrive as separate updates, possibly in separate polls)."""
    now = int(time.time()) if now is None else now
    rows = conn.execute("SELECT * FROM tg_job WHERE state = 'new' ORDER BY id").fetchall()
    for r in rows:
        if r["grp"] is None:
            return [r]
        group = [x for x in rows if x["grp"] == r["grp"] and x["chat_id"] == r["chat_id"]]
        if now - max(x["at"] for x in group) >= GROUP_QUIET:
            return group
    return []


def _images_to_pdf(images: list[bytes]) -> bytes:
    """An album of photographed pages as one PDF, one page each, in the order sent."""
    from PIL import Image
    pages = []
    for b in images:
        im = Image.open(io.BytesIO(b))
        if im.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", im.size, "white")
            bg.paste(im.convert("RGBA"), mask=im.convert("RGBA").split()[-1])
            im = bg
        pages.append(im.convert("RGB") if im.mode != "RGB" else im)
    out = io.BytesIO()
    pages[0].save(out, "PDF", save_all=True, append_images=pages[1:], resolution=150.0)
    return out.getvalue()


def _name(msg: Msg, mime: str, caption: str) -> str:
    """The file's own name, else the caption, else nothing: Telegram renames files on its side."""
    ext = ACCEPTS.get(mime, "")
    base = filing.clean(msg.file["name"]) if msg.file and msg.file["name"] else ""
    if not base and caption:
        base = filing.clean(caption)[:100]
    if not base:
        return f"telegram-{msg.message_id}{ext}"
    return base if base.lower().endswith(ext) or "." in base[-5:] else base + ext


def run_batch(conn: sqlite3.Connection, data_dir: Path, bot: Bot, jobs: list[sqlite3.Row], wake=None,
              now: int | None = None) -> None:
    """Handle one message or one album. Never raises: a job that fails is marked failed and the
    person is told once, because a worker that dies on one bad message answers none after it."""
    ids = [j["id"] for j in jobs]
    try:
        msgs = [m for m in (parse({"update_id": 0, "message": json.loads(j["payload"])}) for j in jobs) if m]
        outcomes = _handle(conn, data_dir, bot, msgs, wake, now)
        state, err = "done", None
    except BotOff:
        return   # the jobs wait; nothing was sent
    except Exception as e:   # a bug or a sick disk must not stop the queue
        log.exception("telegram job")
        outcomes, state, err = [("failed", "")], "failed", logscrub.scrub(f"{type(e).__name__}: {e}")[:300]
    chat = jobs[0]["chat_id"]
    marks = ",".join("?" * len(ids))
    with db.tx(conn):
        for outcome, name in outcomes:
            _reply_row(conn, chat, outcome, name, now)
        conn.execute(f"UPDATE tg_job SET state = ?, error = ? WHERE id IN ({marks})", (state, err, *ids))


def _handle(conn, data_dir: Path, bot: Bot, msgs: list[Msg], wake, now) -> list[tuple[str, str]]:
    if not msgs:
        return []
    msgs = sorted(msgs, key=lambda m: m.message_id)   # an album's pages in the order they were sent
    first = msgs[0]
    if first.chat_type != "private":   # the poller never queues one: the second gate
        return []
    sub = person_of(conn, first.chat_id)
    if sub is None:   # anything a chat not approved writes, /start included, puts it on the admin's list
        note_waiting(conn, first.chat_id, first.sender, now)
        return [("unlinked", "")]
    files = [m for m in msgs if m.file]
    if not files:
        return [("help", "")]
    caption = next((m.caption for m in msgs if m.caption), "")
    got: list[tuple[Msg, str, bytes]] = []
    out: list[tuple[str, str]] = []
    for m in files:
        label = _name(m, m.file["mime"], caption if len(files) == 1 else "")
        try:
            data = bot.fetch(m.file["id"], m.file["size"])
        except TooBig:
            out.append(("toobig", label))
            continue
        except BotOff:
            raise
        except TelegramError as e:
            log.warning("download failed: %s", e)
            out.append(("failed", label))
            continue
        mime = reader.sniff(data)   # the bytes, not Telegram's word for them
        if mime not in ACCEPTS:
            out.append(("unsupported", label))
            continue
        got.append((m, mime, data))
    pages = [g for g in got if g[1] in ("image/jpeg", "image/png")]
    docs = [(m, mime, data, None) for m, mime, data in got]
    if len(msgs) > 1 and len(pages) >= 2:   # an album of pictures is one document
        stamp = time.strftime("%Y-%m-%d", time.gmtime(first.date or time.time()))
        name = (filing.clean(caption)[:100] if caption else f"Telegram album {stamp}") + ".pdf"
        docs = [d for d in docs if d[:3] not in pages]
        docs.append((pages[0][0], "application/pdf", _images_to_pdf([d for _, _, d in pages]), name))
    new = False
    for m, mime, data, name in docs:
        name = name or _name(m, mime, caption if len(files) == 1 else "")
        row, dup = store.add(conn, data_dir, sub, data, name, mime, None, "bot", m.sender, concerns_of(conn, first.chat_id))
        out.append(("duplicate" if dup else "filed", row["filename"]))
        new = new or not dup
    if new and wake:
        wake()
    return out


def work_once(conn: sqlite3.Connection, data_dir: Path, bot: Bot | None, wake=None, now: int | None = None) -> int:
    """Run the next batch of jobs; the number of jobs run (0 when none is ready, or no bot)."""
    if bot is None:
        return 0
    jobs = next_batch(conn, now)
    if jobs:
        run_batch(conn, data_dir, bot, jobs, wake, now)
    return len(jobs)


def prune(conn: sqlite3.Connection, now: int | None = None) -> None:
    """Finished jobs hold a person's message text and file ids: three days is enough to dedupe a
    re-delivered update, then they go."""
    now = int(time.time()) if now is None else now
    conn.execute("DELETE FROM tg_job WHERE state != 'new' AND at < ?", (now - 3 * 86400,))


# --- the heartbeat and the light ------------------------------------------------------------------

def heartbeat_path(data_dir: Path) -> Path:
    return Path(data_dir) / "poller.alive"


def beat(data_dir: Path) -> None:
    try:
        heartbeat_path(data_dir).touch()
    except OSError:
        pass


def alive(data_dir: Path) -> bool:
    """A heartbeat touched only while the poll loop is cycling: a wedged `getUpdates` is exactly a
    process that still exists. The probe (`python -m hmarchivist.poller --alive`) and the Rules
    page both read it, from the data volume the two containers share."""
    try:
        return time.time() - heartbeat_path(data_dir).stat().st_mtime < STALE_AFTER
    except OSError:
        return False


def status(conn: sqlite3.Connection, data_dir: Path) -> tuple[str, str]:
    """Telegram's state in HMC's Plugins, Telegram: (good|fair|bad, words)."""
    if bot_disabled(conn):
        return "fair", "Switched off; the token is kept"
    if not bot_token(conn):
        return "fair", "No bot token yet: add it in Plugins, Telegram"
    st = conn.execute("SELECT polled_at, error FROM tg_state WHERE id = 1").fetchone()
    if st["error"]:
        return "bad", f"The last poll failed: {st['error']}"
    if not alive(data_dir):
        return "bad", "The poller is not running"
    return "good", "Receiving documents" + (f", last asked Telegram {_ago(st['polled_at'])}" if st["polled_at"] else "")


def _ago(ts: int) -> str:
    s = max(0, int(time.time()) - ts)
    return f"{s} s ago" if s < 120 else f"{s // 60} min ago"


# --- the two loops ------------------------------------------------------------------------------------

class Intake:
    """The poll loop and the worker, each in a thread with its own SQLite connection. In the pod this
    runs in the poller container (`python -m hmarchivist.poller`); the web container runs it only
    when HMARCHIVIST_TELEGRAM_POLLER is not `external` (a single-container run, and the tests)."""

    def __init__(self, path: Path, data_dir: Path, wake=None):
        self.path, self.data_dir, self.wake = Path(path), Path(data_dir), wake
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        for fn in (self._poll_loop, self._work_loop):
            t = threading.Thread(target=fn, name=f"hmarchivist-{fn.__name__.strip('_')}", daemon=True)
            t.start()
            self._threads.append(t)

    def stop(self) -> None:
        self._stop.set()
        for t in self._threads:
            t.join(timeout=10)

    def _beat(self) -> None:
        beat(self.data_dir)

    def _poll_loop(self) -> None:
        if not db.wait_for_schema(self.path, self._stop, self._beat):
            return
        conn = db.connect(self.path, migrate_schema=False)
        tokens, current = Tokens(conn), "unset"
        while not self._stop.is_set():
            self._beat()
            try:
                bot = tokens.bot()
                if (bot.token if bot else None) != current:
                    current = bot.token if bot else None
                    token_changed(conn, bot)
                    try:
                        ensure_photo(conn, bot)
                    except TelegramError as e:
                        log.warning("setting the bot's photo failed: %s", logscrub.scrub(str(e)))
                if bot is None:
                    self._stop.wait(5)
                    continue
                poll_once(conn, bot)
            except BotOff:
                self._stop.wait(5)
            except Exception as e:   # one bad poll must not end the loop
                log.warning("poll failed: %s", logscrub.scrub(f"{type(e).__name__}: {e}"))
                try:
                    note_error(conn, e)
                except sqlite3.Error:
                    pass
                self._stop.wait(5)

    def _work_loop(self) -> None:
        if not db.wait_for_schema(self.path, self._stop):
            return
        conn = db.connect(self.path, migrate_schema=False)
        tokens = Tokens(conn)
        while not self._stop.is_set():
            busy = 0
            try:
                bot = tokens.bot()
                busy = work_once(conn, self.data_dir, bot, self.wake) + flush_replies(conn, bot)
                prune(conn)
            except Exception:
                log.exception("telegram worker")
            if not busy:
                self._stop.wait(1)
