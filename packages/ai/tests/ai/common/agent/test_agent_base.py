# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Unit tests for the ``require_tool_call`` fabrication guard on ``AgentBase``.

Covers the framework-agnostic pieces added to catch a planning model that
*narrates* a tool chain in prose instead of actually calling the tools:

* ``AgentBase.call_tool`` records each invocation on ``context.invoked_tools``.
* ``AgentBase.run_agent`` fails a run with a ``RocketRide.agent.guard.v1`` answer
  when ``require_tool_call`` is on and no tool was invoked, and passes it through
  otherwise (guard off, or at least one tool invoked).
* Sub-agent drivers can share the parent's tally by threading ``invoked_tools``
  into a child ``AgentContext`` (the crewai-manager / deepagent contract).

The driver is a tiny in-test ``AgentBase`` subclass built via ``__new__`` so the
tests never touch the engine ``iGlobal`` / ``Config`` plumbing; the host channels
and IInstance are lightweight fakes.

Run with::

    pytest packages/ai/tests/ai/common/agent/test_agent_base.py -v
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Tuple

import pytest

import ai.common.agent.agent as agent_module
from ai.common.agent import AgentBase, AgentContext
from ai.common.llm_adapter import report_llm_tokens
from ai.common.schema import Question
from ai.common.utils import parse_bool


# ---------------------------------------------------------------------------
# Test doubles
# ---------------------------------------------------------------------------


class _FakeTools:
    """Host Tools channel stub — records invocations, returns a canned result."""

    def __init__(self) -> None:
        self.invocations: List[Tuple[str, Dict[str, Any]]] = []

    def invoke(self, tool_name: str, args: Dict[str, Any]) -> Any:
        self.invocations.append((tool_name, args))
        return {'ok': True, 'echo': args}


class _FakeHost:
    """Stands in for the cached ``iInstance._agent_host``."""

    def __init__(self) -> None:
        self.llm = object()
        self.tools = _FakeTools()
        self.memory = None


class _FakeInner:
    """Stands in for ``iInstance.instance``."""

    def __init__(self) -> None:
        self.pipeId = 42
        self.written: List[Any] = []
        self.sse: List[Tuple[Any, Dict[str, Any]]] = []

    def writeAnswers(self, answer: Any) -> None:
        self.written.append(answer)

    def sendSSE(self, type: Any, **kwargs: Any) -> None:
        self.sse.append((type, kwargs))


class _FakeIInstance:
    """Minimal IInstance: pre-set ``_agent_host`` so run_agent skips host build.

    ``settings`` is this call's: the guard and the instructions are per-call
    parameters the driver reads from the invoking instance.
    """

    def __init__(self, *, require_tool_call: bool = False, instructions: Tuple[str, ...] = ()) -> None:
        self._agent_host = _FakeHost()
        self.instance = _FakeInner()
        self.settings = {'require_tool_call': require_tool_call, 'instructions': list(instructions)}


class _FakeQuestion:
    expectJson = False  # as on every Question: a text answer unless the caller asks for JSON

    def addInstruction(self, *args: Any, **kwargs: Any) -> None:
        pass


RunImpl = Callable[[AgentBase, AgentContext, Any], Tuple[str, Any]]


def _make_driver(run_impl: RunImpl) -> AgentBase:
    """Build an AgentBase subclass instance without running __init__ (which needs
    an engine iGlobal). The driver keeps no config: the call's settings are the
    invoking instance's.
    """

    class _StubDriver(AgentBase):
        FRAMEWORK = 'stub'

        def _run(self, *, context: AgentContext, question: Any) -> Tuple[str, Any]:
            return run_impl(self, context, question)

    return _StubDriver.__new__(_StubDriver)


def _context(host: _FakeHost) -> AgentContext:
    return AgentContext(
        invoker=None,
        llm=host.llm,
        tools=host.tools,
        memory=host.memory,
        run_id='run-1',
        pipe_id=1,
        framework='stub',
        started_at='t0',
    )


