"""
5.6.1 account routing, multi-source search and the privacy gate: apps/router.py,
apps/search.py, apps/privacy.py, the search_sources skill and POST /apps/search.
Uses FakeConnector only -- no network, no real provider, no real account.
Throwaway folders only; your real notes, config.json and token file are never
touched. Run: python test_apps_search.py
"""
import glob, json, os, re, shutil, sys, tempfile, urllib.error, urllib.request
from http.server import ThreadingHTTPServer

import activity, skills
from apps import accounts, connections, contract, privacy, registry, router, routes, search, tokens
from apps.contract import Capability, Result, SourceRef
from apps.testing import FakeConnector

PASS = FAIL = 0


def check(label, ok):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if ok else (PASS, FAIL + 1)
    print(f"  [{'OK' if ok else 'FAIL'}]{'   ' if ok else ' '}{label}")


def raises(fn, exc):
    try:
        fn()
    except exc:
        return True
    except Exception:          # noqa: BLE001
        return False
    return False


N = tempfile.mkdtemp(prefix="jarvis-appsearch-")
TOK = os.path.join(tempfile.mkdtemp(prefix="jarvis-appsearchtok-"), "app_tokens.json")
REAL_TOKENS_EXISTED = os.path.exists(tokens.DEFAULT_PATH)
REAL_TOKENS_MTIME = os.path.getmtime(tokens.DEFAULT_PATH) if REAL_TOKENS_EXISTED else None


class Fake2(FakeConnector):
    """A second provider, to prove routing never mixes providers up."""
    provider_id = "fake2"
    display_name = "Fake calendar (tests only)"


class ReadOnlyFake(contract.Connector):
    """A provider that can fetch a record but cannot search."""
    provider_id = "fake-readonly"
    display_name = "Fake read-only (tests only)"
    capabilities = frozenset({Capability.READ})
    auth_kind = "none"

    def get(self, account, secret, ref):
        raise contract.NotFound("nothing")


def trail():
    p = activity.path(N)
    return [json.loads(x) for x in open(p, encoding="utf-8")] if os.path.exists(p) else []


def connect(acc, identity):
    connections.begin_connect(acc["id"], N)
    r = connections.finish_connect(acc["id"], {"code": "good", "identity": identity}, N, TOK)
    assert r["ok"], r
    return accounts.get(acc["id"], N)


def msg(i, subject, body, date, message_id=None, sender="someone@example.com"):
    return {"id": i, "subject": subject, "body": body, "date": date, "message_id": message_id, "from": sender}


def run(q, **kw):
    kw.setdefault("notes_dir", N)
    kw.setdefault("tokens_path", TOK)
    return search.run(q, **kw)


def provider_calls(fake, method="search"):
    return [aid for m, aid in fake.calls if m == method]


print("Test 1: an empty provider registry is handled gracefully")
import server  # noqa: E402
# 5.6.2: the real server registers Gmail; set it aside so this suite starts from an empty registry.
check("importing server.py registers only the installed providers (gmail)",
      [p["provider"] for p in registry.list_providers()] == ["gmail"])
registry.unregister("gmail")
out = run("anything")
check("search with no providers: status no_sources, ok False, nothing invented",
      out.status == search.NO_SOURCES and out.ok is False and out.results == [] and out.accounts == [])
check("...with a plain sentence", "No connected sources" in out.summary())
sk = skills.invoke("search_sources", query="anything", notes_dir=N, tokens_path=TOK)
check("the skill runs and reports no_sources (not a crash, not 'nothing found')",
      sk["ok"] is True and sk["result"]["status"] == "no_sources" and sk["result"]["ok"] is False)

fake = registry.register(FakeConnector)
fake2 = registry.register(Fake2)
ro = registry.register(ReadOnlyFake)

# The user's shape: 5+ accounts for one provider, one main, several purposes.
# 5.6.2: new accounts start with allow_ai_context OFF (the design); this suite
# was written for the old ON default, so the accounts it expects in a model packet opt in.
AI = dict(allow_ai_context=True)
personal = accounts.add("fake", "Personal", purposes=["family"], notes_dir=N, **AI)      # first -> main
bills = accounts.add("fake", "Bills", purposes=["invoices", "bank statements"], notes_dir=N, **AI)
work = accounts.add("fake", "Work", purposes=["rota"], groups=["jobs"], notes_dir=N, **AI)
uni = accounts.add("fake", "Uni", groups=["study", "jobs"], notes_dir=N, **AI)
private = accounts.add("fake", "Private", allow_ai_context=False, notes_dir=N)
spare = accounts.add("fake", "Spare", notes_dir=N, **AI)                               # never signed in
cal = accounts.add("fake2", "Personal", notes_dir=N, **AI)                             # same label, other provider
rdo = accounts.add("fake-readonly", "Archive", notes_dir=N, **AI)
check("5.6.2: a newly added account defaults to allow_ai_context OFF",
      accounts.add("fake", "Default check", notes_dir=N)["allow_ai_context"] is False)
