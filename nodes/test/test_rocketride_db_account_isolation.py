# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The OSS Account stub's fixture leaves sys.modules as it found it: later tests get the real ai.account modules."""

import sys

import pytest

from . import test_rocketride_db as stub_tests


def test_the_account_stub_fixture_restores_the_modules_it_replaced(request, monkeypatch):
    import ai.account.base  # noqa: F401 - the real module, as a later test would import it

    real = {name: sys.modules.get(name) for name in ('ai', 'ai.account', 'ai.account.base', 'ai.account.oss')}
    fixture = (
        stub_tests.TestAccountStub.account_cls.__wrapped__
        if hasattr(stub_tests.TestAccountStub.account_cls, '__wrapped__')
        else None
    )
    if fixture is None:
        pytest.skip('the fixture function is not reachable on this pytest version')

    with monkeypatch.context() as patched:
        generator = fixture(stub_tests.TestAccountStub(), patched)
        next(generator)
        assert sys.modules['ai.account.base'] is not real['ai.account.base'], 'the stub is in place during the test'
        with pytest.raises(StopIteration):
            next(generator)
    for name, module in real.items():
        assert sys.modules.get(name) is module, f'{name} is the real module again'
