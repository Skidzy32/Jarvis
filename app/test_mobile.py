"""
(mobile): paired devices, the phone listener's access rules, separate
sessions per device, idempotent phone sync filed into the existing notes/loops,
and that private (local-only) phone entries never reach a cloud model.
Throwaway notes folders, a stand-in Ollama and a spy on every other network
request; your real notes, config.json, activity log and Ollama are never touched.
Run: python test_mobile.py
"""
import contextlib, datetime, io, json, os, shutil, tempfile, threading, time, urllib.error, urllib.request
from http.server import ThreadingHTTPServer

import actions, devices, interpretation, local_ai, local_chat, local_memory, mobile_sync, premium, records, \
    server, sorting

PASS = FAIL = 0


def check(label, ok):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if ok else (PASS, FAIL + 1)
    print(f"  [{'OK' if ok else 'FAIL'}]{'   ' if ok else ' '}{label}")


ROOT = os.path.dirname(os.path.abspath(__file__))
REAL_STORE = records.store_dir(os.path.join(ROOT, "notes"))
REAL_DEVICES = os.path.join(REAL_STORE, devices.FILE)
REAL_ACTIVITY = os.path.join(REAL_STORE, "activity.jsonl")
REAL_BEFORE = {p: os.path.exists(p) and (os.path.getmtime(p), os.path.getsize(p)) for p in (REAL_DEVICES, REAL_ACTIVITY)}
DIARY = "Felt low after the CROWBAR-5521 meeting; talked to nobody about it"
TASK = "Ring the garage about the van MOT"


class _Resp(io.BytesIO):
    def __init__(self, payload):
        super().__init__(json.dumps(payload).encode("utf-8"))

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class CloudSpy:
    def __init__(self, real, ports):
        self.real, self.ports, self.calls = real, ports, []

    def __call__(self, req, *a, **kw):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if any(url.startswith(f"http://127.0.0.1:{p}/") or url.startswith(f"http://localhost:{p}/") for p in self.ports):
            return self.real(req, *a, **kw)
        body = req.data.decode("utf-8") if getattr(req, "data", None) else ""
        self.calls.append({"url": url, "body": body})
        if url == server.OPENROUTER_ENDPOINT:
            return _Resp({"model": "cloud/model-a", "choices": [{"message": {"content": "Cloud answer, sir."}}]})
        raise urllib.error.URLError("no network in tests")


class FakeOllama:
    """Answers with the last user message, after a short pause, so crossed wires show."""
    def __init__(self):
        self.calls, self.delay = [], 0.0
        self.lock = threading.Lock()

    def open(self, req, timeout=None):
        body = json.loads(req.data.decode("utf-8")) if req.data else None
        with self.lock:
            self.calls.append({"url": req.full_url, "body": body})
        if req.full_url.endswith("/api/tags"):
            return _Resp({"models": [{"name": local_chat.DEFAULT_MODEL}]})
        if req.full_url.endswith("/api/version"):
            return _Resp({"version": "0.test"})
        if req.full_url.endswith("/api/ps"):
            return _Resp({"models": []})
        time.sleep(self.delay)
        last = body["messages"][-1]["content"]
        return _Resp({"message": {"role": "assistant", "content": f"Heard: {last}"}, "prompt_eval_count": 5,
                      "eval_count": 3, "eval_duration": 1e9, "load_duration": 1e8, "total_duration": 1e9})

    def chats(self):
        return [c for c in self.calls if c["url"].endswith("/api/chat")]


# ---- 1. devices on their own -------------------------------------------------------------------

