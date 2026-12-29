# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Native tool calling in the Wave planner (node setting ``native_tools``, issue 4464).

By default the planner asks the model to write its tool calls as JSON in its reply.
With ``native_tools`` on, it sends the tools in a turn-mode Question and reads the
calls from the model's turn, the way LLM nodes do since native tool calling landed.

The end-to-end tests run the real LLM node path: LLMBase.ask, ChatBase.chat_turn,
bind_tools and the LangChain codec in ai.common.llm_tools. Only the LangChain chat
model is a fake, replying from a script, so no network and no key is involved. The
host LLM channel passes errors on as the engine does: as a plain Exception that keeps
only the message.

The ``wave`` fixture in conftest.py loads the node's modules from source.
"""

from __future__ import annotations

import contextlib
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List

import json5
import pytest
from rocketlib.config import ConfigError

from ai.common.agent import AgentRunError
from ai.common.chat import ChatCall
from ai.common.schema import (
    Answer,
    AssistantMessage,
    QuestionHistory,
    ReasoningBlock,
    TextBlock,
    TextItem,
    ToolCallBlock,
)
from ai.common.util import ExplainedError

langchain_core = pytest.importorskip('langchain_core')
from langchain_core.language_models.chat_models import BaseChatModel  # noqa: E402
from langchain_core.messages import AIMessage, HumanMessage  # noqa: E402
from langchain_core.outputs import ChatGeneration, ChatResult  # noqa: E402

TOOLS = [
    {
        'name': 'db.query',
        'description': 'Run a SQL query.',
        'inputSchema': {'type': 'object', 'required': ['sql'], 'properties': {'sql': {'type': 'string'}}},
    },
    {'name': 'web.get', 'description': 'Fetch a URL.', 'inputSchema': {'type': 'object', 'properties': {'url': {}}}},
]


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class ScriptedChatModel(BaseChatModel):
    """A LangChain chat model that replies from a script and records what it was sent."""

    replies: List[Any] = []
    requests: List[Any] = []
    bound: List[Any] = []

    @property
    def _llm_type(self) -> str:
        return 'scripted'

    def bind_tools(self, tools, **kwargs):
        self.bound.append(tools)
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.requests.append(messages)
        return ChatResult(generations=[ChatGeneration(message=self.replies.pop(0))])


class JsonChat:
    """An LLM driver without native tool calling. It answers JSON questions from a script."""

    supports_tools = False

    def resolve_call(self, settings):
        return ChatCall(settings=settings, model='json-only-model', total_tokens=1, output_tokens=1, reasoning=False)

    def calling(self, call):
        return contextlib.nullcontext(call)

    def __init__(self, replies):
        self.replies = list(replies)

    def chat(self, question, on_chunk=None, on_finish=None, on_reasoning_chunk=None):
        assert question.expectJson and not question.isTurn(), 'only JSON questions reach this driver'
        answer = Answer(expectJson=True)
        answer.setAnswer(self.replies.pop(0))
        return answer


def _native_chat(replies):
    """A ChatBase driver with native tool calling, over a scripted LangChain model."""
    from ai.common.chat import ChatBase

    chat = ChatBase.__new__(ChatBase)
    chat.SUPPORTS_NATIVE_TOOLS = True
    chat._control_call = ChatCall(
        settings={}, model='native-model', total_tokens=16384, output_tokens=4096, reasoning=False
    )
    chat.usage_provider = 'scripted'
    chat.connection = None
    chat.resolve_call = lambda settings: chat._control_call
    chat._llm = ScriptedChatModel(replies=list(replies), requests=[], bound=[])
    return chat


class Host:
    """The host LLM channel: an engine invoke into an LLM node built on LLMBase."""

    def __init__(self, chat):
        from ai.common.llm_base import LLMBase

        node = type('Node', (LLMBase,), {'IGlobal': SimpleNamespace(_chat=chat), 'settings': {}})
        self.node = node.__new__(node)
        self.turns = self.texts = 0

    def invoke(self, param):
        if param.question.isTurn():
            self.turns += 1
        else:
            self.texts += 1
        try:
            return self.node.ask(param)
        except Exception as exc:
            # The engine re-raises a node's exception as a plain Exception with its text.
            raise Exception(f'Exception: {exc} at (call.hpp:83)') from None


class Memory:
    """The memory channel over a dict."""

    def __init__(self):
        self.data = {}

    def put(self, key, value):
        self.data[key] = value
        return {'ok': True}

    def get(self, key):
        return {'ok': True, 'value': self.data[key]} if key in self.data else {'ok': False, 'error': 'missing'}

    def list(self):
        return {'ok': True, 'keys': list(self.data)}

    def clear(self, key=None):
        self.data.pop(key, None)
        return {'ok': True}


def _settings(**config):
    """A call's settings for stored node config ``config``, through the real resolver (``IGlobalBase.config``)."""
    from rocketlib import IGlobalBase

    iglobal = IGlobalBase()
    iglobal.glb = SimpleNamespace(logicalType='rocketride.agent_rocketride', connConfig=config)
    return iglobal.config.overlay(None)


