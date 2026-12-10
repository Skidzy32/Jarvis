"""
5.6.0 integrations foundation: connector contract, provider registry,
multi-account model, token store, the connections gate and the /apps/*
routes. Uses FakeConnector only -- no network, no real provider, no real
account. Throwaway folders only; your real notes, config.json and token file
are never touched. Run: python test_apps.py
"""
import glob, json, os, re, shutil, sys, tempfile, threading, urllib.request
from http.server import ThreadingHTTPServer

import activity, records
from apps import accounts, connections, contract, registry, routes, tokens
from apps.contract import Capability, Status
from apps.testing import FakeConnector, FakeNoAuthConnector, contract_tests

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


N = tempfile.mkdtemp(prefix="jarvis-apps-")
TOK = os.path.join(tempfile.mkdtemp(prefix="jarvis-apptok-"), "app_tokens.json")
REAL_TOKENS_EXISTED = os.path.exists(tokens.DEFAULT_PATH)


def trail():
    p = activity.path(N)
    return [json.loads(x) for x in open(p, encoding="utf-8")] if os.path.exists(p) else []


print("Test 1: the registry -- production registers nothing; the contract is enforced")
import server  # noqa: E402
# 5.6.2: the real server now registers the installed providers (Gmail) and nothing else;
# this suite tests the foundation with stand-ins only, so Gmail is set aside here.
check("importing server.py registers only the installed providers (gmail)",
      [p["provider"] for p in registry.list_providers()] == ["gmail"])
registry.unregister("gmail")
check("unknown provider: get() is None, require() raises ProviderUnavailable",
      registry.get("gmail") is None and raises(lambda: registry.require("gmail"), contract.ProviderUnavailable))
fake = registry.register(FakeConnector)
check("FakeConnector registers and is discoverable",
      registry.get("fake") is fake and [p["provider"] for p in registry.list_providers()] == ["fake"])
check("re-registering the same class is a no-op", registry.register(FakeConnector) is fake)


class Impostor(FakeConnector):
    pass


check("a different connector can't take a used id", raises(lambda: registry.register(Impostor), registry.RegistrationError))


class Writer(FakeConnector):
    provider_id = "writer"
    capabilities = frozenset({Capability.SEARCH, Capability.SEND})
    scopes = {}


check("write/send/delete capabilities are refused at registration",
      raises(lambda: registry.register(Writer), registry.RegistrationError) and registry.get("writer") is None)


class Liar(contract.Connector):
    provider_id = "liar"
    display_name = "Liar"
    capabilities = frozenset({Capability.SEARCH, Capability.READ})
    auth_kind = "none"

    def search(self, account, secret, query, *, limit, since=None, until=None):
        return []


probs = contract.check_connector(Liar())
check("declaring a capability without implementing it is refused", any("get()" in p for p in probs))


class NoSignIn(contract.Connector):
    provider_id = "nosignin"
    display_name = "x"
    capabilities = frozenset({Capability.SEARCH})
    auth_kind = "oauth2-loopback"

    def search(self, account, secret, query, *, limit, since=None, until=None):
        return []


check("an OAuth connector must implement begin_auth/finish_auth",
      any("begin_auth" in p for p in contract.check_connector(NoSignIn())))


class BadId(Liar):
    provider_id = "Bad Id!"


check("provider ids are validated", any("provider_id" in p for p in contract.check_connector(BadId())))
check("providers_with() filters by capability", registry.providers_with("list_changes") == ["fake"])
noauth = registry.register(FakeNoAuthConnector)

print("Test 2: values -- SourceRef identity, Result bounds, Health, scrubbing")
r1 = contract.SourceRef("fake", "acc_1", "m1", "message")
check("SourceRef round-trips and keys on (provider, account, id)",
      contract.SourceRef.from_dict(r1.to_dict()) == r1 and r1.key() == ("fake", "acc_1", "m1"))
check("the same id in another account is a different SourceRef",
      r1.key() != contract.SourceRef("fake", "acc_2", "m1", "message").key())
check("an empty SourceRef field is a contract violation",
      raises(lambda: contract.SourceRef("fake", "", "m1", "message"), contract.ContractViolation))
