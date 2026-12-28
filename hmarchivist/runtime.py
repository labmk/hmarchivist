"""Instance settings and people, pulled from HMC (hmkit contract/spec.md §4 App state, 2.1; hmarchivist#39).

HMC is the one store: the document declares
`settings` (hmarchivist/settings.py), HMC's Settings page edits them, and this module holds the copy
`hmarchivist/hmstate.py` keeps current by a long poll. Nothing here writes a value and nothing
reaches the database: a secret lives in memory only (spec §4, "never in its database, a log or a
backup"). Until 1.00.0 the values lived in a `settings` table with an owner flag per key, so a value
could be edited here OR in HMC and the two agreed. With one store there is nothing to agree.

Every process holds its own copy: the web container and the poller sidecar each call `start()`
(a pod's containers share no memory), so a value HMC changes reaches both without one telling the
other.

`on_change(fn)` registers `fn(before, after)`, called on the poll thread after a new copy arrives.
`on_first(fn)` registers `fn()`, called once when the first copy arrives. The app serves before it
(hmkit 6.16.2: HMC reads the document from the running app, so waiting for HMC first was a
deadlock, hmtrip 2.42.0), so what needs HMC's values at start runs then rather than at import.

The 1.x `settings` table was handed over to HMC once (`app/import`) and dropped; contract 2.0 removed
that route, so the hand-over went with it (2.00.0).
"""
from __future__ import annotations

import ipaddress
import os
import urllib.parse
from typing import Any

from . import hmstate, mount

STATE = None
_hooks: list = []
_first: list = []


class _Pulled(hmstate.AppState):
    def refresh(self, wait=0):
        # Not on the first copy: that is a start, not a change.
        before, first = dict(self.settings), self.version is None
        changed = super().refresh(wait)
        if changed:
            calls = [(fn, ()) for fn in _first] if first else \
                [(fn, (before, dict(self.settings))) for fn in _hooks]
            if first:
                print(f"[settings] first copy from HMC, {len(self.settings)} key(s)", flush=True)
            for fn, args in calls:
                try:
                    fn(*args)
                except Exception as e:      # a reaction failing must not stop the poll
                    print(f"[settings] hook failed: {type(e).__name__}", flush=True)
        return changed


class Fixed:
    """A copy that never changes: the tests' stand-in for HMC (`use`)."""
    def __init__(self, values: dict, people: list | None = None, household: list | None = None):
        self.settings, self.people, self.version = dict(values), list(people or []), "fixed"
        self.household = list(household or [])
        self.siblings = []

    def stop(self):
        pass


def use(values: dict | None = None, people: list | None = None, household: list | None = None) -> None:
    """Tests only: hold `values`, `people` and `household` as HMC's copy."""
    global STATE
    STATE = Fixed(values or {}, people, household)


def reset() -> None:
    """Tests only: forget the copy, the hooks and any poll thread."""
    global STATE
    if STATE is not None:
        STATE.stop()
    STATE = None
    _hooks.clear()
    _first.clear()


def start() -> None:
    """The first copy and then the long poll, on a thread (hmstate.AppState.start): returns at
    once, every value at its default until the copy. Call it after the hooks are registered.
    Without HMARCHIVIST_HMC_URL and HMARCHIVIST_HMC_APP_KEY hmarchivist refuses to start: it runs
    only under HMC."""
    global STATE
    if STATE is not None:
        return
    STATE = _Pulled(os.environ.get("HMARCHIVIST_HMC_URL"), os.environ.get("HMARCHIVIST_HMC_APP_KEY"),
                    mount.NAME)
    STATE.start()


def domain() -> str:
    """The household's domain: HMC's host name without its first label (hmc.example.com is example.com).
    Empty when HMC is reached by an address or a one-label name: there is no domain to make an address in."""
    host = urllib.parse.urlsplit(os.environ.get("HMARCHIVIST_HMC_URL") or "").hostname or ""
    try:
        ipaddress.ip_address(host)
        return ""
    except ValueError:
        pass
    parts = host.split(".")
    return ".".join(parts[1:]) if len(parts) > 2 else host if len(parts) == 2 else ""


def stop() -> None:
    if STATE is not None:
        STATE.stop()


def on_change(fn) -> None:
    _hooks.append(fn)


def on_first(fn) -> None:
    _first.append(fn)


def value(key: str) -> Any:
    """The typed value HMC holds (its default when nothing is set), None when unset."""
    return STATE.settings.get(key) if STATE is not None else None


def copied() -> bool:
    """True once the first copy from HMC is held."""
    return STATE is not None and STATE.version is not None


# --- people (HMC's list: those with a level other than `off` for this app) -----------------------

def people() -> list[dict]:
    return list(STATE.people) if STATE is not None else []


def siblings() -> list[dict]:
    """HMC's other installs of this app that take documents (contract 2.24), [] without any."""
    return list(STATE.siblings) if STATE is not None else []


def person(handle: str | None) -> dict | None:
    """HMC's entry for `handle`, or None (not among the people, or no copy yet)."""
    return next((p for p in people() if p.get("handle") == handle), None) if handle else None


def enabled(handle: str | None) -> bool:
    """Does HMC still list this person. Before the first copy
    the answer is yes: a restart with HMC away must not stop the intake, and the person was let in
    by HMC before (hmbi's display keys do the same). Once the copy is held, only HMC's people."""
    return not copied() or person(handle) is not None


def household() -> list[dict]:
    """Every enabled person HMC holds (contract 2.1), children who never sign in included: whom a
    connection may concern (hmkit blocks/accounts.md). Never a user: only `people` and the token are.
    An HMC older than 2.1 sends none, so the people stand in."""
    h = list(getattr(STATE, "household", None) or []) if STATE is not None else []
    return h or people()


def display(handle: str | None) -> str:
    """A person's display name, else the handle itself (what the rows carry)."""
    p = person(handle) or next((h for h in household() if h.get("handle") == handle), None)
    return (p or {}).get("display") or handle or ""


def household_concerns(chosen: list[str] | None) -> list[str]:
    """The handles a connector's documents are about: those chosen that HMC's household holds, else every
    household handle (hmkit blocks/plugins.md: a connector belongs to the instance, so with nothing chosen it
    concerns everyone). A handle HMC does not hold is dropped rather than refused: the form offered only the
    household."""
    known = [h["handle"] for h in household() if h.get("handle")]
    picked = [c for c in dict.fromkeys(chosen or []) if c in known]
    return picked or known


def names() -> list[str]:
    """The household's display names, sorted: what the model may name as a document's person. A
    child is named too (contract 2.1 household): a school letter is about them."""
    return sorted({p.get("display") or p["handle"] for p in household() if p.get("handle")})

