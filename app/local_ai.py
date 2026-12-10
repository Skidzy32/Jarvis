"""
local_ai.py -- Local AI, a client for a model running on THIS
computer through Ollama (http://127.0.0.1:11434).

is the client, its settings and its health check.
(local_chat.py) routes the chat to it when you pick Local in the chat; sorting,
reviews and every other model call still go exactly where they went before
(call_brain in server.py).

  Settings   a "local_ai" block in config.json, hand-edit-only (the same
             convention as "double_check"), OFF unless "enabled" is a literal
             true:
                "local_ai": {"enabled": true,
                             "model": "huihui_ai/qwen3.5-abliterated:9b",
                             "url": "http://127.0.0.1:11434",   (default)
                             "num_ctx": 4096,                   (default; 2048-32768, e.g. 8192)
                             "think": false,                    (default)
                             "keep_alive": "5m",                (Ollama's own form)
                             "timeout_s": 120,                  (5-600)
                             "temperature": 0.7, "top_p": 0.8,  (optional sampling; unset = the
                             "top_k": 20, "presence_penalty": 1.5,  model's own defaults)
                             "repeat_penalty": 1.0}
  Local only "url" must be plain http on 127.0.0.1, localhost or [::1]. Any
             other address is refused, not tried: this client is the private
             path, so it must never quietly become a network one. Requests
             also ignore any proxy settings on the PC and never follow a
             redirect, so they can't be sent anywhere else either.
  Read only  it only ever asks Ollama for its version, its model list, what is
             loaded, and a chat reply. It never pulls, copies, creates or
             deletes a model, and never changes Ollama's settings.
  Thinking   off unless asked for. Qwen 3.5-style models think by default; on
             this PC that turned an 86-token reply (~6 s) into ~3,200 tokens
             (~44 s). Any <think>...</think> text a model leaves in its answer
             is removed.
  Errors     LocalAIError (a RuntimeError, like every other "no model
             answered" error) with a .kind and a plain sentence. The message
             never contains the prompt or the reply.

Standard library only.
"""

import json
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULTS = {"enabled": False, "url": "http://127.0.0.1:11434", "model": "", "num_ctx": 4096,
            "think": False, "keep_alive": "5m", "timeout_s": 120}
NUM_CTX_RANGE = (2048, 32768)
# 2026-10-19 (conversation audit): optional sampling settings, passed to Ollama only when set
SAMPLING_RANGES = {"temperature": (0.0, 2.0), "top_p": (0.0, 1.0), "top_k": (1, 200),
                   "presence_penalty": (0.0, 2.0), "repeat_penalty": (0.5, 2.0)}
TIMEOUT_RANGE = (5, 600)
HEALTH_TIMEOUT_S = 3
LOCAL_HOSTS = ("127.0.0.1", "localhost", "::1")
MODEL_PREFIX = "ollama/"               # how a local reply's model is named elsewhere in Jarvis
KEEP_ALIVE_RE = re.compile(r"^-?\d+(?:\.\d+)?(?:ms|s|m|h)?$")
THINK_RE = re.compile(r"^\s*<think>.*?</think>\s*", re.S | re.I)

STATUS_TEXT = {
    "off": "The local AI is switched off.",
    "misconfigured": "The local AI settings in config.json need fixing.",
    "unreachable": "Ollama isn't answering on this computer. Is it running?",
    "model_missing": "Ollama is running, but the model named in config.json isn't installed in it.",
    "ok": "The local AI is ready.",
}


class LocalAIError(RuntimeError):
    """kind: off / misconfigured / unreachable / model_missing / timeout /
    http_error / bad_reply / empty / bad_request."""

    def __init__(self, kind, message):
        super().__init__(message)
        self.kind = kind


# ---- settings -------------------------------------------------------------------

