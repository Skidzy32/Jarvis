"""
listing.py, 2026-10-18 quality pass: "show me all of them", answered from
what's stored, not by a model.

Asked "show all notes in the Jarvis Improvements category", the chat used to
hand a model the six best search hits and ask for two or three sentences --
so it guessed a count ("exactly three") and offered to "recite" them. A
request to SEE records is a lookup, so this module answers it directly:

  category   "show all notes in X", "show all my X", "what's in X?"
             -> every note filed under that category or project (an exact
             list: filing is stored), then, clearly apart, notes NOT filed
             there whose title names it (e.g. mentions "Jarvis"), so nothing
             that plainly belongs is hidden -- but never passed off as filed.
  topic      "what microphone issues have I recorded?", "show my notes
             about X", "list everything about X"
             -> every note whose title or text matches (word forms and
             similar words count). Called what it is: the notes that match,
             not "all your microphone issues".
  open       "list everything that needs fixing", "which problems are still
             unresolved?", "what's outstanding?"
             -> every open loop, and the notes not sorted yet (Jarvis can't
             know whether those are resolved, and says so).

Each answer carries: a short line to say aloud, the full list as text (one
item per line, with its date and status), the records, and whether the list
is complete. Nothing here writes anything.

Standard library only.
"""

import datetime
import re

import records
import retrieval

FILLER = re.compile(r"^(?:(?:jarvis|so|ok|okay|hey|right|now|please|can you|could you|would you|will you)[, ]+)+", re.I)
LEAD = (r"(?:show|list|give|tell|read|display|get|pull up|bring up|find|fetch|what are|which are|go through|"
        r"run through|i want to see|let me see|let'?s see)(?: me| us)?(?: out| up)?")
ALL = r"(?:all|every|each|everything|every one|the full list of|a list of|the list of)?\s*(?:of\s+)?"
THINGS = r"(?:notes?|entries|entry|items?|things|records?|captures?|ideas?|issues?|problems?|bugs?|tasks?|stuff)"
KIND_WORD = r"(?:category|folder|project|list|section|group|planet)"

CATEGORY_RES = [
    re.compile(rf"^{LEAD}\s+{ALL}(?:the\s+|my\s+)*(?:{THINGS}\s+)?(?:that are\s+|that i(?:'ve| have)\s+(?:filed|put)\s+)?"
               rf"(?:in|under|from|filed under|inside|within)\s+(?:the\s+|my\s+)*(?P<name>.+?)(?:\s+{KIND_WORD})?$"),
    re.compile(rf"^what(?:'s| is| have i got| do i have)\s+(?:in|under|filed under)\s+(?:the\s+|my\s+)*(?P<name>.+?)(?:\s+{KIND_WORD})?$"),
    re.compile(rf"^{LEAD}\s+(?:the\s+)?(?P<name>.+?)\s+{KIND_WORD}$"),
]
# "show all my jarvis improvements" -- a category by its own name, or else a topic
NAMED_RE = re.compile(rf"^{LEAD}\s+(?:all|every|everything in|each of)\s+(?:of\s+)?(?:the\s+|my\s+)*(?P<name>.+)$")
TOPIC_RES = [
    re.compile(rf"^what\s+(?P<topic>.+?)\s+{THINGS}\s+(?:have|did|do)\s+i\s+(?:recorded?|noted?|saved?|captured?|written(?: down)?|wrote(?: down)?|logged?|got|have|kept)$"),
    re.compile(rf"^what\s+(?:have|did)\s+i\s+(?:recorded?|noted?|saved?|captured?|written|wrote|logged?)(?: down)?\s+(?:about|on|regarding|for)\s+(?P<topic>.+)$"),
    re.compile(rf"^(?:{LEAD}\s+)?{ALL}(?:my\s+|the\s+)*{THINGS}\s+(?:about|on|regarding|mentioning|to do with|related to|for)\s+(?:the\s+|my\s+)?(?P<topic>.+)$"),
    re.compile(rf"^{LEAD}\s+{ALL}(?:my\s+|the\s+)*(?P<topic>.+?)\s+{THINGS}$"),
    re.compile(rf"^(?:do i have|have i got|are there)\s+any\s+(?:{THINGS}\s+(?:about|on)\s+(?P<topic>.+)|(?P<topic2>.+?)\s+{THINGS})$"),
]
OPEN_RE = re.compile(
    r"^(?:(?:" + LEAD + r")\s+)?(?:all\s+|everything\s+|every\s+thing\s+|the\s+|my\s+)*"
    r"(?:(?:that|which|what)\s+)?(?:still\s+)?(?:needs?|has to be|have to be|is waiting to be)\s+(?:fixing|fixed|doing|done|sorting|sorted|attention|resolving|resolved)"
    r"|^(?:which|what)\s+(?:" + THINGS + r"\s+)?(?:are|is)\s+(?:still\s+)?(?:unresolved|outstanding|open|not (?:done|fixed|resolved)|left)"
    r"|^what(?:'s| is)\s+(?:still\s+)?(?:outstanding|unresolved|open|left to do|not done)"
    r"|^(?:" + LEAD + r")\s+(?:all\s+|the\s+|my\s+)*(?:open|outstanding|unresolved|unfinished)\s+" + THINGS
    + r"|^(?:" + LEAD + r")\s+(?:all\s+|the\s+|my\s+)*" + THINGS + r"\s+(?:that are\s+)?(?:still\s+)?(?:open|outstanding|unresolved|unfinished)")
