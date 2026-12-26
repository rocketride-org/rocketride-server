# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The OpenAI Images node on the media base, against a stand-in for OpenAI's Images API.

The node runs as in an engine: its real ``IGlobal`` fetches its connection from a
``StandInServer``, its settings are the real resolved view of its own service
(``rocketride.image_generate_openai``) with the call's parameters overlaid, and its
requests go through the real openai SDK. Only the network is replaced: the SDK's HTTP
client is built on a transport that answers ``POST /v1/images/generations`` from the
test's script, as the API does, and whose close ends a request in flight, as closing a
real connection does. The engine's binding and the files door are the media base's
stand-ins (``nodes/test/media_fakes.py``), which record what the base writes.

Needs the engine's Python with the node synced into it (``rocketlib.getServiceSchema``
must know the service).
"""

from __future__ import annotations

import base64
import json
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Tuple

import pytest
import rocketlib
from rocketlib import APERR, AVI_ACTION, Ec
from rocketlib.config import NodeInfo, resolveConfig
from rocketlib.testing.credentials import StandInServer

from ai.common.media import MediaCancelled, MediaJob, MediaUrl

from ..media_fakes import fake_node, question

openai = pytest.importorskip('openai')
httpx = pytest.importorskip('httpx')

from nodes.image_generate_openai import openai_images
from nodes.image_generate_openai.IGlobal import IGlobal
from nodes.image_generate_openai.IInstance import IInstance

SERVICE = 'rocketride.image_generate_openai'
KEY = 'test-image-key'
PNG_1 = b'\x89PNG\r\n\x1a\n' + b'first' * 50
PNG_2 = b'\x89PNG\r\n\x1a\n' + b'second' * 50
PNG_3 = b'\x89PNG\r\n\x1a\n' + b'third' * 50
USAGE = {
    'input_tokens': 12,
    'input_tokens_details': {'image_tokens': 0, 'text_tokens': 12},
    'output_tokens': 4160,
    'total_tokens': 4172,
}

#: The settings an LLM may set through the tool: the model, the count, moderation and partial images are not
TOOL_SETTINGS = {'size', 'quality', 'background', 'outputFormat', 'outputCompression'}


# ---------------------------------------------------------------------------
# OpenAI's Images API, as the SDK reaches it
# ---------------------------------------------------------------------------


class ImagesApi(httpx.BaseTransport):
    """
    The transport under the SDK's HTTP client: each request is answered by the test's script.

    Attributes:
        requests: Each request's JSON body, in order.
        closed: Set when the client is closed, which ends a request the script holds open.
    """

    def __init__(self, answer: Callable[['ImagesApi', httpx.Request], httpx.Response]) -> None:
        """
        Args:
            answer: Builds the response to one request.
        """
        self._answer = answer
        self.requests: List[Dict[str, Any]] = []
        self.paths: List[str] = []
        self.closed = threading.Event()

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        """Record the request, then answer it."""
        self.paths.append(request.url.path)
        self.requests.append(json.loads(request.content))
        return self._answer(self, request)

    def close(self) -> None:
        """What closing a connection pool does to a request in flight: it ends."""
        self.closed.set()


def _b64(data: bytes) -> str:
    """The bytes as the API's ``b64_json``."""
    return base64.b64encode(data).decode('ascii')


def _images(*images: bytes, output_format: str = 'png', size: str = '1024x1024') -> Callable:
    """An answer of one ``ImagesResponse`` holding ``images`` as base64, with usage."""

    def answer(api: ImagesApi, request: httpx.Request) -> httpx.Response:
        body = {
            'created': 1766577600,
            'data': [{'b64_json': _b64(image)} for image in images],
            'background': 'opaque',
            'output_format': output_format,
            'quality': 'low',
            'size': size,
            'usage': USAGE,
        }
        return httpx.Response(200, json=body, request=request)

    return answer


def _error(status: int, error: Dict[str, Any]) -> Callable:
    """An answer of the API's error body with ``status``."""

    def answer(api: ImagesApi, request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={'error': error}, request=request)

    return answer


