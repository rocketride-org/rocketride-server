# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Gemini node reaches the Gemini API through its connection at the egress proxy, never with a key of its own.

The node's service declares a ``gemini`` credential and no key, so its config
holds none. ``IGlobal.beginGlobal`` hands the chat ``self.server.credential()``,
and the google-genai client is built on the connection's proxy URL with a
placeholder key and the httpx clients carrying the proxy's hooks. These tests
run the real SDK against a stand-in proxy on a local port and check what
reached it: the provider's path under the connection's URL, the label and the
engine's token the hooks add, and no key but the placeholder, in the
``x-goog-api-key`` header the type writes the connection's key into.
"""

import asyncio
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip('google.genai')

import rocketlib  # noqa: E402
from rocketlib.config import ConfigError, resolveConfig  # noqa: E402

from ai.common.schema import Question  # noqa: E402
from ai.egress.client import PLACEHOLDER_KEY  # noqa: E402
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER  # noqa: E402
from ai.web.metrics.metrics import metrics  # noqa: E402

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential  # noqa: E402
from test.framework.discovery import _parse_service_json  # noqa: E402

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_gemini import gemini  # noqa: E402
from llm_gemini.IGlobal import IGlobal  # noqa: E402

_LOGICAL_TYPE = 'llm_gemini'

#: The model the tests' calls run on (the test block's profile).
_MODEL = 'models/gemini-2.5-flash'

#: The connection's path at the proxy: the type's name (it has no clientBase).
_BASE = '/h/gemini'

#: The provider's path of a generation on the tests' model, under the connection's URL.
_GENERATE = f'{_BASE}/v1beta/{_MODEL}:generateContent'

#: What the stand-in answers a generation with: the answer and its usage.
_RESPONSE = {
    'candidates': [{'content': {'role': 'model', 'parts': [{'text': 'Four.'}]}, 'finishReason': 'STOP', 'index': 0}],
    'usageMetadata': {'promptTokenCount': 10, 'candidatesTokenCount': 2, 'totalTokenCount': 12},
    'modelVersion': 'gemini-2.5-flash',
}


def _view(**config):
    """The node's config resolved through the engine's schema."""
    schema = rocketlib.getServiceSchema(_LOGICAL_TYPE)
    assert schema is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    return resolveConfig(schema, {'model': _MODEL, **config})


def _chat(proxy: StandInProxy):
    """The chat as the IGlobal builds it, on a connection whose proxy URL is the stand-in's: ``(chat, view)``."""
    view = _view()
    credential = egress_credential(proxy.url(_BASE))
    return gemini.Chat(_LOGICAL_TYPE, view.restricted(refuse_params=True), {}, credential), view


def _question() -> Question:
    """The tests' question."""
    question = Question()
    question.addQuestion('What is 2+2?')
    return question


def _assert_through_the_proxy(request, path):
    """One request reached the connection's URL with the label, the engine's token and the placeholder key only."""
    headers = request['headers']
    assert request['path'] == path
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    # The key rides where the type writes the connection's: never in the query
    assert headers['x-goog-api-key'] == PLACEHOLDER_KEY
    assert 'key=' not in path and 'authorization' not in headers


@pytest.fixture(autouse=True)
def _no_counters():
    """Each test reads only its own usage counters."""
    metrics.reset()
    yield
    metrics.reset()


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_gemini_credential_and_no_key():
    service = _parse_service_json(str(NODES_SRC / _LOGICAL_TYPE / 'services.json'))

    assert service['credentials'] == {'type': 'gemini'}
    assert 'apikey' not in json.dumps([service['properties'], service['propertyDefinitions']])
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())
    # The test run's key is its connection's
    assert 'apikey' in service['test']['connection']['secretFields']


def test_the_config_holds_no_key():
    with pytest.raises(ConfigError, match='apikey'):
        _view(apikey='AIza-REAL-key')


