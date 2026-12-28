"""The app's menu (contract 1.71 §4 Menu, menu.py, HMC#557): valid `hm-menu/1` app nodes in every state the
migration can be in, every read it names answering, and the governor's token only."""
import sys
from pathlib import Path

from conftest import auth

from hmarchivist import layout, migrate
from test_layout import old  # noqa: F401

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "vendor/hmkit/tools"))
import hmcontract  # noqa: E402

GOV = auth("hmc")


def _walk(nodes):
    for n in nodes:
        yield n
        yield from _walk(n.get("children", []))


def _check(c):
    body = c.get("/api/menu", headers=GOV).json()
    assert hmcontract.app_menu_errors(body) == []
    for n in _walk(body["children"]):
        for path in filter(None, (n.get("read"), n.get("list"))):
            assert c.get("/" + path, headers=GOV).status_code == 200, path
    return [n["id"] for n in _walk(body["children"])]


def test_the_menu_is_valid_before_during_and_after_a_migration(old):  # noqa: F811
    c = old
    ids = _check(c)
    assert "refile" in ids and "layout" not in ids and "migration" in ids
    layout.create(c.conn, c.root, "Archiv")
    assert _check(c) == ids   # every node is always there: a state changes a body, never an id
    migrate.start(c.conn)
    assert _check(c) == ids
    assert c.post("/api/menu/migration/nonsense", headers=GOV, json={}).status_code == 404
    assert c.post("/api/menu/migration/pause", headers={**GOV, "Content-Type": "text/plain"},
                  content=b"{}").status_code == 415


def test_migration_opens_to_its_state_with_both_lists_and_no_second_migration_row(old):  # noqa: F811
    """One page: the state and its steps, then the lists as the node's own children, none named as it is."""
    c = old
    n = next(n for n in c.get("/api/menu", headers=GOV).json()["children"] if n["id"] == "migration")
    titles = [x["title"]["en"] for x in n["children"]]
    assert n["kind"] == "facts" and n["title"]["en"] not in titles
    assert titles[-2:] == ["Old folders", "Latest copies"]


def _commands(c, node="migration"):
    n = next(n for n in _walk(c.get("/api/menu", headers=GOV).json()["children"]) if n["id"] == node)
    return [x["id"] for x in n["commands"]]


def test_the_migrations_commands_follow_its_state(old):  # noqa: F811
    c = old
    assert _commands(c) == ["propose", "layout"]
    form = next(n for n in _walk(c.get("/api/menu", headers=GOV).json()["children"])
                if n["id"] == "migration")["commands"][1]["form"]
    assert form[0]["key"] == "folder" and form[0]["default"] == "New layout"
    assert c.get("/api/menu/migration", headers=GOV).json()["values"]["folder"] == "none"
    layout.create(c.conn, c.root, "Archiv")
    assert _commands(c) == ["start", "destroy"]
    migrate.start(c.conn)
    assert _commands(c) == ["pause", "stop"]
    migrate.pause(c.conn)
    assert _commands(c) == ["start", "stop", "restart"]   # Go on
    migrate.stop(c.conn)
    assert _commands(c) == ["start", "reset", "destroy", "restart"]   # copies to undo, files still waiting
    migrate.start(c.conn)
    while migrate.step(c.conn, c.root) is not None:
        pass
    assert not migrate.counts(c.conn)["pending"]
    migrate.stop(c.conn)
    assert _commands(c) == ["start", "reset", "destroy", "restart", "finish"]
    word = {x["id"]: x["confirm"]["word"] for n in _walk(c.get("/api/menu", headers=GOV).json()["children"])
            if n["id"] == "migration" for x in n["commands"] if "confirm" in x}
    assert word == {"reset": "reset", "destroy": "destroy", "finish": "finish"}
    c.conn.execute("UPDATE move_job SET state = 'finished', zip = 'x.zip' WHERE id = 1")
    assert _commands(c) == ["delete-zip"]
    c.conn.execute("UPDATE move_job SET zip = NULL WHERE id = 1")
    assert _commands(c) == []
    c.conn.execute("UPDATE move_job SET state = 'finishing' WHERE id = 1")
    assert _commands(c) == []
    v = c.get("/api/menu/migration", headers=GOV).json()["values"]
    assert v["folder"] == "Archiv" and int(v["areas"]) > 0


