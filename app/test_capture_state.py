"""
5.5.0 capture hardening: explicit PROCESSING / FAILED capture state with
retry, and the visible duplicate guard for typed/pasted text. Throwaway
folders only; your real notes are never touched. Run: python test_capture_state.py
"""
import datetime, json, os, shutil, tempfile, threading, urllib.request
from http.server import ThreadingHTTPServer
import capture, inbox, records, server, sorting
from testkit import StandIn, make_notes, reading

PASS = FAIL = 0


def check(label, ok):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if ok else (PASS, FAIL + 1)
    print(f"  [{'OK' if ok else 'FAIL'}]{'   ' if ok else ' '}{label}")


def rec(root, rid):
    return records.load_all(root)[0][rid]


print("Test 1: state_of tolerates old records and reads the new field")
check("a record with no capture_state reads exactly as before",
      capture.state_of({"status": "unprocessed"}) == "RAW" and capture.state_of({"status": "sorted"}) == "PROCESSED")
now = datetime.datetime.now().astimezone()
fresh = {"status": "unprocessed", "capture_state": "PROCESSING", "capture_state_at": now.isoformat()}
stale = dict(fresh, capture_state_at=(now - datetime.timedelta(minutes=30)).isoformat())
check("PROCESSING while fresh", capture.state_of(fresh) == "PROCESSING")
check("a stale PROCESSING (interrupted run) reads FAILED, with a reason",
      capture.state_of(stale) == "FAILED" and "interrupted" in capture.state_error(stale))
check("sorted always wins over a leftover mark", capture.state_of(dict(fresh, status="sorted")) == "PROCESSED")

print("Test 2: a failed sort marks FAILED, keeps the note, and retry works")
N = tempfile.mkdtemp(prefix="jarvis-capstate-")
make_notes(N, ["Buy tyres for the van on Friday", "Paperwork for Worcester is due next week"])
before = {r: open(records.abs_path(r, N), "rb").read() for r in records.note_files(N)}
bad = StandIn({}, model="stand-in/x")
bad.fail_on_call = 1
s = sorting.sort_inbox(bad, {}, notes_dir=N, link=False)
check("error reported and both notes FAILED", s["error"] and len(s["failed"]) == 2)
items = inbox.items(N)
check("inbox shows state FAILED with a plain reason, notes still waiting",
      len(items) == 2 and all(i["state"] == "FAILED" and i["error"] for i in items))
check("the note files are byte-for-byte untouched",
      {r: open(records.abs_path(r, N), "rb").read() for r in records.note_files(N)} == before)
check("failed sort leaves a history entry on the record",
      any(h.get("event") == "sorting failed" for h in rec(N, s["failed"][0])["history"]))
check("failed_ids lists them", sorted(capture.failed_ids(N)) == sorted(s["failed"]))
good = StandIn({"tyres": reading(home="NOW", kinds=["task"], intention="act"),
                "Paperwork": reading(home="PROJECTS", kinds=["project"])})
s2 = sorting.retry_failed(good, {}, notes_dir=N, link=False)
check("retry sorts them and clears the FAILED mark",
      len(s2["sorted"]) == 2 and not s2["failed"] and capture.failed_ids(N) == []
      and all("capture_state" not in rec(N, i) and capture.state_of(rec(N, i)) == "PROCESSED" for i in s2["sorted"]))
check("retry with nothing failed makes no model call", sorting.retry_failed(good, {}, notes_dir=N)["sorted"] == []
      and good.calls == 1)

print("Test 3: a reply missing a note marks only that note FAILED; garbage reply marks the batch")
M = tempfile.mkdtemp(prefix="jarvis-capstate-m-")
make_notes(M, ["alpha note about tyres", "beta note about paperwork"])
part = StandIn({"alpha": reading()})
s3 = sorting.sort_inbox(part, {}, notes_dir=M, link=False)
check("answered one filed, the unanswered one FAILED", len(s3["sorted"]) == 1 and len(s3["failed"]) == 1)
junk = StandIn({}, model="stand-in/y")
junk.raw_reply = ("this is not json at all", "stand-in/y", None)
s4 = sorting.sort_inbox(junk, {}, notes_dir=M, link=False)
check("an unreadable reply: error spoken, note FAILED not lost, 'retried' wording",
      s4["error"] and s4["failed"] and "retried" in sorting.spoken_summary(s4, {}))

