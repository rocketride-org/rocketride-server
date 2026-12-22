# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Mistral Vision node fetches its ``mistral`` connection once, in beginGlobal, and builds its client."""

import importlib
import importlib.util
import sys
import traceback
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from rocketlib.testing.credentials import CredentialRefused, StandInServer

NODE_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_vision_mistral'

#: The key of the node's Mistral connection, as the stand-in server serves it
KEY = 'mistral-test-connection-key'  # gitleaks:allow

#: Every client the node built
BUILT: list = []

#: The part of a key the SDK echoes back; it must reach nothing the node shows.
MASKED = 'abc***xyz'

#: The token in the query of a URL the SDK names; it must reach nothing the node shows.
TOKEN = 'tok3nVALUE9'


class _Client:
    """Stand-in for the Mistral SDK client: records its arguments and its close (it leaves its context)."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        self.closed = False
        # The configuration the node turns the SDK's telemetry off on
        self.sdk_configuration = SimpleNamespace()
        BUILT.append(self)

    def __exit__(self, *_):
        self.closed = True


def _iglobal(monkeypatch, server):
    """The node's IGlobal, loaded as a package of its own, with ``server`` as its server."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    package = f'_llm_vision_mistral_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, NODE_DIR / '__init__.py', submodule_search_locations=[str(NODE_DIR)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    monkeypatch.setattr(importlib.import_module(f'{package}.mistral_vision'), 'Mistral', _Client)
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    cls.server = server
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='llm_1', name='llm_1', logicalType='rocketride.image_vision_mistral', physicalType='python',
        capabilities=0, connConfig={},
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    BUILT.clear()
    return glb


def test_the_key_is_fetched_once_and_the_client_closed_at_the_end(monkeypatch):
    server = StandInServer({'mistral': {'apikey': KEY}}, scopes={'mistral': {'model': '*'}})
    glb = _iglobal(monkeypatch, server)

    glb.beginGlobal()
    assert server.fetches == ['mistral'], 'one fetch, in beginGlobal'
    assert [client.kwargs['api_key'] for client in BUILT] == [KEY]
    # The SDK's telemetry is off on the client the node built, whatever the environment says
    assert BUILT[0].sdk_configuration.telemetry is False

    glb.endGlobal()
    assert BUILT[0].closed, 'endGlobal closed the client'
    async_client = BUILT[0].kwargs['async_client']
    assert async_client.trust_env is False and async_client.is_closed, 'the chat closed its own async client'


def test_a_refused_fetch_fails_begin_global(monkeypatch):
    server = StandInServer({'mistral': {'apikey': KEY}}, scopes={'mistral': {'model': '*'}})
    server.refuse('mistral', 'not_chosen', 'No connection is chosen for this node')
    glb = _iglobal(monkeypatch, server)

    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        glb.beginGlobal()
    assert BUILT == []


def test_a_client_that_fails_to_build_is_named_sanitized_and_unchained(monkeypatch):
    """The SDK's words for a client it cannot build reach the start's error with no key, URL or token, in any traceback."""
    glb = _iglobal(monkeypatch, StandInServer({'mistral': {'apikey': KEY}}, scopes={'mistral': {'model': '*'}}))
    package = type(glb).__module__.rpartition('.')[0]

    def refuse_to_build(**kwargs):
        """The Mistral SDK refusing to build, its text naming a masked key and a URL with a token."""
        raise RuntimeError(
            f'Could not build a client for key sk-{MASKED}: see https://console.mistral.ai/api-keys?token={TOKEN} now.'
        )

    monkeypatch.setattr(importlib.import_module(f'{package}.mistral_vision'), 'Mistral', refuse_to_build)

    with pytest.raises(ValueError) as raised:
        glb.beginGlobal()

    error = raised.value
    said = str(error)
    rendered = ''.join(traceback.format_exception(type(error), error, error.__traceback__))
    shown = [part for part in (MASKED, TOKEN, 'console.mistral.ai') if part in said or part in rendered]
    assert (
        said.startswith('Failed to initialize Mistral AI client (RuntimeError): ')
        and 'Could not build a client' in said
    ), said
    assert error.__cause__ is None and error.__suppress_context__ is True
    assert shown == [], rendered


def test_the_fallback_sentence_for_a_call_error_is_sanitized(monkeypatch):
    """The node's own fallback for an answer it has no sentence for keeps no key, address or token."""
    glb = _iglobal(monkeypatch, StandInServer({'mistral': {'apikey': KEY}}, scopes={'mistral': {'model': '*'}}))
    glb.beginGlobal()
    try:
        said = glb._chat._format_user_error(
            f'Unexpected answer for key sk-{MASKED} from https://api.mistral.ai/v1/chat?token={TOKEN}'
        )
    finally:
        glb.endGlobal()
    assert said.startswith('Mistral Vision API error: '), said
    assert [part for part in (MASKED, TOKEN, 'api.mistral.ai') if part in said] == [], said


def test_an_inference_warning_keeps_no_key_or_address():
    """The per-chunk warning passes the error's text through the shared sanitizer."""
    source = (NODE_DIR / 'IInstance.py').read_text(encoding='utf-8')
    (line,) = [line for line in source.splitlines() if 'inference failed for chunk' in line]
    assert 'sanitize_provider_message(str(e))' in line, line


def test_the_node_imports_nothing_of_the_egress_proxy():
    """Nothing of the egress proxy; from ``egress_chat`` only the provider-message sanitizer."""
    for path in NODE_DIR.glob('*.py'):
        source = path.read_text(encoding='utf-8')
        assert 'ai.credentials' not in source, path.name
        named = [line.strip() for line in source.splitlines() if 'egress_chat' in line]
        assert all(line == 'from ai.common.egress_chat import sanitize_provider_message' for line in named), path.name


def test_a_failed_start_whose_sync_close_also_fails_raises_the_starts_own_error(monkeypatch):
    """The client cannot be built and the sync HTTP client's close fails too: the start's sanitized error goes up."""
    import httpx2

    glb = _iglobal(monkeypatch, StandInServer({'mistral': {'apikey': KEY}}, scopes={'mistral': {'model': '*'}}))
    package = type(glb).__module__.rpartition('.')[0]
    module = importlib.import_module(f'{package}.mistral_vision')
    built = {}

    def refuse_to_build(**kwargs):
        """The Mistral SDK refusing to build, after it was handed the chat's clients."""
        built.update(kwargs)
        raise RuntimeError('Could not build a client')

    def failing_close(self):
        """A sync close that fails with a provider-like text."""
        raise OSError(f'reset by https://api.mistral.ai/?token={TOKEN}')

    warned = []
    monkeypatch.setattr(module, 'Mistral', refuse_to_build)
    monkeypatch.setattr(module, 'warning', lambda message, *a, **kw: warned.append(str(message)), raising=False)
    monkeypatch.setattr(httpx2.Client, 'close', failing_close)

    with pytest.raises(ValueError) as raised:
        glb.beginGlobal()

    assert str(raised.value).startswith('Failed to initialize Mistral AI client (RuntimeError): '), raised.value
    assert built['async_client'].is_closed, 'a failing sync close left the async client open'
    assert warned == ['Closing an HTTP client failed: OSError']
