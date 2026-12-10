"""
skills.py, 5.2.0: a small, headless Skill Registry.

Jarvis already has these capabilities as plain functions in sorting.py,
reviews.py, capture.py, links.py and maintenance.py. This module gives them
a common, inspectable description and one headless entry point --
`invoke(skill_id, **kwargs)` -- without touching any of them.

It changes nothing about how server.py's existing routes call those
functions today; this is a parallel boundary for future headless callers
(5.3.0's routine engine, tests, or the CLI), not a replacement for the routes.

Each Skill is metadata plus a reference to the real function it delegates
to (`fn`). Fields like `inputs`, `tools`, `allowed_actions` and
`approval_tier` are DESCRIPTIVE ONLY in this release -- nothing here
validates inputs, enforces approval tiers, or recovers from failure beyond
reporting it. A skill with `fn=None` is declared but not implemented;
`invoke()` refuses to run it and says so, rather than faking a result.

Execution is recorded with the existing activity.py trail (event
"skill_run") -- no parallel logging system, and no raw inputs are logged.

Standard library only.
"""

import time
from dataclasses import dataclass, field

import activity
import capture
import insight
import interpretation
import links
import maintenance
import reviews
import sorting
from apps import search as app_search      # 5.6.1: search_sources (read-only; no provider imported)

NOT_IMPLEMENTED = "not_implemented"
IMPLEMENTED = "implemented"


@dataclass(frozen=True)
class Skill:
    id: str
    name: str
    description: str
    inputs: dict            # {name: description} -- documentation only, not validated
    required_context: tuple
    tools: tuple             # dotted names of the real function(s) this delegates to
    allowed_actions: tuple
    approval_tier: int       # 0-3 -- declared only, not enforced here
    output: str              # one-line description of what invoking this returns
    failure_handling: str    # one-line description of what happens on error
    fn: callable = None      # None => declared, not yet implemented
    status: str = field(init=False)

    def __post_init__(self):
        object.__setattr__(self, "status", IMPLEMENTED if self.fn is not None else NOT_IMPLEMENTED)


_REGISTRY = {}


def register(skill):
    _REGISTRY[skill.id] = skill
    return skill


def list_skills():
    """All registered skills, sorted by id."""
    return [s for _, s in sorted(_REGISTRY.items())]


def get(skill_id):
    """The Skill for `skill_id`, or None if no such id is registered."""
    return _REGISTRY.get(skill_id)


def invoke(skill_id, _run_id=None, **kwargs):
    """Runs a registered, implemented skill headlessly.

    Returns {"skill_id", "status", "ok", "result"|"error", "duration_ms"}.
    "status" is "ok", "error", "unknown_skill" or "not_implemented".
    Raises nothing itself; a failure inside the delegated function is
    caught, timed, logged and returned -- never silently swallowed.

    `_run_id` (5.3.0): an optional correlation id from routines.py, so a
    scheduled routine's "routine_run" activity entry and this call's
    "skill_run" entry can be matched up. Never forwarded to the skill
    function itself, and omitted from the log when not given -- existing
    direct callers (routes, tests) are unaffected.
    """
    skill = _REGISTRY.get(skill_id)
    if skill is None:
        return {"skill_id": skill_id, "status": "unknown_skill", "ok": False,
                "error": f"no such skill: {skill_id!r}", "duration_ms": 0}
    if skill.status != IMPLEMENTED:
        return {"skill_id": skill_id, "status": NOT_IMPLEMENTED, "ok": False,
                "error": f"{skill_id!r} is declared but not yet implemented", "duration_ms": 0}

    notes_dir = kwargs.get("notes_dir")
    start = time.monotonic()
    try:
        result = skill.fn(**kwargs)
        duration_ms = round((time.monotonic() - start) * 1000, 1)
        _log_run(skill_id, "ok", duration_ms, notes_dir, run_id=_run_id)
        return {"skill_id": skill_id, "status": "ok", "ok": True, "result": result, "duration_ms": duration_ms}
    except Exception as e:
        duration_ms = round((time.monotonic() - start) * 1000, 1)
        _log_run(skill_id, "error", duration_ms, notes_dir, error=f"{type(e).__name__}: {e}", run_id=_run_id)
        return {"skill_id": skill_id, "status": "error", "ok": False, "error": str(e), "duration_ms": duration_ms}


