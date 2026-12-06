# =============================================================================
# MIT License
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
llm_vision_mistral reaches Mistral AI through the egress proxy, on a connection, holding no key (E3a).

A stand-in for the proxy records what reaches it: the connection's URL (the
``mistral`` type has no clientBase, so the SDK's own ``/v1`` paths follow it),
the label and the engine's token the hooks add, and only the placeholder key.
The node sends one request per image (its ``chat()`` takes no stream
callbacks); the SDK's stream goes through the same clients and is checked
too. mistralai sends its own timeout with each request (300 s), so the
clients' own default never applies.
"""

import asyncio
import base64
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip('mistralai.client')
pytest.importorskip('mistral_common')

import rocketlib  # noqa: E402
from rocketlib.config import ConfigError, resolveConfig  # noqa: E402
from rocketlib.gateway import GatewayError, NodeServer  # noqa: E402

from ai.common.schema import Question  # noqa: E402
from ai.egress.client import PLACEHOLDER_KEY  # noqa: E402
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER  # noqa: E402

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential  # noqa: E402
from test.framework.discovery import _parse_service_json  # noqa: E402

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from llm_vision_mistral import mistral_vision  # noqa: E402
from llm_vision_mistral.IGlobal import IGlobal  # noqa: E402

#: The engine's name for the node (its protocol): the services.json lives in llm_vision_mistral.
_LOGICAL_TYPE = 'image_vision_mistral'

#: The connection's path at the proxy: the type's name (it has no clientBase).
_BASE = '/h/mistral'

#: The path the SDK sends a chat completion to, after the connection's URL.
_PATH = '/v1/chat/completions'

#: The timeout mistralai sends with each request when neither the call nor the client names one.
_SDK_TIMEOUT = {'connect': 300.0, 'read': 300.0, 'write': 300.0, 'pool': 300.0}

#: The image every question carries: a 1x1 PNG, as a data URI.
_IMAGE = 'data:image/png;base64,' + base64.b64encode(
    bytes.fromhex(
        '89504e470d0a1a0a0000000d4948445200000001000000010806000000'
        '1f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082'
    )
).decode('ascii')

#: What the stand-in answers a chat completion with.
_COMPLETION = {
    'id': 'cmpl-1',
    'object': 'chat.completion',
    'created': 0,
    'model': 'mistral-large-2512',
    'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': 'A red dot.'}, 'finish_reason': 'stop'}],
    'usage': {'prompt_tokens': 50, 'completion_tokens': 4, 'total_tokens': 54},
}


def _sse(events):
    """A Mistral event stream: a ``data:`` line per event, then the end marker."""
    return (''.join(f'data: {json.dumps(e)}\n\n' for e in events) + 'data: [DONE]\n\n').encode()


#: The stream the stand-in answers a streamed chat completion with: the answer in two pieces, the usage on the last.
_CHUNK = {'id': 'cmpl-1', 'object': 'chat.completion.chunk', 'created': 0, 'model': 'mistral-large-2512'}
_STREAM = _sse(
    [
        {
            **_CHUNK,
            'choices': [{'index': 0, 'delta': {'role': 'assistant', 'content': 'A red'}, 'finish_reason': None}],
        },
        {
            **_CHUNK,
            'choices': [{'index': 0, 'delta': {'content': ' dot.'}, 'finish_reason': 'stop'}],
            'usage': {'prompt_tokens': 50, 'completion_tokens': 4, 'total_tokens': 54},
        },
    ]
)


def _view(**config):
    """The node's config resolved through the engine's schema."""
    schema = rocketlib.getServiceSchema(_LOGICAL_TYPE)
    assert schema is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    return resolveConfig(schema, {'model': 'mistral-large-2512', **config})


def _chat(proxy: StandInProxy):
    """The chat as the IGlobal builds it, on a connection whose proxy URL is the stand-in's: ``(chat, view)``."""
    view = _view()
    credential = egress_credential(proxy.url(_BASE))
    return mistral_vision.Chat(_LOGICAL_TYPE, view.restricted(refuse_params=True), {}, credential), view


def _image_question() -> Question:
    """One image as context and a prompt, as the instance builds it."""
    question = Question()
    question.addContext(_IMAGE)
    question.addQuestion('Describe this image.')
    return question


def _record_timeouts(chat):
    """Record the timeout each request the chat's sync client sends carries (``extensions['timeout']``)."""
    timeouts = []
    chat._http_client.event_hooks['request'].append(lambda request: timeouts.append(request.extensions['timeout']))
    return timeouts


