"""Folders, Review and the folder page of Move for the phone apps (docs/architecture.md, "The phone's folders").

The web draws the same three from `store`; these answer JSON, because a phone draws them itself. Reads are
under `api/hm/`, writes under `api/hm/items/`, where `Idempotency-Key` holds (idempotency.py): a repeated
"new folder" or "move" after a lost answer is the first one's answer, not a refusal.
"""
from __future__ import annotations

import json
import sqlite3

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

from . import clip, errors, i18n, layout, notes, runtime, store, tree, views

PAGE, MOST, ASKED, RECENT = 60, 200, 30, 5


def _folder(path: str, total: int) -> dict:
    return {"path": path, "name": path.rsplit("/", 1)[-1], "total": total}


def _totals(conn: sqlite3.Connection, path: str = "") -> dict[str, int]:
    """Every folder under `path` with the documents in it and below. Counted from the documents, not from `folder.files`,
    which the next scan sets: a person who just moved one looks at these numbers at once."""
    prefix = path + "/" if path else ""
    like = store._esc(prefix) + "%"
    out = {r["path"]: 0 for r in conn.execute("SELECT path FROM folder WHERE path LIKE ? ESCAPE '\\'", (like,))}
    for r in conn.execute("SELECT path FROM item WHERE state = 'filed' AND path LIKE ? ESCAPE '\\'", (like,)):
        at = r["path"].find("/", len(prefix))
        while at > 0:
            out[r["path"][:at]] = out.get(r["path"][:at], 0) + 1
            at = r["path"].find("/", at + 1)
    return out


def _document(i) -> dict:
    """The item of the views, and where its first page is drawn; None for a file that has none (a ZIP)."""
    drawn = i["mime"] == "application/pdf" or (i["mime"] or "").startswith("image/")
    return views._item(i) | {"picture": f"items/{i['id']}/first-page" if drawn else None}


def folder(conn: sqlite3.Connection, root, path: str, order: str, person: str, kind: str, after: str, limit: int) -> dict:
    """One folder: the folders in it, then a page of its own documents. The unsorted folder stands apart (`lost`)."""
    path = path.strip("/")
    if order not in ("", "date") or not (after == "" or after.isascii() and after.isdigit() and len(after) < 10):
        raise errors.Invalid("a malformed order or after")
    try:
        there = tree.resolve(root, path).is_dir()
    except tree.Unsafe:
        raise errors.Invalid(key="err.not_archive_folder")
    if not there:
        raise errors.NotFound()
    prefix = store._esc(path + "/") if path else ""
    deep = path.count("/") + 1 if path else 0
    subs = [_folder(p, n) for p, n in sorted(_totals(conn, path).items(), key=lambda x: x[0].casefold()) if p.count("/") == deep]
    where, args = "state = 'filed' AND path LIKE ? ESCAPE '\\' AND path NOT LIKE ? ESCAPE '\\'", [prefix + "%", prefix + "%/%"]
    own = conn.execute(f"SELECT COUNT(*) FROM item WHERE {where}", args).fetchone()[0]
    for col, v in (("person", person), ("kind", kind)):
        if v:
            where += f" AND {col} = ?"
            args.append(v)
    limit, at = max(1, min(limit, MOST)), int(after or 0)
    rows = conn.execute(f"SELECT * FROM item WHERE {where} ORDER BY " + ("COALESCE(doc_date, '') DESC, id DESC" if order else "path, id")
                        + " LIMIT ? OFFSET ?", (*args, limit + 1, at)).fetchall()
    lost = layout.unsorted(conn)
    asks = conn.execute(f"SELECT COUNT(*) FROM item i WHERE {store._ASKS} AND i.state = 'filed' AND {store._ONCE}").fetchone()[0]
    note = notes.get(conn, path) if path else None
    return {"path": path, "name": path.rsplit("/", 1)[-1], "about": note["text"] if note and note["state"] == "accepted" else None,
            "total": own + sum(f["total"] for f in subs),
            "folders": [f for f in subs if f["path"] != lost],
            "lost": next((f | {"asks": asks} for f in subs if f["path"] == lost and f["total"]), None),
            "documents": [_document(r) for r in rows[:limit]], "next": str(at + limit) if len(rows) > limit else None,
            "persons": store.seen(conn, "person"), "kinds": store.seen(conn, "kind"),
            "asks": store.review_count(conn), "send": bool(runtime.siblings())}


def choices(conn: sqlite3.Connection, sub: str, about: str) -> dict:
    """Every folder a document can go to, the ones this person used last, and the likeliest one for `about`."""
    total = _totals(conn)
    recent = [r["folder"] for r in conn.execute("SELECT folder, MAX(id) AS at FROM example WHERE by = ? GROUP BY folder ORDER BY at DESC", (sub,))
              if r["folder"] in total][:RECENT]
    likely = None
    if about:
        if not (about.isascii() and about.isdigit() and len(about) < 19):
            raise errors.Invalid("a malformed document")
        r = store.item(conn, int(about))
        near = store.likeliest(conn, r)
        likely = near if near and near != store._folder_of(r["path"] or "") else None
    return {"folders": [_folder(p, total[p]) for p in sorted(total, key=str.casefold)], "recent": recent, "likely": likely}


