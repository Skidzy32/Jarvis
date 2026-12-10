"""
apps/connections.py -- 5.6.0: the one gate between Jarvis and a connector.

Nothing else calls a connector method. Every call here:
  1. finds the account and checks its saved settings are valid;
  2. finds its provider (missing -> 'unavailable', never a crash);
  3. checks the capability is declared by the provider AND granted to this
     account, and that the account is in a usable state;
  4. fetches the secret from apps/tokens.py (when the provider signs in);
  5. calls the connector and checks what came back is inside the contract;
  6. turns every failure into a typed, plain-English envelope, updating the
     account's persisted status when the failure says something about it
     (expired sign-in, revoked access, rate limit, provider down);
  7. records one activity entry: provider, account label, operation, count,
     status -- never a query, a result, a message body or a credential.

Envelope: {"ok", "account_id", "provider", "label", "operation", "status",
           "results"?/"result"?/"health"?, "error"?}  (error = {kind, status,
           message, retryable})

Standard library only.
"""

import datetime

import activity
from apps import accounts, contract, registry, tokens
from apps.contract import Capability, Status

MAX_LIMIT = 50
QUERY_MAX = 500


def _log(event, acc, notes_dir, origin="user", **detail):
    """One audit line. Only these safe fields ever reach the trail."""
    safe = {"provider": acc.get("provider"), "account_id": acc.get("id"), "label": acc.get("label")}
    safe.update(detail)
    activity.log(event, notes_dir=notes_dir, origin=origin, **safe)


def _envelope(acc, operation, ok, status, **extra):
    env = {"ok": ok, "account_id": acc.get("id") if acc else None, "provider": acc.get("provider") if acc else None,
           "label": acc.get("label") if acc else None, "operation": operation,
           "status": status.value if isinstance(status, Status) else status}
    env.update(extra)
    return env


def _fail(acc, operation, err):
    return _envelope(acc, operation, False, err.status, error=err.to_dict())


def _resolve(account_id, notes_dir):
    """(account, connector). Raises a ConnectorError subclass, or AccountError."""
    acc = accounts.get(account_id, notes_dir)
    if acc is None:
        raise contract.InvalidRequest("there's no account with that id")
    probs = accounts.problems(acc)
    if probs:
        raise contract.InvalidAccount("this account's saved settings need fixing: " + "; ".join(probs))
    return acc, registry.require(acc["provider"])


def _secret_for(acc, connector, tokens_path):
    if connector.auth_kind not in contract.SIGN_IN_KINDS:
        return None
    try:
        secret = tokens.get(acc["id"], tokens_path)
    except tokens.TokenStoreError as e:
        raise contract.AuthExpired(f"the saved sign-in can't be used ({e}); sign in again") from None
    if secret is None:
        raise contract.AuthRequired("this account isn't signed in")
    return secret


def _record_status(acc, err_or_health, notes_dir):
    """Persists what a failure/health check says about the account. Logs only
    when the status actually changes, so polling never floods the trail."""
    if isinstance(err_or_health, contract.Health):
        health = err_or_health
    else:
        err = err_or_health
        if err.kind in ("not_found", "cursor_expired", "unsupported", "invalid_request"):
            return                                              # about the request, not the account
        health = contract.Health(err.status, str(err), retry_after=err.retry_after)
    try:
        _, before = accounts.set_status(acc["id"], health, notes_dir)
    except accounts.AccountError:
        return
    if before != health.status.value:
        _log("app_status", acc, notes_dir, origin="jarvis", before=before, status=health.status.value)


# ---- lifecycle -------------------------------------------------------------------

def begin_connect(account_id, notes_dir=None):
    """Step one of signing an account in. Returns {"ok", "auth": {url, state}}
    or a refusal. Nothing is marked connected here."""
    op = "begin_connect"
    acc = None
    try:
        acc, connector = _resolve(account_id, notes_dir)
        if connector.auth_kind not in contract.SIGN_IN_KINDS:
            raise contract.Unsupported(f"{connector.display_name} accounts don't sign in")
        start = connector.begin_auth(dict(acc))
        if not isinstance(start, contract.AuthStart):
            raise contract.ContractViolation("begin_auth must return an AuthStart")
        return _envelope(acc, op, True, acc["status"], auth={"url": start.url, "state": start.state,
                                                               "expires_at": start.expires_at})
    except contract.ConnectorError as e:
        return _fail(acc, op, e)
    except Exception as e:                                        # noqa: BLE001 -- a connector bug
        return _fail(acc, op, contract.ContractViolation(f"the connector failed: {type(e).__name__}"))


