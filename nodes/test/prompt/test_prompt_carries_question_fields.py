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

"""Standalone unit tests for a prompt node carrying a question's role, examples, goals, expectJson, filter and type.

The question sent is not modified by a prompt node: besides its questions,
conversation, context, documents and instructions, the node carries forward
its role, examples, goals, expectJson, filter and type. Where two questions
meet at one prompt node and differ in a single-valued field (role,
expectJson, filter, type), the first value received wins; a field left at the
Question type's default is no value. The list-valued fields (examples, goals)
follow the context rule: arrival order, and an item already held from an
earlier input is held once.

The harness is test_prompt_compose.py's: IInstance.py loaded from source over
the real ai.common.schema.Question, the engine a recorder of what reaches the
next node. The node after the prompt is, where it matters, the real code that
reads the field: ChatBase.chat for expectJson and the DocumentStoreBase search
for filter and type, each with only its model or database call stood in. No
running server is required, and no model is called.

Asserts:
  (a) each of the six fields is carried through one prompt node,
  (b) a chain of two prompt nodes keeps all six,
  (c) a diamond whose branches carry differing values emits the first value
      received for each single-valued field, and both branches' examples and
      goals in arrival order,
  (d) a value reaching the join after a branch that left the field at its
      default is the first value received, so it is kept,
  (e) a diamond whose branches carry equal values emits them unchanged, the
      examples and goals held once,
  (f) the model after the prompt answers in JSON and sees the role, example
      and goal; the store after the prompt searches with the sent type and
      filter, and its edits to the filter do not reach the sent question,
  (g) a question with none of the six set leaves the emitted question at the
      defaults.
"""

from __future__ import annotations

import pytest

from .test_prompt_compose import build_prompt_node
from .test_prompt_reset import _write


@pytest.fixture
def prompt_node():
    """Returns a factory for one prompt node over the real Question type, wired to a captured engine."""
    return build_prompt_node


def _into(node):
    """The delivery that writes a question on a prompt node's questions lane."""
    return lambda question: _write(node, 'questions', question)


def _values(label):
    """
    One set of non-default values for the six fields, recognisable by ``label``.

    Built at test time, so the loader's stubs are already restored when the
    real schema types are imported.

    Args:
        label: A word that makes this set's values differ from another set's.

    Returns:
        A dict of field name to value, as a Question holds it.
    """
    from ai.common.schema import DocFilter, QuestionExample, QuestionType

    # Each single-valued field differs per label; the list items carry the label
    return {
        'role': f'You are the {label} claims adjuster.',
        'examples': [QuestionExample(given=f'{label} claim?', result=f'{label} covered')],
        'goals': [f'Settle the {label} claim fairly.'],
        'expectJson': True,
        'filter': DocFilter(limit=3, isTable=True, name=f'{label}.pdf'),
        'type': QuestionType.KEYWORD if label == 'first' else QuestionType.GET,
    }


def _sent(fields, text='is the claim covered?'):
    """
    A question asking ``text`` and holding the given fields.

    Args:
        fields: Field name to value, set on the question as given.
        text: The question it asks.

    Returns:
        The question, as a client or an upstream node hands it on.
    """
    from ai.common.schema import Question

    # The question text makes it input; the fields ride with it
    question = Question()
    question.addQuestion(text)
    for name, value in fields.items():
        setattr(question, name, value)
    return question


#: The six fields the node carries, besides the ones it already did.
FIELDS = ['role', 'examples', 'goals', 'expectJson', 'filter', 'type']

#: The fields a question holds one value of.
SINGLE_FIELDS = ['role', 'expectJson', 'filter', 'type']


def _diamond(prompt_node, first, second):
    """
    Run a diamond: ``first`` into branch A, ``second`` into branch B, both branches into one join.

    Branch A flushes first, so what it emits reaches the join first.

    Args:
        prompt_node: The node factory.
        first: The question written to branch A.
        second: The question written to branch B.

    Returns:
        The question the join emitted.
    """
    branch_a, captured_a = prompt_node(['Branch A.'])
    branch_b, captured_b = prompt_node(['Branch B.'])
    join, captured_join = prompt_node(['Combine.'])
    captured_a.writeQuestions = _into(join)
    captured_b.writeQuestions = _into(join)

    # One object through all three nodes; the branches flush before the join
    for node in (branch_a, branch_b, join):
        node.open(None)
    _write(branch_a, 'questions', first)
    _write(branch_b, 'questions', second)
    branch_a.flush()
    branch_b.flush()
    join.flush()

    (merged,) = captured_join.questions
    return merged


