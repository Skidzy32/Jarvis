"""Jarvis Improvements: feature requests, bug reports and suggestions sent
from the phone (or the PC), kept in notes/.jarvis/improvements.json.

A request is only a record. Saving one never runs an AI tool, never changes
code and never approves anything: the user reads them (this file, or
GET /mobile/improvements on the PC) and acts on them by hand.

Each submission carries a client id made on the phone, so a retry after a
lost connection returns the request already saved instead of a second copy.
The same title and description sent again while the first is still open is
also returned as the one already saved. Status changes are the PC's alone
(POST /mobile/improvements/status is refused on the phone listener).

This is the one backlog. Requests written before it existed (notes filed
under the "Jarvis Improvements" category, logged as P-numbers in
come in through import_legacy():
the note's own title, words and date are copied, the P-number and the note's
record id are kept, and the note itself is never changed. An import is a
dry run unless apply=True, can be repeated safely (each note comes in once),
and backs the file up before it writes.

Statuses keep "shipped" apart from "accepted": deployed means it is in the
installed copy; verified means the user checked it in real use, and is only
ever set with owner_confirmed=True. An item can carry `remaining` (what is
still open after a partial delivery) and `links` (proposals, commits,
deployments, notes) as evidence.
"""
import json
import os
import re
import shutil
import sys
import threading

import records

FILE = "improvements.json"
KINDS = {"feature": "Feature request", "bug": "Bug", "improvement": "Improvement"}
STATUSES = {"new": "New", "needs_info": "Needs your input", "in_review": "In review",
            "in_development": "In development", "implemented": "Implemented", "deployed": "Deployed",
            "verified": "Verified by you", "completed": "Completed", "declined": "Not doing"}
CLOSED = {"verified", "completed", "declined"}
LINK_TYPES = {"proposal", "commit", "deployment", "note", "doc"}
TITLE_MAX = 120
TEXT_MAX = 4000
CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")
LEGACY_ID_RE = re.compile(r"^[A-Z][A-Za-z0-9-]{0,15}$")
CAPTURED_RE = re.compile(r"^(?:Captured|Added) (\d{4}-\d{2}-\d{2})", re.M)   # the date line Jarvis writes under the title
MAX_ITEMS = 2000

_LOCK = threading.RLock()


def _path(notes_dir=None):
    return os.path.join(records.store_dir(notes_dir), FILE)


def _load(notes_dir=None):
    try:
        with open(_path(notes_dir), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) and isinstance(data.get("items"), list) else {"items": []}
    except (OSError, ValueError):
        return {"items": []}


def _save(data, notes_dir=None):
    os.makedirs(records.store_dir(notes_dir), exist_ok=True)
    records._atomic_write_json(_path(notes_dir), data)


def _clean(text, limit):
    text = str(text or "").replace("\r\n", "\n").strip()
    return text[:limit]


def _same_words(s):
    return " ".join(str(s or "").lower().split())


def is_open(item):
    return item.get("status") not in CLOSED


def labels():
    return {"kinds": [{"id": k, "label": v} for k, v in KINDS.items()],
            "statuses": [{"id": k, "label": v} for k, v in STATUSES.items()],
            "closed": sorted(CLOSED)}


def list_items(notes_dir=None):
    """Newest first."""
    with _LOCK:
        items = _load(notes_dir)["items"]
    return sorted(items, key=lambda i: (i.get("created") or "", i.get("number") or 0), reverse=True)


def _next_number(items):
    return max([it.get("number", 0) for it in items] or [0]) + 1


def create(raw, notes_dir=None, device=None):
    """Saves one request. Returns (item, duplicate). ValueError for bad input."""
    raw = raw if isinstance(raw, dict) else {}
    cid = str(raw.get("client_id") or "")
    if not CLIENT_ID_RE.match(cid):
        raise ValueError("That request is missing its id; reload the app and try again.")
    kind = raw.get("kind")
    if kind not in KINDS:
        raise ValueError("Pick what it is: a feature request, a bug or an improvement.")
    title = " ".join(_clean(raw.get("title"), TITLE_MAX * 2).split())
    if not title:
        raise ValueError("Give it a short title.")
    if len(title) > TITLE_MAX:
        raise ValueError(f"Keep the title under {TITLE_MAX} characters; put the detail in the description.")
    text = _clean(raw.get("description"), TEXT_MAX + 1)
    if len(text) > TEXT_MAX:
        raise ValueError(f"The description is too long (at most {TEXT_MAX} characters).")
    with _LOCK:
        data = _load(notes_dir)
        for it in data["items"]:
            if it.get("client_id") == cid:
                return it, True
        # the same words again (a second tap, a resend from another phone) while the first is still open
        for it in data["items"]:
            if (is_open(it) and _same_words(it.get("title")) == _same_words(title)
                    and _same_words(it.get("description")) == _same_words(text)):
                return it, True
        if len(data["items"]) >= MAX_ITEMS:
            raise ValueError("The improvements list is full; tidy it up on the PC first.")
        now = records.now_iso()
        number = _next_number(data["items"])
        item = {"id": f"IMP-{number:04d}", "number": number, "client_id": cid, "kind": kind, "title": title,
                "description": text, "status": "new", "created": now, "updated": now,
                "source": ("phone: " + device["name"]) if device else "pc",
                "history": [{"at": now, "status": "new"}]}
        data["items"].append(item)
        _save(data, notes_dir)
    return item, False


