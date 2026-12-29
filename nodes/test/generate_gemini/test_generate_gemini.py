# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
The Gemini media nodes (images, speech, video) on a fake google-genai client: no key, no network.

The client the node builds (``gemini_generate.genai.Client``) is replaced by :class:`FakeClient`, whose
``interactions.create`` returns the SDK's own ``Interaction`` built from a scripted reply and whose
``files`` answer ``get`` with the SDK's ``File`` and ``download`` with bytes. The engine's instance and the
``.tmp`` files door are the media base's stand-ins (``nodes/test/media_fakes.py``), and each node's jobs run on
the test's own clock (``FakeClock``), so a wait for a hosted file passes without the test sleeping. Each
call's settings are the real view: the node's IGlobal resolves its configuration with the engine's schema of
its service (so the node must be synced into the engine) and a call's params are overlaid on it, as
``IInstanceBase.settings`` does. Each node's ``generate_media`` tool is checked too, and the booking of
Gemini's reported usage under ``gemini``.

Run with::

    pytest nodes/test/generate_gemini/test_generate_gemini.py -v
"""

from __future__ import annotations

import base64
import io
import json
import sys
import wave
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Union

import httpx
import pytest

from google.genai import errors as genai_errors
from google.genai import interactions as gi
from google.genai import types as gtypes
from rocketlib import APERR, Ec
from rocketlib.testing.credentials import StandInServer

from ai.common.media import STATUS_EVENT, MediaCancelled

import nodes.core.gemini_http as gemini_http
import nodes.generate_gemini.gemini_generate as gemini_generate
from nodes.generate_gemini.IGlobal import IGlobal
from nodes.generate_gemini.IInstance import IInstance

from ..media_fakes import FakeClock, fake_node, question

IMAGE = 'rocketride.image_generate_gemini'
AUDIO = 'rocketride.audio_generate_gemini'
VIDEO = 'rocketride.video_generate_gemini'

#: The Gemini API key of the node's Google connection (API key mode), as the stand-in server serves it
KEY = 'AIza-test-connection-key'  # gitleaks:allow

#: A real 1x1 PNG file
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC')

#: Bytes that stand for an MP4 file: the reply names their type, so only their identity is checked
MP4 = b'\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom' + b'\x00' * 64


def _wav() -> bytes:
    """A real WAV file as Gemini's speech reply holds one: RIFF header, 24 kHz, mono, 16-bit PCM."""
    out = io.BytesIO()
    with wave.open(out, 'wb') as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(24000)
        clip.writeframes(b'\x01\x00' * 2400)
    return out.getvalue()


WAV = _wav()


def _b64(data: bytes) -> str:
    """The base64 text a reply carries for bytes."""
    return base64.b64encode(data).decode('ascii')


def _reply(*content: Dict[str, Any], status: str = 'completed', **fields: Any) -> gi.Interaction:
    """The SDK's Interaction for a reply whose one model output step holds ``content``, in order."""
    steps = [{'type': 'model_output', 'content': list(content)}] if content else []
    return gi.Interaction.model_validate({'status': status, 'id': 'interaction-1', 'steps': steps, **fields})


class Interactions:
    """``client.interactions``: answers each ``create`` with the next scripted reply, and keeps the requests; its ``sdk_configuration`` is the resource's, which the node sets."""

    def __init__(self) -> None:
        """No reply scripted yet."""
        self.replies: List[gi.Interaction] = []
        self.requests: List[Dict[str, Any]] = []
        self.sdk_configuration = SimpleNamespace(retry_config=None)

    def create(self, **request: Any) -> gi.Interaction:
        """The next reply."""
        self.requests.append(request)
        return self.replies.pop(0)


class HostedFiles:
    """``client.files``: each ``get`` answers the next scripted ``File`` (or raises the scripted error); ``download`` answers ``data``; ``delete`` is kept; every call's ``config`` is kept."""

    def __init__(self) -> None:
        """No file scripted yet."""
        self.states: List[Union[gtypes.File, Exception]] = []
        self.gets: List[str] = []
        self.downloads: List[str] = []
        self.deletes: List[str] = []
        self.configs: Dict[str, List[Optional[Dict[str, Any]]]] = {'get': [], 'download': [], 'delete': []}
        self.data = b''

    def get(self, *, name: str, config: Optional[Dict[str, Any]] = None) -> gtypes.File:
        """The file's next state, or the next scripted error raised as the SDK or its HTTP client raises it."""
        self.gets.append(name)
        self.configs['get'].append(config)
        state = self.states.pop(0)
        if isinstance(state, Exception):
            raise state
        return state

    def download(self, *, file: str, config: Optional[Dict[str, Any]] = None) -> bytes:
        """The file's bytes."""
        self.downloads.append(file)
        self.configs['download'].append(config)
        return self.data

    def delete(self, *, name: str, config: Optional[Dict[str, Any]] = None) -> gtypes.DeleteFileResponse:
        """Delete the file, as Gemini answers it."""
        self.deletes.append(name)
        self.configs['delete'].append(config)
        return gtypes.DeleteFileResponse()


