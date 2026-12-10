"""
insight.py, 5.4.1: the Insight Foundation.

Part of the 5.4.0 Insight / Decision Intelligence release:
    5.4.0 the release target: decision intelligence and drift detection
    5.4.1  this delivery: a deterministic Insight layer -- evidence ->
           observation, with no interpretation and no new AI call
    5.4.2  (a later, separate delivery): AI-assisted interpretation of these
           observations -- observation -> interpretation. NOT built here.

5.4.9 adds two types derived from existing loop/history/review-state data
(repeated_decision, repeated_postponement) and a consistent structure for
every Insight (type / subject / observation / evidence / confidence / dates);
the rules below still hold for all four types.

Vocabulary, deliberately narrow:
    Evidence        something directly supported by stored data
                    ("Project X has no recorded activity for 18 days")
    Observation     a deterministic conclusion derived from that evidence
                    ("Project X appears inactive")
    Interpretation  a higher-level explanation of what the observation might
                    mean ("Project X may have lost priority") -- 5.4.2's
                    job, not this module's. insight.py never produces one,
                    and never makes a model call.

This module does not detect anything itself. Jarvis already has deterministic
detectors -- patterns.stalled() (2+ active projects untouched 30+ days) and
patterns.slipping() (a loop whose due date has been moved 2+ times) -- and
this module only adapts their existing output into a small, common Insight
shape with confidence and provenance, so a Skill, a Review section, or (in
5.4.2) an interpretation layer can consume it uniformly. Their thresholds,
their readiness gate (patterns.readiness(): nothing is called a pattern
below MIN_NOTES/MIN_SPAN_DAYS of history) and their evidence lists are
reused exactly as they stand -- see _stalled_project()/_slipping_loop()
below. Nothing here reimplements patterns.py's algorithms.

Confidence is knowledge.CONFIDENCE, unchanged: certain / likely / uncertain /
needs_confirmation. No second vocabulary is created. "Certain" is reserved
for a plain count straight from recorded history (a due date literally
moved twice); "likely" is used where the detector's own conclusion is a
strong but interpretive step beyond the raw fact (inactivity in the records
is certain; that a project has genuinely "stalled" in the user's real life
is not the same claim). See the docstrings on each detector below.

Provenance is the same "it points back at a record id" convention every
other module already uses (patterns.py's own evidence lists, reviews.py's
forgotten-sections, maintenance.py's suggestions) -- not a new database.
An Insight never carries raw note text, only ids/titles/dates, exactly like
patterns.py's own evidence shape.

Insights are DERIVED, not persisted: detect() recomputes them from current
records every time it's called, exactly like patterns.detect() and
maintenance.report() already do. There is deliberately no insight_state.json
in 5.4.1 -- nothing here yet needs acknowledgement, dismissal or lifecycle
tracking, so no persistence was added
reasoning). If a later delivery needs that, it should follow maintenance.py's
load_state/save_state convention rather than invent a new one.

No AI call. No new confidence vocabulary. No new provenance system. No new
persistence. Standard library plus Jarvis's own existing modules only.
"""

import datetime
import re
from dataclasses import dataclass

import knowledge
import patterns
import records

CONFIDENCE = knowledge.CONFIDENCE      # reused verbatim, never redefined
CERTAIN, LIKELY, UNCERTAIN, NEEDS_CONFIRMATION = CONFIDENCE


@dataclass(frozen=True)
class InsightType:
    """One registered deterministic detector. Mirrors skills.Skill /
    routines.Routine's own shape: metadata plus a callable, nothing more."""
    id: str
    name: str
    description: str
    category: str            # what the insight is about, e.g. "project", "loop"
    evidence_source: str     # the existing primitive(s) this adapts -- documentation only
    confidence_rule: str     # one line: how confidence is chosen for this type
    fn: callable              # (notes_dir, today) -> list of Insight dicts (see _insight())


_REGISTRY = {}


def register(insight_type):
    _REGISTRY[insight_type.id] = insight_type
    return insight_type


def list_types():
    """All registered insight types, sorted by id."""
    return [t for _, t in sorted(_REGISTRY.items())]


def get(type_id):
    """The InsightType for `type_id`, or None if no such id is registered."""
    return _REGISTRY.get(type_id)


