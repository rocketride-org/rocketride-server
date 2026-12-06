# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The GLM node reaches Z.ai through its connection at the egress proxy, never with a key of its own.

The node's service declares a ``zai`` credential and no key or server URL, so
its config holds neither: the connection holds the key and the region
(International, ``api.z.ai``, or China mainland, ``open.bigmodel.cn``, each
with its general API or its GLM Coding Plan API), whose origin carries the
API path.
``IGlobal.beginGlobal`` hands the chat ``self.server.credential()``, and every
client the chat builds (the LangChain object, the raw client a reasoning model
streams through) is aimed at the connection's proxy URL with a placeholder key
and the proxy's hooks. These tests run the real SDK clients against a stand-in
proxy on a local port and check what reached it: the provider's path under the
connection's URL, the label and the engine's token the hooks add, and no key
but the placeholder. One test runs the real relay, to show a connection of each
region reaches that region's own API path. The last ones check the
sentence a failed first call is shown as, now that save time calls nothing.
"""

import asyncio
import json
import ssl
import sys
import types
from pathlib import Path

import httpx
import openai
import pytest
import rocketlib
from rocketlib import GatewayError, gateway
from rocketlib.config import ConfigError, resolveConfig

from ai.common.schema import Question
from ai.egress.client import PLACEHOLDER_KEY
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER
from ai.web.metrics.metrics import metrics

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential
from test.framework.discovery import _parse_service_json

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_glm import IGlobal as glm_global  # noqa: E402
from llm_glm import glm  # noqa: E402

_LOGICAL_TYPE = 'llm_glm'

#: The connection's path at the proxy: the type's name alone. The type has no clientBase: each
#: region's origin carries its API path.
_BASE = '/h/zai'

#: The keys the node no longer takes: the connection holds each.
_GONE = ('apikey', 'serverbase')

#: What the stand-in answers a chat completion with.
_COMPLETION = {
    'id': 'chatcmpl-1',
    'object': 'chat.completion',
    'created': 0,
    'model': 'glm-5.2',
    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'Four.'}, 'finish_reason': 'stop'}],
    'usage': {'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7},
}


def _sse(events):
    """An OpenAI-compatible event stream: a ``data:`` line per event, then the end marker."""
    return (''.join(f'data: {json.dumps(e)}\n\n' for e in events) + 'data: [DONE]\n\n').encode()


#: The stream the stand-in answers a streamed chat completion with: reasoning, the answer in two pieces, the usage.
_CHUNK = {'id': 'chatcmpl-1', 'object': 'chat.completion.chunk', 'created': 0, 'model': 'glm-5.2'}
_STREAM = _sse(
    [
        {**_CHUNK, 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'reasoning_content': 'Add.'}}]},
        {**_CHUNK, 'choices': [{'index': 0, 'delta': {'content': 'Fo'}, 'finish_reason': None}]},
        {**_CHUNK, 'choices': [{'index': 0, 'delta': {'content': 'ur.'}, 'finish_reason': 'stop'}]},
        {**_CHUNK, 'choices': [], 'usage': {'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7}},
    ]
)


def _service():
    """This tree's service definition of the node."""
    return _parse_service_json(str(NODES_SRC / _LOGICAL_TYPE / 'services.json'))


def _view(**config):
    """The node's config resolved through the engine's schema."""
    schema = rocketlib.getServiceSchema(_LOGICAL_TYPE)
    assert schema is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    return resolveConfig(schema, {'model': 'glm-5.2', **config})


def _chat(url: str, **config):
    """The chat as the IGlobal builds it, on a connection whose proxy URL is ``url``: ``(chat, view)``."""
    view = _view(**config)
    return glm.Chat(_LOGICAL_TYPE, view.restricted(refuse_params=True), {}, egress_credential(url)), view


def _question():
    question = Question()
    question.addQuestion('What is 2+2?')
    return question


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


def test_the_service_declares_a_zai_credential_and_no_key_or_server_url():
    service = _service()

    assert service['credentials'] == {'type': 'zai'}
    declared = json.dumps([service['properties'], service['propertyDefinitions']])
    assert not [key for key in _GONE if key in declared]
    # No environment variable is named anywhere in the definition
    assert 'ROCKETRIDE_' not in json.dumps(service)
    # A pipe written with a key or Z.ai's URL converts: both are dropped, and no profile carries either
    assert set(_GONE) <= set(service['legacy']['dropped'])
    assert all(key not in profile for profile in service['legacy']['profiles'].values() for key in _GONE)
    # The test's connection holds only a key: its region is the type's first, International
    assert set(service['test']['connection']) == {'secretFields'}


