"""
Local AI the chat on the local model, picked by hand, and the privacy
boundary around it. Throwaway notes folders, a stand-in Ollama and a spy on
every other network request (OpenRouter, the Anthropic API, the model list):
your real notes, config.json and Ollama are never touched -- except the last
test, a real smoke test against the Ollama on this PC, which only runs when it
is answering and the model is installed (no prompt is sent otherwise, nothing
is downloaded). Run: python test_local_chat.py
"""
import io, json, os, shutil, socket, tempfile, threading, urllib.error, urllib.request
from http.server import ThreadingHTTPServer

import brain, local_ai, local_chat, premium, reviews, routines, server
from testkit import make_notes

PASS = FAIL = 0


def check(label, ok):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if ok else (PASS, FAIL + 1)
    print(f"  [{'OK' if ok else 'FAIL'}]{'   ' if ok else ' '}{label}")


KEY = "sk-or-v1-" + "cd" * 32
MODEL = local_chat.DEFAULT_MODEL
SECRET = "PRIVATE-LOCAL-7731"


# ---- the spies ------------------------------------------------------------------------

class CloudSpy:
    """Stands in for urllib.request.urlopen: anything not to this test's own
    server is recorded (it would have left the computer). OpenRouter gets a
    canned answer so cloud mode can still be shown working."""
    def __init__(self, real, port_ref):
        self.real, self.port_ref, self.calls = real, port_ref, []

    def __call__(self, req, *a, **kw):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if url.startswith(f"http://127.0.0.1:{self.port_ref[0]}/"):
            return self.real(req, *a, **kw)
        body = req.data.decode("utf-8") if getattr(req, "data", None) else ""
        self.calls.append({"url": url, "body": body})
        if url == server.OPENROUTER_ENDPOINT:
            return _Resp({"model": "cloud/model-a", "choices": [{"message": {"content": "Cloud answer."}}]})
        raise urllib.error.URLError("no network in tests")


class _Resp(io.BytesIO):
    def __init__(self, payload):
        super().__init__(json.dumps(payload).encode("utf-8"))

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOllama:
    """Stands in for local_ai's opener: records each request, answers like Ollama."""
    def __init__(self):
        self.calls, self.fail, self.answer = [], None, "Locally answered."

    def open(self, req, timeout=None):
        body = json.loads(req.data.decode("utf-8")) if req.data else None
        self.calls.append({"url": req.full_url, "body": body, "timeout": timeout})
        if self.fail == "unreachable":
            raise urllib.error.URLError(ConnectionRefusedError(10061, "refused"))
        if self.fail == "timeout":
            raise socket.timeout("timed out")
        if self.fail == "model_missing":
            raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, io.BytesIO(b'{"error":"model \'x\' not found"}'))
        if self.fail == "empty":
            return _Resp({"message": {"role": "assistant", "content": "<think>hm</think>  "}})
        if req.full_url.endswith("/api/tags"):
            return _Resp({"models": [{"name": MODEL}]})
        if req.full_url.endswith("/api/version"):
            return _Resp({"version": "0.test"})
        if req.full_url.endswith("/api/ps"):
            return _Resp({"models": []})
        return _Resp({"message": {"role": "assistant", "content": self.answer}, "prompt_eval_count": 50,
                      "eval_count": 9, "eval_duration": 1e9, "load_duration": 2e8, "total_duration": 1.5e9})

    def chats(self):
        return [c for c in self.calls if c["url"].endswith("/api/chat")]


class PremiumSpy:
    def __init__(self):
        self.calls = 0

    def __call__(self, *a, **kw):
        self.calls += 1
        return "premium answer", "anthropic/claude"


# ---- a throwaway Jarvis -------------------------------------------------------------------

N = tempfile.mkdtemp(prefix="jarvis-localchat-")
W = tempfile.mkdtemp(prefix="jarvis-localchat-w-")
make_notes(N, ["Van insurance renewal is due on the 1st of October",
               "Diary: I felt low today after the argument with my brother",
               "wifi password: CorrectHorse9"])