def _stream(partials: int, image: bytes) -> Callable:
    """A streamed answer: ``partials`` partial images, then the completed image, as server-sent events."""

    def answer(api: ImagesApi, request: httpx.Request) -> httpx.Response:
        common = {'background': 'opaque', 'created_at': 1766577600, 'output_format': 'png', 'quality': 'low'}
        events = []
        for index in range(partials):
            partial = {
                **common,
                'type': 'image_generation.partial_image',
                'b64_json': _b64(b'partial-%d' % index),
                'partial_image_index': index,
                'size': '1024x1024',
            }
            events.append(f'event: image_generation.partial_image\ndata: {json.dumps(partial)}\n\n')
        completed = {
            **common,
            'type': 'image_generation.completed',
            'b64_json': _b64(image),
            'size': '1024x1024',
            'usage': USAGE,
        }
        events.append(f'event: image_generation.completed\ndata: {json.dumps(completed)}\n\n')
        return httpx.Response(
            200,
            headers={'content-type': 'text/event-stream'},
            content=''.join(events).encode('utf-8'),
            request=request,
        )

    return answer


@pytest.fixture
def api(monkeypatch):
    """Install the stand-in API under the SDK; a test sets its script with ``api(answer)``."""
    real = openai.DefaultHttpxClient

    def install(answer: Callable) -> ImagesApi:
        """Answer the SDK's requests with ``answer``; returns the transport, which records them."""
        transport = ImagesApi(answer)
        monkeypatch.setattr(
            openai_images.openai_sdk,
            'DefaultHttpxClient',
            lambda **kwargs: real(transport=transport, **kwargs),
        )
        return transport

    return install


# ---------------------------------------------------------------------------
# The engine's side of one binding
# ---------------------------------------------------------------------------


#: The node's identity in its pipeline, as the engine gives every settings view (``config.node``)
NODE = NodeInfo(
    id='image_generate_openai_1',
    name='image_generate_openai_1',
    provider=SERVICE,
    physicalType='python',
    capabilities=0,
    controlId='c1',
)


def _node(monkeypatch, *, lanes=('answers',), params=None, allows='*', cancelled=lambda: False) -> IInstance:
    """
    The node as an engine runs it: its IGlobal started on a stand-in server, its settings the service's own.

    Args:
        lanes: The lanes listened on.
        params: This call's parameters (``params: {...}``), over the service's defaults.
        allows: The models the connection allows (``'*'`` or a list).
        cancelled: The request's cancel flag.
    """
    installed: List[str] = []
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=installed.append))

    class Global(IGlobal):
        server = StandInServer({'openai': {'apikey': KEY}}, scopes={'openai': {'model': allows}})

    glb = Global()
    glb.beginGlobal()
    # The node installs its own requirements before it imports the SDK
    assert [Path(path).resolve() for path in installed] == [
        (Path(openai_images.__file__).parent / 'requirements.txt').resolve()
    ]

    schema = rocketlib.getServiceSchema(SERVICE)
    assert schema is not None, f'the engine does not know {SERVICE}: sync the nodes into it'
    # The node's settings as the engine resolves them: the service's defaults with the caller's parameters
    settings = resolveConfig(schema, {}, NODE).overlay(params)
    return fake_node(IInstance, lanes=lanes, cancelled=cancelled, settings=settings, IGlobal=glb)


def _job(node: IInstance) -> MediaJob:
    """A job of the node's own, on the call's settings, as ``mediaAnswer`` makes one before ``generate``."""
    job = MediaJob(node, 'image')
    job.settings = node.settings
    return job


def _streams(node: IInstance) -> List[bytes]:
    """Each stream written down the image lane, its WRITEs joined, in order."""
    out: List[bytes] = []
    for action, _, buffer in node.instance.lane['image']:
        if action == AVI_ACTION.BEGIN:
            out.append(b'')
        elif action == AVI_ACTION.WRITE:
            out[-1] += buffer
    return out


def _stored(node: IInstance, item: Any) -> bytes:
    """The bytes of the file an image item names."""
    return node.files.tmp.files[item.value.path[len('.tmp/') :]]


# ---------------------------------------------------------------------------
# An image, as an item and down the lane
# ---------------------------------------------------------------------------


