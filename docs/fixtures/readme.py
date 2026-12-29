"""Newest documents in a fictional household archive."""
import os
import sys
from contextlib import contextmanager
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests import hmc, fake

DOCUMENTS = (
    ("School/Field trips", "Silver Fern School - Field trip permission"),
    ("Home/Utilities", "Lantern Water - Quarterly statement"),
    ("Finances/Statements", "Pebblegate Savings - March statement"),
    ("Health/Dental", "Foxglove Dental - Check-up receipt"),
    ("Home/Repairs", "Copper Kite Repairs - Window estimate"),
)


@contextmanager
def scenario(scratch):
    hmc.install_env()
    from hmarchivist.main import create_app
    from hmarchivist import runtime, store

    runtime.use({})

    app = create_app(scratch, base_path="", worker=False)
    for position, (folder, title) in enumerate(DOCUMENTS):
        path = app.state.root / folder / f"{title}.pdf"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(fake.pdf([title, "Fictional household archive."]))
        timestamp = 1776000000 - position * 86400
        os.utime(path, (timestamp, timestamp))
    store.scan(app.state.conn, app.state.root)

    def check(page):
        for folder, title in DOCUMENTS:
            page.get_by_text(title, exact=False).first.wait_for(state="visible")
            page.get_by_text(folder.rsplit("/", 1)[-1], exact=False).first.wait_for(state="visible")

    with TestClient(app, base_url="http://readme.test", cookies={"hm_access": hmc.token()}) as client:
        yield client, "/newest", (1100, 480), check
