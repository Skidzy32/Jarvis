"""
apps/registry.py -- 5.6.0: the provider registry.

Mirrors skills.py: a connector is registered once (by its module, at import)
and everything else finds it by id. The Jarvis core only ever asks
`get(provider_id)` / `require(provider_id)`; it never imports a provider
module itself, so adding a provider is one file plus one register() line.

register() refuses a connector that breaks the contract (see
contract.check_connector), including any that declares write/send/delete,
until approval-tier enforcement exists.

No provider is registered in 5.6.0. Standard library only.
"""

import threading

from apps import contract

_REGISTRY = {}
_LOCK = threading.Lock()


class RegistrationError(ValueError):
    pass


def register(connector):
    """Registers a Connector instance (or class, which is instantiated with no
    arguments). Re-registering the same class under the same id is a no-op;
    a different connector claiming a taken id is refused."""
    if isinstance(connector, type):
        connector = connector()
    problems = contract.check_connector(connector)
    if problems:
        raise RegistrationError(f"{type(connector).__name__}: " + "; ".join(problems))
    with _LOCK:
        existing = _REGISTRY.get(connector.provider_id)
        if existing is not None and type(existing) is not type(connector):
            raise RegistrationError(f"provider id {connector.provider_id!r} is already taken "
                                    f"by {type(existing).__name__}")
        if existing is None:
            _REGISTRY[connector.provider_id] = connector
        return _REGISTRY[connector.provider_id]


def unregister(provider_id):
    """For tests and for a provider module that fails to load. Accounts that
    used it stay on disk and read as 'unavailable'; nothing is deleted."""
    with _LOCK:
        return _REGISTRY.pop(provider_id, None) is not None


def get(provider_id):
    """The Connector for `provider_id`, or None."""
    return _REGISTRY.get(provider_id)


def require(provider_id):
    """The Connector for `provider_id`, or ProviderUnavailable."""
    c = _REGISTRY.get(provider_id)
    if c is None:
        raise contract.ProviderUnavailable(f"no connector for {provider_id!r} is installed in this Jarvis")
    return c


def list_providers():
    """Every registered provider's description, sorted by id."""
    return [c.describe() for _, c in sorted(_REGISTRY.items())]


def providers_with(capability):
    """Ids of the providers that declare `capability`."""
    cap = contract.Capability(capability)
    return sorted(pid for pid, c in _REGISTRY.items() if cap in c.capabilities)
