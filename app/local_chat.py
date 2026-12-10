"""
local_chat.py -- Local AI, the chat, answered by the model on THIS
computer (Ollama, through local_ai.py), chosen by hand in the chat.

  Mode       "cloud" (the default; everything as before) or "local". Picked in
             the chat (the AI selector by the brain chip), runtime only, like a
             brain swap: a restart is back on cloud, and the page says so.
  Private    while local is picked, a chat message goes to local_ai.chat and
             nowhere else. It is enforced where the work is done, not only in
             the page:
               - the /chat request carries the mode the page shows, and local
                 wins if either the page or the server says local (a restart
                 or a second tab can't quietly turn a local message cloud);
               - the local reply is built from a config holding ONLY the
                 "local_ai" block, so no cloud key is even in reach;
               - private() marks the request's thread, and every cloud call
                 in server.py (call_brain, the brain chain, OpenRouter itself)
                 starts with assert_cloud_allowed(), which raises CloudBlocked
                 -- deliberately not a RuntimeError, so no "try the next
                 model" handler can swallow it and carry on;
               - a failure (Ollama stopped, a timeout, the model missing) is
                 an error shown to you, and you stay in local mode. Nothing
                 retries on a cloud model.
  Separate   the local conversation (its turns and its session state) lives
             here and, since, in local_memory.py's private SQLite
             file: it is never written to session.json and never mixed into
             the cloud conversation. Switching to cloud carries nothing over;
             carry_over() copies it only when the request says the user
             confirmed it.
  Saving     a note saved from a chat page in local mode ("remember...",
             "save that", capture mode, /organise filing the last message)
             needs the user's OK first (needs_save_ok): saved notes are sorted
             by the cloud AI later. Refused without it; the page asks once per
             spell in local mode.
  Restart    every local conversation is saved as it goes
             (local_memory.py). After a restart, picking Local carries on
             with the last conversation if it was in use in the last
             RESUME_MINUTES; otherwise a new one starts, and any saved one
             can be reopened (open_conversation).
  Scope      one Jarvis serves one person. (mobile): the mode, the
             open local conversation and its session are per CLIENT -- the
             desktop (every tab on this PC, as before: one shared state, STATE)
             or one paired device (its own state, made on first use). The
             server names the client for each request (use_client / client());
             a phone choosing Local and the desktop choosing Cloud never touch
             each other. Saved conversations and memories are shared: any
             client may reopen one. Within one client a message goes local if
             either its page or that client's state says local, and a page
             told "local" by a reply switches itself to show it.
  Memory     per conversation, on by default ("use memory"). On, the
             local model gets, for each message, the few things local
             retrieval finds for it -- saved memories, excerpts of earlier
             private conversations, and the notes retrieval picks -- never
             whole conversations, the whole notes folder or the diary, with
             passwords/keys/cards hidden first. Off, it sees none of them.
  Commands, answered by Jarvis's own code, no model needed (so they
             work with Ollama stopped): "remember that...", "what do you
             remember about...", "forget this memory" / "forget memory #N",
             "find our previous discussion about..." (command()).
  Context    4096 tokens by default (local_ai's num_ctx; 8192 by setting
             "num_ctx" in the local_ai block). The brief is cut to fit:
             the retrieved memory is capped first, then the oldest turns go,
             then the memory is shortened further.

Persistence only happens when a notes_dir is given (the server always gives
its NOTES_DIR); called without one, this module keeps everything in memory,
as did.

Standard library only.
"""

import contextlib
import datetime
import os
import re
import sqlite3
import threading

import brain
import local_ai
import local_memory

DEFAULT_MODEL = "huihui_ai/qwen3.5-abliterated:9b"
MODES = ("cloud", "local")
MAX_HISTORY_TURNS = 12           # 2026-10-19 (was 6): the token budget, not this cap, decides what fits
SEND_GAP_HOURS = 3              # 2026-10-19: turns before a quiet spell this long aren't sent to the model
REPLY_RESERVE = 768             # tokens kept free for the answer
CHARS_PER_TOKEN = 3.2           # a cautious guess (English text is nearer 4)
MIN_MEMORY_CHARS = 400
KEEP_LAST_MESSAGES = 4          # 2026-10-19: the last two exchanges are kept before retrieved memory
KEEP_FULL_REPLIES = 2           # 2026-10-19: Jarvis's last two replies go in full, older ones shortened
MEMORY_SHARE = 0.4              # the most of the context the retrieved memory may take
CUT_NOTE = "\n(...the rest of the retrieved memory was cut to fit.)"
RESUME_MINUTES = 30             # after a restart, carry on with a conversation used this recently
RETRIEVE_MEMORIES = 4           # per message: saved memories,
RETRIEVE_EXCERPTS = 4           # excerpts of earlier conversations,
RETRIEVE_NOTES = 4              # and notes
ITEM_CHARS = 360                # the most one retrieved item may take

LOCAL_PERSONA = (
    "You are Jarvis, the user's personal assistant: factual, direct and competent.\n" + brain.VOICE_RULES +
    "When the user writes about how they feel, drop the humour: calm, short and non-judgemental. "
    "You are running on the user's own computer; nothing in this conversation leaves it."
)


def persona_for(config=None):
    """The local persona with the user's form of address (2026-10-19)."""
    return brain.CORE_RULES + LOCAL_PERSONA + "\n\n" + brain.address_rule(config)


