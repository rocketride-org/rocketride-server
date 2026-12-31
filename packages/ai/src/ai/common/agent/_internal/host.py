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

import threading
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Tuple

from rocketlib import Ec, ToolDescriptor
from rocketlib.types import IInvokeOp, IInvokeTool, IInvokeMemory

from ai.common.schema import MediaItem

from .answer import MediaRegistry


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
        """LLM host interface backed by IInvokeLLM operations."""

        def __init__(self, invoker):
            """Create an LLM host service wrapper bound to an engine invoker."""
            node = invoker.instance.getControllerNodeIds('llm')

            # There needs to be exactly 1 llm node
            if len(node) != 1:
                raise ValueError('You must have 1, and only 1 llm node connected to your agent')

            # Save it
            self._invoker = invoker
            self._llm = node[0]

        def invoke(self, param: IInvokeOp) -> Any:
            """
            Invoke the host LLM control-plane operation.

            Args:
                param: An IInvokeLLM operation (e.g. IInvokeLLM.Ask(question=q)).

            Returns:
                The engine-native response object.
            """
            return self._invoker.instance.invoke(param, component_id=self._llm)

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


#: How often one file is sent to the model again because the model asked for it (``get_file``), over a
#: whole run and its delegates. A choice, not a provider's limit: enough for a later step, a retry or
#: a specialist to see a file once more, and few enough that a model asking in a loop stops being
#: served. Each send is the file's bytes in a request.
FILE_SENDS_PER_RUN = 2

#: How many files asked for with ``get_file`` go with one request. A choice too: the model node still
#: refuses a request whose files are over its own limits (``MEDIA_REQUEST_MAX_BYTES``), and that
#: refusal fails the call, so the count is kept well under what could reach it by accident.
FILES_PER_REQUEST = 4


class QuestionMedia:
    """
    The question's own image, audio and video items, and how they reach the run's models.

    The run's first prompt to its model carries them (``AgentBase.attach_question_media``), and
    every later prompt goes without, so a framework that copies the caller's Question into each
    prompt does not send the files again. One instance is shared by a run and its sub-agents (the
    CrewAI manager's delegates, DeepAgent sub-agents), so the files go once per run, and every
    method is safe from parallel threads.

    They count as sent only when the request that carried them came back. The prompt that takes
    them holds a lease (``lease``); the call returning marks them sent, and the call failing gives
    them back for the next prompt (``settle``), once: a request that failed for something else
    (a chat too long for the model, which the driver shortens and sends again) would otherwise
    leave every later request without the files. They are not given back after a failure the model
    node explains as the caller's to fix, a file it refuses among them: sent again, it is refused
    again.

    A model that needs a file again asks for it (the agent's ``get_file`` tool); the sends that
    grants are counted here, for the whole run (``may_send_again``).
    """

    def __init__(self, items: Iterable[MediaItem] = ()) -> None:
        """
        Hold the question's media, not yet sent.

        Args:
            items: The question's own media items, in its order.
        """
        self._items: Tuple[MediaItem, ...] = tuple(items)
        self._sent = False
        # The thread whose prompt carries the items now (None: none is out), and whether a failed
        # prompt already gave them back
        self._holder: Optional[int] = None
        self._given_back = False
        # How often each file was sent again for a get_file, by path
        self._sent_again: Dict[str, int] = {}
        # The asked-for files that went back on a waiting list after a failed request, by path
        self._went_back: set[str] = set()
        self._lock = threading.Lock()

    def lease(self) -> List[MediaItem]:
        """
        Return the items for the prompt being sent, when no prompt of the run carries or has carried them.

        The caller settles the lease once its call ended (``settle``), on the thread it leased on:
        the lease is that thread's, so a prompt that took nothing settles nothing.

        Returns:
            The items; an empty list while another prompt carries them, once they were sent, and
            for a question with none.
        """
        with self._lock:
            if self._sent or self._holder is not None or not self._items:
                return []
            self._holder = threading.get_ident()
            return list(self._items)

    def settle(self, came_back: bool, callers_to_fix: bool = False) -> None:
        """
        End this thread's lease: the request that carried the items came back, or it failed.

        Does nothing on a thread that holds no lease (its prompt carried no question media).

        Args:
            came_back: The call returned.
            callers_to_fix: It failed, and the model node says the request is the caller's to
                fix (a refused file among them): the items are not given back.
        """
        with self._lock:
            if self._holder != threading.get_ident():
                return
            self._holder = None
            if came_back or callers_to_fix or self._given_back:
                self._sent = True
            else:
                self._given_back = True

    def take(self) -> List[MediaItem]:
        """
        Return the items for a prompt and count them sent at once.

        For a caller that sends the prompt itself and cannot say how the call ended: the items go
        once, whatever becomes of that call. ``AgentBase`` leases them instead.

        Returns:
            The items, the first time; an empty list on every later call (and for a question with none).
        """
        items = self.lease()
        self.settle(True)
        return items

    def at(self, path: str) -> Optional[MediaItem]:
        """
        The question's own item at exactly this path.

        Args:
            path: A path as the run's context names the question's files.

        Returns:
            The item, or None when the question holds no file at that path.
        """
        for item in self._items:
            if item.value.path and item.value.path == path:
                return item
        return None

    def paths(self) -> List[str]:
        """The paths of the question's own files, in its order (a file with no path has none)."""
        return [item.value.path for item in self._items if item.value.path]

    def may_send_again(self, path: str) -> bool:
        """
        Count one more send of a file the model asked for, unless the run has used its sends of it.

        Args:
            path: The file's path.

        Returns:
            True when the send is granted (and counted); False once ``FILE_SENDS_PER_RUN`` were.
        """
        with self._lock:
            sent = self._sent_again.get(path, 0)
            if sent >= FILE_SENDS_PER_RUN:
                return False
            self._sent_again[path] = sent + 1
            return True

    def may_go_back(self, path: str) -> bool:
        """
        Whether an asked-for file whose request failed goes with the next request too: once per file in a run.

        A request that failed for something else (a chat too long, shortened and sent again) must not cost
        the model the file it asked for. A request a framework sends again and again (CrewAI retries a
        failed agent on the same context) must not carry the file every time either: beyond the one time,
        the model asks for it again, under ``may_send_again``.

        Args:
            path: The file's path.

        Returns:
            True the first time for this file in the run (and it is counted); False after.
        """
        with self._lock:
            if path in self._went_back:
                return False
            self._went_back.add(path)
            return True


