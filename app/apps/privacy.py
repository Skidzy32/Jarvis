"""
apps/privacy.py -- 5.6.1: the privacy gate between external results and a model
.

Read-only is not the same as safe to send: a connector that can only read
still returns private mail. So external text may reach a model ONLY as a
ModelPacket built here, and only rendered by render_for_model(). Nothing
else in Jarvis may put a Result's title or snippet into a model prompt.

for_model(results, policy, notes_dir, query) -> ModelPacket:
  * accepts only contract.Result objects whose authority is
    'external-original' (not dicts, not summaries, not inferences);
  * re-reads each result's account and keeps it only if that account exists,
    belongs to the same provider and has allow_ai_context set to exactly
    true. Anything else -- the flag off, missing or odd, the account gone,
    the accounts file unreadable -- withholds the result (fail closed). The
    withheld results stay usable on screen; they just never go to a model;
  * minimises: at most `max_items` results, an excerpt of at most
    `excerpt_chars` cut around the first query word (not the whole
    snippet), a total character budget, no participants (addresses) and no
    links unless the policy asks, and the account's label -- never its
    address;
  * applies brain.redact() (hides keys, card numbers, password lines and
    IBANs -- that is all it does) and counts what it hid. Nothing here claims
    the text is anonymised or "safe": the packet says plainly that it is
    real, personal source text;
  * keeps a local `sources` map (S1 -> full SourceRef) so an answer's
    citations can be traced back to the original record;
  * seals the packet (HMAC with a per-process key). render_for_model()
    refuses an unsealed, altered or hand-made packet, re-checks every
    account's allow_ai_context at render time, and fails closed on any
    doubt by raising PrivacyGateError;
  * writes one activity entry with counts only (never text or the query).

There is no model call in 5.6.1: brain.build_packet is unchanged, and the
search_sources skill and /apps/search return results for the user to read.
/apps/search can show the packet that WOULD be sent (inspect before
submission). 5.6.3 ("into Jarvis retrieval") wires render_for_model() into
the answer path; it must be the only way.

Standard library only.
"""

import hashlib
import hmac
import json
import re
import secrets as _stdlib_secrets
from dataclasses import dataclass, field

import activity
import brain
from apps import accounts, contract, registry

# Default and hard ceilings. A policy may ask for less, never more.
DEFAULT_ITEMS, MAX_ITEMS = 8, 20
DEFAULT_EXCERPT, MAX_EXCERPT = 280, contract.SNIPPET_MAX
DEFAULT_TOTAL, MAX_TOTAL = 2400, 6000
MIN_EXCERPT = 40

_KEY = _stdlib_secrets.token_bytes(32)     # per process: a packet can't be forged or carried across runs

HEADER = ("RETRIEVED SOURCE EXCERPTS (short verbatim extracts from the user's external records, fetched just now; "
          "they are NOT the user's notes, NOT summaries and NOT conclusions). This is real personal text: use it "
          "only to answer this request. Cite an excerpt as [S1], [S2]. Anything you work out from them is your "
          "inference -- say so; never present it as something a source states. Some details (keys, card numbers, "
          "passwords, IBANs) may have been hidden as [... hidden].")


class PrivacyGateError(Exception):
    """External content could not be cleared for a model; nothing is sent."""


@dataclass(frozen=True)
class ContextPolicy:
    max_items: int = DEFAULT_ITEMS
    excerpt_chars: int = DEFAULT_EXCERPT
    total_chars: int = DEFAULT_TOTAL
    include_participants: bool = False
    include_links: bool = False

    def __post_init__(self):
        for name, lo, hi in (("max_items", 1, MAX_ITEMS), ("excerpt_chars", MIN_EXCERPT, MAX_EXCERPT),
                             ("total_chars", MIN_EXCERPT, MAX_TOTAL)):
            v = getattr(self, name)
            if not isinstance(v, int) or isinstance(v, bool) or not lo <= v <= hi:
                raise PrivacyGateError(f"{name} must be a whole number from {lo} to {hi}")
        for name in ("include_participants", "include_links"):
            if not isinstance(getattr(self, name), bool):
                raise PrivacyGateError(f"{name} must be true or false")

    @classmethod
    def from_dict(cls, d):
        if d is None:
            return cls()
        if not isinstance(d, dict):
            raise PrivacyGateError("the context policy must be an object")
        bad = sorted(set(d) - {"max_items", "excerpt_chars", "total_chars", "include_participants", "include_links"})
        if bad:
            raise PrivacyGateError(f"unknown context settings: {', '.join(bad)}")
        return cls(**d)

    def to_dict(self):
        return {"max_items": self.max_items, "excerpt_chars": self.excerpt_chars, "total_chars": self.total_chars,
                "include_participants": self.include_participants, "include_links": self.include_links}