def test_a_node_with_no_connection_builds_no_client(monkeypatch):
    """No connection, no client: the node fails closed, with no key of its own to fall back on."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda _requirements: None))
    monkeypatch.setattr(rocketlib.gateway, '_gateway', SimpleNamespace(credential=lambda account, scopes=(): None))
    glb = SimpleNamespace(IEndpoint=SimpleNamespace(endpoint=SimpleNamespace(bag={})), server=rocketlib.NodeServer())

    with pytest.raises(rocketlib.GatewayError, match='has no connection'):
        IGlobal.beginGlobal(glb)
    assert getattr(glb, '_chat', None) is None


# =============================================================================
# The client, through a stand-in proxy
# =============================================================================


def test_a_question_goes_to_the_connections_url_with_the_label_and_no_key():
    with StandInProxy(_RESPONSE) as proxy:
        chat, view = _chat(proxy)
        call = chat.resolve_call(view)
        with chat.calling(call):
            answer = chat.chat(_question())

    assert answer.getText() == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, _GENERATE)
    assert 'What is 2+2?' in request['body']['contents'][0]['parts'][0]['text']
    assert request['body']['generationConfig']['maxOutputTokens'] == call.output_tokens


def test_a_streamed_question_goes_through_the_proxy_and_reports_its_usage():
    """
    The demo streams: its call goes through the proxy like any other, and its usage is counted.

    The node answers a streamed call with one generation (it has no stream of
    its own), and reports the response's ``usageMetadata``; the type's usage
    tap (``gemini``) reads the same field at the proxy.
    """
    chunks = []
    with StandInProxy(_RESPONSE) as proxy:
        chat, view = _chat(proxy)
        with chat.calling(chat.resolve_call(view)):
            answer = chat.chat(_question(), on_chunk=chunks.append)

    assert answer.getText() == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, _GENERATE)
    counters = metrics.report()['counters']
    assert counters['llm_input_tokens'] == 10 and counters['llm_output_tokens'] == 2


def test_the_sdks_stream_goes_through_the_proxy_too():
    """A streamed generation (``streamGenerateContent``, SSE) sends through the same client and hooks."""
    with StandInProxy(_RESPONSE) as proxy:
        chat, _ = _chat(proxy)
        chunks = list(chat._client.models.generate_content_stream(model=_MODEL, contents='What is 2+2?'))

    assert ''.join(chunk.text for chunk in chunks) == 'Four.'
    assert chunks[-1].usage_metadata.candidates_token_count == 2
    (request,) = proxy.requests
    _assert_through_the_proxy(request, f'{_BASE}/v1beta/{_MODEL}:streamGenerateContent?alt=sse')


def test_an_async_request_goes_through_the_proxy_with_the_async_hook():
    with StandInProxy(_RESPONSE) as proxy:
        chat, _ = _chat(proxy)
        reply = asyncio.run(chat._client.aio.models.generate_content(model=_MODEL, contents='Hi'))

    assert reply.text == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, _GENERATE)


def test_each_request_carries_the_sdks_own_timeout_not_the_clients_default():
    """
    google-genai sends a timeout with every request (``HttpOptions.timeout``, none by default), as before the proxy.

    The egress clients set no timeout of their own; a request sent without one
    would get httpx's 5 s default and a long generation would die there.
    """
    seen = []
    with StandInProxy(_RESPONSE) as proxy:
        chat, view = _chat(proxy)
        chat._http_client.event_hooks['request'].append(lambda request: seen.append(request.extensions['timeout']))
        with chat.calling(chat.resolve_call(view)):
            chat.chat(_question())

    assert seen == [{'connect': None, 'read': None, 'write': None, 'pool': None}]


def test_every_client_is_aimed_at_the_proxy_with_a_placeholder_key():
    with StandInProxy(_RESPONSE) as proxy:
        chat, _ = _chat(proxy)

    api = chat._client._api_client
    assert api.vertexai is False and api.api_key == PLACEHOLDER_KEY
    assert api._http_options.base_url == proxy.url(_BASE)
    assert api._httpx_client is chat._http_client
    assert api._async_httpx_client is chat._http_async_client
    # Not OpenAI-compatible: no raw openai client, so no stream without the hooks
    assert chat.raw_openai_client() is None


def test_closing_the_chat_closes_the_client_the_sdk_sends_through():
    with StandInProxy(_RESPONSE) as proxy:
        chat, _ = _chat(proxy)
        chat.close()

    assert chat._http_client.is_closed
