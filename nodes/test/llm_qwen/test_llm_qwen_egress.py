# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Qwen node reaches DashScope through its connection at the egress proxy, never with a key of its own.

The node's service declares a ``dashscope`` credential and no key, region or
base URL, so its config holds none: the connection holds the key and the URL
of the region that issued it. ``IGlobal.beginGlobal`` hands the chat
``self.server.credential()``, and every client the chat builds (the LangChain
object, the raw client a reasoning model streams through) is aimed at the
connection's proxy URL with a placeholder key and the proxy's hooks. These
tests run the real SDK clients against a stand-in proxy on a local port and
check what reached it: the provider's path under the connection's URL, the
label and the engine's token the hooks add, and no key but the placeholder.
One test runs the real relay, to show a connection of another region reaches
that region's host under ``/compatible-mode/v1``.
"""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import rocketlib
from rocketlib import gateway
from rocketlib.config import ConfigError, resolveConfig
from rocketlib.gateway import GatewayError

from ai.common.schema import Question
from ai.egress.client import PLACEHOLDER_KEY
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER
from ai.modules.task.task_convert import convert_pipeline

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential
from test.framework.discovery import _parse_service_json

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_qwen import qwen_client  # noqa: E402
from llm_qwen.IGlobal import IGlobal  # noqa: E402

_LOGICAL_TYPE = 'llm_qwen'

#: The connection's path at the proxy: the type's name and its clientBase.
_BASE = '/h/dashscope/compatible-mode/v1'

#: The keys the node no longer takes: the connection holds each.
_GONE = ('apikey', 'region', 'base_url')

#: What the stand-in answers a chat completion with.
_COMPLETION = {
    'id': 'chatcmpl-1',
    'object': 'chat.completion',
    'created': 0,
    'model': 'qwen-flash',
    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'Four.'}, 'finish_reason': 'stop'}],
    'usage': {'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7},
}


def _sse(events):
    """An OpenAI-compatible event stream: a ``data:`` line per event, then the end marker."""
    return (''.join(f'data: {json.dumps(e)}\n\n' for e in events) + 'data: [DONE]\n\n').encode()


#: The stream the stand-in answers a streamed chat completion with: the answer in two pieces, then the usage.
_CHUNK = {'id': 'chatcmpl-1', 'object': 'chat.completion.chunk', 'created': 0, 'model': 'qwen-flash'}
_STREAM = _sse(
    [
        {**_CHUNK, 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'Fo'}, 'finish_reason': None}]},
        {**_CHUNK, 'choices': [{'index': 0, 'delta': {'content': 'ur.'}, 'finish_reason': 'stop'}]},
        {**_CHUNK, 'choices': [], 'usage': {'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7}},
    ]
)


def _view(**config):
    """The node's config resolved through the engine's schema."""
    schema = rocketlib.getServiceSchema(_LOGICAL_TYPE)
    assert schema is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    return resolveConfig(schema, {'model': 'qwen-flash', **config})


def _chat(url: str, **config):
    """The chat as the IGlobal builds it, on a connection whose proxy URL is ``url``: ``(chat, view)``."""
    view = _view(**config)
    return qwen_client.Chat(_LOGICAL_TYPE, view.restricted(refuse_params=True), {}, egress_credential(url)), view


def _ask(chat, view, **kwargs):
    """Ask one question inside the call the view resolves, as LLMBase does."""
    question = Question()
    question.addQuestion('What is 2+2?')
    with chat.calling(chat.resolve_call(view)):
        return chat.chat(question, **kwargs)


def _assert_through_the_proxy(request, path):
    """One request reached the connection's URL with the label, the engine's token and the placeholder key only."""
    headers = request['headers']
    assert request['path'] == f'{_BASE}{path}'
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    assert headers['authorization'] == f'Bearer {PLACEHOLDER_KEY}'


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_dashscope_credential_and_no_key_or_region():
    service = _parse_service_json(str(NODES_SRC / _LOGICAL_TYPE / 'services.json'))

    assert service['credentials'] == {'type': 'dashscope'}
    declared = json.dumps([service['properties'], service['propertyDefinitions']])
    assert not [key for key in _GONE if f'{_LOGICAL_TYPE}.{key}' in declared]
    # A pipe written with a key, a region or a base URL converts: each is dropped, never refused
    assert set(_GONE) <= set(service['legacy']['dropped'])
    assert all(key not in profile for profile in service['legacy']['profiles'].values() for key in _GONE)
    # The test's connection names a region's host, which the type's clientBase follows
    assert service['test']['connection']['fields'] == {'url': 'https://dashscope-us.aliyuncs.com'}


@pytest.mark.parametrize('key, value', [('apikey', 'sk-REAL-key'), ('region', 'intl'), ('base_url', 'https://x')])
def test_the_config_holds_no_key_and_no_endpoint(key, value):
    with pytest.raises(ConfigError, match=key):
        _view(**{key: value})


def test_a_pipe_saved_with_a_key_and_a_region_converts_naming_the_region():
    """The key and the region are the connection's now; the model stays as written, and the region is named."""
    stored = {'model': 'qwen-plus', 'apikey': '${ROCKETRIDE_LLM_QWEN_APIKEY}', 'region': 'intl', 'base_url': ''}
    pipeline = {
        'name': 'T',
        'project_id': 't',
        'components': [{'id': 'c1', 'provider': _LOGICAL_TYPE, 'name': 'Q', 'config': stored}],
    }

    result = convert_pipeline(pipeline)

    assert not result.errors and result.touched
    assert result.pipeline['components'][0]['config'] == {'model': 'qwen-plus'}
    assert [w['message'] for w in result.warnings] == [
        f'removed apikey, region, base_url, which {_LOGICAL_TYPE} no longer takes; the rest of its config is kept as written',
        'this pipe used DashScope region intl (us: Virginia, intl: Singapore, cn: Beijing): '
        'choose a DashScope connection for that region in Settings > Agent Connections',
    ]


