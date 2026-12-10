"""
apps/router.py -- 5.6.1: which accounts a search goes to.

Deterministic and explainable: no model decides. First matching rule wins:

  1. explicit  -- the request names accounts (id or label) and/or a group
                  -> exactly those. A name that matches nothing, or matches
                  accounts at two providers without saying which, is refused
                  rather than guessed. The built-in group 'all' counts as
                  rule 4.
  2. purpose   -- words in the query match an account's purposes or label
                  ("invoice" <-> purpose "invoices") -> only the matching
                  account(s), and the decision says which word matched.
  3. default   -- each provider's main account plus any account with
                  include_in_default_search.
  4. all       -- scope="all" (or group 'all'): every account.

Silent widening is never done here or in search.py: when a narrow search
(default or purpose) finds nothing, the caller gets a `widen_offer` listing
the other accounts. Searching them needs a new request naming them (or
scope="all") -- that request is the user's one-off authorisation.

Only accounts whose provider is installed and can search are candidates for
rules 2-4. Explicitly named accounts are always attempted, so the user hears
the real reason one can't be searched (not signed in, unavailable, ...).

Standard library only.
"""

import re
from dataclasses import dataclass, field

from apps import accounts, contract, registry
from apps.contract import Capability

MAX_ACCOUNTS = 20                       # a fan-out bigger than this is refused, never truncated
SCOPES = (None, "default", "all")
RULE_EXPLICIT, RULE_PURPOSE, RULE_DEFAULT, RULE_ALL = "explicit", "purpose", "default", "all"


class RoutingError(contract.InvalidRequest):
    """The request's choice of accounts can't be followed as given."""
    kind = "routing"


@dataclass
class Decision:
    rule: str
    selected: list                       # account dicts, in a stable order
    why: dict                            # account id -> plain reason it was chosen
    others: list = field(default_factory=list)   # searchable accounts NOT chosen (for a widen offer)
    provider: str = None

    def ids(self):
        return [a["id"] for a in self.selected]

    def explain(self):
        """A plain sentence on what was chosen and why."""
        if not self.selected:
            return "No account matched, so nothing was searched."
        names = ", ".join(_name(a) for a in self.selected)
        lead = {RULE_EXPLICIT: "Searching the account(s) you named",
                RULE_PURPOSE: "Searching the account(s) whose purpose matches your words",
                RULE_DEFAULT: "Searching your default account(s)",
                RULE_ALL: "Searching all your accounts, as asked"}[self.rule]
        return f"{lead}: {names}."

    def to_dict(self):
        return {"rule": self.rule, "provider": self.provider, "explanation": self.explain(),
                "selected": [{"account_id": a["id"], "label": a.get("label"), "provider": a.get("provider"),
                              "why": self.why.get(a["id"], "")} for a in self.selected],
                "not_selected": len(self.others)}


def _name(acc):
    return f"{acc.get('label')}"


def _norm_words(text):
    """Lowercase word tokens with a light plural fold (invoices -> invoice)."""
    out = []
    for w in re.findall(r"[a-z0-9]+", str(text).lower()):
        out.append(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w)
    return out


def _searchable(acc):
    c = registry.get(acc.get("provider"))
    return c is not None and Capability.SEARCH in c.capabilities


def _ordered(accs):
    """Stable order: by provider, main first, then when added."""
    return sorted(accs, key=lambda a: (str(a.get("provider")), a.get("role") != accounts.ROLE_MAIN,
                                       str(a.get("added") or ""), str(a.get("id"))))


def _resolve_names(names, pool):
    out, why = [], {}
    if isinstance(names, str):
        names = [names]
    if not isinstance(names, (list, tuple)):
        raise RoutingError("accounts must be a list of account ids or labels")
    for raw in names:
        if not isinstance(raw, str) or not raw.strip():
            raise RoutingError("each account must be named by its id or label")
        name = " ".join(raw.split())
        hits = [a for a in pool if a.get("id") == name] or \
               [a for a in pool if str(a.get("label", "")).lower() == name.lower()]
        if not hits:
            raise RoutingError(f"there's no account called '{name[:60]}'")
        if len(hits) > 1:
            provs = ", ".join(sorted({str(a.get("provider")) for a in hits}))
            raise RoutingError(f"'{name[:60]}' matches accounts at more than one provider ({provs}); "
                               f"say which provider, or use the account id")
        a = hits[0]
        if a["id"] not in why:
            out.append(a)
            why[a["id"]] = "you named it"
    return out, why


def route(query="", *, accounts_named=None, group=None, scope=None, provider=None, notes_dir=None):
    """Chooses the accounts for one search. Returns a Decision, or raises
    RoutingError (bad/ambiguous request) or accounts.AccountStoreError (the
    accounts file can't be read -- nothing is searched then)."""
    if scope not in SCOPES:
        raise RoutingError("scope must be 'default' or 'all'")
    if provider is not None and (not isinstance(provider, str) or not provider.strip()):
        raise RoutingError("provider must be a provider id")
    if group is not None and (not isinstance(group, str) or not group.strip()):
        raise RoutingError("group must be a group name")
    explicit = bool(accounts_named) or group is not None
    if explicit and scope == "all":
        raise RoutingError("name accounts or a group, or ask for all accounts -- not both")

    pool = [a for a in accounts.list_accounts(notes_dir) if provider is None or a.get("provider") == provider]
    searchable = _ordered([a for a in pool if _searchable(a)])

    def done(rule, chosen, why):
        chosen = _ordered(chosen)
        if len(chosen) > MAX_ACCOUNTS:
            raise RoutingError(f"that would search {len(chosen)} accounts at once; at most {MAX_ACCOUNTS} "
                               f"-- name the accounts or a group instead")
        ids = {a["id"] for a in chosen}
        return Decision(rule, chosen, why, [a for a in searchable if a["id"] not in ids], provider)

    g = " ".join(group.split()).lower() if group is not None else None
    if scope == "all" or (g == accounts.ALL_GROUP and not accounts_named):
        return done(RULE_ALL, searchable, {a["id"]: "you asked for all accounts" for a in searchable})

    if explicit:
        chosen, why = _resolve_names(accounts_named, pool) if accounts_named else ([], {})
        if g is not None:
            members = pool if g == accounts.ALL_GROUP else [a for a in pool if g in (a.get("groups") or [])]
            if not members:
                raise RoutingError(f"there's no group called '{g[:40]}', or it has no accounts")
            for a in members:
                if a["id"] not in why:
                    chosen.append(a)
                    why[a["id"]] = f"in your '{g}' group"
        return done(RULE_EXPLICIT, chosen, why)

    if scope is None:
        qwords = set(_norm_words(query))
        chosen, why = [], {}
        for a in searchable:
            for term in list(a.get("purposes") or []) + [a.get("label") or ""]:
                tw = _norm_words(term)
                if tw and all(w in qwords for w in tw):
                    kind = "purpose" if term != a.get("label") else "label"
                    chosen.append(a)
                    why[a["id"]] = f"your words match its {kind} '{term}'"
                    break
        if chosen:
            return done(RULE_PURPOSE, chosen, why)

    chosen = [a for a in searchable if a.get("role") == accounts.ROLE_MAIN or a.get("include_in_default_search") is True]
    return done(RULE_DEFAULT, chosen, {a["id"]: ("your main account" if a.get("role") == accounts.ROLE_MAIN
                                                 else "searched by default (your setting)") for a in chosen})
