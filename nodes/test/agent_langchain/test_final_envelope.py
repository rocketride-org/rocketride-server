# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A LangChain agent run ends in the model's answer or in an error, never in a sentence about giving up (#3367).

The adapter asks for every final answer as ``{"type":"final","content":"..."}`` and used to decode it
with no repair. An unescaped quote, a literal line break or an answer with no envelope failed all
three attempts, and the run then returned "The language model produced unparseable output after 3
attempts" as a normal answer, with no ``stop_reason``. The prompt is unchanged; what changed is how
a reply is read, retried and, when nothing can be delivered, failed.

Each case runs the real ``LangChainDriver`` through ``AgentBase.run_agent`` and the real
``langchain.agents.create_agent``. Only the host LLM is scripted, so what is checked is what a caller
gets: the answer payload, its ``stop_reason`` and the text written to the answers lane. The parser
and the retry loop have their own tests in ``test_reply_parser.py``.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Tuple

import pytest

from .._real_langchain import LANGCHAIN_SYMBOLS, load_adapter, real_langchain_or_skip

QUESTION = 'Extract the company name and revenue from this filing. Answer with JSON only.'
ANSWER_JSON = '{"company": "Acme", "revenue": 1200}'
GAVE_UP = 'unparseable output after 3 attempts'
PARALLEL_CALLS = '{"type":"tool_calls","calls":[{"name":"crm.get_deal","args":{"deal_id":1}},{"name":"crm.get_deal","args":{"deal_id":2}}]}'
GET_DEAL = {
    'name': 'crm.get_deal',
    'description': 'Get a single deal by id.',
    'inputSchema': {'type': 'object', 'required': ['deal_id'], 'properties': {'deal_id': {'type': 'integer'}}},
}

# The replies from the table in #3367, each sent on every attempt: (reply, model calls, answer delivered).
QUOTED_ANSWER_JSON = json.dumps({'company': 'Acme', 'quote': 'Its CEO called it a "record" year.'})
ANSWERED = {
    'A_json_answer_not_escaped_with_a_quoted_word_in_a_value': (
        '{"type":"final","content":"' + QUOTED_ANSWER_JSON + '"}',
        1,
        QUOTED_ANSWER_JSON,
    ),
    'final_with_a_fenced_tool_example': (
        '{"type":"final","content":"Here is how to call it."}\n```json\n'
        '{"type":"tool_call","name":"crm.get_deal","args":{"deal_id":1}}\n```',
        1,
        'Here is how to call it.',
    ),
    'recovery_preserves_an_unpaired_unicode_escape': (
        '{"type":"final","content":"bad \\ud800 "x""}',
        1,
        'bad \\ud800 "x"',
    ),
}

# Replies with no answer to deliver: (reply, what the error says about it).
FAILED = {
    'parallel_form_the_node_does_not_offer': (PARALLEL_CALLS, 'not one of the allowed shapes'),
    'marker_with_no_answer': ('FINAL>>>', 'ended at FINAL>>> with no answer after it'),
    'claim_after_a_tool_call_whose_type_lost_its_colon': (
        '{"type" "tool_call", "name": "crm.get_deal", "args": {"deal_id": 42}}\nFINAL>>> Deal 42 is won.',
        'named a tool and its arguments with no "type"',
    ),
    'claim_after_a_tool_call_behind_a_code_block_that_never_closes': (
        '```c\nint main()\n{\n    return 0;\n```\n'
        '{"type":"tool_call","name":"crm.get_deal","args":{"deal_id":42}}\nFINAL>>> Deal 42 is won.',
        'not valid JSON',
    ),
    'final_with_unquoted_keys_after_the_marker': ('FINAL>>> {type: "final", content: "Answer"}', 'not valid JSON'),
    'cut_off_envelope_with_a_marker_line_in_it': (
        '{"type":"final","content":"Example:\nFINAL>>> partial',
        'not valid JSON',
    ),
    'final_with_a_number_that_is_not_finite': (
        '{"type":"final","content":{"value":1e400}}',
        'not one of the allowed shapes',
    ),
    'final_then_a_broken_final_then_a_tool_call': (
        '{"type":"final","content":"Deal 42 is won."}\n{"type":"final","content":"a "b" c"}\n'
        '{"type":"tool_call","name":"crm.get_deal","args":{"deal_id":42}}',
        'combined a final answer with a pending tool call',
    ),
}


class _Tools:
    """The host tools channel: the catalog, and a record of what was invoked."""

    def __init__(self, descriptors: Tuple[Dict[str, Any], ...]) -> None:
        self.list = list(descriptors)
        self.invocations: List[Tuple[str, Dict[str, Any]]] = []

    def invoke(self, tool_name: str, args: Dict[str, Any]) -> Any:
        self.invocations.append((tool_name, args))
        return {'deal_id': args.get('deal_id'), 'stage': 'won'}


