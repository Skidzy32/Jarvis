"""
Local AI the Ollama client (local_ai.py) -- settings, the local-only
address rule, health, one chat reply, errors, and the /diag section. Runs
against a stand-in Ollama on a random 127.0.0.1 port; the real Ollama, your
config.json and your notes are never touched. Run: python3 test_local_ai.py
"""
import json, os, re, socket, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import local_ai

PASS = FAIL = 0


def check(label, ok):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if ok else (PASS, FAIL + 1)
    print(f"  [{'OK' if ok else 'FAIL'}]{'   ' if ok else ' '}{label}")


MODEL = "huihui_ai/qwen3.5-abliterated:9b"


class Mock:
    """A stand-in Ollama: what it answers, and every request it was sent."""
    def __init__(self):
        self.reset()

    def reset(self):
        self.requests = []
        self.installed = [MODEL]
        self.loaded = []
        self.chat_status = 200
        self.chat_reply = None          # None -> a normal reply
        self.chat_delay = 0
        self.raw = None                 # bytes sent as-is for /api/chat
        self.redirect = False


M = Mock()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj=None, raw=None, headers=()):
        data = raw if raw is not None else json.dumps(obj).encode()
        self.send_response(code)
        for k, v in headers:
            self.send_header(k, v)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        M.requests.append(("GET", self.path, None))
        if M.redirect:
            return self._send(302, {}, headers=[("Location", "http://example.com/api/tags")])
        if self.path == "/api/version":
            return self._send(200, {"version": "0.40.6"})
        if self.path == "/api/tags":
            return self._send(200, {"models": [{"name": n, "size": 6590000000} for n in M.installed]})
        if self.path == "/api/ps":
            return self._send(200, {"models": [{"name": n, "size_vram": 5760000000} for n in M.loaded]})
        self._send(404, {"error": "404 page not found"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        M.requests.append(("POST", self.path, body))
        if self.path != "/api/chat":
            return self._send(404, {"error": "404 page not found"})
        if M.chat_delay:
            time.sleep(M.chat_delay)
        if M.raw is not None:
            return self._send(200, raw=M.raw)
        if body.get("model") not in M.installed:
            return self._send(404, {"error": f"model '{body.get('model')}' not found"})
        if M.chat_status != 200:
            return self._send(M.chat_status, {"error": "something broke"})
        content = M.chat_reply if M.chat_reply is not None else "Very good, sir."
        self._send(200, {"model": body["model"], "message": {"role": "assistant", "content": content},
                         "done": True, "prompt_eval_count": 42, "eval_count": 86,
                         "eval_duration": 1_150_000_000, "load_duration": 5_110_000_000,
                         "total_duration": 6_360_000_000})


srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
srv.handle_error = lambda request, address: None     # the timeout test hangs up on purpose
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{srv.server_address[1]}"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def cfg(**over):
    block = {"enabled": True, "url": URL, "model": MODEL}
    block.update(over)
    return {"local_ai": block}


MSGS = [{"role": "system", "content": "BRIEF"}, {"role": "user", "content": "PRIVATE-QUESTION-7731"}]

print("Test 1: off by default; settings are checked")
s = local_ai.settings({})
check("no settings -> off, nothing named", s["enabled"] is False and s["model"] == "")
check("defaults: 127.0.0.1:11434, 4096 context, thinking off",
      s["url"] == "http://127.0.0.1:11434" and s["num_ctx"] == 4096 and s["think"] is False)
for v in ("true", 1, "yes", None):
    check(f"enabled only for a literal true (not {v!r})", local_ai.settings({"local_ai": {"enabled": v}})["enabled"] is False)
check("a non-dict local_ai block is ignored", local_ai.settings({"local_ai": "on"})["enabled"] is False)
check("num_ctx is kept within 2048-32768", local_ai.settings(cfg(num_ctx=999999))["num_ctx"] == 32768
      and local_ai.settings(cfg(num_ctx=10))["num_ctx"] == 2048 and local_ai.settings(cfg(num_ctx="big"))["num_ctx"] == 4096)
check("thinking only for a literal true", local_ai.settings(cfg(think="true"))["think"] is False
      and local_ai.settings(cfg(think=True))["think"] is True)
check("an odd keep_alive falls back to 5m", local_ai.settings(cfg(keep_alive="forever"))["keep_alive"] == "5m"
      and local_ai.settings(cfg(keep_alive="30m"))["keep_alive"] == "30m")
check("timeout kept within 5-600 s", local_ai.settings(cfg(timeout_s=1))["timeout_s"] == 5)
check("a model name with spaces is a problem", local_ai.settings(cfg(model="my model"))["problems"] != [])
check("no model named is a problem", local_ai.settings(cfg(model=""))["problems"] != [])
check("good settings have no problems", local_ai.settings(cfg())["problems"] == [])

print("Test 2: the address must be on this computer")
for good, norm in (("http://127.0.0.1:11434", "http://127.0.0.1:11434"), ("http://localhost:11434/", "http://localhost:11434"),
                   ("http://[::1]:11434", "http://[::1]:11434"), ("http://127.0.0.1", "http://127.0.0.1")):
    u, p = local_ai.check_url(good)
    check(f"accepted: {good}", p is None and u == norm)
for bad in ("http://192.168.1.20:11434", "https://127.0.0.1:11434", "http://example.com:11434",
            "http://127.0.0.1.example.com:11434", "http://localhost.example.com", "http://user:pw@127.0.0.1:11434",
            "http://127.0.0.1:11434/api", "ftp://127.0.0.1", "http://0.0.0.0:11434", "http://127.0.0.1:99999", ""):
    check(f"refused: {bad!r}", local_ai.check_url(bad)[1] is not None)
M.reset()
h = local_ai.health(cfg(url="http://10.0.0.5:11434"))
check("a remote address is reported, not tried", h["status"] == "misconfigured" and M.requests == [])

print("Test 3: health")
M.reset()
h = local_ai.health({})
check("off -> 'off', and no request is made", h["status"] == "off" and M.requests == [])
h = local_ai.health(cfg())
check("running, model installed -> ok", h["status"] == "ok" and h["version"] == "0.40.6" and h["model_present"] is True)
check("not loaded yet -> loaded false", h["loaded"] is False and h["vram_gb"] is None)
M.loaded = [MODEL]
h = local_ai.health(cfg())
check("loaded -> loaded true, with its VRAM", h["loaded"] is True and h["vram_gb"] == 5.76)
M.installed = ["llama3:latest"]
h = local_ai.health(cfg())
check("model not installed -> model_missing", h["status"] == "model_missing" and h["model_present"] is False)
M.installed = ["llama3:latest"]
check("a name without a tag matches ':latest'", local_ai.health(cfg(model="llama3"))["status"] == "ok")
check("but not a different tag", local_ai.health(cfg(model="llama3:8b"))["status"] == "model_missing")
h = local_ai.health(cfg(url=f"http://127.0.0.1:{free_port()}"))
check("nothing listening -> unreachable, with a plain message", h["status"] == "unreachable" and "Ollama" in h["message"])
M.reset()
local_ai.health(cfg())
check("health never sends a prompt or loads a model", all(r[0] == "GET" for r in M.requests)
      and {r[1] for r in M.requests} <= {"/api/version", "/api/tags", "/api/ps"})

print("Test 4: one chat reply")
M.reset()
ans, used = local_ai.chat(cfg(), MSGS)
body = M.requests[-1][2]
check("the reply is returned, named ollama/<model>", ans == "Very good, sir." and used == "ollama/" + MODEL)
check("one request, to /api/chat", [r[1] for r in M.requests] == ["/api/chat"])
check("not streamed, thinking off, the context size and keep_alive sent",
      body["stream"] is False and body["think"] is False and body["options"] == {"num_ctx": 4096}
      and body["keep_alive"] == "5m" and body["model"] == MODEL)
check("the brief and the question arrive unchanged", body["messages"] == MSGS)
check("no 'format' unless asked", "format" not in body)
local_ai.chat(cfg(), MSGS, think=True, fmt="json")
body = M.requests[-1][2]
check("thinking and JSON format can be asked for per call", body["think"] is True and body["format"] == "json")
local_ai.chat(cfg(think=True, num_ctx=8192), MSGS)
body = M.requests[-1][2]
check("config's think/num_ctx are used", body["think"] is True and body["options"]["num_ctx"] == 8192)
d = local_ai.chat_detail(cfg(), MSGS)
check("timings come back", d["prompt_tokens"] == 42 and d["reply_tokens"] == 86 and d["tokens_per_s"] == 74.8
      and d["load_s"] == 5.11 and d["total_s"] == 6.36)
M.chat_reply = "<think>Let me ponder at length.</think>\n\nIndeed, sir."
check("left-over <think> text is removed", local_ai.chat(cfg(), MSGS)[0] == "Indeed, sir.")
M.chat_reply = None
pic = [{"role": "user", "content": [{"type": "text", "text": "What is this?"},
                                    {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64,QUJD"}}]}]
local_ai.chat(cfg(), pic)
body = M.requests[-1][2]
check("a picture goes as Ollama's images list", body["messages"] == [{"role": "user", "content": "What is this?", "images": ["QUJD"]}])
M.reset()
try:
    local_ai.chat(cfg(), [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "https://example.com/a.jpg"}}]}])
    ok = False
except local_ai.LocalAIError as e:
    ok = e.kind == "bad_request"
check("a picture link is refused, not fetched, and nothing is sent", ok and M.requests == [])

print("Test 5: failures are honest, and never carry the conversation")


def err(fn):
    try:
        fn()
    except local_ai.LocalAIError as e:
        return e
    return None


M.reset()
e = err(lambda: local_ai.chat({}, MSGS))
check("off -> 'off', no request", e and e.kind == "off" and M.requests == [])
e = err(lambda: local_ai.chat(cfg(model=""), MSGS))
check("misconfigured -> says what's wrong, no request", e and e.kind == "misconfigured" and "model" in str(e) and M.requests == [])
M.installed = []
e = err(lambda: local_ai.chat(cfg(), MSGS))
check("model not installed -> model_missing", e and e.kind == "model_missing")
check("and it never tries to download it", not any(r[1] in ("/api/pull", "/api/create", "/api/copy") for r in M.requests))
M.reset(); M.chat_status = 500
e = err(lambda: local_ai.chat(cfg(), MSGS))
check("HTTP 500 -> http_error", e and e.kind == "http_error" and "500" in str(e))
M.reset(); M.raw = b"not json at all"
check("unreadable reply -> bad_reply", (err(lambda: local_ai.chat(cfg(), MSGS)) or local_ai.LocalAIError("", "")).kind == "bad_reply")
M.reset(); M.raw = json.dumps({"done": True}).encode()
check("no message in the reply -> bad_reply", err(lambda: local_ai.chat(cfg(), MSGS)).kind == "bad_reply")
M.reset(); M.chat_reply = "  <think>only thinking</think>  "
check("an empty answer -> empty", err(lambda: local_ai.chat(cfg(), MSGS)).kind == "empty")
M.reset(); M.chat_delay = 1.5
e = err(lambda: local_ai.chat(cfg(), MSGS, timeout=0.5))
check("too slow -> timeout", e and e.kind == "timeout")
M.chat_delay = 0
e = err(lambda: local_ai.chat(cfg(url=f"http://127.0.0.1:{free_port()}"), MSGS))
check("nothing listening -> unreachable", e and e.kind == "unreachable")
check("it's a RuntimeError, like every other 'no model answered'", isinstance(e, RuntimeError))
msgs = []
for setup in (lambda: setattr(M, "chat_status", 500), lambda: setattr(M, "raw", b"{bad"), lambda: setattr(M, "installed", [])):
    M.reset(); setup()
    msgs.append(str(err(lambda: local_ai.chat(cfg(), MSGS))))
check("no error message contains the question or the brief", all("PRIVATE-QUESTION-7731" not in m and "BRIEF" not in m for m in msgs))

print("Test 6: requests can't be carried anywhere else")
M.reset(); M.redirect = True
h = local_ai.health(cfg())
check("a redirect is not followed", h["status"] != "ok" and all(r[1].startswith("/api/") for r in M.requests))
M.reset()
saved = {k: os.environ.get(k) for k in ("HTTP_PROXY", "http_proxy", "NO_PROXY", "no_proxy")}
os.environ["HTTP_PROXY"] = os.environ["http_proxy"] = f"http://127.0.0.1:{free_port()}"
os.environ.pop("NO_PROXY", None); os.environ.pop("no_proxy", None)
try:
    h = local_ai.health(cfg())
    ans = local_ai.chat(cfg(), MSGS)[0]
finally:
    for k, v in saved.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v
check("a PC-wide proxy setting is ignored", h["status"] == "ok" and ans == "Very good, sir.")
src = open(local_ai.__file__, encoding="utf-8").read()
check("the module never names a model-changing endpoint",
      not re.search(r"/api/(pull|push|create|copy|delete|blobs)", src))

print("Test 7: /diag")
M.reset()
d = local_ai.diag(cfg(num_ctx=4096))
check("diag carries health and the settings in use", d["status"] == "ok" and d["num_ctx"] == 4096 and d["think"] is False
      and d["keep_alive"] == "5m" and d["model"] == MODEL)
check("diag holds no prompt or reply fields", not {"answer", "messages", "prompt"} & set(d))
import server  # noqa: E402  (the real server module; its load_config is replaced, config.json is never read)
real_load = server.load_config
try:
    server.load_config = lambda: cfg()
    sd = server.local_ai_diag()
    check("server's /diag section reports the local AI", sd["status"] == "ok" and sd["url"] == URL)
    server.load_config = lambda: {}
    M.reset()
    check("switched off -> /diag makes no request", server.local_ai_diag()["status"] == "off" and M.requests == [])
    def broken():
        raise ValueError("bad json")
    server.load_config = broken
    check("an unreadable config.json still gives an answer", server.local_ai_diag()["status"] == "off")
finally:
    server.load_config = real_load
check("/diag includes the section", "local_ai" in server.diag_report.__code__.co_names
      or "local_ai_diag" in server.diag_report.__code__.co_names)

srv.shutdown()
print(f"\n{PASS} passed, {FAIL} failed")