class Aio:
    """``client.aio``, which the node closes on its own."""

    def __init__(self) -> None:
        """Open."""
        self.closed = False

    async def aclose(self) -> None:
        """Close."""
        self.closed = True


class FakeClient:
    """Stands in for ``genai.Client``: records its arguments, holds the scripted interactions and files."""

    built: List['FakeClient'] = []

    def __init__(self, **kwargs: Any) -> None:
        """Record the build."""
        self.kwargs = kwargs
        self.interactions = Interactions()
        self.files = HostedFiles()
        self.aio = Aio()
        self.closed = False
        FakeClient.built.append(self)

    def close(self) -> None:
        """Close."""
        self.closed = True


@pytest.fixture
def fake_sdk(monkeypatch):
    """The node's google-genai client, and the requirements installer its IGlobal calls, stood in for."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    monkeypatch.setattr(gemini_generate, 'genai', SimpleNamespace(Client=FakeClient))
    FakeClient.built.clear()
    return FakeClient


def _global(monkeypatch, provider: str, models: Any = '*') -> IGlobal:
    """The node's IGlobal for one service, begun on a stand-in server whose connection allows ``models``."""
    served = StandInServer(
        {'google': {'credentialMode': 'apiKey', 'apikey': KEY}}, scopes={'google': {'model': models}}
    )
    monkeypatch.setattr(IGlobal, 'server', served)
    glb = IGlobal()
    glb.glb = SimpleNamespace(
        controlId='c1',
        id='node_1',
        name='node_1',
        logicalType=provider,
        physicalType='python',
        capabilities=0,
        connConfig={},
    )
    glb.beginGlobal()
    return glb


def _node(glb: IGlobal, *, lanes, cancelled: Any = False, **params: Any) -> IInstance:
    """One binding of the node on the stand-ins and a clock of the test's own, with the caller's params."""
    # The control's configuration overlaid with the caller's params for this node, as the engine builds it
    node = fake_node(
        IInstance,
        lanes=lanes,
        cancelled=cancelled,
        clock=FakeClock(),
        settings=glb.config.overlay(params or None),
        IGlobal=glb,
    )
    node.beginInstance()
    return node


def _events(node: IInstance) -> List[Dict[str, Any]]:
    """The node's status events, in order."""
    return [data for kind, data in node.instance.events if kind == STATUS_EVENT]


# ---------------------------------------------------------------------------
# The control
# ---------------------------------------------------------------------------


def test_each_service_is_its_kind_on_one_google_connection(monkeypatch, fake_sdk):
    for provider, kind in ((IMAGE, 'image'), (AUDIO, 'audio'), (VIDEO, 'video')):
        glb = _global(monkeypatch, provider)
        assert glb.kind == kind
        assert IGlobal.server.fetches == ['google'], 'one fetch of the google connection, in beginGlobal'
        client = fake_sdk.built[-1]
        assert client.kwargs['api_key'] == KEY and client.kwargs['vertexai'] is False
        assert client.kwargs['http_options']['base_url'] == 'https://generativelanguage.googleapis.com/'

        glb.endGlobal()
        assert client.closed and client.aio.closed and glb.client is None


# ---------------------------------------------------------------------------
# Gemini Images
# ---------------------------------------------------------------------------


def test_text_and_images_come_back_in_the_models_order_as_items_and_down_the_lane(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, IMAGE)
    other = PNG + b'\x00'
    glb.client.interactions.replies.append(
        _reply(
            {'type': 'text', 'text': 'The first: '},
            {'type': 'image', 'mime_type': 'image/png', 'data': _b64(PNG)},
            {'type': 'text', 'text': 'and the second.'},
            {'type': 'image', 'mime_type': 'image/png', 'data': _b64(other)},
        )
    )
    node = _node(glb, lanes=('answers', 'image'))

    node.writeQuestions(question('two foxes', media_return='inline'))

    [answer] = node.instance.answers
    assert answer.error is None
    items = answer.items()
    assert [item.type for item in items] == ['text', 'image', 'text', 'image']
    assert items[0].value == 'The first: ' and items[2].value == 'and the second.'
    assert items[1].value.data == _b64(PNG) and items[3].value.data == _b64(other)
    assert items[1].value.mimeType == 'image/png'
    assert node.instance.lane_bytes('image') == PNG + other
    [request] = glb.client.interactions.requests
    assert request['input'] == 'two foxes'


def test_an_image_alone_is_one_item_stored_with_a_link(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, IMAGE)
    glb.client.interactions.replies.append(_reply({'type': 'image', 'mime_type': 'image/png', 'data': _b64(PNG)}))
    node = _node(glb, lanes=('answers',))

    node.writeQuestions(question())

    [item] = node.instance.answers[0].items()
    assert item.type == 'image' and item.value.path.startswith('.tmp/') and item.value.url
    assert node.files.tmp.files == {item.value.path[len('.tmp/') :]: PNG}


def test_an_image_whose_type_the_reply_does_not_name_is_typed_from_its_bytes(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, IMAGE)
    glb.client.interactions.replies.append(_reply({'type': 'image', 'data': _b64(PNG)}))
    node = _node(glb, lanes=('answers',))

    node.writeQuestions(question(media_return='inline'))

    [item] = node.instance.answers[0].items()
    assert item.value.mimeType == 'image/png'


