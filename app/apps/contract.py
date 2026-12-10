"""
apps/contract.py -- 5.6.0: the connector contract.

Every provider (Gmail, a CalDAV calendar, ...) is one Connector subclass that
declares what it can do and implements only that. Jarvis never calls a
connector directly: apps/connections.py checks the account, the declared and
granted capability and the credentials first, and turns every failure into a
typed, plain-English result.

Results are a pointer plus a short extract, never a mirrored mailbox: a
SourceRef identifies the original record in the provider, and `url` opens it.

Standard library only.
"""

import datetime
import re
from dataclasses import dataclass, field
from enum import Enum


class Capability(str, Enum):
    SEARCH = "search"              # search(account, secret, query, ...)
    READ = "read"                  # get(account, secret, ref)
    LIST_CHANGES = "list_changes"  # changes_since(account, secret, cursor)
    WRITE = "write"                # declared vocabulary only -- refused at registration
    SEND = "send"                  #   until approval-tier enforcement exists
    DELETE = "delete"              #   


READ_ONLY = frozenset({Capability.SEARCH, Capability.READ, Capability.LIST_CHANGES})
GATED = frozenset({Capability.WRITE, Capability.SEND, Capability.DELETE})

# Which method implements each read-only capability.
METHOD_FOR = {Capability.SEARCH: "search", Capability.READ: "get", Capability.LIST_CHANGES: "changes_since"}

AUTH_KINDS = ("oauth2-loopback", "app-password", "token", "export-file", "none")
SIGN_IN_KINDS = ("oauth2-loopback", "app-password", "token")   # these need a stored secret


class Status(str, Enum):
    """An account's connection state. Persisted in accounts.json."""
    NOT_CONNECTED = "not_connected"   # recorded, never signed in -- never shown as connected
    OK = "ok"
    DEGRADED = "degraded"             # works, but something is off (slow, partial)
    RATE_LIMITED = "rate_limited"
    NEEDS_REAUTH = "needs_reauth"     # expired / invalid credentials: sign in again
    REVOKED = "revoked"               # the user removed access at the provider
    UNREACHABLE = "unreachable"       # provider down / network
    ERROR = "error"                   # the connector itself failed unexpectedly
    UNAVAILABLE = "unavailable"       # no such provider registered in this Jarvis
    DISCONNECTED = "disconnected"     # the user disconnected it in Jarvis


# States in which a call may be attempted. Everything else is refused up front.
USABLE = frozenset({Status.OK, Status.DEGRADED, Status.RATE_LIMITED, Status.UNREACHABLE, Status.ERROR})

PLAIN = {
    Status.NOT_CONNECTED: "not connected yet",
    Status.OK: "connected",
    Status.DEGRADED: "connected, but not working fully",
    Status.RATE_LIMITED: "busy (rate-limited); try again shortly",
    Status.NEEDS_REAUTH: "needs you to sign in again",
    Status.REVOKED: "access was removed at the provider",
    Status.UNREACHABLE: "couldn't be reached",
    Status.ERROR: "failed unexpectedly",
    Status.UNAVAILABLE: "this kind of account isn't available in this Jarvis",
    Status.DISCONNECTED: "disconnected",
}

SNIPPET_MAX = 500
TITLE_MAX = 200


def now_iso():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


# ---- errors --------------------------------------------------------------------

_SECRETISH = re.compile(r"(?i)(bearer\s+)\S+|ya29\.[\w\-.]+|1//[\w\-]{10,}|"
                        r"(access_token|refresh_token|client_secret|password|token)(['\"]?\s*[:=]\s*['\"]?)[^\s'\",}&]+|"
                        r"\b[A-Za-z0-9_\-]{40,}\b")


def scrub(text):
    """Removes anything that looks like a credential from a message before it
    is shown, returned or logged. Belt and braces: connectors shouldn't put
    secrets in messages in the first place."""
    if not text:
        return text

    def sub(m):
        if m.group(1):
            return m.group(1) + "[redacted]"
        if m.group(2):
            return m.group(2) + m.group(3) + "[redacted]"
        return "[redacted]"
    return _SECRETISH.sub(sub, str(text))


