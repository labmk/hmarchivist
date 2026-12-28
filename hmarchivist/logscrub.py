"""Redact credentials from every log line the app writes (hmkit blocks/telegram.md).

A Telegram Bot API URL carries the bot token in its path (`/bot<id>:<secret>/getMe`), and an error
that repeats the URL puts a working token into the container log and from there into journald (hmbi#8).
Redacting at the formatter is the one place every line passes; silencing one logger is not enough.
A token that was logged is rotated with BotFather, not deleted from the log. The same pass hides
userinfo in a URL (`imap://user:password@host`), where a mailbox's password would sit.
"""
from __future__ import annotations

import logging
import re

_PATTERNS = [
    (re.compile(r"bot\d+:[A-Za-z0-9_-]{20,}"), "bot<redacted>"),
    (re.compile(r"(?i)(api[_-]?key|token|secret|password|passwd|authorization)(\"?\s*[:=]\s*\"?)(Bearer\s+)?[A-Za-z0-9._~+/-]{8,}"),
     r"\1\2<redacted>"),
    (re.compile(r"(?<=//)[^@/\s]+@"), "<cred>@"),
]


def scrub(text: str) -> str:
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    return text


class ScrubbingFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return scrub(super().format(record))


def install(level: int = logging.INFO) -> None:
    """Both processes call this: the web app in `create_app`, the poller in `main`."""
    fmt = ScrubbingFormatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(level=level)
    for handler in root.handlers:
        handler.setFormatter(fmt)
