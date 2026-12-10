"""
reliability.py -- 5.4.7: a reliability layer around the existing model calls.

Weak/free models misunderstand, ignore the requested format, or wrap JSON in
chatter. Before 5.4.7 four modules (sorting, actions, organise, interpretation)
each hand-rolled their own "find the JSON" and a malformed reply simply failed.
This module is the one shared answer:

  extract_json     the first balanced JSON value in a reply, tolerant of
                   ``` fences, surrounding prose, smart quotes, trailing commas
  check_shape      a small declarative schema check -> plain-English problems
  structured_call  constrained task -> parse -> check shape -> on failure ONE
                   repair round (the model is told exactly what was wrong and
                   what shape is wanted) -> otherwise fail closed with a reason
  double_check     a DIFFERENT model reviews a notes-grounded answer and
                   says whether the notes support it. Advisory only.
  fallback_answer  when no model can answer chat, a deterministic reply built
                   from the notes retrieval already found

It never acts: the golden rule stands (models propose or talk; Jarvis's own
code checks and does). Standard library only; call_brain is passed in, exactly
as sorting/organise/actions/interpretation already receive it.
"""

import json
import re

MAX_REPAIRS = 1                       # one repair round, not a retry storm
_SMART = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'"})
_FENCE_RE = re.compile(r"```(?:json|JSON)?")
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


def _balanced_spans(text, opener):
    """Yield (start, end) of each balanced {...} / [...] span, string-aware."""
    closer = "}" if opener == "{" else "]"
    for m in re.finditer(re.escape(opener), text):
        depth, in_str, esc = 0, False, False
        for i in range(m.start(), len(text)):
            c = text[i]
            if in_str:
                if esc:
                    esc = False
                elif c == "\\":
                    esc = True
                elif c == '"':
                    in_str = False
                continue
            if c == '"':
                in_str = True
            elif c == opener:
                depth += 1
            elif c == closer:
                depth -= 1
                if depth == 0:
                    yield m.start(), i + 1
                    break


def extract_json(text, want=dict):
    """The first parseable JSON value of type `want` (dict or list) in a
    model's reply. Raises ValueError with a plain reason if there's none."""
    if not text or not str(text).strip():
        raise ValueError("empty reply")
    cleaned = _FENCE_RE.sub("", str(text)).translate(_SMART)
    opener = "{" if want is dict else "["
    saw_candidate = False
    for start, end in _balanced_spans(cleaned, opener):
        saw_candidate = True
        chunk = cleaned[start:end]
        for attempt in (chunk, _TRAILING_COMMA_RE.sub(r"\1", chunk)):
            try:
                data = json.loads(attempt)
            except ValueError:
                continue
            if isinstance(data, want):
                return data
    raise ValueError("the JSON in the reply was malformed" if saw_candidate else "no JSON in the reply")


def check_shape(data, schema):
    """schema: {key: spec | (spec, required=True/False)}. spec is a type, a
    tuple of types, or a list/set of allowed values. -> [problem strings]."""
    problems = []
    if not isinstance(data, dict):
        return ["the reply is not a JSON object"]
    for key, spec in schema.items():
        required = True
        if isinstance(spec, tuple) and len(spec) == 2 and isinstance(spec[1], bool):
            spec, required = spec
        if key not in data or data[key] is None:
            if required:
                problems.append(f'missing "{key}"')
            continue
        v = data[key]
        if isinstance(spec, (list, set, frozenset)):
            if v not in spec:
                problems.append(f'"{key}" must be one of {sorted(map(str, spec))}')
        elif isinstance(v, bool) and spec in (int, float, (int, float)):
            problems.append(f'"{key}" has the wrong type')
        elif not isinstance(v, spec):
            problems.append(f'"{key}" has the wrong type')
    return problems


def _shape_text(schema):
    parts = []
    for key, spec in schema.items():
        required = True
        if isinstance(spec, tuple) and len(spec) == 2 and isinstance(spec[1], bool):
            spec, required = spec
        if isinstance(spec, (list, set, frozenset)):
            t = " | ".join(sorted(map(str, spec)))
        else:
            ts = spec if isinstance(spec, tuple) else (spec,)
            t = "/".join({str: "string", int: "number", float: "number", list: "list", dict: "object",
                          bool: "true/false"}.get(x, "value") for x in ts)
        parts.append(f'"{key}": <{t}>' + ("" if required else " (optional)"))
    return "{" + ", ".join(parts) + "}"