check("from_dict on junk is an InvalidRequest", raises(lambda: contract.SourceRef.from_dict({"provider": 1}),
                                                        contract.InvalidRequest))
big = contract.Result(r1, "  " + "T" * 400, "s" * 2000, "2026-10-11T09:00:00+01:00", "https://x.invalid/1")
check("Result truncates title and snippet and is always an external original",
      len(big.title) == contract.TITLE_MAX and len(big.snippet) == contract.SNIPPET_MAX
      and big.authority == "external-original")
check("Result rejects a non-http url and a bad timestamp",
      raises(lambda: contract.Result(r1, "t", url="javascript:alert(1)"), contract.ContractViolation)
      and raises(lambda: contract.Result(r1, "t", timestamp="last tuesday"), contract.ContractViolation))
check("authority can't be overridden", raises(lambda: contract.Result(r1, "t", authority="memory"), TypeError))
check("Health carries a plain sentence", contract.Health(Status.NEEDS_REAUTH).to_dict()["plain"]
      == "needs you to sign in again")
check("scrub() removes bearer tokens and key=value secrets",
      "abc123" not in contract.scrub("Authorization: Bearer abc123 failed")
      and "zzz" not in contract.scrub('{"refresh_token": "zzz"}') and "ya29." not in contract.scrub("bad ya29.A0xyz"))
check("a typed error never carries a credential in its message",
      "SECRETVALUE" not in str(contract.AuthExpired("refused: access_token=SECRETVALUE")))
check("AccountInfo keeps the secret out of its repr",
      "hunter2" not in repr(contract.AccountInfo("a@b.c", ["search"], secret={"t": "hunter2"})))

print("Test 3: accounts -- several per provider, one main, labels, purposes, groups")
check("no accounts file yet -> empty list, nothing written",
      accounts.list_accounts(N) == [] and not os.path.exists(accounts.path(N)))
check("adding for an unavailable provider is refused (nothing created)",
      raises(lambda: accounts.add("gmail", "Personal", notes_dir=N), contract.ProviderUnavailable)
      and not os.path.exists(accounts.path(N)))
a1 = accounts.add("fake", "Personal", purposes=["personal", "Family"], notes_dir=N)
a2 = accounts.add("fake", "Work", purposes="work, invoices", groups=["money"], notes_dir=N)
a3 = accounts.add("fake", "Uni", groups=["study", "money"], include_in_default_search=False, notes_dir=N)
check("the first account of a provider is main; later ones secondary",
      a1["role"] == "main" and a2["role"] == "secondary" and a3["role"] == "secondary")
check("a new account is NOT connected: no identity, nothing granted",
      all(a["status"] == "not_connected" and a["identity"] is None and a["capabilities_granted"] == []
          for a in (a1, a2, a3)))
check("purposes are normalised (lowercase, comma text split)",
      a1["purposes"] == ["personal", "family"] and a2["purposes"] == ["work", "invoices"])
check("default search: main yes, secondary no unless asked",
      a1["include_in_default_search"] and not a2["include_in_default_search"] and not a3["include_in_default_search"])
check("labels are unique per provider (case-insensitive)",
      raises(lambda: accounts.add("fake", "personal", notes_dir=N), accounts.AccountError))
check("a missing label is refused", raises(lambda: accounts.add("fake", "  ", notes_dir=N), accounts.AccountError))
check("'all' is a built-in group and can't be assigned",
      raises(lambda: accounts.add("fake", "X", groups=["all"], notes_dir=N), accounts.AccountError))
check("groups: user-named and the built-in 'all'",
      sorted(a["id"] for a in accounts.in_group("Money", N)) == sorted([a2["id"], a3["id"]])
      and len(accounts.in_group("all", N)) == 3 and accounts.groups(N)["study"] == [a3["id"]])
