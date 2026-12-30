# =============================================================================
# MIT License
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

"""
CrewAI Manager driver — hierarchical multi-agent Crew.

Fans out `describe` to all connected `crewai` channel nodes (CrewSubagent
nodes), assembles each into a CrewAI Agent + Task, and kicks off a hierarchical
Crew with this node acting as the manager.

Inherits from `CrewBase` (and therefore from `AgentBase`) but deliberately has
no `describe()` method — managers cannot be used as sub-agents under another
Manager. Cross-Manager nesting is supported via `tool.run_agent` (the agent-as-
tool path), not via the `crewai` channel.
"""

from __future__ import annotations

import json
from typing import Any, Dict, Iterator, List, Tuple

from rocketlib import debug, error, warning

from ai.common.agent import AgentContext, binding_of
from ai.common.agent._internal.answer import items_reply
from ai.common.agent._internal.host import AgentHostServices
from ai.common.agent.types import AgentRunResult
from ai.common.schema import Question

from ai.common.utils import safe_str

from ..crewai_base import CrewBase


def _strip_react_preamble(text: str) -> str:
    """Strip the ReAct Thought/Action/Action Input preamble from a task output.

    In hierarchical mode CrewAI often returns the full agent trajectory rather
    than just the final answer.  This function extracts the clean payload by
    trying (in order):

    1. Everything after the last ``Final Answer:`` marker.
    2. The last top-level JSON block (``\\n{`` … end), which is typically the
       tool's return value when the agent ends on a tool call observation.
    3. ``''`` — if the text looks like a ReAct trace but neither marker is
       found, returns empty so the caller can try the next task output or
       surface a clean error rather than leaking raw trace text.

    Non-ReAct text (no Thought/Action/Observation markers) is returned as-is.
    """
    if not text:
        return text
    # 1. Strip to last "Final Answer:" if present.
    fa_marker = 'Final Answer:'
    if fa_marker in text:
        return text[text.rfind(fa_marker) + len(fa_marker) :].strip()
    # 2. Extract last JSON block — covers the case where the agent ends with a
    #    tool observation (no Final Answer written).  Only apply when the text
    #    looks like a ReAct trace; otherwise clean output (e.g. ```chartjs
    #    fences) would have their prefix incorrectly stripped.
    #
    #    Require the trailing JSON to extend to end-of-text (last non-whitespace
    #    char is `}` or `]`).  Without this guard, an intermediate Observation
    #    containing JSON followed by more Thought/Action lines would match via
    #    rfind('\n{') even though the true final answer is later free text.
    react_markers = ('Thought:', 'Action:', 'Observation:')
    if any(m in text for m in react_markers):
        tail = text.rstrip()
        if tail.endswith('}') or tail.endswith(']'):
            # Collect all positions where { or [ opens at the start of a line,
            # then walk right-to-left: the rightmost slice that round-trips
            # through json.loads is the last complete tool-output block.
            # rfind('\n{') alone would cut into the middle of a pretty-printed
            # nested object whose inner braces also start on their own lines.
            candidates = [i for i, ch in enumerate(text) if ch in ('{', '[') and (i == 0 or text[i - 1] == '\n')]
            for start in reversed(candidates):
                slice_ = text[start:].strip()
                try:
                    json.loads(slice_)
                    return slice_
                except (json.JSONDecodeError, ValueError):
                    continue
        # 3. Inline ReAct trace (no newlines between Thought/Action/Action Input),
        #    or trailing non-JSON free text we can't safely slice.  Return empty
        #    so the caller can fall back to other task outputs or surface a
        #    clean error.
        return ''
    return text


def _finalize_answer(findings: List[str], final_text: str, result: Any) -> str:
    """Assemble the manager's final answer, falling back to `result.raw` only
    when there is truly nothing else to use.

    Ladder:
      1. `final_text` -- the synthesis output -- when synthesis produced
         usable text.
      2. The raw `findings`, joined, when synthesis produced nothing (the
         call returned empty, or raised) but at least one delegate did.
      3. `result.raw`, ReAct-stripped -- only when no delegate produced
         usable output at all.

    Rung 3 must never be reached while any finding exists: in hierarchical
    mode `result.raw` is the last delegate task's own raw output (see the
    comment at the `_synthesize_delegate_findings` call site), so falling
    back to it while findings are available would silently reintroduce
    #1848 -- one subagent's answer presented as the manager's, with nothing
    to distinguish it from a real synthesis at the point of use.

    A free function (not a method) so it's testable with plain values,
    without a `CrewManager` instance or any CrewAI/LLM machinery -- this is
    exactly the seam #1848's regression lives on.
    """
    if final_text:
        return final_text
    if findings:
        return _joined_findings(findings)
    raw = (
        safe_str(getattr(result, 'raw', None))
        or safe_str(getattr(getattr(result, 'result', None), 'raw', None))
        or safe_str(result)
    )
    return _strip_react_preamble(raw)