def finish_connect(account_id, callback, notes_dir=None, tokens_path=None):
    """Step two: the connector proves the sign-in. Only on success is the
    secret stored and the account marked connected (status ok)."""
    op = "finish_connect"
    acc = None
    try:
        acc, connector = _resolve(account_id, notes_dir)
        if connector.auth_kind not in contract.SIGN_IN_KINDS:
            raise contract.Unsupported(f"{connector.display_name} accounts don't sign in")
        info = connector.finish_auth(dict(acc), callback)
        if not isinstance(info, contract.AccountInfo):
            raise contract.ContractViolation("finish_auth must return an AccountInfo")
        if info.secret is None:
            raise contract.ContractViolation("finish_auth returned no credential to keep")
        # 5.6.2: one signed-in Jarvis account per real provider account, so two
        # accounts' results and credentials can never be the same mailbox under
        # two names. A disconnected record holds no credential and doesn't count.
        twin = next((a for a in accounts.list_accounts(notes_dir, acc["provider"])
                     if a.get("id") != acc["id"] and str(a.get("identity") or "").lower() == info.identity.lower()
                     and a.get("status") not in (Status.NOT_CONNECTED.value, Status.DISCONNECTED.value)), None)
        if twin is not None:
            raise contract.InvalidRequest(f"that {connector.display_name} account is already connected in Jarvis "
                                          f"as '{twin.get('label')}'")
        extra = info.capabilities - connector.capabilities
        if extra:
            raise contract.ContractViolation("the sign-in granted capabilities the provider doesn't declare: "
                                             + ", ".join(sorted(c.value for c in extra)))
        tokens.put(acc["id"], info.secret, tokens_path)
        acc = accounts.mark_connected(acc["id"], info, notes_dir)
        _log("app_connected", acc, notes_dir, capabilities=acc["capabilities_granted"])
        return _envelope(acc, op, True, Status.OK, account=accounts.public(acc))
    except tokens.TokenStoreError as e:
        return _fail(acc, op, contract.ConnectorError(f"the sign-in couldn't be saved: {e}"))
    except contract.ConnectorError as e:
        if acc is not None and e.kind not in ("unsupported", "invalid_request", "invalid_account",
                                              "provider_unavailable", "contract_violation", "auth_pending"):
            _record_status(acc, e, notes_dir)
        return _fail(acc, op, e)
    except Exception as e:                                        # noqa: BLE001
        return _fail(acc, op, contract.ContractViolation(f"the connector failed: {type(e).__name__}"))


def check_health(account_id, notes_dir=None, tokens_path=None):
    """Asks the connector how this account is, persists the answer and returns
    it. An account that was never signed in is reported as such, without
    calling the provider; an unavailable provider reads 'unavailable'."""
    op = "health"
    acc = None
    try:
        acc, connector = _resolve(account_id, notes_dir)
        if acc["status"] in (Status.NOT_CONNECTED.value, Status.DISCONNECTED.value):
            h = contract.Health(Status(acc["status"]), "not signed in")
            return _envelope(acc, op, True, h.status, health=h.to_dict())
        secret = _secret_for(acc, connector, tokens_path)
        h = connector.health(dict(acc), secret)
        if not isinstance(h, contract.Health):
            raise contract.ContractViolation("health must return a Health")
        if h.status in (Status.NOT_CONNECTED, Status.DISCONNECTED, Status.UNAVAILABLE):
            raise contract.ContractViolation(f"a connector can't report {h.status.value} itself")
    except contract.ProviderUnavailable as e:
        return _fail(acc, op, e)                                  # not persisted: installing it fixes it
    except contract.ConnectorError as e:
        if acc is not None and e.kind != "invalid_account":
            _record_status(acc, e, notes_dir)
        return _fail(acc, op, e)
    except Exception as e:                                        # noqa: BLE001
        err = contract.ContractViolation(f"the connector failed: {type(e).__name__}")
        if acc is not None:
            _record_status(acc, err, notes_dir)
        return _fail(acc, op, err)
    _record_status(acc, h, notes_dir)
    return _envelope(acc, op, h.status in (Status.OK, Status.DEGRADED), h.status, health=h.to_dict())


