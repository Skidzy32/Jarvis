"""
routines.py, 5.3.0: the Routine Engine.

Jarvis already had two independent, hand-rolled schedulers: reviews.py's
60s-tick popup thread (morning/evening/weekly) and server.py's 600s-tick
upkeep thread (auto-sort, via maintenance.auto_tick). Neither went through
5.2.0's Skill Registry -- both called the underlying implementation
(reviews.build / sorting.sort_inbox) directly.

This module is the one authoritative execution path for scheduled work:

    Trigger -> Routine -> due/precondition evaluation -> skills.invoke()

A Routine is metadata plus a `skill_id` (never a direct function pointer)
and a `Trigger`. Two trigger kinds only, matching what Jarvis actually
schedules today -- no cron syntax, no generic event bus:

    daily_time        morning/evening/weekly reviews. Reuses
                       reviews.due_review()'s existing math (settings,
                       state, snooze, "already done") rather than
                       reimplementing it.
    daily_after_hour   auto-sort. Reuses maintenance.auto_tick()'s
                       existing once-a-day/after-07:00/precondition gate
                       (auto_sort setting, inbox waiting, API key) rather
                       than reimplementing it -- auto_tick's own final
                       step now calls skills.invoke("process_capture", ...)
                       instead of sorting.sort_inbox() directly.

The two existing scheduler threads (reviews.start_scheduler,
server.start_upkeep) keep their thread/interval/lifecycle mechanics
unchanged; only their innermost call is redirected through routines.run().
No second scheduler is created here.

Manual execution (`run(routine_id, manual=True, ...)`) bypasses trigger and
precondition evaluation entirely -- for testing/debugging, headless, no
Galaxy UI required -- but still respects the routine's own enabled state.

Execution history is the existing activity.jsonl (no parallel logging
system): one "routine_run" entry per actual execution, correlated by a
short `run_id` with the "skill_run" entry skills.invoke() already writes
for the delegated skill. Not-due / disabled / unknown-routine outcomes are
NOT logged -- only real executions -- so a 60s/600s polling thread never
floods the trail.

routines_settings.json holds ONLY per-routine enable/disable state, using
the same atomic-write/defaults-on-corruption convention as
review_settings.json. Review timing (morning/evening/weekly times, weekly
day, snooze, popups) stays exactly where it already lives, in
review_settings.json -- this file never duplicates it.

Standard library only.
"""

import datetime
import json
import os
import time
import uuid
from dataclasses import dataclass

import activity
import maintenance
import records
import reviews
import skills

ROOT = os.path.dirname(os.path.abspath(__file__))
SETTINGS_PATH = os.path.join(ROOT, "routines_settings.json")

DAILY_TIME = "daily_time"
DAILY_AFTER_HOUR = "daily_after_hour"

STATUS_OK = "ok"
STATUS_ERROR = "error"
STATUS_NOT_DUE = "not_due"
STATUS_SKIPPED_PRECONDITIONS = "skipped_preconditions"
STATUS_DISABLED = "disabled"
STATUS_NOT_IMPLEMENTED = "not_implemented"
STATUS_UNKNOWN_SKILL = "unknown_skill"
STATUS_UNKNOWN_ROUTINE = "unknown_routine"

# statuses that are never written to activity.jsonl -- routine definitions
# and "nothing happened" outcomes aren't execution history.
_NOT_LOGGED = {STATUS_NOT_DUE, STATUS_DISABLED, STATUS_UNKNOWN_ROUTINE}


@dataclass(frozen=True)
class Trigger:
    """kind: "daily_time" (review_kind names which of reviews.py's
    morning/evening/weekly this routine tracks) or "daily_after_hour"
    (hour: the gate hour, matching maintenance.auto_tick's 07:00)."""
    kind: str
    review_kind: str = None
    hour: int = None