def test_an_image_comes_back_as_an_item_and_down_the_image_lane(monkeypatch, api):
    images = api(_images(PNG_1))
    node = _node(monkeypatch, lanes=('answers', 'image'))

    node.writeQuestions(question())

    answer = node.instance.answers[0]
    assert answer.error is None
    items = answer.items()
    assert [item.type for item in items] == ['image']
    assert items[0].value.mimeType == 'image/png' and items[0].value.url
    assert _stored(node, items[0]) == PNG_1
    assert _streams(node) == [PNG_1]
    # The question's text is the prompt; the defaults are the service's own
    assert images.paths == ['/v1/images/generations']
    body = images.requests[0]
    assert body['prompt'] == 'a red fox in the snow' and body['model'] == 'gpt-image-2.6-flare'
    assert {k: body[k] for k in ('n', 'size', 'quality', 'background', 'output_format', 'moderation')} == {
        'n': 1,
        'size': 'auto',
        'quality': 'auto',
        'background': 'auto',
        'output_format': 'png',
        'moderation': 'auto',
    }
    assert 'output_compression' not in body and 'stream' not in body
    assert answer.tokens == {
        'input': 12,
        'output': 4160,
        'cache_read': 0,
        'cache_creation': 0,
        'model': 'gpt-image-2.6-flare',
    }


def test_the_usage_is_booked_under_openai_as_the_openai_llm_node_does(monkeypatch, api):
    # The engine's own metrics singleton, as the LLM nodes' token tests read it
    from ai.web.metrics.metrics import metrics

    metrics._reset()
    api(_images(PNG_1))
    node = _node(monkeypatch)

    node.writeQuestions(question())

    counters = metrics._take_snapshot()['counters']
    assert counters['llm.input:openai:gpt-image-2.6-flare'] == 12
    assert counters['llm.output:openai:gpt-image-2.6-flare'] == 4160
    assert not [name for name in counters if 'generate_openai' in name]


def test_a_jpeg_is_typed_as_jpeg_and_sends_its_compression(monkeypatch, api):
    images = api(_images(PNG_1, output_format='jpeg'))
    node = _node(monkeypatch, params={'outputFormat': 'jpeg', 'outputCompression': 60})

    node.writeQuestions(question())

    item = node.instance.answers[0].items()[0]
    assert item.value.mimeType == 'image/jpeg' and item.value.path.endswith('.jpg')
    assert images.requests[0]['output_format'] == 'jpeg' and images.requests[0]['output_compression'] == 60


def test_with_only_the_lane_listening_nothing_is_stored_and_no_answer_is_written(monkeypatch, api):
    api(_images(PNG_1))
    node = _node(monkeypatch, lanes=('image',))

    node.writeQuestions(question())

    assert _streams(node) == [PNG_1]
    assert node.instance.answers == [] and node.files.tmp.opened == []


# ---------------------------------------------------------------------------
# Base64 and URL replies, and several images
# ---------------------------------------------------------------------------


def test_several_images_come_back_in_the_apis_order(monkeypatch, api):
    images = api(_images(PNG_1, PNG_2, PNG_3))
    node = _node(monkeypatch, lanes=('answers', 'image'), params={'n': 3})

    node.writeQuestions(question())

    items = node.instance.answers[0].items()
    assert [item.type for item in items] == ['image', 'image', 'image']
    assert [_stored(node, item) for item in items] == [PNG_1, PNG_2, PNG_3]
    assert _streams(node) == [PNG_1, PNG_2, PNG_3]
    assert images.requests[0]['n'] == 3


def test_a_url_reply_is_handed_to_the_base_as_a_provider_link(monkeypatch, api):
    link = 'https://images.openai.example/generated/abc.png'

    def answer(images: ImagesApi, request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={'created': 1766577600, 'data': [{'url': link}]}, request=request)

    api(answer)
    node = _node(monkeypatch)

    parts = list(node.generate(question(), _job(node)))

    # The base streams the link itself (its download is the base's, tested there): the node hands it on
    assert len(parts) == 1
    assert isinstance(parts[0].source, MediaUrl) and parts[0].source.url == link
    assert parts[0].mime_type is None and parts[0].kind is None


