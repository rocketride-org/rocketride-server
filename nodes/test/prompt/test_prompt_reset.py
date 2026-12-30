# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Standalone unit tests for the Prompt node's per-turn state.

Mirrors the direct-IInstance harness used by extract_facts/test_extract_facts.py
and guardrails/test_all.py: rocketlib and ai.common.* are stubbed, IInstance.py is
loaded from source via spec_from_file_location, and the engine collaborator
(self.instance) is a SimpleNamespace that records what reaches the next node on
each lane. No running server is required.

Every write goes through `_write`, which models the engine bridge: after a lane
handler returns, the engine also forwards the handler's input on the same lane,
unless the handler raised PreventDefault (__checkCallParent, infra/src/python/call.hpp).

WHY THESE EXIST. The node merges everything written to it and emits on close, but
it did not start over afterwards, and the instance outlives the turn in a resident
task. Context and instructions therefore accumulated across every turn the task
ever served - and since a chat is no part of a task's identity, across separate
conversations too. A request answered turns ago was still present, still phrased as
an instruction, and got carried out again.

Asserts:
  (a) a second turn carries only its own context,
  (b) instructions do not multiply turn over turn,
  (c) `open` starts a turn clean even without a preceding close,
  (d) a turn that received nothing emits nothing,
  (e) a turn that raised does not leak its context into the next one,
  (f) each collector consumes its input, so the next node gets only the merged
      question from `flush`, once, and never the raw input as well,
  (g) the engine log names the merged question's shape and a dropped turn's
      exception type, never the caller's words.
