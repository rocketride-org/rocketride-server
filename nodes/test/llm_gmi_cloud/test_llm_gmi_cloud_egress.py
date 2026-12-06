# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The GMI Cloud node reaches GMI Cloud through its connection at the egress proxy, never with a key of its own.

The node's service declares a ``gmi`` credential and no key or endpoint URL,
so its config holds neither: the connection holds the key and the endpoint
host (the serverless API, ``api``, or a dedicated deployment's host under
gmi-serving.com). ``IGlobal.beginGlobal`` hands the chat
``self.server.credential()``, and every client the chat builds (the LangChain
object, the raw client a reasoning model streams through) is aimed at the
connection's proxy URL with a placeholder key and the proxy's hooks. These
tests run the real SDK clients against a stand-in proxy on a local port and
check what reached it: the provider's path under the connection's URL, the
label and the engine's token the hooks add, and no key but the placeholder.
One test runs the real relay, to show a connection naming a dedicated
deployment reaches that deployment's host under ``/v1``. The last ones hold
the first-use sentences: each provider error is one fixed sentence naming the
cause and the connection (a rate limit and any other HTTP status included),
with the provider's error as its cause; an error that is not an answer from
the API is left to the chat base.
"""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
import openai
import pytest
import rocketlib
from rocketlib import gateway
from rocketlib.config import ConfigError, resolveConfig
from rocketlib.gateway import GatewayError

from ai.common.schema import Question
from ai.egress.client import PLACEHOLDER_KEY
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential
from test.framework.discovery import _parse_service_json

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_gmi_cloud import gmi_cloud  # noqa: E402
from llm_gmi_cloud.IGlobal import IGlobal  # noqa: E402

_LOGICAL_TYPE = 'llm_gmi_cloud'

#: The node's default model, served on the serverless API.
_MODEL = 'deepseek-ai/DeepSeek-V3-0324'

#: The connection's path at the proxy: the type's name and its clientBase.
_BASE = '/h/gmi/v1'

#: The keys the node no longer takes: the connection holds each.
_GONE = ('apikey', 'serverbase')

#: What the stand-in answers a chat completion with.
_COMPLETION = {
    'id': 'chatcmpl-1',
    'object': 'chat.completion',
    'created': 0,
    'model': _MODEL,
    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'Four.'}, 'finish_reason': 'stop'}],
    'usage': {'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7},
}


def _sse(events):
    """An OpenAI-compatible event stream: a ``data:`` line per event, then the end marker."""
    return (''.join(f'data: {json.dumps(e)}\n\n' for e in events) + 'data: [DONE]\n\n').encode()


#: The stream the stand-in answers a streamed chat completion with: the answer in two pieces, then the usage.
_CHUNK = {'id': 'chatcmpl-1', 'object': 'chat.completion.chunk', 'created': 0, 'model': _MODEL}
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
    return resolveConfig(schema, {'model': _MODEL, **config})


def _chat(url: str, **config):
    """The chat as the IGlobal builds it, on a connection whose proxy URL is ``url``: ``(chat, view)``."""
    view = _view(**config)
    return gmi_cloud.Chat(_LOGICAL_TYPE, view.restricted(refuse_params=True), {}, egress_credential(url)), view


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


def test_the_service_declares_a_gmi_credential_and_no_key_or_endpoint():
    service = _parse_service_json(str(NODES_SRC / _LOGICAL_TYPE / 'services.json'))

    assert service['credentials'] == {'type': 'gmi'}
    declared = json.dumps([service['properties'], service['propertyDefinitions']])
    assert not [key for key in _GONE if f'{_LOGICAL_TYPE}.{key}' in declared]
    # No model branch pins an endpoint any more: the connection names the one host
    assert '"serverbase"' not in declared
    assert not [name for name, prop in service['propertyDefinitions'].items() if 'env' in prop]
    # A pipe written with a key or an endpoint converts: each is dropped (a foreign host is refused)
    assert set(_GONE) <= set(service['legacy']['dropped'])
    assert all(key not in profile for profile in service['legacy']['profiles'].values() for key in _GONE)
    # The test's connection names the serverless API, which the type's template and clientBase complete
    assert service['test']['connection']['fields'] == {'deployment': 'api'}


@pytest.mark.parametrize(
    'key, value',
    [('apikey', 'gmi-REAL-key'), ('serverbase', 'https://api.gmi-serving.com/v1')],
)
def test_the_config_holds_no_key_and_no_endpoint(key, value):
    with pytest.raises(ConfigError, match=key):
        _view(**{key: value})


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
    assert request['body']['model'] == _MODEL
    assert request['body']['temperature'] == 0


def test_a_deploy_on_demand_model_goes_to_the_same_connection():
    """Every model goes to the connection's one host: the model is the request's, the host the connection's."""
    model = 'meta-llama/Llama-4-Scout-17B-16E-Instruct'
    with StandInProxy({**_COMPLETION, 'model': model}) as proxy:
        chat, view = _chat(proxy.url(_BASE), model=model)
        _ask(chat, view)

    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')
    assert request['body']['model'] == model