def _driver(wave):
    """The driver, built as its IGlobal does, with its tools faked."""
    from rocketlib import IGlobalBase

    iglobal = IGlobalBase()
    iglobal.glb = SimpleNamespace(logicalType='rocketride.agent_rocketride', connConfig={})
    driver = wave.rocketride_agent.RocketRideDriver(iglobal, process=iglobal.process)
    driver.sendSSE = lambda *a, **kw: None
    driver.tool_calls = []

    def call_tool(context, tool, args):
        driver.tool_calls.append((tool, args))
        return {'ok': True, 'rows': [{'tool': tool, 'n': len(driver.tool_calls)}]}

    driver.call_tool = call_tool
    return driver


def _context(wave, llm=None, tools=TOOLS, **config):
    return wave.rocketride_agent.AgentContext(
        invoker=SimpleNamespace(settings=_settings(**config)),
        llm=llm,
        tools=SimpleNamespace(list=tools),
        memory=Memory(),
        run_id='run-1',
        pipe_id=0,
        framework='wave',
        started_at='',
    )


def _question(wave, text='How many orders were placed today?'):
    q = wave.planner.Question()
    q.addQuestion(text)
    return q


def _turn(*blocks, stop='tool_use'):
    """An Answer holding one model turn."""
    return Answer(message=AssistantMessage(content=list(blocks)), stopReason=stop)


def _call(name, args, call_id='c1'):
    return ToolCallBlock(id=call_id, name=name, args=args)


# ---------------------------------------------------------------------------
# The setting
# ---------------------------------------------------------------------------


def test_native_tool_calling_is_off_unless_set(wave):
    """The node default and the services.json default keep the JSON path; a stored string is refused."""
    services = json5.loads((Path(wave.planner.__file__).parent / 'services.json').read_text())

    assert services['propertyDefinitions']['native_tools']['default'] is False
    assert 'native_tools' in services['properties']
    settings = wave.rocketride_agent.WaveSettings.of
    assert settings(_settings()).native_tools is False
    assert settings(_settings(native_tools=False)).native_tools is False
    assert settings(_settings(native_tools=True)).native_tools is True
    with pytest.raises(ConfigError, match='expects boolean'):
        _settings(native_tools='false')


# ---------------------------------------------------------------------------
# The planning Question
# ---------------------------------------------------------------------------


def _build(wave, native, **kw):
    q = _question(wave)
    q.history = [QuestionHistory(role='user', content='Use the orders table.')]
    waves = [{'wave_num': 0, 'calls': [], 'results': [{'tool': 'db.query', 'key': 'wave-0.r0', 'summary': 'rows: 3'}]}]
    return wave.planner._build_wave_question(
        context=_context(wave), question=q, waves=waves, scratch='orders table found', native=native, **kw
    )