def _joined_findings(findings: List[str]) -> str:
    """The unsynthesized findings as one answer: joined as text, or, when a finding is a list of items, as one list.

    Each finding is ``### <role>`` and its delegate's output. When the run asked for its
    answer as a list of items (a crew member has a media tool, ``answer_tools``), a
    delegate's output can be that list, and joined as text it would no longer be one: the
    files it names would leave the answer. So when any finding is a list, the answer is one
    list, in the findings' order: each role heading as a text item, then that delegate's
    items, or its output as a text item. The headings are kept, as the text fallback keeps
    them, so the reader still sees which crew member said what.

    Args:
        findings: The role-labeled delegate outputs, in task order.
    """
    parts = [finding.split('\n', 1) for finding in findings]
    lists = [items_reply(body) for _role, body in parts]
    if not any(lists):
        return '\n\n'.join(findings)
    entries: List[Dict[str, Any]] = []
    for (role, body), items in zip(parts, lists):
        gap = '\n\n' if entries else ''
        entries.append({'type': 'text', 'text': f'{gap}{role}\n'})
        entries.extend(items if items is not None else [{'type': 'text', 'text': body}])
    return json.dumps(entries, ensure_ascii=False)


_MGR_ROLE = 'Manager'
_MGR_GOAL = 'Coordinate the team to complete the user request. Delegate to the appropriate agents and synthesize their outputs into a final answer.'
_MGR_BACKSTORY = 'You are a senior manager coordinating a team of specialized agents. Delegate tasks to the right agent and synthesize their outputs into a final answer.'


