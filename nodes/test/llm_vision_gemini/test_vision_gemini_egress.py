# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Gemini Vision node reaches the Gemini API through its connection at the egress proxy, never with a key of its own.

The node's service declares a ``gemini`` credential and no key, so its config
holds none. ``IGlobal.beginGlobal`` hands the chat ``self.server.credential()``,
and every google-genai client the chat builds (one per call, on its worker
thread) is aimed at the connection's proxy URL with a placeholder key and the
chat's httpx clients carrying the proxy's hooks. These tests run the real SDK
against a stand-in proxy on a local port and check what reached it: the
provider's path under the connection's URL, the label and the engine's token
the hooks add, and no key but the placeholder, in the ``x-goog-api-key``
header the type writes the connection's key into.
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
from rocketlib.process import ProcessApi  # noqa: E402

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
        from llm_vision_gemini import gemini_vision
        from llm_vision_gemini.IGlobal import IGlobal
    finally:
        if saved is None:
            sys.modules.pop('depends', None)
        else:
            sys.modules['depends'] = saved
    return gemini_vision, IGlobal


gemini_vision, IGlobal = _import_node()

#: The node's logical type (its protocol); its directory is llm_vision_gemini.
_LOGICAL_TYPE = 'image_vision_gemini'

#: The schema's default model.
_MODEL = 'models/gemini-2.5-flash'

#: The connection's path at the proxy: the type's name (it has no clientBase).
_BASE = '/h/gemini'

#: The provider's path of a generation on the tests' model, under the connection's URL.
_GENERATE = f'{_BASE}/v1beta/{_MODEL}:generateContent'

#: What the stand-in answers a generation with: the answer and its usage.
_RESPONSE = {
    'candidates': [
        {'content': {'role': 'model', 'parts': [{'text': 'A brown square.'}]}, 'finishReason': 'STOP', 'index': 0}
    ],
    'usageMetadata': {'promptTokenCount': 260, 'candidatesTokenCount': 4, 'totalTokenCount': 264},
    'modelVersion': 'gemini-2.5-flash',
}


def _png() -> bytes:
    """A small real PNG."""
    from PIL import Image

    buffer = io.BytesIO()
    Image.new('RGB', (8, 8), (120, 80, 40)).save(buffer, format='PNG')
    return buffer.getvalue()


def _view(**config):
    """The node's config resolved through the engine's schema."""
    schema = rocketlib.getServiceSchema(_LOGICAL_TYPE)
    assert schema is not None, f'{_LOGICAL_TYPE} is not registered with the engine'
    return resolveConfig(schema, config)


def _chat(proxy: StandInProxy):
    """The chat as the IGlobal builds it, on a connection whose proxy URL is the stand-in's: ``(chat, view)``."""
    view = _view()
    credential = egress_credential(proxy.url(_BASE))
    chat = gemini_vision.Chat(
        _LOGICAL_TYPE, view.restricted(refuse_params=True), {}, process=ProcessApi(), credential=credential
    )
    return chat, view


def _question() -> Question:
    """One image as context and a prompt, as the instance builds it."""
    question = Question()
    question.addContext('data:image/png;base64,' + base64.b64encode(_png()).decode('ascii'))
    question.addQuestion('Describe this image.')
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
    service = _parse_service_json(str(NODES_SRC / 'llm_vision_gemini' / 'services.json'))

    assert service['credentials'] == {'type': 'gemini'}
    assert 'apikey' not in json.dumps([service['properties'], service['propertyDefinitions']])
    # A pipe written with a key converts: the key is dropped, never refused
    assert 'apikey' in service['legacy']['dropped']
    assert all('apikey' not in profile for profile in service['legacy']['profiles'].values())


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


def test_an_image_goes_to_the_connections_url_with_the_label_and_no_key():
    with StandInProxy(_RESPONSE) as proxy:
        chat, view = _chat(proxy)
        call = chat.resolve_call(view.overlay({'systemPrompt': 'Answer in French.'}))
        with chat.calling(call):
            answer = chat.chat(_question())

    assert answer.getText() == 'A brown square.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, _GENERATE)
    image, prompt = request['body']['contents'][0]['parts']
    assert base64.b64decode(image['inlineData']['data']) == _png() and prompt['text'] == 'Describe this image.'
    assert request['body']['systemInstruction']['parts'][0]['text'] == 'Answer in French.'
    assert request['body']['generationConfig']['maxOutputTokens'] == call.output_tokens


def test_each_call_builds_its_sdk_client_on_the_chats_proxy_clients():
    """A call's fresh google-genai client sends through the chat's httpx clients, at the connection's URL."""
    with StandInProxy(_RESPONSE) as proxy:
        chat, _ = _chat(proxy)

    for client in (chat._client, chat._genai_client()):
        api = client._api_client
        assert api.vertexai is False and api.api_key == PLACEHOLDER_KEY
        assert api._http_options.base_url == proxy.url(_BASE)
        assert api._httpx_client is chat._http_client
        assert api._async_httpx_client is chat._http_async_client
    assert chat._genai_client() is not chat._client


def test_the_sdks_stream_goes_through_the_proxy_too():
    """A streamed generation (``streamGenerateContent``, SSE) sends through the same client and hooks."""
    with StandInProxy(_RESPONSE) as proxy:
        chat, _ = _chat(proxy)
        chunks = list(chat._genai_client().models.generate_content_stream(model=_MODEL, contents='Hi'))

    assert ''.join(chunk.text for chunk in chunks) == 'A brown square.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, f'{_BASE}/v1beta/{_MODEL}:streamGenerateContent?alt=sse')


def test_an_async_request_goes_through_the_proxy_with_the_async_hook():
    with StandInProxy(_RESPONSE) as proxy:
        chat, _ = _chat(proxy)
        reply = asyncio.run(chat._client.aio.models.generate_content(model=_MODEL, contents='Hi'))

    assert reply.text == 'A brown square.'
    (request,) = proxy.requests
    _assert_through_the_proxy(request, _GENERATE)


def test_each_request_is_bounded_a_little_past_the_calls_own_limit():
    """
    Every request carries a 35 s limit, past the call's 30 s wait on its worker thread.

    A call that gives up leaves its thread's request running on the chat's one
    shared httpx pool; with no limit (google-genai's default, which httpx takes
    as none whatever the client's own) enough abandoned calls would hold every
    pooled connection. Bounded, each one ends on its own and frees its connection.
    """
    seen = []
    with StandInProxy(_RESPONSE) as proxy:
        chat, view = _chat(proxy)
        chat._http_client.event_hooks['request'].append(lambda request: seen.append(request.extensions['timeout']))
        with chat.calling(chat.resolve_call(view)):
            chat.chat(_question())

    assert seen == [{'connect': 35.0, 'read': 35.0, 'write': 35.0, 'pool': 35.0}]
    assert gemini_vision._REQUEST_TIMEOUT_MS / 1000 > gemini_vision._HARD_TIMEOUT


def test_closing_the_chat_closes_the_client_the_sdk_sends_through():
    with StandInProxy(_RESPONSE) as proxy:
        chat, _ = _chat(proxy)
        chat.close()

    assert chat._http_client.is_closed
