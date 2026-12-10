"""
apps/testing.py -- 5.6.0: a provider-independent test fixture. NOT a provider.

FakeConnector implements the whole read-only contract in memory (a tiny
pretend mailbox, a pretend sign-in that issues a pretend secret), with
switches to make it fail the ways real providers do. It is never registered
by Jarvis itself -- only tests register it -- so no real Jarvis ever shows a
"fake" account.

contract_tests(connector, account, secret, query, check) is the shared suite
every real connector must also pass (Gmail in 5.6.2, CalDAV in 5.6.4), run
against fixtures, never a live account.
"""

import time

from apps import contract
from apps.contract import AccountInfo, AuthStart, Capability, Changes, Health, Result, SourceRef, Status


class FakeConnector(contract.Connector):
    provider_id = "fake"
    display_name = "Fake mail (tests only)"
    capabilities = frozenset({Capability.SEARCH, Capability.READ, Capability.LIST_CHANGES})
    scopes = {Capability.SEARCH: ["fake.readonly"], Capability.READ: ["fake.readonly"],
              Capability.LIST_CHANGES: ["fake.readonly"]}
    auth_kind = "token"

    def __init__(self):
        self.mail = {}               # identity -> [ {id, subject, body, from, date, message_id} ]
        self.fail_next = None        # an exception to raise on the next capability/health call
        self.revoked = []            # account ids revoked via disconnect()
        self.calls = []              # (method, account id) -- never the secret
        self.cursor_n = 0
        self.leak_secret_in_error = False
        self.fail_for = {}           # 5.6.1: account id -> exception raised on that account's next call
        self.delay_for = {}          # 5.6.1: account id -> seconds a search takes (to test deadlines)

    # sign-in: callback = {"code": "good", "identity": "x@example.com", "grant": ["search", ...]}
    def begin_auth(self, account):
        return AuthStart(url="https://fake.invalid/consent?state=st-" + account["id"], state="st-" + account["id"])

    def finish_auth(self, account, callback):
        if not isinstance(callback, dict) or callback.get("code") != "good":
            raise contract.AuthExpired("the sign-in was cancelled or the code was wrong")
        grant = callback.get("grant", ["search", "read", "list_changes"])
        return AccountInfo(identity=callback.get("identity", "someone@example.com"), capabilities=grant,
                           scopes=("fake.readonly",),
                           secret={"refresh_token": "FAKE-REFRESH-" + account["id"] + "-s3cr3t"})

    def _check(self, method, account, secret):
        self.calls.append((method, account["id"]))
        if self.fail_next is not None:
            e, self.fail_next = self.fail_next, None
            raise e
        if account["id"] in self.fail_for:
            raise self.fail_for.pop(account["id"])
        if not (isinstance(secret, dict) and secret.get("refresh_token", "").startswith("FAKE-REFRESH-")):
            raise contract.AuthExpired("token rejected"
                                       + (f": {secret}" if self.leak_secret_in_error else ""))

    def health(self, account, secret):
        self._check("health", account, secret)
        return Health(Status.OK, "")

    def disconnect(self, account, secret):
        self.calls.append(("disconnect", account["id"]))
        self.revoked.append(account["id"])

    def _result(self, account, m):
        return Result(ref=SourceRef(self.provider_id, account["id"], m["id"], "message"), title=m["subject"],
                      snippet=m["body"], timestamp=m.get("date"), url=f"https://fake.invalid/m/{m['id']}",
                      participants=(m.get("from", ""),), account_label=account["label"],
                      group_key=m.get("message_id"))

    def search(self, account, secret, query, *, limit, since=None, until=None):
        self._check("search", account, secret)
        if self.delay_for.get(account["id"]):
            time.sleep(self.delay_for[account["id"]])
        words = query.lower().split()
        box = self.mail.get(account.get("identity"), [])
        hits = [m for m in box if all(w in (m["subject"] + " " + m["body"]).lower() for w in words)]
        return [self._result(account, m) for m in hits][:limit]

    def get(self, account, secret, ref):
        self._check("get", account, secret)
        for m in self.mail.get(account.get("identity"), []):
            if m["id"] == ref.external_id:
                return self._result(account, m)
        raise contract.NotFound("no such message")

    def changes_since(self, account, secret, cursor):
        self._check("changes_since", account, secret)
        box = self.mail.get(account.get("identity"), [])
        start = int(cursor) if cursor else 0
        refs = [SourceRef(self.provider_id, account["id"], m["id"], "message") for m in box[start:]]
        return Changes(refs=refs, cursor=str(len(box)))


