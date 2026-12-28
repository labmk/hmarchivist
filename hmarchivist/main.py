"""HMArchive's HTTP surface.

Every route except health, the contract document and static files authenticates itself with an
hm-access/1 token, from `Authorization: Bearer` or HMC's `hm_access` cookie. Never move this into
the reverse proxy: a Cloudflare Tunnel delivers WAN traffic on localhost, past Traefik (hmkit
blocks/architecture.md).

The app answers at `/` or mounted at `/<name>` (HMARCHIVIST_BASE_PATH, mount.py); every route is
registered under that base. HMArchive runs only under HMC (hmarchivist#39, contract 2.0):
identity and level come from HMC's token (its `apps` claim, read on every request), settings and
the household's names from HMC's copy (hmarchivist/runtime.py). It keeps no account, credential or
session of its own.
"""
from __future__ import annotations

import hashlib
import html
import json
import logging
import os
import re
import sqlite3
import time
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles

from . import (carried, db, errors, hmstate, idempotency, layout, logscrub, mail, menu, migrate, models, mount, persons, plugins, poller, proposal, reader, refile, routing,
               runtime, seal, settings, shelves, smbshare, smtpd, snapshots, sso, stage, store, sync, telegram, tree, web, widgets)
from .worker import Worker

VERSION = web.VERSION
CONTRACT = "2.25"
ACCEPTS = ("application/pdf", "image/jpeg", "image/png")
HINTS = list(settings.KINDS)
MAX_BYTES = 50 * 1024 * 1024


class NoGrant(Exception):
    """A valid person token without this app in its `apps` claim (hmkit governance.md, hmkit#540)."""


REGRANT = "hm_regrant"


class SignedOut(Exception):
    """No valid hm-access/1 token on the request (a person's answer is 401 or HMC's sign-in)."""


