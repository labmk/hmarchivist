"""The Operations board (docs/user.md, "Operations"): the columns, their rows and the links
between them, in the order the page shows them.

Columns, left to right: Old data (while a migration is open), Kind, Folder with its sub-folder path,
Copied to. A node is named `<column>:<key>`: `o:<old folder>` (and `o:<old folder>/.` for its loose files),
`k:<kind>`, `f:<area id>|<sub>` (a sub path, a template or a real folder below the area), `a:<app>`.
A link is a person's or learned (`tone`); Kind → Apps is a route, stored in the `route` table. A routed kind
with a folder is drawn Folder → Apps (one wire per folder and app, from the routes of the kinds placed
there); only a kind with no folder draws Kind → Apps.

Order: "kind alphabetically sorted and other columns are ordered to have least
crossed mapping connections, near to the source". Each row takes the mean position of what it links
to in the column beside it (the barycentre heuristic); rows with no link follow, alphabetically.
"""
from __future__ import annotations

import sqlite3

from . import layout, migrate, settings, store

LAST = 10 ** 6


def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs) if xs else LAST


def _tree(conn: sqlite3.Connection, area: dict) -> list[dict]:
    """The real folders below an area, nested, each with its loose file count."""
    base = area["path"]
    rows = conn.execute("SELECT path, files FROM folder WHERE substr(path, 1, ?) = ? ORDER BY path",
                        (len(base) + 1, base + "/")).fetchall()
    nodes: dict[str, dict] = {}
    top: list[dict] = []
    for r in rows:
        rel = r["path"][len(base) + 1:]
        if not rel or any(p.startswith(".") for p in rel.split("/")):
            continue
        n = {"id": f"f:{area['id']}|{rel}", "path": r["path"], "name": rel.rsplit("/", 1)[-1], "files": r["files"],
             "kids": []}
        nodes[rel] = n
        parent = rel.rsplit("/", 1)[0] if "/" in rel else ""
        (nodes[parent]["kids"] if parent in nodes else top).append(n)
    for n in nodes.values():
        n["kids"].sort(key=lambda x: x["name"].casefold())
    return sorted(top, key=lambda x: x["name"].casefold())