class FakeNoAuthConnector(contract.Connector):
    """A search-only connector with nothing to sign in to (like an export
    folder): proves undeclared capabilities are refused, not faked."""
    provider_id = "fake-export"
    display_name = "Fake export folder (tests only)"
    capabilities = frozenset({Capability.SEARCH})
    auth_kind = "export-file"

    def search(self, account, secret, query, *, limit, since=None, until=None):
        return [Result(ref=SourceRef(self.provider_id, account["id"], "file-1", "note"), title="Exported note",
                       snippet="hello " + query, account_label=account["label"])][:limit]


def contract_tests(connector, account, secret, query, check):
    """The shared suite. `account` is a connected account dict for this
    connector, `secret` its credential, `query` a search known to return at
    least one result. `check(label, ok)` reports each assertion."""
    name = connector.provider_id
    check(f"[{name}] passes check_connector()", contract.check_connector(connector) == [])
    d = connector.describe()
    check(f"[{name}] describe() names id, capabilities, auth kind and scopes",
          d["provider"] == name and d["capabilities"] and d["auth_kind"] in contract.AUTH_KINDS
          and isinstance(d["scopes"], dict))
    check(f"[{name}] declares no write/send/delete", not (connector.capabilities & contract.GATED))
    h = connector.health(dict(account), secret)
    check(f"[{name}] health() returns a Health", isinstance(h, Health))
    for cap, method in contract.METHOD_FOR.items():
        if cap in connector.capabilities:
            continue
        try:
            if method == "search":
                connector.search(dict(account), secret, query, limit=1)
            elif method == "get":
                connector.get(dict(account), secret, SourceRef(name, account["id"], "x", "message"))
            else:
                connector.changes_since(dict(account), secret, None)
            check(f"[{name}] undeclared {cap.value} raises Unsupported", False)
        except contract.Unsupported:
            check(f"[{name}] undeclared {cap.value} raises Unsupported", True)
    if Capability.SEARCH in connector.capabilities:
        rs = connector.search(dict(account), secret, query, limit=5)
        check(f"[{name}] search returns Results", bool(rs) and all(isinstance(r, Result) for r in rs))
        check(f"[{name}] each result points at this provider and account",
              all(r.ref.provider == name and r.ref.account_id == account["id"] for r in rs))
        check(f"[{name}] results are external originals with a bounded snippet",
              all(r.authority == "external-original" and len(r.snippet) <= contract.SNIPPET_MAX for r in rs))
        check(f"[{name}] search respects limit", len(connector.search(dict(account), secret, query, limit=1)) <= 1)
        if Capability.READ in connector.capabilities and rs:
            again = connector.get(dict(account), secret, rs[0].ref)
            check(f"[{name}] get(ref) returns the same record", isinstance(again, Result) and again.ref == rs[0].ref)
    if Capability.READ in connector.capabilities:
        try:
            connector.get(dict(account), secret, SourceRef(name, account["id"], "no-such-id-xyz", "message"))
            check(f"[{name}] a missing record raises NotFound", False)
        except contract.NotFound:
            check(f"[{name}] a missing record raises NotFound", True)
    if Capability.LIST_CHANGES in connector.capabilities:
        ch = connector.changes_since(dict(account), secret, None)
        check(f"[{name}] changes_since returns Changes with a cursor", isinstance(ch, Changes) and ch.cursor)
