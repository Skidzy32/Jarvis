"""
Local AI persistent local conversations, long-term memories and
local retrieval -- and that none of it ever reaches a cloud model. Throwaway
notes folders, a stand-in Ollama, and a spy on every other network request;
your real notes, config.json, activity log and Ollama are never touched.
Run: python test_local_memory.py
"""
import datetime, io, json, os, shutil, sqlite3, tempfile, threading, urllib.error, urllib.request
from http.server import ThreadingHTTPServer

import local_ai, local_chat, local_memory, premium, records, server
from testkit import make_notes

PASS = FAIL = 0


def check(label, ok):
    global PASS, FAIL
    PASS, FAIL = (PASS + 1, FAIL) if ok else (PASS, FAIL + 1)
    print(f"  [{'OK' if ok else 'FAIL'}]{'   ' if ok else ' '}{label}")


REAL_DB = os.path.join(records.store_dir(os.path.join(os.path.dirname(os.path.abspath(__file__)), "notes")),
                       local_memory.DB_NAME)
REAL_DB_BEFORE = os.path.exists(REAL_DB) and os.path.getmtime(REAL_DB)
COLLEAGUE = "Dave Pritchard"
SECRET_MEMORY = "QUILL-4471"
SECRET_CHAT = "HARBOUR-9902"


class _Resp(io.BytesIO):
    def __init__(self, payload):
        super().__init__(json.dumps(payload).encode("utf-8"))

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class CloudSpy:
    def __init__(self, real, port_ref):
        self.real, self.port_ref, self.calls = real, port_ref, []

    def __call__(self, req, *a, **kw):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if url.startswith(f"http://127.0.0.1:{self.port_ref[0]}/"):
            return self.real(req, *a, **kw)
        body = req.data.decode("utf-8") if getattr(req, "data", None) else ""
        self.calls.append({"url": url, "body": body})
        if url == server.OPENROUTER_ENDPOINT:
            return _Resp({"model": "cloud/model-a", "choices": [{"message": {"content": "Cloud answer, sir."}}]})
        raise urllib.error.URLError("no network in tests")


class FakeOllama:
    def __init__(self):
        self.calls, self.fail, self.answer = [], None, "Locally answered, sir."

    def open(self, req, timeout=None):
        body = json.loads(req.data.decode("utf-8")) if req.data else None
        self.calls.append({"url": req.full_url, "body": body})
        if self.fail == "unreachable":
            raise urllib.error.URLError(ConnectionRefusedError(10061, "refused"))
        if req.full_url.endswith("/api/tags"):
            return _Resp({"models": [{"name": local_chat.DEFAULT_MODEL}]})
        if req.full_url.endswith("/api/version"):
            return _Resp({"version": "0.test"})
        if req.full_url.endswith("/api/ps"):
            return _Resp({"models": []})
        return _Resp({"message": {"role": "assistant", "content": self.answer}, "prompt_eval_count": 50,
                      "eval_count": 9, "eval_duration": 1e9, "load_duration": 2e8, "total_duration": 1.5e9})

    def chats(self):
        return [c for c in self.calls if c["url"].endswith("/api/chat")]

    def last_system(self):
        return self.chats()[-1]["body"]["messages"][0]["content"]


# ---- 1. the store on its own --------------------------------------------------------------