class CloudBlocked(Exception):
    """A cloud model was about to be called while a local (private) request
    was being handled. Not a RuntimeError on purpose: see the module notes."""


_GUARD = threading.local()


@contextlib.contextmanager
def private():
    """Marks this thread as handling a local request for the duration."""
    _GUARD.depth = getattr(_GUARD, "depth", 0) + 1
    try:
        yield
    finally:
        _GUARD.depth -= 1


def private_if(on):
    return private() if on else contextlib.nullcontext()


def in_private():
    return getattr(_GUARD, "depth", 0) > 0


def assert_cloud_allowed(what="a cloud model"):
    if in_private():
        raise CloudBlocked(f"Refused to send anything to {what}: local mode is on, and local "
                           "conversations never leave this computer.")


# ---- saving a note from a local chat ---------------------------------------------------
# A saved note is an ordinary note: the inbox is sorted by the cloud AI (auto-sort,
# daily, or "sort my inbox"). So a note saved from a page in local mode needs the
# user's OK first; the page asks, and sends "notes_cloud_ok": true with the save.

SAVE_OK_TEXT = ("In local mode I ask before saving a note, sir: saved notes are sorted by the cloud AI "
                "(auto-sort, or when you say \"sort my inbox\"), so a note can leave this computer. "
                "Nothing was saved.")


class SaveNeedsOk(Exception):
    """Not a RuntimeError/ValueError, so no generic handler turns it into a save."""


def needs_save_ok(body):
    """A save from a chat page in local mode, without the user's OK? (The quick
    capture hotkey and clipboard saves don't come from a chat page: unchanged.)"""
    if not isinstance(body, dict):
        return False
    page_mode = body.get("ai_mode") or (body.get("mode") if body.get("mode") in MODES else None)
    return (page_mode == "local" and body.get("source", "typed") in ("typed", "spoken")
            and body.get("notes_cloud_ok") is not True)


# ---- state -------------------------------------------------------------------------

class _State:
    def __init__(self, client=None):
        self.lock = threading.RLock()
        self.client = client
        self.slot = "active" if client is None else f"active:{client}"     # local_memory meta key: the open conversation
        # the desktop starts on Cloud as before; a paired device starts on Local, so the cloud
        # is only ever used from a phone after it is picked there
        self.mode = "cloud" if client is None else "local"
        self.include_memory = True        # memory retrieval on for a new conversation
        self.history = []                 # [{"role", "content"}], the open local conversation's recent turns
        self.session = brain.new_state()
        self.carried = False              # carried over to cloud, not yet used by a cloud turn
        self.conv_id = None               # the open saved conversation (None: a new one starts with the next message)
        self.conv_title = None
        self.restored = set()             # notes folders already checked for a conversation to carry on
        self.last_memories = []           # ids the last memory command saved or showed ("forget this memory")


STATE = _State()                          # the desktop's (and any caller that names no client)
_STATES = {}                              # client id -> _State, for paired devices
_STATES_LOCK = threading.Lock()
_CTX = threading.local()


def use_client(cid):
    """the client this thread's request comes from (None: the desktop).
    The server sets it per request and clears it afterwards."""
    _CTX.client = cid or None


def current_client():
    return getattr(_CTX, "client", None)


@contextlib.contextmanager
def client(cid):
    prev = current_client()
    use_client(cid)
    try:
        yield
    finally:
        use_client(prev)


def _st():
    """The state of the client this thread is serving."""
    cid = current_client()
    if cid is None:
        return STATE
    with _STATES_LOCK:
        st = _STATES.get(cid)
        if st is None:
            st = _STATES[cid] = _State(cid)
        return st


def drop_client(cid):
    """A device was signed out or revoked: forget its in-memory state (saved
    conversations stay saved)."""
    with _STATES_LOCK:
        _STATES.pop(cid, None)


def mode():
    st = _st()
    return st.mode


def is_local(requested=None):
    """Local if the server OR the page says local: the stricter one wins."""
    st = _st()
    return st.mode == "local" or requested == "local"


def set_mode(new_mode, include_memory=None, notes_dir=None):
    st = _st()
    if new_mode not in MODES:
        raise ValueError("mode must be 'cloud' or 'local'")
    with st.lock:
        st.mode = new_mode
        if new_mode == "local":
            restore(notes_dir)
        if include_memory is not None:
            set_memory(include_memory, notes_dir)
    return snapshot()


def set_memory(on, notes_dir=None):
    """Memory retrieval on/off for the open conversation (saved with it)."""
    st = _st()
    with st.lock:
        st.include_memory = on is True
        if notes_dir and st.conv_id:
            try:
                local_memory.set_conversation_memory(st.conv_id, st.include_memory, notes_dir)
            except (local_memory.MemoryError_, sqlite3.Error, OSError):
                pass


def turns():
    st = _st()
    with st.lock:
        return len(st.history) // 2


def reset(notes_dir=None):
    """A new conversation: the open one stays saved; the next message starts another."""
    st = _st()
    with st.lock:
        st.history.clear()
        st.session = brain.new_state(st.session)
        st.carried = False
        st.conv_id, st.conv_title = None, None
        st.last_memories = []
        if notes_dir:
            st.restored.add(notes_dir)
            try:
                if os.path.exists(local_memory.db_path(notes_dir)):     # never creates the store for a cloud-only user
                    local_memory.set_active(None, notes_dir, slot=st.slot)
            except (sqlite3.Error, OSError):
                pass


