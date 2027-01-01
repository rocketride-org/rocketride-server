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

"""Standalone unit tests for a prompt node carrying the question it receives whole.

A prompt node carries forward everything a question on its questions lane holds:
its questions, its conversation (history, or messages and tools), and its
context, documents and instructions, whoever put them there. Its own configured
instructions follow those it received.

A question a client sends enters through the data connection's questions lane,
so these tests write the client's JSON through the real DataConn._write_sync and
hand what the engine would receive to the prompt node (through stand-ins for the
nodes between them), over the real Question type. No running server is required,
and no model is called.

Asserts:
  (a) a question sent into the pipeline leaves the prompt with all its parts,
      unchanged in content and order, followed by the node's own instructions,
  (b) the rendered prompt puts the received instructions before the node's own,
      then the conversation, context, documents and the question,
  (c) a turn-mode question keeps its messages, tools, context and instructions,
  (d) an item a question holds twice is held twice; only an item already held
      from an earlier input is held once,
  (e) chat -> search -> prompt carries the documents the search put on the
      question, with the sent context and instructions,
  (f) a diamond fed by a sent question holds its parts once, then both
      branches' instructions and the join's own,
  (g) a question's items, and a history entry whose content is items, are
      carried whole and in order; a question holding only items is input.
"""

from __future__ import annotations

import json
import types

import pytest

from .test_prompt_compose import _instruction_texts, build_prompt_node
from .test_prompt_reset import _write


@pytest.fixture
def prompt_node():
    """Returns a factory for one prompt node over the real Question type, wired to a captured engine."""
    return build_prompt_node


#: A question with every part a client can attach, as the SDKs' chat() sends it.
SENT_QUESTION = {
    'questions': [{'text': 'what is the refund policy?'}],
    'history': [{'role': 'user', 'content': 'an earlier turn'}, {'role': 'assistant', 'content': 'an earlier answer'}],
    'instructions': [
        {'subtitle': 'Tone', 'instructions': 'Answer politely.'},
        {'subtitle': 'Length', 'instructions': 'Use two sentences at most.'},
    ],
    'context': ['the customer bought on 1 March', 'the customer is in the EU'],
    'documents': [{'page_content': 'the refund policy, page 1'}, {'page_content': 'the refund policy, page 2'}],
}

#: The sent instruction texts, in the order sent.
SENT_INSTRUCTIONS = ['Answer politely.', 'Use two sentences at most.']


def _enter(question_json, deliver):
    """
    Write a client's question JSON on the data connection's questions lane.

    The real DataConn._write_sync parses it, as a client request is parsed; the
    question the engine would receive is handed to ``deliver``.

    Args:
        question_json: The client's question, as a JSON-serialisable dict.
        deliver: Called with the question the pipeline receives.
    """
    from ai.modules.data.data_conn import DataConn, DataConnPipe

    # A connection with its constructor bypassed: _write_sync reads only these
    conn = DataConn.__new__(DataConn)
    conn.debug_message = lambda *args, **kwargs: None
    conn._reset_pipe_activity = lambda conn_pipe: None

    # The connection's own pipe record, whose engine pipe hands the parsed
    # question to the next node; no caller, since these questions carry no
    # inline media to store in a caller's .tmp
    conn_pipe = DataConnPipe(
        pipe=types.SimpleNamespace(writeQuestions=deliver),
        lane='questions',
        mime_type='application/rocketride-question',
    )
    conn._write_sync(conn_pipe, json.dumps(question_json).encode('utf-8'))


def _into(node):
    """The delivery that writes a question on a prompt node's questions lane."""
    return lambda question: _write(node, 'questions', question)


def _assert_sent_parts_carried(merged, own_instructions):
    """
    The merged question holds every part of SENT_QUESTION, as sent, then the node's own instructions.

    Args:
        merged: The question the prompt node emitted.
        own_instructions: The instruction texts expected after the sent ones.
    """
    # The question and the conversation, as sent
    assert [q.text for q in merged.questions] == ['what is the refund policy?']
    assert [(h.role, h.content) for h in merged.history] == [
        ('user', 'an earlier turn'),
        ('assistant', 'an earlier answer'),
    ]

    # The sent instructions first, titles kept, then the node's own
    assert [(i.subtitle, i.instructions) for i in merged.instructions[: len(SENT_INSTRUCTIONS)]] == [
        ('Tone', 'Answer politely.'),
        ('Length', 'Use two sentences at most.'),
    ]
    assert _instruction_texts(merged) == SENT_INSTRUCTIONS + own_instructions