check("find_by_label is case-insensitive", [a["id"] for a in accounts.find_by_label("WORK", N)] == [a2["id"]])
acc, prev = accounts.set_main(a2["id"], N)
check("setting a new main demotes the old one in the same write",
      prev == a1["id"] and accounts.main_for("fake", N)["id"] == a2["id"]
      and accounts.get(a1["id"], N)["role"] == "secondary"
      and sum(a["role"] == "main" for a in accounts.list_accounts(N, "fake")) == 1)
upd, before = accounts.update(a3["id"], N, label="University", purposes=["uni"], allow_ai_context=False)
check("update changes only editable fields", upd["label"] == "University" and upd["purposes"] == ["uni"]
      and upd["allow_ai_context"] is False and before["label"] == "Uni")
check("identity/role/status can't be set through update",
      raises(lambda: accounts.update(a3["id"], N, identity="me@x.com"), accounts.AccountError)
      and raises(lambda: accounts.update(a3["id"], N, status="ok"), accounts.AccountError))
check("a flag must be a real boolean", raises(lambda: accounts.update(a3["id"], N, allow_ai_context="no"),
                                              accounts.AccountError))
check("an unknown account id is a plain AccountError",
      raises(lambda: accounts.update("acc_nope", N, label="x"), accounts.AccountError))
check("save() refuses anything credential-shaped in account metadata",
      raises(lambda: accounts.save({"schema": 1, "accounts": [dict(a1, refresh_token="x")]}, N), accounts.AccountError)
      and raises(lambda: accounts.save({"schema": 1, "accounts": [dict(a1, extra={"api_key": "x"})]}, N),
                 accounts.AccountError))

print("Test 4: the token store -- separate, encrypted on Windows, round-trips")
tokens.put("acc_test", {"refresh_token": "PLAINTEXT-MARKER-123"}, TOK)
raw = open(TOK, encoding="utf-8").read()
check("round-trips", tokens.get("acc_test", TOK) == {"refresh_token": "PLAINTEXT-MARKER-123"})
if sys.platform == "win32":
    import base64
    blob = base64.b64decode(json.loads(raw)["tokens"]["acc_test"])
    check("Windows: the file says dpapi and the secret isn't readable in it, even decoded",
          json.loads(raw)["protection"] == "dpapi" and "PLAINTEXT-MARKER" not in raw
          and b"PLAINTEXT-MARKER" not in blob)
else:
    check("elsewhere: the file honestly says it is not encrypted", json.loads(raw)["protection"] == "file-permissions")
check("has() / account_ids()", tokens.has("acc_test", TOK) and tokens.account_ids(TOK) == ["acc_test"])
check("a missing secret is None", tokens.get("acc_none", TOK) is None)
check("delete forgets it", tokens.delete("acc_test", TOK) and tokens.get("acc_test", TOK) is None
      and not tokens.delete("acc_test", TOK))
bad_tok = os.path.join(os.path.dirname(TOK), "damaged.json")
open(bad_tok, "w").write("{not json")
check("a damaged token file raises TokenStoreError (and is left as it was)",
      raises(lambda: tokens.get("x", bad_tok), tokens.TokenStoreError) and open(bad_tok).read() == "{not json")
check("the default token file sits beside the program, not under notes/ and not config.json",
      os.path.dirname(tokens.DEFAULT_PATH) == os.path.dirname(os.path.abspath(server.__file__))
      and os.path.basename(tokens.DEFAULT_PATH) == "app_tokens.json")

print("Test 5: lifecycle -- never claims connected until a sign-in succeeds")
h = connections.check_health(a1["id"], N, TOK)
check("health of a never-signed-in account: not_connected, provider not called",
      h["status"] == "not_connected" and not any(c[0] == "health" for c in fake.calls))
s = connections.call(a1["id"], "search", N, TOK, query="invoice")
check("searching a not-connected account is refused as auth_required",
      not s["ok"] and s["error"]["kind"] == "auth_required" and not any(c[0] == "search" for c in fake.calls))
b = connections.begin_connect(a1["id"], N)
check("begin_connect returns a URL + state and changes nothing",
      b["ok"] and b["auth"]["state"] == "st-" + a1["id"] and accounts.get(a1["id"], N)["status"] == "not_connected")
