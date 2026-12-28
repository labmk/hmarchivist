"""The routes a phone reads and writes: the walk, the staged files, the lists and items of the views, and
the actions its outbox sends (carried.py, stage.py, views.py, idempotency.py).

Each runs on a connection of its own (`own`): a walk must not read inside a write another request has
open on the shared one.
"""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

from . import carried, errors, reader, stage, store, views


def routes(r: APIRouter, person, own, data_dir, root, json_write, wake, accepts: tuple, max_bytes: int) -> None:

    @r.get("/api/hm/views")
    def views_doc(_: str = Depends(person)):
        return views.doc(accepts, max_bytes)

    @r.get("/api/hm/sync")
    def walk(since: str | None = None, after: str | None = None, limit: str = "200", _: str = Depends(person)):
        with own() as conn:
            status, body = carried.walk(conn, since, after, limit)
        return JSONResponse(body, status_code=status)

    def one(kind: str, id_: str) -> dict:
        with own() as conn:
            got = views.some(conn, kind, [int(id_)]) if id_.isascii() and id_.isdigit() and len(id_) < 19 else []
        if not got:
            raise errors.NotFound()
        return got[0]

    @r.get("/api/hm/documents")
    def documents(q: str = "", kind: str | None = None, state: str | None = None, after: str | None = None,
                  limit: str = str(views.PAGE), _: str = Depends(person)):
        with own() as conn:
            return views.item_page(conn, q, kind, state, after, limit)

    @r.get("/api/hm/documents/{iid}")
    def document(iid: str, _: str = Depends(person)):
        return one("item", iid)

    @r.get("/api/hm/rules")
    def rules_list(after: str | None = None, limit: str = str(views.PAGE), _: str = Depends(person)):
        with own() as conn:
            return views.rule_page(conn, after, limit)

    @r.get("/api/hm/rules/{rid}")
    def rule(rid: str, _: str = Depends(person)):
        return one("rule", rid)

    # --- staged files ------------------------------------------------------------------------

    @r.put("/api/hm/stage/{uid}")
    async def stage_put(uid: str, request: Request, sub: str = Depends(person)):
        if not request.headers.get("content-type", "").lower().startswith("multipart/form-data"):
            return JSONResponse({"error": "multipart/form-data only"}, status_code=415)
        if int(request.headers.get("content-length") or 0) > max_bytes + 64 * 1024:
            return JSONResponse({"error": "too_large"}, status_code=413)
        form = await request.form(max_part_size=max_bytes + 1)
        f = form.get("file")
        if f is None or isinstance(f, str):
            raise errors.Invalid("no file")
        data = await f.read()
        if len(data) > max_bytes:
            return JSONResponse({"error": "too_large"}, status_code=413)
        mime = (f.content_type or "").split(";")[0].strip().lower()
        if mime in ("", "application/octet-stream"):
            mime = reader.sniff(data) or mime

        def put():
            with own() as conn:
                return stage.put(conn, data_dir, sub, uid, data, form.get("sha256"), mime,
                                 str(form.get("filename") or f.filename or "document"))
        status, body = await run_in_threadpool(put)
        return JSONResponse(body, status_code=status)

    @r.get("/api/hm/stage/{uid}")
    def stage_get(uid: str, sub: str = Depends(person)):
        with own() as conn:
            status, body = stage.get(conn, sub, uid)
        return JSONResponse(body, status_code=status)

    @r.delete("/api/hm/stage/{uid}")
    def stage_delete(uid: str, sub: str = Depends(person)):
        with own() as conn:
            status, body = stage.delete(conn, data_dir, sub, uid)
        return Response(status_code=204) if body is None else JSONResponse(body, status_code=status)

    # --- the actions -------------------------------------------------------------------------

    async def form(request: Request, types: dict[str, type], need: int) -> dict:
        """A JSON object of at least `need` of the form's keys, each of its type."""
        json_write(request)
        try:
            body = json.loads(await request.body())
        except ValueError:
            body = None
        if not isinstance(body, dict) or len(body) < need or any(type(v) is not types.get(k) for k, v in body.items()):
            raise errors.Invalid(f"a JSON object with {', '.join(types)}")
        return body

    def answer(conn, kind: str, id_: int, status: int = 200) -> JSONResponse:
        made = {"Location": carried.uri(f"{kind}/{id_}")} if status == 201 else {}
        return JSONResponse(views.some(conn, kind, [id_])[0], status_code=status,
                            headers={**carried.etag(conn, kind, id_), **made})

    def act(request: Request, kind: str, id_: str, do) -> Response:
        """An item action: refused by its `If-Match`, else `do(conn, id)` and the item as it is then."""
        with own() as conn:
            refused = carried.guard(conn, request.headers.get("if-match"), kind, id_)
            if refused is not None:
                return refused
            do(conn, int(id_))
            if request.method == "DELETE":
                return Response(status_code=204, headers=carried.etag(conn, kind, id_))
            return answer(conn, kind, int(id_))

    @r.post("/api/hm/items/item")
    async def item_new(request: Request, sub: str = Depends(person)):
        """Add a document: the staged file becomes an item in the write that marks the stage attached. The
        same bytes again are the item already held, as on every other way in."""
        uid = (await form(request, {"file": str}, 1))["file"]

        def add():
            with own() as conn:
                status, row, data = stage.take(conn, data_dir, sub, uid, accepts, max_bytes)
                if data is None:
                    return True, JSONResponse(row, status_code=status)
                item, dup = store.add(conn, data_dir, sub, data, row["name"], row["mime"], None, "ui",
                                      attach=lambda uri: stage.attach(conn, row, uri))
                stage.release(data_dir, row)
                return dup, answer(conn, "item", item["id"], 201)
        dup, out = await run_in_threadpool(add)
        if not dup:
            wake()
        return out

    @r.patch("/api/hm/items/item/{iid}")
    async def item_place(iid: str, request: Request, sub: str = Depends(person)):
        """Move or Rename: the form has the one key it changes."""
        body = await form(request, {"folder": str, "name": str}, 1)
        if len(body) != 1:
            raise errors.Invalid("folder or name, one at a time")

        def do(conn, i):
            if store.item(conn, i)["state"] != "filed":
                raise errors.Invalid(key="err.move_filed" if "folder" in body else "err.rename_filed")
            if "folder" in body:
                store.move(conn, root, sub, i, body["folder"])
            else:
                store.rename(conn, root, sub, i, body["name"])
        return await run_in_threadpool(act, request, "item", iid, do)

    @r.post("/api/hm/items/item/{iid}")
    def item_retry(iid: str, request: Request, _: str = Depends(person)):
        json_write(request)

        def do(conn, i):
            if not conn.execute("UPDATE item SET state = 'waiting', error = NULL WHERE id = ? AND state = 'failed'",
                                (i,)).rowcount:
                raise errors.Invalid("only a failed item is read again")
            wake()
        return act(request, "item", iid, do)

    @r.delete("/api/hm/items/item/{iid}")
    def item_delete(iid: str, request: Request, sub: str = Depends(person)):
        def do(conn, i):
            if store.item(conn, i)["via"] not in store.INTAKE:
                raise errors.Invalid(key="err.tree_file")
            store.remove(conn, root, data_dir, sub, i, "ui")
        return act(request, "item", iid, do)

    @r.post("/api/hm/items/rule")
    async def rule_new(request: Request, sub: str = Depends(person)):
        """New rule. A sender has one rule for everyone, so naming one again moves the rule it has."""
        f = await form(request, {"sender": str, "folder": str}, 2)

        def add():
            with own() as conn:
                return answer(conn, "rule", store.rule_add(conn, sub, f["sender"], f["folder"])["id"], 201)
        return await run_in_threadpool(add)

    @r.patch("/api/hm/items/rule/{rid}")
    async def rule_edit(rid: str, request: Request, _: str = Depends(person)):
        f = await form(request, {"folder": str, "active": bool}, 0)
        return await run_in_threadpool(act, request, "rule", rid,
                                       lambda conn, i: store.rule_set(conn, i, f.get("active"), f.get("folder")))

    @r.delete("/api/hm/items/rule/{rid}")
    def rule_remove(rid: str, request: Request, _: str = Depends(person)):
        return act(request, "rule", rid, store.rule_delete)
