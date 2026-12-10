"""
Tests for Jarvis 5.4.8: paper / image intelligence and the external-image
privacy gate. Stand-in models only; a throwaway notes folder; no real photos,
notes, config or network. Run: python3 test_paper.py
"""
import base64
import json
import os
import re
import shutil
import struct
import tempfile
import threading
import urllib.request
import zlib
from http.server import ThreadingHTTPServer

import activity
import inbox
import records
import server

PASS = FAIL = 0
ROOT = os.path.dirname(os.path.abspath(__file__))


def check(label, ok):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if ok else (PASS, FAIL + 1)
    print(f"  [{'OK' if ok else 'FAIL'}]{'   ' if ok else ' '}{label}")


def png_bytes(w=4, h=3):
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * w for _ in range(h))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xffffffff)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


PHOTO = png_bytes()
KEYED = {"openrouter_api_key": "sk-test"}
ON = dict(KEYED, allow_external_image_processing=True)


class Brain:
    """A stand-in vision model. Records what it was sent."""
    def __init__(self, reply="", error=None, model="test/vision"):
        self.reply, self.error, self.model, self.calls = reply, error, model, []

    def __call__(self, config, messages):
        self.calls.append(messages)
        if self.error:
            raise RuntimeError(self.error)
        return self.reply, self.model, None


def read(brain, config, **kw):
    events = []
    res = inbox.read_paper(brain, config, PHOTO, "png", log=lambda s, **f: events.append((s, f)), **kw)
    return res, events


# ---------------------------------------------------------------------------
print("Test 1: the privacy gate, on its own (no model involved)")
check("absent -> not allowed", inbox.image_gate({})[0] is False)
check("false -> not allowed", inbox.image_gate({"allow_external_image_processing": False})[0] is False)
check('the string "true" does not count', inbox.image_gate({"allow_external_image_processing": "true"})[0] is False)
check("1 does not count", inbox.image_gate({"allow_external_image_processing": 1})[0] is False)
check("literal true -> allowed", inbox.image_gate({"allow_external_image_processing": True})[0] is True)
check("not a dict -> not allowed", inbox.image_gate(None)[0] is False)

print("Test 2: disabled by default -- the image never reaches a model")
b = Brain("Should never be seen")
r, ev = read(b, KEYED)
check("disabled: not ok, reason 'disabled'", not r["ok"] and r["reason"] == "disabled" and r["stage"] == "disabled")
check("disabled: the model was NOT called", b.calls == [])
check("disabled: says external image processing is off and how to enable it",
      "External image processing is switched off" in r["error"] and "allow_external_image_processing" in r["error"])
check("disabled: offers the type-it-yourself way out", "type what the page says" in r["error"])
r2, _ = read(b, dict(KEYED, allow_external_image_processing=False))
check("explicit false behaves the same, still no call", r2["reason"] == "disabled" and b.calls == [])
r3, _ = read(b, {"openrouter_api_key": ""})
check("gate is checked before the key: disabled wins over no_key", r3["reason"] == "disabled" and b.calls == [])

print("Test 3: explicitly enabled")
b = Brain("Buy milk\nCall Dave")
r, ev = read(b, ON)
check("enabled: reads and returns the text", r["ok"] and r["text"] == "Buy milk\nCall Dave" and r["model_used"] == "test/vision")
check("enabled: the model was called once, with the picture as a data URL",
      len(b.calls) == 1 and b.calls[0][1]["content"][1]["image_url"]["url"].startswith("data:image/png;base64,"))
check("enabled but no key: says so, no call", read(b, {"allow_external_image_processing": True})[0]["reason"] == "no_key"
      and len(b.calls) == 1)

print("Test 4: printed text is passed through faithfully")
b = Brain("INVOICE 2231\nTotal: GBP 48.00\nDue: 14/10/2026")
r, _ = read(b, ON)
check("verbatim text, no uncertainty", r["ok"] and r["text"] == b.reply and r["uncertain"] == 0 and r["stage"] == "ok")