def build(conn: sqlite3.Connection) -> dict:
    kinds = sorted(settings.KINDS)
    kpos = {k: i for i, k in enumerate(kinds)}
    st = layout.state(conn)
    places = st["places"]
    routes = store.routes(conn)
    links: list[dict] = []

    # Folder: each area, the templates its kinds file by, and the real folders below it.
    areas = []
    for a in st["areas"]:
        if a["missing"]:
            continue
        tree = _tree(conn, a)
        real = set()
        stack = list(tree)
        while stack:
            n = stack.pop()
            real.add(n["id"].split("|", 1)[1])
            stack += n["kids"]
        subs: dict[str, list[str]] = {}
        for k, p in places.items():
            if p["area"] == a["id"]:
                subs.setdefault(p["sub"], []).append(k)
        tpls = sorted((s for s in subs if s and s not in real), key=lambda s: _mean([kpos[k] for k in subs[s]]))
        files = conn.execute("SELECT files FROM folder WHERE path = ?", (a["path"],)).fetchone()
        areas.append({"id": a["id"], "path": a["path"], "name": a["path"].rsplit("/", 1)[-1],
                      "node": f"f:{a['id']}|", "files": files["files"] if files else 0, "kinds": subs.get("", []),
                      "templates": [{"node": f"f:{a['id']}|{s}", "sub": s, "kinds": subs[s]} for s in tpls],
                      "tree": tree, "score": _mean([kpos[k] for ks in subs.values() for k in ks])})
    areas.sort(key=lambda a: (a["score"], a["name"].casefold()))

    # Kind → Folder, and the order of the folder rows for the columns on either side.
    fpos: dict[str, int] = {}
    for a in areas:
        fpos[a["node"]] = len(fpos)
        for t in a["templates"]:
            fpos[t["node"]] = len(fpos)
    for k in kinds:
        p = places.get(k)
        if p and any(a["id"] == p["area"] for a in areas):
            links.append({"from": f"k:{k}", "to": f"f:{p['area']}|{p['sub']}", "tone": p.get("by") or "person"})

    # Kind → Apps: a route, a person's link. A kind filed in a folder reaches its app from the folder
    # ("show binding to an app from the folder, not from the kind"), one wire per
    # folder and app; a kind with no folder keeps its own wire.
    apps: dict[str, list[str]] = {n: [] for n in settings.SUGGEST_APPS}   # offered before any is routed
    for k, app in routes.items():
        apps.setdefault(app, []).append(k)
    # The link's tone is its kind rule's state in HMC (contract 2.5): green once Live, grey when Stopped,
    # dashed amber while Trying or until HMC reports. For: a drawn link looked set while HMC copied nothing.
    # A folder's wire is green only when every kind on it is.
    states = store.route_states(conn)
    tone_of = lambda k: {"live": "person", "stopped": "off"}.get(states.get(k), "trying")
    filed = {l["from"][2:]: l["to"] for l in links if l["from"].startswith("k:")}
    by_folder: dict[tuple[str, str], list[str]] = {}
    for k in kinds:
        if k not in routes:
            continue
        if k in filed:
            by_folder.setdefault((filed[k], routes[k]), []).append(tone_of(k))
        else:
            links.append({"from": f"k:{k}", "to": f"a:{routes[k]}", "tone": tone_of(k)})
    for (folder, app), tones in by_folder.items():
        tone = tones[0] if len(set(tones)) == 1 else "trying"
        links.append({"from": folder, "to": f"a:{app}", "tone": tone})
    to_app: dict[str, list[int]] = {}
    for (folder, app) in by_folder:
        to_app.setdefault(f"a:{app}", []).append(fpos.get(folder, 0))
    # A suggested kind that is not routed to the app is a dashed hint on the app's node, never a link or a
    # route. For: HMC copies only what a person linked; a hint must not look like it.
    app_rows = sorted(({"node": f"a:{n}", "name": n, "kinds": sorted(ks),
                        "hints": [k for k in kinds if n in settings.SUGGEST.get(k, []) and routes.get(k) != n]}
                       for n, ks in apps.items()),
                      key=lambda r: (_mean(to_app.get(r["node"], [])), r["name"]))

    # Old data, while a migration is open: → Kind (its kind) and → Folder (straight copies).
    old = []
    j = migrate.job(conn)
    if st["root"] is not None and not (j and j["state"] in ("finishing", "finished")):
        scale = len(kinds) / max(len(fpos), 1)
        for t in migrate.tops(conn):
            for x in [t] + t["subs"]:
                key = x["top"]
                for sfx, kind, targets in (("", x["kind"], x["targets"]), (migrate.LOOSE, x["loose_kind"],
                                                                         x["loose_targets"])):
                    if kind:
                        links.append({"from": f"o:{key}{sfx}", "to": f"k:{kind}", "tone": "person"})
                    for aid, sub in targets:
                        links.append({"from": f"o:{key}{sfx}", "to": f"f:{aid}|{sub}", "tone": "person"})

            def score(x: dict) -> float:
                pos = [kpos[x["kind"]]] if x["kind"] else []
                pos += [fpos.get(f"f:{aid}|{sub}", fpos.get(f"f:{aid}|", 0)) * scale for aid, sub in x["targets"]]
                return _mean(pos)
            t["subs"].sort(key=lambda s: (score(s), s["name"].casefold()))
            old.append(t | {"score": score(t)})
        old.sort(key=lambda t: (t["score"], t["name"].casefold()))
    return {"kinds": kinds, "places": places, "areas": areas, "apps": app_rows, "old": old, "links": links,
            "root": st["root"], "routes": routes}