SCOPE_RE = re.compile(r"\b(?:about|for|in|with|regarding|on)\s+(?:the\s+|my\s+)?(?P<scope>[a-z0-9][\w' -]{1,60})$")
# words that describe the request, not what it's about
GENERIC = {"issue", "problem", "bug", "note", "entry", "item", "thing", "record", "capture", "idea", "task", "stuff",
           "everything", "all", "every", "list", "show", "recorded", "recorde", "saved", "save", "noted", "captured",
           "written", "logged", "outstanding", "unresolved", "open", "fixing", "fix"}
NAME_GENERIC = GENERIC | {"improvement", "misc", "general", "other", "thought"}
UNSORTED = ("unprocessed", "needs_clarification", None)


def _clean(question):
    q = (question or "").strip().lower().replace("’", "'")
    q = re.sub(r"[?.!]+$", "", q).strip()
    q = FILLER.sub("", q).strip()
    q = re.sub(r"(?:[\s,]+(?:please|for me|then)|,\s*(?:sir|jarvis))$", "", q).strip()
    return re.sub(r"\s+", " ", q)


def _norm(s):
    return " ".join(retrieval.stem(w) for w in re.findall(r"[a-z0-9]+", (s or "").lower()))


def _live(notes_dir):
    recs, _ = records.load_all(notes_dir)
    return {i: sc for i, sc in recs.items() if not sc.get("missing")}


def _title(sc, notes_dir):
    try:
        return records.title_of(sc["path"], records._read_text(records.abs_path(sc["path"], notes_dir)))
    except OSError:
        return sc.get("path") or sc["id"]


def _groups(live, notes_dir):
    """[(record, title, kind)] for every category and project."""
    out = []
    for sc in live.values():
        pm = sc.get("project_meta")
        if pm:
            out.append((sc, _title(sc, notes_dir), "category" if pm.get("kind") == "category" else "project"))
        elif (sc.get("path") or "").startswith("categories/"):      # a planet in the galaxy, made outside Jarvis
            out.append((sc, _title(sc, notes_dir), "category"))
    return out


def find_group(name, live, notes_dir):
    """The category/project called `name` (forgiving about plurals and "the"),
    or None. A category wins over a project of the same name."""
    target = _norm(re.sub(r"^(?:the|my)\s+", "", name or ""))
    if not target:
        return None
    hits = [g for g in _groups(live, notes_dir) if _norm(g[1]) == target]
    if not hits:
        return None
    hits.sort(key=lambda g: (g[2] != "category", g[0].get("created") or ""))
    return hits[0]


def _day(iso):
    try:
        d = datetime.date.fromisoformat((iso or "")[:10])
        return f"{d.day} {d.strftime('%b')} {d.year}"
    except ValueError:
        return None


def _status(sc, live, notes_dir, show_home=True):
    bits = []
    loop = sc.get("loop") or {}
    if loop.get("state") == "open":
        bits.append(f"open {loop.get('kind') or 'loop'}" + (f", due {_day(loop['due'])}" if loop.get("due") else ""))
    elif loop.get("state") in ("done", "dropped"):
        bits.append(loop["state"])
    if sc.get("status") == "needs_clarification":
        bits.append("needs your answer")
    elif sc.get("status") in ("unprocessed", None):
        bits.append("not sorted yet")
    if show_home and sc.get("filed_under") in live:
        bits.append("filed under " + _title(live[sc["filed_under"]], notes_dir))
    return bits


def _is_capture(sc):
    """Something the user captured (said, typed, photographed), not a document
    they keep for reference. Older imported captures say source "file" but live
    in captures/."""
    return (sc.get("path") or "").startswith("captures/") or sc.get("source") in ("typed", "spoken", "paper", "clipboard")