# ---------------------------------------------------------------------------
# call_tool counting
# ---------------------------------------------------------------------------


def test_call_tool_records_invocation_and_forwards():
    host = _FakeHost()
    ctx = _context(host)
    driver = _make_driver(lambda d, c, q: ('', None))

    out = driver.call_tool(ctx, 'weather.get', {'city': 'NYC'})

    assert ctx.invoked_tools == ['weather.get']
    assert host.tools.invocations == [('weather.get', {'city': 'NYC'})]
    assert out == {'ok': True, 'echo': {'city': 'NYC'}}


def test_call_tool_counts_even_when_tool_raises():
    # A tool that errors is still a genuine grounding attempt, not fabrication.
    class _Boom(_FakeTools):
        def invoke(self, tool_name, args):
            super().invoke(tool_name, args)
            raise RuntimeError('tool blew up')

    host = _FakeHost()
    host.tools = _Boom()
    ctx = _context(host)
    driver = _make_driver(lambda d, c, q: ('', None))

    with pytest.raises(RuntimeError):
        driver.call_tool(ctx, 'weather.get', {})

    assert ctx.invoked_tools == ['weather.get']


# ---------------------------------------------------------------------------
# run_agent guard
# ---------------------------------------------------------------------------


def _narrate(_driver, _context, _question):
    return ('I called the weather tool and it is sunny.', {'raw': 'narrated'})


def _call_one_tool(driver, context, _question):
    driver.call_tool(context, 'weather.get', {'city': 'NYC'})
    return ('It is sunny in NYC.', {'raw': 'grounded'})


def test_guard_trips_when_no_tool_invoked():
    driver = _make_driver(_narrate)
    payload = driver.run_agent(_FakeIInstance(require_tool_call=True), _FakeQuestion(), emit_answers_lane=False)

    assert 'without invoking any tool' in payload['content']
    assert payload['meta']['tool_calls'] == 0
    assert payload['stack'][0]['kind'] == 'RocketRide.agent.guard.v1'
    assert payload['stack'][0]['name'] == 'tool_call_required'
    # The narrated (ungrounded) content must not be delivered.
    assert 'it is sunny' not in payload['content'].lower()
    # ...but the rejected framework output is retained on the stack for diagnosis.
    raw_entries = [s for s in payload['stack'] if s['kind'] == 'RocketRide.agent.raw.v1']
    assert raw_entries and raw_entries[0]['payload'] == {'raw': 'narrated'}


def test_guard_passes_when_a_tool_is_invoked():
    driver = _make_driver(_call_one_tool)
    payload = driver.run_agent(_FakeIInstance(require_tool_call=True), _FakeQuestion(), emit_answers_lane=False)

    assert payload['content'] == 'It is sunny in NYC.'
    assert payload['meta']['tool_calls'] == 1
    assert payload['stack'][0]['kind'] == 'RocketRide.agent.raw.v1'


def test_one_driver_guards_one_call_and_not_the_next():
    """The guard is a per-call parameter: the control's one driver applies each call's own."""
    driver = _make_driver(_narrate)

    guarded = driver.run_agent(_FakeIInstance(require_tool_call=True), _FakeQuestion(), emit_answers_lane=False)
    free = driver.run_agent(_FakeIInstance(), _FakeQuestion(), emit_answers_lane=False)

    assert guarded['stack'][0]['kind'] == 'RocketRide.agent.guard.v1'
    assert free['content'] == 'I called the weather tool and it is sunny.'


def test_each_call_adds_its_own_instructions():
    """The instructions are the invoking instance's settings, read per run."""
    seen: List[List[str]] = []

    def _record(_driver, _context, question):
        seen.append([i.instructions for i in question.instructions])
        return ('ok', None)

    driver = _make_driver(_record)
    driver.run_agent(_FakeIInstance(instructions=('be brief',)), Question(), emit_answers_lane=False)
    driver.run_agent(_FakeIInstance(instructions=('cite sources', 'be formal')), Question(), emit_answers_lane=False)

    assert seen == [['be brief'], ['cite sources', 'be formal']]