"""

from __future__ import annotations

import importlib.util
import os
import sys
import types

import pytest


_HERE = os.path.dirname(os.path.abspath(__file__))
_NODE_DIR = os.path.join(_HERE, '..', '..', 'src', 'nodes', 'prompt')


# ---------------------------------------------------------------------------
# Fake schema collaborator. Shape matches ai.common.schema.Question as the node
# uses it: addQuestion/addItem/addContext/addDocuments/addHistory/addInstruction/
# addExample/addGoal/getPrompt, over the list fields the real model declares,
# and its role, expectJson, filter, type and mediaReturn.
# ---------------------------------------------------------------------------


class FakeQuestion:
    def __init__(self, **kwargs):
        self.context = []
        self.questions = []
        self.items = []
        self.documents = []
        self.instructions = []
        self.history = []
        self.messages = []
        self.tools = []
        self.examples = []
        self.goals = []
        # The single-valued fields at the real model's defaults; the filter's is
        # None here, since the fake has no DocFilter and no test sets one
        self.role = ''
        self.expectJson = False
        self.filter = None
        self.type = 'question'
        self.mediaReturn = None

    def addExample(self, given, result):
        self.examples.append((given, result))

    def addGoal(self, goal):
        self.goals.append(goal)

    def addHistory(self, item):
        self.history.append(item)

    def addInstruction(self, title, instruction):
        self.instructions.append((title, instruction))

    def addContext(self, context):
        self.context.append(context)

    def addQuestion(self, question):
        self.questions.append(types.SimpleNamespace(text=question))

    def addItem(self, item):
        self.items.append(item)

    def addDocuments(self, documents):
        self.documents.append(documents)

    def getPrompt(self, has_previous_json_failed=False):
        return ' '.join(self.context)


# ---------------------------------------------------------------------------
# Loader — stub modules, then load IInstance.py from source.
# (Pattern: extract_facts/test_extract_facts.py:119-201.)
# ---------------------------------------------------------------------------


class PreventDefaultRaised(Exception):
    """Stand-in for the APERR(Ec.PreventDefault) the real preventDefault() raises."""


#: Error-level lines the node logged, newest last.
#:
#: The stub below appends here, and the node binds that function at import
#: (`from rocketlib import ... error`), so the list stays live after the stub
#: modules are restored. A test that cares clears it first.
LOGGED_ERRORS: list[str] = []


def _load_iinstance_class(question_cls=FakeQuestion):
    """Load the node's IInstance class from source with its imports stubbed, then restore sys.modules."""
    saved = {}
    stubs = {
        'rocketlib': types.ModuleType('rocketlib'),
        'ai': types.ModuleType('ai'),
        'ai.common': types.ModuleType('ai.common'),
        'ai.common.schema': types.ModuleType('ai.common.schema'),
        'ai.common.config': types.ModuleType('ai.common.config'),
    }

    class FakeIInstanceBase:
        IGlobal = None
        instance = None

        def __init__(self):
            pass

        @property
        def settings(self):
            # With no caller the real settings view IS the shared config (rocketlib/filters.py)
            return self.IGlobal.config

        def preventDefault(self):
            # Raises, like the real one (rocketlib/filters.py), rather than setting a flag.
            raise PreventDefaultRaised()

    class FakeIGlobalBase:
        glb = None

    class FakeEntry:
        pass

    stubs['rocketlib'].IInstanceBase = FakeIInstanceBase
    stubs['rocketlib'].IGlobalBase = FakeIGlobalBase
    stubs['rocketlib'].Entry = FakeEntry
    stubs['rocketlib'].debug = lambda *a, **kw: None
    stubs['rocketlib'].error = lambda message, *a, **kw: LOGGED_ERRORS.append(str(message))
    stubs['rocketlib'].OPEN_MODE = types.SimpleNamespace(CONFIG='config')
    stubs['ai.common.schema'].Question = question_cls

    for name, stub in stubs.items():
        saved[name] = sys.modules.get(name)
        sys.modules[name] = stub

    try:
        pkg_spec = importlib.util.spec_from_file_location(
            'prompt_node',
            os.path.join(_NODE_DIR, '__init__.py'),
            submodule_search_locations=[_NODE_DIR],
        )
        pkg_mod = importlib.util.module_from_spec(pkg_spec)
        sys.modules['prompt_node'] = pkg_mod

        iglobal_spec = importlib.util.spec_from_file_location(
            'prompt_node.IGlobal', os.path.join(_NODE_DIR, 'IGlobal.py')
        )
        iglobal_mod = importlib.util.module_from_spec(iglobal_spec)
        sys.modules['prompt_node.IGlobal'] = iglobal_mod
        iglobal_spec.loader.exec_module(iglobal_mod)

        iinst_spec = importlib.util.spec_from_file_location(
            'prompt_node.IInstance', os.path.join(_NODE_DIR, 'IInstance.py')
        )
        iinst_mod = importlib.util.module_from_spec(iinst_spec)
        sys.modules['prompt_node.IInstance'] = iinst_mod
        iinst_spec.loader.exec_module(iinst_mod)

        return iinst_mod.IInstance
    finally:
        for name in stubs:
            if saved[name] is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = saved[name]
        for mod_name in list(sys.modules.keys()):
            if mod_name == 'prompt_node' or mod_name.startswith('prompt_node.'):
                sys.modules.pop(mod_name, None)


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------

_INSTRUCTIONS = ['CHANNEL: LIVE CHAT.', 'Answer the person in front of you.']


@pytest.fixture
def build():
    """Returns a factory for one IInstance wired to a captured engine.

    The engine constructs a node's IInstance per binding (plan 4.1 rule 2), so a
    turn starts on a freshly constructed instance; `_turn` does the same to the
    one object the tests hold, keeping its wiring.
    """

    def _build(instructions=None, question_cls=FakeQuestion):
        """Build one IInstance with these instructions, wired to a fake engine that records each lane."""
        IInstance = _load_iinstance_class(question_cls)

        inst = IInstance()
        # The resolved config the instance reads through IGlobal.config
        inst.IGlobal = types.SimpleNamespace(
            config=types.SimpleNamespace(instructions=_INSTRUCTIONS if instructions is None else instructions)
        )

        # What reaches the next node, per lane: the node's own writes and the
        # engine's default forwards land in the same place, as they do downstream.
        captured = types.SimpleNamespace(questions=[], documents=[], text=[], table=[])
        captured.writeQuestions = captured.questions.append
        inst.instance = captured
        return inst, captured

    return _build