class CrewManager(CrewBase):
    """Hierarchical multi-agent CrewAI Crew.

    Fans out `describe` to all nodes on the 'crewai' invoke channel,
    assembles each into a CrewAI Agent + Task, and kicks off a hierarchical
    Crew with this node acting as the manager.

    Inherits from `CrewBase` so it gets `_build_crew_llm` / `_build_crew_tools`,
    but deliberately has no `describe()` method — the manager cannot itself be
    used as a sub-agent.
    """

    FRAMEWORK = 'crewai_manager'

    def __init__(self, iGlobal: Any):
        """Initialise the manager driver.

        Stores a reference to iGlobal (the shared kickoff runner).  The goal,
        backstory, planning and instructions are each call's settings; no
        per-call state is held on `self` -- the engine invoker and host
        services flow through `context` in `_run`.
        """
        super().__init__(iGlobal)
        self._iGlobal = iGlobal

    def _run(
        self,
        *,
        context: AgentContext,
        question: Question,
    ) -> AgentRunResult:
        """Fan out describe to all connected sub-agents and run a hierarchical Crew.

        Steps:
          1. Collect descriptors from each sub-agent node via per-node describe invoke.
          2. Build a CrewAI Agent + Task per descriptor, routing LLM/tool calls back through
             each sub-agent's own engine channels.
          3. Build the manager agent using this node's LLM channel and this call's settings.
          4. Kick off a hierarchical Crew and return the synthesised result.
        """
        from crewai import Agent, Crew, Process, Task

        pSelf = context.invoker
        prompt = safe_str(question.getPrompt())
        debug('agent_crewai_manager _run start run_id={} prompt_len={}'.format(context.run_id, len(prompt)))

        # 1. Discover all connected sub-agents
        descriptors = self._describe_delegates(context)

        # 2. Build the manager's LLM (uses this node's own llm channel).
        manager_llm = self._build_crew_llm(context, _MGR_ROLE)

        # `context`, not a delegate's `sub_context` -- the manager's own channel.
        manager_tools = self._build_crew_tools(context, context.tools.list)

        # 3. Build per-sub-agent Agent + Task.
        # d.invoke is the sub-agent's full pSelf IInstance.
        # Each sub-agent gets its own AgentContext built from a fresh
        # AgentHostServices(d.invoke).  The sub-context inherits run
        # metadata (run_id, pipe_id, framework, started_at) from the
        # parent so all SSE events from sub-agent kickoffs route back to
        # the same logical run.
        sub_agents: List[Any] = []
        sub_tasks: List[Any] = []

        for d in descriptors:
            sub_host = AgentHostServices(d.invoke)
            sub_context = AgentContext(
                invoker=d.invoke,
                llm=sub_host.llm,
                # Its own tools, and the run's get_file, so it can ask for a file it was not sent
                tools=self.run_tools(context, sub_host.tools),
                memory=sub_host.memory,
                run_id=context.run_id,
                pipe_id=context.pipe_id,
                framework=context.framework,
                started_at=context.started_at,
                # Share the parent's tool tally so a host tool a sub-agent
                # invokes counts toward the manager's require_tool_call guard.
                invoked_tools=context.invoked_tools,
                # The sub-agent's binding, captured inside this call, for its
                # events CrewAI's bus delivers after the kickoff returned
                binding=binding_of(d.invoke),
                # Share the manager's produced files, so a file a delegate's tool
                # made can be listed in the manager's answer (answer_tools names
                # the delegate's tools); and the question's media
                media=context.media,
                question_media=context.question_media,
            )

            sub_tool_descs = sub_context.tools.list
            sub_llm = self._build_crew_llm(sub_context, d.role)
            sub_tools = self._build_crew_tools(sub_context, sub_tool_descs)

            sub_backstory = self._merge_instructions(d.backstory or self._DEFAULT_BACKSTORY, d.instructions)

            agent_obj = Agent(
                role=d.role,
                goal=d.goal or self._DEFAULT_GOAL,
                backstory=sub_backstory,
                tools=sub_tools,
                llm=sub_llm,
                verbose=False,
                max_iter=5,
                allow_delegation=False,
            )

            # Mirror native CrewAI template substitution: leave braces unescaped so
            # _interpolate_inputs() can fill {user_request} (and any other vars the
            # user placed in their task_description).  Fall back to bare {user_request}
            # when no task_description is configured, which resolves to the raw prompt.
            task_desc = d.task_description or '{user_request}'

            # No implicit inter-task context wiring.  In hierarchical mode the
            # manager agent decides what to pass to each delegate via its
            # delegation message
            task_obj = Task(
                description=task_desc,
                expected_output=d.expected_output or self._DEFAULT_EXPECTED_OUTPUT,
                agent=agent_obj,
                context=[],
            )

            # Overwrite, don't clear: this both keeps the delegate's tools off the
            # manager and is the only route for the manager's own channel.
            #
            # crewai/task.py check_tools back-fills Task.tools from task.agent, and
            # crewai/crews/utils.py resolves `task.tools or agent_to_use.tools` --
            # where Crew._get_agent_to_use returns the MANAGER when hierarchical, so
            # an untouched task hands the manager whichever delegate it is running.
            # Putting them on the Agent instead is rejected: crewai/crew.py
            # _create_manager_agent raises "Manager agent should not have tools".
            #
            # Post-construction because check_tools is an after-validator that reads
            # an empty list as "unset". Delegation is unaffected: _prepare_tools
            # merges the delegation tools on top, and agent_tools builds a fresh Task
            # per handoff.
            task_obj.tools = list(manager_tools)

            sub_agents.append(agent_obj)
            sub_tasks.append(task_obj)

        # 4. Build manager agent. The user's prompt goes into backstory (background context)
        #    rather than the goal so it doesn't drive active reasoning on every LLM call.
        #    The goal stays generic: delegate once, return the result.
        #    The manager's `instructions` are also woven into the backstory here,
        #    otherwise they would never reach CrewAI. All of it is this call's settings.
        settings = pSelf.settings
        goal = settings.goal.strip()
        backstory = settings.backstory.strip()
        base_backstory = self._merge_instructions(backstory or _MGR_BACKSTORY, self.instructions_of(pSelf))
        if prompt:
            escaped_prompt = self._escape_braces(prompt)
            manager_backstory = f'{base_backstory}\n\nBackground context — user request: {escaped_prompt}'
        else:
            manager_backstory = base_backstory

        # No `tools=`: _create_manager_agent rejects a manager that carries any.
        # The channel rides on task_obj.tools in step 3 instead.
        manager_agent = Agent(
            role=_MGR_ROLE,
            goal=goal or _MGR_GOAL,
            backstory=manager_backstory,
            llm=manager_llm,
            verbose=False,
            allow_delegation=True,
            max_iter=5,
        )

        # 5. Assemble and kick off the hierarchical Crew.
        #
        # Planning is opt-in and off by default. CrewAI's planner runs a task with
        # output_pydantic=PlannerTaskPydanticOutput and drives it with our LLM
        # wrapper, but the host channel is text-in / text-out and cannot promise
        # JSON. When the plan text does not parse, crewai's converter dead-ends
        # (utilities/converter.py:67 passes agent=None into a fallback that
        # requires one) and planning_handler.py:78 then raises
        # "Failed to get the Planning output" -- so a crew that would otherwise
        # have run fine dies during planning. It also costs an extra LLM
        # round-trip per kickoff. Operators whose model reliably emits JSON can
        # turn it back on.
        planning = bool(settings.planning)
        crew = Crew(
            agents=sub_agents,
            tasks=sub_tasks,
            process=Process.hierarchical,
            manager_agent=manager_agent,
            planning=planning,
            planning_llm=manager_llm if planning else None,
            verbose=False,
        )

        debug(
            'agent_crewai_manager kicking off crew with {} sub-agents run_id={}'.format(len(sub_agents), context.run_id)
        )

        # Submit the kickoff coroutine to the process-wide shared loop -- same
        # pattern as CrewAgent._run.  See crewai_runner.py for why this is the
        # required scope (CrewAI's singletons are process-wide, so the loop
        # serializing access to them must be process-wide too).
        result = self._iGlobal._kickoff_runner.submit(
            context, crew.akickoff(inputs={'user_request': prompt} if prompt else {})
        )

        # Result extraction: `tasks_output` holds one raw entry per delegate
        # Task and nothing in CrewAI combines them, so the manager's own
        # synthesis step has to happen here, explicitly, through its own LLM
        # channel -- otherwise "the manager's answer" is just whichever single
        # delegate's output happens to be picked, which defeats the entire
        # point of a manager (see the goal/backstory above).
        #
        # Checked whether CrewAI already exposes a distinct manager-authored
        # answer instead of a delegate's raw output (crewai==1.15.10, within
        # our >=1.14.1,<2 pin): `CrewOutput` (crewai/crews/crew_output.py)
        # only carries `raw`, `pydantic`, `json_dict`, `tasks_output`, and
        # `token_usage` -- no separate manager field. `Crew._create_crew_output`
        # (crewai/crew.py) builds `raw` from
        # `[t for t in task_outputs if t.raw][-1].raw`, and `task_outputs` is
        # one entry per item in the `tasks` list `Crew(...)` was given --
        # which above is `sub_tasks`, not a separate manager task (hierarchical
        # mode delegates the given tasks; it does not add its own). So
        # `result.raw` provably IS one delegate's raw output, not a manager
        # synthesis -- there is no free alternative to the LLM-based synthesis
        # below in this CrewAI version.
        tasks_out = getattr(result, 'tasks_output', None) or []
        findings, final_text = self._synthesize_delegate_findings(
            context=context,
            tasks_out=tasks_out,
            sub_tasks=sub_tasks,
            manager_backstory=manager_backstory,
            manager_goal=goal or _MGR_GOAL,
        )

        return _finalize_answer(findings, final_text, result), result

    def answer_tools(self, context: AgentContext) -> Iterator[Any]:
        """The manager's own tools, then each crew member's: a file a delegate's tool made is the run's.

        Every delegate's sub-context shares the run's files (``context.media``),
        so with a media tool on a crew member alone the manager's answer is still
        the list of items, its files kept. The delegates are described only when
        the manager's own tools have no media tool.
        """
        yield from super().answer_tools(context)
        for d in self._describe_delegates(context):
            yield AgentHostServices.Tools(d.invoke)

    def _describe_delegates(self, context: AgentContext) -> List[Any]:
        """Fan out ``describe`` to every node on the ``crewai`` channel and return their descriptors.

        Mirrors the tool discovery pattern in ``AgentHostServices.Tools.__init__``.
        A no-nodeId invoke stops at the first successful handler, so each crewai
        node is invoked individually with nodeId= to reach all of them.

        Raises:
            RuntimeError: No sub-agent is connected on the channel, or none described itself.
        """
        from rocketlib.types import IInvokeCrew

        pSelf = context.invoker
        crewai_node_ids = pSelf.instance.getControllerNodeIds('crewai')
        debug(
            'crewai_manager fan-out: getControllerNodeIds("crewai") returned {} ids: {!r}'.format(
                len(crewai_node_ids or []), crewai_node_ids
            )
        )
        if not crewai_node_ids:
            raise RuntimeError('CrewAI Manager: no sub-agents connected on the crewai channel')

        descriptors = []
        for node_id in crewai_node_ids:
            req = IInvokeCrew.Describe()
            debug(
                'crewai_manager invoking node_id={!r} with req.op={!r} initial req.agents type={} len={}'.format(
                    node_id,
                    req.op,
                    type(req.agents).__name__,
                    len(req.agents or []),
                )
            )
            try:
                pSelf.instance.invoke(req, component_id=node_id)
                debug(
                    'crewai_manager invoke returned for node_id={!r}: req.agents type={} len={}'.format(
                        node_id,
                        type(req.agents).__name__,
                        len(req.agents or []),
                    )
                )
            except Exception as e:
                debug('crewai_manager invoke RAISED for node_id={!r}: {}: {}'.format(node_id, type(e).__name__, e))
            for agent_desc in req.agents:
                if agent_desc is not None:
                    descriptors.append(agent_desc)

        debug('crewai_manager fan-out complete: collected {} descriptors total'.format(len(descriptors)))

        if not descriptors:
            raise RuntimeError('CrewAI Manager: no sub-agents responded to the describe fan-out')
        return descriptors

    def _synthesize_delegate_findings(
        self,
        *,
        context: AgentContext,
        tasks_out: List[Any],
        sub_tasks: List[Any],
        manager_backstory: str,
        manager_goal: str,
    ) -> Tuple[List[str], str]:
        """Combine every delegate's clean task output into the manager's own answer.

        `tasks_out` and `sub_tasks` are positional (`crew.tasks` executes in
        the order it was given `sub_tasks`, and `tasks_output` is appended in
        execution order), so zipping them pairs each raw output with the
        delegate that produced it -- used only to label findings by role.

        Returns ``(findings, final_text)``. ``findings`` is every usable,
        role-labeled delegate output found (``[]`` if none were); the caller
        (`_finalize_answer`) uses it as the fallback when synthesis produces
        nothing, so the delegate work already paid for is never silently
        discarded. ``final_text`` is the synthesis output, or ``''`` when
        there was nothing to synthesize (no findings), exactly one finding
        (see below), or the synthesis call itself produced nothing or failed.

        With exactly one finding there is nothing to synthesize -- asking the
        model to "combine" a single finding only risks paraphrasing away
        detail it already got right, at the cost of an extra LLM round trip
        for no benefit. Returned verbatim (its ``### <role>`` label stripped)
        instead, without calling the LLM. This does not reopen #1848: that
        bug is dropping N-1 of N findings, which cannot happen when N=1.

        With two or more findings, synthesis is an unconditional extra LLM
        round trip per manager run (the same cost the `planning` flag above
        opts out of by default) -- accepted here because combining findings
        is the manager's actual job, unlike planning.
        """
        findings: List[str] = []
        for sub_task, task_out in zip(sub_tasks, tasks_out):
            candidate = safe_str(getattr(task_out, 'raw', None))
            if not candidate:
                continue
            stripped = _strip_react_preamble(candidate)
            if not stripped:
                continue
            role = getattr(getattr(sub_task, 'agent', None), 'role', None) or 'Sub-agent'
            findings.append(f'### {role}\n{stripped}')

        if not findings:
            return [], ''

        if len(findings) == 1:
            return findings, findings[0].split('\n', 1)[1]

        synthesis_prompt = (
            f'{manager_backstory}\n\n'
            f'Your goal: {manager_goal}\n\n'
            "Your team has finished. Below is each sub-agent's finding for this "
            'request. Write your own final answer that satisfies your goal by '
            'synthesizing these findings together -- never return one finding '
            'verbatim as the final answer.\n\n' + '\n\n'.join(findings)
        )
        try:
            final_text = safe_str(self.call_llm(context, synthesis_prompt, role=_MGR_ROLE)).strip()
        except Exception as e:
            # A provider hiccup here must not lose the N delegate runs already
            # paid for -- degrade to the unsynthesized findings via
            # `_finalize_answer` rather than letting this propagate out of
            # `_run` (which would discard `findings` along with everything else).
            error(
                'agent_crewai_manager synthesis call_llm failed run_id={} type={} message={}'.format(
                    context.run_id, type(e).__name__, str(e)
                )
            )
            return findings, ''

        if not final_text:
            # Not an error -- e.g. the model returned an empty completion --
            # but still worth a log line: `_finalize_answer` recovers using
            # `findings`, so this would otherwise be as silent as the bug
            # #1848 reports.
            warning(
                'agent_crewai_manager synthesis produced no usable text from {} finding(s) run_id={}; '
                'falling back to unsynthesized findings'.format(len(findings), context.run_id)
            )

        return findings, final_text
