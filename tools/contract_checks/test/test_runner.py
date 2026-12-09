"""
Self-test for the runner against an in-memory stub module.

Verifies that ``verify_heavy_class`` evaluates a manifest's construct
expression with builtins locked to pure data constructors.
"""

from __future__ import annotations

import sys
import types

import pytest

from contract_checks.manifest import HeavyClass
from contract_checks.runner import verify_heavy_class


@pytest.fixture
def stub_module():
    """Install a fake third-party module in sys.modules for the duration of one test."""
    name = '_contract_checks_stub'

    class _Indexes:
        """SDK sub-namespace exposing ``.create`` and ``.delete``."""

        def create(self):
            """Stub: takes no real action."""

        def delete(self):
            """Stub: takes no real action."""

    class _Tasks:
        """SDK sub-namespace exposing ``.create``."""

        def create(self):
            """Stub: takes no real action."""

    class Client:
        """Stand-in for an SDK client class — instance attrs populated in __init__."""

        def __init__(self, api_key='x', **_kwargs):
            """Set the same instance attributes a real SDK client would."""
            self.api_key = api_key
            self.indexes = _Indexes()
            self.tasks = _Tasks()

        @staticmethod
        def class_level_method():
            """Stub: exists at class level, used by verify_class_attrs tests."""

    mod = types.ModuleType(name)
    mod.Client = Client
    mod.PUBLIC_FLAG = True
    sys.modules[name] = mod
    try:
        yield name
    finally:
        sys.modules.pop(name, None)


# pytest fixtures always shadow their fixture name inside test signatures —
# disable pylint's redefined-outer-name complaint for the rest of the module.
# pylint: disable=redefined-outer-name


def test_verify_heavy_class_construct_cannot_reach_dangerous_builtins(stub_module):
    """
    The construction eval runs with builtins locked to pure data constructors.
    A construct that reaches for ``open`` (or any non-whitelisted builtin)
    fails with a NameError-shaped construction error rather than executing it.
    """
    hc = HeavyClass(
        qualname=f'{stub_module}.Client',
        construct='Client(handle=open("/etc/passwd"))',
        attr_chains=('indexes.create',),
    )
    result = verify_heavy_class(hc)
    assert not result.ok
    assert 'failed to construct' in result.message