_HANDLERS = {
    'questions': 'writeQuestions',
    'documents': 'writeDocuments',
    'text': 'writeText',
    'table': 'writeTable',
}


def _write(inst, lane, payload):
    """Write one input on a lane the way the engine bridge does.

    The bridge calls the handler, then forwards the original input on the same
    lane unless the handler raised PreventDefault. Any other exception propagates.
    """
    try:
        getattr(inst, _HANDLERS[lane])(payload)
    except PreventDefaultRaised:
        return
    getattr(inst.instance, lane).append(payload)


def _question(*texts):
    """A question carrying the given question texts, as a chat turn writes it."""
    question = FakeQuestion()
    for text in texts:
        question.addQuestion(text)
    return question


def _turn(inst, *texts):
    """One turn: a fresh instance (as the engine builds one per binding), open, write each text on the text lane, flush."""
    inst.__init__()
    inst.open(None)
    for text in texts:
        _write(inst, 'text', text)
    inst.flush()


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


def test_a_second_turn_carries_only_its_own_context(build):
    """
    Two turns, each on a freshly constructed instance (what the engine does per
    binding). The second must not see the first: the text of a business card read
    three turns ago is not part of what the person is asking now, and a spoken
    request that was already carried out must not be handed to the agent again as
    though it were still waiting.
    """
    inst, captured = build()

    _turn(inst, 'the first card')
    _turn(inst, 'the second card')

    assert len(captured.questions) == 2
    assert captured.questions[0].context == ['the first card']
    assert captured.questions[1].context == ['the second card'], (
        'the second turn inherited the first turn - context accumulates across turns'
    )


def test_instructions_do_not_multiply_turn_over_turn(build):
    """
    `flush` adds the configured instructions every time it runs; a fresh
    question per turn means the system prompt appears once per turn, never
    accumulating across them.
    """
    inst, captured = build()

    for n in range(4):
        _turn(inst, f'turn {n}')

    for n, question in enumerate(captured.questions):
        assert len(question.instructions) == len(_INSTRUCTIONS), (
            f'turn {n} carries {len(question.instructions)} instructions, expected {len(_INSTRUCTIONS)}'
        )


def test_open_starts_a_turn_clean(build):
    """
    A turn that was abandoned before `flush` donates nothing to the next one:
    the next turn is a new instance, so nothing of the abandoned one is there.
    """
    inst, captured = build()

    inst.open(None)
    _write(inst, 'text', 'abandoned mid-turn')
    # No flush() - the turn goes nowhere.

    _turn(inst, 'the real question')

    assert len(captured.questions) == 1
    assert captured.questions[0].context == ['the real question']


def test_two_objects_on_one_binding_do_not_share_a_question(build):
    """A binding may open several objects before it is returned; each open starts its own question."""
    inst, captured = build()

    inst.open(None)
    _write(inst, 'text', 'first object')
    inst.flush()
    inst.open(None)
    _write(inst, 'text', 'second object')
    inst.flush()

    assert len(captured.questions) == 2
    assert captured.questions[1].context == ['second object']
    assert len(captured.questions[1].instructions) == len(_INSTRUCTIONS)


