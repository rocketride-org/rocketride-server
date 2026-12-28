# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""The item model on Answer, Question and history, and the one reader of an answer entry.

The fixture ``fixtures/answer_items.json`` holds every item type, an Answer in the items
form, each form an older server writes, and the malformed items both SDKs refuse. The
TypeScript tests (``question.items.test.ts``) read the same file, so the two SDKs cannot
drift apart on the wire shape, on what the reader returns, or on what they refuse.
"""

import copy
import json
import os

import pytest

from rocketride.schema import (
    Answer,
    ImageItem,
    JsonItem,
    MediaValue,
    Question,
    QuestionHistory,
    TextItem,
    ToolCallBlock,
    UnknownItem,
    UserMessage,
    answer_items,
    is_known_item,
    is_media_item,
    join_text_items,
    parse_item,
)

FIXTURES = os.path.join(os.path.dirname(__file__), 'fixtures')
with open(os.path.join(FIXTURES, 'answer_items.json'), encoding='utf-8') as _file:
    FIXTURE = json.load(_file)


def _dump(items) -> list:
    """Return items as their wire dicts."""
    return [item.model_dump() for item in items]


@pytest.mark.parametrize('raw', FIXTURE['items'], ids=lambda raw: raw['type'])
def test_every_item_type_round_trips(raw):
    item = parse_item(raw)

    assert item.model_dump() == raw
    assert parse_item(item) is item


def test_an_unknown_item_type_is_kept_and_skipped_by_the_readers():
    answer = Answer.model_validate(FIXTURE['answer'])
    unknown = answer.items()[-1]

    assert isinstance(unknown, UnknownItem) and not is_known_item(unknown)
    assert unknown.model_dump() == {'type': 'hologram', 'value': {'frames': 3}}
    assert answer.getText() == 'Here is the chart.'
    assert [item.type for item in answer.media()] == ['image']
    assert [call.id for call in answer.toolCalls()] == ['call_3']
    with pytest.raises(ValueError, match='known item type'):
        UnknownItem(type='text', value='x')


def test_an_answer_in_the_items_form_round_trips():
    answer = Answer.fromEntry(FIXTURE['answer'])

    assert answer.model_dump() == FIXTURE['answer']
    assert answer.stopReason == 'tool_use'
    assert answer.tokens == FIXTURE['answer']['tokens']
    assert answer.message is None and not answer.isJson()
    assert answer_items(FIXTURE['answer']) == answer.items()
    assert _dump(answer.items()) == FIXTURE['answer']['answer']


def test_an_error_answer_round_trips_with_no_content():
    answer = Answer.fromEntry(FIXTURE['errorAnswer'])

    assert answer.error is not None and answer.error.reason == 'not_allowed'
    assert answer.items() == [] and answer.getText() == '' and answer.getJson() is None
    assert answer.model_dump() == FIXTURE['errorAnswer']


@pytest.mark.parametrize('case', FIXTURE['written'], ids=lambda case: case['name'])
def test_the_reader_reads_the_forms_this_release_writes(case):
    answer = Answer.fromEntry(case['entry'])

    assert _dump(answer.items()) == case['items']
    assert _dump(answer_items(case['entry'])) == case['items']
    assert answer.stopReason == case['stopReason']
    if 'text' in case:
        assert answer.getText() == case['text']


@pytest.mark.parametrize('case', FIXTURE['notAnswers']['cases'], ids=lambda case: case['name'])
def test_the_reader_refuses_every_other_entry_naming_what_it_found(case):
    # Failing first: each was read as an answer of some older form (text, JSON, an older error or dump)
    with pytest.raises(ValueError, match=FIXTURE['notAnswers']['rule']) as refused:
        Answer.fromEntry(case['entry'])
    assert case['found'] in str(refused.value)
    with pytest.raises(ValueError, match=FIXTURE['notAnswers']['rule']):
        answer_items(case['entry'])


@pytest.mark.parametrize('case', FIXTURE['forward'], ids=lambda case: case['name'])
def test_the_reader_ignores_what_a_newer_server_adds(case):
    # Failing first: one key more made an Answer read as a JSON answer (a failure then read as a success),
    # and a stop reason or error code this version does not know raised
    answer = Answer.fromEntry(case['entry'])

    assert _dump(answer.items()) == case['items']
    assert _dump(answer_items(case['entry'])) == case['items']
    assert answer.stopReason == case['stopReason']
    assert (answer.error.model_dump(exclude_none=True) if answer.error else None) == case['error']
    if 'text' in case:
        assert answer.getText() == case['text']
    if 'message' in case:
        assert answer.message is not None and answer.message.model_dump() == case['message']


@pytest.mark.parametrize('case', FIXTURE['forwardRefused'], ids=lambda case: case['name'])
def test_the_reader_refuses_a_turn_entry_that_is_malformed_not_merely_newer(case):
    # A value of the wrong kind, or a message with no content, is not an addition: it is refused, as in TypeScript
    with pytest.raises(ValueError, match=case['rule']):
        Answer.fromEntry(case['entry'])


def test_a_block_this_version_does_not_know_is_sent_back_as_it_came():
    # Failing first: the block was left out of `message`, so the turn sent back lacked it
    case = next(
        case
        for case in FIXTURE['forward']
        if case['name'] == 'a turn message with a block type this version does not know'
    )
    answer = Answer.fromEntry(case['entry'])
    assert answer.message is not None
    question = Question()
    question.addMessage(UserMessage(content='Look.'))
    question.addMessage(answer.message)

    assert question.model_dump()['messages'] == [{'role': 'user', 'content': 'Look.'}, case['message']]

    # Its items, then the one added: the block stays among them
    answer.addItem(TextItem(value='more'))
    assert _dump(answer.items()) == [*case['items'], {'type': 'text', 'value': 'more'}]


def test_a_question_whose_assistant_turn_holds_a_block_this_version_does_not_know_round_trips():
    # Failing first: the closed block union refused the block
    question = Question.model_validate(FIXTURE['sentBack']['question'])

    assert question.model_dump()['messages'] == FIXTURE['sentBack']['question']['messages']


@pytest.mark.parametrize('case', FIXTURE['sentBack']['refused'], ids=lambda case: case['name'])
def test_a_malformed_question_message_is_refused(case):
    with pytest.raises(ValueError, match=case['rule']):
        Question.model_validate({'messages': case['messages']})


def test_the_turn_form_is_read_as_before():
    case = next(case for case in FIXTURE['written'] if case['name'] == 'the turn form')
    answer = Answer.fromResult({'answers': [case['entry']]})

    assert answer.message is not None
    assert answer.model_dump(exclude={'answer', 'expectJson'}) == case['entry']
    assert [(call.id, call.name) for call in answer.toolCalls()] == [('toolu_03', 'tool_github_1.create_issue')]
    assert answer.getJson() is None


def test_setting_or_adding_items_on_a_turn_answer_makes_the_items_its_content():
    turn = {'message': {'role': 'assistant', 'content': 'old'}, 'stopReason': 'end_turn'}

    replaced = Answer.fromEntry(turn)
    replaced.setItems([TextItem(value='new')])
    assert replaced.message is None
    assert replaced.items() == [TextItem(value='new')] and replaced.getText() == 'new'

    answered = Answer.fromEntry(turn)
    answered.setAnswer('new')
    assert answered.message is None and answered.getText() == 'new'

    # The message's content first, as items, then the new one
    added = Answer.fromEntry(turn)
    added.addItem(TextItem(value='more'))
    assert added.message is None
    assert added.items() == [TextItem(value='old'), TextItem(value='more')]

    # A malformed item changes nothing
    kept = Answer.fromEntry(turn)
    with pytest.raises(ValueError):
        kept.addItem({'type': 'image', 'value': {'mimeType': 'image/png'}})
    assert kept.message is not None and kept.getText() == 'old'


@pytest.mark.parametrize('case', FIXTURE['invalid'], ids=lambda case: case['rule'])
def test_a_malformed_item_is_refused(case):
    with pytest.raises(ValueError, match=case['rule']):
        parse_item(case['item'])


def test_a_malformed_item_in_an_answer_entry_is_refused():
    with pytest.raises(ValueError, match='a media item needs a path, a url, data or a file'):
        Answer.fromEntry(
            {
                'answer': [{'type': 'image', 'value': {'mimeType': 'image/png'}}],
                'expectJson': False,
                'stopReason': 'end_turn',
            }
        )


def test_set_answer_wraps_text_and_json_as_one_item():
    text, data, listed = Answer(), Answer(expectJson=True), Answer()
    text.setAnswer('hello')
    data.setAnswer('{"total": 5}')
    listed.setAnswer([1, 2])

    assert _dump(text.items()) == [{'type': 'text', 'value': 'hello'}] and text.stopReason == 'end_turn'
    assert _dump(data.items()) == [{'type': 'json', 'value': {'total': 5}}] and data.getJson() == {'total': 5}
    assert data.getText() == '{"total": 5}' and data.isJson()
    # Without expectJson a list is text
    assert listed.getText() == '[1, 2]' and listed.getJson() == [1, 2] and not listed.isJson()
    with pytest.raises(ValueError, match='Expected a JSON-compatible answer'):
        Answer(expectJson=True).setAnswer('5')
    with pytest.raises(ValueError, match='not in JSON format'):
        text.getJson()


def test_an_answer_is_built_from_items():
    answer = Answer()
    answer.setItems(
        [TextItem(value='Here it is.'), {'type': 'image', 'value': {'mimeType': 'image/png', 'path': 'a.png'}}]
    )
    answer.addItem({'type': 'toolCall', 'value': {'id': 'c1', 'name': 'memory.save', 'args': {}}})

    assert answer.stopReason == 'end_turn'
    assert [item.type for item in answer.items()] == ['text', 'image', 'toolCall']
    assert answer.toolCalls() == [ToolCallBlock(id='c1', name='memory.save', args={})]
    assert is_media_item(answer.media()[0]) and answer.media()[0].value.path == 'a.png'

    kept = Answer(stopReason='max_tokens')
    kept.setAnswer('cut')
    assert kept.stopReason == 'max_tokens'
    with pytest.raises(ValueError, match="Field 'answer' takes a list of items"):
        Answer(answer='text')


def test_a_question_with_items_and_item_history_round_trips():
    question = Question.model_validate(FIXTURE['question'])

    dumped = question.model_dump(include={'items', 'history'})
    assert dumped == {'items': FIXTURE['question']['items'], 'history': FIXTURE['question']['history']}
    assert isinstance(question.items[1], ImageItem)
    assert isinstance(question.history[0].content, str)


def test_a_question_without_items_leaves_them_out():
    assert 'items' not in Question().model_dump()


def test_item_history_and_question_items_are_written_into_the_prompt_as_their_text():
    prompt = Question.model_validate(FIXTURE['question']).getPrompt()

    assert (
        '### Conversation History:\r\n    user: Hello\r\n    assistant: Hi. Send a picture.\r\n    user: \r\n' in prompt
    )
    assert '### Current Task:\r\n    Describe it.\r\n    What is in this picture?\r\n' in prompt


def test_a_text_history_entry_gives_the_same_prompt_as_its_string():
    as_string, as_items = Question(), Question()
    as_string.addHistory(QuestionHistory(role='user', content='hi'))
    as_items.addHistory(QuestionHistory(role='user', content=[TextItem(value='hi')]))
    for q in (as_string, as_items):
        q.addQuestion('What changed?')

    assert as_items.getPrompt() == as_string.getPrompt()
    assert '    user: hi\r\n' in as_string.getPrompt()


def test_an_answer_becomes_the_next_history_entry():
    answer = Answer.fromEntry(FIXTURE['answer'])
    question = Question()
    question.addHistory(QuestionHistory(role='assistant', content=answer.items()))

    back = Question.model_validate(json.loads(question.model_dump_json()))
    assert _dump(back.history[0].content) == FIXTURE['answer']['answer']


def test_add_item_checks_the_item_and_refuses_turn_mode():
    question = Question()
    question.addItem(ImageItem(value=MediaValue(mimeType='image/png', data='iVBORw0KGgo=')))
    question.addItem({'type': 'json', 'value': {'k': 1}})
    assert [type(item) for item in question.items] == [ImageItem, JsonItem]

    with pytest.raises(ValueError, match='a media item needs a path, a url, data or a file'):
        question.addItem({'type': 'video', 'value': {'mimeType': 'video/mp4'}})

    turn = Question(messages=[UserMessage(content='hi')])
    with pytest.raises(ValueError, match='items cannot be used with messages'):
        turn.addItem(TextItem(value='x'))
    assert turn.items == []


# ---- a local file, not uploaded yet ------------------------------------------------------


def test_a_local_file_is_content_and_is_never_dumped(tmp_path):
    local = tmp_path / 'cat.png'
    value = MediaValue(mimeType='image/png', file=local)
    question = Question()
    question.addItem(ImageItem(value=value))
    question.addItem({'type': 'audio', 'value': {'mimeType': 'audio/mpeg', 'file': b'ID3'}})
    question.addHistory(
        QuestionHistory(role='user', content=[ImageItem(value=MediaValue(mimeType='image/png', file=b'\x89PNG'))])
    )

    assert question.items[0].value.file == local
    assert question.items[1].value.file == b'ID3'
    assert question.history[0].content[0].value.file == b'\x89PNG'
    dumped = question.model_dump()
    assert dumped['items'][0] == {'type': 'image', 'value': {'mimeType': 'image/png'}}
    assert dumped['history'][0]['content'][0] == {'type': 'image', 'value': {'mimeType': 'image/png'}}
    assert '"file"' not in question.model_dump_json()


def test_a_file_key_from_the_wire_is_ignored():
    item = parse_item({'type': 'image', 'value': {'mimeType': 'image/png', 'path': 'a.png', 'file': '/etc/passwd'}})
    assert item.value.file is None and item.value.path == 'a.png'

    wire = {
        'items': [{'type': 'video', 'value': {'mimeType': 'video/mp4', 'url': 'https://x/v.mp4', 'file': 'C:/v.mp4'}}]
    }
    assert Question.model_validate(wire).items[0].value.file is None
    entry = {
        'answer': [{'type': 'audio', 'value': {'mimeType': 'audio/wav', 'data': 'UklGRg==', 'file': 'a.wav'}}],
        'expectJson': False,
    }
    assert Answer.fromEntry(entry).media()[0].value.file is None
    with pytest.raises(ValueError, match='a media item needs a path, a url, data or a file'):
        Question.model_validate({'items': [{'type': 'image', 'value': {'mimeType': 'image/png', 'file': 'x.png'}}]})


def test_an_answer_built_with_a_local_file_keeps_it_out_of_its_dump():
    answer = Answer()
    answer.setItems([{'type': 'image', 'value': {'mimeType': 'image/png', 'file': b'\x89PNG'}}])
    answer.addItem(ImageItem(value=MediaValue(mimeType='image/png', file=b'\x89PNG')))

    assert [item.value.file for item in answer.media()] == [b'\x89PNG', b'\x89PNG']
    assert answer.model_dump()['answer'] == [{'type': 'image', 'value': {'mimeType': 'image/png'}}] * 2


def _with_string_file(case, local) -> dict:
    """The fixture case's item as a plain dict, its value's ``file`` the local file's path as a string."""
    item = copy.deepcopy(case['item'])
    item['value']['file'] = str(local)
    return item


