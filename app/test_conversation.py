"""
2026-10-19 conversation audit: the deterministic half of the conversational regression
tests -- what Jarvis's own code puts in front of the model. Who said what (roles and
quotes), corrections kept, completed actions and early details still in view, the form
of address taken from the user's setting (never a fixed word), Jarvis's old "Sir," lines
not fed back for the model to copy, retrieval that doesn't re-plant his own old replies,
and a session summary without noise. No model is called (a stub stands in); the
model-quality half is tools/conversation_lab (run_eval.py). Throwaway folders only:
nothing touches real notes, config or ledgers.
Run: python test_conversation.py
"""
import datetime
import shutil
import tempfile

import brain
import local_ai
import local_chat
import local_memory

PASS = FAIL = 0


def check(label, ok):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if ok else (PASS, FAIL + 1)
    print(f"  [{'OK' if ok else 'FAIL'}]{'   ' if ok else ' '}{label}")


def fresh():
    local_chat.STATE = local_chat._State()
    return tempfile.mkdtemp(prefix="jarvis-conv-")


def play(notes_dir, turns, config=None):
    """Plays (question, scripted answer) pairs through the real local pipeline with a stub
    model; returns the messages the model was given on each turn."""
    seen = []

    def stub(answer):
        def fn(cfg, msgs):
            seen.append(msgs)
            return {"answer": answer, "model": "stub"}
        return fn
    cfg = dict(config or {}, local_ai={"enabled": True, "model": "stub"})
    for q, a in turns:
        local_chat.reply(cfg, q, notes_dir=notes_dir, chat_fn=stub(a))
    return seen


print("Test 1: the form of address comes from the user's setting")
r_none, r_unset = brain.address_rule({"address": "none"}), brain.address_rule({})
check("none / unset: no address at all", "FORM OF ADDRESS: none" in r_none and r_unset == r_none
      and "sir" in r_none.lower())                      # it names what not to say
check("sir: allowed, now and then, never opening every reply",
      '"sir"' in brain.address_rule({"address": "sir"}) and "at most once" in brain.address_rule({"address": "sir"})
      and "never start every reply" in brain.address_rule({"address": "sir"}))
check("madam and a name are used as chosen", '"madam"' in brain.address_rule({"address": "madam"})
      and '"Alex"' in brain.address_rule({"address": "name", "user_name": "Alex"}))
check("a name with no name given falls back to none",
      "FORM OF ADDRESS: none" in brain.address_rule({"address": "name", "user_name": " "}))
check("the persona no longer hard-codes a form of address", 'don\'t call the user "sir"' not in brain.VOICE_RULES.lower()
      and "FORM OF ADDRESS" in brain.VOICE_RULES and "butler's manner" not in brain.CORE_RULES)
check("the local persona carries the user's setting",
      '"Alex"' in local_chat.persona_for({"address": "name", "user_name": "Alex"})
      and "FORM OF ADDRESS: none" in local_chat.persona_for(None))

print("Test 2: Jarvis's old lines go back to the model without their 'Sir,'")
check("an opening 'Sir,' goes", brain.without_address("Sir, the plan is fine.") == "The plan is fine.")
check("a closing ', sir.' goes", brain.without_address("Done, sir.") == "Done.")
check("'Sir Alex' (a title, not an address) stays", brain.without_address("Sir Alex retired.") == "Sir Alex retired.")
h = brain.plain_history([{"role": "user", "content": "She said \"yes sir, ok\""},
                         {"role": "assistant", "content": "Sir, she is teasing you."}])
check("only Jarvis's lines change; the user's (and quotes in them) stay word for word",
      h[0]["content"] == "She said \"yes sir, ok\"" and h[1]["content"] == "She is teasing you."
      and [x["role"] for x in h] == ["user", "assistant"])
N = fresh()
try:
    seen = play(N, [("Help me reply to Sam.", "Sir, keep it light."), ("She sent a meme.", "Sir, match her energy."),
                    ("What now?", "Ask her something.")], config={"address": "none"})
    last = seen[-1]
    check("a restored 'Sir,'-opening history reaches the model without it",
          not any(m["content"].lower().startswith("sir") for m in last[1:]))
    check("the user's setting is in the brief", "FORM OF ADDRESS: none" in last[0]["content"])
finally:
    shutil.rmtree(N, ignore_errors=True)