f_bad = connections.finish_connect(a1["id"], {"code": "wrong"}, N, TOK)
check("a failed sign-in stores nothing and doesn't mark connected",
      not f_bad["ok"] and not tokens.has(a1["id"], TOK) and accounts.get(a1["id"], N)["identity"] is None)
f1 = connections.finish_connect(a1["id"], {"code": "good", "identity": "me@example.com"}, N, TOK)
f2 = connections.finish_connect(a2["id"], {"code": "good", "identity": "work@example.com",
                                           "grant": ["search", "read"]}, N, TOK)
check("a good sign-in: status ok, identity from the provider, grants recorded",
      f1["ok"] and accounts.get(a1["id"], N)["status"] == "ok"
      and accounts.get(a1["id"], N)["identity"] == "me@example.com"
      and accounts.get(a2["id"], N)["capabilities_granted"] == ["read", "search"])
check("the secret went to the token store", tokens.has(a1["id"], TOK) and tokens.has(a2["id"], TOK))
on_disk = open(accounts.path(N), encoding="utf-8").read()
check("accounts.json holds no secret (grep for the issued token)",
      "FAKE-REFRESH" not in on_disk and "s3cr3t" not in on_disk and not re.search(r"(?i)refresh_token|password",
                                                                                   on_disk))
check("the reply to the sign-in carries no secret", "FAKE-REFRESH" not in json.dumps(f1))
check("health of a connected account asks the provider and says ok",
      connections.check_health(a1["id"], N, TOK)["status"] == "ok" and ("health", a1["id"]) in fake.calls)

print("Test 6: capability calls -- results, refs, dedupe, grants, changes")
fake.mail["me@example.com"] = [
    {"id": "m1", "subject": "Invoice for October", "body": "Your invoice is attached", "from": "shop@x.invalid",
     "date": "2026-10-01T09:00:00+01:00"},
    {"id": "m2", "subject": "Dinner", "body": "See you at 7", "from": "mum@x.invalid", "date": "2026-10-02T18:00:00+01:00"},
]
fake.mail["work@example.com"] = [
    {"id": "m1", "subject": "Invoice approval", "body": "Please approve the invoice", "from": "boss@x.invalid"}]
s1 = connections.call(a1["id"], "search", N, TOK, query="invoice", limit=10)
check("search returns results with a SourceRef, label, link and timestamp",
      s1["ok"] and len(s1["results"]) == 1 and s1["results"][0]["ref"] == {"provider": "fake", "account_id": a1["id"],
                                                                            "external_id": "m1", "kind": "message"}
      and s1["results"][0]["account_label"] == "Personal" and s1["results"][0]["url"].startswith("https://")
      and s1["results"][0]["timestamp"] == "2026-10-01T09:00:00+01:00")
s2 = connections.call(a2["id"], "search", N, TOK, query="invoice")
check("the same external id in another account stays a distinct result",
      s2["results"][0]["ref"]["external_id"] == "m1" and s2["results"][0]["ref"]["account_id"] == a2["id"])
orig_search = FakeConnector.search
FakeConnector.search = lambda self, a, sec, q, *, limit, since=None, until=None: \
    orig_search(self, a, sec, q, limit=limit) * 2
dup = connections.call(a1["id"], "search", N, TOK, query="invoice")
FakeConnector.search = orig_search
check("a duplicate within one fetch is removed on (provider, account, id)", dup["ok"] and len(dup["results"]) == 1)
g = connections.call(a1["id"], "read", N, TOK, ref=s1["results"][0]["ref"])
check("read(ref) fetches the original again", g["ok"] and g["result"]["title"] == "Invoice for October")
check("read with another account's ref is refused",
      connections.call(a1["id"], "read", N, TOK, ref=s2["results"][0]["ref"])["error"]["kind"] == "invalid_request")
nf = connections.call(a1["id"], "read", N, TOK, ref={"provider": "fake", "account_id": a1["id"],
                                                     "external_id": "gone", "kind": "message"})
check("a record that no longer exists: not_found, account stays ok",
      nf["error"]["kind"] == "not_found" and accounts.get(a1["id"], N)["status"] == "ok")
