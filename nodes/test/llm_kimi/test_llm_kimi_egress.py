# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Kimi node reaches Moonshot AI through its connection at the egress proxy, never with a key of its own.

The node's service declares a ``moonshot`` credential and no key or server
URL, so its config holds none: the connection holds the key and the region
(International, ``api.moonshot.ai``, or China, ``api.moonshot.cn``).
``IGlobal.beginGlobal`` hands the chat ``self.server.credential()``, and
every client the chat builds (the LangChain object, the raw client a
reasoning model streams through) is aimed at the connection's proxy URL with a
placeholder key and the proxy's hooks. These tests run the real SDK clients
against a stand-in proxy on a local port and check what reached it: the
provider's path under the connection's URL, the label and the engine's token
the hooks add, no key but the placeholder, and the temperature each model
family accepts. One test runs the real relay, to show a China connection
reaches ``api.moonshot.cn`` under ``/v1`` and a Kimi Code connection
``api.kimi.com/coding/v1``. The last ones check the sentence a
failed call is shown as, now that no save-time probe reports a refused key.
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

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential
from test.framework.discovery import _parse_service_json

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_kimi import IGlobal as kimi_global  # noqa: E402
from llm_kimi import kimi  # noqa: E402

_LOGICAL_TYPE = 'llm_kimi'

#: The connection's path at the proxy: the type's name and its clientBase.
_BASE = '/h/moonshot/v1'

#: The keys the node no longer takes: the connection holds each.
_GONE = ('apikey', 'serverbase')

#: Where every first-use sentence sends the person: the node has no key of its own.
_FIX = 'check the connection chosen for this node in Agent Connections'

#: What the stand-in answers a chat completion with.
_COMPLETION = {
    'id': 'chatcmpl-1',
    'object': 'chat.completion',
    'created': 0,
    'model': 'kimi-k2.6',
    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'Four.'}, 'finish_reason': 'stop'}],
    'usage': {'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7},
}


def _sse(events):
    """An OpenAI-compatible event stream: a ``data:`` line per event, then the end marker."""
    return (''.join(f'data: {json.dumps(e)}\n\n' for e in events) + 'data: [DONE]\n\n').encode()


#: The stream the stand-in answers a streamed chat completion with: reasoning, the answer in two pieces, the usage.
_CHUNK = {'id': 'chatcmpl-1', 'object': 'chat.completion.chunk', 'created': 0, 'model': 'kimi-k2.6'}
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
    return resolveConfig(schema, {'model': 'kimi-k2.6', **config})


def _chat(url: str, **config):
    """The chat as the IGlobal builds it, on a connection whose proxy URL is ``url``: ``(chat, view)``."""
    view = _view(**config)
    return kimi.Chat(_LOGICAL_TYPE, view.restricted(refuse_params=True), {}, egress_credential(url)), view


def _question():
    question = Question()
    question.addQuestion('What is 2+2?')
    return question


def _ask(chat, view, **kwargs):
    """Ask one question inside the call the view resolves, as LLMBase does."""
    with chat.calling(chat.resolve_call(view)):
        return chat.chat(_question(), **kwargs)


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


def test_the_service_declares_a_moonshot_credential_and_no_key_or_server_url():
    service = _service()

    assert service['credentials'] == {'type': 'moonshot'}
    declared = json.dumps([service['properties'], service['propertyDefinitions']])
    assert not [key for key in _GONE if f'{_LOGICAL_TYPE}.{key}' in declared]
    # No environment variable feeds the node any more
    assert 'ROCKETRIDE_' not in declared
    # A pipe written with a key or a server URL converts: each is dropped (or refused, see the convert tests)
    assert set(_GONE) <= set(service['legacy']['dropped'])
    assert all(key not in profile for profile in service['legacy']['profiles'].values() for key in _GONE)
    # The test's connection names the International region
    assert service['test']['connection']['fields'] == {'region': 'global'}


@pytest.mark.parametrize('key, value', [('apikey', 'sk-REAL-key'), ('serverbase', 'https://api.moonshot.cn/v1')])
def test_the_config_holds_no_key_and_no_server_url(key, value):
    with pytest.raises(ConfigError, match=key):
        _view(**{key: value})


# =============================================================================
# The clients, through a stand-in proxy
# =============================================================================


@pytest.mark.parametrize('model, temperature', [('kimi-k2.6', 1), ('moonshot-v1-8k', 0)])
def test_a_question_goes_to_the_connections_url_with_its_models_temperature(model, temperature):
    """Kimi K2 models accept only temperature 1; the Moonshot v1 models run at 0, as before the proxy."""
    with StandInProxy(_COMPLETION) as proxy:
        chat, view = _chat(proxy.url(_BASE), model=model)
        answer = _ask(chat, view)

    assert answer.getText() == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')
    assert request['body']['model'] == model
    assert request['body']['temperature'] == temperature