def test_instructions_do_not_reach_the_next_agent_on_the_lane():
    """The lane hands one Question to each listening agent in turn; A's instructions stay with A."""
    seen: List[List[str]] = []

    def _record(_driver, _context, question):
        seen.append([i.instructions for i in question.instructions])
        return ('ok', None)

    driver = _make_driver(_record)
    shared = Question()
    shared.addInstruction('Caller', 'keep it short')
    driver.run_agent(_FakeIInstance(instructions=('Always answer in French',)), shared, emit_answers_lane=False)
    driver.run_agent(_FakeIInstance(), shared, emit_answers_lane=False)

    assert seen == [['keep it short', 'Always answer in French'], ['keep it short']]
    assert [i.instructions for i in shared.instructions] == ['keep it short']


def test_guard_off_allows_a_tool_free_answer():
    driver = _make_driver(_narrate)
    payload = driver.run_agent(_FakeIInstance(), _FakeQuestion(), emit_answers_lane=False)

    assert payload['content'] == 'I called the weather tool and it is sunny.'
    assert payload['meta']['tool_calls'] == 0
    assert payload['stack'][0]['kind'] == 'RocketRide.agent.raw.v1'


def test_guard_answer_is_emitted_on_the_answers_lane():
    ii = _FakeIInstance(require_tool_call=True)
    driver = _make_driver(_narrate)
    driver.run_agent(ii, _FakeQuestion(), emit_answers_lane=True)

    # Even a tripped guard still emits exactly one answer downstream.
    assert len(ii.instance.written) == 1


# ---------------------------------------------------------------------------
# The last status of a run that ends on an error
# ---------------------------------------------------------------------------


def _fail_before_any_status(_driver, _context, _question):
    """Like agent_rocketride when verify_tool names no connected tool: it raises first."""
    raise ValueError("verify_tool 'workspace.compile' is not a connected tool (connected: none)")


def _say_done_then_narrate(driver, context, _question):
    driver.sendSSE(context, 'thinking', message='Generating final answer...', stop_reason='done')
    return ('I called the weather tool and it is sunny.', {'raw': 'narrated', 'stop_reason': 'done'})


def test_a_run_that_raises_before_any_status_still_reports_why_it_stopped():
    ii = _FakeIInstance()
    payload = _make_driver(_fail_before_any_status).run_agent(ii, _FakeQuestion(), emit_answers_lane=True)

    assert payload['meta']['stop_reason'] == 'error'
    assert 'is not a connected tool' in payload['content']
    assert ii.instance.sse, 'the run sent no status at all'
    assert ii.instance.sse[-1] == (
        'thinking',
        {'message': 'The run failed.', 'stop_reason': 'error', 'run_id': payload['meta']['run_id']},
    )


def test_a_run_that_fails_before_its_context_is_built_still_reports_why_it_stopped():
    """The status goes through the invoker, which exists before the run context does."""

    class _BrokenQuestion(_FakeQuestion):
        def addInstruction(self, *args: Any, **kwargs: Any) -> None:
            raise ValueError('instruction rejected')

    ii = _FakeIInstance(instructions=('be brief',))
    driver = _make_driver(_call_one_tool)

    payload = driver.run_agent(ii, _BrokenQuestion(), emit_answers_lane=True)

    assert payload['meta']['stop_reason'] == 'error'
    assert ii.instance.sse[-1] == (
        'thinking',
        {'message': 'The run failed.', 'stop_reason': 'error', 'run_id': payload['meta']['run_id']},
    )


