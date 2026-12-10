"""
apps/ -- 5.6.0/5.6.1: the Applications (integrations) foundation.

The provider-independent part of Jarvis's connectors, per
and:

  contract.py     what every connector is and returns (Connector, Capability,
                  SourceRef, Result, Health, typed errors)
  registry.py     the provider registry (connector classes registered once,
                  like skills.py)
  accounts.py     the account registry: several accounts per provider, label,
                  purposes, groups, one main per provider. No secrets.
  tokens.py       the credential store, kept apart from accounts.json,
                  config.json and notes/ (DPAPI-encrypted on Windows)
  connections.py  the one gate every connector call goes through: account and
                  capability checks, health/lifecycle, typed errors, the
                  activity trail
  router.py       5.6.1: which accounts a search goes to (deterministic rules,
                  no model, never widens silently)
  search.py       5.6.1: one search across the chosen accounts: partial
                  failures, dedupe by identity, linking without merging
  privacy.py      5.6.1: the privacy gate -- the only way external text may be
                  prepared for, and rendered to, a model
  routes.py       the /apps/* JSON routes server.py hands over to
  testing.py      FakeConnector and the shared contract_tests() suite (tests only)

No real provider is registered yet (Gmail is 5.6.2). The Jarvis core imports only this
package's generic modules, never a provider module. Standard library only.
"""