real = {k: getattr(server, k) for k in ("NOTES_DIR", "GRAPH_DATA_PATH", "load_config")}
real_run = server.subprocess.run
real_urlopen = urllib.request.urlopen
real_opener = local_ai._OPENER
real_premium = premium.call
# /diag and the routine path read (and, when missing, create) the review/routine
# settings files beside server.py; keep them in the throwaway folder instead.
real_settings = {m: m.SETTINGS_PATH for m in (reviews, routines)}
reviews.SETTINGS_PATH = os.path.join(W, "review_settings.json")
routines.SETTINGS_PATH = os.path.join(W, "routines_settings.json")
server.NOTES_DIR, server.GRAPH_DATA_PATH = N, os.path.join(W, "viewer", "graph-data.js")
os.makedirs(os.path.join(W, "viewer"))
server.subprocess.run = lambda cmd, cwd=None, **kw: real_run(cmd, cwd=W, **kw)
server.rebuild_graph()
server.conversation_history.clear()
CONFIG = {"openrouter_api_key": KEY}
server.load_config = lambda: json.loads(json.dumps(CONFIG))

port = [0]
cloud = CloudSpy(real_urlopen, port)
ollama = FakeOllama()
prem = PremiumSpy()
urllib.request.urlopen = cloud
local_ai._OPENER = ollama
premium.call = prem
httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
port[0] = httpd.server_address[1]
threading.Thread(target=httpd.serve_forever, daemon=True).start()


def get(path):
    return json.loads(real_urlopen(f"http://127.0.0.1:{port[0]}{path}", timeout=10).read())


