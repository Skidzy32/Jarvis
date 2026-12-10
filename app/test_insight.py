"""
Tests for Jarvis 5.4.1: the Insight Foundation.
Throwaway folders; your real notes are never touched. Run: python3 test_insight.py
"""
import datetime
import json
import tempfile

import activity
import insight
import knowledge
import loops
import patterns
import records
import reviews
import skills
import sorting
from testkit import StandIn, reading, make_notes, rec_for

PASS = FAIL = 0


def check(label, ok):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if ok else (PASS, FAIL + 1)
    print(f"  [{'OK' if ok else 'FAIL'}]{'   ' if ok else ' '}{label}")


today = datetime.date(2026, 9, 23)          # a Wednesday, same fixed date test_patterns.py uses


def ago(days):
    return (today - datetime.timedelta(days=days)).isoformat() + "T09:00:00"


print("Test 1: registry discovery and stable ids")
EXPECTED_TYPES = {"stalled_project", "slipping_loop", "repeated_decision", "repeated_postponement"}   # 5.4.9: + two
all_types = insight.list_types()
check("exactly the four registered insight types (two from 5.4.1, two from 5.4.9)", {t.id for t in all_types} == EXPECTED_TYPES)
check("list_types() is sorted by id", [t.id for t in all_types] == sorted(EXPECTED_TYPES))
check("same ids on a second call (stable)", {t.id for t in insight.list_types()} == EXPECTED_TYPES)
check("get() returns the type", insight.get("stalled_project") is not None
      and insight.get("stalled_project").id == "stalled_project")
check("unknown type id returns None from get()", insight.get("no_such_type") is None)
try:
    insight.detect("no_such_type")
    check("detect() with an unknown type raises ValueError", False)
except ValueError:
    check("detect() with an unknown type raises ValueError", True)

print("\nTest 2: empty / not-ready data -> no insights, no crash")
EMPTY = tempfile.mkdtemp(prefix="jarvis-insight-empty-")
check("empty notes folder: no insights", insight.detect(notes_dir=EMPTY, today=today) == [])
check("empty notes folder: report says so plainly",
      insight.report(notes_dir=EMPTY, today=today)["spoken"] == "Nothing stands out from what's on record, sir.")
SMALL = tempfile.mkdtemp(prefix="jarvis-insight-small-")
make_notes(SMALL, ["Call Dave", "Dave about the van", "Dave's birthday"])
sorting.sort_inbox(StandIn({"Dave": reading(people=["Dave"])}), {}, notes_dir=SMALL)
check("not enough history yet -> no insights even with a real, stalled-looking note",
      insight.detect(notes_dir=SMALL, today=today) == [])

print("\nTest 3: enough history -> deterministic insights with evidence")
N = tempfile.mkdtemp(prefix="jarvis-insight-")
spec = [
    ("Renew the passport", reading(home="NOW", kinds=["task"], intention="act",
                                    dates=[{"text": "Friday", "kind": "deadline", "iso": "2026-09-25"}]), ago(15)),
    ("Plan the garden", reading(home="NOW", kinds=["project"], intention="act"), ago(45)),
    ("Sort the loft", reading(home="NOW", kinds=["project"], intention="act"), ago(44)),
] + [(f"Filler thought number {i:02d}", reading(), ago(3 * i)) for i in range(1, 20)]
texts = [t for t, _, _ in spec]
paths = make_notes(N, texts)
sorting.sort_inbox(StandIn({t: rd for t, rd, _ in spec}), {}, notes_dir=N, max_batches=10)
for p, (_, _, created) in zip(paths, spec):
    sc = rec_for(N, p); sc["created"] = created; records.save(sc, N)
passport = rec_for(N, paths[texts.index("Renew the passport")])
loops.update_loop(passport["id"], "due", "2026-10-02", notes_dir=N)
loops.update_loop(passport["id"], "due", "2026-10-09", notes_dir=N)
for t in ("Plan the garden", "Sort the loft"):
    sc = rec_for(N, paths[texts.index(t)])
    loops.create_project(t.split()[-1].title(), [sc["id"]], notes_dir=N)
for sc in records.load_all(N)[0].values():                 # age the projects' own records
    if sc.get("project_meta"):
        for h in sc.get("history", []):
            h["at"] = ago(40)
        sc["created"] = ago(40)
        records.save(sc, N)

before = json.dumps(records.load_all(N)[0], sort_keys=True)
result = insight.detect(notes_dir=N, today=today)
by_type = {}
for i in result:
    by_type.setdefault(i["type"], []).append(i)

check("both 5.4.1 insight types found (the 5.4.9 types have no data here)", set(by_type) == {"stalled_project", "slipping_loop"})
check("stalled_project: one aggregate insight, 2 projects in evidence",
      len(by_type["stalled_project"]) == 1 and len(by_type["stalled_project"][0]["evidence"]) == 2)