def _item(sc, live, notes_dir, show_home=True):
    title = _title(sc, notes_dir)
    bits = [b for b in [_day(sc.get("created"))] + _status(sc, live, notes_dir, show_home) if b]
    return {"title": title, "record_id": sc["id"], "path": sc.get("path"), "created": sc.get("created"),
            "status": _status(sc, live, notes_dir, show_home), "line": f"- {title}" + (f" ({', '.join(bits)})" if bits else "")}


def _by_date(items):
    return sorted(items, key=lambda i: (i.get("created") or ""), reverse=True)


def _result(intent, spoken, sections, complete, **extra):
    lines, items = [], []
    for heading, its in sections:
        if not its:
            continue
        if heading:
            lines.append(heading)
        lines += [i["line"] for i in its]
        items += its
        lines.append("")
    return dict({"intent": intent, "spoken": spoken, "text": "\n".join(lines).strip(), "items": items,
                 "complete": complete}, **extra)


# ---- matching ---------------------------------------------------------------------------

def _terms(text, generic=GENERIC):
    raw = {retrieval.stem(w) for w in re.findall(r"[a-z0-9']+", (text or "").lower()) if len(w) > 1}
    return {w for w in raw if w not in generic and w not in retrieval.STOPWORDS or w == "jarvis"} - {""}


def _matches(terms, live, notes_dir, exclude=(), title_only=False):
    """[(score, record)] for notes whose title (or text) holds any of `terms`
    or a word that means much the same. Every match, not the best few."""
    if not terms:
        return []
    syn = retrieval._synonym_map(notes_dir)
    wide = set(terms) | set().union(*(syn.get(t, set()) for t in terms))
    out = []
    for rid, sc in live.items():
        if rid in exclude or sc.get("project_meta") or (sc.get("path") or "").startswith("categories/"):
            continue
        title, body = retrieval._note(records.abs_path(sc["path"], notes_dir))
        t_words = {retrieval.stem(w) for w in re.findall(r"[a-z0-9']+", title.lower())}
        score = 3 * len(terms & t_words) + 2 * len((wide - terms) & t_words)
        if not title_only:
            score += len(terms & body) + 0.5 * len((wide - terms) & body)
        if score > 0:
            out.append((score, sc))
    out.sort(key=lambda x: (-x[0], x[1].get("created") or ""))
    return out


# ---- the three answers ------------------------------------------------------------------

def category_answer(group, live, notes_dir):
    sc, title, kind = group
    members = [m for m in live.values() if m.get("filed_under") == sc["id"]
               or (m.get("loop") or {}).get("project") == sc["id"]]
    members = [m for m in members if m["id"] != sc["id"]]
    filed = _by_date([_item(m, live, notes_dir, show_home=False) for m in members])
    name_terms = _terms(title, NAME_GENERIC) or _terms(title)
    said = " or ".join(w for w in re.findall(r"[A-Za-z0-9']+", title) if retrieval.stem(w) in name_terms) or title
    member_ids = {m["id"] for m in members}
    related = [_item(m, live, notes_dir) for _s, m in _matches(name_terms, live, notes_dir, exclude=member_ids | {sc["id"]},
                                                                title_only=True)]
    related = _by_date(related)
    n = len(filed)
    head = (f"{n} note{'s' if n != 1 else ''} filed under {title}" if n else f"Nothing is filed under {title} yet")
    spoken = head + (", sir." if not related else
                     f". {len(related)} more mention{'s' if len(related) == 1 else ''} {said} but {'isn' if len(related) == 1 else 'aren'}'t filed there; "
                     "they're listed separately.")
    sections = [(f"Filed under {title} ({n}, the complete list):" if n else None, filed),
                (f"Not filed under {title}, but the title mentions {said} ({len(related)}):", related)]
    text_note = ("\nFile those under " + title + " and this list will be exact." if related else "")
    out = _result("list_category", spoken, sections, complete=not related,
                  category={"id": sc["id"], "title": title, "kind": kind, "filed": n, "related": len(related)})
    if not filed and not related:
        out["text"] = f"Nothing is filed under {title} yet, and no other note's title mentions it."
    else:
        out["text"] += text_note
    return out