def test_a_reply_with_nothing_in_it_fails(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, IMAGE)
    glb.client.interactions.replies.append(_reply())
    node = _node(glb, lanes=('answers', 'image'))

    node.writeQuestions(question())

    [answer] = node.instance.answers
    assert answer.items() == []
    assert answer.error.code == 'provider_error'
    assert 'no image and no text' in answer.error.message
    assert node.instance.lane['image'] == []


def test_a_request_gemini_did_not_complete_fails_in_our_words_its_reason_in_the_log_alone(monkeypatch, fake_sdk):
    warned: List[str] = []
    monkeypatch.setattr(gemini_generate, 'warning', lambda message, *a, **kw: warned.append(str(message)))
    glb = _global(monkeypatch, IMAGE)
    glb.client.interactions.replies.append(
        _reply(
            status='failed',
            errors=[{'code': 'RESOURCE_EXHAUSTED', 'message': 'quota exceeded for projects/acme-prod-42'}],
        )
    )
    node = _node(glb, lanes=('answers',))

    node.writeQuestions(question())

    [answer] = node.instance.answers
    assert (answer.error.code, answer.error.message) == (
        'provider_error',
        'Gemini ended the request as failed: the run log holds its message',
    )
    assert [line for line in warned if 'quota exceeded for projects/acme-prod-42' in line], warned


def test_a_reply_step_gemini_failed_fails_in_our_words(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, IMAGE)
    steps = [{'type': 'model_output', 'error': {'message': 'internal failure in request req_7f3a9c2e'}}]
    glb.client.interactions.replies.append(
        gi.Interaction.model_validate({'status': 'completed', 'id': 'interaction-1', 'steps': steps})
    )
    node = _node(glb, lanes=('answers',))

    node.writeQuestions(question())

    [answer] = node.instance.answers
    assert (answer.error.code, answer.error.message) == (
        'provider_error',
        'Gemini failed the output: the run log holds its message',
    )


@pytest.mark.parametrize('provider', [IMAGE, AUDIO, VIDEO])
def test_a_description_past_the_limit_is_refused_before_gemini_is_called(monkeypatch, fake_sdk, provider):
    glb = _global(monkeypatch, provider)
    node = _node(glb, lanes=('answers',))

    node.writeQuestions(question('x' * (gemini_generate.MAX_PROMPT_CHARS + 1)))

    [answer] = node.instance.answers
    assert (answer.error.code, answer.error.message) == (
        'invalid_request',
        f'The description is at most {gemini_generate.MAX_PROMPT_CHARS} characters, '
        f'got {gemini_generate.MAX_PROMPT_CHARS + 1}',
    )
    assert glb.client.interactions.requests == []


def test_a_description_at_the_limit_is_sent(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, IMAGE)
    glb.client.interactions.replies.append(_reply({'type': 'image', 'mime_type': 'image/png', 'data': _b64(PNG)}))
    node = _node(glb, lanes=('answers',))

    node.writeQuestions(question('x' * gemini_generate.MAX_PROMPT_CHARS, media_return='inline'))

    assert node.instance.answers[0].error is None
    [request] = glb.client.interactions.requests
    assert len(request['input']) == gemini_generate.MAX_PROMPT_CHARS


@pytest.mark.parametrize(
    'provider, block',
    [
        (IMAGE, {'type': 'image', 'mime_type': 'text/html', 'data': _b64(b'<script>alert(1)</script>')}),
        (AUDIO, {'type': 'audio', 'mime_type': 'image/svg+xml', 'data': _b64(b'<svg/>')}),
    ],
)
def test_an_item_whose_type_is_not_of_its_kind_fails_and_is_not_stored(monkeypatch, fake_sdk, provider, block):
    glb = _global(monkeypatch, provider)
    glb.client.interactions.replies.append(_reply(block))
    node = _node(glb, lanes=('answers',))

    node.writeQuestions(question())

    [answer] = node.instance.answers
    assert answer.error.code == 'provider_error' and answer.items() == []
    assert node.files.tmp.files == {}


def test_the_model_and_the_image_shape_are_the_calls(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, IMAGE)
    glb.client.interactions.replies.append(_reply({'type': 'image', 'mime_type': 'image/png', 'data': _b64(PNG)}))
    node = _node(glb, lanes=('answers',), model='models/gemini-3-pro-image', aspectRatio='16:9', imageSize='2K')

    node.writeQuestions(question(media_return='inline'))

    [request] = glb.client.interactions.requests
    assert request['model'] == 'gemini-3-pro-image', 'the Interactions API takes the id without models/'
    assert request['response_format'] == {'type': 'image', 'aspect_ratio': '16:9', 'image_size': '2K'}
    assert all(event['model'] == 'models/gemini-3-pro-image' for event in _events(node))


def test_with_no_shape_set_the_model_chooses_and_the_default_model_is_used(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, IMAGE)
    glb.client.interactions.replies.append(_reply({'type': 'image', 'mime_type': 'image/png', 'data': _b64(PNG)}))
    node = _node(glb, lanes=('answers',))

    node.writeQuestions(question(media_return='inline'))

    [request] = glb.client.interactions.requests
    assert request['model'] == 'gemini-nano-banana-3'
    assert 'response_format' not in request