def test_the_native_question_is_a_turn_that_carries_the_tools(wave):
    q = _build(wave, native=True)

    q.checkTurn()
    assert q.isTurn() and not q.expectJson and not q.questions and not q.history
    assert [t.name for t in q.tools] == ['db.query', 'web.get', 'memory.peek']
    assert q.tools[0].inputSchema == TOOLS[0]['inputSchema']
    assert q.tools[2].inputSchema['required'] == ['key']
    system = q.getSystemPrompt()
    # The tools are bound natively, not written into the prompt.
    assert 'Available Tools' not in [i.subtitle for i in q.instructions]
    assert 'Run a SQL query.' not in system and 'JMESPath expression to extract' not in system
    assert '"tool_calls"' not in system and '{"tool":' not in system, 'no call is shown as JSON'
    assert 'make no tool call and reply with the final answer' in system
    # Goals, history, scratch and the previous results reach the model in the one user message.
    last = ''.join(block.text for block in q.getTurnMessages()[-1].content)
    for text in ('How many orders were placed today?', 'Use the orders table.', 'orders table found', 'wave-0.r0'):
        assert text in last


def test_the_json_question_is_unchanged(wave):
    q = _build(wave, native=False)

    assert not q.isTurn() and q.expectJson and not q.tools
    prompt = q.getPrompt()
    assert 'Available Tools' in prompt and '"tool_calls"' in prompt
    assert 'Plan the next set of tool calls, or set done=true if the goal is already met.' in prompt


def test_the_native_question_keeps_the_check_rule(wave):
    system = _build(wave, native=True, verify_tool='workspace.compile').getSystemPrompt()

    assert 'call workspace.compile on its own' in system


# ---------------------------------------------------------------------------
# Reading the model's turn
# ---------------------------------------------------------------------------


def test_several_calls_in_one_turn_make_one_wave(wave):
    turn = _turn(
        TextBlock(text='Count orders and fetch the rate.'),
        _call('db.query', {'sql': 'select count(*) from orders'}, 'c1'),
        _call('web.get', {'url': 'https://example.com/rate'}, 'c2'),
    )

    plan, problems = wave.planner.normalize_turn(turn)

    assert plan['tool_calls'] == [
        {'tool': 'db.query', 'args': {'sql': 'select count(*) from orders'}},
        {'tool': 'web.get', 'args': {'url': 'https://example.com/rate'}},
    ]
    assert plan['thought'] == 'Count orders and fetch the rate.'
    assert not plan['done'] and problems == []


def test_notes_beside_the_calls_carry_scratch_and_remove(wave):
    notes = '```json\n{"thought": "Peek it.", "scratch": "key wave-0.r0", "remove": ["wave-0.r1"]}\n```'
    turn = _turn(TextBlock(text=notes), _call('memory.peek', {'key': 'wave-0.r0', 'path': 'rows[0]'}))

    plan, problems = wave.planner.normalize_turn(turn)

    assert (plan['thought'], plan['scratch'], plan['remove']) == ('Peek it.', 'key wave-0.r0', ['wave-0.r1'])
    assert plan['tool_calls'] == [{'tool': 'memory.peek', 'args': {'key': 'wave-0.r0', 'path': 'rows[0]'}}]
    assert problems == []


def test_a_call_with_malformed_arguments_is_dropped_and_named(wave):
    """The provider passes arguments it could not parse as the raw text: never guessed at."""
    turn = _turn(
        _call('db.query', '{"sql": "select', 'c1'),
        _call('web.get', '["not", "an", "object"]', 'c2'),
        _call('web.get', '{"url": "https://example.com"}', 'c3'),
    )

    plan, problems = wave.planner.normalize_turn(turn)

    assert plan['tool_calls'] == [{'tool': 'web.get', 'args': {'url': 'https://example.com'}}]
    assert problems == [
        'the call to db.query was dropped: its arguments were not valid JSON',
        'the call to web.get was dropped: its arguments were not an object',
    ]


