"""
(mobile): the phone's own sync engine (viewer/m/store.js), run in Node
against a throwaway Jarvis phone listener -- offline, signed out, a reply lost
after the PC saved, an app closed mid-sync, edits during a send, big batches,
and a restart of the app. Checks the PC ends up with exactly one note per entry
and the phone marks nothing "synced" that the PC didn't confirm.
Needs Node.js (skipped, not failed, without it). Throwaway notes folder; your
real notes, config.json and activity log are never touched.
Run: python test_mobile_sync.py
"""
import contextlib, io, json, os, shutil, subprocess, sys, tempfile, threading
from http.server import ThreadingHTTPServer

import devices, local_chat, records, server

PASS = FAIL = 0


def check(label, ok):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if ok else (PASS, FAIL + 1)
    print(f"  [{'OK' if ok else 'FAIL'}]{'   ' if ok else ' '}{label}")


ROOT = os.path.dirname(os.path.abspath(__file__))
NODE = shutil.which("node")
if not NODE:
    print("Node.js isn't installed: skipped.")
    raise SystemExit(0)

NODE_SCRIPT = r"""
const S = require(process.env.STORE_JS);
const base = process.env.BASE, cookie = process.env.COOKIE, dead = process.env.DEAD;
const out = (label, ok, extra) => console.log(JSON.stringify({label, ok: !!ok, extra}));
let mode = "normal", calls = 0;
// the network as the phone sees it: cookies sent like a browser would; modes simulate trouble
async function net(url, init) {
  calls++;
  init = Object.assign({}, init, {headers: Object.assign({}, init.headers, mode === "nocookie" ? {} : {Cookie: cookie})});
  if (mode === "offline") return fetch(dead + url.slice(base.length), init);       // nothing listening
  const r = await fetch(url, init);
  if (mode === "lose-reply" && url.endsWith("/mobile/sync")) { await r.text(); throw new TypeError("network connection lost"); }
  return r;
}
(async () => {
  const backend = S.memoryBackend();
  let st = S.create({backend, fetch: net, base});
  const a = await st.add({type: "diary", text: "Quiet day. Walked by the canal."});
  const b = await st.add({type: "task", text: "Book the dentist", due: "2026-11-02"});
  await st.add({type: "idea", text: "Shelves in the alcove"});
  out("three entries saved on the phone, pending", (await st.counts()).pending === 3);
  try { await st.add({type: "note", text: "   "}); out("an empty entry is refused", false); }
  catch (e) { out("an empty entry is refused", true); }

  mode = "offline"; st._resetBackoff();
  let r = await st.sync();
  out("PC unreachable: nothing confirmed, all still waiting, connection 'offline'",
      r.confirmed === 0 && r.stoppedBy === "offline" && (await st.counts()).pending === 3 && st.state.connection === "offline");
  try { await st.ping(); out("ping says offline", false); } catch (e) { out("ping says offline", st.state.connection === "offline"); }

  mode = "nocookie"; st._resetBackoff();
  r = await st.sync();
  out("PC reachable but this phone signed out (401): nothing lost, state 'signed_out'",
      r.stoppedBy === "signed_out" && (await st.counts()).pending === 3 && st.state.connection === "signed_out");

  mode = "lose-reply"; st._resetBackoff();
  r = await st.sync();
  out("the PC saved them but the reply was lost: the phone still counts them as waiting",
      r.confirmed === 0 && (await st.counts()).pending === 3);

  mode = "normal"; st._resetBackoff();
  r = await st.sync();
  const all = await st.list();
  out("next sync: the PC says they're already there; now marked synced with their note ids",
      r.confirmed === 3 && all.every(e => e.status === "synced" && e.record_id));
  r = await st.sync();
  out("syncing again sends nothing", r.sent === 0);
  try { await st.edit(a.id, {text: "changed"}); out("a synced entry can't be edited on the phone", false); }
  catch (e) { out("a synced entry can't be edited on the phone", /already in Jarvis/.test(e.message)); }

  // an app closed in the middle of a send
  const c = await st.add({type: "note", text: "Written just before the battery died"});
  const raw = await backend.get(c.id); raw.status = "syncing"; await backend.put(raw);
  st = S.create({backend, fetch: net, base});               // the app opened again
  await st.recover();
  out("after the app is reopened, a half-sent entry is waiting again (not lost, not 'synced')",
      (await backend.get(c.id)).status === "pending");
  r = await st.sync();
  out("...and goes through", r.confirmed === 1 && (await backend.get(c.id)).status === "synced");

  // editing while a send is on its way is refused, so the PC never gets a half-edited version
  const d = await st.add({type: "note", text: "First wording"});
  const raw2 = await backend.get(d.id); raw2.status = "syncing"; await backend.put(raw2);
  try { await st.edit(d.id, {text: "Second"}); out("no editing while it's being sent", false); }
  catch (e) { out("no editing while it's being sent", /being sent/.test(e.message)); }
  raw2.status = "pending"; await backend.put(raw2);
  const d2 = await st.edit(d.id, {text: "Second wording"});
  out("edited before sending: the revision goes up", d2.rev === 2);
  r = await st.sync();
  out("the edited version is what reaches the PC", r.confirmed === 1);

  // lots at once
  for (let i = 0; i < 120; i++) await st.add({type: "capture", text: "Batch item " + i});
  r = await st.sync();
  out("120 entries go in batches of 50 and are all confirmed", r.confirmed === 120 && (await st.counts()).waiting === 0);

  // an entry the PC refuses (tampered type) stays on the phone, marked, with the reason
  const bad = await st.add({type: "note", text: "Will be tampered"});
  const raw3 = await backend.get(bad.id); raw3.type = "nonsense"; await backend.put(raw3);
  r = await st.sync();
  const b3 = await backend.get(bad.id);
  out("an entry the PC refuses is kept on the phone with the reason, not marked synced",
      r.failed === 1 && b3.status === "failed" && /unknown type/.test(b3.last_error));
  console.log(JSON.stringify({done: true, ids: (await st.list()).filter(e => e.status === "synced").map(e => e.id)}));
})().catch(e => { console.log(JSON.stringify({label: "script error: " + e.stack, ok: false})); });
"""

