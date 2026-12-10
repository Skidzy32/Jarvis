"""
apps/accounts.py -- 5.6.0: the account registry.

Several accounts per provider, each with the user's own label, free-text
purposes ("invoices", "uni"), user-named groups ("money"), and exactly one
`main` account per provider. Stored in notes/.jarvis/apps/accounts.json,
beside the rest of what Jarvis knows -- local, gitignored, never shared.

This file holds NO secrets. save() refuses any account carrying a
credential-looking field; credentials live only in apps/tokens.py.

`identity` (the real address) is only ever set from what the provider proved
at sign-in (connections.finish_connect), never typed by the user. A new
account starts `not_connected` and is never shown as connected until a
sign-in actually succeeds.

A damaged accounts.json is never overwritten: reads report the problem and
every change is refused until it's fixed or moved aside by the user.

Standard library only.
"""

import json
import os
import re
import secrets as _stdlib_secrets
import threading

import records
from apps import contract, registry

SCHEMA = 1
DIRNAME = "apps"
FILE = "accounts.json"
ROLE_MAIN, ROLE_SECONDARY = "main", "secondary"
ALL_GROUP = "all"                       # built in: every account

LABEL_MAX, PURPOSE_MAX, PURPOSES_MAX, GROUP_MAX, GROUPS_MAX = 60, 40, 12, 40, 12
EDITABLE = ("label", "purposes", "groups", "include_in_default_search", "allow_ai_context")
FIELDS = ("id", "provider", "label", "identity", "role", "purposes", "groups", "capabilities_granted",
          "scopes", "include_in_default_search", "allow_ai_context", "status", "status_detail",
          "status_checked", "added", "connected", "cursor")
# Anything that looks like a credential may never be saved here.
_SECRET_KEY = re.compile(r"(?i)token|secret|password|passwd|credential|api[_-]?key|refresh|bearer|cookie")
_GROUP_RE = re.compile(r"^[a-z0-9][a-z0-9 _\-]{0,39}$")

_LOCK = threading.RLock()


class AccountError(ValueError):
    """A request about accounts that can't be done, in plain words."""


class AccountStoreError(AccountError):
    """accounts.json exists but can't be used. It is left exactly as it is."""


def path(notes_dir=None):
    return os.path.join(records.store_dir(notes_dir), DIRNAME, FILE)


# ---- load / save ---------------------------------------------------------------

def _empty():
    return {"schema": SCHEMA, "accounts": []}


def load(notes_dir=None):
    """The whole store. Missing -> empty. Damaged -> AccountStoreError."""
    p = path(notes_dir)
    if not os.path.exists(p):
        return _empty()
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise AccountStoreError(f"the accounts file can't be read ({type(e).__name__}); "
                                f"it has been left untouched") from None
    if not isinstance(data, dict) or not isinstance(data.get("accounts"), list):
        raise AccountStoreError("the accounts file isn't in the expected shape; it has been left untouched")
    if data.get("schema") != SCHEMA:
        raise AccountStoreError(f"the accounts file is schema {data.get('schema')!r}, "
                                f"this Jarvis reads schema {SCHEMA}; it has been left untouched")
    return data


def _find_secretish(obj, where="account"):
    if isinstance(obj, dict):
        for k, v in obj.items():
            if _SECRET_KEY.search(str(k)):
                return f"{where}.{k}"
            hit = _find_secretish(v, f"{where}.{k}")
            if hit:
                return hit
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            hit = _find_secretish(v, f"{where}[{i}]")
            if hit:
                return hit
    return None


def save(data, notes_dir=None):
    """Writes the store atomically, after checking no secret is in it."""
    for acc in data.get("accounts", []):
        hit = _find_secretish(acc)
        if hit:
            raise AccountError(f"refused to save: {hit} looks like a credential; "
                               f"credentials belong in the token store only")
    p = path(notes_dir)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1, ensure_ascii=False)
    os.replace(tmp, p)


# ---- validation ----------------------------------------------------------------

def _clean_label(label):
    if not isinstance(label, str) or not label.strip():
        raise AccountError("an account needs a label (your own name for it, e.g. 'Personal')")
    label = " ".join(label.split())
    if len(label) > LABEL_MAX:
        raise AccountError(f"that label is too long (at most {LABEL_MAX} characters)")
    return label


