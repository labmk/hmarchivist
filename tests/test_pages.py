"""The screens (docs/user.md, "Operations"): Operations, Account and About. Every page renders signed in, works with forms
alone, carries no inline script or style (the CSP forbids both), and a cross-site form is refused."""
import re
from pathlib import Path

from conftest import auth

import fake
from hmarchivist import runtime, store
from test_flow import A, arch, run, send  # noqa: F401  (arch is a fixture)

FORM = {**A, "Content-Type": "application/x-www-form-urlencoded"}


def no_inline(html: str) -> None:
    # A JSON data block (the page's words for app.js) is not a script: the browser never runs it and the CSP's
    # script-src does not apply to it, so only one that runs is refused.
    assert not re.search(r'<script(?![^>]*\ssrc=)(?![^>]*\stype="application/json")[^>]*>', html), "inline script"
    assert " style=" not in html and "<style" not in html, "inline style"


def menu_of(html: str) -> list:
    """The account menu's items, in order."""
    box = re.search(r'<details class="[^"]*acct[^"]*".*?</details>', html, re.S).group(0)
    return re.findall(r'<(?:a|button)[^>]*role="menuitem"[^>]*>([^<]+)</', box)


def test_every_page_has_the_shared_bars(arch):  # noqa: F811
    """hmkit design/maui.md: the name never changes, the sections are in one place, the account is last."""
    for path, on in (("/", "Folders"), ("/newest", "Newest"), ("/review", "Review")):
        page = arch.get(path, headers=A).text
        assert "<h1>HMArchive</h1>" in page and re.search(r'aria-current="?page"?[^>]*>(?:<[^>]+>)*' + on, page), path
        assert menu_of(page) == ["Account", "About", "Reload", "Sign out"], path
        assert 'data-reload hidden' in page and '<form method="post" action="/_hmc/logout"' in page, path
        no_inline(page)
    for path, name in (("/ops", "Operations"), ("/account", "Account"), ("/about", "HMArchive"), ("/folder?path=Finanzen", "Finanzen")):
        page = arch.get(path, headers=A).text
        assert re.search(r"<h1>[^<]*" + name, page) and 'class="b back" href="/"' in page, path
        no_inline(page)
    assert "App settings" in menu_of(arch.get("/", headers=auth("boss")).text)
    r = arch.get("/settings", headers=A, follow_redirects=False)   # Settings became Account (2.01.0)
    assert r.status_code == 303 and r.headers["location"] == "/account"
    assert '<a href="/_hmc/account">HMC account (name, passkeys, passphrase)</a>' in arch.get("/account", headers=A).text


