"""
Tests for Jarvis 5.2.0: the Skill Registry.
Throwaway folders; your real notes are never touched.
Run: python3 test_skills.py
"""
import json
import os
import tempfile

import activity
import maintenance
import records
import reviews
import skills
from testkit import make_notes, rec_for

PASS = FAIL = 0


def check(label, ok):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if ok else (PASS, FAIL + 1)
    print(f"  [{'OK' if ok else 'FAIL'}]{'   ' if ok else ' '}{label}")


EXPECTED_IDS = {
    "capture", "process_capture", "sort_memory", "link_knowledge",
    "morning_review", "evening_review", "weekly_review", "forgotten_things",
    "knowledge_maintenance", "decision_insight", "interpret_insight",
    "prepare_for_meeting", "process_email", "search_sources",
}

print("\nTest 1: registry discovery and stable ids")
all_skills = skills.list_skills()
check("14 skills registered (5.4.2 adds interpret_insight, 5.6.1 search_sources)", len(all_skills) == 14)
check("ids match the canonical list", {s.id for s in all_skills} == EXPECTED_IDS)
check("list_skills() is sorted by id", [s.id for s in all_skills] == sorted(EXPECTED_IDS))
check("same ids on a second call (stable)", {s.id for s in skills.list_skills()} == EXPECTED_IDS)

print("\nTest 2: metadata retrieval")
cap = skills.get("capture")
check("get() returns the Skill", cap is not None and cap.id == "capture")
check("metadata has a name and description", bool(cap.name) and bool(cap.description))
check("tools names the real function it delegates to", cap.tools == ("capture.save_file",))
check("unknown id returns None", skills.get("no_such_skill") is None)

print("\nTest 3: implemented vs. declared-but-unimplemented status")
check("capture is implemented", skills.get("capture").status == skills.IMPLEMENTED)
check("knowledge_maintenance is implemented", skills.get("knowledge_maintenance").status == skills.IMPLEMENTED)
check("prepare_for_meeting is declared, not implemented", skills.get("prepare_for_meeting").status == skills.NOT_IMPLEMENTED)
check("process_email is declared, not implemented", skills.get("process_email").status == skills.NOT_IMPLEMENTED)
check("declared skills carry no fn", skills.get("prepare_for_meeting").fn is None
      and skills.get("process_email").fn is None)
implemented_ids = {s.id for s in all_skills if s.status == skills.IMPLEMENTED}
check("exactly the 12 real capabilities are implemented", implemented_ids == EXPECTED_IDS - {"prepare_for_meeting", "process_email"})
check("decision_insight is implemented", skills.get("decision_insight").status == skills.IMPLEMENTED)
check("interpret_insight is implemented", skills.get("interpret_insight").status == skills.IMPLEMENTED)

print("\nTest 4: unknown and unimplemented invocation is rejected deterministically")
r = skills.invoke("no_such_skill")
check("unknown skill -> ok False, status unknown_skill", r["ok"] is False and r["status"] == "unknown_skill")
r = skills.invoke("prepare_for_meeting")
check("declared skill -> ok False, status not_implemented, no fabricated result", r["ok"] is False
      and r["status"] == "not_implemented" and "result" not in r)
r = skills.invoke("process_email")
check("process_email likewise refuses to run", r["ok"] is False and r["status"] == "not_implemented")

N = tempfile.mkdtemp(prefix="jarvis-skills-")
texts = ["Fix the garden gate", "Learn to bake sourdough", "Iceland trip in March", "Packing list"]
paths = make_notes(N, texts)

print("\nTest 5: successful headless invocation delegates to the existing implementation")
direct = maintenance.report(N)
r = skills.invoke("knowledge_maintenance", notes_dir=N)
check("invoke() succeeds", r["ok"] is True and r["status"] == "ok")
check("result matches calling maintenance.report() directly (no duplicated logic)", r["result"] == direct)
check("result envelope has the required keys", {"skill_id", "status", "ok", "result", "duration_ms"} <= set(r.keys()))
check("duration_ms is a non-negative number", isinstance(r["duration_ms"], (int, float)) and r["duration_ms"] >= 0)

print("\nTest 6: review skills delegate to reviews.build with the right kind")
for skill_id, kind in (("morning_review", "morning"), ("evening_review", "evening"),
                       ("weekly_review", "weekly"), ("forgotten_things", "forgotten")):
    direct = reviews.build(kind, N)
    r = skills.invoke(skill_id, notes_dir=N)
    check(f"{skill_id} matches reviews.build({kind!r}, ...)", r["ok"] and r["result"] == direct)

print("\nTest 7: link_knowledge composes links.understand + links.apply, same as the /link route")
r = skills.invoke("link_knowledge", text="iceland and packing list", notes_dir=N)
check("invoke() succeeds", r["ok"] is True)
check("both Iceland notes are now linked to each other", r["result"]["ok"] is True and len(r["result"]["notes"]) == 2)
a, b = r["result"]["notes"]
recs, _ = records.load_all(N)
check("records confirm the link both ways", any(l["target_id"] == b["id"] for l in recs[a["id"]].get("links", []))
      and any(l["target_id"] == a["id"] for l in recs[b["id"]].get("links", [])))

print("\nTest 8: sort_memory delegates a single-note decision")
target = rec_for(N, paths[0])
r = skills.invoke("sort_memory", record_id=target["id"], action="inbox", notes_dir=N)
check("invoke() succeeds", r["ok"] is True)
check("the note really moved back to the inbox", r["result"]["home"] == "INBOX" and r["result"]["status"] == "unprocessed")

print("\nTest 9: failure inside a delegated function is reported, not swallowed")
r = skills.invoke("sort_memory", record_id="not-a-real-id", action="confirm", notes_dir=N)
check("ok False, status error", r["ok"] is False and r["status"] == "error")
check("the underlying ValueError message is preserved", "isn't there any more" in r["error"])
check("duration_ms is still recorded on failure", isinstance(r["duration_ms"], (int, float)) and r["duration_ms"] >= 0)

print("\nTest 10: execution history lands in the existing activity.jsonl, nothing parallel")
before_lines = 0
p = activity.path(N)
if os.path.exists(p):
    with open(p, encoding="utf-8") as f:
        before_lines = sum(1 for _ in f)
skills.invoke("knowledge_maintenance", notes_dir=N)
with open(p, encoding="utf-8") as f:
    lines = [json.loads(l) for l in f]
check("a new line was appended to the existing activity.jsonl", len(lines) == before_lines + 1)
last = lines[-1]
check("event is skill_run", last["event"] == "skill_run")
check("detail carries skill_id, status and duration_ms", last["detail"]["skill_id"] == "knowledge_maintenance"
      and last["detail"]["status"] == "ok" and "duration_ms" in last["detail"])

print("\nTest 11: raw skill inputs are never written to the activity log")
skills.invoke("sort_memory", record_id="another-fake-id", action="confirm", notes_dir=N)
with open(p, encoding="utf-8") as f:
    last = json.loads(f.readlines()[-1])
check("the fake record_id isn't leaked into the log", "another-fake-id" not in json.dumps(last))
check("only the declared fields are in detail", set(last["detail"]) <= {"skill_id", "status", "duration_ms", "error"})
check("the error text itself doesn't contain the record_id (module raises a fixed message)",
      "another-fake-id" not in last["detail"].get("error", ""))

print(f"\n{PASS} passed, {FAIL} failed")
if FAIL:
    raise SystemExit(1)