def check_url(url):
    """(normalised url, problem or None). Plain http on this computer only."""
    raw = str(url or "").strip()
    try:
        u = urllib.parse.urlsplit(raw)
        port = u.port                            # raises on a malformed port
    except ValueError:
        return raw, "the local AI address isn't a valid web address"
    host = (u.hostname or "").lower()
    if u.scheme != "http":
        return raw, "the local AI address must start with http:// (Ollama on this computer)"
    if u.username or u.password or "@" in u.netloc:
        return raw, "the local AI address mustn't contain a user name or password"
    if host not in LOCAL_HOSTS:
        return raw, "the local AI address must be on this computer (127.0.0.1, localhost or [::1])"
    if u.path not in ("", "/") or u.query or u.fragment:
        return raw, "the local AI address should be just the server, e.g. http://127.0.0.1:11434"
    netloc = f"[{host}]" if ":" in host else host
    return f"http://{netloc}" + (f":{port}" if port else ""), None


def _clamp_int(value, lo, hi, default):
    if isinstance(value, bool):
        return default
    try:
        return max(lo, min(hi, int(value)))
    except (TypeError, ValueError):
        return default


def settings(config):
    """The "local_ai" block, checked. Always returns every key, plus
    "problems" (plain sentences; empty when the settings are usable)."""
    raw = (config or {}).get("local_ai")
    raw = raw if isinstance(raw, dict) else {}
    s = dict(DEFAULTS)
    problems = []
    s["enabled"] = raw.get("enabled") is True
    s["url"], problem = check_url(raw.get("url", DEFAULTS["url"]))
    if problem:
        problems.append(problem)
    model = raw.get("model", "")
    model = model.strip() if isinstance(model, str) else ""
    if not model:
        problems.append("no local model is named (\"model\" in the local_ai settings)")
    elif len(model) > 200 or any(c.isspace() for c in model):
        problems.append("the local model's name doesn't look right")
        model = ""
    s["model"] = model
    s["num_ctx"] = _clamp_int(raw.get("num_ctx"), *NUM_CTX_RANGE, DEFAULTS["num_ctx"])
    s["think"] = raw.get("think") is True
    ka = raw.get("keep_alive", DEFAULTS["keep_alive"])
    if isinstance(ka, bool) or not KEEP_ALIVE_RE.match(str(ka).strip()):
        ka = DEFAULTS["keep_alive"]
    s["keep_alive"] = ka if isinstance(ka, int) else str(ka).strip()
    s["timeout_s"] = _clamp_int(raw.get("timeout_s"), *TIMEOUT_RANGE, DEFAULTS["timeout_s"])
    sampling = {}
    for k, (lo, hi) in SAMPLING_RANGES.items():
        v = raw.get(k)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            sampling[k] = int(max(lo, min(hi, v))) if k == "top_k" else round(float(max(lo, min(hi, v))), 3)
    s["sampling"] = sampling
    s["problems"] = problems
    return s


def model_id(s):
    """The name a local reply carries elsewhere in Jarvis (model stats, the chip)."""
    return MODEL_PREFIX + s["model"]


# ---- talking to Ollama ----------------------------------------------------------

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None                               # a redirect becomes an HTTPError, never followed


