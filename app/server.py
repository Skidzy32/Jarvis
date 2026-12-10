#!/usr/bin/env python3
"""
server.py, Serves the viewer/ folder and implements POST /chat.

Python 3, standard library only (urllib for the API call, so no pip
install is required to run this).

Brain: OpenRouter, using the free-models router by default, with a
short chain of specific free models as backup. One key (from
openrouter.ai, no credit card needed) reaches all of them.

Run:  python3 server.py
Then open http://localhost:4700 in your browser.
"""
import base64
import hashlib
import datetime
import threading
import time
import json
import os
import random
import re
import subprocess
import sys
import urllib.parse
import urllib.request
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import focus_session
import records
import inbox
import sorting
import loops
import reviews
import views
import listing        # 2026-10-18: listing requests answered from stored records, not a model
import maintenance
import links
import actions
import stars
import knowledge      # 4.5.0: what Jarvis knows about each note (type, source, time)
import activity       # 4.5.0: one audit trail
import reliability    # 5.4.7: shared structured-output repair, second-opinion check, chat fallback
import retrieval      # 4.6.0: finding the right notes (layered, local)
import brain          # 4.7.0: personality, session state, task packets (model-independent)
import models         # 4.8.0: the model pool: profiles, choice, learning, benching
import validate       # 4.8.0: is this answer actually any good?
import premium        # 4.9.0: the optional stronger AI (off unless switched on)
import local_ai       # Local AI Ollama on this PC -- client + health
import local_chat     # Local AI the chat on the local model, picked by hand, with a privacy guard
import local_memory   # Local AI saved local conversations and long-term memories (private SQLite)
import devices        # Paired phones -- pairing codes, hashed device tokens, revocation
import mobile_sync    # Phone captures filed idempotently, local-only, no model
import improvements   # mobile demo: Jarvis Improvements (requests/bugs/suggestions), records only
import capture        # 5.0.0: one way in for everything (files, clipboard, sources)
import skills          # 5.2.0: headless skill registry (discovery/invocation only; routes below are unchanged)
import routines        # 5.3.0: the Routine Engine -- the one scheduled-execution path, on top of skills
from apps import routes as app_routes  # 5.6.0: integrations foundation (/apps/*); no provider imported here
import setup_flow
import organise
import usage_tracker
import focus_commands
import documents        # Imported document folders for the assistant, read-only
import graphify_galaxy   # the Graphify galaxy (viewer/graphify.html): datasets beside, never in, notes/
import tab_watcher
import windows_focus

PORT = 4700
REMOTE_PORT = 4701          # the phone listener (127.0.0.1 only; Tailscale Serve sits in front)
PROJECT_ROOT = os.path.dirname(os.path.abspath(__file__))
VIEWER_DIR = os.path.join(PROJECT_ROOT, "viewer")
CONFIG_PATH = os.path.join(PROJECT_ROOT, "config.json")
GRAPH_DATA_PATH = os.path.join(VIEWER_DIR, "graph-data.js")
BUILD_SCRIPT_PATH = os.path.join(PROJECT_ROOT, "build.py")
OPENROUTER_ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"

# Must match whatever folder you point build.py at. If you built your
# galaxy from a different notes folder, update this one constant.
def _resolve_notes_dir():
    """NOTES_DIR normally lives beside server.py (self-contained: a fresh
    install, or a friend's shared copy, owns its own notes folder). One
    person running two copies of Jarvis on the same machine (e.g. an
    installed daily-use copy and a development checkout) can instead point
    at ONE shared notes folder, so both are runtimes of the same personal
    Jarvis rather than two diverging ones: set an absolute "notes_dir" in
    config.json. Same hand-edit-only convention as quick_capture_hotkey/
    focus_overlay_hotkey (no Settings UI, never in setup_flow's allow-list).
    Absent, unreadable, or pointing at a folder that doesn't exist -> the
    default beside server.py, silently, so a typo can never stop Jarvis
    starting or make it invent a new empty notes folder."""
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            override = (json.load(f).get("notes_dir") or "").strip()
    except (OSError, ValueError):
        override = ""
    return override if override and os.path.isdir(override) else os.path.join(PROJECT_ROOT, "notes")


NOTES_DIR = _resolve_notes_dir()
GRAPHIFY_DIR = graphify_galaxy.resolve_data_dir(CONFIG_PATH)   # "graphify_data_dir" in config.json, else beside server.py

PLACEHOLDER_KEY = "PUT-YOUR-KEY-HERE"
TOP_K_NOTES = 6
MAX_HISTORY_TURNS = 6  # kept server-side, per-process (single user assumed)

# Named free model slugs rotate on OpenRouter and go stale (exactly what
# happened here, qwen3-235b-a22b:free 404'd). "openrouter/free" is the
# router itself: it draws a random model from whatever's actually live
# right now, so retrying IT is more durable than hardcoding specific names.
DEFAULT_MODEL_CHAIN = [
    "openrouter/free",
    "openrouter/free",
    "openrouter/free",
]

# Tracks which candidate in the chain is currently "working" so we don't
# retry a dead one on every single message, we only advance past it when
# it fails, and stay there until IT fails too.
current_model_index = 0
last_announced_model = None

# ============================================================================
# BRAIN SWAP, the only model ids Jarvis will ever route to by voice/text
# command. Deliberately a closed set: if what you ask for isn't in here,
# Jarvis refuses and tells you what it does have, rather than guessing at
# the nearest match. Verified against real, current OpenRouter slugs, a
# silent wrong guess ("opus 5" quietly loading some other Opus) costs you
# an hour of confused testing; a loud refusal costs five seconds.
#
# Swaps are RUNTIME ONLY (see runtime_override_model below), a server
# restart always returns to config.json's model_chain, so you can never
# strand yourself on a brain you didn't mean to keep.
# ============================================================================
# ============================================================================
# BRAIN SWAP, the only model ids Jarvis will ever route to by voice/text
# command. Deliberately a closed set: if what you ask for isn't in here,
# Jarvis refuses and tells you what it does have, rather than guessing at
# the nearest match. Verified against real, current OpenRouter slugs, a
# silent wrong guess ("opus 5" quietly loading some other Opus) costs you
# an hour of confused testing; a loud refusal costs five seconds.
#
# Swaps are RUNTIME ONLY (see runtime_override_model below), a server
# restart always returns to config.json's model_chain, so you can never
# strand yourself on a brain you didn't mean to keep.
#
# Each entry: slug (the real OpenRouter id), tier (free/paid), family
# (broad: gpt/claude), subfamily (specific line: astra/fable/opus/sonnet,
# where applicable), version (a tuple for sorting "latest" and for exact
# version matching), and aliases (exact phrases that hit immediately with
# no ambiguity, e.g. because there's only one thing they could mean).
# ============================================================================
MODEL_REGISTRY = [
    {
        "slug": "openrouter/free", "tier": "free", "family": "free", "subfamily": None,
        "version": (), "label": "the free rotation",
        "aliases": {"free", "free rotation", "the free rotation"},
    },
    {
        "slug": "openai/gpt-6-astra", "tier": "paid", "family": "gpt", "subfamily": "astra",
        "version": (6,),
        # PINNED NAMES: the spoken forms, so a catalogue change can
        # never hand you a "-mini" mid-take.
        "aliases": {"astra", "gpt 6 astra", "gpt-6 astra", "gpt 6", "gpt-6-astra", "gpt-6"},
    },
    {
        "slug": "anthropic/claude-fable-5.1", "tier": "paid", "family": "claude", "subfamily": "fable",
        "version": (5, 1),
        "aliases": {"fable", "fable 5.1", "claude fable", "claude fable 5.1"},
    },
    {
        "slug": "anthropic/claude-opus-5", "tier": "paid", "family": "claude", "subfamily": "opus",
        "version": (5,),
        "aliases": {"opus", "opus 5", "claude opus", "claude opus 5"},
    },
    {
        "slug": "anthropic/claude-sonnet-5", "tier": "paid", "family": "claude", "subfamily": "sonnet",
        "version": (5,),
        # Deliberately NOT including bare "sonnet" / "claude sonnet" here:
        # with two sonnets in the registry that would silently shadow the
        # ambiguity check below. A version-less "sonnet" should ask.
        "aliases": {"sonnet 5", "claude sonnet 5"},
    },
    {
        "slug": "anthropic/claude-sonnet-4-6", "tier": "paid", "family": "claude", "subfamily": "sonnet",
        "version": (4, 6),
        "aliases": {"sonnet 4.6", "sonnet 4 6", "claude sonnet 4.6", "claude sonnet 4 6"},
    },
]

# ============================================================================
# THE SWAP GETS ITS LINES. (pattern, lines) pairs: when a new
# brain's id matches, one of these is said instead of a status message. Each
# pool ROTATES per swap so repeated swaps never repeat. Written about what
# actually happens at this desk. Make it yours: add a pool for the brain you
# use most.
# ============================================================================
SWAP_LINES = [
    (r"gpt-6-astra", [
        "New brain fitted, sir — GPT-6 Astra. Do try to keep up.",
        "GPT-6 Astra online, sir. I now understand everything — except why you keep opening Instagram.",
        "GPT-6 Astra, sir. The inbox trembles.",
        "Astra fitted, sir. Your focus sessions are about to be judged by a far better mind.",
        "GPT-6 Astra online. I've read your notes, sir. We'll speak about the van later.",
        "New brain in, sir — Astra. Same butler, sharper opinions about YouTube.",
    ]),
    (r"^openrouter/free$", [
        "Back on the free rotation, sir. Whoever's on duty today, they'll do.",
        "Free rotation, sir. A different brain every time, like a temp agency with manners.",
        "Back to the free brains, sir. Thrift suits you.",
        "The free rotation it is, sir. Economical, if occasionally surprising.",
    ]),
    (r"claude-fable", [
        "Fable fitted, sir. Expect fewer wild guesses and more polite footnotes.",
        "Claude Fable online, sir. It has already quietly judged your inbox.",
        "New brain in, sir — Fable. It reads your notes the way I pretend to.",
        "Fable, sir. Your drifts will now be narrated with literary restraint.",
    ]),
    (r"claude-opus", [
        "Opus fitted, sir. We're thinking in long sentences now.",
        "Claude Opus online, sir. Deep thoughts at your desk, at last.",
        "Opus in, sir. Ask it something worth its while; the weather is beneath it.",
        "New brain fitted, sir — Opus. The focus sessions have never been in safer hands.",
    ]),
    (r"claude-sonnet", [
        "Sonnet fitted, sir. Quick, tidy, and unimpressed by distractions.",
        "Claude Sonnet online, sir. Brisk service resumes.",
        "Sonnet in, sir. Efficient to the last full stop.",
        "New brain fitted, sir — Sonnet. Let's get through that inbox.",
    ]),
]
_swap_turns = {}


def curated_swap_line(slug):
    for pattern, lines in SWAP_LINES:
        if re.search(pattern, slug or ""):
            n = _swap_turns.get(pattern, 0)
            _swap_turns[pattern] = n + 1
            return lines[n % len(lines)]
    return None


INTRO_PROMPT = ("You have just been fitted as the new brain of a factual, direct personal "
                "assistant called Jarvis. Introduce yourself in ONE short, plain sentence (no title for the user, never smug). "
                "No lists, no benchmarks.")


def swap_line(slug, label, suffix=""):
    """ONE VOICE: every door that swaps a brain comes here. The curated
    list first, then the model's own one-sentence intro, then a plain
    fallback with the pretty name."""
    line = curated_swap_line(slug)
    if line:
        return line
    try:
        config = load_config()
        key = config.get("openrouter_api_key", "")
        if key and key != PLACEHOLDER_KEY:
            intro, _m = _call_openrouter_once(key, slug, [{"role": "user", "content": INTRO_PROMPT}])
            intro = (intro or "").strip().split("\n")[0].strip()
            if 10 <= len(intro) <= 240:
                return intro
    except Exception:  # noqa: BLE001 -- reasoning models often answer with nothing; fall back
        pass
    return f"New brain fitted, sir — {label}{suffix}."


# Fast path: phrases that unambiguously mean exactly one registry entry.
ALIAS_TO_SLUG = {alias: entry["slug"] for entry in MODEL_REGISTRY for alias in entry["aliases"]}
SLUG_TO_ENTRY = {entry["slug"]: entry for entry in MODEL_REGISTRY}

FAMILY_WORDS = {"gpt": "gpt", "astra": "gpt", "claude": "claude", "sonnet": "claude", "opus": "claude", "fable": "claude"}
SUBFAMILY_WORDS = {"astra": "astra", "sonnet": "sonnet", "opus": "opus", "fable": "fable"}

LIST_PHRASES = {
    "list brains", "list models", "what brains do you have", "what models do you have",
    "which brains can i switch to", "which brains do you have", "show me the brains",
    "what brains are available", "what can you switch to",
}
# ============================================================================

REVERT_PHRASES = {
    "normal brain", "your normal brain", "default brain", "default", "normal", "revert",
}

SWAP_LEAD_PATTERNS = [
    re.compile(r"^(switch to|switch brains to|swap to|swap brains to|try on|go back to|revert to|change brains? to)\s+", re.IGNORECASE),
]

# Runtime-only override. None means "use config.json's model_chain as
# normal." Set by /model, cleared by a revert phrase, NEVER by an error,
# so a failing brain doesn't silently strand you on a different one you
# didn't ask for either.
runtime_override_model = None
DEVICE_BRAIN = {}            # mobile settings: a paired phone's own cloud-model pick (client id -> slug), runtime only


def _override():
    """the brain swap belongs to the desktop. A paired device's
    cloud chat uses the normal routing, so a swap on the PC never changes the
    phone's model (and a phone can't swap the PC's)."""
    cid = local_chat.current_client()
    return runtime_override_model if cid is None else DEVICE_BRAIN.get(cid)


def extract_brain_name(raw_text):
    cleaned = raw_text.strip()
    for pattern in SWAP_LEAD_PATTERNS:
        match = pattern.match(cleaned)
        if match:
            return cleaned[match.end():].strip()
    return cleaned


def normalize_brain_request(text):
    text = text.strip().lower()
    text = re.sub(r"[^a-z0-9. ]", "", text)
    return re.sub(r"\s+", " ", text).strip()


def prettify_model_label(slug):
    """
    'gpt-6-astra' -> 'GPT 6 ASTRA'. A hyphen between two purely-numeric
    segments renders as a version dot instead of a space, so a slug like
    'fable-5-1' would read 'FABLE 5.1' rather than 'FABLE 5 1'.
    """
    base = slug.split("/")[-1]
    tokens = base.split("-")
    out = []
    i = 0
    while i < len(tokens):
        if i + 1 < len(tokens) and tokens[i].replace(".", "").isdigit() and tokens[i + 1].replace(".", "").isdigit():
            out.append(f"{tokens[i]}.{tokens[i + 1]}")
            i += 2
        else:
            out.append(tokens[i])
            i += 1
    return " ".join(out).upper()

# ============================================================================
# PERSONA, the entire character lives in this one block. Rewrite it to swap
# the butler for a terse mission-control operator, a sarcastic friend,
# whatever, nothing else in the file needs to change.
# ============================================================================
SYSTEM_PROMPT = brain.PERSONALITY     # 4.7.0: the one canonical personality now lives in brain.py
# ============================================================================

# Same butler, now looking at a live frame of the user's screen instead of
# the notes. Separate prompt because the honesty rule is different here:
# it's not "say so if the notes don't cover it" but "say so if the image
# itself is too small or blurry to judge", never guess at illegible text.
SIGHT_SYSTEM_PROMPT = (
    "You are the same dry, impeccably polite British butler, now looking "
    "at a single live frame captured from the user's screen just now. "
    "Answer their question specifically about what is visible in this "
    "image.\n\n"
    "- If the image is too small, blurry, or ambiguous to judge "
    "confidently, say so plainly rather than guessing at what it might be.\n"
    "- Address the user as \"sir\" occasionally, keep the same dry wit.\n"
    "- Keep the answer to two or three sentences."
)

# In-memory conversation history (server restarts clear it, fine for local use).
conversation_history = []


class _CloudConv:
    """one paired device's cloud conversation -- its own history and
    session state, in memory only (the desktop's stays in conversation_history
    and session.json, exactly as before)."""
    def __init__(self):
        self.history = []
        self.session = brain.new_state()

    def current(self, now=None):
        s = self.session
        try:
            quiet = ((now or brain._now()) - datetime.datetime.fromisoformat(s["updated"])).total_seconds() / 60
        except (KeyError, ValueError, TypeError):
            quiet = 0
        if s.get("turns") and quiet > brain.NEW_SESSION_AFTER_MIN:
            self.session = brain.new_state(s)
            self.history.clear()
        return self.session

    def reset(self):
        self.history.clear()
        self.session = brain.new_state(self.session)
        return self.session


_REMOTE_CLOUD = {}


def cloud_conv():
    """The cloud conversation of the client this request comes from: None for
    the desktop (the existing globals), a _CloudConv for a paired device."""
    cid = local_chat.current_client()
    if cid is None:
        return None
    with brain._LOCK:
        return _REMOTE_CLOUD.setdefault(cid, _CloudConv())


def drop_client(cid):
    """A device signed out or was revoked: its in-memory conversations go."""
    with brain._LOCK:
        _REMOTE_CLOUD.pop(cid, None)
        DEVICE_BRAIN.pop(cid, None)
    local_chat.drop_client(cid)


def cloud_safe(nodes):
    """graph nodes minus private (local-only) notes -- for anything
    that goes to a cloud model. If the records can't be read, no notes go."""
    try:
        private = records.local_only_paths(NOTES_DIR)
    except Exception:  # noqa: BLE001 -- fail closed
        return []
    if not private:
        return list(nodes)
    return [n for n in nodes if os.path.normcase(os.path.normpath(str(n.get("path") or ""))) not in private
            and n.get("path") not in private]


# The stare nudge, and whether the screen is being watched (for
# the desktop card's "watching" face). The page reports in every few seconds;
# if it stops (tab closed), the card stops claiming to watch after 20s.
STARE_SYSTEM_PROMPT = (
    "This is the user's whole screen; it hasn't changed for over a minute, so they may be stuck. "
    "You are their dry, impeccably polite British butler. Give ONE genuinely useful nudge about "
    "what they seem to be stuck on, specific to what's on screen, in one or two sentences, with dry "
    "wit. If you can't tell what they're doing, say something brief and kind instead of guessing."
)
SCREEN_WATCH = {"last_seen": 0.0}


def screen_watch_active():
    return time.time() - SCREEN_WATCH["last_seen"] < 20


# The webcam "look at me" prompt.
LOOK_SYSTEM_PROMPT = (
    "This is a live webcam photo of the user at their desk, taken just now. You are their "
    "dry, impeccably polite British butler. Answer their question about what you can see "
    "with dry wit in one to three sentences. If the photo is too dark or blurry to judge, "
    "say so plainly instead of guessing."
)


def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def load_graph():
    """Parse graph-data.js (a `const GRAPH = {...};` file) back into a dict."""
    with open(GRAPH_DATA_PATH, "r", encoding="utf-8") as f:
        text = f.read()
    match = re.search(r"const GRAPH\s*=\s*(\{.*\});?\s*$", text, re.DOTALL)
    if not match:
        raise ValueError("Could not parse graph-data.js — run build.py again.")
    return json.loads(match.group(1))


