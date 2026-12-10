"""
Tests for Jarvis 5.4.2: AI-assisted interpretation of 5.4.1's Insights.
Throwaway folders; no live model/API call. Run: python3 test_insight_interpretation.py
"""
import datetime
import json
import tempfile

import activity
import insight
import interpretation
import knowledge
import loops
import records
import skills
import sorting
from testkit import StandIn, reading, make_notes, rec_for

PASS = FAIL = 0


def check(label, ok):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if ok else (PASS, FAIL + 1)
    print(f"  [{'OK' if ok else 'FAIL'}]{'   ' if ok else ' '}{label}")


today = datetime.date(2026, 9, 23)


def ago(days):
    return (today - datetime.timedelta(days=days)).isoformat() + "T09:00:00"


# ---- build a notes folder with enough history for both 5.4.1 insight types ----

N = tempfile.mkdtemp(prefix="jarvis-interp-")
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
for sc in records.load_all(N)[0].values():
    if sc.get("project_meta"):
        for h in sc.get("history", []):
            h["at"] = ago(40)
        sc["created"] = ago(40)
        records.save(sc, N)

INSIGHTS = insight.detect(notes_dir=N, today=today)
by_type = {i["type"]: i for i in INSIGHTS}
STALLED = by_type["stalled_project"]
SLIPPING = by_type["slipping_loop"]


class ScriptedModel:
    """A call_brain-shaped callable (config, messages) -> (reply, model, note),
    used exactly like testkit.StandIn but scripted for interpretation replies."""
    def __init__(self, reply, model="stand-in/interpret-a", raise_exc=None):
        self.reply, self.model, self.raise_exc = reply, model, raise_exc
        self.calls = 0
        self.last_messages = None

    def __call__(self, config, messages):
        self.calls += 1
        self.last_messages = messages
        if self.raise_exc:
            raise self.raise_exc
        return self.reply, self.model, None


def json_reply(**fields):
    return "Here's my reading:\n```json\n" + json.dumps(fields) + "\n```"


print("Test 1: successful interpretation")
model = ScriptedModel(json_reply(interpretation="This may indicate the project has lost priority.",
                                  confidence="needs_confirmation", insufficient_evidence=False))
result = interpretation.interpret(STALLED, model, {}, notes_dir=N)
check("status ok", result["status"] == "ok")
check("interpretation text is the hedged text", result["interpretation"] == "This may indicate the project has lost priority.")
check("confidence is needs_confirmation", result["confidence"] == "needs_confirmation")
check("model name recorded", result["model"] == "stand-in/interpret-a")
check("source_insight matches the Insight's own id", result["source_insight"] == STALLED["id"])
check("insight_type echoed", result["insight_type"] == "stalled_project")
check("evidence_refs are ids only, matching the Insight's own evidence", result["evidence_refs"] == [e["id"] for e in STALLED["evidence"]])
check("provenance names this module's own primitive", result["provenance"] == "interpretation.interpret")
check("a generated_at timestamp is present", bool(result.get("generated_at")))
check("model was called exactly once", model.calls == 1)

print("\nTest 2: evidence boundary -- the model sees only the constrained packet")
sent = json.loads(model.last_messages[1]["content"])
check("no raw note content in what was sent", "text" not in sent and "notes" not in sent)
check("only the Insight's own evidence ids/titles/dates are sent",
      all(set(e) <= {"id", "title", "date", "detail"} and {"id", "title", "date"} <= set(e) for e in sent["evidence"]))  # 5.4.9: + short factual detail
check("the evidence sent matches the Insight's own evidence exactly", sent["evidence"] == STALLED["evidence"])
check("nothing from unrelated notes leaked in", len(sent["evidence"]) == len(STALLED["evidence"]))
check("the observation summary, not raw notes, is what's interpreted", sent["observation"] == STALLED["summary"])

print("\nTest 3: uncertainty -- AI confidence is never CERTAIN or LIKELY")
for bad_conf in ("certain", "likely", "very sure", "", None, 42):
    m = ScriptedModel(json_reply(interpretation="A possible explanation.", confidence=bad_conf))
    r = interpretation.interpret(SLIPPING, m, {}, notes_dir=N)
    check(f"confidence {bad_conf!r} downgraded to needs_confirmation",
          r["status"] == "ok" and r["confidence"] == "needs_confirmation")
