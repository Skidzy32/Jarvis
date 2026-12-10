"""
local_memory.py -- Local AI, the private, persistent memory of the
local chat. One SQLite file beside the notes' own index:

    notes/.jarvis/local_memory.sqlite

  Conversations  every local chat, saved as it goes (each message, when, which
                 model), so it survives a restart. Reopen, rename, delete.
  Memories       the long-term things you explicitly asked the local model to
                 keep ("remember that..."): facts, preferences, decisions.
                 Kept apart from conversations so they're easy to see, edit
                 and forget. Exact and near-duplicate saves are refused.
  Source records the notes themselves stay where they are (notes/*.md and their
                 records); this file never copies or changes them.

  Private        nothing here is ever sent anywhere by this module: it has no
                 network code and makes no model call. It isn't a note, so the
                 cloud auto-sort never sees it, and no cloud path reads it.
                 The only way any of it reaches a cloud model is the stage-2
                 carry-over, which needs your explicit confirmation.
  Search         SQLite full-text search (FTS5, English word forms) over the
                 messages and the memories, with a plain LIKE fallback where
                 FTS5 is missing. Works with Ollama stopped.
  Nothing lost   deleting a conversation or forgetting a memory moves it to a
                 bin (deleted_at); it can be restored. An edited memory keeps
                 its earlier wording. Nothing here is ever hard-deleted, the
                 same rule as the notes.

Standard library only. Every function takes notes_dir (tests pass a throwaway
folder; the server passes its NOTES_DIR).
"""

import contextlib
import datetime
import json
import os
import re
import sqlite3
import threading
import uuid

import records

DB_NAME = "local_memory.sqlite"
SCHEMA_VERSION = 1
MAX_MEMORY_CHARS = 2000
MAX_TITLE_CHARS = 80
NEAR_DUPLICATE = 0.85            # word overlap at which two memories count as the same thing
_LOCK = threading.RLock()

# words that say what kind of search it is, not what it's about
QUERY_FILLER = {
    "discuss", "discussed", "discussion", "discussions", "talk", "talked", "talking", "chat", "chats", "chatted",
    "conversation", "conversations", "said", "say", "told", "tell", "mention", "mentioned", "remember", "remembered",
    "previous", "previously", "earlier", "before", "past", "everything", "anything", "something", "show", "find",
    "search", "look", "list", "all", "we", "we've", "weve", "us", "our", "involving", "regarding", "related",
    "concerning", "memory", "memories", "saved", "know", "recall", "ever", "jarvis", "sir", "me", "you",
}
STOPWORDS = {
    "a", "an", "the", "is", "are", "am", "was", "were", "to", "of", "in", "on", "and", "or", "but", "how", "what",
    "why", "when", "where", "who", "i", "they", "it", "this", "that", "do", "does", "did", "my", "your", "be", "been",
    "have", "has", "had", "not", "no", "yes", "so", "just", "for", "with", "about", "there", "here", "at", "as", "by",
    "from", "can", "could", "would", "should", "will", "please", "any", "some", "its", "it's", "his", "her", "him",
    "she", "he", "them", "their", "these", "those", "than", "then", "if", "into", "up", "out", "over", "again",
}


class MemoryError_(ValueError):
    """A request this store refuses (unknown id, empty text...). Plain sentence."""


def db_path(notes_dir=None):
    return os.path.join(records.store_dir(notes_dir), DB_NAME)


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


# ---- the connection ------------------------------------------------------------------

_FTS = {}


def _fts_ok():
    if "ok" not in _FTS:
        try:
            c = sqlite3.connect(":memory:")
            c.execute("CREATE VIRTUAL TABLE t USING fts5(x, tokenize='porter unicode61')")
            c.close()
            _FTS["ok"] = True
        except sqlite3.Error:
            _FTS["ok"] = False
    return _FTS["ok"]