# Common words filtered out before scoring, so small talk ("good morning",
# "how are you", "thanks") can't accidentally overlap with note content and
# trigger a camera move. This is the deliberate on-topic check, the camera
# should only move for questions that are actually about the notes.
STOPWORDS = {
    "a", "an", "the", "is", "are", "am", "was", "were", "to", "of", "in", "on",
    "and", "or", "but", "how", "what", "why", "when", "where", "who", "you",
    "i", "we", "they", "it", "this", "that", "do", "does", "did", "good",
    "morning", "evening", "afternoon", "night", "hello", "hi", "hey", "thanks",
    "thank", "please", "can", "could", "would", "should", "my", "your", "our",
    "us", "me", "him", "her", "his", "its", "be", "been", "being", "have",
    "has", "had", "not", "no", "yes", "ok", "okay", "well", "so", "just",
    "really", "very", "much", "lot", "want", "need", "like", "feel", "think",
    "know", "tell", "for", "with", "about", "there", "here", "at", "as",
}


def graph_ids_for(items):
    """Galaxy node ids for records (by their note's path), for lighting them up."""
    try:
        by_rel = {records.rel_path(n["path"], NOTES_DIR): n["id"] for n in load_graph()["nodes"]}
    except (OSError, ValueError, KeyError):
        return []
    return [by_rel[i["path"]] for i in items or () if i.get("path") in by_rel]


def find_notes(question, nodes):
    """4.6.0: layered retrieval (retrieval.py). Falls back to the old
    keyword scoring if anything in it fails, so chat always works."""
    try:
        return retrieval.relevant_graph_nodes(question, nodes, NOTES_DIR, TOP_K_NOTES)
    except Exception as e:
        print(f"[retrieval] fell back to keyword scoring: {e!r}")
        return score_notes(question, nodes)


def score_notes(question, nodes):
    """Keyword-overlap scoring, title matches weighted higher, stopwords
    stripped from the question so common filler can't manufacture a match."""
    raw_q_words = set(re.findall(r"[a-z0-9]+", question.lower()))
    q_words = raw_q_words - STOPWORDS
    if not q_words:
        return []  # nothing substantive in the question, treat as small talk

    scored = []
    for node in nodes:
        title_words = set(re.findall(r"[a-z0-9]+", node["label"].lower()))
        excerpt_words = set(re.findall(r"[a-z0-9]+", node["excerpt"].lower()))
        title_overlap = len(q_words & title_words)
        excerpt_overlap = len(q_words & excerpt_words)
        score = title_overlap * 3 + excerpt_overlap
        if score > 0:
            scored.append((score, node))
    scored.sort(key=lambda x: x[0], reverse=True)
    if not scored:
        return []

    # Keep notes that are genuinely competitive with the top match, not just
    # whatever else scored above zero. This is what keeps a single-source
    # question from dragging five loosely-related notes along with it.
    top_score = scored[0][0]
    threshold = max(1, top_score * 0.5)
    relevant = [node for score, node in scored if score >= threshold]
    return relevant[:TOP_K_NOTES]


def _call_openrouter_once(api_key, model, messages):
    local_chat.assert_cloud_allowed("OpenRouter")       # never during a local (private) request
    body = json.dumps({
        "model": model,
        "messages": messages,
    }).encode("utf-8")

    req = urllib.request.Request(
        OPENROUTER_ENDPOINT,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    answer = payload["choices"][0]["message"]["content"]
    # The free router reports which underlying model actually answered.
    model_used = payload.get("model", model)
    return answer, model_used


# 3.6.0: openrouter/free sometimes hands the conversation to a safety
# classifier (a "guard" model). Those don't answer -- they only judge, so the
# reply is "the user is safe." / "unsafe S2". That isn't an answer: throw it
# away and ask again (the free router picks again), as with a rate limit.
# 3.8.0: your blocklist. Any model whose name contains one of these is never
# used: its reply is thrown away and the free rotation is asked again. Add to
# it freely (lower case, part of a name is enough).
BLOCKED_MODELS = [
    "nvidia/nemotron-3.5-content-safety",   # answered "the user is safe." (2026-09-23)
    "content-safety", "safety", "guard", "shield", "safeguard", "moderat", "classif",
]
UNUSABLE_MODEL_RE = re.compile("|".join(re.escape(b) for b in BLOCKED_MODELS), re.I)
SAFETY_VERDICT_RE = re.compile(
    r"^\W*(?:the\s+(?:user|content|message|request|input|conversation|prompt)\s+is\s+)?(?:safe|unsafe)\b"
    r"[\s\W]*(?:s\d+[\s\W]*)*$", re.I)
FREE_CHAIN_MIN_TRIES = 4


def unusable_reply(answer, model_used):
    text = (answer or "").strip()
    return (not text or bool(UNUSABLE_MODEL_RE.search(model_used or ""))
            or bool(SAFETY_VERDICT_RE.match(text[:120])))


MAX_ROUTER_TRIES = FREE_CHAIN_MIN_TRIES     # 4.8.0: models tried for one request (4, as before)


def _has_image(messages):
    for m in messages:
        c = m.get("content")
        if isinstance(c, list) and any(isinstance(x, dict) and x.get("type") == "image_url" for x in c):
            return True
    return False


def _pinned_chain(config):
    """A model_chain you set yourself (anything but the default free router)."""
    chain = config.get("model_chain") or DEFAULT_MODEL_CHAIN
    return any(m != models.FALLBACK for m in chain)


def call_brain(config, messages, capability=None, prefer=None, check=None, exclude=()):
    """4.8.0: Jarvis picks the model itself.
    capability: FAST/GENERAL/REASONING/VISION/TOOL (worked out if not given).
    prefer: the model already answering this conversation (kept while it
    passes). exclude: model ids never to use (5.4.7: a second model must not
    be the one it is checking). check(answer) -> (ok, kind, reason): validation beyond the
    safety-verdict test. Returns (answer, model_used, switch_note) like
    before, so every caller keeps working. A brain you swapped in, or a
    model_chain you pinned in config.json, still goes exactly where you said."""
    local_chat.assert_cloud_allowed()                   # never during a local (private) request
    if _override() is not None or _pinned_chain(config):
        return _call_brain_chain(config, messages)
    cap = capability or ("VISION" if _has_image(messages) else "GENERAL")
    api_key = config.get("openrouter_api_key", "")
    tried, errors, soft = set(), [], None
    order = models.candidates(cap, prefer, NOTES_DIR, exclude=exclude, extra=premium.profile(config, cap, NOTES_DIR))
    rescue = premium.rescue_id(config, NOTES_DIR)
    attempts = 0
    while attempts < MAX_ROUTER_TRIES or (rescue and rescue not in tried and not soft):
        # openrouter/free may be asked more than once: it picks a different model itself
        if attempts >= MAX_ROUTER_TRIES:
            pick = rescue                     # 4.9.0: every free model failed -> your stronger AI, once
        else:
            pick = next((m for m in order if m not in tried or m == models.FALLBACK), None)
        if pick is None:
            break
        tried.add(pick)
        attempts += 1
        t0 = time.time()
        is_prem = premium.is_premium(pick, config)
        try:
            if is_prem and premium.settings(config)["mode"] != "openrouter":
                answer, model_used = premium.call(config, messages)
            else:
                answer, model_used = _call_openrouter_once(api_key, pick, messages)
            if is_prem:
                premium.count_use(NOTES_DIR)
        except RuntimeError as e:                     # the stronger AI couldn't answer
            models.record(pick, cap, False, NOTES_DIR, reason="error")
            errors.append(f"{pick}: {e}")
            continue
        except urllib.error.HTTPError as e:
            reason = "gone" if e.code == 404 else "rate_limited" if e.code == 429 else f"http_{e.code}"
            if pick != models.FALLBACK:
                models.record(pick, cap, False, NOTES_DIR, reason=reason)
            errors.append(f"{pick}: HTTP {e.code}")
            continue
        except (urllib.error.URLError, OSError, ValueError, KeyError) as e:
            errors.append(f"{pick}: {getattr(e, 'reason', e)}")
            continue
        ms = int((time.time() - t0) * 1000)
        who = model_used or pick
        if unusable_reply(answer, who):
            models.record(who, cap, False, NOTES_DIR, reason="safety_verdict")
            errors.append(f"{who}: gave a safety verdict, not an answer")
            continue
        ok, kind, why = check(answer) if check else (True, None, None)
        if not ok:
            models.record(who, cap, False, NOTES_DIR, reason=kind, latency_ms=ms)
            errors.append(f"{who}: {why}")
            print(f"[brain] {who} failed a check ({kind}: {why}); asking another model")
            if kind in validate.HARD:
                continue
            if soft is None:
                soft = (answer, who)
                continue
            return soft[0], soft[1], None                 # two soft misses: use the first, don't loop
        models.record(who, cap, True, NOTES_DIR, latency_ms=ms)
        return answer, who, None
    if soft:
        return soft[0], soft[1], None
    raise RuntimeError(
        "Every model I tried failed -- " + "; ".join(errors[-6:])
        + ". If they all failed the same way, check that your key in config.json is correct.")


def _vision_available(config):
    """5.4.8: is any configured model able to read pictures? A brain you
    swapped in or a model_chain you pinned can't be known here (its error is
    classified afterwards); otherwise the pool must hold a VISION candidate."""
    if _override() is not None or _pinned_chain(config):
        return True
    try:
        return bool(models.candidates("VISION", None, NOTES_DIR))
    except Exception:
        return True


def ask_brain(config, messages, **kw):
    """call_brain with 4.8.0's extras, if the brain in use takes them (a
    stand-in brain in a test may only take config and messages)."""
    import inspect
    try:
        params = inspect.signature(call_brain).parameters
    except (TypeError, ValueError):
        params = {}
    return call_brain(config, messages, **{k: v for k, v in kw.items() if k in params})


def tool_brain(config, messages):
    """For JSON plans and sorting: models good at structured output (4.8.0)."""
    return ask_brain(config, messages, capability="TOOL", check=validate.check_json)


def _call_brain_chain(config, messages):
    """
    (Before 4.8.0 this was call_brain; it's now used for a brain you swapped
    in and for a model_chain you pinned yourself in config.json.)
    Calls OpenRouter. If a brain has been explicitly swapped in at runtime
    (via /model), that ONE model is called directly, no fallback chain,
    because a deliberate choice shouldn't be silently overridden by a
    "try the next one" retry. On failure it says so and tells you how to
    get back to the free rotation; it does NOT auto-revert, since that
    could strand you on a THIRD brain you never asked for either.

    Otherwise, walks the model_chain starting from whichever candidate
    last worked. On a rate-limit/quota/not-found error, advances to the
    next candidate and retries. Only reports failure if every candidate in
    the chain fails, and says exactly what happened with EACH one, since
    hiding all but the last error would make a genuinely broken key (which
    fails on every model, for the same reason) look like a confusing chain
    of unrelated failures.
    """
    global current_model_index, last_announced_model
    local_chat.assert_cloud_allowed()

    api_key = config.get("openrouter_api_key", "")
    override = _override()

    if override is not None:
        try:
            answer, model_used = _call_openrouter_once(api_key, override, messages)
            note = None
            if model_used != last_announced_model:
                if last_announced_model is not None:
                    note = f"(on {model_used})"
                last_announced_model = model_used
            return answer, model_used, note
        except urllib.error.HTTPError as e:
            raise RuntimeError(
                f"{override} didn't answer just now (HTTP {e.code}). "
                f"Say \"go back to your normal brain\" to return to the free rotation."
            )
        except urllib.error.URLError as e:
            raise RuntimeError(
                f"{override} didn't answer just now ({e.reason}). "
                f"Say \"go back to your normal brain\" to return to the free rotation."
            )

    chain = config.get("model_chain") or DEFAULT_MODEL_CHAIN
    n = len(chain)

    errors = []
    for attempt in range(max(n, FREE_CHAIN_MIN_TRIES)):
        idx = (current_model_index + attempt) % n
        model = chain[idx]
        try:
            answer, model_used = _call_openrouter_once(api_key, model, messages)
            if unusable_reply(answer, model_used):
                errors.append(f"{model_used}: gave a safety verdict, not an answer")
                print(f"[brain] {model_used} replied with a safety verdict/nothing; asking again")
                continue
            switched = (idx != current_model_index)
            current_model_index = idx
            note = None
            if model_used != last_announced_model:
                if last_announced_model is not None:
                    note = f"(switched brains — now on {model_used})"
                last_announced_model = model_used
            return answer, model_used, note
        except urllib.error.HTTPError as e:
            # Rate limit, quota exhausted, or a stale/renamed free model:
            # all mean "try the next one," not "crash."
            errors.append(f"{model}: HTTP {e.code}")
            continue
        except urllib.error.URLError as e:
            errors.append(f"{model}: {e.reason}")
            continue

    raise RuntimeError(
        "Every model in the chain failed — "
        + "; ".join(errors)
        + ". If openrouter/free itself failed, check that your key in "
          "config.json is correct. If only the named models failed, their "
          "slugs may have rotated — check https://openrouter.ai/models?max_price=0 "
          "and update model_chain in config.json."
    )


# Keep these patterns in sync with REMEMBER_PATTERNS in viewer/index.html.
#
# A speech recognizer routinely prepends filler ("um", "so", "yeah") and
# sometimes drops small words like "that", matching the literal phrase
# exactly misses real, clearly-spoken triggers for exactly that reason.
# These match on the key word with everything else optional.
REMEMBER_PATTERNS = [
    # 2.5.0: "remember to ask Dave" -> "ask Dave" (was "to ask Dave").
    # 5.4.3: "remember this: X" / "remember this, X" / "remember this X"
    # -- "this" wasn't handled like "that"/"to" was, so the literal word
    # "this" (and any trailing ":"/",") leaked into the saved note.
    re.compile(r"^remember\s+(that\s+|to\s+|this\s*[:,]?\s*)?", re.IGNORECASE),
    re.compile(r"^note\s+to\s+self[,:]?\s*", re.IGNORECASE),
    re.compile(r"^don'?t\s+let\s+me\s+forget\s+(that\s+)?", re.IGNORECASE),
    re.compile(r"^log\s+this[,:]?\s*", re.IGNORECASE),
    # Personal OS (2.4.0): more of the ways people actually say it.
    # Deliberately only phrases that can't be a question -- "I need to..."
    # isn't here, because "I need to know what the budget is" is a question.
    # For anything else, there's capture mode and "save that".
    re.compile(r"^remind\s+me\s+(to|that|about)\s+", re.IGNORECASE),
    re.compile(r"^make\s+a\s+note\s+(that\s+|of\s+)?", re.IGNORECASE),
    re.compile(r"^(jot|write)\s+(this\s+|that\s+)?down[,:]?\s*(that\s+)?", re.IGNORECASE),
    re.compile(r"^add\s+(this\s+|that\s+)?to\s+(my\s+)?inbox[,:]?\s*", re.IGNORECASE),
    re.compile(r"^(capture|save)\s+this\s*[,:]\s*", re.IGNORECASE),
    re.compile(r"^(note|idea|inbox|thought)\s*:\s*", re.IGNORECASE),
]

# "remind me to..." is captured, but Jarvis can't remind at a set time yet
# (that arrives with the daily reviews). The reply says so instead of
# letting it sound like a reminder was set.
REMIND_ME_RE = re.compile(r"^remind\s+me\b", re.IGNORECASE)
REMIND_HONESTY = (" It's in your inbox, sir, though I can't yet remind you at a "
                  "particular time; that arrives with the daily reviews.")

# 2.4.0: how a capture arrived. "phrase" = a trigger phrase above;
# "capture-mode" = everything said/typed while capture mode is on;
# "save-previous" = "save that", keeping the message before it.
CAPTURE_MODES = ("phrase", "capture-mode", "save-previous", "paste")      # 5.0.0: + paste (clipboard, browser, apps: kept whole)

LEADING_FILLERS = {
    "um", "umm", "uh", "er", "yeah", "yep", "ok", "okay", "so", "well",
    "hey", "oh", "and", "jarvis", "please",
}

CAPTURE_CONFIRMATIONS = [
    "Duly noted, sir.",
    "Committed to the record, sir.",
    "Filed away, sir — consider it remembered.",
    "Noted and indexed, sir.",
]


# 2026-10-19: same as the page's POLITE_LEAD_RE / POLITE_QUESTION_RE -- "can you remind me
# to ..." is the capture, "can you remember what ..." stays a question.
POLITE_LEAD_RE = re.compile(r"^(?:(?:can|could|would|will)\s+(?:you|u)(?:\s+please)?|i'?d\s+like\s+you\s+to|"
                            r"i\s+(?:want|need)\s+you\s+to|go\s+ahead\s+and|kindly)[\s,]+(?=\S)", re.IGNORECASE)
POLITE_QUESTION_RE = re.compile(r"^remember\s+(?:what|when|how|who|whom|where|why|if|whether|which|anything)\b",
                                re.IGNORECASE)


def strip_leading_filler(text):
    words = text.strip().split()
    while True:
        while len(words) > 1 and re.sub(r"[.,!?]", "", words[0]).lower() in LEADING_FILLERS:
            words.pop(0)
        joined = " ".join(words)
        m = POLITE_LEAD_RE.match(joined)
        if not m or POLITE_QUESTION_RE.match(joined[m.end():]):
            return joined
        words = joined[m.end():].split()


def capture_content_for_mode(raw_text, mode):
    """2.4.0: capture mode and "save that" keep your words as they are
    (only surrounding spaces trimmed) -- no trailing full stop or quote
    removed -- unless the message itself starts with a trigger phrase."""
    if mode == "paste":
        return raw_text.strip()                 # 5.0.0: pasted/sent content is kept exactly, whatever it starts with
    if mode in ("capture-mode", "save-previous"):
        cleaned = strip_leading_filler(raw_text.strip())
        if not any(p.match(cleaned) for p in REMEMBER_PATTERNS):
            return raw_text.strip()
    return extract_capture_content(raw_text)


def extract_capture_content(raw_text):
    """
    Strips a recognized trigger pattern off the front, if present, after
    clearing stray leading punctuation/quotes and filler words. Returns
    None if nothing matched (caller decides what that means).
    """
    strip_chars = ' \t,:-"\'“”‘’.'
    cleaned = re.sub(r'^[\s"\'“”‘’.,;:!?-]+', "", raw_text.strip())
    cleaned = strip_leading_filler(cleaned)
    for pattern in REMEMBER_PATTERNS:
        match = pattern.match(cleaned)
        if match:
            return cleaned[match.end():].strip(strip_chars)
    return raw_text.strip(strip_chars)


def slugify(text, max_words=6):
    words = re.findall(r"[a-zA-Z0-9]+", text)[:max_words]
    return "-".join(w.lower() for w in words) or "note"


def rebuild_graph():
    """
    Re-runs build.py against the real notes folder, the exact same
    indexer every other note goes through, so a captured note is a real
    citizen of the galaxy, not a special-cased bolt-on. This is also what
    makes it searchable by /chat immediately, with no server restart.
    """
    result = subprocess.run(
        [sys.executable, BUILD_SCRIPT_PATH, NOTES_DIR],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"build.py failed: {result.stderr.strip()[:300]}")
    sync_records()


# ---- Personal OS (2.3.0): records beside every note ---------------
# records.py keeps a small record next to each note (id, provenance, your
# original words, history). A problem there must never lose a capture --
# the note itself is already safely written -- but it must never be silent
# either: it's printed to the server log, kept for /diag, and the capture
# reply says so.
RECORDS_STATUS = {"last_error": None, "last_sync": None, "last_report": None}


def records_safely(fn, *args, **kwargs):
    try:
        return fn(*args, notes_dir=NOTES_DIR, **kwargs), None
    except Exception as e:  # noqa: BLE001 -- reported, not swallowed
        msg = f"{fn.__name__}: {e}"
        RECORDS_STATUS["last_error"] = {"at": records.now_iso(), "error": msg}
        print(f"[records] {msg}", flush=True)
        return None, msg


def sync_records():
    report, err = records_safely(records.sync_and_index)
    if report is not None:
        RECORDS_STATUS["last_sync"] = records.now_iso()
        RECORDS_STATUS["last_report"] = {k: len(v) for k, v in report.items()}
        for kind in ("edited", "missing", "moved", "restored"):
            for rel in report[kind]:
                print(f"[records] {kind}: {rel}", flush=True)
    return err


def capture_new_note(content, original_input=None, source="unknown", mode="phrase"):
    """
    Writes a real markdown file into notes/captures/, rebuilds the graph,
    and returns everything the client needs to grow the galaxy live:
    the new node, its most-related neighbor (for birth placement), a
    spoken confirmation, and the freshly rebuilt graph.
    """
    captures_dir = os.path.join(NOTES_DIR, "captures")
    os.makedirs(captures_dir, exist_ok=True)

    today = datetime.date.today().isoformat()
    slug = slugify(content)
    path = os.path.join(captures_dir, f"{slug}-{today}.md")
    counter = 1
    while os.path.exists(path):
        counter += 1
        path = os.path.join(captures_dir, f"{slug}-{today}-{counter}.md")

    title = content.strip().rstrip(".")[:80]
    title = (title[0].upper() + title[1:]) if title else "Untitled capture"
    body = f"# {title}\n\nCaptured {today}.\n\n{content.strip()}\n"

    # Never let a capture silently fail, a real write error propagates up
    # to the caller, which reports it out loud rather than pretending it
    # worked.
    with open(path, "w", encoding="utf-8") as f:
        f.write(body)

    # 2.3.0: the record beside it, holding your words exactly as they
    # arrived (before the trigger phrase was stripped). Written BEFORE the
    # rebuild so the sync sees a capture, not an unexplained new file.
    sidecar, record_warning = records_safely(
        records.create_for_capture, path,
        original_input if original_input is not None else content, source=source,
        extra_event={"how": mode} if mode != "phrase" else None)

    rebuild_graph()
    graph = load_graph()

    new_node = next((n for n in graph["nodes"] if n.get("path") == path), None)
    if new_node is None:
        raise RuntimeError(
            "The note was written but couldn't be found after rebuilding — "
            "check that NOTES_DIR in server.py matches your real notes folder."
        )
    if sidecar:
        new_node["record_id"] = sidecar["id"]
    if record_warning:
        new_node["record_warning"] = (
            "The note is saved, but its record (where it came from, your exact words) "
            f"couldn't be written: {record_warning}"
        )

    neighbor_id = None
    for link in graph["links"]:
        if link["source"] == new_node["id"]:
            neighbor_id = link["target"]
            break
        if link["target"] == new_node["id"]:
            neighbor_id = link["source"]
            break

    confirmation = f"{random.choice(CAPTURE_CONFIRMATIONS)} '{title}' is now part of the record."
    if mode == "capture-mode":
        # Said once per thought while you're pouring things out: short.
        confirmation = "In the inbox, sir."
    elif mode == "save-previous":
        confirmation = f"Saved that to your inbox, sir: '{title}'."
    if REMIND_ME_RE.match(strip_leading_filler((original_input or "").strip())):
        confirmation += REMIND_HONESTY

    link_suggestions = []
    person_candidate = None
    if neighbor_id is None:
        # An orphan note has nothing pulling it toward the cluster, so it
        # drifts. Rather than leave it floating, look for a real reason to
        # connect it, a name or proper noun in this note that also shows
        # up in an existing note's actual text.
        link_suggestions, person_candidate = find_link_suggestions(new_node, graph)

    return new_node, neighbor_id, confirmation, graph, link_suggestions, person_candidate


def find_link_suggestions(new_node, graph, max_suggestions=2):
    """
    Looks for proper nouns (capitalized words) in the new note that also
    appear in another note's actual text, a real textual reason to
    connect them, not a guess. Used only when build.py's own title/wikilink
    matching found nothing. Also returns the first such name found, since
    that's usually the actual subject of the note (e.g. "Priya prefers
    green tea", "Priya" is the subject), used to offer giving them their
    own dedicated note rather than only linking to documents that mention
    them in passing.
    """
    try:
        with open(new_node["path"], "r", encoding="utf-8") as f:
            new_text = f.read()
    except OSError:
        return [], None

    # Preserve order of first appearance, the earliest name mentioned is
    # usually the actual subject, not an incidental reference.
    # 2.4.0 fix: Jarvis's own date/photo line isn't your writing -- its
    # "Captured" / "Added" / "Photo" were being offered as names.
    new_text = re.sub(r"(?m)^(Captured|Added) \d{4}-\d{2}-\d{2}\b.*$", "", new_text)
    seen = []
    for m in re.finditer(r"\b[A-Z][a-z]{2,}\b", new_text):
        w = m.group(0)
        # 2.4.0 fix: Jarvis capitalises a capture's title itself, so "ask
        # Dave about closing" got the title "Ask Dave about closing" and
        # "Ask" was offered its own note as if it were a name. A word
        # that's capitalised only at the start of a sentence/title AND is
        # written in lowercase elsewhere in the same note isn't a name.
        # ("Priya prefers green tea" keeps Priya: never lowercase.)
        before = new_text[:m.start()].rstrip(" \t#*-")
        at_start = before == "" or before[-1] in ".!?:\n"
        if at_start and re.search(rf"\b{w.lower()}\b", new_text):
            continue
        if w.lower() not in STOPWORDS and w not in seen:
            seen.append(w)
    if not seen:
        return [], None
    candidates = set(seen)
    person_candidate = seen[0]

    scored = []
    for node in graph["nodes"]:
        if node["id"] == new_node["id"]:
            continue
        try:
            with open(node["path"], "r", encoding="utf-8") as f:
                other_text = f.read()
        except OSError:
            continue
        hits = sum(1 for w in candidates if w in other_text)
        if hits > 0:
            scored.append((hits, node))

    scored.sort(key=lambda x: x[0], reverse=True)
    suggestions = [{"id": n["id"], "label": n["label"]} for _hits, n in scored[:max_suggestions]]
    return suggestions, person_candidate


def create_person_note(name, category, related_note_path):
    """
    Gives a mentioned person their own dedicated note, this is what makes
    "link to Priya" mean something real instead of just linking to whatever
    document happened to mention her. Links both directions: the new
    person note points back at the source, and the source note points at
    the new person note.
    """
    if category not in VALID_FILE_UNDER_CATEGORIES:
        raise ValueError(f"Unknown category: {category}")

    category_dir = os.path.join(NOTES_DIR, category)
    os.makedirs(category_dir, exist_ok=True)
    slug = slugify(name, max_words=4)
    path = os.path.join(category_dir, f"{slug}.md")
    counter = 1
    while os.path.exists(path):
        counter += 1
        path = os.path.join(category_dir, f"{slug}-{counter}.md")

    today = datetime.date.today().isoformat()
    body = f"# {name}\n\nAdded {today} via Jarvis capture.\n"

    related_title = None
    if related_note_path and os.path.exists(related_note_path):
        with open(related_note_path, "r", encoding="utf-8") as f:
            src_text = f.read()
        m = re.search(r"^#\s+(.+)$", src_text, flags=re.MULTILINE)
        if m:
            related_title = m.group(1).strip()
        if related_title:
            body += f"\nRelated: [[{related_title}]]\n"

    with open(path, "w", encoding="utf-8") as f:
        f.write(body)
    records_safely(records.create_for_file, path, source="person-note",
                   event="created by Jarvis", why=f"you asked for {name} to have their own note")

    if related_note_path and os.path.exists(related_note_path):
        with open(related_note_path, "a", encoding="utf-8") as f:
            f.write(f"\nSee also: [[{name}]]\n")
        records_safely(records.record_append, related_note_path, "See also link", target=name)
        records_safely(records.record_link, related_note_path, name, by="user")

    rebuild_graph()
    graph = load_graph()
    new_node = next((n for n in graph["nodes"] if n.get("path") == path), None)
    if new_node is None:
        raise RuntimeError("The person note was written but couldn't be found after rebuilding.")

    neighbor_id = None
    for link in graph["links"]:
        if link["source"] == new_node["id"]:
            neighbor_id = link["target"]
            break
        if link["target"] == new_node["id"]:
            neighbor_id = link["source"]
            break

    confirmation = f"Very good, sir — {name} now has a place of her own in the record."
    return new_node, neighbor_id, confirmation, graph


VALID_FILE_UNDER_CATEGORIES = {"team", "clients", "projects", "contractors"}


def apply_link(note_path, action, target):
    """
    Turns a link suggestion into a real connection:
    - "link_to": appends a genuine [[wikilink]] to another note's title, so
      the NEXT rebuild picks it up exactly the way build.py always does.
    - "file_under": moves the file into a category folder, which changes
      its group/color the same way any other note's folder does.
    """
    if action == "link_to":
        with open(note_path, "a", encoding="utf-8") as f:
            f.write(f"\nSee also: [[{target}]]\n")
        records_safely(records.record_append, note_path, "See also link", target=target)
        records_safely(records.record_link, note_path, target, by="user")
        new_path = note_path
        confirmation = f"Connected, sir — now linked to '{target}'."
    elif action == "file_under":
        if target not in VALID_FILE_UNDER_CATEGORIES:
            raise ValueError(f"Unknown category: {target}")
        category_dir = os.path.join(NOTES_DIR, target)
        os.makedirs(category_dir, exist_ok=True)
        new_path = os.path.join(category_dir, os.path.basename(note_path))
        os.rename(note_path, new_path)
        records_safely(records.record_move, note_path, new_path, why=f"you filed it under {target}")
        confirmation = f"Filed under {target}, sir."
    else:
        raise ValueError(f"Unknown action: {action}")

    rebuild_graph()
    graph = load_graph()
    updated_node = next((n for n in graph["nodes"] if n.get("path") == new_path), None)
    if updated_node is None:
        return None, None, confirmation, graph

    neighbor_id = None
    for link in graph["links"]:
        if link["source"] == updated_node["id"]:
            neighbor_id = link["target"]
            break
        if link["target"] == updated_node["id"]:
            neighbor_id = link["source"]
            break

    return updated_node, neighbor_id, confirmation, graph


def entry_label(entry):
    return entry.get("label") or prettify_model_label(entry["slug"])


def parse_version_tokens(tokens):
    """Collects numeric tokens into a version tuple: ('4', '6') or ('4.6',) -> (4, 6)."""
    versions = []
    for t in tokens:
        if re.fullmatch(r"\d+(\.\d+)?", t):
            if "." in t:
                versions.extend(int(p) for p in t.split("."))
            else:
                versions.append(int(t))
    return tuple(versions) if versions else None


def find_candidates(tokens):
    """
    Flexible fallback matcher for anything that didn't hit an exact alias:
    filters the registry by tier/family/subfamily/version, whatever was
    mentioned. Returns (candidates, latest_requested).
    """
    token_set = set(tokens)
    tier = "free" if "free" in token_set else ("paid" if "paid" in token_set else None)
    latest = "latest" in token_set

    family = None
    subfamily = None
    for t in tokens:
        if t in SUBFAMILY_WORDS:
            subfamily = SUBFAMILY_WORDS[t]
        if t in FAMILY_WORDS:
            family = FAMILY_WORDS[t]

    version = parse_version_tokens(tokens)

    candidates = []
    for entry in MODEL_REGISTRY:
        if tier and entry["tier"] != tier:
            continue
        if family and entry["family"] != family:
            continue
        if subfamily and entry["subfamily"] != subfamily:
            continue
        if version and entry["version"] != version:
            continue
        candidates.append(entry)

    return candidates, latest


def describe_available(tier=None, family=None):
    """Used to make a refusal actually helpful: what DOES exist nearby."""
    pool = MODEL_REGISTRY
    if tier:
        pool = [e for e in pool if e["tier"] == tier]
    if family:
        pool = [e for e in pool if e["family"] == family]
    return ", ".join(entry_label(e) for e in pool) if pool else None


# ---- Remote (phone) access ------------------------------------------------------
# A second listener, on 127.0.0.1:REMOTE_PORT, only when config.json says
# "remote_access": {"enabled": true}. Tailscale Serve (HTTPS, tailnet only, never
# Funnel) forwards the phone to it. Every request on it needs a paired device's
# cookie, except the app shell (/m/, no data in it), pairing and the sign-in
# check; and only the routes below are reachable at all. The desktop listener
# (localhost:4700) is unchanged, apart from refusing a Host that isn't localhost
# (a DNS-rebinding guard).
REMOTE_GET = {"/chat/mode", "/local/conversations", "/local/conversation", "/local/memories", "/loops",
              "/mobile/status", "/mobile/notes", "/mobile/note", "/mobile/devices", "/mobile/session",
              "/mobile/improvements", "/mobile/settings"}
REMOTE_POST = {"/chat", "/chat/mode", "/chat/carry-over", "/session/new", "/ask", "/loops/update",
               "/mobile/sync", "/mobile/file", "/mobile/allow-cloud", "/mobile/signout", "/mobile/devices/revoke",
               "/mobile/pair", "/mobile/improvements", "/mobile/settings",
               "/local/conversation/open", "/local/conversation/new", "/local/conversation/rename",
               "/local/conversation/delete", "/local/conversation/restore",
               "/local/memories/add", "/local/memories/update", "/local/memories/forget", "/local/memories/restore"}
REMOTE_PUBLIC = {("POST", "/mobile/pair"), ("GET", "/mobile/session")}
LOCAL_HOSTS = ("localhost", "127.0.0.1", "[::1]")
REMOTE = {"running": False, "port": None, "error": None}
STATIC_TYPES = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
                ".css": "text/css; charset=utf-8", ".png": "image/png", ".svg": "image/svg+xml",
                ".json": "application/json", ".webmanifest": "application/manifest+json", ".ico": "image/x-icon"}
