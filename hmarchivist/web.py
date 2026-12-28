"""The pages (docs/user.md): Folders, Newest, Review, a search, a document and Operations, server-rendered,
working with JavaScript off. Forms post and answer 303 with `?msg=` (hmkit blocks/ui.md, "Message after
redirect"); `static/app.js` adds selecting, the pane beside a list, the board's own menus and the busy button.

Every URL is relative to the base path (contract §2 rule 2); `<hm-bar>` is first in `<body>`,
because mounted it is what renews the 15-minute `hm_access` cookie (hmkit blocks/governance.md).
A form post is refused when the browser says it came from another site: the forms carry no token
of their own, so `Sec-Fetch-Site` is the CSRF guard (HMC's cookie is SameSite as well).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import html
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlencode

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from . import (board, clip, errors, i18n, layout, migrate, models, mount, notes, persons, proposal, reader, routing, runtime,
               settings, store, tree)
from .bars import Bars

CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
       "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'")
_STATIC = Path(__file__).parent / "static"
# One reader of the file, shared with main.py: the About page and the contract state the same number.
VERSION = (Path(__file__).resolve().parent.parent / "VERSION").read_text().strip()


def help_html(t) -> str:
    """About's help (hmkit design/webapp.md §7c: the instructions live in the app, the person needing them
    holds a phone). Written with docs/user.md; keep the two together. The catalogue's
    values carry the `<b>` markup, so it is never escaped: only these `help.` keys hold HTML."""
    return (f"<p>{t('help.lead', app=e(mount.DISPLAY))}</p><ul>"
            + "".join(f"<li>{t('help.' + k, app=e(mount.DISPLAY))}</li>" for k in ("upload", "channels", "board", "teach", "settings"))
            + "</ul>")


KIT_ICONS = json.loads((_STATIC / "icons.json").read_text(encoding="utf-8"))["icons"]
# The kit's set has neither a folder nor a document.
OWN_ICONS = {"folder": '<path d="M10 4H4a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-8z"/>',
             "document": '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8zm-1 7V3.500L18.500 9z"/>'}


def icon(name: str) -> str:
    return (f'<svg class="ico" viewBox="0 0 24 24" width="20" height="20" fill="currentColor" '
            f'aria-hidden="true" focusable="false">{KIT_ICONS.get(name) or OWN_ICONS[name]}</svg>')


def bars(t) -> Bars:
    return Bars(icon, {"home": "HMC", "back": t("nav.back"), "sections": t("nav.sections"), "search": t("nav.search"),
                       "close": t("nav.close"), "options": t("nav.options")})


def _v(name: str) -> str:
    """A static file's URL with its hash, so a changed file is never served from a stale cache."""
    return f"static/{name}?v=" + hashlib.sha256((_STATIC / name).read_bytes()).hexdigest()[:10]


# The icon's URL carries its hash (hmkit contract §1 `icon`): HMC's tile and the phone cache it by URL.
ICON = _v("icon.svg")
# Five tones (tokens.css --tone-a…e) over fifteen kinds: money, papers, people, plans, the rest.
TONE = {"statement": "a", "invoice": "a", "receipt": "a", "payslip": "a", "tax": "a", "contract": "b",
        "insurance": "b", "id": "b", "letter": "b", "medical": "c", "school": "c", "schedule": "d",
        "booking": "d", "manual": "e", "other": "e", "housing": "b", "utility": "a", "vehicle": "d"}
# The values stored in the database (item.via, item.state, item.filed_by) are English words the server
# compares; the page shows each through the catalogue (`via.`, `state.`, `filedby.`), and a value it has no
# entry for as stored. Reason: a translated word must never be written back or matched.
VIA = ("existing", "ingest", "ui", "bot", "mail")
STATES = ("waiting", "reading", "filed", "failed", "gone")
FILED_BY = ("model", "rule", "unsorted", "person", "tree")
HISTORY = ("added", "filed", "failed", "moved", "renamed", "gone", "not read", "read", "deleted", "filed again",
           "copied")
ACTORS = ("auto", "tree", "migration")


def shown(t, prefix: str, value: str | None, known) -> str:
    """A stored word as the page says it: its catalogue entry, or the word itself when it is not one of ours."""
    return t(f"{prefix}.{value.replace(' ', '_')}") if value in known else (value or "")


def headers(app: FastAPI) -> None:
    @app.middleware("http")
    async def _csp(request: Request, call_next):
        resp = await call_next(request)
        if resp.headers.get("content-type", "").startswith("text/html"):
            resp.headers["Content-Security-Policy"] = CSP
            resp.headers["X-Content-Type-Options"] = "nosniff"
            resp.headers["Referrer-Policy"] = "same-origin"
        return resp


def e(v) -> str:
    return html.escape("" if v is None else str(v), quote=True)


def day(iso: str | None) -> str:
    """Day-first, as every date the household reads (hmkit blocks/i18n.md)."""
    try:
        return dt.date.fromisoformat(iso[:10]).strftime("%d.%m.%Y") if iso else ""
    except ValueError:
        return ""


def when(ts: int | None) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%d.%m.%Y %H:%M") if ts else ""


def acct_menu(t, base: str, who: str, admin: bool = False) -> str:
    """The far right of the header: exactly Account, About, App settings (admins), Reload, Sign out, in that order and
    nothing after (hmkit blocks/ui.md, "Behind the account button"). Account is HMC's own page: this app keeps nothing
    per person. Reload is a script action, so it is rendered `hidden` and bars.js shows it: a control that does nothing
    is worse than none. Sign out is HMC's own form, which clears both cookies."""
    k = bars(t)
    return k.menu("account", t("nav.account_menu"), k.link(t("menu.account"), "/_hmc/account") + k.link(t("menu.about"), f"{base}/about")
                  + (k.link(t("menu.settings"), f"/_hmc/registry/{mount.NAME}") if admin else "")
                  + f'<button type="button" role="menuitem" data-reload hidden>{e(t("menu.reload"))}</button>'
                  f'<form method="post" action="/_hmc/logout" role="none"><button type="submit" role="menuitem">{e(t("menu.signout"))}</button></form>',
                  cls="acct")


def tools_menu(t, base: str, folder: str = "") -> str:
    """P8: putting something in first; then the parts for the one who runs the archive."""
    k = bars(t)
    new = f"{base}/folder/new" + (f"?{urlencode({'path': folder})}" if folder else "")
    return k.menu("tools", t("nav.tools"), f'<a role="menuitem" href="{e(base)}/new" data-upload>{e(t("upload.menu"))}</a>'
                  + k.link(t("folder.new"), new) + k.RULE + k.link(t("nav.rules"), f"{base}/ops?open=senders#fold-senders")
                  + k.link(t("nav.operations"), f"{base}/ops"), cls="corner")


def page(t, base: str, title: str, view: str, body: str, msg: str = "", who: str = "", admin: bool = False,
         board: bool = False, back: str | None = None, context: str = "", options: str = "", select: str = "",
         acts: str = "", find: str = "", tools: str = "", asks: int = 0, wide: bool = False) -> HTMLResponse:
    """The frame of every page. A section's page carries the app's name and `context` under it; `back` is the path of the
    page above, and Back and this page's title then stand there. `asks`: how many answers Review waits for. `wide`: a
    page whose documents open beside the list (app.js).
    `Vary: Accept-Language` on every page: the language is the request's, and a cache that keeps the
    first visitor's would show it to everyone (hmkit blocks/i18n.md)."""
    b, k = e(base), bars(t)
    top = back is None
    head = k.header(
        mount.PRODUCT if top else title, context, back="" if top else f"{base}/{back}",
        sections=[(t("nav." + key), f"{base}/{href}", view == key, n) for key, href, n in
                  (("folders", "", None), ("newest", "newest", None), ("review", "review", asks))] if top else (),
        options=options, select=select, acts=acts, find=find, corner=tools, account=acct_menu(t, base, who, admin))
    # The kit's mapping board (hmkit blocks/ui.md) only where there is one: its script listens on the document.
    kit_css = f'<link rel="stylesheet" href="{b}/{_v("board.css")}">\n' if board else ""
    kit_js = f'<script type="module" src="{b}/{_v("board.js")}"></script>\n' if board else ""
    note = f'<p class="msg" role="status">{e(msg)}</p>' if msg else ""
    # The words app.js shows, once per page, in the page's language (it reads them with w(key, vars)). "<" is
    # escaped so no word can close the element: a folder name is never in here, but the rule costs nothing.
    words = json.dumps(t.words(), ensure_ascii=False).replace("<", "\\u003c")
    return HTMLResponse(f"""<!doctype html>
<html lang="{t.lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{e(title)} · {e(mount.DISPLAY)}</title>
<link rel="icon" href="{b}/{ICON}">
<link rel="stylesheet" href="{b}/{_v('tokens.css')}">
<link rel="stylesheet" href="{b}/{_v('primitives.css')}">
<link rel="stylesheet" href="{b}/{_v('hm-bar.css')}">
<link rel="stylesheet" href="{b}/{_v('bars.css')}">
{kit_css}<link rel="stylesheet" href="{b}/{_v('app.css')}">
<script src="{b}/{_v('hm-bar.js')}" defer></script>
<script type="application/json" id="hm-words">{words}</script>
<script src="{b}/{_v('bars.js')}" defer></script>
<script src="{b}/{_v('app.js')}" defer></script>
{kit_js}</head><body data-base="{b}" data-app="{e(mount.NAME)}"{f' data-place="{view}"' if top else ""}>
<hm-bar work="{b}/api/hm/work"></hm-bar>
{head}{uploader(t, base) if tools else ""}
<main{' class="wide"' if wide else ""}>{note}{body}</main>
</body></html>""", headers={"Vary": "Accept-Language"})


ACCEPT = "application/pdf,image/jpeg,image/png"


def uploader(t, base: str) -> str:
    """The file picker behind every link with `data-upload` (app.js): choosing files sends them, and iOS offers its
    Scan sheet. Without a script the link leads to the page that asks for them (`/new`)."""
    return (f'<form id="quick" method="post" action="{e(base)}/upload" enctype="multipart/form-data" hidden>'
            f'<input id="up" type="file" name="file" accept="{ACCEPT}" multiple tabindex="-1" aria-label="{e(t("upload.menu"))}"></form>')


def chips(t, i: dict) -> str:
    out = [f'<span class="chip k-{TONE.get(i["kind"], "e")}">{e(i["kind"])}</span>'] if i["kind"] else []
    for tg in i["targets"]:
        out.append(f'<span class="chip target" title="{e(t("chip.expected"))}">→ {e(tg["app"])}</span>')
    if i["state"] != "filed":
        out.append(f'<span class="chip state-{e(i["state"])}">{e(shown(t, "state", i["state"], STATES))}</span>')
    return "".join(out)


