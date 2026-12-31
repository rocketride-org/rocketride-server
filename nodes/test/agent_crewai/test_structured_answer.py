# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A CrewAI agent returns the same Answer an LLM node does.

The cases are ``AgentAnswerContract``'s (``nodes/test/_agent_answer_kit.py``), run against the real
``CrewAgent`` through ``AgentBase.run_agent``, a real one-agent crew and the node's own kickoff runner.
The host model is scripted in CrewAI's ReAct text: ``Action:`` / ``Action Input:`` calls the media
tool, and ``Final Answer:`` followed by the list of items is the final answer, which CrewAI returns
as the crew's raw output.

CrewAI forces a final answer of its own when an agent reaches ``max_iter`` and reports no sign of it
in the crew's output, so the driver cannot tell that run from a finished one: it maps to
``end_turn``, and the step-limit case is skipped.
"""

from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence

import pytest

from .._agent_answer_kit import AgentAnswerContract, Invoker, Run, MEDIA_TOOL, scripted

_NODES_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes'


def _drop_crewai_node_modules() -> None:
    """Forget the node's modules, which another test may have imported against its own stubs."""
    for name in [n for n in sys.modules if n == 'agent_crewai' or n.startswith('agent_crewai.')]:
        del sys.modules[name]


@pytest.fixture(scope='module')
def crew():
    """The CrewAgent driver class, the kickoff runner and CrewAI's sequential process, imported for real."""
    os.environ.setdefault('CREWAI_DISABLE_TELEMETRY', 'true')
    os.environ.setdefault('OTEL_SDK_DISABLED', 'true')
    crewai = pytest.importorskip('crewai', reason='crewai is not installed')
    pytest.importorskip('ai.common.agent', reason='needs the engine Python: ./builder nodes:test')
    process = importlib.import_module('rocketlib.process')

    added = str(_NODES_DIR) not in sys.path
    if added:
        sys.path.insert(0, str(_NODES_DIR))
    _drop_crewai_node_modules()
    try:
        agent_module = importlib.import_module('agent_crewai.crewai_agent.agent')
        runner_module = importlib.import_module('agent_crewai.crewai_runner')
        yield SimpleNamespace(
            CrewAgent=agent_module.CrewAgent,
            runner=runner_module.CrewRunner(process.ProcessApi()),
            sequential=crewai.Process.sequential,
        )
    finally:
        _drop_crewai_node_modules()
        if added:
            sys.path.remove(str(_NODES_DIR))


class TestCrewAIAnswer(AgentAnswerContract):
    """The answer contract, against the CrewAI agent driver."""

    NO_LIMIT = 'CrewAI forces its own final answer at max_iter and reports no sign of it, so the run is end_turn'

    @pytest.fixture(autouse=True)
    def _crew(self, crew: Any) -> None:
        """The CrewAI pieces."""
        self.crew = crew

    def run(
        self,
        replies: Sequence[Any],
        *,
        question: Any = None,
        settings: Optional[Dict[str, Any]] = None,
        tools: Any = None,
    ) -> Run:
        """Run the real driver, its crew kicked off on the node's runner, with the host model scripted."""
        # Built without __init__, which needs an engine IGlobal and its config
        driver = self.crew.CrewAgent.__new__(self.crew.CrewAgent)
        driver._iGlobal = SimpleNamespace(_kickoff_runner=self.crew.runner)
        driver._process = self.crew.sequential
        prompts: List[Any] = []
        driver.call_llm = scripted(replies, prompts)

        invoker = Invoker(settings=settings, tools=tools)
        payload = driver.run_agent(invoker, question if question is not None else self.question())
        return Run(payload, prompts, invoker)

    def call(self, prompt: str) -> Any:
        """A ReAct step that calls the media tool."""
        return f'Thought: I should draw it.\nAction: {MEDIA_TOOL}\nAction Input: {json.dumps({"prompt": prompt})}'

    def final(self, answer: str) -> Any:
        """A ReAct step that gives the final answer."""
        return f'Thought: I now know the final answer\nFinal Answer: {answer}'