def test_base64_and_url_images_of_one_reply_keep_their_order(monkeypatch, api):
    link = 'https://images.openai.example/generated/two.png'

    def answer(images: ImagesApi, request: httpx.Request) -> httpx.Response:
        body = {'created': 1766577600, 'output_format': 'png', 'data': [{'b64_json': _b64(PNG_1)}, {'url': link}]}
        return httpx.Response(200, json=body, request=request)

    api(answer)
    node = _node(monkeypatch, params={'n': 2})

    parts = list(node.generate(question(), _job(node)))

    assert parts[0].source == PNG_1 and parts[0].mime_type == 'image/png' and parts[0].name == 'image-1.png'
    assert isinstance(parts[1].source, MediaUrl) and parts[1].source.url == link and parts[1].name == 'image-2.png'


def test_a_reply_with_no_image_fails_the_answer(monkeypatch, api):
    api(_images())
    node = _node(monkeypatch)

    node.writeQuestions(question())

    error = node.instance.answers[0].error
    assert error.code == 'provider_error' and 'returned no image' in error.message


# ---------------------------------------------------------------------------
# Partial images: progress only
# ---------------------------------------------------------------------------


def test_partial_images_are_progress_and_only_the_completed_image_is_answered(monkeypatch, api):
    images = api(_stream(2, PNG_2))
    node = _node(monkeypatch, lanes=('answers', 'image'), params={'partialImages': 2})

    node.writeQuestions(question())

    items = node.instance.answers[0].items()
    assert [item.type for item in items] == ['image'] and _stored(node, items[0]) == PNG_2
    assert _streams(node) == [PNG_2]
    assert images.requests[0]['stream'] is True and images.requests[0]['partial_images'] == 2


def test_each_partial_image_is_one_step_of_progress(monkeypatch, api):
    api(_stream(3, PNG_1))
    node = _node(monkeypatch, params={'partialImages': 3})
    request = openai_images.images_request(node.settings)
    steps: List[Tuple[int, Optional[int]]] = []
    client = node.IGlobal.open_client()
    try:
        reply = openai_images.generate_images(
            client, 'gpt-image-2.6-flare', 'a fox', request, on_partial=lambda s, t: steps.append((s, t))
        )
    finally:
        client.close()

    assert steps == [(1, 3), (2, 3), (3, 3)]
    assert [image.b64_json for image in reply.images] == [_b64(PNG_1)]


def test_partial_images_with_several_images_are_refused_before_openai_is_asked(monkeypatch, api):
    images = api(_images(PNG_1))
    node = _node(monkeypatch, params={'partialImages': 2, 'n': 2})

    node.writeQuestions(question())

    error = node.instance.answers[0].error
    assert error.code == 'invalid_request' and 'Partial images' in error.message
    assert images.requests == []


def test_a_transparent_jpeg_is_refused_before_openai_is_asked(monkeypatch, api):
    images = api(_images(PNG_1))
    node = _node(monkeypatch, params={'background': 'transparent', 'outputFormat': 'jpeg'})

    node.writeQuestions(question())

    error = node.instance.answers[0].error
    assert error.code == 'invalid_request' and 'png or webp' in error.message
    assert images.requests == []


# ---------------------------------------------------------------------------
# Refusals and errors
# ---------------------------------------------------------------------------


def test_a_content_policy_block_is_a_clear_refusal_on_the_answer(monkeypatch, api):
    api(
        _error(
            400,
            {
                'message': 'Your request was rejected by the safety system.',
                'type': 'image_generation_user_error',
                'param': None,
                'code': 'moderation_blocked',
                'moderation_details': {'moderation_stage': 'input', 'categories': ['violence']},
            },
        )
    )
    node = _node(monkeypatch)

    node.writeQuestions(question('a violent scene'))

    answer = node.instance.answers[0]
    assert answer.items() == []
    assert answer.error.code == 'invalid_request'
    # What was flagged, in our words; OpenAI's categories are its own words, in the run log
    assert answer.error.message == (
        "OpenAI's content policy blocked this image: the description was flagged. Change the description and try again."
    )