def _step(it, status, now, note=None):
    step = {"at": now, "status": status}
    if note:
        step["note"] = _clean(note, 500)
    it["status"], it["updated"] = status, now
    it.setdefault("history", []).append(step)


def _check_status(status, owner_confirmed):
    if status not in STATUSES:
        raise ValueError("Unknown status: use " + ", ".join(STATUSES) + ".")
    if status == "verified" and owner_confirmed is not True:
        raise ValueError("Only you can mark a request verified, after checking it in real use "
                         "(send owner_confirmed: true).")


def set_status(item_id, status, notes_dir=None, note=None, owner_confirmed=False):
    """The PC moves a request along. Returns the updated item."""
    _check_status(status, owner_confirmed)
    with _LOCK:
        data = _load(notes_dir)
        it = next((i for i in data["items"] if i.get("id") == item_id), None)
        if it is None:
            raise ValueError("No such improvement.")
        _step(it, status, records.now_iso(), note)
        _save(data, notes_dir)
    return it


# ---- bringing in requests made before the backlog existed --------------------------------------------------

def _clean_links(links):
    out = []
    for l in links if isinstance(links, list) else []:
        if not isinstance(l, dict) or l.get("type") not in LINK_TYPES or not str(l.get("ref") or "").strip():
            raise ValueError(f"Bad link {l!r}: needs a type ({', '.join(sorted(LINK_TYPES))}) and a ref.")
        x = {"type": l["type"], "ref": _clean(l["ref"], 200)}
        if l.get("label"):
            x["label"] = _clean(l["label"], 300)
        out.append(x)
    return out


def _merge_links(it, links):
    have = {(l.get("type"), l.get("ref")) for l in it.get("links", [])}
    added = [l for l in links if (l["type"], l["ref"]) not in have]
    if added:
        it.setdefault("links", []).extend(added)
    return added


def _read_note(sc, notes_dir):
    """(title, words, captured date) of a note, copied as written."""
    text = records._read_text(records.abs_path(sc["path"], notes_dir)).replace("\r\n", "\n")
    title = records.title_of(sc["path"], text)
    lines = text.split("\n")
    if lines and lines[0].lstrip().startswith("#"):
        lines = lines[1:]
    body = "\n".join(lines).strip()
    m = CAPTURED_RE.search(body)
    return title, body, (m.group(1) if m else None)


