"""Tests for documents.py (the assistant's read-only access to imported documents).
Synthetic documents in throwaway folders only. Run: PYTHONUTF8=1 python test_documents.py"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import docs_galaxy as dg  # noqa: E402
import documents as dc  # noqa: E402

failures = 0


def check(name, ok):
    global failures
    print(("PASS " if ok else "FAIL ") + name)
    failures += 0 if ok else 1


FILES = {
    "README.md": "# Sample\n| Folder | Purpose |\n| --- | --- |\n| `Money` | Money. **Sensitive.** |\n",
    "Master Objectives/Master Objectives.md": "# Master Objectives\n\n## Health\nRun a half marathon by June.\n\n## Career\nBecome a team lead.",
    "Master Objectives/Objective Snapshot - 2025-01-01.md": "# Objective Snapshot\n\nIn January the goal was to learn Italian.",
    "Current Actions/Current Actions.md": "# Current Actions\n\n1. Book the dentist.\n2. Renew the passport.",
    "Progress and Achievements/Progress and Achievements.md": "# Progress\n\nPassed the first-aid course in March.",
    "Money/Budget.md": "# Budget\n\nSecret numbers.",
}

with tempfile.TemporaryDirectory() as tmp:
    src, data = os.path.join(tmp, "src"), os.path.join(tmp, "data")
    for rel, text in FILES.items():
        os.makedirs(os.path.dirname(os.path.join(src, rel)), exist_ok=True)
        with open(os.path.join(src, rel), "w", encoding="utf-8") as f:
            f.write(text)
    dg.import_folder(src, "sample-life", data, title="Sample Life")

    h = dc.search("What are my current objectives?", data)
    check("objectives question goes to the objectives folder", h and all(x["folder"] == "Master Objectives" for x in h))
    check("current document before the historical snapshot", h[0]["status"] == "current" and h[-1]["status"] == "historical")
    check("dated snapshot is historical", any(x["status"] == "historical" and "2025-01-01" in x["note"] for x in h))
    a = dc.search("What actions are outstanding?", data)
    check("actions question finds the action list", a and a[0]["title"] == "Current Actions" and "passport" in a[0]["text"])
    w = dc.search("What have I achieved?", data)
    check("achievements question finds progress", w and w[0]["folder"] == "Progress and Achievements")
    k = dc.search("dentist", data)
    check("plain keyword search", k and "dentist" in k[0]["text"])
    check("sensitive folder never indexed, never found", not dc.search("secret numbers budget", data))
    check("small talk finds nothing", dc.search("hello there", data) == [])

    check("default: local model only", dc.may_send({}, "sample-life", "local") and not dc.may_send({}, "sample-life", "cloud"))
    cfg = lambda v: {"document_sources": {"sample-life": {"send_to": v}}}
    check("cloud: both", dc.may_send(cfg("cloud"), "sample-life", "cloud") and dc.may_send(cfg("cloud"), "sample-life", "local"))
    check("none: neither", not dc.may_send(cfg("none"), "sample-life", "local") and not dc.may_send(cfg("none"), "sample-life", "cloud"))
    check("unclear setting fails closed", not dc.may_send(cfg("yes please"), "sample-life", "local"))

    blk, sent, held = dc.for_model("What are my objectives?", {}, data, "cloud")
    check("cloud by default: nothing sent, passages held", blk == "" and not sent and held)
    blk, sent, held = dc.for_model("What are my objectives?", {}, data, "local")
    check("local by default: block built", sent and not held and "CURRENT working document" in blk and "HISTORICAL snapshot" in blk)
    check("block names its files", "Master Objectives/Master Objectives.md" in blk)
    q = dc.quoted_answer(sent, "test")
    check("quoted answer cites its sources", "Sources: " in q and "Master Objectives.md" in q and "half marathon" in q)
    check("a missing data folder is no documents", dc.for_model("objectives", {}, os.path.join(tmp, "none"), "local") == ("", [], []))

    # End to end through the assistant's own local chat turn, with a stand-in model.
    import server  # noqa: E402
    notes = os.path.join(tmp, "notes")
    os.makedirs(notes)
    server.NOTES_DIR, server.GRAPHIFY_DIR = notes, data
    server.load_graph = lambda: {"nodes": [], "links": []}
    seen = []

    def stub(cfg, messages, **kw):
        seen.append("\n".join(m["content"] for m in messages))
        return {"answer": "Your current objectives are a half marathon and becoming a team lead.", "model": "stub"}
    for setting, expect_sent in (({}, True), ({"document_sources": {"sample-life": {"send_to": "none"}}}, False)):
        server.load_config = lambda s=setting: s
        seen.clear()
        out = server.chat_local("What are my current objectives?", chat_fn=stub)
        if expect_sent:
            check("local chat: the model reads the documents", seen and "half marathon" in seen[0] and "HISTORICAL snapshot" in seen[0])
            check("local chat: the answer names its sources", "Sources: " in out["answer"] and out["sources"][0]["file"].startswith("Master Objectives/"))
        else:
            check("send_to none: no model call, Jarvis quotes the documents", not seen and out["provider"] == "documents"
                  and "half marathon" in out["answer"] and "Sources: " in out["answer"])

print(f"\n{'ALL PASSED' if not failures else f'{failures} FAILED'}")
sys.exit(1 if failures else 0)