def test_a_streamed_question_goes_through_the_proxy_and_asks_for_its_usage():
    chunks = []
    with StandInProxy(_COMPLETION, _STREAM) as proxy:
        chat, view = _chat(proxy.url(_BASE), model='moonshot-v1-8k')
        answer = _ask(chat, view, on_chunk=chunks.append)

    assert ''.join(chunks) == 'Four.' and answer.getText() == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')
    assert request['body']['stream'] is True
    assert request['body']['stream_options'] == {'include_usage': True}


def test_a_reasoning_models_stream_goes_through_the_raw_client_at_the_proxy():
    """Kimi K2.6 reasons: it streams through the raw openai client, the chat's own, with the proxy's hooks."""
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
    assert request['body']['model'] == 'kimi-k2.6' and request['body']['stream'] is True


def test_an_async_request_goes_through_the_proxy_with_the_async_hook():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy.url(_BASE))
        reply = asyncio.run(chat._llm.bind(model='kimi-k2.6', temperature=1).ainvoke('Hi'))

    assert reply.content == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')


def test_every_client_is_aimed_at_the_proxy_with_a_placeholder_key():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy.url(_BASE))
        url = proxy.url(_BASE)
        raw = chat.raw_openai_client()

    llm = chat._llm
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
    """The node's IGlobal as the engine sets it up: its config and its endpoint's bag, the loader stubbed."""
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda requirements: None))
    glb = kimi_global.IGlobal()
    glb.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=conn_config, id='llm_1', name='llm_1')
    glb.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(bag={}))
    return glb


def test_the_iglobal_builds_the_chat_on_the_nodes_connection(monkeypatch):
    account = {'provider': 'moonshot', 'node': 'llm_1'}
    monkeypatch.setattr(gateway, '_gateway', _Gateway('http://127.0.0.1:7480' + _BASE))
    glb = _iglobal(monkeypatch, {'model': 'kimi-k2.6', 'credential': account})

    glb.beginGlobal()
    chat = glb._chat
    glb.endGlobal()

    assert gateway._gateway.accounts == [account]
    assert chat._llm.openai_api_base == 'http://127.0.0.1:7480' + _BASE
    assert chat._http_client.is_closed and glb._chat is None


def test_a_node_with_no_connection_is_refused(monkeypatch):
    """No connection was chosen, so the control's config carries none: no chat is built, with no key to fall back to."""
    monkeypatch.setattr(gateway, '_gateway', _Gateway('http://127.0.0.1:7480' + _BASE))
    monkeypatch.setattr(kimi, 'Chat', lambda *args: pytest.fail('no chat without a connection'))
    glb = _iglobal(monkeypatch, {'model': 'kimi-k2.6'})

    with pytest.raises(GatewayError, match='has no connection'):
        glb.beginGlobal()
    assert getattr(glb, '_chat', None) is None


# =============================================================================
# The real relay: the connection's region is where the request goes
# =============================================================================


@pytest.mark.parametrize(
    'region, origin, reached',
    [
        ('china', 'https://api.moonshot.cn', 'https://api.moonshot.cn/v1/chat/completions'),
        # Kimi Code's region names a base path: the type's /v1 follows it
        ('kimi_code', 'https://api.kimi.com/coding', 'https://api.kimi.com/coding/v1/chat/completions'),
    ],
)
def test_a_connection_of_another_region_reaches_that_regions_api_under_v1(region, origin, reached):
    """
    A China or a Kimi Code connection: the relay sends the node's request to that region's API under /v1.

    The node's request goes to the proxy's ``/h/moonshot/v1`` (the type's
    clientBase); the relay appends that path to the region's origin (its base
    path included), so the region in the connection is where the request
    goes, with the connection's key in place of the placeholder.
    """
    from ai.egress.core import ProxyCore
    from ai.egress.credential_types import credential_types
    from ai.egress.http_relay import create_http_app
    from ai.egress.identity import CachedIdentity, EngineRef, Grant, IdentityError

    key = 'sk-REAL-region-key'  # gitleaks:allow (a fixture key)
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
            return Grant(label.control_id, label.account, 'moonshot', origin, {'apikey': key}, (), {'region': region})

        async def admits(self, engine, label):
            # The cache asks it before every grant (R396): the tests' engine holds its label's control
            return None

    async def upstream_client():
        return httpx.AsyncClient(transport=httpx.MockTransport(answer))

    core = ProxyCore(workers=2, name='kimi-region-test')
    core.start()
    try:
        client = core.call(upstream_client(), 5)
        app = create_http_app(identity=CachedIdentity(_Identity()), types=credential_types(), client=client)
        listener = core.add_http_app('http', app, '127.0.0.1')
        chat, view = _chat(f'http://127.0.0.1:{listener.port}{_BASE}', model='moonshot-v1-8k')
        answer_text = _ask(chat, view).getText()
        core.call(client.aclose(), 5)
    finally:
        core.stop()

    assert answer_text == 'Four.'
    (request,) = upstream
    assert str(request.url) == reached
    assert request.headers['authorization'] == f'Bearer {key}'
    assert CREDENTIAL_HEADER not in request.headers and ENGINE_HEADER not in request.headers