D = tempfile.mkdtemp(prefix="jarvis-mobile-dev-")
try:
    print("Test 1: pairing codes, hashed tokens, expiry, revoking, guessing")
    devices.reset_for_tests()
    c = devices.new_code("Sam's phone")
    check("a code is 8 unambiguous characters, good for 10 minutes",
          len(c["code"]) == 8 and all(ch in devices.CODE_ALPHABET for ch in c["code"]) and c["minutes"] == 10)
    dev, token = devices.pair(c["code"].lower()[:4] + "-" + c["code"].lower()[4:], "", D, user_agent="UA", ip="100.1.2.3")
    check("pairing accepts the code typed in lower case with a dash; the name comes from the code request",
          dev["name"] == "Sam's phone" and dev["status"] == "active" and len(token) >= 40)
    raw = open(os.path.join(records.store_dir(D), devices.FILE), encoding="utf-8").read()
    check("only a hash of the token is stored, never the token", token not in raw and "token_sha256" in raw)
    check("the public view never carries the hash", "token_sha256" not in json.dumps(devices.list_devices(D)))
    try:
        devices.pair(c["code"], "again", D)
        check("a code works once only", False)
    except devices.PairingError:
        check("a code works once only", True)
    check("the token signs the device in", (devices.authenticate(token, D) or {}).get("id") == dev["id"])
    check("a wrong or missing token doesn't", devices.authenticate("x" * 43, D) is None and devices.authenticate(None, D) is None)
    later = datetime.datetime.now().astimezone() + datetime.timedelta(days=devices.IDLE_DAYS + 1)
    check(f"not seen for {devices.IDLE_DAYS}+ days: has to pair again", devices.authenticate(token, D, now=later) is None)
    old = devices.new_code(now=datetime.datetime.now().astimezone() - datetime.timedelta(minutes=11))
    try:
        devices.pair(old["code"], "late", D)
        check("an expired code is refused", False)
    except devices.PairingError:
        check("an expired code is refused", True)
    devices.reset_for_tests()
    fresh = devices.new_code()
    for _ in range(devices.MAX_FAILURES):
        try:
            devices.pair("WRONG123", "x", D)
        except devices.PairingError:
            pass
    try:
        devices.pair(fresh["code"], "x", D)
        check(f"after {devices.MAX_FAILURES} wrong codes even a right one is refused for a while", False)
    except devices.PairingError as e:
        check(f"after {devices.MAX_FAILURES} wrong codes even a right one is refused for a while", "Too many" in str(e))
    devices.reset_for_tests()
    devices.revoke(dev["id"], D)
    check("a revoked device can't sign in, and is listed as revoked",
          devices.authenticate(token, D) is None and devices.list_devices(D)[0]["status"] == "revoked")
    check("cookie: HttpOnly, Secure, SameSite=Strict",
          all(a in devices.cookie("t") for a in ("HttpOnly", "Secure", "SameSite=Strict")))
    check("the token is read back from a Cookie header", devices.token_from_cookie(f"a=1; {devices.COOKIE}=abc; b=2") == "abc")
finally:
    shutil.rmtree(D, ignore_errors=True)


# ---- 2. sync on its own ------------------------------------------------------------------------