def _assert_through_the_proxy(request):
    """One request reached the connection's URL with the label, the engine's token and the placeholder key only."""
    headers = request['headers']
    assert request['path'] == f'{_BASE}{_PATH}'
    assert headers[CREDENTIAL_HEADER] == LABEL
    assert headers[ENGINE_HEADER] == ENGINE_TOKEN
    assert headers['authorization'] == f'Bearer {PLACEHOLDER_KEY}'


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_mistral_credential_and_no_key():
    service = _parse_service_json(str(NODES_SRC / 'llm_vision_mistral' / 'services.json'))

    assert service['credentials'] == {'type': 'mistral'}
    assert 'apikey' not in json.dumps([service['properties'], service['propertyDefinitions']])
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())


def test_the_config_holds_no_key():
    with pytest.raises(ConfigError, match='apikey'):
        _view(apikey='REAL-mistral-key')


# =============================================================================
# The client, through a stand-in proxy
# =============================================================================


def test_an_image_goes_to_the_connections_url_with_the_label_and_no_key():
    with StandInProxy(_COMPLETION) as proxy:
        chat, view = _chat(proxy)
        with chat.calling(chat.resolve_call(view)):
            answer = chat.chat(_image_question())

    assert answer.getText() == 'A red dot.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request)
    body = request['body']
    assert body['model'] == 'mistral-large-2512'
    user = [message for message in body['messages'] if message['role'] == 'user'][0]
    assert {'type': 'image_url', 'image_url': _IMAGE} in user['content']


def test_each_request_carries_the_sdks_own_timeout_not_the_clients_default():
    """The SDK sends 300 s with every request (chat.py: timeout_ms defaults to 300000), so httpx's 5 s never applies."""
    with StandInProxy(_COMPLETION) as proxy:
        chat, view = _chat(proxy)
        timeouts = _record_timeouts(chat)
        with chat.calling(chat.resolve_call(view)):
            chat.chat(_image_question())

    assert timeouts == [_SDK_TIMEOUT]
    # The clients set no timeout of their own: without the SDK's, a large image would end at 5 s
    assert chat._http_client.timeout.read == 5.0


def test_a_streamed_request_goes_through_the_proxy_with_the_label_and_its_usage():
    """The SDK's stream: the same clients, the same headers and timeout; the usage on the last chunk arrives."""
    messages = [
        {'role': 'user', 'content': [{'type': 'text', 'text': 'Describe.'}, {'type': 'image_url', 'image_url': _IMAGE}]}
    ]
    with StandInProxy(_COMPLETION, _STREAM) as proxy:
        chat, _ = _chat(proxy)
        timeouts = _record_timeouts(chat)
        events = list(chat._client.chat.stream(model='mistral-large-2512', messages=messages))

    assert ''.join(event.data.choices[0].delta.content for event in events) == 'A red dot.'
    usage = events[-1].data.usage
    assert (usage.prompt_tokens, usage.completion_tokens) == (50, 4)
    (request,) = proxy.requests
    _assert_through_the_proxy(request)
    assert request['body']['stream'] is True
    assert timeouts == [_SDK_TIMEOUT]


def test_an_async_request_goes_through_the_proxy_with_the_async_hook():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy)
        reply = asyncio.run(
            chat._client.chat.complete_async(model='mistral-large-2512', messages=[{'role': 'user', 'content': 'Hi'}])
        )

    assert reply.choices[0].message.content == 'A red dot.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request)


def test_closing_the_chat_closes_the_client_the_sdk_sends_through():
    with StandInProxy(_COMPLETION) as proxy:
        chat, _ = _chat(proxy)
        chat.close()

    assert chat._http_client.is_closed


# =============================================================================
# The IGlobal: the chat is built on the node's connection, or not at all
# =============================================================================


def _global(server, config=None):
    """The node's IGlobal over a stand-in endpoint bag, the given ``self.server`` and control config."""

    class _Global(IGlobal):
        IEndpoint = SimpleNamespace(endpoint=SimpleNamespace(bag={}))

    _Global.server = server
    if config is not None:
        _Global.config = config
    return _Global()


def test_the_iglobal_builds_the_chat_on_its_connection_and_closes_it_at_the_end():
    credential = egress_credential('http://127.0.0.1:7480/h/mistral')
    glb = _global(SimpleNamespace(credential=lambda: credential), _view().restricted(refuse_params=True))

    glb.beginGlobal()
    chat = glb._chat
    assert chat._credential is credential
    assert chat._client.sdk_configuration.get_server_details()[0] == credential.url

    glb.endGlobal()
    assert glb._chat is None and chat._http_client.is_closed


def test_a_node_with_no_connection_is_refused_before_it_builds_a_client(monkeypatch):
    """The server refuses such a start (TASK_AUTH_REQUIRED); an engine reached anyway builds nothing."""
    monkeypatch.setattr('rocketlib.gateway._gateway', SimpleNamespace())
    # A node whose config holds no connection's value gets the unbound server
    glb = _global(NodeServer())

    with pytest.raises(GatewayError, match='has no connection'):
        glb.beginGlobal()
    assert getattr(glb, '_chat', None) is None