check("list_changes is refused for an account not granted it (Work granted search+read only)",
      connections.call(a2["id"], "list_changes", N, TOK)["error"]["kind"] == "unsupported")
c1 = connections.call(a1["id"], "list_changes", N, TOK)
check("list_changes returns refs and saves the cursor on the account",
      c1["ok"] and len(c1["refs"]) == 2 and accounts.get(a1["id"], N)["cursor"] == "2")
fake.mail["me@example.com"].append({"id": "m3", "subject": "New", "body": "x", "from": "a@x.invalid"})
c2 = connections.call(a1["id"], "list_changes", N, TOK)
check("the next list_changes is incremental", [r["external_id"] for r in c2["refs"]] == ["m3"])
fake.fail_next = contract.CursorExpired("history too old")
ce = connections.call(a1["id"], "list_changes", N, TOK)
check("an expired cursor is reported and cleared; the account stays ok",
      ce["error"]["kind"] == "cursor_expired" and accounts.get(a1["id"], N)["cursor"] is None
      and accounts.get(a1["id"], N)["status"] == "ok")
check("send/write/delete are refused before any account lookup",
      connections.call(a1["id"], "send", N, TOK)["error"]["kind"] == "unsupported")
check("an unknown capability is an invalid request",
      connections.call(a1["id"], "teleport", N, TOK)["error"]["kind"] == "invalid_request")
check("bad search input is refused before the provider is called",
      connections.call(a1["id"], "search", N, TOK, query="  ")["error"]["kind"] == "invalid_request"
      and connections.call(a1["id"], "search", N, TOK, query="x", limit=500)["error"]["kind"] == "invalid_request"
      and connections.call(a1["id"], "search", N, TOK, query="x", since="soon")["error"]["kind"] == "invalid_request")
na = accounts.add("fake-export", "Exports", notes_dir=N)
ns = connections.call(na["id"], "search", N, TOK, query="hello")
check("a provider with no sign-in still can't be used until it's connected",
      not ns["ok"] and ns["error"]["kind"] == "auth_required")
check("an undeclared capability is refused, not faked",
      connections.call(na["id"], "read", N, TOK, ref={"provider": "fake-export", "account_id": na["id"],
                                                     "external_id": "f", "kind": "note"})["error"]["kind"]
      == "unsupported")

print("Test 7: errors -- typed, persisted on the account, never crashing")
for exc, want in ((contract.RateLimited("slow down", retry_after=30), "rate_limited"),
                  (contract.ProviderDown("503 from provider"), "unreachable")):
    fake.fail_next = exc
    e = connections.call(a1["id"], "search", N, TOK, query="invoice")
    check(f"{type(exc).__name__} -> {want}, persisted, retryable",
          not e["ok"] and e["status"] == want and e["error"]["retryable"] and accounts.get(a1["id"], N)["status"] == want)
ok_again = connections.call(a1["id"], "search", N, TOK, query="invoice")
check("a later success puts the account back to ok", ok_again["ok"] and accounts.get(a1["id"], N)["status"] == "ok")
fake.fail_next = ValueError("connector bug")
bug = connections.call(a1["id"], "search", N, TOK, query="invoice")
check("an unexpected connector exception becomes a contract_violation envelope, no crash",
      not bug["ok"] and bug["error"]["kind"] == "contract_violation")
FakeConnector.search = lambda self, a, sec, q, *, limit, since=None, until=None: ["not a Result"]
cv = connections.call(a1["id"], "search", N, TOK, query="invoice")
FakeConnector.search = lambda self, a, sec, q, *, limit, since=None, until=None: \
    [contract.Result(contract.SourceRef("fake", "acc_other", "z", "message"), "t", account_label="x")]
cv2 = connections.call(a1["id"], "search", N, TOK, query="invoice")
FakeConnector.search = orig_search
check("a connector returning junk, or another account's result, is a contract violation",
      cv["error"]["kind"] == "contract_violation" and cv2["error"]["kind"] == "contract_violation")
