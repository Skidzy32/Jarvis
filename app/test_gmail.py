"""
5.6.2 Gmail read-only connector: apps/gmail.py, its registration (apps/providers.py),
the sign-in / read / setup routes (apps/routes.py) and how it behaves through the
existing gate (apps/connections.py), search (apps/search.py) and privacy gate
(apps/privacy.py).

Google is simulated: every HTTP request goes to FakeGoogle below (OAuth token and
revoke endpoints plus the Gmail API), with synthetic mailboxes. No network request
to Google is made, no real account or mail is used, and your real notes,
config.json and token file are never touched (throwaway folders only).
Run: python test_gmail.py
"""
import base64, hashlib, inspect, json, os, re, shutil, socket, sys, tempfile, threading, urllib.error, urllib.parse, \
    urllib.request
from http.server import ThreadingHTTPServer

import activity
from apps import accounts, connections, contract, gmail, privacy, registry, routes, search, tokens
from apps.contract import Capability, SourceRef
from apps.testing import contract_tests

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


N = tempfile.mkdtemp(prefix="jarvis-gmail-")
TOK = os.path.join(tempfile.mkdtemp(prefix="jarvis-gmailtok-"), "app_tokens.json")
REAL_TOKENS_EXISTED = os.path.exists(tokens.DEFAULT_PATH)
REAL_TOKENS_MTIME = os.path.getmtime(tokens.DEFAULT_PATH) if REAL_TOKENS_EXISTED else None
REAL_DEFAULT = tokens.DEFAULT_PATH
tokens.DEFAULT_PATH = TOK                    # belt and braces: nothing below may reach the real file

CLIENT_ID = "123456789012-abcdefghijklmnopqrstuv.apps.googleusercontent.com"
CLIENT_SECRET = "TEST-ONLY-not-a-real-secret-0001"
CLIENT_JSON = json.dumps({"installed": {"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET,
                                        "redirect_uris": ["http://localhost"]}})


def b64(s):
    return base64.urlsafe_b64encode(s.encode()).decode().rstrip("=")


# ---- the simulated Google ------------------------------------------------------------

class FakeGoogle:
    """Just enough of accounts.google.com / oauth2.googleapis.com / the Gmail API
    to drive the connector, checking what a real Google would check (PKCE,
    redirect, client, code reuse, token ownership)."""

    def __init__(self):
        self.boxes = {}             # email -> {"msgs": [msg...], "history": int}
        self.codes = {}             # code -> {email, challenge, redirect, client_id, scope}
        self.refresh = {}           # refresh token -> email
        self.access = {}            # access token -> (email, refresh token)
        self.revoked = []           # refresh tokens revoked
        self.log = []               # (method, path, query keys) -- requests seen
        self.queries = []           # q parameters seen (to check after:/before:)
        self.token_calls = 0
        self.grant_scope = gmail.SCOPE
        self.give_refresh = True
        self.queue = []             # forced responses: (predicate(method, path), status, headers, body)
        self.page_size = 3
        self.min_history = 0
        self.n = 0
        self.down = False

    def mailbox(self, email, msgs, history=100):
        self.boxes[email] = {"msgs": msgs, "history": history}

    def consent(self, auth_url, email):
        """The user signs in at Google and allows access: returns the redirect query."""
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(auth_url).query))
        self.n += 1
        code = f"4/CODE-{self.n}"
        self.codes[code] = {"email": email, "challenge": q["code_challenge"], "redirect": q["redirect_uri"],
                            "client_id": q["client_id"], "scope": self.grant_scope}
        return {"state": q["state"], "code": code}

    def _issue(self, email, rt):
        self.n += 1
        at = f"ya29.ACCESS-{self.n}"
        self.access[at] = (email, rt)
        return at

    def __call__(self, method, url, headers=None, body=None):
        if self.down:
            raise contract.ProviderDown("Google couldn't be reached (network problem: URLError)")
        parts = urllib.parse.urlsplit(url)
        path = parts.netloc + parts.path
        query = dict(urllib.parse.parse_qsl(parts.query))
        self.log.append((method, path, tuple(sorted(query))))
        for i, (pred, st, hd, bd) in enumerate(self.queue):
            if pred(method, path):
                self.queue.pop(i)
                return st, hd, json.dumps(bd).encode()
        if url == gmail.TOKEN_URL:
            return self._token(dict(urllib.parse.parse_qsl(body.decode())))
        if url == gmail.REVOKE_URL:
            tok = dict(urllib.parse.parse_qsl(body.decode())).get("token")
            if tok not in self.refresh:
                return 400, {}, b'{"error":"invalid_token"}'
            self.revoked.append(tok)
            del self.refresh[tok]
            self.access = {a: v for a, v in self.access.items() if v[1] != tok}
            return 200, {}, b"{}"
        if not url.startswith(gmail.API):
            return 404, {}, b"{}"
        auth = (headers or {}).get("Authorization", "")
        at = auth[len("Bearer "):] if auth.startswith("Bearer ") else ""
        if at not in self.access:
            return 401, {}, b'{"error":{"status":"UNAUTHENTICATED"}}'
        email = self.access[at][0]
        box = self.boxes.get(email, {"msgs": [], "history": 1})
        sub = parts.path[len(urllib.parse.urlsplit(gmail.API).path):]
        if sub == "/profile":
            return 200, {}, json.dumps({"emailAddress": email, "historyId": str(box["history"]),
                                        "messagesTotal": len(box["msgs"])}).encode()
        if sub == "/messages":
            self.queries.append(query.get("q", ""))
            words = [w.lower() for w in query.get("q", "").split() if ":" not in w]
            hits = [m for m in box["msgs"] if all(w in (m["subject"] + " " + m["body"]).lower() for w in words)]
            start = int(query.get("pageToken", "0"))
            size = min(int(query.get("maxResults", 100)), self.page_size)
            page = hits[start:start + size]
            out = {"messages": [{"id": m["id"], "threadId": m["id"]} for m in page], "resultSizeEstimate": len(hits)}
            if start + size < len(hits):
                out["nextPageToken"] = str(start + size)
            return 200, {}, json.dumps(out).encode()
        m = re.match(r"^/messages/([A-Za-z0-9]+)$", sub)
        if m:
            msg = next((x for x in box["msgs"] if x["id"] == m.group(1) and not x.get("gone")), None)
            if msg is None:
                return 404, {}, b'{"error":{"status":"NOT_FOUND"}}'
            return 200, {}, json.dumps(self._render(msg, query.get("format", "full"))).encode()
        if sub == "/history":
            start = int(query["startHistoryId"])
            if start < self.min_history:
                return 404, {}, b'{"error":{"status":"NOT_FOUND"}}'
            new = [x for x in box["msgs"] if x.get("hid", 0) > start]
            return 200, {}, json.dumps({"history": [{"id": str(x["hid"]), "messagesAdded": [{"message": {"id": x["id"]}}]}
                                                    for x in new], "historyId": str(box["history"])}).encode()
        return 404, {}, b"{}"

    def _render(self, msg, fmt):
        headers = [{"name": "Subject", "value": msg["subject"]}, {"name": "From", "value": msg.get("from", "a@b.c")},
                   {"name": "To", "value": msg.get("to", "me@x.y")}, {"name": "Date", "value": "Sat, 10 Oct 2026"},
                   {"name": "Message-ID", "value": msg.get("message_id", f"<{msg['id']}@mail.example>")}]
        payload = {"mimeType": "multipart/mixed", "headers": headers}
        if fmt == "full":
            parts = []
            if msg.get("html"):
                parts.append({"mimeType": "text/html", "body": {"data": b64(msg["html"])}})
            if not msg.get("html_only"):
                parts.append({"mimeType": "text/plain", "body": {"data": b64(msg["body"])}})
            parts.append({"mimeType": "application/pdf", "filename": "secret.pdf", "body": {"attachmentId": "x"}})
            payload["parts"] = [{"mimeType": "multipart/alternative", "parts": parts}] + parts[-1:]
        return {"id": msg["id"], "threadId": msg["id"], "snippet": msg.get("snippet", msg["body"][:60]),
                "internalDate": str(msg.get("ms", 1760000000000)), "payload": payload}

    def _token(self, form):
        self.token_calls += 1
        if form.get("client_id") != CLIENT_ID or form.get("client_secret") != CLIENT_SECRET:
            return 401, {}, b'{"error":"invalid_client"}'
        if form["grant_type"] == "authorization_code":
            c = self.codes.pop(form.get("code"), None)
            if c is None:
                return 400, {}, b'{"error":"invalid_grant"}'
            want = base64.urlsafe_b64encode(hashlib.sha256(form.get("code_verifier", "").encode()).digest()).rstrip(b"=").decode()
            if want != c["challenge"] or form.get("redirect_uri") != c["redirect"]:
                return 400, {}, b'{"error":"invalid_grant"}'
            self.n += 1
            rt = f"1//REFRESH-{self.n}-{c['email']}"
            self.refresh[rt] = c["email"]
            out = {"access_token": self._issue(c["email"], rt), "expires_in": 3599, "scope": c["scope"],
                   "token_type": "Bearer"}
            if self.give_refresh:
                out["refresh_token"] = rt
            return 200, {}, json.dumps(out).encode()
        if form["grant_type"] == "refresh_token":
            rt = form.get("refresh_token")
            if rt not in self.refresh:
                return 400, {}, b'{"error":"invalid_grant","error_description":"Token has been expired or revoked."}'
            return 200, {}, json.dumps({"access_token": self._issue(self.refresh[rt], rt), "expires_in": 3599,
                                        "scope": gmail.SCOPE, "token_type": "Bearer"}).encode()
        return 400, {}, b'{"error":"unsupported_grant_type"}'


