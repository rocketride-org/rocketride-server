# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A LangChain agent returns the same Answer an LLM node does.

The cases are ``AgentAnswerContract``'s (``nodes/test/_agent_answer_kit.py``), run against the real
``LangChainDriver`` through ``AgentBase.run_agent`` and the real ``langchain.agents.create_agent``.
The host model is scripted in the node's envelope protocol: ``{"type":"tool_call",...}`` calls the
media tool, and ``{"type":"final","content":[...]}`` carries the list of items as the final answer's
content, which the adapter hands back as JSON text.

LangChain has no step limit that still answers: LangGraph raises at its recursion limit, and the run
fails (``error``), which the failure case covers.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Sequence

import pytest

from .._agent_answer_kit import AgentAnswerContract, Invoker, Run, MEDIA_TOOL, made, scripted
from .._real_langchain import LANGCHAIN_SYMBOLS, load_adapter, real_langchain_or_skip


@pytest.fixture(scope='module')
def real_langchain():
    """The real LangChain packages for this module, the stubs put back after it."""
    restore = real_langchain_or_skip()
    yield
    restore()


@pytest.fixture(scope='module')
def adapter(real_langchain):
    """The LangChain adapter, loaded by file path."""
    pytest.importorskip('langchain.agents', reason='langchain is not installed')
    module = load_adapter('agent_langchain/langchain.py', '_agent_langchain_structured_answer', LANGCHAIN_SYMBOLS)
    if not hasattr(module.LangChainDriver, 'run_agent'):
        pytest.skip('the engine ai package is not importable')
    return module


class TestLangChainAnswer(AgentAnswerContract):
    """The answer contract, against the LangChain driver."""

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
        """Run the real driver with the host model scripted."""
        # Built without __init__, which needs an engine IGlobal and its config
        driver = self.adapter.LangChainDriver.__new__(self.adapter.LangChainDriver)
        prompts: List[Any] = []
        driver.call_llm = scripted(replies, prompts)

        invoker = Invoker(settings=settings, tools=tools)
        payload = driver.run_agent(invoker, question if question is not None else self.question())
        return Run(payload, prompts, invoker)

    def call(self, prompt: str) -> Any:
        """The envelope that calls the media tool."""
        return json.dumps({'type': 'tool_call', 'name': MEDIA_TOOL, 'args': {'prompt': prompt}})

    def final(self, answer: str) -> Any:
        """The final envelope; an answer written as JSON is its content itself."""
        try:
            content: Any = json.loads(answer)
        except ValueError:
            content = answer
        return json.dumps({'type': 'final', 'content': content})

    def test_a_list_sent_as_text_content_is_read_the_same(self) -> None:
        """The model may write the list as the content's string: the answer is the same."""
        listed = json.dumps([{'type': 'image', 'path': made(1)}])

        run = self.run([self.call('a tiger'), json.dumps({'type': 'final', 'content': listed})])

        assert run.media_paths == [made(1)]
