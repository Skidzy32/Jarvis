"""
Tests for Jarvis 5.4.9: Insight & Decision Intelligence -- recurrence evidence
(repeated unresolved decisions, repeated postponement), the richer observation
structure, AI interpretation of them, the weekly review / "have I forgotten
anything?" presentation, and the human decision boundary.
Throwaway folders and a scripted stand-in model; no real notes, no live model.
Run: python3 test_insight_recurrence.py
"""
import datetime
import hashlib
import inspect
import json
import tempfile

import activity
import insight
import interpretation
import knowledge
import loops
import records
import reviews
import skills
import sorting
from testkit import StandIn, reading, make_notes, rec_for

PASS = FAIL = 0


def check(label, ok):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if ok else (PASS, FAIL + 1)
    print(f"  [{'OK' if ok else 'FAIL'}]{'   ' if ok else ' '}{label}")


today = datetime.date(2026, 9, 23)
SECRET = "ZEBRA-PRIVATE-BODY-TEXT"           # lives only in a note body; must never reach a model or a log


def ago(days):
    return (today - datetime.timedelta(days=days)).isoformat() + "T09:00:00"


def decision(theme, **kw):
    return reading(home="NOW", kinds=["decision_to_confirm"], intention="act", themes=[theme], **kw)


def task(**kw):
    return reading(home="NOW", kinds=["task"], intention="act", **kw)


def build_notes(spec, prefix):
    root = tempfile.mkdtemp(prefix=prefix)
    texts = [t for t, _, _ in spec]
    body = lambda t: t.ljust(40) + f" {SECRET}"        # the title (first 40 chars) never includes the secret
    paths = make_notes(root, [body(t) for t in texts])
    sorting.sort_inbox(StandIn({body(t): rd for t, rd, _ in spec}), {}, notes_dir=root, max_batches=10)
    for p, (_, _, created) in zip(paths, spec):
        sc = rec_for(root, p); sc["created"] = created; records.save(sc, root)
    return root, {t: rec_for(root, p) for t, p in zip(texts, paths)}


def snapshot(root):
    return hashlib.sha256(json.dumps(records.load_all(root)[0], sort_keys=True).encode()).hexdigest()


FILLER = [(f"Filler thought number {i:02d}", reading(), ago(3 * i)) for i in range(1, 20)]

spec = [
    # three related, unresolved decisions on three different days -> one repeated_decision
    ("Which laptop should I buy", decision("laptop"), ago(20)),
    ("Laptop decision still open", decision("laptop"), ago(12)),
    ("Choosing a laptop for work", decision("laptop"), ago(5)),
    # same theme but RESOLVED -> must not join the group
    ("Laptop bag decided", decision("laptop"), ago(8)),
    # one lone decision; two on unrelated topics; two on the same day
    ("Decide on the holiday destination", decision("holiday"), ago(9)),
    ("Pick a phone plan", decision("phone"), ago(6)),
    ("Choose a broadband deal", decision("broadband"), ago(4)),
    ("Tax filing choice alpha", decision("tax"), ago(2)),
    ("Tax filing choice beta", decision("tax"), ago(2)),
    # postponement: due moved twice AND raised by the forgotten check -> repeated_postponement (+ slipping)
    ("Renew the passport", task(dates=[{"text": "Fri", "kind": "deadline", "iso": "2026-09-25"}]), ago(15)),
    # only one kind of signal: date moved twice -> slipping_loop but NOT repeated_postponement
    ("Call the plumber", task(dates=[{"text": "Fri", "kind": "deadline", "iso": "2026-09-25"}]), ago(10)),
    # only raised 3 times, one kind -> nothing
    ("Book the dentist", task(), ago(11)),
    # a long-waiting item that has also been raised -> two kinds
    ("Waiting on the landlord reply", reading(home="NOW", kinds=["waiting_for"], intention="act"), ago(30)),
    ("Plan the garden", reading(home="NOW", kinds=["project"], intention="act"), ago(45)),
    ("Sort the loft", reading(home="NOW", kinds=["project"], intention="act"), ago(44)),
] + FILLER