@pytest.mark.parametrize('case', FIXTURE['stringFile']['cases'], ids=lambda case: case['name'])
def test_a_string_file_is_refused_wherever_an_item_is_added(case, tmp_path):
    # Failing first: a dict's string file was kept, so chat() would read and upload that local path
    local = tmp_path / 'secret.txt'
    local.write_bytes(b'not for upload')
    rule = FIXTURE['stringFile']['rule']
    question, answer = Question(), Answer()

    with pytest.raises(ValueError, match=rule):
        question.addItem(_with_string_file(case, local))
    with pytest.raises(ValueError, match=rule):
        answer.addItem(_with_string_file(case, local))
    with pytest.raises(ValueError, match=rule):
        answer.setItems([_with_string_file(case, local)])
    with pytest.raises(ValueError, match=rule):
        MediaValue(**_with_string_file(case, local)['value'])
    assert question.items == [] and answer.items() == []


def test_a_local_file_is_a_path_bytes_or_an_open_binary_file(tmp_path):
    local = tmp_path / 'cat.png'
    local.write_bytes(b'\x89PNG')
    with open(local, 'rb') as handle:
        question = Question()
        for source in (local, b'\x89PNG', bytearray(b'\x89PNG'), memoryview(b'\x89PNG'), handle):
            question.addItem({'type': 'image', 'value': {'mimeType': 'image/png', 'file': source}})

        assert [item.value.file for item in question.items] == [local, b'\x89PNG', b'\x89PNG', b'\x89PNG', handle]


