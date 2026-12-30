# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
A question's media reaching Gemini, and the stop reason of every answer.

The chat talks to google-genai directly, so a question with media takes its own
``reply_items``: the shared code checks the kinds and reads each file once (through the
request's reader, ``MEDIA_READER_VAR``), and the node sends the bytes inline as a
``Part.from_bytes`` of a ``Content``. The chat is built with ``__new__`` on a fake client
whose ``models.generate_content`` records what it is sent and answers with the SDK's own
``GenerateContentResponse``; the SDK's real ``Content`` and ``Part`` types are what the
request holds. The model kinds the node declares are read from the engine's definition
(the node must be synced into it). Google's limit on a request's media in all, and a reply
with no text, are driven through ``LLMBase.writeQuestions`` as the engine sends a question,
the caller's files served by a stand-in for the node's ``.tmp`` door.

Run with::

    pytest nodes/test/llm_gemini/test_gemini_media_input.py -v
"""

from __future__ import annotations

import base64
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from ai.common.llm_base import LLMBase
from ai.common.llm_tools import MEDIA_READER_VAR, MediaInputUnsupported
from ai.common.schema import ImageItem, MediaValue, Question, VideoItem
from rocketlib import IJson, getServiceDefinition

gtypes = pytest.importorskip('google.genai.types')

_MODULE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'llm_gemini' / 'gemini.py'

#: A real 1x1 PNG file
PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC')

#: The caller's file, as an uploaded attachment names it
PATH = '.tmp/2026-12/3f9c2a.png'

#: The kinds Google's model pages state for the current Gemini models (services.json mediaInput)
ALL_KINDS = ['image', 'audio', 'video']


def _load():
    """gemini.py under a name of this test's own, on the real google-genai SDK."""
    spec = importlib.util.spec_from_file_location('_llm_gemini_media_input', _MODULE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gemini = _load()


def _response(text: str, finish: str = 'STOP') -> gtypes.GenerateContentResponse:
    """The SDK's response holding one candidate with ``text`` and its finish reason."""
    return gtypes.GenerateContentResponse.model_validate(
        {
            'candidates': [{'content': {'role': 'model', 'parts': [{'text': text}]}, 'finish_reason': finish}],
            'usage_metadata': {'prompt_token_count': 12, 'candidates_token_count': 3},
        }
    )


class Models:
    """``client.models``: records each request and answers with ``reply``."""

    def __init__(self, reply: gtypes.GenerateContentResponse) -> None:
        """Answer every request with ``reply``."""
        self.reply = reply
        self.requests: List[Dict[str, Any]] = []

    def generate_content(self, *, model: str, contents: Any, config: Any = None) -> gtypes.GenerateContentResponse:
        """Record the request; the reply."""
        self.requests.append({'model': model, 'contents': contents, 'config': config})
        return self.reply


class Client:
    """Stands in for ``genai.Client``: only ``models`` is reached."""

    def __init__(self, reply: gtypes.GenerateContentResponse) -> None:
        """Hold the fake ``models``."""
        self.models = Models(reply)


class Reader:
    """The request's media reader (``MEDIA_READER_VAR``): the caller's file, and every read."""

    def __init__(self) -> None:
        """No read yet."""
        self.reads: List[str] = []

    def __call__(self, value: MediaValue, limit: int) -> bytes:
        """Read one file."""
        self.reads.append(value.path)
        return PNG


def _chat(reply: gtypes.GenerateContentResponse, kinds: Any = None):
    """The node's chat on a fake client, serving one call whose model takes ``kinds``."""
    chat = gemini.Chat.__new__(gemini.Chat)
    chat._client = Client(reply)
    chat.usage_provider = 'gemini'
    settings = {'model': 'models/gemini-helium', 'modelTotalTokens': 1048576, 'modelOutputTokens': 65536}
    if kinds is not None:
        settings['mediaInput'] = kinds
    chat._control_call = chat.resolve_call(settings)
    return chat


def _with_image(text: str = 'What is in this picture?') -> Question:
    """A question whose text asks about an attached image."""
    question = Question()
    question.addQuestion(text)
    question.addItem(ImageItem(value=MediaValue(mimeType='image/png', path=PATH)))
    return question


def _ask(chat: Any, question: Question, reader: Reader):
    """Ask on this request's reader, as LLMBase publishes it."""
    token = MEDIA_READER_VAR.set(reader)
    try:
        return chat.chat(question)
    finally:
        MEDIA_READER_VAR.reset(token)


def test_an_image_reaches_gemini_as_inline_bytes_read_once():
    chat = _chat(_response('A small green square.'), kinds=ALL_KINDS)
    reader = Reader()

    answer = _ask(chat, _with_image(), reader)

    assert reader.reads == [PATH], 'the file is read once'
    [request] = chat._client.models.requests
    assert request['model'] == 'models/gemini-helium'
    [content] = request['contents']
    assert isinstance(content, gtypes.Content) and content.role == 'user'
    texts = [part.text for part in content.parts if part.text]
    media = [part.inline_data for part in content.parts if part.inline_data is not None]
    assert any('What is in this picture?' in text for text in texts)
    assert [(blob.mime_type, blob.data) for blob in media] == [('image/png', PNG)]
    assert request['config']['max_output_tokens'] == 65536
    assert [item.type for item in answer.items()] == ['text']
    assert answer.getText() == 'A small green square.'
    assert answer.stopReason == 'end_turn'


def test_a_kind_the_model_does_not_take_is_refused_with_nothing_read_or_sent():
    chat = _chat(_response('never sent'))
    reader = Reader()

    with pytest.raises(MediaInputUnsupported):
        _ask(chat, _with_image(), reader)

    assert reader.reads == []
    assert chat._client.models.requests == []


@pytest.mark.parametrize(
    'finish, stop',
    [('STOP', 'end_turn'), ('MAX_TOKENS', 'max_tokens'), ('SAFETY', 'refusal')],
)
def test_the_stop_reason_is_geminis_on_the_text_and_the_media_paths(finish, stop):
    text_chat = _chat(_response('hi', finish))
    question = Question()
    question.addQuestion('Say hi.')

    assert text_chat.chat(question).stopReason == stop

    media_chat = _chat(_response('hi', finish), kinds=ALL_KINDS)
    assert _ask(media_chat, _with_image(), Reader()).stopReason == stop


def test_the_system_prompt_is_the_system_instruction():
    chat = _chat(_response('ok'), kinds=ALL_KINDS)
    question = _with_image()
    question.role = 'You describe pictures for a catalogue.'

    _ask(chat, question, Reader())

    [request] = chat._client.models.requests
    assert 'You describe pictures for a catalogue.' in request['config']['system_instruction']


def test_a_tool_loop_sends_the_tools_and_each_call_back_under_its_signature():
    """Gemini refuses a request whose first call of a reply lacks its signature, or holds one on another part."""
    signed = {
        'function_call': {'id': 'c1', 'name': 'files__read', 'args': {'path': 'a'}},
        'thought_signature': b'\xfbsig',
    }
    unsigned = {'function_call': {'id': 'c2', 'name': 'files__read', 'args': {'path': 'b'}}}
    chat = _chat(
        gtypes.GenerateContentResponse.model_validate(
            {'candidates': [{'content': {'role': 'model', 'parts': [signed, unsigned]}, 'finish_reason': 'STOP'}]}
        )
    )
    chat._control_call.settings['thinking_level'] = 'low'
    schema = {'type': 'object', 'properties': {'path': {'type': 'string'}}}
    tools = [{'name': 'files.read', 'inputSchema': schema}]
    foreign = {'type': 'toolCall', 'value': {'id': 'x1', 'name': 'files.read', 'args': {}}}

    def result(call_id: str) -> Dict[str, Any]:
        return {'type': 'toolResult', 'value': {'callId': call_id, 'content': 'text'}}

    history = [
        {'role': 'user', 'content': 'Read both.'},
        {'role': 'assistant', 'content': [foreign]},
        {'role': 'user', 'content': [result('x1')]},
    ]
    answer = chat.chat(Question.model_validate({'history': history, 'tools': tools}))
    assert answer.stopReason == 'tool_use'
    items = [item.model_dump() for item in answer.items()]
    assert [i['value']['name'] for i in items if i['type'] == 'toolCall'] == ['files.read', 'files.read']

    history += [{'role': 'assistant', 'content': items}, {'role': 'user', 'content': [result('c1'), result('c2')]}]
    chat.chat(Question.model_validate({'history': history, 'tools': tools}))

    request = chat._client.models.requests[-1]
    [declaration] = request['config']['tools'][0]['function_declarations']
    assert (declaration['name'], declaration['parameters_json_schema']) == ('files__read', schema)
    assert request['config']['thinking_config'] == {'thinking_level': 'low'}
    calls = [part for content in request['contents'] if content.role == 'model' for part in content.parts]
    # A call Gemini did not write carries the signature Google documents for one
    assert [part.thought_signature for part in calls] == [b'skip_thought_signature_validator', b'\xfbsig', None]
    results = [part.function_response for part in request['contents'][-1].parts]
    assert [(r.id, r.name, r.response) for r in results] == [
        ('c1', 'files__read', {'output': 'text'}),
        ('c2', 'files__read', {'output': 'text'}),
    ]


def test_a_2x_model_is_not_sent_the_thinking_level():
    """The 2.x models take a thinking budget and refuse a request that carries a level."""
    chat = _chat(_response('ok'))
    settings = {**chat._control_call.settings, 'model': 'models/gemini-2.5-flash', 'thinking_level': 'low'}
    chat._control_call = chat.resolve_call(settings)
    assert 'thinking_config' not in chat._request_config()


def test_the_documented_models_take_image_audio_and_video_and_the_others_text_only():
    definition = IJson.toDict(getServiceDefinition('rocketride.llm_gemini'))
    selector = next(p for p in definition['properties'] if isinstance(p, dict) and p.get('name') == 'model')

    def kinds(model: str) -> Any:
        """The model branch's mediaInput constant, or None."""
        for prop in selector['enum'][model].get('properties', []):
            if isinstance(prop, dict) and prop.get('name') == 'mediaInput':
                return prop['default']
        return None

    documented = [
        'models/gemini-helium',
        'models/gemini-4-neon',
        'models/gemini-4-hydrogen',
        'models/gemini-4-carbon',
        'models/gemini-3.8-flash',
        'models/gemini-3.6-flash',
        'models/gemini-3.5-flash-lite',
        'models/gemini-2.5-flash-lite',
    ]
    assert {model: kinds(model) for model in documented} == {model: ALL_KINDS for model in documented}
    # Google states no inputs for the alias, nor (here) for the deprecated models: text only
    assert kinds('models/gemini-flash-latest') is None
    assert kinds('models/gemini-2.5-pro') is None


class _TmpDoor:
    """The caller's ``.tmp`` as the files door serves it: ``stat`` and ``read``, each read kept."""

    def __init__(self, files: Dict[str, bytes]) -> None:
        """Serve ``files`` by path under ``.tmp``."""
        self.files = dict(files)
        self.reads: List[str] = []

    def stat(self, path: str) -> Dict[str, Any]:
        """The file's existence and size."""
        if path not in self.files:
            return {'exists': False}
        return {'exists': True, 'type': 'file', 'size': len(self.files[path])}

    def read(self, path: str, max_size: int) -> bytes:
        """Read one file."""
        self.reads.append(path)
        return self.files[path]


def _answer_of(chat: Any, question: Question, door: _TmpDoor):
    """The answer ``LLMBase.writeQuestions`` writes for ``question`` on the node's chat, as the engine sends it."""
    written: List[Any] = []
    attributes = {
        'IGlobal': SimpleNamespace(_chat=chat),
        'settings': {
            'model': 'models/gemini-helium',
            'modelTotalTokens': 1048576,
            'modelOutputTokens': 65536,
            'mediaInput': ALL_KINDS,
        },
        'files': SimpleNamespace(tmp=door),
    }
    cls = type('Node', (LLMBase,), attributes)
    node = cls.__new__(cls)
    node.instance = SimpleNamespace(writeAnswers=written.append, sendSSE=lambda *args, **kwargs: None)
    node.writeQuestions(question)
    (answer,) = written
    return answer


def test_media_over_googles_request_total_is_refused_before_any_file_is_read():
    # Google's limit is on the whole request: two videos each under the per-item limit, over it together.
    # The files' sizes refuse it (LLMBase._check_media_sizes), so neither file is read
    size = gemini.INLINE_MAX_BYTES // 2 + 1
    chat = _chat(_response('never sent'), kinds=ALL_KINDS)
    door = _TmpDoor({'a/0.mp4': bytes(size), 'a/1.mp4': bytes(size)})
    question = Question()
    question.addQuestion('What happens in these clips?')
    for i in range(2):
        question.addItem(VideoItem(value=MediaValue(mimeType='video/mp4', path=f'.tmp/a/{i}.mp4')))

    answer = _answer_of(chat, question, door)

    assert (answer.error.code, answer.error.message) == (
        'invalid_request',
        f"the question's media comes to at least {2 * size} bytes; this model node sends at most "
        f'{gemini.INLINE_MAX_BYTES} bytes of media in one request: send fewer or smaller files',
    )
    assert door.reads == []
    assert chat._client.models.requests == []


def test_a_reply_with_no_text_reaches_the_caller_as_our_sentence():
    blocked = gtypes.GenerateContentResponse.model_validate(
        {'candidates': [{'finish_reason': 'SAFETY'}], 'usage_metadata': {'prompt_token_count': 12}}
    )
    chat = _chat(blocked, kinds=ALL_KINDS)
    question = Question()
    question.addQuestion('Say hi.')

    answer = _answer_of(chat, question, _TmpDoor({}))

    assert (answer.error.code, answer.error.message) == (
        'provider_error',
        'Gemini returned a response with no text (finish_reason=SAFETY)',
    )
    assert len(chat._client.models.requests) == 1, 'a refusal is not asked again'