def test_a_custom_model_is_sent_by_its_own_id():
    with StandInProxy(_COMPLETION) as proxy:
        chat, view = _chat(proxy.url(_BASE), model='custom', custom={'customModel': 'org/my-model'})
        _ask(chat, view)

    (request,) = proxy.requests
    assert request['body']['model'] == 'org/my-model'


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
        reply = asyncio.run(chat._llm.bind(model=_MODEL).ainvoke('Hi'))

    assert reply.content == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')


def test_the_raw_client_a_reasoning_model_streams_through_goes_through_the_proxy_too():
    """ChatBase's own raw client would carry no hooks; the chat's sends through its egress client."""
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy.url(_BASE))
        raw = chat.raw_openai_client()
        raw.chat.completions.create(model='deepseek-ai/DeepSeek-R1', messages=[{'role': 'user', 'content': 'Hi'}])

    assert raw._client is chat._http_client
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')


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


def _iglobal(monkeypatch, conn_config):
    """The node's IGlobal as the engine sets it up: its config and its endpoint's bag; requirements installed."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda _requirements: None))
    glb = IGlobal()
    glb.glb = SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=conn_config, id='llm_1', name='llm_1')
    glb.IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))
    return glb


def test_the_iglobal_builds_the_chat_on_the_nodes_connection(monkeypatch):
    account = {'provider': 'gmi', 'node': 'llm_1'}
    monkeypatch.setattr(gateway, '_gateway', _Gateway('http://127.0.0.1:7480' + _BASE))
    glb = _iglobal(monkeypatch, {'model': _MODEL, 'credential': account})

    glb.beginGlobal()
    chat = glb._chat
    glb.endGlobal()

    assert gateway._gateway.accounts == [account]
    assert chat._llm.openai_api_base == 'http://127.0.0.1:7480' + _BASE
    assert chat._http_client.is_closed and glb._chat is None


def test_a_node_with_no_connection_is_refused(monkeypatch):
    """No connection was chosen, so the control's config carries none: no chat is built, with no key to fall back to."""
    monkeypatch.setattr(gateway, '_gateway', _Gateway('http://127.0.0.1:7480' + _BASE))
    glb = _iglobal(monkeypatch, {'model': _MODEL})

    with pytest.raises(GatewayError, match='has no connection'):
        glb.beginGlobal()
    assert getattr(glb, '_chat', None) is None


# =============================================================================
# The real relay: the connection's endpoint host is where the request goes
# =============================================================================


def test_a_connection_naming_a_deployment_reaches_that_hosts_v1_api():
    """
    A dedicated deployment's connection: the relay sends the node's request to its host under /v1.

    The node's request goes to the proxy's ``/h/gmi/v1`` (the type's
    clientBase); the relay appends that path to the connection's origin, which
    the type's template built from the deployment field, so the deployment's
    host is the host the request reaches, with the connection's key in place
    of the placeholder.
    """
    from ai.egress.core import ProxyCore
    from ai.egress.credential_types import credential_types
    from ai.egress.http_relay import create_http_app
    from ai.egress.identity import CachedIdentity, EngineRef, Grant, IdentityError

    deployment, key = 'https://my-deploy.gmi-serving.com', 'gmi-REAL-deploy-key'
    upstream = []

    class _Body(httpx.AsyncByteStream):
        """The reply as a stream the relay reads on: a plain body is read when the response is built."""

        async def __aiter__(self):
            yield json.dumps(_COMPLETION).encode()

    def answer(request: httpx.Request) -> httpx.Response:
        upstream.append(request)
        return httpx.Response(200, headers={'content-type': 'application/json'}, stream=_Body())

    class _Identity:
        """Knows the tests' engine; grants its label the deployment's connection."""

        async def engine_for(self, token, peer):
            if token != ENGINE_TOKEN:
                raise IdentityError(401, 'unknown_engine', 'The request does not come from an engine of this server')
            return EngineRef('e1')

        async def grant(self, engine, label, provider):
            fields = {'deployment': 'my-deploy'}
            return Grant(label.control_id, label.account, 'gmi', deployment, {'apikey': key}, (), fields)

        async def admits(self, engine, label):
            # The cache asks it before every grant (R396): the tests' engine holds its label's control
            return None

    async def upstream_client():
        return httpx.AsyncClient(transport=httpx.MockTransport(answer))

    core = ProxyCore(workers=2, name='gmi-deployment-test')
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
    assert str(request.url) == f'{deployment}/v1/chat/completions'
    assert request.headers['authorization'] == f'Bearer {key}'
    assert CREDENTIAL_HEADER not in request.headers and ENGINE_HEADER not in request.headers


# =============================================================================
# First use names the problem: one fixed sentence per error, the provider's error as its cause
# =============================================================================