def _log_run(skill_id, status, duration_ms, notes_dir=None, error=None, run_id=None):
    # Never let logging break a skill call; activity.log already swallows
    # its own OSErrors, this just protects against anything else here.
    try:
        detail = {"skill_id": skill_id, "status": status, "duration_ms": duration_ms}
        if error:
            detail["error"] = error
        if run_id:
            detail["run_id"] = run_id
        activity.log("skill_run", notes_dir=notes_dir, note=skill_id, origin="jarvis", **detail)
    except Exception:
        pass


# ---- adapters -----------------------------------------------------------------
# Tiny composition only where one skill genuinely spans more than one
# existing function. No implementation logic is duplicated here.

def _link_knowledge(text, notes_dir=None):
    """Resolves which notes `text` names and links them -- the same two
    steps server.py's /link route already performs (links.understand then
    links.apply)."""
    found = links.understand(text, notes_dir)
    if not found["ok"]:
        return found
    spoken = links.apply("link", found["notes"], notes_dir)
    return {"ok": True, "notes": found["notes"], "spoken": spoken}


def _morning_review(notes_dir=None, today=None, state=None):
    return reviews.build("morning", notes_dir=notes_dir, today=today, state=state)


def _evening_review(notes_dir=None, today=None, state=None):
    return reviews.build("evening", notes_dir=notes_dir, today=today, state=state)


def _weekly_review(notes_dir=None, today=None, state=None):
    return reviews.build("weekly", notes_dir=notes_dir, today=today, state=state)


def _forgotten_things(notes_dir=None, today=None, state=None):
    return reviews.build("forgotten", notes_dir=notes_dir, today=today, state=state)


def _interpret_insight(insight_id, call_brain, config, notes_dir=None, today=None):
    return interpretation.interpret_by_id(insight_id, call_brain, config, notes_dir=notes_dir, today=today)


# ---- registrations --------------------------------------------------------------

register(Skill(
    id="capture", name="Capture", description="Keep an incoming file and write the one note that stands for it.",
    inputs={"filename": "original file name", "data": "raw file bytes", "notes_dir": "notes root (optional)",
            "meta": "optional capture details (source, url, etc.)"},
    required_context=("notes_dir",), tools=("capture.save_file",),
    allowed_actions=("create_note", "store_source_file"), approval_tier=1,
    output="(record, note_path, capture_info) for the new note",
    failure_handling="raises ValueError for an unreadable type or oversized file; nothing is written then",
    fn=capture.save_file,
))

register(Skill(
    id="process_capture", name="Process Capture",
    description="Interpret and classify the notes waiting in the inbox (a model pass over one or more batches).",
    inputs={"call_brain": "model-calling function", "config": "model config", "notes_dir": "notes root (optional)",
            "only_ids": "restrict to these record ids (optional)"},
    required_context=("notes_dir", "call_brain", "config"), tools=("sorting.sort_inbox",),
    allowed_actions=("classify_note", "file_note", "create_relationship"), approval_tier=1,
    output="summary dict: sorted/needs_you/unsorted/not_read ids, models used, links_added",
    failure_handling="a model failure stops the run; nothing already sorted in the batch is undone, "
                      "the rest is left waiting and reported in summary['error']",
    fn=sorting.sort_inbox,
))

register(Skill(
    id="sort_memory", name="Sort Memory",
    description="Apply your decision to a single sorted/unsorted note: confirm, move, act, treat as a thought, "
                 "or send back to the inbox.",
    inputs={"record_id": "the note's id", "action": "confirm|move|act|thought|inbox", "home": "target home (for move)",
            "notes_dir": "notes root (optional)"},
    required_context=("notes_dir",), tools=("sorting.decide_for_you",),
    allowed_actions=("file_note",), approval_tier=1,
    output="the updated record",
    failure_handling="raises ValueError if the note no longer exists",
    fn=sorting.decide_for_you,
))

