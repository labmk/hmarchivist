"""The app's menu: HMArchive's household operations, drawn by HMC (contract 2.2 §4 Menu, HMC#557).

HMArchive keeps Operations (the board: what goes where) and each person's Account; the board stays
because it is the working screen, an admin editing it there. What is left is
here as `hm-menu/1` nodes HMC draws in Settings › Apps › hmarchivist: the status, the migration into
a new layout with the old folders it reads from, and filing again by today's rules. Reason: an admin control
inside the app was a second door into the household's controls.

Every route takes the governor's token only (main.py `governor`): HMC has already decided that the
person may act and names them in `X-HM-Actor`, which goes into the log and the history and is never
authority. The menu is read each time HMC opens the app's group, so it offers only the steps the
migration's state allows; a step sent from an older page is refused by migrate.py in words.

A step is a `commands` entry (contract 2.7) of the node it acts on, a button under its values or above
its list: a drilled page holding one button was a click and a page for nothing.

Every node is always there (hmkit contract, menu: ids are stable): a state change changes a
node's body or commands, never which ids exist. A node that turned into another once the layout was made
left HMC's drill-in page pointing at a node that was gone, and Back did nothing until a reload.

Plugins is `place: plugins` (contract 2.12, hmkit blocks/plugins.md) and Status `place: status` (2.2): HMC draws
Plugins in the app's card under that caption and Status in Status and deployment, the rest in App specifics.
The ways documents come in belong to the instance, not to a person: the household's admin sets up the folder
tree, Telegram and the mailboxes here once, each saying whom its documents concern, and Account keeps nothing
of them (a mailbox bound to the person who added it was invisible to everyone else in the household)."""
from __future__ import annotations

import datetime as dt
import json
import sqlite3
import time

from . import layout, mail, migrate, models, plugins, proposal, refile, routing, runtime, settings, smbshare, smtpd, store, telegram

T = lambda en: {"en": en}


def _node(i: str, title: str, kind: str, **k) -> dict:
    return {"id": i, "title": T(title), "kind": kind, **k}


def _cmd(i: str, label: str, confirm: str = "", what: str = "") -> dict:
    """A migration step as a command of the Migration node (2.7): its button the step; a step that cannot
    be undone asks for its word first (HMC checks it before anything is sent)."""
    return {"id": i, "label": T(label), "method": "POST", "path": f"api/menu/migration/{i}",
            **({"confirm": {"word": confirm, "label": T(what)}} if confirm else {})}


def _state(conn: sqlite3.Connection) -> str:
    return (migrate.job(conn) or {}).get("state") or "not started"


def menu(conn: sqlite3.Connection) -> dict:
    """`GET <menu>`: the nodes, with HMArchive's own ids and routes (HMC prefixes and rewrites both)."""
    f = lambda key, label: {"key": key, "label": T(label)}
    # `place: status` (2.2): the app's own facts sit in HMC's Status and deployment section, beside the
    # app's version and health, not in App specifics where a household-wide setting would look for them.
    nodes = [_node("status", "Status", "facts", place="status", read="api/menu/status", fields=[
        f("version", "Version"), f("filed", "Documents filed"), f("waiting", "Waiting to be read"),
        f("failed", "Could not be read"), f("folders", "Folders"), f("rules", "Sender rules"),
        f("vectors", "Routing vectors"), f("reading", "Reading model"), f("layout", "New layout"),
        f("migration", "Migration"), f("mailboxes", "Mailboxes")])]
    nodes.insert(0, _plugins(conn))
    # One page for one workflow: the state and its steps, then the lists that explain
    # it as a facts node's children (contract 2.10). A link can not be a child of facts, so Go to Operations
    # is the row below.
    nodes.append(_node("migration", "Migration", "facts", read="api/menu/migration", commands=_migration(conn), fields=[
        f("state", "State"), f("done", "Copied"), f("estimate", "Time left"), f("removed", "Originals removed"),
        f("zip", "Zip of the old folders"),
        f("proposal", "Proposed layout"), f("born", "Birth dates"), f("language", "The model's language"),
        f("folder", "New layout folder"), f("areas", "Area folders")], children=[
        _proposal(conn),
        _node("migration/old", "Old folders", "resource", list="api/menu/migration/old"),
        _node("migration/copies", "Latest copies", "log", read="api/menu/migration/copies")]))
    nodes.append(_node("operations", "Go to Operations", "link", href="ops"))
    # The tree is the one way to choose, drawn open with Read all and Stop all beside its Read; the
    # node's facts say what waits and what is queued.
    tree = _folder_tree(conn)   # a set needs choices: offered while the archive holds a file
    nodes.append(_node("read", "Read folders", "facts", read="api/menu/read", fields=[
        f("folders", "Folders with files to read"), f("unread", "Files to read"), f("queued", "Queued to be read")],
        commands=[
        *([{"id": "choose", "label": T("Read"), "method": "POST", "path": "api/menu/read-folders", "open": True,
            "form": [tree]}] if tree["choices"] else []),
        {"id": "read-all", "label": T("Read all"), "method": "POST", "path": "api/menu/read-all"},
        {"id": "stop-all", "label": T("Stop all"), "method": "POST", "path": "api/menu/stop-all"}]))
    nodes.append(_node("refile", "File again", "resource", list="api/menu/refile", commands=[
        {"id": "check", "label": T("Check"), "method": "POST", "path": "api/menu/refile/check"},
        {"id": "all", "label": T("Move all"), "method": "POST", "path": "api/menu/refile/all"},
        {"id": "discard", "label": T("Discard the proposals"), "method": "POST", "path": "api/menu/refile/discard"}],
        actions=[{"id": "move", "label": T("Move"), "method": "POST", "path": "api/menu/refile/{id}/move"}]))
    return {"children": nodes}


