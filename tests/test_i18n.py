"""The string tables stay honest (hmkit blocks/i18n.md): every language has every key, invents none, keeps
the placeholders and names itself; every key the code asks for exists, with the placeholders it fills; the
page follows `Accept-Language` and says it varies."""
import ast
import json
import re
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from conftest import ROOT, auth

DIR = ROOT / "hmarchivist" / "i18n"
FILES = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in DIR.glob("*.json")}
EN = FILES["en"]["strings"]
FIELD = re.compile(r"\{(\w+)\}")
SOURCES = sorted((ROOT / "hmarchivist").glob("*.py"))
# The words the page shows for a stored value are keyed by prefix + the value; the sets are checked below.
# `js.` is asked for by app.js, not by Python: it is checked against that file below.
BY_VALUE = ("month.", "flash.selection_", "widget.", "via.", "state.", "filedby.", "hist.", "actor.", "help.", "err.mail_", "js.")


def test_no_gaps_no_orphans_same_placeholders_and_each_file_names_itself():
    assert set(FILES) == {"en", "de", "ru"}   # English, German and Russian are what we ship
    for code, data in FILES.items():
        assert data["_meta"]["code"] == code and data["_meta"]["label"].strip()
        s = data["strings"]
        assert set(s) == set(EN), (code, set(EN) ^ set(s))
        for k, v in s.items():
            assert v.strip(), (code, k)
            assert set(FIELD.findall(v)) == set(FIELD.findall(EN[k])), (code, k)


def _calls():
    """Every catalogue lookup in the sources: (file, key, keyword names), from `t("k", a=1)` and from the
    refusals raised as `errors.X(key="k", a=1)`. A `**kw` call is skipped: it names no fixed set."""
    for path in SOURCES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or any(k.arg is None for k in node.keywords):
                continue
            f = node.func
            if isinstance(f, ast.Name) and f.id == "t" and node.args:
                arg, kws = node.args[0], {k.arg for k in node.keywords}
            elif isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "errors":
                arg = next((k.value for k in node.keywords if k.arg == "key"), None)
                kws = {k.arg for k in node.keywords if k.arg != "key"}
            else:
                continue
            for c in ([arg.body, arg.orelse] if isinstance(arg, ast.IfExp) else [arg]):
                if isinstance(c, ast.Constant) and isinstance(c.value, str):
                    yield path.name, c.value, kws


def test_every_key_the_code_asks_for_exists_and_is_given_its_placeholders():
    seen = set()
    for name, key, kws in _calls():
        if key.endswith("."):   # a prefix, completed by a stored value (checked below)
            continue
        assert key in EN, (name, key)
        assert kws == set(FIELD.findall(EN[key])), (name, key, kws)
        seen.add(key)
    assert len(seen) > 150
    # a key nothing asks for is dead weight in three files; the keys built from a value are checked below
    assert {k for k in EN if not k.startswith(BY_VALUE)} - seen == set(), "unused"


def test_the_keys_built_from_a_stored_value_exist():
    from hmarchivist import mail, web
    for prefix, values in (("via.", web.VIA), ("state.", web.STATES), ("filedby.", web.FILED_BY),
                           ("hist.", [h.replace(" ", "_") for h in web.HISTORY]), ("actor.", web.ACTORS)):
        assert {prefix + v for v in values} <= set(EN), prefix
    assert {"widget.to_check", "widget.recent"} <= set(EN)   # titles, read per language by widgets.py
    assert {"help." + k for k in ("lead", "upload", "channels", "board", "teach", "settings")} <= set(EN)
    assert {f"err.mail_{k}" for k in mail.NOT_SUPPORTED} <= set(EN)


def test_the_api_keeps_its_english_and_the_page_says_it_in_the_readers_language():
    """A refusal raised with a key is English as text (the JSON API answers it as before) and is said again
    by `errors.say` in the language of the page."""
    from hmarchivist import errors, i18n
    x = errors.Invalid(key="err.mail_max", n=20)
    assert str(x) == "at most 20 mailboxes" and errors.say(x, i18n.translator("de")) == "höchstens 20 Postfächer"
    nested = errors.Invalid(key="err.named_why", name="tax", why=errors.Invalid(key="err.sub_depth"))
    assert str(nested) == "tax: at most three folders below the area"
    assert errors.say(nested, i18n.translator("ru")).startswith("tax: не более трёх")
    assert errors.say(errors.Invalid("plain"), i18n.translator("de")) == "plain"   # a raise site without a key