accounts.remove(accounts.find_by_label("Default check", N, "fake")[0]["id"], N)

personal = connect(personal, "me@example.com")
bills = connect(bills, "bills@example.com")
work = connect(work, "work@example.com")
uni = connect(uni, "uni@example.com")
private = connect(private, "secret@example.com")
cal = connect(cal, "me@example.com")
fake.mail = {
    "me@example.com": [msg("p1", "Dentist on Friday", "Your dentist appointment is Friday at 10.", "2026-10-01T09:00:00+01:00"),
                       msg("p2", "Family dinner", "Dinner at Mum's on Sunday", "2026-10-05T18:00:00+01:00",
                           message_id="<dinner@example.com>")],
    "bills@example.com": [msg("b1", "Invoice 1042", "Your invoice for October is attached.", "2026-10-03T08:00:00+00:00")],
    "work@example.com": [msg("w1", "Rota", "The rota for next week. Dinner provided Friday.", "2026-10-04T12:00:00+01:00"),
                         msg("w2", "Family dinner", "Dinner at Mum's on Sunday", "2026-10-05T18:00:00+01:00",
                             message_id="<dinner@example.com>")],
    "uni@example.com": [msg("u1", "Essay deadline", "Essay due Monday", "2026-10-06T10:00:00+01:00")],
    "secret@example.com": [msg("s1", "Private dinner plans", "Dinner with Sam; password: hunter2 and card "
                               "4111 1111 1111 1111", "2026-10-07T20:00:00+01:00")],
}
fake2.mail = {"me@example.com": [msg("c1", "Dinner booking", "Table for two", "2026-10-02T19:00:00+01:00",
                                     message_id="<dinner@example.com>")]}

print("Test 2: routing -- explicit account and group")
d = router.route("dinner", accounts_named=["Work"], provider="fake", notes_dir=N)
check("an explicit label selects exactly that account", d.rule == "explicit" and d.ids() == [work["id"]])
d = router.route("dinner", accounts_named=[uni["id"]], notes_dir=N)
check("an explicit id selects exactly that account", d.ids() == [uni["id"]] and d.why[uni["id"]] == "you named it")
d = router.route("dinner", accounts_named=["work"], provider="fake", notes_dir=N)
check("labels match case-insensitively", d.ids() == [work["id"]])
d = router.route("dinner", group="jobs", notes_dir=N)
check("an explicit group selects exactly its members", d.rule == "explicit" and set(d.ids()) == {work["id"], uni["id"]})
d = router.route("dinner", accounts_named=["Bills"], group="study", notes_dir=N)
check("named accounts plus a group: the union, nothing more", set(d.ids()) == {bills["id"], uni["id"]})
check("an unknown account name is refused, never guessed or defaulted",
      raises(lambda: router.route("x", accounts_named=["Nope"], notes_dir=N), router.RoutingError))
check("an unknown or empty group is refused",
      raises(lambda: router.route("x", group="nothing-here", notes_dir=N), router.RoutingError))
check("a label shared by two providers is refused without a provider",
      raises(lambda: router.route("x", accounts_named=["Personal"], notes_dir=N), router.RoutingError))
d = router.route("x", accounts_named=["Personal"], provider="fake2", notes_dir=N)
check("...and resolved when the provider is given", d.ids() == [cal["id"]])
check("naming accounts AND asking for all is refused (contradictory)",
      raises(lambda: router.route("x", accounts_named=["Work"], scope="all", notes_dir=N), router.RoutingError))
check("an unknown scope is refused", raises(lambda: router.route("x", scope="everything", notes_dir=N),
                                            router.RoutingError))
check("a non-list accounts value is refused", raises(lambda: router.route("x", accounts_named=5, notes_dir=N),
                                                     router.RoutingError))
d = router.route("x", accounts_named=["Archive"], notes_dir=N)
check("an explicitly named account whose provider can't search is still chosen (so the reason is reported)",
      d.ids() == [rdo["id"]])

print("Test 3: routing -- purpose, default/main, all")
d = router.route("invoice from october", provider="fake", notes_dir=N)
check("a purpose word ('invoice' ~ 'invoices') selects only that account, and says why",
      d.rule == "purpose" and d.ids() == [bills["id"]] and "invoices" in d.why[bills["id"]])
d = router.route("latest bank statements", provider="fake", notes_dir=N)
check("a multi-word purpose matches only when all its words are present", d.ids() == [bills["id"]])
d = router.route("bank holiday", provider="fake", notes_dir=N)
check("a partial multi-word purpose doesn't match", d.rule == "default")
d = router.route("rota", provider="fake", notes_dir=N)
check("purpose match: 'rota' -> Work", d.rule == "purpose" and d.ids() == [work["id"]])
d = router.route("uni essay", provider="fake", notes_dir=N)
check("a label word also counts (design §3.3 step 2)", d.rule == "purpose" and d.ids() == [uni["id"]])
d = router.route("invoice", scope="default", provider="fake", notes_dir=N)
check("scope 'default' skips purpose matching", d.rule == "default" and d.ids() == [personal["id"]])
d = router.route("dinner", provider="fake", notes_dir=N)
check("no explicit choice, no purpose: the main account only", d.rule == "default" and d.ids() == [personal["id"]]
      and d.why[personal["id"]] == "your main account")