def test_a_turn_mode_question_keeps_its_conversation_and_tools(build):
    """
    A turn-mode question has no `questions`; its conversation is `messages`. Dropping it
    sent the LLM node a question with nothing in it. The merged question keeps the
    conversation and tools, the instructions become its system prompt, and text written
    to the node joins the last user message.
    """
    from ai.common.schema import Question

    inst, captured = build(question_cls=Question)
    turn = Question(tools=[{'name': 'search'}], messages=[{'role': 'user', 'content': 'Find the doc.'}])

    inst.open(None)
    _write(inst, 'questions', turn)
    _write(inst, 'text', 'The page is /home.')
    inst.flush()

    (merged,) = captured.questions
    merged.checkTurn()
    assert (merged.messages, merged.tools) == (turn.messages, turn.tools)
    assert _INSTRUCTIONS[0] in merged.getSystemPrompt()
    assert 'The page is /home.' in merged.getTurnMessages()[-1].content[-1].text


def test_a_turn_that_received_nothing_emits_nothing(build):
    """
    A pipe holds one prompt node per intake lane and a turn reaches one of them.
    The idle ones used to emit anyway - a question of pure instructions, which an
    agent downstream answers, so a single turn drew two answers and the empty
    lane's output was filed as what the person had asked.
    """
    inst, captured = build()

    inst.open(None)
    inst.flush()

    assert captured.questions == [], 'a node that heard nothing still asked a question'


def test_an_emitted_turn_is_still_recorded_as_output(build):
    """The has_output flag tracks a turn that really did emit."""
    inst, captured = build()

    inst.open(None)
    assert inst.has_output is False
    _write(inst, 'text', 'something')
    inst.flush()

    assert len(captured.questions) == 1
    # The cleanup on the way out resets the question, not the turn's result.
    assert inst.has_output is True


def test_a_silent_turn_after_an_emitted_one_is_not_recorded_as_output(build):
    """`has_output` answers for the latest flush, not for any flush so far."""
    inst, captured = build()

    _turn(inst, 'something')
    assert inst.has_output is True

    _turn(inst)  # a turn that received nothing

    assert inst.has_output is False
    assert len(captured.questions) == 1


def test_the_documents_lane_also_counts_as_input(build):
    """
    Silence is about receiving nothing, not about receiving no *text*. A turn that
    arrived as a document is a turn.
    """
    inst, captured = build()

    inst.open(None)
    _write(inst, 'documents', ['a document'])
    inst.flush()

    assert len(captured.questions) == 1
    assert captured.questions[0].documents == [['a document']]
    assert inst.has_output is True


def test_the_questions_lane_also_counts_as_input(build):
    """The third lane `_received_input` reads, and the one a chat turn arrives on."""
    inst, captured = build()

    inst.open(None)
    _write(inst, 'questions', _question('what is on the card?'))
    inst.flush()

    assert len(captured.questions) == 1
    assert [q.text for q in captured.questions[0].questions] == ['what is on the card?']
    assert inst.has_output is True


def test_a_failed_turn_does_not_leak_into_the_next(build):
    """
    If `flush` raises on its way out, the turn emits nothing and is not recorded
    as output; the next turn, on its own instance, is unaffected.
    """
    inst, captured = build()

    inst.IGlobal = types.SimpleNamespace(config=None)  # config.instructions raises
    LOGGED_ERRORS.clear()

    inst.open(None)
    _write(inst, 'text', 'the turn that failed')
    inst.flush()

    assert captured.questions == []
    # Not recorded as output — a turn that emitted nothing did not emit.
    assert inst.has_output is False
    # And not silent: a dropped turn looks from the outside like the pipeline
    # ignoring the person, so it leaves an error-level line naming the cause.
    assert len(LOGGED_ERRORS) == 1
    assert 'AttributeError' in LOGGED_ERRORS[0]

    inst.IGlobal = types.SimpleNamespace(config=types.SimpleNamespace(instructions=_INSTRUCTIONS))
    _turn(inst, 'the turn after')

    assert len(captured.questions) == 1
    assert captured.questions[0].context == ['the turn after']


# ---------------------------------------------------------------------------
# What the next node receives
# ---------------------------------------------------------------------------