def create_app(data_dir: str | Path | None = None, jwks: dict | None = None, aud: str | None = None,
               base_path: str | None = None,
               worker: bool | None = None, archive: str | Path | None = None) -> FastAPI:
    data_dir = Path(data_dir or os.environ.get("HMARCHIVIST_DATA", "/data"))
    data_dir.mkdir(parents=True, exist_ok=True)
    if jwks is None and os.environ.get("HMARCHIVIST_HMC_JWKS"):
        jwks = json.loads(os.environ["HMARCHIVIST_HMC_JWKS"])
    aud = aud or os.environ.get("HMARCHIVIST_HMC_AUD")
    base = mount.BASE if base_path is None else base_path.rstrip("/")
    if base not in ("", f"/{mount.NAME}"):
        raise SystemExit(f"the base path must be empty or /{mount.NAME}")
    # HMArchive runs only under HMC (hmarchivist#39): without its keys nobody could sign in and
    # without its app key there are no settings, so it refuses to start rather than serve a page
    # nobody can open.
    if not jwks or not aud:
        raise SystemExit("HMARCHIVIST_HMC_JWKS and HMARCHIVIST_HMC_AUD are required: HMArchive runs only under HMC")
    logscrub.install()   # a bot token sits in every Telegram URL; every line passes this formatter
    root = Path(archive or os.environ.get("HMARCHIVIST_ARCHIVE") or data_dir / "archive")
    root.mkdir(parents=True, exist_ok=True)
    db_path = data_dir / "hmarchivist.db"
    conn = db.connect(db_path)
    carried.install(conn)
    stage.sweep(conn, data_dir)
    if worker is None:
        worker = os.environ.get("HMARCHIVIST_WORKER", "1") != "0"
    loop = Worker(db_path, root, data_dir) if worker else None
    # The bot and the mailboxes run in the poller container when HMARCHIVIST_TELEGRAM_POLLER=external; unset, it runs
    # here (a single-container run). One `getUpdates` consumer per token, so never both.
    intake = poller.Service(db_path, data_dir, wake=loop.wake) if loop and not telegram.poller_is_external() else None

    @contextmanager
    def own():
        """A connection of the caller's own (sync.py, idempotency.py)."""
        c = db.connect(db_path, migrate_schema=False)
        try:
            yield c
        finally:
            c.close()

    @asynccontextmanager
    async def lifespan(_):
        runtime.start()
        if loop:
            loop.start()
        if intake:
            intake.start()
        yield
        if intake:
            intake.stop()
        if loop:
            loop.stop()
        runtime.stop()

    app = FastAPI(title="HMArchive", version=VERSION, docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    app.state.conn = conn
    app.state.data_dir = data_dir
    app.state.root = root
    app.state.worker = loop
    app.state.intake = intake
    r = APIRouter()

    def sign_in(request: Request, governor_ok: bool = False) -> tuple[str, str | None]:
        """The caller's `sub` and level. HMC's token is the only way in, from `Authorization: Bearer`
        or the `hm_access` cookie; the level is its `apps` claim, read on every request, so a change
        in HMC reaches the next one. No token is 401; a token without a hmarchivist entry is 403. The
        governor's token (sub "hmc") is no person, so it passes only where a route says so."""
        tok = sso.token_of(request)
        if not tok:
            raise SignedOut("sign in through HMC")
        verdict, claims = sso.verify(tok, jwks, aud, int(time.time()))
        if verdict != "valid":
            raise SignedOut(f"token {verdict}")
        sub = claims["sub"]
        if sub == sso.GOVERNOR_SUB:
            if governor_ok:
                return sub, None
            raise HTTPException(403, "the governor's token is not a person's")
        level = hmstate.level(claims, mount.NAME)
        if level is None:
            raise NoGrant(f"HMC has not given you access to {mount.DISPLAY}")
        return sub, level

    def person(request: Request) -> str:
        sub, level = sign_in(request)
        request.state.level = level    # the pages read it (web.is_admin), never a table
        return sub

    def governor(request: Request) -> str:
        """`events`, `classify`, `file`: the governor's token only (spec.md §11); a person's is 403."""
        if sign_in(request, governor_ok=True)[0] != sso.GOVERNOR_SUB:
            raise HTTPException(403, "the governor's token is needed")
        return sso.GOVERNOR_SUB

    def admin(request: Request) -> str:
        """An admin's token (the `apps` claim's level)."""
        sub, level = sign_in(request)
        if level != "admin":
            raise HTTPException(403, "admins only")
        request.state.level = level
        return sub

    def actor(request: Request) -> str:
        """Who acted through HMC's menu (`X-HM-Actor`): written into the log and the history, never
        authority; the governor's token already said that HMC let them."""
        return (request.headers.get("x-hm-actor") or "").strip()[:64] or sso.GOVERNOR_SUB

    def json_write(request: Request) -> None:
        """A cross-site form cannot send this, which is the CSRF guard of every JSON write."""
        if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
            raise HTTPException(415, "Content-Type must be application/json")

    @app.exception_handler(NoGrant)
    async def _no_grant(request: Request, e: NoGrant):
        """The `apps` claim is as old as `hm_access` (15 min), so a grant made after it was minted
        is missing. A browser page drops the token and goes through HMC sign-in once, which mints
        one with the current grants; the `hm_regrant` marker makes a second refusal the 403, never
        a loop. API, fetch, bearer and form callers keep the plain 403."""
        path = request.scope["path"]
        secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
        page = (request.method in ("GET", "HEAD") and not path.startswith(f"{base}/api/")
                and "text/html" in request.headers.get("accept", "")
                and not request.headers.get("authorization", "").startswith("Bearer "))
        if page and REGRANT not in request.cookies:
            here = path + ("?" + request.url.query if request.url.query else "")
            resp = RedirectResponse("/_hmc/login?next=" + quote(here, safe="/"), 303)
            resp.set_cookie(REGRANT, "1", max_age=60, path=f"{base}/", httponly=True, secure=secure,
                            samesite="lax")
            resp.delete_cookie("hm_access", path="/", secure=secure, httponly=True, samesite="lax")
            return resp
        resp = JSONResponse({"detail": str(e)}, status_code=403)
        resp.delete_cookie(REGRANT, path=f"{base}/", secure=secure, httponly=True, samesite="lax")
        return resp

    @app.exception_handler(SignedOut)
    async def _signed_out(request: Request, e: SignedOut):
        """No valid token. A page goes to HMC's sign-in and comes back (303, spec §3). The API and a
        script's fetch (no `text/html` in Accept) answer 401. A form post answers a page saying the
        session ran out, with the way back: the token lives 15 minutes and a phone suspends
        <hm-bar>'s refresh, so a long-filled form posts without one and a redirect would drop what
        was typed."""
        path = request.scope["path"]
        if path.startswith(f"{base}/api/"):
            return JSONResponse({"detail": str(e)}, status_code=401)
        if request.method in ("GET", "HEAD"):
            if "text/html" not in request.headers.get("accept", ""):
                return JSONResponse({"detail": str(e)}, status_code=401)
            here = path + ("?" + request.url.query if request.url.query else "")
            return RedirectResponse("/_hmc/login?next=" + quote(here, safe="/"), 303)
        back = request.headers.get("referer") or f"{base}/"
        t = web.tr(request)
        return HTMLResponse(
            f"<!doctype html><html lang=\"{t.lang}\"><meta charset=utf-8><meta name=viewport content='width=device-width'>"
            f"<title>{html.escape(mount.DISPLAY)}</title><p>{html.escape(t('signin.expired'))}</p>"
            f"<p><a href=\"/_hmc/login?next={html.escape(quote(back, safe='/:?=&'))}\">{html.escape(t('signin.again'))}</a>"
            f" · <a href=\"{html.escape(back)}\">{html.escape(t('signin.back'))}</a></p>", status_code=401,
            headers={"Vary": "Accept-Language"})

    @app.exception_handler(errors.NotFound)
    async def _nf(_, __):
        return JSONResponse({"error": "not_found"}, status_code=404)

    @app.exception_handler(errors.Invalid)
    async def _inv(_, e):
        return JSONResponse({"error": "invalid", "message": str(e)}, status_code=400)

    @app.exception_handler(errors.Forbidden)
    async def _fb(_, e):
        return JSONResponse({"error": "forbidden", "message": str(e)}, status_code=403)

    @app.exception_handler(errors.Conflict)
    async def _cf(_, e):
        return JSONResponse({"error": "conflict", "message": str(e)}, status_code=409)

    @r.get("/healthz")
    def healthz():
        conn.execute("SELECT count(*) FROM item").fetchone()
        return {"ok": True, "version": VERSION}

    @r.get("/.well-known/hm-app.json")
    def contract():
        return {
            "contract": CONTRACT,
            "app": mount.NAME,
            "name": "HMArchive",
            "version": VERSION,
            "base_path": base or "/",
            "icon": web.ICON,
            "health": "healthz",
            "managed_by": "hmc",
            "anonymous": False,
            "sso": {"accepts": "hm-access/1"},
            # 2.11: household entries carry each person's birth date, an adult from a child for the layout
            "profile": ["birth_date"],
            # Container paths (spec.md §8). Snapshots lie inside data, so HMC mounts the inner one over its
            # parent. No `config`: nothing durable lives outside /data and the /archive deploy volume.
            "storage": {"data": "/data", "snapshots": "/data/backups"},
            # HMC stores the values and the app pulls them (hmarchivist#39); no admin.schema,
            # .config or .users.
            "settings": settings.items(),
            "admin": {"backup": "api/admin/hmc/backup"},
            # HMC#557: the migration and filing again are nodes HMC draws (menu.py).
            "menu": "api/menu",
            "ai": {"purposes": list(settings.PURPOSES), "gateway": True},
            "entities": ["item", "rule"],
            "views": "api/hm/views",
            # The household's rules, carried by the phone; a document stays a network read (carried.py).
            "sync": carried.declaration(),
            "ingest": {"url": "api/hm/ingest", "accepts": list(ACCEPTS), "hints": HINTS,
                       "max_bytes": MAX_BYTES, "resumable": False,
                       # 1.64: the phone's Home Screen scan offers only apps that declare one. Any
                       # paper document belongs in an archive, so no hint: it is read and filed.
                       "scan": {"label": "Scan to the archive"}},
            "resolve": "api/hm/resolve",
            "search": "api/hm/search",
            "events": "api/hm/events",
            "badge": "api/hm/badge",
            # What waits and what was filed last, for HMC's widget feed (widgets.py).
            "widgets": "api/hm/widgets",
            "attention": "api/hm/attention",
            "classify": "api/hm/classify",
            "file": "api/hm/file",
            "kinds": "api/hm/kinds",
            "people": "api/hm/people",
        }

    @r.get("/api/version")
    def version(_: str = Depends(person)):
        return {"app": mount.NAME, "version": VERSION}

    # --- routing (spec.md §11) ---------------------------------------------------------------

    @r.post("/api/hm/ingest")
    async def ingest(request: Request, sub: str = Depends(person)):
        if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
            return JSONResponse({"error": "unsupported", "message": "multipart/form-data only"}, status_code=415)
        if int(request.headers.get("content-length") or 0) > MAX_BYTES + 64 * 1024:
            return JSONResponse({"error": "too_large"}, status_code=413)
        form = await request.form(max_part_size=MAX_BYTES + 1)
        f = form.get("file")
        if f is None or isinstance(f, str):
            raise errors.Invalid("no file")
        data = await f.read()
        if len(data) > MAX_BYTES:
            return JSONResponse({"error": "too_large"}, status_code=413)
        hint = form.get("hint") or None
        if hint is not None and hint not in HINTS:
            raise errors.Invalid(f"hint is one of {', '.join(HINTS)}")
        want = form.get("sha256")
        if want and want != hashlib.sha256(data).hexdigest():
            raise errors.Invalid("sha256 does not match the bytes")
        if form.get("into"):
            raise errors.Invalid(f"{mount.DISPLAY} files nothing into an item")
        return await _intake(data, f, form, hint, sub, "ingest")

    async def _intake(data, f, form, hint, sub, via):
        mime = (f.content_type or "").split(";")[0].strip().lower()
        if mime in ("", "application/octet-stream"):
            mime = reader.sniff(data) or mime
        if mime not in ACCEPTS:
            return JSONResponse({"error": "unsupported", "message": f"{mime or 'no type'} is not accepted"},
                                status_code=415)
        name = str(form.get("filename") or f.filename or "")
        row, dup = store.add(conn, data_dir, sub, data, name, mime, hint, via)
        if loop and not dup:
            loop.wake()
        body = {"from": {"app": mount.NAME, "uri": store.uri(row["id"]), "label": store.label(row)}, "duplicate": dup}
        return JSONResponse(body, status_code=200 if dup else 201)

    @r.get("/api/hm/resolve")
    def resolve_get(uri: str = "", _: str = Depends(person)):
        return store.resolve(conn, uri)

    @r.delete("/api/hm/resolve")
    def resolve_delete(uri: str = "", sub: str = Depends(person)):
        store.remove(conn, root, data_dir, sub, store.parse_uri(uri), "ingest")
        return Response(status_code=204)

    @r.get("/api/hm/search")
    def search(q: str = "", limit: int = 20, _: str = Depends(person)):
        if not q.strip():
            raise errors.Invalid("q is empty")
        # up to 500: HMC's Activity asks for every item holding a text (an IBAN on years of statements)
        return {"rows": store.search(conn, q.strip(), max(1, min(limit, 500))), "partial": False}

    @r.get("/api/hm/events")
    def events(after: str | None = None, limit: int = 200, _: str = Depends(governor)):
        return store.events(conn, after, limit, models.label(models.purpose("embed.text")))

    @r.post("/api/hm/classify")
    async def classify(request: Request, _: str = Depends(governor)):
        """Scores for HMC's rulesets (spec.md §11): one item or the whole app in pages, against a
        basis this app issues or the one HMC sends back. The governor's token only: a person may not
        score a document nobody asked about."""
        json_write(request)
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > routing.hc.CLASSIFY_MAX_BYTES:
                return JSONResponse({"error": "too_large"}, status_code=413)
        try:
            body = json.loads(raw)
        except (ValueError, UnicodeError):
            return JSONResponse({"error": "unsupported", "message": "not JSON"}, status_code=415)
        status, payload = await run_in_threadpool(routing.classify, conn, body)
        return JSONResponse(payload, status_code=status)

    @r.get("/api/hm/kinds")
    def kinds(kind: str | None = None, after: str | None = None, limit: int = 200, _: str = Depends(governor)):
        """The kinds of document and the apps they go to (spec.md §11 `kinds`, 2.4); with `kind` the filed
        items of that kind in pages. The governor's token only. A route is a kind rule HMC proposes; it
        copies nothing until a person starts it there."""
        if kind is None:
            routed = store.routes(conn)
            return {"kinds": [{"kind": k, "suggest": settings.SUGGEST[k], "route": [routed[k]] if k in routed else []}
                              for k in settings.KINDS]}
        if kind not in settings.KINDS or not 1 <= limit <= 500 or (
                after is not None and not (after.isascii() and after.isdigit())):
            raise errors.Invalid("an unknown kind or bad bounds")
        return store.kind_items(conn, kind, min(int(after or 0), 2 ** 63 - 1), limit)

    @r.post("/api/hm/kinds")
    async def kind_states(request: Request, _: str = Depends(governor)):
        """HMC's state of each kind rule this app's routes make (spec.md §11 `kinds`, 2.5), shown on the
        board's links: a link the person drew is Trying in HMC until someone starts it there."""
        try:
            body = json.loads(await request.body())
        except (ValueError, UnicodeError):
            body = None
        if routing.hc.kind_states_errors(body):
            raise errors.Invalid("not a list of kind rules and their states")
        await run_in_threadpool(store.report_states, conn, body["rules"])
        return Response(status_code=204)

    @r.get("/api/hm/people")
    def people_list(_: str = Depends(governor)):
        """The people the documents are about (spec.md §11 `people`, 2.8): every household person bound, the
        names found in documents proposed until HMC's operator decides. The governor's token only."""
        return {"label": persons.LABEL, "people": persons.listing(conn)}

    @r.put("/api/hm/people/{pid}")
    async def people_put(pid: str, request: Request, who: str = Depends(governor)):
        """Rename, bind to a household handle (merging into the person already bound to it) or ignore one
        person (spec.md §11 `people`). The Person answered is the survivor of a merge."""
        json_write(request)
        try:
            body = json.loads(await request.body())
        except (ValueError, UnicodeError):
            body = None
        if not isinstance(body, dict):
            raise errors.Invalid(key="err.person_body")
        out, problems = await run_in_threadpool(persons.change, conn, root, pid, body)
        log.info("people %s by %s: %s%s", pid, actor(request), sorted(body), f"; {len(problems)} not done" if problems else "")
        return out

    @r.get("/api/hm/file")
    def file_route(uri: str = "", _: str = Depends(governor)):
        """The original bytes of one item, for HMC to copy it (spec.md §11 `file`): HMC never
        stored a document this app took in by its own bot, mailbox or upload. Read-only, repeatable."""
        try:
            row = store.item(conn, store.parse_uri(uri))
        except (errors.Invalid, errors.NotFound):
            raise errors.NotFound()
        if row["state"] == "filed" and row["path"]:
            path = store.tree.resolve(root, row["path"])
        elif row["state"] in ("waiting", "reading", "failed"):
            path = store.inbox_dir(data_dir) / row["sha256"]
        else:
            raise errors.NotFound()
        if not path.is_file():
            raise errors.NotFound()
        digest = hashlib.sha256()
        with path.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                digest.update(chunk)
        # The header is the digest of the bytes served: a file edited in the tree since it was read
        # differs from the event's sha256, and HMC then skips the copy rather than send the wrong bytes.
        return FileResponse(path, media_type=row["mime"], headers={
            "X-HM-Sha256": digest.hexdigest(),
            "Content-Disposition": f'attachment; filename="{_ascii_name((row["path"] or row["filename"]).rsplit("/", 1)[-1])}"'})

    @r.get("/api/hm/attention")
    def attention(_: str = Depends(governor)):
        """Contract 2.14: what waits on the household's admin in this app's menu, shown in HMC's Attention."""
        return {"items": menu.waiting(conn)}

    @r.get("/api/hm/badge")
    def badge(_: str = Depends(person)):
        return {"items": store.badge(conn)}

    @r.get("/api/hm/widgets")
    def widget_cards(_: str = Depends(person)):
        return widgets.cards(conn)

    @r.get("/api/hm/work")
    def work(request: Request, _: str = Depends(person)):
        """The work strip (hmkit ui/hm-bar.js): the batch being read, as one bar. The batch starts at the
        oldest item still waiting or being read, so documents filed before it do not count. Read-only."""
        return {"work": store.work(conn, web.tr(request))}

    sync.routes(r, person, own, data_dir, root, json_write, lambda: loop and loop.wake(), ACCEPTS, MAX_BYTES)
    shelves.routes(r, person, own, data_dir, root, json_write, lambda: loop and loop.wake())

    # --- the app's own API, for its screens --------------------------------------------------

    @r.get("/api/overview")
    def overview(_: str = Depends(person)):
        return store.overview(conn)

    @r.get("/api/items")
    def items(q: str = "", kind: str | None = None, via: str | None = None, state: str | None = None,
              before: int | None = None, limit: int = 100, _: str = Depends(person)):
        return {"items": store.items(conn, q.strip(), kind, via, state, before, limit)}

    @r.post("/api/items")
    async def upload(request: Request, sub: str = Depends(person)):
        """The app's own upload button (via `ui`). A form post, so it carries HMC's CSRF rule: the
        person's own cookie and a same-origin multipart request only."""
        if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
            raise HTTPException(403, "cross-site upload refused")
        if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
            return JSONResponse({"error": "unsupported", "message": "multipart/form-data only"}, status_code=415)
        form = await request.form(max_part_size=MAX_BYTES + 1)
        f = form.get("file")
        if f is None or isinstance(f, str):
            raise errors.Invalid("no file")
        data = await f.read()
        if len(data) > MAX_BYTES:
            return JSONResponse({"error": "too_large"}, status_code=413)
        return await _intake(data, f, form, None, sub, "ui")

    @r.get("/api/items/{iid}")
    def item(iid: int, _: str = Depends(person)):
        return store.item_json(conn, store.item(conn, iid), history=True)

    @r.get("/api/items/{iid}/file")
    def item_file(iid: int, _: str = Depends(person)):
        row = store.item(conn, iid)
        if row["state"] == "filed" and row["path"]:
            path = store.tree.resolve(root, row["path"])
        elif row["state"] in ("waiting", "reading", "failed"):
            path = store.inbox_dir(data_dir) / row["sha256"]
        else:
            raise errors.NotFound()
        if not path.is_file():
            raise errors.NotFound()
        name = (row["path"] or row["filename"]).rsplit("/", 1)[-1]
        return FileResponse(path, media_type=row["mime"],
                            headers={"Content-Disposition": f'inline; filename="{_ascii_name(name, "document")}"'})

    @r.post("/api/items/{iid}/move")
    async def item_move(iid: int, request: Request, sub: str = Depends(person)):
        json_write(request)
        body = await _json(request)
        return store.move(conn, root, sub, iid, str(body.get("folder") or ""))

    @r.post("/api/items/{iid}/rename")
    async def item_rename(iid: int, request: Request, sub: str = Depends(person)):
        json_write(request)
        body = await _json(request)
        return store.rename(conn, root, sub, iid, str(body.get("name") or ""))

    @r.post("/api/items/{iid}/retry")
    def item_retry(iid: int, request: Request, sub: str = Depends(person)):
        json_write(request)
        if store.item(conn, iid)["state"] != "failed":
            raise errors.Conflict("only a failed item is read again")
        with db.tx(conn):
            conn.execute("UPDATE item SET state = 'waiting', error = NULL WHERE id = ?", (iid,))
        if loop:
            loop.wake()
        return {"ok": True}

    @r.delete("/api/items/{iid}")
    def item_delete(iid: int, request: Request, sub: str = Depends(person)):
        json_write(request)
        store.remove(conn, root, data_dir, sub, iid, "ui")
        return Response(status_code=204)

    @r.get("/api/folders")
    def folders(path: str = "", _: str = Depends(person)):
        return store.browse(conn, root, path)

    @r.get("/api/folders/all")
    def folders_all(_: str = Depends(person)):
        return {"folders": [f["path"] for f in store.folders(conn)]}

    @r.post("/api/scan")
    def scan(request: Request, _: str = Depends(person)):
        json_write(request)
        if loop:
            loop.wake(rescan=True)
            return {"queued": True}
        return store.scan(conn, root)

    @r.get("/api/rules")
    def rules(_: str = Depends(person)):
        return {"rules": store.rules(conn), "routes": store.routes(conn)}

    @r.post("/api/rules")
    async def rule_add(request: Request, sub: str = Depends(person)):
        json_write(request)
        body = await _json(request)
        return store.rule_add(conn, sub, str(body.get("counterparty") or ""), str(body.get("folder") or ""))

    @r.put("/api/rules/{rid}")
    async def rule_put(rid: int, request: Request, _: str = Depends(person)):
        json_write(request)
        body = await _json(request)
        if not isinstance(body.get("active"), bool):
            raise errors.Invalid('expected {"active": true|false}')
        return store.rule_set(conn, rid, body["active"])

    @r.delete("/api/rules/{rid}")
    def rule_delete(rid: int, request: Request, _: str = Depends(person)):
        json_write(request)
        store.rule_delete(conn, rid)
        return Response(status_code=204)

    # --- admin.backup (spec.md §8, 1.3): snapshots.py; no restore route, HMC puts the directory back ---

    @r.get("/api/admin/hmc/backup")
    def backup_list(_: str = Depends(governor)):
        return {"keep": snapshots.keep(), "snapshots": snapshots.listing(snapshots.folder_for(data_dir))}

    @r.post("/api/admin/hmc/backup")
    def backup_take(request: Request, sub: str = Depends(governor)):
        """201 only once the file is complete on disk (written aside, fsynced, renamed): HMC starts
        zerobyte on this response."""
        json_write(request)
        try:
            snap = snapshots.create(db_path, snapshots.folder_for(data_dir), "hmc")
        except snapshots.Busy:
            raise errors.Conflict("a snapshot is already being written")
        except (OSError, sqlite3.Error):
            logging.getLogger("hmarchivist").exception("snapshot failed")
            return JSONResponse({"error": "snapshot_failed", "message": "the snapshot could not be written"},
                                status_code=500)
        return JSONResponse(snap, status_code=201)

    @r.get("/api/admin/hmc/backup/{snap_id}")
    def backup_get(snap_id: str, _: str = Depends(governor)):
        path = snapshots.path_of(snapshots.folder_for(data_dir), snap_id)
        if path is None:
            raise errors.NotFound()
        return FileResponse(path, filename=snap_id, media_type="application/octet-stream")

    # --- the app's menu, contract 2.2 §4 Menu (menu.py, HMC#557): the governor's token only ---------

    log = logging.getLogger("hmarchivist")

    def done(request: Request, what: str, msg: str) -> dict:
        log.info("menu %s by %s: %s", what, actor(request), msg)
        if loop:
            loop.wake()
        return {"ok": True, "message": msg}

    @r.get("/api/menu")
    def menu_nodes(_: str = Depends(governor)):
        return menu.menu(conn)

    @r.get("/api/menu/status")
    def menu_status(_: str = Depends(governor)):
        return menu.status(conn, VERSION)

    @r.get("/api/menu/migration")
    def menu_progress(_: str = Depends(governor)):
        return menu.progress(conn)

    @r.get("/api/menu/migration/old")
    def menu_old_folders(_: str = Depends(governor)):
        return menu.old_folders(conn)

    @r.get("/api/menu/migration/copies")
    def menu_copies(lines: int = 50, _: str = Depends(governor)):
        return menu.copies(conn, max(1, min(lines, 500)))

    @r.get("/api/menu/plugins")
    def menu_plugins(_: str = Depends(governor)):
        return menu.plugins_state(conn, data_dir)

    @r.post("/api/menu/plugins/look")
    def menu_look(request: Request, _: str = Depends(governor)):
        json_write(request)
        if loop:
            loop.wake(rescan=True)
            return done(request, "look", "The folder tree is looked at now.")
        out = store.scan(conn, root)
        return done(request, "look", f"Looked: {out['files']} files, {out['added']} new, {out['moved']} moved, "
                                     f"{out['gone']} gone.")

    @r.get("/api/menu/plugins/telegram")
    def menu_telegram(_: str = Depends(governor)):
        return menu.telegram_state(conn, data_dir)

    @r.get("/api/menu/plugins/telegram/token")
    def menu_token_values(_: str = Depends(governor)):
        return menu.telegram_token_values(conn)

    @r.post("/api/menu/plugins/telegram/token")
    async def menu_token(request: Request, _: str = Depends(governor)):
        """The bot token (sealed, write-only: an empty one keeps the stored token) and the off switch, which
        keeps it. A token the Bot API could not have issued is refused here, where it is typed, not by a
        poller that fails every five seconds."""
        json_write(request)
        body = await _json(request)
        token = str(body.get("token") or "").strip()
        if token and not re.fullmatch(r"\d+:[\w-]{30,}", token):
            raise errors.Invalid("that is not a bot token: it looks like 123456789:AA... from BotFather")
        if token:
            plugins.put_secret(conn, telegram.TOKEN_KEY, token)
        if body.get("off") is True:
            plugins.put(conn, telegram.OFF_KEY, "1")
        elif "off" in body:
            plugins.drop(conn, telegram.OFF_KEY)
        return done(request, "telegram token", "Saved." + (" The bot is off." if body.get("off") is True else ""))

    @r.get("/api/menu/plugins/telegram/chats")
    def menu_chats(_: str = Depends(governor)):
        return menu.chats(conn)

    @r.post("/api/menu/plugins/telegram/chats/{cid}/{what}")
    async def menu_chat(cid: int, what: str, request: Request, _: str = Depends(governor)):
        json_write(request)
        body = await _json(request, empty_ok=True)
        if what in ("approve", "concerns"):
            who = actor(request)
            telegram.approve(conn, cid, who, runtime.household_concerns(_list(body.get("concerns"))))
            return done(request, f"chat {cid} {what}", "Approved: what it sends is filed." if what == "approve"
                        else "Saved.")
        if what != "revoke":
            raise errors.NotFound()
        if body.get("confirm") != "revoke":
            raise errors.Invalid("type revoke to revoke the chat")
        telegram.revoke(conn, cid)
        return done(request, f"chat {cid} revoke", "Chat revoked. What it filed stays in the archive.")

    @r.get("/api/menu/plugins/mail")
    def menu_mailboxes(_: str = Depends(governor)):
        return menu.mailboxes(conn)

    @r.post("/api/menu/plugins/mail")
    async def menu_mail_add(request: Request, _: str = Depends(governor)):
        json_write(request)
        body = await _json(request)
        mail.add(conn, actor(request), str(body.get("preset") or ""), str(body.get("login") or ""),
                 str(body.get("password") or ""), str(body.get("host") or ""), str(body.get("port") or ""),
                 str(body.get("folder") or ""), str(body.get("senders") or ""),
                 concerns=runtime.household_concerns(_list(body.get("concerns"))))
        return done(request, "mailbox add", "Mailbox added. The poller looks at it within a few seconds.")

    @r.post("/api/menu/plugins/mail/{mid}/{what}")
    async def menu_mailbox(mid: int, what: str, request: Request, _: str = Depends(governor)):
        json_write(request)
        body = await _json(request, empty_ok=True)
        if what == "check":
            mail.check_now(conn, mid)
            return done(request, f"mailbox {mid} check", "The poller looks at it within a few seconds.")
        if what == "edit":
            chosen = _list(body.get("concerns"))
            mail.edit(conn, mid, str(body.get("preset") or ""), str(body.get("login") or ""),
                      str(body.get("password") or ""), str(body.get("host") or ""), str(body.get("port") or ""),
                      str(body.get("folder") or ""), None if body.get("senders") is None else str(body["senders"]),
                      runtime.household_concerns(chosen) if chosen else None)
            return done(request, f"mailbox {mid} edit", "Saved. The poller looks at it within a few seconds.")
        if what != "remove":
            raise errors.NotFound()
        if body.get("confirm") != "remove":
            raise errors.Invalid("type remove to remove the mailbox")
        mail.delete(conn, mid)
        return done(request, f"mailbox {mid} remove", "Mailbox removed. What it filed stays in the archive.")

    @r.get("/api/menu/plugins/mail-server")
    def menu_mailserver(_: str = Depends(governor)):
        return menu.mailserver_state(conn)

    @r.post("/api/menu/plugins/mail-server/settings")
    async def menu_mailserver_save(request: Request, _: str = Depends(governor)):
        """The mail server's settings; a value that is wrong is a 400 and nothing is written (smtpd.save)."""
        json_write(request)
        smtpd.save(conn, await _json(request), actor(request))
        return done(request, "mail server settings", "Saved.")

    @r.post("/api/menu/plugins/mail-server/show")
    async def menu_mailserver_show(request: Request, _: str = Depends(governor)):
        """The stored password, for the admin filling in a device's form (contract 2.7 `once`): not cached and not
        written to the log."""
        json_write(request)
        try:
            password = smtpd.password_of(conn)
        except seal.Unreadable:
            raise errors.Invalid("the stored password cannot be read with this deploy's key: set a new one")
        if not password:
            raise errors.Invalid("no password yet: set one in Settings")
        return JSONResponse({"password": password, "message": f"The password of {smtpd.address()}."},
                            headers={"Cache-Control": "no-store"})

    @r.get("/api/menu/plugins/smb")
    def menu_smb(_: str = Depends(governor)):
        return menu.smb_state(conn, data_dir)

    @r.post("/api/menu/plugins/smb/settings")
    async def menu_smb_save(request: Request, _: str = Depends(governor)):
        """The share's settings; a wrong value is a 400 and nothing is written (smbshare.save)."""
        json_write(request)
        smbshare.save(conn, data_dir, await _json(request), actor(request))
        return done(request, "smb share settings", "Saved. The share takes the new values at the next login.")

    @r.post("/api/menu/plugins/smb/show")
    async def menu_smb_show(request: Request, _: str = Depends(governor)):
        """The stored password, for the admin filling in a device (contract 2.7 `once`): not cached, not logged."""
        json_write(request)
        try:
            password = smbshare.password_of(conn)
        except seal.Unreadable:
            raise errors.Invalid("the stored password cannot be read with this deploy's key: set a new one")
        if not password:
            raise errors.Invalid("no password yet: set one in Settings")
        return JSONResponse({"password": password, "message": f"The password of the user {smbshare.USER}."},
                            headers={"Cache-Control": "no-store"})

    @r.post("/api/menu/layout")
    async def menu_layout(request: Request, _: str = Depends(governor)):
        json_write(request)
        body = await _json(request)
        try:
            proposal.make(conn, root, str(body.get("folder") or ""))
        except OSError as x:
            raise errors.Invalid(f"no layout made: {x}")
        return done(request, "layout", "Layout made.")

    @r.get("/api/menu/proposal")
    def menu_proposals(filter: str = "open", _: str = Depends(governor)):
        return menu.proposals(conn, filter)

    @r.post("/api/menu/proposal/ask")
    def menu_propose(request: Request, _: str = Depends(governor)):
        json_write(request)
        proposal.request(conn)
        return done(request, "propose layout", "The model is asked for a layout: only folder and file names "
                                               "are sent. The rows appear under Proposed layout.")

    @r.post("/api/menu/proposal/accept-all")
    def menu_proposal_all(request: Request, _: str = Depends(governor)):
        json_write(request)
        return done(request, "proposal accept all", f"{proposal.accept_all(conn)} folders accepted.")

    @r.post("/api/menu/proposal/discard")
    def menu_proposal_discard(request: Request, _: str = Depends(governor)):
        json_write(request)
        proposal.discard(conn)
        return done(request, "proposal discard", "Proposal discarded.")

    @r.post("/api/menu/proposal/{rid}/{what}")
    async def menu_proposal_row(rid: str, what: str, request: Request, _: str = Depends(governor)):
        json_write(request)
        body = await _json(request, empty_ok=True)
        path = proposal.decide(conn, rid, what, str(body.get("target") or ""))
        said = {"accept": "decided", "skip": "skipped", "undo": "open again"}[what]
        return done(request, f"proposal {what}", f"{path or proposal.ROOT}: {said}.")

    @r.post("/api/menu/migration/restart")
    async def menu_restart(request: Request, _: str = Depends(governor)):
        """Restart migration: `mode` is `delta` (changes only) or `reread` (complete re-read); never while
        running (pause first). Declared before `{step}`, which would take it."""
        json_write(request)
        body = await _json(request)
        try:
            out = await run_in_threadpool(migrate.restart, conn, root, data_dir, str(body.get("mode") or "delta"))
        except (OSError, tree.Unsafe) as x:
            raise errors.Invalid(str(x))
        return done(request, "migration restart", f"Migration restarted ({out['mode']}): {out['undone']} copies undone, "
                    f"{out['pending']} files waiting.")

    @r.post("/api/menu/migration/{step}")
    def menu_step(step: str, request: Request, _: str = Depends(governor)):
        json_write(request)
        try:
            if step == "start":
                migrate.start(conn)
                msg = "Migration running: one file at a time, new documents first."
            elif step == "pause":
                migrate.pause(conn)
                msg = "Migration paused."
            elif step == "stop":
                migrate.stop(conn)
                msg = "Migration stopped: Start again, Reset it or Destroy the new layout."
            elif step == "reset":
                msg = (f"Migration reset: {migrate.reset(conn, root, data_dir)} copies in the app's trash, "
                       "the old files as they were.")
            elif step == "destroy":
                d = migrate.destroy(conn, root, data_dir)
                msg = (f"New layout destroyed: {d['copies']} copies in the app's trash"
                       + (f", {d['kept']} new documents moved to the unsorted folder." if d["kept"] else "."))
            elif step == "finish":
                migrate.finish(conn)
                msg = "Finishing: the old folders are zipped, checked, then removed."
            elif step == "delete-zip":
                migrate.delete_zip(data_dir, conn)
                msg = "Zip deleted."
            else:
                raise errors.NotFound()
        except (OSError, tree.Unsafe) as x:
            raise errors.Invalid(str(x))
        return done(request, f"migration {step}", msg)

    @r.get("/api/menu/read")
    def menu_read_folders(_: str = Depends(governor)):
        return menu.read_folders(conn)

    @r.post("/api/menu/read-folders")
    async def menu_read_chosen(request: Request, _: str = Depends(governor)):
        json_write(request)
        body = await request.json()
        chosen = body.get("folders") if isinstance(body, dict) else None
        if not isinstance(chosen, list) or not all(isinstance(p, str) for p in chosen):
            raise errors.Invalid(key="err.not_archive_folder")
        k, n = store.read_paths(conn, chosen)
        return done(request, "read folders chosen", f"{n} files from {k} ticks queued to be read.")

    @r.post("/api/menu/read-all")
    def menu_read_all(request: Request, _: str = Depends(governor)):
        json_write(request)
        n = store.read_unread(conn)
        return done(request, "read folders read all", f"{n} files queued to be read.")

    @r.post("/api/menu/stop-all")
    def menu_stop_all(request: Request, _: str = Depends(governor)):
        json_write(request)
        n = store.stop_reading(conn)
        return done(request, "read folders stop all", f"{n} files taken off the queue.")

    @r.get("/api/menu/refile")
    def menu_moves(_: str = Depends(governor)):
        return menu.moves(conn)

    @r.post("/api/menu/refile/check")
    def menu_refile_check(request: Request, _: str = Depends(governor)):
        json_write(request)
        n = refile.check(conn)
        return done(request, "refile check", f"{n} documents would move: see Proposed moves." if n
                    else "Every document is where today's rules put it.")

    @r.post("/api/menu/refile/all")
    @r.post("/api/menu/refile/{iid}/move")
    def menu_refile_move(request: Request, iid: int | None = None, _: str = Depends(governor)):
        json_write(request)
        ids = [iid] if iid is not None else [p["item"] for p in refile.proposed(conn)]
        try:
            n = refile.apply(conn, root, actor(request), ids)
        except (OSError, ValueError) as x:
            raise errors.Invalid(f"stopped: {x}")
        return done(request, "refile move", f"{n} documents moved.")

    @r.post("/api/menu/refile/discard")
    def menu_refile_discard(request: Request, _: str = Depends(governor)):
        json_write(request)
        refile.discard(conn)
        return done(request, "refile discard", "Discarded.")

    def caller(request: Request) -> str | None:
        try:
            return person(request)
        except (SignedOut, NoGrant, HTTPException):
            return None

    app.add_middleware(idempotency.Idempotency, base=base, own=own, person=caller)
    web.routes(r, base, person, admin)
    app.include_router(r, prefix=base)
    app.mount(f"{base}/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    web.headers(app)
    return app


def _ascii_name(name: str, fallback: str = "item") -> str:
    """ASCII only in the header (hmkit blocks/data.md, latin-1): no quote, slash, backslash or control
    character (spec.md §11 `file`); a name with nothing readable left is `fallback`."""
    safe = "".join(c if c.isascii() and (c.isalnum() or c in "._-") else "_" for c in name)
    return safe if any(c.isalnum() for c in safe) else fallback


def _list(v) -> list[str]:
    """A `set` input's value: a list of handles; anything else is nothing chosen."""
    return [x for x in v if isinstance(x, str)] if isinstance(v, list) else []


async def _json(request: Request, empty_ok: bool = False) -> dict:
    raw = await request.body()
    if not raw and empty_ok:
        return {}
    try:
        body = json.loads(raw)
    except ValueError:
        raise errors.Invalid("the body must be JSON")
    if not isinstance(body, dict):
        raise errors.Invalid("the body must be a JSON object")
    return body