check("...and the other searchable accounts are known, for a widen offer (not searched)",
      {a["id"] for a in d.others} == {bills["id"], work["id"], uni["id"], private["id"], spare["id"]})
d = router.route("dinner", notes_dir=N)
check("across providers, default = each provider's main", set(d.ids()) == {personal["id"], cal["id"]}
      and rdo["id"] not in d.ids())
accounts.update(uni["id"], notes_dir=N, include_in_default_search=True)
d = router.route("dinner", provider="fake", notes_dir=N)
check("include_in_default_search adds that account to the default", set(d.ids()) == {personal["id"], uni["id"]}
      and "your setting" in d.why[uni["id"]])
accounts.update(uni["id"], notes_dir=N, include_in_default_search=False)
accounts.set_main(work["id"], N)
d = router.route("dinner", provider="fake", notes_dir=N)
check("main-account semantics are preserved: after set_main the new main is in the default as the main",
      work["id"] in d.ids() and d.why[work["id"]] == "your main account")
check("...and the old main stays in the default only through its own include_in_default_search setting",
      d.why.get(personal["id"]) == "searched by default (your setting)")
accounts.set_main(personal["id"], N)
d = router.route("dinner", scope="all", provider="fake", notes_dir=N)
check("scope 'all' selects every account of searchable providers",
      set(d.ids()) == {personal["id"], bills["id"], work["id"], uni["id"], private["id"], spare["id"]}
      and d.rule == "all")
d = router.route("dinner", group="all", notes_dir=N)
check("the built-in group 'all' is the explicit expansion rule, minus providers that can't search",
      d.rule == "all" and rdo["id"] not in d.ids() and cal["id"] in d.ids())
old_max = router.MAX_ACCOUNTS
router.MAX_ACCOUNTS = 2
check("a fan-out above the cap is refused, never silently truncated",
      raises(lambda: router.route("x", scope="all", notes_dir=N), router.RoutingError))
router.MAX_ACCOUNTS = old_max
check("routing is deterministic (same request, same decision)",
      router.route("rota", notes_dir=N).to_dict() == router.route("rota", notes_dir=N).to_dict())
check("the decision explains itself in a sentence", "Work" in router.route("rota", notes_dir=N).explain())

print("Test 4: default search, no silent widening, explicit widening")
fake.calls.clear()
out = run("dinner", provider="fake")
check("a default search returns the main account's result", out.status == "results"
      and [r.ref.external_id for r in out.results] == ["p2"])
check("only the main account was asked", provider_calls(fake) == [personal["id"]])
check("every result keeps its account identity and source reference",
      all(r.ref.account_id == personal["id"] and r.account_label == "Personal" and r.url for r in out.results))
check("a successful search makes no widen offer", out.widen_offer is None)
fake.calls.clear()
out = run("essay", provider="fake")
check("nothing in the main account: status no_results (not failed)", out.status == "no_results" and out.ok)
check("...and NOTHING else was searched (no silent widening)", provider_calls(fake) == [personal["id"]])
check("...instead a widen offer names the other accounts",
      out.widen_offer and {a["label"] for a in out.widen_offer["accounts"]} == {"Bills", "Work", "Uni", "Private", "Spare"})
check("...and the reply asks rather than acts", "Search your other accounts" in out.summary())
fake.calls.clear()
again = run("essay", accounts_named=out.widen_offer["request"]["accounts"], provider="fake")
check("the user's yes (a request naming the offered accounts) searches exactly those",
      set(provider_calls(fake)) == {bills["id"], work["id"], uni["id"], private["id"]}
      and [r.ref.external_id for r in again.results] == ["u1"])
check("...a never-signed-in account among them is reported, not hidden, and not called",
      spare["id"] not in provider_calls(fake)
      and [a.error["kind"] for a in again.accounts if a.account_id == spare["id"]] == ["auth_required"])
check("...so that search is partial, with Uni's result", again.status == "partial" and again.ok)
check("an explicit search makes no further widen offer", again.widen_offer is None)
fake.calls.clear()
out = run("dinner", scope="all", provider="fake")
check("scope 'all' searches every account", set(provider_calls(fake)) == {personal["id"], bills["id"], work["id"],
                                                                           uni["id"], private["id"]})

