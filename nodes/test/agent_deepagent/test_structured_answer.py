# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A Deep Agent returns the same Answer an LLM node does.

The cases are ``AgentAnswerContract``'s (``nodes/test/_agent_answer_kit.py``), run against the real
``DeepAgentDriver`` through ``AgentBase.run_agent`` and the real ``deepagents.create_deep_agent``.
The host model is scripted in the node's protocol: ``{"type":"tool_call",...}`` calls the media
tool, and ``FINAL>>>`` followed by the list of items is the final answer, delivered as written.

Like LangChain, a Deep Agent has no step limit that still answers: LangGraph raises at its recursion
limit, and the run fails (``error``), which the failure case covers.
"""

from __future__ import annotations

import importlib
import json
from typing import Any, Dict, List, Optional, Sequence

import pytest

from .._agent_answer_kit import AgentAnswerContract, Invoker, Run, MEDIA_TOOL, made, scripted
from .._real_langchain import DEEPAGENT_SYMBOLS, load_adapter, real_langchain_or_skip


@pytest.fixture(scope='module')
def real_langchain():
    """The real LangChain packages for this module, the stubs put back after it."""
    restore = real_langchain_or_skip()
    yield
    restore()


@pytest.fixture(scope='module')
def adapter(real_langchain):
    """The Deep Agent adapter, loaded by file path."""
    pytest.importorskip('deepagents', reason='deepagents is not installed')
    module = load_adapter('agent_deepagent/deepagent.py', '_agent_deepagent_structured_answer', DEEPAGENT_SYMBOLS)
    if not hasattr(module.DeepAgentDriver, 'run_agent'):
        pytest.skip('the engine ai package is not importable')
    return module


class TestDeepAgentAnswer(AgentAnswerContract):
    """The answer contract, against the Deep Agent driver."""

    NO_LIMIT = 'LangGraph raises at its recursion limit with no answer: that run is a failure (error)'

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
        """Run the real driver with the host model scripted, on the engine's process API."""
        # Built without __init__, which needs an engine IGlobal and its config
        driver = self.adapter.DeepAgentDriver.__new__(self.adapter.DeepAgentDriver)
        driver._process = importlib.import_module('rocketlib.process').ProcessApi()
        prompts: List[Any] = []
        driver.call_llm = scripted(replies, prompts)

        invoker = Invoker(settings=settings, tools=tools)
        payload = driver.run_agent(invoker, question if question is not None else self.question())
        return Run(payload, prompts, invoker)

    def call(self, prompt: str) -> Any:
        """The envelope that calls the media tool."""
        return json.dumps({'type': 'tool_call', 'name': MEDIA_TOOL, 'args': {'prompt': prompt}})

    def final(self, answer: str) -> Any:
        """The final answer after the sentinel, as the node's prompt asks."""
        return f'FINAL>>>{answer}'

    def test_a_list_in_a_final_envelope_is_read_as_json(self) -> None:
        """A model that still writes the JSON final envelope, its content the list: the list, not a Python repr."""
        listed = [{'type': 'text', 'text': 'Here.'}, {'type': 'image', 'path': made(1)}]

        run = self.run([self.call('a tiger'), json.dumps({'type': 'final', 'content': listed})])

        assert run.types == ['text', 'image']
        assert run.media_paths == [made(1)]