def _household() -> tuple[list[str], dict[str, str]]:
    """The household's handles and their names, for the `set` input that says whom a connector concerns."""
    handles = [h["handle"] for h in runtime.household() if h.get("handle")]
    return handles, {h: runtime.display(h) for h in handles}


def _concerns_input(default: list[str] | None = None) -> list[dict]:
    """The input saying whom a connector's documents concern: a `set` of the household (contract 1.36). `default`
    None is everyone, [] keeps what is stored (an edit); no household yet, no input, and the connector concerns
    whoever HMC lists once it does."""
    handles, names = _household()
    if not handles:
        return []
    return [{"key": "concerns", "type": "set", "label": "Whom its documents are about", "choices": handles,
             "choices_labels": names, "default": handles if default is None else default,
             "help": "Nobody ticked is everyone in the household."}]


def _mail_inputs(edit: bool) -> list[dict]:
    """The mailbox form, for Add and Edit alike: Edit offers the same inputs, each optional, an empty one
    keeping what is stored (mail.edit)."""
    keep = "Leave empty to keep it." if edit else ""
    presets = {k: v[0] for k, v in mail.PRESETS.items()}
    helps = " ".join(f"{v[0]}: {v[3]}" for v in mail.PRESETS.values() if v[3])
    return [
        {"key": "preset", "type": "enum", "label": "Provider", "choices": ([""] if edit else []) + list(presets),
         "choices_labels": {**({"": "Keep as it is"} if edit else {}), **presets}, "default": "" if edit else "posteo",
         "help": helps + " Outlook.com, Hotmail and Live are not supported: Microsoft ended password sign-in "
                         "for IMAP; forward that mail to another address."},
        {"key": "host", "type": "string", "label": "Server, only for Other (or to change a provider's)",
         "help": "Its host name. " + keep},
        {"key": "port", "type": "string", "label": "Port", "help": "993 unless the provider says otherwise. " + keep},
        {"key": "login", "type": "string", "label": "User name (usually the address)", "help": keep},
        {"key": "password", "type": "secret", "label": "Password",
         "help": "An app password where the provider asks for one. Never shown again. " + keep},
        {"key": "folder", "type": "string", "label": "Folder", "help": "INBOX when empty. " + keep},
        {"key": "senders", "type": "string", "label": "Only from these senders (optional)",
         "help": "Addresses or domains, separated by spaces or commas. "
                 + ("Leave empty to keep the list, - to empty it." if edit else "Empty takes every sender.")},
        *_concerns_input([] if edit else None)]