check("stalled_project: confidence is LIKELY, not CERTAIN",
      by_type["stalled_project"][0]["confidence"] == "likely")
check("slipping_loop: one insight for the passport",
      len(by_type["slipping_loop"]) == 1 and by_type["slipping_loop"][0]["evidence"][0]["id"] == passport["id"])
check("slipping_loop: confidence is CERTAIN", by_type["slipping_loop"][0]["confidence"] == "certain")
check("nothing was written -- detection never touches records",
      json.dumps(records.load_all(N)[0], sort_keys=True) == before)

print("\nTest 4: confidence vocabulary and provenance")
all_conf = {i["confidence"] for i in result}
check("every confidence value is from knowledge.CONFIDENCE", all_conf <= set(knowledge.CONFIDENCE))
check("no new confidence words were invented", all_conf <= {"certain", "likely", "uncertain", "needs_confirmation"})
ids_on_record = {s["id"] for s in records.load_all(N)[0].values()}
check("every insight's evidence points at a real record",
      all(e["id"] in ids_on_record for i in result for e in i["evidence"] if e.get("id")))
check("every insight names the existing primitive it came from",
      all(i["source"] in ("patterns.stalled", "patterns.slipping") for i in result))
check("no raw note text stored in an insight (only id/title/date evidence + a summary line)",
      all({"id", "title", "date"} <= set(e) <= {"id", "title", "date", "detail"} for i in result for e in i["evidence"]))
try:
    insight._insight("x", "project", "line", [], "not-a-real-confidence", "patterns.stalled")
    check("an invalid confidence word is rejected", False)
except ValueError:
    check("an invalid confidence word is rejected", True)

print("\nTest 5: reuses the existing detectors, doesn't duplicate their algorithm")
direct_stalled = patterns.stalled(N, today)
direct_slipping = patterns.slipping(patterns._notes(N, today))
check("stalled_project matches patterns.stalled()'s own line, verbatim",
      by_type["stalled_project"][0]["summary"] == direct_stalled[0]["line"])
check("slipping_loop matches patterns.slipping()'s own line, verbatim",
      by_type["slipping_loop"][0]["summary"] == direct_slipping[0]["line"])

print("\nTest 6: report() shape, for Skills/Reviews to consume")
rep = insight.report(notes_dir=N, today=today)
check("report() returns {'insights', 'spoken'}", set(rep) == {"insights", "spoken"})
check("report()'s insights match detect()'s", rep["insights"] == result)
check("spoken mentions at least one summary", any(i["summary"] in rep["spoken"] for i in result[:3]))

print("\nTest 7: Skill Registry integration -- read-only, no data changes")
sk = skills.get("decision_insight")
check("decision_insight is registered", sk is not None)
check("it's implemented", sk is not None and sk.status == skills.IMPLEMENTED)
check("Tier 0 (informational), no allowed actions", sk is not None and sk.approval_tier == 0 and sk.allowed_actions == ())
r = skills.invoke("decision_insight", notes_dir=N, today=today)
check("invoke() succeeds", r["ok"] is True and r["status"] == "ok")
check("result matches calling insight.report() directly (no duplicated logic)", r["result"] == rep)
before2 = json.dumps(records.load_all(N)[0], sort_keys=True)
check("invoking the skill never changes a record", before2 == before)

print("\nTest 8: activity history -- one skill_run, no flood, no raw content")
log_before = len(activity.read(N, limit=10000))
skills.invoke("decision_insight", notes_dir=N, today=today)
log_after = activity.read(N, limit=10000)
check("exactly one new skill_run entry", len(log_after) == log_before + 1 and log_after[0]["event"] == "skill_run")
check("no raw note content or summary text in the logged detail",
      "summary" not in (log_after[0].get("detail") or {}) and "insights" not in (log_after[0].get("detail") or {}))

print("\nTest 9: Weekly Review integration")
before_report = insight.report(notes_dir=N, today=today)
review = reviews.build("weekly", notes_dir=N, today=today)
obs = next((s for s in review["sections"] if s["title"] == "Observations (deterministic)"), None)
if obs:
    check("weekly review carries an Observations section when insights exist", True)
    check("it doesn't fabricate anything not already in the report",
          all(any(o["text"] == i["summary"] for i in before_report["insights"]) for o in obs["items"]))
else:
    check("weekly review carries an Observations section when insights exist", False)
    check("it doesn't fabricate anything not already in the report", False)
review_empty = reviews.build("weekly", notes_dir=EMPTY, today=today)
check("no Observations section when there's nothing to say",
      not any(s["title"] == "Observations (deterministic)" for s in review_empty["sections"]))
log_before2 = len(activity.read(N, limit=10000))
reviews.build("weekly", notes_dir=N, today=today)
check("building a review doesn't log anything new for insight (pure read)",
      len(activity.read(N, limit=10000)) == log_before2)

print(f"\n{PASS} passed, {FAIL} failed")
if FAIL:
    raise SystemExit(1)