# =============================================================================
# The clients, through a stand-in proxy
# =============================================================================


def test_a_question_goes_to_the_connections_url_with_the_label_and_no_key():
    with StandInProxy(_COMPLETION) as proxy:
        chat, view = _chat(proxy.url(_BASE))
        answer = _ask(chat, view)

    assert answer.getText() == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')
    assert request['body']['model'] == 'qwen-flash'
    assert request['body']['temperature'] == 0


def test_a_streamed_question_goes_through_the_proxy_and_asks_for_its_usage():
    """The type does not ask a stream for its usage (no includeUsage), so the chat's request does."""
    chunks = []
    with StandInProxy(_COMPLETION, _STREAM) as proxy:
        chat, view = _chat(proxy.url(_BASE))
        answer = _ask(chat, view, on_chunk=chunks.append)

    assert ''.join(chunks) == 'Four.' and answer.getText() == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')
    assert request['body']['stream'] is True
    assert request['body']['stream_options'] == {'include_usage': True}


def test_an_async_request_goes_through_the_proxy_with_the_async_hook():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy.url(_BASE))
        reply = asyncio.run(chat._llm.bind(model='qwen-flash').ainvoke('Hi'))

    assert reply.content == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')


def test_the_raw_client_a_reasoning_model_streams_through_goes_through_the_proxy_too():
    """ChatBase's own raw client would carry no hooks; the chat's sends through its egress client."""
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy.url(_BASE))
        raw = chat.raw_openai_client()
        raw.chat.completions.create(model='qwen-plus', messages=[{'role': 'user', 'content': 'Hi'}])

    assert raw._client is chat._http_client
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')


def test_a_request_keeps_the_sdks_own_timeout_not_httpxs_default():
    """
    The egress clients set no timeout; ChatOpenAI sends its own with each request, as before the proxy.

    LangChain builds its openai client with ``timeout=request_timeout`` (None
    unless set) and openai's ``_build_request`` passes that timeout on every
    request (openai/_base_client.py, ``timeout=timeout`` in ``build_request``),
    so no request falls back to httpx's 5 s default.
    """
    sent = []
    with StandInProxy(_COMPLETION) as proxy:
        chat, view = _chat(proxy.url(_BASE))
        chat._http_client.event_hooks['request'].append(lambda request: sent.append(request.extensions['timeout']))
        _ask(chat, view)

    assert sent == [{'connect': None, 'read': None, 'write': None, 'pool': None}]


def test_every_client_is_aimed_at_the_proxy_with_a_placeholder_key():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy.url(_BASE))

    assert chat._llm.openai_api_base == proxy.url(_BASE)
    assert chat._llm.openai_api_key.get_secret_value() == PLACEHOLDER_KEY
    assert chat._llm.http_client is chat._http_client
    assert chat._llm.http_async_client is chat._http_async_client


def test_closing_the_chat_closes_the_client_every_sdk_client_sends_through():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy.url(_BASE))
        chat.close()

    assert chat._http_client.is_closed