for good_conf in ("uncertain", "needs_confirmation"):
    m = ScriptedModel(json_reply(interpretation="A possible explanation.", confidence=good_conf))
    r = interpretation.interpret(SLIPPING, m, {}, notes_dir=N)
    check(f"confidence {good_conf!r} passed through unchanged", r["confidence"] == good_conf)
check("an AI interpretation can never carry the deterministic Insight's own confidence word unchanged"
      " when that word is certain/likely",
      STALLED["confidence"] == "likely" and
      interpretation.interpret(STALLED, ScriptedModel(json_reply(interpretation="x", confidence="likely")), {},
                                notes_dir=N)["confidence"] == "needs_confirmation")

print("\nTest 4: insufficient evidence is a valid, successful result")
m = ScriptedModel(json_reply(interpretation="", confidence="uncertain", insufficient_evidence=True))
r = interpretation.interpret(STALLED, m, {}, notes_dir=N)
check("status ok (not a failure)", r["status"] == "ok")
check("a plain insufficient-evidence sentence is returned", r["interpretation"] == interpretation.INSUFFICIENT_EVIDENCE_TEXT)
check("confidence is needs_confirmation", r["confidence"] == "needs_confirmation")

print("\nTest 5: hallucination / unsupported-claim handling")
m = ScriptedModel(json_reply(interpretation="I've deleted this project for you.", confidence="uncertain"))
r = interpretation.interpret(STALLED, m, {}, notes_dir=N)
check("a claimed action is rejected outright, not passed through", r["status"] == "rejected")
check("no interpretation text leaks through on rejection", r["interpretation"] is None)
check("no confidence is attached to a rejected reply", r["confidence"] is None)
m2 = ScriptedModel(json_reply(interpretation="This definitely proves the user has abandoned the project.",
                               confidence="needs_confirmation"))
r2 = interpretation.interpret(STALLED, m2, {}, notes_dir=N)
check("assertive language is flagged, not silently trusted", r2.get("flag") == "assertive_language")
check("assertive language never earns anything above needs_confirmation", r2["confidence"] == "needs_confirmation")
check("a model cannot silently turn an interpretation into a deterministic fact "
      "(the underlying Insight's own confidence is untouched by any of this)",
      STALLED["confidence"] == "likely")

print("\nTest 6: invalid model response")
for label, raw_reply in [
    ("malformed JSON", "Here is my thinking: {interpretation: unquoted, thats not json}"),
    ("no JSON at all", "I don't think I can help with that."),
    ("missing interpretation field entirely", json_reply(confidence="uncertain")),
    ("empty interpretation, no insufficient_evidence flag", json_reply(interpretation="", confidence="uncertain")),
    ("interpretation is the wrong type", json_reply(interpretation=42, confidence="uncertain")),
]:
    m = ScriptedModel(raw_reply)
    r = interpretation.interpret(STALLED, m, {}, notes_dir=N)
    check(f"{label} -> invalid_response", r["status"] == "invalid_response" and r["interpretation"] is None)

print("\nTest 7: model failure handling -- the deterministic Insight survives")
m = ScriptedModel(None, raise_exc=RuntimeError("Every model I tried failed -- test: HTTP 429"))
r = interpretation.interpret(STALLED, m, {}, notes_dir=N)
check("status unavailable on a model failure", r["status"] == "unavailable")
check("the failure reason is recorded", "429" in r["error"])
check("the 5.4.1 deterministic Insight itself is unaffected by an interpretation failure",
      insight.detect("stalled_project", notes_dir=N, today=today) != [])
m_timeout = ScriptedModel(None, raise_exc=TimeoutError("timed out"))
r2 = interpretation.interpret(STALLED, m_timeout, {}, notes_dir=N)
check("a timeout is handled the same safe way", r2["status"] == "unavailable")

print("\nTest 8: missing evidence -- no model call needed")
empty_insight = dict(STALLED, evidence=[])
m = ScriptedModel(json_reply(interpretation="x", confidence="uncertain"))
r = interpretation.interpret(empty_insight, m, {}, notes_dir=N)
check("status no_evidence", r["status"] == "no_evidence")
check("no model call was made for an insight with no evidence", m.calls == 0)

