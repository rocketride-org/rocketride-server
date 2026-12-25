# =============================================================================
# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
The async HTTP clients the LLM, vision and embedding SDKs hold read nothing from the environment, and close.

Each node builds its SDK client on an HTTP client of its own with
``trust_env=False``, so no proxy, CA bundle or ``.netrc`` comes from the
engine's environment. The SDKs build an async HTTP client as well, for their
async calls, and left alone they build it trusting the environment. Each node
here gives the SDK an async client of its own (or, for google-genai, has the
SDK build one with ``trust_env=False``), and closes it when the node ends.

Every node is started as the engine starts it: its IGlobal on a stand-in
server that serves the connection, with the real SDK. The test reads the async
client the SDK itself holds, checks that it trusts nothing from the
environment and verifies servers as the node's sync client does, ends the
node, and checks that the async client is closed. Nothing is sent: building
the clients opens no connection.
"""

import importlib
import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, NamedTuple, Tuple

import pytest

from rocketlib.testing.credentials import StandInServer

NODES_SRC = Path(__file__).resolve().parents[1] / 'src' / 'nodes'

#: The key every stand-in connection serves.
_KEY = 'sk-test-connection-key'  # gitleaks:allow


def _openai(chat: Any) -> Tuple[Any, List[Any]]:
    """ChatOpenAI's sync HTTP client, and the async one its AsyncOpenAI client sends through."""
    return chat._llm.root_client._client, [chat._llm.root_async_client._client]


def _xai(chat: Any) -> Tuple[Any, List[Any]]:
    """ChatXAI builds two AsyncOpenAI clients: both send through the async client."""
    llm = chat._llm
    return llm.root_client._client, [llm.root_async_client._client, llm.async_client._client._client]


def _anthropic(chat: Any) -> Tuple[Any, List[Any]]:
    """ChatAnthropic's sync HTTP client, and the async one its AsyncAnthropic client sends through."""
    return chat._llm._client._client, [chat._llm._async_client._client]


def _mistral(chat: Any) -> Tuple[Any, List[Any]]:
    """The Mistral SDK's sync and async HTTP clients."""
    configuration = chat._client.sdk_configuration
    return configuration.client, [configuration.async_client]


def _gemini(chat: Any) -> Tuple[Any, List[Any]]:
    """The google-genai client's sync and async HTTP clients, both built by the SDK."""
    api = chat._client._api_client
    return api._httpx_client, [api._async_httpx_client]


class _Case(NamedTuple):
    """One node: its folder, its logical type, its connection, its config, where its chat lives and its clients."""

    folder: str
    logical_type: str
    credentials: Dict[str, Dict[str, Any]]
    config: Dict[str, Any]
    chat: str
    clients: Callable[[Any], Tuple[Any, List[Any]]]


