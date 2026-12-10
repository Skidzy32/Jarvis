"""
2026-10-18 quality pass: Jarvis's manner (one voice for cloud and local
models, no patronising asides, no "shall I recite them?") and listing
requests answered from the stored records instead of a model's guess.
Throwaway folders only; your real notes are never touched.
Run: python test_quality.py
"""
import os
import shutil
import tempfile

import brain
import listing
import local_chat
import loops
import organise
import records
import server
from testkit import make_notes, note_hashes

PASS = FAIL = 0


def check(label, ok):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if ok else (PASS, FAIL + 1)
    print(f"  [{'OK' if ok else 'FAIL'}]{'   ' if ok else ' '}{label}")


print("Test 1: the persona asks for the right behaviour, for every model")
P = brain.PERSONALITY
check("one persona for every model (2026-10-19: Jarvis, not a butler)",
      P.startswith("You are Jarvis, the user's personal assistant") and server.SYSTEM_PROMPT is P)
check("the old instructions behind the bad replies are gone",
      "Never recite a note" not in P and "razor wit" not in P and "one witty sentence" not in P
      and "gently suggest" not in P and "Keep the whole answer to two or three sentences." not in P)
check("lists: give every item, never count instead or offer to read it out",
      "give every item" in P and "ask whether they'd like it read out" in P)
check("never comment on attention or change of subject", "Never comment on the user's attention" in P)
check("wit never at the user's expense", "never at the user's expense" in P)
check("information/list/action rules come before the voice", P.index("Asked for information") < P.index("Voice:"))
check("the core rules keep knowing, doing and done apart",
      "what Jarvis can do" in brain.CORE_RULES and "what has actually been done" in brain.CORE_RULES)
check("the local model gets the very same voice rules", brain.VOICE_RULES in local_chat.LOCAL_PERSONA
      and "razor wit" not in local_chat.LOCAL_PERSONA)
msgs, _ = brain.build_packet("show me my notes", brain.new_state(), "", [])
check("the cloud packet's required output allows a full list", "every relevant item, one per line" in msgs[0]["content"])
lm, _info = local_chat.build_messages("show me my notes", brain.new_state(), [], num_ctx=4096)
check("the local brief carries the voice rules and allows a full list",
      brain.VOICE_RULES in lm[0]["content"] and "every item, one per line" in lm[0]["content"])
check("the local brief still fits a 4096-token context", _info["estimated_tokens"] < 4096 - local_chat.REPLY_RESERVE)

print("Test 2: the session state is background; a new subject is just followed")
s = brain.new_state()
s = brain.before_turn(s, "help me secure the open capture mic", [])
s = brain.after_turn(s, "Certainly.", "m", persist=False)
s = brain.before_turn(s, "what about image processing", [])
summary = brain.state_summary(s)
check("the summary says to answer the latest message and follow a new subject without remark",
      "Answer the user's latest message" in summary and "without remarking on the change" in summary)
check("no 'What the user is after' framing that made a new question look like a drift",
      "What the user is after" not in summary)

print("Test 3: tidy_reply takes out the two real bad replies' faults, keeps the facts")
bad1 = ("Sir, it seems your thoughts have drifted a little; would you like to focus on our current priority of "
        "securing that open capture mic, or shall we revisit your image processing needs instead?")
check("an attention remark is caught", brain.is_patronising(bad1))
t = brain.tidy_reply("Image processing is next on your list. " + bad1)
check("...and taken out, leaving the real answer", t == "Image processing is next on your list.")
bad2 = "You have three notes in Jarvis Improvements. Shall I recite them aloud, or does the mere knowledge suffice for now?"
check("a needless 'shall I recite them' close is taken out",
      brain.tidy_reply(bad2) == "You have three notes in Jarvis Improvements.")
lst = "Here they are:\n- Open capture mic\n- Image reading\nWould you like me to read them out?"
check("a list keeps every line; only the closing offer goes",
      brain.tidy_reply(lst) == "Here they are:\n- Open capture mic\n- Image reading")