class _Host:
    def __init__(self, descriptors: Tuple[Dict[str, Any], ...]) -> None:
        self.llm = object()
        self.tools = _Tools(descriptors)
        self.memory = None


class _Inner:
    """Stands in for ``iInstance.instance``: the answers lane and the status stream."""

    def __init__(self) -> None:
        self.pipeId = 7
        self.written: List[Any] = []
        self.sse: List[Tuple[Any, Dict[str, Any]]] = []

    def writeAnswers(self, answer: Any) -> None:
        self.written.append(answer)

    def sendSSE(self, type: Any, **kwargs: Any) -> None:
        self.sse.append((type, kwargs))


class _IInstance:
    """A node instance whose host is already built, so ``run_agent`` does no tool discovery."""

    def __init__(self, descriptors: Tuple[Dict[str, Any], ...]) -> None:
        self._agent_host = _Host(descriptors)
        self.instance = _Inner()
        # The call's settings, which run_agent reads (require_tool_call): none here
        self.settings: Dict[str, Any] = {}


class _Run:
    """One finished agent run: what the caller got, and what the model was sent."""

    def __init__(self, payload: Dict[str, Any], prompts: List[str], instance: _IInstance) -> None:
        self.payload = payload
        self.prompts = prompts
        self.answers = list(instance.instance.written)
        self.written = [answer.getText() for answer in instance.instance.written]
        self.sse = instance.instance.sse
        self.invocations = instance._agent_host.tools.invocations

    @property
    def content(self) -> str:
        return self.payload['content']

    @property
    def stop_reason(self) -> Any:
        return self.payload['meta'].get('stop_reason')


def _assert_failed_answer(result: _Run) -> None:
    """The one Answer written is a failure: `error` naming why, no items and no stop reason."""
    assert len(result.answers) == 1
    answer = result.answers[0]
    assert answer.error is not None and answer.error.code == 'provider_error'
    assert 'No valid tool call or final answer after 3 attempts.' in answer.error.message
    assert answer.items() == []
    assert answer.stopReason is None


@pytest.fixture(scope='module')
def real_langchain():
    restore = real_langchain_or_skip()
    yield
    restore()


@pytest.fixture(scope='module')
def adapter(real_langchain):
    pytest.importorskip('langchain.agents', reason='langchain is not installed')
    module = load_adapter('agent_langchain/langchain.py', '_agent_langchain_final_envelope', LANGCHAIN_SYMBOLS)
    if not hasattr(module.LangChainDriver, 'run_agent'):
        pytest.skip('the engine ai package is not importable')
    return module


@pytest.fixture
def run(adapter):
    """Run the agent on QUESTION against a model that sends `replies` in order (the last one repeats)."""
    from ai.common.schema import Question

    def run_agent(*replies: str, tools: Tuple[Dict[str, Any], ...] = ()) -> _Run:
        prompts: List[str] = []

        def call_llm(context: Any, prompt: str, **kwargs: Any) -> str:
            prompts.append(prompt)
            return replies[min(len(prompts) - 1, len(replies) - 1)]

        # Built without __init__, which needs an engine IGlobal and its config.
        driver = adapter.LangChainDriver.__new__(adapter.LangChainDriver)
        driver._instructions = []
        driver._agent_description = ''
        driver._require_tool_call = False
        driver.call_llm = call_llm

        question = Question()
        question.addQuestion(QUESTION)
        instance = _IInstance(tools)
        return _Run(driver.run_agent(instance, question), prompts, instance)

    return run_agent


@pytest.mark.parametrize('case', ANSWERED)
def test_the_answer_reaches_the_caller_as_written(run, case):
    reply, calls, answer = ANSWERED[case]

    result = run(reply)

    assert result.content == answer
    assert result.written == [answer]
    assert result.stop_reason is None
    assert len(result.prompts) == calls
    assert not any('stop_reason' in data for _type, data in result.sse)


