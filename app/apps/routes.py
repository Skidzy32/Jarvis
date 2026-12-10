"""
apps/routes.py -- 5.6.0: the /apps/* JSON routes.

server.py hands every /apps/ request here (GET and POST; POSTs have already
passed its same-origin check), so the integration routes don't grow
server.py. Each handler returns (http_status, payload); expected failures are
200 with {"ok": false, "error": ...}, the same convention the rest of
Jarvis's routes use.

GET  /apps/providers                 registered providers and what they can do
GET  /apps/accounts                  every account (no secrets), groups, providers
POST /apps/accounts/add              {provider, label, purposes?, groups?, include_in_default_search?, allow_ai_context?}
POST /apps/accounts/update           {account_id, label?, purposes?, groups?, include_in_default_search?, allow_ai_context?}
POST /apps/accounts/set-main         {account_id}
POST /apps/accounts/health           {account_id}
POST /apps/accounts/disconnect       {account_id}
POST /apps/accounts/remove           {account_id}
POST /apps/search                    5.6.1: {query, accounts?, group?, scope?, provider?, limit?, since?,
                                     until?, for_model?, context?} -> apps/search.py's outcome; with
                                     for_model: true it also returns the privacy gate's packet for
                                     inspection ("model_packet") -- nothing is sent to a model here
POST /apps/accounts/connect          5.6.2: {account_id} -> {auth: {url, state, expires_at}}; open url to sign in
POST /apps/accounts/connect/finish   5.6.2: {account_id, state} -> connected account, or status "auth_pending"
                                     while the user is still at the provider (poll again)
POST /apps/read                      5.6.2: {account_id, ref} -> one record (read-only, bounded extract)
POST /apps/providers/setup           5.6.2: {provider, config} -> the provider's one-time setup (Gmail: the
                                     user's own Desktop OAuth client JSON, kept in the token store)
POST /apps/providers/setup/clear     5.6.2: {provider}

Nothing here sends, changes or deletes anything at a provider except the
revocation a disconnect asks for.
"""

import activity
from apps import accounts, connections, contract, privacy, providers, registry, search, tokens

providers.load()          # 5.6.2: registers the installed providers (Gmail); a failure is reported, never fatal

SEARCH_FIELDS = ("query", "accounts", "group", "scope", "provider", "limit", "since", "until", "for_model", "context")


def _err(message):
    return 200, {"ok": False, "error": message}


def _id(body):
    aid = body.get("account_id")
    return aid if isinstance(aid, str) and aid else None


def handle_get(route, notes_dir):
    if route == "/apps/providers":
        return 200, {"ok": True, "providers": registry.list_providers()}
    if route == "/apps/accounts":
        return 200, accounts.view(notes_dir)
    return 404, {"ok": False, "error": "no such route"}


def _search_invalid(message):
    return 200, {"ok": False, "status": search.INVALID, "spoken": f"I couldn't run that search: {message}",
                 "error": {"kind": "invalid_request", "status": "ok", "message": message, "retryable": False},
                 "results": [], "accounts": []}


def handle_search(body, notes_dir, tokens_path=None):
    """POST /apps/search. Validates the shape here; apps/search.py validates
    the values. Never returns a raw exception or a path."""
    unknown = sorted(k for k in body if k not in SEARCH_FIELDS)
    if unknown:
        return _search_invalid("unknown fields: " + ", ".join(str(k)[:30] for k in unknown[:5]))
    q = body.get("query")
    if not isinstance(q, str):
        return _search_invalid("query must be text")
    named = body.get("accounts")
    if named is not None and not (isinstance(named, list) and all(isinstance(x, str) for x in named)
                                  and len(named) <= 50):
        return _search_invalid("accounts must be a list of account ids or labels")
    for k in ("group", "scope", "provider", "since", "until"):
        if body.get(k) is not None and not isinstance(body.get(k), str):
            return _search_invalid(f"{k} must be text")
    limit = body.get("limit", search.DEFAULT_LIMIT)
    if not isinstance(limit, int) or isinstance(limit, bool):
        return _search_invalid(f"limit must be a whole number from 1 to {search.MAX_LIMIT}")
    want_packet = body.get("for_model", False)
    if not isinstance(want_packet, bool):
        return _search_invalid("for_model must be true or false")
    policy = None
    if want_packet:
        try:
            policy = privacy.ContextPolicy.from_dict(body.get("context"))
        except (privacy.PrivacyGateError, TypeError) as e:
            return _search_invalid(str(e) if isinstance(e, privacy.PrivacyGateError) else "context isn't valid")
    elif body.get("context") is not None:
        return _search_invalid("context only applies with for_model: true")
    out = search.run(q, accounts_named=named or None, group=body.get("group"), scope=body.get("scope"),
                     provider=body.get("provider"), limit=limit, since=body.get("since"), until=body.get("until"),
                     notes_dir=notes_dir, tokens_path=tokens_path)
    payload = out.to_dict()
    if want_packet:
        try:
            payload["model_packet"] = search.for_model(out, policy, notes_dir=notes_dir).to_dict()
        except privacy.PrivacyGateError as e:
            payload["model_packet"] = None
            payload["model_packet_error"] = str(e)
    return 200, payload


