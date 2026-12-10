"""
apps/gmail.py -- 5.6.2: the Gmail connector, READ-ONLY.

The first real provider. It implements
on the apps/contract.py contract and is
only ever called through apps/connections.py.

What it can do: search (Gmail's own `q` syntax), read one message (a bounded
plain-text extract), list new messages since a history cursor, check its own
health, and revoke its sign-in. Nothing else: there is no method that sends,
modifies, labels, archives or deletes mail, and the only scope it asks Google
for is gmail.readonly, so Google itself would refuse anything more.

Sign-in (Google's installed-app flow): the user's own Google Cloud "Desktop
app" OAuth client (stored in the protected token store under CLIENT_KEY,
never in config.json); a one-shot listener on http://127.0.0.1:<random port>/
catches Google's redirect; PKCE (S256); a random, single-use `state` that
expires after AUTH_TTL seconds; access_type=offline + prompt=consent so Google
returns a refresh token. The account's identity is the address Gmail's own
profile endpoint reports for the new token -- never typed by the user.

What is stored: the refresh token plus the client id/secret it belongs to, in
apps/tokens.py (DPAPI on Windows), keyed by account id. Access tokens live in
memory only, per account.

What is never logged or put in an error message: tokens, the client secret,
the authorisation code, search queries, subjects, snippets or bodies. This
module logs nothing itself; connections.py writes the audit trail.

Every HTTP request goes through `self.http(method, url, headers, body)`, so
tests drive the whole connector from recorded JSON fixtures with no network.

Standard library only.
"""

import base64
import datetime
import hashlib
import html
import http.server
import json
import re
import secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from apps import contract, tokens
from apps.contract import AccountInfo, AuthStart, Capability, Changes, Health, Result, SourceRef, Status

SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
API = "https://gmail.googleapis.com/gmail/v1/users/me"

CLIENT_KEY = "client:gmail"          # the OAuth client's entry in the token store (not an account)
AUTH_TTL = 600                       # seconds a sign-in may take before its state expires
MAX_PENDING = 5                      # sign-ins in progress at once
TIMEOUT = 15                         # seconds per HTTP request
LIST_PAGES_MAX = 3                   # messages.list pages per search
HISTORY_PAGES_MAX = 5                # history.list pages per changes_since
CHANGES_MAX = 200                    # refs per changes_since
RETRY_WAIT_MAX = 2.0                 # seconds; one retry after a 429/5xx, never longer
TOKEN_MARGIN = 60                    # refresh an access token this many seconds early
HEADERS_WANTED = ("Subject", "From", "To", "Cc", "Date", "Message-ID")

_CLIENT_ID_RE = re.compile(r"^[A-Za-z0-9\-_.]{8,200}\.apps\.googleusercontent\.com$")
_ID_RE = re.compile(r"^[A-Za-z0-9]{6,64}$")          # Gmail message / history ids


# ---- HTTP ------------------------------------------------------------------------

def urllib_http(method, url, headers=None, body=None):
    """The real transport: (status, headers dict, body bytes). Network failures
    raise ProviderDown with no URL query, token or body in the message."""
    req = urllib.request.Request(url, data=body, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:            # noqa: S310 -- fixed https endpoints
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        try:
            data = e.read()
        except OSError:
            data = b""
        return e.code, dict(e.headers or {}), data
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError, OSError) as e:
        raise contract.ProviderDown(f"Google couldn't be reached (network problem: {type(e).__name__})") from None


def _json(body):
    try:
        return json.loads(body.decode("utf-8")) if body else {}
    except (ValueError, UnicodeDecodeError):
        return {}


def _retry_after(headers):
    for k, v in (headers or {}).items():
        if k.lower() == "retry-after":
            try:
                return max(0, int(float(v)))
            except (TypeError, ValueError):
                return None
    return None


