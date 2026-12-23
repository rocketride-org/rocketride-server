"""
Agent base class (framework-agnostic pipeline boundary) implemented as a shared driver.

Implements the agent pipeline entrypoint (`run_agent`) and exposes two host
adapters that drivers route every LLM/tool call through:
- `call_llm(context, prompt, *, role, stop_words)` — invoke the host LLM
- `call_tool(context, tool_name, args)` — invoke a host tool

Framework drivers subclass `AgentBase` and implement `_run(*, context, question)`.
The two host adapters above are the *only* code in the agent package that
builds engine envelopes (`Question`, `IInvokeLLM.Ask`).  Drivers never touch
`IInvokeLLM` directly.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Union

from rocketlib import debug, error, warning
from ai.common.schema import Answer, Question, QuestionHistory
from ai.common.llm_adapter import turn_usage

from ai.common.utils import parse_bool, safe_str

from ._internal.host import AgentContext, AgentHostServices, binding_of
from ._internal.utils import (
    extract_text,
    messages_to_transcript,
    now_iso,
    new_run_id,
    truncate_at_stop_words,
)


class ToolCallRequiredError(RuntimeError):
    """Raised by ``run_agent`` when the optional ``require_tool_call`` guard is
    enabled but the driver produced an answer without invoking any tool.

    Signals a likely *fabricated* answer — a planning model that narrated a
    tool chain in prose instead of actually calling the tools.  ``run_agent``
    catches it and returns a ``RocketRide.agent.guard.v1`` error answer instead
    of delivering the ungrounded content.
    """


class AgentBase(ABC):
    """
    Base class for all agent framework drivers.

    Drivers implement `_run(*, context, question)` to execute their framework
    internals.  Per-driver concrete `_build_llm` / `_build_tools` methods (not
    abstract on this base class) construct the framework wrapper subclasses
    that CrewAI / LangChain / deepagents demand.

    All host calls go through the two adapters on this base:
      - `self.call_llm(context, prompt, *, role, stop_words)`
      - `self.call_tool(context, tool_name, args)`

    Subclasses set `REQUIRES_MEMORY = True` if their `_run` requires a memory
    node to be connected.  `run_agent` enforces the requirement at first
    question (during the lazy `AgentHostServices` construction).
    """

    FRAMEWORK: str = 'unknown'
    _AGENT_TOOL_NAME: str = 'run_agent'
    REQUIRES_MEMORY: bool = False

    def __init__(
        self,
        iGlobal: Any,
    ):
        """
        Initialize the driver for one control's IGlobal.

        The driver keeps nothing from the node's configuration: every leaf an
        agent reads (persona, instructions, guards, budgets) is a per-call
        parameter, read from the invoking instance's ``settings`` at run time
        (plan 4.1 rule 4).
        """
        # Save the containing IGlobal
        self._iGlobal = iGlobal

        # Get the logical type (nodeId) of our invoker
        self._node_id = self._iGlobal.config.node.provider

    # =========================================================================
    # PER-CALL SETTINGS
    # =========================================================================
    @staticmethod
    def instructions_of(invoker: Any) -> List[str]:
        """
        Return the ``instructions`` of an instance's call.

        Args:
            invoker: The node instance whose settings decide (the run's
                invoker, or a sub-agent's described instance).

        Returns:
            The instruction texts; empty when the node declares none.
        """
        return list(invoker.settings.get('instructions') or [])

    # =========================================================================
    # PIPELINE-FACING ENTRYPOINT
    # =========================================================================
    def run_agent(
        self,
        iInstance,
        question: Question,
        *,
        emit_answers_lane: bool = True,
    ) -> Any:
        """
        Execute a single agent run for a pipeline `Question`.

        This method:
          1. Lazy-builds and caches `AgentHostServices` on the IInstance
             (via `iInstance._agent_host`) so tool discovery happens once
             per IInstance, not once per question.
          2. Enforces `REQUIRES_MEMORY` at first question for drivers that
             need a memory node.
          3. Builds the per-call `AgentContext` inline (no factory method)
             with fresh metadata.
          4. For a top-level run with a conversation memory node, adds the
             conversation's earlier turns to the question's history.
          5. Delegates execution to the driver's `_run(*, context, question)`.
          6. Saves the question and its answer to that conversation.
          7. Writes the answer JSON payload to the answers lane.

        Args:
            iInstance: Node instance (`IInstance`) provided by the engine.
            question: Incoming question object from the questions lane.
            emit_answers_lane: True for a top-level run: write the answer JSON to the
                answers lane, and end a failed or refused run with an error stop status.
                False for a sub-agent run (an agent called as another agent's tool), which
                shares its parent's status stream and returns its answer as a tool result.

        Returns:
            The answer JSON payload (same object written to the answers lane).
        """
        started_at = now_iso()
        run_id = new_run_id()
        debug(f'agent base run_agent run_id={run_id} framework={self.FRAMEWORK}')

        # Lazy host construction.  Built once per IInstance, cached on
        # the invoker via attribute assignment.  Tool discovery (one
        # engine invoke per connected tool node) happens at first
        # question, not on every question.
        if getattr(iInstance, '_agent_host', None) is None:
            host = AgentHostServices(iInstance)
            if self.REQUIRES_MEMORY and host.memory is None:
                raise ValueError(f'{self.FRAMEWORK} agent requires a memory node to be connected')
            iInstance._agent_host = host
        host = iInstance._agent_host

        def _json_safe(value: Any) -> Any:
            """
            Convert `value` into JSON-safe primitives (best-effort).
            """
            try:
                return json.loads(json.dumps(value, default=str))
            except Exception:
                return safe_str(value)

        # Bound before the try so the guard/error handlers can read them even if
        # a failure occurs before the context is built or `_run` returns.
        context = None
        raw = None
        # Scope this turn's model calls. The agent reaches the model through many ask()
        # invokes (and may drive sub-agents), possibly on a worker thread with a copied
        # context (CrewAI); turn_usage collects them all and reads back the whole turn's
        # total here regardless of thread, then clears once this outermost scope exits.
        # This call's guardrail.  When enabled, the run fails if it produces an
        # answer without invoking at least one tool (see `ToolCallRequiredError`).
        # Off by default — opt-in per call so pipelines that legitimately answer
        # tool-free are unaffected.  parse_bool (not bool()) so a stringified
        # "false"/"0"/"no" disables it instead of tripping the guard on every run.
        require_tool_call = parse_bool(iInstance.settings.get('require_tool_call'), False)

        with turn_usage() as read_usage:
            try:
                # Add this call's instructions to a copy: the lane hands this same
                # Question to every listener, so the next agent must not see them
                instructions = self.instructions_of(iInstance)
                if instructions:
                    question = question.model_copy(update={'instructions': list(question.instructions or [])})
                for inst in instructions:
                    question.addInstruction('Additional Instruction', inst.strip())

                # The turns of this conversation's earlier calls (a copy again, for the same reason)
                question, conversation, asked = self._load_conversation(host, question, emit_answers_lane)

                # The task's id is deliberately not read here. It is the
                # control's registry key, an internal handle. This payload is
                # what a parent agent hands to its model when this agent runs
                # as its tool, so it must never carry server internals.

                # Build the per-call context inline.  Channels come from the
                # cached host; metadata is stamped fresh per call.
                context = AgentContext(
                    invoker=iInstance,
                    llm=host.llm,
                    tools=host.tools,
                    memory=host.memory,
                    run_id=run_id,
                    pipe_id=iInstance.instance.pipeId if iInstance.instance else 0,
                    framework=self.FRAMEWORK,
                    started_at=started_at,
                    # Captured here, inside the call: an event a library
                    # delivers after it returned still reaches this caller
                    binding=binding_of(iInstance),
                )

                # And execute
                content, raw = self._run(
                    context=context,
                    question=question,
                )

                # Fabrication guardrail — before accepting the answer, assert the
                # run actually grounded itself in at least one tool call when the
                # operator required it.  A weak planning model can narrate a tool
                # chain in prose without ever calling a tool; require_tool_call
                # turns that silent failure into a loud, structural one.
                if require_tool_call and not context.invoked_tools:
                    raise ToolCallRequiredError(
                        'require_tool_call is enabled but the agent produced an '
                        'answer without invoking any tool (possible narrated or '
                        'fabricated tool chain)'
                    )

                if not isinstance(content, str):
                    content = safe_str(content)

                ended_at = now_iso()

                answer_payload: Dict[str, Any] = {
                    'content': content,
                    'meta': {
                        'framework': self.FRAMEWORK,
                        'agent_id': self._agent_id(iInstance),
                        'run_id': run_id,
                        'started_at': started_at,
                        'ended_at': ended_at,
                        'tool_calls': len(context.invoked_tools),
                    },
                    'stack': [],
                }
                # Why the run stopped (e.g. done, max_waves), when the driver's trace
                # says: a parent agent can then tell a forced answer from a finished one.
                stop_reason = raw.get('stop_reason') if isinstance(raw, dict) else None
                if isinstance(stop_reason, str) and stop_reason:
                    answer_payload['meta']['stop_reason'] = stop_reason

                stack: List[Dict[str, Any]] = []
                stack.append(
                    {'kind': 'RocketRide.agent.raw.v1', 'name': 'framework.output', 'payload': _json_safe(raw)}
                )
                answer_payload['stack'] = stack

                debug(f'agent base _run completed run_id={run_id} content_len={len(content or "")}')

                # Saved before the answer is sent, so the caller's next question finds it.
                # A run that ended in an error has no answer worth remembering
                if conversation is not None and content and stop_reason != 'error':
                    self._save_conversation(conversation, asked, content, run_id)

            except ToolCallRequiredError as e:
                # Guardrail tripped: the run answered without invoking any tool.
                # Reject the (likely fabricated) content and return a distinct
                # guard answer — not the generic _run-failed path — so the cause is
                # unambiguous in traces and to downstream handling.
                guard_message = str(e)
                error(f'agent base tool-call guard tripped run_id={run_id}: {guard_message}')
                ended_at = now_iso()
                answer_payload = {
                    'content': guard_message,
                    'meta': {
                        'framework': self.FRAMEWORK,
                        'agent_id': self._agent_id(iInstance),
                        'run_id': run_id,
                        'started_at': started_at,
                        'ended_at': ended_at,
                        'tool_calls': 0,
                        # The run's own reason (often "done") does not stand: its answer
                        # was refused. The stack's guard entry says why.
                        'stop_reason': 'error',
                    },
                    'stack': [
                        {
                            'kind': 'RocketRide.agent.guard.v1',
                            'name': 'tool_call_required',
                            'payload': {'guard': 'require_tool_call', 'message': guard_message},
                        },
                        # Keep the rejected framework output for diagnosis — an operator
                        # investigating a tripped guard wants to see what was narrated.
                        {'kind': 'RocketRide.agent.raw.v1', 'name': 'framework.output', 'payload': _json_safe(raw)},
                    ],
                }
                # The run's last status may have said "done"; the refusal must be the last word.
                # Only a top-level run ends the stream: a sub-agent shares its parent's, and
                # its refusal is the parent's tool result, not the end of the parent's run.
                if emit_answers_lane:
                    self._send_stop_status(iInstance, run_id, 'Answer refused: no tool was called.')

            except Exception as e:
                error_type = type(e).__name__
                error_message = str(e)
                error(f'agent base _run failed run_id={run_id} type={error_type} message={error_message}')
                # A driver can raise before it sends any status (agent_rocketride checks its
                # verify_tool first), so this exit must report its stop reason itself. A
                # sub-agent does not: its failure is its parent's tool result.
                if emit_answers_lane:
                    self._send_stop_status(iInstance, run_id, 'The run failed.')
                ended_at = now_iso()
                answer_payload = {
                    'content': error_message or f'{error_type} (no message)',
                    'meta': {
                        'framework': self.FRAMEWORK,
                        'agent_id': self._agent_id(iInstance),
                        'run_id': run_id,
                        'started_at': started_at,
                        'ended_at': ended_at,
                        'tool_calls': len(context.invoked_tools) if context is not None else 0,
                        'stop_reason': 'error',
                    },
                    'stack': [],
                }
                stack = []
                stack.append(
                    {
                        'kind': 'RocketRide.agent.error.v1',
                        'name': 'exception',
                        'payload': {'type': error_type, 'message': error_message},
                    }
                )
                answer_payload['stack'] = stack

            if emit_answers_lane:
                debug(
                    f'agent base emitting answer run_id={answer_payload.get("meta", {}).get("run_id")} framework={answer_payload.get("meta", {}).get("framework")}'
                )
                answer = Answer(expectJson=False)
                answer.setAnswer(answer_payload.get('content', ''))
                # The whole turn's total (every model call the run made, across threads
                # and sub-agents), read back from the turn collector.
                usage = read_usage()
                if usage:
                    answer.tokens = usage  # shown in the Trace "Tokens" grid on the answers lane
                iInstance.instance.writeAnswers(answer)

        return answer_payload

    # =========================================================================
    # CONVERSATION MEMORY
    # =========================================================================
    @staticmethod
    def _load_conversation(host: Any, question: Question, top_level: bool) -> tuple[Question, Any, str]:
        """
        Add the conversation's earlier turns to the question's history.

        Every driver renders ``question.history`` through ``getPrompt()``, so
        this one place gives all of them the conversation. History the caller
        sent is kept as it is and nothing is added to it: it may hold the same
        turns. A sub-agent's run is a step of its parent's, never a turn of
        the user's conversation.

        Args:
            host: The run's host services.
            question: The question; never changed.
            top_level: False for an agent another agent called as its tool.

        Returns:
            The question to run, the conversation to save the exchange to (None
            for none), and the user's text to save.

        Raises:
            Exception: The memory node refused or failed the read. The run fails
                with it: an answer that silently forgot the conversation would
                look like a right one.
        """
        asked = '\n'.join(q.text for q in question.questions or [] if q.text) if host.conversation and top_level else ''
        if not asked.strip():
            return question, None, ''

        turns = host.conversation.load()
        if turns is None:
            return question, None, ''
        if turns and not question.history:
            question = question.model_copy(update={'history': [QuestionHistory(**turn) for turn in turns]})
        return question, host.conversation, asked

    @staticmethod
    def _save_conversation(conversation: Any, asked: str, content: str, run_id: str) -> None:
        """Save one exchange. A failure is logged only: the answer is made and is still delivered."""
        try:
            conversation.append(asked, content)
        except Exception as e:
            error(f'agent base conversation not saved run_id={run_id} type={type(e).__name__} message={e}')

    # =========================================================================
    # ABSTRACT HOOK: FRAMEWORK RUN
    # =========================================================================
    @abstractmethod
    def _run(
        self,
        *,
        context: AgentContext,
        question: Question,
    ) -> tuple[str, Any]:
        """
        Run the framework-specific agent execution.

        Both `context` and `question` are required keyword-only parameters.
        Drivers receive run scaffolding via `context` (invoker, llm/tools/memory
        channels, run_id, pipe_id, framework, started_at) and the entry-point
        pipeline question via `question`.  All host calls go through
        `self.call_llm(context, ...)` and `self.call_tool(context, ...)`.

        Drivers return a tuple of:
        - content: final user-facing text
        - raw: framework-native output object/state for trace/debugging
        """
        raise NotImplementedError

    # =========================================================================
    # HOST ADAPTERS — THE ONLY PLACE ENGINE ENVELOPES GET BUILT
    # =========================================================================
    def call_llm(
        self,
        context: AgentContext,
        prompt: Union[Question, Any],
        *,
        role: Optional[str] = None,
        stop_words: Optional[List[str]] = None,
    ) -> str:
        """
        Invoke the host LLM and return extracted, truncated text.

        `prompt` may be either:
          - a pre-built `Question` (used by drivers like rocketride that
            want explicit prompt structure: multiple questions, structured
            context, instructions, etc.); OR
          - any framework-native message list / string that
            `messages_to_transcript` knows how to flatten into a single
            transcript string.

        When `prompt` is a `Question`, `role` is ignored — the Question
        carries its own role.  When `prompt` is messages, `role` is used to
        stamp the synthesized Question (defaults to ``''`` if not given).

        This is the ONLY place in the agent package that builds engine
        envelopes.  Drivers never touch `IInvokeLLM` or construct
        `IInvokeLLM.Ask` directly.

        Args:
            context: The current agent run context.
            prompt: A pre-built Question or framework messages to flatten.
            role: Role/persona string used when synthesizing a Question
                from `messages`.  Ignored when `prompt` is already a Question.
            stop_words: Optional stop word list used to truncate returned text.

        Returns:
            Extracted model text, optionally truncated by stop words.
        """
        from rocketlib.types import IInvokeLLM

        if isinstance(prompt, Question):
            q = prompt
        else:
            transcript = messages_to_transcript(prompt)
            q = Question(role=role or '')
            q.addQuestion(transcript)

        # Forward stop words to the provider API (via the node's ask handler) so the model
        # actually stops generating at e.g. "\nObservation:", and keep the post-hoc
        # truncation below as a defense-in-depth net against any marker drift.
        result = context.llm.invoke(IInvokeLLM.Ask(question=q, stop=stop_words))
        return truncate_at_stop_words(extract_text(result), stop_words)

    def call_llm_json(
        self,
        context: AgentContext,
        prompt: Union[Question, Any],
        *,
        role: Optional[str] = None,
    ) -> Any:
        """
        Invoke the host LLM and return the parsed JSON response.

        Same `prompt` polymorphism as `call_llm`: accepts a pre-built
        `Question` (typical) or framework messages.  The Question must
        have ``expectJson = True`` set so the schema layer parses the
        response as JSON.

        Used by drivers like rocketride whose planner expects structured
        JSON output (tool calls, done flags, scratch notes) rather than
        flat text.  Like `call_llm`, this is one of the only two places
        in the agent package that builds engine envelopes.

        Args:
            context: The current agent run context.
            prompt: A pre-built Question (typically with expectJson=True)
                or framework messages to flatten.
            role: Role/persona string used when synthesizing a Question
                from `messages`.  Ignored when `prompt` is already a Question.

        Returns:
            The parsed JSON object returned by the LLM (typically a dict).
        """
        from rocketlib.types import IInvokeLLM

        if isinstance(prompt, Question):
            q = prompt
        else:
            transcript = messages_to_transcript(prompt)
            q = Question(role=role or '')
            q.addQuestion(transcript)

        result = context.llm.invoke(IInvokeLLM.Ask(question=q))
        return result.getJson()

    def call_tool(
        self,
        context: AgentContext,
        tool_name: str,
        args: Dict[str, Any],
    ) -> Any:
        """
        Invoke a host tool by name with a clean args dict.

        Driver wrappers convert framework arg shapes to a clean dict before
        calling this — there is no normalization layer here.

        Args:
            context: The current agent run context.
            tool_name: Tool name as published by `context.tools.list`.
            args: Clean dict of tool arguments.

        Returns:
            The raw tool output (whatever the tool returned).
        """
        # Record the invocation for the require_tool_call guard.  This adapter
        # is the single choke point every framework driver routes real tool
        # calls through, so counting here covers all agent frameworks at once.
        # Recorded before invoke() so a tool that raises still counts — the
        # agent genuinely attempted to use a tool, which is not fabrication.
        # (Local reads such as memory.peek never reach this adapter and so are
        # correctly excluded from "did the agent ground itself in a tool".)
        context.invoked_tools.append(tool_name)
        return context.tools.invoke(tool_name, args)

    # =========================================================================
    # ENGINE UTILITIES
    # =========================================================================
    def sendSSE(self, context: AgentContext, type: str, /, **data) -> None:
        """
        Send a real-time SSE status update to the UI for the given run's pipe.

        The invoker is read from the explicit `context` (per-call), not from
        `self`, so concurrent pipes never cross-route SSE events. Every event
        carries the run's `run_id`: a parent agent and a worker it calls as a
        tool share one pipe, and this is what tells their events apart.

        Args:
            context: The current run context (carries the per-pipe invoker).
            type:    Event type string (e.g. 'thinking', 'acting', 'confirm').
            **data:  Keyword arguments included as the event data payload.
        """
        if context and context.invoker and context.invoker.instance:
            context.invoker.instance.sendSSE(type, **{**data, 'run_id': context.run_id})

    def _send_stop_status(self, iInstance: Any, run_id: str, message: str) -> None:
        """Send the last status of a run that ended on an error, with ``stop_reason='error'``.

        Sent through ``iInstance``, which every run context uses as its invoker, so a run
        that fails before its context is built still reports why it stopped. Best effort:
        a failed send is logged and must not cost the run its answer.

        Args:
            iInstance: The node instance the run belongs to.
            run_id: The run's id, passed in because the run context may not exist yet.
            message: The status text.
        """
        try:
            iInstance.instance.sendSSE('thinking', message=message, stop_reason='error', run_id=run_id)
        except Exception as exc:
            warning(f'agent base stop status not sent: {type(exc).__name__}: {exc}')

    def _agent_id(self, pSelf: Any) -> str:
        """Return the logical agent identifier used in answer metadata."""
        try:
            iglobal = getattr(pSelf, 'IGlobal', None)
            provider = iglobal.config.node.provider if iglobal is not None else ''
            if provider:
                return str(provider)
        except Exception:
            pass
        return self.__class__.__name__