def _create(con):
    con.executescript("""
        CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE IF NOT EXISTS conversations (
            id TEXT PRIMARY KEY, title TEXT NOT NULL, title_set INTEGER NOT NULL DEFAULT 0,
            created TEXT NOT NULL, updated TEXT NOT NULL, model TEXT, use_memory INTEGER NOT NULL DEFAULT 1,
            state TEXT, deleted_at TEXT);
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT, conv_id TEXT NOT NULL, role TEXT NOT NULL,
            content TEXT NOT NULL, created TEXT NOT NULL, model TEXT, kind TEXT NOT NULL DEFAULT 'chat');
        CREATE INDEX IF NOT EXISTS messages_conv ON messages(conv_id, id);
        CREATE TABLE IF NOT EXISTS memories (
            id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, norm TEXT NOT NULL,
            created TEXT NOT NULL, updated TEXT NOT NULL, source_conv TEXT, origin TEXT NOT NULL DEFAULT 'explicit',
            history TEXT NOT NULL DEFAULT '[]', deleted_at TEXT);
    """)
    if _fts_ok():
        con.executescript("""
            CREATE VIRTUAL TABLE IF NOT EXISTS messages_fts USING fts5(
                content, content='messages', content_rowid='id', tokenize='porter unicode61');
            CREATE TRIGGER IF NOT EXISTS messages_ai AFTER INSERT ON messages BEGIN
                INSERT INTO messages_fts(rowid, content) VALUES (new.id, new.content); END;
            CREATE TRIGGER IF NOT EXISTS messages_ad AFTER DELETE ON messages BEGIN
                INSERT INTO messages_fts(messages_fts, rowid, content) VALUES ('delete', old.id, old.content); END;
            CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
                text, content='memories', content_rowid='id', tokenize='porter unicode61');
            CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
                INSERT INTO memories_fts(rowid, text) VALUES (new.id, new.text); END;
            CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE OF text ON memories BEGIN
                INSERT INTO memories_fts(memories_fts, rowid, text) VALUES ('delete', old.id, old.text);
                INSERT INTO memories_fts(rowid, text) VALUES (new.id, new.text); END;
        """)
    con.execute("INSERT OR IGNORE INTO meta VALUES ('schema', ?)", (str(SCHEMA_VERSION),))
    con.execute("INSERT OR REPLACE INTO meta VALUES ('fts', ?)", ("fts5" if _fts_ok() else "basic",))


_READY = set()


@contextlib.contextmanager
def connect(notes_dir=None):
    """One short-lived connection per operation (the server is threaded);
    commits on success, rolls back on error."""
    path = db_path(notes_dir)
    with _LOCK:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        con = sqlite3.connect(path, timeout=10)
        con.row_factory = sqlite3.Row
        try:
            if path not in _READY or not _has_tables(con):
                _create(con)
                con.commit()
                _READY.add(path)
            yield con
            con.commit()
        except Exception:
            con.rollback()
            raise
        finally:
            con.close()


def _has_tables(con):
    return con.execute("SELECT 1 FROM sqlite_master WHERE name='messages'").fetchone() is not None


def _fts_in(con):
    row = con.execute("SELECT value FROM meta WHERE key='fts'").fetchone()
    return bool(row and row[0] == "fts5")


# ---- text helpers ----------------------------------------------------------------------

def normalise(text):
    return " ".join(re.findall(r"[a-z0-9']+", (text or "").lower()))


def terms(text):
    """The words a search is about (stopwords and 'what kind of search' words removed)."""
    out = []
    for w in re.findall(r"[a-z0-9][a-z0-9'-]*", (text or "").lower()):
        w = w.strip("'-")
        if len(w) > 1 and w not in STOPWORDS and w not in QUERY_FILLER and w not in out:
            out.append(w)
    return out[:12]


def _word_set(text):
    return {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if w not in STOPWORDS}


def similarity(a, b):
    wa, wb = _word_set(a), _word_set(b)
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


def _fts_query(words):
    return " OR ".join('"' + w.replace('"', "") + '"' for w in words)


def _title_from(text):
    t = " ".join((text or "").split())
    t = re.sub(r"^(jarvis[, ]+|hey[, ]+|so[, ]+|ok(ay)?[, ]+)+", "", t, flags=re.I)
    if len(t) > MAX_TITLE_CHARS:
        t = t[:MAX_TITLE_CHARS].rsplit(" ", 1)[0] + "…"
    return t[:1].upper() + t[1:] if t else "Conversation"