def test_a_turn_whose_only_call_was_malformed_is_not_read_as_an_answer(wave):
    """Its text was written beside a call, so it is not a final answer for the user."""
    turn = _turn(TextBlock(text='Querying the orders table now.'), _call('db.query', 'select *'))

    plan, problems = wave.planner.normalize_turn(turn)

    assert not plan['done'] and not plan['tool_calls']
    assert problems == ['the call to db.query was dropped: its arguments were not valid JSON']


@pytest.mark.parametrize('args', ['', '   ', '\n'], ids=['empty', 'spaces', 'newline'])
def test_a_call_without_arguments_is_dropped_not_run_on_an_empty_object(wave, args):
    """A valid call carries an object; an absent one is a decoding failure, so no tool runs on a guess."""
    turn = _turn(_call('web.get', args, 'c1'), _call('web.get', {}, 'c2'))

    plan, problems = wave.planner.normalize_turn(turn)

    assert plan['tool_calls'] == [{'tool': 'web.get', 'args': {}}]
    assert problems == ['the call to web.get was dropped: it came without arguments']


def test_a_turn_whose_only_call_has_no_arguments_is_not_read_as_an_answer(wave):
    plan, problems = wave.planner.normalize_turn(_turn(_call('web.get', ''), TextBlock(text='Fetching it.')))

    assert not plan['done'] and not plan['tool_calls']
    assert problems == ['the call to web.get was dropped: it came without arguments']


@pytest.mark.parametrize(
    'text, answer',
    [
        ('Twelve orders were placed today.', 'Twelve orders were placed today.'),
        ('```json\n{"done": true, "answer": "Twelve.", "scratch": "n=12"}\n```', 'Twelve.'),
        ('{"orders": 12}', '{"orders": 12}'),
    ],
    ids=['text', 'reply-shape-json', 'json-the-user-asked-for'],
)
def test_a_turn_without_a_call_is_the_final_answer(wave, text, answer):
    plan, problems = wave.planner.normalize_turn(_turn(TextBlock(text=text), stop='end_turn'))

    assert plan['done'] and plan['answer'] == answer and plan['tool_calls'] == []
    assert problems == []


@pytest.mark.parametrize(
    'turn, problem',
    [
        (_turn(stop='end_turn'), 'it made no tool call and wrote no final answer'),
        (
            _turn(TextBlock(text='{"thought": "thinking"}'), stop='end_turn'),
            'it made no tool call and wrote no final answer',
        ),
        (
            _turn(TextBlock(text='The orders are'), stop='max_tokens'),
            'it was cut off at the output limit before it finished',
        ),
        (
            _turn(TextBlock(text="I can't help with that."), stop='refusal'),
            'the provider ended it with a refusal, so its text is not taken as the final answer',
        ),
    ],
    ids=['blank', 'notes-only', 'cut-off', 'refusal'],
)
def test_a_turn_with_no_call_and_no_usable_answer_is_reported(wave, turn, problem):
    plan, problems = wave.planner.normalize_turn(turn)

    assert not plan['done'] and not plan['tool_calls']
    assert problems == [problem]


def test_a_refused_turn_runs_none_of_its_calls(wave):
    """A refusal that arrives beside a valid call must not run the call: the turn was refused."""
    turn = _turn(_call('web.get', {'url': 'x'}), TextBlock(text="I can't do that."), stop='refusal')

    plan, problems = wave.planner.normalize_turn(turn)

    assert not plan['done'] and plan['tool_calls'] == []
    assert problems == [
        'the provider ended it with a refusal, so its text is not taken as the final answer'
        ' and its 1 tool call was not run'
    ]