def structured_call(call_brain, config, messages, schema=None, want=dict, validator=None, repairs=MAX_REPAIRS):
    """One constrained task, parsed and checked, with one repair round.

    validator(data) -> [problems] for checks beyond the shape (optional).
    Returns {"ok", "data", "model", "attempts", "repaired", "problems"}.
    RuntimeError from call_brain (no model could answer) is NOT caught: the
    callers already report that in their own words."""
    msgs = list(messages)
    problems, model, reply = [], None, ""
    for attempt in range(1, repairs + 2):
        reply, model, _note = call_brain(config, msgs)
        try:
            data = extract_json(reply, want)
            problems = [] if want is list else check_shape(data, schema or {})
            if not problems and validator:
                problems = list(validator(data) or [])
        except ValueError as e:
            data, problems = None, [str(e)]
        if not problems:
            return {"ok": True, "data": data, "model": model, "attempts": attempt,
                    "repaired": attempt > 1, "problems": []}
        if attempt > repairs:
            break
        msgs = list(messages) + [
            {"role": "assistant", "content": (reply or "")[:2000]},
            {"role": "user", "content": (
                "That reply couldn't be used: " + "; ".join(problems[:4]) + ". Reply again with ONLY a JSON "
                + ("array" if want is list else "object") + " -- no commentary, no code fences"
                + (f" -- shaped like {_shape_text(schema)}." if schema else "."))}]
    return {"ok": False, "data": None, "model": model, "attempts": repairs + 1, "repaired": repairs > 0,
            "problems": problems}


# ---- A second model double-checks the first -------------------------------------------

VERIFY_PROMPT = (
    "You are a fact-checker for a personal-notes assistant. You get the user's QUESTION, the NOTES the "
    "assistant was allowed to use, and its ANSWER. Judge ONLY whether the notes support the answer. "
    "Reply with ONLY this JSON: {\"supported\": true/false, \"issue\": \"one short sentence, or empty\"}. "
    "supported=false only if the answer states something the notes contradict or do not contain, or names a "
    "note/person/date that isn't there. Small talk, opinions and 'the notes don't say' answers are supported.")
VERIFY_SCHEMA = {"supported": bool, "issue": (str, False)}


def double_check(call_brain, config, question, answer, notes_block):
    """-> {"checked": bool, "supported": bool|None, "issue": str, "model": str|None}.
    Never raises; an unusable verdict means "not checked", never "wrong"."""
    msgs = [{"role": "system", "content": VERIFY_PROMPT},
            {"role": "user", "content": f"QUESTION:\n{question[:800]}\n\nNOTES:\n{(notes_block or '(none)')[:6000]}"
                                        f"\n\nANSWER:\n{answer[:1500]}"}]
    try:
        r = structured_call(call_brain, config, msgs, VERIFY_SCHEMA, repairs=0)
    except Exception:
        return {"checked": False, "supported": None, "issue": "", "model": None}
    if not r["ok"]:
        return {"checked": False, "supported": None, "issue": "", "model": r.get("model")}
    d = r["data"]
    return {"checked": True, "supported": bool(d["supported"]),
            "issue": str(d.get("issue") or "")[:200], "model": r["model"]}


# ---- chat that degrades instead of failing ---------------------------------------------------

def fallback_answer(notes):
    """A deterministic reply from the notes retrieval found, for when no model
    could answer. notes: dicts with label/excerpt/current. Never invents."""
    live = [n for n in notes if n.get("label")][:3]
    if not live:
        return ("I couldn't reach any of my thinking models just now, sir, and nothing in your notes matches "
                "that closely enough to answer without them. Do try again in a moment.")
    lines = []
    for n in live:
        tag = "" if n.get("current") is not False else " (no longer current)"
        ex = " ".join(str(n.get("excerpt", "")).split())
        ex = ex[:140].rstrip() + "..." if len(ex) > 140 else ex
        lines.append(f"'{n['label']}'{tag}" + (f": {ex}" if ex else ""))
    return ("My thinking models aren't answering just now, sir, but these notes look relevant -- "
            + "; ".join(lines) + ".")