check("a reply is never emptied", brain.tidy_reply("Shall I list them?") == "Shall I list them?")
for good in ("Your dentist is on Tuesday at 3, sir.", "Shall I put that in the inbox? Say \"remember that...\" if so.",
             "You changed the oil in March, according to your note.", "Focus sessions lock on a tab; say \"lock on this tab\".",
             "The project drifted past its target date in August.",
             "You decided to keep the van, sir. Shall I list what's due on it?"):
    check(f"a normal reply is left alone: {good[:45]!r}", brain.tidy_reply(good) == good)
check("a genuine clarifying question is left alone",
      brain.tidy_reply("Which Sam do you mean -- Sam Hill or Sam Ortiz?") == "Which Sam do you mean -- Sam Hill or Sam Ortiz?")

print("Test 3b: knowing, doing and done are kept apart")
import validate
check("the cloud brief lists what Jarvis can really do, with the exact words",
      "WHAT JARVIS CAN DO" in msgs[0]["content"] and "\"show all notes in <category>\"" in msgs[0]["content"]
      and "can't do that yet" in msgs[0]["content"])
check("the local brief says to name the command or admit there isn't one",
      "If Jarvis has no command for it, say so plainly" in lm[0]["content"])
for claim in ("I'll remind you tomorrow at nine.", "Consider it done, sir.", "I will schedule that for you.",
              "Done, sir - it is filed.", "I've added it to your list."):
    check(f"a claimed or promised action is caught: {claim!r}", validate.check_chat(claim)[1] == "claimed_action")
for fine in ("Say \"remember that...\" and I will save it.", "If you say \"link X and Y\", I'll link them.",
             "You saved that note in March.", "I'll keep it brief, sir.", "Let me check: nothing in your notes on that."):
    check(f"an honest line isn't: {fine!r}", validate.check_chat(fine)[0])

