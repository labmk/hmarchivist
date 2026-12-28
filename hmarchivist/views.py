"""What a generic client draws of the archive (contract spec.md §13 `views`): documents and sender rules.

**Documents** are a network read: the list pages the archive newest first and searches it as the Files
page does. **Rules** are the household's, carried by the phone (carried.py).

A rule's `hits` is not a field: it moves with every filing, and each move would be a change to carry.
"""
from __future__ import annotations

import datetime as dt
import sqlite3

from . import errors, settings, store

ITEMS, RULES, PAGE = "api/hm/documents", "api/hm/rules", 50
PATHS = {"item": ITEMS, "rule": RULES}
STATES = ("waiting", "reading", "filed", "failed")
VIAS = ("existing", *store.INTAKE)
SOURCES = ("manual", "learned")
# The columns an item is drawn from: carried.py moves its revision when one of them changes.
ITEM_COLUMNS = ("title", "filename", "counterparty", "doc_date", "kind", "person", "summary", "state", "error",
                "path", "via")
RULE_COLUMNS = ("counterparty", "folder", "person", "source", "active")
_FOLDER = {"en": "Folder", "de": "Ordner", "ru": "Папка"}
_DELETE = {"en": "Delete", "de": "Löschen", "ru": "Удалить"}


def doc(accepts: tuple, max_bytes: int) -> dict:
    one = ITEMS.replace("documents", "items/item") + "/{id}"
    rule = RULES.replace("rules", "items/rule")
    filed = {"state": ["filed"]}
    return {"schema": "hm-views/1", "entities": [{
        "kind": "item", "title": {"en": "Documents", "de": "Dokumente", "ru": "Документы"}, "icon": "document",
        "list": {"path": ITEMS, "page": "cursor", "search": True, "filters": [{"key": "kind"}, {"key": "state"}]},
        "detail": {"path": ITEMS + "/{id}"}, "fields": [
            {"key": "title", "type": "text", "role": "title", "label": {"en": "Document", "de": "Dokument", "ru": "Документ"}},
            {"key": "sender", "type": "text", "role": "subtitle", "label": {"en": "From", "de": "Von", "ru": "От"}},
            {"key": "date", "type": "date", "role": "date", "label": {"en": "Date", "de": "Datum", "ru": "Дата"}},
            {"key": "kind", "type": "enum", "choices": list(settings.KINDS), "label": {"en": "Kind", "de": "Art", "ru": "Вид"}},
            {"key": "person", "type": "text", "label": {"en": "Person", "de": "Person", "ru": "Человек"}},
            {"key": "summary", "type": "text", "label": {"en": "Summary", "de": "Zusammenfassung", "ru": "Кратко"}},
            {"key": "folder", "type": "text", "label": _FOLDER},
            {"key": "name", "type": "text", "label": {"en": "File name", "de": "Dateiname", "ru": "Имя файла"}},
            {"key": "state", "type": "enum", "choices": list(STATES), "label": {"en": "State", "de": "Stand", "ru": "Состояние"}},
            {"key": "problem", "type": "text", "label": {"en": "Problem", "de": "Problem", "ru": "Проблема"}},
            {"key": "via", "type": "enum", "choices": list(VIAS), "label": {"en": "Came by", "de": "Eingang", "ru": "Откуда"}},
            {"key": "added", "type": "datetime", "label": {"en": "Added", "de": "Hinzugefügt", "ru": "Добавлен"}},
            {"key": "file", "type": "file", "label": {"en": "Original", "de": "Original", "ru": "Оригинал"}}],
        "layouts": ["list"],
        "actions": [
            {"id": "new", "method": "POST", "path": one.removesuffix("/{id}"),
             "label": {"en": "Add a document", "de": "Dokument hinzufügen", "ru": "Добавить документ"},
             "form": [{"key": "file", "type": "file", "label": "File", "accepts": list(accepts), "max_bytes": max_bytes}]},
            {"id": "move", "method": "PATCH", "path": one, "when": filed,
             "label": {"en": "Move", "de": "Verschieben", "ru": "Переместить"},
             "form": [{"key": "folder", "type": "string", "label": "Folder"}]},
            {"id": "rename", "method": "PATCH", "path": one, "when": filed,
             "label": {"en": "Rename", "de": "Umbenennen", "ru": "Переименовать"},
             "form": [{"key": "name", "type": "string", "label": "File name"}]},
            {"id": "retry", "method": "POST", "path": one, "when": {"state": ["failed"]},
             "label": {"en": "Read again", "de": "Erneut lesen", "ru": "Прочитать снова"}},
            {"id": "delete", "method": "DELETE", "path": one, "when": {"via": list(store.INTAKE)}, "label": _DELETE}],
    }, {
        "kind": "rule", "title": {"en": "Rules", "de": "Regeln", "ru": "Правила"}, "icon": "rule",
        "list": {"path": RULES, "page": "cursor"}, "detail": {"path": RULES + "/{id}"}, "fields": [
            {"key": "sender", "type": "text", "role": "title", "label": {"en": "Sender", "de": "Absender", "ru": "Отправитель"}},
            {"key": "folder", "type": "text", "role": "subtitle", "label": _FOLDER},
            {"key": "active", "type": "bool", "label": {"en": "In use", "de": "Aktiv", "ru": "Действует"}},
            {"key": "person", "type": "text", "label": {"en": "Only for", "de": "Nur für", "ru": "Только для"}},
            {"key": "source", "type": "enum", "choices": list(SOURCES), "label": {"en": "Made", "de": "Entstanden", "ru": "Создано"}}],
        "layouts": ["list"],
        "actions": [
            {"id": "new", "method": "POST", "path": rule, "label": {"en": "New rule", "de": "Neue Regel", "ru": "Новое правило"},
             "form": [{"key": "sender", "type": "string", "label": "Sender"},
                      {"key": "folder", "type": "string", "label": "Folder"}]},
            {"id": "edit", "method": "PATCH", "path": rule + "/{id}", "label": {"en": "Edit", "de": "Bearbeiten", "ru": "Изменить"},
             "form": [{"key": "folder", "type": "string", "label": "Folder"},
                      {"key": "active", "type": "bool", "label": "In use"}]},
            {"id": "delete", "method": "DELETE", "path": rule + "/{id}", "label": _DELETE}]}]}


