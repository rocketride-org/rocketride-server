# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Lifecycle & connection tests for tool_workos ``IGlobal`` (no network)."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any, List
from unittest.mock import MagicMock

import httpx
import pytest

_NODES_SRC = Path(__file__).resolve().parents[2] / 'src'
if str(_NODES_SRC) not in sys.path:
    sys.path.insert(0, str(_NODES_SRC))

KEY = 'sk_test_mock_connection_key'  # gitleaks:allow
CLIENT_ID = 'client_mock_connection_id'


class _FakeCredentialRefused(RuntimeError):
    pass


class _FakeServer:
    def __init__(self, fields: dict[str, Any], *, refuse: str | None = None):
        self._fields = fields
        self._refuse = refuse
        self.fetches: List[str] = []

    def credentials(self, cred_type: str):
        self.fetches.append(cred_type)
        if self._refuse:
            raise _FakeCredentialRefused(self._refuse)
        obj = MagicMock()
        obj.fields = dict(self._fields)
        return obj


class _FakeClient:
    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False

    def close(self):
        self.closed = True


def _load_iglobal():
    added: List[str] = []

    def _put(name: str, mod: Any) -> None:
        if name not in sys.modules:
            sys.modules[name] = mod
            added.append(name)

    try:
        importlib.import_module('rocketlib')
    except ModuleNotFoundError:
        rl = MagicMock()
        rl.IGlobalBase = object
        _put('rocketlib', rl)

    try:
        importlib.import_module('ai.common.egress_chat')
    except ModuleNotFoundError:
        ec = MagicMock()
        ec.sanitize_provider_message = lambda s, **kw: str(s)
        _put('ai', MagicMock())
        _put('ai.common', MagicMock())
        _put('ai.common.egress_chat', ec)

    try:
        importlib.import_module('ai.common.utils')
    except ModuleNotFoundError:
        utils = MagicMock()
        utils.no_cookies = lambda: httpx.Cookies()
        _put('ai', MagicMock())
        _put('ai.common', MagicMock())
        _put('ai.common.utils', utils)

    try:
        importlib.import_module('ai.common.utils.outbound')
    except ModuleNotFoundError:
        outbound = MagicMock()
        outbound.httpx_kwargs = lambda: {'trust_env': False}
        _put('ai.common.utils.outbound', outbound)

    try:
        return importlib.import_module('nodes.tool_workos.IGlobal')
    finally:
        for name in added:
            sys.modules.pop(name, None)


def _make_iglobal(monkeypatch, server, cfg: dict[str, Any] | None = None):
    module = _load_iglobal()
    monkeypatch.setattr(httpx, 'Client', _FakeClient)
    # ``server`` and ``config`` are properties on the real engine base class.
    monkeypatch.setattr(module.IGlobal, 'server', server, raising=False)
    monkeypatch.setattr(
        module.IGlobal,
        'config',
        cfg if cfg is not None else {'readOnly': True, 'organizations': 'org_1, org_2', 'maxResults': 15},
        raising=False,
    )
    return module.IGlobal()


def test_begin_and_end_global_build_and_close_client(monkeypatch):
    server = _FakeServer({'apiKey': KEY, 'clientId': CLIENT_ID})
    ig = _make_iglobal(monkeypatch, server)

    # Ensure deferred imports inside beginGlobal succeed even without engine installed.
    added: List[str] = []
    if 'ai.common.utils' not in sys.modules:
        utils = MagicMock()
        utils.no_cookies = lambda: httpx.Cookies()
        outbound = MagicMock()
        outbound.httpx_kwargs = lambda: {'trust_env': False}
        for name, mod in [
            ('ai', MagicMock()),
            ('ai.common', MagicMock()),
            ('ai.common.utils', utils),
            ('ai.common.utils.outbound', outbound),
        ]:
            if name not in sys.modules:
                sys.modules[name] = mod
                added.append(name)

    try:
        ig.beginGlobal()
        http_client = ig._http
        workos_client = ig._workos
        ig.endGlobal()
    finally:
        for name in added:
            sys.modules.pop(name, None)

    assert server.fetches == ['workos']
    assert http_client is not None
    assert http_client.closed is True
    assert ig._http is None
    assert ig._workos is None
    assert http_client.kwargs['base_url'] == 'https://api.workos.com'
    assert http_client.kwargs['headers'] == {'Authorization': f'Bearer {KEY}'}
    assert workos_client.environment == 'staging'
    assert workos_client.client_id == CLIENT_ID
    assert workos_client.allowed_orgs == frozenset({'org_1', 'org_2'})
    assert workos_client.max_results == 15
    assert workos_client.read_only is True


def test_begin_global_refused_connection_fails_start(monkeypatch):
    server = _FakeServer({'apiKey': KEY, 'clientId': CLIENT_ID}, refuse='No connection is chosen')
    ig = _make_iglobal(monkeypatch, server)

    added: List[str] = []
    if 'ai.common.utils' not in sys.modules:
        for name, mod in [
            ('ai', MagicMock()),
            ('ai.common', MagicMock()),
            ('ai.common.utils', MagicMock()),
            ('ai.common.utils.outbound', MagicMock()),
        ]:
            if name not in sys.modules:
                sys.modules[name] = mod
                added.append(name)

    try:
        with pytest.raises(_FakeCredentialRefused, match='No connection is chosen'):
            ig.beginGlobal()
    finally:
        for name in added:
            sys.modules.pop(name, None)

    assert ig._http is None
    assert ig._workos is None


def test_begin_global_rejects_missing_api_key_or_client_id(monkeypatch):
    server = _FakeServer({'apiKey': '', 'clientId': CLIENT_ID})
    ig = _make_iglobal(monkeypatch, server)

    added: List[str] = []
    if 'ai.common.utils' not in sys.modules:
        for name, mod in [
            ('ai', MagicMock()),
            ('ai.common', MagicMock()),
            ('ai.common.utils', MagicMock()),
            ('ai.common.utils.outbound', MagicMock()),
        ]:
            if name not in sys.modules:
                sys.modules[name] = mod
                added.append(name)

    try:
        with pytest.raises(ValueError, match='API key'):
            ig.beginGlobal()
    finally:
        for name in added:
            sys.modules.pop(name, None)


def test_node_does_not_import_egress_proxy_or_read_env():
    node_dir = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'tool_workos'
    for path in node_dir.glob('*.py'):
        text = path.read_text(encoding='utf-8')
        assert 'ai.credentials' not in text, path.name
        assert 'os.environ' not in text, path.name
        assert 'os.getenv' not in text, path.name