def test_an_unusable_turn_is_asked_for_once_more(wave):
    """The retry is the JSON path's, with the native fix in the CRITICAL instruction."""
    replies = iter([_turn(stop='end_turn'), _turn(TextBlock(text='Twelve.'), stop='end_turn')])
    sent = []

    def call_llm_turn(context, q):
        sent.append(q.getSystemPrompt())
        return next(replies)

    agent = SimpleNamespace(call_llm_turn=call_llm_turn)
    result = wave.planner.plan(
        agent_base=agent, context=_context(wave), question=_question(wave), waves=[], native=True
    )

    assert result['done'] and result['answer'] == 'Twelve.'
    assert 'CRITICAL' not in sent[0]
    assert (
        'it made no tool call and wrote no final answer. Call at least one tool, or reply with the final answer'
        in sent[1]
    )


def test_a_cut_off_turn_runs_none_of_its_calls(wave):
    """A turn cut off at the output limit with one whole call and one lost call runs neither, and says so."""
    turn = _turn(
        TextBlock(text='Counting and fetching.'),
        _call('db.query', {'sql': 'select 1'}, 'c1'),
        _call('web.get', '{"url": "https://exa', 'c2'),
        stop='max_tokens',
    )

    plan, problems = wave.planner.normalize_turn(turn)

    assert not plan['done'] and not plan['tool_calls']
    assert problems == ['it was cut off at the output limit before it finished, so its 2 tool calls were not run']


def test_a_cut_off_turn_with_one_call_names_it_in_the_singular(wave):
    plan, problems = wave.planner.normalize_turn(_turn(_call('db.query', {'sql': 'select 1'}), stop='max_tokens'))

    assert not plan['tool_calls']
    assert problems == ['it was cut off at the output limit before it finished, so its 1 tool call was not run']


def test_a_cut_off_turn_is_asked_for_again_and_only_the_retrys_calls_run(wave):
    """The model is told the cut-off and that nothing ran, then plans again."""
    replies = iter(
        [
            _turn(
                _call('db.query', {'sql': 'select 1'}, 'c1'), _call('web.get', '{"url": "htt', 'c2'), stop='max_tokens'
            ),
            _turn(_call('db.query', {'sql': 'select 2'}, 'c3')),
        ]
    )
    sent = []

    def call_llm_turn(context, q):
        sent.append(q.getSystemPrompt())
        return next(replies)

    agent = SimpleNamespace(call_llm_turn=call_llm_turn)
    result = wave.planner.plan(
        agent_base=agent, context=_context(wave), question=_question(wave), waves=[], native=True
    )

    assert result['tool_calls'] == [{'tool': 'db.query', 'args': {'sql': 'select 2'}}]
    assert 'CRITICAL' not in sent[0]
    assert 'so its 2 tool calls were not run. Call at least one tool' in sent[1]


def test_the_debug_log_shows_the_shape_of_a_turn_and_never_its_content(wave, monkeypatch):
    """A turn can carry the model's reasoning, which may quote the task and tool results."""
    logged = []
    monkeypatch.setattr(wave.planner, 'debug', logged.append)
    turn = _turn(
        ReasoningBlock(text='SECRET-REASONING the customer table holds card numbers'),
        TextBlock(text='SECRET-TEXT working on it'),
        _call('db.query', {'sql': 'select SECRET-ARGS'}),
    )
    agent = SimpleNamespace(call_llm_turn=lambda context, q: turn)

    wave.planner.plan(agent_base=agent, context=_context(wave), question=_question(wave), waves=[], native=True)

    shown = '\n'.join(logged)
    assert 'result 1 calls, stop=tool_use' in shown
    assert 'SECRET-REASONING' not in shown and 'SECRET-TEXT' not in shown and 'SECRET-ARGS' not in shown


# ---------------------------------------------------------------------------
# End to end, through the real LLM node path
# ---------------------------------------------------------------------------