def safe_from(v: str | None) -> str:
    """Where Back goes: a path inside the app, relative to its base, or nothing. A `from` that is
    absolute, protocol-relative, a URL or climbs out is dropped: Back would otherwise be an open
    redirect (a link someone else made sends the person anywhere)."""
    v = (v or "").strip()
    if (not v or len(v) > 600 or v.startswith("/") or "://" in v or "\\" in v or any(ord(c) < 32 for c in v)
            or ".." in v.split("?")[0].split("/")):
        return ""
    return v


def with_from(url: str, frm: str) -> str:
    """`url` with `from=` appended, so the page it opens can send the person back."""
    if not frm:
        return url
    return url + ("&" if "?" in url else "?") + "from=" + quote(frm, safe="")


def info(t, text: str) -> str:
    """An instruction behind an `i` beside the heading: the page keeps headings, controls and counts,
    and a person who needs the sentence opens it."""
    return f'<details class="info"><summary aria-label="{e(t("ui.about_this"))}">i</summary><p>{e(text)}</p></details>'


def heading(t, title: str, about: str = "", level: int = 2) -> str:
    return f'<div class="headline"><h{level}>{e(title)}</h{level}>{info(t, about) if about else ""}</div>'


def foldsec(fid: str, title: str, sub: str, body: str, opened: bool = False) -> str:
    """A section folded behind its title, the closed line answering how much is inside (hmkit
    blocks/settings.md, "The fold"); `fold-<fid>` is where a save lands with the fold open again."""
    return (f'<details class="foldsec" id="fold-{fid}"{" open" if opened else ""}><summary>{e(title)}'
            f'<span class="fold-sub">{e(sub)}</span></summary><div class="fold-body">{body}</div></details>')


def _select(name: str, label: str, value: str | None, options) -> str:
    opts = f'<option value="">{e(label)}</option>' + "".join(
        f'<option value="{e(k)}"{" selected" if k == value else ""}>{e(v)}</option>' for k, v in options)
    return f'<select name="{name}" aria-label="{e(label)}">{opts}</select>'


def _light(state: str, words: str) -> str:
    """The traffic light: three states, as words, fill as well as hue (hmkit blocks/ui.md)."""
    return f'<span class="light {state}">{e(words)}</span>'


def folder_key(path: str) -> str:
    return hashlib.sha256(path.encode()).hexdigest()[:10]


def folder_url(path: str | None) -> str:
    return f"folder?{urlencode({'path': path})}" if path else ""


def is_admin(request: Request) -> bool:
    """The level HMC's token carried on this request (set by main.py's `person` and `admin`)."""
    return getattr(request.state, "level", None) == "admin"


FIELD_RE = re.compile(r"^\{(" + "|".join(layout.FIELDS) + r")\}$")
# The kit board's accept lists (hmkit ui/board.js): the node prefixes a row may link to. A kind
# files into a folder or a folder's loose files and is copied to an app; an old folder also names a kind.
ACCEPT_OLD, ACCEPT_KIND = "k: f: n:", "f: n: a:"


def _knob(t, what: str) -> str:
    """The dot that starts a link (kit board): drag it, or tap it and then the target. It goes with
    the row's `data-accept`: a row without one takes links and starts none."""
    return f'<button type="button" class="rb-knob" aria-label="{e(t("board.link", what=what))}"></button>'
GRIP = '<span class="grip" aria-hidden="true"></span>'


def _labels(t, area: str, sub: str, editable: bool) -> str:
    """The sub-folder path as label blocks ("{sender}{year}{person} etc shall be
    draggable fields rather then free text"): a field is a coloured block, a folder name a plain one;
    app.js makes them draggable, renamable and typed into. Without it they read as the path."""
    chips = []
    for part in [p for p in sub.split("/") if p]:
        m = FIELD_RE.match(part)
        chips.append(f'<span class="lab f-{m.group(1)}" data-v="{e(part)}">{e(m.group(1))}</span>' if m else
                     f'<span class="lab txt" data-v="{e(part)}">{e(part)}</span>')
    add = (f'<input class="labin" aria-label="{e(t("label.add"))}" placeholder="{e(t("label.add_ph"))}" autocomplete="off" '
           'enterkeyhint="done">' if editable else "")
    return (f'<span class="labels" data-area="{e(area)}" data-sub="{e(sub)}"{"" if editable else " data-fixed=1"}>'
            + "".join(chips) + add + '</span>')


def _fold(t, what: str, n: int) -> str:
    return (f'<button type="button" class="fold" aria-expanded="false" aria-label="{e(t("board.subfolders", what=what))}"'
            f'{"" if n else " hidden"}></button>')


def _files_row(t, node: str, n: int, extra: str = "", accept: str = "") -> str:
    """A folder's loose files as one row ("not shown as list of files but simply
    (n) files ... also mappable")."""
    return (f'<li><div class="node rb-node files" data-node="{e(node)}" data-name="{e(t("board.files_name", n=n))}"'
            f'{f" data-accept={chr(34)}{accept}{chr(34)}" if accept else ""}><span class="t">{e(t("board.files", n=n))}'
            f'</span>{extra}</div></li>')


def _folder_label(base_names: dict, aid: str, sub: str) -> str:
    return base_names.get(aid, aid) + (f"/{sub}" if sub else "")


def _board_html(t, b: str, conn, is_admin: bool) -> str:
    """Rules (docs/user.md, "Operations"): Old data → Kind → Folder | Sub-folder path → Apps,
    built like the migration mapper ("blocks and connectors, source on the left
    target on the right"). The links travel in `data-links`; the kit's board.js draws them, drags new
    ones and sends each change on its own. Without it every row carries its own field and one Save sends all."""
    bd = board.build(conn)
    names = {a["id"]: a["name"] for a in bd["areas"]}
    apps_named = {r["node"]: r["name"] for r in bd["apps"]}

    def called(nid: str) -> str:
        if nid[:2] in ("f:", "n:"):
            aid, _, sub = nid[2:].partition("|")
            return _folder_label(names, aid, sub)
        return apps_named.get(nid, nid[2:])
    outs: dict[str, list[str]] = {}
    for l in bd["links"]:
        outs.setdefault(l["from"], []).append(called(l["to"]))

    def to(nid: str) -> str:
        """The row's links as text: what a phone shows, where the kit hides the wires."""
        return f'<span class="rb-to">{e(t("board.to", names=", ".join(outs[nid])))}</span>' if nid in outs else ""
    paths = []   # the datalist of the fields without JavaScript
    off = "" if is_admin else " disabled"

    def tree_rows(nodes: list[dict]) -> str:
        out = ""
        for n in nodes:
            aid, rel = n["id"][2:].split("|", 1)
            paths.append(_folder_label(names, aid, rel))
            kids = (_files_row(t, "n:" + n["id"][2:], n["files"]) if n["files"] and n["kids"] else "") + tree_rows(n["kids"])
            out += (f'<li class="grp"><div class="node rb-node folder real" data-node="{e(n["id"])}" data-path="{e(n["path"])}" '
                    f'data-name="{e(n["name"])}">{GRIP}<span class="t">{e(n["name"])}</span>'
                    f'{_fold(t, n["name"], bool(n["kids"]))}<span class="num">{n["files"] or ""}</span>{to(n["id"])}</div>'
                    + (f'<ul class="kids">{kids}</ul>' if n["kids"] else "") + '</li>')
        return out

    folders = ""
    for a in bd["areas"]:
        paths.append(a["name"])
        rows = "".join(f'<div class="node rb-node folder tpl" data-node="{e(tp["node"])}" data-area="{e(a["id"])}">'
                       f'<span class="t"></span>{_labels(t, a["id"], tp["sub"], is_admin)}{to(tp["node"])}</div>'
                       for tp in a["templates"])
        for tp in a["templates"]:
            paths.append(_folder_label(names, a["id"], tp["sub"]))
        kids = (_files_row(t, f'n:{a["id"]}|', a["files"]) if a["files"] and a["tree"] else "") + tree_rows(a["tree"])
        # One block per folder (0.22.0): the name on the left, its paths stacked on the right, the sub
        # folders below.
        folders += (f'<li class="grp{"" if rows else " solo"}" data-area="{e(a["id"])}">'
                    f'<div class="node rb-node folder area" data-node="{e(a["node"])}" '
                    f'data-path="{e(a["path"])}" data-name="{e(a["name"])}" data-area="{e(a["id"])}">{GRIP}'
                    f'<span class="t">{e(a["name"])}</span>{_fold(t, a["name"], len(kids))}'
                    f'{_labels(t, a["id"], "", is_admin) if a["kinds"] else ""}{to(a["node"])}</div>'
                    + (f'<div class="paths">{rows}</div>' if rows else "")
                    + (f'<ul class="kids">{kids}</ul>' if kids else "") + '</li>')

    def placed(k: str) -> str:
        p = bd["places"].get(k)
        return _folder_label(names, p["area"], p["sub"]) if p and p["area"] in names else ""

    kinds = ""
    for k in bd["kinds"]:
        p = bd["places"].get(k) or {}
        learned = p.get("by") == "learned" and p.get("area") in names
        keep = (f'<button class="btn-link keep" formaction="{e(b)}/ops/link" name="keep" value="{e(k)}"{off}>{e(t("board.keep"))}'
                f'</button>' if learned else "")
        # A kind drags like a folder ("kind shall be draggable too"), to put two
        # kinds side by side while their links are drawn; it never merges, and the order is not kept.
        # A kind with no folder is framed red: nothing it brings is filed.
        warn = "" if placed(k) else " rb-warn"
        kinds += (f'<li class="grp"><div class="node rb-node kind{" learned" if learned else ""}{warn}" data-node="k:{e(k)}" '
                  f'data-name="{e(k)}" data-kind="{e(k)}" data-accept="{ACCEPT_KIND}">'
                  f'{GRIP}<span class="t">{e(k)}</span>{to("k:" + k)}{keep}<input class="nojs" name="place.{e(k)}" list="ops-folders" '
                  f'value="{e(placed(k))}" aria-label="{e(t("board.folder_for", kind=k))}"{off}>{_knob(t, k)}</div></li>')

    # An app takes a kind's link; the kinds suggested for it and not routed are a dashed hint beside the routed ones.
    apps = "".join(f'<li><div class="node rb-node app{"" if r["kinds"] else " suggest"}" data-node="{e(r["node"])}"><span class="t">{e(r["name"])}</span>'
                   f'<span class="faint">{e(", ".join(r["kinds"]))}</span>'
                   + (f'<span class="faint suggest" title="{e(t("board.suggested"))}">{e(", ".join(r["hints"]))}</span>'
                      if r["hints"] else "") + '</div></li>' for r in bd["apps"])

    def old_fields(key: str, kind: str | None, targets: list) -> str:
        opts = f'<option value="">{e(t("board.kind_option"))}</option>' + "".join(
            f'<option value="{e(k)}"{" selected" if k == kind else ""}>{e(k)}</option>' for k in bd["kinds"])
        return (f'<span class="nojs"><select name="okind.{e(key)}" aria-label="{e(t("board.kind_of", old=key))}"{off}>{opts}</select>'
                f'<input name="omap.{e(key)}" list="ops-folders" value="{e("; ".join(_folder_label(names, *tg) for tg in targets))}" '
                f'aria-label="{e(t("board.folders_for", old=key))}"{off}></span>')

    def old_row(x: dict) -> str:
        key = x["top"]
        loose = (_files_row(t, f'o:{key}{migrate.LOOSE}', x["loose"],
                            to(f"o:{key}{migrate.LOOSE}") + _knob(t, t("board.old_files", name=x["name"]))
                            + old_fields(key + migrate.LOOSE, x["loose_kind"], x["loose_targets"]), ACCEPT_OLD)
                 if x["loose"] and x.get("subs") else "")
        kids = loose + "".join(old_row(s) for s in x.get("subs") or [])
        return (f'<li class="grp"><div class="node rb-node old" data-node="o:{e(key)}" data-path="{e(key)}" data-name="{e(x["name"])}" '
                f'data-accept="{ACCEPT_OLD}">'
                f'{GRIP}<span class="t">{e(x["name"])}</span>{_fold(t, x["name"], bool(kids))}'
                f'{to("o:" + key)}{_knob(t, x["name"])}'
                f'{old_fields(key, x["kind"], x["targets"])}</div>'
                + (f'<ul class="kids">{kids}</ul>' if kids else "") + '</li>')

    old = "".join(old_row(o) for o in bd["old"])
    has_old = bool(old)
    # The kit's tones (hmkit ui/board.css): a person's link is green, a learned one is the dashed amber `trying`.
    tone = {"learned": "trying"}
    links = json.dumps([l | {"tone": tone.get(l["tone"], l["tone"])} for l in bd["links"]], separators=(",", ":"))
    col = (lambda cls, head, body, extra="": f'<div class="rb-col col {cls}"><h3 class="colhead">{head}</h3>'
           f'<ol class="nodes">{body}</ol>{extra}</div>')
    new_folder = (f'<button type="button" class="btn newarea" data-into="{e(bd["root"] or "")}">{e(t("board.new_folder"))}</button>'
                  if is_admin and bd["root"] is not None else "")
    # The kit's filter field sits on the Rules line (data-rb-filter): the Copied to column is too narrow.
    return (heading(t, t("board.rules_title"), t("board.rules_info")).replace('class="headline"', 'class="headline" data-rb-filter', 1)
            # The kit board (hmkit blocks/ui.md "The mapping board"): a link is a fetch post to data-action; the
            # form's own action is the page without JavaScript, one Save for every row's field.
            # On a phone the board keeps its columns and pans sideways in .board-pan (app.css).
            + '<div class="board-pan">'
            + f'<form class="rb board{" has-old" if has_old else ""}" id="board" data-board data-confirm method="post" '
              f'action="{e(b)}/ops/save" data-action="{e(b)}/ops/link" data-filter="{e(t("board.filter"))}" data-links="{e(links)}">'
            + (col("c-old", e(t("board.col_old")), old) if has_old else "")
            + col("c-kind", e(t("board.col_kind")), kinds)
            + col("c-folder", f'<span>{e(t("board.col_folder"))}</span><span>{e(t("board.col_sub"))}</span>', folders, new_folder)
            + col("c-app", f'<span>{e(t("board.col_apps"))}</span><a class="btn-link" href="/_hmc/routing">{e(t("board.routing"))}</a>', apps)
            + '<svg class="rb-wires" aria-hidden="true"></svg>'
            + '<datalist id="ops-folders">' + "".join(f'<option value="{e(p)}">' for p in dict.fromkeys(paths))
            + '</datalist>'
            + (f'<p class="nojs"><button class="btn btn-primary">{e(t("board.save"))}</button></p>' if is_admin else "") + '</form></div>'
            + (f'<form class="row nojs" method="post" action="{e(b)}/files/act"><input type="hidden" name="do" value="new">'
               f'<input type="hidden" name="into" value="{e(bd["root"] or "")}"><input type="hidden" name="back" value="">'
               f'<input name="name" placeholder="{e(t("board.new_folder"))}" aria-label="{e(t("board.new_folder"))}" required>'
               f'<button class="btn">{e(t("board.make_it"))}</button></form>' if new_folder else ""))