class ConnectorError(Exception):
    """Base of every expected connector failure. `status` is what it means for
    the account; `retryable` whether trying again later may help."""
    status = Status.ERROR
    retryable = False
    kind = "error"

    def __init__(self, message="", *, retry_after=None):
        super().__init__(scrub(message) or self.__class__.__doc__.strip().split("\n")[0])
        self.retry_after = retry_after

    def to_dict(self):
        d = {"kind": self.kind, "status": self.status.value, "message": str(self), "retryable": self.retryable}
        if self.retry_after is not None:
            d["retry_after"] = self.retry_after
        return d


class AuthRequired(ConnectorError):
    """This account isn't signed in."""
    status, kind = Status.NOT_CONNECTED, "auth_required"


class AuthPending(ConnectorError):
    """5.6.2: a sign-in is still waiting for the user to finish at the provider."""
    status, kind, retryable = Status.OK, "auth_pending", True     # says nothing about the account


class AuthExpired(ConnectorError):
    """The sign-in has expired; sign in again."""
    status, kind = Status.NEEDS_REAUTH, "auth_expired"


class PermissionRevoked(ConnectorError):
    """Access was removed at the provider."""
    status, kind = Status.REVOKED, "permission_revoked"


class RateLimited(ConnectorError):
    """The provider asked Jarvis to slow down."""
    status, kind, retryable = Status.RATE_LIMITED, "rate_limited", True


class ProviderDown(ConnectorError):
    """The provider couldn't be reached."""
    status, kind, retryable = Status.UNREACHABLE, "provider_down", True


class NotFound(ConnectorError):
    """That record no longer exists at the provider."""
    status, kind = Status.OK, "not_found"          # the account is fine; the record isn't there


class CursorExpired(ConnectorError):
    """The change cursor is too old; a fresh, bounded search is needed."""
    status, kind = Status.OK, "cursor_expired"


class Unsupported(ConnectorError):
    """This provider or account doesn't offer that."""
    status, kind = Status.OK, "unsupported"


class InvalidRequest(ConnectorError):
    """The request itself was malformed."""
    status, kind = Status.OK, "invalid_request"


class InvalidAccount(ConnectorError):
    """The account's saved settings are incomplete or invalid."""
    status, kind = Status.ERROR, "invalid_account"


class ProviderUnavailable(ConnectorError):
    """No connector for that provider is installed in this Jarvis."""
    status, kind = Status.UNAVAILABLE, "provider_unavailable"


class ContractViolation(ConnectorError):
    """The connector returned something outside the contract."""
    status, kind = Status.ERROR, "contract_violation"


# ---- values --------------------------------------------------------------------

_ID_RE = re.compile(r"^[a-z][a-z0-9_\-]{1,39}$")


def _iso_or_none(value, what):
    if value is None:
        return None
    if not isinstance(value, str):
        raise ContractViolation(f"{what} must be an ISO-8601 string")
    try:
        datetime.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ContractViolation(f"{what} isn't an ISO-8601 time") from None
    return value


@dataclass(frozen=True)
class SourceRef:
    """A stable pointer to one original record. Identity is the whole tuple:
    the same message in two of the user's accounts is two SourceRefs."""
    provider: str
    account_id: str
    external_id: str
    kind: str            # "message" | "event" | "note" | ...

    def __post_init__(self):
        for name in ("provider", "account_id", "external_id", "kind"):
            v = getattr(self, name)
            if not isinstance(v, str) or not v.strip():
                raise ContractViolation(f"SourceRef.{name} must be a non-empty string")
            if len(v) > 512:
                raise ContractViolation(f"SourceRef.{name} is too long")

    def key(self):
        return (self.provider, self.account_id, self.external_id)

    def to_dict(self):
        return {"provider": self.provider, "account_id": self.account_id,
                "external_id": self.external_id, "kind": self.kind}

    @classmethod
    def from_dict(cls, d):
        if not isinstance(d, dict):
            raise InvalidRequest("a source reference must be an object")
        try:
            return cls(d.get("provider"), d.get("account_id"), d.get("external_id"), d.get("kind"))
        except ContractViolation as e:
            raise InvalidRequest(str(e)) from None