def page(client, path, lang, who="anna"):
    return client.get(path, headers={**auth(who), "Accept-Language": lang})


def test_the_page_follows_accept_language_and_says_it_varies(client):
    for path in ("/", "/account", "/about"):
        de = page(client, path, "de-DE,de;q=0.9")
        assert '<html lang="de">' in de.text and "Abmelden" in de.text and "Sign out" not in de.text, path
        ru = page(client, path, "ru-RU,ru;q=0.9,en;q=0.5")
        assert '<html lang="ru">' in ru.text and "Выйти" in ru.text, path
        fr = page(client, path, "fr-FR,fr;q=0.9")
        assert '<html lang="en">' in fr.text and "Sign out" in fr.text, path
        none = client.get(path, headers=auth("anna"))
        assert '<html lang="en">' in none.text and "Sign out" in none.text, path
        for r in (de, ru, fr, none):
            assert "accept-language" in r.headers["vary"].lower(), path
    assert "Ordner" in page(client, "/", "de").text and "Операции" in page(client, "/", "ru").text
    # a language later in the header is used when the first is not shipped
    assert '<html lang="de">' in page(client, "/about", "fr;q=0.9,de;q=0.8").text


def test_an_admins_extras_are_translated_too(client):
    """The HMC link (a sentence that moves its link with the language) and App settings."""
    home = page(client, "/ops", "de", "boss").text
    assert "App-Einstellungen" in home and 'href="/_hmc/registry/hmarchivist">HMC › Apps' in home
    assert "Struktur, Umzug und Ablage-Einstellungen findest du unter <a" in home
    acc = page(client, "/account", "de", "boss").text
    assert "Eingänge" in acc and "Apps, HMArchive, Plugins" in acc


def test_the_installed_mode_words_travel_with_the_page(client):
    """app.js writes the About mode again when installed; it reads the page's words, not its own English."""
    r = page(client, "/about", "de")
    assert 'data-browser="Im Browser" data-installed="Auf dem Home-Bildschirm installiert"' in r.text


def test_every_word_app_js_asks_for_exists_with_its_placeholders_and_none_is_unused():
    """app.js has no English of its own: w("js.key", {name: ...}) reads the page's words. A key it asks for
    that en.json lacks would show as the key itself on a button; one nobody asks for is dead weight."""
    src = (ROOT / "hmarchivist" / "static" / "app.js").read_text(encoding="utf-8")
    calls = re.findall(r"\bw\('(js\.\w+)'(?:, \{([^}]*)\})?\)", src)
    assert len(calls) == len(re.findall(r"\bw\(", src))   # every call names its key as a literal
    for key, given in calls:
        assert key in EN, key
        assert set(re.findall(r"(\w+):", given)) == set(FIELD.findall(EN[key])), key
    assert {k for k in EN if k.startswith("js.")} == {k for k, _ in calls}


def test_the_words_app_js_shows_travel_with_the_page_in_its_language(client):
    def words(lang):
        m = re.search(r'<script type="application/json" id="hm-words">(.*?)</script>', page(client, "/", lang).text, re.S)
        return json.loads(m.group(1))
    de, ru, en = words("de"), words("ru"), words("fr")
    assert de["js.cancel"] == "Abbrechen" and de["js.merge_into"] == "In {name} zusammenführen"
    assert ru["js.cancel"] == "Отмена" and en["js.cancel"] == "Cancel"
    assert set(de) == set(ru) == set(en) == {k for k in EN if k.startswith("js.")}
    assert "<" not in json.dumps(de).replace("\\u003c", "")   # nothing in it can close the element


def test_a_refusal_is_said_in_the_readers_language(client):
    form = {"Content-Type": "application/x-www-form-urlencoded", "Origin": "http://testserver"}
    for lang, want in (("de", "Absender und ein Ordner"), ("ru", "нужны отправитель и папка"),
                       ("fr", "a counterparty and a folder are needed")):
        r = client.post("/rules", content="counterparty=&folder=", follow_redirects=False,
                        headers={**auth("anna"), **form, "Accept-Language": lang})
        assert r.status_code == 303 and want in parse_qs(urlparse(r.headers["location"]).query)["msg"][0], lang


def test_the_signed_out_page_follows_accept_language_too(client):
    r = client.post("/rules", content="x=1", headers={"Accept-Language": "de", "Accept": "text/html",
                                                      "Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 401 and '<html lang="de">' in r.text and "Erneut anmelden" in r.text
    assert "accept-language" in r.headers["vary"].lower()