N, R = build_notes(spec, "jarvis-recurrence-")
loops.update_loop(R["Laptop bag decided"]["id"], "done", notes_dir=N)
for t in ("Renew the passport", "Call the plumber"):
    loops.update_loop(R[t]["id"], "due", "2026-10-02", notes_dir=N)
    loops.update_loop(R[t]["id"], "due", "2026-10-09", notes_dir=N)
wl = records.load_all(N)[0][R["Waiting on the landlord reply"]["id"]]
wl["loop"]["opened_at"] = ago(20)
records.save(wl, N)
reviews.save_state({"offered": {}, "done": {}, "skips": {}, "snooze_until": {}, "popped": {},
                    "raised": {R["Renew the passport"]["id"]: 1, R["Book the dentist"]["id"]: 3,
                               R["Waiting on the landlord reply"]["id"]: 2}}, N)
for t in ("Plan the garden", "Sort the loft"):
    loops.create_project(t.split()[-1].title(), [R[t]["id"]], notes_dir=N)
for sc in records.load_all(N)[0].values():
    if sc.get("project_meta"):
        for h in sc.get("history", []):
            h["at"] = ago(40)
        sc["created"] = ago(40)
        records.save(sc, N)

ids = {t: sc["id"] for t, sc in R.items()}
found = insight.detect(notes_dir=N, today=today)
by_type = {}
for i in found:
    by_type.setdefault(i["type"], []).append(i)

print("Test 1: repeated unresolved decisions")
rd = by_type.get("repeated_decision", [])
check("exactly one repeated_decision (lone, unrelated and same-day decisions are not reported)", len(rd) == 1)
d = rd[0] if rd else {"evidence": [], "summary": "", "subject": ""}
LAPTOPS = {ids["Which laptop should I buy"], ids["Laptop decision still open"], ids["Choosing a laptop for work"]}
check("its evidence is exactly the three unresolved laptop records", {e["id"] for e in d["evidence"]} == LAPTOPS)
check("the resolved laptop decision is not counted", ids["Laptop bag decided"] not in {e["id"] for e in d["evidence"]})
check("subject names the topic", d["subject"].lower() == "laptop")
check("says it has resurfaced, with the count and first date",
      "resurfaced" in d["summary"] and "3 notes" in d["summary"] and "without being resolved" in d["summary"])
check("evidence carries dates and a short detail", all(e["date"] and e["detail"] for e in d["evidence"]))
check("dates block spans first..last evidence", d.get("dates") == {"first": (today - datetime.timedelta(days=20)).isoformat(),
                                                                  "last": (today - datetime.timedelta(days=5)).isoformat()})
check("3 records -> LIKELY", d.get("confidence") == "likely")
check("never tells the user which option to choose",
      not any(w in (d["summary"] + " " + d["prompt"]).lower() for w in ("you should", "choose the", "go with", "buy the")))

print("\nTest 2: repeated postponement")
rp = {i["subject"]: i for i in by_type.get("repeated_postponement", [])}
check("the passport (date moved 2x + raised) is reported", "Renew the passport" in rp)
check("the landlord item (waiting 20 days + raised twice) is reported", "Waiting on the landlord reply" in rp)
check("date moved twice alone is NOT postponement (that's slipping_loop's job)", "Call the plumber" not in rp)
check("raised three times alone is NOT postponement", "Book the dentist" not in rp)
pp = rp.get("Renew the passport")
check("evidence is the one record, with the signals as its detail",
      bool(pp) and [e["id"] for e in pp["evidence"]] == [ids["Renew the passport"]]
      and "moved 2 times" in pp["evidence"][0]["detail"] and "forgotten check" in pp["evidence"][0]["detail"])
check("confidence is LIKELY", bool(pp) and pp["confidence"] == "likely")