def post(path, payload):
    return json.loads(real_urlopen(urllib.request.Request(
        f"http://127.0.0.1:{port[0]}{path}", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST"), timeout=30).read())


def session_file():
    try:
        return open(brain._path(N), encoding="utf-8").read()
    except OSError:
        return ""


def reset_spies():
    cloud.calls.clear(); ollama.calls.clear(); ollama.fail = None; prem.calls = 0


try:
    post("/session/new", {})
    print("Test 1: picking the local model; the chip's data")
    d = get("/chat/mode")
    check("starts on cloud; memory retrieval on for a new local conversation",
          d["mode"] == "cloud" and d["include_memory"] is True)
    check("the local model offered is huihui_ai/qwen3.5-abliterated:9b, 4096 context",
          d["local_model"] == MODEL and d["num_ctx"] == 4096 and d["url"] == "http://127.0.0.1:11434")
    check("asking which AI is in use sends nothing anywhere", not cloud.calls and not ollama.calls)
    d = post("/chat/mode", {"mode": "local"})
    check("switch to local without a restart; it checks Ollama's health (no prompt, no model load)",
          d["ok"] and d["mode"] == "local" and d["local_status"] == "ok" and not ollama.chats()
          and all(c["body"] is None for c in ollama.calls))
    check("health check never touches the cloud", not cloud.calls)
    check("an unknown mode is refused", post("/chat/mode", {"mode": "elsewhere"})["ok"] is False
          and get("/chat/mode")["mode"] == "local")

    print("Test 2: local inference through the normal chat path")
    reset_spies()
    session_before = session_file()
    r1 = post("/chat", {"message": f"Hello there, my code word is {SECRET}", "mode": "local"})
    check("answered by the local model", r1.get("answer") == "Locally answered." and r1["provider"] == "local"
          and r1["model_used"] == "ollama/" + MODEL)
    c = ollama.chats()[-1]
    check("sent to http://127.0.0.1:11434/api/chat only", len(ollama.chats()) == 1
          and c["url"] == "http://127.0.0.1:11434/api/chat")
    b = c["body"]
    check("the selected model, thinking off, 4096 context, no streaming",
          b["model"] == MODEL and b["think"] is False and b["options"] == {"num_ctx": 4096} and b["stream"] is False)
    check("messages: Jarvis's brief, then the question",
          b["messages"][0]["role"] == "system" and "You are Jarvis" in b["messages"][0]["content"]
          and b["messages"][-1] == {"role": "user", "content": f"Hello there, my code word is {SECRET}"})
    check("the default timeout (120 s, allows a cold load) is used", c["timeout"] == 120)
    r2 = post("/chat", {"message": "What was my code word?", "mode": "local"})
    m2 = ollama.chats()[-1]["body"]["messages"]
    check("turn 2 carries the local conversation (user, assistant, then the new question)",
          [m["role"] for m in m2] == ["system", "user", "assistant", "user"] and SECRET in m2[1]["content"]
          and m2[2]["content"] == "Locally answered." and m2[3]["content"] == "What was my code word?")
    check("the session state the local model sees is the local one (it quotes this conversation)",
          "2 exchange" not in m2[0]["content"] and "1 exchange" in m2[0]["content"])
    check("a configured OpenRouter key caused no cloud request at all", not cloud.calls and prem.calls == 0)
    check("the cloud conversation and session.json hold nothing from it",
          server.conversation_history == [] and SECRET not in session_file() and session_file() == session_before)
    check("memory on by default, yet only what matches: no unrelated note in the brief",
          "RELEVANT MEMORY" in m2[0]["content"] and "insurance" not in json.dumps(m2).lower())

    print("Test 3: no OpenRouter key at all")
    reset_spies()
    for cfg in ({}, {"openrouter_api_key": server.PLACEHOLDER_KEY}, {"openrouter_api_key": ""}):
        CONFIG.clear(); CONFIG.update(cfg)
        r = post("/chat", {"message": "Are you there?", "mode": "local"})
        check(f"local chat answers with config {list(cfg) or '{}'}", r.get("answer") == "Locally answered."
              and not r.get("error"))
    server.load_config = lambda: (_ for _ in ()).throw(FileNotFoundError("config.json"))
    r = post("/chat", {"message": "And without a config.json?", "mode": "local"})
    check("even with no config.json", r.get("answer") == "Locally answered.")
    server.load_config = lambda: json.loads(json.dumps(CONFIG))
    CONFIG.clear(); CONFIG.update({"openrouter_api_key": KEY})
    check("still no cloud request", not cloud.calls)

    print("Test 4: failures stay local -- no cloud fallback, ever")
    for kind in ("unreachable", "timeout", "model_missing", "empty"):
        reset_spies()
        ollama.fail = kind
        r = post("/chat", {"message": f"Will this fail ({kind})?", "mode": "local"})
        check(f"{kind}: an error is shown, nothing answered in its place",
              r.get("answer") == "" and r.get("local_error") == kind and "Still in local mode" in r["error"]
              and "nothing was sent to a cloud model" in r["error"])
        check(f"{kind}: no cloud request, no premium call, still in local mode",
              not cloud.calls and prem.calls == 0 and get("/chat/mode")["mode"] == "local")
    check("a failed turn isn't kept in the local conversation", local_chat.turns() == 6)
    reset_spies()
    CONFIG["local_ai"] = {"enabled": False}
    r = post("/chat", {"message": "Switched off?", "mode": "local"})
    check("local_ai switched off in config.json: an error, not the cloud", r.get("local_error") == "off" and not cloud.calls)
    CONFIG["local_ai"] = {"url": "http://192.168.1.50:11434"}
    r = post("/chat", {"message": "Elsewhere?", "mode": "local"})
    check("a non-local Ollama address is refused, not tried", r.get("local_error") == "misconfigured"
          and not ollama.calls and not cloud.calls)
    CONFIG["local_ai"] = {"num_ctx": 8192}
    post("/chat", {"message": "Bigger context?", "mode": "local"})
    check("num_ctx 8192 from config.json is used", ollama.chats()[-1]["body"]["options"] == {"num_ctx": 8192})
    del CONFIG["local_ai"]

    print("Test 5: the guard in the execution path itself")
    reset_spies()
    with local_chat.private():
        for name, fn in (("call_brain", lambda: server.call_brain(CONFIG, [{"role": "user", "content": SECRET}])),
                         ("tool_brain", lambda: server.tool_brain(CONFIG, [{"role": "user", "content": SECRET}])),
                         ("the brain chain", lambda: server._call_brain_chain(CONFIG, [{"role": "user", "content": SECRET}])),
                         ("OpenRouter", lambda: server._call_openrouter_once(KEY, "x/y", [{"role": "user", "content": SECRET}]))):
            try:
                fn()
                blocked = False
            except local_chat.CloudBlocked:
                blocked = True
            check(f"{name} raises CloudBlocked during a local request", blocked)
    check("...before any request was made", not cloud.calls and prem.calls == 0)
    check("CloudBlocked is not a RuntimeError (no 'try the next model' handler swallows it)",
          not issubclass(local_chat.CloudBlocked, (RuntimeError, OSError, ValueError)))
    check("outside a local request the guard is off", not local_chat.in_private())
    orig_reply = local_chat.reply
    local_chat.reply = lambda *a, **k: server.call_brain(CONFIG, [{"role": "user", "content": SECRET}])
    r = post("/chat", {"message": "A buggy path that tries the cloud", "mode": "local"})
    local_chat.reply = orig_reply
    check("a (simulated) bug that reaches for the cloud mid-chat is refused and reported",
          r.get("local_error") == "cloud_blocked" and not cloud.calls)

    print("Test 6: the page and the server: local wins")
    reset_spies()
    local_chat.set_mode("cloud")                     # e.g. the server restarted; the page still says local
    r = post("/chat", {"message": "Still private after a restart?", "mode": "local"})
    check("the page says local -> local, even though the server says cloud", r.get("provider") == "local" and not cloud.calls)
    local_chat.set_mode("local")
    r = post("/chat", {"message": "A second tab still on cloud?", "mode": "cloud"})
    check("the server says local -> local, even though a page says cloud", r.get("provider") == "local" and not cloud.calls)
    r = post("/chat", {"message": "An old page that sends no mode"})
    check("no mode given -> the server's local", r.get("provider") == "local" and not cloud.calls)

    print("Test 7: other chat-driven routes in local mode")
    reset_spies()
    r = post("/see", {"message": "what's on my screen?", "image_base64": "aGVsbG8=", "mode": "local"})
    check("/see (screen question) refused in local mode, nothing sent", "Local mode is on" in r["error"] and not cloud.calls)
    r = post("/organise", {"text": "file the last three notes as something clever please", "mode": "local",
                           "history": [{"who": "user", "text": SECRET}]})
    check("/organise: no AI fallback in local mode", not cloud.calls and prem.calls == 0)
    r = post("/actions", {"request": "link the van notes", "mode": "local", "history": []})
    check("/actions: refused in local mode", r["ok"] is False and r.get("mode") == "local" and not cloud.calls)
    r = post("/ask", {"question": "where did you get that?", "mode": "local"})
    check("provenance in local mode reads the local conversation", r["intent"] == "provenance" and not cloud.calls)

    print("Test 8: memory -- off unless ticked, then only the matching notes")
    reset_spies()
    post("/chat/mode", {"include_memory": True})
    check("ticking 'use my notes' keeps local mode", get("/chat/mode") == dict(get("/chat/mode"), mode="local", include_memory=True))
    post("/chat", {"message": "When is the van insurance renewal due?", "mode": "local"})
    sysm = ollama.chats()[-1]["body"]["messages"][0]["content"]
    check("the matching note is in the brief", "RELEVANT MEMORY" in sysm and "insurance renewal" in sysm.lower())
    check("the unrelated diary entry is not (never the whole folder)", "argument with my brother" not in sysm)
    post("/chat", {"message": "what's my wifi password?", "mode": "local"})
    check("passwords are hidden from the local model too", "CorrectHorse9" not in json.dumps(ollama.chats()[-1]["body"]))
    post("/chat/mode", {"include_memory": False})
    post("/chat", {"message": "When is the van insurance renewal due?", "mode": "local"})
    check("unticked: no notes again", "insurance renewal is due" not in json.dumps(ollama.chats()[-1]["body"]).lower())
    check("still no cloud request", not cloud.calls)

    print("Test 9: switching to cloud carries nothing over")
    reset_spies()
    local_turns = local_chat.turns()
    d = post("/chat/mode", {"mode": "cloud"})
    check("back on cloud; told how many local exchanges stay private", d["mode"] == "cloud" and d["local_turns"] == local_turns
          and "stays private" in d["spoken"])
    r = post("/chat", {"message": "What was my code word?", "mode": "cloud"})
    chats = [c for c in cloud.calls if c["url"] == server.OPENROUTER_ENDPOINT]
    check("cloud routing works as before (OpenRouter answered)", r.get("answer") == "Cloud answer." and chats
          and not ollama.chats())
    check("the cloud request held nothing from the local conversation",
          all(SECRET not in c["body"] and "Locally answered" not in c["body"] for c in chats))
    r = post("/chat/carry-over", {})
    check("carry-over without confirmation moves nothing", r["ok"] is False and SECRET not in json.dumps(server.conversation_history))
    r = post("/chat/carry-over", {"confirmed": "yes"})
    check("...nor with a truthy-but-not-true flag", r["ok"] is False)
    r = post("/organise", {"text": "file that as something clever please", "mode": "cloud",
                           "history": [{"who": "user", "text": f"Hello there, my code word is {SECRET}"},
                                       {"who": "user", "text": "file that"}]})
    check("a page's history sent to a cloud route has the local lines stripped",
          all(SECRET not in c["body"] for c in cloud.calls))
    reset_spies()
    r = post("/chat/carry-over", {"confirmed": True})
    check("with explicit confirmation it is moved", r["ok"] is True and r["moved_turns"] >= 1)
    post("/chat", {"message": "And now?", "mode": "cloud"})
    chats = [c for c in cloud.calls if c["url"] == server.OPENROUTER_ENDPOINT]
    check("...and only then does the cloud model see it", chats and any("Locally answered" in c["body"] for c in chats))

    print("Test 10: a new conversation; the rest of Jarvis")
    post("/session/new", {})
    check("'new conversation' clears the local one too", local_chat.turns() == 0 and server.conversation_history == [])
    reset_spies()
    CONFIG.clear(); CONFIG.update({"openrouter_api_key": server.PLACEHOLDER_KEY})
    r = post("/chat", {"message": "hello", "mode": "cloud"})
    check("cloud mode without a key still says so, as before", "No API key configured" in r.get("error", ""))
    CONFIG.clear(); CONFIG.update({"openrouter_api_key": KEY})
    diag = get("/diag")["local_ai"]
    check("/diag shows the chat mode", diag["chat"]["mode"] == "cloud")
    check("notes untouched by local chat (memory store unchanged)", len(os.listdir(os.path.join(N, "captures"))) == 3)

    print("Test 11: the brief fits the context window")
    st = brain.new_state()
    hist = [{"role": "user" if i % 2 == 0 else "assistant", "content": "word " * 150} for i in range(12)]
    msgs, info = local_chat.build_messages("latest question", st, hist, "x" * 20000, True, 4096)
    check("4096: older turns dropped and notes cut so it fits",
          info["estimated_tokens"] <= 4096 - local_chat.REPLY_RESERVE and info["dropped_turns"] > 0
          and msgs[-1]["content"] == "latest question")
    check("big notes don't push out the whole conversation", len(msgs) > 2 and info["memory_cut"])
    msgs8, info8 = local_chat.build_messages("latest question", st, hist, "x" * 20000, True, 8192)
    check("8192 keeps more", len(msgs8) >= len(msgs) and info8["estimated_tokens"] <= 8192 - local_chat.REPLY_RESERVE)

    # ---- the pre-commit audit (2026-10-18) -------------------------------------------------
    print("Test 13: two tabs at once, different modes")
    reset_spies()
    post("/session/new", {})
    local_chat.set_mode("cloud")
    TAB_A = "TAB-A-PRIVATE-4417"
    results = {"a": [], "b": []}

    def tab(name, mode, text, n=4):
        for i in range(n):
            results[name].append(post("/chat", {"message": f"{text} {i}", "mode": mode}))
    ts = [threading.Thread(target=tab, args=("a", "local", TAB_A)), threading.Thread(target=tab, args=("b", "cloud", "tab b asks"))]
    [t.start() for t in ts]; [t.join(60) for t in ts]
    check("tab A (local) got only local answers", len(results["a"]) == 4 and all(r.get("provider") == "local" for r in results["a"]))
    check("tab B (cloud) got cloud answers at the same time", len(results["b"]) == 4
          and all(r.get("answer") == "Cloud answer." for r in results["b"]))
    check("no cloud request ever held tab A's words", cloud.calls and all(TAB_A not in c["body"] for c in cloud.calls))
    check("...nor did the cloud conversation", TAB_A not in json.dumps(server.conversation_history))
    check("tab A's turns are all in the local conversation", local_chat.turns() == 4)
    reset_spies()
    post("/chat/mode", {"mode": "local"})                 # tab A picks Local in its selector
    r = post("/chat", {"message": "tab b, still showing cloud", "mode": "cloud"})
    check("then tab B (still showing cloud) is answered locally, and told so (page catches up)",
          r.get("provider") == "local" and r.get("mode") == "local" and not cloud.calls)
    post("/chat/mode", {"mode": "cloud"})                 # tab B picks Cloud
    r = post("/chat", {"message": f"{TAB_A} again", "mode": "local"})
    check("tab A (still showing local) stays local after tab B picks cloud", r.get("provider") == "local" and not cloud.calls)
    check("the mode is one per Jarvis (server-wide), as documented", get("/chat/mode")["mode"] == "cloud")

    print("Test 14: the guard and threads; a local turn touches nothing else")
    reset_spies()
    seen_threads = []
    real_start = threading.Thread.start

    def counting_start(self, *a, **k):
        seen_threads.append(self.name)
        return real_start(self, *a, **k)
    threading.Thread.start = counting_start
    try:
        local_chat.set_mode("local")
        with local_chat.private():
            out = server.chat_local(f"{TAB_A} in a direct call")
    finally:
        threading.Thread.start = real_start
    check("a local turn starts no thread (nothing can escape the guard that way)", out.get("provider") == "local" and seen_threads == [])
    leaked = []
    with local_chat.private():
        t = threading.Thread(target=lambda: leaked.append(local_chat.in_private()))
        t.start(); t.join()
    check("the guard is per thread: other threads (e.g. the upkeep loop) aren't marked", leaked == [False])

    def files(root):
        out = {}
        for d, _dirs, fs in os.walk(root):
            for f in fs:
                p = os.path.join(d, f)
                out[p] = os.path.getmtime(p)
        return out
    before = files(N)
    buf = io.StringIO()
    import contextlib
    with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
        post("/chat", {"message": f"{TAB_A} logged?", "mode": "local"})
    private_store = lambda fs: {p: t for p, t in fs.items() if os.path.basename(p).split("-")[0] != "local_memory.sqlite"}
    after = files(N)
    check("a local turn writes only the private local store, nothing else in the notes folder "
          "(no session.json, activity, records)", private_store(after) == private_store(before)
          and any(os.path.basename(p) == "local_memory.sqlite" for p in after))
    check("and nothing of it is printed to the log", TAB_A not in buf.getvalue() and "/chat" in buf.getvalue())

    reset_spies()
    server.routines.run("auto_sort", manual=True, notes_dir=N, call_brain=server.tool_brain,
                        load_config=server.load_config, placeholder=server.PLACEHOLDER_KEY)
    check("the cloud auto-sort (a background job) never sees the local conversation",
          all(TAB_A not in c["body"] for c in cloud.calls))

    print("Test 15: saving a note from a local chat needs the user's OK")
    reset_spies()
    caps = lambda: sorted(os.listdir(os.path.join(N, "captures")))
    n0 = caps()
    r = post("/remember", {"message": f"remember that {TAB_A} kites", "source": "typed", "mode": "phrase", "ai_mode": "local"})
    check("refused without the OK, and nothing saved", r["ok"] is False and r.get("needs_ok") is True and caps() == n0)
    r = post("/remember", {"message": f"remember that {TAB_A} kites", "source": "spoken", "mode": "save-previous",
                           "ai_mode": "local", "notes_cloud_ok": "yes"})
    check("...a truthy-but-not-true OK doesn't count", r["ok"] is False and caps() == n0)
    r = post("/remember", {"message": f"remember that {TAB_A} kites", "source": "typed", "mode": "phrase",
                           "ai_mode": "local", "notes_cloud_ok": True})
    check("saved with the OK", r["ok"] is True and len(caps()) == len(n0) + 1)
    r = post("/remember", {"message": "quick capture hotkey note", "source": "typed", "mode": "paste"})
    check("the quick-capture hotkey / clipboard saves (no chat page) are unchanged in local mode",
          local_chat.mode() == "local" and r["ok"] is True)
    r = post("/remember", {"message": "remember that a cloud-page thought", "source": "typed", "mode": "phrase", "ai_mode": "cloud"})
    check("a save from a page in cloud mode is unchanged", r["ok"] is True)
    n1 = caps()
    r = post("/organise", {"text": "link that with the van insurance note", "previous_text": f"{TAB_A} brand new kite idea",
                           "mode": "local", "history": []})
    check("/organise filing the last local message also needs the OK (nothing saved without it)",
          caps() == n1 and r.get("needs_ok") is True)
    r = post("/organise", {"text": "link that with the van insurance note", "previous_text": f"{TAB_A} brand new kite idea",
                           "mode": "local", "notes_cloud_ok": True, "history": []})
    check("...and with the OK it files it as before", len(caps()) == len(n1) + 1 and not r.get("needs_ok"))
    real_handle = server.organise.handle
    server.organise.handle = lambda *a, **k: server.call_brain(CONFIG, [{"role": "user", "content": TAB_A}])
    try:
        r = post("/organise", {"text": "link these two", "mode": "local", "history": []})
    finally:
        server.organise.handle = real_handle
    check("/organise in local mode runs under the guard (a cloud call in it is refused and reported)",
          "Refused" in (r.get("spoken") or "") and not cloud.calls)

    print("Test 16: a restart keeps the local conversation, privately, and says so")
    reset_spies()
    post("/chat", {"message": f"{TAB_A} before the restart", "mode": "local"})
    local_chat.STATE = local_chat._State()                # what a restart leaves: cloud, nothing in memory
    r = post("/chat", {"message": "after the restart", "mode": "local"})
    msgs = ollama.chats()[-1]["body"]["messages"]
    check("the page still says local -> still local after the restart", r.get("provider") == "local" and not cloud.calls)
    check("the local conversation carries on (its last turn is back in the brief)",
          any(m["role"] == "user" and TAB_A in m["content"] for m in msgs[1:-1]))
    check("and it was never in session.json or the cloud conversation", TAB_A not in session_file()
          and TAB_A not in json.dumps(server.conversation_history))
    d = post("/chat/mode", {"mode": "local"})
    check("picking Local says it's saved privately (no longer 'forgotten on restart')",
          "saved privately on this PC" in d["spoken"] and "forgotten" not in d["spoken"])

    print("Test 17: a confirmed carry-over survives a brand-new cloud conversation")
    post("/session/new", {})
    post("/chat", {"message": f"{TAB_A} only said locally", "mode": "local"})
    post("/chat/mode", {"mode": "cloud"})
    reset_spies()
    r = post("/chat/carry-over", {"confirmed": True})
    post("/chat", {"message": "first cloud message", "mode": "cloud"})
    body = [c["body"] for c in cloud.calls if c["url"] == server.OPENROUTER_ENDPOINT]
    check("the first cloud turn of a new conversation sees what you agreed to bring", r["ok"] and body and TAB_A in body[0])
    reset_spies()
    post("/session/new", {})
    post("/chat", {"message": "a later, fresh cloud conversation", "mode": "cloud"})
    body = [c["body"] for c in cloud.calls if c["url"] == server.OPENROUTER_ENDPOINT]
    check("...and only that once: a later new conversation starts clean", body and TAB_A not in body[0])
finally:
    httpd.shutdown()
    urllib.request.urlopen = real_urlopen
    local_ai._OPENER = real_opener
    premium.call = real_premium
    server.subprocess.run = real_run
    for k, v in real.items():
        setattr(server, k, v)
    for m, v in real_settings.items():
        m.SETTINGS_PATH = v
    local_chat.set_mode("cloud", include_memory=False)
    local_chat.reset()
    shutil.rmtree(N, ignore_errors=True)
    shutil.rmtree(W, ignore_errors=True)

print("Test 12: real smoke test -- the Ollama on this PC, through the chat path")
h = local_ai.health(local_chat.effective_config({}))
if h["status"] != "ok":
    print(f"  [SKIP] Ollama not ready here ({h['status']}): {h.get('message')}")
else:
    S = tempfile.mkdtemp(prefix="jarvis-localchat-smoke-")
    saved = server.NOTES_DIR, server.load_config, urllib.request.urlopen
    spy_calls = []

    def no_cloud(req, *a, **kw):
        spy_calls.append(getattr(req, "full_url", str(req)))
        raise urllib.error.URLError("blocked by the test")
    try:
        server.NOTES_DIR = S
        server.load_config = lambda: {"openrouter_api_key": KEY}   # a key present, to prove it isn't used
        urllib.request.urlopen = no_cloud
        local_chat.set_mode("local")
        with local_chat.private():
            out = server.chat_local("Reply with exactly the word: ready")
        print(f"  (reply: {out.get('answer') or out.get('error')!r}; {out.get('local')})")
        check("the real local model answered through chat_local", bool(out.get("answer")) and out["provider"] == "local"
              and out["model_used"] == "ollama/" + MODEL)
        check("thinking off: a short reply", (out["local"].get("reply_tokens") or 0) < 400)
        check("no request left this computer", spy_calls == [])
    finally:
        server.NOTES_DIR, server.load_config, urllib.request.urlopen = saved
        local_chat.set_mode("cloud")
        local_chat.reset()
        shutil.rmtree(S, ignore_errors=True)

print(f"\n{PASS} passed, {FAIL} failed")
raise SystemExit(1 if FAIL else 0)