def _plugins(conn: sqlite3.Connection) -> dict:
    """The ways documents come in, for the household (hmkit blocks/plugins.md): each one's state with Look now
    for the folder tree, Telegram (its token, its chats to approve) and the mailboxes with their own steps."""
    f = lambda key, label: {"key": key, "label": T(label)}
    chat_form = _concerns_input()
    p = "api/menu/plugins"
    return _node("plugins", "Plugins", "group", place="plugins", children=[
        _node("plugins/state", "State", "facts", read=p, fields=[
            f("tree", "Folder tree"), f("upload", "HMC upload"), f("telegram", "Telegram"), f("mail", "Mail"),
            f("mailserver", "Mail server"), f("smb", "SMB share")],
              commands=[{"id": "look", "label": T("Look at the folder tree now"), "method": "POST", "path": f"{p}/look"}]),
        _node("plugins/telegram", "Telegram", "group", children=[
            _node("plugins/telegram/state", "State", "facts", read=f"{p}/telegram", fields=[
                f("bot", "Bot"), f("state", "State"), f("chats", "Chats")]),
            _node("plugins/telegram/token", "Bot token", "form", read=f"{p}/telegram/token",
                  submit={"method": "POST", "path": f"{p}/telegram/token"}, form=[
                      {"key": "token", "type": "secret", "label": "Bot token",
                       "help": "From BotFather. Use a bot of its own: only one service may poll a bot, and a second "
                               "one breaks the first. Documents sent to it pass through Telegram's servers. "
                               "Leave empty to keep the token."},
                      {"key": "off", "type": "bool", "label": "Switch the bot off", "default": False,
                       "help": "It neither polls nor answers; the token is kept."}]),
            _node("plugins/telegram/chats", "Chats", "resource", list=f"{p}/telegram/chats", actions=[
                {"id": "approve", "label": T("Approve"), "method": "POST", "path": f"{p}/telegram/chats/{{id}}/approve",
                 "form": chat_form},
                {"id": "concerns", "label": T("Whom it concerns"), "method": "POST",
                 "path": f"{p}/telegram/chats/{{id}}/concerns", "form": chat_form},
                {"id": "revoke", "label": T("Revoke"), "method": "POST", "path": f"{p}/telegram/chats/{{id}}/revoke",
                 "confirm": {"word": "revoke", "label": T("The chat is forgotten and its documents stay. It waits again "
                                                           "if it writes again.")}}])]),
        _node("plugins/mail", "Mail", "resource", list=f"{p}/mail",
              create={"submit": {"method": "POST", "path": f"{p}/mail"}, "form": _mail_inputs(False)}, actions=[
                  {"id": "check", "label": T("Check now"), "method": "POST", "path": f"{p}/mail/{{id}}/check"},
                  {"id": "edit", "label": T("Edit"), "method": "POST", "path": f"{p}/mail/{{id}}/edit",
                   "form": _mail_inputs(True)},
                  {"id": "remove", "label": T("Remove"), "method": "POST", "path": f"{p}/mail/{{id}}/remove",
                   "confirm": {"word": "remove", "label": T("What it filed stays; add it again to read it again.")}}]),
        _mail_server(conn, p),
        _smb(conn, p),
    ])


def _mail_server(conn: sqlite3.Connection, p: str) -> dict:
    """The mail server on one page: its state, what to type into the device, its settings form drawn open under
    them (contract 2.13) on the stored values (HMC reads the menu afresh each time), and Show password, which
    answers the write-only password once."""
    stored = smtpd.concerns_of(conn)
    handles, _ = _household()
    return _node("plugins/mail-server", "Mail server", "facts", read=f"{p}/mail-server", fields=[
        {"key": "state", "label": T("State")}, {"key": "server", "label": T("SMTP server")},
        {"key": "account", "label": T("User name, sender and recipient")},
        {"key": "concerns", "label": T("Whom its documents are about")}, {"key": "last", "label": T("Last message")}],
        commands=[
            {"id": "settings", "label": T("Save"), "method": "POST", "path": f"{p}/mail-server/settings", "open": True, "form": [
                {"key": "on", "type": "bool", "label": "Accept mail", "default": plugins.get(conn, smtpd.ON) == "1",
                 "help": "Off, the server refuses every login and every message. On needs a password."},
                {"key": "password", "type": "secret", "label": "Password",
                 "help": f"{smtpd.MIN_PASSWORD} or more letters, digits or signs, no spaces. Leave empty to keep "
                         "the stored one; Show password shows it."},
                {"key": "host", "type": "string", "label": "SMTP server name", "default": smtpd.host_of(conn),
                 "help": "The name the device connects to, shown in State. It must point at the reverse proxy."},
                *_concerns_input([h for h in stored if h in handles] if stored else None)]},
            {"id": "show", "label": T("Show password"), "method": "POST", "path": f"{p}/mail-server/show",
             "once": "password"}])