def test_the_error_stop_status_carries_the_run_id():
    """The run id exists before the context does, so an early failure can still be attributed."""

    class _BrokenQuestion(_FakeQuestion):
        def addInstruction(self, *args: Any, **kwargs: Any) -> None:
            raise ValueError('instruction rejected')

    ii = _FakeIInstance(instructions=('be brief',))
    driver = _make_driver(_call_one_tool)

    payload = driver.run_agent(ii, _BrokenQuestion(), emit_answers_lane=True)

    assert ii.instance.sse[-1][1]['run_id'] == payload['meta']['run_id']


def test_status_events_carry_the_run_id():
    """The id is added to what the driver sent, which stays as it was."""

    def report(driver, context, _question):
        driver.sendSSE(context, 'thinking', message='Calling search...', tool='search')
        return 'answer', None

    ii = _FakeIInstance()
    payload = _make_driver(report).run_agent(ii, _FakeQuestion())

    assert ii.instance.sse == [
        ('thinking', {'message': 'Calling search...', 'tool': 'search', 'run_id': payload['meta']['run_id']})
    ]


def test_parent_and_worker_events_have_different_run_ids():
    """A worker called as a tool shares its parent's instance and pipe, but is its own run."""
    ii = _FakeIInstance()
    worker_payloads: List[Dict[str, Any]] = []

    def work(driver, context, _question):
        driver.sendSSE(context, 'thinking', message='worker', stop_reason='max_waves')
        return 'partial', None

    worker = _make_driver(work)

    def lead(driver, context, question):
        driver.sendSSE(context, 'thinking', message='before')
        worker_payloads.append(worker.run_agent(ii, question, emit_answers_lane=False))
        driver.sendSSE(context, 'thinking', message='after', stop_reason='done')
        return 'answer', None

    parent = _make_driver(lead).run_agent(ii, _FakeQuestion(), emit_answers_lane=False)

    parent_id, worker_id = parent['meta']['run_id'], worker_payloads[0]['meta']['run_id']
    assert parent_id != worker_id
    assert [(kw['message'], kw['run_id']) for _, kw in ii.instance.sse] == [
        ('before', parent_id),
        ('worker', worker_id),
        ('after', parent_id),
    ]


def test_a_refused_answer_overrides_the_done_status():
    ii = _FakeIInstance(require_tool_call=True)
    _make_driver(_say_done_then_narrate).run_agent(ii, _FakeQuestion(), emit_answers_lane=True)

    assert [kw['stop_reason'] for _, kw in ii.instance.sse] == ['done', 'error']


def test_a_run_that_answers_sends_no_extra_status():
    ii = _FakeIInstance(require_tool_call=True)
    _make_driver(_call_one_tool).run_agent(ii, _FakeQuestion(), emit_answers_lane=True)

    assert ii.instance.sse == []


def test_a_sub_agent_that_fails_leaves_the_stream_to_its_parent():
    """A sub-agent shares its parent's status stream; its failure is a tool result, not the end."""
    ii = _FakeIInstance()

    payload = _make_driver(_fail_before_any_status).run_agent(ii, _FakeQuestion(), emit_answers_lane=False)

    assert payload['meta']['stop_reason'] == 'error'
    assert ii.instance.sse == []


def test_a_sub_agent_whose_answer_is_refused_leaves_the_stream_to_its_parent():
    ii = _FakeIInstance(require_tool_call=True)

    _make_driver(_say_done_then_narrate).run_agent(ii, _FakeQuestion(), emit_answers_lane=False)

    assert [kw['stop_reason'] for _, kw in ii.instance.sse] == ['done']


