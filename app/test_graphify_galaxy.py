"""Tests for tools/graphify_galaxy.py (Graphify graph.json -> galaxy data).
Synthetic data only; writes only to a throwaway folder."""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import graphify_galaxy as gg  # noqa: E402

failures = 0


def check(name, cond):
    global failures
    print(("PASS " if cond else "FAIL ") + name)
    if not cond:
        failures += 1


# Older shape (_src/_tgt, weight) and newer shape (confidence_score, community_name) mixed.
SAMPLE = {
    "directed": False, "multigraph": False, "graph": {},
    "nodes": [
        {"id": "client", "label": "client.py", "file_type": "code", "source_file": "raw/client.py",
         "source_location": "L1", "community": 0},
        {"id": "client_timeout", "label": "Timeout", "file_type": "code", "source_file": "raw/client.py",
         "source_location": "L16", "community": 0},
        {"id": "client_timeout_init", "label": ".__init__()", "file_type": "code",
         "source_file": "raw/client.py", "source_location": "L17", "community": 0},
        {"id": "models_request", "label": "Request", "file_type": "code", "source_file": "raw/models.py",
         "source_location": "L5", "community": 1, "community_name": "HTTP models"},
        {"id": "exception", "label": "Exception", "source_file": "", "source_location": "", "community": None},
    ],
    "links": [
        {"source": "client", "target": "client_timeout", "relation": "contains", "confidence": "EXTRACTED"},
        {"source": "client_timeout_init", "target": "client_timeout", "_src": "client_timeout",
         "_tgt": "client_timeout_init", "relation": "method", "confidence": "EXTRACTED", "weight": 1.0},
        {"source": "client_timeout", "target": "models_request", "relation": "uses", "confidence": "INFERRED",
         "confidence_score": 0.85},
        {"source": "models_request", "target": "client_timeout", "relation": "uses", "confidence": "INFERRED"},
        {"source": "models_request", "target": "exception", "relation": "inherits", "confidence": "EXTRACTED"},
        {"source": "ghost", "target": "client", "relation": "calls", "confidence": "EXTRACTED"},
    ],
}

g = gg.convert(SAMPLE)
nodes, links = g["nodes"], g["links"]
check("ids are 0..n-1 array positions", [n["id"] for n in nodes] == list(range(len(nodes))))
planets = [n for n in nodes if n["group"] == "categories"]
check("one planet per community (null community has none)", len(planets) == 2)
check("largest community first", planets[0]["graphify"]["community"] == 0)
check("Graphify's community_name is used", any(p["label"] == "HTTP models" for p in planets))
check("unnamed community named by its most connected member", planets[0]["label"] == "Timeout")
labels = {n["label"] for n in nodes}
check("method labelled with its class via _src/_tgt", "Timeout.__init__()" in labels)
check("stars carry no note path", all("path" not in n for n in nodes))
by_label = {n["label"]: n["id"] for n in nodes}
orbits = [l for l in links if l.get("orbit")]
check("every community member orbits its planet", len(orbits) == 4)
check("unattached node does not orbit", not any(l["target"] == by_label["Exception"] for l in orbits))
rel = [l for l in links if not l.get("orbit")]
check("dangling link dropped, duplicate pair merged", len(rel) == 4)
check("all link ends are valid ids", all(0 <= l["source"] < len(nodes) and 0 <= l["target"] < len(nodes) for l in links))
uses = next(l for l in rel if l["relation"] == "uses")
check("INFERRED link marked suggested", uses["suggested"] is True)
check("excerpt names file and line", "client.py, line 16" in next(n for n in nodes if n["label"] == "Timeout" and n["group"] != "categories")["excerpt"])
check("empty input gives an empty galaxy", gg.convert({"nodes": [], "links": []}) == {"nodes": [], "links": []})

