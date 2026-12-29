# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The node's connection: fetched once in beginGlobal, its key on the client, the client closed at the end.

The IGlobal runs on the test stand-in server (``rocketlib.testing.credentials``),
with LangChain's ``ChatOpenAI`` replaced by a recorder, so nothing is sent.
"""

import sys
import types
from pathlib import Path

import pytest
from rocketlib.testing.credentials import CredentialRefused, StandInServer

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_openai_api import IGlobal as node_global  # noqa: E402
from llm_openai_api import openai_client as node_chat  # noqa: E402

_LOGICAL_TYPE = 'rocketride.llm_openai_api'
_TYPE = 'openai_compatible'
_CONFIG = {'model': 'any-model', 'modelTotalTokens': 200000, 'modelOutputTokens': 4096}

#: The key of the node's connection, as the stand-in serves it
_KEY = 'sk-test-connection-key'  # gitleaks:allow


class _ChatOpenAI:
    """Stand-in for LangChain's ``ChatOpenAI``: records what it was built with."""

    built: list = []

    def __init__(self, **kwargs):
        self.kwargs = kwargs
        _ChatOpenAI.built.append(self)


def _node(monkeypatch, server, logical_type=_LOGICAL_TYPE, config=_CONFIG):
    """The node's IGlobal on the stand-in server, with the recorder for the SDK."""
    _ChatOpenAI.built = []
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda requirements: None))
    monkeypatch.setattr(node_chat, 'ChatOpenAI', _ChatOpenAI)
    monkeypatch.setattr(node_global.IGlobal, 'server', server)
    node = node_global.IGlobal()
    node.glb = types.SimpleNamespace(logicalType=logical_type, connConfig=dict(config))
    node.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(bag={}))
    return node


def test_the_nebius_preset_fetches_its_nebius_key_for_the_nebius_api(monkeypatch):
    server = StandInServer({'nebius': {'apikey': _KEY}}, scopes={'nebius': {'model': '*'}})
    node = _node(monkeypatch, server, 'rocketride.llm_nebius', {'model': 'meta-llama/Llama-3.3-70B-Instruct'})

    node.beginGlobal()
    (llm,) = _ChatOpenAI.built
    node.endGlobal()

    assert server.fetches == ['nebius']
    assert llm.kwargs['api_key'] == _KEY
    assert llm.kwargs['base_url'] == node_chat.NEBIUS_URL
    assert llm.kwargs['http_client'].is_closed
    async_client = llm.kwargs['http_async_client']
    assert async_client.trust_env is False and async_client.is_closed, 'its own async client, closed with it'


def test_a_server_that_takes_no_key_is_sent_the_dummy_one(monkeypatch):
    server = StandInServer({_TYPE: {'url': 'http://localhost:11434/v1'}}, scopes={_TYPE: {'model': '*'}})
    node = _node(monkeypatch, server)

    node.beginGlobal()
    (llm,) = _ChatOpenAI.built
    node.endGlobal()

    assert llm.kwargs['api_key'] == node_chat.KEYLESS_API_KEY


def test_the_key_is_fetched_once_reaches_the_client_and_the_client_is_closed_at_the_end(monkeypatch):
    server = StandInServer(
        {_TYPE: {'apikey': _KEY, 'url': 'http://localhost:11434/v1'}}, scopes={_TYPE: {'model': '*'}}
    )
    node = _node(monkeypatch, server)

    node.beginGlobal()
    (llm,) = _ChatOpenAI.built
    node.endGlobal()

    assert server.fetches == [_TYPE], 'one fetch, in beginGlobal'
    assert llm.kwargs['api_key'] == _KEY
    assert llm.kwargs['base_url'] == 'http://localhost:11434/v1'
    assert llm.kwargs['http_client'].is_closed, 'endGlobal closed the client'
    async_client = llm.kwargs['http_async_client']
    assert async_client.trust_env is False and async_client.is_closed, 'its own async client, closed with it'


def test_both_clients_trust_the_connections_ca_beside_the_usual_roots_and_are_built_as_before_without_one(monkeypatch):
    """A connection's CA reaches both clients' contexts beside certifi's roots; with none, neither is given one."""
    from test._operator_ca import common_names, no_operator_ca, private_ca

    # No operator CA, so a connection with no CA builds its clients with httpx's own roots, as before
    no_operator_ca(monkeypatch)
    built = []

    def recorded(real):
        """The SDK's client factory, keeping the keywords of every client it builds."""

        def build(**kwargs):
            built.append(kwargs)
            return real(**kwargs)

        return build

    monkeypatch.setattr(node_chat, 'DefaultHttpxClient', recorded(node_chat.DefaultHttpxClient))
    monkeypatch.setattr(node_chat, 'DefaultAsyncHttpxClient', recorded(node_chat.DefaultAsyncHttpxClient))
    ca = private_ca('OpenAI-compatible connection test CA')
    for fields in ({'url': 'https://llm.corp.example/v1', 'caCertificate': ca}, {'url': 'https://llm.corp.example/v1'}):
        node = _node(monkeypatch, StandInServer({_TYPE: fields}, scopes={_TYPE: {'model': '*'}}))
        node.beginGlobal()
        node.endGlobal()

    with_ca, without = built[:2], built[2:]
    for kwargs in with_ca:
        trusted = common_names(kwargs['verify'])
        assert 'OpenAI-compatible connection test CA' in trusted and len(trusted) > 1
    assert [sorted(kwargs) for kwargs in without] == [['cookies', 'trust_env']] * 2


