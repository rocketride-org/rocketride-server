# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Perplexity node reaches Perplexity through its connection at the egress proxy, never with a key of its own.

The node's service declares a ``perplexity`` credential and no key, so its
config holds none. ``IGlobal.beginGlobal`` hands the chat
``self.server.credential()``, and the chat's ``ChatOpenAI`` is aimed at the
connection's proxy URL with a placeholder key and the proxy's hooks. These
tests run the real SDK client against a stand-in proxy on a local port and
check what reached it: the provider's path under the connection's URL (the
type has no clientBase: Perplexity serves ``/chat/completions`` at its
root), the label and the engine's token the hooks add, no key but the
placeholder, and the per-model timeout the node sends with each request.
"""

import asyncio
import json
import sys
import types
from pathlib import Path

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

from llm_perplexity import IGlobal as perplexity_global  # noqa: E402
from llm_perplexity import perplexity  # noqa: E402

_LOGICAL_TYPE = 'llm_perplexity'

#: The connection's path at the proxy: the type's name (it has no clientBase).
_BASE = '/h/perplexity'

#: What the stand-in answers a chat completion with.
_COMPLETION = {
    'id': 'chatcmpl-1',
    'object': 'chat.completion',
    'created': 0,
    'model': 'sonar',
    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'Four.'}, 'finish_reason': 'stop'}],
    'usage': {'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7},
}


def _sse(events):
    """An OpenAI-compatible event stream: a ``data:`` line per event, then the end marker."""
    return (''.join(f'data: {json.dumps(e)}\n\n' for e in events) + 'data: [DONE]\n\n').encode()


#: The stream the stand-in answers a streamed chat completion with: the answer in two pieces, then the usage.
_CHUNK = {'id': 'chatcmpl-1', 'object': 'chat.completion.chunk', 'created': 0, 'model': 'sonar'}
_STREAM = _sse(
    [
        {**_CHUNK, 'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'Fo'}, 'finish_reason': None}]},
        {**_CHUNK, 'choices': [{'index': 0, 'delta': {'content': 'ur.'}, 'finish_reason': 'stop'}]},
        {**_CHUNK, 'choices': [], 'usage': {'prompt_tokens': 5, 'completion_tokens': 2, 'total_tokens': 7}},
    ]
)


def _limit(seconds):
    """The httpx timeout a request carries when the SDK sends ``timeout=seconds`` with it."""
    return {'connect': seconds, 'read': seconds, 'write': seconds, 'pool': seconds}


def _service():
    """This tree's service definition of the node."""
    return _parse_service_json(str(NODES_SRC / _LOGICAL_TYPE / 'services.json'))


def _view(**config):
    """The node's config resolved through the engine's schema."""
    schema = rocketlib.getServiceSchema(_LOGICAL_TYPE)
    assert schema is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    return resolveConfig(schema, {'model': 'sonar', **config})


def _chat(proxy: StandInProxy, **config):
    """The chat as the IGlobal builds it, on a connection whose proxy URL is the stand-in's: ``(chat, view)``."""
    view = _view(**config)
    credential = egress_credential(proxy.url(_BASE))
    return perplexity.Chat(_LOGICAL_TYPE, view.restricted(refuse_params=True), {}, credential), view


def _record_timeouts(chat):
    """The timeout each request the chat's sync client sends carries, as the request's ``extensions`` hold it."""
    timeouts = []
    chat._http_client.event_hooks['request'].append(lambda request: timeouts.append(request.extensions['timeout']))
    return timeouts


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


def test_the_service_declares_a_perplexity_credential_and_no_key():
    service = _service()

    assert service['credentials'] == {'type': 'perplexity'}
    assert 'apikey' not in json.dumps([service['properties'], service['propertyDefinitions']])
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())


def test_the_config_holds_no_key():
    with pytest.raises(ConfigError, match='apikey'):
        _view(apikey='pplx-REAL-key')


# =============================================================================
# The clients, through a stand-in proxy
# =============================================================================


@pytest.mark.parametrize('model, seconds', [('sonar', 60), ('sonar-reasoning-pro', 120), ('sonar-deep-research', 180)])
def test_a_question_goes_to_the_connections_url_with_the_label_no_key_and_its_models_timeout(model, seconds):
    """The node's own per-model timeout rides each request, as before the proxy, not the client's 5 s default."""
    metrics.reset()
    with StandInProxy(_COMPLETION) as proxy:
        chat, view = _chat(proxy)
        timeouts = _record_timeouts(chat)
        question = Question()
        question.addQuestion('What is 2+2?')
        with chat.calling(chat.resolve_call(view.overlay({'model': model}))):
            answer = chat.chat(question)

    assert answer.getText() == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')
    assert request['body']['model'] == model
    assert timeouts == [_limit(seconds)]
    counters = metrics.report()['counters']
    assert counters['llm_input_tokens'] == 5 and counters['llm_output_tokens'] == 2


def test_a_streamed_request_goes_through_the_proxy_and_reports_its_usage():
    """
    The node's chat answers in one piece; its client streams through the proxy like any request.

    The stream asks for its usage (the type has no includeUsage: the client
    asks) and carries the call's timeout.
    """
    with StandInProxy(_COMPLETION, _STREAM) as proxy:
        chat, view = _chat(proxy)
        timeouts = _record_timeouts(chat)
        with chat.calling(chat.resolve_call(view)):
            chunks = list(chat.bound_llm().stream('What is 2+2?'))

    assert ''.join(chunk.content for chunk in chunks) == 'Four.'
    usage = [chunk.usage_metadata for chunk in chunks if chunk.usage_metadata]
    assert [(u['input_tokens'], u['output_tokens']) for u in usage] == [(5, 2)]
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')
    assert request['body']['stream'] is True
    assert request['body']['stream_options'] == {'include_usage': True}
    assert timeouts == [_limit(60)]


def test_an_async_request_goes_through_the_proxy_with_the_async_hook():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy)
        reply = asyncio.run(chat._llm.bind(model='sonar').ainvoke('Hi'))

    assert reply.content == 'Four.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, '/chat/completions')


def test_every_client_is_aimed_at_the_proxy_with_a_placeholder_key():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy)
        url = proxy.url(_BASE)
        # The raw client a reasoning stream would use sends through the chat's client too
        raw = chat.raw_openai_client()

    llm = chat._llm
    assert llm.openai_api_base == url
    assert llm.openai_api_key.get_secret_value() == PLACEHOLDER_KEY
    assert llm.http_client is chat._http_client
    assert llm.http_async_client is chat._http_async_client
    assert llm.max_retries == 0
    assert str(raw.base_url).rstrip('/') == url
    assert raw.api_key == PLACEHOLDER_KEY
    assert raw._client is chat._http_client


def test_closing_the_chat_closes_the_client_the_sdk_sends_through():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy)
        chat.close()

    assert chat._http_client.is_closed


# =============================================================================
# A node with no connection
# =============================================================================


def test_a_node_with_no_connection_builds_no_chat(monkeypatch):
    """The server names no connection for the node: the start is refused before any client exists."""

    class _Gateway:
        def credential(self, account, scopes=()):
            pytest.fail('a node with no connection never reaches the proxy')

    monkeypatch.setattr(gateway, '_gateway', _Gateway())
    monkeypatch.setattr(perplexity, 'Chat', lambda *args: pytest.fail('no chat without a connection'))
    node = perplexity_global.IGlobal()
    node.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig={'model': 'sonar'})
    node.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(bag={}))

    with pytest.raises(GatewayError, match='has no connection'):
        node.beginGlobal()
    assert getattr(node, '_chat', None) is None