def _snippet(text, words, width=320):
    """Up to `width` characters of text around the first matched word."""
    t = " ".join((text or "").split())
    if len(t) <= width:
        return t
    low = t.lower()
    hits = [low.find(w[:max(3, len(w) - 2)]) for w in words]
    hits = [h for h in hits if h >= 0]
    start = max(0, min(hits) - width // 3) if hits else 0
    start = t.rfind(" ", 0, start) + 1 if start else 0
    out = t[start:start + width].rsplit(" ", 1)[0]
    return ("…" if start else "") + out + "…"


# ---- dates in a question ---------------------------------------------------------------------

MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}
MONTHS.update({m[:3]: i for m, i in list(MONTHS.items())})
MONTHS["sept"] = 9
_MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
DATE_PATTERNS = [
    (re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b"), "iso"),
    (re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MON + r"\b(?:,?\s+(\d{4}))?", re.I), "dmy"),
    (re.compile(r"\b" + _MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(\d{4}))?", re.I), "mdy"),
    (re.compile(r"\bin\s+" + _MON + r"\b(?:\s+(\d{4}))?", re.I), "month"),
    (re.compile(r"\byesterday\b", re.I), "yesterday"),
    (re.compile(r"\btoday\b", re.I), "today"),
    (re.compile(r"\b(?:last|past)\s+week\b", re.I), "last_week"),
    (re.compile(r"\bthis\s+week\b", re.I), "this_week"),
    (re.compile(r"\b(?:last|past)\s+month\b", re.I), "last_month"),
    (re.compile(r"\bthis\s+month\b", re.I), "this_month"),
]


def _year_for(month, day, today):
    """A date said without a year: the most recent one that isn't in the future."""
    y = today.year
    try:
        if datetime.date(y, month, day) > today:
            y -= 1
    except ValueError:
        pass
    return y


def date_range(text, today=None):
    """((start, end) as dates, inclusive, and the text with the date words
    removed) or (None, text). Only the first date-like phrase is used."""
    today = today or datetime.date.today()
    for rx, kind in DATE_PATTERNS:
        m = rx.search(text or "")
        if not m:
            continue
        try:
            if kind == "iso":
                d = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                rng = (d, d)
            elif kind in ("dmy", "mdy"):
                day, mon = (m.group(1), m.group(2)) if kind == "dmy" else (m.group(2), m.group(1))
                mon = MONTHS[mon.lower()[:4] if mon.lower().startswith("sept") else mon.lower()[:3]]
                year = int(m.group(3)) if m.group(3) else _year_for(mon, int(day), today)
                d = datetime.date(year, mon, int(day))
                rng = (d, d)
            elif kind == "month":
                mon = MONTHS[m.group(1).lower()[:3]]
                year = int(m.group(2)) if m.group(2) else (today.year if mon <= today.month else today.year - 1)
                start = datetime.date(year, mon, 1)
                end = (datetime.date(year + (mon == 12), mon % 12 + 1, 1) - datetime.timedelta(days=1))
                rng = (start, end)
            elif kind == "yesterday":
                d = today - datetime.timedelta(days=1)
                rng = (d, d)
            elif kind == "today":
                rng = (today, today)
            elif kind == "last_week":
                rng = (today - datetime.timedelta(days=7), today)
            elif kind == "this_week":
                rng = (today - datetime.timedelta(days=today.weekday()), today)
            elif kind == "last_month":
                first = today.replace(day=1)
                end = first - datetime.timedelta(days=1)
                rng = (end.replace(day=1), end)
            else:                                   # this_month
                rng = (today.replace(day=1), today)
        except (ValueError, KeyError):
            continue
        before = re.sub(r"\s*\b(?:on|in|from|during|since|at|about)$", "", text[:m.start()].rstrip(), flags=re.I)
        return rng, (before + " " + text[m.end():]).strip()
    return None, text


def _in_range(iso, rng):
    if not rng:
        return True
    try:
        d = datetime.date.fromisoformat(str(iso)[:10])
    except ValueError:
        return False
    return rng[0] <= d <= rng[1]


# ---- conversations ---------------------------------------------------------------------------

def _conv(row, count=None):
    if row is None:
        return None
    out = {k: row[k] for k in ("id", "title", "created", "updated", "model", "deleted_at")}
    out["use_memory"] = bool(row["use_memory"])
    out["title_set"] = bool(row["title_set"])
    if count is not None:
        out["messages"] = count
    return out


def create_conversation(notes_dir=None, model=None, use_memory=True, title=None):
    cid = uuid.uuid4().hex[:12]
    now = now_iso()
    with connect(notes_dir) as con:
        con.execute("INSERT INTO conversations (id, title, title_set, created, updated, model, use_memory) "
                    "VALUES (?,?,?,?,?,?,?)", (cid, (title or "New conversation")[:MAX_TITLE_CHARS],
                                               int(bool(title)), now, now, model, int(bool(use_memory))))
    return get_conversation(cid, notes_dir)


def get_conversation(cid, notes_dir=None, with_messages=False, include_deleted=True):
    with connect(notes_dir) as con:
        row = con.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
        if row is None or (row["deleted_at"] and not include_deleted):
            return None
        n = con.execute("SELECT COUNT(*) FROM messages WHERE conv_id=?", (cid,)).fetchone()[0]
        out = _conv(row, n)
        if with_messages:
            out["items"] = [dict(r) for r in con.execute(
                "SELECT id, role, content, created, model, kind FROM messages WHERE conv_id=? ORDER BY id", (cid,))]
        return out


def conversation_state(cid, notes_dir=None):
    with connect(notes_dir) as con:
        row = con.execute("SELECT state FROM conversations WHERE id=?", (cid,)).fetchone()
    try:
        s = json.loads(row["state"]) if row and row["state"] else None
    except ValueError:
        s = None
    return s if isinstance(s, dict) else None


def list_conversations(notes_dir=None, deleted=False, limit=200):
    """Newest first. deleted=True: the bin only."""
    with connect(notes_dir) as con:
        rows = con.execute(
            "SELECT c.*, (SELECT COUNT(*) FROM messages m WHERE m.conv_id=c.id) AS n FROM conversations c "
            f"WHERE deleted_at IS {'NOT ' if deleted else ''}NULL ORDER BY updated DESC LIMIT ?", (limit,)).fetchall()
    return [_conv(r, r["n"]) for r in rows]


def _need_conv(con, cid):
    row = con.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
    if row is None:
        raise MemoryError_("There's no saved conversation with that id.")
    return row


def rename_conversation(cid, title, notes_dir=None):
    title = " ".join(str(title or "").split())[:MAX_TITLE_CHARS]
    if not title:
        raise MemoryError_("A conversation needs a name.")
    with connect(notes_dir) as con:
        _need_conv(con, cid)
        con.execute("UPDATE conversations SET title=?, title_set=1 WHERE id=?", (title, cid))
    return get_conversation(cid, notes_dir)


def set_conversation_memory(cid, on, notes_dir=None):
    with connect(notes_dir) as con:
        _need_conv(con, cid)
        con.execute("UPDATE conversations SET use_memory=? WHERE id=?", (int(on is True), cid))


def save_state(cid, state, notes_dir=None, model=None):
    with connect(notes_dir) as con:
        con.execute("UPDATE conversations SET state=?, model=COALESCE(?, model) WHERE id=?",
                    (json.dumps(state), model, cid))


def delete_conversation(cid, notes_dir=None):
    """Into the bin: hidden from the list and from search, restorable."""
    with connect(notes_dir) as con:
        row = _need_conv(con, cid)
        if not row["deleted_at"]:
            con.execute("UPDATE conversations SET deleted_at=? WHERE id=?", (now_iso(), cid))
        con.execute("DELETE FROM meta WHERE (key='active' OR key LIKE 'active:%') AND value=?", (cid,))
    return get_conversation(cid, notes_dir)


def restore_conversation(cid, notes_dir=None):
    with connect(notes_dir) as con:
        _need_conv(con, cid)
        con.execute("UPDATE conversations SET deleted_at=NULL WHERE id=?", (cid,))
    return get_conversation(cid, notes_dir)


def add_message(cid, role, content, notes_dir=None, model=None, kind="chat"):
    """Saves one message; the conversation is named after its first user message
    unless you named it yourself."""
    now = now_iso()
    with connect(notes_dir) as con:
        row = _need_conv(con, cid)
        cur = con.execute("INSERT INTO messages (conv_id, role, content, created, model, kind) VALUES (?,?,?,?,?,?)",
                          (cid, role, str(content), now, model, kind))
        con.execute("UPDATE conversations SET updated=?, model=COALESCE(?, model) WHERE id=?", (now, model, cid))
        if role == "user" and not row["title_set"] and row["title"] == "New conversation":
            con.execute("UPDATE conversations SET title=? WHERE id=?", (_title_from(content), cid))
        return cur.lastrowid


def recent_messages(cid, notes_dir=None, limit=12):
    """The last `limit` messages, oldest first: [{id, role, content, kind, created}]."""
    with connect(notes_dir) as con:
        rows = con.execute("SELECT id, role, content, kind, created FROM messages WHERE conv_id=? "
                           "ORDER BY id DESC LIMIT ?", (cid, limit)).fetchall()
    return [dict(r) for r in reversed(rows)]


def active_id(notes_dir=None, con=None, slot="active"):
    """The open conversation. slot: "active" is the desktop's; each
    paired device keeps its own ("active:<client>")."""
    if con is None:
        with connect(notes_dir) as c:
            return active_id(notes_dir, c, slot)
    row = con.execute("SELECT value FROM meta WHERE key=?", (slot,)).fetchone()
    return row[0] if row else None


def set_active(cid, notes_dir=None, slot="active"):
    with connect(notes_dir) as con:
        if cid is None:
            con.execute("DELETE FROM meta WHERE key=?", (slot,))
        else:
            con.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (slot, cid))