D = tempfile.mkdtemp(prefix="jarvis-mobile-sync-")
try:
    print("Test 2: phone entries filed idempotently into notes, loops and the journal")
    t0 = "2026-10-15T08:30:00+01:00"
    entries = [
        {"id": "a1b2c3d4-0001", "rev": 1, "type": "diary", "text": DIARY, "created": t0},
        {"id": "a1b2c3d4-0002", "rev": 1, "type": "task", "text": TASK, "created": t0, "due": "2026-10-20"},
        {"id": "a1b2c3d4-0003", "rev": 1, "type": "idea", "text": "A shed with a green roof", "created": t0},
        {"id": "a1b2c3d4-0004", "rev": 1, "type": "reminder", "text": "Mum's birthday card", "created": t0},
        {"id": "bad id!", "type": "note", "text": "x"},
        {"id": "a1b2c3d4-0005", "type": "nonsense", "text": "x"},
    ]
    r = mobile_sync.ingest(entries, D, device={"id": "dev1", "name": "Phone"})
    st = {x["id"]: x for x in r["results"]}
    check("four filed, two refused (bad id, unknown type) without blocking the rest",
          r["saved"] == 4 and r["rejected"] == 2 and st["bad id!"]["status"] == "rejected")
    recs, _ = records.load_all(D)
    by_mid = {sc["mobile"]["id"]: sc for sc in recs.values() if sc.get("mobile")}
    diary, task, idea, rem = (by_mid[f"a1b2c3d4-000{i}"] for i in (1, 2, 3, 4))
    check("the phone's own creation time is kept; when it arrived is kept separately",
          diary["created"] == "2026-10-15T08:30:00+01:00" and diary["mobile"]["received"] != diary["created"])
    check("every phone entry is private (local-only) and source 'mobile'",
          all(records.is_local_only(sc) and sc["source"] == "mobile" for sc in (diary, task, idea, rem)))
    check("diary -> Journal, confirmed by you (no model)", diary["home"] == "JOURNAL" and diary["status"] == "sorted"
          and diary["interpretations"][-1]["model"] == "you" and diary["interpretations"][-1]["confirmed"])
    check("task -> an open 'to do' loop with its due date, yours (Jarvis won't drop it)",
          task["home"] == "NOW" and task["loop"]["state"] == "open" and task["loop"]["kind"] == "to do"
          and task["loop"]["due"] == "2026-10-20" and task["loop"]["by"] == "you")
    check("reminder -> an open loop too", rem["loop"]["state"] == "open")
    check("idea -> the inbox, unprocessed, waiting for you", idea["home"] == "INBOX" and idea["status"] == "unprocessed")
    check("the note file holds your words and a content-free name",
          DIARY in open(records.abs_path(diary["path"], D), encoding="utf-8").read()
          and os.path.basename(diary["path"]).startswith("phone-diary-2026-10-15-"))
    n_files = len(records.note_files(D))
    r2 = mobile_sync.ingest(entries[:4], D)
    check("sending the same entries again (a lost reply, a retry) saves nothing new",
          r2["saved"] == 0 and r2["duplicates"] == 4 and len(records.note_files(D)) == n_files
          and {x["record_id"] for x in r2["results"]} == {sc["id"] for sc in (diary, task, idea, rem)})
    same = [{"id": "c0ffee00-0001", "rev": 1, "type": "note", "text": "Two syncs at once", "created": t0}]
    out = []
    ths = [threading.Thread(target=lambda: out.append(mobile_sync.ingest(same, D))) for _ in range(4)]
    [t.start() for t in ths]
    [t.join() for t in ths]
    check("four syncs of one entry at the same moment -> exactly one note",
          sum(o["saved"] for o in out) == 1 and sum(o["duplicates"] for o in out) == 3)
    r3 = mobile_sync.ingest([{"id": "a1b2c3d4-0003", "rev": 2, "type": "idea", "text": "A shed with a sedum roof",
                              "created": t0}], D)
    recs, _ = records.load_all(D)
    vers = [sc for sc in recs.values() if (sc.get("mobile") or {}).get("id") == "a1b2c3d4-0003"]
    check("edited on the phone after the first version arrived: kept as a new note naming the earlier one",
          r3["results"][0]["status"] == "saved_new_version" and len(vers) == 2
          and any(v["mobile"].get("earlier_record") == idea["id"] for v in vers))
    r4 = mobile_sync.ingest([{"id": "f00dbabe-0001", "type": "note", "text": "clock", "created": "2099-01-01T00:00:00Z"}], D)
    recs, _ = records.load_all(D)
    sc = next(s for s in recs.values() if (s.get("mobile") or {}).get("id") == "f00dbabe-0001")
    check("a phone clock far in the future isn't trusted (arrival time used, flagged)",
          sc["mobile"]["clock_untrusted"] is True and not sc["created"].startswith("2099"))
    try:
        mobile_sync.ingest([{"id": f"x{i:07d}", "type": "note", "text": "x"} for i in range(101)], D)
        check("more than 100 in one go is refused (the phone sends batches)", False)
    except ValueError:
        check("more than 100 in one go is refused (the phone sends batches)", True)
    act = open(os.path.join(records.store_dir(D), "activity.jsonl"), encoding="utf-8").read()
    check("the activity trail records counts, never the diary's words",
          '"mobile_sync"' in act and "CROWBAR" not in act and "Felt low" not in act)

    print("Test 3: private entries stay away from the cloud AI")
    check("the cloud sorter's queue leaves private inbox notes out", idea["id"] not in [s["id"] for s in sorting.waiting(D)])
    calls = []
    sorting.sort_inbox(lambda c, m: calls.append(m) or ("{}", "x", None), {}, notes_dir=D, only_ids=[idea["id"]])
    check("even asking the sorter for that note by id sends nothing", not calls)
    check("an action plan's note list leaves private notes out",
          not any(c["id"] in (diary["id"], idea["id"]) for c in actions.catalogue(D)))
    ins = {"id": "ins1", "type": "slipping_loop", "summary": "x", "category": "c", "confidence": "certain",
           "evidence": [{"id": task["id"], "title": "Ring the garage", "date": "2026-10-15"}]}
    res = interpretation.interpret(ins, lambda c, m: calls.append(m) or ("{}", "m", None), {}, notes_dir=D)
    check("an observation built on a private note isn't sent for interpretation", res["status"] == "private" and not calls)
    check("lifting it needs an explicit call; then the sorter may see it",
          records.allow_cloud([idea["id"]], D) == [idea["id"]] and idea["id"] in [s["id"] for s in sorting.waiting(D)])
    sc = mobile_sync.file_note(vers[-1]["id"], "knowledge", notes_dir=D)
    check("you can file an inbox note yourself, no model (-> Knowledge)", sc["home"] == "KNOWLEDGE" and sc["status"] == "sorted")
    allow = mobile_sync.ingest([{"id": "0ab0ab0a-0001", "type": "note", "text": "Fine for the cloud", "allow_cloud": True}], D)
    recs, _ = records.load_all(D)
    check("an entry sent with 'let the cloud AI sort this' ticked isn't private",
          not records.is_local_only(recs[allow["results"][0]["record_id"]]))