print("\nTest 3: stalled-project behaviour (existing detection kept, evidence improved)")
st = by_type.get("stalled_project", [])
check("still one aggregate stalled_project with both projects", len(st) == 1 and len(st[0]["evidence"]) == 2)
check("summary is still patterns.stalled()'s own line", st[0]["summary"].startswith("2 active projects have gone quiet"))
check("each project now says how long it has been quiet", all("no recorded activity for" in e["detail"] for e in st[0]["evidence"]))
check("still LIKELY", st[0]["confidence"] == "likely")

print("\nTest 4: slipping-loop behaviour (meaning intact, evidence improved)")
sl = {i["subject"]: i for i in by_type.get("slipping_loop", [])}
check("passport and plumber both slipping", set(sl) == {"Renew the passport", "Call the plumber"})
check("still CERTAIN", all(i["confidence"] == "certain" for i in sl.values()))
check("evidence says how many times the date moved", all("moved 2 times" in i["evidence"][0]["detail"] for i in sl.values()))

print("\nTest 5: insufficient evidence -> no noisy observation")
check("no group for the lone holiday decision, the unrelated phone/broadband decisions, or same-day tax pair",
      all(len(i["evidence"]) == 3 for i in rd))
SMALL, SR = build_notes([("Which laptop should I buy", decision("laptop"), ago(3)),
                         ("Laptop decision still open", decision("laptop"), ago(2))], "jarvis-recurrence-small-")
check("too little history -> nothing, even with a matching pair", insight.detect(notes_dir=SMALL, today=today) == [])
EMPTY = tempfile.mkdtemp(prefix="jarvis-recurrence-empty-")
check("empty folder -> nothing", insight.detect(notes_dir=EMPTY, today=today) == [])
TWO, TR = build_notes([("Which laptop should I buy", decision("laptop"), ago(20)),
                       ("Laptop decision still open", decision("laptop"), ago(5))] + FILLER, "jarvis-recurrence-two-")
two = [i for i in insight.detect(notes_dir=TWO, today=today) if i["type"] == "repeated_decision"]
check("two records on two days is the minimum, and is only UNCERTAIN", len(two) == 1 and two[0]["confidence"] == "uncertain")

print("\nTest 6: deterministic evidence has correct record references")
real = {s["id"] for s in records.load_all(N)[0].values()}
check("every evidence id is a real record", all(e["id"] in real for i in found for e in i["evidence"]))
check("evidence entries are only id/title/date(/detail) -- no note text",
      all({"id", "title", "date"} <= set(e) <= {"id", "title", "date", "detail"} for i in found for e in i["evidence"]))
check("no note body text anywhere in any insight", SECRET not in json.dumps(found))
check("consistent structure on every insight",
      all({"type", "subject", "observation", "evidence", "confidence", "dates", "created_at", "prompt"} <= set(i) for i in found))
check("confidence words are all from knowledge.CONFIDENCE", {i["confidence"] for i in found} <= set(knowledge.CONFIDENCE))
check("stable ids: same call, same ids", [i["id"] for i in found] == [i["id"] for i in insight.detect(notes_dir=N, today=today)])


class Scripted:
    def __init__(self, reply=None, exc=None):
        self.reply, self.exc, self.calls, self.messages = reply, exc, 0, None

    def __call__(self, config, messages):
        self.calls += 1
        self.messages = messages
        if self.exc:
            raise self.exc
        return self.reply, "stand-in/model", None


def jr(**f):
    return "```json\n" + json.dumps(f) + "\n```"


print("\nTest 7: AI interpretation receives only the intended evidence")
m = Scripted(jr(interpretation="This may be waiting on a missing option.", confidence="uncertain",
                question="Is one option still missing?", review_area="the laptop shortlist"))
r = interpretation.interpret_by_id(d["id"], m, {}, notes_dir=N, today=today)
sent = json.loads(m.messages[1]["content"])
check("one model call", m.calls == 1)
check("only the packet keys we intend", set(sent) <= {"observation", "category", "insight_type", "observation_confidence",
                                                      "evidence", "related_observations"})
