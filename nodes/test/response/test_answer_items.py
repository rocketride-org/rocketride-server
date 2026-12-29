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

"""The response node writes every answer whole, in the items form; a `messages` turn keeps its own form.

Each entry is checked as written, read back with ``Answer.fromEntry`` as a client reads it, and handed to the
engine's result object (``rocketlib.IJson``), whose conversion takes only strings, numbers, booleans, lists and
dicts.
"""

import sys
from pathlib import Path

import rocketlib
from rocketride.schema import (
    Answer,
    AnswerError,
    ImageItem,
    JsonItem,
    MediaValue,
    TextItem,
    ToolCallItem,
    ToolCallValue,
)

NODES_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
# Move to the front rather than "insert only if absent": another test dir already on
# sys.path can hold a package with the same name as the node (see #1687).
while str(NODES_SRC) in sys.path:
    sys.path.remove(str(NODES_SRC))
sys.path.insert(0, str(NODES_SRC))

from response.IInstance import IInstance  # noqa: E402


class _Obj:
    """The engine's current object: only the response dict writeAnswers fills."""

    def __init__(self):
        self.response = {}


class _Inst:
    """The engine instance: its current object."""

    def __init__(self):
        self.currentObject = _Obj()


def _response_node() -> IInstance:
    """A response node with no result key configured, so answers go under `answers`."""
    node = IInstance.__new__(IInstance)
    node.instance = _Inst()
    node._lane_name = None
    node._lanes = {}
    return node


def _plain_json(value) -> bool:
    """Whether a value is made of plain JSON values only, at every depth."""
    if value is None or isinstance(value, (str, bool, int, float)):
        return True
    if isinstance(value, list):
        return all(_plain_json(v) for v in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and _plain_json(v) for k, v in value.items())
    return False


def _engine_takes(response: dict) -> None:
    """Hand the answers to the engine's result object, which raises on a value it cannot convert."""
    result = rocketlib.IJson()
    result['answers'] = response['answers']
    assert len(result['answers']) == len(response['answers'])


def test_a_text_answer_is_its_whole_dump():
    node = _response_node()
    answer = Answer()
    answer.setAnswer('Here it is.')
    answer.tokens = {'input': 9, 'output': 3}

    node.writeAnswers(answer)

    response = node.instance.currentObject.response
    assert response['answers'] == [
        {
            'answer': [{'type': 'text', 'value': 'Here it is.'}],
            'expectJson': False,
            'tokens': {'input': 9, 'output': 3},
            'stopReason': 'end_turn',
        }
    ]
    assert Answer.fromEntry(response['answers'][0]).getText() == 'Here it is.'
    assert response['result_types'] == {'answers': 'answers'}
    _engine_takes(response)


def test_a_json_answer_is_one_json_item():
    node = _response_node()
    answer = Answer(expectJson=True)
    answer.setAnswer('{"total": 5, "rows": [1, 2]}')

    node.writeAnswers(answer)

    entry = node.instance.currentObject.response['answers'][0]
    assert entry == {
        'answer': [{'type': 'json', 'value': {'total': 5, 'rows': [1, 2]}}],
        'expectJson': True,
        'tokens': None,
        'stopReason': 'end_turn',
    }
    back = Answer.fromEntry(entry)
    assert back.isJson() and back.getJson() == {'total': 5, 'rows': [1, 2]}
    _engine_takes(node.instance.currentObject.response)


def test_an_error_answer_has_no_items_and_its_error():
    """A failure is an answer with `error` and no content; what it billed is in the entry and in the sum."""
    node = _response_node()
    answer = Answer(error=AnswerError(code='provider_error', message='the model provider call failed (Timeout)'))
    answer.tokens = {'input': 40, 'output': 0, 'cache_read': 0, 'cache_creation': 0}

    node.writeAnswers(answer)

    response = node.instance.currentObject.response
    assert response['answers'] == [
        {
            'answer': [],
            'expectJson': False,
            'tokens': {'input': 40, 'output': 0, 'cache_read': 0, 'cache_creation': 0},
            'error': {'code': 'provider_error', 'message': 'the model provider call failed (Timeout)', 'reason': None},
        }
    ]
    assert 'stopReason' not in response['answers'][0]
    assert response['tokens'] == {'input': 40, 'output': 0, 'cache_read': 0, 'cache_creation': 0}
    back = Answer.fromEntry(response['answers'][0])
    assert back.error.code == 'provider_error'
    assert back.items() == [] and back.getText() == ''
    _engine_takes(response)


def test_a_multi_item_answer_keeps_its_items_in_order_with_media_by_path():
    """Text on both sides of an image stays two items; a media value is written without its local `file`."""
    node = _response_node()
    answer = Answer()
    answer.setItems(
        [
            TextItem(value='Here is '),
            ImageItem(value=MediaValue(mimeType='image/png', path='.tmp/2026-12/chart.png', file=b'\x89PNG local')),
            TextItem(value='the chart.'),
            ImageItem(value=MediaValue(mimeType='image/png', data='iVBORw0KGgo=')),
            JsonItem(value={'points': 3}),
            ToolCallItem(value=ToolCallValue(id='c1', name='memory.save', args={'key': 'chart'})),
        ]
    )
    answer.stopReason = 'tool_use'

    node.writeAnswers(answer)

    entry = node.instance.currentObject.response['answers'][0]
    assert entry['answer'] == [
        {'type': 'text', 'value': 'Here is '},
        {'type': 'image', 'value': {'mimeType': 'image/png', 'path': '.tmp/2026-12/chart.png'}},
        {'type': 'text', 'value': 'the chart.'},
        {'type': 'image', 'value': {'mimeType': 'image/png', 'data': 'iVBORw0KGgo='}},
        {'type': 'json', 'value': {'points': 3}},
        {'type': 'toolCall', 'value': {'id': 'c1', 'name': 'memory.save', 'args': {'key': 'chart'}}},
    ]
    assert entry['stopReason'] == 'tool_use'
    assert _plain_json(entry)

    back = Answer.fromEntry(entry)
    assert back.getText() == 'Here is the chart.'
    assert [item.value.path for item in back.media()] == ['.tmp/2026-12/chart.png', None]
    _engine_takes(node.instance.currentObject.response)


def test_several_answers_on_one_object_are_several_entries_in_order():
    node = _response_node()
    for text in ('one', 'two', 'three'):
        answer = Answer()
        answer.setAnswer(text)
        node.writeAnswers(answer)

    entries = node.instance.currentObject.response['answers']
    assert [Answer.fromEntry(entry).getText() for entry in entries] == ['one', 'two', 'three']


def test_a_turn_answer_keeps_todays_form():
    """An answer of the `messages` path (it carries `message`) is written exactly as before; its counts stay inside."""
    node = _response_node()
    answer = Answer.model_validate(
        {
            'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'Labelling #42.'}]},
            'stopReason': 'tool_use',
            'tokens': {'input': 120, 'output': 18},
        }
    )

    node.writeAnswers(answer)

    response = node.instance.currentObject.response
    assert response['answers'] == [
        {
            'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'Labelling #42.'}]},
            'stopReason': 'tool_use',
            'tokens': {'input': 120, 'output': 18},
        }
    ]
    assert 'tokens' not in response
    assert Answer.fromEntry(response['answers'][0]).getText() == 'Labelling #42.'
