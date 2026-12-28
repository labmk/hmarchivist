"""Seals the secrets a person types in (mailbox passwords) with a key the deploy provides.

`HMARCHIVIST_SEAL_KEY` is a deploy secret HMC generates (`hm-deploy.json`, `generate`). The Fernet key
is its SHA-256, url-safe base64, so any secret of enough length works. The database holds only the
sealed text: a copy of the volume alone does not open a mailbox. Without the key nothing is sealed or
saved, because a password stored in the clear is the thing this exists to avoid; a changed key makes
old rows unreadable, and the mailbox says so instead of failing in a way that looks like a bad password.
"""
from __future__ import annotations

import base64
import hashlib
import os

from cryptography.fernet import Fernet, InvalidToken

MIN_KEY = 16   # characters; HMC generates 32 bytes


class Missing(Exception):
    """No sealing key is configured."""


class Unreadable(Exception):
    """The sealed text does not open with this key (the key changed, or the row is damaged)."""


def _fernet() -> Fernet:
    raw = os.environ.get("HMARCHIVIST_SEAL_KEY", "")
    if len(raw) < MIN_KEY:
        raise Missing("HMARCHIVIST_SEAL_KEY is not set (or too short)")
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(raw.encode()).digest()))


def ready() -> bool:
    try:
        _fernet()
        return True
    except Missing:
        return False


def seal(plain: str) -> str:
    return _fernet().encrypt(plain.encode()).decode()


def unseal(sealed: str) -> str:
    try:
        return _fernet().decrypt(sealed.encode()).decode()
    except InvalidToken:
        raise Unreadable("the sealing key changed: enter the password again") from None
