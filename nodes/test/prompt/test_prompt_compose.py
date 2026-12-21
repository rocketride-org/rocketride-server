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

"""Standalone unit tests for prompt nodes that feed prompt nodes.

A prompt node's output is a question; a prompt node downstream of it receives
that question on its questions lane. What the upstream prompt attached (its
context, documents and instructions) must reach the downstream one, or a chain
loses it and a join of two branches has nothing to emit.

The harness is the one test_prompt_reset.py builds: IInstance.py loaded from
source with rocketlib stubbed, the engine collaborator a SimpleNamespace that
records what reaches the next node. These tests hand the node the real
ai.common.schema.Question, so the merge runs against the type's own fields and
equality. No running server is required, and no model is called.

Asserts:
  (a) a diamond (two prompt branches into a join) emits one question holding
      the shared text once, both branches' instructions and the join's own,
  (b) a chain keeps what the upstream prompt attached, upstream first,
  (c) a question with real questions and context keeps both,
  (d) an instruction or document two inputs share is held once,
  (e) nothing one object carried reaches the next,
  (f) an upstream question holding nothing is still nothing,
  (g) the shipped diamond example, wired as its .pipe declares, hands the model
      stand-in a prompt with both branches and the input.
"""

from __future__ import annotations

import json
import os
import types

import pytest

from .test_prompt_reset import _load_iinstance_class, _write


_HERE = os.path.dirname(os.path.abspath(__file__))
_DIAMOND_PIPE = os.path.join(_HERE, '..', '..', '..', 'examples', 'tool-pipe-diamond.pipe')


def _real_question_cls():
    """The real Question type, imported at test time so the loader's stubs are already restored."""
    from ai.common.schema import Question

    return Question


def _instruction_texts(question):
    """The instruction texts of a question, in order."""
    return [instruction.instructions for instruction in question.instructions]


def build_prompt_node(instructions):
    """
    Build one prompt node over the real Question type, wired to a captured engine.

    A plain function, so test modules elsewhere (a node that feeds a prompt) build
    the same node without importing this module's fixture.

    Args:
        instructions: The node's configured instructions.

    Returns:
        The IInstance and the record of what it sends downstream, per lane.
    """
    inst = _load_iinstance_class(_real_question_cls())()
    # The resolved config the instance reads through IGlobal.config
    inst.IGlobal = types.SimpleNamespace(config=types.SimpleNamespace(instructions=instructions))

    # What reaches the next node, per lane, as test_prompt_reset.py records it
    captured = types.SimpleNamespace(questions=[], documents=[], text=[], table=[])
    captured.writeQuestions = captured.questions.append
    inst.instance = captured
    return inst, captured


@pytest.fixture
def prompt_node():
    """Returns a factory for one prompt node over the real Question type, wired to a captured engine."""
    return build_prompt_node


def _feed(upstream_captured, downstream):
    """Route what an upstream node emits on its questions lane into a downstream node, as the engine would."""
    upstream_captured.writeQuestions = lambda question: _write(downstream, 'questions', question)


# ---------------------------------------------------------------------------
# The diamond and the chain
# ---------------------------------------------------------------------------


def test_a_diamond_join_holds_both_branches_and_the_shared_text_once(prompt_node):
    """
    Two prompt branches receive the same text and differ in their instructions;
    both feed one join. The join emits a single question that holds the text
    once, both branches' instructions in arrival order, then its own.
    """
    branch_a, captured_a = prompt_node(['Branch A saw the input.'])
    branch_b, captured_b = prompt_node(['Branch B saw the input.'])
    join, captured_join = prompt_node(['Combine both branches.'])
    _feed(captured_a, join)
    _feed(captured_b, join)

    # The source writes the same text to both branches; the branches flush before the join
    for node in (branch_a, branch_b, join):
        node.open(None)
    _write(branch_a, 'text', 'the input')
    _write(branch_b, 'text', 'the input')
    branch_a.flush()
    branch_b.flush()
    join.flush()

    assert len(captured_join.questions) == 1, 'the join emitted nothing: what the branches sent was not input'
    (merged,) = captured_join.questions
    assert merged.context == ['the input']
    assert _instruction_texts(merged) == [
        'Branch A saw the input.',
        'Branch B saw the input.',
        'Combine both branches.',
    ]
    assert merged.questions == []