@dataclass(frozen=True)
class Routine:
    id: str
    name: str
    description: str
    trigger: Trigger
    skill_id: str                # by id -- never a direct function reference
    notify: bool = False         # documentation only: True if a due, scheduled
                                  # run of this routine is already accompanied by
                                  # reviews.py's existing Windows popup. The engine
                                  # itself never triggers a notification.
    output: str = ""
    history: str = "activity.jsonl (routine_run, correlated with skill_run by run_id)"


_REGISTRY = {}


def register(routine):
    _REGISTRY[routine.id] = routine
    return routine


def list_routines():
    """All registered routines, sorted by id."""
    return [r for _, r in sorted(_REGISTRY.items())]


def get(routine_id):
    """The Routine for `routine_id`, or None if no such id is registered."""
    return _REGISTRY.get(routine_id)


# ---- settings: enable/disable only -----------------------------------------
# Review timing lives in review_settings.json (unchanged, untouched here).

def _defaults():
    return {rid: {"enabled": True} for rid in _REGISTRY}


def load_settings(path=None):
    """(settings, problem). `problem` is None, or a reason the file couldn't
    be read -- in which case defaults (all enabled) are used and the file on
    disk is left exactly as it was, same convention as reviews.load_settings."""
    path = path or SETTINGS_PATH
    defaults = _defaults()
    if not os.path.exists(path):
        records._atomic_write_json(path, defaults)
        return dict(defaults), None
    try:
        with open(path, encoding="utf-8") as f:
            s = json.load(f)
        if not isinstance(s, dict):
            raise ValueError("routines_settings.json should be an object")
        out = {}
        for rid in _REGISTRY:
            v = s.get(rid, {"enabled": True})
            if not isinstance(v, dict):
                raise ValueError(f"{rid} should be an object like {{\"enabled\": true}}")
            enabled = v.get("enabled", True)
            if not isinstance(enabled, bool):
                raise ValueError(f"{rid}.enabled should be true or false")
            out[rid] = {"enabled": enabled}
        return out, None
    except (OSError, ValueError, AttributeError) as e:
        return dict(defaults), f"routines_settings.json couldn't be read ({e}); using the defaults"


def is_enabled(routine_id, path=None):
    settings, _problem = load_settings(path)
    return settings.get(routine_id, {"enabled": True})["enabled"]


def set_enabled(routine_id, enabled, path=None):
    """Persists one routine's enabled flag. Raises ValueError for an unknown id."""
    if routine_id not in _REGISTRY:
        raise ValueError(f"no such routine: {routine_id!r}")
    path = path or SETTINGS_PATH
    settings, _problem = load_settings(path)
    settings[routine_id] = {"enabled": bool(enabled)}
    records._atomic_write_json(path, settings)
    return settings[routine_id]


# ---- due evaluation: reuses existing logic, never reimplements it ----------

def _review_due(review_kind, now, notes_dir):
    """Reuses reviews.due_review() exactly. Returns (due: bool, state)."""
    settings, _problem = reviews.load_settings()
    state = reviews.load_state(notes_dir)
    return reviews.due_review(now, settings, state) == review_kind, state


def _already_executed(review_kind, now, state):
    """A small, additional per-period guard: due_review() alone doesn't tell
    us whether the Routine Engine has already RUN the skill for this period
    -- only reviews.mark("done", ...), a user action, does that (see
    5.3.0 notes). Stored in the same review_state.json,
    under its own "executed" key -- "done"/"skips"/"snooze_until"/"popped"
    are never touched."""
    key = reviews.period_key(review_kind, now)
    return state.get("executed", {}).get(review_kind) == key


def _mark_executed(review_kind, now, notes_dir, state):
    key = reviews.period_key(review_kind, now)
    state.setdefault("executed", {})[review_kind] = key
    reviews.save_state(state, notes_dir)


# ---- execution ---------------------------------------------------------------

def _envelope(routine_id, skill_id, status, ok, run_id=None, duration_ms=0, result=None, error=None):
    env = {"routine_id": routine_id, "skill_id": skill_id, "status": status, "ok": ok,
           "run_id": run_id, "duration_ms": duration_ms}
    if error:
        env["error"] = error
    if result is not None:
        env["result"] = result
    return env