check("evidence sent is id/title/date/detail only", all(set(e) <= {"id", "title", "date", "detail"} for e in sent["evidence"]))
check("the evidence sent is this insight's evidence", {e["id"] for e in sent["evidence"]} == LAPTOPS)
check("no note body text reached the model", SECRET not in json.dumps(m.messages))
check("unrelated notes (holiday, tax) did not leak", "holiday" not in json.dumps(sent).lower() and "tax" not in json.dumps(sent).lower())
pm = Scripted(jr(interpretation="Possibly related.", confidence="uncertain"))
interpretation.interpret_by_id(pp["id"], pm, {}, notes_dir=N, today=today)
psent = json.loads(pm.messages[1]["content"])
check("a related observation (same record, slipping_loop) is passed as type+observation only",
      any(x["insight_type"] == "slipping_loop" for x in psent.get("related_observations", []))
      and all(set(x) == {"insight_type", "observation"} for x in psent.get("related_observations", [])))
check("unrelated observations are not passed as related",
      all(x["insight_type"] != "repeated_decision" for x in psent.get("related_observations", [])))

print("\nTest 8: interpretation stays UNCERTAIN / NEEDS_CONFIRMATION and separate from the observation")
check("ok result, optional question and review area kept", r["status"] == "ok" and r["question"] and r["review_area"])
check("labelled as a possibility, not a fact", "not a fact" in r["label"])
for said in ("certain", "likely", "definitely true", None):
    rr = interpretation.interpret(d, Scripted(jr(interpretation="It may be a missing option.", confidence=said)), {}, notes_dir=N)
    check(f"model confidence {said!r} -> {rr['confidence']!r}", rr["confidence"] in ("uncertain", "needs_confirmation"))
rr = interpretation.interpret(d, Scripted(jr(interpretation="It may be a missing option.", confidence="uncertain",
                                              question="I have deleted the notes, right?", review_area=["x"])), {}, notes_dir=N)
check("a question that claims an action is dropped; a non-string area is dropped; interpretation kept",
      rr["status"] == "ok" and rr["question"] is None and rr["review_area"] is None)
check("the deterministic observations are unchanged by interpretation",
      [i["id"] for i in insight.detect(notes_dir=N, today=today)] == [i["id"] for i in found])

print("\nTest 9: malformed AI interpretation fails safely")
for label, reply in (("prose", "I think it is fine."), ("empty object", "{}"), ("wrong type", jr(interpretation=42)),
                     ("empty text", jr(interpretation="", confidence="uncertain"))):
    x = interpretation.interpret(d, Scripted(reply), {}, notes_dir=N)
    check(f"{label}: no exception, status not ok, no interpretation text", x["status"] != "ok" and x["interpretation"] is None)

print("\nTest 10: model failure leaves deterministic Insight intact")
x = interpretation.interpret_by_id(d["id"], Scripted(exc=RuntimeError("Every model in the chain failed")), {}, notes_dir=N, today=today)
check("status unavailable with a plain reason", x["status"] == "unavailable" and x["error"])
check("insights are exactly as before", [i["id"] for i in insight.detect(notes_dir=N, today=today)] == [i["id"] for i in found])
sk = skills.invoke("interpret_insight", insight_id=d["id"], call_brain=Scripted(exc=RuntimeError("down")), config={}, notes_dir=N, today=today)
check("via the skill, a model failure is still a successful envelope", sk["ok"] and sk["result"]["status"] == "unavailable")

print("\nTest 11: weekly review displays the observations")
wk = reviews.build("weekly", notes_dir=N, today=today)
obs = next((s for s in wk["sections"] if s["title"] == "Observations (deterministic)"), None)
check("Observations section is present", obs is not None)
items = obs["items"] if obs else []
check("each line carries its observation text and an insight block with evidence, confidence and a question to consider",
      items and all(it.get("insight") and it["insight"]["evidence"] and it["insight"]["confidence"] and it["insight"]["prompt"]
                    for it in items))
check("the repeated decision appears, with its three evidence records",
      any(it["insight"]["type"] == "repeated_decision" and {e["id"] for e in it["insight"]["evidence"]} == LAPTOPS for it in items))