def test_a_model_the_connection_does_not_allow_is_refused_before_gemini_is_called(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, IMAGE, models=['models/gemini-nano-banana-3'])
    node = _node(glb, lanes=('answers',), model='models/gemini-3-pro-image')

    node.writeQuestions(question())

    [answer] = node.instance.answers
    assert answer.error.code == 'invalid_request' and answer.error.reason == 'not_allowed'
    assert glb.client.interactions.requests == []


def test_the_reported_usage_is_the_answers_tokens(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, IMAGE)
    usage = {'total_input_tokens': 100, 'total_cached_tokens': 20, 'total_output_tokens': 50, 'total_thought_tokens': 5}
    glb.client.interactions.replies.append(
        _reply({'type': 'image', 'mime_type': 'image/png', 'data': _b64(PNG)}, usage=usage)
    )
    node = _node(glb, lanes=('answers',))

    node.writeQuestions(question(media_return='inline'))

    tokens = node.instance.answers[0].tokens
    assert (tokens['input'], tokens['output'], tokens['cache_read']) == (80, 55, 20)


@pytest.mark.parametrize('provider, kind', [(IMAGE, 'image'), (AUDIO, 'audio'), (VIDEO, 'video')])
def test_each_service_books_its_usage_under_gemini_as_the_gemini_llm_node_does(monkeypatch, fake_sdk, provider, kind):
    # The engine's own metrics singleton, as the LLM nodes' token tests read it
    from ai.web.metrics.metrics import metrics

    metrics._reset()
    glb = _global(monkeypatch, provider)
    usage = {'total_input_tokens': 30, 'total_output_tokens': 7}
    mime, data = {'image': ('image/png', PNG), 'audio': ('audio/wav', WAV), 'video': ('video/mp4', MP4)}[kind]
    glb.client.interactions.replies.append(_reply({'type': kind, 'mime_type': mime, 'data': _b64(data)}, usage=usage))
    node = _node(glb, lanes=('answers',))

    node.writeQuestions(question(media_return='inline'))

    assert node.instance.answers[0].error is None
    model = node.instance.answers[0].tokens['model']
    counters = metrics._take_snapshot()['counters']
    assert counters[f'llm.input:gemini:{model}'] == 30 and counters[f'llm.output:gemini:{model}'] == 7
    assert not [name for name in counters if 'generate_gemini' in name]


# ---------------------------------------------------------------------------
# Gemini Speech
# ---------------------------------------------------------------------------


def test_speech_is_one_wav_clip_in_the_chosen_voice(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, AUDIO)
    glb.client.interactions.replies.append(_reply({'type': 'audio', 'mime_type': 'audio/wav', 'data': _b64(WAV)}))
    node = _node(glb, lanes=('answers', 'audio'), voice='Puck')

    node.writeQuestions(question('Have a wonderful day!', media_return='inline'))

    [request] = glb.client.interactions.requests
    assert request['model'] == 'gemini-3.8-flash-tts'
    assert request['input'] == 'Have a wonderful day!'
    assert request['response_format'] == {'type': 'audio', 'mime_type': 'audio/wav'}
    assert request['generation_config'] == {'speech_config': [{'voice': 'Puck'}]}
    [item] = node.instance.answers[0].items()
    assert item.type == 'audio' and item.value.mimeType == 'audio/wav' and item.value.data == _b64(WAV)
    assert node.instance.lane_bytes('audio') == WAV
    with wave.open(io.BytesIO(node.instance.lane_bytes('audio'))) as clip:
        assert (clip.getframerate(), clip.getnchannels(), clip.getsampwidth()) == (24000, 1, 2)


# ---------------------------------------------------------------------------
# Gemini Video
# ---------------------------------------------------------------------------


def _file(state: Optional[str], message: Optional[str] = None) -> gtypes.File:
    """The SDK's File in one state (None: the reply names no state)."""
    return gtypes.File(name='files/abc123', state=state, error=gtypes.FileStatus(message=message) if message else None)


def _video_reply(status: str = 'completed') -> gi.Interaction:
    """A reply with a line of text and the video as a Google-hosted file, the interaction in ``status``."""
    return _reply(
        {'type': 'text', 'text': 'A marble run.'},
        {
            'type': 'video',
            'mime_type': 'video/mp4',
            'uri': 'https://generativelanguage.googleapis.com/v1beta/files/abc123',
        },
        status=status,
    )