class WaitingFiles:
    """
    The files one agent's model asked for (``get_file``), waiting for that agent's next request to its model.

    One list per context, filled by tool calls and emptied by the next prompt. A driver can call tools from
    several threads on one context (agent_rocketride runs a wave's calls side by side), so letting a file in
    is one step under one lock: the check that it is not already waiting, the check that the request has
    room, the run's grant of one more send, and the append. Taking the files for a prompt and putting them
    back after a failed request use the same lock.
    """

    #: Why a file was not let in.
    WAITING = 'waiting'
    FULL = 'full'
    SPENT = 'spent'

    def __init__(self) -> None:
        self._items: List[MediaItem] = []
        self._lock = threading.Lock()

    def __len__(self) -> int:
        """How many files wait."""
        with self._lock:
            return len(self._items)

    def admit(self, item: MediaItem, sends: QuestionMedia) -> str:
        """
        Let one file in, unless it already waits, the request is full, or the run has used its sends of it.

        Args:
            item: The file.
            sends: The run's count of sends (``QuestionMedia.may_send_again``), asked last, so a file that
                is refused for another reason costs no send.

        Returns:
            ``''`` when the file now waits; else ``WAITING``, ``FULL`` or ``SPENT``.
        """
        path = item.value.path
        with self._lock:
            if any(waiting.value.path == path for waiting in self._items):
                return self.WAITING
            if len(self._items) >= FILES_PER_REQUEST:
                return self.FULL
            if not sends.may_send_again(path):
                return self.SPENT
            self._items.append(item)
            return ''

    def take(self) -> List[MediaItem]:
        """Take every waiting file for the prompt being sent, in the order asked."""
        with self._lock:
            taken, self._items = self._items, []
            return taken

    def put_back(self, items: List[MediaItem], sends: QuestionMedia) -> None:
        """
        Put the files of a request that failed back, ahead of any asked for since: each once per run.

        Only as many as the next request has room for: files asked for while the failed request was
        out wait already, and one request carries no more than ``FILES_PER_REQUEST``. A file that
        does not fit, or that waits again already, is left out and keeps its one return: the model
        asks for it again. The room, the run's record and the insert are one step under the lock.

        Args:
            items: The files the failed request carried, in the order asked.
            sends: The run's record of files that went back (``QuestionMedia.may_go_back``), asked
                only for a file that fits.
        """
        with self._lock:
            waiting = {item.value.path for item in self._items}
            back: List[MediaItem] = []
            for item in items:
                if len(self._items) + len(back) >= FILES_PER_REQUEST:
                    break
                if item.value.path not in waiting and sends.may_go_back(item.value.path):
                    back.append(item)
            self._items[:0] = back


#: The name of the tool the agent itself offers its model: send me this file with my next request.
FILE_TOOL = 'get_file'