def test_a_block_of_the_generated_image_says_so(monkeypatch, api):
    api(
        _error(
            400,
            {
                'message': 'Generated image was rejected.',
                'type': 'image_generation_user_error',
                'param': None,
                'code': 'moderation_blocked',
                'moderation_details': {'moderation_stage': 'output', 'categories': []},
            },
        )
    )
    node = _node(monkeypatch)

    node.writeQuestions(question())

    assert node.instance.answers[0].error.message == (
        "OpenAI's content policy blocked this image: the generated image was flagged. Change the description and try again."
    )


def test_a_refused_key_is_a_provider_error_naming_the_connection(monkeypatch, api):
    api(
        _error(
            401,
            {
                'message': 'Incorrect API key provided: sk-tes***key.',
                'type': 'invalid_request_error',
                'param': None,
                'code': 'invalid_api_key',
            },
        )
    )
    node = _node(monkeypatch)

    node.writeQuestions(question())

    error = node.instance.answers[0].error
    assert (error.code, error.message) == (
        'provider_error',
        'OpenAI Images: OpenAI refused the key: check the connection chosen for this node in Agent Connections',
    )
    assert 'sk-tes' not in error.message and 'Incorrect API key' not in error.message


def test_a_rate_limit_is_a_provider_error_in_our_words(monkeypatch, api):
    api(
        _error(
            429,
            {
                'message': 'Rate limit reached for gpt-image in organization org-Acme1234 on images per min.',
                'type': 'requests',
                'param': None,
                'code': 'rate_limit_exceeded',
            },
        )
    )
    node = _node(monkeypatch)

    node.writeQuestions(question())

    error = node.instance.answers[0].error
    assert (error.code, error.message) == (
        'provider_error',
        "OpenAI Images: OpenAI is limiting requests (rate limit): try again later, or check the account's quota "
        'and balance; the run log holds its message',
    )
    assert 'org-Acme1234' not in error.message


def test_a_request_openai_calls_the_callers_to_fix_says_to_check_the_settings_not_openais_words(monkeypatch, api):
    api(
        _error(
            400,
            {
                'message': "Invalid size '4096x4096' for organization org-Acme1234. Supported sizes are 1024x1024.",
                'type': 'image_generation_user_error',
                'param': 'size',
                'code': 'invalid_value',
            },
        )
    )
    node = _node(monkeypatch)

    node.writeQuestions(question())

    error = node.instance.answers[0].error
    assert (error.code, error.message) == ('invalid_request', openai_images.USER_ERROR)
    assert 'org-Acme1234' not in error.message and '4096' not in error.message


def test_one_request_is_sent_and_never_retried(monkeypatch, api):
    images = api(
        _error(500, {'message': 'The server had an error.', 'type': 'server_error', 'param': None, 'code': None})
    )
    node = _node(monkeypatch)

    node.writeQuestions(question())

    assert len(images.requests) == 1
    assert node.instance.answers[0].error.code == 'provider_error'


# ---------------------------------------------------------------------------
# The per-call model
# ---------------------------------------------------------------------------


def test_the_calls_model_is_the_one_sent_and_shown_in_the_status_events(monkeypatch, api):
    images = api(_images(PNG_1))
    node = _node(monkeypatch, params={'model': 'gpt-image-2.5-sunburst'})

    node.writeQuestions(question())

    assert images.requests[0]['model'] == 'gpt-image-2.5-sunburst'
    models = {data.get('model') for kind, data in node.instance.events if kind == 'media_status'}
    assert models == {'gpt-image-2.5-sunburst'}
    assert node.instance.answers[0].tokens['model'] == 'gpt-image-2.5-sunburst'


def test_a_model_the_connection_does_not_allow_is_refused_before_openai_is_asked(monkeypatch, api):
    images = api(_images(PNG_1))
    node = _node(monkeypatch, params={'model': 'gpt-image-2.6-sunburst'}, allows=['gpt-image-2.6-flare'])

    node.writeQuestions(question())

    error = node.instance.answers[0].error
    assert error.code == 'invalid_request' and error.reason == 'not_allowed'
    assert images.requests == []


