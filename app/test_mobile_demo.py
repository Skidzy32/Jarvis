"""Mobile demo: Jarvis Improvements and mobile Settings, through the real
server on a throwaway notes folder, a throwaway config.json and a fake
Ollama. Never touches the real notes, config or installed copy.

    python test_mobile_demo.py
"""
import contextlib, io, json, os, re, shutil, tempfile, threading, urllib.error, urllib.request
from http.server import ThreadingHTTPServer

import devices, improvements, local_ai, local_chat, records, server

PASS = FAIL = 0


def check(label, ok):
    global PASS, FAIL
    if ok:
        PASS += 1
        print("ok  ", label)
    else:
        FAIL += 1
        print("FAIL", label)


HERE = os.path.dirname(os.path.abspath(__file__))
ROOTS = {HERE}
if os.path.join(".claude", "worktrees") in HERE:          # a second checkout: the real notes are in the main one
    ROOTS.add(HERE.split(os.path.join(".claude", "worktrees"))[0].rstrip("\/"))
REAL_FILES = [os.path.join(r, "notes", ".jarvis", f) for r in ROOTS
              for f in ("improvements.json", "devices.json", "activity.jsonl")]
REAL_BEFORE = {p: os.path.exists(p) and (os.path.getmtime(p), os.path.getsize(p)) for p in REAL_FILES}


class _Resp:
    def __init__(self, obj):
        self.raw = json.dumps(obj).encode()

    def read(self):
        return self.raw

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOllama:
    models = ["huihui_ai/qwen3.5-abliterated:9b", "llama3.2:3b"]
    down = False

    def open(self, req, timeout=None):
        if self.down:
            raise urllib.error.URLError("refused")
        if req.full_url.endswith("/api/tags"):
            return _Resp({"models": [{"name": m} for m in self.models]})
        if req.full_url.endswith("/api/version"):
            return _Resp({"version": "0.test"})
        if req.full_url.endswith("/api/ps"):
            return _Resp({"models": []})
        return _Resp({"message": {"role": "assistant", "content": "hi"}})


N = tempfile.mkdtemp(prefix="jarvis-demo-notes-")
W = tempfile.mkdtemp(prefix="jarvis-demo-w-")
CFG = os.path.join(W, "config.json")
SECRET = "sk-or-test-NOT-A-REAL-KEY-1234"
with open(CFG, "w", encoding="utf-8") as f:
    json.dump({"openrouter_api_key": SECRET, "anthropic_api_key": "sk-ant-test-secret", "model_chain": ["openrouter/free"],
               "address": "sir", "app_browser": "edge", "local_ai": {"num_ctx": 8192}}, f)
real = {k: getattr(server, k) for k in ("NOTES_DIR", "CONFIG_PATH", "GRAPH_DATA_PATH", "runtime_override_model")}
real_opener = local_ai._OPENER
server.NOTES_DIR, server.CONFIG_PATH = N, CFG
server.GRAPH_DATA_PATH = os.path.join(W, "graph-data.js")
ollama = FakeOllama()
local_ai._OPENER = ollama
local_chat.STATE = local_chat._State()
devices.reset_for_tests()
desk = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
remote = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
remote.jarvis_remote = True
DP, RP = desk.server_address[1], remote.server_address[1]
for h in (desk, remote):
    threading.Thread(target=h.serve_forever, daemon=True).start()
APP = {"X-Jarvis-Request": "1", "Content-Type": "application/json"}


def call(port, path, payload=None, cookie=None):
    h = dict(APP)
    if cookie:
        h["Cookie"] = f"{devices.COOKIE}={cookie}"
    data = json.dumps(payload).encode() if payload is not None else None
    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=h,
                               method="POST" if data is not None else "GET")
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw), raw
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            return e.code, json.loads(raw), raw
        except ValueError:
            return e.code, {}, raw


def pair(name):
    code = call(DP, "/devices/pair-code", {"name": name})[1]["code"]
    r = urllib.request.Request(f"http://127.0.0.1:{RP}/mobile/pair", data=json.dumps({"code": code, "name": name}).encode(),
                               headers=APP, method="POST")
    with urllib.request.urlopen(r, timeout=30) as resp:
        sc = resp.headers.get("Set-Cookie") or ""
    return sc.split(";")[0].split("=", 1)[1]


def cfg():
    return json.load(open(CFG, encoding="utf-8"))