def _smb(conn: sqlite3.Connection, p: str) -> dict:
    """The SMB share on one page, as the mail server: its state, the path and the user to type into a device,
    what waits in it, its settings form open and Show password."""
    stored = smbshare.concerns_of(conn)
    handles, _ = _household()
    return _node("plugins/smb", "SMB share", "facts", read=f"{p}/smb", fields=[
        {"key": "state", "label": T("State")}, {"key": "share", "label": T("Network folder")},
        {"key": "user", "label": T("User name")}, {"key": "concerns", "label": T("Whom its documents are about")},
        {"key": "waiting", "label": T("In the folder now")}, {"key": "last", "label": T("Last pickup")}],
        commands=[
            {"id": "settings", "label": T("Save"), "method": "POST", "path": f"{p}/smb/settings", "open": True, "form": [
                {"key": "on", "type": "bool", "label": "Pick up files", "default": plugins.get(conn, smbshare.ON) == "1",
                 "help": "Off, the share refuses every login and nothing is picked up. On needs a password."},
                {"key": "password", "type": "secret", "label": "Password",
                 "help": f"{smtpd.MIN_PASSWORD} or more letters, digits or signs, no spaces. Leave empty to keep "
                         "the stored one; Show password shows it."},
                {"key": "host", "type": "string", "label": "Server name", "default": smbshare.host_of(conn),
                 "help": "The name a device connects to, shown in the network folder's path."},
                *_concerns_input([h for h in stored if h in handles] if stored else None)]},
            {"id": "show", "label": T("Show password"), "method": "POST", "path": f"{p}/smb/show",
             "once": "password"}])


def smb_state(conn: sqlite3.Connection, data_dir) -> dict:
    """The share's state, its path and user, what is in it and the last pickup. Never the password."""
    n, odd = smbshare.waiting(data_dir)
    last = smbshare.last_of(conn)
    if not last:
        picked = "none yet"
    elif last.get("error"):
        picked = f"{_when(last['at'])}: failed ({last['error']})"
    else:
        picked = f"{_when(last['at'])}: filed {last['filed']}" + (
            f", {last['already']} already there" if last.get("already") else "")
    return {"values": {
        "state": smbshare.state(conn),
        "share": smbshare.unc(conn) or "no server name yet: set it in Settings",
        "user": smbshare.USER,
        "concerns": _about(plugins.get(conn, smbshare.CONCERNS), "") if plugins.get(conn, smbshare.CONCERNS) else "everyone",
        "waiting": f"{n} files" + (f", {odd} of a type it cannot file (only PDF, JPEG, PNG)" if odd else ""),
        "last": picked,
    }}


def _when(ts: int | None) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M") if ts else ""


def _about(raw: str | None, fallback: str) -> str:
    return ", ".join(runtime.display(h) for h in (json.loads(raw) if raw else [fallback]))


def plugins_state(conn: sqlite3.Connection, data_dir) -> dict:
    o = store.overview(conn)
    sc = o["scan"] or {}
    if sc.get("error"):
        tree = f"the last look failed: {sc['error']}"
    elif sc.get("at"):
        tree = f"looked at {_when(sc['at'])}: {sc.get('files') or 0} files, {o['folders']} folders"
    else:
        tree = "not looked at yet"
    boxes = mail.mailboxes(conn)
    bad = sum(1 for mb in boxes if mail.status(mb)[0] == "bad")
    return {"values": {
        "tree": tree,
        "upload": "on: HMC sends documents here",
        "telegram": telegram.status(conn, data_dir)[1] + "; " + _chat_counts(conn),
        "mail": (f"{len(boxes)} mailboxes" + (f", {bad} failing" if bad else "")) if boxes
                else "none: add one under Mail",
        "mailserver": smtpd.state(conn) + _last_words(smtpd.last_of(conn), ", last message "),
        "smb": smbshare.state(conn),
    }}


def _last_words(last: dict | None, lead: str = "") -> str:
    """The last message the mail server took: when, from whom, and what became of it. `lead` goes before it
    when there is one."""
    if not last:
        return "" if lead else "none yet"
    what = (f"failed ({last['error']})" if last.get("error") else "nothing to file" if last.get("skipped")
            else f"filed {last['filed']}" + (f", {last['already']} already there" if last.get("already") else ""))
    return f"{lead}{_when(last['at'])} from {last.get('from') or 'an unknown sender'}: {what}"