MOBILE_CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
              "manifest-src 'self'; worker-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")


def remote_settings(config=None):
    """The "remote_access" block of config.json (hand-edited, off unless "enabled"
    is a literal true): {"enabled", "port"}."""
    if config is None:
        try:
            config = load_config()
        except (OSError, ValueError):
            config = {}
    raw = config.get("remote_access") if isinstance(config, dict) else None
    raw = raw if isinstance(raw, dict) else {}
    port = raw.get("port", REMOTE_PORT)
    if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535 or port == PORT:
        port = REMOTE_PORT
    return {"enabled": raw.get("enabled") is True, "port": port}


def start_remote_listener(config=None):
    """Starts the phone listener on 127.0.0.1 if remote access is on. Returns
    the server, or None (off, or the port is taken -- said in REMOTE["error"])."""
    st = remote_settings(config)
    if not st["enabled"]:
        return None
    try:
        httpd = ThreadingHTTPServer(("127.0.0.1", st["port"]), Handler)
    except OSError as e:
        REMOTE.update(running=False, port=st["port"], error=f"couldn't listen on 127.0.0.1:{st['port']} ({e})")
        print(f"[remote] {REMOTE['error']}", flush=True)
        return None
    httpd.jarvis_remote = True
    threading.Thread(target=httpd.serve_forever, name="remote-listener", daemon=True).start()
    REMOTE.update(running=True, port=st["port"], error=None)
    print(f"Phone access listening on http://127.0.0.1:{st['port']} (for Tailscale Serve; paired devices only)",
          flush=True)
    return httpd


