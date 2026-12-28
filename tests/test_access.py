"""docs/architecture.md, "Interfaces": a person without an hmarchivist entry in HMC's `apps` claim gets 403 on every route; no token
is 401 (hmarchivist#39: the level is the token's, read on every request)."""
import hmc
import pytest
from conftest import AUD, JWKS, auth, household, token
from fastapi.testclient import TestClient
from hmarchivist import errors, mount, routing, runtime, store
from hmarchivist.main import create_app

ROUTES = [("GET", "/"), ("GET", "/files"), ("GET", "/rules"), ("GET", "/routing"), ("GET", "/settings"),
          ("GET", "/layout"), ("GET", "/items/1"), ("GET", "/api/version"), ("GET", "/api/overview"),
          ("GET", "/api/items"), ("POST", "/api/items"), ("GET", "/api/items/1"), ("GET", "/api/items/1/file"),
          ("POST", "/api/items/1/move"), ("POST", "/api/items/1/rename"), ("POST", "/api/items/1/retry"),
          ("DELETE", "/api/items/1"), ("GET", "/api/folders"), ("GET", "/api/folders/all"), ("POST", "/api/scan"),
          ("GET", "/api/rules"), ("POST", "/api/rules"), ("PUT", "/api/rules/1"), ("DELETE", "/api/rules/1"),
          ("POST", "/api/hm/ingest"), ("GET", "/api/hm/resolve?uri=hm://hmarchivist/item/1"),
          ("DELETE", "/api/hm/resolve?uri=hm://hmarchivist/item/1"), ("GET", "/api/hm/search?q=a"),
          ("GET", "/api/hm/badge"), ("GET", "/api/hm/widgets"), ("GET", "/api/hm/work"), ("GET", "/api/hm/events"), ("GET", "/api/admin/hmc/backup")]


@pytest.mark.parametrize("method,path", ROUTES)
def test_no_grant_no_app(client, method, path):
    assert client.request(method, path, headers=auth("stranger")).status_code == 403
    assert client.request(method, path).status_code == 401


def test_the_level_is_the_tokens_on_every_request(client):
    assert client.get("/api/items", headers=auth("anna")).status_code == 200
    assert client.get("/api/items", headers=auth("anna", None)).status_code == 403    # HMC dropped the entry
    assert client.get("/api/items", headers=auth("anna", "off")).status_code == 403   # only user and admin count
    assert client.get("/api/items", headers=auth("anna", "admin")).status_code == 200


def test_the_governor_is_no_person(client):
    for path in ("/api/items", "/api/overview", "/api/hm/search?q=a"):
        assert client.get(path, headers=auth("hmc")).status_code == 403, path


def test_a_token_that_is_not_hmcs_is_401(client):
    assert client.get("/api/items", headers={"Authorization": "Bearer nonsense"}).status_code == 401


def test_events_is_the_governors(client):
    assert client.get("/api/hm/events", headers=auth("anna")).status_code == 403
    r = client.get("/api/hm/events", headers=auth("hmc"))
    assert r.status_code == 200 and r.json() == {"events": [], "cursor": "0"}
    assert client.get("/api/hm/events?after=99", headers=auth("hmc")).status_code == 400


def test_hmcs_routes_refuse_every_person(client):
    """admin.backup and the menu are HMC's (HMC#557): an admin acts through HMC's menu, never directly."""
    for path in ("/api/admin/hmc/backup", "/api/menu", "/api/menu/status", "/api/menu/plugins",
                 "/api/menu/plugins/telegram", "/api/menu/plugins/telegram/token", "/api/menu/plugins/telegram/chats",
                 "/api/menu/plugins/mail", "/api/menu/plugins/mail-server", "/api/menu/plugins/smb"):
        assert client.get(path, headers=auth("anna")).status_code == 403, path
        assert client.get(path, headers=auth("boss")).status_code == 403, path
        assert client.get(path, headers=auth("hmc")).status_code == 200, path


def test_the_removed_1x_routes_answer_404(client):
    for method, path in (("GET", "/api/menu/intake"), ("POST", "/api/menu/intake/look"),   # Plugins' now (2.12)
                         ("GET", "/api/admin/schema"), ("GET", "/api/admin/config"), ("PUT", "/api/admin/config"),
                         ("GET", "/api/admin/users"), ("PUT", "/api/admin/users"),
                         ("POST", "/api/admin/users/governed"), ("POST", "/login")):
        assert client.request(method, path, headers=auth("boss")).status_code in (404, 405), path