def test_the_video_is_waited_for_with_status_events_then_downloaded(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, VIDEO)
    glb.client.interactions.replies.append(_video_reply())
    glb.client.files.states = [_file('PROCESSING'), _file('PROCESSING'), _file('ACTIVE')]
    glb.client.files.data = MP4
    node = _node(glb, lanes=('answers', 'video'), duration=6, resolution='1080p', aspectRatio='9:16')

    node.writeQuestions(question('a marble run', media_return='inline'))

    [request] = glb.client.interactions.requests
    assert request['model'] == 'gemini-omni-1.2-flash'
    assert request['response_format'] == {
        'type': 'video',
        'delivery': 'uri',
        'aspect_ratio': '9:16',
        'resolution': '1080p',
        'duration': '6s',
    }
    assert glb.client.files.gets == ['files/abc123'] * 3
    # The file downloaded is the one polled, by its name: the reply's link is never handed to the SDK
    assert glb.client.files.downloads == ['files/abc123']
    [text, video] = node.instance.answers[0].items()
    assert text.value == 'A marble run.'
    assert video.type == 'video' and video.value.mimeType == 'video/mp4' and video.value.data == _b64(MP4)
    assert node.instance.lane_bytes('video') == MP4

    events = _events(node)
    statuses = [event['status'] for event in events]
    assert statuses[0] == 'generating' and statuses[-1] == 'done'
    assert 'queued' in statuses and 'downloading' in statuses
    preparing = [event for event in events if event['message'].startswith('Gemini is preparing the video')]
    assert preparing and all(event['status'] == 'generating' for event in preparing)
    assert all(event['kind'] == 'video' and event['model'] == 'models/gemini-omni-1.2-flash' for event in events)


def test_a_hosted_file_gemini_fails_fails_the_video_in_our_words_its_reason_in_the_log_alone(monkeypatch, fake_sdk):
    warned: List[str] = []
    monkeypatch.setattr(gemini_generate, 'warning', lambda message, *a, **kw: warned.append(str(message)))
    glb = _global(monkeypatch, VIDEO)
    glb.client.interactions.replies.append(_video_reply())
    glb.client.files.states = [_file('PROCESSING'), _file('FAILED', 'encoder crashed in request req_7f3a9c2e')]
    node = _node(glb, lanes=('answers', 'video'))

    node.writeQuestions(question())

    [answer] = node.instance.answers
    assert answer.items() == []
    assert (answer.error.code, answer.error.message) == (
        'provider_error',
        'Gemini failed to prepare the video file (state FAILED): the run log holds its message',
    )
    # Gemini's own words for the file can name a request: the run log holds them, the answer does not
    assert [line for line in warned if 'encoder crashed in request req_7f3a9c2e' in line], warned
    assert glb.client.files.gets == ['files/abc123'] * 2, 'the wait ended on the FAILED read'
    assert glb.client.files.downloads == [] and node.instance.lane['video'] == []


@pytest.mark.parametrize(
    'state, named',
    [
        ('STATE_UNSPECIFIED', ' (STATE_UNSPECIFIED)'),
        (None, ' (no state)'),
        # A state the SDK does not know is Gemini's own word: our sentence does not repeat it
        ('ARCHIVED', ''),
        ('FAILED <a href="https://x.example">see here</a>', ''),
    ],
)
def test_a_hosted_file_in_a_state_the_node_does_not_know_ends_the_wait_naming_it(monkeypatch, fake_sdk, state, named):
    glb = _global(monkeypatch, VIDEO)
    glb.client.interactions.replies.append(_video_reply())
    glb.client.files.states = [_file('PROCESSING'), _file(state)]
    node = _node(glb, lanes=('answers', 'video'))

    node.writeQuestions(question())

    [answer] = node.instance.answers
    assert answer.items() == []
    assert (answer.error.code, answer.error.message) == (
        'provider_error',
        f'Gemini reported the video file in a state the node does not know{named}',
    )
    assert glb.client.files.gets == ['files/abc123'] * 2, 'the wait ended on the first read of the unknown state'
    assert glb.client.files.downloads == [] and node.instance.lane['video'] == []


@pytest.mark.parametrize(
    'status',
    ['failed', 'cancelled', 'incomplete', 'budget_exceeded', 'requires_action', 'requires_continuation'],
)
def test_a_video_request_gemini_ends_in_any_state_but_completed_fails_naming_it_and_polls_no_file(
    monkeypatch, fake_sdk, status
):
    glb = _global(monkeypatch, VIDEO)
    glb.client.interactions.replies.append(_video_reply(status))
    node = _node(glb, lanes=('answers', 'video'))

    node.writeQuestions(question())

    [answer] = node.instance.answers
    assert answer.items() == []
    assert (answer.error.code, answer.error.message) == ('provider_error', f'Gemini ended the request as {status}')
    assert glb.client.files.gets == [] and glb.client.files.downloads == []
    assert node.instance.lane['video'] == []


@pytest.mark.parametrize('status', ['paused', 'failed <a href="https://x.example">see here</a>'])
def test_a_status_the_sdk_does_not_know_is_gemini_s_word_and_not_in_the_answer(monkeypatch, fake_sdk, status):
    glb = _global(monkeypatch, VIDEO)
    glb.client.interactions.replies.append(_video_reply(status))
    node = _node(glb, lanes=('answers', 'video'))

    node.writeQuestions(question())

    [answer] = node.instance.answers
    assert (answer.error.code, answer.error.message) == (
        'provider_error',
        'Gemini ended the request in a status the node does not know',
    )
    assert glb.client.files.gets == []


