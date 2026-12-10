"""
apps/providers.py -- 5.6.2: which real providers this Jarvis installs.

One line per provider. load() registers each with apps/registry.py; a
provider that fails to import or register is skipped and reported (in
diag), so a broken connector can never stop Jarvis's notes, capture, galaxy
or reviews from working. Called once by apps/routes.py, which server.py
imports. Tests register their own instances instead.
"""

import importlib

from apps import registry

INSTALLED = (("gmail", "GmailConnector"),)

LOAD_ERRORS = {}


def load():
    for module, cls in INSTALLED:
        try:
            registry.register(getattr(importlib.import_module("apps." + module), cls))
            LOAD_ERRORS.pop(module, None)
        except Exception as e:                                     # noqa: BLE001 -- never break Jarvis
            LOAD_ERRORS[module] = type(e).__name__
    return dict(LOAD_ERRORS)