def test_each_chat_turn_reaches_the_next_node_once_with_its_instructions(build):
    """
    THE DUPLICATE ANSWER.

    A chat turn arrives on the questions lane. `writeQuestions` collected it and
    returned normally, so the engine also forwarded the bare question: the LLM
    answered it once without the instructions, then again when `flush` sent
    the merged question. Only the merged question may reach the next node.
    """
    inst, captured = build()

    for n, text in enumerate(['Good morning. What time does the library open?', 'And on Sundays?']):
        inst.__init__()  # each turn is its own instance, as the engine builds it
        inst.open(None)
        _write(inst, 'questions', _question(text))
        assert len(captured.questions) == n, 'the bare question reached the next node before the flush'

        inst.flush()

        assert len(captured.questions) == n + 1, f'turn {n} reached the next node more than once'
        merged = captured.questions[n]
        assert [q.text for q in merged.questions] == [text]
        assert [instruction for _, instruction in merged.instructions] == _INSTRUCTIONS


@pytest.mark.parametrize(
    'lane, payload',
    [
        ('questions', lambda: _question('a question')),
        ('documents', lambda: ['a document']),
        ('text', lambda: 'some text'),
        ('table', lambda: '| a | table |'),
    ],
    ids=['questions', 'documents', 'text', 'table'],
)
def test_each_collector_consumes_its_input(build, lane, payload):
    """
    Each lane the node collects from is consumed, not passed through: the node
    declares no output for documents, text or table, and its questions output
    carries only the merged question.
    """
    inst, captured = build()

    inst.open(None)
    _write(inst, lane, payload())
    inst.flush()

    assert (captured.documents, captured.text, captured.table) == ([], [], []), (
        f'the raw {lane} input was passed through'
    )
    assert len(captured.questions) == 1, f'{len(captured.questions)} questions reached the next node, expected 1'
    assert len(captured.questions[0].instructions) == len(_INSTRUCTIONS)


def test_a_mixed_turn_emits_one_question_holding_everything(build):
    """Several writes on several lanes in one turn still make one question, sent once."""
    inst, captured = build()

    inst.open(None)
    _write(inst, 'questions', _question('first question', 'second question'))
    _write(inst, 'questions', _question('third question'))
    _write(inst, 'text', 'some context')
    _write(inst, 'table', '| a | table |')
    _write(inst, 'documents', ['a document'])
    inst.flush()

    assert (captured.documents, captured.text, captured.table) == ([], [], [])
    assert len(captured.questions) == 1
    merged = captured.questions[0]
    assert [q.text for q in merged.questions] == ['first question', 'second question', 'third question']
    assert merged.context == ['some context', '| a | table |']
    assert merged.documents == [['a document']]


def test_the_merged_question_keeps_the_conversation_history(build):
    """
    Chat clients send the last turns as the question's history. The raw question
    no longer goes downstream, so the merged one carries that history, once, even
    when several questions arrive in one turn with the same history.
    """
    inst, captured = build()
    history = [
        types.SimpleNamespace(role='user', content='Good morning. What time does the library open?'),
        types.SimpleNamespace(role='assistant', content='It opens at nine.'),
    ]

    inst.open(None)
    for text in ('And on Sundays?', 'Is it open late on Fridays?'):
        question = _question(text)
        question.history = list(history)
        _write(inst, 'questions', question)
    inst.flush()

    assert len(captured.questions) == 1
    assert captured.questions[0].history == history


# ---------------------------------------------------------------------------
# flush may run more than once per object
# ---------------------------------------------------------------------------


def test_two_flushes_in_a_row_ask_once(build):
    """The second of two flushes in a row hears nothing new and asks nothing: no duplicate answer downstream."""
    inst, captured = build()

    # The first flush asks the merged question; the second has nothing and is silent
    inst.open(None)
    _write(inst, 'text', 'the card')
    inst.flush()
    inst.flush()
    assert len(captured.questions) == 1
    assert inst.has_output is False