print("Test 3: who said what -- roles and quotes reach the model intact")
N = fresh()
try:
    q1 = "Sam said \"your excuse was rejected by the committee\". Give me a comeback."
    seen = play(N, [(q1, "Try: \"I shall appeal to the high court of excuses.\""), ("Too formal", "Try: \"appeal denied?\""),
                    ("No, I mean YOUR suggestion was too formal, not her.", "Got it.")])
    m = seen[-1]
    check("system first, then alternating user/assistant, the new message last as the user",
          m[0]["role"] == "system" and [x["role"] for x in m[1:]] == ["user", "assistant"] * 2 + ["user"]
          and m[-1]["content"].startswith("No, I mean YOUR"))
    check("the quoted third-party line stays inside the user's own message, quotes and all",
          m[1]["content"] == q1)
    check("the feedback 'Too formal' is sent as the user's message, right after Jarvis's suggestion",
          m[3] == {"role": "user", "content": "Too formal"} and m[2]["role"] == "assistant")
    check("the brief tells the model how to read quotes, short feedback and corrections",
          all(s in m[0]["content"] for s in ("Words in quotes", "feedback on YOUR last reply",
                                             "the correction replaces what you had", "already done")))
finally:
    shutil.rmtree(N, ignore_errors=True)

print("Test 4: corrections, completed actions and early details stay in view")
N = fresh()
try:
    turns = [("Context: the party is at Jo's on Saturday; Sam and I once got locked out of an escape room.", "Noted.")]
    turns += [(f"Small update number {i} about the chat.", f"Reply {i}.") for i in range(1, 10)]
    turns += [("She said \"how many games\" and I said \"until you lose one\"", "Then wait for her move.")]
    turns += [("Correction: she said \"how many rounds\".", "Same idea.")]
    turns += [("What's she referencing with 'don't get us locked out'?", "The escape room.")]
    seen = play(N, turns)
    last = "\n".join(x["content"] for x in seen[-1][1:])
    check("an early detail (12 exchanges back) is still sent, not cut by a fixed 6-turn cap",
          "escape room" in last and len(seen[-1]) - 2 == 24)
    check("the completed action ('I said \"until you lose one\"') is in view later", "I said \"until you lose one\"" in last)
    check("the correction is in view, after what it corrects",
          last.index("Correction: she said") > last.index("how many games"))
    msgs, info = local_chat.build_messages("q", brain.new_state(), [{"role": "user", "content": "x" * 3000},
                                           {"role": "assistant", "content": "y" * 3000}] * 6, num_ctx=4096)
    check("the token budget still trims long histories to fit 4096",
          info["dropped_turns"] > 0 and info["estimated_tokens"] <= 4096 - local_chat.REPLY_RESERVE)
finally:
    shutil.rmtree(N, ignore_errors=True)

print("Test 4b: older replies are sent shortened, so their shape isn't copied")
hist = [{"role": "user", "content": "She said \"you dodged it\"."},
        {"role": "assistant", "content": "To accept her framing, simply reply with: \"I absolutely answered.\" This works."},
        {"role": "user", "content": "She laughed."},
        {"role": "assistant", "content": "A laugh is a good sign. Keep it light."},
        {"role": "user", "content": "Ideas?"},
        {"role": "assistant", "content": "Try: \"Rematch?\""},
        {"role": "user", "content": "Too technical"},
        {"role": "assistant", "content": "Then: \"ok fine, rematch\""}]
c = local_chat.compact_replies(hist)
check("the user's messages are never shortened", [h["content"] for h in c if h["role"] == "user"]
      == [h["content"] for h in hist if h["role"] == "user"])
check("Jarvis's last two replies go in full", c[-1] == hist[-1] and c[-3] == hist[-3])
check("an older reply keeps only what it suggested", c[1]["content"] == "Try: \"I absolutely answered.\"")
check("an older reply without a suggestion keeps its first sentence", c[3]["content"] == "A laugh is a good sign.")
check("roles and order unchanged", [h["role"] for h in c] == [h["role"] for h in hist])

print("Test 5: a long quiet spell starts a fresh thread for the model")
now = datetime.datetime(2026, 10, 19, 19, 0, tzinfo=datetime.timezone.utc)
iso = lambda h: (now - datetime.timedelta(hours=h)).isoformat()
hist = [{"role": "user", "content": "What needs fixing?", "at": iso(10)},
        {"role": "assistant", "content": "The mic.", "at": iso(10)},
        {"role": "user", "content": "Help me text Sam.", "at": iso(0.2)},
        {"role": "assistant", "content": "Sure.", "at": iso(0.2)}]
check("turns before a 3-hour gap are not sent", [h["content"] for h in local_chat.since_gap(hist, now)]
      == ["Help me text Sam.", "Sure."])
check("all turns recent: all kept", len(local_chat.since_gap(hist[2:], now)) == 2)
check("turns with no time are kept", len(local_chat.since_gap([{"role": "user", "content": "x"}], now)) == 1)
check("after the gap, nothing old at all", local_chat.since_gap(hist[:2], now) == [])
N = fresh()
try:
    play(N, [("What needs fixing in Jarvis?", "The mic.")])
    for h in local_chat.STATE.history:
        h["at"] = iso(10)
    local_chat.STATE.session["topic"] = ["needs", "fixing"]
    seen = play(N, [("Help me text Sam about the party.", "Sure.")])
    check("an evening chat doesn't carry the morning's turns or subjects",
          len(seen[0]) == 2 and "needs" not in seen[0][0]["content"].split("Subjects so far:")[-1].split("\n")[0])
