"""
2026-10-19: Jarvis's personality, as the user asked for it -- factual, direct, competent,
respectful; no butler, no "sir", no coach, no flattery, no remarks on the user's mood or
focus. Checks the persona text every model gets, the deterministic tidy-up behind it, and
that "sir" is gone from Jarvis's own lines unless the user picks it. No model is called;
nothing touches notes or config.
Run: python test_personality.py
"""
import brain
import local_chat
import server
import setup_flow

PASS = FAIL = 0


def check(label, ok):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if ok else (PASS, FAIL + 1)
    print(f"  [{'OK' if ok else 'FAIL'}]{'   ' if ok else ' '}{label}")


print("Test 1: the persona every model gets")
P, L = brain.PERSONALITY, local_chat.LOCAL_PERSONA
for name, text in (("cloud", P), ("local", L)):
    low = text.lower()
    # 2026-10-19 (conversation audit): the address is the user's setting (FORM OF ADDRESS), none by default
    check(f"{name}: no butler persona, no instruction to say 'sir'", "british butler" not in low and 'as "sir"' not in low
          and 'no "sir" or other title unless' in low and "FORM OF ADDRESS: none" in brain.address_rule(None))
    check(f"{name}: factual, direct, competent", "factual, direct" in low and "competent" in low)
    check(f"{name}: no praise, reassurance, pep talk or theatre", all(w in low for w in
          ("no praise", "no reassurance", "no pep talk", "no theatrical")))
    check(f"{name}: no remarks on intelligence, focus, mood or motivation",
          "intelligence, focus, mood or motivation" in low)
    check(f"{name}: honest about limits; facts kept apart from assumptions",
          "honest about limits" in low and "inference" in low)
    check(f"{name}: concise by default; a useful next step without lecturing",
          "concise by default" in low and "without lecturing" in low)
check("the same voice rules for cloud and local", brain.VOICE_RULES in P and brain.VOICE_RULES in L)
check("server uses the one persona", server.SYSTEM_PROMPT is P)
check("the brain-swap introduction doesn't address the user as 'sir'",
      "'sir'" not in server.INTRO_PROMPT and "butler" not in server.INTRO_PROMPT)

print("Test 2: patronising, coaching and theatrical replies are cleaned (the facts stay)")
T = brain.tidy_reply
cases = [
    ("Great question! The meeting is on Tuesday at 3pm.", "The meeting is on Tuesday at 3pm."),
    ("Certainly, sir! Your inbox has four items.", "Your inbox has four items."),
    ("Don't worry, the note was saved.", "The note was saved."),
    ("Ah, an excellent question. The boiler code is in your Home notes.", "The boiler code is in your Home notes."),
    ("Three notes mention the van. You've got this!", "Three notes mention the van."),
    ("You seem a little stressed. The dentist is on Friday.", "The dentist is on Friday."),
    ("The report is due Monday. Keep up the great work!", "The report is due Monday."),
    ("At your service. I've filed it under Work.", "I've filed it under Work."),
    ("I'm so proud of you. Your streak is 5 days.", "Your streak is 5 days."),
    ("Sir, it seems your thoughts have drifted a little. The mic note is under Projects.",
     "The mic note is under Projects."),
]
for raw, want in cases:
    got = T(raw)
    check(f"{raw[:48]!r} -> {want!r}", got == want)
keep = ["The good news: your loan was paid off.", "Of course there are two notes about it, from May and June.",
        "You've got three loops open: rent, MOT and the van.", "That's a good idea if the shop is open late; otherwise Monday.",
        "I don't know: none of your notes cover it."]
for k in keep:
    check(f"ordinary content kept as it was: {k[:50]!r}", T(k) == k)
check("a reply that is only fluff is never emptied", T("Great question!") == "Great question!")
check("lists keep every line", T("Here they are:\n- one\n- two\n- three") == "Here they are:\n- one\n- two\n- three")

print("Test 3: no 'sir' in Jarvis's own lines unless the user chooses it")
st = setup_flow.state("Z:/no/such/config.json", "PUT-YOUR-KEY-HERE", "Z:/no/such/notes")
check("default form of address is none", st["address"] == "none")
check("a Jarvis line with 'sir' loses it under the default",
      setup_flow.fix_payload({"spoken": "Duly noted, sir.", "answer": "Done, sir. Two items left."}, "none")
      == {"spoken": "Duly noted.", "answer": "Done. Two items left."})
check("'sir' is still available when chosen",
      setup_flow.fix_payload({"spoken": "Duly noted, sir."}, "sir") == {"spoken": "Duly noted, sir."})
page = open("viewer/index.html", encoding="utf-8").read()
check("the page's default is none too", "address: 'none'" in page and "SETUP.address || 'none'" in page)

print(f"\n{PASS} passed, {FAIL} failed")
raise SystemExit(1 if FAIL else 0)