def test_input_after_a_flush_is_a_question_of_its_own(build):
    """A third flush asks only what arrived after the earlier ones, with the instructions once."""
    inst, captured = build()

    # Two flushes, then more input on the same object
    inst.open(None)
    _write(inst, 'text', 'the first card')
    inst.flush()
    inst.flush()
    _write(inst, 'text', 'the second card')
    inst.flush()

    # The later question carries only its own context, and the emitted one was not changed under it
    assert [question.context for question in captured.questions] == [['the first card'], ['the second card']]
    assert [len(question.instructions) for question in captured.questions] == [len(_INSTRUCTIONS)] * 2


def test_a_failed_flush_drops_its_input(build):
    """A flush that fails on its way out drops what it held: the next flush does not ask it again."""
    inst, captured = build()
    inst.IGlobal = types.SimpleNamespace(config=None)  # config.instructions raises
    LOGGED_ERRORS.clear()

    # The first flush fails and is logged; the second has nothing left to ask
    inst.open(None)
    _write(inst, 'text', 'the turn that failed')
    inst.flush()
    inst.IGlobal = types.SimpleNamespace(config=types.SimpleNamespace(instructions=_INSTRUCTIONS))
    inst.flush()
    assert captured.questions == []
    assert len(LOGGED_ERRORS) == 1


# ---------------------------------------------------------------------------
# The engine log
# ---------------------------------------------------------------------------

#: Words that must never reach the engine log: a caller's question and text.
_CALLER_QUESTION = 'Transfer 500 EUR from the account of Jane Roe'
_CALLER_TEXT = 'Account holder Jane Roe, IBAN DE89 3704 0044 0532 0130 00'


def _caller_words_in(lines):
    """The lines that carry any of the caller's recognisable words."""
    return [line for line in lines if 'Jane Roe' in line or 'DE89' in line or '500 EUR' in line]


def test_the_debug_log_names_the_prompts_shape_never_its_words(build, monkeypatch):
    """
    The merged prompt reaches the next node whole; the debug log gets its counts
    and length only. The prompt is the caller's question, conversation, documents
    and text, and none of it belongs in the engine log, even at the debug level.
    """
    from ai.common.schema import Question

    inst, captured = build(question_cls=Question)
    logged: list[str] = []
    # The node bound `debug` at import, so the patch goes on the module it runs in
    monkeypatch.setitem(type(inst).flush.__globals__, 'debug', lambda message, *a, **kw: logged.append(str(message)))
    asked = Question()
    asked.addQuestion(_CALLER_QUESTION)

    inst.open(None)
    _write(inst, 'questions', asked)
    _write(inst, 'text', _CALLER_TEXT)
    inst.flush()

    (merged,) = captured.questions
    prompt = merged.getPrompt()
    assert _CALLER_QUESTION in prompt and _CALLER_TEXT in prompt
    assert logged, 'the node logged nothing at all'
    assert _caller_words_in(logged) == []
    assert any(f'prompt {len(prompt)} chars' in line for line in logged)
    assert any(f'{len(_INSTRUCTIONS)} instructions, 1 questions, 1 context' in line for line in logged)


def test_a_dropped_turn_names_the_exception_type_never_the_callers_words(build):
    """
    A failure on the way out is logged at error level by its type alone: the
    exception's text can quote the caller (here, the next node's failure carries
    the question it was handed), and that text never goes to the engine log.
    """
    inst, captured = build()

    def refuse(question):
        """The next node failing with the caller's words in its message."""
        raise ValueError(f'cannot answer: {" ".join(question.context)}')

    captured.writeQuestions = refuse
    LOGGED_ERRORS.clear()

    _turn(inst, _CALLER_TEXT)

    assert LOGGED_ERRORS == ['prompt node dropped a turn: ValueError']
    assert _caller_words_in(LOGGED_ERRORS) == []