@pytest.mark.parametrize('key, value', [('apikey', 'REAL-key'), ('serverbase', 'http://localhost:8000/v1')])
def test_the_config_holds_no_key_and_no_server_url(key, value):
    with pytest.raises(ConfigError, match=key):
        _view(**{key: value})


# =============================================================================
# The clients, through a stand-in proxy
# =============================================================================


def test_a_question_goes_to_the_connections_url_with_the_label_and_no_key():
    metrics._reset()
    with StandInProxy(_COMPLETION) as proxy:
        chat, view = _chat(proxy.url(_BASE))
        with chat.calling(chat.resolve_call(view)):
            answer = chat.chat(_question())

    assert answer.getText() == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')
    assert request['body']['model'] == 'glm-5.2'
    assert request['body']['temperature'] == 0
    counters = metrics._take_snapshot()['counters']
    assert counters['llm_input_tokens'] == 5 and counters['llm_output_tokens'] == 2


def test_a_custom_model_sends_its_own_id():
    """The custom branch names the model in customModel; the selector value never reaches the provider."""
    with StandInProxy(_COMPLETION) as proxy:
        chat, view = _chat(proxy.url(_BASE), model='custom', custom={'customModel': 'glm-9-preview'})
        with chat.calling(chat.resolve_call(view)):
            chat.chat(_question())

    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')
    assert request['body']['model'] == 'glm-9-preview'


def test_a_reasoning_models_stream_goes_through_the_raw_client_at_the_proxy():
    """Every listed GLM model reasons: its stream goes through the chat's raw client, with the proxy's hooks."""
    metrics._reset()
    chunks, reasoning = [], []
    with StandInProxy(_COMPLETION, _STREAM) as proxy:
        chat, view = _chat(proxy.url(_BASE))
        with chat.calling(chat.resolve_call(view)):
            assert chat.native_stream_key() == 'openai_compat_reasoning'
            answer = chat.chat(_question(), on_chunk=chunks.append, on_reasoning_chunk=reasoning.append)

    assert ''.join(chunks) == 'Four.' and answer.getText() == 'Four.'
    assert ''.join(reasoning) == 'Add.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')
    assert request['body']['model'] == 'glm-5.2' and request['body']['stream'] is True
    counters = metrics._take_snapshot()['counters']
    assert counters['llm_input_tokens'] == 5 and counters['llm_output_tokens'] == 2


def test_an_async_request_goes_through_the_proxy_with_the_async_hook():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy.url(_BASE))
        reply = asyncio.run(chat._llm.bind(model='glm-5.2').ainvoke('Hi'))

    assert reply.content == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')


def test_every_client_is_aimed_at_the_proxy_with_a_placeholder_key():
    with StandInProxy(_COMPLETION) as proxy:
        chat, view = _chat(proxy.url(_BASE))
        url = proxy.url(_BASE)
        # One client serves every model: a call on another model binds onto the same one
        with chat.calling(chat.resolve_call(view.overlay({'model': 'glm-4.5-air'}))):
            other = chat._llm_for()
        raw = chat.raw_openai_client()

    llm = chat._llm
    assert other is llm
    assert llm.openai_api_base == url
    assert llm.openai_api_key.get_secret_value() == PLACEHOLDER_KEY
    assert llm.http_client is chat._http_client
    assert llm.http_async_client is chat._http_async_client
    assert str(raw.base_url).rstrip('/') == url
    assert raw.api_key == PLACEHOLDER_KEY
    assert raw._client is chat._http_client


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


def _iglobal(monkeypatch, conn_config):
    """The node's IGlobal as the engine sets it up: its config and its endpoint's bag, with depends stubbed."""
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda requirements: None))
    node = glm_global.IGlobal()
    node.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=conn_config, id='llm_1', name='llm_1')
    node.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(bag={}))
    return node


def test_the_iglobal_builds_the_chat_on_the_nodes_connection(monkeypatch):
    account = {'provider': 'zai', 'node': 'llm_1'}
    monkeypatch.setattr(gateway, '_gateway', _Gateway('http://127.0.0.1:7480' + _BASE))
    node = _iglobal(monkeypatch, {'model': 'glm-5.2', 'credential': account})

    node.beginGlobal()
    chat = node._chat
    node.endGlobal()

    assert gateway._gateway.accounts == [account]
    assert chat._llm.openai_api_base == 'http://127.0.0.1:7480' + _BASE
    assert chat._http_client.is_closed and node._chat is None


