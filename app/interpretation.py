"""
interpretation.py, 5.4.2: AI-assisted interpretation of 5.4.1's observations.

Part of the 5.4.0 Insight / Decision Intelligence release:
    5.4.1  the deterministic foundation (insight.py): evidence -> observation.
           No AI call, no interpretation. Unmodified by this delivery.
    5.4.2  this delivery: observation -> possible interpretation, via one
           constrained model call, never presented as fact.

Vocabulary (insight.py's, unchanged, extended by one more term):
    Evidence         something directly supported by stored data.
    Observation      a deterministic conclusion derived from it (insight.py).
    Interpretation   a higher-level explanation of what the observation might
                     mean -- THIS module's job, and only this module's. It is
                     always a hypothesis, never a fact, and it is always
                     clearly labelled as such.

The architectural boundary this module must never cross:
    insight.py determines what the stored evidence supports (deterministic,
    no AI). This module may SUGGEST what that observation could mean, but
    must never turn the suggestion into a fact, and must never ask the model
    to redo insight.py's own detection work. The model is given a finished
    Insight and its (already minimal) evidence -- id/title/date only, no raw
    note text -- and asked for one thing: a labelled, hedged interpretation
    of what is already there. It never sees the notes directory, the full
    record store, or anything not already surfaced by insight.py.

Confidence: reuses knowledge.CONFIDENCE verbatim, like insight.py -- no
second vocabulary. An AI interpretation is only ever labelled UNCERTAIN or
NEEDS_CONFIRMATION (never CERTAIN or LIKELY, which are reserved for
insight.py's own deterministic observations): a model's fluency is not
evidence, so its output is never allowed to claim insight.py's level of
confidence. Any confidence value the model returns that isn't one of these
two words is silently downgraded to NEEDS_CONFIRMATION, not rejected --
merely sounding certain is never treated as a communication failure.

Model call: no new provider, no new client. This calls whatever `call_brain`
the caller already has (server.call_brain in production; sorting.sort_inbox
and skills.py's "process_capture" skill take the exact same kind of
dependency-injected callable) -- `call_brain(config, messages)`, the same
two-argument shape sorting.py already relies on so this also works against
the test suite's StandIn model. No capability/check kwargs are passed here:
adding a new required capability class or a new validate.py check for one
narrow use is exactly the kind of second abstraction the 5.4.2 brief asks
this module not to build. If the caller's call_brain understands
capability="TOOL" (server.call_brain does), it gets a JSON-friendly model
for free; if not, the JSON is extracted from whatever text comes back
(_parse_reply, mirroring sorting.parse_reply's own ``` fence handling).

Privacy: nothing here logs a raw prompt, a raw evidence packet, or a raw
model reply into activity.jsonl. The one activity event this module writes
(_log_interpreted, event "insight_interpreted") carries only ids, status,
confidence and a model name -- the same discipline skills.py's "skill_run"
logging already applies to every other skill.

Human agency: this module is informational only. Nothing it returns is ever
applied to a record, a project, a loop, or anything else -- there is no
write path here at all, only interpret() and its read-only helpers. No
approval framework, no action recommendations, no autonomous loop. See


No new AI provider. No new confidence vocabulary. No new provenance system.
No new persistence. No autonomous action of any kind. Standard library plus
Jarvis's own existing modules only.
"""

import json
import re

import insight
import knowledge
import records
import reliability
import validate

CONFIDENCE = knowledge.CONFIDENCE            # reused verbatim, never redefined
_CERTAIN, _LIKELY, UNCERTAIN, NEEDS_CONFIRMATION = CONFIDENCE
ALLOWED_AI_CONFIDENCE = (UNCERTAIN, NEEDS_CONFIRMATION)   # AI output may never claim CERTAIN/LIKELY

SOURCE = "interpretation.interpret"

# What every AI interpretation is labelled as, wherever it is shown: never a fact, never a record.
LABEL = "AI interpretation -- a possibility, not a fact"