CASES = [
    _Case('llm_openai', 'rocketride.llm_openai', {'openai': {'apikey': _KEY}}, {'model': 'gpt-4o'}, '_chat', _openai),
    _Case(
        'llm_deepseek',
        'rocketride.llm_deepseek',
        {'deepseek': {'apikey': _KEY}},
        {'model': 'deepseek-chat'},
        '_chat',
        _openai,
    ),
    _Case(
        'llm_glm',
        'rocketride.llm_glm',
        {'zai': {'apikey': _KEY, 'region': 'china'}},
        {'model': 'glm-5.2'},
        '_chat',
        _openai,
    ),
    _Case(
        'llm_kimi',
        'rocketride.llm_kimi',
        {'moonshot': {'apikey': _KEY, 'region': 'china'}},
        {'model': 'kimi-k2.6'},
        '_chat',
        _openai,
    ),
    _Case(
        'llm_minimax',
        'rocketride.llm_minimax',
        {'minimax': {'apikey': _KEY, 'region': 'china'}},
        {'model': 'MiniMax-M2'},
        '_chat',
        _openai,
    ),
    _Case(
        'llm_baidu_qianfan',
        'rocketride.llm_baidu_qianfan',
        {'qianfan': {'apikey': _KEY, 'region': 'global'}},
        {'model': 'ernie-4.5-turbo-128k'},
        '_chat',
        _openai,
    ),
    _Case(
        'llm_gmi_cloud',
        'rocketride.llm_gmi_cloud',
        {'gmi': {'apikey': _KEY, 'deployment': 'my-deployment'}},
        {'model': 'deepseek-ai/DeepSeek-V3-0324'},
        '_chat',
        _openai,
    ),
    _Case(
        'llm_openai_api',
        'rocketride.llm_openai_api',
        {'openai_compatible': {'apikey': _KEY, 'url': 'http://127.0.0.1:11434/v1'}},
        {'model': 'any-model', 'modelTotalTokens': 200000, 'modelOutputTokens': 4096},
        '_chat',
        _openai,
    ),
    _Case(
        'llm_perplexity',
        'rocketride.llm_perplexity',
        {'perplexity': {'apikey': _KEY}},
        {'model': 'sonar'},
        '_chat',
        _openai,
    ),
    _Case(
        'llm_qwen',
        'rocketride.llm_qwen',
        {'dashscope': {'apikey': _KEY, 'url': 'https://dashscope-intl.aliyuncs.com/'}},
        {'model': 'qwen-flash'},
        '_chat',
        _openai,
    ),
    _Case(
        'llm_xai', 'rocketride.llm_xai', {'xai': {'apikey': _KEY}}, {'model': 'grok-4-1-fast-reasoning'}, '_chat', _xai
    ),
    _Case('llm_anthropic', 'rocketride.llm_anthropic', {'anthropic': {'apikey': _KEY}}, {}, '_chat', _anthropic),
    _Case(
        'llm_ollama',
        'rocketride.llm_ollama',
        {'ollama': {'serverbase': 'http://127.0.0.1:11434'}},
        {},
        '_chat',
        _openai,
    ),
    _Case(
        'llm_vision_ollama',
        'rocketride.image_vision_ollama',
        {'ollama': {'serverbase': 'http://127.0.0.1:11434'}},
        {},
        '_chat',
        _openai,
    ),
    _Case('llm_mistral', 'rocketride.llm_mistral', {'mistral': {'apikey': _KEY}}, {}, '_chat', _mistral),
    _Case(
        'llm_vision_mistral', 'rocketride.image_vision_mistral', {'mistral': {'apikey': _KEY}}, {}, '_chat', _mistral
    ),
    _Case(
        'llm_gemini',
        'rocketride.llm_gemini',
        {'google': {'credentialMode': 'apiKey', 'apikey': _KEY}},
        {},
        '_chat',
        _gemini,
    ),
    _Case(
        'llm_vision_gemini',
        'rocketride.image_vision_gemini',
        {'google': {'credentialMode': 'apiKey', 'apikey': _KEY}},
        {},
        '_chat',
        _gemini,
    ),
    _Case(
        'accessibility_describe',
        'rocketride.accessibility_describe',
        {'google': {'credentialMode': 'apiKey', 'apikey': _KEY}},
        {},
        'chat',
        _gemini,
    ),
]


def _iglobal(monkeypatch, folder: str, logical_type: str, server: StandInServer, config: Dict[str, Any]) -> Any:
    """The node's IGlobal, loaded as a package of its own, as the engine gives it its server, config and endpoint."""
    from rocketlib.process import ProcessApi

    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    node_dir = NODES_SRC / folder
    package = f'_{folder}_{uuid.uuid4().hex[:8]}'
    spec = importlib.util.spec_from_file_location(
        package, node_dir / '__init__.py', submodule_search_locations=[str(node_dir)]
    )
    monkeypatch.setitem(sys.modules, package, importlib.util.module_from_spec(spec))
    spec.loader.exec_module(sys.modules[package])
    cls = importlib.import_module(f'{package}.IGlobal').IGlobal
    monkeypatch.setattr(cls, 'server', server, raising=False)
    glb = cls()
    glb.glb = SimpleNamespace(
        controlId='c1', id='node_1', name='node_1', logicalType=logical_type, physicalType='python',
        capabilities=0, connConfig=dict(config),
    )  # fmt: skip
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    monkeypatch.setattr(cls, 'process', ProcessApi(), raising=False)
    return glb