def test_a_native_run_calls_tools_feeds_results_back_and_answers(wave):
    """Two calls in one turn run as one wave; their results reach the next turn; a text turn ends the run."""
    chat = _native_chat(
        [
            AIMessage(
                content='',
                tool_calls=[
                    {'id': 'c1', 'name': 'db__query', 'args': {'sql': 'select count(*) from orders'}},
                    {'id': 'c2', 'name': 'web__get', 'args': {'url': 'https://example.com/rate'}},
                ],
                response_metadata={'stop_reason': 'tool_use'},
            ),
            AIMessage(content='Twelve orders were placed today.', response_metadata={'stop_reason': 'end_turn'}),
        ]
    )
    host = Host(chat)
    driver = _driver(wave)

    answer, trace = driver._run(context=_context(wave, host, native_tools=True), question=_question(wave))

    assert answer == 'Twelve orders were placed today.'
    assert trace['stop_reason'] == 'done' and 'native_fallback' not in trace
    assert (host.turns, host.texts) == (2, 0), 'never the JSON path'
    # The provider names were mapped back to the tools' own names before they ran.
    assert driver.tool_calls == [
        ('db.query', {'sql': 'select count(*) from orders'}),
        ('web.get', {'url': 'https://example.com/rate'}),
    ]
    # Every request bound the tools, memory.peek included, under provider-legal names.
    assert [spec['name'] for spec in chat._llm.bound[0]] == ['db__query', 'web__get', 'memory__peek']
    # The second request carries the first wave's results in its user message.
    second = [m for m in chat._llm.requests[1] if isinstance(m, HumanMessage)][-1]
    shown = ''.join(part['text'] for part in second.content)
    assert 'Previous tool results' in shown and 'wave-0.r0' in shown and 'wave-0.r1' in shown


def test_the_debug_log_never_names_a_tool_the_model_asked_for(wave, monkeypatch):
    """A model can put the caller's data in a tool name; the retry is told the name, the log is not."""
    logged = []
    monkeypatch.setattr(wave.planner, 'debug', logged.append)
    replies = iter([_turn(_call('SECRET-NAME was dropped', 'not json')), _turn(_call('SECRET-NAME', {}))])
    sent = []

    def call_llm_turn(context, q):
        sent.append(q.getSystemPrompt())
        return next(replies)

    agent = SimpleNamespace(call_llm_turn=call_llm_turn)

    wave.planner.plan(agent_base=agent, context=_context(wave), question=_question(wave), waves=[], native=True)

    shown = '\n'.join(logged)
    assert 'a call was dropped: its arguments were not valid JSON' in shown
    assert 'SECRET-NAME' not in shown
    assert 'the call to SECRET-NAME was dropped was dropped' in sent[1]


@pytest.mark.parametrize('new_notes', ['', 'newer'], ids=['json-writes-none', 'json-writes-its-own'])
def test_a_fallback_on_the_retry_keeps_the_first_replys_notes(wave, monkeypatch, new_notes):
    """The notes of an unusable native reply reach the JSON round, and outlive it unless it writes its own."""
    monkeypatch.setattr(wave.planner, 'warning', lambda message: None)
    turns = iter([_turn(TextBlock(text='{"scratch": "n=12"}'), stop='end_turn')])
    sent = []

    def call_llm_turn(context, q):
        turn = next(turns, None)
        if turn is None:
            raise Exception('model does not support native tool calling')
        return turn

    def call_llm_json(context, q):
        sent.append(q.getPrompt())
        return {'done': True, 'answer': 'Twelve.', 'scratch': new_notes}

    monkeypatch.setattr(wave.planner, 'is_tools_unsupported', lambda exc: True)
    agent = SimpleNamespace(call_llm_turn=call_llm_turn, call_llm_json=call_llm_json)

    result = wave.planner.plan(
        agent_base=agent,
        context=_context(wave),
        question=_question(wave),
        waves=[],
        current_scratch='older notes',
        native=True,
    )

    assert 'n=12' in sent[0] and 'older notes' not in sent[0]
    assert result['scratch'] == (new_notes or 'n=12')