INSUFFICIENT_EVIDENCE_TEXT = "There is insufficient evidence to determine what this observation means."

# Language that treats a hypothesis as an established fact rather than a
# possibility -- downgraded (never trusted at face value), not rejected;
# merely sounding certain is not itself a reason to discard an otherwise
# well-formed interpretation.
ASSERTIVE_RE = re.compile(
    r"\b(definitely|certainly|clearly (?:shows|means|proves)|this proves|undeniably|without (?:a )?doubt|"
    r"is (?:the reason|why) this|has (?:definitely|certainly))\b", re.I)

SYSTEM_PROMPT = (
    "You interpret ONE already-detected observation about the user's own records for a personal "
    "assistant called Jarvis. You are not detecting anything yourself -- the observation and its "
    "evidence were already established deterministically, before you were called, and are given to "
    "you below. Your only job is to suggest what that observation might mean.\n\n"
    "Rules, all mandatory:\n"
    "1. Keep evidence and inference clearly separate. The evidence is a fact; your interpretation is "
    "a guess about its cause or meaning, not a fact.\n"
    "2. Never present your interpretation as established, certain, or already known. Use hedging "
    "language (\"may\", \"might\", \"could suggest\", \"one possibility is\").\n"
    "3. Offer only a plausible interpretation, not a decision or a conclusion.\n"
    "4. If the evidence given genuinely isn't enough to say anything meaningful, say so plainly -- set "
    "\"insufficient_evidence\": true. That is a good, complete answer, not a failure.\n"
    "5. Never invent facts, dates, people, or details that are not in the evidence given to you.\n"
    "6. Never recommend or suggest any action (archiving, deleting, contacting someone, changing a "
    "deadline, or anything else). You are explaining a possible meaning, not proposing what to do.\n"
    "7. Preserve uncertainty throughout -- do not resolve it for the sake of sounding useful.\n"
    "8. Base your interpretation ONLY on the evidence supplied below. Do not assume you know anything "
    "else about the user.\n"
    "9. Reply with ONLY one JSON object, no other text: "
    "{\"interpretation\": \"...\", \"confidence\": \"uncertain\"|\"needs_confirmation\", "
    "\"insufficient_evidence\": true|false, \"question\": \"...\", \"review_area\": \"...\"}. "
    "\"question\" and \"review_area\" are optional.\n"
    "10. Keep \"interpretation\" to one or two plain sentences. No preamble, no restating the evidence.\n"
    "11. \"question\" is one open question the user might ask themselves (not a recommendation). "
    "\"review_area\" names a topic or record the user may want to look at again, in a few words -- "
    "an area, not an action to take.\n"
    "12. If \"related_observations\" are given, you may mention a possible relationship between them and "
    "this observation, hedged like everything else; they are other already-detected observations that "
    "share evidence records, nothing more."
)


def _evidence_packet(ins, related=None):
    """The deliberately constrained payload sent to the model: the Insight's
    own already-minimal evidence (id/title/date -- insight.py never stores
    raw note text either), plus the fields needed to interpret it. Nothing
    else from the notes directory or the record store is ever included."""
    def ev(e):
        out = {"id": e.get("id"), "title": e.get("title"), "date": e.get("date")}
        if e.get("detail"):                 # 5.4.9: a short factual detail ("due date moved 3 times")
            out["detail"] = e["detail"]
        return out
    packet = {
        "observation": ins["summary"],
        "category": ins["category"],
        "insight_type": ins["type"],
        "observation_confidence": ins["confidence"],
        "evidence": [ev(e) for e in ins.get("evidence", [])],
    }
    if related:                             # other Insights sharing evidence records: type + observation only
        packet["related_observations"] = [{"insight_type": r["type"], "observation": r["summary"]}
                                          for r in related][:3]
    return packet