def mailserver_state(conn: sqlite3.Connection) -> dict:
    """The mail server's state and what to type into the device. Never the password: Show password answers it."""
    host = smtpd.host_of(conn)
    return {"values": {
        "state": smtpd.state(conn),
        "server": f"{host or 'no name yet: set it in Settings'}, port {smtpd.PORT}, SSL/TLS",
        "account": smtpd.address(),
        "concerns": _about(plugins.get(conn, smtpd.CONCERNS), "") if plugins.get(conn, smtpd.CONCERNS) else "everyone",
        "last": _last_words(smtpd.last_of(conn)),
    }}


def waiting(conn: sqlite3.Connection) -> list[dict]:
    """Contract 2.14 `attention`: each chat that wrote and waits for the admin's approval, done on
    Plugins, Telegram, Chats. telegram.MAX_WAITING keeps the list under the contract's 100."""
    return [{"id": f"chat:{c['chat_id']}", "text": f"Telegram chat {c['name'] or c['chat_id']} wrote and waits for approval."[:200],
             "node": "plugins/telegram/chats"} for c in telegram.chats(conn) if c["state"] == "waiting"]


def _chat_counts(conn: sqlite3.Connection) -> str:
    k = {r["state"]: r["n"] for r in conn.execute("SELECT state, count(*) n FROM tg_chat GROUP BY state")}
    return f"{k.get('approved', 0)} chats approved, {k.get('waiting', 0)} waiting"


def telegram_state(conn: sqlite3.Connection, data_dir) -> dict:
    """The bot's @name (the poller fetched it for the token now in use, else not yet), its state in words
    and the chats. Never the token."""
    token = telegram.bot_token(conn)
    row = conn.execute("SELECT bot, bot_fp FROM tg_state WHERE id = 1").fetchone()
    name = row["bot"] if token and row["bot"] and row["bot_fp"] == telegram.fingerprint(token) else None
    return {"values": {"bot": f"@{name}" if name else "none yet" if token else "none",
                       "state": telegram.status(conn, data_dir)[1], "chats": _chat_counts(conn)}}


def telegram_token_values(conn: sqlite3.Connection) -> dict:
    """The token form's initial values: the off switch only. A secret never has one."""
    return {"values": {"off": plugins.get(conn, telegram.OFF_KEY) == "1"}}


def chats(conn: sqlite3.Connection) -> dict:
    """Every chat that wrote: a waiting one offers Approve and Revoke, an approved one Whom it concerns and
    Revoke. The name is what Telegram calls the sender."""
    return {"items": [{"id": str(c["chat_id"]), "title": c["name"],
                       "facts": {"state": c["state"], "seen": _when(c["seen_at"]),
                                 **({"concerns": _about(c["concerns"], c["added_by"])} if c["state"] == "approved" else {})},
                       "actions": ["approve", "revoke"] if c["state"] == "waiting" else ["concerns", "revoke"]}
                      for c in telegram.chats(conn)]}


def mailboxes(conn: sqlite3.Connection) -> dict:
    """Every mailbox of the household: `login (host)`, its state, folder and whom it concerns. The password
    is never read back."""
    return {"items": [{"id": str(mb["id"]), "title": f"{mb['login']} ({mb['host']})",
                       "facts": {"state": mail.status(mb)[1], "folder": mb["folder"],
                                 "concerns": _about(mb["concerns"], mb["owner"])}}
                      for mb in mail.mailboxes(conn)]}