# ---------------------------------------------------------------------------
# One node, and a chain
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('field', FIELDS)
def test_each_field_is_carried_through_one_prompt_node(prompt_node, field):
    """A question holding one of the six fields leaves the prompt holding it, as sent."""
    node, captured = prompt_node(['Be brief.'])
    value = _values('first')[field]

    node.open(None)
    _write(node, 'questions', _sent({field: value}))
    node.flush()

    (merged,) = captured.questions
    assert getattr(merged, field) == value, f"the prompt node dropped the question's {field}"


def test_a_chain_of_two_prompt_nodes_keeps_all_six(prompt_node):
    """A chain prompt -> prompt: the downstream node emits the sent role, examples, goals, expectJson, filter and type."""
    upstream, captured_up = prompt_node(['Use the policy.'])
    downstream, captured_down = prompt_node(['Answer in one line.'])
    captured_up.writeQuestions = _into(downstream)
    values = _values('first')

    # One object through both nodes, upstream flushed first
    upstream.open(None)
    downstream.open(None)
    _write(upstream, 'questions', _sent(values))
    upstream.flush()
    downstream.flush()

    (merged,) = captured_down.questions
    assert {field: getattr(merged, field) for field in FIELDS} == values


# ---------------------------------------------------------------------------
# Joins
# ---------------------------------------------------------------------------


@pytest.mark.parametrize('field', SINGLE_FIELDS)
def test_at_a_join_the_first_value_received_wins(prompt_node, field):
    """Two branches carrying differing values: the join emits branch A's, which arrived first."""
    first = _values('first')
    second = _values('second')
    # expectJson has one non-default value; branch B's differs by being the default
    if field == 'expectJson':
        second['expectJson'] = False
    assert first[field] != second[field]

    merged = _diamond(prompt_node, _sent({field: first[field]}), _sent({field: second[field]}))

    assert getattr(merged, field) == first[field]


@pytest.mark.parametrize('field', SINGLE_FIELDS)
def test_a_value_after_a_default_is_the_first_value_received(prompt_node, field):
    """Branch A leaves the field at its default, branch B sets it: the join keeps branch B's value."""
    second = _values('second')

    merged = _diamond(prompt_node, _sent({}), _sent({field: second[field]}))

    assert getattr(merged, field) == second[field]


def test_at_a_join_examples_and_goals_keep_both_branches_in_arrival_order(prompt_node):
    """Two branches carrying differing examples and goals: the join holds branch A's, then branch B's."""
    first = _values('first')
    second = _values('second')

    merged = _diamond(
        prompt_node,
        _sent({'examples': first['examples'], 'goals': first['goals']}),
        _sent({'examples': second['examples'], 'goals': second['goals']}),
    )

    assert merged.examples == first['examples'] + second['examples']
    assert merged.goals == first['goals'] + second['goals']


def test_at_a_join_equal_values_are_held_once_and_unchanged(prompt_node):
    """The same question into both branches: the join emits its six fields unchanged, examples and goals once."""
    values = _values('first')

    merged = _diamond(prompt_node, _sent(values), _sent(values))

    assert {field: getattr(merged, field) for field in FIELDS} == values


def test_within_one_question_an_example_held_twice_is_held_twice(prompt_node):
    """Within one question nothing is dropped: an example or goal it holds twice is carried twice."""
    values = _values('first')
    doubled = {'examples': values['examples'] * 2, 'goals': values['goals'] * 2}
    node, captured = prompt_node(['Be brief.'])

    node.open(None)
    _write(node, 'questions', _sent(doubled))
    node.flush()

    (merged,) = captured.questions
    assert merged.examples == doubled['examples']
    assert merged.goals == doubled['goals']


# ---------------------------------------------------------------------------
# The node after the prompt
# ---------------------------------------------------------------------------


def test_the_model_after_the_prompt_answers_in_json_and_sees_role_example_and_goal(prompt_node):
    """
    A prompt -> ChatBase.chat pipeline, the model call stood in: the answer is parsed
    JSON, and the prompt the model received holds the sent role, the JSON
    response instruction, the example and the goal.
    """
    from ai.common.chat import ChatBase

    node, captured = prompt_node(['Be brief.'])
    values = _values('first')

    # The model returns fenced JSON and records the prompt it was sent
    prompts = []
    chat = ChatBase('test', {'model': 'test-model', 'modelOutputTokens': 4096}, {})
    chat.chat_string = lambda prompt, **_kwargs: prompts.append(prompt) or '```json\n{"covered": true}\n```'

    node.open(None)
    _write(node, 'questions', _sent(values))
    node.flush()
    (merged,) = captured.questions
    answer = chat.chat(merged)

    assert answer.expectJson is True, 'the model after the prompt was not asked for JSON'
    assert answer.answer == {'covered': True}
    (prompt,) = prompts
    for text in (
        'You are the first claims adjuster.',
        'JSON Response Format',
        'first claim?',
        'Settle the first claim',
    ):
        assert text in prompt, f'the model did not see {text!r}'