with tempfile.TemporaryDirectory() as tmp:
    src = os.path.join(tmp, "graph.json")
    out = os.path.join(tmp, "out", "graph-data.js")
    with open(src, "w", encoding="utf-8") as f:
        json.dump(SAMPLE, f)
    gg.main([src, "--out", out])
    with open(out, encoding="utf-8") as f:
        text = f.read()
    check("writes `const GRAPH = {...};`", text.startswith("const GRAPH = ") and text.rstrip().endswith(";"))
    check("output parses back", json.loads(text[len("const GRAPH = "):].rstrip().rstrip(";")) == g)

    # Datasets: import, list, the page's script, refresh, and the routes.
    root = os.path.join(tmp, "graphify-data")
    m = gg.import_dataset(src, "demo-set", root, title="Demo set")
    check("import writes the three files", sorted(os.listdir(os.path.join(root, "demo-set"))) == ["dataset.json", "galaxy.json", "graph.json"])
    check("manifest counts", (m["stars"], m["planets"], m["title"]) == (5, 2, "Demo set"))
    check("list finds it", [d["name"] for d in gg.list_datasets(root)] == ["demo-set"])
    js = gg.galaxy_js("", root)
    check("data.js defines GRAPHIFY_GRAPH and GRAPHIFY_DATASET (never GRAPH)",
          js.startswith("const GRAPHIFY_GRAPH = {") and "const GRAPHIFY_DATASET = {" in js and "const GRAPH " not in js)
    check("unknown dataset gives the empty galaxy", gg.galaxy_js("nope", root) == gg.EMPTY_JS)
    check("no datasets gives the empty galaxy", gg.galaxy_js("", os.path.join(tmp, "none")) == gg.EMPTY_JS)
    first = m["imported_at"]
    SAMPLE["nodes"].append({"id": "extra", "label": "Extra", "file_type": "code", "community": 1})
    with open(src, "w", encoding="utf-8") as f:
        json.dump(SAMPLE, f)
    m2 = gg.refresh_dataset("demo-set", root)
    check("refresh re-reads the source and keeps title/imported_at", (m2["stars"], m2["title"], m2["imported_at"]) == (6, "Demo set", first))
    os.remove(src)
    m3 = gg.refresh_dataset("demo-set", root)
    check("refresh with the source gone uses the kept copy, remembers the source", m3["stars"] == 6 and m3["source"] == os.path.abspath(src))
    for bad in ("../x", "A", "", "a/b", None):
        try:
            gg.import_dataset(os.path.join(root, "demo-set", "graph.json"), bad, root)
            ok = False
        except ValueError:
            ok = True
        check(f"bad name refused: {bad!r}", ok)
    st, ct, body = gg.handle("GET", "/graphify/datasets", {}, None, root)
    check("GET /graphify/datasets", st == 200 and json.loads(body)["datasets"][0]["name"] == "demo-set")
    st, ct, body = gg.handle("GET", "/graphify/data.js", {"name": ["demo-set"]}, None, root)
    check("GET /graphify/data.js is javascript", st == 200 and ct.startswith("application/javascript"))
    st, ct, body = gg.handle("POST", "/graphify/refresh", {}, {"name": "nope"}, root)
    check("refresh of a missing dataset is a 404", st == 404)
    st, ct, body = gg.handle("POST", "/graphify/refresh", {}, {"name": "../../notes"}, root)
    check("refresh with a path-like name is refused", st == 400)
    check("unknown route 404", gg.handle("GET", "/graphify/x", {}, None, root)[0] == 404)
    # Several read-only sources for the one galaxy.
    gg.import_dataset(os.path.join(root, "demo-set", "graph.json"), "second", root)
    def extra(names):
        t = gg.sources_js(names, root)
        check("sources.js is one var (never GRAPH)", t.startswith("var GALAXY_EXTRA_SOURCES = [") and "const GRAPH " not in t)
        return json.loads(t[len("var GALAXY_EXTRA_SOURCES = "):].rstrip().rstrip(";"))
    check("sources.js: two named sources, in order", [x["dataset"]["name"] for x in extra("second,demo-set")] == ["second", "demo-set"])
    check("sources.js: unknown and repeated names skipped", [x["dataset"]["name"] for x in extra("nope,second,second")] == ["second"])
    check("sources.js: empty name is the first dataset", [x["dataset"]["name"] for x in extra("")] == ["demo-set"])
    check("sources.js: carries each graph", all(x["graph"]["nodes"] for x in extra("demo-set,second")))
    check("sources.js: path-like names never read", extra("../../notes") == [])
    st, ct, body = gg.handle("GET", "/graphify/sources.js", {"names": ["demo-set"]}, None, root)
    check("GET /graphify/sources.js is javascript", st == 200 and ct.startswith("application/javascript"))

with tempfile.TemporaryDirectory() as tmp:
    cfg = os.path.join(tmp, "config.json")
    check("no config -> default data dir", gg.resolve_data_dir(cfg) == gg.DATA_DIR)

    def with_cfg(value):
        with open(cfg, "w", encoding="utf-8") as f:
            json.dump({"graphify_data_dir": value}, f)
        return gg.resolve_data_dir(cfg)
    check("existing absolute folder is used", with_cfg(tmp) == tmp)
    check("missing folder -> default", with_cfg(os.path.join(tmp, "nope")) == gg.DATA_DIR)
    check("relative path -> default", with_cfg("graphify-data") == gg.DATA_DIR)
    check("blank -> default", with_cfg("  ") == gg.DATA_DIR)
    with open(cfg, "w", encoding="utf-8") as f:
        f.write("{not json")
    check("broken config -> default", gg.resolve_data_dir(cfg) == gg.DATA_DIR)

print(f"\n{'ALL PASSED' if not failures else f'{failures} FAILED'}")
sys.exit(1 if failures else 0)
