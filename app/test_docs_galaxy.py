"""Tests for docs_galaxy.py (a Markdown folder as a read-only galaxy source). Throwaway folders only.
Run: PYTHONUTF8=1 python test_docs_galaxy.py"""
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import docs_galaxy as dg  # noqa: E402
import graphify_galaxy as gg  # noqa: E402

failures = 0


def check(name, ok):
    global failures
    print(("PASS " if ok else "FAIL ") + name)
    failures += 0 if ok else 1


README = """# Example
| Folder | Purpose |
| --- | --- |
| `Plans` | Plans. |
| `Money` | Money. **Sensitive.** |

| File | Sensitivity | Indexing default |
| --- | --- | --- |
| `Plans/Open.md` | Internal | Selectable |
| `Plans/Salary.md` | Private (salary) | Explicit approval |
| `Health/Notes.md` | **Restricted** | Excluded |
"""

with tempfile.TemporaryDirectory() as tmp:
    src = os.path.join(tmp, "src")
    files = {"README.md": README, "Plans/Open.md": "# Open plan\n\nFirst paragraph.\n\nSee Next.md.",
             "Plans/Next.md": "# Next\n\nBody.", "Plans/Open.docx": "binary", "Plans/Salary.md": "# Pay",
             "Money/Budget.md": "# Budget", "Health/Notes.md": "# Health", "Backups/Old.md": "# Old"}
    for rel, text in files.items():
        os.makedirs(os.path.dirname(os.path.join(src, rel)) or src, exist_ok=True)
        with open(os.path.join(src, rel), "w", encoding="utf-8") as f:
            f.write(text)
    before = {rel: os.path.getmtime(os.path.join(src, rel)) for rel in files}

    folders, levels = dg.policy(src)
    check("README: sensitive folder", folders == {"Money"})
    check("README: file levels", levels == {"Plans/Open.md": "Internal", "Plans/Salary.md": "Private", "Health/Notes.md": "Restricted"})
    inc, exc = dg.scan(src)
    rels = [r for _, r in inc]
    check("indexes Markdown only, without Private/Restricted/Sensitive/backups", rels == ["Plans/Next.md", "Plans/Open.md"])
    check("docx skipped", any(r == "Plans/Open.docx" for r, _ in exc))
    check("root README not indexed", "README.md" not in rels)
    inc2, _ = dg.scan(src, include_folders=["Money"], include_files=["Plans/Salary.md"])
    check("opt-in folder and file", {"Money/Budget.md", "Plans/Salary.md"} <= {r for _, r in inc2} and "Health/Notes.md" not in {r for _, r in inc2})

    root = os.path.join(tmp, "data")
    m = dg.import_folder(src, "docs", root, title="Docs")
    with open(os.path.join(root, "docs", "galaxy.json"), encoding="utf-8") as f:
        g = json.load(f)
    planets = [n for n in g["nodes"] if n["group"] == "categories"]
    docs = [n for n in g["nodes"] if n["group"] == "document"]
    check("one system per folder, one star per document", [p["label"] for p in planets] == ["Plans"] and len(docs) == 2)
    check("title from the heading, text kept, file named", any(d["label"] == "Open plan" and "First paragraph" in d["text"] and d["graphify"]["source_file"] == "Plans/Open.md" for d in docs))
    rel_links = [l for l in g["links"] if not l.get("orbit")]
    check("only explicit references link documents", len(rel_links) == 1 and rel_links[0]["relation"] == "references")
    check("manifest", (m["kind"], m["documents"], m["planets"], m["title"]) == ("documents", 2, 1, "Docs"))
    check("served as a source", json.loads(gg.sources_js("docs", root)[len("var GALAXY_EXTRA_SOURCES = "):].rstrip().rstrip(";"))[0]["dataset"]["name"] == "docs")
    with open(os.path.join(src, "Plans", "Third.md"), "w", encoding="utf-8") as f:
        f.write("# Third")
    check("refresh re-reads the folder", gg.refresh_dataset("docs", root)["documents"] == 3)
    check("source documents never written", all(os.path.getmtime(os.path.join(src, r)) == t for r, t in before.items()))

print(f"\n{'ALL PASSED' if not failures else f'{failures} FAILED'}")
sys.exit(1 if failures else 0)
