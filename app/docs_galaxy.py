#!/usr/bin/env python3
"""
docs_galaxy.py -- a folder of Markdown documents as a read-only galaxy source
.

    python docs_galaxy.py import "<folder>" --name my-docs --title "My documents"
    python docs_galaxy.py import <folder> --name my-docs --include-folder Projects --include-file "Health/Routine.md"
    python docs_galaxy.py preview <folder>          # what would be indexed, and why the rest isn't

Each top-level folder is a system; each Markdown document in it a star, with
its text readable (read-only) in the galaxy. Links are only the explicit ones:
a document that links to or names another included document's file.
Only .md is read (Word/PDF copies are never indexed twice). The source
folder's README.md sets the rules: a folder marked **Sensitive** in its folder
table, and any file it lists as Private or Restricted, is left out unless
opted in with --include-folder / --include-file (a separate authorisation);
backups are never indexed. Nothing is sent anywhere, nothing in the source
folder is written. The dataset goes to the galaxy's data folder
(graphify_data_dir), beside the Graphify maps, outside git.

Python 3, standard library only.
"""
import argparse
import datetime
import json
import os
import re
import sys

import graphify_galaxy as gg

TEXT_LEN = 60000          # a document's text kept for reading in the galaxy
SKIP_DIRS = {"backup", "backups", ".git", ".obsidian"}


def _rows(readme):
    """Markdown table rows of the README: lists of cell strings."""
    for line in readme.splitlines():
        line = line.strip()
        if line.startswith("|") and line.endswith("|") and not re.match(r"^\|\s*-", line):
            yield [c.strip() for c in line.strip("|").split("|")]


def policy(root):
    """(sensitive folders, {relative file: level}) from the source's README."""
    path = os.path.join(root, "README.md")
    try:
        with open(path, "r", encoding="utf-8") as f:
            readme = f.read()
    except OSError:
        return set(), {}
    folders, files = set(), {}
    for cells in _rows(readme):
        first = cells[0].strip("`").strip()
        rest = " ".join(cells[1:])
        if "/" not in first and "**sensitive" in rest.lower():
            folders.add(first)
        m = re.match(r"^(Internal|Private|Restricted)\b", re.sub(r"[*_]", "", cells[1]).strip()) if len(cells) > 1 else None
        if "/" in first and m:
            files[first] = m.group(1)
    return folders, files


def scan(root, include_folders=(), include_files=()):
    """(included [(folder, rel path)], excluded [(rel path, reason)])."""
    sensitive, levels = policy(root)
    inc_f, inc_x = set(include_folders), set(p.replace("\\", "/") for p in include_files)
    included, excluded = [], []
    for folder in sorted(os.listdir(root)):
        fdir = os.path.join(root, folder)
        if not os.path.isdir(fdir) or folder.lower() in SKIP_DIRS or folder.startswith("."):
            continue
        for dirpath, dirs, names in os.walk(fdir):
            dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP_DIRS and not d.startswith("."))
            for name in sorted(names):
                rel = os.path.relpath(os.path.join(dirpath, name), root).replace("\\", "/")
                if not name.lower().endswith(".md"):
                    excluded.append((rel, "not Markdown (the .md version, if any, is used)"))
                elif rel in inc_x:
                    included.append((folder, rel))
                elif levels.get(rel) in ("Private", "Restricted"):
                    excluded.append((rel, f"{levels[rel]} in README"))
                elif folder in sensitive and folder not in inc_f:
                    excluded.append((rel, "Sensitive folder in README"))
                else:
                    included.append((folder, rel))
    return included, excluded


def _title(text, rel):
    m = re.search(r"^#\s+(.+)$", text, re.M)
    return (m.group(1).strip() if m else os.path.splitext(os.path.basename(rel))[0])[:120]


def _excerpt(text):
    for para in re.split(r"\n\s*\n", text):
        p = para.strip()
        if p and not p.startswith(("#", "|", "---")):
            return re.sub(r"\s+", " ", p)[:gg.EXCERPT_LEN]
    return ""


