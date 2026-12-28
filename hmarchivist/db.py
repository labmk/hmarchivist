"""SQLite store: WAL, numbered migrations, nothing else.

Ids that become `hm://hmarchivist/item/<id>` uris use AUTOINCREMENT: a plain INTEGER PRIMARY KEY
hands a deleted top row's id to the next row, and a uri must never name a second item (hmkit
contract/spec.md §11, HMC#10).

An `item` is one file the archive knows: one it filed (via ingest, ui, bot, mail) or one it found
in the tree (`existing`). `path` is relative to the archive root and NULL while the file still
waits in `/data/inbox`. `folder` is the learned taxonomy (docs/architecture.md, "Learning").
"""
from __future__ import annotations

import collections
import sqlite3
import time
from pathlib import Path

from . import snapshots

MIGRATIONS = [
    """
    CREATE TABLE settings (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        owner TEXT NOT NULL DEFAULT 'app',
        ref   TEXT
    );
    CREATE TABLE accounts (
        username            TEXT PRIMARY KEY,
        handle              TEXT UNIQUE,
        display             TEXT NOT NULL,
        email               TEXT,
        level               TEXT NOT NULL CHECK (level IN ('admin', 'user', 'off')),
        active              INTEGER NOT NULL DEFAULT 1,
        pw_hash             TEXT,
        governance_disabled INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE item (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        sha256       TEXT NOT NULL,
        path         TEXT,
        filename     TEXT NOT NULL,
        mime         TEXT NOT NULL,
        size         INTEGER NOT NULL,
        mtime        INTEGER,
        state        TEXT NOT NULL DEFAULT 'waiting'
                     CHECK (state IN ('waiting', 'reading', 'filed', 'failed', 'gone')),
        error        TEXT,
        via          TEXT NOT NULL CHECK (via IN ('existing', 'ingest', 'ui', 'bot', 'mail')),
        hint         TEXT,
        sender       TEXT,
        added_by     TEXT NOT NULL,
        added_at     INTEGER NOT NULL,
        filed_at     INTEGER,
        kind         TEXT,
        title        TEXT,
        counterparty TEXT,
        doc_date     TEXT,
        person       TEXT,
        summary      TEXT,
        language     TEXT,
        confidence   REAL,
        model        TEXT,
        filed_by     TEXT CHECK (filed_by IN ('model', 'rule', 'unsorted', 'person', 'tree')),
        text         TEXT
    );
    CREATE INDEX item_sha ON item(sha256);
    CREATE UNIQUE INDEX item_path ON item(path) WHERE path IS NOT NULL AND state != 'gone';
    CREATE INDEX item_state ON item(state, id);
    CREATE VIRTUAL TABLE item_fts USING fts5(filename, path, title, counterparty, summary, text,
                                              tokenize='unicode61 remove_diacritics 2');
    CREATE TABLE folder (
        path   TEXT PRIMARY KEY,
        depth  INTEGER NOT NULL,
        files  INTEGER NOT NULL DEFAULT 0,
        words  TEXT NOT NULL DEFAULT '',
        seen   INTEGER NOT NULL
    );
    CREATE TABLE rule (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        key          TEXT NOT NULL UNIQUE,
        counterparty TEXT NOT NULL,
        folder       TEXT NOT NULL,
        source       TEXT NOT NULL CHECK (source IN ('learned', 'manual')),
        active       INTEGER NOT NULL DEFAULT 1,
        hits         INTEGER NOT NULL DEFAULT 0,
        last_hit     INTEGER,
        created_by   TEXT NOT NULL,
        created_at   INTEGER NOT NULL
    );
    CREATE TABLE history (
        id      INTEGER PRIMARY KEY AUTOINCREMENT,
        item_id INTEGER NOT NULL,
        at      INTEGER NOT NULL,
        actor   TEXT NOT NULL,
        what    TEXT NOT NULL,
        detail  TEXT NOT NULL DEFAULT ''
    );
    CREATE INDEX history_item ON history(item_id, id);
    CREATE TABLE events (
        id     INTEGER PRIMARY KEY AUTOINCREMENT,
        at     INTEGER NOT NULL,
        type   TEXT NOT NULL CHECK (type IN ('added', 'removed')),
        sha256 TEXT,
        uri    TEXT NOT NULL,
        label  TEXT NOT NULL,
        person TEXT NOT NULL,
        via    TEXT NOT NULL CHECK (via IN ('ui', 'bot', 'ingest', 'mail'))
    );
    CREATE TABLE scan (
        id       INTEGER PRIMARY KEY CHECK (id = 1),
        at       INTEGER,
        took     REAL,
        files    INTEGER,
        error    TEXT
    );
    """,
    # 2: the Telegram bot (hmkit blocks/telegram.md). The poller records each update as a job and the
    # offset in one transaction; a worker runs the jobs. Codes, links and the replies still owed live
    # here too, because the web container issues a code and the poller container redeems it.
    """
    CREATE TABLE tg_state (
        id          INTEGER PRIMARY KEY CHECK (id = 1),
        next_offset INTEGER NOT NULL DEFAULT 0,
        polled_at   INTEGER,
        error       TEXT,
        bot         TEXT,
        bot_fp      TEXT
    );
    INSERT INTO tg_state (id) VALUES (1);
    CREATE TABLE tg_job (
        id        INTEGER PRIMARY KEY AUTOINCREMENT,
        update_id INTEGER NOT NULL UNIQUE,
        chat_id   INTEGER NOT NULL,
        grp       TEXT,
        at        INTEGER NOT NULL,
        payload   TEXT NOT NULL,
        state     TEXT NOT NULL DEFAULT 'new' CHECK (state IN ('new', 'done', 'failed')),
        error     TEXT
    );
    CREATE INDEX tg_job_state ON tg_job(state, id);
    CREATE TABLE tg_link (
        code_hash  TEXT PRIMARY KEY,
        username   TEXT NOT NULL,
        expires_at INTEGER NOT NULL
    );
    CREATE TABLE tg_chat (
        chat_id   INTEGER PRIMARY KEY,
        username  TEXT NOT NULL UNIQUE,
        linked_at INTEGER NOT NULL
    );
    CREATE TABLE tg_reply (
        id      INTEGER PRIMARY KEY AUTOINCREMENT,
        chat_id INTEGER NOT NULL,
        at      INTEGER NOT NULL,
        outcome TEXT NOT NULL CHECK (outcome IN ('filed', 'duplicate', 'toobig', 'unsupported', 'failed',
                                                  'unlinked', 'help')),
        name    TEXT NOT NULL DEFAULT '',
        tries   INTEGER NOT NULL DEFAULT 0
    );
    CREATE INDEX tg_reply_chat ON tg_reply(chat_id, at);
    """,
    # 3: mailboxes (docs/architecture.md, "Telegram and mail"). The password is Fernet-sealed (seal.py), never plain. `last_poll` is the
    # last attempt, good or bad; `uidvalidity` + `last_uid` are where the next poll resumes, and a changed
    # uidvalidity starts over from the last 7 days instead of the whole mailbox. `check_now` is the web
    # container's request to the poller container, which is another process.
    """
    CREATE TABLE mailbox (
        id          INTEGER PRIMARY KEY AUTOINCREMENT,
        owner       TEXT NOT NULL,
        preset      TEXT NOT NULL,
        host        TEXT NOT NULL,
        port        INTEGER NOT NULL,
        login       TEXT NOT NULL,
        password    TEXT NOT NULL,
        folder      TEXT NOT NULL DEFAULT 'INBOX',
        senders     TEXT NOT NULL DEFAULT '',
        last_poll   INTEGER,
        last_error  TEXT,
        last_note   TEXT,
        uidvalidity INTEGER,
        last_uid    INTEGER NOT NULL DEFAULT 0,
        check_now   INTEGER NOT NULL DEFAULT 1,
        created_at  INTEGER NOT NULL
    );
    CREATE INDEX mailbox_owner ON mailbox(owner);
    """,
    # 4: routing vectors (docs/architecture.md, "Routing"). One per item, made by the `embed.text` model
    # named in `model`; a vector of another model is ignored and made again, never mixed (spec.md §10).
    # float32, little endian, `dim` of them. The item's removal takes its vector.
    """
    CREATE TABLE vector (
        item_id INTEGER PRIMARY KEY REFERENCES item(id) ON DELETE CASCADE,
        model   TEXT NOT NULL,
        dim     INTEGER NOT NULL,
        data    BLOB NOT NULL
    );
    CREATE INDEX vector_model ON vector(model);
    """,
    # 5: the folder layout and the migration into it (docs/architecture.md, "Layout and migration").
    # `layout` (one row) says where the layout lives; no row is the learned tree of 0.07.0.
    # An `area` is one top folder of it, found again by its marker file after a rename; `place`
    # says which area and sub path a kind files into. `migration` is one row per old file, and
    # `move_job` the one migration's state, its finish and the zip it left.
    """
    CREATE TABLE layout (
        id         INTEGER PRIMARY KEY CHECK (id = 1),
        root       TEXT NOT NULL,
        created_at INTEGER NOT NULL
    );
    CREATE TABLE area (
        id      TEXT PRIMARY KEY,
        path    TEXT NOT NULL,
        missing INTEGER NOT NULL DEFAULT 0
    );
    CREATE TABLE place (
        kind TEXT PRIMARY KEY,
        area TEXT REFERENCES area(id) ON DELETE SET NULL,
        sub  TEXT NOT NULL DEFAULT ''
    );
    CREATE TABLE migration (
        item_id INTEGER PRIMARY KEY REFERENCES item(id) ON DELETE CASCADE,
        src     TEXT NOT NULL,
        sha256  TEXT NOT NULL,
        state   TEXT NOT NULL DEFAULT 'pending'
                CHECK (state IN ('pending', 'copied', 'duplicate', 'kept', 'failed')),
        dst     TEXT,
        new_id  INTEGER,
        error   TEXT,
        at      INTEGER
    );
    CREATE INDEX migration_state ON migration(state, item_id);
    CREATE TABLE move_job (
        id          INTEGER PRIMARY KEY CHECK (id = 1),
        state       TEXT NOT NULL CHECK (state IN ('running', 'paused', 'finishing', 'finished', 'failed')),
        started_at  INTEGER,
        finished_at INTEGER,
        zip         TEXT,
        zip_files   INTEGER,
        zip_bytes   INTEGER,
        error       TEXT
    )
    """,
    # A new folder's description (notes.py, 0.10.0): wanted, then proposed by the text model, then
    # accepted (as written or edited) by a person; only an accepted one files documents.
    """
    CREATE TABLE folder_note (
        path  TEXT PRIMARY KEY,
        state TEXT NOT NULL CHECK (state IN ('wanted', 'proposed', 'accepted')),
        text  TEXT,
        words TEXT NOT NULL DEFAULT '',
        by    TEXT,
        at    INTEGER NOT NULL
    )
    """,
    # Filing again (refile.py, 0.12.0): the moves a check proposes, until a person moves or discards them.
    """
    CREATE TABLE refile (
        item INTEGER PRIMARY KEY REFERENCES item(id) ON DELETE CASCADE,
        src  TEXT NOT NULL,
        dst  TEXT NOT NULL,
        by   TEXT NOT NULL,
        how  TEXT NOT NULL,
        at   INTEGER NOT NULL
    )
    """,
    # The watcher (docs/architecture.md, "Learning"): every placement a person made, in the
    # app or by hand on a synced device, is an example the placement learns from (Part 3); a file a
    # person put into the layout is read where it lies (`read_here`), never moved.
    """
    CREATE TABLE example (
        id      INTEGER PRIMARY KEY AUTOINCREMENT,
        item    INTEGER NOT NULL REFERENCES item(id) ON DELETE CASCADE,
        folder  TEXT NOT NULL,
        source  TEXT NOT NULL CHECK (source IN ('app', 'moved', 'added', 'migration')),
        sender  TEXT,
        person  TEXT,
        kind    TEXT,
        by      TEXT NOT NULL,
        at      INTEGER NOT NULL
    );
    CREATE INDEX example_sender ON example(sender, person);
    ALTER TABLE item ADD COLUMN read_here INTEGER NOT NULL DEFAULT 0
    """,
    # One placement model (0.15.0, Part 3): a rule is a sender's for one person (`person`, '' for
    # everyone), so the key is no longer unique alone. A table rebuild, since SQLite cannot drop a
    # column's UNIQUE; the learned rules are then narrowed (_narrow_learned_rules, below).
    """
    CREATE TABLE rule_new (
        id           INTEGER PRIMARY KEY AUTOINCREMENT,
        key          TEXT NOT NULL,
        person       TEXT NOT NULL DEFAULT '',
        counterparty TEXT NOT NULL,
        folder       TEXT NOT NULL,
        source       TEXT NOT NULL CHECK (source IN ('learned', 'manual')),
        active       INTEGER NOT NULL DEFAULT 1,
        hits         INTEGER NOT NULL DEFAULT 0,
        last_hit     INTEGER,
        created_by   TEXT NOT NULL,
        created_at   INTEGER NOT NULL,
        UNIQUE (key, person)
    );
    INSERT INTO rule_new (id, key, counterparty, folder, source, active, hits, last_hit, created_by, created_at)
        SELECT id, key, counterparty, folder, source, active, hits, last_hit, created_by, created_at FROM rule;
    DROP TABLE rule;
    ALTER TABLE rule_new RENAME TO rule
    """,
    lambda conn: _narrow_learned_rules(conn),
    # The migration mapper (0.16.0, Part 4): each old top folder goes to one area of the layout, or
    # (no row) each of its documents is placed on its own, as before.
    """
    CREATE TABLE migration_map (
        top  TEXT PRIMARY KEY,
        area TEXT NOT NULL REFERENCES area(id) ON DELETE CASCADE,
        by   TEXT NOT NULL,
        at   INTEGER NOT NULL
    )
    """,
    # Several targets per old folder (0.17.0, #30): an old "Contracts" splits into Kids, Work and
    # Apartment, and a target may be a sub folder inside an area. `pos` keeps the order they were
    # given in: with no better reason a document goes to the first (migrate.mapped).
    """
    CREATE TABLE migration_map_new (
        top  TEXT NOT NULL,
        area TEXT NOT NULL REFERENCES area(id) ON DELETE CASCADE,
        sub  TEXT NOT NULL DEFAULT '',
        pos  INTEGER NOT NULL DEFAULT 0,
        by   TEXT NOT NULL,
        at   INTEGER NOT NULL,
        PRIMARY KEY (top, area, sub)
    );
    INSERT INTO migration_map_new (top, area, by, at) SELECT top, area, by, at FROM migration_map;
    DROP TABLE migration_map;
    ALTER TABLE migration_map_new RENAME TO migration_map
    """,
    # Operations (docs/user.md, "Operations"): a kind's place is a person's or learned from
    # their moves (`by`, shown yellow until a person keeps it); an old folder may say its kind, which
    # every copy from it takes; a migration can be stopped, then reset or its layout destroyed.
    """
    ALTER TABLE place ADD COLUMN by TEXT NOT NULL DEFAULT 'person';
    CREATE TABLE migration_kind (
        top  TEXT PRIMARY KEY,
        kind TEXT NOT NULL,
        by   TEXT NOT NULL,
        at   INTEGER NOT NULL
    );
    CREATE TABLE move_job_new (
        id          INTEGER PRIMARY KEY CHECK (id = 1),
        state       TEXT NOT NULL CHECK (state IN ('running', 'paused', 'stopped', 'finishing', 'finished', 'failed')),
        started_at  INTEGER,
        finished_at INTEGER,
        zip         TEXT,
        zip_files   INTEGER,
        zip_bytes   INTEGER,
        error       TEXT
    );
    INSERT INTO move_job_new SELECT * FROM move_job;
    DROP TABLE move_job;
    ALTER TABLE move_job_new RENAME TO move_job
    """,
    # 14: managed only (hmarchivist#39). The people who sign in, with their passphrase hashes and the
    # `hmadmin` account, are HMC's now; nothing references the table (rows are owned by the token's
    # `sub` text: item.added_by, history.actor, mailbox.owner, tg_chat.username, not by a key into it).
    # The `settings` table is NOT dropped here: its values go to HMC at the first copy
    # (hmarchivist/runtime.py hand_over) and the table goes after that, so a refused hand-over loses
    # nothing. Migrations run before HMC is reachable, so they cannot do it.
    """
    DROP TABLE accounts
    """,
    # 15: whom a connection concerns (contract 2.1 household, hmkit blocks/accounts.md). A mailbox and a
    # Telegram link each name the household handles their documents are about, a JSON array, asked when
    # the connection is made, the owner by default; every item read through one carries it, so one
    # person's part can be shown later without guessing from the content. Existing connections concern
    # their owner, and what they brought in is tagged the same: until now that was the only choice.
    """
    ALTER TABLE item ADD COLUMN concerns TEXT;
    ALTER TABLE mailbox ADD COLUMN concerns TEXT;
    ALTER TABLE tg_link ADD COLUMN concerns TEXT;
    ALTER TABLE tg_chat ADD COLUMN concerns TEXT;
    UPDATE mailbox SET concerns = json_array(owner);
    UPDATE tg_chat SET concerns = json_array(username);
    UPDATE item SET concerns = json_array(added_by) WHERE via IN ('mail', 'bot') AND added_by IS NOT NULL
    """,
    # 16: where a kind of document is copied (contract 2.4 `kinds`): one app per kind, set by linking the
    # kind to the app on the board. Here and not in an HMC setting so the board is the one place it is
    # set; it starts empty, because a suggestion is never a route until a person links it.
    """
    CREATE TABLE route (
        kind TEXT PRIMARY KEY,
        app  TEXT NOT NULL
    )
    """,
    # The state HMC last reported for the kind rule a route makes (contract 2.5): trying, live or stopped;
    # NULL until HMC reports it, and again when the route's app changes.
    "ALTER TABLE route ADD COLUMN state TEXT",
    # 17: the people the documents are about (contract 2.8 `people`, hmarchivist/persons.py). `name` is the
    # local name file names and the layout's {person} carry; `key` is the folded name, so "Anna Muster",
    # "MUSTER ANNA" and "Mrs Anna Muster" are one row; `handle` is the household person it is bound to.
    # `item.person` stays the name as text: a rename rewrites it with the files that carry it.
    """
    CREATE TABLE person (
        id      INTEGER PRIMARY KEY AUTOINCREMENT,
        name    TEXT NOT NULL UNIQUE,
        key     TEXT NOT NULL UNIQUE,
        handle  TEXT UNIQUE,
        state   TEXT NOT NULL CHECK (state IN ('proposed', 'bound', 'ignored')),
        created INTEGER NOT NULL
    )
    """,
    # 18: how long each copy took, from the start of its turn to its end (migrate.step): the estimate is
    # the pending files times the mean of the measured ones, and the rows' own `at` cannot say it,
    # since a pause or a restart lies between two of them.
    "ALTER TABLE migration ADD COLUMN took_ms INTEGER",
    # 19: the proposed layout (hmarchivist/proposal.py): one row per old folder of levels 1 to 3 ('' the
    # top's own files) with the target the model proposed and the person's decision, the areas it
    # proposed in their order, and the one request's state while the worker asks the model.
    """
    CREATE TABLE proposal (
        path   TEXT PRIMARY KEY,
        files  INTEGER NOT NULL,
        target TEXT NOT NULL DEFAULT '',
        state  TEXT NOT NULL CHECK (state IN ('proposed', 'accepted', 'changed', 'skipped')),
        model  TEXT,
        at     INTEGER NOT NULL
    );
    CREATE TABLE proposal_area (
        name TEXT PRIMARY KEY,
        pos  INTEGER NOT NULL
    );
    CREATE TABLE proposal_job (
        id    INTEGER PRIMARY KEY CHECK (id = 1),
        state TEXT NOT NULL CHECK (state IN ('asking', 'done', 'failed')),
        model TEXT,
        error TEXT,
        at    INTEGER
    )
    """,
    # 20: a proposal shows where it is (proposal.py): the job's phase and its call n of m since `started`,
    # the model's few words on each row, and a log of the request, one line per step.
    """
    ALTER TABLE proposal ADD COLUMN why TEXT;
    ALTER TABLE proposal_job ADD COLUMN phase TEXT;
    ALTER TABLE proposal_job ADD COLUMN step INTEGER;
    ALTER TABLE proposal_job ADD COLUMN steps INTEGER;
    ALTER TABLE proposal_job ADD COLUMN started INTEGER;
    CREATE TABLE proposal_log (
        id   INTEGER PRIMARY KEY,
        at   INTEGER NOT NULL,
        line TEXT NOT NULL
    )
    """,
    # the proposal's steps go to the app's log; the menu's Proposal log was opened once and never again
    "DROP TABLE proposal_log",
    # 23: a finish shows where it is (migrate.run_finish): its phase and file n of m
    """
    ALTER TABLE move_job ADD COLUMN phase TEXT;
    ALTER TABLE move_job ADD COLUMN step INTEGER;
    ALTER TABLE move_job ADD COLUMN steps INTEGER
    """,
    # 24: plugins belong to the instance, not to a person (contract 2.12, hmkit blocks/plugins.md). `plugin` holds
    # the app's own plugin values (a sealed token, a switch); `tg_chat` becomes the Telegram chats of the
    # household: a chat that wrote is `waiting` until an admin approves it in HMC, and what it files is added
    # by that admin. An old row was a person's own link, so it stays `approved` and keeps filing as that person;
    # the link codes (a person linking their own chat in Account) are gone with the way to make one.
    """
    CREATE TABLE plugin (
        key   TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        at    INTEGER NOT NULL
    );
    CREATE TABLE tg_chat_new (
        chat_id   INTEGER PRIMARY KEY,
        name      TEXT NOT NULL,
        state     TEXT NOT NULL CHECK (state IN ('waiting', 'approved')),
        seen_at   INTEGER NOT NULL,
        linked_at INTEGER,
        added_by  TEXT,
        concerns  TEXT
    );
    INSERT INTO tg_chat_new (chat_id, name, state, seen_at, linked_at, added_by, concerns)
        SELECT chat_id, username, 'approved', linked_at, linked_at, username, concerns FROM tg_chat;
    DROP TABLE tg_chat;
    ALTER TABLE tg_chat_new RENAME TO tg_chat;
    DROP TABLE tg_link
    """,
    # 25 (2.20.0): documents from the SMB share are `smb` (smbshare.py).
    lambda conn: _widen_via(conn),
    # 26 (2.27.1): a name joined to someone by Same as (persons.bind) keeps its folded key here, so the
    # next document that names it resolves to that person instead of being proposed again.
    """
    CREATE TABLE person_alias (
        key       TEXT PRIMARY KEY,
        person_id INTEGER NOT NULL
    )
    """,
    # 27 (2.28.1): the Read folders batch the work strip counts against (store._batch). Its own
    # row: `settings` is dropped once its values move to HMC.
    """
    CREATE TABLE read_batch (
        id    INTEGER PRIMARY KEY CHECK (id = 1),
        total INTEGER NOT NULL
    )
    """,
    # 28 (2.31.0): the carried copy (carried.py): a revision per document and rule. Its triggers are made
    # by carried.install. `sync_cursor` holds every `as_of` a walk handed out: one it does not hold is from
    # before a restore. The answers kept for a phone's outbox (idempotency.py), its staged files (stage.py).
    """
    CREATE TABLE sync_log (
        rev INTEGER PRIMARY KEY AUTOINCREMENT,
        uri TEXT    NOT NULL UNIQUE,
        at  INTEGER NOT NULL
    );
    CREATE TABLE sync_cursor (
        as_of INTEGER PRIMARY KEY
    );
    CREATE TABLE idempotent_op (
        sub     TEXT    NOT NULL,
        op      TEXT    NOT NULL,
        asked   TEXT    NOT NULL,
        status  INTEGER NOT NULL,
        headers TEXT    NOT NULL,
        body    BLOB    NOT NULL,
        at      INTEGER NOT NULL,
        PRIMARY KEY (sub, op)
    );
    CREATE INDEX idempotent_op_at ON idempotent_op(at);
    CREATE TABLE stage (
        sub      TEXT    NOT NULL,
        id       TEXT    NOT NULL,
        sha256   TEXT    NOT NULL,
        bytes    INTEGER NOT NULL,
        mime     TEXT    NOT NULL,
        name     TEXT    NOT NULL,
        put_at   INTEGER NOT NULL,
        attached TEXT,
        PRIMARY KEY (sub, id)
    );
    """,
]
LATEST = len(MIGRATIONS)