# =============================================================================
# The IGlobal: a chat on the node's connection, or none
# =============================================================================


class _Gateway:
    """The engine's installed gateway, as far as the IGlobal reads it: a connection's proxy URL."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.accounts = []

    def credential(self, account, scopes=()):
        self.accounts.append(account)
        return egress_credential(self.url)


def _iglobal(conn_config):
    """The node's IGlobal as the engine sets it up: its config and its endpoint's bag."""
    glb = IGlobal()
    glb.glb = SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=conn_config, id='llm_1', name='llm_1')
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    return glb


def test_the_iglobal_builds_the_chat_on_the_nodes_connection(monkeypatch):
    account = {'provider': 'dashscope', 'node': 'llm_1'}
    monkeypatch.setattr(gateway, '_gateway', _Gateway('http://127.0.0.1:7480' + _BASE))
    glb = _iglobal({'model': 'qwen-flash', 'credential': account})

    glb.beginGlobal()
    chat = glb._chat
    glb.endGlobal()

    assert gateway._gateway.accounts == [account]
    assert chat._llm.openai_api_base == 'http://127.0.0.1:7480' + _BASE
    assert chat._http_client.is_closed and glb._chat is None


def test_a_node_with_no_connection_is_refused(monkeypatch):
    """No connection was chosen, so the control's config carries none: no chat is built, with no key to fall back to."""
    monkeypatch.setattr(gateway, '_gateway', _Gateway('http://127.0.0.1:7480' + _BASE))
    glb = _iglobal({'model': 'qwen-flash'})

    with pytest.raises(GatewayError, match='has no connection'):
        glb.beginGlobal()
    assert getattr(glb, '_chat', None) is None


# =============================================================================
# The real relay: the connection's region is where the request goes
# =============================================================================


def test_a_connection_of_another_region_reaches_that_hosts_compatible_mode_api():
    """
    A Singapore connection: the relay sends the node's request to dashscope-intl under /compatible-mode/v1.

    The node's request goes to the proxy's ``/h/dashscope/compatible-mode/v1``
    (the type's clientBase); the relay appends that path to the connection's
    URL, so the region host in the connection is the host the request reaches,
    with the connection's key in place of the placeholder.
    """
    from ai.egress.core import ProxyCore
    from ai.egress.credential_types import credential_types
    from ai.egress.http_relay import create_http_app
    from ai.egress.identity import CachedIdentity, EngineRef, Grant, IdentityError

    intl, key = 'https://dashscope-intl.aliyuncs.com', 'sk-REAL-intl-key'
    upstream = []

    class _Body(httpx.AsyncByteStream):
        """The reply as a stream the relay reads on: a plain body is read when the response is built."""

        async def __aiter__(self):
            yield json.dumps(_COMPLETION).encode()

    def answer(request: httpx.Request) -> httpx.Response:
        upstream.append(request)
        return httpx.Response(200, headers={'content-type': 'application/json'}, stream=_Body())

    class _Identity:
        """Knows the tests' engine; grants its label the Singapore connection."""

        async def engine_for(self, token, peer):
            if token != ENGINE_TOKEN:
                raise IdentityError(401, 'unknown_engine', 'The request does not come from an engine of this server')
            return EngineRef('e1')

        async def grant(self, engine, label, provider):
            return Grant(label.control_id, label.account, 'dashscope', intl, {'apikey': key}, (), {'url': intl})

        async def admits(self, engine, label):
            # The cache asks it before every grant (R396): the tests' engine holds its label's control
            return None

    async def upstream_client():
        return httpx.AsyncClient(transport=httpx.MockTransport(answer))

    core = ProxyCore(workers=2, name='qwen-region-test')
    core.start()
    try:
        client = core.call(upstream_client(), 5)
        app = create_http_app(identity=CachedIdentity(_Identity()), types=credential_types(), client=client)
        listener = core.add_http_app('http', app, '127.0.0.1')
        chat, view = _chat(f'http://127.0.0.1:{listener.port}{_BASE}')
        answer_text = _ask(chat, view).getText()
        core.call(client.aclose(), 5)
    finally:
        core.stop()

    assert answer_text == 'Four.'
    (request,) = upstream
    assert str(request.url) == f'{intl}/compatible-mode/v1/chat/completions'
    assert request.headers['authorization'] == f'Bearer {key}'
    assert CREDENTIAL_HEADER not in request.headers and ENGINE_HEADER not in request.headers