# ---------------------------------------------------------------------------
# A sent question, whole
# ---------------------------------------------------------------------------


def test_a_sent_question_leaves_the_prompt_whole_followed_by_the_nodes_instructions(prompt_node):
    """A chat -> prompt pipeline: every part of the sent question is carried, in order, then the node's instruction."""
    node, captured = prompt_node(['Answer from the policy only.'])

    node.open(None)
    _enter(SENT_QUESTION, _into(node))
    node.flush()

    (merged,) = captured.questions
    _assert_sent_parts_carried(merged, ['Answer from the policy only.'])
    assert merged.context == ['the customer bought on 1 March', 'the customer is in the EU']
    assert [doc.page_content for doc in merged.documents] == ['the refund policy, page 1', 'the refund policy, page 2']


def test_the_prompt_renders_the_sent_instructions_before_the_nodes_own(prompt_node):
    """The rendered prompt: sent instructions, the node's own, then history, context, documents and the question."""
    node, captured = prompt_node(['Answer from the policy only.'])

    node.open(None)
    _enter(SENT_QUESTION, _into(node))
    node.flush()

    # Each part's position in the rendered prompt, in the order the model reads them
    prompt = captured.questions[0].getPrompt()
    positions = [
        prompt.find(text)
        for text in (
            'Answer politely.',
            'Use two sentences at most.',
            'Answer from the policy only.',
            'an earlier turn',
            'the customer bought on 1 March',
            'the customer is in the EU',
            'the refund policy, page 1',
            'the refund policy, page 2',
            'what is the refund policy?',
        )
    ]
    assert -1 not in positions, 'a part of the sent question is missing from the prompt'
    assert positions == sorted(positions)


def test_a_turn_mode_question_keeps_its_conversation_tools_and_attachments(prompt_node):
    """A turn-mode question: messages and tools carried, sent instructions in the system prompt before the node's own."""
    node, captured = prompt_node(['Answer from the policy only.'])
    sent = {
        'messages': [{'role': 'user', 'content': 'what is the refund policy?'}],
        'tools': [{'name': 'lookup', 'description': 'Look up an order.'}],
        'instructions': [{'subtitle': 'Tone', 'instructions': 'Answer politely.'}],
        'context': ['the customer bought on 1 March'],
        'documents': [{'page_content': 'the refund policy, page 1'}],
    }

    node.open(None)
    _enter(sent, _into(node))
    node.flush()

    (merged,) = captured.questions
    assert [m.content for m in merged.messages] == ['what is the refund policy?']
    assert [t.name for t in merged.tools] == ['lookup']
    assert _instruction_texts(merged) == ['Answer politely.', 'Answer from the policy only.']

    # The system prompt holds the instructions; the material rides the last user message
    system = merged.getSystemPrompt()
    assert system.find('Answer politely.') < system.find('Answer from the policy only.')
    material = merged.getTurnMessages()[-1].content[-1].text
    assert 'the customer bought on 1 March' in material and 'the refund policy, page 1' in material


def test_an_item_a_question_holds_twice_is_held_twice(prompt_node):
    """
    A question holding the same context and document twice keeps both: the
    node holds once only what an EARLIER input already gave it.
    """
    from ai.common.schema import Doc, Question

    node, captured = prompt_node(['Be brief.'])
    built = Question()
    built.addQuestion('compare the two quotes')
    built.addContext(['quote: 100 EUR', 'quote: 100 EUR'])
    built.addDocuments([Doc(page_content='the quote'), Doc(page_content='the quote')])

    node.open(None)
    _write(node, 'questions', built)
    _write(node, 'text', 'quote: 100 EUR')
    node.flush()

    (merged,) = captured.questions
    assert merged.context == ['quote: 100 EUR', 'quote: 100 EUR', 'quote: 100 EUR'], (
        'the question was changed: what it holds twice is its own'
    )
    assert [doc.page_content for doc in merged.documents] == ['the quote', 'the quote']