fake.leak_secret_in_error = True
tokens.put(a3["id"], {"refresh_token": "BADTOKEN-zzzz-leaky"}, TOK)
accounts.mark_connected(a3["id"], contract.AccountInfo("uni@example.com", ["search"]), N)
leak = connections.call(a3["id"], "search", N, TOK, query="x")
fake.leak_secret_in_error = False
check("expired credentials -> needs_reauth, and the secret in the provider's error is scrubbed",
      leak["error"]["kind"] == "auth_expired" and accounts.get(a3["id"], N)["status"] == "needs_reauth"
      and "BADTOKEN-zzzz-leaky" not in json.dumps(leak) and "BADTOKEN" not in open(accounts.path(N)).read())
check("a needs_reauth account is refused up front, without calling the provider",
      (lambda before: connections.call(a3["id"], "search", N, TOK, query="x")["error"]["kind"] == "auth_expired"
       and len(fake.calls) == before)(len(fake.calls)))
fake.fail_next = contract.PermissionRevoked("access removed by the user")
connections.check_health(a2["id"], N, TOK)
check("a revoked account reads revoked and is refused from then on",
      accounts.get(a2["id"], N)["status"] == "revoked"
      and connections.call(a2["id"], "search", N, TOK, query="x")["error"]["kind"] == "permission_revoked")
tokens.delete(a1["id"], TOK)
ma = connections.call(a1["id"], "search", N, TOK, query="invoice")
check("a connected account whose secret has gone is reported as not signed in",
      ma["error"]["kind"] == "auth_required" and accounts.get(a1["id"], N)["status"] == "not_connected")
tokens.put(a1["id"], {"refresh_token": "FAKE-REFRESH-again"}, TOK)
accounts.mark_connected(a1["id"], contract.AccountInfo("me@example.com", ["search", "read", "list_changes"]), N)
check("an unknown account id is an invalid request, not a crash",
      connections.call("acc_nope", "search", N, TOK, query="x")["error"]["kind"] == "invalid_request"
      and connections.check_health("acc_nope", N, TOK)["ok"] is False)

print("Test 8: unavailable providers and invalid saved settings")
registry.unregister("fake-export")
check("an account whose provider isn't installed reads 'unavailable' and is never deleted",
      accounts.get(na["id"], N) is not None
      and [a for a in accounts.view(N)["accounts"] if a["id"] == na["id"]][0]["effective_status"] == "unavailable"
      and connections.call(na["id"], "search", N, TOK, query="x")["error"]["kind"] == "provider_unavailable")
registry.register(FakeNoAuthConnector)
data = accounts.load(N)
data["accounts"].append({"id": "acc_broken", "provider": "fake", "label": "", "role": "boss", "status": "weird"})
accounts.save(data, N)
v = accounts.view(N)
broken = [a for a in v["accounts"] if a["id"] == "acc_broken"][0]
check("an invalid stored account is listed with its problems, not hidden",
      v["ok"] and broken["problems"] and "no label" in broken["problems"])
check("an invalid stored account is never used",
      connections.call("acc_broken", "search", N, TOK, query="x")["error"]["kind"] == "invalid_account")
check("other accounts keep working beside it", connections.call(a1["id"], "search", N, TOK, query="invoice")["ok"])
data["accounts"] = [a for a in data["accounts"] if a["id"] != "acc_broken"]
accounts.save(data, N)
N2 = tempfile.mkdtemp(prefix="jarvis-apps-bad-")
os.makedirs(os.path.dirname(accounts.path(N2)))
open(accounts.path(N2), "w").write("{oops")
v2 = accounts.view(N2)
check("a damaged accounts.json: view says so, nothing crashes",
      v2["ok"] is False and "left untouched" in v2["error"])
check("...and every change is refused, leaving the file exactly as it was",
      raises(lambda: accounts.add("fake", "X", notes_dir=N2), accounts.AccountStoreError)
      and open(accounts.path(N2)).read() == "{oops")
open(accounts.path(N2), "w").write(json.dumps({"schema": 99, "accounts": []}))
check("a future schema is refused rather than rewritten", raises(lambda: accounts.load(N2), accounts.AccountStoreError))