#: Its descriptor. The output declares no media value: this tool makes no file, and the answer's
#: list of items is asked for only when a tool that does is wired (``makes_files``).
FILE_TOOL_DESCRIPTOR: Dict[str, Any] = {
    'name': FILE_TOOL,
    'description': (
        'Look at a file of this conversation: an image, audio or video file given with the question, or one a '
        'tool returned. Give its exact path. The file is not returned as text: it is sent to you with your next '
        'request, where you can see or hear it. Use it when you need a file you cannot see in the request in '
        'front of you.'
    ),
    'inputSchema': {
        'type': 'object',
        'properties': {'path': {'type': 'string', 'description': 'The exact path of the file, as it was given to you'}},
        'required': ['path'],
    },
    'outputSchema': {
        'type': 'object',
        'properties': {
            'sent': {'type': 'boolean', 'description': 'True when the file goes with your next request'},
            'note': {'type': 'string', 'description': 'What happens next, or why the file is not sent'},
        },
    },
}


class RunTools:
    """
    The tools channel of one run: the host's tools, and the agent's own ``get_file`` when the run has a file to fetch.

    A driver reads its tools as ``context.tools.list`` and calls them through ``AgentBase.call_tool``,
    so this is all it takes to offer one tool to every agent type: the descriptor at the end of the
    list here, and the call answered in ``call_tool``. The host's own channel, cached on the node
    instance for every run, is wrapped, never changed.

    Args:
        tools: The host's tools channel (``AgentHostServices.Tools``), or a delegate's.
        offers_files: The run has a file to fetch: its question carries media, or a tool that
            makes files is wired.
    """

    def __init__(self, tools: Any, offers_files: bool) -> None:
        self._tools = tools
        self.offers_files = offers_files

    @property
    def list(self) -> List[Any]:
        """The host's descriptors as they are now (the host swaps its list on a refresh), then ``get_file``."""
        listed = [*self._tools.list]
        return [*listed, dict(FILE_TOOL_DESCRIPTOR)] if self.offers_files else listed

    def owns(self, tool_name: str) -> bool:
        """Whether a call of `tool_name` is the agent's own tool, answered by ``AgentBase.call_tool``."""
        return self.offers_files and tool_name == FILE_TOOL

    def get(self, tool_name: str) -> Any:
        """The descriptor of a tool: the agent's own, or the host's."""
        return dict(FILE_TOOL_DESCRIPTOR) if self.owns(tool_name) else self._tools.get(tool_name)

    def query(self) -> Any:
        """The whole catalog."""
        return self.list

    def validate(self, tool_name: str, input: Any) -> None:
        """Validate a host tool's input; the agent's own tool refuses what it cannot serve in words, when called."""
        if not self.owns(tool_name):
            self._tools.validate(tool_name, input)

    def invoke(self, tool_name: str, args: Dict[str, Any]) -> Any:
        """Invoke a host tool. The agent's own tool is answered by ``AgentBase.call_tool`` and never reaches here."""
        return self._tools.invoke(tool_name, args)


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
            ``AgentBase.call_tool`` during this run.  The list is a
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
        media: The files the run's tools produced (``MediaRegistry``), filled
            by ``AgentBase.call_tool`` and read when the answer is built.
            Mutable like ``invoked_tools``; a sub-agent context passes the
            parent's, so a file a delegate's tool made can be listed in the answer.
        question_media: The question's own image, audio and video items, and
            whether a prompt of the run has carried them to the agent's model
            (``QuestionMedia``), for ``AgentBase.attach_question_media``, which
            hands them to the run's first prompt. A sub-agent context passes the
            parent's, so they are handed on once per run.
        waiting_media: The files this context's model asked for with the agent's
            ``get_file`` tool (``WaitingFiles``), in the order asked: its next prompt carries them and
            empties the list. Per context, not per run: with delegates working side
            by side, a file goes with the request of the agent that asked for it.
        cut_off_replies: The text of each reply ``call_llm`` or ``call_llm_json``
            got on this context that the model cut off at its output limit (the
            Answer's ``stopReason`` ``max_tokens``), the newest few. A final
            reply that cannot be the answer asked for is looked up here, so
            its error can say it was cut off. Kept by text because a run's last
            model call to return is not always the one its final reply came
            from. A delegate's context has its own list: a final reply a
            delegate produced is not found in the run's.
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

    # The files the run's tools produced, and the question's own media (see docstring)
    media: MediaRegistry = field(default_factory=MediaRegistry, compare=False)
    question_media: QuestionMedia = field(default_factory=QuestionMedia, compare=False)

    # The files this context's model asked for (get_file), waiting for its next request (see docstring)
    waiting_media: WaitingFiles = field(default_factory=WaitingFiles, compare=False)

    # The replies this context's adapters got that the model cut off at its output limit (see docstring)
    cut_off_replies: List[str] = field(default_factory=list, compare=False)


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