def review(conn: sqlite3.Connection) -> dict:
    """What waits for an answer: documents without a folder or unread, then the texts of new folders."""
    return {"count": store.review_count(conn),
            "documents": [_document(i) | {"likely": i["near"]} for i in store.review(conn, ASKED)],
            "folders": [{"path": x["path"], "text": x["text"] or ""} for x in notes.waiting(conn)]}


def found(conn: sqlite3.Connection, q: str) -> dict:
    folders, names, texts = store.find(conn, q.strip()[:200])
    total = _totals(conn) if folders else {}
    return {"folders": [_folder(f["path"], total.get(f["path"], 0)) for f in folders], "names": [_document(i) for i in names],
            "texts": [_document(i) | {"snippet": i["snippet"]} for i in texts]}


def _t(request: Request):
    return i18n.translator(i18n.pick(request.headers.get("accept-language")))


def routes(r: APIRouter, person, own, data_dir, root, json_write, wake) -> None:

    def refused(request: Request, x: BaseException) -> JSONResponse:
        """The refusal in the reader's language: the app shows `message` as it is."""
        status, code = ((404, "not_found") if isinstance(x, errors.NotFound) else (409, "conflict") if isinstance(x, errors.Conflict)
                        else (400, "invalid"))
        return JSONResponse({"error": code, "message": errors.say(x, _t(request)) or None}, status_code=status, headers={"Vary": "Accept-Language"})

    REFUSALS = (errors.NotFound, errors.Invalid, errors.Conflict, tree.Unsafe, OSError)

    def read(request: Request, get):
        with own() as conn:
            try:
                return get(conn)
            except (errors.NotFound, errors.Invalid) as x:
                return refused(request, x)

    async def write(request: Request, types: dict, do, status: int = 200):
        json_write(request)
        try:
            body = json.loads(await request.body())
        except ValueError:
            body = None
        if not isinstance(body, dict) or set(body) != set(types) or any(type(body[k]) is not v for k, v in types.items()):
            return JSONResponse({"error": "invalid", "message": f"a JSON object with {', '.join(types)}"}, status_code=400)

        def run():
            with own() as conn:
                try:
                    out = do(conn, body)
                except REFUSALS as x:
                    return refused(request, x)
            wake()
            return JSONResponse(out, status_code=status)
        return await run_in_threadpool(run)

    @r.get("/api/hm/folders")
    def folder_get(request: Request, path: str = "", order: str = "", kind: str = "", after: str = "",
                   limit: int = PAGE, _: str = Depends(person)):
        who = request.query_params.get("person", "")
        return read(request, lambda conn: folder(conn, root, path, order, who, kind, after, limit))

    @r.get("/api/hm/folders/all")
    def folder_choices(request: Request, document: str = "", sub: str = Depends(person)):
        return read(request, lambda conn: choices(conn, sub, document))

    @r.get("/api/hm/review")
    def review_get(request: Request, _: str = Depends(person)):
        return read(request, review)

    @r.get("/api/hm/find")
    def find_get(request: Request, q: str = "", _: str = Depends(person)):
        return read(request, lambda conn: found(conn, q))

    @r.post("/api/hm/items/folder")
    async def folder_new(request: Request, _: str = Depends(person)):
        def do(conn, f):
            rel = layout.make(conn, root, f["path"], f["name"])
            notes.want(conn, rel)
            return _folder(rel, 0)
        return await write(request, {"path": str, "name": str}, do, 201)

    @r.post("/api/hm/items/about")
    async def folder_about(request: Request, sub: str = Depends(person)):
        def do(conn, f):
            notes.accept(conn, f["path"], f["text"], sub)
            return {"path": f["path"], "asks": store.review_count(conn)}
        return await write(request, {"path": str, "text": str}, do)

    def several(request: Request, conn, ids: list, one) -> dict:
        """Each document is a step of its own, so a refusal keeps what was done before it."""
        if not ids or len(ids) > MOST or any(not (type(i) is str and i.isascii() and i.isdigit() and len(i) < 19) for i in ids):
            raise errors.Invalid("a malformed ids")
        done, left = [], []
        for i in dict.fromkeys(ids):
            try:
                one(int(i))
                done.append(i)
            except REFUSALS as x:
                left.append({"id": i, "message": errors.say(x, _t(request)) or None})
        return {"done": done, "refused": left, "asks": store.review_count(conn)}

    @r.post("/api/hm/items/move")
    async def move(request: Request, sub: str = Depends(person)):
        """`rule`: the senders whose next document now goes to this folder without being asked about."""
        def do(conn, f):
            senders = {}

            def one(iid):
                store.move(conn, root, sub, iid, f["folder"])
                it = store.item(conn, iid)
                rule = store.rule_for(conn, it["counterparty"], it["person"])
                if rule and rule["folder"] == store._folder_of(it["path"]):
                    senders[it["counterparty"]] = True
            return several(request, conn, f["ids"], one) | {"rule": list(senders)}
        return await write(request, {"ids": list, "folder": str}, do)

    @r.post("/api/hm/items/trash")
    async def trash(request: Request, sub: str = Depends(person)):
        """Into the app's trash for clip.TRASH_DAYS days, as the web's Select does it."""
        def do(conn, f):
            return several(request, conn, f["ids"], lambda iid: clip.delete_item(conn, root, data_dir, sub, iid)) | {"days": clip.TRASH_DAYS}
        return await write(request, {"ids": list}, do)