def test_folders_hold_folders_then_documents(arch):  # noqa: F811
    top = arch.get("/", headers=A).text
    assert 'href="/folder?path=Finanzen"' in top and "2 documents" in top and "Kontoauszug" not in top
    page = arch.get("/folder?path=Finanzen/Bank Musterbank", headers=A).text
    assert "In this folder" in page and "Kontoauszug Januar" in page and 'class="b back" href="/folder?path=Finanzen"' in page
    assert 'id="select"' in page and 'id="ask-move"' in page and 'id="select"' not in top
    assert 'href="/folder/new?path=Finanzen%2FBank+Musterbank"' in page      # New folder is made where the person is
    assert arch.get("/folder?path=Nirgends", headers=A).status_code == 404
    assert arch.get("/folder?path=../..", headers=A).status_code in (400, 404)
    r = arch.get("/files?path=Finanzen", headers=A, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/folder?path=Finanzen"


def test_a_new_folder_is_made_where_the_person_is(arch):  # noqa: F811
    r = arch.post("/files/new", headers=FORM, content="path=Finanzen&name=Steuern&from=folder%3Fpath%3DFinanzen", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/folder?path=Finanzen&msg=")
    assert (arch.root / "Finanzen" / "Steuern").is_dir()


def test_newest_says_where_a_document_went(arch):  # noqa: F811
    item_id(arch)
    page = arch.get("/newest", headers=A).text
    assert page.index("Police") < page.index("Musterbank") and "Today" in page and "into " in page
    dated = arch.get("/newest?order=date", headers=A).text
    assert "March 2026" in dated
    assert "Police" in arch.get("/newest?kind=insurance", headers=A).text
    assert "Nothing found." in arch.get("/newest?kind=nothing", headers=A).text


def test_review_asks_only_what_the_archive_was_not_sure_about(arch):  # noqa: F811
    assert "Nothing to answer" in arch.get("/review", headers=A).text
    iid = item_id(arch)       # nothing like it is filed: the unsorted folder
    page = arch.get("/review", headers=A).text
    assert "Police" in page and "1 to answer" in page
    r = arch.post(f"/items/{iid}/move", headers=FORM, content="folder=Finanzen&from=review&home=1", follow_redirects=False)
    assert r.headers["location"].startswith("/review?msg=")
    assert "Nothing to answer" in arch.get("/review", headers=A).text


def test_search_names_first_then_the_text(arch):  # noqa: F811
    item_id(arch)
    page = arch.get("/search?q=police", headers=A).text
    assert "Documents" in page and "In the text" not in page
    page = arch.get("/search?q=erfundenes", headers=A).text      # only inside the letter
    assert "In the text" in page and "erfundenes Schreiben" in page
    page = arch.get("/search?q=musterbank", headers=A).text
    assert page.index(">Folders</h2>") < page.index(">Documents</h2>")
    assert "Nothing found." in arch.get("/search?q=zzz", headers=A).text
    assert "<script>" not in arch.get("/search?q=<script>", headers=A).text


def test_several_documents_move_and_are_deleted_together(arch):  # noqa: F811
    one = item_id(arch)
    send(arch, fake.letter("Beispiel Versicherung", "Nachtrag", "2026-04-01", "Finanzen", kind="insurance"))
    run(arch)
    two = arch.get("/api/items?via=ingest", headers=A).json()["items"][0]["id"]
    r = arch.post("/selection/move", headers=FORM, content=f"ids={one},{two}&folder=Finanzen%2FVersicherung&from=newest", follow_redirects=False)
    assert r.headers["location"].startswith("/newest?msg=Moved%3A+2.")
    assert {arch.get(f"/api/items/{i}", headers=A).json()["folder"] for i in (one, two)} == {"Finanzen/Versicherung"}
    r = arch.post("/selection/delete", headers=FORM, content=f"ids={one},{two},999&from=newest", follow_redirects=False)
    assert "Deleted%3A+2." in r.headers["location"] and "Not+done" in r.headers["location"]
    assert arch.post("/selection/move", headers={**FORM, "Sec-Fetch-Site": "cross-site"}, content="ids=1&folder=x").status_code == 403


def test_a_document_shows_its_first_page(arch):  # noqa: F811
    iid = item_id(arch)
    r = arch.get(f"/items/{iid}/first-page", headers=A)
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.content[:2] == b"\xff\xd8"
    assert "private" in r.headers["cache-control"]
    assert arch.get(f"/items/{iid}/first-page").status_code == 401
    assert arch.get("/items/99999/first-page", headers=A).status_code == 404


def test_an_empty_archive_asks_for_the_first_document(client):
    page = client.get("/", headers=A).text
    assert "Nothing in the archive yet" in page and 'href="/new" data-upload' in page
    assert 'enctype="multipart/form-data"' in client.get("/new", headers=A).text      # without a script


def test_about_states_the_version_and_how_to_use_it(arch):  # noqa: F811
    r = arch.get("/about", headers=A)
    assert r.headers["cache-control"] == "no-store"
    version = (Path(__file__).resolve().parent.parent / "VERSION").read_text().strip()
    assert f'id="about-version">{version}<' in r.text and 'id="about-mode"' in r.text
    assert "How to use it" in r.text and "Upload" in r.text
    assert arch.get("/healthz").json()["version"] == version    # the route the script reads, no sign-in
    assert arch.get("/about").status_code == 401


def test_the_pages_that_went_answer_with_operations(arch):  # noqa: F811
    """A bookmark, a phone's home-screen icon."""
    for path in ("/rules", "/routing", "/layout"):
        r = arch.get(path, headers=A, follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/ops", path


def test_operations_holds_no_documents(arch):  # noqa: F811
    store.set_route(arch.conn, "school", "hmbi")
    send(arch, fake.letter("Grundschule Am Park", "Elternbrief", "2026-09-01", "Schule/Grundschule Am Park", kind="school"))
    run(arch)
    r = arch.get("/ops", headers=A)
    assert r.status_code == 200 and "/api/hm/work\"></hm-bar>" in r.text and "Content-Security-Policy" in r.headers
    assert "<h1>Operations</h1>" in r.text and 'id="board"' in r.text
    assert "Elternbrief" not in r.text   # no document handling here
    assert 'data-node="k:school"' in r.text and 'data-node="a:hmbi"' in r.text
    no_inline(r.text)


def test_upload_form_files_and_redirects_with_a_message(arch):  # noqa: F811
    files = {"file": ("brief.pdf", fake.letter("Firma X", "Angebot", "2026-02-02", "Finanzen"), "application/pdf")}
    r = arch.post("/upload", headers=A, files=files, follow_redirects=False)
    assert r.status_code == 303 and "msg=1+sent" in r.headers["location"]
    r = arch.post("/upload", headers=A, files=files, follow_redirects=False)
    assert "already+in+the+archive" in r.headers["location"]
    bad = {"file": ("x.txt", b"hello", "text/plain")}
    assert "not+taken" in arch.post("/upload", headers=A, files=bad, follow_redirects=False).headers["location"]


def test_item_page_moves_by_form_and_two_moves_make_a_rule(arch):  # noqa: F811
    send(arch, fake.letter("Beispiel Versicherung", "Police", "2026-03-01", "Finanzen", kind="insurance"))
    run(arch)
    iid = arch.get("/api/items?via=ingest", headers=A).json()["items"][0]["id"]
    page = arch.get(f"/items/{iid}", headers=A)
    assert page.status_code == 200 and "Move to folder" in page.text and "Delete document" in page.text
    no_inline(page.text)
    r = arch.post(f"/items/{iid}/move", headers=FORM, content="folder=Finanzen%2FVersicherung", follow_redirects=False)
    assert r.status_code == 303 and "One+more+move" in r.headers["location"]
    send(arch, fake.letter("Beispiel Versicherung", "Police 2", "2026-04-01", "Finanzen", kind="insurance"))
    run(arch)
    iid = arch.get("/api/items?via=ingest", headers=A).json()["items"][0]["id"]
    r = arch.post(f"/items/{iid}/move", headers=FORM, content="folder=Finanzen%2FVersicherung", follow_redirects=False)
    assert "A+rule+now" in r.headers["location"]
    assert [r["counterparty"] for r in arch.get("/api/rules", headers=A).json()["rules"]] == ["Beispiel Versicherung"]


def test_found_files_have_no_delete(arch):  # noqa: F811
    found = arch.get("/api/items?via=existing", headers=A).json()["items"][0]
    assert "Delete document" not in arch.get(f"/items/{found['id']}", headers=A).text


def test_rule_forms_and_look_now_in_hmcs_menu(arch):  # noqa: F811
    r = arch.post("/rules", headers=FORM, content="counterparty=Stadtwerke+Musterstadt&folder=Wohnen", follow_redirects=False)
    assert r.status_code == 303
    rid = arch.get("/api/rules", headers=A).json()["rules"][0]["id"]
    arch.post(f"/rules/{rid}", headers=FORM, content="active=0")
    assert arch.get("/api/rules", headers=A).json()["rules"][0]["active"] == 0
    arch.post(f"/rules/{rid}", headers=FORM, content="delete=1")
    assert arch.get("/api/rules", headers=A).json()["rules"] == []
    assert arch.post("/scan", headers=FORM).status_code in (404, 405)   # Look now is HMC's Plugins
    assert arch.post("/rules", headers=FORM, content="counterparty=a&folder=b", follow_redirects=False).headers["location"].startswith("/ops?")


def test_cross_site_forms_are_refused(arch):  # noqa: F811
    x = {**FORM, "Sec-Fetch-Site": "cross-site"}
    assert arch.post("/rules", headers=x, content="counterparty=a&folder=b").status_code == 403
    assert arch.post("/upload", headers={**A, "Sec-Fetch-Site": "cross-site"},
                     files={"file": ("a.pdf", b"%PDF-1.4", "application/pdf")}).status_code == 403


def test_pages_need_a_grant(arch):  # noqa: F811
    for path in ("/", "/files", "/rules", "/routing", "/settings", "/layout", "/about", "/items/1"):
        assert arch.get(path, headers=auth("stranger")).status_code == 403


def test_the_migration_starts_with_a_new_layout_in_hmcs_menu(arch):  # noqa: F811
    """The Migration's controls are HMC's menu (menu.py, HMC#557): Operations shows none of them."""
    gov = auth("hmc")
    page = arch.get("/ops", headers=auth("boss")).text
    assert "Create new layout" not in page and "Old data" not in page and 'id="migration"' not in page
    nodes = {n["id"]: n for n in arch.get("/api/menu", headers=gov).json()["children"]}
    # Both always there (the menu contract: ids are stable): New layout turning into Migration left
    # HMC's drill-in page on a node that was gone.
    prog, link = nodes["migration"], nodes["operations"]
    assert "layout" not in nodes and prog["kind"] == "facts"
    assert link["kind"] == "link" and link["href"] == "ops"            # Go to Operations (contract 2.10)
    assert [c["id"] for c in prog["commands"]] == ["propose", "layout"]
    assert [c["id"] for c in prog["children"]] == ["migration/proposal", "migration/old", "migration/copies"]
    assert nodes["plugins"]["place"] == "plugins"
    for gone in ("/layout/create", "/layout/places", "/migration", "/refile"):
        assert arch.post(gone, headers=FORM, content="do=start&folder=Neu").status_code in (404, 405), gone
    assert arch.get("/layout/zip", headers=auth("boss")).status_code in (303, 404)   # no zip route
    r = arch.post("/api/menu/layout", headers=gov, json={"folder": "Neu"})
    assert r.status_code == 200 and r.json() == {"ok": True, "message": "Layout made."}
    page = arch.get("/ops", headers=A).text
    assert "Old data" in page and "Sub-folder path" in page and 'class="lab f-sender"' in page
    assert ">Start</button>" in arch.get("/ops", headers=auth("boss")).text   # the banner's (2.10.0); the user's page has none
    assert 'id="migration-banner"' not in page
    prog = next(n for n in arch.get("/api/menu", headers=gov).json()["children"] if n["id"] == "migration")
    steps = [c["id"] for c in prog["commands"]]
    assert "start" in steps and "destroy" in steps and "reset" not in steps
    assert arch.get("/api/menu/migration", headers=gov).json()["values"]["folder"] == "Neu"
    assert arch.post("/api/menu/layout", headers=gov, json={"folder": "Neu"}).status_code == 400   # there already


def test_account_has_no_intake_and_points_to_plugins_in_hmc(arch):  # noqa: F811
    """The ways in are the household's, set up by its admin in HMC's Plugins (contract 2.12); Account keeps HMC's account."""
    acc = arch.get("/account", headers=A).text
    assert "<h1>Account</h1>" in acc and "HMC account" in acc and "Apps, HMArchive, Plugins" in acc
    for gone in ('class="intake"', "Link Telegram", "Add mailbox", "Folder tree", "Look now", 'id="board"', "Add rule"):
        assert gone not in acc, gone
    for path in ("/telegram/link", "/telegram/unlink", "/mail"):
        assert arch.post(path, headers=FORM, content="").status_code in (404, 405), path


def test_operations_links_an_admin_to_hmcs_app_specifics(arch):  # noqa: F811
    link = 'href="/_hmc/registry/hmarchivist"'
    assert link in arch.get("/ops", headers=auth("boss")).text and link not in arch.get("/ops", headers=A).text


def test_the_pages_carry_no_explanatory_prose(arch):  # noqa: F811
    for path in ("/ops", "/account"):
        page = arch.get(path, headers=A).text
        assert not re.search(r'<p class="faint">', page), path
        assert "<summary aria-label=\"About this\">i</summary>" in page, path


def item_id(arch):  # noqa: F811
    send(arch, fake.letter("Beispiel Versicherung", "Police", "2026-03-01", "Finanzen", kind="insurance"))
    run(arch)
    return arch.get("/api/items?via=ingest", headers=A).json()["items"][0]["id"]


def test_the_item_page_goes_back_to_where_it_was_opened(arch):  # noqa: F811
    iid = item_id(arch)
    page = arch.get(f"/items/{iid}?from=%3Fq%3Dpolice", headers=A).text
    assert 'class="b back" href="/?q=police"' in page
    assert page.count('name="from" value="?q=police"') >= 3     # move, rename, delete
    other = arch.get(f"/items/{iid}?from=files%3Fpath%3DFinanzen", headers=A).text
    assert 'class="b back" href="/files?path=Finanzen"' in other
    plain = arch.get(f"/items/{iid}", headers=A).text
    assert 'class="b back" href="/folder?path=' in plain and 'name="from"' not in plain      # the folder it lies in


def test_send_to_shows_only_with_a_second_archive(arch):  # noqa: F811
    iid = item_id(arch)
    assert "/_hmc/send/new" not in arch.get(f"/items/{iid}", headers=A).text
    runtime.STATE.siblings = [{"app": "hmarchivist2", "label": "Archive 2"}]
    page = arch.get(f"/items/{iid}", headers=A).text
    assert f'href="/_hmc/send/new?uri=hm%3A%2F%2Fhmarchivist%2Fitem%2F{iid}"' in page


def test_from_refuses_anything_off_the_app(arch):  # noqa: F811
    iid = item_id(arch)
    for bad in ("https://evil.test/x", "//evil.test/x", "/etc/passwd", "javascript://x", "../x", "a\\b"):
        page = arch.get(f"/items/{iid}", params={"from": bad}, headers=A).text
        assert "evil.test" not in page and "/etc/passwd" not in page and "javascript" not in page and "../x" not in page
        assert 'name="from"' not in page and 'class="b back" href="/folder?' in page, bad
    r = arch.post(f"/items/{iid}/move", headers=FORM, content="folder=Finanzen&from=https%3A%2F%2Fevil.test%2F",
                  follow_redirects=False)
    assert r.status_code == 303 and "evil.test" not in r.headers["location"]
    assert r.headers["location"].startswith(f"/items/{iid}?msg=")


def test_forms_on_the_item_page_return_to_it_keeping_from(arch):  # noqa: F811
    iid = item_id(arch)
    r = arch.post(f"/items/{iid}/move", headers=FORM, content="folder=Finanzen%2FVersicherung&from=%3Fq%3Dpolice",
                  follow_redirects=False)
    assert r.headers["location"].startswith(f"/items/{iid}?from=%3Fq%3Dpolice&msg=")
    r = arch.post(f"/items/{iid}/rename", headers=FORM, content="name=Police+neu&from=%3Fq%3Dpolice", follow_redirects=False)
    assert r.headers["location"].startswith(f"/items/{iid}?from=%3Fq%3Dpolice&msg=")
    r = arch.post(f"/items/{iid}/retry", headers=FORM, content="from=%3Fq%3Dpolice", follow_redirects=False)
    assert r.headers["location"].startswith(f"/items/{iid}?from=%3Fq%3Dpolice&msg=")
    r = arch.post(f"/items/{iid}/delete", headers=FORM, content="from=%3Fq%3Dpolice", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/?q=police&msg=Deleted")
