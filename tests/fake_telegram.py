"""A stand-in Bot API for the tests: replaces `telegram._http`, so nothing touches the network.

The token is a synthetic stand-in (`123456789:AAAA...`, 35 url-safe characters match the scrub's
pattern like a real one); no real token is ever in the repo (hmkit blocks/telegram.md).
"""
from __future__ import annotations

import io
import json

from PIL import Image

TOKEN = "123456789:" + "A" * 35
BOT = "hmarchivist_test_bot"
PDF = b"%PDF-1.4\n% a tiny invented document\n%%EOF\n"


def picture(color: str, fmt: str = "JPEG", size: tuple[int, int] = (24, 16)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, fmt)
    return out.getvalue()


class FakeApi:
    """`telegram._http(url, data, timeout, content_type) -> (status, body)`."""

    def __init__(self):
        self.updates: list[dict] = []
        self.sent: list[dict] = []
        self.files: dict[str, bytes] = {}
        self.sizes: dict[str, int] = {}      # what getFile reports, when it differs from the bytes
        self.calls: list[str] = []           # every method asked of Telegram
        self.fail: dict[str, tuple[int, str]] = {}   # method -> (code, description)
        self.photos: list[tuple[str, bytes]] = []     # setMyProfilePhoto: (content type, multipart body)

    def add_file(self, file_id: str, data: bytes, size: int | None = None) -> str:
        self.files[file_id] = data
        if size is not None:
            self.sizes[file_id] = size
        return file_id

    def __call__(self, url, data=None, timeout=30, content_type=None):
        assert TOKEN in url, "the fake serves the synthetic token only"
        if "/file/bot" in url:
            self.calls.append("download")
            path = url.split(TOKEN + "/", 1)[1]
            body = self.files.get(path.removeprefix("files/"))
            return (200, body) if body is not None else (404, b"")
        method = url.rsplit("/", 1)[-1]
        self.calls.append(method)
        multipart = (content_type or "").startswith("multipart/form-data")
        params = {} if multipart else json.loads(data or b"{}")
        if method in self.fail:
            code, text = self.fail[method]
            return code, json.dumps({"ok": False, "error_code": code, "description": text}).encode()
        if method == "getMe":
            result = {"id": 123456789, "is_bot": True, "username": BOT}
        elif method == "setMyProfilePhoto" and multipart:
            self.photos.append((content_type, data))
            result = True
        elif method == "getUpdates":
            result = [u for u in self.updates if u["update_id"] >= params.get("offset", 0)]
        elif method == "sendMessage":
            self.sent.append(params)
            result = {"message_id": len(self.sent)}
        elif method == "getFile":
            fid = params["file_id"]
            if fid not in self.files:
                return 400, json.dumps({"ok": False, "error_code": 400, "description": "Bad Request: wrong file_id"}).encode()
            result = {"file_id": fid, "file_size": self.sizes.get(fid, len(self.files[fid])), "file_path": f"files/{fid}"}
        else:
            return 404, json.dumps({"ok": False, "error_code": 404, "description": "Not Found"}).encode()
        return 200, json.dumps({"ok": True, "result": result}).encode()


_n = [100]


def message(chat: int = 7001, *, text: str | None = None, document: dict | None = None, photo: list | None = None,
            caption: str | None = None, group: str | None = None, chat_type: str = "private",
            who: dict | None = None, update_id: int | None = None) -> dict:
    """A Bot API update carrying one message."""
    _n[0] += 1
    m = {"message_id": _n[0], "date": 1_790_000_000,
         "chat": {"id": chat, "type": chat_type},
         "from": who or {"id": chat, "first_name": "Ann", "last_name": "Example"}}
    for k, v in (("text", text), ("document", document), ("photo", photo), ("caption", caption),
                 ("media_group_id", group)):
        if v is not None:
            m[k] = v
    return {"update_id": update_id or _n[0], "message": m}


def doc(file_id: str, name: str = "letter.pdf", mime: str = "application/pdf", size: int = 100) -> dict:
    return {"file_id": file_id, "file_name": name, "mime_type": mime, "file_size": size}


def photo(*sizes: tuple[str, int]) -> list[dict]:
    """Telegram's sizes of one picture, (file_id, file_size) each, small to large."""
    return [{"file_id": f, "file_size": s, "width": s, "height": s} for f, s in sizes]
