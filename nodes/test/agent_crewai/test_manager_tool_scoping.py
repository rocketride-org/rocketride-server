# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Network-free unit tests for the hierarchical manager's tool isolation.

The CRM Manager prompt declares a strict tool split -- Deal Desk owns deals,
Accounts & Identity owns search, Activity & Comms owns notes -- and states the
manager itself holds no CRM tools. A pipeline trace showed the opposite: the
manager's own system prompt listed every ``tool_pipedrive_*`` tool and it called
Pipedrive directly rather than delegating.

That is not a wiring mistake. It is CrewAI, in three steps:

1. ``crewai/task.py`` ``check_tools`` is an ``@model_validator(mode='after')``
   that copies ``self.agent.tools`` into ``self.tools`` whenever ``self.tools``
   is falsy. Every Task we build with ``agent=<delegate>`` therefore acquires
   that delegate's toolset, even though we never pass ``tools=``.
2. ``crewai/crews/utils.py`` resolves the toolset for a task as
   ``task.tools or agent_to_use.tools or []``.
3. ``crewai/crew.py`` ``Crew._get_agent_to_use`` returns ``self.manager_agent``
   for ``Process.hierarchical``.

Composed: the manager executes each task carrying the *delegate's* tools.

The fix in ``crewai_manager/manager.py`` overwrites ``task_obj.tools`` after the
Task is constructed. It cannot be done by passing ``tools=[]``, because
``check_tools`` runs after ``__init__`` and reads the empty list as "unset".

That same assignment carries the manager's OWN ``tool`` channel, because a fourth
rule closes the obvious alternative:

4. ``crewai/crew.py`` ``Crew._create_manager_agent`` -- reached from
   ``akickoff() -> _arun_hierarchical_process()`` -- rejects a supplied
   ``manager_agent`` that carries tools, raising
   ``Exception("Manager agent should not have tools")``. Only the wired case
   trips it, which is how it reached ``develop``.

Reproduced against both bounds of the ``crewai>=1.14.1,<2`` pin: 1.14.1
(crew.py:1352) and 1.15.21 (crew.py:1532).

SCOPE: these tests do not import the real crewai. The built bundle at
``dist/server/lib/site-packages`` pulls ``pywin32``, which is absent from the
test environment, so an end-to-end assertion is not available here. What follows
pins that the manager source still performs the overwrite, from the manager's own
channel, and still builds the manager Agent without tools. Line references are
given so a CrewAI upgrade can be re-verified by hand against the vendored source.
"""

from __future__ import annotations

from pathlib import Path

_MANAGER_SRC = (
    Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'agent_crewai' / 'crewai_manager' / 'manager.py'
).read_text(encoding='utf-8')


# ---------------------------------------------------------------------------
# Our side of the contract
# ---------------------------------------------------------------------------


class TestManagerSourceOverwritesTaskTools:
    """A source guard: the overwrite is a one-liner that is easy to drop in a refactor.

    The construction loop lives inline in ``CrewManager.run_agent`` and needs the
    engine's invoke seams to execute, so this asserts on the source rather than on
    behaviour. If that loop is ever extracted into a helper, replace this with a
    real call.
    """

    def test_task_tools_are_overwritten_with_the_managers_channel(self):
        """A copy per task, so no two tasks share one mutable toolset."""
        assert 'task_obj.tools = list(manager_tools)' in _MANAGER_SRC

    def test_the_manager_agent_is_built_without_tools(self):
        """The regression guard for this fix.

        ``Crew._create_manager_agent`` raises on a supplied manager_agent that
        carries tools, so a ``tools=`` kwarg here breaks every run that wires the
        port. ``TestManagerAgentMustNotCarryTools`` pins the CrewAI side; this
        pins ours.
        """
        start = _MANAGER_SRC.index('manager_agent = Agent(')
        block = _MANAGER_SRC[start : _MANAGER_SRC.index(')', _MANAGER_SRC.index('max_iter', start))]
        assert 'tools=' not in block, 'manager_agent must be built with no tools'

    def test_the_channel_is_sourced_from_the_managers_own_context(self):
        """Bound to the exact assignment (not a bare 'context.tools.list' substring
        search, which would also match sub_context.tools.list -- the delegates' own
        channel) so the test fails if manager_tools is ever rebound to the wrong
        source.
        """
        assert 'manager_tools = self._build_crew_tools(context, context.tools.list)' in _MANAGER_SRC