def _migration(conn: sqlite3.Connection) -> list[dict]:
    """The Migration node's commands. Without a layout only Make the new layout; then Start → Pause / Stop →
    Start; Reset or Destroy once stopped; Finish once every old file is copied; Delete the zip once
    finished. The same order the Operations page offered (0.21.0)."""
    if layout.root(conn) is None:
        return [{"id": "propose", "label": T("Propose layout"), "method": "POST", "path": "api/menu/proposal/ask"},
                {"id": "layout", "label": T("Make the new layout"), "method": "POST", "path": "api/menu/layout",
                 "form": [{"key": "folder", "type": "string", "label": "Folder for the new layout",
                           "default": "New layout",
                           "help": "The area folders are made in it, beside the old tree; the old files "
                                   "move in by the migration. With an accepted row of the proposed layout, "
                                   "its areas are made and its folders mapped."}]}]
    state = _state(conn)
    k = migrate.counts(conn)
    out = []
    if state == "finished":
        if (migrate.job(conn) or {}).get("zip"):
            out.append(_cmd("delete-zip", "Delete the zip", "delete",
                            "The zip is the app's only copy of the old folders."))
    elif state != "finishing":
        if state == "running":
            out.append(_cmd("pause", "Pause"))
        else:
            out.append(_cmd("start", "Start" if state in ("not started", "stopped") else "Go on"))
        if state in ("running", "paused", "failed"):
            out.append(_cmd("stop", "Stop"))
        if state in ("stopped", "not started"):
            if k["total"]:
                out.append(_cmd("reset", "Reset migration", "reset",
                                "Its copies go to the app's trash; the old files and the links stay."))
            out.append(_cmd("destroy", "Destroy new layout", "destroy",
                            "Its copies and folders go to the app's trash; the old files stay. A document "
                            "that came in since moves to the unsorted folder."))
        if state in ("paused", "stopped", "failed"):
            out.append(restart_command(conn))
        if k["total"] and not k["pending"] and state in ("paused", "stopped", "failed"):
            out.append(_cmd("finish", "Finish: zip and remove the old folders", "finish",
                            "They leave the archive and every synced device; the zip stays in the app's data."))
    return out


def _proposal(conn: sqlite3.Connection) -> dict:
    """Proposed layout: one row per old folder of levels 1 to 3 with the model's target as a field the
    person edits in place (contract 2.10: an inline action), Accept saving what it says, Skip, and Undo
    on a decided row; Open first. Once the layout is made the rows only say what was decided."""
    rows = proposal.rows(conn)
    n_open = sum(r["state"] == "proposed" for r in rows)
    n = _node("migration/proposal", "Proposed layout", "resource", list="api/menu/proposal", filters=[
        {"id": "open", "label": T(f"Open {n_open}")}, {"id": "all", "label": T(f"All {len(rows)}")}])
    if layout.root(conn) is not None:
        return n
    p = "api/menu/proposal"
    return {**n, "commands": [
        {"id": "accept-all", "label": T("Accept all"), "method": "POST", "path": f"{p}/accept-all"},
        {"id": "discard", "label": T("Discard"), "method": "POST", "path": f"{p}/discard"}], "actions": [
        {"id": "accept", "label": T("Accept"), "method": "POST", "path": p + "/{id}/accept",
         "form": [{"key": "target", "type": "string", "label": "Target",
                   "help": "One of the proposed areas, then up to three sub folders: Area/Sub"}]},
        {"id": "skip", "label": T("Skip"), "method": "POST", "path": p + "/{id}/skip"},
        {"id": "undo", "label": T("Undo"), "method": "POST", "path": p + "/{id}/undo"}]}


def proposal_words(conn: sqlite3.Connection) -> str:
    j = proposal.job(conn) or {}
    if j.get("state") == "asking":
        return asking(j)
    if j.get("state") == "failed":
        return "failed: " + str(j.get("error") or "")
    rows = proposal.rows(conn)
    if not rows:
        return "none: Propose layout asks a model (only names are sent)"
    k = {s: sum(1 for r in rows if r["state"] == s) for s in proposal.STATES}
    return (f"{len(rows)} folders, {len(proposal.areas(conn))} areas ({rows[0]['model']}): {k['proposed']} open, "
            f"{k['accepted'] + k['changed']} accepted, {k['skipped']} skipped")


def born_words() -> str:
    """Before Propose layout: how many household people still lack a birth date (contract 2.11), which
    tells the model an adult from a child and a child's age; without one it falls back to sign-in."""
    missing, total = proposal.unborn()
    if not missing:
        return f"all {total} set"
    return f"{missing} of {total} missing: set them in HMC, People, Manage profile, before Propose layout"


def language_words() -> str:
    """The model's language and where it comes from (settings.model_language)."""
    how = "as the interface" if settings.value(settings.MODEL_LANGUAGE) == "interface" else "chosen in Settings"
    return f"{settings.model_language()} ({how})"


