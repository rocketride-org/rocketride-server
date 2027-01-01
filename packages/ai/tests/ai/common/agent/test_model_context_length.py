# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Unit tests for ``AgentBase.model_context_length``.

Frameworks that budget their own conversation (CrewAI) need the context window
of the model node the run talks to. The adapter asks the node once through
``IInvokeLLM.GetContextLength`` and gives ``None`` when the node cannot say, so
the caller picks its own fallback instead of a wrong number.

Run with::

    pytest packages/ai/tests/ai/common/agent/test_model_context_length.py -v
"""

from __future__ import annotations

from typing import Any, List

import pytest

from ai.common.agent import AgentBase, AgentContext


class _FakeLLM:
    """Host LLM channel stub: records the ops it gets and returns a canned value."""

    def __init__(self, value: Any = None, raises: Exception | None = None) -> None:
        self.value = value
        self.raises = raises
        self.ops: List[Any] = []

    def invoke(self, param: Any) -> Any:
        self.ops.append(param)
        if self.raises is not None:
            raise self.raises
        return self.value


def _driver() -> AgentBase:
    class _StubDriver(AgentBase):
        FRAMEWORK = 'stub'

        def _run(self, *, context: AgentContext, question: Any):
            return '', None

    return _StubDriver.__new__(_StubDriver)


def _context(llm: _FakeLLM) -> AgentContext:
    return AgentContext(
        invoker=None,
        llm=llm,
        tools=None,
        memory=None,
        run_id='run-1',
        pipe_id=1,
        framework='stub',
        started_at='t0',
    )


def test_asks_the_model_node_for_its_context_length():
    llm = _FakeLLM(200_000)
    assert _driver().model_context_length(_context(llm)) == 200_000
    assert len(llm.ops) == 1
    assert llm.ops[0].op == 'getContextLength'
    assert llm.ops[0].lane == 'llm'


def test_a_float_is_given_as_whole_tokens():
    assert _driver().model_context_length(_context(_FakeLLM(131072.0))) == 131072


@pytest.mark.parametrize('value', [None, 0, -1, 0.5, float('nan'), float('inf'), True, '128000', {'tokens': 1}])
def test_no_usable_number_gives_none(value):
    assert _driver().model_context_length(_context(_FakeLLM(value))) is None


def test_a_failing_node_gives_none_instead_of_failing_the_run():
    llm = _FakeLLM(raises=RuntimeError('no such op'))
    assert _driver().model_context_length(_context(llm)) is None