def _insight(type_id, category, summary, evidence, confidence, source, weight=1, subject=None, prompt=None):
    """One Insight: an evidence-backed, deterministic observation. Never
    holds raw note text -- only ids, titles (already surfaced elsewhere in
    Jarvis), dates and a short factual `detail`, the same evidence shape
    patterns.py already uses.

    5.4.9 structure (every type, consistently): type / subject / observation
    (== summary, kept under both names) / evidence / confidence / dates (first
    and last evidence dates) / created_at (== at). `prompt` is a fixed,
    non-AI question to consider -- wording per type, never advice."""
    if confidence not in CONFIDENCE:
        raise ValueError(f"not a recognised confidence word: {confidence!r}")
    ids = sorted(e["id"] for e in evidence if e.get("id"))
    days = sorted(e["date"] for e in evidence if e.get("date"))
    return {
        "id": f"{type_id}:" + (",".join(ids) if ids else "none"),
        "type": type_id,
        "category": category,
        "subject": subject,
        "summary": summary,
        "observation": summary,
        "evidence": evidence,
        "confidence": confidence,
        "source": source,          # provenance: which existing primitive produced this
        "weight": weight,
        "dates": {"first": days[0] if days else None, "last": days[-1] if days else None},
        "prompt": prompt,
        "at": records.now_iso(),
        "created_at": records.now_iso(),
    }


def _ev(item, detail=None):
    """One evidence entry: record id, title, date, plus an optional short
    factual detail ("open since ...", "due date moved 3 times")."""
    e = {"id": item["id"], "title": item["title"], "date": item["date"].isoformat()}
    if detail:
        e["detail"] = detail
    return e


# ---- detectors: adapt existing output, never reimplement it ------------------

def _stalled_project(notes_dir=None, today=None):
    """Adapts patterns.stalled() -- unchanged, not reimplemented. It only
    fires once 2+ active projects have gone quiet for a month or more
    (patterns.STALL_PROJECTS), and only once there's enough overall history
    for a pattern to mean anything (patterns.readiness()); both thresholds
    are reused exactly, not loosened or reimplemented here.

    One Insight per call when it fires: patterns.stalled() itself returns a
    single aggregate line covering every currently-stalled project, not one
    per project. Adapted as-is -- splitting it here would mean re-deriving
    which projects qualify, i.e. reimplementing the detector, which this
    module deliberately does not do.

    Confidence: LIKELY, not CERTAIN. "No activity recorded for 30+ days" is
    a certain fact; "the project appears stalled" is an interpretive step
    beyond it (the user may simply not have needed to touch it) -- so this
    stays a strong, evidence-backed observation, not an absolute one."""
    today = today or datetime.date.today()
    items = patterns._notes(notes_dir, today)
    if not patterns.readiness(items, today)["ready"]:
        return []
    found = patterns.stalled(notes_dir, today)
    if not found:
        return []
    p = found[0]
    ev = []
    for e in p["evidence"]:              # patterns' own evidence, plus how long it has been quiet
        d = patterns._date(e.get("date"))
        ev.append(dict(e, detail=f"no recorded activity for {(today - d).days} days") if d else dict(e))
    return [_insight("stalled_project", "project", p["line"], ev, LIKELY, "patterns.stalled",
                      weight=p["weight"], subject="active projects with no recent activity",
                      prompt="Is there a next step, or a decision, that hasn't been settled on these?")]


def _slipping_loop(notes_dir=None, today=None):
    """Adapts patterns.slipping() -- unchanged, not reimplemented. It fires
    per loop whose due date has been moved 2+ times (patterns.SLIP_MOVES),
    gated behind the same readiness check as every other pattern. One
    Insight per slipping loop (patterns.slipping() already returns one
    entry per loop, so no aggregation is needed here).

    Confidence: CERTAIN. "This loop's due date has been moved twice" is a
    plain count straight from the loop's own recorded history -- there is
    no interpretive step between the evidence and the observation; slipping
    IS the fact, not a conclusion drawn from it."""
    today = today or datetime.date.today()
    items = patterns._notes(notes_dir, today)
    if not patterns.readiness(items, today)["ready"]:
        return []
    out = []
    for p in patterns.slipping(items):
        ev = [dict(e, detail=f"due date moved {p['weight']} times") for e in p["evidence"]]
        out.append(_insight("slipping_loop", "loop", p["line"], ev, CERTAIN, "patterns.slipping",
                             weight=p["weight"], subject=p["evidence"][0]["title"] if p["evidence"] else None,
                             prompt="Is the date the issue, or is something about the task itself unresolved?"))
    return out


# ---- 5.4.9 detectors: recurrence evidence, derived from existing records ------------
# Same rules as the two above: gated behind patterns.readiness(), no AI, no
# persistence, evidence is record ids/titles/dates plus a short factual detail.
# They read the loop/history/review-state fields that loops.py, records.py and
# reviews.py already maintain -- no new memory system, no note-text scanning.

DECISION_MIN_RECORDS = 2      # the same open decision noted in 2+ records...
DECISION_MIN_DAYS = 2         # ...on 2+ different days
POSTPONE_MIN_SIGNALS = 3      # postponement signals on one item, in total...
POSTPONE_MIN_KINDS = 2        # ...from at least 2 different kinds of signal
WAITING_STALE_DAYS = 14