print("Test 9: disconnect and remove")
before_calls = len(fake.revoked)
d = connections.disconnect(a1["id"], N, TOK)
acc1 = accounts.get(a1["id"], N)
check("disconnect revokes at the provider, deletes the secret, clears grants and cursor",
      d["ok"] and d["revoked_at_provider"] and len(fake.revoked) == before_calls + 1
      and not tokens.has(a1["id"], TOK) and acc1["capabilities_granted"] == [] and acc1["cursor"] is None
      and acc1["status"] == "disconnected")
check("disconnect keeps the label, purposes, groups and role (reconnect keeps them)",
      acc1["label"] == "Personal" and acc1["purposes"] == ["personal", "family"])
check("a disconnected account can't be searched",
      connections.call(a1["id"], "search", N, TOK, query="x")["error"]["kind"] == "auth_required")
re1 = connections.finish_connect(a1["id"], {"code": "good", "identity": "me@example.com"}, N, TOK)
check("reconnecting keeps the same id and label", re1["ok"] and re1["account"]["id"] == a1["id"]
      and re1["account"]["label"] == "Personal")
fake.fail_next = None
orig_disc = FakeConnector.disconnect
FakeConnector.disconnect = lambda self, a, s: (_ for _ in ()).throw(contract.ProviderDown("offline"))
d2 = connections.disconnect(a1["id"], N, TOK)
FakeConnector.disconnect = orig_disc
check("if the provider can't be reached, disconnect still removes it here and says so",
      d2["ok"] and not d2["revoked_at_provider"] and "removed here anyway" in d2["note"]
      and not tokens.has(a1["id"], TOK))
main_id = accounts.main_for("fake", N)["id"]
rm = connections.remove(main_id, N, TOK)
check("removing the main account promotes another and says which",
      rm["ok"] and rm["promoted_main"] and accounts.get(main_id, N) is None
      and accounts.main_for("fake", N)["id"] == rm["promoted_main"])

print("Test 10: the shared contract suite (FakeConnector)")
fa = accounts.add("fake", "Contract", notes_dir=N)
connections.finish_connect(fa["id"], {"code": "good", "identity": "me@example.com"}, N, TOK)
contract_tests(fake, accounts.get(fa["id"], N), tokens.get(fa["id"], TOK), "invoice", check)
contract_tests(noauth, dict(accounts.add("fake-export", "Contract2", notes_dir=N)), None, "hello", check)

print("Test 11: the activity trail -- operations recorded, never content or secrets")
t = trail()
events = {e["event"] for e in t}
check("connects, accesses, status changes and disconnects are recorded",
      {"app_connected", "app_access", "app_status", "app_disconnected", "app_account_removed"} <= events)
blob = json.dumps(t)
check("no query, subject, snippet or secret ever reaches the trail",
      "invoice" not in blob.lower() and "Dinner" not in blob and "FAKE-REFRESH" not in blob
      and "BADTOKEN" not in blob and "s3cr3t" not in blob)
acc_entries = [e for e in t if e["event"] == "app_access"]
check("each access entry: provider, label, operation, count, status",
      acc_entries and all({"provider", "label", "operation", "count", "status"} <= set(e["detail"]) for e in acc_entries))
n_status = len([e for e in t if e["event"] == "app_status"])
for _ in range(3):
    connections.check_health(fa["id"], N, TOK)
check("repeated identical health checks don't flood the trail",
      len([e for e in trail() if e["event"] == "app_status"]) == n_status)

print("Test 12: the /apps/* routes through the real server (throwaway notes)")
real_server = {k: getattr(server, k) for k in ("NOTES_DIR", "load_config")}
server.NOTES_DIR = N
server.load_config = lambda: {}          # never the real config.json
# /diag reads (and, when missing, creates) the routine/review settings files;
# keep them in a throwaway folder too, never beside server.py.
import reviews, routines  # noqa: E402
real_settings = {m: m.SETTINGS_PATH for m in (reviews, routines)}
_SET = tempfile.mkdtemp(prefix="jarvis-apps-settings-")
reviews.SETTINGS_PATH = os.path.join(_SET, "review_settings.json")
routines.SETTINGS_PATH = os.path.join(_SET, "routines_settings.json")
srv =ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
base = f"http://127.0.0.1:{srv.server_port}"