def _clean_list(values, what, item_max, count_max, pattern=None):
    if values is None:
        return []
    if isinstance(values, str):
        values = [v for v in re.split(r"[,;]", values)]
    if not isinstance(values, (list, tuple)):
        raise AccountError(f"{what} must be a list")
    out = []
    for v in values:
        if not isinstance(v, str):
            raise AccountError(f"each of the {what} must be text")
        v = " ".join(v.split()).lower()
        if not v:
            continue
        if len(v) > item_max:
            raise AccountError(f"'{v[:20]}…' is too long for {what} (at most {item_max} characters)")
        if pattern and not pattern.match(v):
            raise AccountError(f"'{v}' can't be used in {what} (letters, digits, spaces, - and _ only)")
        if v not in out:
            out.append(v)
    if len(out) > count_max:
        raise AccountError(f"too many {what} (at most {count_max})")
    return out


def _clean_groups(groups):
    out = _clean_list(groups, "groups", GROUP_MAX, GROUPS_MAX, _GROUP_RE)
    if ALL_GROUP in out:
        raise AccountError(f"'{ALL_GROUP}' is built in (every account); it can't be assigned")
    return out


def problems(acc):
    """What's wrong with one stored account, as plain sentences (empty = fine).
    An account with problems is listed but never used."""
    out = []
    if not isinstance(acc, dict):
        return ["not an account entry"]
    if not isinstance(acc.get("id"), str) or not acc["id"].startswith("acc_"):
        out.append("missing or malformed id")
    if not isinstance(acc.get("provider"), str) or not acc["provider"]:
        out.append("no provider")
    if not isinstance(acc.get("label"), str) or not acc["label"].strip():
        out.append("no label")
    if acc.get("role") not in (ROLE_MAIN, ROLE_SECONDARY):
        out.append("role must be main or secondary")
    try:
        contract.Status(acc.get("status"))
    except ValueError:
        out.append(f"unknown status {acc.get('status')!r}")
    for k in ("purposes", "groups", "capabilities_granted", "scopes"):
        if not isinstance(acc.get(k, []), list):
            out.append(f"{k} must be a list")
    for c in acc.get("capabilities_granted") or []:
        try:
            contract.Capability(c)
        except ValueError:
            out.append(f"unknown capability {c!r}")
    hit = _find_secretish(acc)
    if hit:
        out.append(f"{hit} looks like a credential and must be removed")
    return out


# ---- reads ---------------------------------------------------------------------

def list_accounts(notes_dir=None, provider=None):
    """Every stored account (copies), optionally for one provider."""
    accs = load(notes_dir)["accounts"]
    return [dict(a) for a in accs if isinstance(a, dict) and (provider is None or a.get("provider") == provider)]


def get(account_id, notes_dir=None):
    for a in load(notes_dir)["accounts"]:
        if isinstance(a, dict) and a.get("id") == account_id:
            return dict(a)
    return None


def require(account_id, notes_dir=None):
    acc = get(account_id, notes_dir)
    if acc is None:
        raise AccountError("there's no account with that id")
    return acc


def main_for(provider, notes_dir=None):
    for a in list_accounts(notes_dir, provider):
        if a.get("role") == ROLE_MAIN:
            return a
    return None


def find_by_label(label, notes_dir=None, provider=None):
    """Accounts whose label matches, case-insensitively (labels are unique per
    provider, so at most one per provider)."""
    want = " ".join(str(label).split()).lower()
    return [a for a in list_accounts(notes_dir, provider) if str(a.get("label", "")).lower() == want]


def in_group(group, notes_dir=None):
    """Accounts in a user-named group; 'all' is every account."""
    g = " ".join(str(group).split()).lower()
    accs = list_accounts(notes_dir)
    return accs if g == ALL_GROUP else [a for a in accs if g in (a.get("groups") or [])]


def groups(notes_dir=None):
    """{group name: [account ids]} including the built-in 'all'."""
    out = {ALL_GROUP: []}
    for a in list_accounts(notes_dir):
        out[ALL_GROUP].append(a.get("id"))
        for g in a.get("groups") or []:
            out.setdefault(g, []).append(a.get("id"))
    return out