#: A question whose own content and conversation are items, as the SDKs' chat() sends it.
SENT_ITEMS_QUESTION = {
    'questions': [{'text': 'what is in the chart?'}],
    'items': [
        {'type': 'text', 'value': 'Here is the chart.'},
        {'type': 'image', 'value': {'mimeType': 'image/png', 'path': '.tmp/run-1/chart.png'}},
        {'type': 'text', 'value': 'And the legend.'},
    ],
    'history': [
        {'role': 'user', 'content': 'draw the sales'},
        {
            'role': 'assistant',
            'content': [
                {'type': 'text', 'value': 'Drawn: '},
                {'type': 'image', 'value': {'mimeType': 'image/png', 'path': '.tmp/run-0/sales.png'}},
            ],
        },
    ],
}


def test_a_question_with_items_leaves_the_prompt_with_its_items_and_item_history(prompt_node):
    """The question's items and a history entry whose content is items are carried whole, in order."""
    node, captured = prompt_node(['Answer from the chart only.'])

    node.open(None)
    _enter(SENT_ITEMS_QUESTION, _into(node))
    node.flush()

    (merged,) = captured.questions
    assert [(item.type, item.value if item.type == 'text' else item.value.path) for item in merged.items] == [
        ('text', 'Here is the chart.'),
        ('image', '.tmp/run-1/chart.png'),
        ('text', 'And the legend.'),
    ]
    assert merged.history[0].content == 'draw the sales'
    assert [item.type for item in merged.history[1].content] == ['text', 'image']
    assert merged.history[1].content[1].value.path == '.tmp/run-0/sales.png'


def test_a_question_holding_only_items_is_input(prompt_node):
    """A question whose only content is items (an image) is something asked: the prompt emits it."""
    from ai.common.schema import ImageItem, MediaValue, Question

    node, captured = prompt_node(['Describe it.'])
    built = Question()
    built.addItem(ImageItem(value=MediaValue(mimeType='image/png', path='photos/cat.png')))

    node.open(None)
    _write(node, 'questions', built)
    node.flush()

    (merged,) = captured.questions
    assert [item.value.path for item in merged.items] == ['photos/cat.png']


# ---------------------------------------------------------------------------
# Nodes between the client and the prompt
# ---------------------------------------------------------------------------


def test_chat_search_prompt_carries_what_the_search_put_on_the_question(prompt_node):
    """
    A search replaces the question's documents with what it found, as the
    document store does: the prompt carries the found documents and the sent
    context and instructions.
    """
    from ai.common.schema import Doc

    node, captured = prompt_node(['Answer from the policy only.'])

    def search(question):
        """Replace the received question's documents with what was found, then forward it."""
        question.documents = [Doc(page_content='refunds within 30 days')]
        _write(node, 'questions', question)

    node.open(None)
    _enter(SENT_QUESTION, search)
    node.flush()

    (merged,) = captured.questions
    _assert_sent_parts_carried(merged, ['Answer from the policy only.'])
    assert merged.context == ['the customer bought on 1 March', 'the customer is in the EU']
    assert [doc.page_content for doc in merged.documents] == ['refunds within 30 days']


def test_a_diamond_fed_by_a_sent_question_holds_its_parts_once(prompt_node):
    """A chat -> two prompt branches -> join pipeline: the sent parts once, then A's, B's and the join's instructions."""
    branch_a, captured_a = prompt_node(['Branch A.'])
    branch_b, captured_b = prompt_node(['Branch B.'])
    join, captured_join = prompt_node(['Combine.'])
    captured_a.writeQuestions = _into(join)
    captured_b.writeQuestions = _into(join)

    # The source writes the sent question to both branches; the branches flush before the join
    for node in (branch_a, branch_b, join):
        node.open(None)
    _enter(
        SENT_QUESTION,
        lambda question: (_write(branch_a, 'questions', question), _write(branch_b, 'questions', question)),
    )
    branch_a.flush()
    branch_b.flush()
    join.flush()

    (merged,) = captured_join.questions
    assert _instruction_texts(merged) == SENT_INSTRUCTIONS + ['Branch A.', 'Branch B.', 'Combine.']
    assert merged.context == ['the customer bought on 1 March', 'the customer is in the EU']
    assert [doc.page_content for doc in merged.documents] == ['the refund policy, page 1', 'the refund policy, page 2']