def disconnect(account_id, notes_dir=None, tokens_path=None):
    """Revokes at the provider where it can (best effort), then always forgets
    the secret here and clears grants and the change cursor. The account's
    label, purposes, groups and role are kept so it can be signed in again."""
    op = "disconnect"
    acc = accounts.get(account_id, notes_dir)
    if acc is None:
        return _fail(None, op, contract.InvalidRequest("there's no account with that id"))
    revoked, note = False, ""
    connector = registry.get(acc.get("provider"))
    if connector is not None and connector.auth_kind in contract.SIGN_IN_KINDS:
        try:
            secret = tokens.get(acc["id"], tokens_path)
            if secret is not None:
                connector.disconnect(dict(acc), secret)
                revoked = True
        except (contract.ConnectorError, tokens.TokenStoreError) as e:
            note = f"couldn't revoke at the provider ({contract.scrub(str(e))}); removed here anyway"
        except Exception as e:                                    # noqa: BLE001
            note = f"couldn't revoke at the provider ({type(e).__name__}); removed here anyway"
    elif connector is None:
        note = "its provider isn't installed, so it couldn't be revoked there; removed here"
    tokens.delete(acc["id"], tokens_path)
    acc = accounts.mark_disconnected(acc["id"], notes_dir)
    _log("app_disconnected", acc, notes_dir, revoked_at_provider=revoked)
    return _envelope(acc, op, True, Status.DISCONNECTED, revoked_at_provider=revoked, note=note,
                     account=accounts.public(acc))


def remove(account_id, notes_dir=None, tokens_path=None):
    """Disconnects (as above), then forgets the account entirely. If it was
    the main account, another becomes main and the reply says which."""
    d = disconnect(account_id, notes_dir, tokens_path)
    if not d["ok"]:
        return dict(d, operation="remove")
    gone, promoted = accounts.remove(account_id, notes_dir)
    _log("app_account_removed", gone, notes_dir, promoted_main=promoted)
    return _envelope(gone, "remove", True, Status.DISCONNECTED, promoted_main=promoted,
                     revoked_at_provider=d.get("revoked_at_provider"), note=d.get("note", ""))


# ---- capability calls --------------------------------------------------------------

def _check_iso(value, what):
    if value is None:
        return None
    try:
        datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        raise contract.InvalidRequest(f"{what} must be a date like 2026-10-11") from None
    return str(value)


def _validate_args(capability, kwargs):
    if capability is Capability.SEARCH:
        q = kwargs.get("query")
        if not isinstance(q, str) or not q.strip():
            raise contract.InvalidRequest("a search needs some words to look for")
        if len(q) > QUERY_MAX:
            raise contract.InvalidRequest(f"that search is too long (at most {QUERY_MAX} characters)")
        limit = kwargs.get("limit", 10)
        if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= MAX_LIMIT:
            raise contract.InvalidRequest(f"limit must be a whole number from 1 to {MAX_LIMIT}")
        return {"query": q.strip(), "limit": limit, "since": _check_iso(kwargs.get("since"), "since"),
                "until": _check_iso(kwargs.get("until"), "until")}
    if capability is Capability.READ:
        ref = kwargs.get("ref")
        if isinstance(ref, dict):
            ref = contract.SourceRef.from_dict(ref)
        if not isinstance(ref, contract.SourceRef):
            raise contract.InvalidRequest("reading a record needs its source reference")
        return {"ref": ref}
    if capability is Capability.LIST_CHANGES:
        return {}
    raise contract.Unsupported(f"{capability.value} isn't available")


def _check_result(r, acc, connector):
    if not isinstance(r, contract.Result):
        raise contract.ContractViolation("a connector returned something that isn't a Result")
    if r.ref.provider != connector.provider_id or r.ref.account_id != acc["id"]:
        raise contract.ContractViolation("a result claimed to come from a different account or provider")
    if r.account_label != acc["label"]:
        r = contract.Result(r.ref, r.title, r.snippet, r.timestamp, r.url, r.participants, acc["label"], r.fetched_at,
                            r.group_key)
    return r


def call(account_id, capability, notes_dir=None, tokens_path=None, **kwargs):
    """Runs one read-only capability against one account, through every check
    above. search -> results (deduplicated on SourceRef identity); read ->
    result; list_changes -> refs + the new cursor saved on the account."""
    return _call(account_id, capability, notes_dir, tokens_path, **kwargs)[0]


def search_with_results(account_id, notes_dir=None, tokens_path=None, **kwargs):
    """5.6.1: call(account_id, "search", ...) through exactly the same checks,
    also returning the checked Result objects (for apps/search.py's merge and
    apps/privacy.py's gate). Returns (envelope, [Result]); [] on failure."""
    return _call(account_id, Capability.SEARCH, notes_dir, tokens_path, **kwargs)