def snapshot():
    st = _st()
    with st.lock:
        return {"mode": st.mode, "include_memory": st.include_memory, "local_turns": len(st.history) // 2,
                "conversation": {"id": st.conv_id, "title": st.conv_title} if st.conv_id else None}


# ---- Saved conversations ----------------------------------------------------------

def _load(conv, notes_dir):
    """Makes `conv` (a local_memory conversation dict) the open conversation."""
    st = _st()
    msgs = local_memory.recent_messages(conv["id"], notes_dir, limit=MAX_HISTORY_TURNS * 4)
    state = local_memory.conversation_state(conv["id"], notes_dir) or brain.new_state()
    st.history = [{"role": m["role"], "content": m["content"], "at": m.get("created")} for m in msgs]
    st.session = state
    st.conv_id, st.conv_title = conv["id"], conv["title"]
    st.include_memory = conv["use_memory"]
    st.carried = False
    st.last_memories = []


def restore(notes_dir=None, now=None):
    """Once per server start (per notes folder): carry on with the last open
    conversation if it was used in the last RESUME_MINUTES. Returns it or None."""
    st = _st()
    if not notes_dir:
        return None
    with st.lock:
        if notes_dir in st.restored or st.conv_id or st.history:
            return None
        st.restored.add(notes_dir)
        try:
            cid = local_memory.active_id(notes_dir, slot=st.slot) if os.path.exists(local_memory.db_path(notes_dir)) else None
            conv = local_memory.get_conversation(cid, notes_dir, include_deleted=False) if cid else None
        except (sqlite3.Error, OSError):
            return None
        if not conv:
            return None
        try:
            quiet = ((now or datetime.datetime.now().astimezone())
                     - datetime.datetime.fromisoformat(conv["updated"])).total_seconds() / 60
        except (TypeError, ValueError):
            quiet = RESUME_MINUTES + 1
        if quiet > RESUME_MINUTES:
            return None
        _load(conv, notes_dir)
        return conv


def open_conversation(cid, notes_dir):
    """Reopens a saved conversation (and makes it the one new messages go to).
    Returns it with its messages. Raises local_memory.MemoryError_."""
    st = _st()
    conv = local_memory.get_conversation(cid, notes_dir, with_messages=True, include_deleted=False)
    if not conv:
        raise local_memory.MemoryError_("There's no saved conversation with that id (or it's in the bin).")
    with st.lock:
        _load(conv, notes_dir)
        st.restored.add(notes_dir)
        local_memory.set_active(cid, notes_dir, slot=st.slot)
    return conv


def forget_open(cid, notes_dir):
    """After a conversation is deleted: if it was the open one, start afresh."""
    st = _st()
    with st.lock:
        if st.conv_id == cid:
            reset(notes_dir)


def renamed(cid, title):
    st = _st()
    with st.lock:
        if st.conv_id == cid:
            st.conv_title = title


def _save_turn(question, answer, notes_dir, model=None, kind="chat"):
    """Saves one exchange to the open conversation (creating it on the first).
    Returns a warning sentence if it couldn't be saved, else None."""
    st = _st()
    if not notes_dir:
        return None
    try:
        with st.lock:
            if not st.conv_id:
                conv = local_memory.create_conversation(notes_dir, model=model, use_memory=st.include_memory)
                st.conv_id = conv["id"]
            cid = st.conv_id
            local_memory.add_message(cid, "user", question, notes_dir, model=None, kind=kind)
            local_memory.add_message(cid, "assistant", answer, notes_dir, model=model, kind=kind)
            local_memory.save_state(cid, st.session, notes_dir, model=model)
            local_memory.set_active(cid, notes_dir, slot=st.slot)
            st.conv_title = (local_memory.get_conversation(cid, notes_dir) or {}).get("title")
        return None
    except (local_memory.MemoryError_, sqlite3.Error, OSError) as e:
        return (f"This exchange couldn't be saved to your local conversation history ({e.__class__.__name__}); "
                "it's still in this chat until Jarvis restarts.")


def session():
    st = _st()
    with st.lock:
        return st.session


def local_texts():
    """The local turns' text (as the page keeps it: first 400 characters), so a
    history list the page sends to a cloud call can be stripped of them."""
    st = _st()
    with st.lock:
        return {" ".join(str(h.get("content", ""))[:400].split()) for h in st.history}


def strip_local(history):
    """A page-supplied history ([{who, text}] or [{role, content}]) without
    any line that came from the local conversation."""
    known = local_texts()
    if not known:
        return list(history or [])
    out = []
    for h in history or []:
        if not isinstance(h, dict):
            continue
        text = " ".join(str(h.get("text", h.get("content", "")))[:400].split())
        if text not in known:
            out.append(h)
    return out


def carry_over(confirmed):
    """The local turns, to be added to the cloud conversation -- only when the
    request says the user confirmed it. Returns [] otherwise."""
    st = _st()
    if confirmed is not True:
        return []
    with st.lock:
        st.carried = bool(st.history)
        return [dict(h) for h in st.history]


def take_carried():
    """True once after a confirmed carry-over: the next cloud turn keeps it
    even if the cloud conversation is brand new (which otherwise starts clean)."""
    st = _st()
    with st.lock:
        was, st.carried = st.carried, False
        return was


# ---- settings ----------------------------------------------------------------------

