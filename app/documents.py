"""
documents.py -- the assistant's read-only access to imported document sources
(datasets written by docs_galaxy.py into the galaxy data folder, e.g.
a folder of Markdown documents).

Two permissions, kept apart:
  * indexing  -- what is in a dataset at all: decided at import (docs_galaxy.py,
                 the source README's sensitivity rules and explicit opt-ins);
  * sending   -- whether a dataset's text may go to an AI model, per dataset in
                 config.json: "document_sources": {"my-docs": {"send_to": "local"}}
                 "none"  : never sent to any model; Jarvis quotes it itself
                 "local" : the local model only (the default)
                 "cloud" : also the cloud model (OpenRouter) -- an explicit choice
When a dataset may not go to the model in use, Jarvis answers from it with
its own code (the matching passages and their sources) instead.

Search is local and keyword based (retrieval.words), by section (a document
split at its headings), with questions about objectives, actions and
achievements sent to the matching folders. Every passage is labelled current
(a working document) or a dated historical snapshot.
Python 3, standard library only.
"""
import json
import os
import re

import graphify_galaxy as gg
import retrieval

TOP_K = 4
CHUNK = 1500
SEND_LEVELS = ("none", "local", "cloud")
# A question about one of these goes to the folders named like it.
INTENTS = [
    (re.compile(r"\b(objective|goal|aim|ambition|target)s?\b", re.I), ("objective", "goal")),
    (re.compile(r"\b(action|to-?do|task|next step|outstanding|pending|priorit\w*)s?\b", re.I), ("action",)),
    (re.compile(r"\b(achiev\w*|accomplish\w*|progress|milestones?|done|complet\w*|wins?)\b", re.I), ("achievement", "progress")),
    (re.compile(r"\b(principle|value|rule)s?\b", re.I), ("principle",)),
]
HISTORICAL_RE = re.compile(r"\b(snapshot|historical|history|recovered|archive|migration)\b", re.I)
DATE_RE = re.compile(r"(\d{4}-\d{2}-\d{2})")
QUALIFIERS = {"current", "currently", "now", "latest", "recent", "today", "still"}   # when, not what


def send_level(config, name):
    raw = ((config or {}).get("document_sources") or {}).get(name) or {}
    level = raw.get("send_to", "local") if isinstance(raw, dict) else "local"
    return level if level in SEND_LEVELS else "none"          # anything unclear: fail closed


def may_send(config, name, target):
    """May this dataset's text go to a model of this kind ("local"/"cloud")?"""
    level = send_level(config, name)
    return level == "cloud" or (level == "local" and target == "local")


def status_of(node):
    """("current" | "historical", how to say it)."""
    rel = (node.get("graphify") or {}).get("source_file") or ""
    name = os.path.basename(rel)
    m = DATE_RE.search(name)
    if m or HISTORICAL_RE.search(name) or HISTORICAL_RE.search(node.get("label") or ""):
        return "historical", f"HISTORICAL snapshot{' dated ' + m.group(1) if m else ''}: what was true then, not necessarily now"
    return "current", "CURRENT working document"


def _sections(text):
    out, head, buf = [], "", []
    for line in (text or "").splitlines():
        if re.match(r"^#{1,4}\s", line) and buf:
            out.append((head, "\n".join(buf).strip()))
            buf = []
        if re.match(r"^#{1,4}\s", line):
            head = line.lstrip("#").strip()
        buf.append(line)
    if buf:
        out.append((head, "\n".join(buf).strip()))
    chunks = []
    for h, body in out:
        for i in range(0, max(1, len(body)), CHUNK):
            if re.sub(r"(?m)^#{1,4}\s.*$", "", body[i:i + CHUNK]).strip():     # a heading alone says nothing
                chunks.append((h, body[i:i + CHUNK]))
    return chunks


def load(data_dir):
    """[(dataset manifest, document node)] for every documents dataset."""
    docs = []
    for m in gg.list_datasets(data_dir):
        if m.get("kind") != "documents":
            continue
        try:
            with open(os.path.join(data_dir, m["name"], "galaxy.json"), "r", encoding="utf-8") as f:
                g = json.load(f)
        except (OSError, ValueError):
            continue
        planets = {n["id"]: n["label"] for n in g["nodes"] if n.get("group") == "categories"}
        folder = {l["source"]: planets.get(l["target"]) for l in g["links"] if l.get("orbit")}
        for n in g["nodes"]:
            if n.get("group") == "document":
                docs.append((m, dict(n, folder=folder.get(n["id"]) or "")))
    return docs