def search_messages(query, notes_dir=None, limit=8, exclude_from=None, rng=None, include_commands=False):
    """[{conv_id, title, message_id, role, created, snippet, score}] best first,
    from live (not deleted) conversations. exclude_from: (conv_id, first message
    id) -- messages of that conversation from that id on are already in view.
    rng: (start, end) dates. With no search words and a date range, the
    messages of that range, newest first."""
    words = terms(query)
    if not words and not rng:
        return []
    with connect(notes_dir) as con:
        base = ("SELECT m.id, m.conv_id, m.role, m.content, m.created, c.title FROM messages m "
                "JOIN conversations c ON c.id = m.conv_id WHERE c.deleted_at IS NULL")
        if not include_commands:
            base += " AND m.kind = 'chat'"
        rows, scores = [], {}
        if words and _fts_in(con):
            try:
                found = con.execute("SELECT rowid, bm25(messages_fts) AS s FROM messages_fts WHERE messages_fts MATCH ? "
                                    "ORDER BY s LIMIT 400", (_fts_query(words),)).fetchall()
            except sqlite3.Error:
                found = []
            scores = {r[0]: -r[1] for r in found}
            if scores:
                marks = ",".join("?" * len(scores))
                rows = con.execute(base + f" AND m.id IN ({marks})", tuple(scores)).fetchall()
        elif words:
            like = " OR ".join("m.content LIKE ?" for _ in words)
            rows = con.execute(base + f" AND ({like}) ORDER BY m.id DESC LIMIT 400",
                               tuple(f"%{w}%" for w in words)).fetchall()
        else:
            rows = con.execute(base + " ORDER BY m.id DESC LIMIT 2000").fetchall()
    out = []
    for r in rows:
        if exclude_from and r["conv_id"] == exclude_from[0] and r["id"] >= exclude_from[1]:
            continue
        if not _in_range(r["created"], rng):
            continue
        low = r["content"].lower()
        matched = sum(1 for w in words if w[:max(3, len(w) - 2)] in low)
        score = scores.get(r["id"], 0.0) + matched * 2.0 if words else 0.0
        out.append({"conv_id": r["conv_id"], "title": r["title"], "message_id": r["id"], "role": r["role"],
                    "created": r["created"], "snippet": _snippet(r["content"], words), "score": round(score, 3),
                    "matched": matched})
    if words:
        best = max((o["matched"] for o in out), default=0)
        out = [o for o in out if o["matched"] >= max(1, best - 1)]            # the ones about it, not a stray word
        out.sort(key=lambda o: (-o["score"], -o["message_id"]))
    else:
        out.sort(key=lambda o: -o["message_id"])
    return out[:limit]