finally:
    shutil.rmtree(D, ignore_errors=True)


# ---- 3. through the server --------------------------------------------------------------------------

N = tempfile.mkdtemp(prefix="jarvis-mobile-notes-")
W = tempfile.mkdtemp(prefix="jarvis-mobile-w-")
from testkit import make_notes
make_notes(N, ["Van insurance renewal is due on the 1st of October", "Garage opening hours are 8 till 5"])
real = {k: getattr(server, k) for k in ("NOTES_DIR", "GRAPH_DATA_PATH", "load_config")}
real_run = server.subprocess.run
real_urlopen = urllib.request.urlopen
real_opener = local_ai._OPENER
real_premium = premium.call
real_settings = (server.reviews.SETTINGS_PATH, server.routines.SETTINGS_PATH)
server.reviews.SETTINGS_PATH = os.path.join(W, "review_settings.json")
server.routines.SETTINGS_PATH = os.path.join(W, "routines_settings.json")
server.NOTES_DIR, server.GRAPH_DATA_PATH = N, os.path.join(W, "viewer", "graph-data.js")
os.makedirs(os.path.join(W, "viewer"))
server.subprocess.run = lambda cmd, cwd=None, **kw: real_run(cmd, cwd=W, **kw)
server.rebuild_graph()
server.conversation_history.clear()
CONFIG = {"openrouter_api_key": "sk-or-test-not-real", "model_chain": ["openrouter/free"]}
server.load_config = lambda: json.loads(json.dumps(CONFIG))
local_chat.STATE = local_chat._State()
devices.reset_for_tests()

