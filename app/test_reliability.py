"""
Tests for Jarvis 5.4.7: the AI reliability layer (reliability.py) and its wiring.
Stand-in models only; nothing touches real notes, config or the network.
Run: python3 test_reliability.py
"""
import json

import actions
import interpretation
import reliability as rl
import sorting

PASS = FAIL = 0


def check(label, ok):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if ok else (PASS, FAIL + 1)
    print(f"  [{'OK' if ok else 'FAIL'}]{'   ' if ok else ' '}{label}")


def scripted(*replies, model="stand-in/m"):
    """A call_brain that returns each reply in turn; records the messages it saw."""
    calls = []

    def fn(config, messages):
        calls.append(messages)
        return replies[min(len(calls), len(replies)) - 1], model, None
    fn.calls = calls
    return fn


print("Test 1: extract_json tolerance")
check("plain object", rl.extract_json('{"a": 1}') == {"a": 1})
check("fenced + chatter", rl.extract_json('Sure!\n```json\n{"a": [1, 2]}\n```\nHope that helps') == {"a": [1, 2]})
check("trailing comma", rl.extract_json('{"a": 1, "b": [1,2,],}') == {"a": 1, "b": [1, 2]})
check("smart quotes", rl.extract_json('{\u201ca\u201d: \u201cx\u201d}') == {"a": "x"})
check("braces inside strings", rl.extract_json('{"a": "}{", "b": 2}') == {"a": "}{", "b": 2})
check("first of two objects, prose in between", rl.extract_json('{"a": 1} and also {"b": 2}') == {"a": 1})
check("skips a broken object for a good one", rl.extract_json('{oops} then {"ok": true}') == {"ok": True})
check("a list when asked", rl.extract_json('here: [1, 2, 3]', want=list) == [1, 2, 3])
for bad, why in (("", "empty"), ("no json here", "no JSON"), ("{a: 1}", "malformed")):
    try:
        rl.extract_json(bad)
        check(f"raises on {why}", False)
    except ValueError as e:
        check(f"raises on {why}", why in str(e))

print("Test 2: check_shape")
sch = {"n": int, "kind": ["a", "b"], "note": (str, False)}
check("valid", rl.check_shape({"n": 1, "kind": "a"}, sch) == [])
check("missing required", any("n" in p for p in rl.check_shape({"kind": "a"}, sch)))
check("bad enum", any("kind" in p for p in rl.check_shape({"n": 1, "kind": "z"}, sch)))
check("bool is not a number", any("n" in p for p in rl.check_shape({"n": True, "kind": "a"}, sch)))
check("optional may be absent or null", rl.check_shape({"n": 1, "kind": "b", "note": None}, sch) == [])
check("non-object", rl.check_shape([1], sch) == ["the reply is not a JSON object"])

print("Test 3: structured_call repair round")
good = scripted('{"n": 2, "kind": "a"}')
r = rl.structured_call(good, {}, [{"role": "user", "content": "x"}], sch)
check("valid first time: one call, not repaired", r["ok"] and r["attempts"] == 1 and not r["repaired"])
fix = scripted("I think the answer is two.", '{"n": 2, "kind": "a"}')
r = rl.structured_call(fix, {}, [{"role": "system", "content": "s"}, {"role": "user", "content": "x"}], sch)
check("malformed then repaired", r["ok"] and r["repaired"] and r["attempts"] == 2 and r["data"]["n"] == 2)
rep = fix.calls[1]
check("repair message names the problem and the shape", "no JSON" in rep[-1]["content"] and '"kind"' in rep[-1]["content"])
check("repair message keeps the original task and the bad reply", rep[0]["content"] == "s" and rep[-2]["role"] == "assistant")
never = scripted("nope", "still nope", "third?")
r = rl.structured_call(never, {}, [{"role": "user", "content": "x"}], sch)
check("fails closed after exactly one repair", (not r["ok"]) and r["attempts"] == 2 and len(never.calls) == 2 and r["data"] is None)
wrong = scripted('{"n": "two", "kind": "a"}', '{"n": 2, "kind": "a"}')
check("wrong shape triggers repair", rl.structured_call(wrong, {}, [{"role": "user", "content": "x"}], sch)["repaired"])
val = scripted('{"n": 1, "kind": "a"}', '{"n": 5, "kind": "a"}')
r = rl.structured_call(val, {}, [{"role": "user", "content": "x"}], sch, validator=lambda d: [] if d["n"] > 3 else ["n too small"])
check("custom validator problems repair too", r["ok"] and r["data"]["n"] == 5)


def boom(config, messages):
    raise RuntimeError("Every model I tried failed")


try:
    rl.structured_call(boom, {}, [{"role": "user", "content": "x"}], sch)
    check("RuntimeError from the brain propagates", False)
except RuntimeError:
    check("RuntimeError from the brain propagates", True)

print("Test 4: consumers use the shared layer")
check("sorting.parse_reply handles a trailing comma", sorting.parse_reply('```json\n{"notes": [{"n": 1},]}\n```') == [{"n": 1}])
check("actions.parse_plan handles chatter", actions.parse_plan('Plan: {"chat": true} done') == {"chat": True})
try:
    actions.parse_plan("[1,2]")
    check("actions.parse_plan rejects non-object", False)
except ValueError:
    check("actions.parse_plan rejects non-object", True)
try:
    interpretation._parse_reply("blah")
    check("interpretation._parse_reply rejects prose", False)
except ValueError:
    check("interpretation._parse_reply rejects prose", True)

print("Test 5: double_check (P12)")
yes = scripted('{"supported": true}')
v = rl.double_check(yes, {}, "q", "a", "notes")
check("supported verdict", v["checked"] and v["supported"] is True)
no = scripted('```json\n{"supported": false, "issue": "date not in notes"}\n```')
v = rl.double_check(no, {}, "q", "a", "notes")
check("unsupported verdict carries the issue", v["checked"] and v["supported"] is False and "date" in v["issue"])
junk = scripted("looks fine to me")
v = rl.double_check(junk, {}, "q", "a", "notes")
check("junk verdict = not checked (never 'wrong')", (not v["checked"]) and v["supported"] is None and len(junk.calls) == 1)
v = rl.double_check(boom, {}, "q", "a", "notes")
check("model failure = not checked, no raise", not v["checked"])
sent = json.dumps(yes.calls[0])
check("verifier sees question, notes and answer", "QUESTION" in sent and "NOTES" in sent and "ANSWER" in sent)

print("Test 6: fallback_answer")
check("names the notes, flags stale", "'Trip'" in rl.fallback_answer([{"label": "Trip", "excerpt": "Japan in May", "current": False}])
      and "no longer current" in rl.fallback_answer([{"label": "Trip", "excerpt": "x", "current": False}]))
check("long excerpts end in an ellipsis, not mid-word", "..." in rl.fallback_answer([{"label": "T", "excerpt": "word " * 60}]))
check("no notes: honest, invents nothing", "nothing in your notes" in rl.fallback_answer([]))

print(f"\n{PASS} passed, {FAIL} failed")
if FAIL:
    raise SystemExit(1)