def effective_config(config):
    """A config holding ONLY the local_ai block. Picking Local in the chat is
    the opt-in, so a missing block (or a missing "enabled"/"model") means
    "on, with the default model"; an explicit "enabled": false still wins."""
    raw = (config or {}).get("local_ai")
    raw = dict(raw) if isinstance(raw, dict) else {}
    if "enabled" not in raw:
        raw["enabled"] = True
    if not (isinstance(raw.get("model"), str) and raw["model"].strip()):
        raw["model"] = DEFAULT_MODEL
    return {"local_ai": raw}


def settings(config):
    return local_ai.settings(effective_config(config))


def describe(config, health=False, urlopen=None, notes_dir=None):
    """For the page: the mode, the local model, the open conversation and
    (asked) whether the model is ready."""
    st = _st()
    if st.mode == "local":
        restore(notes_dir)
    s = settings(config)
    out = dict(snapshot(), local_model=s["model"], local_model_id=local_ai.model_id(s) if s["model"] else None,
               num_ctx=s["num_ctx"], url=s["url"], local_problems=s["problems"], local_enabled=s["enabled"])
    if health:
        h = local_ai.health(effective_config(config), urlopen=urlopen)
        out["local_status"], out["local_message"] = h["status"], h.get("message")
    return out


# ---- the brief -----------------------------------------------------------------------

def _tokens(text):
    return int(len(text) / CHARS_PER_TOKEN) + 4


def _system(state_text, memory, include_memory, hidden, config=None):
    parts = [persona_for(config),
             "CURRENT SESSION STATE (kept by Jarvis, not by any model):\n" + state_text]
    if include_memory:
        parts.append("RELEVANT MEMORY (found on this PC by Jarvis's own search for this message: memories the user "
                     "asked you to keep, excerpts of earlier private conversations with dates, and a few notes. "
                     "Draw on them only when they matter. When you rely on one, say where it came from, e.g. \"you "
                     "told me on 3 July\", \"your saved memory\", \"your note '...'\". Keep what these records say "
                     "apart from your own inference: if you are guessing or connecting dots, say so. If the user "
                     "asks about something they told you or saved before and nothing here covers it, say you have "
                     "no record of it; never invent one. For advice and general questions, just answer; don't "
                     "mention memory or records):\n"
                     + (memory if memory.strip() else "(nothing saved matches this message)"))
    else:
        parts.append("MEMORY: off for this conversation. Saved memories, earlier conversations and the user's notes "
                     "are not included. If they ask about them, say you can't see them here, and that ticking "
                     "\"use memory\" by the AI selector lets you see the few that match each message.")
    parts.append("AVAILABLE TOOLS: none. You cannot change, save, send or schedule anything; if the user wants a "
                 "change, tell them what to say (e.g. \"remember that...\", \"show all notes in <category>\") and "
                 "Jarvis will do it. If Jarvis has no command for it, say so plainly; never imply it is done.")
    if hidden:
        parts.append("Some private details (passwords, keys, card numbers) were hidden before you saw this; "
                     "say so if it matters.")
    parts.append("REQUIRED OUTPUT: short and direct, usually two or three sentences, in Jarvis's plain voice, plain text; "
                 "a list the user asked for gets every item, one per line.")
    return "\n\n".join(parts)


def since_gap(history, now=None, hours=SEND_GAP_HOURS):
    """The turns after the last quiet spell of `hours` or more (2026-10-19: a chat about
    Jarvis in the morning isn't the context for one about something else in the evening).
    Turns without a time are kept."""
    now = now or datetime.datetime.now().astimezone()
    times = []
    for h in history:
        try:
            times.append(datetime.datetime.fromisoformat(h["at"]) if h.get("at") else None)
        except (TypeError, ValueError):
            times.append(None)
    start, later = 0, now
    for i in range(len(history) - 1, -1, -1):
        t = times[i]
        if t is None:
            continue
        if (later - t).total_seconds() >= hours * 3600:
            start = i + 1
            break
        later = t
    return list(history)[start:]


QUOTE_RE = re.compile(r"[\"“]([^\"”\n]{3,200})[\"”]")


def compact_replies(history, keep=KEEP_FULL_REPLIES):
    """Jarvis's last `keep` replies in full; older ones cut to what they suggested
    (2026-10-19 conversation audit: a 9B model copies the shape of its own earlier
    replies, so a long chat drifted into "To ..., simply reply with: ..." every time).
    The user's messages are never shortened: they carry the facts. No label marks the
    shortened ones: a bracketed note was copied into answers."""
    out, seen = [], 0
    for h in reversed(history):
        if h.get("role") == "assistant":
            seen += 1
            if seen > keep:
                text = h.get("content", "")
                quotes = QUOTE_RE.findall(text)
                if quotes:                              # the suggestion usually comes last
                    short = "Try: " + " / ".join(f"\"{q}\"" for q in quotes[-2:])
                else:
                    short = ((brain._sentences(text) or [""])[0])[:160]
                h = dict(h, content=short)
        out.append(h)
    return out[::-1]