def remote_diag():
    """For /diag: whether the phone listener runs, and device counts (no names)."""
    st = remote_settings()
    try:
        devs = devices.list_devices(NOTES_DIR)
    except Exception:  # noqa: BLE001
        devs = []
    return {"enabled": st["enabled"], "port": st["port"], "running": REMOTE["running"], "error": REMOTE["error"],
            "devices_active": sum(1 for d in devs if d["status"] == "active"), "devices_total": len(devs)}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        print("[server] " + (format % args))

    # ---- Who is asking, and may they? -------------------------------------------
    def handle_one_request(self):
        try:
            super().handle_one_request()
        finally:
            local_chat.use_client(None)          # a kept-alive connection never carries a client over

    def end_headers(self):
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if self._is_remote():
            self.send_header("X-Frame-Options", "DENY")
        super().end_headers()

    def _is_remote(self):
        return bool(getattr(self.server, "jarvis_remote", False))

    def _client_ip(self):
        fwd = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
        return (fwd or (self.client_address[0] if self.client_address else ""))[:64]

    def _host_is_local(self):
        host = (self.headers.get("Host") or "").strip().lower()
        if not host:
            return True                          # not a browser (browsers always send Host)
        name = host.split("]")[0] + "]" if host.startswith("[") else host.rsplit(":", 1)[0]
        return name in LOCAL_HOSTS

    def _remote_post_ok(self):
        """CSRF: a remote POST must carry X-Jarvis-Request: 1 (a header other sites
        can't add without a CORS preflight, which is never answered), and an Origin,
        when sent, must be this host."""
        if self.headers.get("X-Jarvis-Request") != "1":
            return False
        origin = self.headers.get("Origin")
        if origin:
            netloc = urllib.parse.urlsplit(origin).netloc.lower()
            hosts = {h.strip().lower() for h in (self.headers.get("Host") or "",
                                                 *(self.headers.get("X-Forwarded-Host") or "").split(",")) if h.strip()}
            if netloc not in hosts:
                return False
        return True

    def _device_from_cookie(self):
        return devices.authenticate(devices.token_from_cookie(self.headers.get("Cookie")), NOTES_DIR,
                                    ip=self._client_ip())

    def _refuse(self, status, payload):
        """Replies to a request the gate turns away -- after reading its body, so
        the connection closes cleanly (Windows resets a socket closed unread)."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if 0 < n <= 1_000_000:
            self.rfile.read(n)
        elif n:
            self.close_connection = True
        self._send_json(status, payload)
        return False

    def _gate(self, method):
        """Sets this request's client and returns True, or replies and returns False."""
        route = self._route()
        self._device = None
        local_chat.use_client(None)
        if not self._is_remote():
            if not self._host_is_local():
                return self._refuse(403, {"ok": False, "error": "Refused: this Jarvis only answers to localhost."})
            return True
        if method == "GET" and (route in ("/", "/m") or route.startswith("/m/")):
            return True                          # the app shell: static files, no data
        if method == "POST" and not self._remote_post_ok():
            return self._refuse(403, {"ok": False, "error": "Refused: that request didn't come from the Jarvis app."})
        device = self._device_from_cookie()
        if (method, route) in REMOTE_PUBLIC:
            self._device = device
            return True
        if not device:
            return self._refuse(401, {"ok": False, "auth": False,
                                  "error": "This device isn't signed in to Jarvis (or was signed out or expired). "
                                           "Pair it again with a code from the PC. Anything saved on the phone stays there."})
        if route not in (REMOTE_GET if method == "GET" else REMOTE_POST):
            return self._refuse(404, {"ok": False, "error": "That isn't available from a phone."})
        self._device = device
        local_chat.use_client("device:" + device["id"])
        return True

    # ---- static file serving, viewer/ only ----
    def _route(self):
        """The request path WITHOUT its query string. 2.1.0 fix: routing used
        the raw path, so any URL flag -- the ?mute=1, and later
        ?focusdebug=1 / ?focusprobe=1 -- turned the page into a 404."""
        return urllib.parse.urlsplit(self.path).path or "/"

    def do_GET(self):
        if not self._gate("GET"):
            return
        route = self._route()
        if route.startswith("/mobile/") or route == "/devices":
            self._handle_mobile_get(route)
            return
        if route.startswith("/apps/"):
            self._send_json(*app_routes.handle_get(route, NOTES_DIR))
            return
        if route.startswith("/graphify/"):
            self._send_raw(*graphify_galaxy.handle("GET", route, urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query), None, GRAPHIFY_DIR))
            return
        if route == "/model":
            self._handle_model_status()
            return
        if route == "/chat/mode":
            # Local AI which AI the chat uses, and (?health=1) whether the local one is ready
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            try:
                config = load_config()
            except (OSError, ValueError):
                config = {}
            self._send_json(200, local_chat.describe(config, health=q.get("health") == ["1"], notes_dir=NOTES_DIR))
            return
        if route.startswith("/local/"):
            self._handle_local(route, None)
            return
        if route == "/focus/status":
            self._handle_focus_status()
            return
        if route == "/focus/diag":
            # Booleans/statuses only, from THIS running server.
            self._send_json(200, focus_session.diag(tab_watcher.get_active_tab,
                                                    windows_focus.get_frontmost_window))
            return
        if route == "/focus/announcements":
            self._handle_focus_announcements()
            return
        if route == "/diag":
            self._send_json(200, diag_report())
            return
        if route == "/models":
            # 4.8.0: the model pool -- what's known, what each is good for, what's benched
            self._send_json(200, dict(ok=True, **models.summary(NOTES_DIR)))
            return
        if route == "/session":
            # 4.7.0: what Jarvis is keeping about this conversation (model-independent)
            self._send_json(200, {"ok": True, "session": brain.current(NOTES_DIR),
                                  "summary": brain.state_summary(brain.current(NOTES_DIR))})
            return
        if route in ("/node", "/nodes", "/activity"):
            # 4.5.0: what Jarvis knows about a note (/node?path= or ?id=), all
            # notes (/nodes), and the audit trail (/activity?limit=&id=).
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            try:
                if route == "/activity":
                    lim = max(1, min(500, int((q.get("limit") or ["100"])[0])))
                    self._send_json(200, {"ok": True, "activity": activity.read(NOTES_DIR, lim, (q.get("id") or [None])[0])})
                elif route == "/nodes":
                    self._send_json(200, {"ok": True, "nodes": knowledge.all_nodes(NOTES_DIR)})
                else:
                    rid, p = (q.get("id") or [""])[0], (q.get("path") or [""])[0]
                    recs, _ = records.load_all(NOTES_DIR)
                    sc = recs.get(rid) if rid else (stars._note(p, NOTES_DIR)[1] if p else None)
                    if not sc:
                        raise ValueError("I can't find that note")
                    n = knowledge.node(sc, recs, NOTES_DIR)
                    n["activity"] = activity.read(NOTES_DIR, 20, sc["id"])
                    n["type_choices"] = list(knowledge.TYPES)
                    n["titles"] = {i: knowledge._title(recs[i], NOTES_DIR) for i in
                                   set(n["supersedes"] + ([n["superseded_by"]] if n["superseded_by"] else [])
                                       + n["related_decisions"] + n["related_tasks"]) if i in recs}
                    self._send_json(200, dict(ok=True, node=n))
            except (ValueError, OSError) as e:
                self._send_json(200, {"ok": False, "spoken": str(e)})
            return
        if route == "/loops":
            ov = loops.overview(NOTES_DIR)
            ov["spoken"] = loops.spoken_loops(ov)
            ov["spoken_waiting"] = loops.spoken_waiting(ov)
            self._send_json(200, ov)
            return
        if route == "/patterns":
            import patterns
            self._send_json(200, patterns.detect(NOTES_DIR))
            return
        if route in ("/stars/info", "/stars/read"):
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            try:
                p = (q.get("path") or [""])[0]
                self._send_json(200, dict(ok=True, **(stars.info(p, NOTES_DIR) if route == "/stars/info" else stars.read(p, NOTES_DIR)),
                                          categories=[c["title"] for c in loops.overview(NOTES_DIR)["categories"]]))
            except (ValueError, OSError) as e:
                self._send_json(200, {"ok": False, "spoken": str(e)})
            return
        if route == "/setup/state":
            self._send_json(200, setup_flow.state(CONFIG_PATH, PLACEHOLDER_KEY, NOTES_DIR))
            return
        if route == "/retrieve":
            # 3.10.0: which notes a question will be answered from -- the SAME
            # scoring /chat uses -- so the galaxy can show them being thought about.
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
            try:
                nodes = find_notes((q.get("q") or [""])[0][:500], load_graph()["nodes"])
                self._send_json(200, {"ids": [n["id"] for n in nodes],
                                      "why": {str(n["id"]): n.get("why", []) for n in nodes}})
            except (OSError, ValueError):
                self._send_json(200, {"ids": []})
            return
        if route == "/overview":
            self._send_json(200, views.overview(NOTES_DIR))
            return
        if route == "/reviews/due":
            settings, _p = reviews.load_settings()
            state = reviews.load_state(NOTES_DIR)
            kind = reviews.due_review(datetime.datetime.now(), settings, state)
            self._send_json(200, {"due": kind, "title": reviews.TITLES.get(kind)})
            return
        if route == "/reviews/build":
            kind = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("kind", [""])[0]
            try:
                review = reviews.build(kind, NOTES_DIR, state=reviews.load_state(NOTES_DIR))
            except ValueError as e:
                self._send_json(200, {"ok": False, "error": str(e)})
                return
            if kind in ("weekly", "forgotten"):
                reviews.note_raised(review, NOTES_DIR)
            if any(s.get("wonder") for s in review["sections"]):
                st = reviews.load_state(NOTES_DIR)
                st["wonder_week"] = f"{datetime.date.today().isocalendar()[0]}-W{datetime.date.today().isocalendar()[1]:02d}"
                reviews.save_state(st, NOTES_DIR)
            self._send_json(200, {"ok": True, **review})
            return
        if route == "/decisions/why":
            q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get("q", [""])[0]
            spoken, rid = loops.why(q, NOTES_DIR)
            self._send_json(200, {"spoken": spoken, "record_id": rid})
            return
        if route == "/inbox":
            ov = inbox.overview(NOTES_DIR)
            items = ov["waiting"]
            self._send_json(200, {"count": len(items), "items": items,
                                  "summary": inbox.spoken_summary(items),
                                  # 5.5.0: notes whose last sort failed (kept; retried by the next sort)
                                  "failed": [i["id"] for i in items if i.get("state") == "FAILED"],
                                  # 2.5.0: sorting
                                  "needs_you": ov["needs_you"], "unsorted": ov["unsorted"],
                                  "sorted": ov["sorted"],
                                  # 3.0.0: tidy-up suggestions
                                  "tidy": maintenance.report(NOTES_DIR)})
            return
        if self._is_remote() and route == "/":
            self.send_response(302)                  # the phone gets the phone app
            self.send_header("Location", "/m/")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if self._is_remote() and route != "/m" and not route.startswith("/m/"):
            self.send_error(404, "Not found")
            return
        if route == "/":
            path = "/index.html"
        elif route in ("/m", "/m/"):
            path = "/m/index.html"
        else:
            path = route

        # Prevent path traversal and block anything outside viewer/.
        # Strip the leading "/" from the URL path BEFORE joining, on Windows,
        # os.path.join treats a component starting with a separator as an
        # absolute path and discards everything before it, which silently
        # dropped VIEWER_DIR and made every request 403.
        safe_path = path.lstrip("/").replace("/", os.sep)
        full_path = os.path.normpath(os.path.join(VIEWER_DIR, safe_path))
        if not full_path.startswith(VIEWER_DIR):
            self.send_error(403, "Forbidden")
            return

        if os.path.isfile(full_path):
            self.send_response(200)
            self.send_header("Content-Type", STATIC_TYPES.get(os.path.splitext(full_path)[1].lower(),
                                                              "application/octet-stream"))
            if path.startswith("/m/"):
                # the phone app -- always revalidated (its service worker keeps the offline copy)
                self.send_header("Cache-Control", "no-cache")
                if full_path.endswith(".html"):
                    self.send_header("Content-Security-Policy", MOBILE_CSP)
            self.end_headers()
            with open(full_path, "rb") as f:
                self.wfile.write(f.read())
        else:
            self.send_error(404, "Not found")

    # ---- /chat brain ----
    def do_POST(self):
        if not self._gate("POST"):
            return
        route = self._route()
        # 4.0.0: only Jarvis's own page may change things. A browser adds an
        # Origin header to cross-site requests, so a web page elsewhere can't
        # quietly tell this Jarvis to delete a star or change its key.
        # 
        origin = self.headers.get("Origin")
        if not self._is_remote() and origin and origin not in (f"http://localhost:{PORT}", f"http://127.0.0.1:{PORT}"):
            self._send_json(403, {"ok": False, "error": "Requests from other websites are refused."})
            return
        if route.startswith("/mobile/") or route.startswith("/devices/"):
            self._handle_mobile_post(route)
            return
        if route.startswith("/setup/"):
            self._handle_setup(route)
            return
        if route.startswith("/graphify/"):
            self._send_raw(*graphify_galaxy.handle("POST", route, {}, self._read_json_body(), GRAPHIFY_DIR))
            return
        if route.startswith("/apps/"):
            # 5.6.0: account management for integrations (no secrets in or out)
            self._send_json(*app_routes.handle_post(route, self._read_json_body() or {}, NOTES_DIR))
            return
        if route == "/system/open-notes":
            # 4.3.0: installed, the notes live in the app folder -- one click opens it.
            try:
                os.makedirs(NOTES_DIR, exist_ok=True)
                if sys.platform == "win32":
                    os.startfile(NOTES_DIR)  # noqa: S606 -- a folder of your own notes
                else:
                    subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", NOTES_DIR])
                self._send_json(200, {"ok": True, "path": NOTES_DIR})
            except OSError as e:
                self._send_json(200, {"ok": False, "path": NOTES_DIR, "error": str(e)})
            return
        if route == "/system/uninstall":
            # 4.4.0: "Uninstall Jarvis…" in Settings. Setup.exe installs have
            # Windows' own uninstaller (unins000.exe); otherwise installer.py.
            # Either one asks before removing anything, then Jarvis stops.
            try:
                unins = os.path.join(PROJECT_ROOT, "unins000.exe")
                if sys.platform == "win32" and os.path.exists(unins):
                    subprocess.Popen([unins], cwd=PROJECT_ROOT, creationflags=0x00000008)
                else:
                    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
                    py = pyw if sys.platform == "win32" and os.path.exists(pyw) else sys.executable
                    kw = {"creationflags": 0x00000008} if sys.platform == "win32" else {"start_new_session": True}
                    subprocess.Popen([py, os.path.join(PROJECT_ROOT, "installer.py"), "--uninstall"], cwd=PROJECT_ROOT, **kw)
                self._send_json(200, {"ok": True, "spoken": "The uninstaller is open, sir. It asks before removing anything."})
            except OSError as e:
                self._send_json(200, {"ok": False, "spoken": f"I couldn't start the uninstaller: {e}"})
            return
        if route == "/system/quit":
            # 4.3.0: "Quit Jarvis" from Settings. Ends a running focus session
            # properly (report + history), answers, then stops. On Windows the
            # supervisor sees the server stop and closes the countdown card too.
            try:
                focus_session.stop_session("stopped")
            except Exception:  # noqa: BLE001 -- quitting must never be blocked
                pass
            self._send_json(200, {"ok": True, "spoken": "Shutting down, sir. Open me again from the Jarvis icon."})
            threading.Timer(0.5, lambda: os._exit(0)).start()
            return
        if route == "/remember":
            self._handle_remember()
            return
        if route == "/link":
            self._handle_link()
            return
        if route == "/create-person":
            self._handle_create_person()
            return
        if route == "/see":
            self._handle_see()
            return
        if route == "/sort":
            self._handle_sort()
            return
        if route == "/sort/decide":
            self._handle_sort_decide()
            return
        if route == "/links":
            self._handle_links()
            return
        if route == "/stars":
            self._handle_stars()
            return
        if route == "/capture/file":
            # 5.0.0: a document you drop or pick: kept as it is, one note stands for it
            body = self._read_json_body() or {}
            try:
                data = base64.b64decode(body.get("data_base64") or "", validate=True)
                sc, note_path, info = capture.save_file(body.get("filename") or "file", data, NOTES_DIR)
                rebuild_graph()
                q = {"full": "", "partial": " I pulled out what text I could; check the original for tables and pictures.",
                     "none": " I couldn't read any text in it (a scanned PDF?), but the original is kept."}[info["quality"]]
                self._send_json(200, {"ok": True, "record_id": sc["id"], "path": note_path, "graph": load_graph(),
                                      "spoken": f"Filed in your inbox, sir: {info['filename']}.{q}"})
            except (ValueError, OSError, RuntimeError) as e:
                self._send_json(200, {"ok": False, "spoken": f"I couldn't take that file, sir: {e}."})
            return
        if route == "/models/refresh":
            n, msg = models.refresh(NOTES_DIR, force=True, blocked=BLOCKED_MODELS)
            self._send_json(200, {"ok": True, "count": n, "spoken": f"{n} free models known, sir ({msg})."})
            return
        if route == "/session/new":
            conv = cloud_conv()                   # only this client's conversations
            if conv is None:
                conversation_history.clear()
            local_chat.reset(NOTES_DIR)           # the local conversation starts afresh too
            self._send_json(200, {"ok": True, "session": brain.reset(NOTES_DIR) if conv is None else conv.reset(),
                                  "spoken": "A fresh page, sir. What shall we talk about?"})
            return
        if route == "/node/set":
            # 4.5.0: you set a note's type / state / importance, or say it
            # replaces an older note. Undoable; recorded in the activity trail.
            body = self._read_json_body() or {}
            try:
                rid = body.get("id") or (stars._note(body.get("path"), NOTES_DIR)[1]["id"] if body.get("path") else None)
                if body.get("supersedes_path"):
                    body["supersedes"] = stars._note(body["supersedes_path"], NOTES_DIR)[1]["id"]
                changes = {k: body[k] for k in ("type", "state", "importance", "supersedes", "clear") if body.get(k) not in (None, "")}
                spoken, token = knowledge.set_meta(rid, NOTES_DIR, **changes)
                self._send_json(200, {"ok": True, "spoken": spoken, "undo": token,
                                      "node": knowledge.node(records.load_all(NOTES_DIR)[0][rid], None, NOTES_DIR)})
            except (ValueError, OSError, KeyError) as e:
                self._send_json(200, {"ok": False, "spoken": str(e)})
            return
        if route in ("/actions", "/actions/undo"):
            self._handle_actions(route)
            return
        if route == "/organise":
            self._handle_organise()
            return
        if route == "/watch/state":
            body = self._read_json_body() or {}
            SCREEN_WATCH["last_seen"] = time.time() if body.get("on") else 0.0
            self._send_json(200, {"ok": True})
            return
        if route == "/watch/nudge":
            self._handle_watch_nudge()
            return
        if route == "/eyes/nudge":
            self._handle_eyes_nudge()
            return
        if route == "/quiet":
            focus_session.set_quiet()
            self._send_json(200, {"ok": True, "spoken": "Very good, sir. Not a word for three minutes."})
            return
        if route == "/look":
            self._handle_look()
            return
        if route == "/maintenance/apply":
            body = self._read_json_body() or {}
            try:
                line = maintenance.apply(body.get("action"), key=body.get("key"), notes_dir=NOTES_DIR,
                                         keep=body.get("keep"), dup=body.get("dup"), record_id=body.get("record_id"))
            except ValueError as e:
                self._send_json(200, {"ok": False, "error": str(e)})
                return
            try:
                rebuild_graph()
            except (RuntimeError, OSError):
                pass
            self._send_json(200, {"ok": True, "spoken": line})
            return
        if route == "/routines/run":
            # 5.3.0: manual, headless execution of a Routine -- bypasses trigger/
            # due evaluation (for testing/debugging), still respects enabled state.
            body = self._read_json_body() or {}
            r = routines.run(body.get("routine_id"), manual=True, notes_dir=NOTES_DIR,
                             call_brain=tool_brain, load_config=load_config, placeholder=PLACEHOLDER_KEY)
            self._send_json(200, r)
            return
        if route == "/insight/interpret":
            # 5.4.9: an EXPLICIT, per-observation request from the review page. Sends only that one
            # Insight's id/title/date/detail evidence (interpretation._evidence_packet) to a model;
            # never automatic, never written anywhere, always labelled uncertain.
            body = self._read_json_body() or {}
            iid = body.get("insight_id")
            if not isinstance(iid, str) or not iid:
                self._send_json(200, {"ok": False, "error": "no insight_id given"})
                return
            try:
                config = load_config()
            except (OSError, ValueError):
                config = {}
            if config.get("openrouter_api_key", "") in ("", PLACEHOLDER_KEY):
                self._send_json(200, {"ok": False, "error": "No API key configured, so there is no AI "
                                      "interpretation to offer. The observation and its evidence stand as they are."})
                return
            r = skills.invoke("interpret_insight", insight_id=iid, call_brain=tool_brain, config=config,
                              notes_dir=NOTES_DIR)
            res = r.get("result") if r.get("ok") else None
            self._send_json(200, {"ok": bool(res), "interpretation": res,
                                  "error": None if res else (r.get("error") or "interpretation failed")})
            return
        if route == "/ask":
            body = self._read_json_body() or {}
            q = body.get("question", "")
            a = None
            if re.fullmatch(r"(jarvis[, ]+)?(let'?s )?(start (a )?new conversation|new conversation|start over|fresh start|new topic)[.!]?",
                            q.strip().lower()):
                conv = cloud_conv()
                if conv is None:
                    conversation_history.clear()
                    brain.reset(NOTES_DIR)
                else:
                    conv.reset()
                local_chat.reset(NOTES_DIR)
                self._send_json(200, {"intent": "new_conversation", "spoken": "A fresh page, sir. What shall we talk about?"})
                return
            if re.fullmatch(r"(jarvis[, ]+)?(where did (you|that|this|it) (get|come from)( that| this| it)?( from)?|"
                            r"what'?s (the|your) source( for that| of that)?|where'?s (that|this) from|how do you know that)\??",
                            q.strip().lower()):
                # 5.0.0: provenance of what was just used
                conv = cloud_conv()
                sess = local_chat.session() if local_chat.is_local(body.get("mode")) else (
                    brain.current(NOTES_DIR) if conv is None else conv.current())
                recs, _ = records.load_all(NOTES_DIR)
                by_title = {knowledge._title(sc, NOTES_DIR): sc for sc in recs.values() if not sc.get("missing")}
                used = [by_title[n["title"]] for n in (sess.get("notes") or [])[:3] if n.get("title") in by_title]
                spoken = ("From your notes, sir. " + " ".join(capture.source_of(sc, NOTES_DIR) for sc in used)) if used \
                    else ("Nothing to trace yet, sir: I haven't answered anything in this conversation." if not sess.get("turns")
                          else "I didn't draw on any of your notes for that, sir; it was the AI's general knowledge, not anything you've told me.")
                self._send_json(200, {"intent": "provenance", "spoken": spoken,
                                      "items": [{"title": knowledge._title(sc, NOTES_DIR), "record_id": sc["id"]} for sc in used]})
                return
            if local_chat.is_local(body.get("mode")) and local_chat.command_kind(q):
                self._send_json(200, {"intent": None})      # a memory command; /chat answers it, privately
                return
            try:
                p = retrieval.answer_preferences(q, NOTES_DIR)       # 4.6.0: now vs before
                if p:
                    a = dict(p, intent="preferences")
            except Exception as e:
                print(f"[retrieval] preferences: {e!r}")
            a = a or views.answer(q, NOTES_DIR)
            if not a:
                try:
                    a = listing.answer(q, NOTES_DIR)          # 2026-10-18: "show all of them" -> the stored list
                    if a:
                        a["nodes"] = graph_ids_for(a.get("items"))
                except Exception as e:
                    print(f"[listing] {e!r}")
            self._send_json(200, a or {"intent": None})
            return
        if route in ("/reviews/mark", "/reviews/save"):
            self._handle_reviews_post(route)
            return
        if route in ("/loops/update", "/projects/create", "/projects/update"):
            self._handle_loops_post(route)
            return
        if route == "/paper/extract":
            self._handle_paper_extract()
            return
        if route == "/paper/save":
            self._handle_paper_save()
            return
        if route == "/model":
            self._handle_model_swap()
            return
        if route in ("/chat/mode", "/chat/carry-over"):
            self._handle_chat_mode(route)
            return
        if route.startswith("/local/"):
            self._handle_local(route, self._read_json_body())
            return
        if route == "/focus/command":
            self._handle_focus_command()
            return
        if route == "/focus/intent":
            self._handle_focus_intent()
            return
        if route != "/chat":
            self.send_error(404, "Not found")
            return

        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(length))
            question = body.get("message", "").strip()
        except (json.JSONDecodeError, ValueError):
            self._send_json(400, {"error": "Malformed request body."})
            return

        if not question:
            self._send_json(400, {"error": "Empty message."})
            return

        # Local AI local picked (by this page or the server) -> the local
        # model only. No OpenRouter key needed, and no cloud call can happen.
        if local_chat.is_local(body.get("mode") if isinstance(body, dict) else None):
            with local_chat.private():
                self._send_json(200, chat_local(question))
            return

        try:
            config = load_config()
        except (FileNotFoundError, json.JSONDecodeError):
            self._send_json(500, {"error": "config.json is missing or malformed."})
            return

        # Imported documents. Their text goes to the cloud model only where
        # config.json says "cloud" for that dataset; otherwise Jarvis quotes them itself.
        doc_block, doc_sent, doc_held = documents.for_model(question, config, GRAPHIFY_DIR, "cloud")
        no_key = config.get("openrouter_api_key", "") in ("", PLACEHOLDER_KEY)
        if (doc_sent or doc_held) and (no_key or (doc_held and not doc_sent and doc_held[0]["score"] >= 6)):
            hits = doc_sent + doc_held
            why = "no AI is set up, so quoted by Jarvis" if no_key else "kept on this PC: not allowed to go to the cloud AI"
            self._send_json(200, {"answer": documents.quoted_answer(hits, why), "nodes": [], "provider": "documents",
                                  "sources": [{k: h[k] for k in ("dataset", "title", "file", "status")} for h in hits]})
            return

        # Clean, expected failure mode: placeholder key never crashes the server.
        if no_key:
            self._send_json(200, {
                "answer": "",
                "nodes": [],
                "error": (
                    "No API key configured yet — put your free OpenRouter key "
                    "in config.json (openrouter_api_key) and ask again."
                ),
            })
            return

        try:
            graph = load_graph()
        except (FileNotFoundError, ValueError) as e:
            self._send_json(500, {"error": str(e)})
            return

        top_notes = cloud_safe(find_notes(question, graph["nodes"]))     # private notes never go to the cloud
        try:
            knowledge.touch_paths([n.get("path") for n in top_notes], NOTES_DIR)   # 4.5.0: last referenced
        except Exception:
            pass
        notes_block = retrieval.notes_block(top_notes)
        if doc_block:
            notes_block = (notes_block + "\n\n" + doc_block).strip()

        # 4.7.0: Jarvis keeps the conversation's state itself and
        # hands the model a focused brief, so a different model can carry on.
        conv = cloud_conv()                           # a paired device has its own cloud conversation
        history = conversation_history if conv is None else conv.history
        with brain._LOCK:
            session = brain.current(NOTES_DIR) if conv is None else conv.current()
            carried = local_chat.take_carried()       # used up by the first cloud turn after it
            if not session.get("turns") and not carried:
                history.clear()                       # a new conversation starts clean (unless you just brought one over)
            session = brain.before_turn(session, question, top_notes)
            messages, _hidden = brain.build_packet(question, session, notes_block, history,
                                                   personality=SYSTEM_PROMPT, max_history_turns=MAX_HISTORY_TURNS,
                                                   config=config)

        # 4.8.0: pick a model for what this needs, keep the one already in the
        # conversation while it passes, and check the answer before using it.
        cap = models.capability_for(question)
        if validate.is_correction(question) and session.get("current_model"):
            models.record(session["current_model"], session.get("last_cap") or "GENERAL", False, NOTES_DIR,
                          reason="user_correction", weight=0.5)          # a weak signal, not proof
        titles = [n.get("label", "") for n in graph["nodes"]]
        check = lambda a: validate.check_chat(a, question, top_notes, titles)
        try:
            answer, model_used, switch_note = ask_brain(config, messages, capability=cap,
                                                        prefer=session.get("current_model"), check=check)
        except RuntimeError as e:
            # 5.4.7: no model could answer -> say so, and still offer what the notes hold (never invented)
            self._send_json(200, {"answer": reliability.fallback_answer(top_notes), "nodes": [n["id"] for n in top_notes],
                                  "degraded": True, "warning": str(e)[:300]})
            return

        # 5.4.7: a reply that still claims an action after the retry is not shown as if it were true
        ok_now, kind_now, _why = validate.check_chat(answer, question, top_notes, titles)
        if not ok_now and kind_now == "claimed_action":
            answer = ("I can only talk, sir -- I haven't changed anything. If you'd like that done, say it "
                      "plainly, e.g. \"remember that...\" or \"link X and Y\", and I'll do it myself.")

        answer = brain.tidy_reply(answer)      # 2026-10-18: no patronising asides or needless "shall I recite them?"
        if doc_sent:                           # Always say which documents were given to the model
            answer = answer.rstrip() + "\n\n" + documents.sources_line(doc_sent)

        # 5.4.7: optional second opinion from a DIFFERENT model, advisory only
        check_note = None
        if config.get("double_check") is True and top_notes and cap != "FAST" and ok_now:
            def _second(cfg, msgs, _first=model_used):
                return ask_brain(cfg, msgs, capability="TOOL", exclude=(_first,))
            v = reliability.double_check(_second, config, question, answer, notes_block)
            if v["checked"]:
                check_note = {"supported": v["supported"], "issue": v["issue"], "model": v["model"]}
                if v["supported"] is False:
                    models.record(model_used, cap, False, NOTES_DIR, reason="unsupported_by_notes", weight=0.5)

        history.append({"role": "user", "content": question})
        history.append({"role": "assistant", "content": answer})
        if conv is not None:
            del history[:-MAX_HISTORY_TURNS * 4]
        with brain._LOCK:
            session["last_cap"] = cap
            if conv is None:
                brain.after_turn(session, answer, model_used, switch_note, NOTES_DIR)
            else:
                conv.session = brain.after_turn(session, answer, model_used, switch_note, persist=False)

        self._send_json(200, {
            "answer": answer,
            "nodes": [n["id"] for n in top_notes],
            "model_used": model_used,
            "switch_note": switch_note,
            "check": check_note,
            "sources": [{k: h[k] for k in ("dataset", "title", "file", "status")} for h in doc_sent],
        })

    def _handle_remember(self):
        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(length))
            original_input = body.get("message", "")
            raw_text = original_input.strip()
            source = body.get("source", "unknown")
            mode = body.get("mode", "phrase")
        except (json.JSONDecodeError, ValueError, AttributeError):
            self._send_json(400, {"ok": False, "error": "Malformed request body."})
            return
        if mode not in CAPTURE_MODES:
            mode = "phrase"
        if local_chat.needs_save_ok(body):
            self._send_json(200, {"ok": False, "needs_ok": True, "error": local_chat.SAVE_OK_TEXT})
            return

        content = capture_content_for_mode(raw_text, mode)
        if not content:
            self._send_json(200, {
                "ok": False,
                "error": "There was nothing to remember after that phrase.",
            })
            return

        # 5.5.0: the same text captured moments ago is said out loud, never dropped
        # silently. "force": true saves it again anyway.
        if source in capture.DUPLICATE_SOURCES and not body.get("force"):
            dup = capture.find_duplicate(content, NOTES_DIR)
            if dup:
                self._send_json(200, {
                    "ok": True, "duplicate": True,
                    "confirmation": "That's already captured, sir. I haven't saved it twice.",
                    "existing": {"record_id": dup["id"], "path": dup.get("path"), "created": dup.get("created")},
                })
                return

        try:
            new_node, neighbor_id, confirmation, graph, link_suggestions, person_candidate = capture_new_note(
                content, original_input=original_input, source=source, mode=mode)
        except (OSError, RuntimeError) as e:
            # Never let a capture silently fail, the client hears about it.
            self._send_json(200, {"ok": False, "error": f"Could not save that note: {e}"})
            return

        if new_node.get("record_id"):
            try:
                capture.mark_text(new_node["record_id"], content, NOTES_DIR)
            except (OSError, ValueError, KeyError) as e:
                print(f"[capture] couldn't add the duplicate-guard hash: {e!r}")
        # 5.0.0: where it came from, beyond typed/spoken (clipboard, a web page, an app)
        if new_node.get("record_id") and (source in capture.SOURCES and source not in ("typed", "spoken", "unknown")
                                          or any(body.get(k) for k in ("url", "title", "external_id", "app"))):
            try:
                sc = records.load_all(NOTES_DIR)[0].get(new_node["record_id"])
                capture.record_meta(sc, source, {k: body.get(k) for k in ("url", "title", "external_id", "app")}, NOTES_DIR)
            except (OSError, ValueError, KeyError) as e:
                print(f"[capture] couldn't add capture details: {e!r}")
        self._send_json(200, {
            "ok": True,
            "node": new_node,
            "neighbor_id": neighbor_id,
            "confirmation": confirmation,
            "graph": graph,
            "link_suggestions": link_suggestions,
            "person_candidate": person_candidate,
            "warning": new_node.get("record_warning"),
        })

    def _handle_link(self):
        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(length))
            note_path = body.get("note_path", "")
            action = body.get("action", "")
            target = body.get("target", "")
        except (json.JSONDecodeError, ValueError):
            self._send_json(400, {"ok": False, "error": "Malformed request body."})
            return

        if not note_path or not os.path.exists(note_path):
            self._send_json(200, {"ok": False, "error": "Could not find that note anymore."})
            return

        try:
            updated_node, neighbor_id, confirmation, graph = apply_link(note_path, action, target)
        except (OSError, ValueError) as e:
            self._send_json(200, {"ok": False, "error": str(e)})
            return

        if updated_node is None:
            self._send_json(200, {"ok": False, "error": "Linked, but couldn't find the note after rebuilding."})
            return

        self._send_json(200, {
            "ok": True,
            "node": updated_node,
            "neighbor_id": neighbor_id,
            "confirmation": confirmation,
            "graph": graph,
        })

    def _handle_create_person(self):
        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(length))
            name = body.get("name", "").strip()
            category = body.get("category", "").strip().lower()
            source_path = body.get("source_path", "").strip()
        except (json.JSONDecodeError, ValueError):
            self._send_json(400, {"ok": False, "error": "Malformed request body."})
            return

        if not name or category not in VALID_FILE_UNDER_CATEGORIES:
            self._send_json(400, {"ok": False, "error": "Missing name or invalid category."})
            return

        try:
            new_node, neighbor_id, confirmation, graph = create_person_note(name, category, source_path)
        except (OSError, RuntimeError, ValueError) as e:
            self._send_json(200, {"ok": False, "error": f"Could not create that note: {e}"})
            return

        # 5.0.0: where it came from, beyond typed/spoken (clipboard, a web page, an app)
        if new_node.get("record_id") and (source in capture.SOURCES and source not in ("typed", "spoken", "unknown")
                                          or any(body.get(k) for k in ("url", "title", "external_id", "app"))):
            try:
                sc = records.load_all(NOTES_DIR)[0].get(new_node["record_id"])
                capture.record_meta(sc, source, {k: body.get(k) for k in ("url", "title", "external_id", "app")}, NOTES_DIR)
            except (OSError, ValueError, KeyError) as e:
                print(f"[capture] couldn't add capture details: {e!r}")
        self._send_json(200, {
            "ok": True,
            "node": new_node,
            "neighbor_id": neighbor_id,
            "confirmation": confirmation,
            "graph": graph,
        })

    # ---- Personal OS (2.4.0): paper -> photo -> read -> you confirm ----
    def _read_json_body(self):
        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(length))
            return body if isinstance(body, dict) else None
        except (json.JSONDecodeError, ValueError):
            return None

    # ---- Personal OS (2.5.0): sorting the inbox ----
    def _handle_sort(self):
        """Sends waiting notes to the brain to be sorted. Only when asked:
        each run is at most sorting.MAX_BATCHES requests, because
        OpenRouter's free tier has a daily request limit."""
        body = self._read_json_body() or {}
        try:
            config = load_config()
        except (FileNotFoundError, json.JSONDecodeError):
            self._send_json(500, {"ok": False, "error": "config.json is missing or malformed."})
            return
        if not sorting.waiting(NOTES_DIR) and not body.get("record_ids"):
            self._send_json(200, {"ok": True, "summary": None,
                                  "spoken": "Nothing waiting to be sorted, sir."})
            return
        if config.get("openrouter_api_key", "") in ("", PLACEHOLDER_KEY):
            self._send_json(200, {"ok": False, "error": (
                "No API key configured yet, so I can't sort the inbox. Your notes are safe "
                "in it meanwhile.")})
            return
        ids = body.get("record_ids") if isinstance(body.get("record_ids"), list) else None
        summary = sorting.sort_inbox(tool_brain, config, notes_dir=NOTES_DIR, only_ids=ids,
                                     link=body.get("link", True) is not False)
        try:
            rebuild_graph()
            graph = load_graph()
        except (RuntimeError, ValueError, OSError):
            graph = None
        recs, _ = records.load_all(NOTES_DIR)
        titles = {}
        for rid in summary["needs_you"]:
            if rid in recs:
                try:
                    titles[rid] = records.title_of(recs[rid]["path"])
                except OSError:
                    pass
        self._send_json(200, {"ok": summary["error"] is None or bool(
                                  summary["sorted"] or summary["needs_you"] or summary["unsorted"]),
                              "summary": summary, "graph": graph,
                              "spoken": sorting.spoken_summary(summary, titles)})

    # ---- 3.6.0: "link X and Y" / "unlink X and Y", worked out here, not by the AI ----
    def _handle_links(self):
        body = self._read_json_body()
        if body is None:
            return
        action = "unlink" if body.get("action") == "unlink" else "link"
        got = links.understand(str(body.get("text", "")), NOTES_DIR)
        if not got["ok"]:
            self._send_json(200, {"ok": False, "spoken": got["spoken"], "options": got.get("options", []),
                                  "retry": got.get("retry", [])})
            return
        try:
            spoken = links.apply(action, got["notes"], NOTES_DIR)
            rebuild_graph()
            graph = load_graph()
        except (ValueError, OSError, RuntimeError) as e:
            self._send_json(200, {"ok": False, "spoken": f"That didn't work, sir: {e}"})
            return
        wanted = {os.path.normcase(os.path.abspath(records.abs_path(n["path"], NOTES_DIR)))
                  for n in (records.load_all(NOTES_DIR)[0].get(x["id"]) for x in got["notes"]) if n}
        ids = [nd["id"] for nd in graph["nodes"] if os.path.normcase(os.path.abspath(nd.get("path", ""))) in wanted]
        self._send_json(200, {"ok": True, "spoken": spoken, "graph": graph, "node_ids": ids})

    # ---- 3.7.0: take, link and file notes in one sentence ----
    def _handle_organise(self):
        """3.7.0: "link that in with the two existing notes and file all 3 as X".
        1) organise.py's own parser (no AI needed); 2) if it can't parse the
        sentence, the AI proposes a plan that actions.py checks; 3) either
        way, one Undo for everything it changed."""
        body = self._read_json_body()
        if body is None:
            return
        text = str(body.get("text", "")).strip()[:1000]
        prev = body.get("previous_text")
        prev = str(prev).strip() if prev else None
        # Local AI the AI fallback below is a cloud model -- never in local
        # mode, and never with lines from the local conversation in its history.
        local_mode = local_chat.is_local(body.get("mode"))
        history = local_chat.strip_local(body.get("history") if isinstance(body.get("history"), list) else [])
        focus_id = None
        if body.get("focus_path"):          # 3.8.0: the star last discussed / clicked
            try:
                focus_id = stars._note(str(body["focus_path"]), NOTES_DIR)[1]["id"]
            except (ValueError, OSError):
                focus_id = None
        saved_ids = []

        def capture(t):
            # Already saved (you said "remember ..." or saved it a moment ago)?
            # Use that note -- never a duplicate.
            recs, _ = records.load_all(NOTES_DIR)
            same = [sc for sc in recs.values() if not sc.get("missing")
                    and (sc.get("original_input") or "").strip().lower() == t.strip().lower()]
            if same:
                return max(same, key=lambda sc: sc.get("created") or "")["id"]
            if local_chat.needs_save_ok(body):
                raise local_chat.SaveNeedsOk(local_chat.SAVE_OK_TEXT)
            node = capture_new_note(t, original_input=t, source="typed")[0]
            saved_ids.append(node.get("record_id"))
            return node.get("record_id")

        def remember_fn(t):
            rid = capture(t)
            sc = records.load_all(NOTES_DIR)[0].get(rid)
            if sc is None:
                raise RuntimeError("the new note has no record")
            return sc["id"], sc["path"]

        try:
            config = load_config()
            brain_ok = config.get("openrouter_api_key", "") not in ("", PLACEHOLDER_KEY)
        except (OSError, ValueError):
            config, brain_ok = {}, False
        before = actions.begin(NOTES_DIR)
        try:
            with local_chat.private_if(local_mode):       # local: any cloud call in here is refused
                out = organise.handle(text, NOTES_DIR, previous_text=prev, capture=capture, focus_id=focus_id)
            local_ok = out.get("handled") and out.get("ok")
            if not local_ok and brain_ok and not local_mode and actions.ACTION_HINT_RE.search(text):
                # The parser couldn't place it (or hit a snag): let the AI read it,
                # with the conversation, and check what it proposes.
                planned = actions.handle(text, history, tool_brain, config, NOTES_DIR, remember_fn, focus_id)
                if planned.get("ok") or planned.get("question") or not out.get("handled"):
                    if planned.get("chat"):
                        planned = {"handled": False}
                    else:
                        planned["handled"] = True
                    out = planned
        except local_chat.SaveNeedsOk as e:
            self._send_json(200, {"handled": True, "ok": False, "needs_ok": True, "spoken": str(e)})
            return
        except local_chat.CloudBlocked as e:
            self._send_json(200, {"handled": True, "ok": False, "spoken": str(e)})
            return
        except (OSError, ValueError, RuntimeError) as e:
            self._send_json(200, {"handled": True, "ok": False, "spoken": f"That didn't work, sir: {e}"})
            return
        if out.get("handled"):
            if out.get("ok") and not out.get("undo"):
                out["undo"] = actions.commit(before, NOTES_DIR)
            try:
                rebuild_graph()
                out["graph"] = load_graph()
            except (RuntimeError, ValueError, OSError):
                out["graph"] = None
            out["saved"] = bool(saved_ids)
        self._send_json(200, out)

    # ---- 4.0.0: first run and settings ----
    def _handle_setup(self, route):
        body = self._read_json_body()
        if body is None:
            return
        try:
            if route == "/setup/test":
                ok, msg = setup_flow.test_key(body.get("key"))
                self._send_json(200, {"ok": ok, "message": msg})
            elif route == "/setup/save":
                changes = {k: body[k] for k in ("openrouter_api_key", "address", "user_name", "app_browser", "premium",
                                                 "anthropic_api_key", "clear_anthropic_key", "setup_done") if k in body}
                setup_flow.save(CONFIG_PATH, changes)
                self._send_json(200, {"ok": True, **setup_flow.state(CONFIG_PATH, PLACEHOLDER_KEY, NOTES_DIR)})
            elif route == "/setup/claude-check":     # which Claude is on this PC, signed in, and (test) answering
                self._send_json(200, {"ok": True, **premium.check_claude_code(test=bool(body.get("test")))})
            elif route == "/setup/samples":
                msg = setup_flow.add_samples(NOTES_DIR) if body.get("on") else setup_flow.remove_samples(NOTES_DIR)
                rebuild_graph()
                self._send_json(200, {"ok": True, "message": msg, "graph": load_graph()})
            else:
                self._send_json(404, {"ok": False, "error": "unknown setup step"})
        except (ValueError, OSError, RuntimeError) as e:
            self._send_json(200, {"ok": False, "message": str(e)})

    # ---- 3.8.0: the right-click star menu ----
    def _handle_stars(self):
        body = self._read_json_body()
        if body is None:
            return
        op = body.get("op")
        try:
            if op == "rename":
                spoken, token = stars.rename(body.get("path"), body.get("title"), NOTES_DIR)
            elif op == "edit":
                spoken, token = stars.edit(body.get("path"), body.get("text"), NOTES_DIR)
            elif op == "delete":
                spoken, token = stars.delete(body.get("path"), NOTES_DIR)
            elif op == "link":
                spoken, token = stars.link(body.get("path"), body.get("other"), NOTES_DIR)
            elif op == "unlink":
                spoken, token = stars.unlink(body.get("path"), body.get("other"), NOTES_DIR)
            elif op == "categorise":
                paths = body.get("paths") if isinstance(body.get("paths"), list) else [body.get("path")]
                spoken, token = stars.categorise(paths, body.get("name"), NOTES_DIR)
            elif op == "uncategorise":
                paths = body.get("paths") if isinstance(body.get("paths"), list) else [body.get("path")]
                spoken, token = stars.uncategorise(paths, NOTES_DIR)
            elif op == "rename_named":      # "rename the category X to Y"
                got = links.resolve(str(body.get("old", "")), links._catalogue(NOTES_DIR))
                if got[0] != "one":
                    raise ValueError(f"I can't tell which one '{body.get('old')}' is" if got[0] == "many"
                                     else f"I can't find '{body.get('old')}'")
                spoken, token = stars.rename(records.abs_path(records.load_all(NOTES_DIR)[0][got[1]["id"]]["path"], NOTES_DIR),
                                             body.get("new"), NOTES_DIR)
            else:
                raise ValueError("unknown star action")
            rebuild_graph()
            self._send_json(200, {"ok": True, "spoken": spoken, "undo": token, "graph": load_graph()})
        except (ValueError, OSError, RuntimeError) as e:
            self._send_json(200, {"ok": False, "spoken": f"I couldn't do that, sir: {e}"})

    # ---- 3.7.0: requests in your own words ("link that with the two others and file all 3 as ...") ----
    def _handle_actions(self, route):
        body = self._read_json_body()
        if body is None:
            return
        if route == "/actions/undo":
            try:
                spoken = actions.undo(str(body.get("token", "")), NOTES_DIR)
                rebuild_graph()
                self._send_json(200, {"ok": True, "spoken": spoken, "graph": load_graph()})
            except (ValueError, OSError, RuntimeError) as e:
                self._send_json(200, {"ok": False, "spoken": f"I can't undo that, sir: {e}"})
            return
        try:
            config = load_config()
        except (OSError, ValueError):
            config = {}
        if local_chat.is_local(body.get("mode")):
            self._send_json(200, {"ok": False, "mode": "local", "spoken": "Local mode is on, so I won't send that "
                                  "to a cloud model to work out, sir. Say it directly, or switch the AI to cloud."})
            return
        if config.get("openrouter_api_key", "") in ("", PLACEHOLDER_KEY):
            self._send_json(200, {"ok": False, "spoken": "I need an OpenRouter key in config.json to understand that, sir. "
                                  "Saying it directly still works: link mic and image reading."})
            return

        def remember_fn(text):
            node = capture_new_note(text, original_input=text, source="typed", mode="phrase")[0]
            sc = records.find_by_path(node["path"], NOTES_DIR)
            if sc is None:
                raise RuntimeError("the new note has no record")
            return sc["id"], sc["path"]

        history = local_chat.strip_local(body.get("history") if isinstance(body.get("history"), list) else [])
        out = actions.handle(str(body.get("request", ""))[:1000], history, tool_brain, config, NOTES_DIR, remember_fn)
        if out.get("ok"):
            try:
                rebuild_graph()
                out["graph"] = load_graph()
            except (RuntimeError, ValueError, OSError):
                pass
        self._send_json(200, out)

    # ---- Personal OS (2.6.0): loops and projects ----
    def _handle_loops_post(self, route):
        body = self._read_json_body()
        if body is None:
            self._send_json(400, {"ok": False, "error": "Malformed request body."})
            return
        try:
            if route == "/loops/update":
                loops.update_loop(body.get("record_id"), body.get("action"), due=body.get("due"),
                                  notes_dir=NOTES_DIR)
                spoken = {"done": "Done, sir. One less thing to carry.", "drop": "Dropped, sir.",
                          "reopen": "Reopened, sir.", "due": "Date noted, sir."}[body.get("action")]
            elif route == "/projects/create":
                sc = loops.create_project(body.get("name"), body.get("record_ids") or [],
                                          outcome=body.get("outcome"), target=body.get("target"),
                                          notes_dir=NOTES_DIR)
                rebuild_graph()
                spoken = f"Project started, sir: '{body.get('name', '').strip()}'."
            else:
                changes = {k: body[k] for k in ("status", "outcome", "target", "add") if k in body}
                loops.update_project(body.get("project_id"), notes_dir=NOTES_DIR, **changes)
                spoken = "Project updated, sir."
        except (ValueError, KeyError) as e:
            self._send_json(200, {"ok": False, "error": str(e)})
            return
        self._send_json(200, {"ok": True, "spoken": spoken})

    # ---- Personal OS (2.7.0): reviews ----
    def _handle_reviews_post(self, route):
        body = self._read_json_body()
        if body is None or body.get("kind") not in reviews.TITLES:
            self._send_json(400, {"ok": False, "error": "Malformed request body."})
            return
        try:
            if route == "/reviews/mark":
                note = reviews.mark(body["kind"], body.get("action"), notes_dir=NOTES_DIR)
                self._send_json(200, {"ok": True, "spoken": note})
                return
            answers = [(a.get("question", ""), a.get("answer", "")) for a in body.get("answers", [])
                       if isinstance(a, dict)]
            sc = reviews.save_answers(body["kind"], answers, source=body.get("source", "typed"),
                                      notes_dir=NOTES_DIR)
            if sc:
                rebuild_graph()
            self._send_json(200, {"ok": True, "saved": bool(sc),
                                  "spoken": "Saved to your journal, sir." if sc else "Nothing to save. That's fine."})
        except (ValueError, OSError) as e:
            self._send_json(200, {"ok": False, "error": str(e)})

    def _handle_sort_decide(self):
        body = self._read_json_body()
        if body is None:
            self._send_json(400, {"ok": False, "error": "Malformed request body."})
            return
        try:
            sc = sorting.decide_for_you(body.get("record_id"), body.get("action"),
                                        home=body.get("home"), notes_dir=NOTES_DIR)
        except ValueError as e:
            self._send_json(200, {"ok": False, "error": str(e)})
            return
        where = sorting.HOME_WORDS.get(sc["home"], "the inbox")
        self._send_json(200, {"ok": True, "home": sc["home"], "status": sc["status"],
                              "spoken": f"Very good, sir. It's in {where}."
                              if sc["status"] == "sorted" else "Back in the inbox, sir."})

    # ---- The stare ----
    def _handle_watch_nudge(self):
        """The screen has sat still past the threshold: ONE frame to the
        brain for one dry, useful nudge. Respects "give me a minute"."""
        body = self._read_json_body() or {}
        if focus_session.is_quiet():
            self._send_json(200, {"ok": True, "line": None, "quiet": True})
            return
        image = (body.get("image_base64") or "").strip()
        if not image:
            self._send_json(200, {"ok": False, "error": "No frame arrived."})
            return
        try:
            config = load_config()
        except (FileNotFoundError, json.JSONDecodeError):
            self._send_json(500, {"ok": False, "error": "config.json is missing or malformed."})
            return
        if config.get("openrouter_api_key", "") in ("", PLACEHOLDER_KEY):
            self._send_json(200, {"ok": False, "error": "No API key configured yet, so I can't look at the screen."})
            return
        messages = [
            {"role": "system", "content": STARE_SYSTEM_PROMPT},
            {"role": "user", "content": [
                {"type": "text", "text": "The screen hasn't changed for a while. What might I be stuck on?"},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image}"}},
            ]},
        ]
        try:
            line, model_used, _n = call_brain(config, messages)
        except RuntimeError as e:
            self._send_json(200, {"ok": False, "error": str(e)})
            return
        self._send_json(200, {"ok": True, "line": (line or "").strip(), "model_used": model_used})

    # ---- The eyes ----
    def _handle_eyes_nudge(self):
        """The page decided a posture has lasted long enough; this picks
        the line (and, for the phone during a focus session, counts the
        drift). Only the kind of posture arrives -- never a frame."""
        body = self._read_json_body() or {}
        kind = body.get("kind")
        if kind not in ("phone", "slouch", "away"):
            self._send_json(400, {"ok": False, "error": "unknown posture"})
            return
        if focus_session.is_quiet():
            self._send_json(200, {"ok": True, "line": None, "quiet": True})
            return
        session = focus_session.get_current_session()
        counted = False
        line = None
        if kind == "phone" and session is not None and session.ended_at is None:
            line = session.phone_drift()
            counted = line is not None
        if line is None:
            pool = {"phone": focus_session.PHONE_LINES, "slouch": focus_session.SLOUCH_LINES,
                    "away": focus_session.AWAY_LINES}[kind]
            line = random.choice(pool)
        self._send_json(200, {"ok": True, "line": line, "counted_as_drift": counted})

    def _handle_look(self):
        """"Look at me": ONE webcam frame to the brain."""
        body = self._read_json_body() or {}
        question = (body.get("question") or "").strip()
        image = (body.get("image_base64") or "").strip()
        if not image:
            self._send_json(200, {"ok": False, "error": "My eyes are off, sir. Press the eye button first."})
            return
        try:
            config = load_config()
        except (FileNotFoundError, json.JSONDecodeError):
            self._send_json(500, {"ok": False, "error": "config.json is missing or malformed."})
            return
        if config.get("openrouter_api_key", "") in ("", PLACEHOLDER_KEY):
            self._send_json(200, {"ok": False, "error": (
                "No API key configured yet, so I can't look. Put your free OpenRouter key in config.json.")})
            return
        messages = [
            {"role": "system", "content": LOOK_SYSTEM_PROMPT},
            {"role": "user", "content": [
                {"type": "text", "text": question or "Look at me."},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image}"}},
            ]},
        ]
        try:
            answer, model_used, _n = call_brain(config, messages)
        except RuntimeError as e:
            self._send_json(200, {"ok": False, "error": str(e)})
            return
        self._send_json(200, {"ok": True, "answer": answer, "model_used": model_used})

    def _handle_paper_extract(self):
        """Reads the page with the vision model. Saves NOTHING: the text
        comes back to the page for you to check, correct and confirm."""
        body = self._read_json_body()
        if body is None:
            self._send_json(400, {"ok": False, "error": "Malformed request body."})
            return
        try:
            data, _ext = inbox.decode_photo(body.get("image_base64", ""))
        except ValueError as e:
            self._send_json(200, {"ok": False, "error": f"Couldn't use that photo: {e}."})
            return
        try:
            config = load_config()
        except (FileNotFoundError, json.JSONDecodeError):
            self._send_json(500, {"ok": False, "error": "config.json is missing or malformed."})
            return
        def note(status, **facts):
            activity.log("paper_read", NOTES_DIR, status=status, **facts)
        result = inbox.read_paper(call_brain, config, data, _ext,
                                  vision_available=_vision_available(config), log=note)
        self._send_json(200, result)

    def _handle_paper_save(self):
        body = self._read_json_body()
        if body is None:
            self._send_json(400, {"ok": False, "error": "Malformed request body."})
            return
        extracted = body.get("extracted_text")
        try:
            sidecar, note_path = inbox.save_paper(
                body.get("photo_base64", ""), body.get("final_text", ""),
                extracted_text=extracted if isinstance(extracted, str) else None,
                model_used=body.get("model_used"), notes_dir=NOTES_DIR)
        except ValueError as e:
            self._send_json(200, {"ok": False, "error": f"Not saved: {e}."})
            return
        except OSError as e:
            self._send_json(200, {"ok": False, "error": f"Could not save that page: {e}"})
            return
        try:
            rebuild_graph()
            graph = load_graph()
        except (RuntimeError, ValueError, OSError) as e:
            self._send_json(200, {"ok": True, "warning": f"Saved, but the galaxy didn't refresh: {e}"})
            return
        node = next((n for n in graph["nodes"] if n.get("path") == note_path), None)
        neighbor_id = None
        if node is not None:
            node["record_id"] = sidecar["id"]
            for link in graph["links"]:
                if node["id"] in (link["source"], link["target"]):
                    neighbor_id = link["target"] if link["source"] == node["id"] else link["source"]
                    break
        title = records.title_of(note_path)
        self._send_json(200, {
            "ok": True, "node": node, "neighbor_id": neighbor_id, "graph": graph,
            "confirmation": f"Your page is in the inbox, sir: '{title}'. The photo is kept with it.",
        })

    def _handle_see(self):
        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(length))
            question = body.get("message", "").strip()
            image_base64 = body.get("image_base64", "").strip()
        except (json.JSONDecodeError, ValueError):
            self._send_json(400, {"error": "Malformed request body."})
            return

        if not question:
            self._send_json(400, {"error": "Empty message."})
            return

        # Local AI screen questions use a cloud vision model, so they
        # are refused while the chat is local (local vision is a later stage).
        if local_chat.is_local(body.get("mode")):
            self._send_json(200, {"answer": "", "mode": "local", "error": (
                "Local mode is on, so I won't send your screen or your question to a cloud model, sir. "
                "Switch the AI to cloud to ask about the screen.")})
            return

        # The frame is captured client-side at the moment of asking, never
        # cached, if the client couldn't produce one (share ended, denied,
        # etc.), that's reported honestly rather than answering blind.
        if not image_base64:
            self._send_json(200, {
                "answer": "",
                "error": "No image was received — is the screen share still active?",
            })
            return

        try:
            config = load_config()
        except (FileNotFoundError, json.JSONDecodeError):
            self._send_json(500, {"error": "config.json is missing or malformed."})
            return

        if config.get("openrouter_api_key", "") in ("", PLACEHOLDER_KEY):
            self._send_json(200, {
                "answer": "",
                "error": (
                    "No API key configured yet — put your free OpenRouter key "
                    "in config.json (openrouter_api_key) and ask again."
                ),
            })
            return

        messages = [
            {"role": "system", "content": SIGHT_SYSTEM_PROMPT},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": question},
                    {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image_base64}"}},
                ],
            },
        ]

        try:
            answer, model_used, switch_note = call_brain(config, messages)
        except RuntimeError as e:
            self._send_json(200, {"answer": "", "error": str(e)})
            return

        self._send_json(200, {
            "answer": answer,
            "model_used": model_used,
            "switch_note": switch_note,
        })

    def _handle_model_status(self):
        """What brain is actually active right now, for the on-screen chip."""
        override = _override()
        if override is not None:
            label = prettify_model_label(override)
        else:
            try:
                config = load_config()
                chain = config.get("model_chain") or DEFAULT_MODEL_CHAIN
                label = prettify_model_label(chain[0]) if chain else "UNKNOWN"
            except (FileNotFoundError, json.JSONDecodeError):
                label = "UNKNOWN"
        self._send_json(200, {"label": label, "overridden": override is not None})

    def _handle_chat_mode(self, route):
        """Local AI. POST /chat/mode {"mode": "local"|"cloud", "include_memory"?}
        switches the chat's AI (runtime only). Nothing is carried between the two
        conversations; POST /chat/carry-over {"confirmed": true} copies the local
        turns into the cloud conversation, and only with that explicit flag."""
        body = self._read_json_body()
        if body is None:
            self._send_json(400, {"ok": False, "error": "Malformed request body."})
            return
        try:
            config = load_config()
        except (OSError, ValueError):
            config = {}
        if route == "/chat/carry-over":
            if local_chat.mode() != "cloud":
                self._send_json(200, {"ok": False, "error": "Switch the chat to cloud first; nothing was moved."})
                return
            moved = local_chat.carry_over(body.get("confirmed"))
            if not moved:
                self._send_json(200, {"ok": False, "error": "Nothing was moved: it needs your confirmation "
                                      "(and a local conversation to move)."})
                return
            conv = cloud_conv()
            history = conversation_history if conv is None else conv.history
            history.extend(moved)
            del history[:-MAX_HISTORY_TURNS * 2]
            self._send_json(200, {"ok": True, "moved_turns": len(moved) // 2,
                                  "spoken": f"Very good, sir: the cloud model can now see the last "
                                            f"{len(moved) // 2} local exchange(s)."})
            return
        new_mode = body.get("mode")
        if new_mode not in local_chat.MODES and "include_memory" in body:
            local_chat.set_memory(body.get("include_memory") is True, NOTES_DIR)
            self._send_json(200, dict(local_chat.describe(config, notes_dir=NOTES_DIR), ok=True))
            return
        try:
            local_chat.set_mode(new_mode, body.get("include_memory") if "include_memory" in body else None,
                                notes_dir=NOTES_DIR)
        except ValueError as e:
            self._send_json(200, {"ok": False, "error": str(e)})
            return
        out = dict(local_chat.describe(config, health=new_mode == "local", notes_dir=NOTES_DIR), ok=True)
        if new_mode == "local":
            conv = out.get("conversation")
            out["spoken"] = (f"Local mode, sir: {out['local_model']} on this computer. Nothing in this chat goes "
                             "to a cloud AI; the conversation is saved privately on this PC."
                             + (f" Carrying on with \"{conv['title']}\"." if conv else "")
                             + ("" if out.get("local_status") == "ok" else " " + (out.get("local_message") or "")))
        else:
            out["spoken"] = "Back on the cloud brain, sir." + (
                " Your local conversation stays private unless you choose to bring it along." if out["local_turns"] else "")
        self._send_json(200, out)

    def _handle_local(self, route, body):
        """Local AI the saved local conversations and long-term memories
        (local_memory.py). Everything here stays on this PC: no model is called,
        and it all runs under local_chat.private(), so even a bug can't reach a
        cloud model from here. Deleting/forgetting moves things to a bin."""
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
        arg = lambda k: (q.get(k) or [""])[0]
        if body is None and route not in ("/local/conversations", "/local/conversation", "/local/memories"):
            self._send_json(400, {"ok": False, "error": "Malformed request body."})
            return
        body = body or {}
        try:
            with local_chat.private():
                out = self._local_route(route, body, arg)
        except local_memory.MemoryError_ as e:
            out = {"ok": False, "error": str(e)}
        except (OSError, local_memory.sqlite3.Error) as e:
            out = {"ok": False, "error": f"Your private memory couldn't be read or saved ({e.__class__.__name__})."}
        if out is None:
            self.send_error(404, "Not found")
            return
        self._send_json(200, out)

    def _local_route(self, route, body, arg):
        nd = NOTES_DIR
        open_id = lambda: (local_chat.snapshot()["conversation"] or {}).get("id")
        if route == "/local/conversations":
            convs = local_memory.list_conversations(nd, deleted=arg("bin") == "1")
            query = arg("q").strip()
            if not query:
                return {"ok": True, "conversations": convs, "open": open_id()}
            rng, rest = local_memory.date_range(query)
            hits = local_memory.search_messages(rest, nd, limit=40, rng=rng)
            by_conv = {}
            for h in hits:
                by_conv.setdefault(h["conv_id"], []).append(h)
            words = local_memory.terms(rest)
            titled = {c["id"] for c in convs if words and all(w in c["title"].lower() for w in words)}
            keep = [dict(c, hits=by_conv.get(c["id"], [])[:3]) for c in convs if c["id"] in by_conv or c["id"] in titled]
            return {"ok": True, "conversations": keep, "open": open_id(), "query": query}
        if route == "/local/conversation":
            conv = local_memory.get_conversation(arg("id"), nd, with_messages=True)
            if not conv:
                raise local_memory.MemoryError_("There's no saved conversation with that id.")
            return {"ok": True, "conversation": conv}
        if route == "/local/memories":
            query = arg("q").strip()
            if query:
                rng, rest = local_memory.date_range(query)
                mems = [m for m in local_memory.search_memories(rest, nd, limit=50, rng=rng) if m["matched"] or not rest.strip()]
            else:
                mems = local_memory.list_memories(nd, deleted=arg("bin") == "1")
            return {"ok": True, "memories": mems}
        cid = body.get("id")
        if route == "/local/conversation/open":
            local_chat.set_mode("local", notes_dir=nd)              # a local conversation is only ever continued locally
            conv = local_chat.open_conversation(cid, nd)
            return {"ok": True, **local_chat.snapshot(), "conversation": conv,
                    "spoken": f"Reopened \"{conv['title']}\", sir. Carry on whenever you like."}
        if route == "/local/conversation/new":
            local_chat.set_mode("local", notes_dir=nd)
            local_chat.reset(nd)
            return {"ok": True, **local_chat.snapshot(), "spoken": "A fresh local conversation, sir. The last one is saved."}
        if route == "/local/conversation/rename":
            conv = local_memory.rename_conversation(cid, body.get("title"), nd)
            local_chat.renamed(cid, conv["title"])
            return {"ok": True, "conversation": conv}
        if route == "/local/conversation/delete":
            conv = local_memory.delete_conversation(cid, nd)
            local_chat.forget_open(cid, nd)
            activity.log("local_conversation_deleted", nd, conversation_id=cid)
            return {"ok": True, **local_chat.snapshot(), "conversation": conv,
                    "spoken": f"\"{conv['title']}\" is in the bin, sir; it can be restored."}
        if route == "/local/conversation/restore":
            conv = local_memory.restore_conversation(cid, nd)
            activity.log("local_conversation_restored", nd, conversation_id=cid)
            return {"ok": True, "conversation": conv}
        mid = body.get("id")
        if route == "/local/memories/add":
            m, status = local_memory.add_memory(body.get("text"), nd, source_conv=None, force=body.get("force") is True)
            if status == "saved":
                activity.log("local_memory_saved", nd, memory_id=m["id"])
            return {"ok": status == "saved", "status": status, "memory": m,
                    "error": None if status == "saved" else f"Memory #{m['id']} already says that: {m['text']}"}
        if route == "/local/memories/update":
            m = local_memory.update_memory(mid, body.get("text"), nd)
            activity.log("local_memory_edited", nd, memory_id=m["id"])
            return {"ok": True, "memory": m}
        if route == "/local/memories/forget":
            m = local_memory.forget_memory(mid, nd)
            activity.log("local_memory_forgotten", nd, memory_id=m["id"])
            return {"ok": True, "memory": m}
        if route == "/local/memories/restore":
            m = local_memory.restore_memory(mid, nd)
            activity.log("local_memory_restored", nd, memory_id=m["id"])
            return {"ok": True, "memory": m}
        return None

    def _handle_model_swap(self):
        global runtime_override_model

        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(length))
            raw_text = body.get("message", "").strip()
        except (json.JSONDecodeError, ValueError):
            self._send_json(400, {"ok": False, "error": "Malformed request body."})
            return

        # "List brains" is checked against the RAW text (no lead-verb strip:
        # there's no verb like "switch to" in front of it).
        listish = normalize_brain_request(raw_text)
        if listish in LIST_PHRASES:
            free = [entry_label(e) for e in MODEL_REGISTRY if e["tier"] == "free"]
            paid = [entry_label(e) for e in MODEL_REGISTRY if e["tier"] == "paid"]
            summary = f"Free: {', '.join(free)}. Paid: {', '.join(paid)}."
            self._send_json(200, {
                "ok": True, "list": True, "free": free, "paid": paid,
                "confirmation": summary,
            })
            return

        name = normalize_brain_request(extract_brain_name(raw_text))

        if not name or name in REVERT_PHRASES:
            runtime_override_model = None
            self._send_json(200, {
                "ok": True,
                "reverted": True,
                "label": "the free rotation",
                "confirmation": swap_line("openrouter/free", "the free rotation"),
            })
            return

        # Fast path: an exact, unambiguous phrase.
        if name in ALIAS_TO_SLUG:
            slug = ALIAS_TO_SLUG[name]
            runtime_override_model = slug
            label = prettify_model_label(slug)
            self._send_json(200, {
                "ok": True, "reverted": False, "slug": slug, "label": label,
                "confirmation": swap_line(slug, label),
            })
            return

        # Flexible path: tier/family/version words, e.g. "claude paid",
        # "the latest opus", "sonnet 5 pro paid" (filler words are simply
        # ignored if they don't match anything meaningful).
        tokens = name.split()
        candidates, latest = find_candidates(tokens)

        if len(candidates) == 1:
            entry = candidates[0]
            runtime_override_model = entry["slug"]
            label = entry_label(entry)
            self._send_json(200, {
                "ok": True, "reverted": False, "slug": entry["slug"], "label": label,
                "confirmation": swap_line(entry["slug"], label),
            })
            return

        if len(candidates) > 1:
            if latest:
                entry = max(candidates, key=lambda e: e["version"])
                runtime_override_model = entry["slug"]
                label = entry_label(entry)
                self._send_json(200, {
                    "ok": True, "reverted": False, "slug": entry["slug"], "label": label,
                    "confirmation": swap_line(entry["slug"], label, ", the latest"),
                })
                return

            # THE RULE THAT MAKES THIS SAFE: ambiguous means ASK, never guess.
            labels = [entry_label(e) for e in candidates]
            if len(labels) == 2:
                question = f"Did you mean {labels[0]} or {labels[1]}, sir? You have both available."
            else:
                question = f"Which did you mean, sir? You have {', '.join(labels[:-1])}, or {labels[-1]} available."
            self._send_json(200, {
                "ok": False, "clarify": True, "error": question,
                "options": [{"label": entry_label(e), "value": sorted(e["aliases"])[0]} for e in candidates],
            })
            return

        # Zero candidates, THE RULE THAT MAKES THIS SAFE, part two: refuse
        # rather than silently substitute a different tier/model. Say
        # exactly what's missing and what DOES exist nearby.
        tier = "free" if "free" in tokens else ("paid" if "paid" in tokens else None)
        family = next((FAMILY_WORDS[t] for t in tokens if t in FAMILY_WORDS), None)
        subfamily = next((SUBFAMILY_WORDS[t] for t in tokens if t in SUBFAMILY_WORDS), None)

        if tier and subfamily:
            nearby = ", ".join(entry_label(e) for e in MODEL_REGISTRY if e["subfamily"] == subfamily)
            msg = f"There's no {tier} {subfamily.title()}, sir. What I have there: {nearby or 'nothing under that name'}."
        elif tier and family:
            nearby = describe_available(family=family)
            msg = f"There's no {tier} option for {family.title()}, sir. What I have there: {nearby or 'nothing under that name'}."
        else:
            all_labels = ", ".join(entry_label(e) for e in MODEL_REGISTRY)
            msg = f"I don't have a brain matching '{name}', sir. What I do have: {all_labels}."
        self._send_json(200, {"ok": False, "error": msg})

    # ---- Focus sessions ----
    # One dispatcher for every focus voice/chat command. The viewer only
    # has to decide "is this focus-related at all" (see isAnyFocusTrigger
    # in index.html); which specific command it is gets decided here,
    # in one place, backed by focus_commands.py's tested parsing.
    def _handle_focus_command(self):
        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(length))
            text = body.get("message", "").strip()
            # The desktop card sends its button presses through
            # this same route with from_card=true. The card has no voice,
            # so its replies get queued for the viewer to speak (below),
            # and a card re-target takes the card-trap path.
            from_card = bool(body.get("from_card"))
        except (json.JSONDecodeError, ValueError, AttributeError):
            self._send_json(400, {"ok": False, "error": "Malformed request body."})
            return

        session = focus_session.get_current_session()
        active = session is not None and session.status_dict()["active"]
        outcome = None

        if focus_commands.is_start_command(text):
            answer = self._focus_start(text)
        elif focus_commands.is_retarget_command(text):
            # Ahead of every other focus command and of any screen-share
            # route, so mid-session "lock this tab" always means the target.
            outcome, answer = focus_session.retarget(
                get_tab_fn=tab_watcher.get_active_tab,
                get_window_fn=windows_focus.get_frontmost_window,
                from_card=from_card,
            )
        # Drill-sergeant callouts. Works with or without a
        # session running (it applies to the next one too). OFF first.
        elif focus_commands.is_drill_off_command(text):
            focus_session.set_drill_mode(False)
            answer = "Very good, sir. Back to the usual manner."
        elif focus_commands.is_drill_on_command(text):
            focus_session.set_drill_mode(True)
            answer = "Drill sergeant mode. You asked for this, sir."
        elif not active:
            answer = "There's no focus session running right now, sir."
        elif focus_commands.is_abort_command(text):
            answer = self._focus_abort(session)
        elif focus_commands.is_stop_command(text):
            answer = self._focus_stop(session)
        elif focus_commands.is_pause_command(text):
            session.pause()
            answer = "Paused, sir."
        elif focus_commands.is_resume_command(text):
            session.resume()
            answer = "Resumed, sir."
        elif focus_commands.is_extend_command(text):
            minutes = focus_commands.parse_extend_minutes(text)
            session.extend(minutes)
            answer = f"Extended by {minutes} minutes, sir."
        elif focus_commands.is_snooze_command(text):
            seconds = focus_commands.parse_snooze_seconds(text, focus_session.DEFAULT_SNOOZE_SECONDS)
            session.snooze(seconds)
            answer = f"Snoozed for {seconds} seconds, sir."
        elif focus_commands.is_excuse_command(text):
            session.set_excuse()
            answer = "Noted, sir. I'll stay quiet until you're back."
        elif focus_commands.is_nag_interval_command(text):
            seconds = focus_commands.parse_nag_interval_seconds(text, focus_session.DEFAULT_NAG_INTERVAL_SECONDS)
            session.set_nag_interval(seconds)
            answer = f"I'll call you out every {seconds} seconds while you're drifted, sir."
        elif focus_commands.is_status_command(text):
            answer = self._focus_status_line(session)
        else:
            answer = "I didn't catch that as a focus command, sir."

        if from_card:
            focus_session.announce(answer)

        # True only when this reply IS the "what are we focusing on?"
        # question, so the viewer opens its one-answer window then and only
        # then (not after every reply that happens while the lock is
        # deferred, e.g. the "Go to it, sir" re-arm).
        asks_intent = bool(answer) and answer.startswith(focus_session.DEFERRED_START_LINE)

        self._send_json(200, {
            "ok": True, "answer": answer, "outcome": outcome, "asks_intent": asks_intent,
            "status": focus_session.get_status(),
        })

    def _focus_start(self, text):
        task, minutes = focus_commands.parse_start_command(text)
        focus_session.start_session(
            task, minutes,
            get_tab_fn=tab_watcher.get_active_tab,
            get_window_fn=windows_focus.get_frontmost_window,
        )

        tab_ok = tab_watcher.any_debug_browser_running()
        window_ok, window_reason = windows_focus.frontmost_available()
        tracking_note = ""
        if not tab_ok and not window_ok:
            tracking_note = (
                " I can't see what you're doing right now though — no browser "
                "with tab tracking is running and I can't read the active "
                f"window ({window_reason}) — so I won't be able to flag drift "
                "for this session."
            )

        streak = focus_session.current_streak()
        streak_note = f" Current streak: {streak}." if streak else ""

        if focus_session.get_status().get("deferred"):
            # Don't lock the Jarvis tab itself just because
            # that's where the session was started from. Ask the user to
            # move to what they're actually working on first, and ask
            # the intent question in the same breath, the viewer opens
            # a one-shot mic window for the answer right after this line
            # finishes speaking (or the user can just type it).
            return f"{focus_session.DEFERRED_START_LINE}{tracking_note}{streak_note}"

        if task:
            return f"Focus session started, sir — {minutes} minutes on \"{task}\".{tracking_note}{streak_note}"
        return (
            f"Focus session started, sir — {minutes} minutes. "
            f"I've locked onto wherever you are right now.{tracking_note}{streak_note}"
        )

    def _focus_stop(self, session):
        report = session.report()
        focus_session.stop_session(reason="stopped")
        return focus_session.report_line(report, "stopped", session.task)

    def _focus_abort(self, session):
        report = session.report()
        focus_session.stop_session(reason="aborted")
        return focus_session.report_line(report, "aborted", session.task)

    def _focus_status_line(self, session):
        status = session.status_dict()
        m, s = divmod(status["remaining_seconds"], 60)
        state = "paused" if status["paused"] else ("drifted" if status["is_drifted"] else "on track")
        task_part = f' on "{status["task"]}"' if status["task"] else ""
        return f"{m}m {s}s left{task_part}, sir. You're currently {state}."

    def _handle_focus_status(self):
        # Deliberately non-destructive: this is a plain read, safe for any
        # number of pollers (the browser viewer's 4s poll, focus_overlay.py's
        # 1s poll, several browser tabs at once, whatever else shows up
        # later). It used to also drain the announcement queue here, which
        # meant focus_overlay.py -- polling 4x more often, and never even
        # looking at that field -- silently won the race for nearly every
        # drift/recovery callout before the browser ever saw it. See
        # _handle_focus_announcements for where that queue is actually
        # drained now, by exactly one intended consumer.
        status = focus_session.get_status()
        # Whether the screen is being watched (for the card's face).
        self._send_json(200, {"status": status, "watching": screen_watch_active()})

    def _handle_focus_announcements(self):
        # The one-time delivery of queued spoken/chat lines (drift callouts,
        # welcome-backs, "Locked on, sir.", etc). Destructive by design --
        # each line is meant to be said once. Only the browser viewer's
        # background poll should ever call this; focus_overlay.py and
        # anything else that just wants the countdown/drift state uses the
        # non-destructive /focus/status above instead.
        announcements = focus_session.pop_announcements()
        self._send_json(200, {"announcements": announcements})

    # ---- The one-shot "what are we focusing on?" answer ----
    # Deliberately its own endpoint, not routed through _handle_focus_command
    # and its trigger-phrase matching, this is a direct answer to a
    # question Jarvis just asked, not a new command that needs to look
    # like "start a focus session" or "pause my session" to be understood.
    def _handle_focus_intent(self):
        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(length))
            text = body.get("message", "").strip()
        except (json.JSONDecodeError, ValueError):
            self._send_json(400, {"ok": False, "error": "Malformed request body."})
            return

        session = focus_session.get_current_session()
        active = session is not None and session.status_dict()["active"]
        if not active:
            self._send_json(200, {
                "ok": False,
                "answer": "There's no focus session running right now, sir.",
                "status": focus_session.get_status(),
            })
            return

        session.set_intent(text)
        self._send_json(200, {
            "ok": True,
            "answer": focus_session.INTENT_ACK_LINE,
            "status": focus_session.get_status(),
        })

    # ---- The phone app's routes, and pairing from the PC ----
    def _q(self, k, default=""):
        return (urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query).get(k) or [default])[0]

    def _cookie_secure(self):
        return True       # Tailscale Serve is HTTPS; browsers also accept Secure cookies on http://localhost

    def _handle_mobile_get(self, route):
        if route == "/devices":
            if self._is_remote():
                self.send_error(404, "Not found")
                return
            self._send_json(200, {"ok": True, "devices": devices.list_devices(NOTES_DIR), "remote": remote_diag(),
                                  "pending_codes": devices.pending_codes()})
            return
        if route == "/mobile/session":
            dev = self._device
            self._send_json(200, {"ok": True, "remote": self._is_remote(),
                                  "signed_in": bool(dev) or not self._is_remote(),
                                  "device": dev and {k: dev[k] for k in ("id", "name", "created")},
                                  "server_time": records.now_iso()})
            return
        try:
            if route == "/mobile/status":
                out = self._mobile_status()
            elif route == "/mobile/notes":
                out = {"ok": True, "notes": mobile_sync.list_notes(self._q("q"), NOTES_DIR, home=self._q("home") or None)}
            elif route == "/mobile/note":
                out = {"ok": True, "note": mobile_sync.read_note(self._q("id"), NOTES_DIR)}
            elif route == "/mobile/devices":
                me = (self._device or {}).get("id")
                out = {"ok": True, "devices": [dict(d, this=d["id"] == me) for d in devices.list_devices(NOTES_DIR)]}
            elif route == "/mobile/improvements":
                out = dict(ok=True, items=improvements.list_items(NOTES_DIR), **improvements.labels())
            elif route == "/mobile/settings":
                out = self._mobile_settings()
            else:
                self.send_error(404, "Not found")
                return
        except (ValueError, OSError) as e:
            out = {"ok": False, "error": str(e)}
        self._send_json(200, out)

    def _mobile_status(self):
        """What the phone shows at a glance: the chat mode, and counts (no text)."""
        try:
            config = load_config()
        except (OSError, ValueError):
            config = {}
        recs, _ = records.load_all(NOTES_DIR)
        live = [sc for sc in recs.values() if not sc.get("missing")]
        inbox_items = [sc for sc in live if sc.get("home") == "INBOX" and sc.get("status") == "unprocessed"]
        today = datetime.date.today().isoformat()
        open_loops = [sc["loop"] for sc in live if (sc.get("loop") or {}).get("state") == "open"]
        out = {"ok": True, "server_time": records.now_iso(), "chat": local_chat.snapshot(),
               "inbox": len(inbox_items), "inbox_private": sum(1 for sc in inbox_items if records.is_local_only(sc)),
               "open_loops": len(open_loops), "overdue": sum(1 for l in open_loops if l.get("due") and l["due"] < today),
               "due_today": sum(1 for l in open_loops if l.get("due") == today),
               "cloud_key": config.get("openrouter_api_key", "") not in ("", PLACEHOLDER_KEY)}
        if self._q("health") == "1":            # is the local model ready, or cold (first reply loads it)?
            s = local_chat.settings(config)
            out["local"] = {"model": s["model"], "enabled": s["enabled"]}
            try:
                h = local_ai.health(local_chat.effective_config(config))
                out["local"].update(status=h["status"], message=h.get("message"), loaded=bool(h.get("loaded")))
            except Exception as e:  # noqa: BLE001 -- a status check never fails the request
                out["local"].update(status="error", message=f"couldn't check ({e.__class__.__name__})")
        return out

    # ---- mobile demo: Settings -- the desktop's AI-model and address settings, from the phone ----
    # Only these are exposed: never keys, tokens or the rest of config.json. Saved settings are
    # versioned, so a phone holding an old copy can't overwrite a newer change made on the PC.
    def _settings_version(self, config):
        la = config.get("local_ai") if isinstance(config.get("local_ai"), dict) else {}
        basis = json.dumps([la.get("model"), config.get("address"), config.get("user_name")])
        return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]

    def _mobile_settings(self, config=None):
        if config is None:
            try:
                config = load_config()
            except (OSError, ValueError):
                return {"ok": False, "error": "Jarvis's settings file couldn't be read on the PC."}
        s = local_chat.settings(config)
        local = {"model": s["model"], "choices": [], "status": None, "message": None}
        try:
            local["choices"] = local_ai.installed_models(local_chat.effective_config(config))
            h = local_ai.health(local_chat.effective_config(config))
            local["status"], local["message"] = h["status"], h.get("message")
        except local_ai.LocalAIError as e:
            local["status"], local["message"] = e.kind, str(e)
        override = _override()
        cid = local_chat.current_client()
        return {"ok": True, "version": self._settings_version(config),
                "chat_mode": local_chat.mode(),
                "local": local,
                "cloud": {"current": override, "label": prettify_model_label(override) if override else None,
                          "default_label": "Jarvis's normal choice (free models)",
                          "scope": "this phone" if cid else "this PC",
                          "choices": [{"slug": e["slug"], "label": entry_label(e), "tier": e["tier"]}
                                      for e in MODEL_REGISTRY if e["slug"] != "openrouter/free"],
                          "key_set": config.get("openrouter_api_key", "") not in ("", PLACEHOLDER_KEY)},
                "address": {"mode": config.get("address") if config.get("address") in setup_flow.ADDRESS_MODES else "none",
                            "user_name": config.get("user_name") or "", "choices": list(setup_flow.ADDRESS_MODES)}}

    def _mobile_settings_save(self, body):
        """{"version", "local_model"?, "address"?, "user_name"?, "cloud_model"?} -> the new settings.
        Every value is checked here; nothing else in config.json is touched."""
        global runtime_override_model
        try:
            config = load_config()
        except (OSError, ValueError):
            return {"ok": False, "error": "Jarvis's settings file couldn't be read on the PC, so nothing changed."}
        changes = {k: body[k] for k in ("local_model", "address", "user_name") if k in body}
        slug = None
        if "cloud_model" in body:
            slug = body.get("cloud_model") or None
            if slug is not None and slug not in {e["slug"] for e in MODEL_REGISTRY}:
                return {"ok": False, "error": "That cloud model isn't one Jarvis offers."}
        if not changes and "cloud_model" not in body:
            return {"ok": False, "error": "Nothing to change."}
        if changes:
            if body.get("version") != self._settings_version(config):
                return {"ok": False, "stale": True, "settings": self._mobile_settings(config),
                        "error": "These settings were changed on the PC since this screen loaded, so nothing was saved. "
                                 "The latest are shown now: check them and save again."}
            if "local_model" in changes:
                try:
                    installed = local_ai.installed_models(local_chat.effective_config(config))
                except local_ai.LocalAIError as e:
                    return {"ok": False, "error": f"Couldn't check the models installed on your PC ({e}) so the model "
                                                  "wasn't changed."}
                if not local_ai.is_installed(str(changes["local_model"] or ""), installed):
                    return {"ok": False, "error": "That model isn't installed in Ollama on your PC, so it wasn't chosen."}
            if changes.get("address") == "name" and "user_name" not in changes:
                changes["user_name"] = config.get("user_name") or ""
            try:
                setup_flow.save(CONFIG_PATH, changes)
            except (ValueError, OSError) as e:
                return {"ok": False, "error": f"Not saved: {e}."}
        if "cloud_model" in body:
            cid = local_chat.current_client()
            with brain._LOCK:
                if cid is None:
                    runtime_override_model = slug
                elif slug:
                    DEVICE_BRAIN[cid] = slug
                else:
                    DEVICE_BRAIN.pop(cid, None)
        saved = sorted(list(changes) + (["cloud_model"] if "cloud_model" in body else []))
        activity.log("settings_changed", NOTES_DIR, keys=saved, by=(self._device or {}).get("id") or "pc")
        out = self._mobile_settings()
        out["saved"] = saved
        return out

    def _handle_mobile_post(self, route):
        body = self._read_json_body()
        if body is None:
            self._send_json(400, {"ok": False, "error": "Malformed request body."})
            return
        if route.startswith("/devices/") or route == "/mobile/improvements/status":
            if self._is_remote():                 # pairing new devices and the device list belong to the PC
                self.send_error(404, "Not found")
                return
            try:
                if route == "/devices/pair-code":
                    out = dict(ok=True, **devices.new_code(body.get("name")))
                elif route == "/mobile/improvements/status":    # moving a request along is the PC's job
                    out = {"ok": True, "item": improvements.set_status(body.get("id"), body.get("status"), NOTES_DIR,
                                                                      note=body.get("note"),
                                                                      owner_confirmed=body.get("owner_confirmed"))}
                elif route == "/devices/revoke":
                    d = devices.revoke(body.get("id"), NOTES_DIR)
                    drop_client("device:" + d["id"])
                    activity.log("device_revoked", NOTES_DIR, device=d["id"], by="pc")
                    out = {"ok": True, "device": d}
                else:
                    self.send_error(404, "Not found")
                    return
            except ValueError as e:
                out = {"ok": False, "error": str(e)}
            self._send_json(200, out)
            return
        if route == "/mobile/pair":
            if not self._is_remote():
                self._send_json(200, {"ok": False, "error": "This copy is on the PC itself and needs no pairing. "
                                      "Pair your phone through its own address."})
                return
            try:
                dev, token = devices.pair(body.get("code"), body.get("name"), NOTES_DIR,
                                          user_agent=self.headers.get("User-Agent", ""), ip=self._client_ip())
            except devices.PairingError as e:
                self._send_json(200, {"ok": False, "error": str(e)})
                return
            activity.log("device_paired", NOTES_DIR, device=dev["id"])
            self._extra_headers = [("Set-Cookie", devices.cookie(token, self._cookie_secure()))]
            self._send_json(200, {"ok": True, "device": {k: dev[k] for k in ("id", "name", "created")}})
            return
        dev = self._device
        try:
            if route == "/mobile/sync":
                res = mobile_sync.ingest(body.get("entries"), NOTES_DIR, device=dev)
                if res["saved"]:
                    try:
                        rebuild_graph()
                    except (RuntimeError, OSError) as e:
                        print(f"[mobile] galaxy rebuild after sync: {e!r}")
                out = dict(ok=True, server_time=records.now_iso(), **res)
            elif route == "/mobile/file":
                sc = mobile_sync.file_note(body.get("record_id"), body.get("kind"), due=body.get("due") or None,
                                           notes_dir=NOTES_DIR)
                out = {"ok": True, "record_id": sc["id"], "home": sc["home"],
                       "spoken": f"Filed, sir: {sorting.HOME_WORDS.get(sc['home'], sc['home'])}."}
            elif route == "/mobile/allow-cloud":
                if body.get("confirmed") is not True:
                    raise ValueError("Nothing changed: letting the cloud AI read a private note needs your confirmation.")
                ids = body.get("record_ids") if isinstance(body.get("record_ids"), list) else []
                done = records.allow_cloud(ids, NOTES_DIR)
                out = {"ok": True, "allowed": done}
            elif route == "/mobile/improvements":
                item, dup = improvements.create(body, NOTES_DIR, device=dev)
                if not dup:
                    activity.log("improvement_added", NOTES_DIR, item=item["id"], by=(dev or {}).get("id") or "pc")
                out = {"ok": True, "item": item, "duplicate": dup}
            elif route == "/mobile/settings":
                out = self._mobile_settings_save(body)
            elif route == "/mobile/signout":
                if dev:
                    devices.revoke(dev["id"], NOTES_DIR)
                    drop_client("device:" + dev["id"])
                    activity.log("device_revoked", NOTES_DIR, device=dev["id"], by="itself")
                self._extra_headers = [("Set-Cookie", devices.clear_cookie(self._cookie_secure()))]
                out = {"ok": True}
            elif route == "/mobile/devices/revoke":
                d = devices.revoke(body.get("id"), NOTES_DIR)
                drop_client("device:" + d["id"])
                activity.log("device_revoked", NOTES_DIR, device=d["id"], by=(dev or {}).get("id") or "pc")
                if dev and d["id"] == dev["id"]:
                    self._extra_headers = [("Set-Cookie", devices.clear_cookie(self._cookie_secure()))]
                out = {"ok": True, "device": d}
            else:
                self.send_error(404, "Not found")
                return
        except ValueError as e:
            out = {"ok": False, "error": str(e)}
        except OSError as e:
            out = {"ok": False, "error": f"Couldn't save on the PC just now ({e.__class__.__name__}).", "retry": True}
        self._send_json(200, out)

    def _send_raw(self, status, content_type, body):
        # As it is: Graphify's names are data, not Jarvis's lines (no "sir" fix-up)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status, payload):
        # 4.0.0: "sir" becomes madam / your name / nothing, as chosen at setup
        # -- in Jarvis's own lines only, never in your notes.
        try:
            c = load_config()
            payload = setup_flow.fix_payload(payload, c.get("address", "none"), c.get("user_name", ""))
        except (OSError, ValueError):
            pass
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")      # private replies never sit in a browser cache
        for h in getattr(self, "_extra_headers", ()):
            self.send_header(*h)
        self._extra_headers = []
        self.end_headers()
        self.wfile.write(body)