_STOP = {"about", "with", "from", "that", "this", "what", "which", "should", "would", "could", "whether",
         "decide", "decision", "choose", "need", "have", "into", "than", "then", "them", "they", "will",
         "does", "when", "where", "there", "their", "your", "still", "some", "more", "make"}


def _title_words(title):
    return {w for w in re.findall(r"[a-z0-9]+", (title or "").lower()) if len(w) >= 4 and w not in _STOP}


def _keys(n):
    """(themes, entities) a note's checked reading mentions, lower-case -> as written."""
    v = n["v"]

    def grab(fields):
        out = {}
        for f in fields:
            for x in v.get(f, []) or []:
                if isinstance(x, str) and x.strip():
                    out.setdefault(x.strip().lower(), x.strip())
        return out
    return grab(("themes",)), grab(("people", "places", "organisations"))


def _open_loop(n, kind=None):
    loop = n["sc"].get("loop") or {}
    if loop.get("state") != "open" or (kind and loop.get("kind") != kind):
        return None
    return loop


def _related(a, b):
    """Two open decisions are 'closely related' when they share a theme, or
    share a person/place/organisation plus a title word, or share 2+ title
    words. Deliberately conservative: a weak link is no link."""
    (ta, ea), (tb, eb) = _keys(a), _keys(b)
    common = _title_words(a["title"]) & _title_words(b["title"])
    return bool(set(ta) & set(tb)) or (bool(set(ea) & set(eb)) and bool(common)) or len(common) >= 2


def _subject_of(group):
    counts = {}
    for n in group:
        themes, ents = _keys(n)
        for k, name in list(themes.items()) + list(ents.items()):
            counts.setdefault(k, [name, 0])[1] += 1
    shared = sorted(((c, name) for name, c in counts.values() if c >= 2), key=lambda t: (-t[0], t[1]))
    if shared:
        return shared[0][1]
    words = {}
    for n in group:
        for w in _title_words(n["title"]):
            words[w] = words.get(w, 0) + 1
    common = sorted(w for w, c in words.items() if c >= 2)
    return " ".join(common[:3]) if common else group[0]["title"]