print("Test 5: multi-account results, identity, dedupe and linking (never merging)")
ids = [(r.ref.account_id, r.ref.external_id) for r in out.results]
check("the same email in two accounts is two results", (personal["id"], "p2") in ids and (work["id"], "w2") in ids)
check("distinct records are never merged (w1 also mentions dinner, kept)", (work["id"], "w1") in ids)
dd = out.to_dict()
grouped = [r for r in dd["results"] if r.get("group")]
check("same Message-ID across accounts is linked as one group, both refs kept",
      len(grouped) == 2 and grouped[0]["group"] == grouped[1]["group"]
      and grouped[0]["also_in"][0]["ref"]["account_id"] == grouped[1]["ref"]["account_id"])
check("an unrelated record carries no group", all("group" not in r for r in dd["results"]
                                                  if r["ref"]["external_id"] in ("w1", "s1")))
out2 = run("dinner", scope="all")
c1 = [r for r in out2.to_dict()["results"] if r["ref"]["provider"] == "fake2"]
check("the same Message-ID at a different provider is returned but not linked to it",
      len(c1) == 1 and "group" not in c1[0] and out2.status == "partial")   # partial: Spare isn't signed in
fake.mail["bills@example.com"].append(fake.mail["bills@example.com"][0])        # the provider repeats a record
fake.mail["bills@example.com"].append(msg("b2", "Invoice 1042", "Your invoice for October is attached.",
                                          "2026-10-03T08:00:00+00:00"))          # identical text, different record
out = run("invoice", accounts_named=["Bills"])
check("an exact repeat (same provider+account+id) is dropped; an identical-looking different record is kept",
      sorted(r.ref.external_id for r in out.results) == ["b1", "b2"])
fake.mail["bills@example.com"] = fake.mail["bills@example.com"][:1]
out = run("dinner", scope="all", provider="fake")
stamps = [r.timestamp for r in out.results]
check("results are newest first", stamps == sorted(stamps, reverse=True))
out = run("dinner", scope="all", provider="fake", limit=2)
check("the overall limit is applied and the cut is counted", len(out.results) == 2 and out.truncated >= 1)
check("results expose who/what/when, a link and fixed authority",
      all(set(r) >= {"ref", "title", "snippet", "timestamp", "url", "account_label", "authority"}
          and r["authority"] == "external-original" for r in out.to_dict()["results"]))

print("Test 6: partial failures, typed reasons, and empty vs failed vs unsupported")
fake.fail_for[work["id"]] = contract.AuthExpired("token rejected")
out = run("dinner", accounts_named=["Personal", "Work"], provider="fake")
check("one account failing still returns the other's results",
      out.status == "partial" and out.ok and [r.ref.account_id for r in out.results] == [personal["id"]])
wo = [a for a in out.accounts if a.account_id == work["id"]][0]
check("the failure is named with its typed reason", wo.outcome == "failed" and wo.error["kind"] == "auth_expired")
check("the sentence names the failed account and why", "Couldn't search Work (needs you to sign in again)" in out.summary())
check("the failure is persisted on the account (needs_reauth)", accounts.get(work["id"], N)["status"] == "needs_reauth")
fake.calls.clear()
out = run("rota", accounts_named=["Work"])
check("next time it is refused up front without calling the provider",
      provider_calls(fake) == [] and out.status == "failed" and not out.ok
      and out.accounts[0].error["kind"] == "auth_expired")
check("a failed search is never reported as 'nothing found'", "nothing matched" not in out.summary()
      and out.results == [])
work = connect(work, "work@example.com")                                        # sign in again
fake.fail_for[work["id"]] = contract.PermissionRevoked("access removed")
out = run("rota", accounts_named=["Work"])
check("revoked access: its own kind", out.accounts[0].error["kind"] == "permission_revoked")
work = connect(work, "work@example.com")
for exc, kind in ((contract.RateLimited("slow down", retry_after=30), "rate_limited"),
                  (contract.ProviderDown("503"), "provider_down"),
                  (RuntimeError("boom with secret ya29.abcdefghijk"), "contract_violation")):
    fake.fail_for[work["id"]] = exc
    out = run("rota", accounts_named=["Work"])
    check(f"{kind}: reported as such", out.accounts[0].error["kind"] == kind)
check("an unexpected connector exception never leaks its text", "ya29" not in json.dumps(out.to_dict())
      and "boom" not in json.dumps(out.to_dict()))
work = connect(work, "work@example.com")
connections.disconnect(work["id"], N, TOK)
fake.calls.clear()
out = run("rota", accounts_named=["Work"])
check("a disconnected account: auth_required, provider not called",
      out.accounts[0].error["kind"] == "auth_required" and provider_calls(fake) == [])
work = connect(work, "work@example.com")
out = run("anything", accounts_named=["Archive"])
check("a provider that can't search: 'unsupported', distinct from empty or failed sign-in",
      out.status == "failed" and out.accounts[0].error["kind"] == "unsupported"
      and "it can't search" in out.summary())
out = run("zzzz-nothing", accounts_named=["Work"])
check("an empty result: status no_results, account outcome 'empty'",
      out.status == "no_results" and out.accounts[0].outcome == "empty" and out.ok)