@pytest.mark.parametrize('code', [503, 429])
def test_a_file_state_read_gemini_answers_503_or_429_is_tried_again_and_the_video_comes(monkeypatch, fake_sdk, code):
    glb = _global(monkeypatch, VIDEO)
    glb.client.interactions.replies.append(_video_reply())
    glb.client.files.states = [
        _file('PROCESSING'),
        genai_errors.ServerError(code, {}) if code >= 500 else genai_errors.ClientError(code, {}),
        _file('ACTIVE'),
    ]
    glb.client.files.data = MP4
    node = _node(glb, lanes=('answers', 'video'))

    node.writeQuestions(question('a marble run', media_return='inline'))

    assert glb.client.files.gets == ['files/abc123'] * 3, 'the failed read was tried again'
    [answer] = node.instance.answers
    assert answer.error is None
    assert node.instance.lane_bytes('video') == MP4
    assert any(event['message'].startswith('Cannot reach the provider') for event in _events(node))


#: What every call on a Google-hosted file carries: a 60 s request timeout, the SDK's client having none
FILE_CALL_CONFIG = {'http_options': {'timeout': 60_000}}


def test_every_read_and_the_download_of_a_hosted_file_carry_a_request_timeout(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, VIDEO)
    glb.client.interactions.replies.append(_video_reply())
    glb.client.files.states = [_file('PROCESSING'), _file('ACTIVE')]
    glb.client.files.data = MP4
    node = _node(glb, lanes=('answers', 'video'))

    node.writeQuestions(question('a marble run', media_return='inline'))

    assert glb.client.files.configs['get'] == [FILE_CALL_CONFIG] * 2
    assert glb.client.files.configs['download'] == [FILE_CALL_CONFIG]
    # The request that makes the video is the job's own wait: no timeout of ours
    [request] = glb.client.interactions.requests
    assert 'config' not in request


def test_the_delete_of_a_hosted_file_on_a_cancel_carries_a_request_timeout(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, VIDEO)
    glb.client.interactions.replies.append(_video_reply())
    glb.client.files.states = [_file('PROCESSING'), _file('ACTIVE')]
    files = glb.client.files
    node = _node(glb, lanes=('answers', 'video'), cancelled=lambda: bool(files.gets))

    with pytest.raises(MediaCancelled):
        node.writeQuestions(question())

    assert files.configs['delete'] == [FILE_CALL_CONFIG]


def test_a_file_state_read_that_times_out_is_tried_again_and_the_video_comes(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, VIDEO)
    glb.client.interactions.replies.append(_video_reply())
    glb.client.files.states = [_file('PROCESSING'), httpx.ReadTimeout('timed out'), _file('ACTIVE')]
    glb.client.files.data = MP4
    node = _node(glb, lanes=('answers', 'video'))

    node.writeQuestions(question('a marble run', media_return='inline'))

    assert glb.client.files.gets == ['files/abc123'] * 3, 'the read that timed out was tried again'
    [answer] = node.instance.answers
    assert answer.error is None
    assert node.instance.lane_bytes('video') == MP4


def test_a_file_state_read_gemini_refuses_with_a_400_fails_the_video_at_once(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, VIDEO)
    glb.client.interactions.replies.append(_video_reply())
    glb.client.files.states = [_file('PROCESSING'), genai_errors.ClientError(400, {}), _file('ACTIVE')]
    node = _node(glb, lanes=('answers', 'video'))

    node.writeQuestions(question())

    assert glb.client.files.gets == ['files/abc123'] * 2, 'a refusal is not tried again'
    [answer] = node.instance.answers
    assert answer.error is not None and answer.items() == []


def test_a_cancel_while_the_video_is_prepared_stops_the_wait(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, VIDEO)
    glb.client.interactions.replies.append(_video_reply())
    glb.client.files.states = [_file('PROCESSING'), _file('ACTIVE')]
    files = glb.client.files
    node = _node(glb, lanes=('answers', 'video'), cancelled=lambda: bool(files.gets))

    with pytest.raises(MediaCancelled):
        node.writeQuestions(question())

    assert files.gets == ['files/abc123'], 'the wait stopped on the cancel, before the next read'
    assert files.downloads == [] and node.instance.answers == []
    assert node.files.tmp.files == {} and node.files.tmp.open == {}


def test_a_cancel_while_the_video_is_generated_deletes_the_file_the_reply_links(monkeypatch, fake_sdk):
    # The cancel lands while the create runs: its reply links a hosted file nobody will download
    glb = _global(monkeypatch, VIDEO)
    glb.client.interactions.replies.append(_video_reply())
    interactions, files = glb.client.interactions, glb.client.files
    node = _node(glb, lanes=('answers', 'video'), cancelled=lambda: bool(interactions.requests))

    with pytest.raises(MediaCancelled):
        node.writeQuestions(question())

    assert files.deletes == ['files/abc123'], 'the hosted file of a cancelled create is deleted, once'
    assert files.configs['delete'] == [FILE_CALL_CONFIG]
    assert files.gets == [] and files.downloads == []


def test_a_cancel_while_an_image_is_generated_deletes_nothing(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, IMAGE)
    glb.client.interactions.replies.append(_reply({'type': 'image', 'mime_type': 'image/png', 'data': _b64(PNG)}))
    interactions, files = glb.client.interactions, glb.client.files
    node = _node(glb, lanes=('answers',), cancelled=lambda: bool(interactions.requests))

    with pytest.raises(MediaCancelled):
        node.writeQuestions(question())

    assert files.deletes == []