def _repeated_decision(notes_dir=None, today=None):
    """Open 'to decide' loops that keep turning up: 2+ records on 2+ days
    about the same or a closely related decision, none resolved. Says only
    that it has resurfaced -- never which option to pick.

    Confidence: LIKELY with 3+ records, UNCERTAIN with 2 -- that each record
    is unresolved is recorded fact, but that they are *the same* decision is
    inferred from shared themes/names/title words."""
    today = today or datetime.date.today()
    items = patterns._notes(notes_dir, today)
    if not patterns.readiness(items, today)["ready"]:
        return []
    cands = [n for n in items if _open_loop(n, "to decide")]
    parent = list(range(len(cands)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(len(cands)):
        for j in range(i + 1, len(cands)):
            if _related(cands[i], cands[j]):
                parent[find(i)] = find(j)
    groups = {}
    for i, n in enumerate(cands):
        groups.setdefault(find(i), []).append(n)
    out = []
    for g in groups.values():
        days = {n["date"] for n in g}
        if len(g) < DECISION_MIN_RECORDS or len(days) < DECISION_MIN_DAYS:
            continue
        g.sort(key=lambda n: n["date"])
        g = g[:patterns.EVIDENCE_MAX]
        subject = _subject_of(g)
        ev = [_ev(n, f"open decision, noted {patterns._fmt(n['date'])}") for n in g]
        out.append(_insight(
            "repeated_decision", "decision",
            f"A decision about '{subject}' has resurfaced in {len(g)} notes across {len(days)} days "
            f"without being resolved (first noted {patterns._fmt(g[0]['date'])}).",
            ev, LIKELY if len(g) >= 3 else UNCERTAIN, "loops (open 'to decide' loops)", weight=len(g),
            subject=subject, prompt="Is there an option, or a piece of information, still missing?"))
    return out


def _repeated_postponement(notes_dir=None, today=None):
    """One open item that keeps being put off, by the recorded signals Jarvis
    already keeps: its due date moved, the forgotten-check raised it, it was
    reopened, or it has been 'waiting' a long time. Needs 3+ signals from 2+
    different kinds -- one repeated thing alone (which slipping_loop already
    reports) is not enough. Surfaces the pattern, never an action.

    Confidence: LIKELY -- the counts are recorded fact; that the item is
    being 'postponed' is one interpretive step beyond them."""
    today = today or datetime.date.today()
    items = patterns._notes(notes_dir, today)
    if not patterns.readiness(items, today)["ready"]:
        return []
    try:
        import reviews
        raised = reviews.load_state(notes_dir).get("raised", {})
    except Exception:
        raised = {}
    out = []
    for n in items:
        loop = _open_loop(n)
        if not loop:
            continue
        hist = n["sc"].get("history", [])
        sig = {
            "moved": sum(1 for h in hist if h.get("event") == "loop due"),
            "raised": int(raised.get(n["id"], 0) or 0),
            "reopened": sum(1 for h in hist if h.get("event") == "loop reopen"),
        }
        opened = patterns._date(loop.get("opened_at"))
        if loop.get("kind") == "waiting" and opened and (today - opened).days >= WAITING_STALE_DAYS:
            sig["waiting"] = (today - opened).days
        kinds = [k for k, v in sig.items() if v]
        total = sum(1 if k == "waiting" else sig[k] for k in kinds)
        if len(kinds) < POSTPONE_MIN_KINDS or total < POSTPONE_MIN_SIGNALS:
            continue
        parts = []
        if sig["moved"]:
            parts.append(f"its date was moved {sig['moved']} time{'s' if sig['moved'] != 1 else ''}")
        if sig["raised"]:
            parts.append(f"it was raised in the forgotten check {sig['raised']} time{'s' if sig['raised'] != 1 else ''}")
        if sig["reopened"]:
            parts.append(f"it was reopened {sig['reopened']} time{'s' if sig['reopened'] != 1 else ''}")
        if sig.get("waiting"):
            parts.append(f"it has been waiting {sig['waiting']} days")
        out.append(_insight(
            "repeated_postponement", "loop",
            f"'{n['title']}' keeps being put off: " + "; ".join(parts) + ".",
            [_ev(n, "; ".join(parts))], LIKELY, "loops + reviews (loop history, forgotten-check counts)",
            weight=total, subject=n["title"],
            prompt="Is something blocking this, or has what it needed changed?"))
    return out


# ---- registry lookups ----------------------------------------------------------

def detect(type_id=None, notes_dir=None, today=None):
    """Runs one registered type (or, if type_id is None, every registered
    type) and returns its Insights, most significant first. Raises
    ValueError for an unknown type_id -- the same convention loops.py /
    sorting.py use for a bad argument (detect() is a direct call, not a
    headless invocation boundary; skills.py's own unknown/not-implemented
    envelope only applies once this is wrapped as a Skill -- see
    skills.py's "decision_insight" registration)."""
    if type_id is not None:
        t = _REGISTRY.get(type_id)
        if t is None:
            raise ValueError(f"no such insight type: {type_id!r}")
        types = [t]
    else:
        types = list_types()
    out = []
    for t in types:
        out.extend(t.fn(notes_dir, today))
    return sorted(out, key=lambda i: -i["weight"])


def spoken(insights):
    if not insights:
        return "Nothing stands out from what's on record, sir."
    return "From what's on record: " + " ".join(i["summary"] for i in insights[:3])


def report(notes_dir=None, today=None):
    """{"insights": [...], "spoken": ...} -- the shape a Skill or a Review
    section consumes, matching patterns.detect()/maintenance.report()'s own
    return-shape convention."""
    insights = detect(None, notes_dir, today)
    return {"insights": insights, "spoken": spoken(insights)}


# ---- registrations --------------------------------------------------------------

register(InsightType(
    id="stalled_project", name="Stalled project",
    description="Active projects with no recorded activity for a month or more (2 or more of them, "
                "matching patterns.py's own threshold for calling this a pattern at all).",
    category="project", evidence_source="patterns.stalled",
    confidence_rule="LIKELY: inactivity in the records is certain; that the project has genuinely "
                     "stalled is an interpretive step beyond it.",
    fn=_stalled_project,
))

register(InsightType(
    id="slipping_loop", name="Slipping loop",
    description="An open loop (task/waiting/to-decide/to-solve/to-buy) whose due date has been moved "
                "2 or more times.",
    category="loop", evidence_source="patterns.slipping",
    confidence_rule="CERTAIN: a count of recorded date changes, not an inference about the loop's cause.",
    fn=_slipping_loop,
))

register(InsightType(
    id="repeated_decision", name="Repeated unresolved decision",
    description="The same or a closely related open 'to decide' loop noted in 2 or more records on 2 or more "
                "days, none resolved. Says it has resurfaced; never which option to choose.",
    category="decision", evidence_source="loops (open 'to decide' loops)",
    confidence_rule="LIKELY with 3+ records, UNCERTAIN with 2: being unresolved is recorded, being the same "
                     "decision is inferred from shared themes/names/title words.",
    fn=_repeated_decision,
))

register(InsightType(
    id="repeated_postponement", name="Repeated postponement",
    description="An open item with 3 or more postponement signals from at least 2 kinds: due date moved, "
                "raised by the forgotten check, reopened, or waiting 14+ days.",
    category="loop", evidence_source="loops + reviews (loop history, forgotten-check counts)",
    confidence_rule="LIKELY: the signal counts are recorded; that the item is being postponed is one "
                     "interpretive step beyond them.",
    fn=_repeated_postponement,
))