def _proposal_state(conn) -> str:
    return {"asking": "asking", "failed": "failed"}.get((proposal.job(conn) or {}).get("state"), "none")


def _proposal_status(t, conn) -> str:
    """The proposed layout in the banner: the advice; while asking, a bar of the calls and the phase; a
    failure with its reason; a proposal with what is left to decide in HMC."""
    j = proposal.job(conn) or {}
    if j.get("state") == "asking":
        bar = (f'<progress max="{j["steps"]}" value="{max(0, j["step"] - 1)}"></progress>' if j.get("steps")
               else "<progress></progress>")
        so_far = proposal.took(time.time() - (j.get("started") or j.get("at") or time.time()))
        return (f'<p class="mig-asking">{e(t("mig.asking", phase=j.get("phase") or "", so_far=so_far))}</p>'
                f'{bar}')
    if j.get("state") == "failed":
        return (f'<p class="mig-failed">{e(t("mig.proposal_failed", error=j.get("error") or ""))}</p>'
                f'<p>{e(t("mig.propose"))}</p>')
    rows = proposal.rows(conn)
    if rows:
        open_ = sum(r["state"] == "proposed" for r in rows)
        return f'<p>{e(t("mig.proposal_ready", n=len(rows), areas=len(proposal.areas(conn)), open=open_))}</p>'
    return f'<p>{e(t("mig.propose"))}</p>'


# The banner's title opens HMC's Migration fold on the app's page (HMC: each app node's fold is
# `#menu-<id>`), whose first row leads back here: a status that names a decision links to it.
MIGRATION_MENU = f"/_hmc/registry/{mount.NAME}#menu-migration"


def _mig_title(t) -> str:
    return (f'<h2><a href="{MIGRATION_MENU}" title="{e(t("mig.open"))}">{e(t("mig.title"))} ›</a></h2>')


def _migration_banner(t, b: str, conn) -> str:
    """The migration's banner above the board, for an admin while it is not finished (docs/user.md,
    "Migration"): Start or Resume with the advice to check the old documents and put the irrelevant ones
    into a folder called Other; the count and the estimate while it runs; and Restart when it does not run.
    Before a layout exists, the advice names Propose layout and Make the new layout in HMC's menu.
    Empty when there is nothing to migrate: a fresh archive, or one whose old folders are gone."""
    j = migrate.job(conn)
    if j and j["state"] == "finished":
        return ""
    if j and j["state"] == "finishing":   # where the finish is; app.js re-reads it until it is done
        n, m = j["step"] or 0, j["steps"] or 0
        line = {"zipping": t("mig.fin_zipping", n=f"{n:,}", m=f"{m:,}"), "checking": t("mig.fin_checking", m=f"{m:,}"),
                "removing": t("mig.fin_removing", n=n + 1, m=m)}.get(j["phase"], t("mig.fin_waiting"))
        return (f'<section class="migbanner" id="migration-banner" data-state="finishing">{_mig_title(t)}'
                f'<p class="mig-count">{e(line)}</p></section>')
    if layout.root(conn) is None and conn.execute("SELECT 1 FROM item WHERE state = 'filed' LIMIT 1").fetchone():
        # an old tree and no layout yet: the first step is HMC's, Propose layout or Make the new layout;
        # while the model is asked the banner shows where it is and app.js re-reads it
        return (f'<section class="migbanner" id="migration-banner" data-state="{_proposal_state(conn)}">'
                f'{_mig_title(t)}{_proposal_status(t, conn)}</section>')
    if not j and not (layout.root(conn) and migrate._old(conn)):
        return ""
    k = migrate.counts(conn)
    state = (j or {}).get("state")
    run = state == "running"
    parts = [_mig_title(t)]
    if k["total"]:
        parts.append(f'<p class="mig-count">{e(t("mig.progress", done=k["done"], total=k["total"]))}</p>')
    go = ""
    if not j or (not run and k["pending"]) or not k["total"]:
        parts.append(f'<p>{e(t("mig.advice"))}</p>')
        go = (f'<form method="post" action="{e(b)}/ops/migration/start">'
              f'<button class="btn btn-primary mig-go">{e(t("mig.resume" if j else "mig.start"))}</button></form>')
    elif not run:
        parts.append(f'<p>{e(t("mig.all_copied"))}</p>')
    if k["pending"] and (run or j):
        est = migrate.estimate(conn)
        if est:
            unit, n = migrate.left(est["seconds"])
            parts.append(f'<p class="mig-est">{e(t("mig.est_hours" if unit == "hours" else "mig.est_days", n=n))}</p>')
        else:
            parts.append(f'<p class="mig-est faint-text">{e(t("mig.est_wait"))}</p>')
    gone = migrate.removed_originals(conn) if j else 0
    if gone:
        parts.append(f'<p class="mig-removed">{e(t("mig.removed", n=gone))}</p>')
    again = ""
    if j and not run:
        p = migrate.restart_plan(conn)
        read = p["new"] + p["changed"] + p["pending"]
        again = (
            f'<details class="restart" id="fold-restart"><summary class="btn">{e(t("mig.restart"))}</summary>'
            f'<form method="post" action="{e(b)}/ops/migration/restart">'
            f'<label><input type="radio" name="mode" value="delta" checked> '
            f'{e(t("mig.restart_delta", read=read, new=p["new"], changed=p["changed"], pending=p["pending"], unchanged=p["unchanged"], removed=p["removed"]))}</label>'
            f'<label><input type="radio" name="mode" value="reread"> '
            f'{e(t("mig.restart_reread", copies=p["copies"], total=p["total"]))}</label>'
            f'<button class="btn btn-primary">{e(t("mig.restart_go"))}</button></form></details>')
    if go or again:
        # one row of buttons: Start or Resume beside Restart (the full-width Resume
        # was out of all proportion); an open Restart takes the row's width under them
        parts.append(f'<div class="mig-actions">{go}{again}</div>')
    return f'<section class="migbanner" id="migration-banner" data-state="{e(state or "none")}">{"".join(parts)}</section>'