def build_messages(question, state, history, notes_block="", include_memory=False, num_ctx=4096, config=None):
    """The messages for the local model, cut to fit num_ctx. Returns
    (messages, info) where info says what was dropped. config: the user's
    settings, for the form of address."""
    memory, hidden = brain.redact(notes_block or "") if include_memory else ("", 0)
    state_text, n = brain.redact(brain.state_summary(state))
    req, n2 = brain.redact(question)
    hidden += n + n2
    hist = []
    for h in compact_replies(brain.plain_history(list(history)[-MAX_HISTORY_TURNS * 2:])):
        content, _ = brain.redact(h.get("content", ""))
        hist.append({"role": h.get("role", "user"), "content": content})
    budget = max(512, num_ctx - REPLY_RESERVE)
    info = {"dropped_turns": 0, "memory_cut": False}

    def total(mem, hs):
        return _tokens(_system(state_text, mem, include_memory, hidden, config)) + sum(_tokens(h["content"]) for h in hs) + _tokens(req)

    def cut(mem, keep):
        if keep >= len(mem):
            return mem
        info["memory_cut"] = True
        return mem[:max(0, keep - len(CUT_NOTE))].rstrip() + CUT_NOTE

    if include_memory:                                  # the notes get at most ~40% of the room
        memory = cut(memory, int(budget * MEMORY_SHARE * CHARS_PER_TOKEN))
    def drop_oldest(keep):
        nonlocal hist
        while len(hist) > keep and total(memory, hist) > budget:
            hist = hist[2:] if len(hist) >= 2 else []   # the oldest exchange first
            info["dropped_turns"] += 1

    # 2026-10-19 (conversation audit): the last exchanges outrank retrieved memory --
    # "too technical" means nothing without the reply it is about
    drop_oldest(KEEP_LAST_MESSAGES)
    if include_memory and total(memory, hist) > budget:
        over = (total(memory, hist) - budget) * CHARS_PER_TOKEN + 64
        memory = cut(memory, max(MIN_MEMORY_CHARS, int(len(memory) - over)))
    drop_oldest(0)
    msgs = [{"role": "system", "content": _system(state_text, memory, include_memory, hidden, config)}]
    msgs += hist
    msgs.append({"role": "user", "content": req})
    info["estimated_tokens"] = total(memory, hist)
    return msgs, info


# ---- Retrieval: local only, no model ------------------------------------------------

def _day(iso):
    try:
        d = datetime.date.fromisoformat(str(iso)[:10])
    except ValueError:
        return str(iso)[:10]
    return f"{d.day} {d.strftime('%b %Y')}"


def _clip(text, n=ITEM_CHARS):
    t = " ".join(str(text or "").split())
    return t if len(t) <= n else t[:n].rsplit(" ", 1)[0] + "…"


def retrieve(question, notes_dir, rng=None):
    """What the private memory holds for this message: {"memories", "excerpts"}.
    Leaves out what the model already sees (the open conversation's recent turns)."""
    st = _st()
    out = {"memories": [], "excerpts": []}
    if not notes_dir or not os.path.exists(local_memory.db_path(notes_dir)):
        return out
    with st.lock:
        cid, n_recent = st.conv_id, min(len(st.history), MAX_HISTORY_TURNS * 2)    # what is sent at most
    exclude = None
    if cid and n_recent:
        recent = local_memory.recent_messages(cid, notes_dir, limit=n_recent)
        exclude = (cid, recent[0]["id"]) if recent else None
    out["memories"] = local_memory.search_memories(question, notes_dir, limit=RETRIEVE_MEMORIES, rng=rng)
    found = local_memory.search_messages(question, notes_dir, limit=RETRIEVE_EXCERPTS * 3,
                                         exclude_from=exclude, rng=rng)
    # 2026-10-19 (conversation audit): from the open conversation, only what the USER said
    # earlier comes back -- Jarvis's own old lines, out of context, re-planted his mistakes
    out["excerpts"] = [e for e in found if not (cid and e["conv_id"] == cid and e["role"] != "user")][:RETRIEVE_EXCERPTS]
    out["open_conv"] = cid
    return out


def memory_block(found, notes=()):
    """The RELEVANT MEMORY text: saved memories first, then earlier conversations,
    then notes -- the order the budget cut keeps them in. Each item's label and
    text are on separate lines: brain.redact's password rule works line by line."""
    parts = []
    for m in found.get("memories", []):
        parts.append(f"[Saved memory #{m['id']}, {_day(m['created'])}]\n{_clip(m['text'])}")
    for e in found.get("excerpts", []):
        if e["conv_id"] == found.get("open_conv"):
            parts.append(f"[Earlier in THIS conversation, the user said:]\n{_clip(e['snippet'])}")
            continue
        who = "the user said" if e["role"] == "user" else "you (Jarvis) said"
        parts.append(f"[Earlier conversation, {_day(e['created'])}, {who}; titled:]\n{_clip(e['title'], 60)}\n{_clip(e['snippet'])}")
    for n in list(notes)[:RETRIEVE_NOTES]:
        label = "[Note" + ("; NOT current, only what was true before" if n.get("current") is False else "") + "; titled:]"
        parts.append(f"{label}\n{n.get('label', '')}\n{_clip(n.get('excerpt', ''))}")
    return "\n\n".join(parts)


def sources(found, notes=()):
    """What a reply drew on, for the page ("from: ...")."""
    return {"memories": [m["id"] for m in found.get("memories", [])],
            "conversations": [{"id": e["conv_id"], "title": e["title"], "date": e["created"][:10]}
                              for e in found.get("excerpts", [])],
            "notes": [n.get("label") for n in list(notes)[:RETRIEVE_NOTES]]}


def fallback_text(found, notes=()):
    """When the local model can't answer: what the private memory holds anyway."""
    lines = [f"• Saved memory #{m['id']} ({_day(m['created'])}): {_clip(m['text'], 200)}" for m in found.get("memories", [])]
    lines += [f"• \"{e['title']}\", {_day(e['created'])}: {_clip(e['snippet'], 200)}" for e in found.get("excerpts", [])]
    lines += [f"• Note: {n.get('label')}" for n in list(notes)[:RETRIEVE_NOTES]]
    return ("Here's what your private memory holds on that, though:\n" + "\n".join(lines)) if lines else ""


