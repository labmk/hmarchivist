"""The work strip (hmkit ui/hm-bar.js): `GET api/hm/work` is one bar for the batch being read, from the oldest
item still waiting or reading; empty when idle; the page's bar points at it."""
from conftest import auth


def _item(conn, n: int, state: str) -> int:
    conn.execute("INSERT INTO item (sha256, path, filename, mime, size, state, via, added_by, added_at) "
                 "VALUES (?, ?, 'x.pdf', 'application/pdf', 1, ?, 'existing', 'x', 0)", (f"{n:064d}", f"Alpha/x{n}.pdf", state))
    conn.commit()


def test_idle_is_empty(client):
    assert client.get("/api/hm/work", headers=auth("anna")).json() == {"work": []}
    _item(client.conn, 1, "filed")
    _item(client.conn, 2, "failed")
    assert client.get("/api/hm/work", headers=auth("anna")).json() == {"work": []}


def test_a_batch_counts_from_its_oldest_unread_item(client):
    for n, state in enumerate(["filed", "filed", "filed", "reading", "waiting", "waiting"], 1):
        _item(client.conn, n, state)
    client.conn.execute("UPDATE item SET state = 'waiting' WHERE id = 2")   # the batch starts at 2; 1 is older and filed
    _item(client.conn, 7, "failed")                                          # read and failed is done as well
    _item(client.conn, 8, "gone")
    work = client.get("/api/hm/work", headers=auth("anna")).json()["work"]
    assert work == [{"label": "Reading documents", "done": 3, "total": 7, "href": "/_hmc/routing/activity"}]


def test_the_label_follows_the_language(client):
    _item(client.conn, 1, "waiting")
    h = {**auth("anna"), "Accept-Language": "de"}
    assert client.get("/api/hm/work", headers=h).json()["work"][0]["label"] == "Dokumente werden gelesen"
    h["Accept-Language"] = "ru"
    assert client.get("/api/hm/work", headers=h).json()["work"][0]["label"] == "Чтение документов"


def test_signed_out_is_refused_and_the_page_carries_the_bar(client):
    assert client.get("/api/hm/work").status_code == 401
    assert client.get("/api/hm/work", headers=auth("stranger")).status_code == 403
    assert '/api/hm/work"></hm-bar>' in client.get("/", headers={**auth("anna"), "Accept": "text/html"}).text