def _persons_html(t, b: str, conn, admin: bool, opened: bool) -> str:
    """The Persons fold below the board: every name documents carry, whom it is bound to in the household,
    and how many documents name it. A name can be edited, joined to a household person or said to be no
    person; making a new household person is HMC's (an app cannot), so Add to household is its page."""
    found = persons.listing(conn)
    if not found:
        return ""
    new = sum(p["state"] == "proposed" for p in found)
    off = "" if admin else " disabled"
    household = [(h["handle"], runtime.display(h["handle"])) for h in runtime.household() if h.get("handle")]
    rows = ""
    for p in found:
        state = {"bound": t("persons.bound", name=runtime.display(p["handle"]) if p["handle"] else ""),
                 "proposed": t("persons.proposed"), "ignored": t("persons.ignored")}[p["state"]]
        pick = _select("handle", t("persons.same_as"), None, [x for x in household if x[0] != p["handle"]])
        acts = ""
        if admin:
            acts = (f'<button class="btn" name="do" value="name">{e(t("board.save"))}</button>'
                    f'<span class="pick">{pick}<button class="btn" name="do" value="bind">{e(t("persons.same_as"))}</button></span>')
            if p["state"] == "proposed":
                acts += (f'<a class="btn" href="/_hmc/apps/{mount.NAME}/people">{e(t("persons.add"))}</a>'
                         f'<button class="btn" name="do" value="ignore">{e(t("persons.not"))}</button>')
            elif p["state"] == "ignored":
                acts += f'<button class="btn" name="do" value="undo">{e(t("persons.undo"))}</button>'
        rows += (f'<li class="person {p["state"]}"><form method="post" action="{e(b)}/persons/{p["id"]}">'
                 f'<div class="pname"><input name="name" value="{e(p["name"])}" maxlength="{persons.MAX_NAME}" '
                 f'aria-label="{e(t("persons.name", name=p["name"]))}" autocomplete="off"{off}>'
                 f'<span class="faint">{e(state)}</span><span class="num">{e(t("persons.count", n=p["count"]))}</span></div>'
                 f'<div class="pacts">{acts}</div></form></li>')
    sub = t("persons.sub_new", n=len(found), new=new) if new else t("persons.sub", n=len(found))
    return foldsec("persons", t("persons.title"), sub,
                   info(t, t("persons.info")) + f'<ul class="persons">{rows}</ul>', opened)


def tr(request: Request):
    """The request's translator: `Accept-Language`, English when it names nothing we ship."""
    return i18n.translator(i18n.pick(request.headers.get("accept-language")))


