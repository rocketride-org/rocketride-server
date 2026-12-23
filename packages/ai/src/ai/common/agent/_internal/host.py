"""
Framework-facing host services for agent framework drivers.

Wraps the engine control-plane invoke seam into a small interface:
  - host.llm.invoke(...)
  - host.tools.query/validate/invoke(...)
  - host.memory.put/get/list/clear(...)

Also defines `AgentContext` — the per-call run scaffolding object that
threads through `_run`, `call_llm`, `call_tool`, and `sendSSE`.  See the
plan in plans/elegant-cooking-finch.md for the architectural rationale.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from rocketlib import Ec, ToolDescriptor
from rocketlib.types import IInvokeOp, IInvokeTool, IInvokeMemory


_logger = logging.getLogger(__name__)

# Text a provider error carries when the provider itself is the problem (it is down, busy or
# unreachable) and a different provider could still answer. An HTTP status counts only next to
# a word that says it is a status, so "500 tokens" in a message is not read as a 500.
_FAILOVER_STATUS_TEXT = re.compile(r'(?:status(?:[_ ]code)?|http|error code|code)\W{0,3}(429|5\d\d)(?!\d)')
_FAILOVER_PHRASES = (
    'rate limit',
    'rate_limit',
    'too many requests',
    'overloaded',
    'service unavailable',
    'bad gateway',
    'gateway timeout',
    'temporarily unavailable',
    'timed out',
    'timeout',
    'connection error',
    'connection reset',
    'connection refused',
    'connection aborted',
    'remote end closed',
)
_FAILOVER_TYPE_NAMES = ('timeout', 'connecterror', 'connectionerror', 'apiconnectionerror', 'remotedisconnected')


def is_failover_error(error: BaseException) -> bool:
    """Say whether a model call failed in a way another model could get around.

    True for an HTTP 429, a 5xx, a timeout or a connection failure. False for
    anything else, a bad key (401, 403) or a bad request (400, 404, 422) among them:
    a backup model would be refused the same way, so the error must reach the caller.
    An error that cannot be classified is not a failover error, which is stricter
    than the same-model retry (``ChatBase.is_retryable_error`` retries unknowns).

    The error and the errors it was raised from are checked, so a provider error that
    a node wrapped in a ``ValueError`` still counts.
    """
    seen = set()
    current: Optional[BaseException] = error
    while current is not None and id(current) not in seen and len(seen) < 6:
        seen.add(id(current))

        # A status the exception carries is decisive, whichever client library raised it
        status = getattr(current, 'status_code', None)
        if not isinstance(status, int):
            status = getattr(getattr(current, 'response', None), 'status_code', None)
        if isinstance(status, int) and not isinstance(status, bool):
            return status == 429 or status >= 500

        if isinstance(current, (TimeoutError, ConnectionError)):
            return True
        type_name = type(current).__name__.lower()
        if any(name in type_name for name in _FAILOVER_TYPE_NAMES):
            return True

        text = str(current).lower()
        if _FAILOVER_STATUS_TEXT.search(text) or any(phrase in text for phrase in _FAILOVER_PHRASES):
            return True

        current = current.__cause__ or current.__context__
    return False


def _continues_chain(error: BaseException) -> bool:
    """
    Whether a tool query's error is the chain's normal answer: the node's ``PreventDefault``.

    A tool node answers ``tool.query`` by adding its descriptors and raising
    ``PreventDefault``; a targeted invoke raises that back as the engine's
    error, a plain ``Exception`` whose integer ``code`` is the error code.

    Args:
        error: What the node's query raised.

    Returns:
        True for ``PreventDefault``; False for any other error (the node could
        not start, or its catalog could not be read).
    """
    return getattr(error, 'code', None) == int(Ec.PreventDefault)


class ToolNotFoundError(ValueError):
    """The agent asked for a tool that is not in the catalog, even after the
    owning tool node was re-queried.

    A ``ValueError`` subclass so existing ``except ValueError`` handling still
    applies, but distinguishable so drivers and guards can treat "this tool does
    not exist" differently from a tool that exists and failed (issue #1402).
    """


class AgentHostServices:
    class LLM:
        """LLM host interface backed by IInvokeLLM operations.

        One or more ``llm`` nodes can be connected. The first is the primary and the
        rest are backups, in the order the engine lists them. A call goes to the primary;
        if that fails in a way another model could get around (see ``is_failover_error``)
        the next one is tried, and so on. Any other error is raised at once, and when every
        model has failed the last error is raised. With one node nothing changes.
        """

        def __init__(self, invoker):
            """Create an LLM host service wrapper bound to an engine invoker."""
            nodes = invoker.instance.getControllerNodeIds('llm')

            # There needs to be at least 1 llm node
            if not nodes:
                raise ValueError('You must have at least 1 llm node connected to your agent')

            # Save them, primary first
            self._invoker = invoker
            self._nodes: List[str] = list(nodes)
            self._llm = self._nodes[0]

        @property
        def node_ids(self) -> List[str]:
            """The connected llm nodes, primary first."""
            return list(self._nodes)

        def invoke(self, param: IInvokeOp) -> Any:
            """
            Invoke the host LLM control-plane operation.

            Args:
                param: An IInvokeLLM operation (e.g. IInvokeLLM.Ask(question=q)).

            Returns:
                The engine-native response object.
            """
            return self.invoke_with_node(param)[0]

        def invoke_with_node(self, param: IInvokeOp) -> Tuple[Any, str]:
            """
            Like ``invoke``, and also say which node produced the answer.

            The node id is returned rather than kept on the object because the host is
            shared by every concurrent run on the instance.

            Returns:
                ``(response, node_id)`` of the model that answered.
            """
            last = len(self._nodes) - 1
            for position, node in enumerate(self._nodes):
                try:
                    return self._invoker.instance.invoke(param, component_id=node), node
                except Exception as error:
                    if position == last or not is_failover_error(error):
                        raise
                    # The type only: a provider's text can hold a URL, an org name or part of a key
                    _logger.warning(
                        'llm node %s failed (%s); trying backup node %s',
                        node,
                        type(error).__name__,
                        self._nodes[position + 1],
                    )
            raise AssertionError('unreachable')  # the loop returns or raises on every path

    class Tools:
        """Tool host interface backed by IInvokeTool operations."""

        # NOTE: Do NOT declare _tool_nodes/_tool_list as class attributes.
        # They are per-instance state, fully initialized in __init__.  A
        # class-level mutable default would be shared across every Tools
        # instance in the process and silently leak tool descriptors between
        # concurrent agent runs.

        def __init__(self, invoker):
            """Create a Tools host service wrapper bound to an engine invoker.

            Discovers all tools on every connected tool node once at
            construction.  Drivers read the prepared catalog as
            ``self.list`` (a flat ``List[ToolDescriptor]``).  A lookup for a
            tool the catalog does not know re-queries the owning node once
            (the node may have grown the tool since discovery — see
            ``_lookup``), so a stale catalog does not silently become a
            "not found" the model narrates around.
            """
            self._invoker = invoker
            self._tool_list: Dict[str, Any] = {}
            self._tool_nodes: List[str] = self._invoker.instance.getControllerNodeIds('tool')

            # For every tool node
            for tool_node in self._tool_nodes:
                self._tool_list.update(self._discover(tool_node))

            # Prepared flat descriptor list, ready for direct reference
            # via `context.tools.list` from any driver.
            self.list: List[ToolDescriptor] = [entry['tool'] for entry in self._tool_list.values()]

        def _discover(self, tool_node: str) -> Dict[str, Any]:
            """
            Query one tool node and return its catalog entries, namespaced by node id.

            Args:
                tool_node: The tool node's id.

            Returns:
                Its catalog entries, keyed by the namespaced tool name.

            Raises:
                RuntimeError: The node's query failed with anything but the
                    chain's ``PreventDefault`` (its start failed, such as an
                    MCP server that could not be reached): naming the node and
                    the reason, so the agent never runs without its tools as
                    if the node were not connected.
            """
            # Get this nodes tool list
            param = IInvokeTool.Query()
            try:
                self._invoker.instance.invoke(param, component_id=tool_node)
            except Exception as error:
                # Every node ends its query with PreventDefault, param.tools then holding its descriptors; any other
                # error is the node failing, which fails the discovery rather than dropping the node's tools
                if not _continues_chain(error):
                    raise RuntimeError(f"Tool node '{tool_node}' could not list its tools: {error}") from error

            # Add the tools, namespaced by node id so that two nodes
            # exposing the same tool name (e.g. two postgres instances)
            # never collide.
            entries: Dict[str, Any] = {}
            for tool in param.tools:
                # Get the actual tool name id
                tool_id = tool.get('name')

                # Create a unique identifier for it
                namespaced = f'{tool_node}.{tool_id}'

                # Build a descriptor for the tool, namespaced by node id
                descriptor = {**tool, 'name': namespaced}

                # And save it to the tool list
                entries[namespaced] = {
                    'node_id': tool_node,
                    'tool_id': tool_id,
                    'tool': descriptor,
                }
            return entries

        def _refresh_node(self, tool_node: str) -> None:
            """Re-discover one node and swap its entries into the catalog atomically."""
            fresh = self._discover(tool_node)
            merged = {name: entry for name, entry in self._tool_list.items() if entry['node_id'] != tool_node}
            merged.update(fresh)
            # Plain attribute assignment so a concurrent reader iterating the
            # previous dict/list never sees a half-updated catalog.
            self._tool_list = merged
            self.list = [entry['tool'] for entry in merged.values()]

        def _lookup(self, tool_name: str) -> Dict[str, Any]:
            """Resolve a namespaced tool name to its catalog entry.

            On a miss, the owning node (the ``<node_id>.`` prefix) is
            re-queried once; if the tool is still unknown, raise
            ``ToolNotFoundError`` rather than a bare ``ValueError``.
            """
            entry = self._tool_list.get(tool_name)
            if entry is not None:
                return entry
            # Node ids may themselves contain dots, so the owning node is the
            # longest known id the name is prefixed by — not the first segment.
            node_id = max(
                (node for node in self._tool_nodes if tool_name.startswith(f'{node}.')),
                key=len,
                default=None,
            )
            if node_id is not None:
                self._refresh_node(node_id)
                entry = self._tool_list.get(tool_name)
                if entry is not None:
                    return entry
            raise ToolNotFoundError(f'Tool {tool_name} not found in tool catalog (owning node re-queried)')

        def get(self, tool_name: str) -> Any:
            """
            Get the full tool catalog.

            Returns:
                A specification of the given tool
            """
            # Make sure this is a valid tool (re-queries the owning node on a miss)
            return self._lookup(tool_name)['tool']

        def query(self) -> Any:
            """
            Query the connected tool catalog (discovery).

            Each tool node appends its descriptors to ``param.tools``
            then raises PreventDefault so the chain continues.  After
            all nodes have run, cb_control throws because no node
            returned success — but param.tools is fully populated.

            Returns:
                The engine-native tool catalog response.
            """
            # Build up the array of tools
            tool_list: List[Any] = []
            for tool in self._tool_list.values():
                tool_list.append(tool['tool'])

            # And return the bare list of tool descriptors (not the full node response)
            return tool_list

        def validate(self, tool_name: str, input: Any) -> None:
            """
            Validate tool input without executing the tool.

            Args:
                tool_name: Tool name as published by discovery.
                input: Tool input payload.
            """
            # Make sure this is a valid tool (re-queries the owning node on a miss)
            entry = self._lookup(tool_name)

            # Build the invoke using the original (un-prefixed) name so the
            # provider's _owns_tool() match works.
            param = IInvokeTool.Validate(tool_name=entry['tool_id'], input=input)

            # Call the tool to validate - throws on error
            self._invoker.instance.invoke(param, component_id=entry['node_id'])

        def invoke(self, tool_name: str, args: Dict[str, Any]) -> Any:
            """
            Invoke a tool with a clean args dict.

            Args:
                tool_name: Tool name as published by discovery.
                args: Tool arguments as a dict — already in the shape the
                    underlying tool expects.  Framework-shape conversion
                    happens in the driver wrapper before this is called.

            Returns:
                The tool output (extracted from ``param.output``).
            """
            # Make sure this is a valid tool (re-queries the owning node on a miss)
            entry = self._lookup(tool_name)

            # Build the invoke using the original (un-prefixed) name so the
            # provider's _owns_tool() match works.
            param = IInvokeTool.Invoke(tool_name=entry['tool_id'], input=args)

            # Invoke it
            self._invoker.instance.invoke(param, component_id=entry['node_id'])

            # And return the output
            return getattr(param, 'output', None)

    class Memory:
        """Memory host interface backed by IInvokeMemory operations."""

        def __init__(self, invoker, node_id: str) -> None:
            """Create a Memory host service wrapper bound to an engine invoker."""
            self._invoker = invoker
            self._node_id = node_id

        def put(self, key: str, value: Any) -> Dict[str, Any]:
            param = IInvokeMemory.Put(input={'key': key, 'value': value})
            self._invoker.instance.invoke(param, component_id=self._node_id)
            return getattr(param, 'output', None) or {}

        def get(self, key: str) -> Dict[str, Any]:
            param = IInvokeMemory.Get(input={'key': key})
            self._invoker.instance.invoke(param, component_id=self._node_id)
            return getattr(param, 'output', None) or {}

        def list(self) -> Dict[str, Any]:
            param = IInvokeMemory.List(input={})
            self._invoker.instance.invoke(param, component_id=self._node_id)
            return getattr(param, 'output', None) or {}

        def clear(self, key: Optional[str] = None) -> Dict[str, Any]:
            param = IInvokeMemory.Clear(input={'key': key} if key else {})
            self._invoker.instance.invoke(param, component_id=self._node_id)
            return getattr(param, 'output', None) or {}

    def __init__(self, invoker):
        """Create host service wrappers bound to an engine invoker."""
        self.llm = AgentHostServices.LLM(invoker)
        self.tools = AgentHostServices.Tools(invoker)
        nodes = invoker.instance.getControllerNodeIds('memory')
        self.memory: Optional[AgentHostServices.Memory] = AgentHostServices.Memory(invoker, nodes[0]) if nodes else None


# ============================================================================
# AGENT CONTEXT
# ============================================================================


# AgentContext is the per-call run scaffolding object passed to every
# driver `_run` and into the `call_llm` / `call_tool` host adapters on
# `AgentBase`.  It is built once per question by `AgentBase.run_agent`
# from a cached `AgentHostServices` (lazy-attached to the IInstance via
# `iInstance._agent_host`) and is passed unchanged through the entire
# run.  Drivers never construct `AgentContext` themselves except inside
# the per-sub-agent loop in `CrewManager`, which builds a sub-context
# inheriting parent run metadata.
#
# Question is intentionally NOT a field on AgentContext.  It travels
# alongside as a separate `_run` parameter so the same context can be
# passed through reentrant `call_llm` / `call_tool` chains without
# carrying a stale "current question" through frames where the question
# means something different (e.g. each LLM call inside a framework loop
# synthesizes a new question from framework messages).
@dataclass(frozen=True)
class AgentContext:
    """Per-call run scaffolding for an agent run.

    Frozen dataclass — built once at the top of `AgentBase.run_agent`
    and passed unchanged through the entire run.  Threading this object
    through reentrant call chains is safe because none of its fields
    ever change during a run.

    Fields:
        invoker: The engine `IInstance` (a.k.a. ``pSelf``) for this run.
        llm: The host LLM channel (cached on the IInstance via
            ``iInstance._agent_host``).
        tools: The host Tools channel.  Read ``context.tools.list`` for
            the prepared flat tool descriptor list — no `discover_tools`
            helper needed.
        memory: The host Memory channel, or ``None`` when no memory node
            is connected.  Drivers that require memory should set
            ``REQUIRES_MEMORY = True`` on their AgentBase subclass —
            `AgentBase.run_agent` enforces the requirement at first
            question.
        run_id: Unique identifier for this run.  Stamped fresh per call.
        pipe_id: The pipeline instance id (from ``iInstance.instance.pipeId``).
            Useful for per-pipe diagnostics; identifies which concurrent
            pipeline instance is running.
        framework: The driver's `FRAMEWORK` class attribute (e.g. ``'crewai'``,
            ``'langchain'``, ``'wave'``).  Stamped from ``self.FRAMEWORK``
            at construction time.
        started_at: ISO-8601 timestamp of when the run started.
        invoked_tools: Names of every host tool invoked through
            ``AgentBase.call_tool`` during this run.  The list is the ONE
            mutable field on this otherwise-frozen context (frozen forbids
            reassigning the attribute, but the list contents may change);
            ``call_tool`` appends to it and ``run_agent`` reads its length to
            enforce the optional ``require_tool_call`` guard.  Appending is
            thread-safe under the GIL, which matters because some drivers
            (e.g. the wave executor) invoke tools from parallel threads.
            Sub-agent drivers that build their own ``AgentContext`` (crewai
            manager, deepagent) pass the parent's list here so delegated tool
            calls count toward the parent run's guard.
        binding: The invoker's binding, captured inside the call
            (:func:`binding_of`), for events delivered after it returned.
    """

    invoker: Any

    # Host channels — flattened from AgentHostServices for ergonomic access
    llm: 'AgentHostServices.LLM'
    tools: 'AgentHostServices.Tools'
    memory: Optional['AgentHostServices.Memory']

    # Run metadata
    run_id: str
    pipe_id: int
    framework: str
    started_at: str

    # Mutable run-scoped tally of tool invocations (see docstring).  Trailing
    # defaulted field so all existing keyword constructions stay valid;
    # compare=False keeps it out of the generated __eq__/__hash__ so the frozen
    # context stays hashable (a mutable list would otherwise make __hash__ raise).
    invoked_tools: List[str] = field(default_factory=list, compare=False)

    # The invoker's binding, captured inside the call (``invoker.logger()``;
    # None when the invoker has none): an event a library delivers after the
    # call returned (CrewAI's bus handlers run on its own executor) is sent
    # through it, to this run's caller. ``invoker.instance`` refuses any use
    # once the call's pipe is put back
    binding: Optional[Any] = field(default=None, compare=False)


def binding_of(invoker: Any) -> Optional[Any]:
    """
    The invoker's binding, captured now: call it inside the call that runs the agent.

    ``invoker.logger()`` (rocketlib's ``BindingLogger``) names the binding the
    invoker's instance serves at this moment, and keeps naming it after the
    call returns, when ``invoker.instance`` refuses any use.

    Args:
        invoker: The engine IInstance running the agent, or a test's stand-in.

    Returns:
        The captured binding; None for anything but a node IInstance the
        engine bound (a stand-in keeps receiving its events itself).
    """
    from rocketlib import IInstanceBase

    if not isinstance(invoker, IInstanceBase) or getattr(invoker, 'instance', None) is None:
        return None
    return invoker.logger()