# ---- long-term memories ----------------------------------------------------------------------

def _mem(row):
    if row is None:
        return None
    out = {k: row[k] for k in ("id", "text", "created", "updated", "source_conv", "origin", "deleted_at")}
    try:
        out["history"] = json.loads(row["history"] or "[]")
    except ValueError:
        out["history"] = []
    return out


def _clean_memory(text):
    t = " ".join(str(text or "").split()).strip()
    if not t:
        raise MemoryError_("There was nothing to remember.")
    if len(t) > MAX_MEMORY_CHARS:
        raise MemoryError_(f"That's too long for one memory ({len(t)} characters; the most is {MAX_MEMORY_CHARS}). "
                           "Save it as a note instead, or split it up.")
    return t[:1].upper() + t[1:]


def find_duplicate(text, notes_dir=None, ignore_id=None):
    """(memory, "duplicate"|"similar") for a live memory that already says this, else (None, None)."""
    norm = normalise(text)
    with connect(notes_dir) as con:
        rows = con.execute("SELECT * FROM memories WHERE deleted_at IS NULL").fetchall()
    best, best_sim = None, 0.0
    for r in rows:
        if r["id"] == ignore_id:
            continue
        if r["norm"] == norm:
            return _mem(r), "duplicate"
        s = similarity(text, r["text"])
        if s > best_sim:
            best, best_sim = r, s
    if best is not None and best_sim >= NEAR_DUPLICATE:
        return _mem(best), "similar"
    return None, None