D = tempfile.mkdtemp(prefix="jarvis-localmem-")
try:
    print("Test 1: conversations are saved, listed, renamed, binned and restored")
    c = local_memory.create_conversation(D, model="ollama/x")
    check("a new conversation starts unnamed, memory on", c["title"] == "New conversation" and c["use_memory"] is True)
    local_memory.add_message(c["id"], "user", "Jarvis, the boiler made a clanking noise this morning", D)
    local_memory.add_message(c["id"], "assistant", "How alarming, sir.", D, model="ollama/x")
    c2 = local_memory.get_conversation(c["id"], D, with_messages=True)
    check("named after its first message (filler stripped)", c2["title"].startswith("The boiler made a clanking"))
    check("both messages kept in order, with timestamps and the model",
          [m["role"] for m in c2["items"]] == ["user", "assistant"] and c2["items"][1]["model"] == "ollama/x"
          and all(m["created"] for m in c2["items"]))
    local_memory.rename_conversation(c["id"], "Boiler trouble", D)
    local_memory.add_message(c["id"], "user", "The engineer comes on Tuesday", D)
    check("a name you give it is kept (later messages don't rename it)",
          local_memory.get_conversation(c["id"], D)["title"] == "Boiler trouble")
    try:
        local_memory.rename_conversation(c["id"], "   ", D)
        check("an empty name is refused", False)
    except local_memory.MemoryError_:
        check("an empty name is refused", local_memory.get_conversation(c["id"], D)["title"] == "Boiler trouble")
    check("search finds it by word (word forms too: 'clanking' -> 'clank')",
          [h["conv_id"] for h in local_memory.search_messages("clank boiler", D)][:1] == [c["id"]])
    local_memory.delete_conversation(c["id"], D)
    check("deleted: out of the list and out of search, but in the bin",
          not local_memory.list_conversations(D) and not local_memory.search_messages("boiler", D)
          and [x["id"] for x in local_memory.list_conversations(D, deleted=True)] == [c["id"]])
    check("...and its messages are all still there", local_memory.get_conversation(c["id"], D)["messages"] == 3)
    local_memory.restore_conversation(c["id"], D)
    check("restored: back in the list and in search", local_memory.list_conversations(D)[0]["id"] == c["id"]
          and local_memory.search_messages("boiler", D))
    check("survives a 'restart' (a fresh connection reads the same file)",
          local_memory._READY.clear() is None and local_memory.get_conversation(c["id"], D)["messages"] == 3)

    print("Test 2: long-term memories: saved, duplicates refused, edited, forgotten, restored")
    m, st = local_memory.add_memory("my sister's birthday is on the 14th of March", D)
    check("saved, first letter capitalised", st == "saved" and m["text"].startswith("My sister's birthday"))
    m2, st2 = local_memory.add_memory("  My sister's   birthday is on the 14th of March.", D)
    check("an exact duplicate (spacing/case/punctuation aside) is refused and the existing one returned",
          st2 == "duplicate" and m2["id"] == m["id"] and len(local_memory.list_memories(D)) == 1)
    m3, st3 = local_memory.add_memory("My sister's birthday is on 14th of March", D)
    check("a near-duplicate is refused too", st3 == "similar" and len(local_memory.list_memories(D)) == 1)
    m4, st4 = local_memory.add_memory("My sister's birthday is on 14th of March", D, force=True)
    check("...unless forced (from the page, on purpose)", st4 == "saved" and len(local_memory.list_memories(D)) == 2)
    local_memory.forget_memory(m4["id"], D)
    u = local_memory.update_memory(m["id"], "My sister Ana's birthday is on the 14th of March", D)
    check("edited: new wording, the old wording kept in its history",
          "Ana" in u["text"] and u["history"][0]["text"].startswith("My sister's birthday"))
    try:
        local_memory.restore_memory(m4["id"], D)
        check("restoring a forgotten memory that another one now covers... is allowed when not identical", True)
    except local_memory.MemoryError_:
        check("restoring a forgotten memory that another one now covers... is allowed when not identical", False)
    local_memory.forget_memory(m4["id"], D)
    local_memory.add_memory("The spare key is under the blue pot", D)
    check("search finds a memory by its words", [x["text"] for x in local_memory.search_memories("where's the spare key", D)][:1]
          == ["The spare key is under the blue pot"])
    f = local_memory.forget_memory(m["id"], D)
    check("forgotten: into the bin, out of search", f["deleted_at"] and not local_memory.search_memories("Ana birthday", D)
          and m["id"] in [x["id"] for x in local_memory.list_memories(D, deleted=True)])
    local_memory.restore_memory(m["id"], D)
    check("restored", local_memory.search_memories("Ana birthday", D)[0]["id"] == m["id"])
    dup_id = local_memory.add_memory("Keep the receipts for the van", D)[0]["id"]
    local_memory.forget_memory(dup_id, D)
    local_memory.add_memory("Keep the receipts for the van", D)
    try:
        local_memory.restore_memory(dup_id, D)
        check("restoring a memory that would duplicate a live one is refused", False)
    except local_memory.MemoryError_:
        check("restoring a memory that would duplicate a live one is refused", True)
    for bad in ("", "x" * (local_memory.MAX_MEMORY_CHARS + 1)):
        try:
            local_memory.add_memory(bad, D)
            check(f"refused: {'empty' if not bad else 'too long'}", False)
        except local_memory.MemoryError_:
            check(f"refused: {'empty' if not bad else 'too long'}", True)
    st = local_memory.stats(D)
    check("stats are counts only (no text)", st["memories"] >= 3 and "Ana" not in json.dumps(st) and st["search"] == "fts5")

    print("Test 3: dates in a question")
    today = datetime.date(2026, 10, 18)
    rng = lambda t: local_memory.date_range(t, today)[0]
    check("'on 3 July' -> that day (this year)", rng("what did we discuss on 3 July") == (datetime.date(2026, 7, 3),) * 2)
    check("'on 20 November' -> last year (not the future)", rng("on 20 November")[0] == datetime.date(2025, 11, 20))
    check("'July 3rd, 2025'", rng("July 3rd, 2025") == (datetime.date(2025, 7, 3),) * 2)
    check("'in March' -> the whole month", rng("anything in March") == (datetime.date(2026, 3, 1), datetime.date(2026, 3, 31)))
    check("'yesterday' / 'last week'", rng("yesterday") == (datetime.date(2026, 10, 17),) * 2
          and rng("last week") == (datetime.date(2026, 10, 11), today))
    check("ISO date", rng("2026-01-05") == (datetime.date(2026, 1, 5),) * 2)
    check("no date -> none, text unchanged", local_memory.date_range("the van", today) == (None, "the van"))
    check("the date words are taken out of the search", local_memory.date_range("Dave on 3 July", today)[1] == "Dave")

    print("Test 4: without FTS5, search still works (plain LIKE)")
    D2 = tempfile.mkdtemp(prefix="jarvis-localmem-nofts-")
    saved = dict(local_memory._FTS)
    local_memory._FTS["ok"] = False
    try:
        cc = local_memory.create_conversation(D2)
        local_memory.add_message(cc["id"], "user", "The allotment shed roof leaks", D2)
        local_memory.add_memory("Allotment plot number is 42", D2)
        check("conversations and memories searchable without FTS5",
              local_memory.search_messages("allotment", D2) and local_memory.search_memories("allotment", D2)
              and local_memory.stats(D2)["search"] == "basic")
    finally:
        local_memory._FTS.clear(); local_memory._FTS.update(saved)
        shutil.rmtree(D2, ignore_errors=True)

    print("Test 5: which messages are memory commands (explicit, not guessed)")
    yes = {"remember that Dave prefers email": "remember", "Jarvis, remember: the gate code changed": "remember",
           "Please remember my blood type is O negative": "remember", "remember to renew the passport": "remember",
           "Don't forget that the bins go out on Thursday": "remember",
           "what do you remember about Dave?": "recall", "Do you remember anything about the van?": "recall",
           "show my memories": "recall", "what do you remember": "recall",
           "forget this memory": "forget", "forget memory #12": "forget", "Forget memory 3.": "forget",
           "forget what I said about the van": "forget", "restore memory #4": "restore",
           "find our previous discussion about the boiler": "find",
           "show me everything we've discussed about incidents involving Dave": "find",
           "what did we talk about yesterday?": "find", "have we discussed the allotment?": "find",
           # 2026-10-19: polite requests are still the command
           "can you remember that Dave prefers email": "remember", "Could you please forget memory 3": "forget",
           "I'd like you to remember that the gate code changed": "remember"}
    no = ["remember when we went to Wales?", "Do you remember?", "forget it", "oh forget it, never mind",
          "what's the weather like", "I can't remember where I put my keys", "remember?", "forget about it",
          "remember me to your mother", "find the van insurance note",
          "can you remember what we said about the van", "could you remember when the dentist is"]
    check("these are commands: " + ", ".join(f"{v}" for v in sorted(set(yes.values()))),
          all(local_chat.command_kind(t) == k for t, k in yes.items()))
    wrong = [t for t, k in yes.items() if local_chat.command_kind(t) != k]
    if wrong:
        print("    missed:", wrong)
    check("ordinary talk is not ('forget it', 'remember when...?', questions...)",
          all(local_chat.command_kind(t) is None for t in no))
    bad = [t for t in no if local_chat.command_kind(t)]
    if bad:
        print("    wrongly matched:", bad)