def _parse_reply(text):
    """The model's JSON object, even wrapped in ``` fences or a sentence,
    mirroring sorting.parse_reply's own tolerance. Raises ValueError if
    there's no usable JSON object at all."""
    import reliability
    return reliability.extract_json(text)


def _confidence_from(raw):
    """Only UNCERTAIN or NEEDS_CONFIRMATION ever leaves this module for an
    AI interpretation. Anything else the model returns (CERTAIN, LIKELY, a
    typo, a missing field) is silently downgraded -- a model sounding sure
    of itself is never treated as evidence that it is."""
    c = raw.get("confidence")
    if isinstance(c, str):
        c = c.strip().lower()
    return c if c in ALLOWED_AI_CONFIDENCE else NEEDS_CONFIRMATION


def _clean_interpretation(raw):
    """-> (text, confidence, status, reason). Never returns a raw, unchecked
    string. A reply that claims an action (validate.CLAIM_RE -- the exact
    check Jarvis already applies to every model answer, the "the
    model only talks") is rejected outright, not merely downgraded: an
    interpretation recommending or claiming an action is not a communication
    problem, it's a boundary violation, and 5.4.2 forbids it absolutely."""
    interp = raw.get("interpretation")
    insufficient_flag = raw.get("insufficient_evidence") is True
    if isinstance(interp, str) and interp.strip():
        text = interp.strip()
        if validate.CLAIM_RE.search(text):
            return None, None, "rejected", "the reply claimed an action, which an interpretation may never do"
        return text, _confidence_from(raw), "ok", None
    if insufficient_flag:
        return INSUFFICIENT_EVIDENCE_TEXT, NEEDS_CONFIRMATION, "ok", None
    return None, None, "invalid_response", "reply had no usable 'interpretation' text"


OPTIONAL_MAX = 240


def _optional_text(raw, key):
    """`question` / `review_area`: optional, plain text, short. Anything else
    -- wrong type, empty, over-long, or claiming an action -- is dropped, not
    an error: the interpretation itself stands or falls on its own text."""
    v = raw.get(key)
    if not isinstance(v, str):
        return None
    v = v.strip()
    if not v or len(v) > OPTIONAL_MAX or validate.CLAIM_RE.search(v):
        return None
    return v


def _log_interpreted(insight_id, status, confidence, model, notes_dir=None):
    # Metadata only -- never the evidence packet, the prompt or the model's
    # own words. Mirrors skills.py's own "no raw content" discipline for
    # activity.jsonl. Logging can never break an interpretation.
    try:
        import activity
        activity.log("insight_interpreted", notes_dir=notes_dir, note=insight_id, origin="ai_suggested",
                      confidence=confidence, source_insight=insight_id, status=status, model=model)
    except Exception:
        pass


