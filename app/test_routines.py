"""
Tests for Jarvis 5.3.0: the Routine Engine.
Throwaway folders and settings paths; your real notes/settings are never touched.
Run: python3 test_routines.py
"""
import datetime
import json
import os
import tempfile

import activity
import reviews
import routines
import skills
import sorting
from testkit import StandIn, reading, make_notes

PASS = FAIL = 0


def check(label, ok):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if ok else (PASS, FAIL + 1)
    print(f"  [{'OK' if ok else 'FAIL'}]{'   ' if ok else ' '}{label}")


D = datetime.datetime
reviews.SETTINGS_PATH = os.path.join(tempfile.mkdtemp(), "review_settings.json")      # never the real one
routines.SETTINGS_PATH = os.path.join(tempfile.mkdtemp(), "routines_settings.json")   # never the real one

EXPECTED_IDS = {"morning_review", "evening_review", "weekly_review", "auto_sort"}

print("\nTest 1: registry discovery, stable ids, unknown routine handling")
all_routines = routines.list_routines()
check("4 routines registered", len(all_routines) == 4)
check("ids match the canonical 5.3.0 list", {r.id for r in all_routines} == EXPECTED_IDS)
check("list_routines() is sorted by id", [r.id for r in all_routines] == sorted(EXPECTED_IDS))
check("same ids on a second call (stable)", {r.id for r in routines.list_routines()} == EXPECTED_IDS)
mr = routines.get("morning_review")
check("get() returns the Routine", mr is not None and mr.id == "morning_review")
check("metadata: name, description, skill_id by id (not a function), daily_time trigger",
      bool(mr.name) and bool(mr.description) and mr.skill_id == "morning_review"
      and mr.trigger.kind == routines.DAILY_TIME and mr.trigger.review_kind == "morning")
check("weekly_review's trigger names the weekly review kind", routines.get("weekly_review").trigger.review_kind == "weekly")
check("auto_sort's trigger is daily_after_hour, skill_id process_capture",
      routines.get("auto_sort").trigger.kind == routines.DAILY_AFTER_HOUR
      and routines.get("auto_sort").skill_id == "process_capture")
check("unknown id -> get() returns None", routines.get("no_such_routine") is None)
r = routines.run("no_such_routine")
check("running an unknown routine id -> ok False, status unknown_routine, deterministic",
      r["ok"] is False and r["status"] == "unknown_routine")

print("\nTest 2: settings -- defaults, enable/disable, persistence, corrupt/missing fallback")
s, problem = routines.load_settings()
check("defaults: all 4 routines enabled", s == {rid: {"enabled": True} for rid in EXPECTED_IDS} and problem is None)
check("settings file created on first load", os.path.exists(routines.SETTINGS_PATH))
routines.set_enabled("auto_sort", False)
s2, _ = routines.load_settings()
check("disabling persists across reload", s2["auto_sort"]["enabled"] is False and s2["morning_review"]["enabled"] is True)
check("is_enabled() agrees", routines.is_enabled("auto_sort") is False and routines.is_enabled("morning_review") is True)
routines.set_enabled("auto_sort", True)
check("re-enabling persists", routines.is_enabled("auto_sort") is True)
try:
    routines.set_enabled("no_such_routine", False)
    refused = False
except ValueError:
    refused = True
check("set_enabled on an unknown routine id is refused", refused)
open(routines.SETTINGS_PATH, "w").write("{not json")
s3, problem3 = routines.load_settings()
check("corrupt settings file -> defaults used, reason given, file left exactly as it was",
      s3 == {rid: {"enabled": True} for rid in EXPECTED_IDS} and problem3 is not None
      and open(routines.SETTINGS_PATH).read() == "{not json")