def _store_after_the_prompt():
    """
    A real DocumentStoreBase with its database calls stood in: get() records the filter it is asked with.

    Returns:
        The store, and the list of filters its get() received.
    """
    from ai.common.schema import Doc, DocMetadata
    from ai.common.store import DocumentStoreBase

    asked = []

    class _RecordingStore(DocumentStoreBase):
        """Only get() answers; every other database call is unused by a GET search."""

        def _doesCollectionExist(self):
            return True

        def _createCollection(self, vectorSize):
            return True

        def count_documents(self):
            return 0

        def searchKeyword(self, query, docFilter):
            return []

        def searchSemantic(self, query, docFilter):
            return []

        def get(self, docFilter, checkCollection=True):
            # Record a copy: the store goes on to edit the question's filter
            asked.append(docFilter.model_copy(deep=True))
            return [Doc(page_content='the policy', score=0.9, metadata=DocMetadata(objectId='p', chunkId=0))]

        def getPaths(self, parent=None, offset=0, limit=1000):
            return {}

        def addChunks(self, chunks, checkCollection=True):
            return None

        def remove(self, objectIds):
            return None

        def markDeleted(self, objectIds):
            return None

        def markActive(self, objectIds):
            return None

        def render(self, objectId, callback):
            return None

    return _RecordingStore('test', {}, {}), asked


def test_the_store_after_the_prompt_searches_with_the_sent_type_and_filter(prompt_node):
    """
    A prompt -> DocumentStoreBase.dispatchSearch pipeline: a GET question's filter reaches
    the store's get(), and the store's edit of the emitted question's filter
    (it adds the found object ids) does not reach the question that was sent.
    """
    from unittest.mock import MagicMock

    from ai.common.schema import DocFilter, Question, QuestionType

    node, captured = prompt_node(['Be brief.'])
    store, asked = _store_after_the_prompt()
    sent = Question(type=QuestionType.GET, filter=DocFilter(name='policy.pdf', limit=3))
    sent.addContext('the claim')

    node.open(None)
    _write(node, 'questions', sent)
    node.flush()
    (merged,) = captured.questions

    # The store node, with a listener on its questions lane so it edits the question
    store_node = MagicMock()
    store_node.instance.getListeners.return_value = ['questions']
    store.dispatchSearch(store_node, merged)

    assert asked == [DocFilter(name='policy.pdf', limit=3)], 'the store did not search with the sent type and filter'
    assert merged.filter.objectIds == ['p']
    assert sent.filter == DocFilter(name='policy.pdf', limit=3), 'the store changed the question that was sent'


# ---------------------------------------------------------------------------
# Nothing invented
# ---------------------------------------------------------------------------


def test_a_question_with_none_of_the_six_leaves_the_defaults(prompt_node):
    """A question holding none of the six emits the Question type's defaults for each."""
    from ai.common.schema import Question

    node, captured = prompt_node(['Be brief.'])

    node.open(None)
    _write(node, 'questions', _sent({}))
    node.flush()

    (merged,) = captured.questions
    defaults = Question()
    assert {field: getattr(merged, field) for field in FIELDS} == {field: getattr(defaults, field) for field in FIELDS}


# ---------------------------------------------------------------------------
# A turn-mode conversation meeting a request for JSON
# ---------------------------------------------------------------------------


def _json_request():
    """A question that asks for JSON and brings context, with no question text of its own."""
    from ai.common.schema import Question

    question = Question()
    question.addContext('The claim was filed on 3 May.')
    question.expectJson = True
    return question


def _turn():
    """A turn-mode question: its conversation is in messages."""
    from ai.common.schema import Question

    return Question(messages=[{'role': 'user', 'content': 'is the claim covered?'}])


@pytest.mark.parametrize('order', ['the turn first', 'the JSON request first'])
def test_a_turn_meeting_a_json_request_stays_a_valid_turn(prompt_node, order):
    """Either way round, the join emits the turn with the other input's context, and no expectJson: the two cannot be combined."""
    first, second = (_turn(), _json_request()) if order == 'the turn first' else (_json_request(), _turn())

    merged = _diamond(prompt_node, first, second)

    # The conversation and the context are both carried
    assert [m.content for m in merged.messages] == ['is the claim covered?']
    assert 'The claim was filed on 3 May.' in merged.context
    # A turn takes no expectJson, so the node after the prompt accepts the question
    assert merged.expectJson is False
    merged.checkTurn()


def test_a_json_request_with_no_turn_keeps_expect_json(prompt_node):
    """Without a turn-mode input the request for JSON is carried as sent."""
    node, captured = prompt_node(['Answer briefly.'])
    node.open(None)
    question = _json_request()
    question.addQuestion('is the claim covered?')
    _write(node, 'questions', question)
    node.flush()

    (merged,) = captured.questions
    assert merged.expectJson is True