print("Test 4: a fresh PROCESSING note is not picked up by a second sort; stale one is")
P = tempfile.mkdtemp(prefix="jarvis-capstate-p-")
make_notes(P, ["gamma note"])
rid = sorting.waiting(P)[0]["id"]
capture.set_state([rid], "PROCESSING", notes_dir=P)
check("waiting() skips a note another sort is on", sorting.waiting(P) == [])
sc = rec(P, rid)
sc["capture_state_at"] = (now - datetime.timedelta(minutes=30)).isoformat()
records.save(sc, P)
check("a stale PROCESSING is waiting again (and shown FAILED)",
      len(sorting.waiting(P)) == 1 and inbox.items(P)[0]["state"] == "FAILED")

print("Test 5: duplicate guard (module)")
D = tempfile.mkdtemp(prefix="jarvis-capstate-d-")
make_notes(D, ["delta"])
rid = sorting.waiting(D)[0]["id"]
capture.mark_text(rid, "Call the garage about the MOT", D)
check("same text, different spacing/case, inside the window -> found",
      capture.find_duplicate("  call the GARAGE   about the mot ", D)["id"] == rid)
check("different text -> None", capture.find_duplicate("call the dentist", D) is None)
check("outside the window -> None",
      capture.find_duplicate("call the garage about the mot", D, now=now + datetime.timedelta(minutes=11)) is None)
check("empty text -> None", capture.find_duplicate("   ", D) is None)

print("Test 6: duplicate guard over HTTP is spoken, never silent; force saves again")
W = tempfile.mkdtemp(prefix="jarvis-capstate-w-")
H = tempfile.mkdtemp(prefix="jarvis-capstate-h-")
real = {k: getattr(server, k) for k in ("NOTES_DIR", "GRAPH_DATA_PATH", "call_brain", "load_config")}
real_run = server.subprocess.run
server.NOTES_DIR, server.GRAPH_DATA_PATH = H, os.path.join(W, "viewer", "graph-data.js")
os.makedirs(os.path.join(W, "viewer"))
server.subprocess.run = lambda cmd, cwd=None, **kw: real_run(cmd, cwd=W, **kw)
server.rebuild_graph()
server.load_config = lambda: {"openrouter_api_key": "sk-or-v1-" + "ab" * 32}
httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
PORT = httpd.server_address[1]
threading.Thread(target=httpd.serve_forever, daemon=True).start()


def post(path, payload):
    return json.loads(urllib.request.urlopen(urllib.request.Request(
        f"http://127.0.0.1:{PORT}{path}", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST"), timeout=20).read())


def count():
    return len([r for r in records.load_all(H)[0].values() if not r.get("missing")])


try:
    msg = "The van tax renews on the 3rd of March"
    d1 = post("/remember", {"message": msg, "source": "typed", "mode": "paste"})
    n1 = count()
    d2 = post("/remember", {"message": msg + " ", "source": "typed", "mode": "paste"})
    check("first capture saved", d1["ok"] and not d1.get("duplicate") and d1["node"]["record_id"])
    check("second is reported duplicate, in words, pointing at the original",
          d2["ok"] and d2["duplicate"] and "already captured" in d2["confirmation"]
          and d2["existing"]["record_id"] == d1["node"]["record_id"])
    check("nothing was saved the second time", count() == n1)
    d3 = post("/remember", {"message": msg, "source": "typed", "mode": "paste", "force": True})
    check("force: true saves it again anyway", d3["ok"] and not d3.get("duplicate") and count() == n1 + 1)
    d4 = post("/remember", {"message": "Something different entirely", "source": "typed", "mode": "paste"})
    check("different text is unaffected", d4["ok"] and not d4.get("duplicate"))
    d5 = post("/remember", {"message": "Browser snippet", "source": "browser", "mode": "paste"})
    d6 = post("/remember", {"message": "Browser snippet", "source": "browser", "mode": "paste"})
    check("sources outside typed/spoken/clipboard are not guarded", d5["ok"] and d6["ok"] and not d6.get("duplicate"))
    inbox_data = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{PORT}/inbox", timeout=10).read())
    check("/inbox payload carries state and a failed list", "failed" in inbox_data
          and all(i["state"] == "RAW" for i in inbox_data["items"]))
finally:
    httpd.shutdown()
    for k, v in real.items():
        setattr(server, k, v)
    server.subprocess.run = real_run
    for p in (N, M, P, D, W, H):
        shutil.rmtree(p, ignore_errors=True)
print(f"\n{PASS} passed, {FAIL} failed")