fake.delay_for[uni["id"]] = 1.5
out = run("dinner", accounts_named=["Personal", "Uni"], provider="fake", deadline=0.3)
check("an account that doesn't answer in time: 'timeout', the others still returned",
      out.status == "partial" and [a.error["kind"] for a in out.accounts if a.account_id == uni["id"]] == ["timeout"]
      and [r.ref.account_id for r in out.results] == [personal["id"]])
fake.delay_for.clear()
fake.fail_for[personal["id"]] = contract.ProviderDown("down")
out = run("dinner", provider="fake")
check("the default account failing: status failed, offer to widen -- still no silent widening",
      out.status == "failed" and out.widen_offer and provider_calls(fake)[-1] == personal["id"]
      and bills["id"] not in provider_calls(fake)[-3:])
connect(personal, "me@example.com")

print("Test 7: request validation and limits")
for q, kw, why in (("", {}, "an empty query"), ("x" * 501, {}, "an over-long query"),
                   (None, {}, "a non-text query"), ("dinner", {"limit": 0}, "limit 0"),
                   ("dinner", {"limit": 51}, "limit 51"), ("dinner", {"limit": True}, "a boolean limit"),
                   ("dinner", {"since": "last tuesday"}, "a bad date")):
    out = run(q, **kw)
    check(f"{why} is refused as invalid, before anything is searched", out.status == "invalid" and not out.ok)
fake.calls.clear()
run("dinner", accounts_named=["Nope"])
check("a routing refusal searches nothing", provider_calls(fake) == [])
out = run("dinner", provider="gmail")
check("an uninstalled provider: invalid with provider_unavailable", out.status == "invalid"
      and out.error["kind"] == "provider_unavailable")
fake.mail["me@example.com"].append(msg("p3", "Long", "dinner " + "word " * 400, "2026-09-01T00:00:00+00:00"))
out = run("long", accounts_named=[personal["id"]])
check("extracted content is bounded (snippet <= 500 characters)", all(len(r.snippet) <= contract.SNIPPET_MAX
                                                                      for r in out.results))
fake.mail["me@example.com"].pop()

print("Test 8: a damaged accounts file fails closed")
N2 = tempfile.mkdtemp(prefix="jarvis-appsearch2-")
os.makedirs(os.path.dirname(accounts.path(N2)), exist_ok=True)
open(accounts.path(N2), "w", encoding="utf-8").write("{not json")
out = search.run("dinner", notes_dir=N2, tokens_path=TOK)
check("search: status failed, accounts_unreadable, nothing searched",
      out.status == "failed" and out.error["kind"] == "accounts_unreadable" and out.results == [])
check("the damaged file is left exactly as it was", open(accounts.path(N2), encoding="utf-8").read() == "{not json")

print("Test 9: the privacy gate -- per-account permission, fail closed")
out = run("dinner", scope="all", provider="fake")
pk = search.for_model(out, notes_dir=N)
check("results from an account with allow_ai_context off are withheld",
      all(s["account_id"] != private["id"] for s in pk.sources.values())
      and any(w["account_id"] == private["id"] and w["reason"] == "ai_context_off" for w in pk.withheld))
check("...and none of its text is in the packet", "hunter2" not in json.dumps(pk.to_dict())
      and "Private dinner" not in json.dumps(pk.to_dict()))
check("...while still shown to the user in the search itself", any(r.ref.account_id == private["id"] for r in out.results))
data = json.load(open(accounts.path(N), encoding="utf-8"))
for a in data["accounts"]:
    if a["id"] == work["id"]:
        del a["allow_ai_context"]
json.dump(data, open(accounts.path(N), "w", encoding="utf-8"))
pk = search.for_model(run("dinner", scope="all", provider="fake"), notes_dir=N)
check("a missing allow_ai_context flag withholds (fail closed), never defaults to allowed",
      all(s["account_id"] != work["id"] for s in pk.sources.values()))
accounts.update(work["id"], notes_dir=N, allow_ai_context=True)
gone = Result(SourceRef("fake", "acc_deadbeef", "x1", "message"), "Ghost", "boo", account_label="Ghost")
pk = privacy.for_model([gone], notes_dir=N)
check("a result whose account no longer exists is withheld", pk.items == () and pk.withheld[0]["reason"] == "account_unknown")
wrong = Result(SourceRef("fake2", personal["id"], "x1", "message"), "Mismatch", "boo", account_label="Personal")
check("a result claiming the wrong provider for its account is withheld",
      privacy.for_model([wrong], notes_dir=N).withheld[0]["reason"] == "account_mismatch")
check("the damaged accounts file: the gate refuses outright",
      raises(lambda: privacy.for_model([gone], notes_dir=N2), privacy.PrivacyGateError))