@pytest.mark.parametrize('case', FAILED)
def test_a_run_with_no_answer_ends_as_an_error(run, case):
    reply, said = FAILED[case]

    result = run(reply, tools=(GET_DEAL,))

    assert result.stop_reason == 'error'
    # Our own sentence, not wrapped: it is what the caller's error says (ExplainedError)
    assert result.content.startswith('No valid tool call or final answer after 3 attempts.')
    assert said in result.content
    assert GAVE_UP not in result.content
    # A parent agent reads this text as a tool result: it carries no instructions written for the model.
    assert 'Your last output' not in result.content
    assert 'Send ' not in result.content
    # Nor does it quote the reply: this text is logged and returned to the caller.
    assert 'It broke here' not in result.content
    # The caller's Answer is a failure: `error` set and no content
    _assert_failed_answer(result)
    assert result.payload['stack'][0]['kind'] == 'RocketRide.agent.error.v1'
    # The last event is the stop status. The run's id may ride on it (#3360) and is not this test's subject.
    kind, status = result.sse[-1]
    assert kind == 'thinking'
    assert {key: value for key, value in status.items() if key != 'run_id'} == {
        'message': 'The run failed.',
        'stop_reason': 'error',
    }
    assert len(result.prompts) == 3
    assert result.invocations == []


@pytest.mark.parametrize(
    ('raw', 'calls', 'answer'),
    [
        (
            'const f = () => {"name": "x", "args": [1]}',
            3,
            'const f = () => {"name": "x", "args": [1]}',
        ),
    ],
)
def test_code_examples_and_valid_json_surrogates_reach_the_answer_lane(run, raw, calls, answer):
    result = run(raw, tools=(GET_DEAL,))
    assert result.stop_reason is None
    assert result.content == answer
    assert result.written == [answer]
    assert result.content.encode('utf-8').decode('utf-8') == answer
    assert len(result.prompts) == calls
    assert result.invocations == []


@pytest.mark.parametrize(
    'expression',
    [
        'Action: invoke(crm, {call})',
    ],
)
@pytest.mark.parametrize('claim', ['FINAL>>> Found.', '{"type":"final","content":"Found."}'])
def test_code_shaped_pending_work_with_a_claim_fails_without_running_a_tool(run, expression, claim):
    raw = expression.format(call='{"name":"crm.get_deal","args":{"deal_id":42}}') + '\n' + claim
    result = run(raw, tools=(GET_DEAL,))
    assert result.stop_reason == 'error'
    assert 'No valid tool call or final answer after 3 attempts.' in result.content
    _assert_failed_answer(result)
    assert len(result.prompts) == 3
    assert result.invocations == []


def test_a_bare_json_answer_is_delivered_once_the_model_follows_the_hint(run):
    """Case D with a model that reads the retry hint: one extra call, then the JSON as the answer."""
    result = run(ANSWER_JSON, 'FINAL>>>' + ANSWER_JSON)

    assert result.content == ANSWER_JSON
    assert result.stop_reason is None
    assert len(result.prompts) == 2
    hint = result.prompts[1][len(result.prompts[0]) :]
    assert hint.startswith('\n\nsystem: Your last output parsed as JSON, but was not one of the allowed shapes.')
    assert 'write FINAL>>> followed by the JSON' in hint


def test_a_run_that_fails_after_a_tool_call_still_reports_the_call(run):
    """The tool ran once. The turn after it never gives an answer, so the run fails, and the work done is on record."""
    result = run(
        '{"type":"tool_call","name":"crm.get_deal","args":{"deal_id":42}}',
        ANSWER_JSON,
        tools=(GET_DEAL,),
    )

    assert result.invocations == [('crm.get_deal', {'deal_id': 42})]
    assert result.stop_reason == 'error'
    assert 'not one of the allowed shapes' in result.content
    assert result.payload['meta']['tool_calls'] == 1
    assert len(result.prompts) == 4


def test_a_tool_call_runs_and_its_result_reaches_the_next_turn(run):
    """The tool-call half of the protocol is unchanged: JSON in, the tool runs, the answer follows."""
    result = run(
        '{"type":"tool_call","name":"crm.get_deal","args":{"deal_id":42}}',
        'FINAL>>>Deal 42 is "won".',
        tools=(GET_DEAL,),
    )

    assert result.invocations == [('crm.get_deal', {'deal_id': 42})]
    assert result.content == 'Deal 42 is "won".'
    assert result.stop_reason is None
    assert result.payload['meta']['tool_calls'] == 1
    assert len(result.prompts) == 2
    assert '"stage": "won"' in result.prompts[1]


@pytest.mark.parametrize('prefix', ['Example: {"x":1}\n'])
def test_a_tool_call_after_a_preamble_object_runs_once(run, prefix):
    result = run(
        prefix + '{"type":"tool_call","name":"crm.get_deal","args":{"deal_id":42}}',
        'FINAL>>> Deal 42 is won.',
        tools=(GET_DEAL,),
    )
    assert result.invocations == [('crm.get_deal', {'deal_id': 42})]
    assert result.content == 'Deal 42 is won.'
    assert result.stop_reason is None
    assert len(result.prompts) == 2