print("Test 5: the prompt asks for faithful extraction, handwriting care and structure")
sysp = inbox.PAPER_SYSTEM_PROMPT
for label, needle in (("faithful, not summary", "FAITHFUL EXTRACTION, not summary"),
                      ("word for word", "word for word"),
                      ("never summarise", "Do not correct, summarise"),
                      ("preserves lists/checklists", "checklists as lists"),
                      ("headings separate from body", "heading on its own line"),
                      ("preserves dates", "Keep dates exactly as written"),
                      ("preserves names", "names, places"),
                      ("preserves tasks and questions", "instructions, tasks and explicit questions"),
                      ("does not act on instructions", "do NOT carry any of them out"),
                      ("simple tables", "A simple table"),
                      ("handwriting: conservative", "read conservatively"),
                      ("handwriting: context for characters", "surrounding words"),
                      ("handwriting: no invention", "never invent a word"),
                      ("uncertainty notation", "[unclear:")):
    check(f"prompt: {label}", needle in sysp)
check("user prompt does not ask to summarise", "summar" not in inbox.PAPER_USER_PROMPT.lower())

print("Test 6: structure is preserved end to end (checklist, heading, table)")
checklist = "Shopping\n- [ ] Buy milk\n- [ ] Call Dave\n- [x] Submit rota\n\nFri 3rd: dentist?\nName | Shift\nDave | Early"
b = Brain(checklist)
r, _ = read(b, ON)
check("the checklist reaches the user byte for byte (nothing rewrites it)", r["ok"] and r["text"] == checklist)
check("...and is still a checklist, not a sentence", "- [ ] Buy milk" in r["text"] and "needs to" not in r["text"])

print("Test 7: uncertainty is preserved and reported")
b = Brain("Meeting with Sam [?]\nRoom [unclear: 4B or 48]\nbring [illegible]")
r, ev = read(b, ON)
check("uncertain: ok but stage 'uncertain' and a count of 3", r["ok"] and r["stage"] == "uncertain" and r["uncertain"] == 3)
check("uncertain: markers still in the text (uncertainty not laundered away)", "[unclear: 4B or 48]" in r["text"])
check("uncertainty_count on clean text is 0", inbox.uncertainty_count("all clear") == 0)

print("Test 8: no writing / failures / non-vision")
r, _ = read(Brain("[no writing found]"), ON)
check("blank page: reported as nothing found, not ok", not r["ok"] and r["reason"] == "empty")
r, _ = read(Brain(""), ON)
check("empty reply: not ok, not pretended", not r["ok"] and r["reason"] == "empty")
r, _ = read(Brain(error="Every model in the chain failed"), ON)
check("model/API failure: said plainly with the type-it way out",
      not r["ok"] and r["reason"] == "model" and "type what it says" in r["error"])
r, _ = read(Brain(error="openai/gpt-x does not support image input"), ON)
check("model rejects images: image understanding unavailable, nothing invented",
      not r["ok"] and r["reason"] == "no_vision" and "Image understanding isn't available" in r["error"] and "text" not in r)
b = Brain("x")
r, _ = read(b, ON, vision_available=False)
check("no vision-capable model configured: fails clearly WITHOUT calling any model",
      not r["ok"] and r["reason"] == "no_vision" and b.calls == [])

print("Test 9: activity metadata holds no image or text")
b = Brain("SECRET LINE about my landlord [?]")
r, ev = read(b, ON)
blob = json.dumps(ev)
check("status/model/bytes/uncertain are logged", ev and ev[0][0] == "uncertain" and ev[0][1]["bytes"] == len(PHOTO))
check("neither the transcription nor base64 image appear in the log facts",
      "SECRET" not in blob and base64.b64encode(PHOTO).decode() not in blob)

print("Test 10: a real server -- gate, extraction, capture pipeline, activity log")
W = tempfile.mkdtemp(prefix="jarvis-paper-")
NOTES = os.path.join(W, "notes")
os.makedirs(os.path.join(W, "viewer"))
real = {k: getattr(server, k) for k in ("NOTES_DIR", "GRAPH_DATA_PATH", "load_config", "call_brain")}
real_run = server.subprocess.run
server.NOTES_DIR = NOTES
server.GRAPH_DATA_PATH = os.path.join(W, "viewer", "graph-data.js")
server.subprocess.run = lambda cmd, cwd=None, **kw: real_run(cmd, cwd=W, **kw)
CFG = dict(KEYED)
server.load_config = lambda: dict(CFG)
SRV = Brain("Groceries\n- Buy milk\n- Call Dave [?]")
server.call_brain = SRV
httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
PORT = httpd.server_address[1]
threading.Thread(target=httpd.serve_forever, daemon=True).start()