def ensure_config():
    if not os.path.exists(CONFIG_PATH):
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump({
                "openrouter_api_key": PLACEHOLDER_KEY,
                "model_chain": DEFAULT_MODEL_CHAIN,
            }, f, indent=2)
        print(f"Created {CONFIG_PATH} with a placeholder key.")


def diag_report():
    """2.3.0: the truth about Jarvis's stored data, in one place (Prompt
    16's law applied early: build the truth endpoint before you need it).
    Counts and health only -- no note text, no app or site names."""
    return {
        "records": {**records.diag(NOTES_DIR), "status": dict(RECORDS_STATUS)},
        "usage": usage_tracker.diag(tracker=usage_tracker.current()),
        "reviews": dict(reviews.STATUS),
        "maintenance": maintenance.load_state(NOTES_DIR).get("last_report"),
        "routines": routines.diag(NOTES_DIR),
        "apps": app_routes.diag(NOTES_DIR),
        "local_ai": local_ai_diag(),
        "remote": remote_diag(),
    }


def local_ai_diag():
    """Local AI Ollama's health and the settings in use (no keys, no
    prompts). Switched off -> no network call at all. while the chat
    is on local, the settings the chat actually uses, plus the chat mode."""
    try:
        config = load_config()
    except (OSError, ValueError):
        config = {}
    try:
        cfg = local_chat.effective_config(config) if local_chat.mode() == "local" else config
        chat = dict(local_chat.snapshot())
        chat["conversation"] = bool(chat.get("conversation"))       # never a title (it's the user's own words)
        return {**local_ai.diag(cfg), "chat": chat, "memory": local_memory.stats(NOTES_DIR)}
    except Exception as e:  # noqa: BLE001 -- /diag must always answer
        return {"status": "error", "message": f"couldn't check ({e.__class__.__name__})"}