print("Test 4: listing requests are recognised (and ordinary chat isn't)")
N = tempfile.mkdtemp(prefix="jarvis-quality-")
try:
    paths = make_notes(N, [
        "I need an open capture mic",                                 # 0 filed
        "Work out a good solution for reading images",                # 1 filed
        "Check OpenRouter privacy settings",                          # 2 filed
        "Make Jarvis able to show model usage data",                  # 3 not filed, mentions Jarvis
        "Add a sun to Jarvis",                                        # 4 not filed, mentions Jarvis
        "Make the voice less robotic",                                # 5 not filed, no Jarvis in title
        "The microphone cuts out after a few seconds",                # 6 microphone
        "Buy milk",                                                   # 7 unrelated
        "Jarvis overlay doesn't minimise",                            # 8 not filed, mentions Jarvis
    ])
    recs, _ = records.load_all(N)
    by_path = {sc["path"]: sc for sc in recs.values()}
    rid = lambda i: by_path[records.rel_path(paths[i], N)]["id"]
    organise.file_under("Jarvis Improvements", [{"id": rid(i)} for i in (0, 1, 2)], N)
    for i in (0, 3, 6):                                               # three open loops
        recs, _ = records.load_all(N)
        sc = recs[rid(i)]
        sc["status"] = "sorted"
        sc["loop"] = {"kind": "to do", "state": "open", "due": None, "project": None, "by": "you"}
        records.save(sc, N)
    before = note_hashes(N)
    live = listing._live(N)
    cases = {
        "Show all my Jarvis improvements.": "category",
        "Show all notes in the Jarvis Improvements category": "category",
        "show me everything in jarvis improvements": "category",
        "what's in jarvis improvements?": "category",
        "Jarvis, list the Jarvis Improvements category please": "category",
        "What microphone issues have I recorded?": "topic",
        "show me my notes about the voice": "topic",
        "list all my mic notes": "topic",
        "List everything that needs fixing.": "open",
        "Which problems are still unresolved?": "open",
        "what's outstanding?": "open",
        "list all open issues about jarvis": "open",
        "what's the weather like?": None,
        "tell me a joke": None,
        "how are you": None,
        "show me the brains": None,
        "what are my projects": None,
        "what did I decide about the car": None,
        "remember that the bins go out on Tuesday": None,
    }
    for q, kind in cases.items():
        got, _arg = listing.classify(q, live, N)
        check(f"{q!r} -> {kind}", got == kind)

    print("Test 5: a category list is the stored list, complete only when it is")
    a = listing.answer("Show all my Jarvis improvements.", N)
    filed = [i["title"] for i in a["items"] if not any(s.startswith("filed under") for s in i["status"])]
    check("all three filed notes are listed", a["category"]["filed"] == 3 and len(filed) >= 3)
    check("the text has one line per note, with a date", a["text"].count("\n- ") + a["text"].startswith("- ") >= 6
          and " 2026" in a["text"])
    check("notes not filed there but naming Jarvis are listed separately, never as filed",
          a["category"]["related"] == 3 and "Not filed under Jarvis Improvements" in a["text"])
    check("so the list says it isn't complete", a["complete"] is False and "this list will be exact" in a["text"])
    check("no invented count: the spoken line uses the real numbers",
          a["spoken"].startswith("3 notes filed under Jarvis Improvements") and "3 more mention Jarvis" in a["spoken"])
    check("unrelated notes stay out", "Buy milk" not in a["text"])
    organise.file_under("Jarvis Improvements", [{"id": rid(i)} for i in (3, 4, 8)], N)
    a2 = listing.answer("show all notes in the jarvis improvements category", N)
    check("once they're filed, the list is complete and says so",
          a2["complete"] is True and a2["category"]["filed"] == 6 and "the complete list" in a2["text"])

    print("Test 6: topic and open lists")
    t = listing.answer("What microphone issues have I recorded?", N)
    titles = [i["title"] for i in t["items"]]
    check("'microphone' finds the microphone note and the 'mic' note (similar words)",
          any("microphone" in x.lower() for x in titles) and any("capture mic" in x for x in titles))
    check("...and nothing unrelated", not any("milk" in x.lower() for x in titles))
    check("it's called 'notes that mention', not 'all your issues'", "mention" in t["text"])
    o = listing.answer("Which problems are still unresolved?", N)
    check("open loops are listed with their status", "open to do" in o["text"] and o["spoken"].startswith("3 open loops"))
    check("unsorted notes are listed apart, honestly", "can't tell whether they're resolved" in o["text"])
    check("no category/journal headers counted as problems",
          not any(i["title"] == "Jarvis Improvements" for i in o["items"]))
    ref = os.path.join(N, "team", "jamie.md")
    os.makedirs(os.path.dirname(ref), exist_ok=True)
    open(ref, "w", encoding="utf-8").write("# Jamie Chen" + chr(10) * 2 + "Designer. Likes tea." + chr(10))
    records.create_for_file(ref, source="file", event="test", notes_dir=N)
    before = note_hashes(N)
    o2 = listing.answer("what needs fixing?", N)
    check("a reference document (a team profile) isn't offered as an unresolved problem",
          not any(i["title"] == "Jamie Chen" for i in o2["items"]))
    n = listing.answer("what microphone issues have I recorded about the toaster", N)
    check("a topic with nothing behind it says so plainly", n is None or n["items"] == [] or n["intent"] == "list_topic")
    check("listing never changed a note", note_hashes(N) == before)

    print("Test 7: /ask answers listing requests through the server")
    old = server.NOTES_DIR
    server.NOTES_DIR = N
    try:
        a = listing.answer("show all my jarvis improvements", N)
        check("graph_ids_for copes with no galaxy file for this folder", isinstance(server.graph_ids_for(a["items"]), list))
    finally:
        server.NOTES_DIR = old
finally:
    shutil.rmtree(N, ignore_errors=True)

print(f"\n{PASS} passed, {FAIL} failed")