def _log_routine_run(routine_id, skill_id, status, duration_ms, run_id, notes_dir):
    # Never let logging break a routine run -- activity.log already swallows
    # its own OSErrors; this just protects against anything else here.
    try:
        activity.log("routine_run", notes_dir=notes_dir, note=routine_id, origin="jarvis",
                      run_id=run_id, routine_id=routine_id, skill_id=skill_id,
                      status=status, duration_ms=duration_ms)
    except Exception:
        pass


def _run_review(routine, run_id, manual, now, notes_dir):
    kind = routine.trigger.review_kind
    if not manual:
        due, state = _review_due(kind, now, notes_dir)
        if not due:
            return _envelope(routine.id, routine.skill_id, STATUS_NOT_DUE, False, run_id=run_id)
        if _already_executed(kind, now, state):
            return _envelope(routine.id, routine.skill_id, STATUS_NOT_DUE, False, run_id=run_id)
        _mark_executed(kind, now, notes_dir, state)   # before invoking: guards overlapping ticks
    else:
        state = reviews.load_state(notes_dir)

    r = skills.invoke(routine.skill_id, notes_dir=notes_dir, today=now.date(), state=state, _run_id=run_id)
    status = r["status"]
    if status not in _NOT_LOGGED:
        _log_routine_run(routine.id, routine.skill_id, status, r["duration_ms"], run_id, notes_dir)
    return _envelope(routine.id, routine.skill_id, status, r["ok"], run_id=run_id,
                      duration_ms=r["duration_ms"], result=r.get("result"), error=r.get("error"))


def _run_auto_sort(routine, run_id, manual, now, notes_dir, call_brain, load_config, placeholder):
    if manual:
        if call_brain is None or load_config is None:
            return _envelope(routine.id, routine.skill_id, STATUS_SKIPPED_PRECONDITIONS, False, run_id=run_id,
                              error="manual auto_sort run needs call_brain and load_config")
        try:
            config = load_config()
        except (OSError, ValueError) as e:
            return _envelope(routine.id, routine.skill_id, STATUS_SKIPPED_PRECONDITIONS, False, run_id=run_id,
                              error=f"config.json unreadable: {e}")
        r = skills.invoke(routine.skill_id, call_brain=call_brain, config=config, notes_dir=notes_dir,
                           _run_id=run_id)
        status = r["status"]
        if status not in _NOT_LOGGED:
            _log_routine_run(routine.id, routine.skill_id, status, r["duration_ms"], run_id, notes_dir)
        return _envelope(routine.id, routine.skill_id, status, r["ok"], run_id=run_id,
                          duration_ms=r["duration_ms"], result=r.get("result"), error=r.get("error"))

    # Scheduled: maintenance.auto_tick() IS the due+precondition+execution
    # gate (once a day, after the hour, if auto_sort is on, if the inbox has
    # work, if a key is configured) -- reused whole, not reimplemented.
    settings, _problem = reviews.load_settings()
    start = time.monotonic()
    result = maintenance.auto_tick(now, call_brain, load_config, placeholder,
                                    notes_dir=notes_dir, settings=settings, run_id=run_id)
    duration_ms = round((time.monotonic() - start) * 1000, 1)
    if result is None:
        return _envelope(routine.id, routine.skill_id, STATUS_NOT_DUE, False, run_id=run_id, duration_ms=duration_ms)
    precondition_reasons = {"auto_sort is off", "nothing waiting", "config.json unreadable", "no key"}
    if result.get("note") in precondition_reasons or result.get("error") in precondition_reasons:
        status, error = STATUS_SKIPPED_PRECONDITIONS, result.get("note") or result.get("error")
    elif result.get("error"):
        status, error = STATUS_ERROR, result["error"]
    else:
        status, error = STATUS_OK, None
    _log_routine_run(routine.id, routine.skill_id, status, duration_ms, run_id, notes_dir)
    return _envelope(routine.id, routine.skill_id, status, status == STATUS_OK, run_id=run_id,
                      duration_ms=duration_ms, result=result, error=error)