def _api_reason(data):
    """Google's error reason/status words, lower-case, for classification only."""
    err = data.get("error") if isinstance(data, dict) else None
    words = []
    if isinstance(err, dict):
        words.append(str(err.get("status", "")))
        for e in err.get("errors") or []:
            if isinstance(e, dict):
                words.append(str(e.get("reason", "")))
        for d in err.get("details") or []:
            if isinstance(d, dict):
                words.append(str(d.get("reason", "")))
    elif isinstance(err, str):
        words.append(err)
    return " ".join(words).lower()


# ---- small helpers -----------------------------------------------------------------

def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _epoch(iso):
    dt = datetime.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return int(dt.timestamp())


def _iso_from_ms(ms):
    try:
        return datetime.datetime.fromtimestamp(int(ms) / 1000, tz=datetime.timezone.utc).isoformat(timespec="seconds")
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _headers_of(msg):
    out = {}
    for h in ((msg.get("payload") or {}).get("headers") or []):
        if isinstance(h, dict) and isinstance(h.get("name"), str):
            out.setdefault(h["name"].lower(), str(h.get("value", "")))
    return out


def _decode_part(data):
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
    except (ValueError, TypeError):
        return ""


def _text_of(payload, depth=0):
    """The message's plain text: text/plain first, else text/html with tags
    stripped. Attachments are ignored."""
    if not isinstance(payload, dict) or depth > 8:
        return ""
    plain, htm = [], []

    def walk(p, d):
        if not isinstance(p, dict) or d > 8:
            return
        mime = str(p.get("mimeType", "")).lower()
        body = p.get("body") or {}
        if p.get("filename"):
            return
        if mime == "text/plain" and body.get("data"):
            plain.append(_decode_part(body["data"]))
        elif mime == "text/html" and body.get("data"):
            htm.append(_decode_part(body["data"]))
        for sub in p.get("parts") or []:
            walk(sub, d + 1)
    walk(payload, depth)
    if plain:
        text = "\n".join(plain)
    elif htm:
        text = re.sub(r"(?is)<(script|style).*?</\1>", " ", "\n".join(htm))
        text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    else:
        text = ""
    return re.sub(r"[ \t\r\f\v]+", " ", re.sub(r"\n\s*\n+", "\n", text)).strip()


def message_url(identity, message_id):
    """A link that opens the original in Gmail's web app, signed in as the
    right account (authuser picks the account by address, not by position)."""
    return ("https://mail.google.com/mail/?authuser=" + urllib.parse.quote(identity or "", safe="@.")
            + "#all/" + urllib.parse.quote(message_id, safe=""))


# ---- the OAuth client (the user's own Google Cloud "Desktop app") --------------------

def parse_client(config):
    """Validates a downloaded OAuth client file (the JSON text or the parsed
    object). Returns {"client_id", "client_secret"}. Plain errors, and never
    the secret in a message."""
    if isinstance(config, str):
        try:
            config = json.loads(config)
        except ValueError:
            raise contract.InvalidRequest("that isn't the JSON file Google gave you (it couldn't be read)") from None
    if not isinstance(config, dict):
        raise contract.InvalidRequest("that isn't the JSON file Google gave you")
    if "web" in config and "installed" not in config:
        raise contract.InvalidRequest("that client is a 'Web application'; create a 'Desktop app' client instead")
    inner = config.get("installed", config)
    if not isinstance(inner, dict) or ("installed" not in config and "client_id" not in config):
        raise contract.InvalidRequest("that file has no 'installed' (Desktop app) client in it")
    cid, csec = inner.get("client_id"), inner.get("client_secret")
    if not isinstance(cid, str) or not _CLIENT_ID_RE.match(cid.strip()):
        raise contract.InvalidRequest("the client id doesn't look like a Google OAuth client id")
    if csec is not None and (not isinstance(csec, str) or not 8 <= len(csec.strip()) <= 200):
        raise contract.InvalidRequest("the client secret in that file isn't valid")
    return {"client_id": cid.strip(), "client_secret": csec.strip() if csec else None}


def _client_hint(client_id):
    head = client_id.split(".apps.googleusercontent.com")[0]
    return "…" + head[-6:] if len(head) > 6 else head


# ---- the loopback listener -----------------------------------------------------------