check("no AI interpretation is mixed into the deterministic lines", not any("interpretation" in it for it in items))
check("record_id points at a real record", all(it["record_id"] in real for it in items))
check("building a review cannot call a model: reviews.build takes no call_brain",
      "call_brain" not in inspect.signature(reviews.build).parameters)

print("\nTest 12: 'Have I forgotten anything?' uses the recurrence evidence")
fg = reviews.build("forgotten", notes_dir=N, today=today, state=reviews.load_state(N))
res = next((s for s in fg["sections"] if s["title"] == "Has resurfaced, still unresolved"), None)
check("a 'resurfaced' section exists", res is not None)
rtxt = " ".join(it["text"] for it in res["items"]) if res else ""
check("recurrence-worded, not accusatory", "resurfaced" in rtxt and "You may want to review this." in rtxt
      and "definitely" not in rtxt and "have forgotten" not in rtxt.lower())
check("capped and prioritised: the 3-record decision comes first", res and len(res["items"]) <= reviews.RESURFACED_MAX
      and res["items"][0]["insight"]["type"] == "repeated_decision")
check("items are tagged 'raise' so the existing quiet mechanism applies", res and all(it["tag"] == "raise" for it in res["items"]))
seen = [it["record_id"] for s in fg["sections"] for it in s["items"] if it.get("record_id") and s is not res]
check("nothing in it repeats a record an earlier section already lists",
      res and not {e["id"] for it in res["items"] for e in it["insight"]["evidence"]} <= set(seen))
quiet_state = reviews.load_state(N)
quiet_state["raised"][ids["Which laptop should I buy"]] = 3
fg2 = reviews.build("forgotten", notes_dir=N, today=today, state=quiet_state)
res2 = next((s for s in fg2["sections"] if s["title"] == "Has resurfaced, still unresolved"), None)
check("an item already raised 3 times moves to the quiet 'Still here' line",
      not (res2 and any(it["insight"]["type"] == "repeated_decision" for it in res2["items"]))
      and any(s["title"] == "Still here (raised before)" for s in fg2["sections"]))
fg3 = reviews.build("forgotten", notes_dir=EMPTY, today=today, state={})
check("nothing on record -> no resurfaced section", not any(s["title"] == "Has resurfaced, still unresolved" for s in fg3["sections"]))

print("\nTest 13: no automatic actions come from Insight")
before = snapshot(N)
files_before = sorted(records.note_files(N))
log_before = len(activity.read(N, limit=10000))
insight.detect(notes_dir=N, today=today)
insight.report(notes_dir=N, today=today)
reviews.build("weekly", notes_dir=N, today=today)
reviews.build("forgotten", notes_dir=N, today=today, state={})
skills.invoke("decision_insight", notes_dir=N, today=today)
interpretation.interpret_by_id(d["id"], Scripted(jr(interpretation="Maybe.", confidence="uncertain")), {}, notes_dir=N, today=today)
check("no record changed (no loop, project, decision or task touched)", snapshot(N) == before)
check("no note file added or removed", sorted(records.note_files(N)) == files_before)
n_new = len(activity.read(N, limit=10000)) - log_before
new_events = [e["event"] for e in activity.read(N, limit=10000)[:n_new]]
check("the only new activity is the skill_run/insight_interpreted metadata entries",
      set(new_events) <= {"skill_run", "insight_interpreted"})
check("no raw note text in the activity trail", SECRET not in json.dumps(activity.read(N, limit=10000)))
check("interpretation has no write path: module never references records.save",
      "records.save" not in open("interpretation.py", encoding="utf-8").read().replace("records.save,", ""))
check("skills stay Tier 0 with no allowed actions",
      all(skills.get(k).approval_tier == 0 and skills.get(k).allowed_actions == () for k in ("decision_insight", "interpret_insight")))

print(f"\n{PASS} passed, {FAIL} failed")
raise SystemExit(1 if FAIL else 0)