def import_legacy(manifest, notes_dir=None, apply=False, now=None):
    """Brings older requests into the backlog from a reviewed manifest:
    {"category": "<category title>", "items": [{"record_id", "legacy_id", "kind", "status",
    "links", "remaining", "evidence"}], "updates": [{"id", "links", "status", "evidence"}]}.
    Titles, words and dates come from the notes themselves. Returns a report; writes only
    with apply=True (after copying the file aside). Running it again adds nothing new."""
    manifest = manifest if isinstance(manifest, dict) else {}
    now = now or records.now_iso()
    report = {"apply": bool(apply), "added": [], "already": [], "updated": [], "errors": [],
              "unlisted_in_category": [], "backup": None}
    with _LOCK:
        data = _load(notes_dir)
        items = data["items"]
        recs, _ = records.load_all(notes_dir)
        by_record = {(it.get("origin") or {}).get("record_id"): it for it in items if it.get("origin")}
        by_legacy = {it.get("legacy_id"): it for it in items if it.get("legacy_id")}
        listed = set()
        for e in manifest.get("items") or []:
            rid, legacy = str(e.get("record_id") or ""), e.get("legacy_id")
            listed.add(rid)
            try:
                if rid in by_record or (legacy and legacy in by_legacy):
                    have = by_record.get(rid) or by_legacy[legacy]
                    report["already"].append({"record_id": rid, "legacy_id": legacy, "id": have["id"]})
                    continue
                sc = recs.get(rid)
                if not sc or sc.get("missing"):
                    raise ValueError("no such note")
                if legacy is not None and not LEGACY_ID_RE.match(str(legacy)):
                    raise ValueError(f"bad legacy id {legacy!r}")
                if e.get("kind") not in KINDS:
                    raise ValueError(f"bad kind {e.get('kind')!r}")
                status = e.get("status") or "new"
                _check_status(status, e.get("owner_confirmed"))
                links = _clean_links(e.get("links"))
                title, body, captured = _read_note(sc, notes_dir)
                created = captured or sc.get("created") or now
                number = _next_number(items)
                origin = {"type": "note", "record_id": rid, "path": sc["path"], "record_created": sc.get("created")}
                if manifest.get("category"):
                    origin["category"] = manifest["category"]
                if sc.get("original_input"):
                    origin["original_input"] = sc["original_input"]
                item = {"id": f"IMP-{number:04d}", "number": number, "client_id": "note-" + rid,
                        "kind": e["kind"], "title": title, "description": body, "status": "new",
                        "created": created, "updated": created, "source": "note (imported)",
                        "legacy_id": legacy, "origin": origin, "imported": now,
                        "links": [{"type": "note", "ref": sc["path"]}] + links,
                        "history": [{"at": created, "status": "new", "note": "Written as a note"}]}
                if e.get("remaining"):
                    item["remaining"] = _clean(e["remaining"], 1000)
                if status != "new" or e.get("evidence"):
                    _step(item, status, now, "Imported. " + (e.get("evidence") or ""))
                else:
                    item["updated"] = now
                items.append(item)
                by_record[rid] = item
                if legacy:
                    by_legacy[legacy] = item
                report["added"].append({"id": item["id"], "legacy_id": legacy, "title": title, "status": status})
            except (ValueError, OSError) as ex:
                report["errors"].append({"record_id": rid, "legacy_id": legacy, "error": str(ex)})
        for u in manifest.get("updates") or []:
            it = next((i for i in items if i.get("id") == u.get("id")), None)
            try:
                if it is None:
                    raise ValueError("no such improvement")
                status = u.get("status")
                move = bool(status) and status != it.get("status")
                if move:
                    _check_status(status, u.get("owner_confirmed"))
                added = _merge_links(it, _clean_links(u.get("links")))     # only once all of it is known to be fine
                moved = False
                if move:
                    _step(it, status, now, u.get("evidence"))
                    moved = True
                elif added:
                    it["updated"] = now
                if added or moved:
                    report["updated"].append({"id": it["id"], "links_added": len(added),
                                              "status": it["status"] if moved else None})
            except ValueError as ex:
                report["errors"].append({"id": u.get("id"), "error": str(ex)})
        # notes filed under the category that the manifest doesn't mention and the backlog doesn't hold
        cat = next((sc for sc in recs.values() if sc.get("project_meta") and not sc.get("missing")
                    and _same_words(_note_title(sc, notes_dir)) == _same_words(manifest.get("category"))), None)
        if cat:
            for sc in recs.values():
                if sc.get("filed_under") == cat["id"] and sc["id"] not in listed and sc["id"] not in by_record:
                    report["unlisted_in_category"].append({"record_id": sc["id"], "path": sc.get("path")})
        if apply and (report["added"] or report["updated"]):
            if os.path.exists(_path(notes_dir)):
                stamp = re.sub(r"[^0-9]", "", now)[:14]
                report["backup"] = _path(notes_dir) + f".pre-import-{stamp}.bak"
                shutil.copy2(_path(notes_dir), report["backup"])
            _save(data, notes_dir)
    return report


def _note_title(sc, notes_dir):
    try:
        return records.title_of(sc["path"], records._read_text(records.abs_path(sc["path"], notes_dir)))
    except OSError:
        return sc.get("path") or ""


def main(argv):
    """python improvements.py import MANIFEST --notes NOTES_DIR [--apply]
    A dry run unless --apply. --notes is required so the live folder is never picked by default."""
    args = list(argv)
    apply = "--apply" in args
    args = [a for a in args if a != "--apply"]
    if len(args) != 4 or args[0] != "import" or args[2] != "--notes":
        print(main.__doc__)
        return 2
    with open(args[1], encoding="utf-8") as f:
        manifest = json.load(f)
    report = import_legacy(manifest, args[3], apply=apply)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