def test_a_failed_status_send_keeps_the_answer(monkeypatch):
    """The answer still goes out, and the lost status is a warning in normal logs."""
    warned: List[str] = []
    monkeypatch.setattr(agent_module, 'warning', warned.append)
    ii = _FakeIInstance()

    def broken_send(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError('pipe closed')

    ii.instance.sendSSE = broken_send
    payload = _make_driver(_fail_before_any_status).run_agent(ii, _FakeQuestion(), emit_answers_lane=True)

    assert 'is not a connected tool' in payload['content']
    assert len(ii.instance.written) == 1
    assert warned == ['agent base stop status not sent: RuntimeError: pipe closed']


# ---------------------------------------------------------------------------
# Token usage on the emitted answer
# ---------------------------------------------------------------------------


def _report_two_calls(_driver, _context, _question):
    """Driver body that reports two model calls, as report_llm_tokens does at the seam."""
    report_llm_tokens(10, 4, model='claude-haiku-4-5')
    report_llm_tokens(20, 8, model='claude-haiku-4-5')
    return ('It is sunny in NYC.', {'raw': 'grounded'})


def test_answer_carries_the_turn_token_usage():
    """An agentic turn calls the model N times; the answer must carry the total.

    Without this the Trace "Tokens" grid renders for a plain LLM node but never for
    an agent, because the agent emits its own Answer here rather than going through the
    LLM node's questions lane. Usage accrues DURING the run (report_llm_tokens at the
    Adapter seam), read back by run_agent's turn scope.
    """
    from ai.web.metrics.metrics import metrics

    metrics._reset()
    ii = _FakeIInstance()
    driver = _make_driver(_report_two_calls)
    driver.run_agent(ii, _FakeQuestion(), emit_answers_lane=True)

    tokens = ii.instance.written[0].tokens
    assert tokens['input'] == 30 and tokens['output'] == 12 and tokens['calls'] == 2
    assert len(tokens['breakdown']) == 2


def test_answer_has_no_tokens_when_none_were_reported():
    """A run with no model call must not invent an empty grid."""
    from ai.web.metrics.metrics import metrics

    metrics._reset()
    ii = _FakeIInstance()
    driver = _make_driver(_call_one_tool)
    driver.run_agent(ii, _FakeQuestion(), emit_answers_lane=True)

    assert ii.instance.written[0].tokens is None


def test_a_prior_turn_does_not_bleed_into_the_next():
    """Two questions in a row: the second answer carries only its own calls.

    The agent reaches the model through ask(), which never cleared the old contextvar;
    the turn scope now bounds each run so question 2 can't inherit question 1's tokens.
    """
    from ai.web.metrics.metrics import metrics

    metrics._reset()
    driver = _make_driver(_report_two_calls)

    ii1 = _FakeIInstance()
    driver.run_agent(ii1, _FakeQuestion(), emit_answers_lane=True)
    ii2 = _FakeIInstance()
    driver.run_agent(ii2, _FakeQuestion(), emit_answers_lane=True)

    # Not 4 calls / 60 input — each turn is independent.
    assert ii2.instance.written[0].tokens['calls'] == 2
    assert ii2.instance.written[0].tokens['input'] == 30


def test_outer_agent_total_includes_sub_agent_calls():
    """An agent can drive sub-agents; the outer answer's total includes theirs.

    The sub-agent's run_agent opens a nested turn scope: it reads only its own calls,
    but the outer scope still sees them for the turn total (the collector is shared and
    cleared only by the outermost scope).
    """
    from ai.web.metrics.metrics import metrics

    metrics._reset()
    sub_driver = _make_driver(_report_two_calls)  # 2 calls: 30 in / 12 out

    def _outer_run(_driver, _context, _question):
        report_llm_tokens(5, 2, model='outer')  # the outer agent's own call
        sub_driver.run_agent(_FakeIInstance(), _FakeQuestion(), emit_answers_lane=False)
        return ('done', {'raw': 'x'})

    ii = _FakeIInstance()
    outer = _make_driver(_outer_run)
    outer.run_agent(ii, _FakeQuestion(), emit_answers_lane=True)

    tokens = ii.instance.written[0].tokens
    assert tokens['calls'] == 3  # outer's 1 + sub-agent's 2
    assert tokens['input'] == 35 and tokens['output'] == 14


# ---------------------------------------------------------------------------
# Sub-context threading (crewai manager / deepagent contract)
# ---------------------------------------------------------------------------


def test_subcontext_sharing_counts_delegated_tool_calls():
    parent = _context(_FakeHost())
    child_host = _FakeHost()
    # A sub-agent context that inherits the parent's tally, as the crewai
    # manager and deepagent drivers build it.
    child = AgentContext(
        invoker=None,
        llm=child_host.llm,
        tools=child_host.tools,
        memory=child_host.memory,
        run_id=parent.run_id,
        pipe_id=parent.pipe_id,
        framework=parent.framework,
        started_at=parent.started_at,
        invoked_tools=parent.invoked_tools,
    )
    driver = _make_driver(lambda d, c, q: ('', None))

    driver.call_tool(child, 'db.query', {'sql': 'select 1'})

    # The delegated call is visible to the parent run's guard.
    assert parent.invoked_tools == ['db.query']
    assert parent.invoked_tools is child.invoked_tools


def test_independent_contexts_do_not_share_a_tally():
    a = _context(_FakeHost())
    b = _context(_FakeHost())
    assert a.invoked_tools is not b.invoked_tools
    a.invoked_tools.append('x.y')
    assert b.invoked_tools == []


# ---------------------------------------------------------------------------
# Regression guards for the adversarial-review findings
# ---------------------------------------------------------------------------


def test_context_stays_hashable_with_the_tool_tally():
    # invoked_tools is a mutable list on a frozen dataclass; compare=False keeps
    # AgentContext hashable (a plain list field would make __hash__ raise).
    ctx = _context(_FakeHost())
    h = hash(ctx)  # must not raise
    ctx.invoked_tools.append('srv.tool')
    assert hash(ctx) == h  # the mutable tally is excluded from the hash


def test_require_tool_call_coercion_is_string_safe():
    # AgentBase.run_agent reads the flag with parse_bool, not bool(), so a
    # stringified "false"/"0"/"no" leaves the guard OFF instead of enabling it
    # (plain bool("false") is True and would wrongly turn the guard on).
    assert parse_bool('false', False) is False
    assert parse_bool('0', False) is False
    assert parse_bool('no', False) is False
    assert parse_bool(False, False) is False
    assert parse_bool(None, False) is False
    assert parse_bool(True, False) is True
    assert parse_bool('true', False) is True


def _boom_after_tool(driver, context, _question):
    driver.call_tool(context, 'srv.tool', {})
    raise RuntimeError('kaboom')


def test_error_path_still_reports_tool_calls():
    # A run that errors after calling a tool reports tool_calls in meta too, so
    # the key is present on success, guard, AND error answers.
    driver = _make_driver(_boom_after_tool)
    payload = driver.run_agent(_FakeIInstance(), _FakeQuestion(), emit_answers_lane=False)

    assert payload['stack'][0]['kind'] == 'RocketRide.agent.error.v1'
    assert payload['meta']['tool_calls'] == 1


# ---------------------------------------------------------------------------
# Answer metadata
# ---------------------------------------------------------------------------


class _FakeEndpointIInstance(_FakeIInstance):
    """An IInstance whose job config carries the task's control token, as the engine's does."""

    def __init__(self, **settings: Any) -> None:
        super().__init__(**settings)
        self.IEndpoint = type('E', (), {'endpoint': type('J', (), {'jobConfig': {'taskId': 'tk_secret_token'}})()})()


def test_task_token_never_reaches_the_answer():
    """The job config's taskId is the task's control token; a parent agent shows this payload to its model."""
    driver = _make_driver(lambda self, ctx, q: ('ok', {}))

    payload = driver.run_agent(_FakeEndpointIInstance(), _FakeQuestion())

    assert 'tk_secret_token' not in repr(payload)
    assert 'task_id' not in payload['meta']


def test_task_token_is_absent_from_the_error_answer_too():
    def boom(self, ctx, q):
        raise RuntimeError('planner failed')

    payload = _make_driver(boom).run_agent(_FakeEndpointIInstance(), _FakeQuestion())

    assert 'tk_secret_token' not in repr(payload)
    assert payload['meta']['stop_reason'] == 'error'


def test_guard_answer_has_no_token_and_stops_with_error():
    """An answer refused by require_tool_call reports stop_reason "error", whatever the run said."""
    driver = _make_driver(lambda self, ctx, q: ('OK', {'stop_reason': 'done'}))

    payload = driver.run_agent(_FakeEndpointIInstance(require_tool_call=True), _FakeQuestion())

    assert payload['stack'][0]['kind'] == 'RocketRide.agent.guard.v1'
    assert payload['meta']['stop_reason'] == 'error'
    assert 'tk_secret_token' not in repr(payload)


def test_stop_reason_from_the_trace_reaches_the_meta():
    """A parent agent can tell a forced answer (max_waves) from a finished one."""
    driver = _make_driver(lambda self, ctx, q: ('best effort', {'stop_reason': 'max_waves'}))

    payload = driver.run_agent(_FakeIInstance(), _FakeQuestion())

    assert payload['meta']['stop_reason'] == 'max_waves'


@pytest.mark.parametrize('raw', [None, 'text trace', {'waves': []}, {'stop_reason': 3}])
def test_no_stop_reason_when_the_trace_has_none(raw):
    driver = _make_driver(lambda self, ctx, q: ('ok', raw))

    payload = driver.run_agent(_FakeIInstance(), _FakeQuestion())

    assert 'stop_reason' not in payload['meta']


# ---------------------------------------------------------------------------
# A question that asks for JSON (expectJson)
# ---------------------------------------------------------------------------


def _answer_with(text: str) -> RunImpl:
    """Driver body that answers with ``text``, as a framework hands its final output back."""
    return lambda _driver, _context, _question: (text, {'raw': text})


def _json_question() -> Question:
    q = Question(expectJson=True)
    q.addQuestion('What is the weather in NYC?')
    return q


def test_a_json_question_gets_the_parsed_answer():
    """The fenced reply a framework passes through arrives parsed, as from an LLM node."""
    ii = _FakeIInstance()
    payload = _make_driver(_answer_with('```json\n{"city": "NYC", "temp": 72}\n```')).run_agent(
        ii, _json_question(), emit_answers_lane=True
    )

    answer = ii.instance.written[0]
    assert answer.isJson()
    assert answer.getJson() == {'city': 'NYC', 'temp': 72}
    assert payload['content'] == {'city': 'NYC', 'temp': 72}


def test_a_text_question_keeps_the_answer_as_text():
    """Without expectJson the answer is the text the agent wrote, fence and all."""
    ii = _FakeIInstance()
    question = Question()
    question.addQuestion('What is the weather in NYC?')
    text = '```json\n{"city": "NYC"}\n```'
    _make_driver(_answer_with(text)).run_agent(ii, question, emit_answers_lane=True)

    answer = ii.instance.written[0]
    assert not answer.isJson()
    assert answer.getText() == text


@pytest.mark.parametrize(
    'text, says',
    [('It is sunny in NYC.', 'not JSON'), ('72', 'a JSON number'), ('null', 'a JSON null'), ('"NYC"', 'a JSON string')],
    ids=['prose', 'number', 'null', 'string'],
)
def test_a_json_question_answered_without_json_fails_the_run(text, says):
    """A caller that asked for JSON never gets prose or a bare value typed as JSON."""
    ii = _FakeIInstance()
    payload = _make_driver(_answer_with(text)).run_agent(ii, _json_question(), emit_answers_lane=True)

    assert payload['meta']['stop_reason'] == 'error'
    assert 'expectJson' in payload['content']
    assert says in payload['content']
    assert len(ii.instance.written) == 1
    assert not ii.instance.written[0].isJson()
