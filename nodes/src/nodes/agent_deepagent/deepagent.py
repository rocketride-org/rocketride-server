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
import re
import uuid
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from rocketlib import ToolDescriptor

from ai.common.agent import AgentBase, AgentContext
from ai.common.agent.types import AgentRunResult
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

            raw = ''
            for attempt in range(3):
                raw = safe_str(
                    agent_base.call_llm(
                        context,
                        prompt,
                        role='You are a helpful assistant.',
                        stop_words=stop,
                    )
                ).strip()
                msg = _parse_tool_call_envelope(raw)
                if msg is not None:
                    return ChatResult(generations=[ChatGeneration(message=msg)])
                # Prose that skipped the sentinel is already the answer; asking again only repeats it.
                if _is_unmarked_prose(raw):
                    return ChatResult(generations=[ChatGeneration(message=AIMessage(content=raw))])
                if attempt < 2:
                    # Say WHAT was wrong. The model cannot see the character that
                    # broke its output, so a bare "invalid" buys three identical
                    # answers at full token cost and no chance of a different one.
                    prompt = prompt + '\n\nsystem: ' + _parse_failure_hint(raw)

            # Out of attempts. Anything readable beats handing over the protocol.
            salvaged = _salvage_final_content(raw)
            if salvaged and salvaged.strip():
                return ChatResult(generations=[ChatGeneration(message=AIMessage(content=salvaged))])
            # A broken TOOL CALL is not readable — it is work that never ran, and
            # delivering it as the answer would end the turn claiming otherwise.
            # Fail the run instead. Prose that merely skipped the sentinel was
            # returned above, so what is left is a call that never parsed (after a
            # preamble or not), an empty reply or a bare sentinel. The caller reads
            # this sentence, so it quotes nothing of the reply (the hint above does)
            raise ExplainedError(
                'No valid tool call or final answer after 3 attempts. '
                'The last reply was empty, or a tool call or answer that did not parse.'
            )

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
    # They go in the system prompt, which stays when the library summarizes a long conversation
    INSTRUCTIONS_ON_QUESTION = False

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


# ────────────────────────────────────────────────────────────────────────────────
# DRIVER-PRIVATE HELPERS (shared with the LangChain driver pattern)
# ────────────────────────────────────────────────────────────────────────────────

#: How a final answer is announced, in place of a JSON envelope.
#:
#: A tool call is structured data and JSON is the right shape for it. A final
#: answer is PROSE — tables, links, quoted names — and asking a model to escape
#: arbitrary markdown into a JSON string value is asking it to get every inner
#: double quote right for the length of a whole answer. One miss invalidates the
#: envelope, and what the person then reads is the envelope itself.
#:
#: The sentinel removes the requirement rather than restating it: after this
#: marker every remaining byte is the answer, verbatim, and there is nothing
#: left to escape. The JSON form is still PARSED (models trained on the old
#: prompt still emit it, and stored transcripts contain it) — it is simply no
#: longer what we ask for.
FINAL_SENTINEL = 'FINAL>>>'

#: The opening of a `final` envelope, up to the first byte of its content. Used
#: to salvage an answer out of a JSON envelope that does not parse.
_FINAL_ENVELOPE_OPEN = re.compile(r'^\s*\{\s*"type"\s*:\s*"final"\s*,\s*"content"\s*:\s*"', re.S)


def _unescape_json_string_body(body: str) -> str:
    """
    Undo JSON string escaping, tolerating the escapes that broke the envelope.

    ``json.loads`` is all-or-nothing: one unescaped quote and the whole answer is
    lost. This walks the body instead, translating the escapes it recognises and
    passing anything else through as itself — which is the right answer for the
    stray quote that brought us here.

    Args:
        body: The raw bytes between a JSON string's opening and closing quotes.

    Returns:
        The unescaped text.
    """
    simple = {'n': '\n', 't': '\t', 'r': '\r', 'b': '\b', 'f': '\f', '"': '"', '\\': '\\', '/': '/'}
    out: List[str] = []
    i, n = 0, len(body)
    while i < n:
        ch = body[i]
        if ch != '\\' or i + 1 >= n:
            out.append(ch)
            i += 1
            continue
        nxt = body[i + 1]
        if nxt in simple:
            out.append(simple[nxt])
            i += 2
        elif nxt == 'u' and i + 6 <= n:
            try:
                code = int(body[i + 2 : i + 6], 16)
            except ValueError:
                out.append(ch)
                i += 1
                continue
            # A SURROGATE PAIR IS ONE CHARACTER, spelled as two escapes. JSON has
            # no other way to write an astral character, so every emoji arrives
            # as `😀`. Decoded apart they are two lone surrogates,
            # which are not characters at all: `str.encode` refuses them, so the
            # salvaged answer would raise on its way out instead of reading as
            # the emoji somebody typed.
            low_start = i + 6
            if 0xD800 <= code <= 0xDBFF and body[low_start : low_start + 2] == '\\u' and low_start + 6 <= n:
                try:
                    low = int(body[low_start + 2 : low_start + 6], 16)
                except ValueError:
                    low = -1
                if 0xDC00 <= low <= 0xDFFF:
                    out.append(chr(0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)))
                    i = low_start + 6
                    continue
            out.append(chr(code))
            i += 6
        else:
            # Not an escape we know. A lone backslash is far likelier to be part
            # of the prose than a mistake worth deleting.
            out.append(ch)
            i += 1
    return ''.join(out)