def connect(path: str | Path, migrate_schema: bool = True) -> sqlite3.Connection:
    """Only the web container migrates (`migrate_schema`): two containers of one image starting
    together would both run a migration, so the poller waits for `wait_for_schema` and never does."""
    conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    if migrate_schema:
        if _pending_on_existing(conn):
            # The rollback for one upgrade (contract §8): only a database that already holds a
            # schema, since a fresh one has nothing to lose. Outside the retention count.
            snapshots.before_migration(path)
        migrate(conn)
    return conn


def _pending_on_existing(conn: sqlite3.Connection) -> bool:
    try:
        done = conn.execute("SELECT count(*) FROM migrations").fetchone()[0]
    except sqlite3.OperationalError:   # no `migrations` table: a new file
        return False
    return 0 < done < len(MIGRATIONS)


def schema_ready(path: str | Path) -> bool:
    """True once the file exists and holds every migration. Read-only, so a poller that starts
    before the web container never creates the database file itself."""
    try:
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            return c.execute("SELECT count(*) FROM migrations").fetchone()[0] >= LATEST
        finally:
            c.close()
    except sqlite3.Error:
        return False


def wait_for_schema(path: str | Path, stop, beat=None, every: float = 5.0) -> bool:
    """Block until the schema is at LATEST; False when `stop` (a threading.Event) ended the wait."""
    while not schema_ready(path):
        if beat:
            beat()
        if stop.wait(every):
            return False
    return True