finally:
    shutil.rmtree(N, ignore_errors=True)

print("Test 6: retrieval doesn't re-plant Jarvis's own old replies from this conversation")
N = fresh()
try:
    old = local_memory.create_conversation(N, model="m")["id"]
    local_memory.add_message(old, "user", "The OpenRouter credits ran out", N)
    local_memory.add_message(old, "assistant", "Top up the credits on the card", N)
    local_chat.reset(N)
    turns = [("Sam joked about my umbrella and the train credits.", "Tell me what she really meant about credits.")]
    turns += [(f"Filler message {i}.", f"Filler reply {i}.") for i in range(14)]
    play(N, turns)
    found = local_chat.retrieve("what about the credits joke?", N)
    open_conv = local_chat.STATE.conv_id
    own = [e for e in found["excerpts"] if e["conv_id"] == open_conv]
    check("from the open conversation: the user's words only", own and all(e["role"] == "user" for e in own))
    check("other conversations still come back with both sides",
          {e["role"] for e in found["excerpts"] if e["conv_id"] == old} == {"user", "assistant"})
    block = local_chat.memory_block(found)
    check("labelled as earlier in THIS conversation, not as another dated chat",
          "[Earlier in THIS conversation, the user said:]" in block and "Tell me what she really meant" not in block)
finally:
    shutil.rmtree(N, ignore_errors=True)

print("Test 7: the session summary without noise")
st = brain.before_turn(brain.new_state(), "Help me plan the party at Jo's house with Sam on Saturday", [])
check("names mid-sentence are kept", "Jo" in " ".join(st["entities"]) and "Sam" in st["entities"])
st = brain.before_turn(st, "Too technical", [])
check("a short reaction doesn't replace the request in play", st["objective"].startswith("Help me plan"))
check("...and the summary shows that earlier request", "still in play: \"Help me plan" in brain.state_summary(st))
st = brain.before_turn(st, "She said \"Nah, the trophy stays with me\". Thoughts?", [])
check("sentence-initial words aren't people ('She', 'Too', 'Nah', 'Thoughts')",
      not {"She", "Too", "Nah", "Thoughts"} & set(st["entities"]))
check("'she', 'said', 'nah' aren't subjects", not {"she", "said", "nah"} & set(st["topic"]))
st2 = brain.before_turn(brain.new_state(), "Help me plan the party at Jo's house", [])
check("the latest message isn't repeated as 'the request in play'", "still in play" not in brain.state_summary(st2))

print("Test 8: the cloud brief gets the same treatment")
msgs, _ = brain.build_packet("Too formal", brain.new_state(), "",
                             [{"role": "user", "content": "Give me a line"}, {"role": "assistant", "content": "Sir, try \"hi\"."}],
                             config={"address": "madam"})
check("address from the setting, history without the old 'Sir,'",
      '"madam"' in msgs[0]["content"] and msgs[2]["content"] == "Try \"hi\"." and msgs[-1]["content"] == "Too formal")
check("no setting given: no address", "FORM OF ADDRESS: none" in brain.build_packet("x", brain.new_state(), "")[0][0]["content"])

print("Test 9: optional sampling settings for the local model")
base = {"enabled": True, "model": "m"}
check("unset: only the context size is sent (the model's own sampling)",
      local_ai.settings({"local_ai": base})["sampling"] == {})
s = local_ai.settings({"local_ai": dict(base, temperature=0.7, top_p=0.8, top_k=20, presence_penalty=1.5)})
check("set: passed through", s["sampling"] == {"temperature": 0.7, "top_p": 0.8, "top_k": 20, "presence_penalty": 1.5})
s = local_ai.settings({"local_ai": dict(base, temperature=9, top_k=True, top_p="hot")})
check("out of range clamped; wrong types ignored", s["sampling"] == {"temperature": 2.0})
sent = {}


def fake(req, timeout=None):
    import io
    import json
    sent.update(json.loads(req.data))
    body = json.dumps({"message": {"role": "assistant", "content": "ok"}}).encode()
    r = io.BytesIO(body)
    r.status = 200
    return r


local_ai.chat_detail({"local_ai": dict(base, temperature=0.7)}, [{"role": "user", "content": "hi"}], urlopen=fake)
check("the options reach Ollama", sent.get("options") == {"num_ctx": 4096, "temperature": 0.7})

print(f"\n{PASS} passed, {FAIL} failed")
raise SystemExit(1 if FAIL else 0)