def msgs(prefix, n, subject="Invoice", body="your invoice is attached", start_hid=0):
    return [{"id": f"{prefix}{i:012x}", "subject": f"{subject} {i}", "body": f"{body} number {i}",
             "hid": start_hid + i + 1, "ms": 1760000000000 + i * 1000} for i in range(n)]


T = [1_000_000.0]
SLEPT = []
G = FakeGoogle()
gm = gmail.GmailConnector(http=G, tokens_path=TOK, listen=False, sleep=SLEPT.append, clock=lambda: T[0])


def trail():
    p = activity.path(N)
    return open(p, encoding="utf-8").read() if os.path.exists(p) else ""


def connect(label, email, **add):
    acc = accounts.add("gmail", label, notes_dir=N, **add)
    b = connections.begin_connect(acc["id"], N)
    redirect = G.consent(b["auth"]["url"], email)
    gm.receive_redirect(redirect)
    f = connections.finish_connect(acc["id"], {"state": b["auth"]["state"]}, N, TOK)
    return accounts.get(acc["id"], N), f


try:
    print("Test 1: registration -- the real server installs Gmail, and only read-only Gmail")
    import server  # noqa: E402,F401  (importing the real server registers the installed providers)
    real = registry.get("gmail")
    check("importing server.py registers the Gmail connector", isinstance(real, gmail.GmailConnector))
    check("providers.load() reported no load errors", routes.providers.LOAD_ERRORS == {})
    check("it passes the contract check", contract.check_connector(real) == [])
    check("it declares search, read and list_changes only (nothing gated)",
          real.capabilities == contract.READ_ONLY and not (real.capabilities & contract.GATED))
    check("every capability asks for exactly gmail.readonly and nothing else",
          {s for v in real.scopes.values() for s in v} == {"https://www.googleapis.com/auth/gmail.readonly"})
    names = {n for n, _ in inspect.getmembers(gmail.GmailConnector, callable) if not n.startswith("_")}
    check("no public method can send, modify, label, archive, trash or delete mail",
          not [n for n in names if re.search(r"send|modify|label|archive|trash|delete|insert|import|draft|batch", n, re.I)])
    src = open(gmail.__file__, encoding="utf-8").read()
    check("the module never names a Gmail write endpoint",
          not re.search(r"/(send|modify|trash|untrash|batchModify|batchDelete|drafts|import|insert)\b", src))
    check("diag reports providers without load errors", "provider_load_errors" not in routes.diag(N))
    registry.unregister("gmail")
    registry.register(gm)                                            # the test instance, wired to FakeGoogle
    check("the test connector is the registered Gmail", registry.get("gmail") is gm)

    print("Test 2: one-time setup -- the user's own Desktop OAuth client")
    check("a Web-application client is refused with a plain reason",
          raises(lambda: gmail.parse_client({"web": {"client_id": CLIENT_ID}}), contract.InvalidRequest))
    check("text that isn't JSON is refused", raises(lambda: gmail.parse_client("not json"), contract.InvalidRequest))
    check("a client id that isn't Google's shape is refused",
          raises(lambda: gmail.parse_client({"installed": {"client_id": "abc"}}), contract.InvalidRequest))
    try:
        gmail.parse_client({"installed": {"client_id": CLIENT_ID, "client_secret": 5}})
        msg = ""
    except contract.InvalidRequest as e:
        msg = str(e)
    check("a bad secret is refused without echoing it", msg and "5" not in msg)
    acc0 = accounts.add("gmail", "Early", notes_dir=N)
    b0 = connections.begin_connect(acc0["id"], N)
    check("signing in before setup: refused, plain words, nothing pending",
          not b0["ok"] and "set up" in b0["error"]["message"] and gm._pending == {})
    accounts.remove(acc0["id"], N)
    st = gm.configure(CLIENT_JSON)
    check("configure() stores the client and reports a hint, not the id or secret",
          st["configured"] and CLIENT_ID not in json.dumps(st) and CLIENT_SECRET not in json.dumps(st))
    check("the client lives in the token store (DPAPI-protected), not readable in the file",
          tokens.get(gmail.CLIENT_KEY, TOK)["client_id"] == CLIENT_ID and CLIENT_SECRET not in open(TOK).read())
    check("describe() shows Gmail as set up and read-only", registry.list_providers()[0]["setup"]["configured"]
          and registry.list_providers()[0]["read_only"] is True)

    print("Test 3: OAuth start -- PKCE, state, offline access, loopback")
    a = accounts.add("gmail", "Personal", notes_dir=N)
    check("the first Gmail account is the main account", a["role"] == "main")
    check("a new Gmail account starts with AI context OFF and searched by default",
          a["allow_ai_context"] is False and a["include_in_default_search"] is True)
    b1 = connections.begin_connect(a["id"], N)
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(b1["auth"]["url"]).query))
    check("the sign-in URL goes to Google's OAuth endpoint", b1["auth"]["url"].startswith(gmail.AUTH_URL + "?"))
    check("it asks for gmail.readonly only", q["scope"] == gmail.SCOPE)
    check("offline access and a consent prompt (so Google returns a refresh token)",
          q["access_type"] == "offline" and "consent" in q["prompt"].split())
    check("PKCE with S256", q["code_challenge_method"] == "S256" and len(q["code_challenge"]) == 43)
    check("the redirect is a loopback IP address", q["redirect_uri"].startswith("http://127.0.0.1:"))
    check("the state is long and random, and returned for matching", len(q["state"]) >= 40 and q["state"] == b1["auth"]["state"])
    pend = gm._pending[q["state"]]
    check("the challenge is the SHA-256 of the kept verifier",
          base64.urlsafe_b64encode(hashlib.sha256(pend["verifier"].encode()).digest()).rstrip(b"=").decode() == q["code_challenge"]
          and 43 <= len(pend["verifier"]) <= 128)
    check("the sign-in URL carries no client secret", CLIENT_SECRET not in b1["auth"]["url"])
    b1b = connections.begin_connect(a["id"], N)
    check("starting again for the same account replaces the old attempt (new state)",
          b1b["auth"]["state"] != b1["auth"]["state"] and q["state"] not in gm._pending)

    print("Test 4: OAuth callback -- state validation and failure paths")
    f = connections.finish_connect(a["id"], {"state": b1b["auth"]["state"]}, N, TOK)
    check("before the user finishes at Google: auth_pending, account untouched",
          not f["ok"] and f["error"]["kind"] == "auth_pending" and accounts.get(a["id"], N)["status"] == "not_connected")
    check("a redirect with an unknown state is not accepted",
          gm.receive_redirect({"state": "forged", "code": "4/x"})[0] == "Sign-in not recognised")
    f = connections.finish_connect(a["id"], {"state": "forged-state"}, N, TOK)
    check("finishing with an unknown state is refused", not f["ok"] and "isn't in progress" in f["error"]["message"])
    other = accounts.add("gmail", "Other", notes_dir=N)
    f = connections.finish_connect(other["id"], {"state": b1b["auth"]["state"]}, N, TOK)
    check("a state started for one account can't finish another", not f["ok"] and "different account" in f["error"]["message"])
    gm.receive_redirect({"state": b1b["auth"]["state"], "error": "access_denied"})
    f = connections.finish_connect(a["id"], {"state": b1b["auth"]["state"]}, N, TOK)
    check("the user declining at Google: nothing connected, plain words",
          not f["ok"] and "didn't allow" in f["error"]["message"] and not tokens.has(a["id"], TOK)
          and accounts.get(a["id"], N)["status"] == "not_connected")
    b2 = connections.begin_connect(a["id"], N)
    T[0] += gmail.AUTH_TTL + 1
    f = connections.finish_connect(a["id"], {"state": b2["auth"]["state"]}, N, TOK)
    check("an expired sign-in is refused and nothing is stored",
          not f["ok"] and "expired" in f["error"]["message"] and not tokens.has(a["id"], TOK))
    b3 = connections.begin_connect(a["id"], N)
    red = G.consent(b3["auth"]["url"], "alice@gmail.com")
    gm._pending[b3["auth"]["state"]]["verifier"] = "x" * 64          # as if an attacker swapped the verifier
    gm.receive_redirect(red)
    f = connections.finish_connect(a["id"], {"state": b3["auth"]["state"]}, N, TOK)
    check("a code exchanged without the matching PKCE verifier is rejected by Google -> not connected",
          not f["ok"] and not tokens.has(a["id"], TOK) and accounts.get(a["id"], N)["identity"] is None)
    G.grant_scope = "openid"
    b4 = connections.begin_connect(a["id"], N)
    gm.receive_redirect(G.consent(b4["auth"]["url"], "alice@gmail.com"))
    f = connections.finish_connect(a["id"], {"state": b4["auth"]["state"]}, N, TOK)
    check("the user unticking 'read your email': refused with a plain reason, nothing stored",
          not f["ok"] and "Read your email" in f["error"]["message"] and not tokens.has(a["id"], TOK))
    G.grant_scope, G.give_refresh = gmail.SCOPE, False
    b5 = connections.begin_connect(a["id"], N)
    gm.receive_redirect(G.consent(b5["auth"]["url"], "alice@gmail.com"))
    f = connections.finish_connect(a["id"], {"state": b5["auth"]["state"]}, N, TOK)
    check("no refresh token from Google: not connected (no silent short-lived connection)",
          not f["ok"] and not tokens.has(a["id"], TOK))
    G.give_refresh = True
    accounts.set_status(a["id"], contract.Health(contract.Status.NOT_CONNECTED, ""), N)

    print("Test 5: a successful connection")
    b6 = connections.begin_connect(a["id"], N)
    G.mailbox("alice@gmail.com", msgs("a", 8) + [{"id": "a00000000ff1", "subject": "Lunch on Friday", "body": "pizza?",
                                                   "hid": 50, "message_id": "<shared-1@mail.example>"}])
    gm.receive_redirect(G.consent(b6["auth"]["url"], "alice@gmail.com"))
    f = connections.finish_connect(a["id"], {"state": b6["auth"]["state"]}, N, TOK)
    acc_a = accounts.get(a["id"], N)
    check("connected: ok, identity from Gmail's profile (not typed)", f["ok"] and acc_a["identity"] == "alice@gmail.com"
          and acc_a["status"] == "ok")
    check("granted search/read/list_changes with the gmail.readonly scope",
          acc_a["capabilities_granted"] == ["list_changes", "read", "search"] and acc_a["scopes"] == [gmail.SCOPE])
    sec = tokens.get(a["id"], TOK)
    check("the refresh token went to the token store only", sec["refresh_token"].startswith("1//REFRESH")
          and sec["refresh_token"] not in open(TOK).read())
    store_txt = open(accounts.path(N), encoding="utf-8").read()
    check("accounts.json holds no token, code or client secret",
          "1//" not in store_txt and "ya29" not in store_txt and CLIENT_SECRET not in store_txt and "4/CODE" not in store_txt)
    f2 = connections.finish_connect(a["id"], {"state": b6["auth"]["state"]}, N, TOK)
    check("the state is single-use", not f2["ok"] and "isn't in progress" in f2["error"]["message"])
    check("the token exchange sent the PKCE verifier and the exact redirect", G.codes == {})

    print("Test 6: five accounts, one main, strict isolation")
    boxes = {"bob@gmail.com": "b", "carol@gmail.com": "c", "dave@gmail.com": "d", "erin@gmail.com": "e"}
    accs = {"alice@gmail.com": acc_a}
    for i, (email, p) in enumerate(boxes.items()):
        G.mailbox(email, msgs(p, 4, subject=f"{p.upper()}-mail"))
        acc, ff = connect(["Work", "Bills", "Uni", "Old"][i], email)
        accs[email] = acc
    check("five Gmail accounts connected", sum(1 for x in accounts.list_accounts(N, "gmail") if x["status"] == "ok") == 5)
    check("exactly one main account", [x["label"] for x in accounts.list_accounts(N, "gmail") if x["role"] == "main"] == ["Personal"])
    acc_b = accs["bob@gmail.com"]
    accounts.set_main(acc_b["id"], N)
    check("choosing another main demotes the old one",
          accounts.get(acc_b["id"], N)["role"] == "main" and accounts.get(a["id"], N)["role"] == "secondary")
    accounts.set_main(a["id"], N)
    check("each account has its own credential",
          len({tokens.get(x["id"], TOK)["refresh_token"] for x in accs.values()}) == 5)
    ok_all = True
    for email, acc in accs.items():
        r = connections.call(acc["id"], "search", N, TOK, query="mail" if email != "alice@gmail.com" else "invoice", limit=10)
        ok_all &= bool(r["ok"]) and all(x["ref"]["account_id"] == acc["id"] for x in r["results"]) and \
            all(x["url"].find(urllib.parse.quote(email, safe="@.")) > 0 for x in r["results"])
        prefix = "a" if email == "alice@gmail.com" else boxes[email]
        ok_all &= all(x["ref"]["external_id"].startswith(prefix) for x in r["results"]) and bool(r["results"])
    check("each account's search returns only its own mailbox, labelled with its own account", ok_all)
    dup, ff = connect("Alice again", "alice@gmail.com")
    check("the same Google account can't be connected twice under two names",
          not ff["ok"] and "already connected" in ff["error"]["message"] and not tokens.has(dup["id"], TOK))
    b7 = connections.begin_connect(acc_b["id"], N)
    gm.receive_redirect(G.consent(b7["auth"]["url"], "carol@gmail.com"))
    f = connections.finish_connect(acc_b["id"], {"state": b7["auth"]["state"]}, N, TOK)
    check("signing an existing account in again as a different Google account is refused",
          not f["ok"] and "different Google account" in f["error"]["message"]
          and accounts.get(acc_b["id"], N)["identity"] == "bob@gmail.com")
    rb = connections.call(acc_b["id"], "search", N, TOK, query="mail", limit=5)
    check("...and the existing account keeps working with its own mailbox",
          rb["ok"] and all(x["ref"]["external_id"].startswith("b") for x in rb["results"]))
    ra = connections.call(a["id"], "read", N, TOK, ref={"provider": "gmail", "account_id": a["id"],
                                                         "external_id": "b000000000000", "kind": "message"})
    check("one account can't read another account's message id", not ra["ok"] and ra["error"]["kind"] == "not_found")
    rx = connections.call(a["id"], "read", N, TOK, ref={"provider": "gmail", "account_id": acc_b["id"],
                                                         "external_id": "b000000000000", "kind": "message"})
    check("a reference belonging to another account is refused before any request",
          not rx["ok"] and "different account" in rx["error"]["message"])

    print("Test 7: search, pagination, results")
    G.queries.clear()
    before = len(G.log)
    r = connections.call(a["id"], "search", N, TOK, query="invoice", limit=7)
    lists = [x for x in G.log[before:] if x[1].endswith("/messages")]
    check("pagination: 7 results gathered over 3 pages of 3", r["ok"] and len(r["results"]) == 7 and len(lists) == 3)
    check("the query reaches Gmail as `q`", G.queries[0] == "invoice")
    one = r["results"][0]
    check("a result has subject, snippet, time, link, participants and the Message-ID group key",
          one["title"].startswith("Invoice") and one["snippet"] and one["timestamp"].startswith("2025-")
          and one["url"].startswith("https://mail.google.com/mail/?authuser=alice@gmail.com#all/")
          and one["participants"] and one["group_key"].endswith("@mail.example>"))
    check("results are external originals", one["authority"] == "external-original")
    r = connections.call(a["id"], "search", N, TOK, query="invoice", limit=2)
    check("limit is respected", len(r["results"]) == 2)
    G.queries.clear()
    connections.call(a["id"], "search", N, TOK, query="invoice", limit=2, since="2026-10-01", until="2026-10-11T00:00:00+00:00")
    check("since/until become Gmail after:/before: epoch filters", re.fullmatch(r"invoice after:\d+ before:\d+", G.queries[0])
          and int(G.queries[0].split("before:")[1]) == 1791676800)
    G.boxes["alice@gmail.com"]["msgs"][0]["gone"] = True
    r = connections.call(a["id"], "search", N, TOK, query="invoice", limit=10)
    check("a message deleted between list and fetch is skipped, not an error",
          r["ok"] and len(r["results"]) == 7 and "a000000000000" not in [x["ref"]["external_id"] for x in r["results"]])
    G.boxes["alice@gmail.com"]["msgs"][0]["gone"] = False
    r = connections.call(a["id"], "search", N, TOK, query="nothing-matches-this", limit=5)
    check("no matches: ok with no results", r["ok"] and r["results"] == [])
    meta = [x for x in G.log if re.search(r"/messages/[a-z0-9]+$", x[1])]
    check("search fetches metadata only (never full bodies)",
          all("format" in x[2] for x in meta))

    print("Test 8: reading one message")
    G.boxes["alice@gmail.com"]["msgs"].append({"id": "a0000000beef1", "subject": "HTML only", "body": "",
                                                "html_only": True, "hid": 60,
                                                "html": "<style>p{x}</style><p>Hello&amp; <b>welcome</b></p><script>bad()</script>"})
    G.boxes["alice@gmail.com"]["msgs"].append({"id": "a0000000beef2", "subject": "Long", "body": "word " * 400, "hid": 61})
    ref = {"provider": "gmail", "account_id": a["id"], "external_id": "a000000000003", "kind": "message"}
    r = connections.call(a["id"], "read", N, TOK, ref=ref)
    check("read returns the plain-text body, not the attachment", r["ok"] and r["result"]["snippet"] == "your invoice is attached number 3")
    r = connections.call(a["id"], "read", N, TOK, ref=dict(ref, external_id="a0000000beef1"))
    check("an HTML-only message is turned into text (scripts/styles dropped)",
          r["ok"] and r["result"]["snippet"] == "Hello& welcome")
    r = connections.call(a["id"], "read", N, TOK, ref=dict(ref, external_id="a0000000beef2"))
    check("the extract is bounded", r["ok"] and len(r["result"]["snippet"]) == contract.SNIPPET_MAX)
    r = connections.call(a["id"], "read", N, TOK, ref=dict(ref, external_id="a00000000dead"))
    check("a message that isn't there: not_found, the account stays ok",
          not r["ok"] and r["error"]["kind"] == "not_found" and accounts.get(a["id"], N)["status"] == "ok")
    r = connections.call(a["id"], "read", N, TOK, ref=dict(ref, external_id="../../profile"))
    check("a malformed id never reaches Google", not r["ok"] and r["error"]["kind"] in ("not_found", "invalid_request"))

    print("Test 9: the shared contract suite (against the simulated Google)")
    contract_tests(gm, accounts.get(a["id"], N), tokens.get(a["id"], TOK), "invoice", check)

    print("Test 10: access tokens -- cached, refreshed, retried")
    calls = G.token_calls
    connections.call(a["id"], "search", N, TOK, query="invoice", limit=1)
    check("a fresh access token is reused (no token request)", G.token_calls == calls)
    T[0] += 4000
    connections.call(a["id"], "search", N, TOK, query="invoice", limit=1)
    check("an expired access token is refreshed with the refresh token", G.token_calls == calls + 1)
    G.access.clear()                                                   # Google forgot the access token early
    r = connections.call(a["id"], "search", N, TOK, query="invoice", limit=1)
    check("a 401 forces one refresh and the request succeeds", r["ok"] and G.token_calls == calls + 2)
    check("refresh requests never put tokens in the URL",
          not [x for x in G.log if "refresh_token" in x[2] or "access_token" in x[2]])

    print("Test 11: expiry and revocation")
    acc_c = accs["carol@gmail.com"]
    G.refresh.pop(tokens.get(acc_c["id"], TOK)["refresh_token"])       # e.g. 7-day Testing expiry / password change
    G.access = {k: v for k, v in G.access.items() if v[0] != "carol@gmail.com"}
    r = connections.call(acc_c["id"], "search", N, TOK, query="mail", limit=2)
    check("invalid_grant -> needs_reauth, plain words", not r["ok"] and r["status"] == "needs_reauth"
          and "sign in again" in r["error"]["message"] and accounts.get(acc_c["id"], N)["status"] == "needs_reauth")
    n_log = len(G.log)
    r = connections.call(acc_c["id"], "search", N, TOK, query="mail", limit=2)
    check("a needs_reauth account is refused up front, with no request to Google",
          not r["ok"] and r["error"]["kind"] == "auth_expired" and len(G.log) == n_log)
    others = search.run("mail", scope="all", provider="gmail", notes_dir=N, tokens_path=TOK)
    od = others.to_dict()
    check("a search over all accounts still returns the others and names the failing one",
          od["partial"] and od["results"] and any(x["label"] == "Bills" and x["outcome"] == "failed" for x in od["accounts"]))
    b8 = connections.begin_connect(acc_c["id"], N)
    gm.receive_redirect(G.consent(b8["auth"]["url"], "carol@gmail.com"))
    f = connections.finish_connect(acc_c["id"], {"state": b8["auth"]["state"]}, N, TOK)
    acc_c2 = accounts.get(acc_c["id"], N)
    check("signing in again restores it, keeping id, label, role and settings",
          f["ok"] and acc_c2["status"] == "ok" and acc_c2["label"] == "Bills" and acc_c2["role"] == acc_c["role"])
    check("...and it searches again", connections.call(acc_c["id"], "search", N, TOK, query="mail", limit=1)["ok"])
    acc_d = accs["dave@gmail.com"]
    G.queue.append((lambda m, p: p.endswith("/messages"), 403,
                    {}, {"error": {"status": "PERMISSION_DENIED", "errors": [{"reason": "insufficientPermissions"}]}}))
    r = connections.call(acc_d["id"], "search", N, TOK, query="mail", limit=1)
    check("403 permission denied -> revoked", not r["ok"] and accounts.get(acc_d["id"], N)["status"] == "revoked")
    G.queue.append((lambda m, p: p.endswith("/messages"), 403,
                    {}, {"error": {"status": "PERMISSION_DENIED", "errors": [{"reason": "accessNotConfigured"}]}}))
    accounts.set_status(acc_d["id"], contract.Health(contract.Status.OK, ""), N)
    r = connections.call(acc_d["id"], "search", N, TOK, query="mail", limit=1)
    check("Gmail API not enabled in the Cloud project -> says exactly that",
          not r["ok"] and "isn't enabled" in r["error"]["message"])
    accounts.set_status(acc_d["id"], contract.Health(contract.Status.OK, ""), N)
    G.queue.append((lambda m, p: p == "oauth2.googleapis.com/token", 401, {}, {"error": "invalid_client"}))
    T[0] += 4000
    r = connections.call(acc_d["id"], "search", N, TOK, query="mail", limit=1)
    check("the OAuth client deleted in Cloud console -> needs_reauth with a set-up-again hint",
          not r["ok"] and r["status"] == "needs_reauth" and "set it up again" in r["error"]["message"])
    accounts.set_status(acc_d["id"], contract.Health(contract.Status.OK, ""), N)

    print("Test 12: rate limits, outages and recovery")
    SLEPT.clear()
    G.queue.append((lambda m, p: p.endswith("/messages"), 429, {"Retry-After": "1"}, {"error": {"status": "RESOURCE_EXHAUSTED"}}))
    r = connections.call(a["id"], "search", N, TOK, query="invoice", limit=1)
    check("a single 429 is retried once after a short, bounded wait", r["ok"] and SLEPT == [1])
    SLEPT.clear()
    for _ in range(2):
        G.queue.append((lambda m, p: p.endswith("/messages"), 429, {"Retry-After": "1"}, {"error": {"status": "RESOURCE_EXHAUSTED"}}))
    r = connections.call(a["id"], "search", N, TOK, query="invoice", limit=1)
    check("persistent 429 -> rate_limited with retry_after, after exactly one retry",
          not r["ok"] and r["status"] == "rate_limited" and r["error"]["retry_after"] == 1 and SLEPT == [1])
    G.queue.append((lambda m, p: p.endswith("/messages"), 429, {"Retry-After": "120"}, {}))
    SLEPT.clear()
    r = connections.call(a["id"], "search", N, TOK, query="invoice", limit=1)
    check("a long Retry-After isn't slept on (Jarvis doesn't hang)", not r["ok"] and SLEPT == [] and r["error"]["retry_after"] == 120)
    r = connections.call(a["id"], "search", N, TOK, query="invoice", limit=1)
    check("the next success returns the account to ok", r["ok"] and accounts.get(a["id"], N)["status"] == "ok")
    for _ in range(2):
        G.queue.append((lambda m, p: p.endswith("/messages"), 503, {}, {"error": {"status": "UNAVAILABLE"}}))
    r = connections.call(a["id"], "search", N, TOK, query="invoice", limit=1)
    check("Gmail 5xx twice -> unreachable, retryable", not r["ok"] and r["status"] == "unreachable" and r["error"]["retryable"])
    G.down = True
    r = connections.call(a["id"], "search", N, TOK, query="invoice", limit=1)
    check("network outage -> unreachable with a plain reason", not r["ok"] and "couldn't be reached" in r["error"]["message"])
    od = search.run("invoice", scope="all", provider="gmail", notes_dir=N, tokens_path=TOK).to_dict()
    check("all accounts unreachable: a failed search that says so, no invented results",
          not od["ok"] and od["results"] == [] and od["counts"]["accounts_failed"] >= 4)
    G.down = False
    r = connections.call(a["id"], "search", N, TOK, query="invoice", limit=1)
    check("after the outage it works again", r["ok"])
    for x in accounts.list_accounts(N, "gmail"):
        if x["status"] in ("unreachable", "rate_limited"):
            accounts.set_status(x["id"], contract.Health(contract.Status.OK, ""), N)

    print("Test 13: change tracking (history cursor)")
    r = connections.call(a["id"], "list_changes", N, TOK)
    check("no cursor yet: a starting cursor and no refs", r["ok"] and r["refs"] == [] and accounts.get(a["id"], N)["cursor"] == "100")
    G.boxes["alice@gmail.com"]["msgs"].append({"id": "a0000000c0de1", "subject": "New one", "body": "new", "hid": 101})
    G.boxes["alice@gmail.com"]["history"] = 101
    r = connections.call(a["id"], "list_changes", N, TOK)
    check("a new message is listed as a ref for this account, cursor moves on",
          r["ok"] and [x["external_id"] for x in r["refs"]] == ["a0000000c0de1"]
          and r["refs"][0]["account_id"] == a["id"] and accounts.get(a["id"], N)["cursor"] == "101")
    G.min_history = 500
    r = connections.call(a["id"], "list_changes", N, TOK)
    check("an expired cursor -> cursor_expired, cursor cleared, account still ok",
          not r["ok"] and r["error"]["kind"] == "cursor_expired" and accounts.get(a["id"], N)["cursor"] is None
          and accounts.get(a["id"], N)["status"] == "ok")
    G.min_history = 0

    print("Test 14: the privacy gate")
    out = search.run("invoice", accounts_named=[a["id"]], provider="gmail", notes_dir=N, tokens_path=TOK)
    pk = search.for_model(out, None, notes_dir=N)
    check("AI context OFF (the default): Gmail results are searched but withheld from any model",
          out.results and pk.items == () and pk.withheld)
    accounts.update(a["id"], notes_dir=N, allow_ai_context=True)
    pk = search.for_model(search.run("invoice", accounts_named=[a["id"]], provider="gmail", notes_dir=N, tokens_path=TOK),
                          None, notes_dir=N)
    check("switched on by the user: excerpts pass, labelled by account label, not address",
          pk.items and "alice@gmail.com" not in json.dumps(pk.to_dict()) and "Personal" in json.dumps(pk.to_dict()))
    check("...and render_for_model() accepts only the sealed packet", privacy.render_for_model(pk, notes_dir=N)
          and raises(lambda: privacy.render_for_model(dict(pk.to_dict()), notes_dir=N), Exception))
    accounts.update(a["id"], notes_dir=N, allow_ai_context=False)
    check("switched off again: the already-built packet is refused at render time",
          raises(lambda: privacy.render_for_model(pk, notes_dir=N), Exception) or "Personal" not in privacy.render_for_model(pk, notes_dir=N))

    print("Test 15: health, disconnect and reconnect")
    h = connections.check_health(a["id"], N, TOK)
    check("health: ok", h["ok"] and h["health"]["status"] == "ok")
    acc_e = accs["erin@gmail.com"]
    rt_e = tokens.get(acc_e["id"], TOK)["refresh_token"]
    d = connections.disconnect(acc_e["id"], N, TOK)
    check("disconnect revokes the sign-in at Google", d["ok"] and d["revoked_at_provider"] and rt_e in G.revoked)
    check("...forgets the credential, clears grants, keeps label/role",
          not tokens.has(acc_e["id"], TOK) and accounts.get(acc_e["id"], N)["status"] == "disconnected"
          and accounts.get(acc_e["id"], N)["capabilities_granted"] == [] and accounts.get(acc_e["id"], N)["label"] == "Old")
    r = connections.call(acc_e["id"], "search", N, TOK, query="mail", limit=1)
    check("a disconnected account can't be searched", not r["ok"] and r["error"]["kind"] == "auth_required")
    check("the other accounts are unaffected", connections.call(acc_b["id"], "search", N, TOK, query="mail", limit=1)["ok"])
    b9 = connections.begin_connect(acc_e["id"], N)
    gm.receive_redirect(G.consent(b9["auth"]["url"], "erin@gmail.com"))
    f = connections.finish_connect(acc_e["id"], {"state": b9["auth"]["state"]}, N, TOK)
    check("reconnecting works and gets a new credential", f["ok"] and tokens.get(acc_e["id"], TOK)["refresh_token"] != rt_e)
    G.down = True
    d = connections.disconnect(acc_e["id"], N, TOK)
    check("if Google can't be reached, disconnect still removes it here and says so",
          d["ok"] and not d["revoked_at_provider"] and "removed here anyway" in d["note"] and not tokens.has(acc_e["id"], TOK))
    G.down = False
    rt_d = tokens.get(acc_d["id"], TOK)["refresh_token"]
    G.refresh.pop(rt_d)                                                 # already revoked by the user at Google
    d = connections.disconnect(acc_d["id"], N, TOK)
    check("an already-revoked sign-in counts as revoked", d["ok"] and d["revoked_at_provider"])
    rm = connections.remove(acc_b["id"], N, TOK)
    check("remove disconnects and forgets the account", rm["ok"] and accounts.get(acc_b["id"], N) is None
          and not tokens.has(acc_b["id"], TOK))

    print("Test 16: no secrets or mail content in logs or errors")
    t = trail()
    check("the activity trail has Gmail entries", "app_connected" in t and "app_access" in t)
    leaks = [s for s in ("1//REFRESH", "ya29.", "4/CODE", CLIENT_SECRET, "invoice", "Invoice", "your invoice",
                         "alice@gmail.com", "Lunch") if s in t]
    check("...and no token, code, client secret, query, subject, body or address", leaks == [])
    e = contract.AuthExpired("refresh_token=1//abcdefghijklmnop failed for Bearer ya29.zzz")
    check("errors scrub anything credential-shaped", "1//abc" not in str(e) and "ya29.zzz" not in str(e))

    print("Test 17: the real loopback listener (127.0.0.1 only, one shot)")
    live = gmail.GmailConnector(http=G, tokens_path=TOK, listen=True, sleep=SLEPT.append)
    acc_l = accounts.add("gmail", "Loopback", notes_dir=N)
    st = live.begin_auth(accounts.get(acc_l["id"], N))
    lq = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(st.url).query))
    port = int(lq["redirect_uri"].rsplit(":", 1)[1].strip("/"))
    lst = live._pending[st.state]["listener"]
    check("the listener is bound to 127.0.0.1", lst.server.server_address[0] == "127.0.0.1")

    def hit(path):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, ""
    check("other paths are 404", hit("/favicon.ico")[0] == 404)
    check("a wrong state gets 'not recognised'", "not recognised" in hit("/?state=nope&code=x")[1])
    red = G.consent(st.url, "frank@gmail.com")
    G.mailbox("frank@gmail.com", msgs("f", 2))
    s_, page = hit("/?" + urllib.parse.urlencode(red))
    check("Google's redirect is caught and the page says to go back to Jarvis", s_ == 200 and "go back to Jarvis" in page
          and red["code"] not in page)
    info = live.finish_auth(accounts.get(acc_l["id"], N), {"state": st.state})
    check("finish_auth then completes from the caught code", info.identity == "frank@gmail.com")
    import time as _t
    for _ in range(20):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            _t.sleep(0.1)
        except OSError:
            break
    check("the listener has shut down", raises(lambda: socket.create_connection(("127.0.0.1", port), timeout=0.5), OSError))
    accounts.remove(acc_l["id"], N)

    print("Test 18: the routes through the real server (throwaway notes, simulated Google)")
    real_server = {k: getattr(server, k) for k in ("NOTES_DIR", "load_config")}
    server.NOTES_DIR = N
    server.load_config = lambda: {}
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_port}"

    def get_json(path):
        with urllib.request.urlopen(base + path, timeout=10) as r:
            return json.loads(r.read())

    def post(path, body, origin=None):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json", **({"Origin": origin} if origin else {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())
    try:
        pv = get_json("/apps/providers")
        gp = [p for p in pv["providers"] if p["provider"] == "gmail"][0]
        check("GET /apps/providers shows Gmail, set up, read-only, no client id/secret",
              gp["setup"]["configured"] and gp["read_only"] and CLIENT_SECRET not in json.dumps(pv) and CLIENT_ID not in json.dumps(pv))
        _, cl = post("/apps/providers/setup/clear", {"provider": "gmail"})
        check("POST setup/clear removes the client", cl["ok"] and not cl["setup"]["configured"])
        _, bad = post("/apps/providers/setup", {"provider": "gmail", "config": "{}"})
        check("POST setup with a bad file: ok false, plain reason", not bad["ok"] and "installed" in bad["error"])
        _, ok = post("/apps/providers/setup", {"provider": "gmail", "config": CLIENT_JSON})
        check("POST setup saves the client", ok["ok"] and ok["setup"]["configured"])
        _, nop = post("/apps/providers/setup", {"provider": "nope", "config": CLIENT_JSON})
        check("POST setup for an unknown provider: ok false", not nop["ok"])
        _, ad = post("/apps/accounts/add", {"provider": "gmail", "label": "Routes"})
        check("POST add: not connected, AI context OFF by default",
              ad["ok"] and ad["account"]["status"] == "not_connected" and ad["account"]["allow_ai_context"] is False)
        rid = ad["account"]["id"]
        _, bc = post("/apps/accounts/connect", {"account_id": rid})
        check("POST connect returns Google's sign-in URL and a state", bc["ok"] and bc["auth"]["url"].startswith(gmail.AUTH_URL)
              and bc["auth"]["state"])
        _, fp = post("/apps/accounts/connect/finish", {"account_id": rid, "state": bc["auth"]["state"]})
        check("POST connect/finish while the user is at Google: auth_pending", not fp["ok"] and fp["error"]["kind"] == "auth_pending")
        G.mailbox("grace@gmail.com", msgs("9", 3, subject="Rota"))
        gm.receive_redirect(G.consent(bc["auth"]["url"], "grace@gmail.com"))
        _, fo = post("/apps/accounts/connect/finish", {"account_id": rid, "state": bc["auth"]["state"]})
        check("POST connect/finish after consent: connected, no secret in the reply",
              fo["ok"] and fo["account"]["identity"] == "grace@gmail.com" and "1//" not in json.dumps(fo))
        _, nos = post("/apps/accounts/connect/finish", {"account_id": rid})
        check("POST connect/finish without a state: ok false", not nos["ok"])
        _, sr = post("/apps/search", {"query": "rota", "accounts": [rid]})
        check("POST /apps/search finds the account's mail", sr["ok"] and sr["results"]
              and all(x["ref"]["account_id"] == rid for x in sr["results"]))
        _, rd = post("/apps/read", {"account_id": rid, "ref": sr["results"][0]["ref"]})
        check("POST /apps/read returns the message extract", rd["ok"] and rd["result"]["snippet"].startswith("your invoice"))
        _, rn = post("/apps/read", {"account_id": rid})
        check("POST /apps/read without a ref: ok false", not rn["ok"])
        st_, xs = post("/apps/accounts/connect", {"account_id": rid}, origin="https://evil.example")
        check("a cross-site connect is refused by the origin check", st_ == 403)
        _, dc = post("/apps/accounts/disconnect", {"account_id": rid})
        check("POST disconnect revokes and disconnects", dc["ok"] and dc["revoked_at_provider"])
        av = get_json("/apps/accounts")
        check("GET /apps/accounts shows statuses and no secret anywhere",
              av["ok"] and "1//" not in json.dumps(av) and "ya29" not in json.dumps(av) and CLIENT_SECRET not in json.dumps(av))
    finally:
        srv.shutdown()
        for k, v in real_server.items():
            setattr(server, k, v)

    print("Test 19: nothing real was touched")
    tokens.DEFAULT_PATH = REAL_DEFAULT
    check("the real token file was not created or changed",
          os.path.exists(REAL_DEFAULT) == REAL_TOKENS_EXISTED
          and (not REAL_TOKENS_EXISTED or os.path.getmtime(REAL_DEFAULT) == REAL_TOKENS_MTIME))
    check("no request went anywhere but the simulated Google",
          all(x[1].startswith(("oauth2.googleapis.com", "gmail.googleapis.com")) for x in G.log))
    check("the only methods used against the Gmail API were GET",
          {x[0] for x in G.log if x[1].startswith("gmail.googleapis.com")} == {"GET"})
finally:
    tokens.DEFAULT_PATH = REAL_DEFAULT
    shutil.rmtree(N, ignore_errors=True)
    shutil.rmtree(os.path.dirname(TOK), ignore_errors=True)

print(f"\n{PASS} passed, {FAIL} failed")
sys.exit(1 if FAIL else 0)