def _trust(client: Any) -> Tuple[str, Any]:
    """
    What an httpx client's transport verifies servers with: its SSL context's kind and the roots it holds.

    A truststore context (the anthropic SDK's) asks the system at each handshake and lists no roots of its
    own, so its kind alone names it.
    """
    context = client._transport._pool._ssl_context
    try:
        roots = context.cert_store_stats()
    except NotImplementedError:
        roots = None
    return type(context).__qualname__, roots


@pytest.mark.parametrize('case', CASES, ids=[case.folder for case in CASES])
def test_the_sdk_async_client_reads_nothing_from_the_environment_and_closes_with_the_node(monkeypatch, case):
    glb = _iglobal(
        monkeypatch,
        case.folder,
        case.logical_type,
        StandInServer(case.credentials, scopes={kind: {'model': '*'} for kind in case.credentials}),
        case.config,
    )

    glb.beginGlobal()
    chat = getattr(glb, case.chat)
    sync_client, async_clients = case.clients(chat)

    for client in async_clients:
        assert client is not None, 'the SDK holds an async HTTP client'
        assert client.trust_env is False, 'the async client reads no proxy, CA bundle or .netrc from the environment'
        # The same trust as the node's sync client: the bundled roots for a public provider,
        # the system's store for a server of the user's own
        assert _trust(client) == _trust(sync_client)
        assert not client.is_closed

    glb.endGlobal()

    assert sync_client.is_closed, 'the node closed its sync client'
    for client in async_clients:
        assert client.is_closed, 'the node closed the async client when it ended'


def test_each_embedder_gets_an_async_client_of_its_own_and_closes_it(monkeypatch):
    glb = _iglobal(
        monkeypatch,
        'embedding_openai',
        'rocketride.embedding_openai',
        StandInServer({'openai': {'apikey': _KEY}}, scopes={'openai': {'model': '*'}}),
        {},
    )
    wrapper_module = importlib.import_module(type(glb).__module__.rsplit('.', 1)[0] + '.OpenAIEmbeddingWrapper')

    class _Embeddings(wrapper_module.OpenAIEmbeddings):
        """The real embedder, whose probe for its vector size answers here instead of asking OpenAI."""

        def embed_query(self, text: str) -> List[float]:
            return [0.0, 0.0, 0.0]

    monkeypatch.setattr(wrapper_module, 'OpenAIEmbeddings', _Embeddings)

    glb.beginGlobal()
    wrapper = glb.embedding
    assert wrapper.getVectorSize('text-embedding-3-small') == 3
    embedding = wrapper._models['text-embedding-3-small']['embedding']
    sync_client = embedding.client._client._client
    async_client = embedding.async_client._client._client

    assert async_client is embedding.http_async_client, "the SDK's async client is the embedder's own"
    assert async_client.trust_env is False
    assert _trust(async_client) == _trust(sync_client)

    glb.endGlobal()

    assert sync_client.is_closed and async_client.is_closed, "both of the embedder's clients closed when the node ended"


#: The chats that build both HTTP clients themselves, and the module each chat class is in.
_CHAT_MODULES = [
    'llm_anthropic/anthropic.py',
    'llm_baidu_qianfan/qianfan_client.py',
    'llm_deepseek/deepseek.py',
    'llm_glm/glm.py',
    'llm_gmi_cloud/gmi_cloud.py',
    'llm_kimi/kimi.py',
    'llm_minimax/minimax.py',
    'llm_ollama/ollama.py',
    'llm_openai/openai_client.py',
    'llm_openai_api/openai_client.py',
    'llm_perplexity/perplexity.py',
    'llm_qwen/qwen_client.py',
    'llm_xai/xai.py',
]


@pytest.mark.parametrize('module', _CHAT_MODULES)
def test_each_chat_closes_its_async_client_even_when_its_sync_close_fails(module):
    """Each chat's close() catches a failing sync close and closes the async client in ``finally``, so it never raises."""
    import ast

    tree = ast.parse((NODES_SRC / module).read_text(encoding='utf-8'))
    closes = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef) and node.name == 'close']
    assert closes, f'{module} has no close()'
    for close in closes:
        guarded = [
            stmt
            for stmt in close.body
            if isinstance(stmt, ast.Try)
            and any(isinstance(h.type, ast.Name) and h.type.id == 'Exception' for h in stmt.handlers)
            and any(
                isinstance(call, ast.Call) and getattr(call.func, 'id', None) == 'close_async_client'
                for final in stmt.finalbody
                for call in ast.walk(final)
            )
        ]
        assert guarded, (
            f"{module}: close() does not close the async client in a finally after catching the sync close's error"
        )