def test_a_native_run_is_not_done_until_the_check_passes(wave):
    """verify_tool holds on the native path: an answer after an unchecked change is sent back."""

    def calls(name, call_id):
        return AIMessage(
            content='',
            tool_calls=[{'id': call_id, 'name': name, 'args': {}}],
            response_metadata={'stop_reason': 'tool_use'},
        )

    def says(text):
        return AIMessage(content=text, response_metadata={'stop_reason': 'end_turn'})

    chat = _native_chat([calls('db__query', 'c1'), says('Too soon.'), calls('web__get', 'c2'), says('Checked.')])
    host = Host(chat)
    driver = _driver(wave)
    context = _context(wave, host, native_tools=True, verify_tool='web.get')

    answer, trace = driver._run(context=context, question=_question(wave))

    assert answer == 'Checked.'
    assert trace['stop_reason'] == 'done' and (host.turns, host.texts) == (4, 0)
    assert [tool for tool, _ in driver.tool_calls] == ['db.query', 'web.get']
    # The third request tells the model why its first answer was not accepted.
    third = [m for m in chat._llm.requests[2] if isinstance(m, HumanMessage)][-1]
    assert 'Not finished: call web.get on its own' in ''.join(part['text'] for part in third.content)


def test_a_node_without_native_tools_falls_back_to_json_for_the_whole_run(wave, monkeypatch):
    """The refusal costs no tokens, is logged, is kept in the trace, and is not asked for again."""
    warnings = []
    monkeypatch.setattr(wave.planner, 'warning', warnings.append)
    host = Host(
        JsonChat(
            [
                {'thought': 'Count.', 'tool_calls': [{'tool': 'db.query', 'args': {'sql': 'select 1'}}]},
                {'done': True, 'answer': 'Twelve.'},
            ]
        )
    )
    driver = _driver(wave)

    answer, trace = driver._run(context=_context(wave, host, native_tools=True), question=_question(wave))

    assert answer == 'Twelve.'
    assert driver.tool_calls == [('db.query', {'sql': 'select 1'})]
    assert (host.turns, host.texts) == (1, 2), 'one refused turn, then JSON for every step'
    assert 'json-only-model does not support native tool calling' in trace['native_fallback']
    assert len(warnings) == 1 and 'using JSON tool calls' in warnings[0]


def test_a_text_answer_to_a_turn_falls_back_to_json(wave, monkeypatch):
    """A node that predates turn mode answers with text and no turn: that is no tool call, not an answer."""
    monkeypatch.setattr(wave.planner, 'warning', lambda message: None)
    calls = []

    def call_llm_turn(context, q):
        calls.append('turn')
        answer = Answer()
        answer.setAnswer('I would query the orders table.')
        return answer

    def call_llm_json(context, q):
        calls.append('json')
        return {'done': True, 'answer': 'Twelve.'}

    agent = SimpleNamespace(call_llm_turn=call_llm_turn, call_llm_json=call_llm_json)
    result = wave.planner.plan(
        agent_base=agent, context=_context(wave), question=_question(wave), waves=[], native=True
    )

    assert calls == ['turn', 'json']
    assert result['answer'] == 'Twelve.'
    assert result['native_fallback'] == 'the LLM node answered with text, not a model turn'


def test_a_provider_failure_on_the_native_path_is_not_hidden(wave):
    """Only a refusal of native tool calling falls back. A provider error fails the step as on the JSON path."""

    class Down(ScriptedChatModel):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            raise ValueError('invalid api key')

    chat = _native_chat([])
    chat._llm = Down(replies=[], requests=[], bound=[])
    chat.map_exception = lambda e: e
    host = Host(chat)
    driver = _driver(wave)

    with pytest.raises(AgentRunError) as failed:
        driver._run(context=_context(wave, host, native_tools=True), question=_question(wave))

    trace = failed.value.trace
    assert str(failed.value) == 'Planning the next step failed. The agent run failed.'
    assert trace['stop_reason'] == 'error' and 'native_fallback' not in trace
    assert 'invalid api key' in trace['error']
    assert (host.turns, host.texts) == (1, 0), 'no silent retry on the JSON path'