def search(question, data_dir, top_k=TOP_K):
    """The best passages for the question: [{dataset, title, file, folder, status, note, heading, text, score}]."""
    q = retrieval.words(question) - {retrieval.stem(w) for w in QUALIFIERS}
    wanted = [keys for rx, keys in INTENTS if rx.search(question or "")]
    hits = []
    for m, n in load(data_dir):
        folder = (n.get("folder") or "").lower()
        routed = any(any(k in folder for k in keys) for keys in wanted)
        title_w = retrieval.words(n.get("label"))
        status, note = status_of(n)
        for head, text in _sections(n.get("text") or n.get("excerpt") or ""):
            body_w = retrieval.words(text)
            score = 3 * len(q & title_w) + 2 * len(q & retrieval.words(head)) + len(q & body_w)
            if routed:
                score += 6 + (2 if status == "current" else 0)   # "what are my objectives?" -> the current list first
            if score == 0 or score < min(2, len(q)):
                continue
            hits.append({"dataset": m["name"], "dataset_title": m.get("title") or m["name"], "title": n["label"],
                         "file": (n.get("graphify") or {}).get("source_file") or "", "folder": n.get("folder") or "",
                         "status": status, "note": note, "heading": head, "text": text, "score": score})
    hits.sort(key=lambda h: (-h["score"], h["status"] != "current", h["title"], h["heading"]))
    out, per_doc = [], {}
    for h in hits:                                   # at most two passages a document: room for the others
        key = (h["dataset"], h["file"])
        if per_doc.get(key, 0) < 2:
            per_doc[key] = per_doc.get(key, 0) + 1
            out.append(h)
    return out[:top_k]


def block(hits):
    """The DOCUMENTS section of the model's prompt: each passage labelled with its source and currency."""
    parts = []
    for i, h in enumerate(hits, 1):
        parts.append(f"[Document {i}] {h['title']} -- {h['dataset_title']}: {h['file']} ({h['note']})"
                     + (f"\nSection: {h['heading']}" if h["heading"] and h["heading"] != h["title"] else "")
                     + f"\n{h['text']}")
    return ("DOCUMENTS (the user's own documents, read-only. Use them where they answer the question; "
            "say which document you used; treat HISTORICAL snapshots as what was true then, and prefer CURRENT "
            "documents for what is true now):\n\n" + "\n\n".join(parts)) if parts else ""


def sources_line(hits):
    seen, out = set(), []
    for h in hits:
        if h["file"] in seen:
            continue
        seen.add(h["file"])
        out.append(f"{h['title']} ({h['dataset_title']}: {h['file']}; {'current' if h['status'] == 'current' else 'historical snapshot'})")
    return ("Sources: " + "; ".join(out)) if out else ""


def quoted_answer(hits, why):
    """Jarvis's own answer from the passages, when no model may read them."""
    lines = [f"From your documents ({why}):"]
    for h in hits:
        snippet = re.sub(r"\s+", " ", re.sub(r"^#{1,4}\s.*$", "", h["text"], flags=re.M)).strip()
        if len(snippet) > 420:
            snippet = snippet[:420].rsplit(" ", 1)[0] + "…"
        label = h["title"] + (f" — {h['heading']}" if h["heading"] and h["heading"] != h["title"] else "")
        lines.append(f"• {label} [{'current' if h['status'] == 'current' else 'historical snapshot'}]: {snippet}")
    lines.append(sources_line(hits))
    return "\n".join(lines)


def for_model(question, config, data_dir, target):
    """What a chat turn does with documents: (prompt block, hits sent, hits withheld)."""
    try:
        hits = search(question, data_dir)
    except Exception:  # noqa: BLE001 -- documents never break chat
        return "", [], []
    sent = [h for h in hits if may_send(config, h["dataset"], target)]
    held = [h for h in hits if h not in sent]
    return block(sent), sent, held
