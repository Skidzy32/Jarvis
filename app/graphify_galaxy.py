#!/usr/bin/env python3
"""
graphify_galaxy.py -- show a Graphify graph.json in the Jarvis galaxy.

Converts Graphify's output (NetworkX node-link JSON: "nodes" + "links",
each node carrying an integer "community") into the shape build.py writes,
`const GRAPH = {nodes: [...], links: [...]}`, so the existing viewer draws
it unchanged: every community becomes a planet (group "categories") and
its members orbit it as stars ("orbit" links), exactly like notes filed
in a category.

Datasets live in graphify-data/<name>/ beside server.py (or in the folder
named by "graphify_data_dir" in config.json), never in notes/:
graph.json (a copy of what Graphify wrote), galaxy.json (converted) and
dataset.json (where it came from, when, and its counts). Jarvis shows one as
a knowledge map (/?map=<name>, viewer/maps.js) through the /graphify/* routes;
your notes, their records and viewer/graph-data.js are never touched.

    python graphify_galaxy.py import path/to/graphify-out/graph.json --name my-code
    python graphify_galaxy.py refresh my-code       # re-read the source after Graphify re-ran
    python graphify_galaxy.py list
    python graphify_galaxy.py path/to/graph.json --out demo/graph-data.js   # one-off file

Python 3, standard library only.
"""
import argparse
import datetime
import json
import os
import re
import sys

EXCERPT_LEN = 700
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "graphify-data")
CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json")


def resolve_data_dir(config_path=CONFIG_PATH):
    """Where map datasets live. Default: graphify-data/ beside server.py.
    An absolute "graphify_data_dir" in config.json moves them to a folder
    outside the program files, so an install or reinstall can't touch them
    (same hand-edit-only convention as notes_dir). Absent, unreadable, not
    absolute or not an existing folder -> the default, silently."""
    try:
        with open(config_path, "r", encoding="utf-8") as f:
            override = (json.load(f).get("graphify_data_dir") or "").strip()
    except (OSError, ValueError, AttributeError):
        override = ""
    return override if override and os.path.isabs(override) and os.path.isdir(override) else DATA_DIR


NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,59}$")
EMPTY_JS = "const GRAPHIFY_GRAPH = {\"nodes\": [], \"links\": []};\nconst GRAPHIFY_DATASET = null;\n"


def _endpoints(link):
    # Older Graphify files keep the true direction in _src/_tgt; those win.
    return (link.get("_src") or link.get("source"), link.get("_tgt") or link.get("target"))


def _title(text):
    if not text or text != text.lower():          # keep "HTTPTransport" as written
        return text
    return text.replace("_", " ").strip().title()


def convert(data):
    gnodes = [n for n in data.get("nodes", []) if n.get("id") is not None]
    glinks = data.get("links", data.get("edges", []))
    known = {n["id"] for n in gnodes}

    pairs = []
    for l in glinks:
        s, t = _endpoints(l)
        if s in known and t in known and s != t:
            pairs.append((s, t, l))

    degree = {n["id"]: 0 for n in gnodes}
    owner = {}                                    # method -> its class, for readable labels
    for s, t, l in pairs:
        degree[s] += 1
        degree[t] += 1
        if l.get("relation") == "method":
            owner[t] = s
    label_of = {n["id"]: n.get("label") or str(n["id"]) for n in gnodes}

    def display(nid):
        lab = label_of[nid]
        if lab.startswith(".") and nid in owner:  # ".__init__()" -> "Timeout.__init__()"
            return label_of[owner[nid]] + lab
        return lab

    # One planet per community, named by Graphify if it named it, else by
    # its most connected member (Graphify's own labels are LLM-free too).
    members = {}
    for n in gnodes:
        if n.get("community") is not None:
            members.setdefault(n["community"], []).append(n)
    planet_names = {}
    for cid, ms in members.items():
        named = next((m.get("community_name") for m in ms if m.get("community_name")), None)
        if not named:
            top = max(ms, key=lambda m: (degree[m["id"]], -len(label_of[m["id"]])))
            named = _title(os.path.splitext(display(top["id"]).strip("."))[0]) or f"Community {cid}"
        planet_names[cid] = named

    nodes, index = [], {}
    for cid in sorted(members, key=lambda c: (-len(members[c]), c)):
        index[("planet", cid)] = len(nodes)
        ms = members[cid]
        files = sorted({os.path.basename(m.get("source_file") or "") for m in ms} - {""})
        nodes.append({
            "id": len(nodes), "label": planet_names[cid], "group": "categories",
            "excerpt": (f"Graphify community {cid}: {len(ms)} members"
                        + (f" from {', '.join(files)}." if files else "."))[:EXCERPT_LEN],
            "graphify": {"community": cid},
        })

    neighbours = {n["id"]: [] for n in gnodes}
    for s, t, l in pairs:
        rel = l.get("relation") or "related"
        neighbours[s].append(f"{rel} {display(t)}")
        neighbours[t].append(f"{display(s)} {rel} it")

    for n in gnodes:
        nid = n["id"]
        index[nid] = len(nodes)
        where = os.path.basename(n.get("source_file") or "")
        loc = (n.get("source_location") or "").lstrip("L")
        bits = [n.get("file_type") or "node"]
        if where:
            bits.append(where + (f", line {loc}" if loc else ""))
        if n.get("community") is not None:
            bits.append(planet_names[n["community"]])
        rels = neighbours[nid]
        excerpt = " · ".join(bits) + "."
        if rels:
            excerpt += f" {len(rels)} connections: " + "; ".join(rels[:8]) + ("…" if len(rels) > 8 else "")
        nodes.append({
            "id": len(nodes), "label": display(nid),
            "group": n.get("file_type") or "graphify",
            "excerpt": excerpt[:EXCERPT_LEN],
            "graphify": {"id": nid, "community": n.get("community"),
                         "source_file": n.get("source_file"), "source_location": n.get("source_location")},
        })

    links, seen = [], set()
    for n in gnodes:                              # members orbit their community's planet
        if n.get("community") is not None:
            links.append({"source": index[("planet", n["community"])], "target": index[n["id"]], "orbit": True})
    for s, t, l in pairs:
        a, b = index[s], index[t]
        pair = tuple(sorted((a, b)))
        if pair in seen:
            continue
        seen.add(pair)
        links.append({"source": a, "target": b, "relation": l.get("relation"),
                      "confidence": l.get("confidence"),
                      "suggested": l.get("confidence") != "EXTRACTED"})
    return {"nodes": nodes, "links": links}