N = tempfile.mkdtemp(prefix="jarvis-mobsync-notes-")
W = tempfile.mkdtemp(prefix="jarvis-mobsync-w-")
REAL_ACTIVITY = os.path.join(records.store_dir(os.path.join(ROOT, "notes")), "activity.jsonl")
REAL_BEFORE = os.path.exists(REAL_ACTIVITY) and (os.path.getmtime(REAL_ACTIVITY), os.path.getsize(REAL_ACTIVITY))
real = {k: getattr(server, k) for k in ("NOTES_DIR", "GRAPH_DATA_PATH", "load_config")}
real_run = server.subprocess.run
server.NOTES_DIR, server.GRAPH_DATA_PATH = N, os.path.join(W, "viewer", "graph-data.js")
os.makedirs(os.path.join(W, "viewer"))
server.subprocess.run = lambda cmd, cwd=None, **kw: real_run(cmd, cwd=W, **kw)
server.load_config = lambda: {}
quiet = io.StringIO()
remote = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
remote.jarvis_remote = True
threading.Thread(target=remote.serve_forever, daemon=True).start()
dead = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)        # a port that is then closed: "PC off"
dead_port = dead.server_address[1]
dead.server_close()
try:
    devices.reset_for_tests()
    code = devices.new_code("Node phone")["code"]
    _dev, token = devices.pair(code, "Node phone", N)
    script = os.path.join(W, "sync_test.js")
    open(script, "w", encoding="utf-8").write(NODE_SCRIPT)
    env = dict(os.environ, STORE_JS=os.path.join(ROOT, "viewer", "m", "store.js"),
               BASE=f"http://127.0.0.1:{remote.server_address[1]}", DEAD=f"http://127.0.0.1:{dead_port}",
               COOKIE=f"{devices.COOKIE}={token}")
    print("Test 1: the phone's sync engine against a real (throwaway) Jarvis")
    with contextlib.redirect_stdout(quiet):
        p = subprocess.run([NODE, script], env=env, capture_output=True, text=True, timeout=240)
    done = None
    for line in p.stdout.splitlines():
        try:
            j = json.loads(line)
        except ValueError:
            continue
        if j.get("done"):
            done = j
        else:
            check(j["label"], j["ok"])
    if p.stderr.strip():
        print(p.stderr[-2000:])
    check("the script ran to the end", done is not None)
    recs, _ = records.load_all(N)
    phone_recs = [sc for sc in recs.values() if sc.get("mobile")]
    by_id = {}
    for sc in phone_recs:
        by_id.setdefault(sc["mobile"]["id"], []).append(sc)
    check("the PC holds exactly one note per entry, despite the lost reply and retries",
          done is not None and set(by_id) == set(done["ids"]) and all(len(v) == 1 for v in by_id.values()))
    texts = "".join(open(records.abs_path(sc["path"], N), encoding="utf-8").read() for sc in phone_recs)
    check("the edited wording arrived, the first wording didn't", "Second wording" in texts and "First wording" not in texts)
    check("the half-sent entry arrived once (one note)", sum(
        "Written just before the battery died" in open(records.abs_path(sc["path"], N), encoding="utf-8").read()
        for sc in phone_recs) == 1)
    dentist = next(sc for sc in phone_recs if sc["mobile"]["type"] == "task")
    check("the task arrived as an open loop with its date", dentist["loop"]["due"] == "2026-11-02")
finally:
    remote.shutdown()
    for k, v in real.items():
        setattr(server, k, v)
    server.subprocess.run = real_run
    local_chat._STATES.clear()
    shutil.rmtree(N, ignore_errors=True)
    shutil.rmtree(W, ignore_errors=True)

REAL_AFTER = os.path.exists(REAL_ACTIVITY) and (os.path.getmtime(REAL_ACTIVITY), os.path.getsize(REAL_ACTIVITY))
check("the real activity log was not touched", REAL_BEFORE == REAL_AFTER)
print(f"\n{PASS} passed, {FAIL} failed")
raise SystemExit(1 if FAIL else 0)
