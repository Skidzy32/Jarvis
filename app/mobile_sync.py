"""
mobile_sync.py -- (mobile): what the phone captured, safely into Jarvis.

The phone keeps what you capture (notes, diary entries, ideas, reminders,
tasks, project notes, quick captures) in its own storage until Jarvis on the
PC can be reached, then sends it here. This module files each entry into the
EXISTING systems -- an ordinary note with its record beside it, an open loop
for a task or reminder, the Journal for a diary entry -- with no model call
of any kind.

  Idempotent   every entry carries a stable id (made on the phone) and a
               revision number. The record of a filed entry keeps
               {"mobile": {"id", "rev", "sha256", ...}}, so sending the same
               entry again (a retry after a lost reply, two syncs at once, a
               reinstalled app re-sending) changes nothing and answers
               "duplicate" with the note it already became. An entry edited on
               the phone after an earlier revision already arrived is saved as
               a new note that names the earlier one -- nothing is overwritten,
               nothing lost.
  Timestamps   the phone's own creation time is kept as the record's
               "created"; when it reached the PC is kept as "received".
  Private      entries arrive marked local-only (records.LOCAL_ONLY): never
               sorted by the cloud AI, never in a cloud chat's notes, never in an
               action plan's note list. Only an explicit choice (the phone's
               "let the cloud AI sort this" box, or allow_cloud later) lifts it.
  Filing       you chose the type on the phone, so that IS the classification:
                 task, reminder  -> home NOW, an open "to do" loop (due date if given)
                 diary           -> home JOURNAL
                 project         -> home PROJECTS, filed under the chosen project
                 note, idea, capture -> the INBOX, waiting for you to file them
                                        (they stay out of the cloud sorter)
  Logs         one "mobile_sync" activity entry per batch: counts only, never
               the text.

Standard library only.
"""

import datetime
import hashlib
import os
import re
import threading

import activity
import records
import sorting

TYPES = ("note", "diary", "idea", "reminder", "task", "project", "capture")
TYPE_WORDS = {"note": "Note", "diary": "Diary entry", "idea": "Idea", "reminder": "Reminder",
              "task": "Task", "project": "Project note", "capture": "Quick capture"}
MAX_ENTRIES = 100
MAX_TEXT = 50000
ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_LOCK = threading.Lock()


def _hash(e):
    norm = " ".join(e["text"].split())
    return hashlib.sha256("\x1f".join([e["type"], norm, e.get("due") or "", e.get("project_id") or ""])
                          .encode("utf-8")).hexdigest()


def _parse_time(s):
    try:
        dt = datetime.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    now = datetime.datetime.now().astimezone()
    if dt > now + datetime.timedelta(days=1) or dt.year < 2000:
        return None                       # a phone clock far off: don't trust it
    return dt


def check_entry(raw):
    """A clean entry dict, or raises ValueError with a plain reason."""
    if not isinstance(raw, dict):
        raise ValueError("not an entry")
    eid = str(raw.get("id") or "")
    if not ID_RE.match(eid):
        raise ValueError("missing or malformed id")
    typ = raw.get("type")
    if typ not in TYPES:
        raise ValueError("unknown type")
    text = str(raw.get("text") or "").replace("\r\n", "\n").strip()
    if not text:
        raise ValueError("empty text")
    if len(text) > MAX_TEXT:
        raise ValueError("too long")
    try:
        rev = max(1, int(raw.get("rev") or 1))
    except (TypeError, ValueError):
        rev = 1
    due = raw.get("due") or None
    if due is not None and not (isinstance(due, str) and DATE_RE.match(due)):
        raise ValueError("due date must look like 2026-10-01")
    pid = raw.get("project_id") or None
    if pid is not None and not (isinstance(pid, str) and ID_RE.match(pid)):
        raise ValueError("malformed project id")
    created = _parse_time(raw.get("created"))
    return {"id": eid, "rev": rev, "type": typ, "text": text, "due": due if typ in ("task", "reminder") else None,
            "project_id": pid, "created": created, "allow_cloud": raw.get("allow_cloud") is True}


def _title(e):
    first = next((ln.strip() for ln in e["text"].split("\n") if ln.strip()), "")
    first = first.lstrip("#").strip().rstrip(".")[:80] or TYPE_WORDS[e["type"]]
    first = first[0].upper() + first[1:]
    return f"Diary: {first}" if e["type"] == "diary" else first


