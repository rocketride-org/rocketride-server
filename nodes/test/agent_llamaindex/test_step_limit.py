# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A LlamaIndex run that uses up its steps says it has no answer.

llama_index is stubbed with a parser that always asks for another tool call, or
always finishes, so the driver's own loop runs with no package and no network.
"""

from __future__ import annotations

import sys
from types import ModuleType, SimpleNamespace

import pytest

from ai.common.schema import Question


def _module(monkeypatch, name, **members):
    module = ModuleType(name)
    vars(module).update(members)
    monkeypatch.setitem(sys.modules, name, module)


@pytest.fixture
def run(monkeypatch):
    """Run the driver with every step parsed as ``step``; return what it returns."""

    def _run(step):
        formatter = SimpleNamespace(format=lambda tools, history, current_reasoning: history)
        for name in ('llama_index', 'llama_index.core', 'llama_index.core.agent', 'llama_index.core.agent.react'):
            _module(monkeypatch, name, __path__=[])
        for name in ('llama_index.core.base', 'llama_index.core.base.llms'):
            _module(monkeypatch, name, __path__=[])
        _module(
            monkeypatch,
            'llama_index.core.agent.react.formatter',
            ReActChatFormatter=SimpleNamespace(from_defaults=lambda: formatter),
        )
        _module(
            monkeypatch,
            'llama_index.core.agent.react.output_parser',
            ReActOutputParser=lambda: SimpleNamespace(parse=lambda raw: step),
        )
        _module(monkeypatch, 'llama_index.core.agent.react.types', ObservationReasoningStep=SimpleNamespace)
        _module(
            monkeypatch,
            'llama_index.core.base.llms.types',
            ChatMessage=SimpleNamespace,
            MessageRole=SimpleNamespace(USER='user'),
        )
        _module(monkeypatch, 'llama_index.core.tools', FunctionTool=None)

        from nodes.agent_llamaindex.llamaindex import LlamaIndexDriver

        driver = LlamaIndexDriver.__new__(LlamaIndexDriver)
        monkeypatch.setattr(driver, 'sendSSE', lambda *args, **kwargs: None, raising=False)
        monkeypatch.setattr(driver, 'call_llm', lambda *args, **kwargs: 'text', raising=False)
        monkeypatch.setattr(driver, 'call_tool', lambda *args, **kwargs: 'observed', raising=False)
        question = Question()
        question.addQuestion('What is the total?')
        return driver._run(context=SimpleNamespace(tools=SimpleNamespace(list=[])), question=question)

    return _run


def test_a_run_out_of_steps_reports_an_error_and_keeps_its_steps(run):
    content, raw = run(SimpleNamespace(is_done=False, action='add', action_input={}))
    assert content == 'Agent stopped after reaching the maximum number of reasoning steps.'
    assert raw['stop_reason'] == 'error'
    assert len(raw['steps']) == 10


def test_a_finished_run_reports_no_error(run):
    content, raw = run(SimpleNamespace(is_done=True, response='42'))
    assert (content, raw) == ('42', [])