_DONE_PAGE = ("<!doctype html><meta charset=utf-8><title>Jarvis</title>"
              "<body style='font:16px system-ui;background:#0a0d18;color:#e8e8f0;padding:40px'>"
              "<h2>{title}</h2><p>{text}</p><p>You can close this tab and go back to Jarvis.</p>")


class _Listener:
    """One sign-in's one-shot redirect catcher, bound to 127.0.0.1 only. It
    accepts exactly one GET / carrying the expected state, records the code
    (or Google's error) for finish_auth(), and shuts itself down."""

    def __init__(self, on_redirect, ttl):
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):                  # never log the URL (it carries the code)
                pass

            def do_GET(self):
                parts = urllib.parse.urlsplit(self.path)
                q = dict(urllib.parse.parse_qsl(parts.query))
                if parts.path != "/" or "state" not in q:
                    self.send_response(404)
                    self.end_headers()
                    return
                title, text = on_redirect(q)
                page = _DONE_PAGE.format(title=html.escape(title), text=html.escape(text)).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(page)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(page)
                if outer.done:
                    threading.Thread(target=outer.close, daemon=True).start()

        self.done = False
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self._timer = threading.Timer(ttl, self.close)
        self._timer.daemon = True
        self._timer.start()

    def close(self):
        try:
            self._timer.cancel()
            self.server.shutdown()
            self.server.server_close()
        except Exception:                              # noqa: BLE001 -- already closed
            pass


# ---- the connector -------------------------------------------------------------------