def routes(r: APIRouter, base: str, person, admin) -> None:
    b = base

    def same_site(request: Request) -> None:
        if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
            raise HTTPException(403, "cross-site form refused")

    def back(path: str, msg: str, fold: str = "", at: str = "") -> RedirectResponse:
        """Back to a page with a message; `fold` names the fold to open again and `at` the place to
        land (a save "causing full page reload and jump to the top")."""
        sep = "&" if "?" in path else "?"
        q = {"msg": msg} | ({"open": fold} if fold else {})
        at = at or (f"fold-{fold}" if fold else "")
        return RedirectResponse(f"{b}/{path}{sep}{urlencode(q)}" + (f"#{at}" if at else ""), status_code=303)

    async def form_of(request: Request, lists: str = "") -> dict:
        """The form, one value per field; fields starting with `lists` keep every value (a multiple select)."""
        same_site(request)
        raw = (await request.body()).decode("utf-8", "replace")
        return {k: v if lists and k.startswith(lists) else v[0]
                for k, v in parse_qs(raw, keep_blank_values=True).items()}

    def after(f: dict) -> str:
        """Where a form of the folders leads: the page it says it came from, else the board, whose menu sends them too."""
        return safe_from(f.get("from")) or "ops"

    def here(request: Request) -> str:
        """This page as a path relative to the base, with its query but no message or `from`: what a
        link into a document or folder carries as `from`, so that page's Back returns here. The
        folders' top is "?", never empty, because an empty `from` means none was given."""
        path = request.url.path
        rel = (path[len(b):] if path.startswith(b) else path).lstrip("/")
        q = urlencode([(k, v) for k, v in request.query_params.multi_items() if k not in ("msg", "from")])
        return rel + (f"?{q}" if q or not rel else "")

    # --- the archive: Folders, Newest, Review, a search ------------------------------------------

    def search_bar(t, q: str = "", close: str = "", opened: bool = False) -> str:
        return bars(t).find(f"{b}/search", t("search.hint"), q=q, close=f"{b}/{close}", open_=opened)

    def view(request: Request) -> dict:
        """The options of a list of documents, only what is set."""
        got = {k: (request.query_params.get(k) or "").strip()[:80] for k in ("order", "person", "kind")}
        got["order"] = got["order"] if got["order"] in ("date",) else ""
        return {k: v for k, v in got.items() if v}

    def options(t, conn, request: Request, orders) -> str:
        """P3: the order, one person, one kind. `orders` is [(value, words)], the first one the usual."""
        k, now = bars(t), view(request)
        held = [(x, v) for x, v in request.query_params.items() if x == "path"]

        def to(**q) -> str:
            left = held + [(x, v) for x, v in ({**now, **q}).items() if v]
            return request.url.path + (f"?{urlencode(left)}" if left else "")
        items = "".join(k.link(words, to(order=v), on=now.get("order", "") == v) for v, words in orders)
        for col, anything in (("person", t("any.person")), ("kind", t("any.kind"))):
            seen = store.seen(conn, col)
            if len(seen) > 1 or col in now:
                items += k.RULE + k.link(anything, to(**{col: ""}), on=col not in now)
                items += "".join(k.link(v[:1].upper() + v[1:], to(**{col: v}), on=now.get(col) == v) for v in seen)
        return k.menu("options", t("nav.options"), items, dot=bool(now))

    def doc_row(t, i: dict, frm: str, line: str = "") -> str:
        line = line or " · ".join(x for x in (i["counterparty"], day(i["doc_date"])) if x)
        return (f'<li data-id="{i["id"]}"><a class="row-link doc" href="{e(b)}/{e(with_from(f"items/{i["id"]}", frm))}">{icon("document")}'
                f'<span class="w"><span class="t">{e(i["title"] or i["filename"])}</span><span class="m">{e(line)}</span></span></a></li>')

    def folder_row(t, f: dict, on: bool = False) -> str:
        return (f'<li><a class="row-link" href="{e(b)}/{e(folder_url(f["path"]))}"{" aria-current=page" if on else ""}>{icon("folder")}'
                f'<span class="w"><span class="t">{e(f["name"])}</span><span class="m">{e(count(t, f["total"]))}</span></span></a></li>')

    def count(t, n: int) -> str:
        return t("count.one") if n == 1 else t("count.many", n=n)

    def group(title: str, rows: str, cls: str = "docs") -> str:
        """A titled part of a list; its title follows the reader into the header (bars.js)."""
        return f'<section><h2 class="group" data-context="{e(title)}">{e(title)}</h2><ul class="{cls}">{rows}</ul></section>' if rows else ""

    def nothing(t, title: str, text: str) -> str:
        return (f'<div class="nothing"><h2>{e(title)}</h2><p>{e(text)}</p>'
                f'<a class="btn btn-primary" href="{e(b)}/new" data-upload>{e(t("upload.menu"))}</a></div>')

    def chosen(t, conn, frm: str) -> tuple[str, str, str]:
        """P4 for a list of documents: (the Select button, its actions, the two questions)."""
        ways = "".join(f'<option value="{e(f["path"])}">' for f in store.folders(conn))
        send = f'<button type="button" data-act="send" data-one data-to="/_hmc/send/new?uri=" data-uri="{e(store.uri(0))[:-1]}" disabled>{e(t("item.send_to"))}</button>' if runtime.siblings() else ""
        acts = (f'<button type="button" data-act="move" disabled>{e(t("item.move"))}</button>{send}'
                f'<button type="button" class="danger" data-act="delete" disabled>{e(t("select.delete"))}</button>')
        keep = f'<input type="hidden" name="ids"><input type="hidden" name="from" value="{e(frm)}">'
        no = f'<button type="button" class="btn" data-close>{e(t("ui.cancel"))}</button>'
        asks = (f'<dialog class="confirm" id="ask-move"><form method="post" action="{e(b)}/selection/move">{keep}<div class="field"><label for="to">{e(t("item.move_to"))}</label>'
                f'<input id="to" name="folder" list="folders" required autocomplete="off"></div><datalist id="folders">{ways}</datalist>'
                f'<div class="row">{no}<button class="btn btn-primary">{e(t("item.move"))}</button></div></form></dialog>'
                f'<dialog class="confirm" id="ask-delete"><p><b>{e(t("select.delete_q"))}</b> {e(t("select.delete_body", days=clip.TRASH_DAYS))}</p>'
                f'<form method="post" action="{e(b)}/selection/delete" class="row">{keep}{no}<button class="btn btn-danger">{e(t("select.delete"))}</button></form></dialog>')
        return bars(t).select(t("select.word"), t("select.done")), acts, asks

    def listed(t, request: Request, sub: str, title: str, name: str, body: str, msg: str, docs: bool, folder: str = "", orders=(), **kw) -> HTMLResponse:
        """A page with documents on it: the options, Select while there are any, the search and Tools."""
        conn = request.app.state.conn
        select, acts, asks = chosen(t, conn, here(request)) if docs else ("", "", "")
        return page(t, b, title, name, f'<div data-counted="{e(t("select.count", n="{n}"))}">{body}</div>{asks}', msg, who=sub, admin=is_admin(request),
                    options=options(t, conn, request, orders) if orders else "", select=select, acts=acts,
                    find=search_bar(t, close=here(request).lstrip("?")), tools=tools_menu(t, b, folder), asks=store.review_count(conn), wide=docs, **kw)

    def shelf(request: Request, path: str, msg: str, sub: str):
        t = tr(request)
        conn, root = request.app.state.conn, request.app.state.root
        got, now = store.browse(conn, root, path), view(request)
        docs = [i for i in got["items"] if all(i[k] == now[k] for k in ("person", "kind") if k in now)]
        if "order" in now:
            docs.sort(key=lambda i: i["doc_date"] or "", reverse=True)
        lost = layout.unsorted(conn)
        inside = [f for f in got["folders"] if f["path"] != lost]
        aside = [f for f in got["folders"] if f["path"] == lost]
        rows = "".join(folder_row(t, f) for f in inside)
        body = (f'<ul class="docs">{rows}</ul>' if rows else "") + (
            group(t("folder.here"), "".join(doc_row(t, i, here(request)) for i in docs)) if docs else "") + (
            group(t("folder.lost"), "".join(folder_row(t, f) for f in aside)))
        orders = [("", t("order.name")), ("date", t("order.date"))]
        if not path:
            return listed(t, request, sub, t("nav.folders"), "folders", body or nothing(t, t("empty.title"), t("empty.text")), msg, bool(docs),
                          orders=orders if docs else (), context=t("folder.all"))
        # the folders beside this one, for a window that has room for them
        up = path.rsplit("/", 1)[0] if "/" in path else ""
        tree_ = "".join(folder_row(t, f, f["path"] == path) for f in store.browse(conn, root, up)["folders"])
        note = notes.get(conn, path)
        about = f'<p class="faint">{e(note["text"])}</p>' if note and note["state"] == "accepted" and note["text"] else ""
        body = f'<nav class="siblings" aria-label="{e(t("nav.folders"))}"><ul class="docs">{tree_}</ul></nav><div class="inside">{about}{body or empty(t, now)}</div>'
        return listed(t, request, sub, path.rsplit("/", 1)[-1], "folders", body, msg, bool(docs), folder=path, orders=orders,
                      context=" · ".join(x for x in (up.replace("/", " / "), count(t, len(docs) if not inside else sum(f["total"] for f in inside) + len(docs))) if x),
                      back=folder_url(up))

    def empty(t, now: dict) -> str:
        return f'<p class="empty">{e(t("search.nothing" if now else "folder.empty"))}</p>'

    @r.get("/", response_class=HTMLResponse)
    def home(request: Request, msg: str = "", sub: str = Depends(person)):
        """Folders: the archive as it lies on the disk."""
        return shelf(request, "", msg, sub)

    @r.get("/folder", response_class=HTMLResponse)
    def folder_page(request: Request, path: str = "", msg: str = "", sub: str = Depends(person)):
        return shelf(request, path.strip("/"), msg, sub)

    @r.get("/newest", response_class=HTMLResponse)
    def newest_page(request: Request, before: int = 0, msg: str = "", sub: str = Depends(person)):
        """What came in, the latest first, or by the date on the document; each with the folder it went to."""
        t = tr(request)
        conn, now = request.app.state.conn, view(request)
        got = store.newest(conn, now.get("person"), now.get("kind"), "order" in now, before, 60)
        today = dt.date.today()

        def when_(i: dict) -> str:
            d = dt.date.fromisoformat(i["doc_date"][:10]) if "order" in now and i["doc_date"] else None if "order" in now else dt.date.fromtimestamp(i["added_at"])
            if d is None:
                return t("newest.no_date")
            if d == today:
                return t("newest.today")
            if today - dt.timedelta(days=7) < d < today:
                return t("newest.week")
            return f"{t('month.' + str(d.month))} {d.year}"
        groups: dict[str, list] = {}
        for i in got:
            groups.setdefault(when_(i), []).append(i)

        def line(i: dict) -> str:
            into = t("newest.into", folder=i["folder"].replace("/", " / ")) if i["folder"] else shown(t, "state", i["state"], STATES)
            return " · ".join(x for x in (i["counterparty"], into) if x)
        body = "".join(group(name, "".join(doc_row(t, i, here(request), line(i)) for i in some)) for name, some in groups.items())
        if len(got) == 60:
            q = {**now, "before": before + 60 if "order" in now else got[-1]["id"]}
            body += f'<p class="row"><a class="btn" href="{e(b)}/newest?{e(urlencode(q))}">{e(t("newest.more"))}</a></p>'
        n = store.filed(conn)
        return listed(t, request, sub, t("nav.newest"), "newest", body or (empty(t, now) if now else nothing(t, t("empty.title"), t("empty.text"))), msg, bool(got),
                      orders=[("", t("order.newest")), ("date", t("order.date"))], context=count(t, n))

    @r.get("/review", response_class=HTMLResponse)
    def review_page(request: Request, msg: str = "", sub: str = Depends(person)):
        """What the archive was not sure about, each with its likeliest answer. An answer teaches the archive."""
        t = tr(request)
        conn = request.app.state.conn
        n, cards = store.review_count(conn), []
        for i in store.review(conn, 30):
            to, act = f'{e(b)}/{e(with_from(f"items/{i["id"]}", "review"))}', f'{e(b)}/items/{i["id"]}'
            if i["state"] == "failed":
                why = i["error"] or shown(t, "state", "failed", STATES)
                first = (f'<form method="post" action="{act}/retry"><input type="hidden" name="from" value="review"><input type="hidden" name="home" value="1">'
                         f'<button class="btn">{e(t("item.read_again"))}</button></form>')
            else:
                why = " · ".join(x for x in (i["counterparty"] or t("review.no_sender"), day(i["doc_date"])) if x)
                first = (f'<form method="post" action="{act}/move"><input type="hidden" name="from" value="review"><input type="hidden" name="home" value="1">'
                         f'<input type="hidden" name="folder" value="{e(i["near"])}"><button class="btn">{e(t("review.into", folder=i["near"].rsplit("/", 1)[-1]))}</button></form>') if i["near"] else ""
            cards.append(f'<li class="ask"><a class="row-link doc" href="{to}">{icon("document")}<span class="w"><span class="t">{e(i["title"] or i["filename"])}</span>'
                         f'<span class="m">{e(why)}</span></span></a><div class="row">{first}<a class="btn" href="{to}">{e(t("review.other"))}</a></div></li>')
        for x in notes.waiting(conn):
            cards.append(f'<li class="ask"><form method="post" action="{e(b)}/files/describe"><input type="hidden" name="from" value="review"><input type="hidden" name="path" value="{e(x["path"])}">'
                         f'<label class="t" for="n-{e(folder_key(x["path"]))}">{icon("folder")} {e(t("review.folder", name=x["path"].replace("/", " / ")))}</label>'
                         f'<textarea id="n-{e(folder_key(x["path"]))}" name="text" rows="3">{e(x["text"])}</textarea><div class="row"><button class="btn">{e(t("review.use"))}</button></div></form></li>')
        body = (f'<ul class="asks">{"".join(cards)}</ul><p class="faint">{e(t("review.teaches"))}</p>' if cards
                else f'<div class="nothing"><h2>{e(t("review.none"))}</h2><p>{e(t("review.teaches"))}</p></div>')
        return listed(t, request, sub, t("nav.review"), "review", body, msg, False, context=t("review.count", n=n))

    @r.get("/search", response_class=HTMLResponse)
    def search_page(request: Request, q: str = "", msg: str = "", sub: str = Depends(person)):
        """Folders and documents by name, sender or summary, then the words inside the documents."""
        t = tr(request)
        conn, q = request.app.state.conn, q.strip()[:200]
        folders, names, texts = store.find(conn, q) if q else ([], [], [])
        body = (group(t("search.folders"), "".join(folder_row(t, f) for f in folders))
                + group(t("search.names"), "".join(doc_row(t, i, here(request), " · ".join(x for x in (i["counterparty"], (i["folder"] or "").replace("/", " / "), day(i["doc_date"])) if x)) for i in names))
                + group(t("search.text"), "".join(doc_row(t, i, here(request), i["snippet"]) for i in texts), "docs inside-text"))
        docs = bool(names or texts)
        select, acts, asks = chosen(t, conn, here(request)) if docs else ("", "", "")
        return page(t, b, t("nav.search"), "search", f'<div data-counted="{e(t("select.count", n="{n}"))}">{body or (empty(t, {"q": q}) if q else "")}</div>{asks}', msg,
                    who=sub, admin=is_admin(request), select=select, acts=acts, find=search_bar(t, q, opened=True), tools=tools_menu(t, b),
                    asks=store.review_count(conn), context=t("search.by"), wide=docs)

    @r.get("/new", response_class=HTMLResponse)
    def new_page(request: Request, sub: str = Depends(person)):
        """What Tools' first entry leads to without a script."""
        t = tr(request)
        body = (f'<form class="fill" method="post" action="{e(b)}/upload" enctype="multipart/form-data"><div class="field"><label for="up">{e(t("upload.which"))}</label>'
                f'<input id="up" type="file" name="file" accept="{ACCEPT}" multiple required></div><button class="btn btn-primary">{e(t("upload.send"))}</button></form>')
        return page(t, b, t("upload.menu"), "new", body, who=sub, admin=is_admin(request), back="newest")

    @r.get("/folder/new", response_class=HTMLResponse)
    def folder_new_page(request: Request, path: str = "", sub: str = Depends(person)):
        t = tr(request)
        path = path.strip("/")
        body = (f'<form class="fill" method="post" action="{e(b)}/files/new"><input type="hidden" name="path" value="{e(path)}"><input type="hidden" name="from" value="{e(folder_url(path) or "?")}">'
                f'<div class="field"><label for="fn">{e(t("folder.name"))}</label><input id="fn" name="name" required autocomplete="off" autofocus></div>'
                f'<button class="btn btn-primary">{e(t("folder.make"))}</button></form>')
        return page(t, b, t("folder.new"), "new", body, who=sub, admin=is_admin(request), back=folder_url(path), context=path.replace("/", " / ") or t("folder.all"))

    @r.post("/selection/{what}")
    async def selection(what: str, request: Request, sub: str = Depends(person)):
        """Move or delete several documents; each is one step, so a refusal keeps what was done before it."""
        f = await form_of(request)
        t = tr(request)
        app = request.app
        at = safe_from(f.get("from")) or "newest"
        ids = [int(i) for i in f.get("ids", "").split(",") if i.isdigit() and len(i) < 19][:200]
        if what not in ("move", "delete") or not ids:
            return back(at, t("flash.nothing"))
        done, why = 0, ""
        for iid in ids:
            try:
                if what == "move":
                    store.move(app.state.conn, app.state.root, sub, iid, f.get("folder", ""))
                else:
                    clip.delete_item(app.state.conn, app.state.root, app.state.data_dir, sub, iid)
                done += 1
            except errors.NotFound:
                why = t("flash.gone")
            except (errors.Invalid, errors.Conflict, tree.Unsafe, OSError) as x:
                why = errors.say(x, t)
        w = getattr(app.state, "worker", None)
        if w:
            w.wake()
        said = t("flash.selection_" + what, n=done, days=clip.TRASH_DAYS)
        return back(at, said + (f" {t('flash.not_done', why=why)}" if why else ""))

    @r.get("/ops", response_class=HTMLResponse)
    def operations(request: Request, msg: str = "", open: str = "", sub: str = Depends(person)):
        """Operations (0.21.0): the board. File explorer, Rules and Routing went ("We
        don't really need document handling UI, it's workflow handling"); the Migration's controls are HMC's
        menu since 1.02.0 (menu.py, HMC#557)."""
        t = tr(request)
        conn = request.app.state.conn
        admin_ = is_admin(request)
        model = models.label(models.purpose("embed.text"))
        cov = routing.coverage(conn, model)
        light = (_light("fair", t("home.vectors_off")) if not model else
                 _light("good" if cov["scored"] == cov["total"] else "fair",
                        t("home.vectors", scored=cov["scored"], total=cov["total"], model=model)))
        # A link from the app into HMC is allowed; HMC#557 forbids only the reverse.
        # The sentence moves its link with the language, so the catalogue holds it with a {link} placeholder.
        link = f'<a href="/_hmc/registry/{mount.NAME}">{e(t("home.hmc_path", app=mount.DISPLAY))}</a>'
        hmc = (f'<p class="hmc-link">{e(t("home.hmc", link=chr(0))).replace(chr(0), link)}</p>'
               if admin_ else "")
        body = ((_migration_banner(t, b, conn) if admin_ else "")
                + '<section class="ops" id="ops">' + _board_html(t, b, conn, admin_)
                + _persons_html(t, b, conn, admin_, open == "persons")
                + f'<p class="vectors">{light}</p>{hmc}</section>'
                + '<aside class="sheet" id="sheet" hidden></aside>')
        return page(t, b, t("nav.operations"), "ops", body, msg, board=True, who=sub, admin=admin_, back="")

    @r.post("/ops/migration/start")
    async def migration_start(request: Request, _: str = Depends(admin)):
        """The banner's Start / Resume: the same step as HMC's Migration node."""
        await form_of(request)
        t = tr(request)
        try:
            migrate.start(request.app.state.conn)
        except errors.Invalid as x:
            return back("ops", t("flash.not_saved", why=errors.say(x, t)))
        w = getattr(request.app.state, "worker", None)
        if w:
            w.wake()
        return back("ops", t("flash.migration_started"))

    @r.post("/ops/migration/restart")
    async def migration_restart(request: Request, _: str = Depends(admin)):
        """The banner's Restart: `mode` delta (changes only) or reread (complete re-read), never while running."""
        f = await form_of(request)
        t = tr(request)
        app = request.app
        try:
            out = await run_in_threadpool(migrate.restart, app.state.conn, app.state.root, app.state.data_dir,
                                          f.get("mode", ""))
        except (errors.Invalid, OSError) as x:
            return back("ops", t("flash.not_saved", why=errors.say(x, t) if isinstance(x, errors.Invalid) else str(x)))
        if getattr(app.state, "worker", None):
            app.state.worker.wake()
        return back("ops", t("flash.migration_restarted", undone=out["undone"], pending=out["pending"]))

    @r.post("/persons/{pid}")
    async def persons_act(pid: str, request: Request, _: str = Depends(admin)):
        """The Persons fold's buttons: `do` is name, bind (Same as), ignore or undo."""
        f = await form_of(request)
        t = tr(request)
        conn, root = request.app.state.conn, request.app.state.root
        try:
            do = f.get("do", "")
            if do == "name":
                problems = persons.rename(conn, root, pid, f.get("name", ""))
            elif do == "bind":
                problems = persons.bind(conn, root, pid, f.get("handle", ""))[1]
            elif do in ("ignore", "undo"):
                problems = persons.decide(conn, root, pid, "ignored" if do == "ignore" else "proposed")[1]
            else:
                return back("ops", t("flash.nothing"), fold="persons")
        except (errors.Invalid, errors.NotFound) as x:
            return back("ops", t("flash.not_saved", why=errors.say(x, t)), fold="persons")
        return back("ops", t("flash.person_problems", n=len(problems), first=problems[0]) if problems else t("flash.saved"),
                    fold="persons")

    @r.get("/rules")
    @r.get("/routing")
    @r.get("/layout")
    def gone_pages(_: str = Depends(person)):
        """Rules, Routing and Layout are Operations now (a link to a rule still points at them)."""
        return RedirectResponse(f"{b}/ops", status_code=303)

    @r.get("/files")
    def files_gone(path: str = "", _: str = Depends(person)):
        return RedirectResponse(f"{b}/{folder_url(path)}", status_code=303)

    def _node(v: str, kind: str) -> str:
        if not v.startswith(kind + ":"):
            raise errors.Invalid(key="err.no_link")
        return v[len(kind) + 1:]

    @r.post("/ops/link")
    async def ops_link(request: Request, sub: str = Depends(admin)):
        """One link of the board (`from`, `to` as board.py names them). The kit board says what it wants in
        `on` (1: there, a learned one made a person's; 0: gone), so a second drag onto a link never undoes it;
        without `on` the link is toggled. `keep` makes a learned place a person's."""
        f = await form_of(request)
        t = tr(request)
        conn = request.app.state.conn
        a, z = f.get("from", ""), f.get("to", "")
        want = {"1": True, "0": False}.get(f.get("on", ""))
        try:
            if f.get("keep"):
                layout.keep_kind(conn, f["keep"])
                msg = t("flash.keep", kind=f["keep"])
            elif a.startswith("k:") and z.startswith("a:"):
                # Kind → app: the kind's route, one app per kind. HMC reads it as a kind rule and copies
                # nothing until a person starts it there.
                kind, app = a[2:], z[2:]
                if not app.isascii() or not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", app):
                    raise errors.Invalid(key="err.not_app")
                here = store.routes(conn).get(kind) == app
                add = want if want is not None else not here
                if add:
                    store.set_route(conn, kind, app)
                    msg = t("flash.kind_copied", kind=kind, app=app)
                else:
                    if here:
                        store.set_route(conn, kind, None)
                    msg = t("flash.kind_not_copied", kind=kind)
            elif a.startswith("f:") and z.startswith("a:"):
                # Folder → app: the routes of the kinds filed there, drawn as one wire. Removing it stops
                # copying each of them to the app; there is nothing to add, a kind is linked on its own.
                aid, _, path = a[2:].partition("|")
                app, routes = z[2:], store.routes(conn)
                ks = [r["kind"] for r in conn.execute("SELECT kind FROM place WHERE area = ? AND sub = ? ORDER BY kind",
                                                      (aid, path)) if routes.get(r["kind"]) == app]
                if not ks:
                    return back("ops", t("flash.nothing"), at="ops")
                if want is False:
                    for k in ks:
                        store.set_route(conn, k, None)
                    msg = t("flash.kind_not_copied", kind=", ".join(ks))
                else:
                    msg = t("flash.kind_copied", kind=", ".join(ks), app=app)
            elif a.startswith("k:"):
                kind = a[2:]
                aid, _, path = _node(z.replace("n:", "f:", 1), "f").partition("|")
                p = conn.execute("SELECT area, sub FROM place WHERE kind = ?", (kind,)).fetchone()
                here = bool(p and (p["area"], p["sub"]) == (aid, path))
                add = want if want is not None else not here
                if add:   # also a learned place that is there: link_kind makes it a person's
                    layout.link_kind(conn, kind, aid, path)
                    area = conn.execute("SELECT path FROM area WHERE id = ?", (aid,)).fetchone()["path"]
                    msg = t("flash.kind_files", kind=kind, where=area.rsplit("/", 1)[-1] + ("/" + path if path else ""))
                else:
                    if here:
                        layout.unlink_kind(conn, kind)
                    msg = t("flash.kind_none", kind=kind)
            elif a.startswith("o:") and z.startswith("k:"):
                key, kind = a[2:], z[2:]
                now = conn.execute("SELECT kind FROM migration_kind WHERE top = ?", (key,)).fetchone()
                same = bool(now and now["kind"] == kind)
                add = want if want is not None else not same
                if add or same:
                    migrate.set_kind(conn, key, kind if add else None, sub)
                msg = t("flash.old_kind", old=key, kind=kind) if add else t("flash.old_nokind", old=key)
            elif a.startswith("o:"):
                key = a[2:]
                aid, _, path = _node(z.replace("n:", "f:", 1), "f").partition("|")
                if "{" in path:
                    raise errors.Invalid(key="err.old_to_fields")
                there = bool(conn.execute("SELECT 1 FROM migration_map WHERE top = ? AND area = ? AND sub = ?",
                                          (key, aid, path)).fetchone())
                add = want if want is not None else not there
                if add != there:
                    migrate.link(conn, key, f"{aid}/{path}" if path else aid, sub, add)
                msg = t("flash.old_goes", old=key) if add else t("flash.old_gone", old=key)
            else:
                return back("ops", t("flash.nothing"), at="ops")
        except (errors.Invalid, KeyError) as x:
            return back("ops", t("flash.not_linked", why=errors.say(x, t)), at="ops")
        w = getattr(request.app.state, "worker", None)
        if w:
            w.wake()
        return back("ops", msg, at="ops")

    @r.post("/ops/template")
    async def ops_template(request: Request, _: str = Depends(admin)):
        """The label editor: the kinds filed into `area` by `old` file by `new`."""
        f = await form_of(request)
        t = tr(request)
        try:
            n = layout.set_template(request.app.state.conn, f.get("area", ""), f.get("old", ""), f.get("new", ""))
        except errors.Invalid as x:
            return back("ops", t("flash.not_saved", why=errors.say(x, t)), at="ops")
        return back("ops", t("flash.saved_kinds_one" if n == 1 else "flash.saved_kinds_other", n=n), at="ops")

    @r.post("/ops/save")
    async def ops_save(request: Request, sub: str = Depends(admin)):
        """The board without JavaScript: every row's field at once."""
        f = await form_of(request)
        t = tr(request)
        conn = request.app.state.conn
        names = {r["path"].rsplit("/", 1)[-1].casefold(): r["id"] for r in conn.execute("SELECT id, path FROM area")}

        def parse(text: str) -> tuple[str, str]:
            area, _, rest = text.strip().strip("/").partition("/")
            if area.casefold() not in names:
                raise errors.Invalid(key="err.named_not_layout_folder", name=area)
            return names[area.casefold()], rest

        try:
            for k in settings.KINDS:
                if f"place.{k}" not in f:
                    continue
                v = f[f"place.{k}"].strip()
                p = conn.execute("SELECT area, sub FROM place WHERE kind = ?", (k,)).fetchone()
                if not v:
                    if p:
                        layout.unlink_kind(conn, k)
                elif not p or (p["area"], p["sub"]) != parse(v):
                    layout.link_kind(conn, k, *parse(v))
            for key in migrate.keys(conn):
                if f"okind.{key}" in f:
                    migrate.set_kind(conn, key, f[f"okind.{key}"] or None, sub)
                if f"omap.{key}" in f:
                    want = [parse(v) for v in f[f"omap.{key}"].split(";") if v.strip()]
                    have = [(r["area"], r["sub"]) for r in conn.execute(
                        "SELECT area, sub FROM migration_map WHERE top = ?", (key,))]
                    for tg in have:
                        if tg not in want:
                            migrate.link(conn, key, "/".join(x for x in tg if x), sub, False)
                    for tg in want:
                        if tg not in have:
                            migrate.link(conn, key, "/".join(x for x in tg if x), sub, True)
        except errors.Invalid as x:
            return back("ops", t("flash.not_saved", why=errors.say(x, t)), at="ops")
        return back("ops", t("flash.saved"), at="ops")

    @r.get("/ops/details")
    def ops_details(request: Request, path: str, _: str = Depends(person)):
        """The folder's details for the panel ("Date created, modified, description
        from model, statistics of amount of subfolders and files")."""
        conn, root = request.app.state.conn, request.app.state.root
        try:
            d = tree.resolve(root, path.strip("/"))
        except tree.Unsafe:
            raise HTTPException(400, "not a folder of the archive")
        if not path.strip("/") or not d.is_dir():
            raise HTTPException(404, "no such folder")
        folders = files = 0
        newest = d.stat().st_mtime
        for here, dirs, names in os.walk(d):
            dirs[:] = [x for x in dirs if not tree.skipped(x)]
            folders += len(dirs)
            for n in names:
                if not tree.skipped(n):
                    files += 1
                    try:
                        newest = max(newest, os.stat(os.path.join(here, n)).st_mtime)
                    except OSError:
                        pass
        x = (path.strip("/"), len(path.strip("/")) + 1, path.strip("/") + "/")
        first = conn.execute("SELECT MIN(COALESCE(mtime, added_at)) FROM item WHERE state != 'gone' AND "
                             "(path = ? OR substr(path, 1, ?) = ?)", x).fetchone()[0]
        st = d.stat()
        born = getattr(st, "st_birthtime", None) or min(v for v in (first, st.st_mtime) if v)
        n = notes.get(conn, path.strip("/"))
        return {"path": path.strip("/"), "name": d.name, "created": when(int(born)), "modified": when(int(newest)),
                "folders": folders, "files": files, "description": (n or {}).get("text") or "",
                "state": (n or {}).get("state") or ""}

    @r.post("/upload")
    async def upload(request: Request, sub: str = Depends(person)):
        same_site(request)
        t = tr(request)
        app = request.app
        form = await request.form(max_part_size=50 * 1024 * 1024 + 1)
        files = [f for f in form.getlist("file") if not isinstance(f, str)]
        if not files:
            return back("newest", t("flash.choose_file"))
        done, dup, refused = 0, 0, []
        for f in files:
            data = await f.read()
            mime = (f.content_type or "").split(";")[0].strip().lower()
            if mime in ("", "application/octet-stream"):
                from .reader import sniff
                mime = sniff(data) or mime
            if mime not in ("application/pdf", "image/jpeg", "image/png") or len(data) > 50 * 1024 * 1024:
                refused.append(f.filename or t("flash.a_file"))
                continue
            _, was = store.add(app.state.conn, app.state.data_dir, sub, data, f.filename or "", mime, None, "ui")
            dup += was
            done += not was
        if app.state.worker:
            app.state.worker.wake()
        parts = [t("flash.sent", n=done) if done else "",
                 t("flash.dup", n=dup) if dup else "",
                 t("flash.refused", names=", ".join(refused)) if refused else ""]
        return back("newest", "; ".join(p for p in parts if p) + ".")

    @r.get("/items/{iid}", response_class=HTMLResponse)
    def item_page(request: Request, iid: int, msg: str = "", frm: str = Query("", alias="from"),
                  sub: str = Depends(person)):
        t = tr(request)
        conn = request.app.state.conn
        frm = safe_from(frm)
        keep = f'<input type="hidden" name="from" value="{e(frm)}">' if frm else ""
        i = store.item_json(conn, store.item(conn, iid), history=True)
        # The stored words (`via`, `filed_by`) are shown through the catalogue; `Placed` has no word for a
        # filed_by this version does not know, as before.
        rows = [(t("item.kind"), i["kind"]), (t("item.date"), day(i["doc_date"])), (t("item.from"), i["counterparty"]),
                (t("item.person"), i["person"]), (t("item.folder"), i["folder"]),
                (t("item.file_name"), (i["path"] or i["filename"]).rsplit("/", 1)[-1]),
                (t("item.summary"), i["summary"]), (t("item.came_by"), shown(t, "via", i["via"], VIA)),
                (t("item.sender"), i["sender"]),
                (t("item.placed"), shown(t, "filedby", i["filed_by"], FILED_BY) if i["filed_by"] in FILED_BY else ""),
                (t("item.model"), i["model"]),
                (t("item.sure"), f"{round(i['confidence'] * 100)}%" if i["confidence"] is not None else None),
                (t("item.targets"), ", ".join(t("item.expected", app=tg["app"]) for tg in i["targets"])),
                (t("item.error"), i["error"]),
                (t("item.size"), f"{i['size'] / 1024:.0f} KB"), (t("item.added"), when(i["added_at"]))]
        attrs = "".join(f"<dt>{e(k)}</dt><dd>{e(v)}</dd>" for k, v in rows if v)
        hist = "".join(f'<li><span class="num">{when(h["at"])}</span> {e(shown(t, "hist", h["what"], HISTORY))} {e(h["detail"])} '
                       f'<span class="faint">{e(shown(t, "actor", h["actor"], ACTORS))}</span></li>' for h in i["history"])
        acts = ""
        if i["state"] == "filed":
            cur = i["folder"] or ""
            opts = "".join(f'<option value="{e(f["path"])}">' for f in store.folders(conn))
            name = (i["path"] or "").rsplit("/", 1)[-1].rsplit(".", 1)[0]
            acts += (f'<form class="fill" method="post" action="{e(b)}/items/{iid}/move">{keep}'
                     f'<div class="field"><label for="mv">{e(t("item.move_to"))}</label>'
                     f'<input id="mv" name="folder" list="folders" value="{e(cur)}" required></div>'
                     f'<datalist id="folders">{opts}</datalist><button class="btn">{e(t("item.move"))}</button>'
                     + info(t, t("item.move_info", who=i["counterparty"] or t("item.this_sender")))
                     + '</form>'
                     f'<form class="fill" method="post" action="{e(b)}/items/{iid}/rename">{keep}'
                     f'<div class="field"><label for="rn">{e(t("item.rename"))}</label><input id="rn" name="name" value="{e(name)}" required></div>'
                     f'<button class="btn">{e(t("item.rename"))}</button></form>')
        if i["state"] == "failed":
            acts += (f'<form class="fill" method="post" action="{e(b)}/items/{iid}/retry">{keep}'
                     f'<button class="btn btn-primary">{e(t("item.read_again"))}</button></form>')
        if i["via"] in store.INTAKE:
            acts += (f'<button class="btn btn-danger" id="del-open">{e(t("item.delete"))}</button>'
                     f'<dialog class="confirm" id="del"><p><b>{e(t("item.delete_q"))}</b> {e(t("item.delete_body"))}</p>'
                     f'<form method="post" action="{e(b)}/items/{iid}/delete" class="row">{keep}'
                     f'<button class="btn" id="del-close" formmethod="dialog">{e(t("ui.cancel"))}</button>'
                     f'<button class="btn btn-danger">{e(t("item.delete"))}</button></form></dialog>')
        opener = (f'<a class="btn" href="{e(b)}/api/items/{iid}/file" target="_blank" rel="noopener">{e(t("item.open"))}</a>'
                  if i["state"] != "gone" else "")
        if opener and runtime.siblings():       # HMC draws the target, the note and the result (contract 2.24)
            opener += (f' <a class="btn" href="/_hmc/send/new?uri={quote(store.uri(iid), safe="")}">'
                       f'{e(t("item.send_to"))}</a>')
        paper = (f'<a class="paper" href="{e(b)}/api/items/{iid}/file" target="_blank" rel="noopener"><img src="{e(b)}/items/{iid}/first-page" '
                 f'alt="{e(t("item.first_page"))}"></a>') if i["state"] != "gone" and (i["mime"] == "application/pdf" or (i["mime"] or "").startswith("image/")) else ""
        body = (f'<div class="detail"><section>{paper}<p class="row">{opener}</p></section>'
                f'<section><h2>{e(t("item.read_as"))}</h2><dl class="attrs">{attrs}</dl>{acts}</section></div>'
                f'<h2>{e(t("item.history"))}</h2><ul class="hist">{hist}</ul>')
        return page(t, b, i["title"] or i["filename"], "files", body, msg, who=sub, admin=is_admin(request), context=i["folder"] or "",
                    back=frm or (folder_url(i["folder"]) if i["folder"] else ""))

    @r.get("/items/{iid}/first-page")
    def first_page(iid: int, request: Request, size: int = 1100, _: str = Depends(person)):
        """The document's first page as a picture, for the page about it and the pane beside a list; `size` is its longer
        side, smaller for the phone's Review."""
        size = max(100, min(size, 1100))
        app = request.app
        row = store.item(app.state.conn, iid)
        path = tree.resolve(app.state.root, row["path"]) if row["state"] == "filed" and row["path"] else store.inbox_dir(app.state.data_dir) / row["sha256"]
        if not path.is_file():
            raise errors.NotFound()
        try:
            data = path.read_bytes()
            picture = reader.pdf_pages(data, size, pages=1)[0] if row["mime"] == "application/pdf" else reader.fit(data, size)
        except (reader.Unreadable, IndexError, OSError):
            raise errors.NotFound() from None
        return Response(picture, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})

    @r.post("/items/{iid}/move")
    async def item_move(request: Request, iid: int, sub: str = Depends(person)):
        f = await form_of(request)
        t = tr(request)
        app = request.app
        at = with_from(f"items/{iid}", safe_from(f.get("from"))) if not f.get("home") else safe_from(f.get("from"))
        try:
            out = store.move(app.state.conn, app.state.root, sub, iid, f.get("folder", ""))
        except (errors.Invalid, errors.Conflict) as x:
            return back(at, errors.say(x, t))
        return back(at, t("flash.moved", folder=out["folder"]) + " "
                    + t("flash.moved_rule" if out["rule"] else "flash.moved_hint"))

    @r.post("/items/{iid}/rename")
    async def item_rename(request: Request, iid: int, sub: str = Depends(person)):
        f = await form_of(request)
        t = tr(request)
        app = request.app
        at = with_from(f"items/{iid}", safe_from(f.get("from")))
        try:
            store.rename(app.state.conn, app.state.root, sub, iid, f.get("name", ""))
        except (errors.Invalid, errors.Conflict) as x:
            return back(at, errors.say(x, t))
        return back(at, t("flash.renamed"))

    @r.post("/items/{iid}/retry")
    async def item_retry(request: Request, iid: int, _: str = Depends(person)):
        f = await form_of(request)
        t = tr(request)
        conn = request.app.state.conn
        if store.item(conn, iid)["state"] == "failed":
            conn.execute("UPDATE item SET state = 'waiting', error = NULL WHERE id = ?", (iid,))
            if request.app.state.worker:
                request.app.state.worker.wake()
        return back(with_from(f"items/{iid}", safe_from(f.get("from"))), t("flash.retry"))

    @r.post("/items/{iid}/delete")
    async def item_delete(request: Request, iid: int, sub: str = Depends(person)):
        f = await form_of(request)
        t = tr(request)
        app = request.app
        frm = safe_from(f.get("from"))
        try:
            store.remove(app.state.conn, app.state.root, app.state.data_dir, sub, iid, "ui")
        except errors.Forbidden as x:
            return back(with_from(f"items/{iid}", frm), errors.say(x, t))
        return back(frm, t("flash.deleted"))

    @r.post("/files/rename")
    async def folder_rename(request: Request, _: str = Depends(person)):
        f = await form_of(request)
        t = tr(request)
        app = request.app
        try:
            new = layout.rename(app.state.conn, app.state.root, f.get("path", ""), f.get("name", ""))
        except errors.NotFound:
            return back(after(f), t("flash.folder_gone"))
        except (errors.Invalid, OSError) as x:
            return back(after(f), t("flash.not_renamed", why=errors.say(x, t)))
        notes.renamed(app.state.conn, f.get("path", "").strip("/"), new)
        w = getattr(app.state, "worker", None)
        if w:
            w.wake()
        return back(after(f), t("flash.folder_renamed"))

    @r.post("/files/remove")
    async def folder_remove(request: Request, _: str = Depends(person)):
        f = await form_of(request)
        t = tr(request)
        app = request.app
        path = f.get("path", "").strip("/")
        try:
            if "to" in f and not f["to"]:
                raise errors.Invalid(key="err.choose_rules_dest")
            done = layout.remove(app.state.conn, app.state.root, path, "" if f.get("to") == "-" else f.get("to", ""))
        except errors.NotFound:
            return back(after(f), t("flash.folder_gone"))
        except (errors.Invalid, OSError) as x:
            return back(after(f), t("flash.not_removed", why=errors.say(x, t)))
        moved = " " + t("flash.removed_to", to=done["to"]) if done["to"] and done["rules"] else \
            " " + t("flash.removed_rules") if done["rules"] else ""
        return back(after(f), t("flash.removed") + moved)

    @r.post("/files/merge")
    async def folder_merge(request: Request, _: str = Depends(person)):
        f = await form_of(request)
        t = tr(request)
        app = request.app
        src = f.get("path", "").strip("/")
        try:
            new = layout.merge(app.state.conn, app.state.root, src, f.get("into", ""), f.get("name", ""))
        except errors.NotFound:
            return back(after(f), t("flash.folder_gone"))
        except (errors.Invalid, tree.Unsafe, OSError) as x:
            return back(after(f), t("flash.not_merged", why=errors.say(x, t)))
        notes.renamed(app.state.conn, new, new)   # what it holds changed: described again
        w = getattr(app.state, "worker", None)
        if w:
            w.wake()
        return back(after(f), t("flash.merged"))

    @r.post("/files/act")
    async def files_act(request: Request, sub: str = Depends(person)):
        """The right-click menu (app.js): `do` is new, paste or delete; `kind` file or folder; `src` an
        item id or a folder path; `into` the folder pasted or made in; `op` cut or copy. Back to the
        page it came from (`back`), which app.js returns to where it was."""
        f = await form_of(request)
        t = tr(request)
        app = request.app
        conn, root = app.state.conn, app.state.root
        where = after(f)
        what, kind, src, into = f.get("do"), f.get("kind"), f.get("src", ""), f.get("into", "").strip("/")
        try:
            if what == "new":
                rel = layout.make(conn, root, into, f.get("name", ""))
                notes.want(conn, rel)
                msg = t("flash.folder_made", name=rel.rsplit("/", 1)[-1])
            elif what == "paste" and kind == "file":
                iid = int(src) if src.isdigit() else 0
                if f.get("op") == "cut":
                    store.move(conn, root, sub, iid, into)
                    msg = t("flash.moved_plain")
                else:
                    clip.copy_item(conn, root, sub, iid, into)
                    msg = t("flash.copied")
            elif what == "paste" and kind == "folder":
                if f.get("op") == "cut":
                    clip.move_folder(conn, root, src, into)
                    msg = t("flash.folder_moved")
                else:
                    clip.copy_folder(conn, root, sub, src, into)
                    msg = t("flash.folder_copied")
            elif what == "delete" and kind == "file":
                clip.delete_item(conn, root, app.state.data_dir, sub, int(src) if src.isdigit() else 0)
                msg = t("flash.trashed", days=clip.TRASH_DAYS)
            elif what == "delete" and kind == "folder":
                n = clip.delete_folder(conn, root, app.state.data_dir, sub, src)
                msg = t("flash.folder_trashed_one" if n == 1 else "flash.folder_trashed_other", n=n, days=clip.TRASH_DAYS)
            else:
                return back(where, t("flash.nothing"))
        except errors.NotFound:
            return back(where, t("flash.gone"))
        except (errors.Invalid, errors.Conflict, tree.Unsafe, OSError) as x:
            return back(where, t("flash.not_done", why=errors.say(x, t)))
        w = getattr(app.state, "worker", None)
        if w:
            w.wake()
        return back(where, msg)

    @r.post("/files/new")
    async def folder_new(request: Request, _: str = Depends(person)):
        f = await form_of(request)
        t = tr(request)
        app = request.app
        try:
            rel = layout.make(app.state.conn, app.state.root, f.get("path", ""), f.get("name", ""))
        except (errors.Invalid, OSError) as x:
            return back(after(f), t("flash.not_made", why=errors.say(x, t)))
        notes.want(app.state.conn, rel)
        w = getattr(request.app.state, "worker", None)
        if w:
            w.wake()
        return back(after(f), t("flash.made"))

    @r.post("/files/describe")
    async def folder_describe(request: Request, sub: str = Depends(person)):
        f = await form_of(request)
        t = tr(request)
        path = f.get("path", "")
        try:
            notes.accept(request.app.state.conn, path, f.get("text", ""), sub)
        except (errors.Invalid, errors.NotFound) as x:
            return back(after(f), t("flash.not_saved", why=errors.say(x, t)))
        return back(after(f), t("flash.described"))

    @r.get("/settings")
    def settings_gone(_: str = Depends(person)):
        """Settings became Account (HMC's app menu): the ways in are HMC's Plugins; a
        bookmark lands on Account, which says so."""
        return RedirectResponse(f"{b}/account", status_code=303)

    @r.get("/account", response_class=HTMLResponse)
    def account_page(request: Request, msg: str = "", sub: str = Depends(person)):
        return render_account(request, sub, msg)

    def render_account(request: Request, sub: str, msg: str = ""):
        """Account keeps HMC's account and nothing of the ways in: Telegram and the mailboxes belong to the
        instance, so the household's admin sets them up in HMC (hmkit blocks/plugins.md); a person's own
        mailbox was invisible to everyone else in the household."""
        t = tr(request)
        # The first line is HMC's account (hmkit blocks/ui.md, "Behind the account button"): name, passkeys and
        # passphrase are the household's, and one entry named Account must not leave a person guessing which.
        hmc = f'<p class="hmc-link"><a href="/_hmc/account">{e(t("account.hmc"))}</a></p>'
        return page(t, b, t("menu.account"), "account",
                    f'{hmc}{heading(t, t("account.docs_in"), t("account.docs_info", app=mount.DISPLAY))}',
                    msg, who=sub, admin=is_admin(request), back="")

    @r.get("/about", response_class=HTMLResponse)
    def about_page(request: Request, sub: str = Depends(person)):
        """About (hmkit design/webapp.md §7c): what this is, which build, installed or in a browser, and how
        to use it. The version is the server's own, and app.js reads it again `no-store` from `healthz` (the
        unauthenticated version route), so a stale page cannot state the number a report opens with."""
        t = tr(request)
        # app.js writes the mode again when the page runs installed; it takes both words from here, so a
        # translated page is not turned back into English by it.
        body = (f'<dl class="facts about"><dt>{e(t("about.version"))}</dt><dd id="about-version">{e(VERSION)}</dd>'
                f'<dt>{e(t("about.running"))}</dt><dd id="about-mode" data-browser="{e(t("about.browser"))}" '
                f'data-installed="{e(t("about.installed"))}">{e(t("about.browser"))}</dd></dl>'
                f'{heading(t, t("about.how"))}<div class="help">{help_html(t)}</div>')
        resp = page(t, b, t("about.title", app=mount.DISPLAY), "about", body, who=sub, admin=is_admin(request), back="")
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @r.post("/rules")
    async def rule_add(request: Request, sub: str = Depends(person)):
        f = await form_of(request)
        t = tr(request)
        try:
            store.rule_add(request.app.state.conn, sub, f.get("counterparty", ""), f.get("folder", ""))
        except errors.Invalid as x:
            return back("ops", errors.say(x, t), "senders")
        return back("ops", t("flash.rule_added"), "senders")

    @r.post("/rules/{rid}")
    async def rule_change(request: Request, rid: int, _: str = Depends(person)):
        f = await form_of(request)
        t = tr(request)
        conn = request.app.state.conn
        try:
            if f.get("delete") == "1":
                store.rule_delete(conn, rid)
                return back("ops", t("flash.rule_deleted"), "senders")
            store.rule_set(conn, rid, f.get("active") == "1")
        except errors.NotFound:
            return back("ops", t("flash.rule_gone"), "senders")
        return back("ops", t("flash.rule_changed"), "senders")