def add_memory(text, notes_dir=None, source_conv=None, origin="explicit", force=False):
    """(memory, status): status "saved", or "duplicate"/"similar" with the
    existing memory and nothing saved (force=True saves a "similar" one anyway;
    an exact duplicate is never saved twice)."""
    t = _clean_memory(text)
    existing, kind = find_duplicate(t, notes_dir)
    if existing and (kind == "duplicate" or not force):
        return existing, kind
    now = now_iso()
    with connect(notes_dir) as con:
        cur = con.execute("INSERT INTO memories (text, norm, created, updated, source_conv, origin) VALUES (?,?,?,?,?,?)",
                          (t, normalise(t), now, now, source_conv, origin))
        mid = cur.lastrowid
    return get_memory(mid, notes_dir), "saved"


def get_memory(mid, notes_dir=None):
    with connect(notes_dir) as con:
        return _mem(con.execute("SELECT * FROM memories WHERE id=?", (mid,)).fetchone())


def _need_memory(con, mid):
    try:
        mid = int(mid)
    except (TypeError, ValueError):
        raise MemoryError_("That isn't a memory number.") from None
    row = con.execute("SELECT * FROM memories WHERE id=?", (mid,)).fetchone()
    if row is None:
        raise MemoryError_(f"There's no memory #{mid}.")
    return row


def update_memory(mid, text, notes_dir=None):
    """New wording; the old wording is kept in its history. Refused if the new
    wording duplicates another memory."""
    t = _clean_memory(text)
    with connect(notes_dir) as con:
        row = _need_memory(con, mid)
    existing, kind = find_duplicate(t, notes_dir, ignore_id=row["id"])
    if kind == "duplicate":
        raise MemoryError_(f"Memory #{existing['id']} already says that.")
    with connect(notes_dir) as con:
        hist = json.loads(row["history"] or "[]")
        if row["text"] != t:
            hist.append({"text": row["text"], "until": now_iso()})
        con.execute("UPDATE memories SET text=?, norm=?, updated=?, history=? WHERE id=?",
                    (t, normalise(t), now_iso(), json.dumps(hist[-20:]), row["id"]))
    return get_memory(row["id"], notes_dir)