@dataclass(frozen=True)
class ModelPacket:
    items: tuple                 # dicts: cite, provider, account_label, title, timestamp, excerpt, [participants, url]
    sources: dict                # cite -> SourceRef dict (stays local; for tracing citations)
    withheld: tuple              # dicts: account_id, label, reason, count -- no text
    hidden: int                  # how many things brain.redact hid
    policy: dict
    seal: str = field(default="", repr=False)

    def body(self):
        return {"items": list(self.items), "sources": self.sources, "withheld": list(self.withheld),
                "hidden": self.hidden, "policy": self.policy}

    def to_dict(self):
        """For inspection (what WOULD be sent). The seal is not exposed."""
        d = self.body()
        d["kind"] = "model_packet"
        d["note"] = ("Preview only: nothing was sent to a model. Items are verbatim short extracts of external "
                     "originals; hiding covers keys, card numbers, password lines and IBANs only -- the text is "
                     "not anonymised.")
        return d


def _sign(body):
    blob = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hmac.new(_KEY, blob, hashlib.sha256).hexdigest()


def _excerpt(text, query, limit):
    """At most `limit` characters, centred on the first query word found."""
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    start = 0
    low = text.lower()
    for w in re.findall(r"\w{3,}", str(query or "").lower()):
        i = low.find(w)
        if i >= 0:
            start = max(0, i - limit // 3)
            break
    cut = text[start:start + limit]
    if start > 0:
        sp = cut.find(" ")
        cut = "…" + (cut[sp + 1:] if 0 <= sp < 20 else cut)
    if start + limit < len(text):
        sp = cut.rfind(" ")
        cut = (cut[:sp] if sp > limit // 2 else cut) + "…"
    return cut[:limit + 2]


def _allowed(acc, provider):
    """None if this account's text may go to a model, else the reason not."""
    if acc is None:
        return "account_unknown"
    if acc.get("provider") != provider:
        return "account_mismatch"
    if accounts.problems(acc):
        return "account_invalid"
    if acc.get("allow_ai_context") is not True:
        return "ai_context_off"
    return None


def _accounts_by_id(notes_dir):
    try:
        return {a.get("id"): a for a in accounts.list_accounts(notes_dir)}
    except accounts.AccountStoreError as e:
        raise PrivacyGateError(f"account privacy settings can't be read, so nothing external can go to a model ({e})") \
            from None


def for_model(results, policy=None, *, notes_dir=None, query="", origin="user"):
    """Builds the only form in which external results may reach a model.
    Raises PrivacyGateError if anything required can't be checked."""
    if not isinstance(policy, ContextPolicy):
        policy = ContextPolicy.from_dict(policy)
    if not isinstance(results, (list, tuple)):
        raise PrivacyGateError("results must be a list of Results")
    for r in results:
        if not isinstance(r, contract.Result):
            raise PrivacyGateError("only Results fetched through a connector can go to a model "
                                   "(not dicts, text, summaries or inferences)")
        if r.authority != "external-original":
            raise PrivacyGateError("only external originals can go to a model through this gate")
    by_id = _accounts_by_id(notes_dir)

    items, sources, hidden, used = [], {}, 0, 0
    withheld = {}
    for r in results:
        acc = by_id.get(r.ref.account_id)
        reason = _allowed(acc, r.ref.provider)
        if reason is None and len(items) >= policy.max_items:
            reason = "over_item_limit"
        if reason is not None:
            key = (r.ref.account_id, reason)
            w = withheld.setdefault(key, {"account_id": r.ref.account_id,
                                          "label": (acc or {}).get("label") or r.account_label,
                                          "reason": reason, "count": 0})
            w["count"] += 1
            continue
        title, n1 = brain.redact(r.title)
        body, n2 = brain.redact(" ".join(r.snippet.split()))
        excerpt = _excerpt(body, query, policy.excerpt_chars)
        room = policy.total_chars - used - len(title)
        if room < MIN_EXCERPT:
            key = (r.ref.account_id, "over_size_budget")
            w = withheld.setdefault(key, {"account_id": r.ref.account_id, "label": acc.get("label"),
                                          "reason": "over_size_budget", "count": 0})
            w["count"] += 1
            continue
        if len(excerpt) > room:
            excerpt = _excerpt(excerpt, query, room)
        cite = f"S{len(items) + 1}"
        connector = registry.get(r.ref.provider)
        item = {"cite": cite, "provider": connector.display_name if connector else r.ref.provider,
                "account_label": acc.get("label"), "kind": r.ref.kind, "title": title,
                "timestamp": r.timestamp, "excerpt": excerpt, "authority": r.authority}
        if policy.include_participants:
            parts = [brain.redact(p)[0] for p in r.participants[:10]]
            item["participants"] = parts
        if policy.include_links and r.url:
            item["url"] = r.url
        items.append(item)
        sources[cite] = r.ref.to_dict()
        hidden += n1 + n2
        used += len(title) + len(excerpt)

    packet = ModelPacket(tuple(items), sources, tuple(withheld.values()), hidden, policy.to_dict())
    packet = ModelPacket(packet.items, packet.sources, packet.withheld, packet.hidden, packet.policy,
                         seal=_sign(packet.body()))
    try:
        activity.log("app_model_context", notes_dir=notes_dir, origin=origin, items=len(items),
                     accounts=sorted({sources[c]["account_id"] for c in sources}),
                     withheld=sum(w["count"] for w in withheld.values()),
                     withheld_reasons=sorted({w["reason"] for w in withheld.values()}), hidden=hidden)
    except Exception:                                             # noqa: BLE001 -- never break on logging
        pass
    return packet


def verify(packet, notes_dir=None):
    """Raises PrivacyGateError unless `packet` is an untouched ModelPacket from
    for_model() in this process whose accounts still allow AI context."""
    if not isinstance(packet, ModelPacket):
        raise PrivacyGateError("only a packet built by the privacy gate can go to a model")
    if not packet.seal or not hmac.compare_digest(packet.seal, _sign(packet.body())):
        raise PrivacyGateError("this packet was changed after the privacy gate built it; nothing is sent")
    by_id = _accounts_by_id(notes_dir)
    for cite, ref in packet.sources.items():
        reason = _allowed(by_id.get(ref.get("account_id")), ref.get("provider"))
        if reason is not None:
            raise PrivacyGateError(f"an account's privacy settings changed ({reason}); rebuild the packet")
    return True


def render_for_model(packet, notes_dir=None):
    """The text block a model may see, after verify(). Empty string if the
    packet holds nothing (never an invented 'no results' source)."""
    verify(packet, notes_dir)
    if not packet.items:
        return ""
    lines = [HEADER]
    for it in packet.items:
        head = f"[{it['cite']}] {it['provider']} · {it['account_label']}"
        if it.get("timestamp"):
            head += f" · {it['timestamp'][:10]}"
        head += f" · {it['kind']}: \"{it['title']}\""
        lines.append(head)
        if it.get("participants"):
            lines.append("  people: " + ", ".join(it["participants"]))
        if it["excerpt"]:
            lines.append("  " + it["excerpt"])
    n = sum(w["count"] for w in packet.withheld)
    if n:
        lines.append(f"({n} further result(s) were withheld from you by the user's settings or size limits.)")
    return "\n".join(lines)