print("\nTest 9: provenance -- traceable back to the source Insight and its evidence")
m = ScriptedModel(json_reply(interpretation="A possible reading.", confidence="uncertain"))
r = interpretation.interpret(SLIPPING, m, {}, notes_dir=N)
check("source_insight is the exact Insight id interpreted", r["source_insight"] == SLIPPING["id"])
check("evidence_refs resolve to real record ids on the same insight",
      set(r["evidence_refs"]) == {e["id"] for e in SLIPPING["evidence"] if e.get("id")})
check("interpret_by_id resolves the same insight fresh and interprets it identically in shape",
      set(interpretation.interpret_by_id(SLIPPING["id"], ScriptedModel(json_reply(
          interpretation="A possible reading.", confidence="uncertain")), {}, notes_dir=N, today=today)) == set(r))
not_found = interpretation.interpret_by_id("no_such_type:x", model, {}, notes_dir=N, today=today)
check("interpret_by_id reports not_found for a stale/unknown insight id", not_found["status"] == "not_found")

print("\nTest 10: privacy -- no raw prompts or evidence in the activity log")
log_before = len(activity.read(N, limit=10000))
m = ScriptedModel(json_reply(interpretation="A possible reading, for the log test.", confidence="uncertain"))
interpretation.interpret(STALLED, m, {}, notes_dir=N)
log_after = activity.read(N, limit=10000)
check("exactly one new activity entry", len(log_after) == log_before + 1)
newest = log_after[0]
check("the event is insight_interpreted", newest["event"] == "insight_interpreted")
dumped = json.dumps(newest)
check("no raw interpretation text in the logged entry", "for the log test" not in dumped)
check("no evidence packet in the logged entry", "evidence" not in (newest.get("detail") or {}))
check("the log carries only metadata (status/confidence/model), not content",
      set(newest.get("detail", {})) <= {"skill_id", "duration_ms", "error", "run_id",
                                         "source_insight", "status", "model"})

print("\nTest 11: Skill Registry integration -- read-only, no data changes, failure handling")
sk = skills.get("interpret_insight")
check("interpret_insight is registered", sk is not None)
check("it's implemented", sk is not None and sk.status == skills.IMPLEMENTED)
check("Tier 0, no allowed actions (informational only)",
      sk is not None and sk.approval_tier == 0 and sk.allowed_actions == ())
before = json.dumps(records.load_all(N)[0], sort_keys=True)
good_model = ScriptedModel(json_reply(interpretation="A plausible reading via the skill.", confidence="uncertain"))
r = skills.invoke("interpret_insight", insight_id=STALLED["id"], call_brain=good_model, config={},
                  notes_dir=N, today=today)
check("invoke() succeeds", r["ok"] is True and r["status"] == "ok")
check("result matches calling interpretation.interpret_by_id() directly (no duplicated logic)",
      r["result"]["interpretation"] == "A plausible reading via the skill.")
check("invoking the skill never changes a record", json.dumps(records.load_all(N)[0], sort_keys=True) == before)
failing_model = ScriptedModel(None, raise_exc=RuntimeError("test: every model failed"))
r2 = skills.invoke("interpret_insight", insight_id=STALLED["id"], call_brain=failing_model, config={},
                   notes_dir=N, today=today)
check("a model failure surfaces inside the skill's own successful envelope, not as a raised exception",
      r2["ok"] is True and r2["result"]["status"] == "unavailable")
check("a failed interpretation still leaves the record store untouched",
      json.dumps(records.load_all(N)[0], sort_keys=True) == before)

print("\nTest 12: 5.4.1's deterministic layer is never modified or weakened")
check("stalled_project and slipping_loop still work with no AI involved at all",
      {i["type"] for i in insight.detect(notes_dir=N, today=today)} == {"stalled_project", "slipping_loop"})
check("insight.py's own confidence words are unchanged (likely/certain for the deterministic layer)",
      STALLED["confidence"] == "likely" and SLIPPING["confidence"] == "certain")
check("insight.py exposes no interpret function of its own -- 5.4.2 lives in a separate module",
      not hasattr(insight, "interpret"))

print(f"\n{PASS} passed, {FAIL} failed")
if FAIL:
    raise SystemExit(1)