def test_a_cancel_while_the_video_is_prepared_deletes_geminis_file(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, VIDEO)
    glb.client.interactions.replies.append(_video_reply())
    glb.client.files.states = [_file('PROCESSING'), _file('ACTIVE')]
    files = glb.client.files
    node = _node(glb, lanes=('answers', 'video'), cancelled=lambda: bool(files.gets))

    with pytest.raises(MediaCancelled):
        node.writeQuestions(question())

    assert files.deletes == ['files/abc123'], 'the file nobody will download is deleted on the cancel, once'


# ---------------------------------------------------------------------------
# What the real SDK sends: retries
# ---------------------------------------------------------------------------


def _real_sdk(monkeypatch, gemini) -> None:
    """The node's client is google-genai's own, its HTTP client answered by ``gemini(request)``; nothing is sent."""
    monkeypatch.setitem(sys.modules, 'depends', SimpleNamespace(depends=lambda *_: None))
    options = dict(gemini_http.HTTP_OPTIONS)
    options['client_args'] = {**options['client_args'], 'transport': httpx.MockTransport(gemini)}
    monkeypatch.setattr(gemini_http, 'HTTP_OPTIONS', options)


@pytest.mark.parametrize('failure', [503, 429, 'dropped'])
def test_the_request_that_makes_the_media_is_sent_once_when_gemini_fails_it_or_the_connection_drops(
    monkeypatch, failure
):
    sent: List[str] = []

    def gemini(request: httpx.Request) -> httpx.Response:
        """Fail the create: the status asked, or the connection dropped."""
        sent.append(f'{request.method} {request.url.path}')
        if failure == 'dropped':
            raise httpx.ConnectError('connection dropped', request=request)
        return httpx.Response(failure, json={'error': {'code': failure, 'message': 'try again later'}})

    _real_sdk(monkeypatch, gemini)
    glb = _global(monkeypatch, IMAGE)
    node = _node(glb, lanes=('answers',))

    node.writeQuestions(question())

    # A create sent again could generate, and bill, twice: the SDK's own retry of a 429 or 5xx is off
    assert sent == ['POST /v1beta/interactions'], 'the generation was submitted once'
    assert glb.client.interactions.sdk_configuration.retry_config is None, 'the submit carries no retry policy'
    [answer] = node.instance.answers
    assert answer.error is not None and answer.items() == []


def test_each_read_and_download_of_a_hosted_file_is_one_request_the_job_alone_tries_again(monkeypatch):
    states = [{'state': 'PROCESSING'}, 503, {'state': 'ACTIVE'}]
    downloads: List[Union[int, bytes]] = [503, MP4]
    sent: List[str] = []

    def gemini(request: httpx.Request) -> httpx.Response:
        """Answer the create with the video's link, each state read and download with the next scripted answer."""
        sent.append(f'{request.method} {request.url.path}')
        if request.method == 'POST':
            return httpx.Response(200, json=_video_reply().model_dump(mode='json', exclude_none=True))
        scripted = downloads.pop(0) if request.url.path.endswith(':download') else states.pop(0)
        if isinstance(scripted, int):
            return httpx.Response(scripted, json={'error': {'code': scripted, 'message': 'try again later'}})
        if isinstance(scripted, bytes):
            return httpx.Response(200, content=scripted)
        return httpx.Response(200, json={'name': 'files/abc123', **scripted})

    _real_sdk(monkeypatch, gemini)
    glb = _global(monkeypatch, VIDEO)
    node = _node(glb, lanes=('answers', 'video'))

    node.writeQuestions(question('a marble run', media_return='inline'))

    # One HTTP request per read the job makes: the SDK does not retry under the job's own retry
    assert sent == [
        'POST /v1beta/interactions',
        'GET /v1beta/files/abc123',
        'GET /v1beta/files/abc123',
        'GET /v1beta/files/abc123',
        'GET /v1beta/files/abc123:download',
        'GET /v1beta/files/abc123:download',
    ]
    [answer] = node.instance.answers
    assert answer.error is None
    assert node.instance.lane_bytes('video') == MP4


@pytest.mark.parametrize(
    'uri',
    [
        'https://generativelanguage.googleapis.com/v1beta/files/abc123',
        'https://elsewhere.example/v1beta/files/abc123',
        'http://169.254.169.254/latest/meta-data/files/abc123',
    ],
)
def test_the_hosted_file_is_read_and_downloaded_from_the_gemini_api_alone_whatever_host_the_reply_names(
    monkeypatch, uri
):
    reached: List[str] = []

    def gemini(request: httpx.Request) -> httpx.Response:
        """Answer the create with a video link on ``uri``, the state read with ACTIVE, the download with the bytes."""
        reached.append(f'{request.method} {request.url.scheme}://{request.url.host}{request.url.path}')
        if request.method == 'POST':
            reply = _reply({'type': 'video', 'mime_type': 'video/mp4', 'uri': uri})
            return httpx.Response(200, json=reply.model_dump(mode='json', exclude_none=True))
        if request.url.path.endswith(':download'):
            return httpx.Response(200, content=MP4)
        return httpx.Response(200, json={'name': 'files/abc123', 'state': 'ACTIVE'})

    _real_sdk(monkeypatch, gemini)
    glb = _global(monkeypatch, VIDEO)
    node = _node(glb, lanes=('answers', 'video'))

    node.writeQuestions(question('a marble run', media_return='inline'))

    # google-genai's files calls go to the client's own base URL: the host in the reply is never contacted
    assert reached == [
        'POST https://generativelanguage.googleapis.com/v1beta/interactions',
        'GET https://generativelanguage.googleapis.com/v1beta/files/abc123',
        'GET https://generativelanguage.googleapis.com/v1beta/files/abc123:download',
    ]
    [answer] = node.instance.answers
    assert answer.error is None
    assert node.instance.lane_bytes('video') == MP4


