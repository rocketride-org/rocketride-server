# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The ReAct loop of ``agent_llamaindex/llamaindex.py`` (#3856).

Runs the real ``LlamaIndexDriver._run`` against the real llama-index formatter and
parser; only the host channels (``call_llm``, ``call_tool``, ``sendSSE``) are scripted.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List

import pytest

pytest.importorskip('llama_index.core')

_SRC = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'agent_llamaindex' / 'llamaindex.py'


def _load_driver_module():
    spec = importlib.util.spec_from_file_location('_agent_llamaindex_driver_under_test', _SRC)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


li = _load_driver_module()


class _Question:
    def getPrompt(self) -> str:
        return 'What does the page say?'


def _run(replies: List[str], tool_result: Any = 'ok'):
    """Run the loop with scripted LLM replies; return (answer, stack, prompts, tool calls)."""
    prompts: List[str] = []
    tool_calls: List[str] = []
    driver = li.LlamaIndexDriver.__new__(li.LlamaIndexDriver)
    it = iter(replies)

    def call_llm(context, prompt, stop_words=None):
        prompts.append(prompt)
        return next(it)

    def call_tool(context, name, args):
        tool_calls.append(name)
        return tool_result

    driver.call_llm = call_llm
    driver.call_tool = call_tool
    driver.sendSSE = lambda *a, **k: None
    context = SimpleNamespace(tools=SimpleNamespace(list=[{'name': 'search', 'description': 'Search the web'}]))
    answer, trace = driver._run(context=context, question=_Question())
    return answer, trace['steps'], prompts, tool_calls


_VALID_CALL = 'Thought: I need to search\nAction: search\nAction Input: {"q": "x"}'


def test_broken_tool_call_is_sent_back_and_the_loop_goes_on():
    answer, _, prompts, tool_calls = _run(
        ['Thought: I need to search\nAction: search', _VALID_CALL, 'Thought: done\nAnswer: found it'],
    )
    assert answer == 'found it'
    assert tool_calls == ['search']
    assert len(prompts) == 3
    assert 'Error while parsing the output' in prompts[1]


def test_plain_prose_is_still_the_answer():
    answer, _, prompts, tool_calls = _run(['The page says hello.'])
    assert answer == 'The page says hello.'
    assert len(prompts) == 1 and tool_calls == []


def test_large_tool_results_are_capped_in_later_prompts():
    body = 'x' * 1_000_000
    answer, stack, prompts, _ = _run(
        [_VALID_CALL, _VALID_CALL, _VALID_CALL, 'Thought: done\nAnswer: ok'],
        tool_result=body,
    )
    assert answer == 'ok'
    assert len(prompts) == 4
    # Three observations, each cut to the cap plus its note.
    assert len(prompts[-1]) < len(prompts[0]) + 3 * (li._MAX_OBSERVATION_CHARS + 500)
    assert prompts[-1].count('(truncated, 994000 more characters)') == 3
    # The stack keeps the whole result.
    assert stack[0]['observation'] == body


def test_a_long_rejected_reply_is_capped_in_the_format_error():
    """The parser's error quotes the whole reply; the observation keeps the cap and the format instructions."""
    rejected = 'Thought: ' + 'y' * 7000 + '\nAction: search'
    _, _, prompts, _ = _run([rejected, 'Thought: done\nAnswer: ok'])

    assert 'more characters)' in prompts[1]
    assert '"Action Input:"' in prompts[1]
    assert len(prompts[1]) < len(prompts[0]) + li._MAX_OBSERVATION_CHARS + 500