def test_a_failed_json_retry_keeps_the_fallback_reason_for_the_trace(wave, monkeypatch):
    """The refusal is logged and the run then fails: the error trace still says why it was on the JSON path."""
    monkeypatch.setattr(wave.planner, 'warning', lambda message: None)
    host = Host(JsonChat([]))  # the JSON question after the refusal has no reply to give
    driver = _driver(wave)

    with pytest.raises(AgentRunError) as failed:
        driver._run(context=_context(wave, host, native_tools=True), question=_question(wave))

    trace = failed.value.trace
    assert trace['stop_reason'] == 'error'
    assert 'json-only-model does not support native tool calling' in trace['native_fallback']
    assert (host.turns, host.texts) == (1, 1)


def test_an_explained_failure_keeps_its_sentence_on_the_native_path(wave):
    """The model node's own sentence crosses the invoke, so the run fails with it, as on the JSON path."""

    class Refused(ScriptedChatModel):
        def _generate(self, messages, stop=None, run_manager=None, **kwargs):
            raise ExplainedError('The provider refused the API key.')

    chat = _native_chat([])
    chat._llm = Refused(replies=[], requests=[], bound=[])
    chat.map_exception = lambda e: e
    host = Host(chat)
    driver = _driver(wave)

    with pytest.raises(AgentRunError) as failed:
        driver._run(context=_context(wave, host, native_tools=True), question=_question(wave))

    assert str(failed.value) == (
        'Planning the next step failed: The provider refused the API key. The agent run failed.'
    )
    assert (host.turns, host.texts) == (1, 0)


@pytest.mark.parametrize('where', ['question', 'history'])
def test_a_question_with_items_is_planned_with_json(wave, monkeypatch, where):
    """A turn takes no items, so a question that carries them goes the JSON way, and the trace says why."""
    warnings = []
    monkeypatch.setattr(wave.planner, 'warning', warnings.append)
    host = Host(JsonChat([{'done': True, 'answer': 'Twelve.'}]))
    driver = _driver(wave)
    question = _question(wave)
    if where == 'question':
        question.items = [TextItem(value='Count the orders in the attached file.')]
    else:
        question.addHistory(QuestionHistory(role='user', content=[TextItem(value='Earlier question.')]))

    answer, trace = driver._run(context=_context(wave, host, native_tools=True), question=question)

    assert answer == 'Twelve.'
    assert trace['native_fallback'] == 'the question carries items, which a turn-mode Question cannot'
    assert (host.turns, host.texts) == (0, 1)
    assert len(warnings) == 1


@pytest.mark.parametrize('fenced', [False, True])
def test_a_json_answer_with_memory_refs_is_read_as_its_value(wave, fenced):
    """The driver then fills the refs string by string, so a table cannot break the JSON."""
    items = [{'type': 'text', 'text': '{{memory.ref:wave-0.r0:markdown_table:rows}}'}]
    text = json5.dumps(items, quote_keys=True, trailing_commas=False)
    if fenced:
        text = f'```json\n{text}\n```'

    plan, problems = wave.planner.normalize_turn(_turn(TextBlock(text=text), stop='end_turn'))

    assert problems == []
    assert plan['done'] and plan['answer'] == items


@pytest.mark.parametrize('text', ['[{"type": "text", "text": "Twelve."}]', 'Rows: {{memory.ref:wave-0.r0}}'])
def test_any_other_final_answer_stays_as_written(wave, text):
    plan, _ = wave.planner.normalize_turn(_turn(TextBlock(text=text), stop='end_turn'))

    assert plan['answer'] == text


@pytest.mark.parametrize('expect_json', [False, True])
def test_the_native_prompt_asks_for_json_only_for_a_json_question(wave, expect_json):
    question = _question(wave)
    question.expectJson = expect_json

    q = wave.planner._build_wave_question(context=_context(wave), question=question, waves=[], native=True)

    assert ('This question asks for JSON' in q.getSystemPrompt()) is expect_json
    assert not q.expectJson