# ---- mediaReturn -------------------------------------------------------------------------


@pytest.mark.parametrize('preference', ['download', 'inline'])
def test_media_return_round_trips_when_set(preference):
    dumped = json.loads(Question(mediaReturn=preference).model_dump_json())

    assert dumped['mediaReturn'] == preference
    assert Question.model_validate(dumped).mediaReturn == preference


def test_media_return_is_left_out_when_unset_and_refused_when_unknown():
    assert Question().mediaReturn is None
    assert 'mediaReturn' not in Question().model_dump()
    with pytest.raises(ValueError, match='mediaReturn'):
        Question.model_validate({'mediaReturn': 'stream'})


# ---- the structured path -----------------------------------------------------------------


@pytest.mark.parametrize('case', FIXTURE['structured'], ids=lambda case: case['item']['type'])
def test_structured_content_is_found_in_items_and_in_history(case):
    in_items = Question.model_validate({'items': [case['item']]})
    in_history = Question.model_validate(
        {'history': [{'role': 'user', 'content': 'plain'}, {'role': 'assistant', 'content': [case['item']]}]}
    )

    assert in_items.hasStructuredContent() is case['structured']
    assert in_history.hasStructuredContent() is case['structured']


def test_a_plain_question_has_no_structured_content():
    question = Question(tools=[{'name': 'memory.peek'}])
    question.addQuestion('What changed?')
    question.addHistory(QuestionHistory(role='user', content='hi'))

    assert not question.hasStructuredContent()
    # The fixture's question holds an image
    assert Question.model_validate(FIXTURE['question']).hasStructuredContent()


def test_a_null_history_is_read_as_an_empty_one():
    # `history` is Optional: an explicit None is a question with no history, as in TypeScript's fromDict
    assert not Question(history=None).hasStructuredContent()
    assert not Question.model_validate({'history': None}).hasStructuredContent()


@pytest.mark.parametrize('case', FIXTURE['joinedText'], ids=lambda case: case['name'])
def test_join_text_items_joins_each_run_of_text(case):
    given = [parse_item(raw) for raw in case['items']]
    before = _dump(given)

    assert _dump(join_text_items(given)) == case['joined']
    # The list given is not changed
    assert _dump(given) == before


def test_an_item_only_question_with_no_questions_renders_its_text_items():
    """A question whose questions are None and whose content is items renders as the items, never a TypeError."""
    question = Question(questions=None, items=[TextItem(value='hello')])

    prompt = question.getPrompt()

    assert '### Current Task:' in prompt
    assert '    hello' in prompt
