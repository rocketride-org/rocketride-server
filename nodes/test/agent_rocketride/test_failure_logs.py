# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""What a failed model call or tool call leaves in the engine log and the answer.

A provider's error text can carry the request's URL, a token from its query
string and the key it was sent with. The driver logged that text whole when
planning failed, and handed it to the caller as ``LLM error: <text>``; the
executor did the same for a failing tool call and for the format fallback's
model call. Text that reaches a log line or the model now passes through
``ai.common.egress_chat.sanitize_provider_message`` first, and a failed
planning call reaches the caller as the agent's own sentence, with none of it:
its log line names the exception's type, and its sanitized cause is in the
run's trace.

Each test runs the node's own code with only the model call or the tool call
replaced by one that raises with such a text, and records every line the
node's modules send to the log.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

# A key by its vendor prefix, and a URL whose query string carries a token: the
# sanitizer removes the first by its prefix and the second whole, host included.
KEY = 'sk-live-0123456789abcdefABCD'  # gitleaks:allow
HOST = 'api.example.com'
URL_TOKEN = 'Tq7ZsecretVal'  # gitleaks:allow
TEXT = f'Upstream call to https://{HOST}/v1/chat?token={URL_TOKEN} was refused for {KEY}'

# None of these may reach a log line, an answer or a result the model reads.
SECRETS = (KEY, HOST, URL_TOKEN)


def _leaks(text):
    """The secrets that appear in ``text``."""
    return [secret for secret in SECRETS if secret in str(text)]


@pytest.fixture
def logged(wave, monkeypatch):
    """Every line the driver, the planner and the executor send to the log, in order."""
    lines = []

    def record(msg, *args, **kwargs):
        lines.append(str(msg))

    for module in (wave.rocketride_agent, wave.planner, wave.executor):
        for name in ('debug', 'error', 'warning'):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, record)
    return lines


@pytest.fixture
def driver(wave):
    """A driver without its engine setup, whose planning and answer calls raise with ``TEXT``."""
    from rocketlib.process import ProcessApi

    d = object.__new__(wave.rocketride_agent.RocketRideDriver)
    d._process = ProcessApi()

    def fail(context, prompt):
        raise RuntimeError(TEXT)

    d.call_llm_json = fail
    d.call_llm = fail
    d.sendSSE = lambda context, kind, **data: None
    return d


def _context(wave):
    """A run context with one tool connected, no memory, and at most three waves."""
    return wave.rocketride_agent.AgentContext(
        invoker=SimpleNamespace(settings={'max_waves': 3}),
        llm=None,
        tools=SimpleNamespace(list=[{'name': 'workspace.read'}]),
        memory=None,
        run_id='run-1',
        pipe_id=0,
        framework='wave',
        started_at='',
    )


def test_a_failed_planning_call_logs_the_type_and_traces_the_sanitized_cause(wave, driver, logged):
    """Planning fails: the log names the type, the trace keeps the sanitized cause, the caller gets our sentence."""
    from ai.common.agent import AgentRunError

    question = wave.rocketride_agent.Question()
    question.addQuestion('How many rows does the sales table have?')

    with pytest.raises(AgentRunError) as raised:
        driver._run(context=_context(wave), question=question)

    assert [line for line in logged if line.startswith('rocketride wave plan failed')] == [
        'rocketride wave plan failed run_id=run-1: RuntimeError'
    ]
    assert str(raised.value) == 'Planning the next step failed. The agent run failed.'
    assert raised.value.code == 'provider_error'
    cause = raised.value.trace['error']
    assert cause.startswith('RuntimeError: ')
    assert 'was refused' in cause, 'the sanitized cause keeps the words that say what happened'
    assert _leaks(cause) == []
    assert raised.value.trace['stop_reason'] == 'error'
    assert [line for line in logged if _leaks(line)] == []


def test_a_failed_fallback_answer_reports_sanitized_text(wave, driver, logged):
    """When the fallback's model call fails too, the partial report named the cause with the text whole."""
    question = wave.rocketride_agent.Question()
    question.addQuestion('How many rows does the sales table have?')
    waves = [{'results': [{'tool': 'workspace.read', 'key': 'wave-0.r0', 'summary': '12 rows'}]}]

    answer = driver._synthesize(question=question, waves=waves, context=SimpleNamespace())

    assert 'the model call failed (RuntimeError: ' in answer
    assert '12 rows' in answer, 'the report still carries what was gathered'
    assert _leaks(answer) == []
    assert [line for line in logged if _leaks(line)] == []


def test_a_failing_tool_call_logs_the_type_and_returns_sanitized_text(wave, logged):
    """The executor's error line and the error entry the model reads next both carried the tool's text."""
    from rocketlib.process import ProcessApi

    def call_tool(context, tool, args):
        raise RuntimeError(TEXT)

    context = SimpleNamespace(memory=SimpleNamespace(put=lambda key, value: {'ok': True}))
    (entry,) = wave.executor.execute_wave(
        [{'tool': 'db.query', 'args': {'q': 'select 1'}}],
        agent_base=SimpleNamespace(call_tool=call_tool),
        context=context,
        process=ProcessApi(),
        wave_name='wave-0',
    )

    assert "rocketride wave execute tool='db.query' error=RuntimeError" in logged
    assert [line for line in logged if _leaks(line)] == []
    assert entry['error'].startswith('RuntimeError: ')
    assert 'was refused' in entry['error'], 'the model still learns what happened'
    assert _leaks(entry['error']) == []


def test_a_long_tool_error_keeps_its_last_line_for_the_model(wave, logged):
    """A traceback's last line says what went wrong: the bounded, sanitized error the model reads keeps the end."""
    from rocketlib.process import ProcessApi

    last_line = 'ValueError: column "total" does not exist'
    traceback_text = ''.join(f'  File "tool.py", line {n}, in step_{n}\n' for n in range(40)) + last_line

    def call_tool(context, tool, args):
        raise RuntimeError(traceback_text)

    context = SimpleNamespace(memory=SimpleNamespace(put=lambda key, value: {'ok': True}))
    (entry,) = wave.executor.execute_wave(
        [{'tool': 'db.query', 'args': {'q': 'select 1'}}],
        agent_base=SimpleNamespace(call_tool=call_tool),
        context=context,
        process=ProcessApi(),
        wave_name='wave-0',
    )

    assert entry['error'].startswith('RuntimeError: ')
    assert entry['error'].endswith(last_line)
    assert len(entry['error']) <= len('RuntimeError: ') + 300


def test_a_failing_format_fallback_logs_the_type_only(wave, logged):
    """An unknown format asks the model to render the data; its failure was logged with the text whole."""

    def call_llm(context, prompt):
        raise RuntimeError(TEXT)

    memory = SimpleNamespace(get=lambda key: {'ok': True, 'value': 'north: 4, south: 8'})
    answer = wave.executor.resolve_answer_refs(
        'Totals: {{memory.ref:wave-0.r0:bullet list}}',
        agent_base=SimpleNamespace(call_llm=call_llm),
        context=SimpleNamespace(memory=memory),
    )

    assert answer == 'Totals: north: 4, south: 8', 'the raw value stands in for the formatted one'
    assert 'rocketride wave format LLM fallback failed: RuntimeError' in logged
    assert [line for line in logged if _leaks(line)] == []