def public(acc):
    """What the UI / API may show: the stored fields (no secrets are ever
    stored), plus whether its provider exists here, its problems and a plain
    status sentence."""
    out = {k: acc.get(k) for k in FIELDS if k in acc}
    out.pop("cursor", None)                      # internal bookkeeping
    out["has_cursor"] = bool(acc.get("cursor"))
    out["provider_available"] = registry.get(acc.get("provider")) is not None
    out["problems"] = problems(acc)
    try:
        st = contract.Status(acc.get("status"))
    except ValueError:
        st = contract.Status.ERROR
    if not out["provider_available"]:
        st = contract.Status.UNAVAILABLE
    out["effective_status"] = st.value
    out["plain_status"] = contract.PLAIN[st]
    return out


def view(notes_dir=None):
    """Everything for a Settings list, never raising: a damaged store comes
    back as {"ok": False, "error": ...}."""
    try:
        accs = list_accounts(notes_dir)
    except AccountStoreError as e:
        return {"ok": False, "error": str(e), "accounts": [], "groups": {}, "providers": registry.list_providers()}
    return {"ok": True, "accounts": [public(a) for a in accs], "groups": groups(notes_dir),
            "providers": registry.list_providers()}


# ---- changes -------------------------------------------------------------------

def _mutate(notes_dir, fn):
    """Load, change, check, save -- under one lock. `fn(data)` returns the result."""
    with _LOCK:
        data = load(notes_dir)
        result = fn(data)
        save(data, notes_dir)
        return result


def _index(data, account_id):
    for i, a in enumerate(data["accounts"]):
        if isinstance(a, dict) and a.get("id") == account_id:
            return i
    raise AccountError("there's no account with that id")


def _label_taken(data, provider, label, except_id=None):
    return any(isinstance(a, dict) and a.get("provider") == provider and a.get("id") != except_id
               and str(a.get("label", "")).lower() == label.lower() for a in data["accounts"])


def add(provider, label, *, purposes=None, groups=None, include_in_default_search=None,
        allow_ai_context=False, notes_dir=None):
    """Records a new account for a registered provider. It is NOT connected:
    status 'not_connected', no identity, nothing granted, until a sign-in
    succeeds. The first account of a provider becomes its main account.
    5.6.2: allow_ai_context defaults to False (the design): an
    account's text reaches no model until the user switches it on."""
    connector = registry.require(provider)
    label = _clean_label(label)
    purposes = _clean_list(purposes, "purposes", PURPOSE_MAX, PURPOSES_MAX)
    groups_ = _clean_groups(groups)

    def fn(data):
        if _label_taken(data, provider, label):
            raise AccountError(f"you already have a {connector.display_name} account called '{label}'")
        is_first = not any(isinstance(a, dict) and a.get("provider") == provider and a.get("role") == ROLE_MAIN
                           for a in data["accounts"])
        acc = {"id": "acc_" + _stdlib_secrets.token_hex(4), "provider": provider, "label": label,
               "identity": None, "role": ROLE_MAIN if is_first else ROLE_SECONDARY,
               "purposes": purposes, "groups": groups_, "capabilities_granted": [], "scopes": [],
               "include_in_default_search": bool(is_first if include_in_default_search is None
                                                 else include_in_default_search),
               "allow_ai_context": bool(allow_ai_context),
               "status": contract.Status.NOT_CONNECTED.value, "status_detail": "",
               "status_checked": None, "added": contract.now_iso(), "connected": None, "cursor": None}
        while any(a.get("id") == acc["id"] for a in data["accounts"] if isinstance(a, dict)):
            acc["id"] = "acc_" + _stdlib_secrets.token_hex(4)
        data["accounts"].append(acc)
        return dict(acc)
    return _mutate(notes_dir, fn)


