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

"""DeepAgents driver implementing the shared `ai.common.agent.AgentBase` interface."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from rocketlib import ToolDescriptor

from ai.common.agent import AgentBase, AgentContext
from ai.common.agent.types import AgentRunResult
from ai.common.agent._internal.protocol import FINAL_SENTINEL, parse_reply, run_model_turn
from ai.common.schema import Question

from ai.common.utils import langchain_messages_to_transcript, normalize_bound_tools
from ai.common.utils import safe_str
from ai.common.util import ExplainedError


# ────────────────────────────────────────────────────────────────────────────────
# FRAMEWORK WRAPPER BUILDERS — DRIVER-PRIVATE MODULE HELPERS
# ────────────────────────────────────────────────────────────────────────────────


def _build_deepagent_llm(agent_base: AgentBase, context: AgentContext) -> Any:
    """Build a LangChain BaseChatModel that delegates to AgentBase.call_llm.

    DeepAgents is built on LangChain/LangGraph and shares the same model
    interface as the langchain driver.  The wrapper converts a LangChain
    message list into a plain-text transcript, prepends the JSON tool-call
    protocol prompt, calls ``agent_base.call_llm``, and parses the response
    envelope back into a ``ChatResult``.  Up to three attempts are made when
    the LLM produces malformed JSON.
    """
    from langchain_core.language_models import BaseChatModel
    from langchain_core.messages import AIMessage, HumanMessage
    from langchain_core.messages.utils import count_tokens_approximately
    from langchain_core.outputs import ChatGeneration, ChatResult

    class RocketRideToolCallingChatModel(BaseChatModel):
        """LangChain BaseChatModel that routes inference through AgentBase.call_llm."""

        _bound_tools: List[Dict[str, Any]]

        def __init__(self):
            super().__init__()
            self._bound_tools: List[Dict[str, Any]] = []

        @property
        def _llm_type(self) -> str:
            return 'rocketride-host-llm'

        @property
        def _identifying_params(self) -> Dict[str, Any]:
            return {'framework': 'rocketride', 'adapter': 'tool_calling_json'}

        def bind_tools(self, tools: Any, **kwargs: Any) -> 'RocketRideToolCallingChatModel':
            try:
                self._bound_tools = normalize_bound_tools(tools)
            except Exception:
                self._bound_tools = []
            return self

        # deepagents' middleware asks the model to count tokens; BaseChatModel's
        # fallback needs `transformers` (not bundled) and only knows GPT-2 anyway.
        # The host LLM is opaque to us, so approximate counting is both sufficient
        # and dependency-free.
        def get_num_tokens(self, text: str) -> int:
            return count_tokens_approximately([HumanMessage(content=safe_str(text))])

        def get_token_ids(self, text: str) -> List[int]:
            # No real tokenizer; synthesize an id list of the right length so
            # len(get_token_ids(text)) == get_num_tokens(text) still holds.
            return list(range(self.get_num_tokens(text)))

        def get_num_tokens_from_messages(self, messages: Any, tools: Any = None) -> int:
            return count_tokens_approximately(messages)

        def _generate(self, messages: Any, stop: Any = None, run_manager: Any = None, **kwargs: Any) -> Any:
            transcript = langchain_messages_to_transcript(messages)
            tool_hint = _tool_call_protocol_prompt(self._bound_tools)
            prompt = (tool_hint + '\n\n' + transcript).strip()

            def ask(feedback: str) -> Any:
                return agent_base.call_llm(
                    context,
                    prompt + feedback,
                    role='You are a helpful assistant.',
                    stop_words=stop,
                )

            reply = run_model_turn(ask, allow_parallel=True)
            message = AIMessage(content=reply.content, tool_calls=reply.tool_calls)
            return ChatResult(generations=[ChatGeneration(message=message)])

        async def _agenerate(self, messages: Any, stop: Any = None, run_manager: Any = None, **kwargs: Any) -> Any:
            # Async hook for LangGraph's async path.  Bridges the blocking engine
            # LLM RPC off the event loop so concurrent subagent LLM calls don't
            # serialize on the orchestrator's loop.  The 3-attempt JSON-envelope
            # retry loop stays inside _generate — LangGraph awaits one _agenerate
            # per LLM call, retries are an implementation detail.
            return await asyncio.to_thread(self._generate, messages, stop, run_manager, **kwargs)

    return RocketRideToolCallingChatModel()


def _with_schema_text(desc: str, input_schema: Any) -> str:
    """Return the description with the input schema pasted after it, or unchanged when there is no schema to paste."""
    if not isinstance(input_schema, dict):
        return desc
    try:
        schema_text = json.dumps(input_schema, ensure_ascii=False)
    except Exception:
        return desc
    return f'{desc}\n\nTool input schema (JSON): {schema_text}'


def _build_deepagent_tools(
    agent_base: AgentBase,
    context: AgentContext,
    tool_descriptors: List[ToolDescriptor],
) -> List[Any]:
    """Convert host tool descriptors into LangChain BaseTool instances.

    The inner ``HostTool`` subclass captures `agent_base` and `context` via
    closure on the enclosing function so its `_run` method can call
    `agent_base.call_tool(context, ...)`.
    """
    from langchain_core.tools import BaseTool
    from pydantic import BaseModel, ConfigDict, Field, create_model

    class _ToolInput(BaseModel):
        """Default fallback Pydantic model for tools that lack a typed input schema."""

        input: Any = Field(default=None, description='Tool input payload')
        model_config = ConfigDict(extra='allow')

    def _make_args_schema(input_schema: Optional[Dict[str, Any]]) -> type[BaseModel]:
        """Build a typed Pydantic BaseModel from a JSON-Schema input_schema dict."""
        if not isinstance(input_schema, dict):
            return _ToolInput
        props = input_schema.get('properties', {})
        if not isinstance(props, dict) or not props:
            return _ToolInput
        required_keys = set(input_schema.get('required', []) or [])

        field_defs: Dict[str, Any] = {}
        for key, prop in props.items():
            if not isinstance(key, str) or not key:
                continue
            if not isinstance(prop, dict):
                prop = {}
            desc = prop.get('description', '')
            if key in required_keys:
                field_defs[key] = (Any, Field(..., description=desc))
            else:
                default = prop.get('default', None)
                field_defs[key] = (Any, Field(default=default, description=desc))

        if not field_defs:
            return _ToolInput

        try:
            return create_model(
                '_DynToolInput',
                __config__=ConfigDict(extra='ignore'),
                **field_defs,
            )
        except Exception:
            return _ToolInput

    class HostTool(BaseTool):  # type: ignore[misc]
        """LangChain BaseTool that delegates execution to AgentBase.call_tool."""

        name: str
        description: str
        args_schema: type[BaseModel] = _ToolInput

        def _run(self, **framework_args: Any) -> str:  # noqa: ANN401
            tool_name = safe_str(getattr(self, 'name', ''))

            try:
                out = agent_base.call_tool(context, tool_name, framework_args)
            except Exception as e:
                out = {'error': str(e), 'type': type(e).__name__}

            try:
                return json.dumps(out, default=str) if isinstance(out, (dict, list)) else safe_str(out)
            except Exception:
                return safe_str(out)

        async def _arun(self, **framework_args: Any) -> str:  # noqa: ANN401
            # Async hook for LangGraph's async ToolNode (asyncio.gather fan-out).
            # Bridges the blocking engine RPC off the event loop via to_thread so
            # multiple concurrent tool calls don't serialize on the orchestrator's
            # loop.  Sync _run remains the single source of truth.
            return await asyncio.to_thread(self._run, **framework_args)

    tools: List[Any] = []
    for td in tool_descriptors:
        if not hasattr(td, 'get'):
            continue
        name = td.get('name')
        if not isinstance(name, str) or not name.strip():
            continue
        desc = td.get('description') if isinstance(td.get('description'), str) else f'Invoke host tool: {name}'
        input_schema = td.get('inputSchema')
        schema_cls = _make_args_schema(input_schema if isinstance(input_schema, dict) else None)
        tool = HostTool(name=name, description=desc, args_schema=schema_cls)
        try:
            setattr(tool, '_rr_input_schema', input_schema)
        except Exception:
            # The protocol prompt shows the original schema from _rr_input_schema (normalize_bound_tools). Without it
            # the model would see only the generated one, which types every field Any, so paste the original instead.
            tool = HostTool(name=name, description=_with_schema_text(desc, input_schema), args_schema=schema_cls)
        tools.append(tool)
    return tools


# ────────────────────────────────────────────────────────────────────────────────
# DEEPAGENT DRIVER
# ────────────────────────────────────────────────────────────────────────────────


def _run_on_own_pool(process: Any, coro: Any) -> Any:
    """Run an agent's coroutine to completion on the calling thread, with a metered thread pool of its own.

    The run's LLM and tool calls each hold a worker thread (``asyncio.to_thread``)
    until they return, and a tool may be another agent whose run needs workers
    too. On the node engine's one shared pool, enough parent calls waiting on
    nested runs hold every worker, and the nested runs never start. A pool of
    the run's own, as ``asyncio.run``'s executor was, keeps a nested run off the
    workers its parent holds; ``new_executor`` still charges each item to the
    request that submitted it, and ``asyncio.run`` shuts the pool down when the
    run ends.

    Args:
        process: The node global's ``self.process``.
        coro: The agent's coroutine.

    Returns:
        What the coroutine returns.
    """

    async def main() -> Any:
        asyncio.get_running_loop().set_default_executor(process.new_executor())
        return await coro

    return process.run_async(main())


class DeepAgentDriver(AgentBase):
    """
    Framework driver that executes single-agent pipelines via the ``deepagents`` library.

    Built on LangChain/LangGraph, the driver layers strategic planning, persistent state,
    and long-context management on top of the standard LangChain agent loop.  It follows
    the RocketRide ``AgentBase`` contract for tool discovery, host-LLM routing, and SSE
    progress events.
    """

    FRAMEWORK = 'deepagent'

    def __init__(self, iGlobal: Any, *, process: Any) -> None:
        """Initialise the DeepAgents driver.

        ``description``, ``system_prompt`` and ``instructions`` are per-call
        parameters: the driver reads them from the invoking (or described)
        instance's settings, never from the control's config.

        Args:
            iGlobal: The node global.
            process: The node global's ``self.process``, which runs each call's event loop.
        """
        super().__init__(iGlobal)
        self._process = process

    @staticmethod
    def system_prompt_of(invoker: Any) -> str:
        """Return the ``system_prompt`` of an instance's call, or ''."""
        return (invoker.settings.get('system_prompt') or '').strip()

    def _run(self, *, context: AgentContext, question: Question) -> AgentRunResult:
        """Execute the agent using ``deepagents.create_deep_agent``."""

        # Bound SSE forwarder -- captures context so the LangChain callback handler
        # always routes events to the correct invoker, even if the framework
        # invokes the callback from a worker thread.
        def _send_sse(type: str, /, **data: Any) -> None:
            self.sendSSE(context, type, **data)

        from deepagents import create_deep_agent
        from langchain_core.callbacks import BaseCallbackHandler
        from langchain_core.messages import AIMessage, HumanMessage

        class _SSECallbackHandler(BaseCallbackHandler):
            """LangChain callback handler that forwards agent lifecycle events as SSE messages."""

            def __init__(self, send_sse: Callable[..., Any]) -> None:
                super().__init__()
                self._send_sse = send_sse

            def on_tool_start(self, serialized: Any, input_str: Any, **kwargs: Any) -> None:
                tool_name = (serialized or {}).get('name', '') or 'tool'
                input_len = len(safe_str(input_str))
                self._send_sse('thinking', message=f'Calling {tool_name}...', tool=tool_name, input_length=input_len)

            def on_tool_end(self, output: Any, **kwargs: Any) -> None:
                self._send_sse('thinking', message='Tool complete')

            def on_tool_error(self, error: Any, **kwargs: Any) -> None:
                self._send_sse('thinking', message='Tool error', error_type=type(error).__name__)

            def on_agent_action(self, action: Any, **kwargs: Any) -> None:
                self._send_sse('thinking', message='Agent thinking...')

            def on_agent_finish(self, finish: Any, **kwargs: Any) -> None:
                self._send_sse('thinking', message='Agent done')

            def on_llm_start(self, serialized: Any, prompts: Any, **kwargs: Any) -> None:
                self._send_sse('thinking', message='LLM call started')

            def on_chat_model_start(self, serialized: Any, messages: Any, **kwargs: Any) -> None:
                self._send_sse('thinking', message='LLM call started')

            def on_llm_end(self, response: Any, **kwargs: Any) -> None:
                self._send_sse('thinking', message='LLM call completed')

            def on_llm_error(self, error: Any, **kwargs: Any) -> None:
                self._send_sse('thinking', message='LLM error', error_type=type(error).__name__)

        tool_descriptors = context.tools.list
        _send_sse('thinking', message=f'Discovered {len(tool_descriptors)} host tool(s)')

        llm = _build_deepagent_llm(self, context)
        tools_for_agent = _build_deepagent_tools(self, context, tool_descriptors)

        system_prompt = _compose_system_prompt(
            base=self.system_prompt_of(context.invoker),
            instructions=self.instructions_of(context.invoker),
            fallback='You are an agent node in a tool-invocation hierarchy.\nUse the provided tools when needed.',
        )

        # Fan out deepagent.describe to any connected DeepAgent Subagent nodes.
        # Empty list → behaves as a standalone single-agent run.
        subagents_list = self._collect_subagents(context)
        if subagents_list:
            _send_sse('thinking', message=f'Collected {len(subagents_list)} sub-agent(s)')

        _send_sse('thinking', message='Starting Deep Agent...')
        stage = 'create_deep_agent'
        try:
            agent = create_deep_agent(
                model=llm,
                tools=tools_for_agent,
                system_prompt=system_prompt,
                subagents=subagents_list if subagents_list else None,
            )
            stage = 'invoke'
            # Drive LangGraph via its async executor so multiple `task` tool_calls
            # in one orchestrator turn fan out concurrently (asyncio.gather inside
            # the async ToolNode).  HostTool._arun and
            # RocketRideToolCallingChatModel._agenerate bridge the blocking engine
            # RPCs off the event loop via asyncio.to_thread.
            #
            # run_async (asyncio.run) is safe here because the caller chain is sync:
            # AgentBase.run_agent -> IInstance.writeQuestions (plain def, called
            # from the engine's C++ side).  If a future change makes any caller
            # async, this needs to switch to `await agent.ainvoke(...)` and _run
            # itself must become async.  The run gets a pool of its own: this
            # agent may itself be another agent's tool (_run_on_own_pool).
            state = _run_on_own_pool(
                self._process,
                agent.ainvoke(
                    {'messages': [HumanMessage(content=safe_str(question.getPrompt() or ''))]},
                    config={'callbacks': [_SSECallbackHandler(_send_sse)]},
                ),
            )
        except ExplainedError:
            # Our own sentence for the caller (a turn that never parsed): it reaches the answer as written
            raise
        except Exception as e:
            raise RuntimeError(f'Deep agent {stage} failed: {type(e).__name__}: {safe_str(e)}') from e

        final_text = ''
        try:
            msgs = state.get('messages') if isinstance(state, dict) else None
            if isinstance(msgs, list) and msgs:
                last = msgs[-1]
                if isinstance(last, AIMessage):
                    final_text = safe_str(getattr(last, 'content', ''))
                else:
                    final_text = safe_str(getattr(last, 'content', last))
            else:
                final_text = safe_str(state)
        except Exception:
            final_text = safe_str(state)

        return safe_str(final_text), state

    def _collect_subagents(self, context: AgentContext) -> List[Any]:
        """Fan out ``describe`` to all connected DeepAgent Subagent nodes.

        Discovers sub-agents via ``getControllerNodeIds('deepagent')``, invokes
        each one individually with a fresh ``IInvokeDeepagent.Describe`` so
        every responder appends its descriptor (``_describe_subagents``), and builds a ``SubAgent`` dict
        for each descriptor — wiring per-subagent LLM/tools to the sub-agent's
        own engine channels via ``AgentHostServices(d.invoke)``.

        Mirrors the discovery pattern in ``agent_crewai/crewai_manager/manager.py``.

        Args:
            context: The orchestrator's ``AgentContext``; run metadata is
                inherited by each sub-context so SSE events route back to the
                same logical run.

        Returns:
            A (possibly empty) list of ``deepagents.middleware.subagents.SubAgent`` dicts.

        Raises:
            RuntimeError: A sub-agent wired to the ``deepagent`` channel did not
                describe itself, or its description could not be built into a
                delegate. The message names the sub-agent's node id. ``run_agent``
                ends the run failed, as it does for any ``_run`` failure.
        """
        from ai.common.agent._internal.host import AgentHostServices

        described = self._describe_subagents(context)
        if not described:
            return []

        from deepagents.middleware.subagents import SubAgent as _SubAgent

        subagents: List[Any] = []
        for node_id, descriptors in described:
            for d in descriptors:
                try:
                    sub_host = AgentHostServices(d.invoke)
                    sub_context = AgentContext(
                        invoker=d.invoke,
                        llm=sub_host.llm,
                        tools=sub_host.tools,
                        memory=sub_host.memory,
                        run_id=context.run_id,
                        pipe_id=context.pipe_id,
                        framework=context.framework,
                        started_at=context.started_at,
                        # Share the parent's tool tally so a host tool a sub-agent
                        # invokes counts toward the parent run's require_tool_call guard.
                        invoked_tools=context.invoked_tools,
                        # And its produced files, so a file a sub-agent's tool made can
                        # be listed in the parent's answer; and the question's own media
                        media=context.media,
                        question_media=context.question_media,
                    )

                    sub_llm = _build_deepagent_llm(self, sub_context)
                    sub_tools = _build_deepagent_tools(self, sub_context, sub_context.tools.list)

                    subagents.append(
                        _SubAgent(
                            name=d.name,
                            description=d.description or d.name,
                            system_prompt=_compose_system_prompt(
                                base=d.system_prompt,
                                instructions=d.instructions,
                                fallback='You are a helpful sub-agent. Use your tools to complete the assigned task.',
                            ),
                            tools=sub_tools,
                            model=sub_llm,
                        )
                    )
                except Exception as e:
                    # A description whose channels cannot be wired (no LLM on the sub-agent, say) fails the run too
                    raise RuntimeError(
                        f'Deep agent sub-agent {node_id} failed to load: {type(e).__name__}: {safe_str(e)}'
                    ) from e

        return subagents

    def answer_tools(self, context: AgentContext) -> Iterator[Any]:
        """The orchestrator's own tools, then each sub-agent's: a file a sub-agent's tool made is the run's.

        Every sub-agent's context shares the run's files (``context.media``), so
        with a media tool on a sub-agent alone the orchestrator's answer is still
        the list of items, its files kept. The sub-agents are described only when
        the orchestrator's own tools have no media tool.
        """
        from ai.common.agent._internal.host import AgentHostServices

        yield from super().answer_tools(context)
        for _node_id, descriptors in self._describe_subagents(context):
            for d in descriptors:
                yield AgentHostServices.Tools(d.invoke)

    def _describe_subagents(self, context: AgentContext) -> List[Tuple[str, List[Any]]]:
        """Fan out ``describe`` to every node on the ``deepagent`` channel, one node at a time.

        Args:
            context: The orchestrator's ``AgentContext``.

        Returns:
            Each sub-agent node's id with the descriptors it answered, in channel
            order; empty when the channel reaches no node.

        Raises:
            RuntimeError: A sub-agent wired to the channel did not describe itself.
                The message names its node id.
        """
        from rocketlib.types import IInvokeDeepagent

        pSelf = context.invoker
        try:
            deepagent_node_ids = pSelf.instance.getControllerNodeIds('deepagent')
        except Exception:
            return []

        described: List[Tuple[str, List[Any]]] = []
        for node_id in deepagent_node_ids or []:
            # Ask this one sub-agent to describe itself; a raise is kept to explain a missing description
            req = IInvokeDeepagent.Describe()
            failure = ''
            try:
                pSelf.instance.invoke(req, component_id=node_id)
            except Exception as e:
                failure = f'{type(e).__name__}: {safe_str(e)}'

            # A sub-agent wired to this agent that gave no description fails the run: an orchestrator
            # without it would answer as though it had every delegate it was given
            descriptors = [d for d in req.agents if d is not None]
            if not descriptors:
                raise RuntimeError(
                    f'Deep agent sub-agent {node_id} failed to load: {failure or "it returned no description"}'
                )
            described.append((node_id, descriptors))
        return described