def asking(j: dict) -> str:
    """Where a running proposal is: its phase, its call n of m and how long it has run."""
    so_far = proposal.took(time.time() - (j.get("started") or j.get("at") or time.time()))
    return f"asking the model: {j.get('phase') or 'waiting for the worker'}, {so_far} so far"


def proposals(conn: sqlite3.Connection, flt: str = "open") -> dict:
    """The rows, open ones only unless `flt` is `all`: an open row offers Accept (its target the field) and
    Skip, a decided one Undo, none once the layout is made; the model's reason is the row's note."""
    made = layout.root(conn) is not None
    return {"items": [{"id": store.folder_id(r["path"]), "title": r["path"] or proposal.ROOT, "note": r["why"] or "",
                       # an open row's state goes without saying; a decided one says it beside Undo
                       "facts": {"files": str(r["files"]), "target": r["target"] or "",
                                 **({"state": r["state"]} if r["state"] != "proposed" else {})},
                       "actions": [] if made else ["accept", "skip"] if r["state"] == "proposed" else ["undo"]}
                      for r in proposal.rows(conn) if flt == "all" or r["state"] == "proposed"]}


def restart_command(conn: sqlite3.Connection) -> dict:
    """Restart migration: which restart is chosen in the confirm form, each choice saying what it would do
    now (migrate.restart_plan), so nobody confirms a number they have not seen."""
    p = migrate.restart_plan(conn)
    return {"id": "restart", "label": T("Restart migration"), "method": "POST", "path": "api/menu/migration/restart",
            "form": [{"key": "mode", "type": "enum", "label": "Which restart", "default": "delta",
                      "choices": ["delta", "reread"],
                      "choices_labels": {
                          "delta": (f"Changes only: {p['new'] + p['changed'] + p['pending']} files to read "
                                    f"({p['new']} new, {p['changed']} changed, {p['pending']} waiting), "
                                    f"{p['unchanged']} copies kept, {p['removed']} originals removed"),
                          "reread": f"Complete re-read: {p['copies']} copies undone, {p['total']} files read again"},
                      "help": "The old files are never touched. A person's later move of a copy is lost when its copy is undone."}]}


def estimate_words(conn: sqlite3.Connection) -> str:
    e = migrate.estimate(conn)
    if not e:
        return "not measured yet: it needs 30 minutes of running and 20 files read"
    unit, n = migrate.left(e["seconds"])
    return f"about {n} {unit if n != 1 else unit[:-1]} for {e['read']} files to read and {e['copy']} to copy"


def status(conn: sqlite3.Connection, version: str) -> dict:
    o = store.overview(conn)
    n = o["items"]
    model = models.label(models.purpose("embed.text"))
    cov = routing.coverage(conn, model)
    base = layout.root(conn)
    k = migrate.counts(conn)
    return {"values": {
        "version": version,
        "filed": str(n.get("filed", 0)),
        "waiting": str(n.get("waiting", 0) + n.get("reading", 0)),
        "failed": str(n.get("failed", 0)),
        "folders": str(o["folders"]),
        "rules": str(o["rules"]),
        "vectors": f"{cov['scored']} of {cov['total']} ({model})" if model else "off in HMC's Models",
        "reading": models.label(models.purpose("text.extract")) or "none: set one in HMC's Models",
        "layout": "none" if base is None else (base or "the archive itself"),
        "migration": _state(conn) + (f", {k['done']} of {k['total']}" if k["total"] else ""),
        "mailboxes": str(conn.execute("SELECT count(*) FROM mailbox").fetchone()[0]),
    }}


def finish_words(j: dict) -> str:
    """Where a finish is: zipping file n of m, checking the zip, removing old folder n of m."""
    phase, n, m = j.get("phase"), j.get("step") or 0, j.get("steps") or 0
    if phase == "zipping":
        return f"finishing: zipping file {n:,} of {m:,}"
    if phase == "checking":
        return f"finishing: checking the zip of {m:,} files"
    if phase == "removing":
        return f"finishing: removing old folder {n + 1} of {m}"
    return "finishing: waiting for the worker"