def test_a_node_with_no_connection_builds_no_chat(monkeypatch):
    """The server names no connection for the node: the start is refused before any client exists."""

    class _NoGateway:
        def credential(self, account, scopes=()):
            pytest.fail('a node with no connection never reaches the proxy')

    monkeypatch.setattr(gateway, '_gateway', _NoGateway())
    monkeypatch.setattr(glm, 'Chat', lambda *args: pytest.fail('no chat without a connection'))
    node = _iglobal(monkeypatch, {'model': 'glm-5.2'})

    with pytest.raises(GatewayError, match='no credential'):
        node.beginGlobal()
    assert getattr(node, '_chat', None) is None


# =============================================================================
# The real relay: the connection's region is where the request goes
# =============================================================================


#: Each region of the "zai" type and its origin, the API path included.
_REGIONS = [
    ('global', 'https://api.z.ai/api/paas/v4'),
    ('china', 'https://open.bigmodel.cn/api/paas/v4'),
    ('global_coding', 'https://api.z.ai/api/coding/paas/v4'),
    ('china_coding', 'https://open.bigmodel.cn/api/coding/paas/v4'),
]


@pytest.mark.parametrize('region, origin', _REGIONS)
def test_a_connection_of_each_region_reaches_that_regions_own_api_path(region, origin):
    """
    The relay sends the node's ``/h/zai/chat/completions`` to the region's origin, its API path included.

    The type has no clientBase: the node sends ``/chat/completions`` under the
    proxy's ``/h/zai``, and the relay appends that to the region's origin, so
    a GLM Coding Plan connection reaches ``/api/coding/paas/v4`` and a general
    one ``/api/paas/v4``, on the region's host, with the connection's key in
    place of the placeholder.
    """
    from ai.egress.core import ProxyCore
    from ai.egress.credential_types import credential_types
    from ai.egress.http_relay import create_http_app
    from ai.egress.identity import CachedIdentity, EngineRef, Grant, IdentityError

    key = f'REAL-{region}-key'
    upstream = []

    class _Body(httpx.AsyncByteStream):
        """The reply as a stream the relay reads on: a plain body is read when the response is built."""

        async def __aiter__(self):
            yield json.dumps(_COMPLETION).encode()

    def answer(request: httpx.Request) -> httpx.Response:
        upstream.append(request)
        return httpx.Response(200, headers={'content-type': 'application/json'}, stream=_Body())

    class _Identity:
        """Knows the tests' engine; grants its label the region's connection."""

        async def engine_for(self, token, peer):
            if token != ENGINE_TOKEN:
                raise IdentityError(401, 'unknown_engine', 'The request does not come from an engine of this server')
            return EngineRef('e1')

        async def grant(self, engine, label, provider):
            return Grant(label.control_id, label.account, 'zai', origin, {'apikey': key}, (), {'region': region})

        async def admits(self, engine, label):
            # The cache asks it before every grant (R396): the tests' engine holds its label's control
            return None

    async def upstream_client():
        return httpx.AsyncClient(transport=httpx.MockTransport(answer))

    core = ProxyCore(workers=2, name='glm-region-test')
    core.start()
    try:
        client = core.call(upstream_client(), 5)
        app = create_http_app(identity=CachedIdentity(_Identity()), types=credential_types(), client=client)
        listener = core.add_http_app('http', app, '127.0.0.1')
        chat, view = _chat(f'http://127.0.0.1:{listener.port}{_BASE}')
        with chat.calling(chat.resolve_call(view)):
            answer_text = chat.chat(_question()).getText()
        core.call(client.aclose(), 5)
    finally:
        core.stop()

    assert answer_text == 'Four.'
    (request,) = upstream
    assert str(request.url) == f'{origin}/chat/completions'
    assert request.headers['authorization'] == f'Bearer {key}'
    assert CREDENTIAL_HEADER not in request.headers and ENGINE_HEADER not in request.headers


# =============================================================================
# First use names the problem (the save-time probe is gone, R418)
# =============================================================================

#: Where a converted node's key and region are fixed.
_FIX = 'check the connection chosen for this node in Agent Connections'

#: A request the errors below answer; its host must never reach a message.
_REQUEST = httpx.Request('POST', 'http://127.0.0.1:7480/h/zai/chat/completions')


