# =============================================================================
# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""A Deep Agent's sub-agents load, and one that cannot load fails the run.

The Subagent's global builds its driver the way the agent's does, with the
node's process API. A sub-agent wired to the agent's ``deepagent`` channel that
does not describe itself, or whose description cannot be built into a delegate,
fails the run with an error naming that sub-agent: an orchestrator that quietly
ran without it would answer as though it had every delegate it was given.

No engine and no network: ``depends`` is a no-op, the sub-agent nodes are fakes
answering the describe fan-out, and ``deepagents`` (not installed with the
engine) is a stand-in carrying only ``SubAgent``.
"""

from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable, List

import pytest

from ai.common.agent import QuestionMedia
from ai.common.agent._internal.host import FILE_TOOL, RunTools

from .._real_langchain import DEEPAGENT_SYMBOLS, load_adapter

_NODES_SRC = Path(__file__).resolve().parents[2] / 'src'


@pytest.fixture
def no_install(monkeypatch):
    """Make ``depends()`` a no-op: the real one would install the node's requirements."""
    monkeypatch.setattr(sys.modules['depends'], 'depends', lambda *a, **kw: None)


@pytest.fixture
def subagent_global(monkeypatch, no_install):
    """The Subagent's IGlobal module, imported from the node package so its relative imports resolve."""
    # nodes/src on the path makes the node a package (`nodes.agent_deepagent...`)
    monkeypatch.syspath_prepend(str(_NODES_SRC))
    return importlib.import_module('nodes.agent_deepagent.deepagent_subagent.IGlobal')


def test_the_subagent_global_builds_its_driver_with_the_process_api(subagent_global):
    """The global's beginGlobal builds the Subagent driver, handing it the node's process API as the agent's global does."""
    from nodes.agent_deepagent.deepagent_subagent.subagent import DeepAgentSubagentDriver

    process = object()

    class _Global(subagent_global.IGlobal):
        """The Subagent's global with the engine's config and process API stood in for."""

        config = SimpleNamespace(node=SimpleNamespace(provider='rocketride.agent_deepagent_subagent', id='research'))

    # The process API is a property of the engine base; the stand-in names the one the driver must get
    _Global.process = process

    glb = _Global()
    glb.beginGlobal()

    assert isinstance(glb.agent, DeepAgentSubagentDriver)
    assert glb.agent._process is process


# ---------------------------------------------------------------------------
# The orchestrator's describe fan-out
# ---------------------------------------------------------------------------


@pytest.fixture(scope='module')
def adapter():
    """The Deep Agent adapter, loaded by file path once per module under the engine stubs it imports against."""
    return load_adapter('agent_deepagent/deepagent.py', '_agent_deepagent_subagents', DEEPAGENT_SYMBOLS)


@pytest.fixture
def deepagents_stand_in(monkeypatch):
    """``deepagents.middleware.subagents.SubAgent`` as a dict maker, the shape the library's TypedDict builds."""
    package = types.ModuleType('deepagents')
    middleware = types.ModuleType('deepagents.middleware')
    subagents = types.ModuleType('deepagents.middleware.subagents')
    subagents.SubAgent = lambda **kw: dict(kw)
    monkeypatch.setitem(sys.modules, 'deepagents', package)
    monkeypatch.setitem(sys.modules, 'deepagents.middleware', middleware)
    monkeypatch.setitem(sys.modules, 'deepagents.middleware.subagents', subagents)


def _orchestrator(
    answers: Callable[[Any, str], None], node_ids: List[str], *, has_a_file: bool = False
) -> SimpleNamespace:
    """
    An orchestrator's context whose ``deepagent`` channel reaches ``node_ids``; ``answers`` plays each sub-agent.

    Args:
        answers: Plays each sub-agent's describe answer.
        node_ids: The sub-agents on the channel.
        has_a_file: The run has a file to fetch (its question carries one), so its tools offer ``get_file``.
    """
    instance = SimpleNamespace(
        getControllerNodeIds=lambda channel: list(node_ids) if channel == 'deepagent' else [],
        invoke=lambda req, component_id: answers(req, component_id),
    )
    return SimpleNamespace(
        invoker=SimpleNamespace(instance=instance),
        # The run's tools channel, as run_agent builds it: no tool of its own here
        tools=RunTools(SimpleNamespace(list=[]), has_a_file),
        run_id='run-1',
        pipe_id=0,
        framework='deepagent',
        started_at='',
        invoked_tools=[],
        # The run's produced files and question media, which each sub-context shares
        media=None,
        question_media=QuestionMedia(),
    )