finally:
    shutil.rmtree(D, ignore_errors=True)


# ---- 2. through the server ----------------------------------------------------------------

N = tempfile.mkdtemp(prefix="jarvis-localmem-notes-")
W = tempfile.mkdtemp(prefix="jarvis-localmem-w-")
make_notes(N, [f"Team stand-up notes: {COLLEAGUE} raised his voice at the junior designer",
               "Van insurance renewal is due on the 1st of October",
               "wifi password: CorrectHorse9"])
real = {k: getattr(server, k) for k in ("NOTES_DIR", "GRAPH_DATA_PATH", "load_config")}
real_run = server.subprocess.run
real_urlopen = urllib.request.urlopen
real_opener = local_ai._OPENER
real_premium = premium.call
server.NOTES_DIR, server.GRAPH_DATA_PATH = N, os.path.join(W, "viewer", "graph-data.js")
os.makedirs(os.path.join(W, "viewer"))
server.subprocess.run = lambda cmd, cwd=None, **kw: real_run(cmd, cwd=W, **kw)
server.rebuild_graph()
server.conversation_history.clear()
CONFIG = {}                                         # no OpenRouter key at all
server.load_config = lambda: json.loads(json.dumps(CONFIG))
local_chat.STATE = local_chat._State()

port = [0]
cloud = CloudSpy(real_urlopen, port)
ollama = FakeOllama()
prem_calls = []
urllib.request.urlopen = cloud
local_ai._OPENER = ollama
premium.call = lambda *a, **k: prem_calls.append(1) or ("premium", "anthropic/x")
httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
port[0] = httpd.server_address[1]
threading.Thread(target=httpd.serve_forever, daemon=True).start()


