"""
apps/search.py -- 5.6.1: one search across the chosen accounts.

  1. validates the request (query, limit, dates) before anything is read;
  2. asks apps/router.py which accounts to search (deterministic, explained);
  3. runs connections.search_with_results() for each -- the one gate, so
     every account/capability/credential check and the per-account activity
     entry happen there -- in parallel, bounded, with an overall deadline;
  4. reports each account's outcome separately: results, empty, or failed
     with its typed reason (not signed in, sign-in expired, access revoked,
     rate-limited, unreachable, timed out, can't search, unavailable ...).
     One failing account never hides the others' results, and a failure is
     never reported as "nothing found";
  5. merges: drops exact repeats of the same SourceRef identity (provider +
     account + external id) and nothing else. The same email in two of the
     user's accounts stays two results; when the provider gives a grouping
     key (e.g. an RFC Message-ID) they are linked as "also in", both kept and
     both openable. Newest first, at most `limit` overall;
  6. never widens on its own: if a default or purpose-matched search finds
     nothing, the reply carries a `widen_offer` naming the other accounts --
     searching them takes a new request that names them (or scope "all").

Results are shown to the user. They reach a model only through
apps/privacy.py (for_model below), which this module never bypasses.

Standard library only.
"""

import concurrent.futures
import datetime
from dataclasses import dataclass, field

import activity
from apps import accounts, connections, contract, privacy, registry, router
from apps.contract import Capability

DEFAULT_LIMIT = 10
MAX_LIMIT = connections.MAX_LIMIT
MAX_WORKERS = 4
DEADLINE = 20.0                          # seconds for the whole fan-out
PARTICIPANTS_MAX = 10

# status of a whole search
RESULTS, NO_RESULTS, PARTIAL, FAILED = "results", "no_results", "partial", "failed"
NOTHING_TO_SEARCH, NO_SOURCES, INVALID = "nothing_to_search", "no_sources", "invalid"
OK_STATUSES = (RESULTS, NO_RESULTS, PARTIAL)


class TimedOut(contract.ConnectorError):
    """The account didn't answer in time."""
    status, kind, retryable = contract.Status.UNREACHABLE, "timeout", True


@dataclass
class AccountOutcome:
    account_id: str
    label: str
    provider: str
    why: str
    outcome: str = "failed"              # "ok" (results) | "empty" | "failed"
    count: int = 0
    error: dict = None

    def to_dict(self):
        d = {"account_id": self.account_id, "label": self.label, "provider": self.provider, "why": self.why,
             "outcome": self.outcome, "count": self.count}
        if self.error:
            d["error"] = self.error
        return d


@dataclass
class SearchOutcome:
    query: str
    status: str
    decision: object = None              # router.Decision
    accounts: list = field(default_factory=list)      # AccountOutcome
    results: list = field(default_factory=list)       # contract.Result, newest first
    links: dict = field(default_factory=dict)         # ref key -> (group id, [other Results])
    widen_offer: dict = None
    error: dict = None
    truncated: int = 0
    duplicates_removed: int = 0

    @property
    def ok(self):
        return self.status in OK_STATUSES

    def summary(self):
        """One plain sentence for the user (and the skill's `spoken`)."""
        if self.status == NO_SOURCES:
            return "No connected sources can be searched yet."
        if self.status == INVALID:
            return f"I couldn't run that search: {self.error['message']}"
        if self.status == NOTHING_TO_SEARCH:
            s = "There's no account to search by default."
            if self.widen_offer:
                s += f" Search {_names(self.widen_offer['accounts'])} instead?"
            return s
        if self.status == FAILED and not self.accounts:
            return f"I couldn't search: {self.error['message']}" if self.error else "I couldn't search."
        good = [a for a in self.accounts if a.outcome != "failed"]
        bad = [a for a in self.accounts if a.outcome == "failed"]
        parts = []
        if good:
            n = len(self.results)
            parts.append(f"Searched {_names(good)}: {n} result{'s' if n != 1 else ''}"
                         + (" (nothing matched)" if n == 0 else "") + ".")
        for a in bad:
            parts.append(f"Couldn't search {a.label} ({_why_failed(a.error)}).")
        if self.widen_offer:
            parts.append(f"Search your other accounts ({_names(self.widen_offer['accounts'])}) too?")
        return " ".join(parts)

    def to_dict(self):
        out = {"ok": self.ok, "status": self.status, "spoken": self.summary(),
               "routing": self.decision.to_dict() if self.decision else None,
               "accounts": [a.to_dict() for a in self.accounts],
               "results": [_result_dict(r, self.links.get(r.ref.key())) for r in self.results],
               "counts": {"results": len(self.results),
                          "accounts_selected": len(self.accounts),
                          "accounts_ok": sum(1 for a in self.accounts if a.outcome != "failed"),
                          "accounts_failed": sum(1 for a in self.accounts if a.outcome == "failed"),
                          "truncated": self.truncated, "duplicates_removed": self.duplicates_removed},
               "partial": self.status == PARTIAL}
        if self.widen_offer:
            out["widen_offer"] = self.widen_offer
        if self.error:
            out["error"] = self.error
        return out