def _salvage_final_content(raw: str) -> Optional[str]:
    """
    The answer out of a `final` envelope that does not parse as JSON.

    A GARBLED ANSWER BEATS A JSON DUMP. When the envelope is unmistakably a final
    answer — it opens with the literal `{"type":"final","content":"` — then the
    remainder is the answer the person was meant to read, and the only thing
    standing between them and it is an escape the model got wrong somewhere in
    the middle. Recovering it imperfectly is strictly better than printing the
    protocol at them.

    Deliberately narrow: only an explicit `"type":"final"` is salvaged. A
    malformed TOOL call must never be rescued into an answer — that would turn
    work the crew intended to do into a sentence claiming it was done.

    Args:
        raw: The model's unparsed output.

    Returns:
        The recovered content, or None when this is not a final envelope.
    """
    if not isinstance(raw, str):
        return None
    opening = _FINAL_ENVELOPE_OPEN.match(raw)
    if not opening:
        return None

    body = raw[opening.end() :].rstrip()
    # Cut at the envelope's own closing `"}`. Searched from the right because the
    # content may legitimately contain that pair inside a code fence.
    closed = body.rfind('"}')
    if closed >= 0:
        body = body[:closed]
    elif body.endswith('"'):
        body = body[:-1]
    return _unescape_json_string_body(body)


#: The opening of a JSON envelope, optionally inside a markdown fence.
_ENVELOPE_OPEN = re.compile(r'^\s*(?:```[A-Za-z]*\s*)?\{')

#: A `"type"` the model was reaching for, in an envelope too broken to parse.
#: Matched textually on purpose — if it parsed, nothing here would run.
#: The `"args"` object counts too: a call can lose its `"type"`.
_ATTEMPTED_TYPE = re.compile(r"""["']type["']\s*:\s*["'](tool_calls?|final)["']|["']args["']\s*:\s*\{""")

#: A brace that opens a JSON object, and not one in prose such as `{customer}`.
_JSON_OPEN = re.compile(r"""\{\s*["']""")


def _after_sentinel(rest: str) -> str:
    """
    The answer, with only the sentinel's separator removed.

    Args:
        rest: Everything after the ``FINAL>>>`` marker.

    Returns:
        The answer as the model wrote it, minus one separator — a single newline
        (the model started the answer on the next line) or a single same-line
        space. Any further whitespace is the answer's own: leading spaces open a
        code block, and a blank first line is a deliberate gap.
    """
    if rest.startswith('\r\n'):
        return rest[2:]
    if rest[:1] in ('\n', ' ', '\t'):
        return rest[1:]
    return rest


def _looks_like_envelope(raw: str) -> bool:
    """
    Whether an unparsed output was an attempt at the JSON protocol.

    Separates the two things a retry loop can run out on: a protocol object
    that never parsed (a broken tool call — must not reach the person), and
    prose from a model that ignored the sentinel (still an answer).

    Args:
        raw: The model's unparsed output.

    Returns:
        True when the output opens like a JSON object.
    """
    return isinstance(raw, str) and bool(_ENVELOPE_OPEN.match(raw))


def _is_unmarked_prose(raw: str) -> bool:
    """Whether an unparsed output is a plain answer: text with no envelope, no protocol type and no sentinel."""
    text = raw.strip() if isinstance(raw, str) else ''
    return (
        bool(text)
        and not _looks_like_envelope(text)
        and not _ATTEMPTED_TYPE.search(text)
        and not re.search(rf'(?m)^[ \t]*{re.escape(FINAL_SENTINEL)}', text)
    )


