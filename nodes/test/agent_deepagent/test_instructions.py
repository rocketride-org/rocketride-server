# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Deep Agent sends its instructions to the model once.

``AgentBase.run_agent`` puts the node's instructions on the question unless the driver says it
places them itself. The Deep Agent adds them to the system prompt, which stays when the library
summarizes a long conversation, so the question must not repeat them.
"""

from __future__ import annotations

import asyncio
import sys
import types
from types import SimpleNamespace
from typing import Any, Dict

import pytest

from .._real_langchain import DEEPAGENT_SYMBOLS, load_adapter, real_langchain_or_skip

RULE = 'Always answer in French.'


@pytest.fixture(scope='module')
def adapter():
    """Load the Deep Agent adapter with real LangChain types and restore the original modules afterward."""
    restore = real_langchain_or_skip()
    yield load_adapter('agent_deepagent/deepagent.py', '_agent_deepagent_instructions', DEEPAGENT_SYMBOLS)
    restore()


@pytest.mark.parametrize('base', ['', 'You run the order desk.'])
def test_instructions_reach_the_model_once(adapter, monkeypatch, base):
    """Verify that Deep Agent includes the instructions once in the system prompt."""
    sent: Dict[str, Any] = {}

    class _Graph:
        async def ainvoke(self, state: Dict[str, Any], config: Any = None) -> Dict[str, Any]:
            sent['user'] = state['messages'][0].content
            return {'messages': [SimpleNamespace(content='Bonjour')]}

    def create_deep_agent(**kwargs: Any) -> _Graph:
        sent['system'] = kwargs['system_prompt']
        return _Graph()

    library = types.ModuleType('deepagents')
    library.create_deep_agent = create_deep_agent
    monkeypatch.setitem(sys.modules, 'deepagents', library)
    monkeypatch.setattr(adapter, '_build_deepagent_llm', lambda *a, **k: None)
    monkeypatch.setattr(adapter, '_build_deepagent_tools', lambda *a, **k: [])
    monkeypatch.setattr(adapter, '_run_on_own_pool', lambda process, run: asyncio.run(run))

    driver = adapter.DeepAgentDriver.__new__(adapter.DeepAgentDriver)
    for name, value in {
        '_process': None,
        'sendSSE': lambda *a, **k: None,
        'system_prompt_of': lambda invoker: base,
        'instructions_of': lambda invoker: [RULE],
        '_collect_subagents': lambda context: [],
    }.items():
        monkeypatch.setattr(driver, name, value, raising=False)
    # What run_agent hands the driver: the prompt holds the instructions unless the driver places them itself
    on_question = getattr(driver, 'INSTRUCTIONS_ON_QUESTION', True)
    question = SimpleNamespace(getPrompt=lambda: f'{RULE if on_question else ""}\n\nWhere is order 7?')

    answer, _ = driver._run(context=SimpleNamespace(invoker=None, tools=SimpleNamespace(list=[])), question=question)

    assert answer == 'Bonjour'
    assert sent['system'].count(RULE) == 1
    assert sent['system'].startswith(base)
    assert RULE not in sent['user']