quiet = io.StringIO()
try:
    with contextlib.redirect_stdout(quiet):
        C = pair("Demo iPhone")
        C2 = pair("Other phone")

        print("Test 1: Jarvis Improvements")
        check("an unpaired phone can't list or submit (401)",
              call(RP, "/mobile/improvements")[0] == 401
              and call(RP, "/mobile/improvements", {"client_id": "abcdefgh-1", "kind": "bug", "title": "x"})[0] == 401)
        code, j, _ = call(RP, "/mobile/improvements", {"client_id": "11111111-aaaa", "kind": "feature",
                                                       "title": "  Voice   replies on the phone ", "description": "Speak answers aloud."}, C)
        check("a phone submits a feature request", code == 200 and j["ok"] and not j["duplicate"]
              and j["item"]["id"] == "IMP-0001" and j["item"]["status"] == "new" and j["item"]["title"] == "Voice replies on the phone"
              and j["item"]["source"] == "phone: Demo iPhone")
        code, j2, _ = call(RP, "/mobile/improvements", {"client_id": "11111111-aaaa", "kind": "feature",
                                                        "title": "Voice replies on the phone"}, C)
        check("the same submission sent again (a retry) returns the saved one, no duplicate",
              j2["ok"] and j2["duplicate"] and j2["item"]["id"] == "IMP-0001")
        call(RP, "/mobile/improvements", {"client_id": "22222222-bbbb", "kind": "bug", "title": "Sync badge sticks"}, C)
        bad = [({"client_id": "33333333-cccc", "kind": "bug", "title": "   "}, "title"),
               ({"client_id": "33333333-cccc", "kind": "wish", "title": "x"}, "Pick"),
               ({"client_id": "33333333-cccc", "kind": "bug", "title": "x" * 121}, "120"),
               ({"client_id": "33333333-cccc", "kind": "bug", "title": "ok", "description": "d" * 4001}, "too long"),
               ({"client_id": "no", "kind": "bug", "title": "ok"}, "id"),
               ({"kind": "bug", "title": "ok"}, "id")]
        res = [call(RP, "/mobile/improvements", b, C)[1] for b, _w in bad]
        check("invalid submissions are refused with a plain reason, nothing saved",
              all(r["ok"] is False and w in r["error"] for r, (_b, w) in zip(res, bad))
              and len(improvements.list_items(N)) == 2)
        code, lst, raw = call(RP, "/mobile/improvements", cookie=C)
        check("the phone lists them newest first, with statuses and kinds",
              code == 200 and [i["id"] for i in lst["items"]] == ["IMP-0002", "IMP-0001"]
              and [s["id"] for s in lst["statuses"]][:3] == ["new", "needs_info", "in_review"]
              and {"implemented", "deployed", "verified", "completed", "declined"} <= {s["id"] for s in lst["statuses"]}
              and set(lst["closed"]) == {"verified", "completed", "declined"})
        check("the list doesn't carry the other devices' tokens or any key", b"token" not in raw and SECRET.encode() not in raw)
        code, j, _ = call(RP, "/mobile/improvements/status", {"id": "IMP-0001", "status": "completed"}, C)
        check("a phone can't change a request's status", code == 404
              and improvements.list_items(N)[1]["status"] == "new")
        code, j, _ = call(DP, "/mobile/improvements/status", {"id": "IMP-0001", "status": "in_review", "note": "looked at it"})
        check("the PC moves a request along", j["ok"] and j["item"]["status"] == "in_review" and len(j["item"]["history"]) == 2)
        check("an unknown status is refused", call(DP, "/mobile/improvements/status", {"id": "IMP-0001", "status": "done"})[1]["ok"] is False)
        check("the PC can't mark one verified without the owner's say-so",
              call(DP, "/mobile/improvements/status", {"id": "IMP-0001", "status": "verified"})[1]["ok"] is False
              and improvements.list_items(N)[1]["status"] == "in_review")
        code, j, _ = call(RP, "/mobile/improvements", {"client_id": "33333333-cccc", "kind": "bug", "title": "Sync  badge sticks"}, C)
        check("the same words sent again with a new id give back the open request, not a copy",
              j["ok"] and j["duplicate"] is True and j["item"]["id"] == "IMP-0002" and len(improvements.list_items(N)) == 2)
        on_disk = json.load(open(os.path.join(records.store_dir(N), improvements.FILE), encoding="utf-8"))
        check("saved in notes/.jarvis/improvements.json (survives a restart: it's read from disk each time)",
              len(on_disk["items"]) == 2 and [i["status"] for i in improvements.list_items(N)] == ["new", "in_review"])
        check("the phone sees the new status", call(RP, "/mobile/improvements", cookie=C)[1]["items"][1]["status"] == "in_review")
        check("the PC can read the same list on localhost", call(DP, "/mobile/improvements")[1]["items"][0]["id"] == "IMP-0002")

        print("Test 2: Settings")
        check("an unpaired phone can't read or change settings (401)",
              call(RP, "/mobile/settings")[0] == 401 and call(RP, "/mobile/settings", {"local_model": "llama3.2:3b"})[0] == 401)
        code, s, raw = call(RP, "/mobile/settings", cookie=C)
        check("the phone gets the real settings: local model, installed models, cloud choices, address",
              code == 200 and s["ok"] and s["local"]["model"] == local_chat.DEFAULT_MODEL
              and s["local"]["choices"] == sorted(FakeOllama.models) and s["local"]["status"] == "ok"
              and any(c["slug"] == "anthropic/claude-opus-5" for c in s["cloud"]["choices"]) and s["cloud"]["current"] is None
              and s["cloud"]["key_set"] is True and s["address"]["mode"] == "sir" and s["cloud"]["scope"] == "this phone")
        check("no key, token or other config value is ever sent to the phone",
              SECRET.encode() not in raw and b"sk-ant" not in raw and b"api_key" not in raw and b"num_ctx" not in raw
              and b"app_browser" not in raw)
        v = s["version"]
        code, r, _ = call(RP, "/mobile/settings", {"version": v, "local_model": "llama3.2:3b"}, C)
        after = cfg()
        check("choosing an installed local model saves it on the PC", r["ok"] and r["local"]["model"] == "llama3.2:3b"
              and r["saved"] == ["local_model"] and after["local_ai"]["model"] == "llama3.2:3b")
        check("...and leaves every other setting (keys included) exactly as it was",
              after["openrouter_api_key"] == SECRET and after["anthropic_api_key"] == "sk-ant-test-secret"
              and after["local_ai"]["num_ctx"] == 8192 and after["app_browser"] == "edge" and after["model_chain"] == ["openrouter/free"])
        check("the chat really uses it now (chat mode reports the new local model)",
              call(RP, "/chat/mode", cookie=C)[1]["local_model"] == "llama3.2:3b"
              and call(DP, "/chat/mode")[1]["local_model"] == "llama3.2:3b")
        code, r, _ = call(RP, "/mobile/settings", {"version": r["version"], "local_model": "gpt-oss:120b"}, C)
        check("a model that isn't installed is refused, nothing changed",
              r["ok"] is False and "isn't installed" in r["error"] and cfg()["local_ai"]["model"] == "llama3.2:3b")
        code, r, _ = call(RP, "/mobile/settings", {"version": v, "local_model": local_chat.DEFAULT_MODEL}, C)
        check("a stale screen (settings changed since it loaded) can't overwrite the newer choice",
              r["ok"] is False and r.get("stale") and r["settings"]["local"]["model"] == "llama3.2:3b"
              and cfg()["local_ai"]["model"] == "llama3.2:3b")
        check("no version at all is treated as stale too",
              call(RP, "/mobile/settings", {"address": "madam"}, C)[1].get("stale") and cfg()["address"] == "sir")
        cur = call(RP, "/mobile/settings", cookie=C)[1]["version"]
        ollama.down = True
        code, r, _ = call(RP, "/mobile/settings", {"version": cur, "local_model": local_chat.DEFAULT_MODEL}, C)
        down_view = call(RP, "/mobile/settings", cookie=C)[1]
        ollama.down = False
        check("with Ollama unreachable the model isn't changed, and the screen says why",
              r["ok"] is False and "Couldn't check" in r["error"] and cfg()["local_ai"]["model"] == "llama3.2:3b"
              and down_view["ok"] and down_view["local"]["choices"] == [] and down_view["local"]["status"] == "unreachable")
        code, r, _ = call(RP, "/mobile/settings", {"cloud_model": "anthropic/claude-opus-5"}, C)
        check("a phone picks a cloud model for its own cloud chats", r["ok"] and r["cloud"]["current"] == "anthropic/claude-opus-5"
              and server.DEVICE_BRAIN and server.runtime_override_model is None)
        check("...the PC's brain and the other phone are unchanged",
              call(DP, "/mobile/settings")[1]["cloud"]["current"] is None and call(RP, "/mobile/settings", cookie=C2)[1]["cloud"]["current"] is None)
        check("...and the cloud pick isn't written to config.json", "anthropic/claude-opus-5" not in json.dumps(cfg()))
        check("an unknown cloud model is refused", call(RP, "/mobile/settings", {"cloud_model": "evil/model"}, C)[1]["ok"] is False)
        r = call(RP, "/mobile/settings", {"cloud_model": None}, C)[1]
        check("back to Jarvis's normal choice", r["ok"] and r["cloud"]["current"] is None)
        cur = call(RP, "/mobile/settings", cookie=C)[1]["version"]
        r = call(RP, "/mobile/settings", {"version": cur, "address": "name", "user_name": ""}, C)[1]
        check("'my name' without a name is refused", r["ok"] is False and cfg()["address"] == "sir")
        r = call(RP, "/mobile/settings", {"version": cur, "address": "name", "user_name": "  Sam  "}, C)[1]
        check("how Jarvis addresses you is saved on the PC", r["ok"] and r["address"] == {"mode": "name", "user_name": "Sam",
              "choices": ["sir", "madam", "name", "none"]} and cfg()["address"] == "name" and cfg()["user_name"] == "Sam")
        check("an unknown form of address is refused",
              call(RP, "/mobile/settings", {"version": r["version"], "address": "your majesty"}, C)[1]["ok"] is False)
        check("nothing at all to change is refused plainly", call(RP, "/mobile/settings", {"version": r["version"]}, C)[1]["ok"] is False)
        try:
            urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{RP}/mobile/settings", method="POST",
                data=b'{"cloud_model": null}', headers={"Content-Type": "application/json",
                                                        "Cookie": f"{devices.COOKIE}={C}"}), timeout=10)
            csrf = 200
        except urllib.error.HTTPError as e:
            csrf = e.code
        check("a POST without the app's header is refused (CSRF guard unchanged)", csrf == 403)
        acts = open(os.path.join(records.store_dir(N), "activity.jsonl"), encoding="utf-8").read()
        check("changes are written to the activity log, without values", "settings_changed" in acts and "llama3.2" not in acts
              and "improvement_added" in acts)

        print("Test 3: the existing phone routes still answer")
        check("status", call(RP, "/mobile/status", cookie=C)[1]["ok"])
        check("devices", len(call(RP, "/mobile/devices", cookie=C)[1]["devices"]) == 2)
        check("a revoked phone loses its cloud pick", call(RP, "/mobile/settings", {"cloud_model": "anthropic/claude-opus-5"}, C2)[1]["ok"]
              and call(DP, "/devices/revoke", {"id": call(RP, "/mobile/session", cookie=C2)[1]["device"]["id"]})[1]["ok"]
              and len(server.DEVICE_BRAIN) == 0)