class GmailConnector(contract.Connector):
    provider_id = "gmail"
    display_name = "Gmail"
    capabilities = frozenset({Capability.SEARCH, Capability.READ, Capability.LIST_CHANGES})
    scopes = {Capability.SEARCH: [SCOPE], Capability.READ: [SCOPE], Capability.LIST_CHANGES: [SCOPE]}
    auth_kind = "oauth2-loopback"

    def __init__(self, http=None, tokens_path=None, listen=True, sleep=time.sleep, clock=time.time):
        self.http = http or urllib_http
        self.tokens_path = tokens_path        # None -> the real app_tokens.json
        self.listen = listen                  # tests: False (no socket; they deliver the redirect themselves)
        self.sleep, self.clock = sleep, clock
        self._pending = {}                    # state -> {account_id, verifier, redirect, client, expires, code?, error?}
        self._access = {}                     # account id -> (access token, expires at, fingerprint of the refresh token)
        self._lock = threading.Lock()

    # -- the user's OAuth client --
    def client(self):
        """The stored OAuth client, or None. TokenStoreError if unreadable."""
        c = tokens.get(CLIENT_KEY, self.tokens_path)
        return c if isinstance(c, dict) and c.get("client_id") else None

    def configure(self, config):
        """Saves the user's own Desktop OAuth client (the downloaded JSON) in
        the protected token store. Returns the setup status."""
        tokens.put(CLIENT_KEY, parse_client(config), self.tokens_path)
        return self.setup_status()

    def clear_configuration(self):
        tokens.delete(CLIENT_KEY, self.tokens_path)
        return self.setup_status()

    def setup_status(self):
        try:
            c = self.client()
        except tokens.TokenStoreError as e:
            return {"configured": False, "problem": str(e)}
        if not c:
            return {"configured": False}
        return {"configured": True, "client_hint": _client_hint(c["client_id"])}

    def describe(self):
        d = super().describe()
        d["setup"] = self.setup_status()
        d["read_only"] = True
        return d

    # -- sign-in --
    def begin_auth(self, account):
        try:
            client = self.client()
        except tokens.TokenStoreError:
            client = None
        if not client:
            raise contract.InvalidRequest("Gmail isn't set up yet: add your Google OAuth client "
                                          "(the Desktop app JSON file) in Settings first")
        now = self.clock()
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)[:96]          # 43-128 unreserved characters
        challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
        with self._lock:
            for s in [s for s, p in self._pending.items() if p["expires"] <= now or p["account_id"] == account["id"]]:
                self._drop(s)
            if len(self._pending) >= MAX_PENDING:
                raise contract.RateLimited("too many sign-ins are in progress; finish or wait for one to expire",
                                           retry_after=AUTH_TTL)
            entry = {"account_id": account["id"], "verifier": verifier, "client": client,
                     "expires": now + AUTH_TTL, "listener": None}
            if self.listen:
                entry["listener"] = _Listener(lambda q: self.receive_redirect(q), AUTH_TTL)
                entry["redirect"] = f"http://127.0.0.1:{entry['listener'].port}/"
            else:
                entry["redirect"] = "http://127.0.0.1:1/"
            self._pending[state] = entry
        params = {"client_id": client["client_id"], "redirect_uri": entry["redirect"], "response_type": "code",
                  "scope": SCOPE, "state": state, "code_challenge": challenge, "code_challenge_method": "S256",
                  "access_type": "offline", "prompt": "consent select_account"}
        expires_at = datetime.datetime.fromtimestamp(now + AUTH_TTL).astimezone().isoformat(timespec="seconds")
        return AuthStart(url=AUTH_URL + "?" + urllib.parse.urlencode(params), state=state, expires_at=expires_at)

    def _drop(self, state):
        p = self._pending.pop(state, None)
        if p and p.get("listener"):
            p["listener"].close()

    def receive_redirect(self, query):
        """What the loopback listener calls with Google's redirect parameters.
        Records the code against its state; returns (page title, page text)."""
        state = query.get("state", "")
        with self._lock:
            match = next((s for s in self._pending if secrets.compare_digest(s, state)), None)
            p = self._pending.get(match) if match else None
            if p is None or p["expires"] <= self.clock():
                return "Sign-in not recognised", "This sign-in link has expired or was already used. Start again from Jarvis Settings."
            if "code" in p or "error" in p:
                return "Already received", "Jarvis already has this sign-in."
            if query.get("error"):
                p["error"] = "denied" if query["error"] == "access_denied" else "failed"
                if p.get("listener"):
                    p["listener"].done = True
                return "Not connected", ("You didn't allow access, so nothing was connected."
                                         if p["error"] == "denied" else "Google reported a problem; nothing was connected.")
            if not query.get("code"):
                return "Sign-in incomplete", "Google didn't send a sign-in code. Start again from Jarvis Settings."
            p["code"] = query["code"]
            if p.get("listener"):
                p["listener"].done = True
        return "Gmail is connecting", "Jarvis received your sign-in and is finishing it now."

    def finish_auth(self, account, callback):
        """`callback` = {"state": ...} (the redirect was caught by the listener)
        or {"state", "code"} / {"state", "error"} delivered directly."""
        if not isinstance(callback, dict) or not isinstance(callback.get("state"), str):
            raise contract.InvalidRequest("finishing a sign-in needs its state")
        if callback.get("code") or callback.get("error"):
            self.receive_redirect({k: str(v) for k, v in callback.items() if k in ("state", "code", "error")})
        now = self.clock()
        with self._lock:
            match = next((s for s in self._pending if secrets.compare_digest(s, callback["state"])), None)
            p = self._pending.get(match) if match else None
            if p is None:
                raise contract.InvalidRequest("that sign-in isn't in progress (it expired or was already used); "
                                              "start again")
            if p["account_id"] != account["id"]:
                raise contract.InvalidRequest("that sign-in was started for a different account")
            if p["expires"] <= now:
                self._drop(match)
                raise contract.InvalidRequest("that sign-in took too long and expired; start again")
            if "error" in p:
                self._drop(match)
                raise contract.InvalidRequest("you didn't allow access, so nothing was connected"   # not about the account
                                              if p["error"] == "denied" else "Google reported a sign-in problem; nothing was connected")
            if "code" not in p:
                raise contract.AuthPending("waiting for you to finish signing in with Google")
            self._drop(match)                                     # single use, whatever happens next
        client = p["client"]
        form = {"grant_type": "authorization_code", "code": p["code"], "code_verifier": p["verifier"],
                "redirect_uri": p["redirect"], "client_id": client["client_id"]}
        if client.get("client_secret"):
            form["client_secret"] = client["client_secret"]
        tok = self._token_request(form)
        granted = set(str(tok.get("scope", "")).split())
        if SCOPE not in granted:
            raise contract.PermissionRevoked("Google didn't grant read access to this mailbox "
                                             "(the 'Read your email' box must be ticked); nothing was connected")
        refresh, access = tok.get("refresh_token"), tok.get("access_token")
        if not refresh or not access:
            raise contract.AuthExpired("Google didn't return a lasting sign-in; try connecting again")
        secret = {"refresh_token": refresh, "client_id": client["client_id"],
                  "client_secret": client.get("client_secret")}
        self._remember_access(account["id"], secret, access, tok.get("expires_in"))
        profile = self._api_json(account, secret, "GET", "/profile")
        identity = str(profile.get("emailAddress", "")).strip()
        if "@" not in identity:
            self._forget_access(account["id"])
            raise contract.ContractViolation("Gmail didn't say which account this is")
        known = account.get("identity")
        if known and known.lower() != identity.lower():
            self._forget_access(account["id"])
            raise contract.InvalidRequest(f"this Jarvis account is {known}, but you signed in as a different "
                                          f"Google account; add that one as a new account instead")
        return AccountInfo(identity=identity, capabilities=self.capabilities, scopes=(SCOPE,), secret=secret)

    # -- access tokens --
    @staticmethod
    def _fingerprint(secret):
        return hashlib.sha256(str(secret.get("refresh_token", "")).encode()).hexdigest()[:16]

    def _remember_access(self, account_id, secret, access, expires_in):
        try:
            life = int(expires_in or 3600)
        except (TypeError, ValueError):
            life = 3600
        with self._lock:
            self._access[account_id] = (access, self.clock() + life, self._fingerprint(secret))

    def _forget_access(self, account_id):
        with self._lock:
            self._access.pop(account_id, None)

    def _check_secret(self, secret):
        if not isinstance(secret, dict) or not secret.get("refresh_token") or not secret.get("client_id"):
            raise contract.AuthExpired("the saved Gmail sign-in is incomplete; sign in again")

    def _access_token(self, account, secret, force=False):
        self._check_secret(secret)
        fp = self._fingerprint(secret)
        with self._lock:
            cached = self._access.get(account["id"])
        if cached and not force and cached[2] == fp and cached[1] - TOKEN_MARGIN > self.clock():
            return cached[0]
        form = {"grant_type": "refresh_token", "refresh_token": secret["refresh_token"],
                "client_id": secret["client_id"]}
        if secret.get("client_secret"):
            form["client_secret"] = secret["client_secret"]
        tok = self._token_request(form)
        if not tok.get("access_token"):
            raise contract.AuthExpired("Google didn't renew the sign-in; sign in again")
        if "scope" in tok and SCOPE not in str(tok["scope"]).split():
            raise contract.PermissionRevoked("read access to this mailbox is no longer granted")
        self._remember_access(account["id"], secret, tok["access_token"], tok.get("expires_in"))
        return tok["access_token"]

    def _token_request(self, form):
        status, headers, body = self._send("POST", TOKEN_URL, {"Content-Type": "application/x-www-form-urlencoded"},
                                           urllib.parse.urlencode(form).encode("ascii"))
        data = _json(body)
        if status == 200:
            return data
        reason = str(data.get("error", "")).lower() if isinstance(data, dict) else ""
        if reason == "invalid_grant":
            raise contract.AuthExpired("Google no longer accepts this sign-in (it expired, was removed, "
                                       "or the Google password changed); sign in again")
        if reason in ("invalid_client", "unauthorized_client"):
            raise contract.AuthExpired("Google rejected Jarvis's OAuth client (it may have been deleted or "
                                       "replaced in your Google Cloud project); set it up again and sign in again")
        if status == 429:
            raise contract.RateLimited("Google asked Jarvis to slow down", retry_after=_retry_after(headers))
        if status >= 500:
            raise contract.ProviderDown(f"Google's sign-in service had a problem (HTTP {status})")
        raise contract.AuthExpired(f"Google refused the sign-in (HTTP {status}); sign in again")

    # -- the API --
    def _send(self, method, url, headers, body=None):
        """One request with one bounded retry on 429/5xx."""
        for attempt in (1, 2):
            status, rh, rb = self.http(method, url, headers, body)
            if (status == 429 or status >= 500) and attempt == 1:
                wait = _retry_after(rh)
                if wait is None or wait <= RETRY_WAIT_MAX:
                    self.sleep(min(RETRY_WAIT_MAX, wait if wait is not None else 1.0))
                    continue
            return status, rh, rb
        return status, rh, rb

    def _api(self, account, secret, method, path, params=None):
        url = API + path + ("?" + urllib.parse.urlencode(params, doseq=True) if params else "")
        for attempt in (1, 2):
            token = self._access_token(account, secret, force=attempt == 2)
            status, headers, body = self._send(method, url, {"Authorization": "Bearer " + token,
                                                             "Accept": "application/json"})
            if status == 401 and attempt == 1:
                self._forget_access(account["id"])
                continue
            break
        data = _json(body)
        if 200 <= status < 300:
            return status, data
        reason = _api_reason(data)
        if status == 401:
            self._forget_access(account["id"])
            raise contract.AuthExpired("Gmail didn't accept the sign-in; sign in again")
        if status == 429 or (status == 403 and "ratelimit" in reason.replace("_", "")):
            raise contract.RateLimited("Gmail asked Jarvis to slow down", retry_after=_retry_after(headers))
        if status == 403 and ("accessnotconfigured" in reason or "service_disabled" in reason):
            raise contract.ProviderDown("the Gmail API isn't enabled in your Google Cloud project "
                                        "(enable it in the Cloud console, then try again)")
        if status == 403:
            raise contract.PermissionRevoked("Gmail refused access to this mailbox")
        if status == 404:
            raise contract.NotFound("that isn't in this mailbox (any more)")
        if status == 400:
            raise contract.InvalidRequest("Gmail didn't understand that request")
        if status >= 500:
            raise contract.ProviderDown(f"Gmail had a problem (HTTP {status})")
        raise contract.ProviderDown(f"Gmail answered unexpectedly (HTTP {status})")

    def _api_json(self, account, secret, method, path, params=None):
        return self._api(account, secret, method, path, params)[1]

    # -- lifecycle --
    def health(self, account, secret):
        profile = self._api_json(account, secret, "GET", "/profile")
        who = str(profile.get("emailAddress", ""))
        if account.get("identity") and who.lower() != str(account["identity"]).lower():
            return Health(Status.ERROR, "this sign-in belongs to a different Google account; disconnect and sign in again")
        return Health(Status.OK, "")

    def disconnect(self, account, secret):
        """Revokes the refresh token at Google (which also ends its access
        tokens). Already-invalid tokens count as revoked."""
        self._forget_access(account["id"])
        if not isinstance(secret, dict) or not secret.get("refresh_token"):
            return None
        status, headers, body = self._send("POST", REVOKE_URL, {"Content-Type": "application/x-www-form-urlencoded"},
                                           urllib.parse.urlencode({"token": secret["refresh_token"]}).encode("ascii"))
        if status == 200:
            return None
        if status == 400 and "invalid_token" in str(_json(body).get("error", "")):
            return None                                   # already gone at Google
        if status == 429:
            raise contract.RateLimited("Google asked Jarvis to slow down", retry_after=_retry_after(headers))
        raise contract.ProviderDown(f"Google couldn't revoke the sign-in (HTTP {status})")

    # -- capabilities --
    def _result(self, account, msg, extract=None):
        mid = str(msg.get("id", ""))
        if not _ID_RE.match(mid):
            raise contract.ContractViolation("Gmail returned a message without a usable id")
        h = _headers_of(msg)
        snippet = extract if extract is not None else html.unescape(str(msg.get("snippet", "")))
        people = [p.strip() for k in ("from", "to", "cc") for p in re.split(r",(?=(?:[^\"]*\"[^\"]*\")*[^\"]*$)", h.get(k, ""))
                  if p.strip()]
        return Result(ref=SourceRef(self.provider_id, account["id"], mid, "message"),
                      title=h.get("subject", "").strip() or "(no subject)", snippet=snippet,
                      timestamp=_iso_from_ms(msg.get("internalDate")), url=message_url(account.get("identity"), mid),
                      participants=tuple(people[:10]), account_label=account.get("label", ""),
                      group_key=h.get("message-id") or None)

    def search(self, account, secret, query, *, limit, since=None, until=None):
        q = query
        if since:
            q += f" after:{_epoch(since)}"
        if until:
            q += f" before:{_epoch(until)}"
        ids, token = [], None
        for _ in range(LIST_PAGES_MAX):
            params = {"q": q, "maxResults": min(100, max(1, limit - len(ids)))}
            if token:
                params["pageToken"] = token
            page = self._api_json(account, secret, "GET", "/messages", params)
            for m in page.get("messages") or []:
                mid = str(m.get("id", "")) if isinstance(m, dict) else ""
                if _ID_RE.match(mid) and mid not in ids:
                    ids.append(mid)
            token = page.get("nextPageToken")
            if len(ids) >= limit or not token:
                break
        out = []
        for mid in ids[:limit]:
            try:
                msg = self._api_json(account, secret, "GET", f"/messages/{mid}",
                                     [("format", "metadata")] + [("metadataHeaders", h) for h in HEADERS_WANTED])
            except contract.NotFound:
                continue                                   # deleted between list and fetch
            out.append(self._result(account, msg))
        return out

    def get(self, account, secret, ref):
        if not _ID_RE.match(ref.external_id):
            raise contract.NotFound("that isn't a Gmail message id")
        msg = self._api_json(account, secret, "GET", f"/messages/{ref.external_id}", {"format": "full"})
        text = _text_of(msg.get("payload")) or html.unescape(str(msg.get("snippet", "")))
        return self._result(account, msg, extract=text[:contract.SNIPPET_MAX])

    def changes_since(self, account, secret, cursor):
        """New messages since `cursor` (a Gmail historyId). No cursor yet ->
        today's historyId as the starting point and no refs. An expired
        cursor -> CursorExpired (connections.py clears it)."""
        if not cursor:
            profile = self._api_json(account, secret, "GET", "/profile")
            hid = str(profile.get("historyId", ""))
            if not hid.isdigit():
                raise contract.ContractViolation("Gmail didn't return a history id")
            return Changes(refs=(), cursor=hid)
        if not str(cursor).isdigit():
            raise contract.CursorExpired("the saved change cursor isn't usable")
        refs, seen, token, latest, more = [], set(), None, str(cursor), False
        for page_no in range(HISTORY_PAGES_MAX):
            params = {"startHistoryId": cursor, "historyTypes": "messageAdded", "maxResults": 100}
            if token:
                params["pageToken"] = token
            try:
                page = self._api_json(account, secret, "GET", "/history", params)
            except contract.NotFound:
                raise contract.CursorExpired("Gmail no longer has changes that far back") from None
            for h in page.get("history") or []:
                for added in (h.get("messagesAdded") or []) if isinstance(h, dict) else []:
                    mid = str((added.get("message") or {}).get("id", "")) if isinstance(added, dict) else ""
                    if _ID_RE.match(mid) and mid not in seen and len(refs) < CHANGES_MAX:
                        seen.add(mid)
                        refs.append(SourceRef(self.provider_id, account["id"], mid, "message"))
            if str(page.get("historyId", "")).isdigit():
                latest = str(page["historyId"])
            token = page.get("nextPageToken")
            if not token:
                break
            if len(refs) >= CHANGES_MAX or page_no == HISTORY_PAGES_MAX - 1:
                more = True
                break
        # more=True: there were more changes than are listed here; the caller
        # should catch up with a bounded recent search, since
        # the cursor moves on either way (re-listing the same page forever
        # would never get past a busy mailbox).
        return Changes(refs=refs, cursor=latest, more=more)
