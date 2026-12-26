# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The Wave agent returns the same Answer an LLM node does.

The cases are ``AgentAnswerContract``'s (``nodes/test/_agent_answer_kit.py``), run here against the
real ``RocketRideDriver`` through ``AgentBase.run_agent``. The planner's model is scripted: a reply
that calls the media tool is ``{"tool_calls": [...]}``, a final answer is ``{"done": true, "answer": ...}``
with the list of items as the answer's value, as the Answer Format instruction asks. The step limit is
``max_waves``: the run then answers through the synthesis fallback, which maps to ``max_tokens``.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List, Optional, Sequence

import pytest


def _kit() -> Any:
    """The shared contract, loaded by path: this directory is not a package."""
    name = '_agent_answer_kit'
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).resolve().parents[1] / f'{name}.py')
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


kit = _kit()


class TestWaveAnswer(kit.AgentAnswerContract):
    """The answer contract, against the Wave driver."""

    @pytest.fixture(autouse=True)
    def _modules(self, wave: Any) -> None:
        """The Wave node's modules, from the conftest fixture."""
        self.wave = wave

    def run(self, replies: Sequence[Any], *, question: Any = None, settings: Optional[Dict[str, Any]] = None) -> Any:
        """Run the real driver with the planner's model (and the fallback's) scripted."""
        from rocketlib import IGlobalBase

        iglobal = IGlobalBase()
        iglobal.glb = SimpleNamespace(logicalType='rocketride.agent_rocketride', connConfig={})
        driver = self.wave.rocketride_agent.RocketRideDriver(iglobal, process=iglobal.process)
        prompts: List[Any] = []
        ask = kit.scripted(replies, prompts)
        driver.call_llm = ask
        driver.call_llm_json = ask

        invoker = kit.Invoker(memory=kit.Memory(), settings=settings)
        payload = driver.run_agent(invoker, question if question is not None else self.question())
        return kit.Run(payload, prompts, invoker)

    def call(self, prompt: str) -> Any:
        """One planning step that calls the media tool."""
        return {'thought': 'Drawing it.', 'tool_calls': [{'tool': kit.MEDIA_TOOL, 'args': {'prompt': prompt}}]}

    def final(self, answer: str) -> Any:
        """The final planning reply; an answer written as JSON is the answer's value itself."""
        try:
            value: Any = json.loads(answer)
        except ValueError:
            value = answer
        return {'thought': 'Done.', 'done': True, 'answer': value}

    def limit_replies(self) -> Optional[List[Any]]:
        """One step allowed: the tool runs, the waves run out, the fallback answers."""
        return [self.call('a tiger'), 'I could draw only part of it: a tiger.']

    def limit_settings(self) -> Optional[Dict[str, Any]]:
        """The run's loop bound."""
        return {'max_waves': 1}

    def test_the_step_limit_stops_with_max_tokens(self) -> None:
        """max_waves reached: the fallback answers, and the Answer says max_tokens."""
        run = self.run(self.limit_replies(), settings=self.limit_settings())

        assert run.answer.error is None
        assert run.answer.stopReason == 'max_tokens'
        assert run.payload['meta']['stop_reason'] == 'max_waves'
        assert run.answer.getText() == 'I could draw only part of it: a tiger.'

    def test_memory_refs_are_filled_in_inside_a_listed_text_item(self) -> None:
        """The answer's memory refs still resolve when the answer is the list."""
        listed = [{'type': 'text', 'text': 'Result: {{memory.ref:wave-0.r0:json:answer[0].type}}'}]

        run = self.run([self.call('a tiger'), self.final(json.dumps(listed))])

        assert run.types == ['text']
        assert 'image' in run.answer.getText()
        assert '{{memory.ref' not in run.answer.getText()
