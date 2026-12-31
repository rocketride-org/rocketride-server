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


def _run(replies: List[str], tool_result: Any = 'ok', settings: Any = None):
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
    if settings is not None:
        context.invoker = SimpleNamespace(settings=settings)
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
    assert prompts[-1].count('(truncated, 994000 more characters that you cannot read;') == 3
    assert 'call the tool again for a smaller result' in prompts[-1]
    # The stack keeps the whole result.
    assert stack[0]['observation'] == body


def test_a_long_rejected_reply_is_capped_in_the_format_error():
    """The parser's error quotes the whole reply; the observation keeps the cap and the format instructions."""
    rejected = 'Thought: ' + 'y' * 7000 + '\nAction: search'
    _, _, prompts, _ = _run([rejected, 'Thought: done\nAnswer: ok'])

    assert 'more characters that you cannot read; keep the reply short)' in prompts[1]
    assert '"Action Input:"' in prompts[1]
    assert len(prompts[1]) < len(prompts[0]) + li._MAX_OBSERVATION_CHARS + 500


def test_the_tool_result_limit_is_a_node_setting():
    body = 'x' * 50_000
    _, _, prompts, _ = _run(
        [_VALID_CALL, 'Thought: done\nAnswer: ok'], tool_result=body, settings={'max_observation_chars': 20_000}
    )
    assert '(truncated, 30000 more characters' in prompts[1]


@pytest.mark.parametrize('value', [None, 0, -5, 'many'])
def test_an_unset_or_invalid_limit_keeps_the_default(value):
    _, _, prompts, _ = _run(
        [_VALID_CALL, 'Thought: done\nAnswer: ok'], tool_result='x' * 10_000, settings={'max_observation_chars': value}
    )
    assert f'(truncated, {10_000 - li._MAX_OBSERVATION_CHARS} more characters' in prompts[1]


@pytest.mark.parametrize(
    'reply, answer',
    [
        ('Thought: The capital of France is Paris.', 'The capital of France is Paris.'),
        ('Answer: Paris.', 'Answer: Paris.'),
        ('Join our club!\nGreat deals.\nCall to Action: Sign up today!', None),
    ],
)
def test_an_answer_the_parser_rejects_three_times_is_still_the_answer(reply, answer):
    """The parser rejects these, yet they hold no call: the third one in a row is the answer, not lost."""
    result, _, prompts, tool_calls = _run([reply] * 10)

    assert result == (answer or reply)
    assert len(prompts) == 3 and tool_calls == []


def test_a_broken_tool_call_is_never_the_answer():
    """A reply with an "Action:" line is a call: it goes back every time, and the loop runs out."""
    result, _, prompts, tool_calls = _run(['Thought: I need to search\nAction: search'] * 10)

    assert result == 'Agent stopped after reaching the maximum number of reasoning steps.'
    assert len(prompts) == 10 and tool_calls == []


def test_only_rejections_in_a_row_count():
    """A good step in between starts the count again."""
    rejected = 'Thought: still thinking'
    result, _, prompts, tool_calls = _run([rejected, rejected, _VALID_CALL, rejected, rejected, rejected])

    assert tool_calls == ['search']
    assert result == 'still thinking'
    assert len(prompts) == 6