def _counts(graph):
    planets = sum(1 for n in graph["nodes"] if n["group"] == "categories")
    return {"stars": len(graph["nodes"]) - planets, "planets": planets, "links": len(graph["links"])}


# ---------- Datasets (graphify-data/<name>/) ----------

def _dir(name, root):
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise ValueError("A dataset name is lower-case letters, digits, - and _ (up to 60).")
    return os.path.join(root, name)


def _write_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)                         # a reader never sees half a file


def read_manifest(name, root=DATA_DIR):
    with open(os.path.join(_dir(name, root), "dataset.json"), "r", encoding="utf-8") as f:
        return json.load(f)


def import_dataset(source, name, root=DATA_DIR, title=None):
    """Copy Graphify's graph.json into graphify-data/<name>/ and convert it."""
    d = _dir(name, root)
    with open(source, "r", encoding="utf-8") as f:
        raw = json.load(f)
    graph = convert(raw)
    os.makedirs(d, exist_ok=True)
    old = {}
    if os.path.isfile(os.path.join(d, "dataset.json")):
        old = read_manifest(name, root)
    now = datetime.datetime.now().isoformat(timespec="seconds")
    meta = raw.get("graph") if isinstance(raw.get("graph"), dict) else {}
    manifest = {"name": name, "title": title or old.get("title") or _title(name.replace("-", " ")),
                "source": os.path.abspath(source), "imported_at": old.get("imported_at", now),
                "refreshed_at": now, "graphify_version": meta.get("graphify_version"),
                "built_at_commit": raw.get("built_at_commit"), **_counts(graph)}
    _write_json(os.path.join(d, "graph.json"), raw)
    _write_json(os.path.join(d, "galaxy.json"), graph)
    _write_json(os.path.join(d, "dataset.json"), manifest)
    return manifest


def refresh_dataset(name, root=DATA_DIR):
    """Re-read the source Graphify wrote (after you re-ran it); if it has gone,
    re-convert the kept copy."""
    m = read_manifest(name, root)
    if m.get("kind") == "documents":              # a Markdown folder (docs_galaxy.py): re-read it
        import docs_galaxy
        return docs_galaxy.refresh(m, root)
    src = m.get("source")
    if not src or not os.path.isfile(src):
        src = os.path.join(_dir(name, root), "graph.json")
    keep_source = m.get("source")
    m = import_dataset(src, name, root, title=m.get("title"))
    if keep_source and m["source"] != keep_source:   # the source moved away: remember where it was
        m["source"] = keep_source
        _write_json(os.path.join(_dir(name, root), "dataset.json"), m)
    return m


def list_datasets(root=DATA_DIR):
    out = []
    if os.path.isdir(root):
        for name in sorted(os.listdir(root)):
            try:
                out.append(read_manifest(name, root))
            except (OSError, ValueError):
                continue                          # not a dataset folder, or a damaged one
    return out