def _parse_failure_hint(raw: str) -> str:
    """
    What to tell the model about the output it just failed to produce.

    "Your last output was invalid" is true and useless: the model cannot see
    which character broke it, so it rewrites the same answer and makes the same
    mistake — three times, at full token cost, before anyone gives up. Naming the
    position and quoting the text around it is the difference between a retry
    that can work and one that cannot.

    WHAT TO DO NEXT DEPENDS ON WHAT WAS ATTEMPTED. A broken ANSWER should come
    back as `FINAL>>>` plus prose, where nothing can break again. A broken TOOL
    CALL must come back as a repaired tool call: telling the model to answer in
    prose instead would trade work the crew intended to do — a record written, a
    booking made — for a sentence about it, which is the failure this protocol
    exists to avoid.

    Args:
        raw: The output that failed to parse.

    Returns:
        A one-line diagnostic to append to the next prompt.
    """
    text = (raw or '').strip()
    if not text:
        return 'Your last output was empty.'
    attempted = _ATTEMPTED_TYPE.search(text)
    wanted_a_tool_call = bool(attempted) and attempted.group(1) != 'final'
    remedy = (
        'Send the SAME tool call again as one valid JSON object — repair the JSON, do not answer in prose.'
        if wanted_a_tool_call
        else f'Do not retype it as JSON — send the answer as {FINAL_SENTINEL} followed by plain text.'
    )
    try:
        json.loads(text)
    except json.JSONDecodeError as err:
        pos = max(0, err.pos)
        excerpt = text[max(0, pos - 60) : pos + 20].replace('\n', ' ')
        return (
            f'Your last output was not valid JSON: {err.msg}, at character {pos}. '
            f'It broke here: ...{excerpt}... '
            f'{remedy}'
        )
    except Exception:  # noqa: BLE001 — any parse failure gets the same advice
        return 'Your last output could not be parsed.'
    return 'Your last output parsed, but was not one of the allowed shapes.'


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