desk = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
remote = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
remote.jarvis_remote = True
DP, RP = desk.server_address[1], remote.server_address[1]
cloud = CloudSpy(real_urlopen, (DP, RP))
ollama = FakeOllama()
prem_calls = []
urllib.request.urlopen = cloud
local_ai._OPENER = ollama
premium.call = lambda *a, **k: prem_calls.append(1) or ("premium", "anthropic/x")
for h in (desk, remote):
    threading.Thread(target=h.serve_forever, daemon=True).start()


def req(port, path, payload=None, cookie=None, headers=None, method=None):
    h = {"Content-Type": "application/json"}
    if cookie:
        h["Cookie"] = f"{devices.COOKIE}={cookie}"
    h.update(headers or {})
    data = json.dumps(payload).encode() if payload is not None else None
    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=h,
                               method=method or ("POST" if data is not None else "GET"))
    try:
        resp = real_urlopen(r, timeout=30)
        return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def rj(port, path, payload=None, cookie=None, headers=None):
    code, hdrs, body = req(port, path, payload, cookie, headers)
    try:
        return code, json.loads(body)
    except ValueError:
        return code, {"raw": body[:200]}


APP = {"X-Jarvis-Request": "1"}


def phone(path, payload=None, cookie=None, extra=None):
    return rj(RP, path, payload, cookie, dict(APP, **(extra or {})) if payload is not None else extra)


def pair(name):
    code = rj(DP, "/devices/pair-code", {"name": name})[1]["code"]
    status, hdrs, body = req(RP, "/mobile/pair", {"code": code, "name": name}, headers=APP)
    sc = hdrs.get("Set-Cookie") or ""
    return json.loads(body), sc, sc.split(";")[0].split("=", 1)[1] if "=" in sc else None


