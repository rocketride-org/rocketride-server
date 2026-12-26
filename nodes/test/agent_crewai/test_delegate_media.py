# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A file a crew member's tool made is in the CrewAI manager's answer.

The manager's own tools decide nothing when the media tool is a crew member's: the manager names
each crew member's tools to the base (``CrewManager.answer_tools``), so its final reply is asked for,
and read, as the list of items, and the file the delegate's tool made, which every delegate's
context shares with the run, is kept.

The real ``CrewManager`` runs through ``AgentBase.run_agent``, with its real describe fan-out and
each crew member's real tool discovery (``AgentHostServices.Tools``). CrewAI is not installed with
the engine, so the crew's kickoff is stood in for by a ``_run`` that does what a crew member does:
it calls its media tool through a context sharing the run's files, and the manager gives its reply.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from typing import Any, List

import pytest

from .._agent_answer_kit import Delegate, DelegatingLane, Invoker, NoTools, Run, draw_on_delegate, image, made, text
from .test_structured_answer import _drop_crewai_node_modules

_NODES_DIR = Path(__file__).resolve().parents[2] / 'src' / 'nodes'


@pytest.fixture(scope='module')
def manager_class() -> Any:
    """The real CrewManager, imported from the node's source; no CrewAI is needed until a crew is kicked off."""
    pytest.importorskip('ai.common.agent', reason='needs the engine Python: ./builder nodes:test')
    added = str(_NODES_DIR) not in sys.path
    if added:
        sys.path.insert(0, str(_NODES_DIR))
    # Another module's copies, imported against its own stubs, are set aside and put back afterwards
    saved = {name: sys.modules[name] for name in list(sys.modules) if name.partition('.')[0] == 'agent_crewai'}
    _drop_crewai_node_modules()
    try:
        yield importlib.import_module('agent_crewai.crewai_manager.manager').CrewManager
    finally:
        _drop_crewai_node_modules()
        sys.modules.update(saved)
        if added:
            sys.path.remove(str(_NODES_DIR))


def _crew_member(node_id: str, delegate: Delegate) -> Any:
    """A crew member's describe answer, carrying its own instance as ``invoke``."""
    from rocketlib.types import IInvokeCrew

    return IInvokeCrew.DescribeResponse(role='Painter', task_description='', node_id=node_id, invoke=delegate)


def _manager(manager_class: Any, reply: str, questions: List[Any]) -> Any:
    """The real manager, its crew's kickoff stood in for by each crew member drawing once, then ``reply``."""

    class _Crew(manager_class):
        def _run(self, *, context: Any, question: Any) -> Any:
            questions.append(question)
            for d in self._describe_delegates(context):
                draw_on_delegate(self, context, d.invoke)
            return reply, None

    return _Crew.__new__(_Crew)


def _manager_invoker(tools: Any = None) -> Invoker:
    """A manager's instance with one crew member, ``painter``, whose tool makes images."""
    invoker = Invoker(tools=tools)
    invoker.instance = DelegatingLane('crewai', {'painter': Delegate()}, _crew_member)
    return invoker


def _question() -> Any:
    """The caller's question."""
    from ai.common.schema import Question

    question = Question()
    question.addQuestion('Draw a tiger.')
    return question


def test_a_file_a_crew_members_tool_made_is_in_the_managers_answer(manager_class):
    """No media tool on the manager, one on its crew member: the list is asked for, and its image is kept."""
    questions: List[Any] = []
    reply = json.dumps([text('Here is the tiger.'), image(made(1))])
    invoker = _manager_invoker(NoTools())

    payload = _manager(manager_class, reply, questions).run_agent(invoker, _question())

    run = Run(payload, [], invoker)
    assert run.types == ['text', 'image']
    assert run.media_paths == [made(1)]
    assert [i.subtitle for i in questions[0].instructions] == ['Answer Format']


def test_with_a_media_tool_of_its_own_the_manager_does_not_describe_its_crew_to_decide(manager_class):
    """The manager's own media tool decides: the crew is described once, by the run, not again for the format."""
    questions: List[Any] = []
    invoker = _manager_invoker()

    payload = _manager(manager_class, json.dumps([image(made(1))]), questions).run_agent(invoker, _question())

    assert Run(payload, [], invoker).media_paths == [made(1)]
    assert invoker.instance.described == ['painter']
