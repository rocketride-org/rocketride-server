# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The tool_result_chars setting: how much of each tool result the model sees.

The model sees each result as a summary. A text longer than its share shows its
start and end, and the model reads the middle with memory.peek, which costs a
planning step. The share was a fixed 4,000 characters; the node setting now sets it
per run, and 4,000 stays the default.

The ``wave`` fixture in conftest.py loads the node's modules from source. The tool,
the memory and the planner replies are small fakes; the settings go through the
real resolver. No model is involved.
"""

from types import SimpleNamespace

import pytest

# A file read as an MCP tool returns it: one text block. 6,376 characters, longer
# than the default share and shorter than 8,000.
TEXT = ''.join(chr(ord('a') + i % 26) for i in range(6376))
RESULT = {'content': [{'type': 'text', 'text': TEXT}], 'isError': False}


class Memory:
    """The memory channel's three calls over a dict."""

    def __init__(self):
        self.data = {}

    def put(self, key, value):
        self.data[key] = value
        return {'ok': True}

    def get(self, key):
        return {'ok': key in self.data, 'value': self.data.get(key)}

    def clear(self, key):
        self.data.pop(key, None)
        return {'ok': True}


def _iglobal(config):
    from rocketlib import IGlobalBase

    iglobal = IGlobalBase()
    iglobal.glb = SimpleNamespace(logicalType='agent_rocketride', connConfig=config)
    return iglobal


def _seen_summary(wave, monkeypatch, **config):
    """Run one read, then return the summary of its result that the next planning step was given."""
    seen = []

    def plan(*, waves, **_):
        if not waves:
            return {'done': False, 'tool_calls': [{'tool': 'files.read', 'args': {'path': 'a.txt'}}], 'remove': []}
        seen.append(waves[0]['results'][0])
        return {'done': True, 'answer': 'Read.', 'tool_calls': [], 'remove': [], 'asked_done': True}

    monkeypatch.setattr(wave.rocketride_agent, 'plan_wave', plan)
    iglobal = _iglobal({})
    driver = wave.rocketride_agent.RocketRideDriver(iglobal, process=iglobal.process)
    driver.call_tool = lambda context, tool, args: RESULT
    driver.sendSSE = lambda *a, **kw: None
    context = wave.rocketride_agent.AgentContext(
        invoker=SimpleNamespace(settings=_iglobal(config).config.overlay(None)),
        llm=None,
        tools=SimpleNamespace(list=[{'name': 'files.read'}]),
        memory=Memory(),
        run_id='run-1',
        pipe_id=0,
        framework='wave',
        started_at='',
    )

    answer, trace = driver._run(context=context, question=None)

    assert (answer, trace['stop_reason']) == ('Read.', 'done')
    # The read worked, so the model must be told it worked: a summary, no error.
    assert 'error' not in seen[0]
    return seen[0]['summary']


@pytest.mark.parametrize('config', [{}, {'tool_result_chars': ''}], ids=['unset', 'empty'])
def test_unset_the_model_sees_the_start_and_end_of_a_long_text(wave, monkeypatch, config):
    """The default is unchanged: 4,000 characters, the middle left out and the length given.

    An empty value passes the resolver as no value, so it gets the default too.
    """
    summary = _seen_summary(wave, monkeypatch, **config)

    assert TEXT not in summary
    assert '(6376 chars, middle omitted)' in summary
    assert len(summary) <= 4000


def test_raised_the_model_sees_the_whole_text_without_a_peek(wave, monkeypatch):
    summary = _seen_summary(wave, monkeypatch, tool_result_chars=8000)

    assert TEXT in summary
    assert 'omitted' not in summary


def test_lowered_the_model_sees_a_smaller_summary(wave, monkeypatch):
    """One long text and no short fields: the summary stays within the setting and still names the cut."""
    summary = _seen_summary(wave, monkeypatch, tool_result_chars=1000)

    assert '(6376 chars, middle omitted)' in summary
    assert len(summary) <= 1000


@pytest.mark.parametrize(('value', 'bound'), [(999, '>= 1000'), (100001, '<= 100000')])
def test_a_value_out_of_range_is_refused(value, bound):
    """The resolver refuses it, naming the setting and its bound, before the agent takes a step."""
    with pytest.raises(ValueError, match=f'"tool_result_chars" must be {bound}'):
        _iglobal({'tool_result_chars': value}).config.overlay(None)