def update(account_id, notes_dir=None, **changes):
    """Changes the user-editable fields only (label, purposes, groups,
    include_in_default_search, allow_ai_context). Identity, role, status and
    grants can't be set this way."""
    bad = sorted(set(changes) - set(EDITABLE))
    if bad:
        raise AccountError(f"these can't be changed here: {', '.join(bad)}")

    def fn(data):
        i = _index(data, account_id)
        acc = data["accounts"][i]
        before = {k: acc.get(k) for k in changes}
        if "label" in changes:
            label = _clean_label(changes["label"])
            if _label_taken(data, acc.get("provider"), label, except_id=account_id):
                raise AccountError(f"another account is already called '{label}'")
            acc["label"] = label
        if "purposes" in changes:
            acc["purposes"] = _clean_list(changes["purposes"], "purposes", PURPOSE_MAX, PURPOSES_MAX)
        if "groups" in changes:
            acc["groups"] = _clean_groups(changes["groups"])
        for flag in ("include_in_default_search", "allow_ai_context"):
            if flag in changes:
                if not isinstance(changes[flag], bool):
                    raise AccountError(f"{flag} must be true or false")
                acc[flag] = changes[flag]
        return dict(acc), before
    return _mutate(notes_dir, fn)


def set_main(account_id, notes_dir=None):
    """Makes this the provider's main account; the previous main becomes a
    secondary in the same write. Returns (account, previous main id or None)."""
    def fn(data):
        i = _index(data, account_id)
        acc = data["accounts"][i]
        prev = None
        for a in data["accounts"]:
            if isinstance(a, dict) and a.get("provider") == acc.get("provider") and a.get("role") == ROLE_MAIN \
                    and a.get("id") != account_id:
                a["role"] = ROLE_SECONDARY
                prev = a.get("id")
        acc["role"] = ROLE_MAIN
        return dict(acc), prev
    return _mutate(notes_dir, fn)


def set_status(account_id, health, notes_dir=None):
    """Persists a Health so the UI can show it without a network call."""
    def fn(data):
        acc = data["accounts"][_index(data, account_id)]
        before = acc.get("status")
        acc["status"] = health.status.value
        acc["status_detail"] = health.detail
        acc["status_checked"] = health.checked_at
        return dict(acc), before
    return _mutate(notes_dir, fn)


def mark_connected(account_id, info, notes_dir=None):
    """Records a successful sign-in: the proven identity, granted capabilities
    and scopes. The secret is NOT passed here -- connections.py stores it."""
    def fn(data):
        acc = data["accounts"][_index(data, account_id)]
        acc["identity"] = info.identity
        acc["capabilities_granted"] = sorted(c.value for c in info.capabilities)
        acc["scopes"] = list(info.scopes)
        acc["status"] = contract.Status.OK.value
        acc["status_detail"] = ""
        acc["status_checked"] = acc["connected"] = contract.now_iso()
        return dict(acc)
    return _mutate(notes_dir, fn)


def mark_disconnected(account_id, notes_dir=None):
    """After a disconnect: keeps the id, label, purposes, groups and role (so
    reconnecting keeps them), clears grants, scopes and the change cursor."""
    def fn(data):
        acc = data["accounts"][_index(data, account_id)]
        acc["capabilities_granted"], acc["scopes"], acc["cursor"] = [], [], None
        acc["status"] = contract.Status.DISCONNECTED.value
        acc["status_detail"] = ""
        acc["status_checked"] = contract.now_iso()
        return dict(acc)
    return _mutate(notes_dir, fn)


def set_cursor(account_id, cursor, notes_dir=None):
    if cursor is not None and (not isinstance(cursor, str) or len(cursor) > 2048):
        raise AccountError("a change cursor must be a short string")

    def fn(data):
        data["accounts"][_index(data, account_id)]["cursor"] = cursor
    return _mutate(notes_dir, fn)


def remove(account_id, notes_dir=None):
    """Forgets an account's metadata. If it was the provider's main account,
    the oldest remaining account of that provider becomes main (reported, so
    it's never silent). Returns (removed account, promoted id or None).
    Credentials are connections.remove()'s job, not this function's."""
    def fn(data):
        i = _index(data, account_id)
        gone = data["accounts"].pop(i)
        promoted = None
        if gone.get("role") == ROLE_MAIN:
            rest = [a for a in data["accounts"] if isinstance(a, dict) and a.get("provider") == gone.get("provider")]
            if rest:
                rest.sort(key=lambda a: a.get("added") or "")
                rest[0]["role"] = ROLE_MAIN
                promoted = rest[0].get("id")
        return dict(gone), promoted
    return _mutate(notes_dir, fn)