def test_a_reply_gemini_asks_to_continue_is_not_continued_and_fails_in_our_words(monkeypatch):
    sent: List[str] = []

    def gemini(request: httpx.Request) -> httpx.Response:
        """Stop the first create at the decode limit with a token; a continuation would complete it."""
        sent.append(f'{request.method} {request.url.path}')
        body = json.loads(request.content)
        if 'continuation_token' in body:
            reply = _reply({'type': 'image', 'mime_type': 'image/png', 'data': _b64(PNG)})
        else:
            reply = _reply({'type': 'text', 'text': 'Half of '}, status='requires_continuation')
        payload = reply.model_dump(mode='json', exclude_none=True)
        if 'continuation_token' not in body:
            payload['continuation_token'] = 'continue-here'
        return httpx.Response(200, json=payload)

    _real_sdk(monkeypatch, gemini)
    glb = _global(monkeypatch, IMAGE)
    node = _node(glb, lanes=('answers',))

    node.writeQuestions(question())

    # A continuation is another billed request: the create is sent once and never continued
    assert sent == ['POST /v1beta/interactions'], 'the generation was submitted once'
    [answer] = node.instance.answers
    assert (answer.error.code, answer.error.message) == (
        'provider_error',
        'Gemini ended the request as requires_continuation',
    )
    assert answer.items() == []


# ---------------------------------------------------------------------------
# The generate tool of each kind
# ---------------------------------------------------------------------------


def _descriptor(node: IInstance) -> Dict[str, Any]:
    """The node's one tool descriptor, as ``tool.query`` lists it."""
    param = {'op': 'tool.query', 'tools': []}
    with pytest.raises(APERR) as error:
        node.invoke(param)
    assert error.value.ec == Ec.PreventDefault
    [descriptor] = param['tools']
    return descriptor


@pytest.mark.parametrize(
    'provider, purpose, settable',
    [
        (IMAGE, 'Generate an image', {'aspectRatio', 'imageSize'}),
        (AUDIO, 'Generate audio', {'voice'}),
        (VIDEO, 'Generate a short video', {'aspectRatio', 'resolution', 'duration'}),
    ],
)
def test_each_kind_is_the_generate_media_tool_saying_what_it_makes_and_taking_its_settable_settings(
    monkeypatch, fake_sdk, provider, purpose, settable
):
    node = _node(_global(monkeypatch, provider), lanes=('answers',))

    descriptor = _descriptor(node)

    assert descriptor['name'] == 'generate_media'
    assert descriptor['description'].startswith(purpose)
    assert set(descriptor['inputSchema']['properties']) == {'description'} | settable
    value = descriptor['outputSchema']['properties']['answer']['items']['properties']['value']
    assert {'mimeType', 'path'} <= set(value['properties'])


def test_the_speech_tool_returns_the_clip_stored_and_given_by_path_in_the_voice_asked(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, AUDIO)
    glb.client.interactions.replies.append(_reply({'type': 'audio', 'mime_type': 'audio/wav', 'data': _b64(WAV)}))
    node = _node(glb, lanes=('answers', 'audio'))
    param = {'op': 'tool.invoke', 'tool_name': 'generate_media', 'input': {'description': 'Hello!', 'voice': 'Puck'}}

    node.invoke(param)

    [item] = param['output']['answer']
    assert item['type'] == 'audio' and item['value']['mimeType'] == 'audio/wav'
    assert item['value']['path'].startswith('.tmp/') and 'data' not in item['value']
    assert node.files.tmp.files[item['value']['path'][len('.tmp/') :]] == WAV
    assert node.instance.lane_bytes('audio') == WAV
    [request] = glb.client.interactions.requests
    assert request['input'] == 'Hello!'
    assert request['generation_config'] == {'speech_config': [{'voice': 'Puck'}]}


def test_the_tool_never_lets_a_model_choose_the_model(monkeypatch, fake_sdk):
    glb = _global(monkeypatch, IMAGE)
    node = _node(glb, lanes=('answers',))
    param = {
        'op': 'tool.invoke',
        'tool_name': 'generate_media',
        'input': {'description': 'a fox', 'model': 'models/gemini-3-pro-image'},
    }

    with pytest.raises(ValueError, match='does not take model'):
        node.invoke(param)

    assert glb.client.interactions.requests == []