def migrate(conn: sqlite3.Connection) -> None:
    conn.execute("CREATE TABLE IF NOT EXISTS migrations (n INTEGER PRIMARY KEY)")
    done = {r[0] for r in conn.execute("SELECT n FROM migrations")}
    for n, sql in enumerate(MIGRATIONS, start=1):
        if n in done:
            continue
        conn.execute("BEGIN")
        try:
            if callable(sql):
                sql(conn)
            else:
                for stmt in sql.split(";"):
                    if stmt.strip():
                        conn.execute(stmt)
            conn.execute("INSERT INTO migrations (n) VALUES (?)", (n,))
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise


def _widen_via(conn: sqlite3.Connection) -> None:
    """`smb` joins the `via` CHECKs of item and events. A CHECK that only widens cannot break a stored row, so
    the schema text is edited in place, the procedure SQLite documents for such a change (lang_altertable.html,
    "Making Other Kinds Of Table Schema Changes"), instead of rebuilding item and everything that refers to it."""
    old = {"item": "'existing', 'ingest', 'ui', 'bot', 'mail'))", "events": "'ui', 'bot', 'ingest', 'mail'))"}
    (version,) = conn.execute("PRAGMA schema_version").fetchone()
    conn.execute("PRAGMA writable_schema = ON")
    try:
        for table, check in old.items():
            n = conn.execute("UPDATE sqlite_schema SET sql = replace(sql, ?, ?) WHERE type = 'table' AND name = ? "
                             "AND instr(sql, ?) > 0", (check, check[:-2] + ", 'smb'))", table, check)).rowcount
            if n != 1:
                raise RuntimeError(f"{table}: its via CHECK is not the one this migration widens")
        conn.execute(f"PRAGMA schema_version = {version + 1}")
    finally:
        conn.execute("PRAGMA writable_schema = OFF")
    if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
        raise RuntimeError("the schema is not sound after widening via")


