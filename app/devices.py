"""
devices.py -- (mobile): the phones and other devices allowed to use
this Jarvis from away from the PC, and how each one proves who it is.

  Pairing    on the PC (the desktop page, Settings > Phone & devices) you ask
             for a pairing code: 8 letters/digits, good for PAIR_MINUTES,
             kept in memory only (a restart cancels it), usable once. The
             phone types it in with a name for itself; Jarvis then gives
             that device a random 256-bit token.
  Tokens     only a SHA-256 of each token is stored (notes/.jarvis/devices.json),
             so the file alone can't be used to sign in. The token travels in
             an HttpOnly, Secure, SameSite=Strict cookie: page scripts can't
             read it, and other sites can't send it.
  Expiry     a device not seen for IDLE_DAYS, or older than MAX_DAYS, has to be
             paired again. Its phone-side captures are untouched by that.
  Revoking   any device can be revoked from the PC, or from another paired
             device (a lost phone while you're away); "sign out" revokes the
             device you're holding. Revoked devices are kept in the list
             (greyed out), never reused.
  Guessing   wrong codes are counted: after MAX_FAILURES within FAIL_WINDOW
             minutes, pairing is refused for everyone until the window passes.

Nothing here is a password store, and no API key ever goes to a device.
Standard library only.
"""

import datetime
import hashlib
import hmac
import json
import os
import secrets
import threading

import records

FILE = "devices.json"
COOKIE = "jarvis_device"
PAIR_MINUTES = 10
IDLE_DAYS = 30
MAX_DAYS = 365
MAX_FAILURES = 5
FAIL_WINDOW = 10                 # minutes
TOUCH_EVERY = 300                # seconds between last-seen writes
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"      # no 0/O, 1/I/L
CODE_LEN = 8
NAME_MAX = 40

_LOCK = threading.RLock()
_CODES = {}                      # code -> {"expires": datetime, "name": str|None}
_FAILURES = []                   # datetimes of wrong codes


class PairingError(Exception):
    pass


def _now():
    return datetime.datetime.now().astimezone()


def _iso(dt):
    return dt.isoformat(timespec="seconds")


def _path(notes_dir=None):
    return os.path.join(records.store_dir(notes_dir), FILE)


def _hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _load(notes_dir=None):
    try:
        with open(_path(notes_dir), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) and isinstance(data.get("devices"), list) else {"devices": []}
    except (OSError, ValueError):
        return {"devices": []}


def _save(data, notes_dir=None):
    os.makedirs(records.store_dir(notes_dir), exist_ok=True)
    records._atomic_write_json(_path(notes_dir), data)


def _clean_name(name):
    name = " ".join(str(name or "").split())[:NAME_MAX]
    return name or "Phone"


# ---- pairing codes (PC side) ------------------------------------------------------------

def new_code(name=None, now=None):
    """A one-time pairing code for the PC to show. Returns {"code", "expires"}."""
    now = now or _now()
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LEN))
    with _LOCK:
        for c in [c for c, v in _CODES.items() if v["expires"] <= now]:
            _CODES.pop(c, None)
        _CODES[code] = {"expires": now + datetime.timedelta(minutes=PAIR_MINUTES), "name": name}
    return {"code": code, "expires": _iso(_CODES[code]["expires"]), "minutes": PAIR_MINUTES}


def _norm_code(code):
    return "".join(ch for ch in str(code or "").upper() if ch.isalnum())