# ---------------------------------------------------------------------------
# Cancel
# ---------------------------------------------------------------------------


def test_a_cancel_abandons_the_request_by_closing_its_client(monkeypatch, api):
    flag = {'cancelled': False}

    def answer(images: ImagesApi, request: httpx.Request) -> httpx.Response:
        # The caller cancels while OpenAI is still generating; the request ends only when its client is closed
        flag['cancelled'] = True
        assert images.closed.wait(10.0), 'the cancel should have closed the request'
        raise httpx.ReadError('the connection was closed', request=request)

    images = api(answer)
    node = _node(monkeypatch, lanes=('answers', 'image'), cancelled=lambda: flag['cancelled'])

    with pytest.raises(MediaCancelled):
        node.writeQuestions(question())

    assert images.closed.is_set() and len(images.requests) == 1
    assert node.instance.answers == [] and node.instance.lane['image'] == []
    assert node.files.tmp.opened == []


# ---------------------------------------------------------------------------
# The generate_media tool
# ---------------------------------------------------------------------------


def _tool(node: IInstance, args: Any) -> Dict[str, Any]:
    """Call the node's tool as an agent's host does (``tool.invoke``), and return its output."""
    param = {'op': 'tool.invoke', 'tool_name': 'generate_media', 'input': args}
    node.invoke(param)
    return param['output']


def test_the_tool_takes_a_description_and_the_settings_an_llm_may_set_and_declares_a_media_output(monkeypatch, api):
    node = _node(monkeypatch)
    param = {'op': 'tool.query', 'tools': []}

    with pytest.raises(APERR) as error:
        node.invoke(param)

    assert error.value.ec == Ec.PreventDefault
    [descriptor] = param['tools']
    assert descriptor['name'] == 'generate_media' and descriptor['description'].startswith('Generate an image')
    assert set(descriptor['inputSchema']['properties']) == {'description'} | TOOL_SETTINGS
    assert descriptor['inputSchema']['properties']['outputFormat']['enum'] == ['png', 'jpeg', 'webp']
    value = descriptor['outputSchema']['properties']['answer']['items']['properties']['value']
    assert {'mimeType', 'path'} <= set(value['properties'])


def test_the_tool_returns_the_image_stored_and_given_by_path_with_its_settings_sent(monkeypatch, api):
    images = api(_images(PNG_1, output_format='webp'))
    node = _node(monkeypatch, lanes=('answers', 'image'))

    # JSON text, as some hosts hand a tool its input
    output = _tool(node, json.dumps({'description': 'a red fox', 'size': '1024x1536', 'outputFormat': 'webp'}))

    [item] = output['answer']
    assert item['type'] == 'image' and item['value']['mimeType'] == 'image/webp'
    assert item['value']['path'].startswith('.tmp/') and 'data' not in item['value']
    assert node.files.tmp.files[item['value']['path'][len('.tmp/') :]] == PNG_1
    assert _streams(node) == [PNG_1]
    body = images.requests[0]
    assert body['prompt'] == 'a red fox' and body['size'] == '1024x1536' and body['output_format'] == 'webp'
    assert output['tokens']['input'] == 12 and node.instance.answers == []


def test_the_tool_never_lets_a_model_choose_the_model_or_the_count(monkeypatch, api):
    images = api(_images(PNG_1))
    node = _node(monkeypatch)

    for args in ({'description': 'a fox', 'model': 'gpt-image-2.6-sunburst'}, {'description': 'a fox', 'n': 10}):
        with pytest.raises(ValueError, match='does not take'):
            _tool(node, args)

    # A value its setting refuses is the caller's to fix, in the settings view's own words
    with pytest.raises(ValueError, match='quality'):
        _tool(node, {'description': 'a fox', 'quality': 'ultra'})
    assert images.requests == []


def test_a_content_policy_block_is_the_tools_error(monkeypatch, api):
    api(_error(400, {'message': 'blocked', 'type': 'image_generation_user_error', 'code': 'moderation_blocked'}))
    node = _node(monkeypatch)

    with pytest.raises(ValueError, match="OpenAI's content policy blocked this image"):
        _tool(node, {'description': 'a violent scene'})
