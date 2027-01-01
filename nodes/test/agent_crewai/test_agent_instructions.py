# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The standalone CrewAI Agent sends its instructions to the model once.

``AgentBase.run_agent`` puts the node's instructions on the question unless the driver says it
places them itself. The standalone Agent adds them to the backstory, which CrewAI keeps in the
system prompt when it summarizes a long conversation, so the task must not repeat them.
"""

from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

_NODES_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes'
RULE = 'Always answer in French.'


class _Recorded:
    """Stands in for crewai's Agent, Task and Crew: keeps the keywords it was built with."""

    def __init__(self, **kwargs: Any):
        self.kwargs = kwargs

    def akickoff(self) -> None:
        return None


@pytest.fixture
def crew_agent(monkeypatch):
    """Import the driver against stubs of the engine and crewai; every module is put back afterwards."""

    class AgentBase:
        def __init__(self, *args: Any, **kwargs: Any):
            pass

        @staticmethod
        def instructions_of(invoker: Any) -> list:
            return list(invoker.settings.instructions)

        def sendSSE(self, *args: Any, **kwargs: Any) -> None:
            pass

    built: dict = {}

    def recorder(name: str):
        return lambda **kwargs: built.setdefault(name, _Recorded(**kwargs))

    stubs = {
        'rocketlib': {'ToolDescriptor': dict, 'debug': lambda *a, **k: None},
        'crewai': {name: recorder(name) for name in ('Agent', 'Task', 'Crew')},
        'ai': {},
        'ai.common': {},
        'ai.common.agent': {'AgentBase': AgentBase, 'AgentContext': object},
        'ai.common.agent.types': {'AgentRunResult': object},
        'ai.common.schema': {'Question': object},
        'ai.common.utils': {'safe_str': lambda v: '' if v is None else str(v)},
    }
    for name, attrs in stubs.items():
        module = types.ModuleType(name)
        module.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, module)
    # Bare packages: their own __init__ files import the engine-facing classes
    for name, folder in (
        ('crew_under_test', 'agent_crewai'),
        ('crew_under_test.crewai_agent', 'agent_crewai/crewai_agent'),
    ):
        package = types.ModuleType(name)
        package.__path__ = [str(_NODES_DIR / folder)]
        monkeypatch.setitem(sys.modules, name, package)
    driver = importlib.import_module('crew_under_test.crewai_agent.agent').CrewAgent
    yield driver, built
    for name in [n for n in sys.modules if n.startswith('crew_under_test.')]:
        del sys.modules[name]


@pytest.mark.parametrize('task_description', ['', 'Look up the order.'])
@pytest.mark.parametrize('backstory', ['', 'You run the order desk.'])
def test_instructions_reach_crewai_once(crew_agent, task_description, backstory):
    """Verify that CrewAI receives node instructions once across task and backstory settings."""
    driver, built = crew_agent
    agent = driver.__new__(driver)
    agent._process = 'sequential'
    agent._iGlobal = SimpleNamespace(_kickoff_runner=SimpleNamespace(submit=lambda context, coro: 'Bonjour'))
    agent._build_crew_llm = lambda context, role: None
    agent._build_crew_tools = lambda context, descriptors: []
    settings = SimpleNamespace(
        role='',
        goal='',
        expected_output='',
        task_description=task_description,
        backstory=backstory,
        instructions=[RULE],
    )
    context = SimpleNamespace(
        run_id='r1', invoker=SimpleNamespace(settings=settings), tools=SimpleNamespace(list=[]), llm=None
    )
    # What run_agent hands the driver: the prompt holds the instructions unless the driver places them itself
    on_question = getattr(agent, 'INSTRUCTIONS_ON_QUESTION', True)
    question = SimpleNamespace(getPrompt=lambda: f'{RULE if on_question else ""}\n\nWhere is order 7?')

    answer, _ = agent._run(context=context, question=question)

    assert answer == 'Bonjour'
    assert built['Agent'].kwargs['backstory'].count(RULE) == 1
    assert built['Agent'].kwargs['backstory'].startswith(backstory or driver._DEFAULT_BACKSTORY)
    assert RULE not in built['Task'].kwargs['description']