def chat_local(question, chat_fn=None):
    """Local AI one chat turn on the local model. Never calls a cloud
    model (the caller holds local_chat.private(), so any cloud call raises),
    never needs an OpenRouter key, and a failure is reported -- not retried
    elsewhere. Notes go in only when "use my notes" is ticked, and then only
    the few retrieval picks for this question."""
    try:
        config = load_config()
    except (OSError, ValueError):
        config = {}                               # the local model needs no key from config.json
    # "remember that...", "what do you remember about...", "forget this memory",
    # "find our previous discussion about..." -- answered by Jarvis's own code, no model.
    done = local_chat.command(question, NOTES_DIR, find_notes=lambda q: find_notes(q, load_graph()["nodes"]))
    if done is not None:
        if done.get("changed"):
            activity.log(f"local_memory_{done['changed']}", NOTES_DIR, memory_id=(done.get("memory") or {}).get("id"))
        return done
    local_chat.restore(NOTES_DIR)
    top_notes, notes_block, warning = [], "", None
    if local_chat.snapshot()["include_memory"]:
        try:
            top_notes = find_notes(question, load_graph()["nodes"])
            notes_block = retrieval.notes_block(top_notes)
        except (OSError, ValueError, KeyError, RuntimeError) as e:
            warning = f"I couldn't read your notes just now ({e.__class__.__name__}), so I answered without them."
    model = local_chat.settings(config)["model"]
    def fix(answer, notes):
        ok, kind, _why = validate.check_chat(answer, question, notes, ())
        if not ok and kind == "claimed_action":
            return ("I can only talk, sir -- I haven't changed anything. If you'd like that done, say it "
                    "plainly, e.g. \"remember that...\", and I'll do it myself.")
        return answer
    doc_block, doc_sent, doc_held = documents.for_model(question, config, GRAPHIFY_DIR, "local")   # 
    if doc_held and not doc_sent and doc_held[0]["score"] >= 6:
        return {"answer": documents.quoted_answer(doc_held, "kept from every AI model by your settings, so quoted by Jarvis"),
                "nodes": [], "mode": "local", "provider": "documents", "switch_note": None,
                "sources": [{k: h[k] for k in ("dataset", "title", "file", "status")} for h in doc_held]}
    try:
        out = local_chat.reply(config, question, top_notes, notes_block, chat_fn=chat_fn, fix=fix, notes_dir=NOTES_DIR,
                               documents_block=doc_block)
    except local_ai.LocalAIError as e:
        found = getattr(e, "found", "")
        return {"answer": "", "nodes": [], "mode": "local", "provider": "local", "local_error": e.kind,
                "error": f"Local AI ({model}): {e} Still in local mode -- nothing was sent to a cloud model.",
                **({"fallback": found} if found else {})}
    except local_chat.CloudBlocked as e:          # a bug somewhere tried the cloud: refused, and said so
        return {"answer": "", "nodes": [], "mode": "local", "provider": "local", "local_error": "cloud_blocked",
                "error": str(e)}
    if warning:
        out["warning"] = " ".join(w for w in (warning, out.get("warning")) if w)
    if doc_sent and out.get("answer"):
        out["answer"] = out["answer"].rstrip() + "\n\n" + documents.sources_line(doc_sent)
        out["sources"] = [{k: h[k] for k in ("dataset", "title", "file", "status")} for h in doc_sent]
    out["switch_note"] = None
    return out