finally:
    local_ai._OPENER = real_opener
    for k, v in real.items():
        setattr(server, k, v)
    server.DEVICE_BRAIN.clear()
    for h in (desk, remote):
        h.shutdown()
    local_chat.STATE = local_chat._State()
    local_chat._STATES.clear()
    print(quiet.getvalue())
    shutil.rmtree(N, ignore_errors=True)
    shutil.rmtree(W, ignore_errors=True)

print("Test 4: tapping a field doesn't zoom the iPhone screen (owner's bug IMP-0001)")
css = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "viewer", "m", "app.css"), encoding="utf-8").read()
field_rule = re.search(r"\ninput, select, textarea \{([^}]*)\}", css)
check("every text field is at least 16px (iPhone zooms into smaller ones), even inside a smaller label",
      bool(field_rule) and "font-size: max(16px, 1em)" in field_rule.group(1))
check("...and no later rule shrinks a field again",
      not re.search(r"(input|select|textarea)[^{}]*\{[^}]*font(-size)?:", css[field_rule.end():]) if field_rule else False)

REAL_AFTER = {p: os.path.exists(p) and (os.path.getmtime(p), os.path.getsize(p)) for p in REAL_FILES}
check("the real notes folder's .jarvis files were not touched", REAL_BEFORE == REAL_AFTER)
print(f"\n{PASS} passed, {FAIL} failed")
raise SystemExit(1 if FAIL else 0)