quiet = io.StringIO()
try:
    with contextlib.redirect_stdout(quiet):
        print("Test 4: the phone listener: what needs a device, what never opens")
        code, hdrs, body = req(RP, "/m/index.html")
        check("the app shell loads without signing in, with a strict CSP and no-cache",
              code == 200 and b"<html" in body.lower() and "default-src 'self'" in hdrs.get("Content-Security-Policy", "")
              and hdrs.get("Cache-Control") == "no-cache")
        code, hdrs, _b = req(RP, "/")
        check("the phone's root goes to the phone app", code in (200, 302))
        check("the desktop galaxy page isn't served on the phone listener", req(RP, "/index.html")[0] in (401, 404)
              and req(RP, "/index.html", cookie=None)[0] != 200)
        code, body = phone("/mobile/status")
        check("data needs a paired device (401, says so plainly)", code == 401 and body.get("auth") is False)
        code, body = phone("/local/memories")
        check("so do memories", code == 401)
        code, body = phone("/mobile/session")
        check("the sign-in check answers 'not signed in'", code == 200 and body["signed_in"] is False)
        code, body = rj(RP, "/devices/pair-code", {"name": "x"}, headers=APP)
        check("a pairing code can't be made from the phone listener", code in (401, 404))
        info, setcookie, tok = pair("Pixel")
        check("pairing with a code from the PC signs the phone in with an HttpOnly/Secure/SameSite cookie",
              info["ok"] and tok and all(a in setcookie for a in ("HttpOnly", "Secure", "SameSite=Strict")))
        A = tok
        code, body = phone("/mobile/session", cookie=A)
        check("signed in now", body["signed_in"] is True and body["device"]["name"] == "Pixel")
        blocked = ["/diag", "/setup/state", "/inbox", "/activity", "/model", "/models", "/session", "/devices",
                   "/focus/status", "/overview", "/apps/accounts"]
        check("PC-only reads stay closed even to a paired phone: " + ", ".join(blocked),
              all(req(RP, p, cookie=A)[0] in (404,) for p in blocked))
        posts = ["/system/quit", "/system/uninstall", "/setup/save", "/setup/claude-check", "/see", "/look", "/sort", "/model", "/remember",
                 "/actions", "/organise", "/stars", "/routines/run", "/insight/interpret", "/paper/extract",
                 "/capture/file", "/focus/command", "/devices/revoke", "/devices/pair-code", "/apps/connect"]
        check("PC-only actions stay closed: quit, uninstall, settings, screen, cloud sorter, brain swap, ...",
              all(rj(RP, p, {}, A, APP)[0] == 404 for p in posts))
        check("a phone POST without the app's header is refused (CSRF)",
              rj(RP, "/mobile/sync", {"entries": []}, A)[0] == 403)
        check("...and with another site's Origin",
              rj(RP, "/mobile/sync", {"entries": []}, A, dict(APP, Origin="https://evil.example"))[0] == 403)
        check("...but this host's own Origin is fine",
              rj(RP, "/mobile/sync", {"entries": []}, A, dict(APP, Origin=f"http://127.0.0.1:{RP}"))[0] == 200)
        check("JSON replies are never cached", req(RP, "/mobile/status", cookie=A)[1].get("Cache-Control") == "no-store")
        code, _h, _b = req(DP, "/chat/mode", headers={"Host": "evil.example"})
        check("the desktop listener refuses a non-localhost Host (DNS rebinding)", code == 403)
        check("the desktop listener still serves the galaxy and the device page",
              req(DP, "/")[0] == 200 and rj(DP, "/devices")[1]["ok"] is True)

        print("Test 5: separate sessions -- phone local, desktop cloud, no crossing")
        info_b, _sc, B = pair("iPad")
        phone("/chat/mode", {"mode": "local"}, A)
        check("the phone chose Local; the desktop is still Cloud",
              phone("/chat/mode", cookie=A)[1]["mode"] == "local" and rj(DP, "/chat/mode")[1]["mode"] == "cloud")
        cloud.calls.clear()
        rj(DP, "/chat/mode", {"mode": "cloud"})          # the desktop picks cloud (again)
        code, r = phone("/chat", {"message": "private thought about my brother"}, A)
        check("the desktop choosing Cloud doesn't move the phone's chat off the PC",
              r.get("provider") == "local" and not cloud.calls and r["answer"].startswith("Heard"))
        check("a newly paired device starts on Local (cloud only when picked there)",
              phone("/chat/mode", cookie=B)[1]["mode"] == "local")
        code, r = phone("/chat", {"message": "a cloud question", "mode": "cloud"}, B)
        check("...and a chat request alone saying cloud doesn't move it off the PC",
              r.get("provider") == "local" and not [c for c in cloud.calls if c["url"] == server.OPENROUTER_ENDPOINT])
        phone("/chat/mode", {"mode": "cloud"}, B)        # the iPad picks Cloud, deliberately
        code, r = phone("/chat", {"message": "a cloud question", "mode": "cloud"}, B)
        check("a second device can pick Cloud for itself", r.get("model_used") == "cloud/model-a")
        rj(DP, "/chat/mode", {"mode": "local"})
        check("the desktop going Local doesn't make the other device local",
              phone("/chat/mode", cookie=B)[1]["mode"] == "cloud")
        rj(DP, "/chat/mode", {"mode": "cloud"})
        server.runtime_override_model = "anthropic/claude-test"
        on_pc = server._override()
        with local_chat.client("device:x"):
            on_phone = server._override()
        server.runtime_override_model = None
        check("a brain swap on the PC applies to the PC only", (on_pc, on_phone) == ("anthropic/claude-test", None))
        rj(DP, "/chat", {"message": "desktop cloud line one"})
        phone("/chat", {"message": "ipad cloud line", "mode": "cloud"}, B)
        bodies = [c["body"] for c in cloud.calls if c["url"] == server.OPENROUTER_ENDPOINT]
        check("each client's cloud history is its own (the iPad's request doesn't carry the desktop's line)",
              "desktop cloud line one" not in bodies[-1] and "a cloud question" in bodies[-1])
        check("the phone's private local chat never appears in any cloud request",
              not any("brother" in b for b in bodies))
        ollama.delay = 0.3
        phone("/chat/mode", {"mode": "local"}, B)
        results = {}

        def talk(name, tok, msg):
            results[name] = phone("/chat", {"message": msg}, tok)[1]
        ths = [threading.Thread(target=talk, args=("A", A, "alpha message")),
               threading.Thread(target=talk, args=("B", B, "bravo message"))]
        [t.start() for t in ths]
        [t.join() for t in ths]
        ollama.delay = 0
        check("two devices talking at once each get their own answer, in their own conversation",
              results["A"]["answer"] == "Heard: alpha message" and results["B"]["answer"] == "Heard: bravo message"
              and results["A"]["conversation"]["id"] != results["B"]["conversation"]["id"])
        conv_a = results["A"]["conversation"]["id"]
        lst = phone("/local/conversations", cookie=B)[1]
        check("saved conversations are shared: the iPad lists the phone's", conv_a in [c["id"] for c in lst["conversations"]])
        r = rj(DP, "/local/conversation/open", {"id": conv_a})[1]
        check("...and the desktop can reopen it and carry on", r["ok"] and len(r["conversation"]["items"]) >= 4)
        check("reopening it on the desktop leaves the phone's own open conversation alone",
              phone("/chat/mode", cookie=A)[1]["conversation"]["id"] == conv_a
              and phone("/chat/mode", cookie=B)[1]["conversation"]["id"] != conv_a)

        print("Test 6: sync through the server")
        ents = [{"id": "e0e0e0e0-0001", "rev": 1, "type": "diary", "text": DIARY, "created": "2026-10-16T21:05:00+01:00"},
                {"id": "e0e0e0e0-0002", "rev": 1, "type": "task", "text": TASK, "created": "2026-10-16T21:06:00+01:00",
                 "due": "2026-10-21"}]
        code, r = phone("/mobile/sync", {"entries": ents}, A)
        check("the phone's entries are received and confirmed one by one",
              code == 200 and r["saved"] == 2 and all(x["status"] == "saved" and x["record_id"] for x in r["results"]))
        code, r2 = phone("/mobile/sync", {"entries": ents}, A)
        check("re-sent (the reply was lost): confirmed as already there, nothing doubled",
              r2["duplicates"] == 2 and [x["record_id"] for x in r2["results"]] == [x["record_id"] for x in r["results"]])
        code, r3 = phone("/mobile/sync", {"entries": ents}, B)
        check("even from another device", r3["duplicates"] == 2)
        loops_ = phone("/loops", cookie=A)[1]
        check("the task is in the open loops with its due date",
              any(l["id"] == r["results"][1]["record_id"] and l["due"] == "2026-10-21" for l in loops_["loops"]))
        rid = r["results"][1]["record_id"]
        check("and can be ticked off from the phone",
              phone("/loops/update", {"record_id": rid, "action": "done"}, A)[1]["ok"])
        notes = phone("/mobile/notes?q=garage", cookie=A)[1]["notes"]
        check("notes can be searched from the phone", any("garage" in (n["title"] + n["preview"]).lower() for n in notes))
        note = phone(f"/mobile/note?id={r['results'][0]['record_id']}", cookie=A)[1]["note"]
        check("and read, marked private", DIARY in note["text"] and note["local_only"] is True)
        st = phone("/mobile/status", cookie=A)[1]
        check("status gives counts only", isinstance(st["open_loops"], int) and DIARY not in json.dumps(st))
        # 2026-10-19 integration: the phone gets the quality pass's complete record answers
        cloud.calls.clear()
        code, ask = phone("/ask", {"question": "what's coming up?", "mode": "cloud"}, A)
        check("a record question from the phone is answered from the stored records, no model called",
              code == 200 and ask.get("intent") and ask.get("spoken") and not cloud.calls)
        app_js = open(os.path.join(ROOT, "viewer", "m", "app.js"), encoding="utf-8").read()
        check("the phone app asks the records (/ask) before a model (/chat)",
              'api("/ask"' in app_js and app_js.index("askRecords(text, mode)") < app_js.index('api("/chat", { message'))
        rj(DP, "/chat/mode", {"mode": "cloud"})        # (reopening the phone's chat on the PC made the PC local)
        cloud.calls.clear()
        rj(DP, "/chat", {"message": "What did I say about the CROWBAR meeting and feeling low?"})
        bodies = [c["body"] for c in cloud.calls]
        check("a cloud chat on the desktop doesn't get the private diary entry as a note",
              bodies and not any("CROWBAR" in b.replace("CROWBAR meeting and feeling low?", "") or "talked to nobody" in b
                                 for b in bodies))
        code, r4 = phone("/mobile/allow-cloud", {"record_ids": [r["results"][0]["record_id"]]}, A)
        check("letting the cloud read one needs 'confirmed': true", r4["ok"] is False)

        print("Test 7: sign-out, revoking, expiry")
        devs = phone("/mobile/devices", cookie=A)[1]["devices"]
        check("a phone can see the paired devices (and which one it is)", any(d["this"] for d in devs) and len(devs) >= 2)
        code, r = phone("/mobile/devices/revoke", {"id": info_b["device"]["id"]}, A)
        check("a lost device can be revoked from another paired device", r["ok"] and phone("/mobile/status", cookie=B)[0] == 401)
        check("its in-memory conversations are dropped", "device:" + info_b["device"]["id"] not in local_chat._STATES)
        code, hdrs, _b = req(RP, "/mobile/signout", {}, cookie=A, headers=APP)
        check("sign out revokes this device and clears the cookie",
              code == 200 and "Max-Age=0" in (hdrs.get("Set-Cookie") or "") and phone("/mobile/status", cookie=A)[0] == 401)
        info_c, _sc, C = pair("Old phone")
        data = json.load(open(os.path.join(records.store_dir(N), devices.FILE), encoding="utf-8"))
        for d in data["devices"]:
            if d["id"] == info_c["device"]["id"]:
                d["last_seen"] = (datetime.datetime.now().astimezone() - datetime.timedelta(days=40)).isoformat()
        records._atomic_write_json(os.path.join(records.store_dir(N), devices.FILE), data)
        check("a device unused for 40 days must pair again (its phone-side entries are untouched by that)",
              phone("/mobile/status", cookie=C)[0] == 401)
        check("devices can be revoked from the PC", rj(DP, "/devices/revoke", {"id": info_c["device"]["id"]})[1]["ok"])
        check("nothing went to the premium AI at any point", not prem_calls)
finally:
    urllib.request.urlopen = real_urlopen
    local_ai._OPENER = real_opener
    premium.call = real_premium
    server.subprocess.run = real_run
    for k, v in real.items():
        setattr(server, k, v)
    server.reviews.SETTINGS_PATH, server.routines.SETTINGS_PATH = real_settings
    for h in (desk, remote):
        h.shutdown()
    local_chat.STATE = local_chat._State()
    local_chat._STATES.clear()
    server._REMOTE_CLOUD.clear()
    print(quiet.getvalue())
    shutil.rmtree(N, ignore_errors=True)
    shutil.rmtree(W, ignore_errors=True)

REAL_AFTER = {p: os.path.exists(p) and (os.path.getmtime(p), os.path.getsize(p)) for p in (REAL_DEVICES, REAL_ACTIVITY)}
check("the real notes folder's devices file and activity log were not touched", REAL_BEFORE == REAL_AFTER)
print(f"\n{PASS} passed, {FAIL} failed")
raise SystemExit(1 if FAIL else 0)
