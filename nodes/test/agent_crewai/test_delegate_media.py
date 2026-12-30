# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""A file a crew member's tool made is in the CrewAI manager's answer.

The manager's own tools decide nothing when the media tool is a crew member's: the file the
delegate's tool made, which every delegate's context shares with the run, is kept in the manager's
answer. The manager also names each crew member's tools to the base (``CrewManager.file_tools``),
which is what offers ``get_file`` to the run.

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

from .._agent_answer_kit import (
    Delegate,
    DelegatingLane,
    Invoker,
    NoTools,
    Run,
    delegate_context,
    draw_on_delegate,
    image,
    made,
    text,
)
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


class _Model:
    """A model channel that records the media each request carried, and answers ``ok``."""

    def __init__(self) -> None:
        self.carried: List[List[str]] = []

    def invoke(self, ask: Any) -> Any:
        from ai.common.schema import Answer, is_media_item

        self.carried.append([item.value.path for item in ask.question.items if is_media_item(item)])
        answer = Answer()
        answer.setAnswer('ok')
        return answer


def test_a_crew_member_that_was_never_sent_the_questions_picture_gets_it_by_asking(manager_class):
    """
    The manager's first request took the question's picture; the crew member that takes over can ask for it.

    The crew's kickoff is stood in for. The crew member's context is built as the manager builds one, its
    tools passed through the manager's ``run_tools``: it is told of ``get_file``, and the file it asks for
    goes with its own next request, not the manager's.
    """
    from ai.common.agent._internal.host import FILE_TOOL
    from ai.common.schema import ImageItem, MediaValue

    picture = '.tmp/question.png'
    manager_model, member_model = _Model(), _Model()
    told: List[List[str]] = []

    class _Crew(manager_class):
        def _run(self, *, context: Any, question: Any) -> Any:
            self.call_llm(context, 'Plan the work.')
            for d in self._describe_delegates(context):
                member = delegate_context(self, context, d.invoke, llm=member_model)
                told.append([tool['name'] for tool in member.tools.list])
                self.call_llm(member, 'Describe the picture.')
                self.call_tool(member, FILE_TOOL, {'path': picture})
                self.call_llm(context, 'Anything else?')
                self.call_llm(member, 'Describe the picture.')
            return 'A tiger.', None

    invoker = _manager_invoker(NoTools())
    invoker._agent_host.llm = manager_model
    question = _question()
    question.addItem(ImageItem(value=MediaValue(mimeType='image/png', path=picture)))

    _Crew.__new__(_Crew).run_agent(invoker, question)

    assert told and told[0][-1] == FILE_TOOL
    assert member_model.carried == [[], [picture]]
    assert manager_model.carried == [[picture], []]


def test_with_a_media_tool_of_its_own_the_manager_does_not_describe_its_crew_to_decide(manager_class):
    """The manager's own media tool decides: the crew is described once, by the run, not again for the format."""
    questions: List[Any] = []
    invoker = _manager_invoker()

    payload = _manager(manager_class, json.dumps([image(made(1))]), questions).run_agent(invoker, _question())

    assert Run(payload, [], invoker).media_paths == [made(1)]
    assert invoker.instance.described == ['painter']


def _two_painters_unsynthesized(manager_class: Any, synthesis: Any) -> Any:
    """
    The real manager whose two crew members each draw once and answer with their list; then its synthesis.

    The crew's kickoff is stood in for: each crew member draws through its own context and its task's output
    is its list of items. The manager then runs its real synthesis (``_synthesize_delegate_findings``, its model
    being ``synthesis``) and its real fallback (``_finalize_answer``).
    """
    from types import SimpleNamespace

    module = sys.modules[manager_class.__module__]

    class _Crew(manager_class):
        def _run(self, *, context: Any, question: Any) -> Any:
            outputs, tasks = [], []
            for n, d in enumerate(self._describe_delegates(context), start=1):
                draw_on_delegate(self, context, d.invoke)
                listed = [text(f'Picture {n}:'), image(made(n))]
                outputs.append(SimpleNamespace(raw=json.dumps(listed)))
                tasks.append(SimpleNamespace(agent=SimpleNamespace(role=d.role)))
            findings, final = self._synthesize_delegate_findings(
                context=context, tasks_out=outputs, sub_tasks=tasks, manager_backstory='', manager_goal=''
            )
            return module._finalize_answer(findings, final, None), None

    driver = _Crew.__new__(_Crew)
    driver.call_llm = synthesis
    return driver


def _two_painters_invoker() -> Invoker:
    """A manager with no media tool and two crew members wired to one image node."""
    from rocketlib.types import IInvokeCrew

    shared = Delegate().tools
    painters = {'painter_a': Delegate(shared), 'painter_b': Delegate(shared)}

    def describe(node_id: str, delegate: Delegate) -> Any:
        return IInvokeCrew.DescribeResponse(role=node_id, task_description='', node_id=node_id, invoke=delegate)

    invoker = Invoker(tools=NoTools())
    invoker.instance = DelegatingLane('crewai', painters, describe)
    return invoker


def _synthesis_raises(*_args: Any, **_kwargs: Any) -> str:
    """The manager's synthesis call failing, as a provider hiccup does."""
    raise RuntimeError('provider hiccup')


@pytest.mark.parametrize('synthesis', [_synthesis_raises, lambda *a, **kw: ''], ids=['raises', 'empty'])
def test_with_no_synthesis_the_crew_members_items_are_the_answer_in_order(manager_class, synthesis):
    """Synthesis failed or said nothing: each crew member's list, under its role, is the answer, its files kept."""
    invoker = _two_painters_invoker()

    payload = _two_painters_unsynthesized(manager_class, synthesis).run_agent(invoker, _question())

    run = Run(payload, [], invoker)
    assert run.answer.error is None
    assert run.media_paths == [made(1), made(2)]
    assert run.types == ['text', 'text', 'image', 'text', 'text', 'image']
    assert run.answer.getText() == '### painter_a\nPicture 1:\n\n### painter_b\nPicture 2:'