def _parse_tool_call_envelope(raw: str) -> Any:
    """Parse a raw LLM response string as a JSON tool-call or final-answer envelope.

    Uses ``_extract_first_json_object`` so the envelope still parses when the
    LLM emits trailing prose, markdown fences, or a second JSON object right
    after the first one closes (a common failure mode — duplicate call or
    hallucinated ``final`` stacked onto a ``tool_call``).

    Three ways in, in the order they are trusted: the ``FINAL>>>`` sentinel, which
    cannot be malformed because there is nothing in it to escape; a JSON envelope;
    and last, an unparseable JSON envelope that still says plainly it is a final
    answer, whose content is recovered rather than printed at the person.

    The sentinel is matched at the START OF A LINE only. Protocol text travels
    — a delegation carrying instructions, a note quoting the format, a
    transcript replayed into a prompt — and an unanchored match would read a
    tool call that merely mentions ``FINAL>>>`` as a final answer, dropping the
    call.
    """
    try:
        from langchain_core.messages import AIMessage
    except Exception:
        return None

    # The sentinel, before any JSON is attempted: everything after it is the
    # answer, including a `{` that would otherwise look like an envelope.
    #
    # ANCHORED TO A LINE, because an unanchored match lets the literal text
    # inside a tool call swallow the call. A note whose body says "reply with
    # FINAL>>> when the booking is confirmed" is a well-formed
    # `{"type":"tool_call"}` envelope, and finding the sentinel anywhere in it
    # turns the work the crew meant to do into a fragment of JSON printed at the
    # person. The prompt asks for the sentinel at the start of what the model
    # writes; one buried mid-line in a single-line envelope is quoted text.
    if isinstance(raw, str):
        marker = re.search(rf'(?m)^[ 	]*{re.escape(FINAL_SENTINEL)}', raw)
        if marker:
            # A tool call written before the sentinel wins, preamble or not: the answer after it is a guess the tool never backed.
            # Each object is read whole, so preamble braces ("{customer}", "{}") are passed over and a call's args never become a call.
            prefix = raw[: marker.start()]
            decoder = json.JSONDecoder()
            end = 0
            names_a_call = any(m.group(1) != 'final' for m in _ATTEMPTED_TYPE.finditer(prefix))
            for brace in re.finditer(r'\{', prefix):
                if brace.start() < end:
                    continue
                try:
                    obj, end = decoder.raw_decode(prefix, brace.start())
                except RecursionError:
                    # Nested too deep to read: a call in it is asked for again, else the answer stands
                    if names_a_call:
                        return None
                    break
                except ValueError:
                    if names_a_call and _JSON_OPEN.match(prefix, brace.start()):
                        return None  # a broken call, in any key order: asked for again, and nothing inside it runs
                    continue
                if isinstance(obj, dict) and obj.get('type') in ('tool_call', 'tool_calls'):
                    before = prefix[: brace.start()].rpartition('\n')[2]
                    if re.search(r'[^\W\d_]', before) and re.match(r'[\s`,;]*\w', prefix[end:].partition('\n')[0]):
                        continue  # quoted inside a sentence: the reply tells about a call, it does not make one
                    return _parse_tool_call_envelope(prefix[brace.start() : end])
            # DELIVERED AS WRITTEN, which the prompt promises and the README
            # repeats — so only the SEPARATOR comes off, never the answer's own
            # whitespace. One newline, or one space on the same line, is what
            # divides the marker from what follows; `strip()` here also ate the
            # four spaces that make `FINAL>>>\n    code` a markdown code block,
            # turning an answer about code into a paragraph.
            answer = safe_str(_after_sentinel(raw[marker.end() :]))
            # A sentinel with nothing after it is not an answer. Returning it
            # would hand `_generate` an empty success and end the turn silently;
            # None sends the model back through the retry loop instead.
            if answer.strip():
                return AIMessage(content=answer)

    obj = _extract_first_json_object(raw)
    if not isinstance(obj, dict):
        # Nothing parsed. If it was visibly a final answer, the content is still
        # in there and worth rescuing — see `_salvage_final_content`.
        salvaged = _salvage_final_content(raw)
        return AIMessage(content=salvaged) if salvaged else None

    msg_type = obj.get('type')
    if msg_type == 'final':
        content = obj.get('content', '')
        # A blank answer is not an answer: None sends it back through the retry loop, like a bare sentinel
        if content is None or (isinstance(content, str) and not content.strip()):
            return None
        # Content written as JSON (the list of items the base asks for) goes back as JSON
        # text, not as a Python repr, so the base reads it as the model wrote it
        if isinstance(content, (dict, list)):
            return AIMessage(content=json.dumps(content, ensure_ascii=False))
        return AIMessage(content=safe_str(content))

    if msg_type == 'tool_call':
        name = safe_str(obj.get('name', '')).strip()
        if not name:
            return None
        args = obj.get('args') or {}
        if not isinstance(args, dict):
            args = {'input': args}

        tool_call = {'id': f'call_{uuid.uuid4().hex[:12]}', 'type': 'tool_call', 'name': name, 'args': args}
        return AIMessage(content='', tool_calls=[tool_call])

    if msg_type == 'tool_calls':
        # Plural form — one assistant message with multiple tool_calls.  LangGraph's
        # async ToolNode dispatches the list concurrently via asyncio.gather, so this
        # is the on-the-wire shape that unlocks subagent fan-out.
        raw_calls = obj.get('calls')
        if not isinstance(raw_calls, list) or not raw_calls:
            return None

        tool_calls: List[Dict[str, Any]] = []
        for entry in raw_calls:
            if not isinstance(entry, dict):
                continue
            name = safe_str(entry.get('name', '')).strip()
            if not name:
                continue
            args = entry.get('args') or {}
            if not isinstance(args, dict):
                args = {'input': args}
            tool_calls.append(
                {
                    'id': f'call_{uuid.uuid4().hex[:12]}',
                    'type': 'tool_call',
                    'name': name,
                    'args': args,
                }
            )

        if not tool_calls:
            return None
        return AIMessage(content='', tool_calls=tool_calls)

    return None


def _extract_first_json_object(raw: str) -> Any:
    """Extract the first balanced JSON object from a raw LLM response.

    Handles the common failure modes we've seen from host LLMs producing the
    tool-call envelope — extra prose, markdown fences, or a second JSON object
    appended after the first one closes (e.g. a duplicate tool call or a
    hallucinated final answer). Returns just the first object so the parser
    can build a valid ``AIMessage`` instead of failing the whole envelope.
    """
    if not isinstance(raw, str) or not raw:
        return None

    s = raw.strip()
    if s.startswith('```'):
        s = s.split('\n', 1)[1] if '\n' in s else s[3:]
        if '```' in s:
            s = s.rsplit('```', 1)[0]
        s = s.strip()

    # Fast path: valid JSON as-is
    try:
        return json.loads(s)
    except Exception:
        pass

    # Walk from the first '{' to its matching '}', honouring string escapes
    start = s.find('{')
    if start < 0:
        return None

    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(s)):
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == '\\':
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                candidate = s[start : i + 1]
                try:
                    return json.loads(candidate)
                except Exception:
                    return None
    return None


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