def _names(items):
    labels = [x.label if isinstance(x, AccountOutcome) else x.get("label") for x in items]
    labels = [str(x) for x in labels]
    return labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " and " + labels[-1]


def _why_failed(err):
    if not err:
        return "unknown reason"
    kind = err.get("kind")
    if kind == "timeout":
        return "it didn't answer in time"
    if kind == "unsupported":
        return "it can't search"
    try:
        return contract.PLAIN[contract.Status(err.get("status"))]
    except ValueError:
        return "it failed"


def _result_dict(r, link):
    d = r.to_dict()
    d["participants"] = d["participants"][:PARTICIPANTS_MAX]
    if link:
        gid, others = link
        d["group"] = gid
        d["also_in"] = [{"account_id": o.ref.account_id, "label": o.account_label, "ref": o.ref.to_dict()}
                        for o in others]
    return d


def _ts_key(r):
    if not r.timestamp:
        return (0, datetime.datetime.min.replace(tzinfo=datetime.timezone.utc))
    try:
        t = datetime.datetime.fromisoformat(r.timestamp.replace("Z", "+00:00"))
    except ValueError:
        return (0, datetime.datetime.min.replace(tzinfo=datetime.timezone.utc))
    if t.tzinfo is None:
        t = t.replace(tzinfo=datetime.timezone.utc)
    return (1, t)


def _invalid(query, err, decision=None):
    return SearchOutcome(query, INVALID, decision=decision, error=err.to_dict())


