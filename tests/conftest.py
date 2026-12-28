import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "vendor" / "hmkit" / "tools"))
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import hmc  # noqa: E402
from hmarchivist import runtime  # noqa: E402

hmc.install_env()   # the environment HMC sets on the pod: create_app() reads its keys from it
# No test binds the mail server's fixed port: poller.Service starts it unless this is 0; test_smtpd names a free one.
os.environ["HMARCHIVIST_SMTP_PORT"] = "0"
from hmarchivist.main import create_app  # noqa: E402

AUD, JWKS = hmc.AUD, hmc.JWKS
PEOPLE = ("anna", "ben")   # invented household members, each keyed by handle
ADMIN = "boss"
LEVELS = {ADMIN: "admin", "stranger": None, "hmc": None}   # the rest are members; None: no hmarchivist entry


def token(sub: str, level: str | None = "", **kw) -> str:
    return hmc.token(sub, LEVELS.get(sub, "user") if level == "" else level, **kw)


def auth(sub: str, level: str | None = "") -> dict:
    """Bearer header for an HMC person: boss is an admin, `stranger` has no hmarchivist entry, `hmc` is
    the governor, anyone else is a member (HMC's `apps` claim, spec.md §3)."""
    return {"Authorization": "Bearer " + token(sub, level)}


def household(display: dict | None = None) -> list[dict]:
    """HMC's people list for the test household (app/state: handle, display, email, level)."""
    display = display or {}
    return [{"handle": h, "display": display.get(h, h), "email": None, "level": LEVELS.get(h, "user")}
            for h in (*PEOPLE, ADMIN)]


def configure(**values) -> None:
    """Set values in HMC's copy, as a save in HMC's Settings would."""
    runtime.STATE.settings.update(values)


@pytest.fixture
def client(tmp_path):
    runtime.reset()
    runtime.use({}, household())
    app = create_app(tmp_path, JWKS, AUD, worker=False)
    with TestClient(app) as c:
        c.conn = app.state.conn
        c.data_dir = tmp_path
        yield c
    runtime.reset()


@pytest.fixture
def mounted(tmp_path):
    runtime.reset()
    runtime.use({}, household())
    app = create_app(tmp_path, JWKS, AUD, base_path="/hmarchivist", worker=False)
    with TestClient(app) as c:
        yield c
    runtime.reset()
