# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A file a sub-agent's tool made is in the Deep Agent's answer.

The orchestrator's own tools decide nothing when the media tool is a sub-agent's: the file the
sub-agent's tool made, which every sub-agent's context shares with the run, is kept in the
orchestrator's answer. The driver also names each sub-agent's tools to the base
(``DeepAgentDriver.file_tools``), which is what offers ``get_file`` to the run.

The real ``DeepAgentDriver`` runs through ``AgentBase.run_agent``, with its real describe fan-out and
each sub-agent's real tool discovery (``AgentHostServices.Tools``). ``deepagents`` is not installed
with the engine, so the agent graph is stood in for by a ``_run`` that does what a sub-agent does:
it calls its media tool through a context sharing the run's files, and the orchestrator gives its reply.
"""

from __future__ import annotations

import json
from typing import Any, List

import pytest

from .._agent_answer_kit import Delegate, DelegatingLane, Invoker, NoTools, Run, draw_on_delegate, image, made, text
from .._real_langchain import DEEPAGENT_SYMBOLS, load_adapter


@pytest.fixture(scope='module')
def driver_class() -> Any:
    """The real DeepAgentDriver, loaded by file path; ``deepagents`` is needed only once an agent graph is built."""
    module = load_adapter('agent_deepagent/deepagent.py', '_agent_deepagent_delegate_media', DEEPAGENT_SYMBOLS)
    if not hasattr(module.DeepAgentDriver, 'run_agent'):
        pytest.skip('the engine ai package is not importable')
    return module.DeepAgentDriver


def _sub_agent(node_id: str, delegate: Delegate) -> Any:
    """A sub-agent's describe answer, carrying its own instance as ``invoke``."""
    from rocketlib.types import IInvokeDeepagent

    return IInvokeDeepagent.DescribeResponse(name=node_id, node_id=node_id, invoke=delegate)


def _orchestrator(driver_class: Any, reply: str, questions: List[Any]) -> Any:
    """The real driver, its agent graph stood in for by each sub-agent drawing once, then ``reply``."""

    class _Graph(driver_class):
        def _run(self, *, context: Any, question: Any) -> Any:
            questions.append(question)
            for _node_id, descriptors in self._describe_subagents(context):
                for d in descriptors:
                    draw_on_delegate(self, context, d.invoke)
            return reply, None

    return _Graph.__new__(_Graph)


def _orchestrator_invoker(tools: Any = None) -> Invoker:
    """An orchestrator's instance with one sub-agent, ``painter``, whose tool makes images."""
    invoker = Invoker(tools=tools)
    invoker.instance = DelegatingLane('deepagent', {'painter': Delegate()}, _sub_agent)
    return invoker


def _question() -> Any:
    """The caller's question."""
    from ai.common.schema import Question

    question = Question()
    question.addQuestion('Draw a tiger.')
    return question


def test_a_file_a_sub_agents_tool_made_is_in_the_orchestrators_answer(driver_class):
    """No media tool on the orchestrator, one on its sub-agent: the list is asked for, and its image is kept."""
    questions: List[Any] = []
    reply = json.dumps([text('Here is the tiger.'), image(made(1))])
    invoker = _orchestrator_invoker(NoTools())

    payload = _orchestrator(driver_class, reply, questions).run_agent(invoker, _question())

    run = Run(payload, [], invoker)
    assert run.types == ['text', 'image']
    assert run.media_paths == [made(1)]
    assert [i.subtitle for i in questions[0].instructions] == ['Answer Format']


def test_with_a_media_tool_of_its_own_the_orchestrator_does_not_describe_its_sub_agents_to_decide(driver_class):
    """The orchestrator's own media tool decides: the sub-agents are described once, by the run, not for the format."""
    questions: List[Any] = []
    invoker = _orchestrator_invoker()

    payload = _orchestrator(driver_class, json.dumps([image(made(1))]), questions).run_agent(invoker, _question())

    assert Run(payload, [], invoker).media_paths == [made(1)]
    assert invoker.instance.described == ['painter']