def _descriptor(name: str) -> SimpleNamespace:
    """A sub-agent's describe answer, carrying its own instance as ``invoke``."""
    return SimpleNamespace(
        name=name,
        description=f'{name} work',
        system_prompt='',
        instructions=[],
        node_id=name,
        invoke=SimpleNamespace(name=name),
    )


def _driver(adapter) -> Any:
    """The orchestrator's driver without its engine global: the fan-out reads only the context."""
    return adapter.DeepAgentDriver.__new__(adapter.DeepAgentDriver)


@pytest.fixture
def delegates(adapter, monkeypatch, deepagents_stand_in):
    """Each described sub-agent builds into a delegate without a real LLM or tool channel."""
    host = importlib.import_module('ai.common.agent._internal.host')
    monkeypatch.setattr(
        host,
        'AgentHostServices',
        lambda invoker: SimpleNamespace(llm=None, tools=SimpleNamespace(list=[]), memory=None),
    )
    monkeypatch.setattr(adapter, 'AgentContext', lambda **kw: SimpleNamespace(**kw))
    monkeypatch.setattr(adapter, '_build_deepagent_llm', lambda driver, context: f'llm:{context.invoker.name}')
    monkeypatch.setattr(adapter, '_build_deepagent_tools', lambda driver, context, descriptors: [])
    return host


def test_every_described_subagent_becomes_a_delegate(adapter, delegates):
    """Each sub-agent on the channel that describes itself is built into a delegate on its own LLM."""

    def answers(req, component_id):
        # Each sub-agent appends its own description, as the Subagent's describe handler does
        req.agents.append(_descriptor(component_id))

    built = _driver(adapter)._collect_subagents(_orchestrator(answers, ['research', 'writer']))

    assert [(d['name'], d['model']) for d in built] == [('research', 'llm:research'), ('writer', 'llm:writer')]


@pytest.mark.parametrize('has_a_file, offered', [(True, [FILE_TOOL]), (False, [])], ids=['a file', 'no file'])
def test_a_subagent_is_offered_the_runs_get_file_when_the_run_has_a_file(
    adapter, delegates, monkeypatch, has_a_file, offered
):
    """
    A sub-agent that takes over was never sent the question's picture: it can ask for it, as the orchestrator can.

    The driver builds each sub-agent's context itself, from the sub-agent's own tools. It passes them through
    the run's ``run_tools``, so the tools the sub-agent's model is told of end with the agent's ``get_file``
    when the run has a file to fetch, and with nothing more when it has none.
    """
    told: dict = {}

    def build_tools(driver, context, descriptors):
        told[context.invoker.name] = [descriptor['name'] for descriptor in descriptors]
        return []

    monkeypatch.setattr(adapter, '_build_deepagent_tools', build_tools)

    def answers(req, component_id):
        req.agents.append(_descriptor(component_id))

    _driver(adapter)._collect_subagents(_orchestrator(answers, ['research', 'writer'], has_a_file=has_a_file))

    assert told == {'research': offered, 'writer': offered}


def test_a_subagent_whose_describe_raises_fails_the_run_naming_it(adapter, delegates):
    """A sub-agent that raises on describe (its global never built a driver) fails the run, by name."""

    def answers(req, component_id):
        # The writer answers; the researcher's node raises, as one whose beginGlobal failed does
        if component_id == 'research':
            raise TypeError("__init__() missing 1 required keyword-only argument: 'process'")
        req.agents.append(_descriptor(component_id))

    with pytest.raises(RuntimeError, match=r"sub-agent research .*TypeError.*'process'"):
        _driver(adapter)._collect_subagents(_orchestrator(answers, ['writer', 'research']))


def test_a_subagent_that_returns_no_description_fails_the_run_naming_it(adapter, delegates):
    """A sub-agent that answers describe with nothing fails the run, by name."""
    with pytest.raises(RuntimeError, match='sub-agent research'):
        _driver(adapter)._collect_subagents(_orchestrator(lambda req, component_id: None, ['research']))


def test_a_subagent_that_cannot_be_built_fails_the_run_naming_it(adapter, delegates, monkeypatch):
    """A described sub-agent whose own channels cannot be wired (no LLM on it) fails the run, by name."""

    def no_llm(invoker):
        # What the host services raise for a sub-agent with no LLM node connected
        raise ValueError('You must have 1, and only 1 llm node connected to your agent')

    monkeypatch.setattr(delegates, 'AgentHostServices', no_llm)

    def answers(req, component_id):
        req.agents.append(_descriptor(component_id))

    with pytest.raises(RuntimeError, match='sub-agent research .*llm node'):
        _driver(adapter)._collect_subagents(_orchestrator(answers, ['research']))