# 5.3.1: a per-routine value that's valid JSON but the wrong shape (not an
# {"enabled": bool} object) must be reported as a problem too, not silently
# masked as "enabled: true".
open(routines.SETTINGS_PATH, "w").write(json.dumps({"auto_sort": "yes"}))
s3b, problem3b = routines.load_settings()
check("a malformed per-routine value (valid JSON, wrong shape) -> also reported, not silently masked",
      s3b == {rid: {"enabled": True} for rid in EXPECTED_IDS} and problem3b is not None and "auto_sort" in problem3b)
os.remove(routines.SETTINGS_PATH)
s4, problem4 = routines.load_settings()
check("missing settings file -> defaults, recreated on disk", s4 == {rid: {"enabled": True} for rid in EXPECTED_IDS}
      and problem4 is None and os.path.exists(routines.SETTINGS_PATH))

print("\nTest 3: daily_time trigger reuses reviews.due_review() -- Wed 23 Sep 2026 (Sunday is the 27th)")
N = tempfile.mkdtemp(prefix="jarvis-routines-")
before = routines.run("morning_review", notes_dir=N, now=D(2026, 9, 23, 7, 59))
check("07:59: not due", before["status"] == "not_due" and before["ok"] is False)
at_morning = routines.run("morning_review", notes_dir=N, now=D(2026, 9, 23, 8, 0))
check("08:00: morning_review executes -> ok, via the real morning_review skill", at_morning["status"] == "ok"
      and at_morning["ok"] is True and at_morning["skill_id"] == "morning_review"
      and isinstance(at_morning["result"], dict) and "sections" in at_morning["result"])
again = routines.run("morning_review", notes_dir=N, now=D(2026, 9, 23, 8, 30))
check("08:30, same morning: already executed this period -> not_due, not run twice", again["status"] == "not_due")
at_evening = routines.run("evening_review", notes_dir=N, now=D(2026, 9, 23, 19, 0))
check("19:00: evening_review executes -> ok", at_evening["status"] == "ok")
not_weekly_yet = routines.run("weekly_review", notes_dir=N, now=D(2026, 9, 23, 19, 0))
check("weekly not due on a Wednesday (due_review favours evening that day)", not_weekly_yet["status"] == "not_due")
at_weekly = routines.run("weekly_review", notes_dir=N, now=D(2026, 9, 27, 19, 5))
check("Sunday 19:05: weekly_review executes -> ok (weekly wins over evening, as reviews.py already does)",
      at_weekly["status"] == "ok")
open(reviews.SETTINGS_PATH, "w").write(json.dumps(dict(reviews.DEFAULT_SETTINGS, enabled=False)))
disabled_by_reviews = routines.run("morning_review", notes_dir=N, now=D(2026, 9, 24, 9, 0))
check("review_settings.json enabled:false -> due_review itself says no -> not_due",
      disabled_by_reviews["status"] == "not_due")
os.remove(reviews.SETTINGS_PATH)

print("\nTest 4: daily_after_hour trigger reuses maintenance.auto_tick()'s gate -- same boundaries as test_maintenance.py")
A = tempfile.mkdtemp(prefix="jarvis-routines-auto-")
make_notes(A, [f"thing {i}" for i in range(12)])
brain = StandIn({"thing": reading()})
cfg = lambda: {"openrouter_api_key": "sk-test"}
now = D(2026, 9, 23, 6, 30)
r = routines.run("auto_sort", notes_dir=A, now=now, call_brain=brain, load_config=cfg, placeholder="PUT-YOUR-KEY-HERE")
check("before 07:00: not_due", r["status"] == "not_due")
r = routines.run("auto_sort", notes_dir=A, now=now.replace(hour=9), call_brain=brain, load_config=cfg,
                 placeholder="PUT-YOUR-KEY-HERE")
check("09:00: ok, one batch (8 of 12), one model request -- exactly what auto_tick already did",
      r["status"] == "ok" and r["result"]["sorted"] == 8 and brain.calls == 1 and len(sorting.waiting(A)) == 4)