print("Test 10: the privacy gate -- minimisation, provenance, redaction")
long_body = ("intro " * 40) + "the gate code is 4111 1111 1111 1111 for the dinner party " + ("outro " * 40)
fake.mail["me@example.com"].append(msg("p9", "Dinner party", long_body, "2026-10-09T00:00:00+00:00",
                                       sender="friend@example.com"))
out = run("party", accounts_named=[personal["id"]])
pk = search.for_model(out, {"excerpt_chars": 120}, notes_dir=N)
it = pk.items[0]
check("the excerpt is cut to the policy length (not the whole snippet)", len(it["excerpt"]) <= 122
      and len(it["excerpt"]) < len(out.results[0].snippet))
check("the excerpt is centred on the query word, not just the start", "party" in it["excerpt"])
check("card numbers are hidden by brain.redact and counted", "4111" not in json.dumps(pk.to_dict()) and pk.hidden >= 1)
check("no addresses or links by default", "participants" not in it and "url" not in it
      and "friend@example.com" not in json.dumps(pk.items) and "me@example.com" not in json.dumps(pk.to_dict()))
check("the account appears by your label, never its address", it["account_label"] == "Personal")
check("provenance: S1 maps back to the full SourceRef locally",
      pk.sources["S1"] == {"provider": "fake", "account_id": personal["id"], "external_id": "p9", "kind": "message"})
check("each item is marked as an external original (source material, not a summary or inference)",
      it["authority"] == "external-original")
pk2 = search.for_model(out, {"include_participants": True, "include_links": True}, notes_dir=N)
check("participants and links only when the policy asks", pk2.items[0]["participants"] == ["friend@example.com"]
      and pk2.items[0]["url"].startswith("https://"))
fake.mail["me@example.com"].pop()
big = run("dinner", scope="all", provider="fake")
pk = search.for_model(big, {"max_items": 1}, notes_dir=N)
check("max_items is enforced; the rest are counted as withheld", len(pk.items) == 1
      and any(w["reason"] == "over_item_limit" for w in pk.withheld))
pk = search.for_model(big, {"total_chars": 60, "excerpt_chars": 40}, notes_dir=N)
check("the total size budget is enforced", sum(len(i["title"]) + len(i["excerpt"]) for i in pk.items) <= 60)
for bad in ({"max_items": 0}, {"max_items": 99}, {"excerpt_chars": 5000}, {"total_chars": True},
            {"include_links": "yes"}, {"something": 1}, "max"):
    check(f"an out-of-bounds policy {bad!r} is refused",
          raises(lambda: search.for_model(big, bad, notes_dir=N), privacy.PrivacyGateError))
note = pk.to_dict()["note"]
check("the packet makes no claim of anonymity or safety", "not anonymised" in note
      and not re.search(r"(?<!not )\b(anonymised|anonymized|safe to send)\b", note))
text = privacy.render_for_model(search.for_model(big, notes_dir=N), notes_dir=N)
check("the rendered block labels source material and how to treat inferences",
      text.startswith("RETRIEVED SOURCE EXCERPTS") and "inference" in text and "[S1]" in text)
check("the rendered block carries no addresses, links or the private account's text",
      "@example.com" not in text and "https://" not in text and "hunter2" not in text)
check("an empty packet renders as nothing (no invented 'source')",
      privacy.render_for_model(privacy.for_model([], notes_dir=N), notes_dir=N) == "")

print("Test 11: the privacy gate can't be bypassed")
pk = search.for_model(big, notes_dir=N)
check("a raw list of Results can't be rendered for a model",
      raises(lambda: privacy.render_for_model(big.results, notes_dir=N), privacy.PrivacyGateError))
check("a dict (e.g. an API result) can't go through the gate",
      raises(lambda: privacy.for_model([big.to_dict()["results"][0]], notes_dir=N), privacy.PrivacyGateError))
check("text can't go through the gate", raises(lambda: privacy.for_model(["some text"], notes_dir=N),
                                               privacy.PrivacyGateError))


class Inference(Result):
    pass


inf = Inference(SourceRef("fake", personal["id"], "i1", "message"), "Guess", "probably", account_label="Personal")
object.__setattr__(inf, "authority", "ai-inference")
check("an AI inference dressed as a Result is refused", raises(lambda: privacy.for_model([inf], notes_dir=N),
                                                               privacy.PrivacyGateError))
check("for_model needs a real search outcome", raises(lambda: search.for_model(big.to_dict(), notes_dir=N),
                                                      privacy.PrivacyGateError))
forged = privacy.ModelPacket(pk.items, pk.sources, pk.withheld, pk.hidden, pk.policy, seal="0" * 64)
check("a hand-made packet with a made-up seal is refused",
      raises(lambda: privacy.render_for_model(forged, notes_dir=N), privacy.PrivacyGateError))
unsealed = privacy.ModelPacket(pk.items, pk.sources, pk.withheld, pk.hidden, pk.policy)
check("an unsealed packet is refused", raises(lambda: privacy.render_for_model(unsealed, notes_dir=N),
                                              privacy.PrivacyGateError))