def _write_note(e, notes_dir, project_title=None, earlier=None):
    captures = os.path.join(notes_dir, "captures")
    os.makedirs(captures, exist_ok=True)
    day = (e["created"] or datetime.datetime.now().astimezone()).date().isoformat()
    # content-free name: the activity trail records paths, and a diary's first words don't belong there
    base = f"phone-{e['type']}-{day}-{e['id'][:8].lower()}"
    path = os.path.join(captures, f"{base}.md")
    n = 1
    while os.path.exists(path):
        n += 1
        path = os.path.join(captures, f"{base}-{n}.md")
    lines = [f"# {_title(e)}", "", f"Captured {day} on your phone ({TYPE_WORDS[e['type']].lower()})."]
    if e.get("due"):
        lines.append(f"Due {e['due']}.")
    if project_title:
        lines.append(f"Project: {project_title}.")
    if earlier:
        lines.append(f"(Edited on the phone after an earlier version reached Jarvis; that version is kept as "
                     f"\"{earlier}\".)")
    lines += ["", e["text"], ""]
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    return path


def _index(notes_dir):
    """mobile entry id -> [records], from the records themselves (the only truth)."""
    recs, _ = records.load_all(notes_dir)
    idx = {}
    for sc in recs.values():
        m = sc.get("mobile")
        if isinstance(m, dict) and m.get("id") and not sc.get("missing"):
            idx.setdefault(m["id"], []).append(sc)
    return idx, recs


def _projects(recs):
    return {sc["id"]: sc for sc in recs.values()
            if not sc.get("missing") and (sc.get("project_meta") or {}).get("kind", "project") == "project"
            and sc.get("project_meta")}


def ingest(raw_entries, notes_dir=None, device=None):
    """Files a batch of phone entries. Returns {"results": [...], "saved": n,
    "duplicates": n, "rejected": n}. Each result: {"id", "rev", "status"
    (saved / saved_new_version / duplicate / rejected), "record_id"?, "title"?,
    "error"?}. Only "saved", "saved_new_version" and "duplicate" mean the entry
    is safely in Jarvis; the phone keeps anything else for another try."""
    if not isinstance(raw_entries, list):
        raise ValueError("entries must be a list")
    if len(raw_entries) > MAX_ENTRIES:
        raise ValueError(f"at most {MAX_ENTRIES} entries per sync")
    results = []
    counts = {"saved": 0, "duplicates": 0, "rejected": 0}
    with _LOCK:
        idx, recs = _index(notes_dir)
        projects = _projects(recs)
        for raw in raw_entries:
            rid = str((raw or {}).get("id") or "")[:64] if isinstance(raw, dict) else ""
            try:
                e = check_entry(raw)
            except ValueError as err:
                results.append({"id": rid, "status": "rejected", "error": str(err)})
                counts["rejected"] += 1
                continue
            sha = _hash(e)
            same = next((sc for sc in idx.get(e["id"], []) if sc["mobile"].get("sha256") == sha), None)
            if same:
                results.append({"id": e["id"], "rev": e["rev"], "status": "duplicate", "record_id": same["id"],
                                "title": records.title_of(records.abs_path(same["path"], notes_dir)) if _exists(same, notes_dir) else None})
                counts["duplicates"] += 1
                continue
            earlier = idx.get(e["id"], [])
            try:
                sc = _file(e, sha, notes_dir, device, projects, earlier)
            except (OSError, ValueError) as err:
                results.append({"id": e["id"], "rev": e["rev"], "status": "rejected",
                                "error": f"couldn't be saved on the PC ({err.__class__.__name__})", "retry": True})
                counts["rejected"] += 1
                continue
            idx.setdefault(e["id"], []).append(sc)
            results.append({"id": e["id"], "rev": e["rev"], "status": "saved_new_version" if earlier else "saved",
                            "record_id": sc["id"], "title": records.title_of(records.abs_path(sc["path"], notes_dir)), "home": sc.get("home")})
            counts["saved"] += 1
    if counts["saved"] or counts["rejected"]:
        activity.log("mobile_sync", notes_dir, received=len(raw_entries), saved=counts["saved"],
                     duplicates=counts["duplicates"], rejected=counts["rejected"],
                     device=(device or {}).get("id"))
    return {"results": results, **counts}


def _exists(sc, notes_dir):
    return os.path.exists(records.abs_path(sc["path"], notes_dir))