def _status_error(cls, status, body=None, headers=None):
    """An openai status error as the SDK raises it, with the provider's own text in its body."""
    body = body or {'error': {'message': 'provider text sk-leak'}}
    response = httpx.Response(status, json=body, headers=headers, request=_REQUEST)
    return cls('provider text sk-leak', response=response, body=body)


def _mapped(error):
    """The error a failed call is raised as: the chat's map_exception, as ChatBase raises it."""
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy.url(_BASE))
    return chat.map_exception(error)


def _assert_names_nothing(message):
    """A first-use sentence names no host, URL or key (an answer's may carry the provider's sanitized words)."""
    for leak in ('127.0.0.1', 'http', 'api.z.ai', 'bigmodel', 'sk-leak'):
        assert leak not in message, leak


@pytest.mark.parametrize(
    'error, expected',
    [
        (_status_error(openai.AuthenticationError, 401), f'GLM (Z.ai): Z.ai refused the key: {_FIX}'),
        (openai.APITimeoutError(request=_REQUEST), f'GLM (Z.ai): could not reach Z.ai (timed out): {_FIX}'),
        (openai.APIConnectionError(request=_REQUEST), f'GLM (Z.ai): could not reach Z.ai (unreachable): {_FIX}'),
    ],
)
def test_a_failed_call_names_the_cause_and_the_fix_and_keeps_the_driver_text_as_its_cause(error, expected):
    mapped = _mapped(error)

    assert isinstance(mapped, ValueError) and str(mapped) == expected
    _assert_names_nothing(str(mapped))
    assert 'provider text' not in str(mapped)  # a 401 or a connection failure: none of the provider's words
    assert mapped.__cause__ is error


def test_a_tls_failure_is_named_as_such():
    try:
        try:
            raise ssl.SSLCertVerificationError('certificate verify failed: api.z.ai')
        except ssl.SSLError as tls:
            raise openai.APIConnectionError(request=_REQUEST) from tls
    except openai.APIConnectionError as error:
        mapped = _mapped(error)

    assert str(mapped) == f'GLM (Z.ai): could not reach Z.ai (TLS refused): {_FIX}'
    _assert_names_nothing(str(mapped))


def test_the_proxys_own_refusal_is_shown_as_the_proxy_words_it():
    """A 403 the proxy wrote (no grant for the connection) is not Z.ai refusing the key."""
    sentence = 'the node has no Z.ai connection it may use'
    error = _status_error(
        openai.PermissionDeniedError,
        403,
        body={'error': 'no_grant', 'message': sentence},
        headers={'x-rr-proxy': 'refused', 'x-rr-proxy-error': f'no_grant: {sentence}'},
    )

    mapped = _mapped(error)

    assert str(mapped) == f'GLM (Z.ai): {sentence}'
    assert mapped.__cause__ is error


#: The provider's text as an answer's sentence shows it: its words with the key taken out.
_SAID = 'provider text <redacted>'


@pytest.mark.parametrize(
    'error, expected',
    [
        (
            _status_error(openai.BadRequestError, 400),
            f'GLM (Z.ai): Z.ai answered with an error (HTTP 400): {_SAID}',
        ),
        (
            _status_error(openai.PermissionDeniedError, 403),
            f'GLM (Z.ai): Z.ai refused the key: {_FIX} ({_SAID})',
        ),
        (
            _status_error(openai.NotFoundError, 404),
            f"GLM (Z.ai): the model does not exist at Z.ai: check the node's Model ({_SAID})",
        ),
        (
            _status_error(openai.RateLimitError, 429),
            f'GLM (Z.ai): Z.ai is limiting requests (rate limit): {_SAID}',
        ),
        (
            _status_error(openai.InternalServerError, 502),
            f'GLM (Z.ai): Z.ai answered with an error (HTTP 502): {_SAID}',
        ),
    ],
    ids=['bad-request', '403', '404', 'rate-limit', 'server-error'],
)
def test_map_exception_names_an_answer_with_the_providers_sanitized_words(error, expected):
    """map_exception's sentence for an answer other than a 401: its classification, then the provider's words.

    (The base retries a rate limit or a server error before it asks map_exception; this calls map_exception directly.)
    """
    mapped = _mapped(error)

    assert isinstance(mapped, ValueError) and str(mapped) == expected
    _assert_names_nothing(str(mapped))
    assert mapped.__cause__ is error


def test_an_error_that_is_not_an_answer_from_the_api_is_left_to_the_base():
    error = ValueError('not an SDK error')

    assert _mapped(error) is error