def get(path):
    return json.loads(real_urlopen(f"http://127.0.0.1:{port[0]}{path}", timeout=10).read())


def post(path, payload):
    return json.loads(real_urlopen(urllib.request.Request(
        f"http://127.0.0.1:{port[0]}{path}", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST"), timeout=30).read())


def chat(msg):
    return post("/chat", {"message": msg, "mode": "local"})


def no_cloud(label):
    check(label + " -- and nothing went to a cloud model", not cloud.calls and not prem_calls)


def activity_text():
    try:
        return open(os.path.join(records.store_dir(N), "activity.jsonl"), encoding="utf-8").read()
    except OSError:
        return ""


import contextlib
quiet = io.StringIO()
try:
    with contextlib.redirect_stdout(quiet):
        post("/chat/mode", {"mode": "local"})
    print("Test 6: definition of done -- talk privately, restart, reopen, ask, retrieve")
    r1 = chat(f"Something happened at work: {COLLEAGUE} shouted at me in the {SECRET_CHAT} meeting and I felt humiliated")
    chat("I'm thinking of raising it with HR next week")
    conv_id = r1["conversation"]["id"]
    check("the conversation is saved as it goes (2 exchanges on disk)",
          local_memory.get_conversation(conv_id, N)["messages"] == 4 and r1["provider"] == "local")
    no_cloud("a private chat with no OpenRouter key")
    local_chat.STATE = local_chat._State()          # Jarvis closed and started again: nothing in memory
    lst = get("/local/conversations")
    check("after the restart, the saved conversation is listed", [c["id"] for c in lst["conversations"]] == [conv_id])
    r = post("/local/conversation/open", {"id": conv_id})
    check("reopened: its messages come back and the chat is local", r["ok"] and len(r["conversation"]["items"]) == 4
          and local_chat.mode() == "local" and local_chat.turns() == 2)
    ollama.calls.clear()
    chat("What should I say to HR?")
    msgs = ollama.chats()[-1]["body"]["messages"]
    check("asking again: the earlier turns are back in the brief", SECRET_CHAT in json.dumps(msgs[1:-1]))
    check("the reopened conversation grew (3 exchanges)", local_memory.get_conversation(conv_id, N)["messages"] == 6)
    post("/local/conversation/new", {})
    ollama.calls.clear()
    chat(f"Weeks later: has {COLLEAGUE} done anything like that before?")
    sysm = ollama.last_system()
    check("a NEW conversation retrieves the earlier one: the excerpt is in the brief, with its date",
          SECRET_CHAT in sysm and "Earlier conversation" in sysm and datetime.date.today().strftime("%b %Y") in sysm)
    check("...and the matching note from the notes folder", "raised his voice" in sysm)
    check("...but not the whole notes folder (unrelated notes stay out)", "insurance" not in sysm.lower())
    check("the brief asks the model to cite sources and keep guesses apart from records",
          "say where it came from" in sysm and "if you are guessing" in sysm)
    r = chat(f"Did {COLLEAGUE} ever shout before?")
    check("the reply says what it looked up on this PC", r["sources"]["conversations"]
          and r["sources"]["conversations"][0]["id"] == conv_id)
    check("its own recent turns aren't retrieved again (already in the brief)",
          all(c["id"] == conv_id for c in r["sources"]["conversations"]))
    no_cloud("retrieval")

    print("Test 7: explicit memories by chat command -- Jarvis's own code, works with Ollama stopped")
    ollama.calls.clear()
    ollama.fail = "unreachable"
    r = chat(f"Remember that {COLLEAGUE} was formally warned by HR in October, reference {SECRET_MEMORY}")
    check("'remember that...' saves a memory (no model call needed)", r.get("command") == "remember"
          and r["memory"]["text"].startswith(COLLEAGUE) and not ollama.chats())
    mid = r["memory"]["id"]
    r = chat(f"remember that {COLLEAGUE} was formally warned by HR in October, reference {SECRET_MEMORY}.")
    check("said again: 'already have that', nothing saved twice", r.get("duplicate") is True
          and len(local_memory.list_memories(N)) == 1)
    r = chat(f"What do you remember about {COLLEAGUE}?")
    check("'what do you remember about...' lists it, with its number", r.get("command") == "recall"
          and f"#{mid}" in r["answer"] and SECRET_MEMORY in r["answer"])
    check("...and points at the earlier conversations that mention it", "find our previous discussion" in r["answer"])
    r = chat(f"Show me everything we've discussed about incidents involving {COLLEAGUE}")
    check("'show me everything we've discussed about...' finds the memory, the conversation and the note",
          r.get("command") == "find" and SECRET_MEMORY in r["answer"] and "Earlier conversations" in r["answer"]
          and "Team stand-up" in r["answer"] and conv_id in [c["id"] for c in r["conversations"]])
    check("...with dates, telling your words from Jarvis's", datetime.date.today().strftime("%b %Y") in r["answer"]
          and "you said" in r["answer"])
    r = chat("what did we talk about today?")
    check("by date: 'what did we talk about today?' lists today's messages", r.get("command") == "find"
          and SECRET_CHAT in r["answer"])
    r = chat("Find our previous discussion about the moon landing")
    check("nothing found is said plainly", "can't find anything" in r["answer"])
    check("none of that needed the model (Ollama is 'stopped')", not ollama.chats())
    n_cmd_hits = len(local_memory.search_messages(COLLEAGUE, N, limit=50))
    check("command exchanges are saved but not searched (no echo of a listing as a 'discussion')",
          all("Here's what I have" not in h["snippet"] for h in local_memory.search_messages(COLLEAGUE, N, limit=50))
          and n_cmd_hits >= 2)
    r = chat("forget this memory")
    check("'forget this memory' (just after a listing of one) forgets that one", r.get("changed") == "forgotten"
          and r["memory"]["id"] == mid and not local_memory.list_memories(N))
    check("...into the bin, restorable", get("/local/memories?bin=1")["memories"][0]["id"] == mid)
    r = chat(f"restore memory #{mid}")
    check("'restore memory #N' brings it back", r.get("changed") == "restored" and local_memory.list_memories(N))
    chat(f"remember that {COLLEAGUE} moved to the Leeds office")
    r = chat(f"forget what I said about {COLLEAGUE}")
    check("'forget what I said about X' with two matches forgets nothing and asks which",
          len(local_memory.list_memories(N)) == 2 and "one at a time" in r["answer"])
    r = chat("forget memory #999")
    check("an unknown number: refused, nothing changed", "no memory #999" in r["answer"] and len(local_memory.list_memories(N)) == 2)
    r = chat("oh forget it")
    check("'oh forget it' is just talk (the model's turn), nothing forgotten",
          r.get("command") is None and r.get("local_error") == "unreachable" and len(local_memory.list_memories(N)) == 2)
    check("with Ollama stopped, a normal question shows what the private memory holds",
          "Leeds" in chat(f"Where does {COLLEAGUE} work now?").get("fallback", ""))
    ollama.fail = None
    no_cloud("memory commands")
    act = activity_text()
    check("the activity trail records memory changes by number only, never their words",
          '"local_memory_saved"' in act and '"local_memory_forgotten"' in act and SECRET_MEMORY not in act
          and COLLEAGUE not in act and "Leeds" not in act)

    print("Test 8: the memory panel's routes")
    r = post("/local/memories/add", {"text": "I prefer tea to coffee after 3pm"})
    check("add", r["ok"] and r["status"] == "saved")
    tea = r["memory"]["id"]
    r = post("/local/memories/add", {"text": "I prefer tea to coffee after 3pm"})
    check("add the same again: refused, says which one", r["ok"] is False and f"#{tea}" in r["error"])
    r = post("/local/memories/update", {"id": tea, "text": "I prefer green tea after 3pm"})
    check("edit", r["ok"] and r["memory"]["text"] == "I prefer green tea after 3pm" and r["memory"]["history"])
    check("search", [m["id"] for m in get("/local/memories?q=green%20tea")["memories"]] == [tea])
    r = post("/local/memories/forget", {"id": tea})
    check("forget -> bin", r["ok"] and tea in [m["id"] for m in get("/local/memories?bin=1")["memories"]])
    check("restore", post("/local/memories/restore", {"id": tea})["ok"])
    check("a bad id is refused politely", post("/local/memories/forget", {"id": "abc"})["ok"] is False)
    ollama.calls.clear()
    chat("Which tea do I prefer in the afternoon?")
    check("a saved memory reaches the model's brief when it matters", "green tea" in ollama.last_system()
          and "Saved memory #" in ollama.last_system())

    print("Test 9: conversations: search, rename, delete, restore, memory per conversation")
    r = get("/local/conversations?q=" + urllib.parse.quote("humiliated"))
    check("search by a word in the conversation", [c["id"] for c in r["conversations"]] == [conv_id]
          and r["conversations"][0]["hits"])
    check("search by date", conv_id in [c["id"] for c in get("/local/conversations?q=today")["conversations"]])
    r = post("/local/conversation/rename", {"id": conv_id, "title": "The stand-up incident"})
    check("rename", r["ok"] and {c["id"]: c["title"] for c in get("/local/conversations")["conversations"]}[conv_id]
          == "The stand-up incident")
    post("/local/conversation/open", {"id": conv_id})
    r = post("/local/conversation/delete", {"id": conv_id})
    check("deleting the open conversation: binned, and the next message starts a new one",
          r["ok"] and r["conversation"]["deleted_at"] and local_chat.snapshot()["conversation"] is None)
    ollama.calls.clear()
    chat(f"What happened with {COLLEAGUE} in the meeting?")
    check("a binned conversation is never retrieved", SECRET_CHAT not in ollama.last_system())
    check("...nor listed or searched", conv_id not in [c["id"] for c in get("/local/conversations")["conversations"]]
          and not get("/local/conversations?q=humiliated")["conversations"])
    check("restore", post("/local/conversation/restore", {"id": conv_id})["ok"]
          and conv_id in [c["id"] for c in get("/local/conversations")["conversations"]])
    check("opening a binned or unknown conversation is refused", post("/local/conversation/open", {"id": "nope"})["ok"] is False)
    post("/chat/mode", {"include_memory": False})
    open_id = local_chat.snapshot()["conversation"]["id"]
    ollama.calls.clear()
    chat(f"Tell me about {COLLEAGUE} again")
    sysm = ollama.last_system()
    check("memory off for this conversation: no memories, no earlier chats, no notes in the brief",
          "MEMORY: off" in sysm and SECRET_MEMORY not in sysm and SECRET_CHAT not in sysm and "raised his voice" not in sysm)
    check("...and the setting is saved with the conversation", local_memory.get_conversation(open_id, N)["use_memory"] is False)
    post("/local/conversation/new", {})
    post("/local/conversation/open", {"id": open_id})
    check("reopening it restores its own setting", local_chat.snapshot()["include_memory"] is False)
    post("/chat/mode", {"include_memory": True})

    print("Test 10: restart rules")
    local_chat.STATE = local_chat._State()
    later = datetime.datetime.now().astimezone() + datetime.timedelta(minutes=local_chat.RESUME_MINUTES + 5)
    check("after a long quiet spell, a restart starts a new conversation (the old one stays saved)",
          local_chat.restore(N, now=later) is None and local_chat.snapshot()["conversation"] is None
          and open_id in [c["id"] for c in local_memory.list_conversations(N)])
    local_chat.STATE = local_chat._State()
    d = post("/chat/mode", {"mode": "local"})
    check("a quick restart carries on with the last conversation, and says so",
          d["conversation"] and d["conversation"]["id"] == open_id and "Carrying on with" in d["spoken"])
    post("/chat/mode", {"mode": "cloud"})
    d = get("/chat/mode")
    check("the cloud mode answers its own describe without touching the local store's text",
          d["mode"] == "cloud")

    print("Test 11: the cloud never gets local memories or conversations")
    CONFIG["openrouter_api_key"] = "sk-or-v1-" + "ab" * 32
    cloud.calls.clear()
    with contextlib.redirect_stdout(quiet):
        r = post("/chat", {"message": f"What do you know about {COLLEAGUE} and {SECRET_MEMORY}?", "mode": "cloud"})
    sent = json.dumps(cloud.calls)
    check("a cloud question about the same person reaches the cloud (cloud mode works)",
          r.get("answer") and any(c["url"] == server.OPENROUTER_ENDPOINT for c in cloud.calls))
    check("...but none of the local memory or local conversation text went with it",
          SECRET_CHAT not in sent and "formally warned" not in sent and "Leeds" not in sent and "green tea" not in sent)
    cloud.calls.clear()
    with contextlib.redirect_stdout(quiet):
        server.routines.run("auto_sort", manual=True, notes_dir=N, call_brain=server.tool_brain,
                            load_config=server.load_config, placeholder=server.PLACEHOLDER_KEY)
        server.reviews.build("weekly", notes_dir=N)
    sent = json.dumps(cloud.calls)
    check("the cloud auto-sort and reviews never see them", SECRET_CHAT not in sent and SECRET_MEMORY not in sent)
    check("saving a memory never made a note (nothing for the cloud auto-sort to pick up)",
          not any(SECRET_MEMORY in open(os.path.join(dp, f), encoding="utf-8").read()
                  for dp, _d, fs in os.walk(N) for f in fs if f.endswith(".md")))
    cloud.calls.clear()
    r = post("/chat/carry-over", {"confirmed": "yes"})
    check("carry-over still needs an explicit confirmation (a truthy 'yes' moves nothing)",
          r["ok"] is False and SECRET_CHAT not in json.dumps(server.conversation_history))
    cloud.calls.clear()
    with contextlib.redirect_stdout(quiet):
        r = post("/chat", {"message": f"remember that {SECRET_MEMORY} is the cloud test", "mode": "local"})
    check("a page in local mode: a memory command never reaches the cloud, even with a key configured",
          r.get("command") == "remember" and not cloud.calls)
    r = post("/ask", {"question": f"what do you remember about {COLLEAGUE}", "mode": "local"})
    check("/ask leaves local memory commands to the local chat", r.get("intent") is None)
    d = get("/diag")["local_ai"]
    check("/diag shows memory counts, never a title or a memory's words",
          d["memory"]["memories"] >= 3 and COLLEAGUE not in json.dumps(d) and SECRET_MEMORY not in json.dumps(d))
    del CONFIG["openrouter_api_key"]
    post("/chat/mode", {"mode": "local"})

    print("Test 12: context budget")
    D3 = tempfile.mkdtemp(prefix="jarvis-localmem-budget-")
    try:
        for i in range(30):
            local_memory.add_memory(f"Budget fact {i}: the quarterly budget review for team {i} " + "detail " * 60, D3, force=True)
        cc = local_memory.create_conversation(D3)
        for i in range(30):
            local_memory.add_message(cc["id"], "user", f"Talking about the budget again, round {i}. " + "words " * 80, D3)
        found = {"memories": local_memory.search_memories("budget review", D3, limit=local_chat.RETRIEVE_MEMORIES),
                 "excerpts": local_memory.search_messages("budget review", D3, limit=local_chat.RETRIEVE_EXCERPTS)}
        block = local_chat.memory_block(found)
        check("retrieval takes only a few items, each clipped (not 30 memories / 30 messages)",
              len(found["memories"]) == local_chat.RETRIEVE_MEMORIES and len(found["excerpts"]) == local_chat.RETRIEVE_EXCERPTS
              and len(block) < (local_chat.RETRIEVE_MEMORIES + local_chat.RETRIEVE_EXCERPTS) * (local_chat.ITEM_CHARS + 120))
        hist = [{"role": "user" if i % 2 == 0 else "assistant", "content": "history " * 150} for i in range(24)]
        for ctx in (4096, 8192):
            msgs, info = local_chat.build_messages("What about the budget review?", local_chat.brain.new_state(), hist,
                                                   block, True, ctx)
            est = sum(local_chat._tokens(m["content"]) for m in msgs)
            check(f"{ctx}: the brief fits (≈{est} tokens <= {ctx} - {local_chat.REPLY_RESERVE} kept for the answer)",
                  est <= ctx - local_chat.REPLY_RESERVE)
            check(f"{ctx}: retrieved memory capped at {int(local_chat.MEMORY_SHARE * 100)}% of the room",
                  local_chat._tokens(msgs[0]["content"].split("RELEVANT MEMORY", 1)[1]) <=
                  (ctx - local_chat.REPLY_RESERVE) * local_chat.MEMORY_SHARE + 200)
        small, _ = local_chat.build_messages("q", local_chat.brain.new_state(), hist, block, True, 4096)
        big, _ = local_chat.build_messages("q", local_chat.brain.new_state(), hist, block, True, 8192)
        check("8192 keeps more history than 4096", len(big) > len(small))
    finally:
        shutil.rmtree(D3, ignore_errors=True)

    print("Test 13: saving fails safely")
    real_add = local_memory.add_message
    local_memory.add_message = lambda *a, **k: (_ for _ in ()).throw(sqlite3.OperationalError("disk I/O error"))
    try:
        r = chat("Will this be saved?")
    finally:
        local_memory.add_message = real_add
    check("the answer still arrives, with a plain warning that it wasn't saved",
          r.get("answer") and "couldn't be saved" in (r.get("warning") or ""))
    no_cloud("all local tests")

    print("Test 14: the real notes folder was never touched")
    check("no local_memory.sqlite created or changed in the real notes folder",
          (os.path.exists(REAL_DB) and os.path.getmtime(REAL_DB)) == REAL_DB_BEFORE)
finally:
    httpd.shutdown()
    for k, v in real.items():
        setattr(server, k, v)
    server.subprocess.run = real_run
    urllib.request.urlopen = real_urlopen
    local_ai._OPENER = real_opener
    premium.call = real_premium
    local_chat.STATE = local_chat._State()
    shutil.rmtree(N, ignore_errors=True)
    shutil.rmtree(W, ignore_errors=True)

print(f"\n{PASS} passed, {FAIL} failed")
raise SystemExit(1 if FAIL else 0)