def galaxy_js(name, root=DATA_DIR):
    """A map's data as a script: `const GRAPHIFY_GRAPH = ...; const GRAPHIFY_DATASET = ...;` (its own
    names, so it loads beside the notes' graph-data.js without touching it).
    No name -> the first dataset; nothing imported -> an empty galaxy."""
    sets = list_datasets(root)
    m = next((s for s in sets if s["name"] == name), None) if name else (sets[0] if sets else None)
    if m is None:
        return EMPTY_JS
    with open(os.path.join(_dir(m["name"], root), "galaxy.json"), "r", encoding="utf-8") as f:
        graph = json.load(f)
    return ("const GRAPHIFY_GRAPH = " + json.dumps(graph, ensure_ascii=False) + ";\n"
            "const GRAPHIFY_DATASET = " + json.dumps(m, ensure_ascii=False) + ";\n")


def sources_js(names, root=DATA_DIR):
    """The read-only sources the one galaxy shows beside your notes, as a
    script: `var GALAXY_EXTRA_SOURCES = [{dataset, graph}, ...];`. `names` is a
    comma-separated list; an empty name means the first dataset; unknown names
    are skipped. Ids stay as imported: the page prefixes them per dataset."""
    sets = list_datasets(root)
    out, seen = [], set()
    for name in (names or "").split(","):
        name = name.strip()
        m = next((s for s in sets if s["name"] == name), None) if name else (sets[0] if sets else None)
        if m is None or m["name"] in seen:
            continue
        seen.add(m["name"])
        with open(os.path.join(_dir(m["name"], root), "galaxy.json"), "r", encoding="utf-8") as f:
            out.append({"dataset": m, "graph": json.load(f)})
    return "var GALAXY_EXTRA_SOURCES = " + json.dumps(out, ensure_ascii=False) + ";\n"

def handle(method, route, query, body, root=DATA_DIR):
    """The /graphify/* routes, for server.py (and the dev launcher).
    Returns (status, content type, bytes). Read-only apart from refresh,
    which only rewrites graphify-data/<name>/."""
    js, js_type = "application/javascript; charset=utf-8", "application/json"
    def j(status, payload):
        return status, js_type, json.dumps(payload, ensure_ascii=False).encode("utf-8")
    try:
        if method == "GET" and route == "/graphify/datasets":
            return j(200, {"ok": True, "datasets": list_datasets(root)})
        if method == "GET" and route == "/graphify/data.js":
            return 200, js, galaxy_js((query.get("name") or [""])[0], root).encode("utf-8")
        if method == "GET" and route == "/graphify/sources.js":
            return 200, js, sources_js((query.get("names") or [""])[0], root).encode("utf-8")
        if method == "POST" and route == "/graphify/refresh":
            return j(200, {"ok": True, "dataset": refresh_dataset((body or {}).get("name"), root)})
    except FileNotFoundError:
        return j(404, {"ok": False, "error": "No such Graphify dataset."})
    except (OSError, ValueError) as e:
        return j(400, {"ok": False, "error": str(e)[:300]})
    return j(404, {"ok": False, "error": "Not found"})


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in ("import", "refresh", "list"):
        ap = argparse.ArgumentParser(prog="graphify_galaxy.py " + argv[0])
        ap.add_argument("--data-dir", default=resolve_data_dir())
        if argv[0] == "import":
            ap.add_argument("graph_json")
            ap.add_argument("--name", required=True)
            ap.add_argument("--title")
        elif argv[0] == "refresh":
            ap.add_argument("name")
        args = ap.parse_args(argv[1:])
        if argv[0] == "list":
            for m in list_datasets(args.data_dir):
                print(f"{m['name']}: {m['title']} -- {m['stars']} stars, {m['planets']} planets, "
                      f"{m['links']} links (refreshed {m['refreshed_at']})")
            return 0
        m = (import_dataset(args.graph_json, args.name, args.data_dir, args.title) if argv[0] == "import"
             else refresh_dataset(args.name, args.data_dir))
        print(f"{m['name']}: {m['stars']} stars, {m['planets']} planets, {m['links']} links -> "
              f"{_dir(m['name'], args.data_dir)}")
        return 0
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("graph_json", help="Graphify's graph.json")
    ap.add_argument("--out", required=True, help="where to write the galaxy data (graph-data.js)")
    args = ap.parse_args(argv)
    with open(args.graph_json, "r", encoding="utf-8") as f:
        graph = convert(json.load(f))
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write("const GRAPH = ")
        f.write(json.dumps(graph, indent=2))
        f.write(";\n")
    c = _counts(graph)
    print(f"{c['stars']} stars, {c['planets']} planets, {c['links']} links -> {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