_REQUEST = httpx.Request('POST', 'https://my-deploy.gmi-serving.com/v1/chat/completions')

#: The provider's own text, which no 401's or connection failure's sentence carries.
_PROVIDER_TEXT = 'provider says: key gmi-REAL-key at my-deploy.gmi-serving.com is bad'

#: An answer's own words, naming a URL, the deployment's host and a key, as a 400 or a 5xx might.
_ANSWER_TEXT = (
    'max_tokens exceeds the limit for this deployment at my-deploy.gmi-serving.com '
    '(see https://my-deploy.gmi-serving.com/v1/docs; key gmiREALkey0123456789abcdefXYZ)'
)

#: _ANSWER_TEXT as an answer's sentence shows it.
_SAID = 'max_tokens exceeds the limit for this deployment at <host> (see <url>; key <redacted>)'


def _status_error(cls, status, text=_PROVIDER_TEXT):
    """An SDK status error as the client raises it, carrying the provider's own text."""
    return cls(text, response=httpx.Response(status, request=_REQUEST), body=None)


@pytest.mark.parametrize(
    'error, sentence',
    [
        (
            _status_error(openai.AuthenticationError, 401),
            'GMI Cloud: GMI Cloud refused the key: check the connection chosen for this node in Agent Connections',
        ),
        (
            openai.APITimeoutError(request=_REQUEST),
            'GMI Cloud: could not reach GMI Cloud (timed out): '
            'check the connection chosen for this node in Agent Connections',
        ),
        (
            openai.APIConnectionError(message=_PROVIDER_TEXT, request=_REQUEST),
            'GMI Cloud: could not reach GMI Cloud (unreachable): '
            'check the connection chosen for this node in Agent Connections',
        ),
    ],
    ids=['key', 'timeout', 'unreachable'],
)
def test_each_provider_error_is_one_fixed_sentence_with_the_error_as_its_cause(error, sentence):
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy.url(_BASE))

    mapped = chat.map_exception(error)

    assert str(mapped) == sentence
    assert mapped.__cause__ is error
    # No host, no key, none of the provider's text
    assert 'gmi-serving.com' not in str(mapped) and 'REAL' not in str(mapped) and 'provider says' not in str(mapped)


@pytest.mark.parametrize(
    'error, sentence',
    [
        (
            _status_error(openai.BadRequestError, 400, _ANSWER_TEXT),
            f'GMI Cloud: GMI Cloud answered with an error (HTTP 400): {_SAID}',
        ),
        (
            _status_error(openai.PermissionDeniedError, 403, _ANSWER_TEXT),
            'GMI Cloud: GMI Cloud refused the key: check the connection chosen for this node in Agent Connections '
            f'({_SAID})',
        ),
        (
            _status_error(openai.NotFoundError, 404, _ANSWER_TEXT),
            "GMI Cloud: the model does not exist at GMI Cloud: check the node's Model, and that the "
            f'endpoint host of the connection chosen for this node in Agent Connections serves it ({_SAID})',
        ),
        (
            _status_error(openai.RateLimitError, 429, _ANSWER_TEXT),
            f'GMI Cloud: GMI Cloud is limiting requests (rate limit): {_SAID}',
        ),
        (
            _status_error(openai.InternalServerError, 502, _ANSWER_TEXT),
            f'GMI Cloud: GMI Cloud answered with an error (HTTP 502): {_SAID}',
        ),
        (
            _status_error(openai.InternalServerError, 502, 'Error code: 502'),
            'GMI Cloud: GMI Cloud answered with an error (HTTP 502): the run log holds its message',
        ),
    ],
    ids=['bad-request', 'forbidden', 'model', 'rate-limit', 'other', 'other-no-words'],
)
def test_an_answer_carries_the_providers_words_without_host_url_or_key(error, sentence):
    """Any answer but a 401 shows why, as GMI Cloud said it, sanitized (the node showed {error} before E3a)."""
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy.url(_BASE))

    mapped = chat.map_exception(error)

    assert str(mapped) == sentence
    assert mapped.__cause__ is error
    assert 'gmi-serving.com' not in str(mapped) and 'REAL' not in str(mapped)


def test_an_error_that_is_not_an_answer_from_the_api_is_left_to_the_base():
    """No status, not the SDK's: the chat base handles it."""
    error = ValueError('not an SDK error')
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy.url(_BASE))

    assert chat.map_exception(error) is error


def test_a_timeout_and_a_transport_failure_are_retried_and_a_refused_key_is_not():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy.url(_BASE))

    assert chat.is_retryable_error(openai.APITimeoutError(request=_REQUEST))
    assert chat.is_retryable_error(openai.APIConnectionError(request=_REQUEST))
    assert chat.is_retryable_error(_status_error(openai.RateLimitError, 429))
    assert not chat.is_retryable_error(_status_error(openai.AuthenticationError, 401))
