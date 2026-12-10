"""
apps/tokens.py -- 5.6.0: where connector credentials live.

One small file, `app_tokens.json`, beside the program -- never config.json,
never under notes/, never in accounts.json, never in the activity trail or a
log. Keyed by account id. It holds whatever a connector's finish_auth()
returned as its secret (e.g. a refresh token); short-lived access tokens stay
in memory inside the connector.

On Windows each secret is encrypted with DPAPI (CryptProtectData through
ctypes, standard library only), so the file is useless on another machine or
Windows user. Elsewhere there is no stdlib encryption: the secret is stored
encoded (NOT encrypted) and the file is chmod 0600 -- the file says which
protection it used ("protection"), so nothing claims to be encrypted when it
isn't.

The file is gitignored and on make_share's never-share list.
"""

import base64
import json
import os
import sys
import threading

FILE = "app_tokens.json"
PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_PATH = os.path.join(PROJECT_ROOT, FILE)
_ENTROPY = b"Jarvis app token v1"
_LOCK = threading.Lock()


class TokenStoreError(Exception):
    """The token file or one secret in it can't be used (corrupt, or encrypted
    for another machine/user). Never carries the secret itself."""


# ---- protection ------------------------------------------------------------------

def protection():
    return "dpapi" if sys.platform == "win32" else "file-permissions"


if sys.platform == "win32":
    import ctypes
    from ctypes import wintypes

    class _Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def _blob(data):
        buf = ctypes.create_string_buffer(data, len(data))
        return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    def _call(fn, data):
        crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
        src, _keep = _blob(data)
        ent, _keep2 = _blob(_ENTROPY)
        out = _Blob()
        CRYPTPROTECT_UI_FORBIDDEN = 0x1
        ok = getattr(crypt32, fn)(ctypes.byref(src), None, ctypes.byref(ent), None, None,
                                  CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(out))
        if not ok:
            raise TokenStoreError(f"Windows couldn't {'protect' if fn == 'CryptProtectData' else 'unprotect'} "
                                  f"the secret (error {ctypes.GetLastError()})")
        try:
            return ctypes.string_at(out.pbData, out.cbData)
        finally:
            kernel32.LocalFree(out.pbData)

    def _protect(data):
        return _call("CryptProtectData", data)

    def _unprotect(data):
        return _call("CryptUnprotectData", data)
else:
    def _protect(data):
        return data

    def _unprotect(data):
        return data


# ---- the file --------------------------------------------------------------------

def _path(path):
    return path or DEFAULT_PATH


def _read(path):
    p = _path(path)
    if not os.path.exists(p):
        return {"schema": 1, "protection": protection(), "tokens": {}}
    try:
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        raise TokenStoreError("the token file can't be read; connected accounts will need signing in again") from None
    if not isinstance(data, dict) or not isinstance(data.get("tokens"), dict):
        raise TokenStoreError("the token file isn't in the expected shape")
    if data.get("protection") != protection():
        raise TokenStoreError(f"the token file was written with {data.get('protection')!r} protection, "
                              f"which this computer can't read")
    return data


def _write(data, path):
    p = _path(path)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    if sys.platform != "win32":
        os.chmod(tmp, 0o600)
    os.replace(tmp, p)


def put(account_id, secret, path=None):
    """Stores (or replaces) one account's secret. `secret` must be JSON-able."""
    if not isinstance(account_id, str) or not account_id:
        raise TokenStoreError("an account id is required")
    blob = _protect(json.dumps(secret).encode("utf-8"))
    with _LOCK:
        data = _read(path)
        data["tokens"][account_id] = base64.b64encode(blob).decode("ascii")
        _write(data, path)


def get(account_id, path=None):
    """The secret for `account_id`, or None if there is none."""
    with _LOCK:
        data = _read(path)
    enc = data["tokens"].get(account_id)
    if enc is None:
        return None
    try:
        return json.loads(_unprotect(base64.b64decode(enc)).decode("utf-8"))
    except TokenStoreError:
        raise
    except (ValueError, UnicodeDecodeError):
        raise TokenStoreError("the stored secret for this account is damaged") from None


def has(account_id, path=None):
    with _LOCK:
        return account_id in _read(path)["tokens"]


def delete(account_id, path=None):
    """Forgets one account's secret. True if there was one. A damaged token
    file is still cleaned of that account where it can be parsed at all."""
    with _LOCK:
        try:
            data = _read(path)
        except TokenStoreError:
            return False
        if account_id not in data["tokens"]:
            return False
        del data["tokens"][account_id]
        _write(data, path)
        return True


def account_ids(path=None):
    """Which accounts have a stored secret (ids only)."""
    with _LOCK:
        return sorted(_read(path)["tokens"])