def run(query, *, accounts_named=None, group=None, scope=None, provider=None, limit=DEFAULT_LIMIT,
        since=None, until=None, notes_dir=None, tokens_path=None, max_workers=MAX_WORKERS, deadline=DEADLINE,
        origin="user"):
    """One coordinated read-only search. Never raises for an expected problem;
    returns a SearchOutcome whose `status` says what happened."""
    try:
        args = connections._validate_args(Capability.SEARCH, {"query": query, "limit": limit,
                                                              "since": since, "until": until})
    except contract.ConnectorError as e:
        return _invalid(query if isinstance(query, str) else "", e)
    query = args["query"]

    if not registry.providers_with(Capability.SEARCH):
        return SearchOutcome(query, NO_SOURCES, error={"kind": "no_sources", "status": "unavailable",
                             "message": "no app that can search is installed in this Jarvis yet",
                             "retryable": False})
    if provider is not None and registry.get(provider) is None and not accounts_named:
        return _invalid(query, contract.ProviderUnavailable(f"no connector for {str(provider)[:40]!r} is installed"))

    try:
        decision = router.route(query, accounts_named=accounts_named, group=group, scope=scope,
                                provider=provider, notes_dir=notes_dir)
    except router.RoutingError as e:
        return _invalid(query, e)
    except accounts.AccountStoreError as e:
        return SearchOutcome(query, FAILED, error={"kind": "accounts_unreadable", "status": "error",
                                                   "message": str(e), "retryable": False})

    widen = None
    if decision.rule in (router.RULE_DEFAULT, router.RULE_PURPOSE) and decision.others:
        widen = {"accounts": [{"account_id": a["id"], "label": a.get("label"), "provider": a.get("provider")}
                              for a in decision.others],
                 "how": "search again naming these accounts (or with scope 'all'); nothing is searched until you do",
                 "request": {"accounts": [a["id"] for a in decision.others]}}

    if not decision.selected:
        out = SearchOutcome(query, NOTHING_TO_SEARCH, decision=decision, widen_offer=widen)
        _log(out, notes_dir, origin)
        return out

    outcomes = {a["id"]: AccountOutcome(a["id"], a.get("label"), a.get("provider"), decision.why.get(a["id"], ""))
                for a in decision.selected}
    raw = {}

    def one(aid):
        return connections.search_with_results(aid, notes_dir=notes_dir, tokens_path=tokens_path, query=query,
                                               limit=args["limit"], since=args["since"], until=args["until"])

    pool = concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(max_workers, len(decision.selected))))
    try:
        futs = {pool.submit(one, aid): aid for aid in decision.ids()}
        done, _ = concurrent.futures.wait(futs, timeout=deadline)
        for fut, aid in futs.items():
            o = outcomes[aid]
            if fut not in done:
                fut.cancel()
                o.error = TimedOut(f"'{o.label}' didn't answer within {deadline:g} seconds").to_dict()
                continue
            try:
                env, objs = fut.result()
            except Exception as e:                                # noqa: BLE001 -- the gate itself failed
                env, objs = {"ok": False, "error": contract.ContractViolation(
                    f"the search failed unexpectedly ({type(e).__name__})").to_dict()}, []
            if env.get("ok"):
                raw[aid] = list(objs)
                o.count = len(objs)
                o.outcome = "ok" if o.count else "empty"
            else:
                o.error = env.get("error") or {"kind": "error", "status": "error", "message": "failed",
                                               "retryable": False}
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    # merge: exact SourceRef repeats only
    seen, merged, dups = set(), [], 0
    for aid in decision.ids():
        for r in raw.get(aid, []):
            if r.ref.key() in seen:
                dups += 1
                continue
            seen.add(r.ref.key())
            merged.append(r)
    merged.sort(key=_ts_key, reverse=True)
    truncated = max(0, len(merged) - args["limit"])
    merged = merged[:args["limit"]]

    # link (never merge) the same item seen in more than one place
    by_key, links = {}, {}
    for r in merged:
        if r.group_key:
            by_key.setdefault((r.ref.provider, r.group_key), []).append(r)
    n = 0
    for members in by_key.values():
        if len(members) > 1:
            n += 1
            for r in members:
                links[r.ref.key()] = (f"g{n}", [m for m in members if m is not r])

    ok_n = sum(1 for o in outcomes.values() if o.outcome != "failed")
    bad_n = len(outcomes) - ok_n
    status = FAILED if ok_n == 0 else PARTIAL if bad_n else RESULTS if merged else NO_RESULTS
    out = SearchOutcome(query, status, decision=decision, accounts=[outcomes[a] for a in decision.ids()],
                        results=merged, links=links, widen_offer=widen if not merged else None,
                        truncated=truncated, duplicates_removed=dups)
    _log(out, notes_dir, origin)
    return out


def _log(out, notes_dir, origin):
    """Counts and the routing rule only -- never the query or any result."""
    try:
        activity.log("app_search", notes_dir=notes_dir, origin=origin,
                     rule=out.decision.rule if out.decision else None, status=out.status,
                     accounts=len(out.accounts), failed=sum(1 for a in out.accounts if a.outcome == "failed"),
                     results=len(out.results), widen_offered=bool(out.widen_offer))
    except Exception:                                             # noqa: BLE001
        pass


def search(query, **kw):
    """run() as a plain dict (for the route and the skill)."""
    return run(query, **kw).to_dict()


def search_sources(query, accounts=None, group=None, scope=None, provider=None, limit=DEFAULT_LIMIT,
                   since=None, until=None, notes_dir=None, tokens_path=None):
    """The search_sources skill: read-only, results for the user to see.
    Nothing here goes to a model."""
    return search(query, accounts_named=accounts, group=group, scope=scope, provider=provider, limit=limit,
                  since=since, until=until, notes_dir=notes_dir, tokens_path=tokens_path, origin="jarvis")


def for_model(outcome, policy=None, notes_dir=None):
    """The only way a search's results may be prepared for a model: through
    the privacy gate (see apps/privacy.py)."""
    if not isinstance(outcome, SearchOutcome):
        raise privacy.PrivacyGateError("for_model needs the outcome of search.run()")
    return privacy.for_model(outcome.results, policy, notes_dir=notes_dir, query=outcome.query)