def convert(root, included):
    """The galaxy graph: a planet per folder, a star per document, orbit links,
    and explicit references between documents."""
    nodes, links, star = [], [], {}
    folders = sorted({f for f, _ in included}, key=lambda f: (-sum(1 for g, _ in included if g == f), f))
    planet = {}
    for f in folders:
        n = sum(1 for g, _ in included if g == f)
        planet[f] = len(nodes)
        nodes.append({"id": len(nodes), "label": f, "group": "categories",
                      "excerpt": f"{n} document{'s' if n != 1 else ''} in {f}."})
    texts = {}
    for f, rel in included:
        with open(os.path.join(root, rel), "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        texts[rel] = text
        star[rel] = len(nodes)
        nodes.append({"id": len(nodes), "label": _title(text, rel), "group": "document",
                      "excerpt": _excerpt(text), "text": text[:TEXT_LEN],
                      "graphify": {"source_file": rel}})
        links.append({"source": star[rel], "target": planet[f], "orbit": True})
    seen = set()
    for rel, text in texts.items():
        for other in texts:
            if other == rel:
                continue
            base = os.path.basename(other)
            if base in text or base.replace(" ", "%20") in text:
                pair = tuple(sorted((star[rel], star[other])))
                if pair not in seen:
                    seen.add(pair)
                    links.append({"source": pair[0], "target": pair[1], "relation": "references"})
    return {"nodes": nodes, "links": links}


def import_folder(source, name, root=gg.DATA_DIR, title=None, include_folders=(), include_files=()):
    d = gg._dir(name, root)
    source = os.path.abspath(source)
    included, excluded = scan(source, include_folders, include_files)
    graph = convert(source, included)
    os.makedirs(d, exist_ok=True)
    old = {}
    if os.path.isfile(os.path.join(d, "dataset.json")):
        old = gg.read_manifest(name, root)
    now = datetime.datetime.now().isoformat(timespec="seconds")
    manifest = {"name": name, "title": title or old.get("title") or gg._title(name.replace("-", " ")),
                "kind": "documents", "source": source, "imported_at": old.get("imported_at", now), "refreshed_at": now,
                "include_folders": sorted(include_folders), "include_files": sorted(include_files),
                "documents": len(included), "excluded": len(excluded), **gg._counts(graph)}
    gg._write_json(os.path.join(d, "galaxy.json"), graph)
    gg._write_json(os.path.join(d, "dataset.json"), manifest)
    return manifest


def refresh(manifest, root=gg.DATA_DIR):
    return import_folder(manifest["source"], manifest["name"], root, manifest.get("title"),
                         manifest.get("include_folders") or (), manifest.get("include_files") or ())


def main(argv=None):
    ap = argparse.ArgumentParser(description="A Markdown folder as a read-only galaxy source.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for c in ("import", "preview"):
        p = sub.add_parser(c)
        p.add_argument("folder")
        p.add_argument("--include-folder", action="append", default=[])
        p.add_argument("--include-file", action="append", default=[])
        if c == "import":
            p.add_argument("--name", required=True)
            p.add_argument("--title")
            p.add_argument("--data-dir", default=None, help="default: graphify_data_dir from config.json")
    a = ap.parse_args(argv)
    if a.cmd == "preview":
        inc, exc = scan(a.folder, a.include_folder, a.include_file)
        for f, rel in inc:
            print("  index ", rel)
        for rel, why in exc:
            print("  skip  ", rel, "--", why)
        print(f"{len(inc)} to index, {len(exc)} left out")
        return 0
    m = import_folder(a.folder, a.name, a.data_dir or gg.resolve_data_dir(), a.title, a.include_folder, a.include_file)
    print(f"{m['name']}: {m['documents']} documents in {m['planets']} systems ({m['excluded']} left out)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
