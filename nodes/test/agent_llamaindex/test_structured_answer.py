# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A LlamaIndex agent returns the same Answer an LLM node does.

The cases are ``AgentAnswerContract``'s (``nodes/test/_agent_answer_kit.py``), run against the real
``LlamaIndexDriver`` through ``AgentBase.run_agent``, with LlamaIndex's own ReAct formatter and
output parser. The host model is scripted in ReAct text: ``Action:`` / ``Action Input:`` calls the
media tool, and ``Answer:`` followed by the list of items is the final answer. The step limit is the
driver's iteration budget: a model that only ever calls tools runs into it, and the run answers
with its stop message, which maps to ``max_tokens``.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import pytest

from .._agent_answer_kit import AgentAnswerContract, Invoker, Run, MEDIA_TOOL, scripted

_ADAPTER = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'agent_llamaindex' / 'llamaindex.py'


@pytest.fixture(scope='module')
def adapter():
    """The LlamaIndex adapter, loaded by file path (the node package's __init__ needs the engine glue)."""
    pytest.importorskip('llama_index.core', reason='llama-index-core is not installed')
    pytest.importorskip('ai.common.agent', reason='needs the engine Python: ./builder nodes:test')
    spec = importlib.util.spec_from_file_location('_agent_llamaindex_structured_answer', _ADAPTER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class TestLlamaIndexAnswer(AgentAnswerContract):
    """The answer contract, against the LlamaIndex driver."""

    @pytest.fixture(autouse=True)
    def _adapter(self, adapter: Any) -> None:
        """The adapter module."""
        self.adapter = adapter

    def run(
        self,
        replies: Sequence[Any],
        *,
        question: Any = None,
        settings: Optional[Dict[str, Any]] = None,
        tools: Any = None,
    ) -> Run:
        """Run the real driver with the host model scripted."""
        # Built without __init__, which needs an engine IGlobal and its config
        driver = self.adapter.LlamaIndexDriver.__new__(self.adapter.LlamaIndexDriver)
        prompts: List[Any] = []
        driver.call_llm = scripted(replies, prompts)

        invoker = Invoker(settings=settings, tools=tools)
        payload = driver.run_agent(invoker, question if question is not None else self.question())
        return Run(payload, prompts, invoker)

    def call(self, prompt: str) -> Any:
        """A ReAct step that calls the media tool."""
        return f'Thought: I need to draw it.\nAction: {MEDIA_TOOL}\nAction Input: {json.dumps({"prompt": prompt})}'

    def final(self, answer: str) -> Any:
        """A ReAct step that answers."""
        return f'Thought: I can answer without using any more tools.\nAnswer: {answer}'

    def limit_replies(self) -> Optional[List[Any]]:
        """A model that calls the tool on every step, until the iteration budget runs out."""
        return [self.call('a tiger')]

    def test_the_iteration_limit_is_on_the_trace(self) -> None:
        """The trace says why the loop stopped, which is what the base maps."""
        run = self.run(self.limit_replies())

        assert run.payload['meta']['stop_reason'] == 'max_iterations'
        assert run.answer.stopReason == 'max_tokens'
        assert len(run.invoker.tools.made) == self.adapter._MAX_ITERATIONS