def interpret(insight_obj, call_brain, config, notes_dir=None, related=None):
    """Given one 5.4.1 Insight (as returned by insight.detect()/report()),
    produces a possible interpretation via one constrained model call.

    Never raises. A model failure, a malformed reply, missing evidence, or
    a disallowed reply all come back as a clearly-failed result here -- they
    never propagate, and they never affect the underlying deterministic
    Insight, which exists and is usable regardless of whether this succeeds.

    Returns a dict with at least:
        source_insight    the Insight's own id (provenance: what this
                           interprets)
        insight_type, observation, evidence_refs   echoed from the Insight,
                           not duplicated in full (evidence_refs is ids only)
        interpretation     the hedged text, or None if this failed
        confidence          "uncertain" | "needs_confirmation" | None
        model               which model produced it, or None
        generated_at        this call's own timestamp
        provenance           the exact primitive that produced this (SOURCE)
        status               "ok" | "no_evidence" | "unavailable" |
                             "invalid_response" | "rejected"
        error                a plain-English reason, when status != "ok"
    """
    base = {
        "source_insight": insight_obj.get("id"),
        "insight_type": insight_obj.get("type"),
        "observation": insight_obj.get("summary"),
        "evidence_refs": [e["id"] for e in insight_obj.get("evidence", []) if e.get("id")],
        "interpretation": None,
        "question": None,
        "review_area": None,
        "label": LABEL,
        "confidence": None,
        "model": None,
        "generated_at": records.now_iso(),
        "provenance": SOURCE,
        "status": None,
        "error": None,
    }

    if not insight_obj.get("evidence"):
        result = {**base, "status": "no_evidence", "error": "this insight has no evidence to interpret"}
        _log_interpreted(base["source_insight"], result["status"], None, None, notes_dir)
        return result

    # An observation built on a private (local-only) note -- a phone capture
    # -- is never sent to a cloud model, not even as a title.
    if notes_dir:
        try:
            recs, _ = records.load_all(notes_dir)
        except (OSError, ValueError):
            recs = {}
        if any(records.is_local_only(recs.get(i)) for i in base["evidence_refs"]):
            result = {**base, "status": "private", "error": "This observation involves a private entry (kept off "
                      "the cloud AI), so no AI interpretation was asked for. The observation stands as it is."}
            _log_interpreted(base["source_insight"], result["status"], None, None, notes_dir)
            return result

    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(_evidence_packet(insight_obj, related), ensure_ascii=False)},
    ]

    try:
        # 5.4.7: one repair round if the reply isn't the JSON object asked for
        r = reliability.structured_call(call_brain, config, messages, {})
    except Exception as e:                                    # model unavailable/timeout/refusal/etc.
        result = {**base, "status": "unavailable", "error": f"{type(e).__name__}: {e}"}
        _log_interpreted(base["source_insight"], result["status"], None, None, notes_dir)
        return result

    model_used = r["model"]
    if not r["ok"]:
        result = {**base, "status": "invalid_response", "error": "; ".join(r["problems"]), "model": model_used}
        _log_interpreted(base["source_insight"], result["status"], None, model_used, notes_dir)
        return result
    raw = r["data"]

    text, confidence, status, reason = _clean_interpretation(raw)
    if status != "ok":
        result = {**base, "status": status, "error": reason, "model": model_used}
        _log_interpreted(base["source_insight"], result["status"], None, model_used, notes_dir)
        return result

    flagged = bool(ASSERTIVE_RE.search(text))                 # noted, not rejected -- confidence is
    result = {**base, "interpretation": text, "confidence": confidence, "model": model_used, "status": "ok"}
    if text != INSUFFICIENT_EVIDENCE_TEXT:      # a question/area only accompany a real interpretation
        result["question"] = _optional_text(raw, "question")
        result["review_area"] = _optional_text(raw, "review_area")
    if flagged:
        result["flag"] = "assertive_language"                 # already forced to uncertain/needs_confirmation
    _log_interpreted(base["source_insight"], result["status"], confidence, model_used, notes_dir)
    return result


def interpret_by_id(insight_id, call_brain, config, notes_dir=None, today=None):
    """Recomputes today's Insights (no persistence, exactly like insight.py
    itself) and interprets the one matching `insight_id`. Returns the same
    shape as interpret(), or a "not_found" status if no current Insight has
    that id (e.g. it has already resolved itself since it was last seen)."""
    insights = insight.detect(None, notes_dir, today)
    match = next((i for i in insights if i["id"] == insight_id), None)
    if match is None:
        return {"source_insight": insight_id, "insight_type": None, "observation": None,
                "evidence_refs": [], "interpretation": None, "question": None, "review_area": None,
                "label": LABEL, "confidence": None, "model": None,
                "generated_at": records.now_iso(), "provenance": SOURCE,
                "status": "not_found", "error": f"no current insight with id {insight_id!r}"}
    mine = {e["id"] for e in match.get("evidence", []) if e.get("id")}
    related = [i for i in insights if i["id"] != match["id"]
               and mine & {e["id"] for e in i.get("evidence", []) if e.get("id")}]
    return interpret(match, call_brain, config, notes_dir=notes_dir, related=related)