def test_the_node_starts_with_no_model_and_each_call_names_its_own(monkeypatch):
    """A pipeline many callers share sets no model: the node starts on its connection alone, and one client serves every model a call names."""
    server = StandInServer(
        {_TYPE: {'apikey': _KEY, 'url': 'http://localhost:11434/v1'}}, scopes={_TYPE: {'model': '*'}}
    )
    node = _node(monkeypatch, server, config={})

    node.beginGlobal()
    try:
        (llm,) = _ChatOpenAI.built
        calls = [node._chat.resolve_call({'model': name}) for name in ('model-a', 'org/model-b')]
        assert [call.model for call in calls] == ['model-a', 'org/model-b']
        assert _ChatOpenAI.built == [llm], 'every model a call names runs on the one client the start built'
        with pytest.raises(ValueError, match='No model'):
            node._chat.resolve_call({})
    finally:
        node.endGlobal()


def test_a_refused_fetch_fails_begin_global(monkeypatch):
    server = StandInServer(
        {_TYPE: {'apikey': _KEY, 'url': 'http://localhost:11434/v1'}}, scopes={_TYPE: {'model': '*'}}
    )
    server.refuse(_TYPE, 'not_chosen', 'No connection is chosen for this node')
    node = _node(monkeypatch, server)

    with pytest.raises(CredentialRefused, match='No connection is chosen'):
        node.beginGlobal()
    assert _ChatOpenAI.built == []


class _FailingChatOpenAI(_ChatOpenAI):
    """Stand-in for a ``ChatOpenAI`` whose construction fails once it has been given the chat's clients."""

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        raise RuntimeError('the chat could not be built')


def test_a_failed_start_closes_both_clients(monkeypatch):
    """The chat fails to build after its clients exist: no endGlobal follows a failed start, so the chat closes them."""
    node = _node(
        monkeypatch,
        StandInServer({_TYPE: {'apikey': _KEY, 'url': 'http://localhost:11434/v1'}}, scopes={_TYPE: {'model': '*'}}),
    )
    monkeypatch.setattr(node_chat, 'ChatOpenAI', _FailingChatOpenAI)

    with pytest.raises(RuntimeError, match='could not be built'):
        node.beginGlobal()

    (llm,) = _ChatOpenAI.built
    assert llm.kwargs['http_client'].is_closed, 'the failed start left its client open'
    assert llm.kwargs['http_async_client'].is_closed, 'the failed start left its async client open'


def test_a_failed_async_client_closes_the_client_built_before_it(monkeypatch):
    """The async client fails to build after the sync one exists: the failed start closes the sync client."""
    built = []
    real = node_chat.DefaultHttpxClient

    def recorded(**kwargs):
        """The SDK's client factory, keeping every client it builds."""
        client = real(**kwargs)
        built.append(client)
        return client

    def refused(**kwargs):
        """An async client that cannot be built."""
        raise RuntimeError('the async client could not be built')

    monkeypatch.setattr(node_chat, 'DefaultHttpxClient', recorded)
    monkeypatch.setattr(node_chat, 'DefaultAsyncHttpxClient', refused)
    node = _node(
        monkeypatch,
        StandInServer({_TYPE: {'apikey': _KEY, 'url': 'http://localhost:11434/v1'}}, scopes={_TYPE: {'model': '*'}}),
    )

    with pytest.raises(RuntimeError, match='async client could not be built'):
        node.beginGlobal()

    (client,) = built
    assert client.is_closed, 'the failed start left its client open'
    assert _ChatOpenAI.built == [], 'a chat was built without its async client'


def test_the_client_sets_an_explicit_request_timeout(monkeypatch):
    """ChatOpenAI gets an explicit timeout so LangChain does not forward timeout=None to the OpenAI SDK."""
    real_chat_cls = node_chat.ChatOpenAI
    server = StandInServer({_TYPE: {'apikey': _KEY, 'url': 'http://localhost:11434/v1'}})
    node = _node(monkeypatch, server)

    node.beginGlobal()
    try:
        (llm,) = _ChatOpenAI.built
        assert llm.kwargs['timeout'] == node_chat.REQUEST_TIMEOUT
        assert (llm.kwargs['timeout'].connect, llm.kwargs['timeout'].read) == (5.0, 60.0)
        real_llm = real_chat_cls(**llm.kwargs)
        assert real_llm.root_client.timeout == node_chat.REQUEST_TIMEOUT
        assert real_llm.root_async_client.timeout == node_chat.REQUEST_TIMEOUT
    finally:
        node.endGlobal()


def test_timeout_error_maps_to_timed_out_message(monkeypatch):
    """APITimeoutError is mapped before APIError so callers see a timeout message instead of a generic error."""
    import httpx
    import openai

    server = StandInServer({_TYPE: {'apikey': _KEY, 'url': 'http://localhost:11434/v1'}})
    node = _node(monkeypatch, server)

    node.beginGlobal()
    try:
        err = openai.APITimeoutError(request=httpx.Request('POST', 'http://localhost:11434/v1/chat/completions'))
        mapped = node._chat.map_exception(err)
        assert isinstance(mapped, ValueError)
        assert 'timed out' in str(mapped).lower()
    finally:
        node.endGlobal()


def test_openai_mock_exports_api_timeout_error():
    """The RR_MOCK openai stub defines APITimeoutError so openai_client imports cleanly when RR_MOCK is set."""
    import importlib.util
    from pathlib import Path

    mock_path = Path(__file__).resolve().parent.parent / 'mocks' / 'openai' / '__init__.py'
    spec = importlib.util.spec_from_file_location('_rr_mock_openai_check', mock_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert hasattr(mod, 'APITimeoutError')
    assert issubclass(mod.APITimeoutError, mod.APIConnectionError)


def test_the_node_imports_nothing_of_the_egress_proxy():
    for path in (NODES_SRC / 'llm_openai_api').glob('*.py'):
        source = path.read_text(encoding='utf-8')
        assert 'ai.credentials' not in source and 'egress_chat' not in source, path.name