def topic_answer(topic, live, notes_dir):
    terms = _terms(topic)
    if not terms:
        return None
    hits = _matches(terms, live, notes_dir)
    items = [_item(sc, live, notes_dir) for _s, sc in hits]
    shown = topic.strip()
    if not items:
        return {"intent": "list_topic", "spoken": f"I can't find any note that mentions {shown}, sir.",
                "text": f"No note's title or text mentions \"{shown}\" (or a word that means much the same).",
                "items": [], "complete": True, "topic": shown}
    n = len(items)
    spoken = f"{n} note{'s' if n != 1 else ''} mention{'s' if n == 1 else ''} {shown}, sir."
    out = _result("list_topic", spoken, [(f"Notes that mention \"{shown}\" ({n}, best matches first):", items)],
                  complete=True, topic=shown)
    out["text"] += ("\n(These are the notes whose words match. Something you recorded in other words "
                    "might not show up.)")
    return out


def open_answer(live, notes_dir, scope=None):
    terms = _terms(scope) if scope else set()
    pool = live
    if terms:
        group = find_group(scope, live, notes_dir)
        if group:
            gid = group[0]["id"]
            pool = {i: s for i, s in live.items() if s.get("filed_under") == gid or (s.get("loop") or {}).get("project") == gid}
        else:
            pool = {sc["id"]: sc for _s, sc in _matches(terms, live, notes_dir)}
    open_loops, unsorted = [], []
    for sc in pool.values():
        if sc.get("project_meta") or (sc.get("path") or "").startswith(("journal/", "categories/")) or sc.get("source") == "review":
            continue
        if (sc.get("loop") or {}).get("state") == "open":
            open_loops.append(_item(sc, live, notes_dir))
        elif sc.get("status") in UNSORTED and not sc.get("loop") and _is_capture(sc):
            unsorted.append(_item(sc, live, notes_dir))     # reference documents aren't "problems"
    open_loops, unsorted = _by_date(open_loops), _by_date(unsorted)
    where = f" about {scope.strip()}" if terms else ""
    if not open_loops and not unsorted:
        return {"intent": "list_open", "spoken": f"Nothing{where} is open, sir.", "items": [], "complete": True,
                "text": f"No open loops{where}, and nothing{where} waiting to be sorted."}
    loops_said = (f"{len(open_loops)} open loop{'s' if len(open_loops) != 1 else ''}{where}" if open_loops
                  else f"No open loops{where}")
    spoken = (loops_said + (f"{', plus' if open_loops else ';'} {len(unsorted)} captured note{'s' if len(unsorted) != 1 else ''} "
                            "not sorted yet" if unsorted else "") + ", sir.")
    out = _result("list_open", spoken, [
        (f"Open loops{where} ({len(open_loops)}):", open_loops),
        (f"Captured but not sorted yet ({len(unsorted)}), so I can't tell whether they're resolved:", unsorted)],
        complete=True, scope=scope)
    out["text"] += "\n(Say \"done with ...\" on a loop, or sort the inbox, and these lists shrink.)"
    return out


# ---- the router -------------------------------------------------------------------------

def classify(question, live=None, notes_dir=None):
    """(kind, arg) for a listing request, or (None, None)."""
    q = _clean(question)
    if not q or len(q) > 160:
        return None, None
    m = OPEN_RE.search(q)
    if m:
        s = SCOPE_RE.search(q[m.end():]) if m.end() < len(q) else None
        return "open", (s.group("scope").strip() if s else None)
    live = live if live is not None else _live(notes_dir)
    for rx in CATEGORY_RES:
        m = rx.match(q)
        if m and find_group(m.group("name"), live, notes_dir):
            return "category", m.group("name").strip()
    m = NAMED_RE.match(q)
    if m:
        name = re.sub(rf"\s+{KIND_WORD}$", "", m.group("name").strip())
        name = re.sub(rf"\s+{THINGS}$", "", name) if not find_group(name, live, notes_dir) else name
        if find_group(name, live, notes_dir):
            return "category", name
    for rx in TOPIC_RES:
        m = rx.match(q)
        if m:
            topic = (m.groupdict().get("topic") or m.groupdict().get("topic2") or "").strip()
            topic = re.sub(r"^(?:the|my|all|any)\s+", "", topic)
            if find_group(topic, live, notes_dir):
                return "category", topic
            if _terms(topic):
                return "topic", topic
    return None, None


def answer(question, notes_dir=None):
    """A listing answer from stored records, or None to hand over."""
    live = _live(notes_dir)
    kind, arg = classify(question, live, notes_dir)
    if kind == "category":
        return category_answer(find_group(arg, live, notes_dir), live, notes_dir)
    if kind == "topic":
        return topic_answer(arg, live, notes_dir)
    if kind == "open":
        return open_answer(live, notes_dir, arg)
    return None
