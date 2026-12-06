# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Accessibility Describe node reaches the Gemini API through its connection at the egress proxy, never with a key of its own.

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
import base64
import io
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

from test._egress import ENGINE_TOKEN, LABEL, StandInProxy, egress_credential  # noqa: E402
from test.framework.discovery import _parse_service_json  # noqa: E402

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))


def _import_node():
    """The node's driver and IGlobal, imported with ``depends`` stood in (the driver loads its requirements on import)."""
    saved = sys.modules.get('depends')
    sys.modules['depends'] = SimpleNamespace(depends=lambda _requirements: None)
    try:
        from accessibility_describe import accessibility_vision
        from accessibility_describe.IGlobal import IGlobal
    finally:
        if saved is None:
            sys.modules.pop('depends', None)
        else:
            sys.modules['depends'] = saved
    return accessibility_vision, IGlobal


accessibility_vision, IGlobal = _import_node()

_LOGICAL_TYPE = 'accessibility_describe'

#: The schema's default model (a bare id: the SDK adds ``models/``).
_MODEL = 'gemini-2.5-flash'

#: The connection's path at the proxy: the type's name (it has no clientBase).
_BASE = '/h/gemini'

#: The provider's path of a generation on the default model, under the connection's URL.
_GENERATE = f'{_BASE}/v1beta/models/{_MODEL}:generateContent'

#: What the stand-in answers a generation with: the description and its usage.
_RESPONSE = {
    'candidates': [
        {'content': {'role': 'model', 'parts': [{'text': 'A clear hallway.'}]}, 'finishReason': 'STOP', 'index': 0}
    ],
    'usageMetadata': {'promptTokenCount': 300, 'candidatesTokenCount': 4, 'totalTokenCount': 304},
    'modelVersion': _MODEL,
}


def _png() -> bytes:
    """A small real PNG."""
    from PIL import Image

    buffer = io.BytesIO()
    Image.new('RGB', (8, 8), (40, 80, 120)).save(buffer, format='PNG')
    return buffer.getvalue()


def _view(**config):
    """The node's config resolved through the engine's schema."""
    schema = rocketlib.getServiceSchema(_LOGICAL_TYPE)
    assert schema is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    return resolveConfig(schema, config)


def _chat(proxy: StandInProxy):
    """The chat as the IGlobal builds it, on a connection whose proxy URL is the stand-in's."""
    credential = egress_credential(proxy.url(_BASE))
    return accessibility_vision.Chat(_LOGICAL_TYPE, _view().restricted(refuse_params=True), {}, credential)


def _question() -> Question:
    """One image as context and a prompt, as the instance builds it."""
    question = Question()
    question.addContext('data:image/png;base64,' + base64.b64encode(_png()).decode('ascii'))
    question.addQuestion('Describe this image for a blind person.')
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
    glb = SimpleNamespace(
        IEndpoint=SimpleNamespace(endpoint=SimpleNamespace(bag={})), server=rocketlib.NodeServer(), chat=None
    )

    with pytest.raises(rocketlib.GatewayError, match='has no connection'):
        IGlobal.beginGlobal(glb)
    assert glb.chat is None


# =============================================================================
# The client, through a stand-in proxy
# =============================================================================


def test_an_image_goes_to_the_connections_url_with_the_label_and_no_key():
    with StandInProxy(_RESPONSE) as proxy:
        chat = _chat(proxy)
        answer = chat.chat(_question(), system_prompt='Lead with hazards.')

    assert answer.getText() == 'A clear hallway.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, _GENERATE)
    image, prompt = request['body']['contents'][0]['parts']
    assert base64.b64decode(image['inlineData']['data']) == _png()
    assert prompt['text'] == 'Describe this image for a blind person.'
    assert request['body']['systemInstruction']['parts'][0]['text'] == 'Lead with hazards.'
    assert request['body']['generationConfig'] == {'temperature': 0.3, 'maxOutputTokens': 1024}


def test_the_sdks_stream_goes_through_the_proxy_too():
    """A streamed generation (``streamGenerateContent``, SSE) sends through the same client and hooks."""
    with StandInProxy(_RESPONSE) as proxy:
        chat = _chat(proxy)
        chunks = list(chat._client.models.generate_content_stream(model=_MODEL, contents='Hi'))

    assert ''.join(chunk.text for chunk in chunks) == 'A clear hallway.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, f'{_BASE}/v1beta/models/{_MODEL}:streamGenerateContent?alt=sse')


def test_an_async_request_goes_through_the_proxy_with_the_async_hook():
    with StandInProxy(_RESPONSE) as proxy:
        chat = _chat(proxy)
        reply = asyncio.run(chat._client.aio.models.generate_content(model=_MODEL, contents='Hi'))

    assert reply.text == 'A clear hallway.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, _GENERATE)


def test_each_request_carries_the_sdks_own_timeout_not_the_clients_default():
    """
    google-genai sends a timeout with every request (``HttpOptions.timeout``, none by default), as before the proxy.

    The egress clients set no timeout of their own; a request sent without one
    would get httpx's 5 s default and a slow description would die there.
    """
    seen = []
    with StandInProxy(_RESPONSE) as proxy:
        chat = _chat(proxy)
        chat._http_client.event_hooks['request'].append(lambda request: seen.append(request.extensions['timeout']))
        chat.chat(_question())

    assert seen == [{'connect': None, 'read': None, 'write': None, 'pool': None}]


def test_the_client_is_aimed_at_the_proxy_with_a_placeholder_key():
    with StandInProxy(_RESPONSE) as proxy:
        chat = _chat(proxy)

    api = chat._client._api_client
    assert api.vertexai is False and api.api_key == PLACEHOLDER_KEY
    assert api._http_options.base_url == proxy.url(_BASE)
    assert api._httpx_client is chat._http_client
    assert api._async_httpx_client is chat._http_async_client


def test_closing_the_chat_closes_the_client_the_sdk_sends_through():
    with StandInProxy(_RESPONSE) as proxy:
        chat = _chat(proxy)
        chat.close()

    assert chat._http_client.is_closed