def post(path, payload):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"}, method="POST")
    return json.loads(urllib.request.urlopen(req, timeout=20).read())


b64 = base64.b64encode(PHOTO).decode()
try:
    server.startup_rebuild()
    r = post("/paper/extract", {"image_base64": b64})
    check("default config: /paper/extract refuses, model never called",
          not r["ok"] and r["reason"] == "disabled" and SRV.calls == [])
    check("disabled: nothing saved", not os.path.exists(os.path.join(NOTES, "paper")))
    r = post("/paper/save", {"photo_base64": b64, "final_text": "Typed by hand while reading is off", "extracted_text": None})
    check("disabled: saving a typed note with the photo still works", r["ok"] and r["node"] is not None)

    CFG["allow_external_image_processing"] = True
    r = post("/paper/extract", {"image_base64": b64})
    check("enabled: extraction works through the server", r["ok"] and r["uncertain"] == 1 and r["stage"] == "uncertain"
          and len(SRV.calls) == 1)
    r = post("/paper/save", {"photo_base64": b64, "final_text": r["text"], "extracted_text": r["text"],
                             "model_used": r["model_used"]})
    check("the reading enters the existing capture pipeline (inbox record, source paper)", r["ok"])
    rec = records.find_by_path(r["node"]["path"], NOTES)
    check("record: source paper, uncertain reading kept as needs_confirmation, not confirmed fact",
          rec["source"] == "paper" and rec["interpretations"][0]["confidence"] == "needs_confirmation")
    check("...and it is in the ordinary inbox list",
          any(i["path"] == records.rel_path(r["node"]["path"], NOTES)
              for i in json.loads(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/inbox").read())["items"]))
    check("no task/loop was created from 'Call Dave' (nothing acted on the image's contents)",
          not os.path.exists(os.path.join(NOTES, ".jarvis", "loops.json")) or
          "Dave" not in open(os.path.join(NOTES, ".jarvis", "loops.json"), encoding="utf-8").read())

    log_text = open(activity.path(NOTES), encoding="utf-8").read()
    events = [json.loads(l) for l in log_text.splitlines() if l.strip()]
    pr = [e for e in events if e["event"] == "paper_read"]
    check("activity: a paper_read entry per attempt (blocked, then uncertain)",
          [e["detail"]["status"] for e in pr] == ["blocked", "uncertain"])
    check("activity: no raw image data in the ordinary activity log", b64 not in log_text)
    check("activity: no transcription text in the paper_read entries",
          "Buy milk" not in json.dumps(pr))

    # existing text capture is unaffected, gate off or on
    for flag in (False, True):
        CFG["allow_external_image_processing"] = flag
        n = len(SRV.calls)
        t = post("/remember", {"message": f"remember that the boiler code is 44{int(flag)}", "source": "typed"})
        check(f"text capture unaffected (gate {'on' if flag else 'off'})", t["ok"] and len(SRV.calls) == n)
finally:
    httpd.shutdown()
    server.subprocess.run = real_run
    for k, v in real.items():
        setattr(server, k, v)
    shutil.rmtree(W, ignore_errors=True)

print("Test 11: image preprocessing keeps useful resolution (page source)")
page = open(os.path.join(ROOT, "viewer", "index.html"), encoding="utf-8").read()
side = int(re.search(r"READ_MAX_SIDE\s*=\s*(\d+)", page).group(1))
q = float(re.search(r"READ_JPEG_QUALITY\s*=\s*([\d.]+)", page).group(1))
mb = int(re.search(r"READ_MAX_BYTES\s*=\s*(\d+)", page).group(1))
check("longest side allowed is >= 2048 px (was 1600)", side >= 2048)
check("JPEG quality is >= 0.9 (was 0.88)", q >= 0.9)
check("a picture that already fits is sent untouched (no re-encode path)", "resolve(b64); return;" in page)
check("size stays bounded for providers (<= 3 MB, under the 25 MB upload cap)", mb <= 3_000_000)
check("the original photo is still what gets saved", "photo_base64: paperState.originalB64" in page)

print(f"\n{PASS} passed, {FAIL} failed")
raise SystemExit(1 if FAIL else 0)