def _call(account_id, capability, notes_dir=None, tokens_path=None, **kwargs):
    op = str(getattr(capability, "value", capability))
    acc = None
    objects = []
    try:
        try:
            cap = Capability(capability)
        except ValueError:
            raise contract.InvalidRequest(f"unknown capability {op!r}") from None
        if cap in contract.GATED:
            raise contract.Unsupported(f"{cap.value} is not allowed: Jarvis's integrations are read-only for now")
        acc, connector = _resolve(account_id, notes_dir)
        if cap not in connector.capabilities:
            raise contract.Unsupported(f"{connector.display_name} can't {cap.value.replace('_', ' ')}")
        status = Status(acc["status"])
        if status not in contract.USABLE:
            err_cls = {Status.NOT_CONNECTED: contract.AuthRequired, Status.DISCONNECTED: contract.AuthRequired,
                       Status.NEEDS_REAUTH: contract.AuthExpired, Status.REVOKED: contract.PermissionRevoked}
            raise err_cls.get(status, contract.InvalidAccount)(
                f"'{acc['label']}' {contract.PLAIN[status]}")
        if connector.auth_kind in contract.SIGN_IN_KINDS and cap.value not in acc.get("capabilities_granted", []):
            raise contract.Unsupported(f"'{acc['label']}' wasn't given permission to {cap.value.replace('_', ' ')}")
        args = _validate_args(cap, kwargs)
        secret = _secret_for(acc, connector, tokens_path)
        view = dict(acc)
        if cap is Capability.SEARCH:
            raw = connector.search(view, secret, args["query"], limit=args["limit"],
                                   since=args["since"], until=args["until"])
            if not isinstance(raw, (list, tuple)):
                raise contract.ContractViolation("search must return a list of Results")
            seen, results = set(), []
            for r in raw:
                r = _check_result(r, acc, connector)
                if r.ref.key() not in seen:
                    seen.add(r.ref.key())
                    results.append(r)
            results = results[:args["limit"]]
            objects = results
            payload = {"results": [r.to_dict() for r in results]}
            count = len(results)
        elif cap is Capability.READ:
            if args["ref"].provider != connector.provider_id or args["ref"].account_id != acc["id"]:
                raise contract.InvalidRequest("that reference belongs to a different account")
            r = _check_result(connector.get(view, secret, args["ref"]), acc, connector)
            payload, count = {"result": r.to_dict()}, 1
        else:
            try:
                ch = connector.changes_since(view, secret, acc.get("cursor"))
            except contract.CursorExpired:
                accounts.set_cursor(acc["id"], None, notes_dir)
                raise
            if not isinstance(ch, contract.Changes):
                raise contract.ContractViolation("changes_since must return Changes")
            for ref in ch.refs:
                if ref.provider != connector.provider_id or ref.account_id != acc["id"]:
                    raise contract.ContractViolation("a change claimed to come from a different account")
            accounts.set_cursor(acc["id"], ch.cursor, notes_dir)
            payload, count = {"refs": [r.to_dict() for r in ch.refs], "more": ch.more}, len(ch.refs)
    except contract.ConnectorError as e:
        if acc is not None and e.kind not in ("invalid_account", "provider_unavailable", "contract_violation"):
            if not (e.kind in ("auth_required", "auth_expired", "permission_revoked")
                    and acc.get("status") in (Status.NOT_CONNECTED.value, Status.DISCONNECTED.value,
                                              Status.NEEDS_REAUTH.value, Status.REVOKED.value)):
                _record_status(acc, e, notes_dir)
        if acc is not None:
            _log("app_access", acc, notes_dir, operation=op, count=0, status=e.status.value, error=e.kind)
        return _fail(acc, op, e), []
    except Exception as e:                                        # noqa: BLE001 -- a connector bug
        err = contract.ContractViolation(f"the connector failed: {type(e).__name__}")
        if acc is not None:
            _log("app_access", acc, notes_dir, operation=op, count=0, status=err.status.value, error=err.kind)
        return _fail(acc, op, err), []
    if acc["status"] != Status.OK.value and acc["status"] in (Status.RATE_LIMITED.value, Status.UNREACHABLE.value,
                                                              Status.ERROR.value):
        _record_status(acc, contract.Health(Status.OK, ""), notes_dir)   # it worked again
    _log("app_access", acc, notes_dir, operation=op, count=count, status=Status.OK.value)
    return _envelope(acc, op, True, Status.OK, **payload), objects