def test_a_chain_keeps_what_the_upstream_prompt_attached(prompt_node):
    """
    A chain prompt -> prompt with a chat question: the downstream prompt emits the
    question with the upstream context, documents and instructions first, then
    its own instruction.
    """
    from ai.common.schema import Doc, Question

    upstream, captured_up = prompt_node(['Use the card.'])
    downstream, captured_down = prompt_node(['Answer in one line.'])
    _feed(captured_up, downstream)
    asked = Question()
    asked.addQuestion('who is on the card?')

    # One turn through both nodes, upstream flushed first
    upstream.open(None)
    downstream.open(None)
    _write(upstream, 'questions', asked)
    _write(upstream, 'text', 'Jane Roe, engineer')
    _write(upstream, 'documents', [Doc(page_content='the scanned card')])
    upstream.flush()
    downstream.flush()

    (merged,) = captured_down.questions
    assert [q.text for q in merged.questions] == ['who is on the card?']
    assert merged.context == ['Jane Roe, engineer'], 'the upstream context was dropped'
    assert [doc.page_content for doc in merged.documents] == ['the scanned card']
    assert _instruction_texts(merged) == ['Use the card.', 'Answer in one line.']


def test_a_question_with_questions_and_context_keeps_both(prompt_node):
    """A question that carries real questions and context arrives whole: neither part is dropped."""
    Question = _real_question_cls()
    node, captured = prompt_node(['Be brief.'])
    incoming = Question()
    incoming.addQuestion('what is the total?')
    incoming.addContext('the invoice lists 3 items')
    incoming.addInstruction('Format', 'Answer with a number.')

    node.open(None)
    _write(node, 'questions', incoming)
    node.flush()

    (merged,) = captured.questions
    assert [q.text for q in merged.questions] == ['what is the total?']
    assert merged.context == ['the invoice lists 3 items']
    assert [(i.subtitle, i.instructions) for i in merged.instructions] == [
        ('Format', 'Answer with a number.'),
        ('User Instruction', 'Be brief.'),
    ]


# ---------------------------------------------------------------------------
# No duplicates
# ---------------------------------------------------------------------------


def test_what_two_inputs_share_is_held_once(prompt_node):
    """
    Two questions carrying the same context, document and instruction, and a
    join whose own instruction equals theirs: each is held once, in the place
    it first arrived.
    """
    from ai.common.schema import Doc, Question

    shared_doc = Doc(page_content='the policy')

    def branch(extra):
        """One upstream question: the shared items plus one context of its own."""
        question = Question()
        question.addQuestion('is this covered?')
        question.addContext('the claim')
        question.addContext(extra)
        question.addDocuments(shared_doc.model_copy())
        question.addInstruction('User Instruction', 'Cite the clause.')
        return question

    node, captured = prompt_node(['Cite the clause.'])

    node.open(None)
    _write(node, 'questions', branch('seen by A'))
    _write(node, 'questions', branch('seen by B'))
    node.flush()

    (merged,) = captured.questions
    assert merged.context == ['the claim', 'seen by A', 'seen by B']
    assert [doc.page_content for doc in merged.documents] == ['the policy']
    assert _instruction_texts(merged) == ['Cite the clause.']


# ---------------------------------------------------------------------------
# Per-object reset and silence
# ---------------------------------------------------------------------------


def test_nothing_one_object_carried_reaches_the_next(prompt_node):
    """
    Two objects on one binding, each bringing an upstream question with its own
    context and instruction: the second question holds only the second's.
    """
    Question = _real_question_cls()
    node, captured = prompt_node(['Be brief.'])

    def upstream(label):
        """An upstream question for one object, labelled so its parts are recognisable."""
        question = Question()
        question.addQuestion(f'{label} question')
        question.addContext(f'{label} context')
        question.addInstruction('Upstream', f'{label} instruction')
        return question

    # Each object opens, receives its upstream question and flushes
    for label in ('first', 'second'):
        node.open(None)
        _write(node, 'questions', upstream(label))
        node.flush()

    assert len(captured.questions) == 2
    second = captured.questions[1]
    assert second.context == ['second context']
    assert _instruction_texts(second) == ['second instruction', 'Be brief.']
    # And the first, already handed on, was not changed under its receiver
    assert captured.questions[0].context == ['first context']