def get_json(path):
    with urllib.request.urlopen(base + path, timeout=10) as r:
        return json.loads(r.read())


def post_json(path, body, origin=None):
    req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **({"Origin": origin} if origin else {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


try:
    pv = get_json("/apps/providers")
    check("GET /apps/providers lists registered providers", pv["ok"] and "fake" in [p["provider"] for p in pv["providers"]])
    av = get_json("/apps/accounts")
    check("GET /apps/accounts lists accounts with status and no secret",
          av["ok"] and av["accounts"] and "FAKE-REFRESH" not in json.dumps(av) and "cursor" not in av["accounts"][0])
    st, ad = post_json("/apps/accounts/add", {"provider": "fake", "label": "Routes", "purposes": ["bills"]})
    check("POST add creates a not-connected account", st == 200 and ad["ok"] and ad["account"]["status"] == "not_connected")
    rid = ad["account"]["id"]
    _, up = post_json("/apps/accounts/update", {"account_id": rid, "label": "Bills", "identity": "x@y.z"})
    check("POST update changes editable fields and ignores identity", up["ok"] and up["account"]["label"] == "Bills"
          and up["account"]["identity"] is None)
    _, sm = post_json("/apps/accounts/set-main", {"account_id": rid})
    check("POST set-main reports the previous main", sm["ok"] and sm["previous_main"])
    _, hh = post_json("/apps/accounts/health", {"account_id": rid})
    check("POST health on a never-connected account says so", hh["status"] == "not_connected")
    _, bad = post_json("/apps/accounts/add", {"provider": "gmail", "label": "Personal"})
    check("POST add for an unavailable provider: ok false, plain reason", bad["ok"] is False and "gmail" in bad["error"])
    _, noid = post_json("/apps/accounts/disconnect", {})
    check("POST without account_id: ok false", noid["ok"] is False)
    st, xo = post_json("/apps/accounts/remove", {"account_id": rid}, origin="https://evil.example")
    check("a cross-site POST is refused by the existing origin check",
          st == 403 and accounts.get(rid, N) is not None)
    _, rm2 = post_json("/apps/accounts/remove", {"account_id": rid})
    check("POST remove forgets it", rm2["ok"] and accounts.get(rid, N) is None)
    check("/diag reports counts only for apps", "apps" in get_json("/diag")
          and "Personal" not in json.dumps(get_json("/diag")["apps"]))
finally:
    srv.shutdown()
    for k, v in real_server.items():
        setattr(server, k, v)
    for m, v in real_settings.items():
        m.SETTINGS_PATH = v

print("Test 13: boundaries -- the core imports no provider; nothing real was touched")
here = os.path.dirname(os.path.abspath(__file__))
core = [p for p in glob.glob(os.path.join(here, "*.py")) if not os.path.basename(p).startswith("test_")]
core += [p for p in glob.glob(os.path.join(here, "apps", "*.py")) if not p.endswith("testing.py")]
check("no Jarvis module imports the test fixture",
      not [p for p in core if re.search(r"apps\.testing|from apps import .*testing", open(p, encoding="utf-8").read())])
check("server.py imports only the generic apps routes", re.findall(r"^from apps import (\w+)", open(
    os.path.join(here, "server.py"), encoding="utf-8").read(), re.M) == ["routes"])
check("the real token file was not created or changed by this test",
      os.path.exists(tokens.DEFAULT_PATH) == REAL_TOKENS_EXISTED)
check("app_tokens.json is gitignored and never shared",
      "app_tokens.json" in open(os.path.join(here, ".gitignore"), encoding="utf-8").read()
      and "app_tokens.json" in __import__("make_share").NEVER)
check("the apps package ships with the program", any(f.startswith("apps" + os.sep) and f.endswith("contract.py")
                                                     for f in __import__("make_share").files_to_share()))

for d in (N, N2, os.path.dirname(TOK)):
    shutil.rmtree(d, ignore_errors=True)
print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
