"""
Agent base class (framework-agnostic pipeline boundary) implemented as a shared driver.

Implements the agent pipeline entrypoint (`run_agent`) and exposes two host
adapters that drivers route every LLM/tool call through:
- `call_llm(context, prompt, *, role, stop_words)` — invoke the host LLM
- `call_tool(context, tool_name, args)` — invoke a host tool

Framework drivers subclass `AgentBase` and implement `_run(*, context, question)`.
The two host adapters above are the *only* code in the agent package that
builds engine envelopes (`Question`, `IInvokeLLM.Ask`; `model_context_length`
asks the same node for its context window).  Drivers never touch
`IInvokeLLM` directly.

Every agent type returns the same Answer an LLM node does, built here once:
items in the order the model listed them, a ``stopReason``,
and ``error`` on a failure. A driver hands back only the model's final reply.
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterator, List, Literal, Optional, Tuple, Union

from rocketlib import debug, error, warning
from ai.common.egress_chat import sanitize_provider_message
from ai.common.schema import Answer, AnswerError, JsonItem, MediaItem, MediaValue, Question, TextItem, is_media_item
from ai.common.schema import AudioItem, ImageItem, VideoItem
from ai.common.chat import JSON_ATTEMPTS
from ai.common.llm_adapter import turn_usage
from ai.common.llm_base import EXPLAINED_AS_ANSWER
from ai.common.llm_tools import tmp_location

from ai.common.util import ExplainedError
from ai.common.utils import parse_bool, safe_str

from ._internal.answer import ANSWER_FORMAT, Refused, files_hint, makes_files, json_reply, read_items
from ._internal.host import (
    FILE_SENDS_PER_RUN,
    FILES_PER_REQUEST,
    AgentContext,
    AgentHostServices,
    QuestionMedia,
    RunTools,
    WaitingFiles,
    binding_of,
)
from ._internal.utils import (
    extract_text,
    messages_to_transcript,
    now_iso,
    new_run_id,
    truncate_at_stop_words,
)

#: Seconds the link of a file listed in an answer lives: the server's cap, one hour.
_LINK_SECONDS = 3600

#: The Answer's stopReason for each way a driver's trace says its run stopped, one map for every driver.
#: ``error`` is not here: a run that failed gets ``error`` on its Answer and no content.
_STOP_REASONS = {
    'done': 'end_turn',
    'empty_plan': 'end_turn',
    'max_waves': 'max_tokens',
    'max_iterations': 'max_tokens',
    'max_steps': 'max_tokens',
}

#: Why an agent refuses a question that carries tools.
_TOOLS_REFUSED = (
    'an agent does not take tools in the question: it calls the tools wired to it. '
    'Send the question without tools, or send it to an LLM node, which takes them.'
)

#: The item model of each media kind.
_MEDIA_ITEMS = {'image': ImageItem, 'audio': AudioItem, 'video': VideoItem}


class AgentAnswerError(ExplainedError):
    """The run finished, but its final reply cannot be the answer asked for.

    A JSON question's reply is not JSON and still is not after the model was asked again
    (``JSON_ATTEMPTS`` replies in all); or the reply, a JSON one or a broken list of items, was cut
    short, which asking again cannot mend.

    An ``ExplainedError`` (a ``provider_error``): its sentence is our own, and the Answer carries it as written.
    """


class AgentRunError(ExplainedError):
    """A run that failed after it had gathered work: our own sentence for the caller, and the driver's trace.

    A driver raises it instead of returning when its run fails (agent_rocketride when a planning call
    failed). The Answer's error is its code and sentence, as for any ``ExplainedError``; the answer
    payload's stack keeps ``trace`` as the run's framework output, as a run that returns has it: the
    work gathered before the failure, and the cause in the driver's words for it (the driver sanitizes
    a provider's text before it puts it there).

    Args:
        message: The sentence, safe to show the caller.
        trace: The driver's trace, as its ``_run`` would have returned it.
        code: As ``ExplainedError``.
        reason: As ``ExplainedError``.
    """

    def __init__(
        self,
        message: str,
        trace: Any,
        code: Literal['tools_unsupported', 'invalid_request', 'provider_error'] = 'provider_error',
        reason: Optional[Literal['not_allowed']] = None,
    ) -> None:
        super().__init__(message, code=code, reason=reason)
        self.trace = trace


#: What a cancelled run says, in the log and to a parent agent's own check.
_CANCELLED = 'the request was cancelled'


class AgentCancelled(Exception):
    """The caller cancelled the request while the agent ran: the run ends here and answers nothing.

    Raised out of ``call_llm``, ``call_llm_json`` and ``call_tool`` once the engine says the request is
    cancelled (``instance.isRequestCancelled()``), and out of ``run_agent`` for a run that ended, by a return
    or a failure, on a cancelled request. No Answer is written: the engine refuses lane writes after a
    cancel and fails the request as cancelled, as it does for a media node (``MediaCancelled``).

    A driver that takes a tool's failure for an observation may catch it like any other exception. That
    costs nothing: the host adapters refuse every later call of the run, and ``run_agent`` reads the engine's
    flag itself, whatever the driver made of the exception.
    """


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

    Subclasses set `INSTRUCTIONS_ON_QUESTION = False` if their `_run` puts the
    node's instructions in the framework's own system prompt. `run_agent` then
    leaves them off the question, so the model reads them once.
    """

    FRAMEWORK: str = 'unknown'
    _AGENT_TOOL_NAME: str = 'run_agent'
    REQUIRES_MEMORY: bool = False
    INSTRUCTIONS_ON_QUESTION: bool = True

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
          4. Delegates execution to the driver's `_run(*, context, question)`.
          5. Builds the run's Answer from the model's final reply (`_answer_of`)
             and writes it to the answers lane.

        A question that carries ``tools`` is refused before anything runs:
        an agent calls the tools wired to it.

        Args:
            iInstance: Node instance (`IInstance`) provided by the engine.
            question: Incoming question object from the questions lane.
            emit_answers_lane: True for a top-level run: write the Answer to the
                answers lane, and end a failed or refused run with an error stop status.
                False for a sub-agent run (an agent called as another agent's tool), which
                shares its parent's status stream and returns its answer as a tool result.

        Returns:
            The answer JSON payload a parent agent reads as this agent's tool result:
            ``content`` (the answer's text), ``meta``, ``stack``, and ``items`` when
            the answer holds media.
        """
        started_at = now_iso()
        run_id = new_run_id()
        debug(f'agent base run_agent run_id={run_id} framework={self.FRAMEWORK}')

        # Refused before the host is built, so no tool node is queried and no model called
        expect_json = bool(getattr(question, 'expectJson', False))
        if getattr(question, 'tools', None):
            return self._refuse_tools(iInstance, run_id, started_at, expect_json, emit_answers_lane)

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
                instructions = self.instructions_of(iInstance) if self.INSTRUCTIONS_ON_QUESTION else []
                question_media = _question_media(question)

                # The task's id is deliberately not read here. It is the
                # control's registry key, an internal handle. This payload is
                # what a parent agent hands to its model when this agent runs
                # as its tool, so it must never carry server internals.

                # Build the per-call context inline.  Channels come from the
                # cached host; metadata is stamped fresh per call.
                context = AgentContext(
                    invoker=iInstance,
                    llm=host.llm,
                    # The host's tools, and the agent's own get_file when the run has a file to fetch
                    # (decided below, once the context exists for the driver to name its delegates)
                    tools=RunTools(host.tools, bool(question_media)),
                    memory=host.memory,
                    run_id=run_id,
                    pipe_id=iInstance.instance.pipeId if iInstance.instance else 0,
                    framework=self.FRAMEWORK,
                    started_at=started_at,
                    # Captured here, inside the call: an event a library
                    # delivers after it returned still reaches this caller
                    binding=binding_of(iInstance),
                    question_media=QuestionMedia(question_media),
                )

                # Whether a tool that makes files can reach the run: its own, or a delegate's the driver
                # names (file_tools). Asked at most once, and only when something depends on it
                reaches: List[bool] = []

                def files_can_be_made() -> bool:
                    if not reaches:
                        reaches.append(any(makes_files(tools) for tools in self.file_tools(context)))
                    return reaches[0]

                # A delegate's tool can make a file the run's own model, or another delegate's, has to
                # look at: get_file is offered then too, before any driver reads its tools
                context.tools.offers_files = bool(question_media) or files_can_be_made()

                attached = _attached_files(question_media)
                # Add this call's instructions to a copy: the lane hands this same
                # Question to every listener, so the next agent must not see them
                question = question.model_copy(
                    update={
                        'instructions': list(question.instructions or []),
                        'context': list(question.context or []),
                    }
                )
                for inst in instructions:
                    question.addInstruction('Additional Instruction', inst.strip())
                if not expect_json:
                    # Every run is told how to answer, whatever tools it has: normally, and as the
                    # list of items only to hand over a file. A JSON question is answered with its value
                    question.addInstruction('Answer Format', ANSWER_FORMAT)
                if attached:
                    # The question's own files reach a tool by path; to the
                    # model itself they go through attach_question_media
                    question.addContext(attached)

                # And execute
                content, raw = self._run(
                    context=context,
                    question=question,
                )

                # A run that came back on a cancelled request (its driver took the cancelled tool's
                # failure for an observation, and gave a reply) has no answer: the person stopped it
                if _cancelled(iInstance):
                    raise AgentCancelled(_CANCELLED)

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

                # The Answer, built once for every agent type from the model's final reply
                answer, content = self._answer_of(context, question, content, raw, expect_json=expect_json)

                # Building the answer takes time too (a link for each file, the model asked again): a
                # request stopped meanwhile has no answer either, for a sub-agent's caller as for the lane
                if _cancelled(iInstance):
                    raise AgentCancelled(_CANCELLED)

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

                # A parent agent's tool result carries the files this agent listed, by path,
                # so its own registry finds them and its model can list them in turn
                if answer.media():
                    answer_payload['items'] = [item.model_dump() for item in answer.items()]

                stack: List[Dict[str, Any]] = []
                stack.append(
                    {'kind': 'RocketRide.agent.raw.v1', 'name': 'framework.output', 'payload': _json_safe(raw)}
                )
                answer_payload['stack'] = stack

                debug(f'agent base _run completed run_id={run_id} content_len={len(content or "")}')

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
                answer = _error_answer('provider_error', guard_message, expect_json)
                # The run's last status may have said "done"; the refusal must be the last word.
                # Only a top-level run ends the stream: a sub-agent shares its parent's, and
                # its refusal is the parent's tool result, not the end of the parent's run.
                if emit_answers_lane:
                    self._send_stop_status(iInstance, run_id, 'Answer refused: no tool was called.')

            except Exception as e:
                # A run that failed on a cancelled request was stopped, not broken, whatever the driver
                # or its framework made of the cancel on the way (a wrapped error, a retry that gave up).
                # The engine's flag decides, never the exception's class or words. Nothing is answered:
                # the engine refuses the lane and fails the request as cancelled. A sub-agent raises
                # the same, so its parent, on the same request, ends too
                if isinstance(e, AgentCancelled) or _cancelled(iInstance):
                    debug(f'agent base run_id={run_id}: the request was cancelled; the run ends with no answer')
                    if isinstance(e, AgentCancelled):
                        raise
                    raise AgentCancelled(_CANCELLED) from e

                error_type = type(e).__name__
                error_message = str(e)
                # The provider's raw text can echo the key it refused: what is logged is sanitized
                said = sanitize_provider_message(error_message)
                error(f'agent base _run failed run_id={run_id} type={error_type} message={said}')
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
                if isinstance(e, AgentRunError):
                    # The work the run gathered before it failed, and the cause, as the driver traced them
                    stack.append(
                        {'kind': 'RocketRide.agent.raw.v1', 'name': 'framework.output', 'payload': _json_safe(e.trace)}
                    )
                answer_payload['stack'] = stack
                # A failure is `error` on the Answer and no content: our own sentence, or the type alone
                answer = Answer(expectJson=expect_json, error=_failure_error(e))

            if emit_answers_lane:
                debug(
                    f'agent base emitting answer run_id={answer_payload.get("meta", {}).get("run_id")} framework={answer_payload.get("meta", {}).get("framework")}'
                )
                # The whole turn's total (every model call the run made, across threads
                # and sub-agents), read back from the turn collector.
                usage = read_usage()
                if usage:
                    answer.tokens = usage  # shown in the Trace "Tokens" grid on the answers lane
                iInstance.instance.writeAnswers(answer)

        return answer_payload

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
        - content: the model's final reply, unchanged. The base builds the
          Answer from it (`_answer_of`): a reply that is the JSON array of
          items is read as that list, so a driver must not wrap or reformat
          it; a JSON value the framework parsed is handed back as JSON text,
          never as a Python repr.
        - raw: framework-native output object/state for trace/debugging. A
          dict may say why the run stopped in ``stop_reason``: ``done``; a
          step limit (``max_waves``, ``max_iterations``, ``max_steps``), which
          maps to ``max_tokens``; or ``error`` (with the cause in ``error``),
          which makes the Answer a failure.

        A driver that fails raises. One that fails after it gathered work raises
        ``AgentRunError`` with its trace: the Answer's error is its sentence, and
        the payload keeps the trace as a returned run's is kept.
        """
        raise NotImplementedError

    # =========================================================================
    # THE ANSWER
    # =========================================================================
    def _answer_of(
        self,
        context: AgentContext,
        question: Question,
        content: str,
        raw: Any,
        *,
        expect_json: bool,
    ) -> Tuple[Answer, str]:
        """
        Build the run's Answer from the model's final reply, the same way for every agent type.

        - A run whose trace says ``stop_reason: error`` is a failure: ``error``
          set, no content.
        - A JSON question gets one json item, the reply's JSON value.
        - A reply that is a list of items gives those items in the list's order,
          whatever tools the run has: a file it names must be one this run's
          tools produced (``context.media``), and gets its path, a fresh link and
          the link's expiry. A file produced and not listed is not in the answer
          and stays in `.tmp`: nothing is deleted.
        - Any other reply is prose: one text item, as written, with no further
          model call.

        A reply that cannot be read (a JSON question's reply that is not JSON, a
        list of items that is broken) is sent back: the model is asked again with
        the reason (``_read``). A list still broken after that is the answer as
        written, one text item; a JSON reply still not JSON fails the run.

        ``stopReason`` is mapped once here, for every driver: finished is
        ``end_turn``, a step limit ``max_tokens``.

        Args:
            context: The run's context (its produced files, its invoker's files door).
            question: The question the run was given, with the instructions ``run_agent`` added.
            content: The model's final reply, as the driver returned it.
            raw: The driver's trace; a dict may carry ``stop_reason`` and ``error``.
            expect_json: The question set ``expectJson``.

        Returns:
            ``(answer, text)``: the Answer, and the text a parent agent reads as
            this agent's tool result (the reply as written, or the listed text).

        Raises:
            AgentAnswerError: A JSON question's reply is not JSON, and neither are the replies it was
                asked again for; or a reply that cannot be read was cut short.
        """
        reason = raw.get('stop_reason') if isinstance(raw, dict) else None
        if reason == 'error':
            # The driver ended the run on a failure and answered anyway: the failure stands.
            # Its text can be the provider's words, so it stays in the payload, never in
            # error.message. A driver with a sentence of its own raises AgentRunError instead
            return _error_answer('provider_error', 'the agent run failed', expect_json), content

        answer = Answer(expectJson=expect_json)
        answer.stopReason = _STOP_REASONS.get(reason, 'end_turn') if isinstance(reason, str) else 'end_turn'

        if expect_json:
            value, content = self._read(context, question, content, reason, json_reply, _JSON_AGAIN, _FAILS)
            answer.setItems([JsonItem(value=value)])
            return answer, content

        def listed(reply: str) -> Optional[List[Dict[str, Any]]]:
            try:
                return read_items(reply, context.media)
            except Refused as exc:
                said = f"the agent's final reply is not a valid list of items: {exc}"
                raise Refused(said, exc.unknown_file) from exc

        items, content = self._read(context, question, content, reason, listed, _ITEMS_AGAIN, _AS_WRITTEN)
        if items is None:
            # Prose: the answer as written
            answer.setItems([TextItem(value=content)])
            return answer, content

        answer.setItems(_spaced([self._item_of(context, item) for item in items]))
        return answer, answer.getText()

    def _read(
        self,
        context: AgentContext,
        question: Question,
        content: str,
        reason: Any,
        read: Callable[[str], Any],
        again: str,
        at_last: str,
    ) -> Tuple[Any, str]:
        """
        Read the final reply, asking the model again for one that cannot be read: ``JSON_ATTEMPTS`` replies in all.

        The one repair of every driver's final reply, as the LLM node repairs a JSON reply
        (``ChatBase._json_reply``). A reply ``read`` refuses is sent back to the agent's model with the
        question, the reply itself and the reason (``_asked_again``; for a file it named wrongly, the
        files it may list as well), through ``call_llm``: no tools, and
        none of the framework's own conversation, so what comes back is the answer and nothing else. A
        reply that was cut short (the run's step limit, the model's output limit) is not asked again:
        the same budget would cut it again, so it fails at once with that sentence.

        What becomes of a last reply that still cannot be read is the caller's (``at_last``). A JSON
        question fails, with a sentence of our own that quotes nothing of the reply: a caller that asked
        for JSON must not get text. A list of items is shown as it was written, as one text item, with a
        warning in the log: a reply that only resembles a list is an answer all the same, and a reply
        shown as written is better than a failed run.

        Args:
            context: The run's context.
            question: The question the run was given.
            content: The final reply, as the driver returned it.
            reason: The driver's ``stop_reason``, or None.
            read: Reads one reply, raising ``ValueError`` with the reason for one it refuses.
            again: How the model is to reply this time (``_JSON_AGAIN``, ``_ITEMS_AGAIN``).
            at_last: ``_FAILS`` or ``_AS_WRITTEN``: what becomes of a last reply that cannot be read.

        Returns:
            ``(value, reply)``: what ``read`` made of the first reply it accepted, and that reply;
            ``(None, reply)`` for a last reply taken as written.

        Raises:
            AgentAnswerError: The reply was cut short, or the last reply still cannot be read (``_FAILS``).
            AgentCancelled: The request was cancelled while the model was asked again.
        """
        attempt = 1
        while True:
            try:
                return read(content), content
            except ValueError as exc:
                why = str(exc)
                cut = _cut_short(reason, context, content)
                if cut:
                    raise AgentAnswerError(f'{cut}: {why}') from exc
                if attempt == JSON_ATTEMPTS:
                    if at_last == _AS_WRITTEN:
                        warning(
                            f'agent base run_id={context.run_id}: final reply {attempt} refused ({why}); '
                            'it is the answer as written'
                        )
                        return None, content
                    raise AgentAnswerError(f'{why} (asked {JSON_ATTEMPTS} times)') from exc
                warning(f'agent base run_id={context.run_id}: final reply {attempt} refused ({why}); asking again')
                # The files the answer may list are for the model alone: they are the run's data,
                # and stay out of the log line above and out of the Answer's error
                if isinstance(exc, Refused) and exc.unknown_file:
                    why = f'{why}. {files_hint(context.media)}'
            attempt += 1
            content = self.call_llm(context, _asked_again(question, content, why, again))
            if not isinstance(content, str):
                content = safe_str(content)

    def _item_of(self, context: AgentContext, item: Dict[str, Any]) -> Any:
        """
        The Answer item for one entry of the final reply, a listed file with its fresh link.

        Args:
            context: The run's context.
            item: A wire-form item dict from `read_items`.

        Returns:
            A text, json, image, audio or video item model.
        """
        kind = item['type']
        if kind in _MEDIA_ITEMS:
            value = dict(item['value'])
            url, expires = self._fresh_link(context, value['path'])
            if url:
                value['url'], value['urlExpires'] = url, expires
            return _MEDIA_ITEMS[kind](value=MediaValue(**value))
        if kind == 'json':
            return JsonItem(value=item['value'])
        return TextItem(value=item['value'])

    def _fresh_link(self, context: AgentContext, path: str) -> Tuple[str, str]:
        """
        A link to a listed file, through the invoker's files door on the file's `.tmp`, and when it expires.

        Args:
            context: The run's context; its invoker's ``files`` is the door.
            path: The file's client path (``.tmp/<rest>``, ``@<word>/.tmp/<rest>``, ``=team/<id>/.tmp/<rest>``).

        Returns:
            ``(url, urlExpires)``, the expiry as ISO-8601 UTC; ``('', '')`` when no
            link could be made (the item then keeps its path, and any link the tool gave).
        """
        location = tmp_location(path)
        if location is None:
            return '', ''
        scope, rest = location
        expires = (datetime.now(timezone.utc) + timedelta(seconds=_LINK_SECONDS)).strftime('%Y-%m-%dT%H:%M:%SZ')
        try:
            files = getattr(context.invoker, 'files', None)
            if files is None:
                return '', ''
            door = files.tmp.at(scope) if scope else files.tmp
            url = safe_str(door.get_url(rest, expires_in=_LINK_SECONDS))
        except Exception as exc:
            warning(
                f'agent base run_id={context.run_id}: no link for a listed file ({type(exc).__name__}); it keeps its path'
            )
            return '', ''
        return (url, expires) if url else ('', '')

    def _refuse_tools(
        self,
        iInstance: Any,
        run_id: str,
        started_at: str,
        expect_json: bool,
        emit_answers_lane: bool,
    ) -> Dict[str, Any]:
        """
        Refuse a question that carries tools, before anything runs: an agent calls the tools wired to it.

        Args:
            iInstance: The node instance.
            run_id: The run's id.
            started_at: When the run started.
            expect_json: The question set ``expectJson``.
            emit_answers_lane: True for a top-level run: the error Answer is written
                and the run's last status says why it stopped.

        Returns:
            The answer payload, ``stop_reason`` ``error``.
        """
        warning(f'agent base run_id={run_id}: refused a question that carries tools')
        payload: Dict[str, Any] = {
            'content': _TOOLS_REFUSED,
            'meta': {
                'framework': self.FRAMEWORK,
                'agent_id': self._agent_id(iInstance),
                'run_id': run_id,
                'started_at': started_at,
                'ended_at': now_iso(),
                'tool_calls': 0,
                'stop_reason': 'error',
            },
            'stack': [
                {
                    'kind': 'RocketRide.agent.error.v1',
                    'name': 'invalid_request',
                    'payload': {'type': 'invalid_request', 'message': _TOOLS_REFUSED},
                }
            ],
        }
        if emit_answers_lane:
            self._send_stop_status(iInstance, run_id, 'Question refused: an agent does not take tools in the question.')
            iInstance.instance.writeAnswers(_error_answer('invalid_request', _TOOLS_REFUSED, expect_json))
        return payload

    # =========================================================================
    # HOOK: THE TOOLS THAT CAN MAKE A FILE OF THIS RUN
    # =========================================================================
    def file_tools(self, context: AgentContext) -> Iterator[Any]:
        """
        HOOK: the tools channels whose tools can make a file of this run.

        ``run_agent`` offers ``get_file`` to the run's model, and to its delegates',
        when one of these channels has a tool that makes files (or the question
        carries one). It decides nothing about how the run answers. The base yields
        the run's own channel. A driver whose delegates have tools of their own,
        sharing the run's files (``context.media``), yields theirs after it: the
        CrewAI manager's crew members, a Deep Agent's sub-agents. The channels are
        read in order and only until one has such a tool, so a driver describes
        its delegates only when the run's own tools have none.

        Args:
            context: The run's context.

        Yields:
            Tools channels (each with a ``list`` of tool descriptors).
        """
        yield context.tools

    # =========================================================================
    # A DELEGATE'S TOOLS
    # =========================================================================
    def run_tools(self, context: AgentContext, tools: Any) -> RunTools:
        """
        The tools channel of a delegate of this run: its own tools, and the agent's ``get_file`` as the run offers it.

        A driver that builds a delegate's context by hand (the CrewAI manager's crew members, a Deep
        Agent's sub-agents) passes the delegate's tools through here, so the delegate's model can ask
        for a file of the run as the run's own model can: the question's files, and those any tool of
        the run produced, are shared with it (``question_media``, ``media``).

        Args:
            context: The run's context.
            tools: The delegate's own tools channel (``AgentHostServices(delegate).tools``).

        Returns:
            The channel for the delegate's context.
        """
        offered = isinstance(context.tools, RunTools) and context.tools.offers_files
        return RunTools(tools, offered or makes_files(tools))

    # =========================================================================
    # HOOK: THE QUESTION'S OWN MEDIA TO THE AGENT'S MODEL
    # =========================================================================
    def attach_question_media(self, context: AgentContext, prompt: Question) -> Question:
        """
        HOOK: hand the question's own image, audio and video items to the agent's model.

        Every prompt the base sends the agent's model passes through here
        (`call_llm`, `call_llm_json`), so every framework gets this at once. The
        run's question media (``context.question_media``) go with the first prompt
        of the run, as items the LLM node reads from the caller's ``.tmp`` and sends
        its model: that prompt leases them (``QuestionMedia.lease``), and
        sub-agent contexts share the same ``QuestionMedia``, so they are handed on
        once per run. Every later prompt is sent without media items: a framework
        that copies the caller's Question into each prompt (agent_rocketride's
        planner) would otherwise send the files with every call. The files also
        reach a tool by their paths (the context ``run_agent`` adds).

        The lease is settled by the adapter that sends the prompt (``_ask``): the
        files count as sent once that request came back, and a request that failed
        gives them back for the next prompt, once.

        A turn-mode prompt (``messages``) takes no items and is sent as it is,
        leaving the media, and any file the model asked for (``get_file``), for the
        next prompt that is not one. No agent type sends turn-mode prompts today; one
        that does must carry a file as a content block of its last user message,
        which nothing here does yet.

        Args:
            context: The run's context.
            prompt: The Question about to be sent to the model.

        Returns:
            The Question to send: a copy when its items change, never the caller's own.
        """
        if prompt.isTurn():
            return prompt
        held = [item for item in prompt.items if not is_media_item(item)]
        carries_media = len(held) != len(prompt.items)
        media = context.question_media.lease()
        if media:
            # A copy of the caller's Question already holds its media, in the caller's order
            return prompt if carries_media else prompt.model_copy(update={'items': [*prompt.items, *media]})
        return prompt.model_copy(update={'items': held}) if carries_media else prompt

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
        result = self._ask(
            context, q, lambda sent: IInvokeLLM.Ask(question=sent, stop=stop_words, **{EXPLAINED_AS_ANSWER: True})
        )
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

        result = self._ask(context, q, lambda sent: IInvokeLLM.Ask(question=sent, **{EXPLAINED_AS_ANSWER: True}))
        return result.getJson()

    def _ask(self, context: AgentContext, prompt: Question, envelope: Any) -> Any:
        """
        Send one prompt to the run's model with the files it is due, and settle them by how the call ended.

        The prompt carries the question's own media when no prompt of the run has (``attach_question_media``),
        and the files this context's model asked for since its last request (``get_file``). Both count as sent
        only when the request came back. One that failed gives the question's media back for the next prompt,
        once, and puts the asked-for files back on the waiting list, each once in the run: a request that failed for something
        else (a chat too long for the model, which the driver shortens and sends again) must not leave every
        later request without them. Neither comes back after a failure the model node explains as the caller's
        to fix (``invalid_request``, a file it refuses among them): sent again, it is refused again.

        Args:
            context: The run's context.
            prompt: The Question to send.
            envelope: Builds the engine's Ask from the Question as it is sent.

        Returns:
            The model node's reply.

        Raises:
            AgentCancelled: The request is cancelled.
            ExplainedError: The model node explained a failure.
        """
        sent = self.attach_question_media(context, prompt)
        sent, asked_for = _with_waiting_files(context, sent)
        try:
            result = _uncancelled(context, lambda: _asked(context.llm.invoke(envelope(sent))))
        except Exception as exc:
            to_fix = isinstance(exc, ExplainedError) and exc.code == 'invalid_request'
            context.question_media.settle(False, callers_to_fix=to_fix)
            if asked_for and not to_fix:
                # Once per file in the run: a framework that sends a failed request again and again on
                # this context (CrewAI retries its agent) does not carry the file every time
                context.waiting_media.put_back(asked_for, context.question_media)
            raise
        context.question_media.settle(True)
        _note_model_stop(context, result)
        return result

    def model_context_length(self, context: AgentContext) -> Optional[int]:
        """
        Return the context window, in tokens, of the model this run's LLM node uses.

        Frameworks that budget their own conversation (CrewAI, for one) need this
        number: without it they fall back to a small fixed default and start
        compacting or dropping the conversation long before the model is full.

        Args:
            context: The current agent run context.

        Returns:
            A positive token count, or ``None`` when the model node cannot say
            (the call failed or returned something that is not a positive
            number). The caller picks its own fallback.
        """
        from rocketlib.types import IInvokeLLM

        try:
            size = context.llm.invoke(IInvokeLLM.GetContextLength())
        except Exception as e:
            warning(f'agent: the model node did not give its context length: {type(e).__name__}: {e}')
            return None
        if isinstance(size, bool) or not isinstance(size, (int, float)) or not 1 <= size < float('inf'):
            warning(f'agent: the model node gave no usable context length ({size!r})')
            return None
        return int(size)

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

        The media values in the result (an item ``{"type": "image", "value":
        {"mimeType", "path"}}`` or a bare ``{"mimeType", "path"}``, its path under
        a caller's `.tmp`) are registered on ``context.media``: the files the
        model may list in its answer. The result itself is returned unchanged.

        Returns:
            The raw tool output (whatever the tool returned).

        Raises:
            AgentCancelled: The request is cancelled: before the tool is invoked (it is not,
                and not counted), or once it failed or returned on a cancelled request.
        """
        # A cancelled request invokes nothing more: the person stopped the run
        if _cancelled(context.invoker):
            raise AgentCancelled(_CANCELLED)

        # The agent's own tool: answered here, for every agent type. It reaches no node, and it is
        # not the run grounding itself in a tool (the require_tool_call guard does not count it)
        if isinstance(context.tools, RunTools) and context.tools.owns(tool_name):
            return _get_file(context, args)

        # Record the invocation for the require_tool_call guard.  This adapter
        # is the single choke point every framework driver routes real tool
        # calls through, so counting here covers all agent frameworks at once.
        # Recorded before invoke() so a tool that raises still counts — the
        # agent genuinely attempted to use a tool, which is not fabrication.
        # (Local reads such as memory.peek never reach this adapter and so are
        # correctly excluded from "did the agent ground itself in a tool".)
        context.invoked_tools.append(tool_name)
        result = _uncancelled(context, lambda: context.tools.invoke(tool_name, args))

        # The files this tool produced: the answer may list only these. Best effort:
        # a result that cannot be scanned costs only its files' place in the answer
        try:
            context.media.add_from(result)
        except Exception as exc:
            warning(f'agent base: the result of {tool_name} was not scanned for media: {type(exc).__name__}')
        return result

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


# =============================================================================
# MODULE HELPERS
# =============================================================================


def _question_media(question: Any) -> List[MediaItem]:
    """The question's own image, audio and video items, in order (none for a question without items)."""
    return [item for item in (getattr(question, 'items', None) or []) if is_media_item(item)]


def _attached_files(media: List[MediaItem]) -> str:
    """
    The context line that names the question's files by path, so the model can give one to a tool; '' for none.

    A file with no path (a link or inline data only) cannot be handed to a tool and is not named.
    """
    lines = [f'- {item.type} ({item.value.mimeType}): {item.value.path}' for item in media if item.value.path]
    if not lines:
        return ''
    return 'Files given with this question. A tool that takes a file takes its path:\n' + '\n'.join(lines)


def _cancelled(invoker: Any) -> bool:
    """
    Whether the caller cancelled the request `invoker` serves: one read of the engine's flag.

    The flag is the request's (``instance.isRequestCancelled()``): the agent, the model node it asks and
    every tool node it calls run on the one request, so a cancel seen by any of them is seen here. A
    node's failure crosses the engine's invoke as a plain ``Exception`` with its words alone, so the
    flag, never the exception, says a failure was a cancel.

    Only the engine's own True counts. A binding without the flag (an older engine, a run with no
    instance) answers False, as ``ai.common.media.job`` takes it.

    Args:
        invoker: The node instance (``IInstance``) of the run, or None.
    """
    asked = getattr(getattr(invoker, 'instance', None), 'isRequestCancelled', None)
    return asked is not None and asked() is True


def _uncancelled(context: AgentContext, call: Any) -> Any:
    """
    Make one host call (the model, a tool) of a run, unless its request is cancelled.

    Refused before it starts on a cancelled request. A call that fails, or returns, on a request that was
    cancelled meanwhile raises ``AgentCancelled``: the failure is the cancel reaching the node that
    worked, and a result that arrived after the person stopped the run is not acted on.

    Args:
        context: The run's context.
        call: The call, taking nothing.

    Returns:
        What `call` returned.

    Raises:
        AgentCancelled: The request is cancelled.
    """
    if _cancelled(context.invoker):
        raise AgentCancelled(_CANCELLED)
    try:
        result = call()
    except Exception as exc:
        if _cancelled(context.invoker):
            raise AgentCancelled(_CANCELLED) from exc
        raise
    if _cancelled(context.invoker):
        raise AgentCancelled(_CANCELLED)
    return result


def _reachable_files(context: AgentContext) -> List[str]:
    """The paths ``get_file`` serves: the question's own files, then those this run's tools produced."""
    paths = context.question_media.paths()
    return [*paths, *(path for path in context.media.paths() if path not in paths)]


def _refused(note: str) -> Dict[str, Any]:
    """What ``get_file`` answers when it sends nothing: words for the model, never an exception."""
    return {'sent': False, 'note': note}


def _get_file(context: AgentContext, args: Any) -> Dict[str, Any]:
    """
    Answer the agent's own ``get_file`` tool: put one file of the run on the caller's next request to its model.

    The file is not returned: a model reads an image, audio or video as a media item of a request, not as
    text. It goes on this context's waiting list, and this context's next prompt carries it (``_ask``).

    Only two sets of files are reachable, each by the exact path it was given under: the question's own
    (``context.question_media``) and those this run's tools produced (``context.media``). Nothing else
    under a ``.tmp``, and no other path, is looked at. Every answer that sends nothing is words the model
    reads, built from those two sets alone: the path it asked for is not repeated, and nothing of the
    server's is named.

    Three bounds keep a model that asks in a loop from being served: a file already waiting is not queued
    twice, one request carries at most ``FILES_PER_REQUEST`` asked-for files, and one file is sent again at
    most ``FILE_SENDS_PER_RUN`` times in the run, its delegates included.

    Args:
        context: The context of the agent whose model called the tool.
        args: The tool's arguments: ``{"path": "<exact path>"}``.

    Returns:
        ``{"sent": bool, "note": str}``.
    """
    path = args.get('path') if isinstance(args, dict) else None
    item: Any = context.question_media.at(path) if isinstance(path, str) else None
    if item is None and isinstance(path, str):
        made = context.media.at(path)
        if made is not None:
            value = {name: made[name] for name in made if name != 'type'}
            item = _MEDIA_ITEMS[made['type']](value=MediaValue(**value))
    if item is None:
        reachable = _reachable_files(context)
        listed = ', '.join(reachable) if reachable else 'none'
        return _refused(f'That is not a file of this conversation. Give the exact path of one of these: {listed}.')

    # One step, under the waiting list's lock: tool calls of one context can run side by side
    refused = context.waiting_media.admit(item, context.question_media)
    if refused == WaitingFiles.WAITING:
        return _refused('That file is already going with your next request.')
    if refused == WaitingFiles.FULL:
        return _refused(
            f'{FILES_PER_REQUEST} files are already going with your next request. Ask for this one after it.'
        )
    if refused == WaitingFiles.SPENT:
        return _refused(
            f'That file was already sent to you again {FILE_SENDS_PER_RUN} times in this conversation. '
            'It is not sent again.'
        )
    return {'sent': True, 'note': 'The file goes with your next request. You will see it there.'}


def _with_waiting_files(context: AgentContext, prompt: Question) -> Tuple[Question, List[Any]]:
    """
    The prompt with the files this context's model asked for, and those files, taken off the waiting list.

    A file the prompt already carries (the question's own, on the run's first prompt) is not added a second
    time. A turn-mode prompt takes no items: it is returned as it is and the files go on waiting.

    Args:
        context: The run's context.
        prompt: The Question about to be sent.

    Returns:
        ``(prompt, asked_for)``: the Question to send (a copy when it gains items), and the files taken
        off the waiting list, for ``_ask`` to put back when the request fails.
    """
    if prompt.isTurn():
        return prompt, []
    asked_for = context.waiting_media.take()
    if not asked_for:
        return prompt, []
    carried = {item.value.path for item in prompt.items if is_media_item(item)}
    added = [item for item in asked_for if item.value.path not in carried]
    return (prompt.model_copy(update={'items': [*prompt.items, *added]}) if added else prompt), asked_for


#: How many cut-off replies a run's context keeps (``AgentContext.cut_off_replies``): the newest ones.
_CUT_OFF_KEPT = 8


def _note_model_stop(context: AgentContext, result: Any) -> None:
    """
    Keep the text of a reply the model cut off at its output limit (``AgentContext.cut_off_replies``).

    The text, not a flag for "the last reply": a run makes model calls its final reply does not come from
    (a tool argument formatted by the model, which can return after the final reply did), so which
    reply was cut off is told by what it said.

    Args:
        context: The run's context.
        result: What the model node answered.
    """
    if getattr(result, 'stopReason', None) != 'max_tokens':
        return
    text = extract_text(result)
    if text:
        context.cut_off_replies.append(text)
        del context.cut_off_replies[:-_CUT_OFF_KEPT]


def _cut_short(reason: Any, context: AgentContext, content: str) -> Optional[str]:
    """
    Why a final reply that cannot be read is half a reply, or None for one the model finished.

    A reply that stopped at the run's step limit, or that the model cut off at its output limit, is
    half a reply: read as plain "not valid JSON" it sends the caller looking for a formatting fault that
    is not there, and asked again under the same limit it is cut again. The step limit is the driver's
    (``stop_reason`` in its trace). The output limit is the model's, and it counts only when the reply
    that was cut off is the one that became the final reply: the final reply is found among the cut-off
    replies this context got (``AgentContext.cut_off_replies``), whole or as the part of one a driver
    kept (its text after "Answer:"), as the model wrote it or as a driver read it out of a JSON string
    of the reply (``_unescaped``).

    Args:
        reason: The driver's ``stop_reason``, or None.
        context: The run's context.
        content: The final reply, as the driver returned it.

    Returns:
        The start of the sentence for the Answer's error (the reader's own reason follows it), or None.
    """
    if isinstance(reason, str) and _STOP_REASONS.get(reason) == 'max_tokens':
        return f'the agent stopped at its step limit ({reason}) before it finished, so its last reply is not the answer'
    final = content.strip()
    if final and any(final in reply or final in _unescaped(reply) for reply in context.cut_off_replies):
        return "the model's reply was cut off at its output limit, so it is incomplete"
    return None


#: What becomes of a final reply that still cannot be read after ``JSON_ATTEMPTS`` (``AgentBase._read``).
_FAILS = 'fails'
_AS_WRITTEN = 'as written'

#: How the model is to reply when a JSON question's final reply could not be read as JSON.
_JSON_AGAIN = 'Reply with one JSON object or array and nothing else: no words before or after it.'

#: How the model is to reply when its final reply held a list of items that cannot be the answer.
_ITEMS_AGAIN = (
    'Reply with the complete answer and nothing else: in plain text, or as a valid JSON array of items '
    'as the Answer Format describes.'
)


def _asked_again(question: Question, reply: str, why: str, again: str) -> Question:
    """
    The Question that asks the agent's model for its final reply again (``AgentBase._read``).

    A copy of the run's question (its role, its instructions, the person's own words), with the reply
    that was refused as context and one more instruction: the reason, and how to reply this time. It
    is not a JSON question, so the model node does not repair it a second time on its own.

    Args:
        question: The question the run was given.
        reply: The final reply that was refused.
        why: The reason, in words the model can act on.
        again: How to reply this time.
    """
    asked = question.model_copy(
        update={
            'expectJson': False,
            'instructions': list(question.instructions or []),
            'context': list(question.context or []),
        }
    )
    asked.addContext(f'Previous reply:\n{reply}')
    asked.addInstruction(
        'CRITICAL',
        f'Your previous reply (in the context, under "Previous reply") cannot be the answer: {why}. '
        f'{again} Do not call a tool.',
    )
    return asked


#: What each escape of a JSON string stands for (``\uXXXX`` apart).
_JSON_ESCAPES = {'"': '"', '\\': '\\', '/': '/', 'b': '\b', 'f': '\f', 'n': '\n', 'r': '\r', 't': '\t'}

#: One escape of a JSON string: a backslash and the character after it, or ``\uXXXX``.
_JSON_ESCAPE = re.compile(r'\\(u[0-9a-fA-F]{4}|.)', re.S)


def _unescaped(reply: str) -> str:
    """
    A reply with the escapes of a JSON string read: what a driver holds once it took a string out of the reply.

    A driver whose model answers in an envelope (the Deep Agent's ``{"type": "final", "content": "..."}``)
    hands on the envelope's content, read out of its JSON string. A reply cut off inside that string cannot
    be parsed, so the driver salvages the content itself, and the final reply is then the reply's text with
    its escapes read: ``{\\"a\\":`` in the reply is ``{"a":`` in the final reply. Reading the escapes of the
    whole reply gives a text the salvaged content is part of. An escape that is not JSON's is left as written.

    Args:
        reply: A model reply, as the model wrote it.
    """

    def read(match: Any) -> str:
        escape = match.group(1)
        if escape[0] == 'u' and len(escape) == 5:
            return chr(int(escape[1:], 16))
        return _JSON_ESCAPES.get(escape, match.group(0))

    return _JSON_ESCAPE.sub(read, reply)


def _spaced(items: List[Any]) -> List[Any]:
    """
    The answer's items with a blank line after every text item that another text item follows.

    Each text item is a thing of its own for the person ("Step one.", then "Step two."), and what reads
    an answer as text (``Answer.getText``: Discord, text to speech, a caller that prints it) joins the
    text items with nothing between them: "Step one.Step two.". The break is put where the agent
    builds the items, so every reader has it, and the SDKs' join, which every other answer uses too,
    is left as it is. A blank line is a paragraph in a chat, a pause in speech, and plain to a model
    that reads the text as a tool result. Two text items already apart are left as written: one that
    ends on a line break, or whose next text item starts with one (a driver that lays out its own
    findings, as the CrewAI manager does).

    Args:
        items: The answer's item models, in order.

    Returns:
        The items; a text item is replaced by a copy only when it gains the break.
    """
    texts = [index for index, item in enumerate(items) if isinstance(item, TextItem)]
    spaced = list(items)
    for index, following in zip(texts, texts[1:]):
        value, then = items[index].value, items[following].value
        if isinstance(value, str) and isinstance(then, str) and not value.endswith('\n') and not then.startswith('\n'):
            spaced[index] = TextItem(value=value + '\n\n')
    return spaced


def _asked(result: Any) -> Any:
    """
    The model node's reply to an agent's model call, or the failure the node explained, raised on this side.

    ``call_llm`` and ``call_llm_json`` ask the node to answer a failure it explains as the Answer's ``error``
    (``EXPLAINED_AS_ANSWER``): raised in the node, it would reach this side of the engine's invoke as a plain
    ``Exception`` with the message alone. It is raised here again as an ``ExplainedError`` with the node's
    code and sentence, so a driver passes it through as written and the run never reads it as an empty reply.

    Args:
        result: What the invoke returned.

    Returns:
        ``result``, when it is not an Answer that failed.

    Raises:
        ExplainedError: The Answer holds an ``error``.
    """
    if isinstance(result, Answer) and result.error is not None:
        raise ExplainedError(result.error.message, code=result.error.code, reason=result.error.reason)
    return result


def _failure_error(e: Exception) -> AnswerError:
    """
    The error of a run that raised, under the AnswerError contract: our own sentence, else the exception type alone.

    A failure our own code explains (``ExplainedError``: the model node's sentence for a refused key or a rate
    limit, a final reply that is not the JSON asked for) keeps its code and its sentence. Any other names only
    its type: a provider's text can hold URLs, request ids, organization names or keys, and it stays in the
    run log.

    Args:
        e: What the run raised.
    """
    if isinstance(e, ExplainedError):
        return AnswerError(code=e.code, reason=e.reason, message=str(e))
    return AnswerError(code='provider_error', message=f'the agent run failed ({type(e).__name__})')


def _error_answer(code: str, message: str, expect_json: bool) -> Answer:
    """
    The Answer of a run that failed or was refused: ``error`` set, no content, no ``stopReason``.

    Args:
        code: The AnswerError code (``invalid_request``, ``provider_error``).
        message: What went wrong, safe to show the caller.
        expect_json: The question set ``expectJson``.
    """
    return Answer(expectJson=expect_json, error=AnswerError(code=code, message=message or 'the agent run failed'))