def forget_memory(mid, notes_dir=None):
    """Into the bin: no longer used or shown, restorable."""
    with connect(notes_dir) as con:
        row = _need_memory(con, mid)
        if not row["deleted_at"]:
            con.execute("UPDATE memories SET deleted_at=? WHERE id=?", (now_iso(), row["id"]))
    return get_memory(row["id"], notes_dir)


def restore_memory(mid, notes_dir=None):
    with connect(notes_dir) as con:
        row = _need_memory(con, mid)
    existing, kind = find_duplicate(row["text"], notes_dir, ignore_id=row["id"])
    if kind == "duplicate":
        raise MemoryError_(f"Memory #{existing['id']} already says that, so #{row['id']} stays in the bin.")
    with connect(notes_dir) as con:
        con.execute("UPDATE memories SET deleted_at=NULL WHERE id=?", (row["id"],))
    return get_memory(row["id"], notes_dir)


def list_memories(notes_dir=None, deleted=False, limit=500):
    with connect(notes_dir) as con:
        rows = con.execute(f"SELECT * FROM memories WHERE deleted_at IS {'NOT ' if deleted else ''}NULL "
                           "ORDER BY updated DESC, id DESC LIMIT ?", (limit,)).fetchall()
    return [_mem(r) for r in rows]


def search_memories(query, notes_dir=None, limit=6, rng=None):
    """Live memories about the query, best first (each with a "score")."""
    words = terms(query)
    if not words and not rng:
        return []
    with connect(notes_dir) as con:
        rows, scores = [], {}
        if words and _fts_in(con):
            try:
                found = con.execute("SELECT rowid, bm25(memories_fts) FROM memories_fts WHERE memories_fts MATCH ? "
                                    "LIMIT 200", (_fts_query(words),)).fetchall()
            except sqlite3.Error:
                found = []
            scores = {r[0]: -r[1] for r in found}
            if scores:
                marks = ",".join("?" * len(scores))
                rows = con.execute(f"SELECT * FROM memories WHERE deleted_at IS NULL AND id IN ({marks})",
                                   tuple(scores)).fetchall()
        elif words:
            like = " OR ".join("text LIKE ?" for _ in words)
            rows = con.execute(f"SELECT * FROM memories WHERE deleted_at IS NULL AND ({like})",
                               tuple(f"%{w}%" for w in words)).fetchall()
        else:
            rows = con.execute("SELECT * FROM memories WHERE deleted_at IS NULL ORDER BY id DESC").fetchall()
    out = []
    for r in rows:
        if rng and not (_in_range(r["created"], rng) or _in_range(r["updated"], rng)):
            continue
        m = _mem(r)
        low = r["text"].lower()
        m["matched"] = sum(1 for w in words if w[:max(3, len(w) - 2)] in low)
        m["score"] = round(scores.get(r["id"], 0.0) + 2.0 * m["matched"], 3)
        out.append(m)
    out.sort(key=lambda m: (-m["score"], -m["id"]))
    return out[:limit]


def stats(notes_dir=None):
    """Counts only (for /diag): never any text."""
    if not os.path.exists(db_path(notes_dir)):
        return {"exists": False}
    try:
        with connect(notes_dir) as con:
            one = lambda q: con.execute(q).fetchone()[0]
            return {"exists": True, "search": "fts5" if _fts_in(con) else "basic",
                    "conversations": one("SELECT COUNT(*) FROM conversations WHERE deleted_at IS NULL"),
                    "conversations_in_bin": one("SELECT COUNT(*) FROM conversations WHERE deleted_at IS NOT NULL"),
                    "messages": one("SELECT COUNT(*) FROM messages"),
                    "memories": one("SELECT COUNT(*) FROM memories WHERE deleted_at IS NULL"),
                    "memories_in_bin": one("SELECT COUNT(*) FROM memories WHERE deleted_at IS NOT NULL")}
    except sqlite3.Error as e:
        return {"exists": True, "error": e.__class__.__name__}