pk.items[0]["excerpt"] = "smuggled extra text"
check("a packet altered after the gate is refused",
      raises(lambda: privacy.render_for_model(pk, notes_dir=N), privacy.PrivacyGateError))
pk = search.for_model(big, notes_dir=N)
pk.sources["S9"] = {"provider": "fake", "account_id": private["id"], "external_id": "s1", "kind": "message"}
check("adding a source after the gate is refused", raises(lambda: privacy.render_for_model(pk, notes_dir=N),
                                                          privacy.PrivacyGateError))
pk = search.for_model(big, notes_dir=N)
accounts.update(personal["id"], notes_dir=N, allow_ai_context=False)
check("turning an account's AI permission off after building blocks the render (re-checked at render time)",
      raises(lambda: privacy.render_for_model(pk, notes_dir=N), privacy.PrivacyGateError))
accounts.update(personal["id"], notes_dir=N, allow_ai_context=True)
check("...and a fresh build then works", privacy.render_for_model(search.for_model(big, notes_dir=N), notes_dir=N))
entries = [e for e in trail() if e["event"] == "app_model_context"]
check("every packet build is logged with counts only",
      entries and all(set(e["detail"]) <= {"items", "accounts", "withheld", "withheld_reasons", "hidden"}
                      for e in entries))

print("Test 12: the search_sources skill")
s = skills.get("search_sources")
check("search_sources is registered and implemented", s is not None and s.status == skills.IMPLEMENTED)
check("it is Tier 0 and has no allowed actions (cannot send, modify or delete)",
      s.approval_tier == 0 and s.allowed_actions == ())
check("it routes through apps/search.py and the connections gate",
      s.tools == ("apps.search.run", "apps.connections.search_with_results"))
r = skills.invoke("search_sources", query="rota", notes_dir=N, tokens_path=TOK)
check("invoking it returns results with provenance and a sentence",
      r["ok"] and r["result"]["status"] == "results" and r["result"]["results"][0]["ref"]["account_id"] == work["id"]
      and "Searched Work" in r["result"]["spoken"])
check("its routing is explained", r["result"]["routing"]["rule"] == "purpose")
r = skills.invoke("search_sources", query="dinner", accounts=["Personal", "Work"], provider="fake",
                  notes_dir=N, tokens_path=TOK)
check("it accepts named accounts", {a["label"] for a in r["result"]["accounts"]} == {"Personal", "Work"})
r = skills.invoke("search_sources", query="", notes_dir=N, tokens_path=TOK)
check("an invalid request comes back as status invalid, not an exception",
      r["ok"] is True and r["result"]["status"] == "invalid")
check("the skill's result holds no model packet (nothing goes to a model)", "model_packet" not in json.dumps(r))

print("Test 13: POST /apps/search through the real server (throwaway notes and tokens)")
real = {"NOTES_DIR": server.NOTES_DIR, "load_config": server.load_config}
real_tok = tokens.DEFAULT_PATH
server.NOTES_DIR = N
server.load_config = lambda: {}          # never the real config.json
tokens.DEFAULT_PATH = TOK                # never the real token file
srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
import threading  # noqa: E402
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_port}"


def post(path, body, origin=None, raw=None):
    data = raw if raw is not None else json.dumps(body).encode()
    req = urllib.request.Request(base + path, data=data, method="POST",
                                 headers={"Content-Type": "application/json", **({"Origin": origin} if origin else {})})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