register(Skill(
    id="link_knowledge", name="Link Knowledge",
    description="Find the notes named in a request and link them to each other.",
    inputs={"text": "e.g. \"link Iceland trip and packing list\"", "notes_dir": "notes root (optional)"},
    required_context=("notes_dir",), tools=("links.understand", "links.apply"),
    allowed_actions=("create_relationship",), approval_tier=1,
    output="{'ok': True, 'notes': [...], 'spoken': ...} or {'ok': False, 'spoken': ..., ...} if the notes couldn't be resolved",
    failure_handling="never raises for an unresolved reference; returns ok:False with a spoken explanation instead",
    fn=_link_knowledge,
))

register(Skill(
    id="morning_review", name="Morning Review",
    description="What matters today: overdue and due items, today's events, what could become a problem, waiting-fors.",
    inputs={"notes_dir": "notes root (optional)", "today": "override date (optional)", "state": "review state (optional)"},
    required_context=("notes_dir",), tools=("reviews.build",),
    allowed_actions=(), approval_tier=0,
    output="{'title', 'sections': [...], 'spoken', 'questions'}",
    failure_handling="none beyond the default exception envelope; this is a read-only report",
    fn=_morning_review,
))

register(Skill(
    id="evening_review", name="Evening Review",
    description="What happened today, what you promised, what's needed tomorrow, what remains unresolved.",
    inputs={"notes_dir": "notes root (optional)", "today": "override date (optional)", "state": "review state (optional)"},
    required_context=("notes_dir",), tools=("reviews.build",),
    allowed_actions=(), approval_tier=0,
    output="{'title', 'sections': [...], 'spoken', 'questions'}",
    failure_handling="none beyond the default exception envelope; this is a read-only report",
    fn=_evening_review,
))

register(Skill(
    id="weekly_review", name="Weekly Review",
    description="Projects, commitments, waiting items, stale information, decisions, upcoming calendar for the week.",
    inputs={"notes_dir": "notes root (optional)", "today": "override date (optional)", "state": "review state (optional)"},
    required_context=("notes_dir",), tools=("reviews.build",),
    allowed_actions=(), approval_tier=0,
    output="{'title', 'sections': [...], 'spoken', 'questions'}",
    failure_handling="none beyond the default exception envelope; this is a read-only report",
    fn=_weekly_review,
))

register(Skill(
    id="forgotten_things", name="Forgotten Things",
    description="Old commitments, overdue tasks, unresolved waiting items, inactive projects, repeated-but-never-done things.",
    inputs={"notes_dir": "notes root (optional)", "today": "override date (optional)", "state": "review state (optional)"},
    required_context=("notes_dir",), tools=("reviews.build",),
    allowed_actions=(), approval_tier=0,
    output="{'title', 'sections': [...], 'spoken', 'questions'}",
    failure_handling="none beyond the default exception envelope; this is a read-only report",
    fn=_forgotten_things,
))

register(Skill(
    id="knowledge_maintenance", name="Knowledge Maintenance",
    description="Detect duplicates, archive candidates, unconfirmed low-confidence filings, and unconnected notes.",
    inputs={"notes_dir": "notes root (optional)", "today": "override date (optional)"},
    required_context=("notes_dir",), tools=("maintenance.report",),
    allowed_actions=(), approval_tier=0,
    output="{'duplicates', 'archive', 'second_look', 'unconnected', 'spoken'}",
    failure_handling="none beyond the default exception envelope; this is a read-only report "
                      "(applying a suggestion is a separate, not-yet-registered operation: maintenance.apply)",
    fn=maintenance.report,
))