r2 = routines.run("auto_sort", notes_dir=A, now=now.replace(hour=15), call_brain=brain, load_config=cfg,
                  placeholder="PUT-YOUR-KEY-HERE")
check("15:00, same day: not_due again, no second request (duplicate-tick protection, existing state file)",
      r2["status"] == "not_due" and brain.calls == 1)
r3 = routines.run("auto_sort", notes_dir=A, now=now + datetime.timedelta(days=1, hours=3), call_brain=brain,
                  load_config=cfg, placeholder="PUT-YOUR-KEY-HERE")
check("next day: ok, the rest sorted", r3["status"] == "ok" and r3["result"]["sorted"] == 4 and brain.calls == 2)

B = tempfile.mkdtemp(prefix="jarvis-routines-auto2-")
make_notes(B, ["x one"])
b2 = StandIn({"x": reading()})
open(reviews.SETTINGS_PATH, "w").write(json.dumps(dict(reviews.DEFAULT_SETTINGS, auto_sort=False)))
r = routines.run("auto_sort", notes_dir=B, now=now.replace(hour=9), call_brain=b2, load_config=cfg,
                 placeholder="PUT-YOUR-KEY-HERE")
check("auto_sort off in review_settings.json -> skipped_preconditions, no request", r["status"] == "skipped_preconditions"
      and b2.calls == 0)
os.remove(reviews.SETTINGS_PATH)

C = tempfile.mkdtemp(prefix="jarvis-routines-auto3-")
make_notes(C, ["x one"])
r = routines.run("auto_sort", notes_dir=C, now=now.replace(hour=9), call_brain=b2,
                 load_config=lambda: {"openrouter_api_key": "PUT-YOUR-KEY-HERE"}, placeholder="PUT-YOUR-KEY-HERE")
check("no key -> skipped_preconditions, no request", r["status"] == "skipped_preconditions" and b2.calls == 0)

print("\nTest 5: routines call skills.invoke(), never the underlying implementation directly")
calls = []
real_invoke = skills.invoke
def spy_invoke(skill_id, **kw):
    calls.append(skill_id)
    return real_invoke(skill_id, **kw)
skills.invoke = spy_invoke
try:
    N2 = tempfile.mkdtemp(prefix="jarvis-routines-spy-")
    routines.run("morning_review", notes_dir=N2, now=D(2026, 9, 23, 8, 0), manual=True)
    check("morning_review is routed through skills.invoke('morning_review', ...)", calls == ["morning_review"])
finally:
    skills.invoke = real_invoke

print("\nTest 6: a routine execution writes one correlated routine_run + skill_run, no raw content")
N3 = tempfile.mkdtemp(prefix="jarvis-routines-hist-")
p = activity.path(N3)
r = routines.run("morning_review", notes_dir=N3, now=D(2026, 9, 23, 8, 0))
check("run succeeded, carries a run_id", r["ok"] is True and r["run_id"])
with open(p, encoding="utf-8") as f:
    lines = [json.loads(l) for l in f]
check("exactly two activity.jsonl entries", len(lines) == 2)
check("one routine_run, one skill_run -- no parallel logging system", {l["event"] for l in lines} == {"routine_run", "skill_run"})
routine_entry = next(l for l in lines if l["event"] == "routine_run")
skill_entry = next(l for l in lines if l["event"] == "skill_run")
check("both entries carry the same run_id", routine_entry["detail"]["run_id"] == r["run_id"] == skill_entry["detail"]["run_id"])
check("routine_run detail is routine_id/skill_id/status/duration_ms/run_id only -- no raw content",
      set(routine_entry["detail"]) <= {"routine_id", "skill_id", "status", "duration_ms", "run_id", "error"}
      and routine_entry["detail"]["routine_id"] == "morning_review" and routine_entry["detail"]["skill_id"] == "morning_review")
check("skill_run detail likewise has no raw content",
      set(skill_entry["detail"]) <= {"skill_id", "status", "duration_ms", "run_id", "error"})