# ---- Explicit memory commands: Jarvis's own code, not the model -----------------------

# 2026-10-19: polite leads too ("can you remember that ...", as the page's POLITE_LEAD_RE);
# NOT_A_SAVE_RE still keeps "can you remember what ..." a question.
_LEAD = re.compile(r"^(?:(?:jarvis|please|ok|okay|so|hey|um|uh|well|right|and|(?:can|could|would|will) (?:you|u)"
                   r"(?: please)?|i'?d like you to|i (?:want|need) you to|go ahead and|kindly)[\s,]+)+", re.I)
REMEMBER_RE = re.compile(r"^(?:remember|keep in mind|don'?t forget)(?:\s*:\s*|\s+that\s+|\s+this\s*[:,]?\s*|\s+)(?P<t>.+)$", re.I | re.S)
NOT_A_SAVE_RE = re.compile(r"^(when|what|how|who|whom|where|why|if|whether|the time|which|anything|me\b)", re.I)
RECALL_RES = [
    re.compile(r"^(?:what|anything)(?: else)? (?:do|did|can) you (?:remember|recall|know|have saved|have stored|keep)"
               r"(?: (?:about|of|on|regarding|concerning|from) (?P<q>.+))?$", re.I),
    re.compile(r"^(?:do|did) you (?:remember|recall)(?: anything)?(?: about)? (?P<q>.+)$", re.I),
    re.compile(r"^(?:show|list|open|what are)(?: me)?(?: all)? (?:my|your|the|our)?\s*(?:saved |long-term |stored )?"
               r"memories(?: (?:about|of|on|regarding) (?P<q>.+))?$", re.I),
]
FIND_RES = [
    re.compile(r"^(?:can you |could you )?(?:find|show|search|search for|look up|list|pull up|bring up|get)(?: me)?(?: all)?"
               r"(?: of)? (?:our |my |the |any |all )?(?:previous |earlier |past |old |last |other )?"
               r"(?:discussions?|conversations?|chats?|talks?)(?: we'?ve had| we had| we have had)?"
               r"(?: (?:about|on|regarding|concerning|involving|from|of|mentioning) (?P<q>.+))?$", re.I),
    re.compile(r"^(?:show me |tell me |list |find )?(?:everything|anything|all|what) (?:else )?(?:that )?"
               r"(?:we'?ve|we have|we|i'?ve|i have|i) (?:ever )?(?:discussed|talked about|chatted about|said|told you|"
               r"mentioned|discuss|talk about|say|tell you)(?: (?:about|regarding|concerning|involving|on))?(?: (?P<q>.+))?$", re.I),
    re.compile(r"^(?:what|when) did (?:we|i) (?:discuss|talk about|chat about|say|tell you|mention)(?: about)?(?: (?P<q>.+))?$", re.I),
    re.compile(r"^have we (?:ever )?(?:discussed|talked about|spoken about|chatted about)(?: about)? (?P<q>.+)$", re.I),
]
FORGET_ID_RE = re.compile(r"^(?:forget|delete|remove|bin)(?: the)? memor(?:y|ies) ?(?:#|no\.? ?|number )?(?P<id>\d+)$|"
                          r"^forget #(?P<id2>\d+)$", re.I)
FORGET_LAST_RE = re.compile(r"^(?:forget|delete|remove|bin) (?:this|that|the last|my last|the latest|the) memory$", re.I)
FORGET_ABOUT_RE = re.compile(r"^forget (?:what i (?:said|told you)|the memor(?:y|ies)|my memor(?:y|ies)|"
                             r"(?:what|everything|anything) you (?:remember|know)) (?:about|of|regarding) (?P<q>.+)$", re.I)
RESTORE_RE = re.compile(r"^(?:restore|bring back|undo forgetting|unforget) memor(?:y|ies) ?(?:#|no\.? ?|number )?(?P<id>\d+)$", re.I)


def _form(text):
    t = " ".join(str(text or "").split()).strip().strip("\"'“”‘’")
    t = _LEAD.sub("", t)
    return re.sub(r"[\s.!?,]+$", "", t).strip()


def _match_q(res, t):
    for rx in res:
        m = rx.match(t)
        if m:
            return (m.group("q") or "").strip()
    return None


def command_kind(text):
    """Which memory command this message is (or None): "remember", "recall",
    "find", "forget", "restore"."""
    raw = " ".join(str(text or "").split()).strip()
    t = _form(raw)
    if not t:
        return None
    m = REMEMBER_RE.match(t)
    if m and not raw.endswith("?") and not NOT_A_SAVE_RE.match(m.group("t").strip()):
        return "remember"
    if FORGET_ID_RE.match(t) or FORGET_LAST_RE.match(t) or FORGET_ABOUT_RE.match(t):
        return "forget"
    if RESTORE_RE.match(t):
        return "restore"
    if _match_q(RECALL_RES, t) is not None:
        return "recall"
    if _match_q(FIND_RES, t) is not None:
        return "find"
    return None


def _full_stop(text):
    return text if re.search(r"[.!?…\"')]$", text) else text + "."


def _memory_line(m):
    return f"#{m['id']} ({_day(m['created'])}): {m['text']}"