def test_an_upstream_question_holding_nothing_is_still_nothing(prompt_node):
    """A question with no questions, context, documents, instructions or messages is no input: the node stays silent."""
    Question = _real_question_cls()
    node, captured = prompt_node(['Be brief.'])

    node.open(None)
    _write(node, 'questions', Question())
    node.flush()

    assert captured.questions == []
    assert node.has_output is False


def test_text_only_input_is_unchanged(prompt_node):
    """Text alone still makes one question of that text and the node's own instructions, with no questions."""
    node, captured = prompt_node(['Be brief.'])

    node.open(None)
    _write(node, 'text', 'the card')
    node.flush()

    (merged,) = captured.questions
    assert (merged.context, merged.questions, merged.documents) == (['the card'], [], [])
    assert [(i.subtitle, i.instructions) for i in merged.instructions] == [('User Instruction', 'Be brief.')]


# ---------------------------------------------------------------------------
# The shipped diamond example
# ---------------------------------------------------------------------------


def _load_pipe(path):
    """The components of a .pipe file, by id."""
    with open(path, encoding='utf-8') as handle:
        return {component['id']: component for component in json.load(handle)['components']}


def test_the_shipped_diamond_example_hands_the_model_both_branches(prompt_node):
    """
    examples/tool-pipe-diamond.pipe, its prompt nodes wired as the file declares.

    The tool_pipe writes the agent's text to every node listening to it; the
    prompts flush in dependency order (as tool_pipe flushes its sub-pipeline);
    the model is a stand-in that records the question it is handed. The engine's
    own routing and flush order are not exercised here.
    """
    components = _load_pipe(_DIAMOND_PIPE)
    prompts = {cid: c for cid, c in components.items() if c['provider'] == 'rocketride.prompt'}
    tool_id = next(cid for cid, c in components.items() if c['provider'] == 'rocketride.tool_pipe')
    model_id = next(
        cid
        for cid, c in components.items()
        if c['provider'].startswith('rocketride.llm_') and any(link['from'] in prompts for link in c.get('input', []))
    )

    # One node per prompt component, configured with the file's instructions
    nodes = {cid: prompt_node(c['config']['instructions']) for cid, c in prompts.items()}
    handed_to_model = []

    # Wire each prompt's questions output to every component that reads it
    for cid, (_, captured) in nodes.items():
        listeners = [
            other
            for other, c in components.items()
            if any(link['from'] == cid and link['lane'] == 'questions' for link in c.get('input', []))
        ]

        def emit(question, listeners=listeners):
            """Deliver one emitted question to each listener: a prompt node, or the model stand-in."""
            for listener in listeners:
                if listener == model_id:
                    handed_to_model.append(question)
                else:
                    _write(nodes[listener][0], 'questions', question)

        captured.writeQuestions = emit

    # Open every prompt, then the tool writes the agent's text to the prompts reading its text lane
    for node, _ in nodes.values():
        node.open(None)
    for cid, c in prompts.items():
        if any(link['from'] == tool_id and link['lane'] == 'text' for link in c.get('input', [])):
            _write(nodes[cid][0], 'text', 'What is 2+2?')

    # Flush in dependency order: a prompt flushes after every prompt it reads from
    flushed = set()
    while len(flushed) < len(nodes):
        ready = [
            cid
            for cid in nodes
            if cid not in flushed
            and all(link['from'] in flushed or link['from'] not in nodes for link in prompts[cid].get('input', []))
        ]
        assert ready, 'the example wires its prompts in a cycle'
        for cid in ready:
            nodes[cid][0].flush()
            flushed.add(cid)

    assert len(handed_to_model) == 1, 'the model was handed nothing: the join heard its branches as no input'
    prompt = handed_to_model[0].getPrompt()
    assert prompt.count('What is 2+2?') == 1
    assert 'Branch A of the diamond saw the input.' in prompt
    assert 'Branch B of the diamond saw the input.' in prompt
    assert 'Combine both branch contributions.' in prompt