def test_contract_document_is_open_and_relative(mounted):
    d = mounted.get("/hmarchivist/.well-known/hm-app.json").json()
    assert d["app"] == "hmarchivist" and d["base_path"] == "/hmarchivist" and d["anonymous"] is False
    assert not d["ingest"]["url"].startswith("/") and d["badge"] == "api/hm/badge"
    assert mounted.get("/hmarchivist/healthz").status_code == 200


def test_a_page_without_a_token_goes_to_hmc_and_the_api_stays_json(client):
    html = {"Accept": "text/html,application/xhtml+xml"}
    r = client.get("/rules", headers=html, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/_hmc/login?next=/rules"
    r = client.get("/files?path=Finanzen%2FBank", headers=html, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/_hmc/login?next=/files%3Fpath%3DFinanzen%252FBank"
    bad = client.get("/rules", headers={**html, "Authorization": "Bearer nonsense"}, follow_redirects=False)
    assert bad.status_code == 303
    j = client.get("/api/items", headers=html)    # an API path is JSON even for a browser tab
    assert j.status_code == 401 and j.json() == {"detail": "sign in through HMC"}
    for headers in ({}, {"Accept": "application/json"}, {"Accept": "*/*"}):
        r = client.get("/rules", headers=headers)
        assert r.status_code == 401 and r.json() == {"detail": "sign in through HMC"}, headers
    assert client.get("/rules", headers={**html, **auth("stranger")}).status_code == 403   # a 403 stays JSON


def test_a_form_post_without_a_token_answers_a_page_with_the_way_back(client):
    r = client.post("/rules", headers={"Referer": "http://x/account"})
    assert r.status_code == 401 and r.headers["content-type"].startswith("text/html")
    assert "/_hmc/login?next=" in r.text and "Sign in again" in r.text


def test_the_signed_out_link_keeps_the_mount(mounted):
    r = mounted.get("/hmarchivist/rules?x=1", headers={"Accept": "text/html"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/_hmc/login?next=/hmarchivist/rules%3Fx%3D1"


def test_the_cookie_path_signs_in(client):
    import hmc
    hmc.sign_in(client, "anna", "user")
    assert client.get("/api/items").status_code == 200
    hmc.sign_out(client)
    assert client.get("/api/items").status_code == 401


def test_a_page_without_a_grant_signs_in_once_more_then_is_refused(client):
    """A token older than the grant goes back to HMC once; only a second refusal is the 403."""
    page = {"accept": "text/html"}
    client.cookies.set("hm_access", token("stranger", None))
    r = client.get("/", headers=page, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/_hmc/login?next=")
    cookies = r.headers.get_list("set-cookie")
    assert any(c.startswith("hm_regrant=1") for c in cookies)
    assert any(c.startswith("hm_access=") and "Max-Age=0" in c for c in cookies)
    client.cookies.set("hm_access", token("stranger", None))
    r = client.get("/", headers=page, follow_redirects=False)
    assert r.status_code == 403 and "hm_regrant" not in client.cookies


def test_a_second_install_is_its_own_app(tmp_path, monkeypatch):
    """Contract 2.23 §2 rule 8: under /hmarchivist2 the name is hmarchivist2 everywhere, and a grant of
    the first install opens nothing here."""
    monkeypatch.setattr(mount, "BASE", "/hmarchivist2")
    monkeypatch.setattr(mount, "NAME", "hmarchivist2")
    monkeypatch.setattr(mount, "DISPLAY", "Papers <Anna>")
    monkeypatch.setattr(runtime, "STATE", None)
    runtime.use({}, household())
    with TestClient(create_app(tmp_path, JWKS, AUD, worker=False)) as c:
        d = c.get("/hmarchivist2/.well-known/hm-app.json").json()
        assert d["app"] == "hmarchivist2" and d["base_path"] == "/hmarchivist2"
        assert c.get("/hmarchivist2/api/version", headers=auth("boss")).status_code == 403
        own = {"Authorization": "Bearer " + hmc.token("boss", app="hmarchivist2")}
        page = c.get("/hmarchivist2/about", headers=own).text
        assert "/_hmc/registry/hmarchivist2" in page and "Papers &lt;Anna&gt;</title>" in page and "<Anna>" not in page
        assert store.uri(1) == "hm://hmarchivist2/item/1" and store.parse_uri(store.uri(1)) == 1
        assert routing.own_id(store.uri(1)) == 1 and routing.own_id("hm://hmarchivist/item/1") is None
        with pytest.raises(errors.Invalid):   # the first install's uri
            store.parse_uri("hm://hmarchivist/item/1")