print("\nTest 7: status handling -- error, not_implemented, unknown_skill, disabled")
N4 = tempfile.mkdtemp(prefix="jarvis-routines-status-")


def failing_invoke(skill_id, _run_id=None, **kw):
    return {"skill_id": skill_id, "status": "error", "ok": False, "error": "simulated failure", "duration_ms": 1.0}


real_invoke = skills.invoke
skills.invoke = failing_invoke
try:
    r = routines.run("morning_review", notes_dir=N4, now=D(2026, 9, 23, 8, 0))
    check("a failing skill -> routine status error, error text preserved (not swallowed)",
          r["status"] == "error" and r["ok"] is False and r["error"] == "simulated failure")
finally:
    skills.invoke = real_invoke

routines.register(routines.Routine(
    id="_test_not_implemented", name="t", description="t",
    trigger=routines.Trigger(kind=routines.DAILY_TIME, review_kind="morning"), skill_id="prepare_for_meeting"))
r = routines.run("_test_not_implemented", notes_dir=N4, manual=True)
check("a declared-but-unimplemented skill -> status not_implemented, no fabricated result",
      r["status"] == "not_implemented" and r["ok"] is False and "result" not in r)

routines.register(routines.Routine(
    id="_test_unknown_skill", name="t", description="t",
    trigger=routines.Trigger(kind=routines.DAILY_TIME, review_kind="morning"), skill_id="no_such_skill_xyz"))
r = routines.run("_test_unknown_skill", notes_dir=N4, manual=True)
check("an unregistered skill id -> status unknown_skill", r["status"] == "unknown_skill" and r["ok"] is False)

routines.set_enabled("evening_review", False)
r = routines.run("evening_review", notes_dir=N4, now=D(2026, 9, 23, 19, 0))
check("a disabled routine -> status disabled, never reaches skills.invoke", r["status"] == "disabled" and r["ok"] is False)
routines.set_enabled("evening_review", True)

N5 = tempfile.mkdtemp(prefix="jarvis-routines-nolog-")
routines.run("evening_review", notes_dir=N5, now=D(2026, 9, 23, 7, 0))            # not due
routines.run("no_such_routine_xyz", notes_dir=N5)                                 # unknown routine
routines.set_enabled("weekly_review", False)
routines.run("weekly_review", notes_dir=N5, now=D(2026, 9, 27, 19, 5))            # disabled
routines.set_enabled("weekly_review", True)
check("not_due / unknown_routine / disabled outcomes are never written to activity.jsonl",
      not os.path.exists(activity.path(N5)))

print("\nTest 8: manual execution bypasses trigger/due evaluation")
N6 = tempfile.mkdtemp(prefix="jarvis-routines-manual-")
r = routines.run("morning_review", notes_dir=N6, now=D(2026, 9, 23, 15, 0), manual=True)
check("manual run at 15:00 (morning not due) still runs -> ok", r["status"] == "ok" and r["ok"] is True)
r2 = routines.run("morning_review", notes_dir=N6, now=D(2026, 9, 23, 15, 1), manual=True)
check("manual runs aren't gated by 'already executed' -- can run again immediately", r2["status"] == "ok")
r3 = routines.run("auto_sort", notes_dir=N6, manual=True)
check("manual auto_sort without call_brain/load_config -> skipped_preconditions, not a crash",
      r3["status"] == "skipped_preconditions" and r3["ok"] is False)
r4 = routines.run("auto_sort", notes_dir=N6, manual=True, call_brain=StandIn({}), load_config=lambda: {"openrouter_api_key": "sk-test"})
check("manual auto_sort with context provided runs regardless of due/precondition state",
      r4["status"] == "ok" and r4["skill_id"] == "process_capture")

print(f"\n{PASS} passed, {FAIL} failed")
if FAIL:
    raise SystemExit(1)