def run(routine_id, *, manual=False, now=None, notes_dir=None,
        call_brain=None, load_config=None, placeholder=None):
    """Runs one routine.

    Scheduled (manual=False, the default): evaluates the routine's trigger
    and preconditions first, reusing the existing due-logic (reviews.py /
    maintenance.py) -- returns "not_due" or "skipped_preconditions" without
    ever calling skills.invoke() if the routine isn't actually due.

    Manual (manual=True): bypasses trigger/precondition evaluation entirely
    (for testing/debugging, headless) but still refuses to run a disabled
    routine or an unknown routine id.

    Always returns an explicit envelope:
    {"routine_id", "skill_id", "status", "ok", "run_id", "duration_ms",
     "result"?, "error"?}. Never raises -- a failure inside the delegated
    skill is caught by skills.invoke() itself and reported, not swallowed.
    """
    now = now or datetime.datetime.now()
    routine = _REGISTRY.get(routine_id)
    if routine is None:
        return _envelope(routine_id, None, STATUS_UNKNOWN_ROUTINE, False,
                          error=f"no such routine: {routine_id!r}")
    if not is_enabled(routine_id):
        return _envelope(routine_id, routine.skill_id, STATUS_DISABLED, False,
                          error=f"{routine_id!r} is disabled")

    run_id = uuid.uuid4().hex[:12]
    if routine.trigger.kind == DAILY_TIME:
        return _run_review(routine, run_id, manual, now, notes_dir)
    if routine.trigger.kind == DAILY_AFTER_HOUR:
        return _run_auto_sort(routine, run_id, manual, now, notes_dir, call_brain, load_config, placeholder)
    raise ValueError(f"unknown trigger kind: {routine.trigger.kind!r}")   # a registration bug, not a runtime state


def diag(notes_dir=None):
    """Minimal status for /diag -- counts and enabled state only, matching
    reviews.STATUS / maintenance's last_report, no note content."""
    settings, problem = load_settings()
    return {"routines": {rid: settings.get(rid, {"enabled": True}) for rid in _REGISTRY},
            "settings_problem": problem}


# ---- registrations ----------------------------------------------------------

register(Routine(
    id="morning_review", name="Morning Review",
    description="Runs the existing morning_review skill once it's due (review_settings.json's "
                 "\"morning\" time; already-offered/snooze protection reused from reviews.py).",
    trigger=Trigger(kind=DAILY_TIME, review_kind="morning"),
    skill_id="morning_review", notify=True,
    output="the morning_review skill's result: {'title', 'sections', 'spoken', 'questions'}",
))

register(Routine(
    id="evening_review", name="Evening Review",
    description="Runs the existing evening_review skill once it's due (review_settings.json's \"evening\" time).",
    trigger=Trigger(kind=DAILY_TIME, review_kind="evening"),
    skill_id="evening_review", notify=True,
    output="the evening_review skill's result: {'title', 'sections', 'spoken', 'questions'}",
))

register(Routine(
    id="weekly_review", name="Weekly Review",
    description="Runs the existing weekly_review skill once it's due (review_settings.json's "
                 "\"weekly_day\"/\"weekly_time\").",
    trigger=Trigger(kind=DAILY_TIME, review_kind="weekly"),
    skill_id="weekly_review", notify=True,
    output="the weekly_review skill's result: {'title', 'sections', 'spoken', 'questions'}",
))

register(Routine(
    id="auto_sort", name="Auto Sort",
    description="Runs process_capture on one inbox batch once a day after 07:00, reusing "
                 "maintenance.auto_tick()'s existing gate (auto_sort setting, inbox has work, API key configured).",
    trigger=Trigger(kind=DAILY_AFTER_HOUR, hour=7),
    skill_id="process_capture", notify=False,
    output="{'sorted', 'asks', 'error'} -- same shape maintenance.auto_tick already returned",
))