def handle_post(route, body, notes_dir, tokens_path=None):
    body = body if isinstance(body, dict) else {}
    if route == "/apps/search":
        try:
            return handle_search(body, notes_dir, tokens_path)
        except Exception:                                         # noqa: BLE001 -- never leak internals
            return 200, {"ok": False, "status": search.FAILED, "spoken": "The search failed unexpectedly.",
                         "error": {"kind": "error", "status": "error", "message": "the search failed unexpectedly",
                                   "retryable": False}, "results": [], "accounts": []}
    try:
        if route == "/apps/accounts/add":
            acc = accounts.add(body.get("provider"), body.get("label"), purposes=body.get("purposes"),
                               groups=body.get("groups"),
                               include_in_default_search=body.get("include_in_default_search"),
                               allow_ai_context=body.get("allow_ai_context", False), notes_dir=notes_dir)
            activity.log("app_account_added", notes_dir=notes_dir, origin="user", provider=acc["provider"],
                         account_id=acc["id"], label=acc["label"], role=acc["role"])
            return 200, {"ok": True, "account": accounts.public(acc)}

        if route in ("/apps/providers/setup", "/apps/providers/setup/clear"):
            connector = registry.require(body.get("provider") if isinstance(body.get("provider"), str) else "")
            if route == "/apps/providers/setup":
                if body.get("config") in (None, ""):
                    return _err("no setup given (paste the contents of the JSON file Google gave you)")
                status = connector.configure(body.get("config"))
                event = "app_provider_configured"
            else:
                status = connector.clear_configuration()
                event = "app_provider_cleared"
            activity.log(event, notes_dir=notes_dir, origin="user", provider=connector.provider_id)
            return 200, {"ok": True, "provider": connector.provider_id, "setup": status}

        aid = _id(body)
        if route in ("/apps/accounts/update", "/apps/accounts/set-main", "/apps/accounts/health",
                     "/apps/accounts/disconnect", "/apps/accounts/remove", "/apps/accounts/connect",
                     "/apps/accounts/connect/finish", "/apps/read") and aid is None:
            return _err("no account_id given")

        if route == "/apps/accounts/connect":
            return 200, connections.begin_connect(aid, notes_dir)
        if route == "/apps/accounts/connect/finish":
            state = body.get("state")
            if not isinstance(state, str) or not state:
                return _err("no sign-in state given")
            return 200, connections.finish_connect(aid, {"state": state}, notes_dir, tokens_path)
        if route == "/apps/read":
            ref = body.get("ref")
            if not isinstance(ref, dict):
                return _err("no source reference given")
            return 200, connections.call(aid, "read", notes_dir, tokens_path, ref=ref)

        if route == "/apps/accounts/update":
            changes = {k: body[k] for k in accounts.EDITABLE if k in body}
            if not changes:
                return _err("nothing to change")
            acc, before = accounts.update(aid, notes_dir=notes_dir, **changes)
            activity.log("app_account_updated", notes_dir=notes_dir, origin="user", provider=acc["provider"],
                         account_id=aid, label=acc["label"], fields=sorted(changes))
            return 200, {"ok": True, "account": accounts.public(acc)}
        if route == "/apps/accounts/set-main":
            acc, prev = accounts.set_main(aid, notes_dir=notes_dir)
            activity.log("app_main_set", notes_dir=notes_dir, origin="user", provider=acc["provider"],
                         account_id=aid, label=acc["label"], previous_main=prev)
            return 200, {"ok": True, "account": accounts.public(acc), "previous_main": prev}
        if route == "/apps/accounts/health":
            return 200, connections.check_health(aid, notes_dir, tokens_path)
        if route == "/apps/accounts/disconnect":
            return 200, connections.disconnect(aid, notes_dir, tokens_path)
        if route == "/apps/accounts/remove":
            return 200, connections.remove(aid, notes_dir, tokens_path)
    except (accounts.AccountError, contract.ConnectorError, tokens.TokenStoreError) as e:
        return _err(contract.scrub(str(e)))
    return 404, {"ok": False, "error": "no such route"}


def diag(notes_dir):
    """Counts only (no labels, no addresses) for server.diag_report()."""
    try:
        accs = accounts.list_accounts(notes_dir)
    except accounts.AccountStoreError as e:
        return {"providers": len(registry.list_providers()), "error": str(e)}
    by = {}
    for a in accs:
        key = f"{a.get('provider')}:{a.get('status')}"
        by[key] = by.get(key, 0) + 1
    out = {"providers": len(registry.list_providers()), "accounts": len(accs), "by_status": by}
    if providers.LOAD_ERRORS:
        out["provider_load_errors"] = dict(providers.LOAD_ERRORS)        # 5.6.2: module -> error type only
    return out