def _narrow_learned_rules(conn: sqlite3.Connection) -> None:
    """0.15.0: a rule learned from one move was keyed by the sender alone, so one
    letter moved to another person's folder pulled every other letter of that sender after it. Every
    document a person placed becomes an example; each learned rule takes the person of the documents
    of its sender in its folder, and one that no two of them back is paused, for a person to use
    again or for two consistent moves to make again."""
    from . import filing   # db is imported by everything; filing imports nothing of the app
    now = int(time.time())
    placed = conn.execute("SELECT id, path, counterparty, person, kind FROM item WHERE state = 'filed' "
                          "AND filed_by = 'person' AND path IS NOT NULL").fetchall()
    for r in placed:
        folder = r["path"].rsplit("/", 1)[0] if "/" in r["path"] else ""
        conn.execute("INSERT INTO example (item, folder, source, sender, person, kind, by, at) "
                     "VALUES (?, ?, 'app', ?, ?, ?, 'migration', ?)",
                     (r["id"], folder, filing.key(r["counterparty"]) or None, r["person"], r["kind"], now))
    for rule in conn.execute("SELECT * FROM rule WHERE source = 'learned'").fetchall():
        backing = collections.Counter(
            r["person"] or "" for r in placed
            if filing.key(r["counterparty"]) == rule["key"] and (r["path"].rsplit("/", 1)[0] == rule["folder"]))
        person, n = backing.most_common(1)[0] if backing else ("", 0)
        conn.execute("UPDATE rule SET person = ?, active = active * ? WHERE id = ?", (person, int(n >= 2), rule["id"]))


class tx:
    """`with tx(conn):` one write transaction, rolled back on any error."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, *_):
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        return False