def _file(e, sha, notes_dir, device, projects, earlier):
    proj = projects.get(e["project_id"]) if e["project_id"] else None
    proj_title = records.title_of(records.abs_path(proj["path"], notes_dir)) if proj and _exists(proj, notes_dir) else None
    earlier_title = None
    if earlier and _exists(earlier[-1], notes_dir):
        earlier_title = records.title_of(records.abs_path(earlier[-1]["path"], notes_dir))
    path = _write_note(e, notes_dir, proj_title, earlier_title)
    sc = records.create_for_capture(path, e["text"], source="mobile", notes_dir=notes_dir,
                                    extra_event={"how": "phone", "type": e["type"]})
    received = records.now_iso()
    with records._LOCK:
        sc = records.load_all(notes_dir)[0].get(sc["id"]) or sc
        if e["created"]:
            sc["created"] = e["created"].isoformat(timespec="seconds")
        sc["mobile"] = {"id": e["id"], "rev": e["rev"], "sha256": sha, "type": e["type"],
                        "device": (device or {}).get("id"), "device_name": (device or {}).get("name"),
                        "created_on_phone": sc["created"], "received": received,
                        "clock_untrusted": e["created"] is None}
        if earlier:
            sc["mobile"]["earlier_record"] = earlier[-1]["id"]
        sc["capture"] = dict(sc.get("capture") or {}, source="mobile", type=e["type"])
        if not e["allow_cloud"]:
            sc["privacy"] = records.LOCAL_ONLY
        if proj:
            sc["filed_under"] = proj["id"]
        records.save(sc, notes_dir)
    t = e["type"]
    if t in ("task", "reminder"):
        sc = sorting.file_by_you(sc["id"], "NOW", kinds=[t], due=e["due"], notes_dir=notes_dir,
                                 how="filed from your phone")
        if proj and sc.get("loop"):
            with records._LOCK:
                cur = records.load_all(notes_dir)[0][sc["id"]]
                cur["loop"]["project"] = proj["id"]
                records.save(cur, notes_dir)
                sc = cur
    elif t == "diary":
        sc = sorting.file_by_you(sc["id"], "JOURNAL", kinds=["reflection"], notes_dir=notes_dir,
                                 how="filed from your phone")
    elif t == "project" and proj:
        sc = sorting.file_by_you(sc["id"], "PROJECTS", kinds=[], notes_dir=notes_dir, how="filed from your phone")
    return sc


# ---- reading back, for the phone ------------------------------------------------------------

def _preview(text, n=180):
    body = [ln for ln in text.split("\n") if ln.strip() and not ln.startswith("# ")
            and not re.match(r"^(Captured|Added) \d{4}-\d{2}-\d{2}", ln)]
    t = " ".join(" ".join(body).split())
    return t if len(t) <= n else t[:n - 1].rstrip() + "…"


def _summary(sc, notes_dir, text=None):
    try:
        text = text if text is not None else records._read_text(records.abs_path(sc["path"], notes_dir))
    except OSError:
        return None
    loop = sc.get("loop") or {}
    return {"id": sc["id"], "title": records.title_of(sc["path"], text), "preview": _preview(text),
            "created": sc.get("created"), "home": sc.get("home"), "source": sc.get("source"),
            "local_only": records.is_local_only(sc), "phone": bool(sc.get("mobile")),
            "loop": {"kind": loop.get("kind"), "state": loop.get("state"), "due": loop.get("due")} if loop else None}


def list_notes(query="", notes_dir=None, limit=40, home=None):
    """Notes for the phone: a search (the full-text index, else a plain word
    match) or, with no query, the newest; home (e.g. "INBOX") narrows it.
    Never the bin."""
    recs, _ = records.load_all(notes_dir)
    home = str(home).upper() if home else None
    live = {i: sc for i, sc in recs.items() if not sc.get("missing") and sc.get("path")
            and (home is None or sc.get("home") == home)}
    query = (query or "").strip()[:200]
    picked = []
    if query:
        try:
            picked = [live[r[0]] for r in records.search(query, limit, notes_dir) if r[0] in live]
        except Exception:                     # noqa: BLE001 -- the index is a cache; fall back below
            picked = []
        if not picked:
            words = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 1]
            for sc in sorted(live.values(), key=lambda s: s.get("created") or "", reverse=True):
                try:
                    text = records._read_text(records.abs_path(sc["path"], notes_dir)).lower()
                except OSError:
                    continue
                if words and all(w in text for w in words):
                    picked.append(sc)
                if len(picked) >= limit:
                    break
    else:
        picked = sorted(live.values(), key=lambda s: s.get("created") or "", reverse=True)[:limit]
    return [s for s in (_summary(sc, notes_dir) for sc in picked) if s]


def read_note(record_id, notes_dir=None):
    recs, _ = records.load_all(notes_dir)
    sc = recs.get(record_id)
    if not sc or sc.get("missing"):
        raise ValueError("That note isn't there any more.")
    text = records._read_text(records.abs_path(sc["path"], notes_dir))
    out = _summary(sc, notes_dir, text)
    out["text"] = text
    return out


def file_note(record_id, kind, due=None, notes_dir=None):
    """You file an inbox note yourself (from the phone or the PC): no model."""
    homes = {"task": ("NOW", ["task"]), "reminder": ("NOW", ["reminder"]), "diary": ("JOURNAL", ["reflection"]),
             "idea": ("SOMEDAY", ["idea"]), "knowledge": ("KNOWLEDGE", ["knowledge"]),
             "someday": ("SOMEDAY", []), "archive": ("ARCHIVE", [])}
    if kind not in homes:
        raise ValueError("unknown kind")
    home, kinds = homes[kind]
    return sorting.file_by_you(record_id, home, kinds=kinds, due=due if kind in ("task", "reminder") else None,
                               notes_dir=notes_dir, how="you filed it")