def _prompt_tools(bound_tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """One entry per tool with one schema: the original input schema when the tool carries it, else the generated one."""
    out = []
    for t in bound_tools:
        schema = t.get('input_schema') if isinstance(t.get('input_schema'), dict) else t.get('args_schema')
        out.append({'name': t.get('name', ''), 'description': t.get('description', ''), 'args_schema': schema})
    return out


def _tool_call_protocol_prompt(bound_tools: List[Dict[str, Any]]) -> str:
    """
    Build the system-prompt preamble that instructs the LLM to output a JSON envelope.

    The returned string is prepended to the message transcript before every LLM call so
    that models without native tool-calling support can still drive agentic behaviour via
    the JSON envelope schema below.

    Supports three response shapes:
      - Single tool call: ``{"type":"tool_call","name":"...","args":{...}}``
      - Parallel tool calls: ``{"type":"tool_calls","calls":[{"name":"...","args":{...}}, ...]}``
      - Final answer: ``FINAL>>>`` followed by the answer as plain text.

    The parallel form lets the orchestrator fan out independent steps in one turn — the
    async LangGraph runtime dispatches them concurrently via ``asyncio.gather``.

    JSON FOR CALLS, PLAIN TEXT FOR ANSWERS. A tool call is structured — names and
    arguments, where JSON earns its keep. An answer is prose, and the JSON form asked
    the model to escape a whole markdown table into a string value. It only had to miss
    one inner quote for the envelope to stop parsing, and the person then read the
    envelope instead of the answer. ``{"type":"final",...}`` is still accepted by the
    parser for anything that emits it; it is no longer what we ask for.
    """
    tools_json = json.dumps(_prompt_tools(bound_tools), ensure_ascii=False)
    return '\n'.join(
        [
            'system: To CALL A TOOL, respond with exactly one JSON object and nothing else.',
            'system: Allowed schemas:',
            'system: Single tool call:',
            'system: {"type":"tool_call","name":"server.tool","args":{...}}',
            'system: Parallel tool calls (use when steps are independent — runs concurrently):',
            'system: {"type":"tool_calls","calls":[{"name":"server.tool","args":{...}}, {"name":"server.tool2","args":{...}}]}',
            'system: Prefer "tool_calls" with multiple entries when steps are independent — this dispatches them in parallel and is much faster than issuing them one at a time across turns.',
            'system: Never wrap JSON in markdown. Never include extra keys unless required.',
            f'system: To ANSWER THE PERSON, do NOT use JSON. Write {FINAL_SENTINEL} and then your answer.',
            f'system: Everything after {FINAL_SENTINEL} is delivered exactly as written, so use ordinary '
            'markdown — tables, links, quotes — and escape nothing.',
            f'system: Final answer: {FINAL_SENTINEL}Here is what I found: ...',
            f'system: Available tools (name + description + args schema): {tools_json}',
        ]
    ).strip()


def _parse_tool_call_envelope(raw: Any) -> Any:
    """Adapt the shared protocol, including parallel calls, to DeepAgent's message type."""
    from langchain_core.messages import AIMessage

    reply = parse_reply(raw, allow_parallel=True)
    return AIMessage(content=reply.content, tool_calls=reply.tool_calls) if reply is not None else None


def _compose_system_prompt(*, base: Optional[str], instructions: Optional[List[str]], fallback: str) -> str:
    """Combine a base system prompt with trailing instruction lines.

    * Start with *base* (stripped); fall back to *fallback* when *base* is empty.
    * Append each non-empty instruction on its own line.
    """
    prompt = (base or '').strip() or fallback
    for inst in instructions or []:
        inst = inst.strip()
        if inst:
            prompt = f'{prompt}\n{inst}'
    return prompt