@dataclass(frozen=True)
class Result:
    """One external record as Jarvis sees it: who/what/when, a short extract
    and a way back to the original. `authority` is fixed: an external original
    is never Jarvis's own memory or an inference."""
    ref: SourceRef
    title: str
    snippet: str = ""
    timestamp: str = None
    url: str = None
    participants: tuple = ()
    account_label: str = ""
    fetched_at: str = field(default_factory=now_iso)
    group_key: str = None   # 5.6.1, optional: links the same item seen in several accounts
                            # (e.g. an RFC Message-ID). Links only -- never merges two results.
    authority: str = field(default="external-original", init=False)

    def __post_init__(self):
        if not isinstance(self.ref, SourceRef):
            raise ContractViolation("Result.ref must be a SourceRef")
        if not isinstance(self.title, str):
            raise ContractViolation("Result.title must be a string")
        object.__setattr__(self, "title", self.title.strip()[:TITLE_MAX] or "(untitled)")
        snippet = self.snippet if isinstance(self.snippet, str) else ""
        object.__setattr__(self, "snippet", snippet[:SNIPPET_MAX])
        _iso_or_none(self.timestamp, "Result.timestamp")
        if self.url is not None and not (isinstance(self.url, str) and re.match(r"^https?://", self.url)):
            raise ContractViolation("Result.url must be an http(s) link or None")
        object.__setattr__(self, "participants", tuple(str(p) for p in (self.participants or ())))
        if self.group_key is not None:
            if not isinstance(self.group_key, str) or not self.group_key.strip():
                raise ContractViolation("Result.group_key must be a non-empty string or None")
            object.__setattr__(self, "group_key", self.group_key.strip()[:512])

    def to_dict(self):
        return {"ref": self.ref.to_dict(), "title": self.title, "snippet": self.snippet,
                "timestamp": self.timestamp, "url": self.url, "participants": list(self.participants),
                "account_label": self.account_label, "fetched_at": self.fetched_at,
                "group_key": self.group_key, "authority": self.authority}


@dataclass(frozen=True)
class Changes:
    """What changed since a cursor: refs only, plus the cursor to keep."""
    refs: tuple
    cursor: str
    more: bool = False

    def __post_init__(self):
        object.__setattr__(self, "refs", tuple(self.refs or ()))
        if not all(isinstance(r, SourceRef) for r in self.refs):
            raise ContractViolation("Changes.refs must all be SourceRefs")
        if not isinstance(self.cursor, str) or not self.cursor:
            raise ContractViolation("Changes.cursor must be a non-empty string")


@dataclass(frozen=True)
class Health:
    status: Status
    detail: str = ""
    checked_at: str = field(default_factory=now_iso)
    retry_after: int = None

    def __post_init__(self):
        if not isinstance(self.status, Status):
            raise ContractViolation("Health.status must be a Status")
        object.__setattr__(self, "detail", scrub(self.detail or ""))

    def to_dict(self):
        d = {"status": self.status.value, "plain": PLAIN[self.status], "detail": self.detail,
             "checked_at": self.checked_at}
        if self.retry_after is not None:
            d["retry_after"] = self.retry_after
        return d


@dataclass(frozen=True)
class AuthStart:
    """Step one of signing in: what to open, and the state to match on return."""
    url: str
    state: str
    expires_at: str = None


@dataclass(frozen=True)
class AccountInfo:
    """What a finished sign-in proves. `identity` comes from the provider (never
    typed by the user); `secret` goes to apps/tokens.py and nowhere else."""
    identity: str
    capabilities: frozenset
    scopes: tuple = ()
    secret: object = field(default=None, repr=False)

    def __post_init__(self):
        if not isinstance(self.identity, str) or not self.identity.strip():
            raise ContractViolation("AccountInfo.identity must be a non-empty string")
        caps = frozenset(Capability(c) for c in (self.capabilities or ()))
        object.__setattr__(self, "capabilities", caps)
        object.__setattr__(self, "scopes", tuple(self.scopes or ()))


# ---- the connector -------------------------------------------------------------