try:
    st, js = post("/apps/search", {"query": "dinner", "provider": "fake"})
    check("a valid search: 200, ok, results with account and source ref",
          st == 200 and js["ok"] and js["status"] == "results" and js["results"][0]["ref"]["account_id"] == personal["id"])
    check("the response says how accounts were chosen and how each went",
          js["routing"]["rule"] == "default" and js["accounts"][0]["outcome"] == "ok" and "counts" in js)
    st, js = post("/apps/search", {"query": "essay", "provider": "fake"})
    check("no results: status no_results with a widen offer (nothing else searched)",
          js["status"] == "no_results" and js["ok"] and js["widen_offer"]["request"]["accounts"])
    fake.fail_for[work["id"]] = contract.AuthExpired("x")
    st, js = post("/apps/search", {"query": "dinner", "accounts": ["Personal", "Work"], "provider": "fake"})
    check("partial failure: ok, partial true, the failed account named with a reason",
          js["status"] == "partial" and js["partial"] is True
          and [a["error"]["kind"] for a in js["accounts"] if a["label"] == "Work"] == ["auth_expired"])
    work = connect(work, "work@example.com")
    for body, why in (({}, "no query"), ({"query": 5}, "a non-text query"), ({"query": "x", "limit": "10"}, "a text limit"),
                      ({"query": "x", "accounts": "Work"}, "accounts not a list"),
                      ({"query": "x", "scope": "everything"}, "a bad scope"),
                      ({"query": "x", "for_model": "yes"}, "for_model not a boolean"),
                      ({"query": "x", "context": {"max_items": 3}}, "context without for_model"),
                      ({"query": "x", "for_model": True, "context": {"max_items": 999}}, "an out-of-bounds context"),
                      ({"query": "x", "drop_table": 1}, "an unknown field"), ({"query": "x" * 600}, "an over-long query")):
        st, js = post("/apps/search", body)
        check(f"invalid ({why}): 200, ok false, status invalid, plain message",
              st == 200 and js["ok"] is False and js["status"] == "invalid" and js["error"]["message"])
    st, js = post("/apps/search", None, raw=b"[1,2,3]")
    check("a non-object body is refused as invalid", js["ok"] is False and js["status"] == "invalid")
    st, js = post("/apps/search", {"query": "dinner", "scope": "all", "provider": "fake", "for_model": True,
                                   "context": {"max_items": 3}})
    mp = js["model_packet"]
    check("for_model: the packet that WOULD be sent is returned for inspection, minimised and labelled",
          mp and mp["kind"] == "model_packet" and len(mp["items"]) <= 3 and "Preview only" in mp["note"])
    check("...without the private account's text", "hunter2" not in json.dumps(mp))
    check("...and without its seal", "seal" not in json.dumps(mp))
    st, js = post("/apps/search", {"query": "dinner"}, origin="https://evil.example")
    check("a cross-site POST is refused by the existing origin check", st == 403)
    real_run = search.run
    search.run = lambda *a, **k: (_ for _ in ()).throw(RuntimeError(r"C:\secret\path ya29.TOKEN"))
    try:
        st, js = post("/apps/search", {"query": "dinner"})
    finally:
        search.run = real_run
    check("an unexpected error: generic message, no exception text or path",
          js["ok"] is False and "secret" not in json.dumps(js) and "ya29" not in json.dumps(js))
    req = urllib.request.Request(base + "/apps/search")
    try:
        urllib.request.urlopen(req, timeout=10)
        got = 200
    except urllib.error.HTTPError as e:
        got = e.code
    check("GET /apps/search is not a route (POST only)", got == 404)
    registry.unregister("fake"); registry.unregister("fake2"); registry.unregister("fake-readonly")
    st, js = post("/apps/search", {"query": "dinner"})
    check("an empty provider registry through the route: no_sources, ok false",
          js["status"] == "no_sources" and js["ok"] is False)
    registry.register(fake); registry.register(fake2); registry.register(ro)
    st, js = post("/apps/accounts/update", {"account_id": uni["id"], "purposes": ["essays"]})
    check("the existing /apps/accounts routes still work", js["ok"] and js["account"]["purposes"] == ["essays"])
finally:
    srv.shutdown()
    tokens.DEFAULT_PATH = real_tok
    for k, v in real.items():
        setattr(server, k, v)

print("Test 14: the audit trail and import boundaries")
blob = open(activity.path(N), encoding="utf-8").read()
check("every search is logged (rule and counts only)",
      any(e["event"] == "app_search" for e in trail()))
check("the trail holds no query, result text, address or secret",
      not any(w in blob for w in ("dinner", "Dentist", "hunter2", "4111", "me@example.com", "FAKE-REFRESH")))
here = os.path.dirname(os.path.abspath(__file__))
src = lambda p: open(os.path.join(here, p), encoding="utf-8").read()
check("server.py still imports only the generic apps routes",
      re.findall(r"^from apps import (\w+)", src("server.py"), re.M) == ["routes"])
check("brain.py imports nothing from apps (no external text path into prompts)", "apps" not in
      " ".join(re.findall(r"^(?:from|import) (\S+)", src("brain.py"), re.M)))
core = [p for p in glob.glob(os.path.join(here, "*.py")) if not os.path.basename(p).startswith("test_")]
users = sorted(os.path.basename(p) for p in core
               if re.search(r"from apps import [^\n]*\b(search|privacy)\b|import apps\.(search|privacy)", open(p, encoding="utf-8").read()))
check("only skills.py uses apps.search outside the package", users == ["skills.py"])
check("render_for_model is only defined, never called, outside tests (no model call in 5.6.1)",
      not [p for p in core + glob.glob(os.path.join(here, "apps", "*.py"))
           if "render_for_model(" in open(p, encoding="utf-8").read() and not p.endswith("privacy.py")])
check("accounts.json still holds no secret", "FAKE-REFRESH" not in open(accounts.path(N), encoding="utf-8").read())
check("the real token file was not created or changed",
      os.path.exists(tokens.DEFAULT_PATH) == REAL_TOKENS_EXISTED
      and (not REAL_TOKENS_EXISTED or os.path.getmtime(tokens.DEFAULT_PATH) == REAL_TOKENS_MTIME))

for d in (N, N2, os.path.dirname(TOK)):
    shutil.rmtree(d, ignore_errors=True)
print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
