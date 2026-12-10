"""Jarvis Improvements store: statuses, duplicate prevention and bringing in
requests written as notes before the store existed (import_legacy).
Throwaway notes folders only; never touches the real notes.

    python test_improvements.py
"""
import contextlib, hashlib, io, json, os, shutil, tempfile

import improvements, loops, organise, records

PASS = FAIL = 0


def check(label, ok):
    global PASS, FAIL
    if ok:
        PASS += 1
        print("ok  ", label)
    else:
        FAIL += 1
        print("FAIL", label)


HERE = os.path.dirname(os.path.abspath(__file__))
ROOTS = {HERE}
if os.path.join(".claude", "worktrees") in HERE:          # a second checkout: the real notes are in the main one
    ROOTS.add(HERE.split(os.path.join(".claude", "worktrees"))[0].rstrip("\\/"))
REAL = [os.path.join(r, "notes", ".jarvis", improvements.FILE) for r in ROOTS]
REAL_BEFORE = {p: os.path.exists(p) and (os.path.getmtime(p), os.path.getsize(p)) for p in REAL}


def note(N, rel, text):
    path = os.path.join(N, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return records.create_for_file(path, notes_dir=N)


def tree_hash(N):
    h = hashlib.sha256()
    for root, dirs, files in sorted(os.walk(N)):
        dirs.sort()
        for fn in sorted(files):
            if fn.endswith(".md"):
                p = os.path.join(root, fn)
                h.update(os.path.relpath(p, N).encode())
                h.update(open(p, "rb").read())
    return h.hexdigest()


def store(N):
    return json.load(open(os.path.join(records.store_dir(N), improvements.FILE), encoding="utf-8"))


N = tempfile.mkdtemp(prefix="jarvis-imp-test-")
try:
    print("Test 1: statuses")
    a, dup = improvements.create({"client_id": "aaaaaaaa-1", "kind": "bug", "title": "Zoom on tap",
                                  "description": "It zooms."}, N)
    check("a new request starts as new", not dup and a["id"] == "IMP-0001" and a["status"] == "new")
    lab = improvements.labels()
    check("deployed and verified are separate statuses, with closed ones listed",
          {"implemented", "deployed", "verified", "needs_info", "declined"} <= {s["id"] for s in lab["statuses"]}
          and "deployed" not in lab["closed"] and "verified" in lab["closed"])
    it = improvements.set_status("IMP-0001", "deployed", N, note="ee1ee0d")
    check("the PC can mark one deployed, with a note in its history",
          it["status"] == "deployed" and it["history"][-1] == {"at": it["updated"], "status": "deployed", "note": "ee1ee0d"})
    try:
        improvements.set_status("IMP-0001", "verified", N)
        refused = False
    except ValueError as e:
        refused = "Only you" in str(e)
    check("verified is refused without the owner's confirmation", refused and store(N)["items"][0]["status"] == "deployed")
    it = improvements.set_status("IMP-0001", "verified", N, owner_confirmed=True)
    check("verified with the owner's confirmation", it["status"] == "verified" and len(it["history"]) == 3)
    try:
        improvements.set_status("IMP-0001", "verified", N, owner_confirmed="yes")
        loose = True
    except ValueError:
        loose = False
    check("only a literal true counts as the owner's confirmation", not loose)

    print("Test 2: duplicate prevention")
    b, dup = improvements.create({"client_id": "bbbbbbbb-1", "kind": "feature", "title": "Dark  mode",
                                  "description": "Please"}, N)
    b2, dup2 = improvements.create({"client_id": "bbbbbbbb-1", "kind": "feature", "title": "Anything"}, N)
    check("a retry with the same client id returns the saved one", dup2 and b2["id"] == b["id"])
    b3, dup3 = improvements.create({"client_id": "bbbbbbbb-2", "kind": "improvement", "title": "dark mode",
                                    "description": " please "}, N)
    check("the same words with a new id return the open request", dup3 and b3["id"] == b["id"])
    c, dup4 = improvements.create({"client_id": "cccccccc-1", "kind": "bug", "title": "Zoom on tap",
                                   "description": "It zooms."}, N)
    check("the same words as a closed request make a new one (it came back)", not dup4 and c["id"] == "IMP-0003")
    d, dup5 = improvements.create({"client_id": "dddddddd-1", "kind": "feature", "title": "Dark mode",
                                   "description": "Please, with a toggle"}, N)
    check("different words make a new request", not dup5 and d["id"] == "IMP-0004")
    check("four items on disk", len(store(N)["items"]) == 4)

    print("Test 3: an older store file still works")
    old = {"items": [{"id": "IMP-0001", "number": 1, "client_id": "eeeeeeee-1", "kind": "bug", "title": "Old",
                      "description": "", "status": "completed", "created": "2026-10-01T10:00:00+01:00",
                      "updated": "2026-10-01T10:00:00+01:00", "source": "pc", "history": []}]}
    N2 = tempfile.mkdtemp(prefix="jarvis-imp-test-")
    try:
        records._atomic_write_json(os.path.join(records.store_dir(N2), improvements.FILE), old)
        check("items without the new fields list as before", improvements.list_items(N2)[0]["status"] == "completed")
        e, _ = improvements.create({"client_id": "ffffffff-1", "kind": "bug", "title": "Old"}, N2)
        check("a closed 'completed' item doesn't swallow a new report", e["id"] == "IMP-0002")
    finally:
        shutil.rmtree(N2, ignore_errors=True)
finally:
    shutil.rmtree(N, ignore_errors=True)

N = tempfile.mkdtemp(prefix="jarvis-imp-test-")
try:
    print("Test 4: importing notes written before the store existed")
    with contextlib.redirect_stdout(io.StringIO()):
        s1 = note(N, "captures/this-add-a-sun-2026-09-25.md", "# This: add a sun to Jarvis\n\nCaptured 2026-09-25.\n\nadd a sun to Jarvis\n")
        s2 = note(N, "captures/check-privacy-2026-09-22.md",
                  "# Check privacy settings\n\nAdded 2026-09-22 at your request (follow-up F1).\n\nLook at the setting.\n")
        s3 = note(N, "captures/forgotten-2026-09-25.md", "# Learn my categories\n\nCaptured 2026-09-25.\n\nlearn from me\n")
        s4 = note(N, "captures/no-date.md", "# No date line\n\nsomething\n")
        organise.file_under("Jarvis Improvements", [{"id": s1["id"]}, {"id": s2["id"]}, {"id": s3["id"]}], N)
    phone, _ = improvements.create({"client_id": "aaaaaaaa-9", "kind": "bug", "title": "Screen zooms"}, N)
    before_notes, before_store = tree_hash(N), json.dumps(store(N), sort_keys=True)
    manifest = {"category": "Jarvis Improvements",
                "items": [{"record_id": s2["id"], "legacy_id": "P8", "kind": "improvement", "status": "deployed",
                           "evidence": "5.4.8", "remaining": "Check the account setting.",
                           "links": [{"type": "proposal", "ref": "P8"}, {"type": "commit", "ref": "97ca545", "label": "5.4.8"}]},
                          {"record_id": s1["id"], "legacy_id": "P15", "kind": "feature", "status": "deployed",
                           "links": [{"type": "commit", "ref": "e75cee3"}]},
                          {"record_id": s4["id"], "legacy_id": "P99", "kind": "feature", "status": "new"}],
                "updates": [{"id": "IMP-0001", "status": "deployed", "evidence": "ee1ee0d",
                             "links": [{"type": "commit", "ref": "ee1ee0d"}]}]}
    r = improvements.import_legacy(manifest, N)
    check("a dry run reports what it would do and writes nothing",
          [x["legacy_id"] for x in r["added"]] == ["P8", "P15", "P99"] and r["updated"][0]["status"] == "deployed"
          and json.dumps(store(N), sort_keys=True) == before_store and r["backup"] is None)
    check("a category note the manifest doesn't list is reported, not dropped",
          [x["record_id"] for x in r["unlisted_in_category"]] == [s3["id"]])
    r = improvements.import_legacy(manifest, N, apply=True, now="2026-10-28T19:00:00+00:00")
    items = {i.get("legacy_id") or i["id"]: i for i in store(N)["items"]}
    p8, p15 = items["P8"], items["P15"]
    check("applied: three added, IMP-0001 updated, nothing failed",
          len(r["added"]) == 3 and len(r["updated"]) == 1 and not r["errors"] and len(items) == 4)
    check("the title and words are the note's own, as written",
          p15["title"] == "This: add a sun to Jarvis" and p15["description"] == "Captured 2026-09-25.\n\nadd a sun to Jarvis")
    check("the date is the note's own (Captured or Added line), else the record's",
          p15["created"] == "2026-09-25" and p8["created"] == "2026-09-22" and items["P99"]["created"] == s4["created"])
    check("the P-number, record id and note path are kept",
          p8["legacy_id"] == "P8" and p8["origin"]["record_id"] == s2["id"] and p8["origin"]["path"] == s2["path"]
          and p8["origin"]["category"] == "Jarvis Improvements" and p8["client_id"] == "note-" + s2["id"])
    check("links to the note, proposal and commit are kept",
          [(l["type"], l["ref"]) for l in p8["links"]] == [("note", s2["path"]), ("proposal", "P8"), ("commit", "97ca545")])
    check("history: written as a note on its date, then the reconciled status with its evidence",
          [(h["at"], h["status"]) for h in p8["history"]] == [("2026-09-22", "new"), ("2026-10-28T19:00:00+00:00", "deployed")]
          and "5.4.8" in p8["history"][1]["note"] and p8["remaining"] == "Check the account setting.")
    check("numbers continue after the phone's request", sorted(i["id"] for i in items.values()) ==
          ["IMP-0001", "IMP-0002", "IMP-0003", "IMP-0004"] and items["IMP-0001"]["title"] == "Screen zooms")
    check("the existing request kept its words and gained its evidence",
          items["IMP-0001"]["status"] == "deployed" and items["IMP-0001"]["links"] == [{"type": "commit", "ref": "ee1ee0d"}]
          and [h["status"] for h in items["IMP-0001"]["history"]] == ["new", "deployed"])
    check("the file was copied aside before writing", r["backup"] and json.dumps(json.load(open(r["backup"], encoding="utf-8")),
                                                                                  sort_keys=True) == before_store)
    check("the notes themselves are byte-for-byte unchanged", tree_hash(N) == before_notes)
    after = json.dumps(store(N), sort_keys=True)
    r2 = improvements.import_legacy(manifest, N, apply=True)
    check("running it again adds and changes nothing, and makes no backup",
          not r2["added"] and len(r2["already"]) == 3 and not r2["updated"] and r2["backup"] is None
          and json.dumps(store(N), sort_keys=True) == after)
    shifted = dict(manifest, items=[dict(manifest["items"][1], record_id="r-other")])
    r3 = improvements.import_legacy(shifted, N)
    check("a P-number already in the backlog isn't imported twice", r3["already"][0]["id"] == p15["id"] and not r3["added"])

    print("Test 5: the import refuses what it shouldn't do")
    bad = {"items": [{"record_id": "r-nope", "legacy_id": "P50", "kind": "feature"},
                     {"record_id": s3["id"], "legacy_id": "P18", "kind": "wish"},
                     {"record_id": s3["id"], "legacy_id": "P18", "kind": "feature", "status": "verified"},
                     {"record_id": s3["id"], "legacy_id": "p 18", "kind": "feature"},
                     {"record_id": s3["id"], "legacy_id": "P18", "kind": "feature", "links": [{"type": "web", "ref": "x"}]}],
           "updates": [{"id": "IMP-0099", "status": "deployed"}, {"id": "IMP-0001", "status": "verified"}]}
    r = improvements.import_legacy(bad, N, apply=True)
    check("missing note, bad kind, unconfirmed verified, bad id, bad link, unknown item: all reported, none saved",
          len(r["errors"]) == 7 and not r["added"] and not r["updated"] and json.dumps(store(N), sort_keys=True) == after)
    ok = {"items": [{"record_id": s3["id"], "legacy_id": "P18", "kind": "feature", "status": "verified",
                     "owner_confirmed": True}]}
    r = improvements.import_legacy(ok, N, apply=True)
    check("verified only with the owner's confirmation", r["added"][0]["status"] == "verified")

    print("Test 6: the command line")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = improvements.main(["import", "manifest.json"])
    check("the command needs --notes (never the live folder by default)", code == 2 and "--notes" in out.getvalue())
    mpath = os.path.join(N, "m.json")
    json.dump(manifest, open(mpath, "w", encoding="utf-8"))
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = improvements.main(["import", mpath, "--notes", N])
    check("a dry run from the command line prints the report", code == 0 and json.loads(out.getvalue())["apply"] is False)

    print("Test 7: the real manifest is well-formed")
    real = json.load(open(os.path.join(HERE, "docs", "project-context", "improvements-import-2026-10-28.json"), encoding="utf-8"))
    legacy = [e["legacy_id"] for e in real["items"]]
    check("13 historical requests, each P-number once, none marked verified",
          len(legacy) == 13 and len(set(legacy)) == 13 and set(legacy) == {f"P{n}" for n in (4, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18)}
          and not any(e.get("status") == "verified" or e.get("owner_confirmed") for e in real["items"] + real["updates"]))
    check("every status and kind is a real one, and every link is valid",
          all(e["status"] in improvements.STATUSES and e["kind"] in improvements.KINDS for e in real["items"])
          and all(improvements._clean_links(e.get("links")) is not None for e in real["items"] + real["updates"]))
finally:
    shutil.rmtree(N, ignore_errors=True)

check("the real improvements store was not touched",
      all((os.path.exists(p) and (os.path.getmtime(p), os.path.getsize(p))) == REAL_BEFORE[p] for p in REAL))
print(f"\n{PASS} passed, {FAIL} failed")
raise SystemExit(1 if FAIL else 0)