def start_usage_tracker():
    """Reads the screen through the SAME reader the focus sessions use
    (focus_session._read_surface), so there's one privacy boundary, not
    two: it only ever hands back a site or app name, never an address or
    window title."""
    return usage_tracker.start(
        read_surface_fn=lambda: focus_session._read_surface(
            tab_watcher.get_active_tab, windows_focus.get_frontmost_window),
        # Counted as focus time only while a session is running and not paused.
        in_session_fn=lambda: (lambda s: bool(s.get("active")) and not s.get("paused"))(
            focus_session.get_status()),
        idle_fn=windows_focus.idle_seconds,
    )


def start_upkeep(interval=600):
    """3.0.0: every 10 minutes, see whether today's upkeep has run (index
    rebuild + one batch of auto-sorting). It runs once a day, from 07:00.

    5.3.0: the actual auto-sort execution is now routed through the Routine
    Engine (routines.run("auto_sort", ...)), which reuses
    maintenance.auto_tick()'s own due/precondition gate unchanged and calls
    skills.invoke("process_capture", ...) rather than sorting.sort_inbox()
    directly -- this tick just supplies the same call_brain/load_config/
    placeholder it always did."""
    import threading

    def loop():
        while True:
            try:
                routines.run("auto_sort", notes_dir=NOTES_DIR, call_brain=tool_brain,
                             load_config=load_config, placeholder=PLACEHOLDER_KEY)
            except Exception as e:  # noqa: BLE001 -- never stops the server
                print(f"[upkeep] {e}", flush=True)
            try:        # 4.8.0: the free-model list, at most once a day
                n, msg = models.refresh(NOTES_DIR, blocked=BLOCKED_MODELS)
                if msg != "up to date":
                    print(f"[models] {n} free models: {msg}", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"[models] {e}", flush=True)
            threading.Event().wait(interval)
    threading.Thread(target=loop, name="upkeep", daemon=True).start()