def command(question, notes_dir, find_notes=None):
    """Runs a memory command, or returns None if the message isn't one. Never
    calls a model. find_notes(query) -> note nodes, for "find our discussion"
    (the server's own local retrieval). The exchange is saved to the open
    conversation, marked as a command so later searches don't find it twice."""
    st = _st()
    kind = command_kind(question)
    if not kind or not notes_dir:
        return None
    t = _form(question)
    out = {"provider": "local", "mode": "local", "model_used": None, "command": kind, "nodes": []}
    try:
        if kind == "remember":
            out.update(_cmd_remember(REMEMBER_RE.match(t).group("t").strip(), notes_dir))
        elif kind == "forget":
            out.update(_cmd_forget(t, notes_dir))
        elif kind == "restore":
            m = local_memory.restore_memory(RESTORE_RE.match(t).group("id"), notes_dir)
            st.last_memories = [m["id"]]
            out.update(answer=f"Memory #{m['id']} is back, sir: {m['text']}", memory=m, changed="restored")
        elif kind == "recall":
            out.update(_cmd_recall(_match_q(RECALL_RES, t), notes_dir))
        else:
            out.update(_cmd_find(_match_q(FIND_RES, t), notes_dir, find_notes))
    except local_memory.MemoryError_ as e:
        out.update(answer=f"{e} Nothing was changed, sir.", ok=False)
    except (sqlite3.Error, OSError) as e:
        out.update(answer="", error=f"Your private memory couldn't be read or saved just now ({e.__class__.__name__}). "
                                    "Nothing was sent anywhere.")
        return out
    warning = _save_turn(question, out["answer"], notes_dir, kind="command")
    if warning:
        out["warning"] = warning
    return out


def _cmd_remember(text, notes_dir):
    st = _st()
    if re.match(r"^to\s+", text, re.I):
        text = "Remember " + text
    with st.lock:
        cid = st.conv_id
    m, status = local_memory.add_memory(text, notes_dir, source_conv=cid)
    st.last_memories = [m["id"]]
    if status == "duplicate":
        return {"answer": f"I already have that, sir (memory #{m['id']}). I haven't saved it twice.", "memory": m,
                "duplicate": True}
    if status == "similar":
        return {"answer": f"I already have something very close, sir (memory #{m['id']}): \"{m['text']}\". I haven't "
                          "saved it again; edit that one in Memories if the wording should change.", "memory": m,
                "duplicate": True}
    return {"answer": f"Remembered privately, sir (memory #{m['id']}): {_full_stop(m['text'])} It stays on this computer; say "
                      "\"forget this memory\" if that was a mistake.", "memory": m, "changed": "saved"}


def _cmd_forget(t, notes_dir):
    st = _st()
    m = FORGET_ID_RE.match(t)
    target = None
    if m:
        target = int(m.group("id") or m.group("id2"))
    elif FORGET_LAST_RE.match(t):
        if len(st.last_memories) == 1:
            target = st.last_memories[0]
        elif st.last_memories:
            return {"answer": "Which one, sir? Say \"forget memory #N\" with its number: "
                              + ", ".join(f"#{i}" for i in st.last_memories) + "."}
        else:
            return {"answer": "Which memory, sir? Say \"forget memory #N\"; the numbers are in the Memories list, "
                              "or ask \"what do you remember about...\" first."}
    else:
        q = FORGET_ABOUT_RE.match(t).group("q")
        hits = [x for x in local_memory.search_memories(q, notes_dir, limit=8) if x["matched"]]
        if not hits:
            return {"answer": f"I have no saved memory about {q}, sir. Nothing was forgotten."}
        if len(hits) > 1:
            st.last_memories = [x["id"] for x in hits]
            return {"answer": f"{len(hits)} memories mention that, sir; I'll only forget one at a time. Say \"forget "
                              "memory #N\":\n" + "\n".join("• " + _memory_line(x) for x in hits),
                    "memories": hits}
        target = hits[0]["id"]
    mem = local_memory.forget_memory(target, notes_dir)
    st.last_memories = []
    return {"answer": f"Forgotten, sir: memory #{mem['id']} (\"{_clip(mem['text'], 120)}\") is in the bin and won't be "
                      f"used again. Say \"restore memory #{mem['id']}\" if you change your mind.",
            "memory": mem, "changed": "forgotten"}


def _cmd_recall(q, notes_dir):
    st = _st()
    rng, rest = local_memory.date_range(q or "")
    if not (q or "").strip():
        mems = local_memory.list_memories(notes_dir, limit=10)
        st.last_memories = [m["id"] for m in mems]
        if not mems:
            return {"answer": "I haven't been asked to remember anything yet, sir. Say \"remember that...\" and I'll "
                              "keep it, privately, on this computer.", "memories": []}
        return {"answer": f"What I've been asked to remember, sir (newest first{', the first 10' if len(mems) == 10 else ''}):\n"
                          + "\n".join("• " + _memory_line(m) for m in mems), "memories": mems}
    mems = [m for m in local_memory.search_memories(rest, notes_dir, limit=8, rng=rng) if m["matched"] or not rest.strip()]
    chats = local_memory.search_messages(rest, notes_dir, limit=20, rng=rng)
    convs = len({c["conv_id"] for c in chats})
    st.last_memories = [m["id"] for m in mems]
    more = (f"\nOur earlier conversations mention it in {convs} place{'s' if convs != 1 else ''}: say \"find our "
            f"previous discussion about {q}\" to see them.") if chats else ""
    if not mems:
        return {"answer": f"I have no saved memory about {q}, sir.{more}", "memories": []}
    return {"answer": f"About {q}, sir, I remember:\n" + "\n".join("• " + _memory_line(m) for m in mems) + more,
            "memories": mems}