def pair(code, name, notes_dir=None, user_agent="", ip="", now=None):
    """The phone's side: a valid code -> (device, token). Raises PairingError."""
    now = now or _now()
    with _LOCK:
        cutoff = now - datetime.timedelta(minutes=FAIL_WINDOW)
        _FAILURES[:] = [t for t in _FAILURES if t > cutoff]
        if len(_FAILURES) >= MAX_FAILURES:
            raise PairingError(f"Too many wrong codes. Wait {FAIL_WINDOW} minutes, then ask the PC for a new code.")
        code = _norm_code(code)
        entry = None
        for c in list(_CODES):                       # constant-time compare against each live code
            if hmac.compare_digest(c, code) and _CODES[c]["expires"] > now:
                entry = _CODES.pop(c)
        if entry is None:
            _FAILURES.append(now)
            raise PairingError("That code isn't right, or it has expired. Ask the PC for a new one.")
        token = secrets.token_urlsafe(32)
        device = {"id": secrets.token_hex(8), "name": _clean_name(name or entry.get("name")),
                  "token_sha256": _hash(token), "created": _iso(now), "last_seen": _iso(now),
                  "last_ip": str(ip or "")[:64], "user_agent": str(user_agent or "")[:160], "revoked_at": None}
        data = _load(notes_dir)
        data["devices"].append(device)
        _save(data, notes_dir)
    return public(device, now), token


# ---- checking a request --------------------------------------------------------------------

def _expired(d, now):
    try:
        seen = datetime.datetime.fromisoformat(d.get("last_seen") or d["created"])
        made = datetime.datetime.fromisoformat(d["created"])
    except (KeyError, TypeError, ValueError):
        return True
    return now - seen > datetime.timedelta(days=IDLE_DAYS) or now - made > datetime.timedelta(days=MAX_DAYS)


def authenticate(token, notes_dir=None, ip="", now=None):
    """The device a token belongs to, or None (unknown, revoked or expired)."""
    if not token or not isinstance(token, str) or len(token) > 200:
        return None
    now = now or _now()
    h = _hash(token)
    with _LOCK:
        data = _load(notes_dir)
        for d in data["devices"]:
            if hmac.compare_digest(d.get("token_sha256", ""), h):
                if d.get("revoked_at") or _expired(d, now):
                    return None
                try:
                    stale = (now - datetime.datetime.fromisoformat(d["last_seen"])).total_seconds() > TOUCH_EVERY
                except (KeyError, TypeError, ValueError):
                    stale = True
                if stale or (ip and ip != d.get("last_ip")):
                    d["last_seen"], d["last_ip"] = _iso(now), str(ip or d.get("last_ip") or "")[:64]
                    try:
                        _save(data, notes_dir)
                    except OSError:
                        pass
                return public(d, now)
    return None


def token_from_cookie(header):
    """The device token from a Cookie header, or None."""
    for part in str(header or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == COOKIE and v:
            return v
    return None


def cookie(token, secure=True):
    attrs = [f"{COOKIE}={token}", "Path=/", "HttpOnly", "SameSite=Strict", f"Max-Age={MAX_DAYS * 86400}"]
    if secure:
        attrs.append("Secure")
    return "; ".join(attrs)


def clear_cookie(secure=True):
    return "; ".join([f"{COOKIE}=", "Path=/", "HttpOnly", "SameSite=Strict", "Max-Age=0"] + (["Secure"] if secure else []))


# ---- listing and revoking ------------------------------------------------------------------

def public(d, now=None):
    """A device as shown to you: never the token hash."""
    now = now or _now()
    status = "revoked" if d.get("revoked_at") else ("expired" if _expired(d, now) else "active")
    return {k: d.get(k) for k in ("id", "name", "created", "last_seen", "last_ip", "user_agent", "revoked_at")} | {"status": status}


def list_devices(notes_dir=None, now=None):
    now = now or _now()
    with _LOCK:
        return [public(d, now) for d in reversed(_load(notes_dir)["devices"])]


def revoke(device_id, notes_dir=None, now=None):
    """Signs a device out for good. Returns it, or raises ValueError."""
    now = now or _now()
    with _LOCK:
        data = _load(notes_dir)
        for d in data["devices"]:
            if d.get("id") == device_id:
                if not d.get("revoked_at"):
                    d["revoked_at"] = _iso(now)
                    _save(data, notes_dir)
                return public(d, now)
    raise ValueError("There's no device with that id.")


def pending_codes(now=None):
    """How many pairing codes are live (for the PC page; never the codes)."""
    now = now or _now()
    with _LOCK:
        return sum(1 for v in _CODES.values() if v["expires"] > now)


def reset_for_tests():
    with _LOCK:
        _CODES.clear()
        _FAILURES.clear()
