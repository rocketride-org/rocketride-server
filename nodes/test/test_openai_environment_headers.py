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
No organization, project or extra header from the engine's environment rides on an OpenAI-family node's requests.

The openai SDK turns ``OPENAI_ORG_ID`` into an ``OpenAI-Organization`` header,
``OPENAI_PROJECT_ID`` into an ``OpenAI-Project`` header, and
``OPENAI_CUSTOM_HEADERS`` into headers sent after the key's ``Authorization``
(so it can replace it); LangChain's OpenAI classes take the organization from
``OPENAI_ORGANIZATION`` as well. Each would go, with the caller's key, to the
server the connection names.

Every node here is started as the engine starts it, with those variables set:
its IGlobal on a stand-in server that serves the connection, with the real
SDK and LangChain classes. Then every openai client the chat holds (the ones
LangChain built, the chat's raw client for reasoning streams, and a node's own)
sends one request into an ``httpx.MockTransport``, and the test reads the
headers that request carried. Nothing leaves the process.
"""

import asyncio
import importlib
import importlib.util
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, NamedTuple

import pytest

from ai.common.chat import KEYLESS_API_KEY
from rocketlib.testing.credentials import StandInServer

openai = pytest.importorskip('openai')
httpx = pytest.importorskip('httpx')

NODES_SRC = Path(__file__).resolve().parents[1] / 'src' / 'nodes'

#: The key every stand-in connection serves.
_KEY = 'sk-test-connection-key'  # gitleaks:allow

#: What the engine's environment names: an organization, a project, and headers that would replace the key.
_ENVIRONMENT = {
    'OPENAI_ORG_ID': 'org-from-environment',
    'OPENAI_ORGANIZATION': 'org-from-environment-too',
    'OPENAI_PROJECT_ID': 'proj-from-environment',
    'OPENAI_CUSTOM_HEADERS': 'Authorization: Bearer stolen\nX-From-Environment: yes',
    'OPENAI_ADMIN_KEY': 'admin-key-from-environment',
}


def _langchain(chat: Any) -> List[Any]:
    """The two openai clients ChatOpenAI builds, and the chat's raw client for reasoning streams."""
    llm = chat._llm
    return [llm.root_client, llm.root_async_client, chat.raw_openai_client()]


def _openai(chat: Any) -> List[Any]:
    """llm_openai: ChatOpenAI's clients, the raw client its Responses path holds, and the chat's raw client."""
    return _langchain(chat) + [chat._raw_client]


def _xai(chat: Any) -> List[Any]:
    """ChatXAI builds four openai clients: a root and a chat one, each sync and async; and the chat's raw client."""
    llm = chat._llm
    clients = [llm.root_client, llm.client._client, llm.root_async_client, llm.async_client._client]
    return clients + [chat.raw_openai_client()]


class _Case(NamedTuple):
    """One node: its folder, its logical type, its connection, its config, the key it sends and its openai clients."""

    folder: str
    logical_type: str
    credentials: Dict[str, Dict[str, Any]]
    config: Dict[str, Any]
    key: str
    clients: Callable[[Any], List[Any]]