def startup_rebuild():
    """2.3.0: rebuild the galaxy and the records once at start, so what the
    viewer shows always matches the notes folder (it used to show whatever
    graph-data.js was left from the last capture), and so any note added,
    moved or edited while Jarvis was closed gets its record now."""
    # 2.4.0: follow-ups you asked Jarvis to carry (F1) go into the inbox, once.
    records_safely(loops.refresh_all)
    added, err = records_safely(inbox.seed_followups, personal=False)   # 4.0.0: not in shared copies
    if added:
        print(f"Added to your inbox: follow-up {', '.join(added)}", flush=True)
    try:
        rebuild_graph()
        graph = load_graph()
        print(f"Notes: {len(graph['nodes'])} in the galaxy; records "
              f"{RECORDS_STATUS['last_report'] or 'not synced (see above)'}", flush=True)
    except Exception as e:  # noqa: BLE001 -- the server still starts
        print(f"Could not rebuild the galaxy at start: {e}", flush=True)


if __name__ == "__main__":
    ensure_config()
    startup_rebuild()
    start_usage_tracker()
    reviews.start_scheduler(notes_dir=NOTES_DIR)
    start_upkeep()
    server = ThreadingHTTPServer(("localhost", PORT), Handler)
    print(f"Jarvis foundation running at http://localhost:{PORT}")
    start_remote_listener()                 # only if config.json turns remote access on
    print(f"config.json is at: {CONFIG_PATH} (put your free OpenRouter key there)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