def test_the_old_folders_show_where_each_goes(old):  # noqa: F811
    c = old
    assert c.get("/api/menu/migration/old", headers=GOV).json() == {"items": []}   # no layout, nothing outside it
    layout.create(c.conn, c.root, "Archiv")
    migrate.link(c.conn, "Wohnen", "apartment", "boss", True)
    migrate.link(c.conn, "Finanzen/Bank Musterbank", "bank", "boss", True)
    rows = {r["title"]: r for r in c.get("/api/menu/migration/old", headers=GOV).json()["items"]}
    apartment = next(a["path"] for a in layout.state(c.conn)["areas"] if a["id"] == "apartment")
    assert rows["Wohnen"]["facts"]["goes to"] == apartment and int(rows["Wohnen"]["facts"]["files"]) >= 2
    assert rows["Finanzen"]["facts"]["goes to"] == "placed one by one by what each document is"
    assert "Finanzen/Bank Musterbank" in rows   # a sub folder with a mapping of its own, and only that one
    assert not [t for t in rows if t.startswith("Wohnen/")]
    assert len({r["id"] for r in rows.values()}) == len(rows)
    assert all(r["id"][0].isalpha() and set(r["facts"]) == {"files", "waiting", "goes to", "kind"} for r in rows.values())
    assert not next(n for n in _walk(c.get("/api/menu", headers=GOV).json()["children"])
                    if n["id"] == "migration/old").get("actions")


def test_refile_is_one_node_with_its_buttons(old):  # noqa: F811
    n = next(n for n in _walk(old.get("/api/menu", headers=GOV).json()["children"]) if n["id"] == "refile")
    assert n["kind"] == "resource" and [a["id"] for a in n["actions"]] == ["move"]
    assert [x["id"] for x in n["commands"]] == ["check", "all", "discard"]


def test_a_person_never_reaches_the_menu(old):  # noqa: F811
    c = old
    for who in ("anna", "boss"):
        assert c.get("/api/menu", headers=auth(who)).status_code == 403
        assert c.post("/api/menu/refile/check", headers=auth(who), json={}).status_code == 403
    assert c.get("/api/menu").status_code == 401


def test_place_is_on_the_named_nodes_only(old):  # noqa: F811
    """Contract 2.2 and 2.12: Status is `status`, Plugins is `plugins`; every other top-level node stays in App specifics."""
    top = old.get("/api/menu", headers=GOV).json()["children"]
    assert {n["id"]: n["place"] for n in top if "place" in n} == {"status": "status", "plugins": "plugins"}
    assert not [n for n in _walk(top) if "place" in n and n not in top]   # a child goes where its parent goes


def test_plugins_hold_the_folder_tree_telegram_and_mail_with_their_routes(old):  # noqa: F811
    """Contract 2.12: the ways in are the app's own group under Plugins, each node answering its read."""
    top = old.get("/api/menu", headers=GOV).json()["children"]
    plugins = next(n for n in top if n["id"] == "plugins")
    assert [n["id"] for n in _walk([plugins])] == [
        "plugins", "plugins/state", "plugins/telegram", "plugins/telegram/state", "plugins/telegram/token",
        "plugins/telegram/chats", "plugins/mail", "plugins/mail-server", "plugins/smb"]
    assert "intake" not in _check(old)
    state, telegram, mail = plugins["children"][0], plugins["children"][1], plugins["children"][2]
    assert [c["id"] for c in state["commands"]] == ["look"]
    assert [i["type"] for i in telegram["children"][1]["form"]] == ["secret", "bool"]
    assert [a["id"] for a in telegram["children"][2]["actions"]] == ["approve", "concerns", "revoke"]
    assert [a["id"] for a in mail["actions"]] == ["check", "edit", "remove"] and mail["create"]["submit"]["path"] == "api/menu/plugins/mail"
    assert [i["key"] for i in mail["create"]["form"]] == ["preset", "host", "port", "login", "password", "folder", "senders", "concerns"]
    assert next(i for i in mail["create"]["form"] if i["key"] == "password")["type"] == "secret"
    assert old.get("/api/menu/status", headers=GOV).json()["values"]["mailboxes"] == "0"


def test_the_mail_server_is_one_page_with_settings_and_show_password(old):  # noqa: F811
    """Contract 2.7, 2.12 and 2.13: one facts node, no sub-menus; Save is a command whose form is drawn open,
    Show password a command answering under `once`."""
    top = old.get("/api/menu", headers=GOV).json()["children"]
    server = next(n for n in _walk(top) if n["id"] == "plugins/mail-server")
    assert server["kind"] == "facts" and "children" not in server
    settings, show = server["commands"]
    assert (show["id"], show["once"], show["path"]) == ("show", "password", "api/menu/plugins/mail-server/show")
    assert [f["key"] for f in server["fields"]] == ["state", "server", "account", "concerns", "last"]
    assert [(i["key"], i["type"]) for i in settings["form"]] == [
        ("on", "bool"), ("password", "secret"), ("host", "string"), ("concerns", "set")]
    assert settings["path"] == "api/menu/plugins/mail-server/settings" and settings["open"] is True
    assert settings["label"] == {"en": "Save"} and "confirm" not in settings
    assert "mailserver" in old.get("/api/menu/plugins", headers=GOV).json()["values"]


def test_look_now_is_a_command_of_the_plugins_state(old):  # noqa: F811
    r = old.post("/api/menu/plugins/look", headers=GOV, json={})
    assert r.status_code == 200 and "Looked" in r.json()["message"]
    assert "files," in old.get("/api/menu/plugins", headers=GOV).json()["values"]["tree"]