# No proxy (a PC-wide proxy setting must never carry a "local" request elsewhere), no redirects.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def _request(base, path, body=None, timeout=HEALTH_TIMEOUT_S, urlopen=None):
    """One JSON request to Ollama -> the decoded reply. Raises LocalAIError."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(base + path, data=data, method="POST" if data is not None else "GET",
                                 headers={"Content-Type": "application/json", "User-Agent": "Jarvis"})
    opener = urlopen or _OPENER.open
    try:
        with opener(req, timeout=timeout) as r:
            raw = r.read()
    except urllib.error.HTTPError as e:
        try:
            detail = str(json.loads(e.read() or b"{}").get("error", ""))
        except (ValueError, OSError, AttributeError):
            detail = ""
        if e.code == 404 and "not found" in detail.lower():
            raise LocalAIError("model_missing", STATUS_TEXT["model_missing"]) from None
        raise LocalAIError("http_error", f"Ollama answered HTTP {e.code}.") from None
    except (socket.timeout, TimeoutError) as e:
        raise LocalAIError("timeout", f"The local AI didn't answer within {timeout} seconds.") from None
    except urllib.error.URLError as e:
        if isinstance(e.reason, (socket.timeout, TimeoutError)):
            raise LocalAIError("timeout", f"The local AI didn't answer within {timeout} seconds.") from None
        raise LocalAIError("unreachable", STATUS_TEXT["unreachable"]) from None
    except (ConnectionError, OSError):
        raise LocalAIError("unreachable", STATUS_TEXT["unreachable"]) from None
    try:
        return json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise LocalAIError("bad_reply", "Ollama's reply wasn't readable.") from None


def to_ollama_messages(messages):
    """Jarvis's messages (OpenAI-style, as built for OpenRouter) -> Ollama's
    /api/chat shape. A picture must already be in the message (a data: URL);
    a link to one elsewhere is refused rather than fetched."""
    out = []
    for m in messages or []:
        role = m.get("role", "user")
        content = m.get("content", "")
        if isinstance(content, list):
            texts, images = [], []
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text":
                    texts.append(str(part.get("text", "")))
                elif part.get("type") == "image_url":
                    url = str((part.get("image_url") or {}).get("url", ""))
                    if not url.startswith("data:") or ";base64," not in url:
                        raise LocalAIError("bad_request", "The local AI can only read a picture sent with the message.")
                    images.append(url.split(";base64,", 1)[1])
            item = {"role": role, "content": "\n".join(texts)}
            if images:
                item["images"] = images
            out.append(item)
        else:
            out.append({"role": role, "content": str(content or "")})
    return out


def chat_detail(config, messages, *, think=None, fmt=None, timeout=None, urlopen=None):
    """One reply from the local model. Returns {"answer", "model", "prompt_tokens",
    "reply_tokens", "load_s", "total_s", "tokens_per_s"}. fmt: "json" or a JSON
    schema, passed to Ollama's "format". Raises LocalAIError."""
    s = settings(config)
    if not s["enabled"]:
        raise LocalAIError("off", STATUS_TEXT["off"])
    if s["problems"]:
        raise LocalAIError("misconfigured", STATUS_TEXT["misconfigured"] + " " + "; ".join(s["problems"]) + ".")
    body = {"model": s["model"], "messages": to_ollama_messages(messages), "stream": False,
            "think": s["think"] if think is None else bool(think), "keep_alive": s["keep_alive"],
            "options": {"num_ctx": s["num_ctx"], **s["sampling"]}}
    if fmt is not None:
        body["format"] = fmt
    t0 = time.time()
    d = _request(s["url"], "/api/chat", body, timeout or s["timeout_s"], urlopen)
    msg = d.get("message") if isinstance(d, dict) else None
    if not isinstance(msg, dict) or not isinstance(msg.get("content"), str):
        raise LocalAIError("bad_reply", "Ollama's reply had no answer in it.")
    answer = THINK_RE.sub("", msg["content"]).strip()
    if not answer:
        raise LocalAIError("empty", "The local AI gave an empty answer.")

    def secs(key):
        v = d.get(key)
        return round(v / 1e9, 2) if isinstance(v, (int, float)) else None
    reply_tokens = d.get("eval_count") if isinstance(d.get("eval_count"), int) else None
    eval_s = secs("eval_duration")
    return {"answer": answer, "model": model_id(s),
            "prompt_tokens": d.get("prompt_eval_count") if isinstance(d.get("prompt_eval_count"), int) else None,
            "reply_tokens": reply_tokens, "load_s": secs("load_duration"),
            "total_s": secs("total_duration") or round(time.time() - t0, 2),
            "tokens_per_s": round(reply_tokens / eval_s, 1) if reply_tokens and eval_s else None}