def _item(r: sqlite3.Row) -> dict:
    folder, _, name = (r["path"] or "").rpartition("/")
    name = name or r["filename"]
    return {"id": str(r["id"]), "title": r["title"] or r["filename"], "sender": r["counterparty"], "date": r["doc_date"],
            "kind": r["kind"] if r["kind"] in settings.KINDS else None, "person": r["person"], "summary": r["summary"],
            "folder": folder or None, "name": name, "state": r["state"], "problem": r["error"], "via": r["via"],
            "added": dt.datetime.fromtimestamp(r["added_at"], dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "file": {"path": f"api/items/{r['id']}/file", "mime": r["mime"], "name": name, "bytes": r["size"]}}


def _rule(r: sqlite3.Row) -> dict:
    return {"id": str(r["id"]), "sender": r["counterparty"], "folder": r["folder"], "active": bool(r["active"]),
            "person": r["person"] or None, "source": r["source"]}


def some(conn: sqlite3.Connection, kind: str, ids: list[int]) -> list[dict]:
    """The items of `kind` with these ids; one that is gone is left out."""
    marks = ",".join("?" * len(ids))
    if kind == "rule":
        return [_rule(r) for r in conn.execute(f"SELECT * FROM rule WHERE id IN ({marks})", ids)]
    return [_item(r) for r in conn.execute(f"SELECT * FROM item WHERE state != 'gone' AND id IN ({marks})", ids)]


def _bounds(after: str | None, limit: str) -> tuple[int | None, int]:
    for v in (limit, after):
        if v is not None and not (v.isascii() and v.isdigit() and 0 < len(v) < 19 and int(v) > 0):
            raise errors.Invalid("a malformed limit or after")
    return int(after) if after is not None else None, min(int(limit), 200)


def _page(rows: list, n: int, draw) -> dict:
    more, rows = len(rows) > n, rows[:n]
    return {"items": [draw(r) for r in rows], "next": str(rows[-1]["id"]) if more else None}


def item_page(conn: sqlite3.Connection, q: str, kind: str | None, state: str | None, after: str | None, limit: str) -> dict:
    before, n = _bounds(after, limit)
    if (kind is not None and kind not in settings.KINDS) or (state is not None and state not in STATES):
        raise errors.Invalid("not one of the choices")
    return _page(store.item_rows(conn, q.strip(), kind, None, state, before, n + 1), n, _item)


def rule_page(conn: sqlite3.Connection, after: str | None, limit: str) -> dict:
    before, n = _bounds(after, limit)
    return _page(conn.execute("SELECT * FROM rule WHERE ? IS NULL OR id < ? ORDER BY id DESC LIMIT ?",
                              (before, before, n + 1)).fetchall(), n, _rule)