# =============================================================================
# The operator's outbound proxy and CA reach every SDK's own client
# =============================================================================

_PROXY = 'http://proxy.corp.example:3128'


def _server_setting(monkeypatch, *, proxy: str = '', ca: str = '') -> None:
    """The server's outbound setting for this test (none when both are empty), where every node imports it from."""
    from ._real_utils import real_utils

    outbound = real_utils('outbound')
    monkeypatch.setitem(sys.modules, 'ai.common.utils.outbound', outbound)
    monkeypatch.setattr(outbound, '_current', outbound.Outbound(proxy=proxy, ca_pem=ca) if (proxy or ca) else None)


def _built(monkeypatch, case: _Case) -> Tuple[Any, Any, List[Any]]:
    """The node begun on its connection: its IGlobal, its chat, and every HTTP client its SDK holds, sync first."""
    glb = _iglobal(
        monkeypatch,
        case.folder,
        case.logical_type,
        StandInServer(case.credentials, scopes={kind: {'model': '*'} for kind in case.credentials}),
        case.config,
    )
    glb.beginGlobal()
    chat = getattr(glb, case.chat)
    sync_client, async_clients = case.clients(chat)
    return glb, chat, [sync_client, *async_clients]


def _proxied(client: Any) -> bool:
    """Whether a client sends through a proxy: a mounted proxy transport."""
    return any(transport is not None for transport in client._mounts.values())


def _sending(client: Any) -> Any:
    """The transport that sends a provider's request: the proxy's mounted one when a proxy is set."""
    return client._transport_for_url(type(client._base_url)('https://provider.example/v1'))


def _shape(client: Any) -> Tuple[Any, Any, Any]:
    """What the SDK decided for a client besides its trust: its timeout and its sending pool's connection limits."""
    pool = _sending(client)._pool
    return client.timeout, pool._max_connections, pool._max_keepalive_connections


@pytest.mark.parametrize('case', CASES, ids=[case.folder for case in CASES])
def test_with_no_outbound_setting_no_sdk_client_sends_through_a_proxy(monkeypatch, case):
    _server_setting(monkeypatch)
    glb, _chat, clients = _built(monkeypatch, case)
    try:
        assert not any(_proxied(client) for client in clients)
    finally:
        glb.endGlobal()


@pytest.mark.parametrize('case', CASES, ids=[case.folder for case in CASES])
def test_with_an_outbound_proxy_and_ca_every_sdk_client_uses_both_and_keeps_its_timeout_and_limits(monkeypatch, case):
    from ._operator_ca import common_names, private_ca

    # The SDK's own timeout and limits, as the node builds its clients with no setting
    _server_setting(monkeypatch)
    glb, _chat, clients = _built(monkeypatch, case)
    before = [_shape(client) for client in clients]
    glb.endGlobal()

    _server_setting(monkeypatch, proxy=_PROXY, ca=private_ca('SDK test operator CA'))
    glb, chat, clients = _built(monkeypatch, case)
    try:
        for client in clients:
            assert _proxied(client), 'the client sends through the operator proxy'
            # The transport that sends a provider's request (the proxy's) verifies the provider with the CA
            assert 'SDK test operator CA' in common_names(_sending(client)._pool._ssl_context)
        assert [_shape(client) for client in clients] == before, 'the same timeout and limits as without a setting'
        if case.clients is _gemini:
            # google-genai's async calls go through its aiohttp session when aiohttp is installed: the request
            # arguments carry the same CA and the proxy as a URL
            api = chat._client._api_client
            arguments = getattr(api, '_async_client_session_request_args', None)
            if arguments is not None:
                assert 'SDK test operator CA' in common_names(arguments['ssl'])
                assert arguments['proxy'] == _PROXY
    finally:
        glb.endGlobal()