def progress(conn: sqlite3.Connection) -> dict:
    j = migrate.job(conn) or {}
    k = migrate.counts(conn)
    base = layout.root(conn)
    words = {"failed": "failed: " + str(j.get("error") or ""), "finishing": finish_words(j)}
    if base is None:
        return {"values": {"state": "no new layout yet: make one below", "done": "nothing yet", "zip": "none",
                           "estimate": "none", "removed": "0", "proposal": proposal_words(conn), "born": born_words(),
                           "language": language_words(), "folder": "none",
                           "areas": "0"}}
    zipped = (f"{j['zip_files']} files, {round((j.get('zip_bytes') or 0) / 1_000_000)} MB in the app's data"
              if j.get("zip") else "none")
    done = (f"{k['done']} of {k['total']}: {k['copied']} filed, {k['kept']} kept as they were, "
            f"{k['duplicate']} already there, {k['failed']} failed") if k["total"] else "nothing yet"
    if not migrate.ready(conn) and _state(conn) != "finishing":
        done += "; no reading model in HMC's Models, old files are only copied as they were"
    return {"values": {"state": words.get(_state(conn), _state(conn)), "done": done, "zip": zipped,
                       "estimate": estimate_words(conn) if k["pending"] else "nothing left",
                       "removed": str(migrate.removed_originals(conn)),
                       "proposal": proposal_words(conn), "born": born_words(), "language": language_words(),
                       "folder": base or "the archive itself",
                       "areas": str(conn.execute("SELECT count(*) FROM area").fetchone()[0])}}


def old_folders(conn: sqlite3.Connection) -> dict:
    """The old top folders (everything in the archive outside the new layout's folder) and where each
    goes: its mapped area folders, or "placed one by one" when unmapped. A sub folder is listed only when it
    has a mapping of its own. The mapping is edited on the board (Operations, Old data), not here."""
    areas = {r["id"]: r["path"] for r in conn.execute("SELECT id, path FROM area")}
    goes = lambda x: ", ".join(f"{areas.get(a, a)}/{sub}" if sub else areas.get(a, a) for a, sub in x["targets"]) \
        or "placed one by one by what each document is"
    items = []
    for t in migrate.tops(conn):
        for x in [t] + [u for u in t["subs"] if u["targets"] or u["kind"]]:
            items.append({"id": "o" + store.folder_id(x["top"]), "title": x["top"],
                          "facts": {"files": str(x["files"]), "waiting": str(x["waiting"]),
                                    "goes to": goes(x), "kind": x["kind"] or ""}})
    return {"items": items}


def copies(conn: sqlite3.Connection, lines: int) -> dict:
    """The latest copies, newest first, a failure with its reason."""
    return {"lines": [f"{m['state']}  {m['src']} → {m['dst'] or m['error'] or ''}"
                      for m in migrate.recent(conn, limit=lines)]}


def _folder_tree(conn: sqlite3.Connection) -> dict:
    """The whole archive as a tree to tick (contract 2.16): every folder and every file, each named by
    itself, a folder with what it holds and what is still to read, a file with what it was read as. A
    tick is its folder's own files or its one file (2.17), read before or not; HMC ticks what is under
    a folder with it, and unticking those leaves the folder alone."""
    folders, files = store.archive_tree(conn)
    labels = {f["path"]: f'{f["path"].rsplit("/", 1)[-1]} ({f["files"]}' + (f', {f["unread"]} to read)' if f["unread"] else ")")
              for f in folders}
    labels |= {f["path"]: f'{f["path"].rsplit("/", 1)[-1]} · ' + ("queued" if f["queued"] else f["kind"] or "to read")
               for f in files}
    return {"key": "folders", "type": "set", "tree": True, "label": "Folders and files",
            "choices": [p for p, _ in sorted(labels.items())], "choices_labels": labels,
            "help": "Ticking a folder ticks what is under it; untick those to read the folder's own files. "
                    "A file read before is read again."}


def read_folders(conn: sqlite3.Connection) -> dict:
    """Read folders' facts: the folders holding files nobody has read, those files, and how many files
    are queued (`read_here = 2`), read before or not."""
    folders, files = store.archive_tree(conn)
    return {"values": {"folders": str(sum(1 for f in folders if f["unread"])),
                       "unread": str(sum(f["kind"] is None for f in files)), "queued": str(sum(f["queued"] for f in files))}}


def moves(conn: sqlite3.Connection) -> dict:
    return {"items": [{"id": str(m["item"]), "title": m["src"].rsplit("/", 1)[-1],
                       "facts": {"from": m["src"], "to": m["dst"], "why": m["how"] or ""}}
                      for m in refile.proposed(conn)]}