class Connector:
    """Subclass, set the class attributes, implement the methods for the
    capabilities you declare. Undeclared capabilities keep the base method,
    which raises Unsupported -- nobody has to fake what a provider can't do.

    Every method gets the account's metadata (a copy; never write to it) and
    its secret from the token store (None unless auth_kind is a SIGN_IN_KIND). Raise the
    typed errors above; anything else is reported as a connector failure."""
    provider_id = None            # "gmail" -- lowercase, stable, used in accounts.json
    display_name = None           # "Gmail"
    capabilities = frozenset()    # of Capability
    scopes = {}                   # {Capability: [provider scope strings]} -- least privilege
    auth_kind = "none"            # one of AUTH_KINDS

    def describe(self):
        return {"provider": self.provider_id, "name": self.display_name, "auth_kind": self.auth_kind,
                "capabilities": sorted(c.value for c in self.capabilities),
                "scopes": {c.value: list(s) for c, s in self.scopes.items()}}

    def supports(self, capability):
        return Capability(capability) in self.capabilities

    # -- 5.6.2, optional: provider-wide setup the user does once (e.g. their own
    #    OAuth client). Defaults: nothing to set up.
    def setup_status(self):
        return {"configured": True}

    def configure(self, config):
        raise Unsupported(f"{self.display_name} has nothing to set up")

    def clear_configuration(self):
        raise Unsupported(f"{self.display_name} has nothing to set up")

    # -- authentication (needed for the SIGN_IN_KINDS) --
    def begin_auth(self, account):
        raise Unsupported(f"{self.display_name} has no sign-in step")

    def finish_auth(self, account, callback):
        raise Unsupported(f"{self.display_name} has no sign-in step")

    # -- lifecycle --
    def health(self, account, secret):
        """Default: no way to check, so say so -- never claim OK."""
        return Health(Status.DEGRADED, "this connector can't check its own health")

    def disconnect(self, account, secret):
        """Best-effort revoke at the provider. Default: nothing to revoke."""
        return None

    # -- capabilities --
    def search(self, account, secret, query, *, limit, since=None, until=None):
        raise Unsupported(f"{self.display_name} can't search")

    def get(self, account, secret, ref):
        raise Unsupported(f"{self.display_name} can't fetch a single record")

    def changes_since(self, account, secret, cursor):
        raise Unsupported(f"{self.display_name} can't list changes")


def check_connector(connector):
    """Every way a connector class can break the contract, as plain problems.
    Empty list = acceptable. Used by registry.register()."""
    c = connector
    problems = []
    if not isinstance(c, Connector):
        return ["not a Connector"]
    if not isinstance(c.provider_id, str) or not _ID_RE.match(c.provider_id):
        problems.append("provider_id must be a lowercase id (letters, digits, - or _), 2-40 characters")
    if not isinstance(c.display_name, str) or not c.display_name.strip():
        problems.append("display_name is required")
    try:
        caps = frozenset(Capability(x) for x in c.capabilities)
    except ValueError as e:
        return problems + [f"unknown capability: {e}"]
    if not caps:
        problems.append("declares no capabilities")
    gated = caps & GATED
    if gated:
        problems.append("write/send/delete capabilities are refused until approval enforcement exists: "
                        + ", ".join(sorted(g.value for g in gated)))
    if c.auth_kind not in AUTH_KINDS:
        problems.append(f"auth_kind must be one of {', '.join(AUTH_KINDS)}")
    if not isinstance(c.scopes, dict):
        problems.append("scopes must be a dict of capability -> list of scope strings")
    else:
        for k, v in c.scopes.items():
            try:
                if Capability(k) not in caps:
                    problems.append(f"scopes given for undeclared capability {Capability(k).value}")
            except ValueError:
                problems.append(f"scopes given for unknown capability {k!r}")
            if not isinstance(v, (list, tuple)) or not all(isinstance(s, str) for s in v):
                problems.append(f"scopes for {k!r} must be a list of strings")
    for cap in caps & READ_ONLY:
        name = METHOD_FOR[cap]
        if getattr(type(c), name) is getattr(Connector, name):
            problems.append(f"declares {cap.value} but doesn't implement {name}()")
    if c.auth_kind in SIGN_IN_KINDS:
        for name in ("begin_auth", "finish_auth"):
            if getattr(type(c), name) is getattr(Connector, name):
                problems.append(f"auth_kind {c.auth_kind} needs {name}()")
    return problems