register(Skill(
    id="decision_insight", name="Decision Insight (foundation)",
    description="Surfaces deterministic, evidence-backed observations -- stalled projects, slipping "
                "loops -- with no AI interpretation and no changes to any data (5.4.1 foundation; "
                "AI-assisted interpretation is 5.4.2, not yet built).",
    inputs={"notes_dir": "notes root (optional)", "today": "override date (optional)"},
    required_context=("notes_dir",), tools=("insight.report",),
    allowed_actions=(), approval_tier=0,
    output="{'insights': [...], 'spoken': ...} -- read-only; see insight.py",
    failure_handling="none beyond the default exception envelope; this is a read-only report",
    fn=insight.report,
))

register(Skill(
    id="interpret_insight", name="Interpret Insight (5.4.2)",
    description="Suggests a hedged, labelled possible meaning for one existing 5.4.1 Insight, from its "
                "own evidence only. Never presents the interpretation as fact, never recommends an "
                "action, never modifies a record; a model failure never affects the underlying "
                "deterministic Insight, which is recomputed the same way with or without this. See "
                "interpretation.py.",
    inputs={"insight_id": "an Insight's own id, from insight.detect()/report()",
            "call_brain": "model-calling function", "config": "model config",
            "notes_dir": "notes root (optional)", "today": "override date (optional)"},
    required_context=("notes_dir", "call_brain", "config"), tools=("interpretation.interpret",),
    allowed_actions=(), approval_tier=0,
    output="{'source_insight', 'interpretation', 'confidence', 'model', 'status', ...} -- see interpretation.py",
    failure_handling="never raises; a model/parsing/policy failure comes back as a 'status' other than "
                      "'ok' with a plain-English 'error', and never touches a record",
    fn=_interpret_insight,
))

register(Skill(
    id="search_sources", name="Search Sources (5.6.1)",
    description="Search your connected external accounts (read-only) and say where each result came from. "
                "Which accounts are searched is decided by fixed rules (named account/group -> purpose match -> "
                "main/default -> 'all' only when asked), never by a model; a narrow search that finds nothing "
                "offers to widen instead of widening. Partial failures are named per account. Nothing is sent to "
                "a model, and nothing is sent, changed or deleted at the provider. See apps/search.py.",
    inputs={"query": "words to look for", "accounts": "account ids or labels (optional)",
            "group": "a group name (optional)", "scope": "'default' or 'all' (optional)",
            "provider": "limit to one provider id (optional)", "limit": "1-50 results (optional, default 10)",
            "since": "ISO date (optional)", "until": "ISO date (optional)", "notes_dir": "notes root (optional)"},
    required_context=("notes_dir",), tools=("apps.search.run", "apps.connections.search_with_results"),
    allowed_actions=(), approval_tier=0,
    output="{'ok', 'status', 'spoken', 'routing', 'accounts', 'results', 'counts', 'partial', 'widen_offer'?, "
           "'error'?} -- status is results|no_results|partial|failed|nothing_to_search|no_sources|invalid",
    failure_handling="never raises for an expected problem: an invalid request, an empty provider registry or a "
                     "failing account comes back as a status with a plain reason; one account failing never "
                     "hides the others' results",
    fn=app_search.search_sources,
))

register(Skill(
    id="prepare_for_meeting", name="Prepare for Meeting",
    description="Combine a calendar event with relevant memory, previous meetings, email, tasks and decisions "
                 "into meeting context. Declared only: no calendar or email integration exists yet "
                 "(planned for 5.5.0+).",
    inputs={}, required_context=(), tools=(), allowed_actions=(), approval_tier=0,
    output="not implemented", failure_handling="not implemented",
    fn=None,
))

register(Skill(
    id="process_email", name="Process Email",
    description="Identify potential tasks, commitments, decisions, projects and people in an email. "
                 "Declared only: no email integration exists yet (planned for 5.5.0+).",
    inputs={}, required_context=(), tools=(), allowed_actions=(), approval_tier=0,
    output="not implemented", failure_handling="not implemented",
    fn=None,
))