# =============================================================================
# First use names the problem (the save-time probe is gone, R418)
# =============================================================================

#: The provider's own text, which names a host and part of a key: it stays in the log, never in the sentence.
_RAW = 'Incorrect API key provided: sk-abc***xyz at https://api.moonshot.ai/v1'

_REQUEST = httpx.Request('POST', 'http://127.0.0.1:7480/h/moonshot/v1/chat/completions')


def _status_error(cls, status, headers=None, body=None):
    """An openai status error as the SDK raises it, on a response of ``status``."""
    response = httpx.Response(
        status, request=_REQUEST, headers=headers or {}, json=body or {'error': {'message': _RAW}}
    )
    return cls(_RAW, response=response, body=body)


def _tls_error():
    """A connection error a TLS handshake failure caused, as httpx and openai chain it."""
    error = openai.APIConnectionError(message=_RAW, request=_REQUEST)
    error.__cause__ = ssl.SSLError(1, '[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed')
    return error


@pytest.mark.parametrize(
    'error, sentence',
    [
        (
            _status_error(openai.AuthenticationError, 401),
            f'Kimi (Moonshot): Moonshot AI refused the key: {_FIX}',
        ),
        (
            openai.APITimeoutError(request=_REQUEST),
            f'Kimi (Moonshot): could not reach Moonshot AI (timed out): {_FIX}',
        ),
        (
            openai.APIConnectionError(message=_RAW, request=_REQUEST),
            f'Kimi (Moonshot): could not reach Moonshot AI (unreachable): {_FIX}',
        ),
        (_tls_error(), f'Kimi (Moonshot): could not reach Moonshot AI (TLS refused): {_FIX}'),
    ],
    ids=['401', 'timeout', 'unreachable', 'tls'],
)
def test_a_failed_call_names_the_problem_and_the_connection_never_the_providers_text(error, sentence):
    chat = kimi.Chat.__new__(kimi.Chat)

    mapped = chat.map_exception(error)

    assert str(mapped) == sentence
    assert 'moonshot.ai' not in str(mapped) and 'sk-' not in str(mapped) and '127.0.0.1' not in str(mapped)
    # The driver's text stays reachable in the log through the cause
    assert mapped.__cause__ is error


def test_the_proxys_own_refusal_is_shown_in_its_words():
    """The proxy, not Moonshot AI, refused: its sentence names the type and what was refused, never a value."""
    refusal = {'error': 'no_grant', 'message': 'no Moonshot AI connection is chosen for this node'}
    error = _status_error(openai.PermissionDeniedError, 403, headers={'x-rr-proxy': 'refused'}, body=refusal)
    chat = kimi.Chat.__new__(kimi.Chat)

    mapped = chat.map_exception(error)

    assert str(mapped) == 'Kimi (Moonshot): no Moonshot AI connection is chosen for this node'
    assert mapped.__cause__ is error


#: _RAW as an answer's sentence shows it: the provider's words with the key and the URL taken out.
_SAID = 'Incorrect API key provided: <redacted> at <url>'


@pytest.mark.parametrize(
    'error, sentence',
    [
        (
            _status_error(openai.BadRequestError, 400),
            f'Kimi (Moonshot): Moonshot AI answered with an error (HTTP 400): {_SAID}',
        ),
        (
            _status_error(openai.PermissionDeniedError, 403),
            f'Kimi (Moonshot): Moonshot AI refused the key: {_FIX} ({_SAID})',
        ),
        (
            _status_error(openai.NotFoundError, 404),
            f"Kimi (Moonshot): the model does not exist at Moonshot AI: check the node's Model ({_SAID})",
        ),
        (
            _status_error(openai.RateLimitError, 429),
            f'Kimi (Moonshot): Moonshot AI is limiting requests (rate limit): {_SAID}',
        ),
        (
            _status_error(openai.InternalServerError, 502),
            f'Kimi (Moonshot): Moonshot AI answered with an error (HTTP 502): {_SAID}',
        ),
    ],
    ids=['bad-request', '403', '404', 'rate-limit', 'server-error'],
)
def test_map_exception_names_an_answer_with_the_providers_sanitized_words(error, sentence):
    """map_exception's sentence for an answer other than a 401: its classification, then the provider's words.

    (The base retries a rate limit or a server error before it asks map_exception; this calls map_exception directly.)
    """
    chat = kimi.Chat.__new__(kimi.Chat)

    mapped = chat.map_exception(error)

    assert str(mapped) == sentence
    assert 'moonshot.ai' not in str(mapped) and 'sk-' not in str(mapped) and '127.0.0.1' not in str(mapped)
    assert mapped.__cause__ is error


def test_an_error_that_is_not_an_answer_from_the_api_passes_through():
    error = ValueError('not an SDK error')
    chat = kimi.Chat.__new__(kimi.Chat)

    assert chat.map_exception(error) is error