def _cmd_find(q, notes_dir, find_notes):
    st = _st()
    rng, rest = local_memory.date_range(q or "")
    if not (q or "").strip():
        convs = local_memory.list_conversations(notes_dir, limit=8)
        if not convs:
            return {"answer": "There are no saved local conversations yet, sir."}
        return {"answer": "Our most recent conversations, sir (open one from Chats):\n"
                          + "\n".join(f"• \"{c['title']}\", {_day(c['updated'])} ({c['messages']} messages)" for c in convs),
                "conversations": [{"id": c["id"], "title": c["title"], "date": c["updated"][:10]} for c in convs]}
    mems = [m for m in local_memory.search_memories(rest, notes_dir, limit=6, rng=rng) if m["matched"] or not rest.strip()]
    chats = local_memory.search_messages(rest, notes_dir, limit=10, rng=rng)
    notes = []
    if find_notes and rest.strip():
        try:
            notes = list(find_notes(rest))[:5]
        except Exception:                      # noqa: BLE001 -- notes are a bonus here, never a failure
            notes = []
    if not (mems or chats or notes):
        return {"answer": f"I can't find anything about {q} in our conversations, your saved memories or your notes, sir."}
    lines = [f"Here's what I have on {q}, sir:"]
    if mems:
        lines.append("Saved memories:")
        lines += ["• " + _memory_line(m) for m in mems]
    if chats:
        lines.append("Earlier conversations:")
        for c in chats:
            who = "you said" if c["role"] == "user" else "I said"
            lines.append(f"• \"{c['title']}\", {_day(c['created'])}, {who}: {_clip(c['snippet'], 220)}")
    if notes:
        lines.append("Notes:")
        lines += [f"• {n.get('label')}" for n in notes]
    st.last_memories = [m["id"] for m in mems]
    seen, convs = set(), []
    for c in chats:
        if c["conv_id"] not in seen:
            seen.add(c["conv_id"])
            convs.append({"id": c["conv_id"], "title": c["title"], "date": c["created"][:10]})
    return {"answer": "\n".join(lines), "memories": mems, "conversations": convs,
            "nodes": [n.get("id") for n in notes if n.get("id") is not None]}


# ---- one turn ----------------------------------------------------------------------------

def reply(config, question, notes=(), notes_block="", chat_fn=None, urlopen=None, fix=None, notes_dir=None, documents_block=""):
    """One local answer. notes: the retrieval nodes behind notes_block (only
    used when memory is on). notes_dir: where the conversation is
    saved and the private memory searched; None keeps the memory-only
    behaviour. Returns a dict for the /chat reply; raises local_ai.LocalAIError
    when the local model couldn't answer (the caller shows it -- there is no
    fallback; the error carries .found, what the private memory held). fix(answer,
    notes) -> the answer to keep (e.g. a false "I've saved it" replaced). Never
    touches a cloud model."""
    st = _st()
    cfg = effective_config(config)
    s = local_ai.settings(cfg)
    restore(notes_dir)
    with st.lock:
        include = st.include_memory
    found = {"memories": [], "excerpts": []}
    warning = None
    if include:
        try:
            found = retrieve(question, notes_dir)
        except (sqlite3.Error, OSError) as e:
            warning = f"I couldn't search your private memory just now ({e.__class__.__name__})."
        block = memory_block(found, notes) if notes_dir else notes_block
    else:
        notes, block = (), ""
    with st.lock:
        state = brain.before_turn(dict(st.session), question, list(notes))
        history = since_gap(st.history)
        if st.history and not history:                  # a quiet spell: the old thread is background no more
            state = brain.before_turn(brain.new_state(st.session), question, list(notes))
    if documents_block:                             # Documents the local model may read (documents.py)
        block, include = (block + "\n\n" + documents_block).strip(), True
    messages, info = build_messages(question, state, history, block, include, s["num_ctx"], config=config)
    try:
        with private():
            fn = chat_fn or local_ai.chat_detail
            d = fn(cfg, messages, urlopen=urlopen) if urlopen else fn(cfg, messages)
    except local_ai.LocalAIError as e:
        e.found = fallback_text(found, notes) if include else ""
        raise
    answer = brain.tidy_reply(fix(d["answer"], notes) if fix else d["answer"])     # same tone net as the cloud
    with st.lock:                                   # This device's own state, not the desktop's
        at = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
        st.history += [{"role": "user", "content": question, "at": at}, {"role": "assistant", "content": answer, "at": at}]
        del st.history[:-MAX_HISTORY_TURNS * 4]       # a little more than is ever sent
        st.session = brain.after_turn(state, answer, d.get("model"), None, persist=False)
    saved = _save_turn(question, answer, notes_dir, model=d.get("model"))
    out = {"answer": answer, "model_used": d.get("model"), "provider": "local", "mode": "local",
           "memory": include, "nodes": [n.get("id") for n in notes],
           "local": {k: d.get(k) for k in ("prompt_tokens", "reply_tokens", "load_s", "total_s", "tokens_per_s")},
           "trimmed": info, "conversation": snapshot()["conversation"]}
    if include and notes_dir:
        out["sources"] = sources(found, notes)
    if warning or saved:
        out["warning"] = " ".join(w for w in (warning, saved) if w)
    return out