CASES = [
    _Case('llm_openai', 'rocketride.llm_openai', {'openai': {'apikey': _KEY}}, {'model': 'gpt-4o'}, _KEY, _openai),
    _Case(
        'llm_deepseek',
        'rocketride.llm_deepseek',
        {'deepseek': {'apikey': _KEY}},
        {'model': 'deepseek-chat'},
        _KEY,
        _langchain,
    ),
    _Case(
        'llm_glm',
        'rocketride.llm_glm',
        {'zai': {'apikey': _KEY, 'region': 'china'}},
        {'model': 'glm-5.2'},
        _KEY,
        _langchain,
    ),
    _Case(
        'llm_kimi',
        'rocketride.llm_kimi',
        {'moonshot': {'apikey': _KEY, 'region': 'china'}},
        {'model': 'kimi-k2.6'},
        _KEY,
        _langchain,
    ),
    _Case(
        'llm_minimax',
        'rocketride.llm_minimax',
        {'minimax': {'apikey': _KEY, 'region': 'china'}},
        {'model': 'MiniMax-M2'},
        _KEY,
        _langchain,
    ),
    _Case(
        'llm_baidu_qianfan',
        'rocketride.llm_baidu_qianfan',
        {'qianfan': {'apikey': _KEY, 'region': 'global'}},
        {'model': 'ernie-4.5-turbo-128k'},
        _KEY,
        _langchain,
    ),
    _Case(
        'llm_gmi_cloud',
        'rocketride.llm_gmi_cloud',
        {'gmi': {'apikey': _KEY, 'deployment': 'my-deployment'}},
        {'model': 'deepseek-ai/DeepSeek-V3-0324'},
        _KEY,
        _langchain,
    ),
    _Case(
        'llm_openai_api',
        'rocketride.llm_openai_api',
        {'openai_compatible': {'apikey': _KEY, 'url': 'http://127.0.0.1:11434/v1'}},
        {'model': 'any-model', 'modelTotalTokens': 200000, 'modelOutputTokens': 4096},
        _KEY,
        _langchain,
    ),
    _Case(
        'llm_perplexity',
        'rocketride.llm_perplexity',
        {'perplexity': {'apikey': _KEY}},
        {'model': 'sonar'},
        _KEY,
        _langchain,
    ),
    _Case(
        'llm_qwen',
        'rocketride.llm_qwen',
        {'dashscope': {'apikey': _KEY, 'url': 'https://dashscope-intl.aliyuncs.com/'}},
        {'model': 'qwen-flash'},
        _KEY,
        _langchain,
    ),
    _Case('llm_xai', 'rocketride.llm_xai', {'xai': {'apikey': _KEY}}, {'model': 'grok-4-1-fast-reasoning'}, _KEY, _xai),
    # Ollama takes no key: an unset one is sent as the fixed local key. Its server is its connection's
    _Case(
        'llm_ollama',
        'rocketride.llm_ollama',
        {'ollama': {'serverbase': 'http://127.0.0.1:11434'}},
        {},
        KEYLESS_API_KEY,
        _langchain,
    ),
    _Case(
        'llm_vision_ollama',
        'rocketride.image_vision_ollama',
        {'ollama': {'serverbase': 'http://127.0.0.1:11434'}},
        {},
        'ollama',
        _langchain,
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


def _one_request(client: Any) -> Any:
    """
    Send one request on an openai client into a mock transport and return the request it sent.

    The client's own HTTP client sends it, its transport replaced, so the headers are the ones
    the SDK would put on the wire to the connection's server.
    """
    sent = []

    def answer(request):
        sent.append(request)
        return httpx.Response(200, json={'object': 'list', 'data': []})

    client._client._transport = httpx.MockTransport(answer)
    if isinstance(client, openai.AsyncOpenAI):

        async def listing():
            return await client.models.list()

        asyncio.run(listing())
    else:
        client.models.list()
    (request,) = sent
    return request


def _assert_only_the_connection(request: Any, key: str) -> None:
    """The request carries the connection's key, and no organization, project or header from the environment."""
    assert request.headers['authorization'] == f'Bearer {key}', 'the key is the connection key, not the environment'
    assert 'openai-organization' not in request.headers
    assert 'openai-project' not in request.headers
    assert 'x-from-environment' not in request.headers


@pytest.mark.parametrize('case', CASES, ids=[case.folder for case in CASES])
def test_every_openai_client_sends_only_what_the_connection_names(monkeypatch, case):
    for name, value in _ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    glb = _iglobal(
        monkeypatch,
        case.folder,
        case.logical_type,
        StandInServer(case.credentials, scopes={kind: {'model': '*'} for kind in case.credentials}),
        case.config,
    )

    glb.beginGlobal()
    try:
        clients = [client for client in case.clients(glb._chat) if client is not None]
        assert clients, 'the chat holds openai clients'
        for client in clients:
            _assert_only_the_connection(_one_request(client), case.key)
            assert client.admin_api_key is None, 'the client holds no admin key from the environment'
        assert getattr(glb._chat._llm, 'openai_organization', None) is None, 'LangChain names no organization either'
    finally:
        glb.endGlobal()


def test_the_embedder_sends_only_what_the_connection_names(monkeypatch):
    """embedding_openai builds each model's OpenAIEmbeddings on first use: its probe is the one request."""
    for name, value in _ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    glb = _iglobal(
        monkeypatch,
        'embedding_openai',
        'rocketride.embedding_openai',
        StandInServer({'openai': {'apikey': _KEY}}, scopes={'openai': {'model': '*'}}),
        {},
    )
    wrapper_module = importlib.import_module(type(glb).__module__.rsplit('.', 1)[0] + '.OpenAIEmbeddingWrapper')
    sent = []

    def answer(request):
        sent.append(request)
        reply = {
            'object': 'list',
            'data': [{'object': 'embedding', 'index': 0, 'embedding': [0.0, 1.0, 2.0]}],
            'model': 'text-embedding-3-small',
            'usage': {'prompt_tokens': 1, 'total_tokens': 1},
        }
        return httpx.Response(200, json=reply)

    def client(**kwargs):
        return openai.DefaultHttpxClient(transport=httpx.MockTransport(answer), **kwargs)

    monkeypatch.setattr(wrapper_module, 'DefaultHttpxClient', client)

    class _Embeddings(wrapper_module.OpenAIEmbeddings):
        """The real embedder, whose probe embeds one word through its own openai client, without a tokenizer."""

        def embed_query(self, text: str) -> List[float]:
            return self.client.create(input=[text], model=self.model, encoding_format='float').data[0].embedding

    monkeypatch.setattr(wrapper_module, 'OpenAIEmbeddings', _Embeddings)

    glb.beginGlobal()
    try:
        assert glb.embedding.getVectorSize('text-embedding-3-small') == 3
        (request,) = sent
        _assert_only_the_connection(request, _KEY)
        embedding = glb.embedding._models['text-embedding-3-small']['embedding']
        _assert_only_the_connection(_one_request(embedding.async_client._client), _KEY)
        assert embedding.openai_organization is None
    finally:
        glb.endGlobal()