def chat(config, messages, **kw):
    """(answer, model_used) -- the same pair the cloud calls in server.py return."""
    d = chat_detail(config, messages, **kw)
    return d["answer"], d["model"]


# ---- health -----------------------------------------------------------------------

def _names_match(wanted, installed):
    """Ollama lists "name:tag"; a name given without a tag means ":latest"."""
    w = wanted if ":" in wanted.rsplit("/", 1)[-1] else wanted + ":latest"
    return installed == wanted or installed == w


def health(config, urlopen=None, timeout=HEALTH_TIMEOUT_S):
    """Is the local AI usable right now? Never sends a prompt, never loads a
    model. Switched off -> answered without touching the network."""
    s = settings(config)
    out = {"enabled": s["enabled"], "url": s["url"], "model": s["model"], "status": "off",
           "version": None, "model_present": None, "loaded": None, "vram_gb": None,
           "problems": list(s["problems"])}
    if not s["enabled"]:
        out["message"] = STATUS_TEXT["off"]
        return out
    if s["problems"]:
        out["status"] = "misconfigured"
        out["message"] = STATUS_TEXT["misconfigured"] + " " + "; ".join(s["problems"]) + "."
        return out
    try:
        out["version"] = str((_request(s["url"], "/api/version", timeout=timeout, urlopen=urlopen) or {}).get("version") or "") or None
        tags = _request(s["url"], "/api/tags", timeout=timeout, urlopen=urlopen) or {}
    except LocalAIError as e:
        out["status"] = "unreachable" if e.kind in ("unreachable", "timeout") else e.kind
        out["message"] = STATUS_TEXT.get(out["status"], str(e))
        return out
    names = [str(m.get("name") or m.get("model") or "") for m in (tags.get("models") or []) if isinstance(m, dict)]
    out["model_present"] = any(_names_match(s["model"], n) for n in names)
    if not out["model_present"]:
        out["status"] = "model_missing"
        out["message"] = STATUS_TEXT["model_missing"]
        return out
    try:                                          # what's loaded is a nicety; its failure isn't
        ps = _request(s["url"], "/api/ps", timeout=timeout, urlopen=urlopen) or {}
        hit = next((m for m in (ps.get("models") or []) if isinstance(m, dict)
                    and _names_match(s["model"], str(m.get("name") or m.get("model") or ""))), None)
        out["loaded"] = hit is not None
        if hit and isinstance(hit.get("size_vram"), (int, float)):
            out["vram_gb"] = round(hit["size_vram"] / 1e9, 2)
    except LocalAIError:
        pass
    out["status"] = "ok"
    out["message"] = STATUS_TEXT["ok"]
    return out


def installed_models(config, urlopen=None, timeout=HEALTH_TIMEOUT_S):
    """The model names Ollama has installed (sorted), from /api/tags. Raises
    LocalAIError when Ollama can't be asked. Never loads a model."""
    s = settings(config)
    tags = _request(s["url"], "/api/tags", timeout=timeout, urlopen=urlopen) or {}
    names = {str(m.get("name") or m.get("model") or "").strip() for m in (tags.get("models") or [])
             if isinstance(m, dict)}
    return sorted(n for n in names if n and len(n) <= 200 and not any(c.isspace() for c in n))


def is_installed(name, installed):
    return any(_names_match(name, n) for n in installed)


def diag(config, urlopen=None):
    """For /diag: health plus the settings in use. No prompts, no replies."""
    s = settings(config)
    h = health(config, urlopen=urlopen)
    return {**h, "num_ctx": s["num_ctx"], "think": s["think"], "keep_alive": s["keep_alive"],
            "timeout_s": s["timeout_s"]}


if __name__ == "__main__":
    # A quick look from a terminal: python local_ai.py  (prints the health check only)
    import os
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.json"), encoding="utf-8") as f:
            cfg = json.load(f)
    except (OSError, ValueError):
        cfg = {}
    print(json.dumps(diag(cfg), indent=2))
