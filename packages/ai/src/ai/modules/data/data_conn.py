"""
DataConnection: DAP-based data pipeline connection handler.

This module implements a DAP connection handler for data pipeline operations.
It extends DAPConn to provide data-specific command handling and pipeline
integration while maintaining the standard DAP protocol interface.

Primary Responsibilities:
--------------------------
1. Handle DAP commands for data pipeline operations
2. Route commands to appropriate data server operations
3. Manage connection lifecycle for data clients
4. Provide authentication and token-based operation correlation
5. Handle data-specific extended commands
6. Monitor and forward data operation events

The connection serves as a bridge between DAP clients and backend data
processing operations, enabling remote data pipeline control and monitoring.
"""

import asyncio
import codecs
import json
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from email.message import Message
from email.utils import collapse_rfc2231_value
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple, TYPE_CHECKING
from starlette.websockets import WebSocketDisconnect
from rocketride.core.constants import STREAM_EVENT
from ai.constants import (
    CONST_DATA_OPEN_TARGET_WAIT,
    CONST_DATA_PIPE_TIMEOUT,
    CONST_DATA_SHUTDOWN_TIMEOUT,
    CONST_PIPE_RECLAIMED_CODE,
    CONST_ENGINE_CUT_CODE,
    CONST_TASK_CANCELLED_CODE,
    CONST_WEB_WS_MAX_SIZE,
)
from ai.common.dap import DAPConn
from ai.common.cprofile_manager import profiler
from ai.common.schema import Doc, Answer

# The lanes a stream's frames are written to one by one: the ones whose data is a run of bytes, and the
# text lane, which puts its own writes together into one text (_write_text). Every other lane takes one
# write as one value (a JSON document, a question, a tag record), so a streamed write to one of them is
# put together and written as one write when the frame that ends it is in (``streamEnd``)
STREAM_FRAME_LANES = frozenset({'raw', 'image', 'video', 'audio', 'text'})

# How long an acknowledged write of a stream waits on a frame before it that has not arrived, with
# nothing of the stream being written meanwhile, before the stream is failed as incomplete. A frame
# the server refused never arrives, and nothing else tells the client
STREAM_GAP_SECONDS = 30.0

# The most bytes of a stream's frames a pipe keeps that it has not started to write: the frames that
# arrived ahead of one still missing, and the ones that arrived while the pipeline took those before
# them. A sender that waits for its acknowledgements as the SDKs do has two windows out at most (about
# 16 MB at their settings). The bound is what one unstreamed write may carry, the WebSocket message
# limit: a stream makes a pipe keep no more than a write already could. A frame that would pass it
# fails the stream, and what was kept is dropped
STREAM_PENDING_MAX_BYTES = CONST_WEB_WS_MAX_SIZE

# The most bytes one streamed value may be (a stream to a lane outside STREAM_FRAME_LANES, kept until
# its last frame): the same limit, as an unstreamed write of the value has
STREAM_VALUE_MAX_BYTES = CONST_WEB_WS_MAX_SIZE

# The owner of the engine's profile session when the server names none (a proxied start or stop names
# its control, control:<key>), the same for every data link: the server strips any owner a client names, and
# a stop through any link ends it, also through the link a reconnect of the data channel brings (a per-link
# owner would refuse every stop after one)
PROFILE_OWNER = 'data:engine'

# The engine's own references, taken at import: rebinding a public name of
# this module or of ai.web.metrics redirects nothing data_conn books (R389)
from ai.web.metrics import metrics as _metrics
from ai.web.metrics.cpu import _REQUEST_PIPES
from rocketlib.filters import take_failed_start
from rocketlib.process import _HELD, _THREADS
from .caller_context import set_pending_caller
from .question_media import question_of
from rocketlib import (
    APERR,
    AVI_ACTION,
    Ec,
    Entry,
    IInvokeTool,
    IJson,
    IServiceEndpoint,
    IServiceFilterPipe,
    getObject,
    isCancelled,
    monitorCompleted,
    monitorFailed,
    monitorMetrics as _monitor,
    releaseGlobals,
    error as monitorError,
    warning,
)
from ai.common.avi.descriptor import description_to_payload

# Only import for type checking to avoid circular import errors
if TYPE_CHECKING:
    from .data_server import DataServer

# A character the engine's trace component does not take (emitTrace)
_NOT_TRACE_COMPONENT = re.compile(r'[^A-Za-z0-9_.:\-/@()]')

# The binding of each request tree open here (R396): the server-minted
# correlationId the binding's caller carries, by the tree's bare traceId. Set
# once the tree is known (after getPipe, before any node code of the request
# runs), dropped when its hold is booked and the tree closes (_record_hold).
# A tree's trace id is never reused, and sub-pipes a node opens join it
_TRACE_BINDINGS: Dict[int, str] = {}


def _binding_of(caller: Any) -> str:
    """
    The binding a caller carries: its ``correlationId`` (R396).

    Args:
        caller: The ``_caller`` the server stamped on a frame, or None.

    Returns:
        The ``correlationId``, or ``''`` when the caller names none.
    """
    binding = caller.get('correlationId') if isinstance(caller, dict) else None
    return binding if isinstance(binding, str) else ''


def _bind_trace(trace_id: Optional[int], caller: Any) -> None:
    """
    Record the binding of a request tree: its caller's ``correlationId`` (R396).

    Args:
        trace_id: The tree's bare traceId.
        caller: The ``_caller`` the server stamped on the binding; None or
            one with no ``correlationId`` records nothing (no binding).
    """
    binding = _binding_of(caller)
    if trace_id is not None and binding:
        _TRACE_BINDINGS[trace_id] = binding


# The binding of the request step running in this context (R396 step 2 ii): set
# by every step of a request (its open, from before getPipe; a write, a close,
# a tool call), so engine work that step triggers names it too. A node global
# is built inside whichever request first touches it, as engine work with no
# request current for billing (rocketlib.process._engine_work), and its
# beginGlobal may call its provider (a database node's schema reflection, a
# store's version check): that call is made for the request that triggered
# it, whose control the node global belongs to. A thread the global starts
# runs in a copy of this context and names it too, while the request lives:
# the context holds a reference the request's end revokes (_StepBinding)


class _StepBinding:
    """
    A request's binding as the steps' context holds it: one per live binding, revoked when the request ends (R396).

    A copied context (a thread a node global's ``beginGlobal`` starts) keeps
    this reference, not the text, so work that outlives the request reads
    the revoked value, ``''`` (no binding), never the ended ``correlationId``,
    which a shared engine's proxy refuses ``not_bound``. The binding lives
    while a step of it runs or its request tree is open
    (:data:`_TRACE_BINDINGS`); the last of them to end revokes it
    (:func:`_release_step_binding`).

    Attributes:
        binding: The ``correlationId``, or ``''`` once revoked.
        steps: How many steps of the binding are running now.
    """

    __slots__ = ('binding', 'steps')

    def __init__(self, binding: str) -> None:
        self.binding = binding
        self.steps = 0


_STEP_BINDING: ContextVar[Optional[_StepBinding]] = ContextVar('rr_step_binding', default=None)

# The live step bindings, by correlationId, under their lock
_STEP_BINDINGS: Dict[str, _StepBinding] = {}
_step_bindings_lock = threading.Lock()


def _release_step_binding(binding: str) -> None:
    """
    Revoke a binding's step reference once nothing keeps it live: no step of it runs, and no open tree has it.

    Called when a step ends and when a request tree's hold is booked
    (:meth:`DataConn._record_hold`).

    Args:
        binding: The ``correlationId``.
    """
    with _step_bindings_lock:
        held = _STEP_BINDINGS.get(binding)
        if held is None or held.steps or binding in _TRACE_BINDINGS.values():
            return
        held.binding = ''
        del _STEP_BINDINGS[binding]


@contextmanager
def _step_binding(binding: Optional[str]) -> Iterator[None]:
    """
    Run a request step with its binding current for the engine work it triggers (R396).

    Args:
        binding: The step's binding (its caller's ``correlationId``), or None/'' for none.
    """
    # Step 1: no binding: the step names none
    if not isinstance(binding, str) or not binding:
        token = _STEP_BINDING.set(None)
        try:
            yield
        finally:
            _STEP_BINDING.reset(token)
        return

    # Step 2: the binding's one live reference, held by this step while it runs
    with _step_bindings_lock:
        held = _STEP_BINDINGS.get(binding)
        if held is None:
            held = _STEP_BINDINGS[binding] = _StepBinding(binding)
        held.steps += 1
    token = _STEP_BINDING.set(held)
    try:
        yield
    finally:
        _STEP_BINDING.reset(token)
        with _step_bindings_lock:
            held.steps -= 1
        _release_step_binding(binding)


def trace_binding() -> str:
    """
    The binding of the work current on this thread or task (R396).

    With a request current, as
    the engine's billing sees it (the one ``self.process`` carries into
    threads, pools and loops), its binding. With none, the binding of the
    request step that triggered the engine work running (a node global's
    ``beginGlobal``, and what it starts): the node global belongs to that
    request's control. Engine work no request triggered (a listener's own
    loop, a scan, the idle sweep's ``endGlobal``) has none, and neither has
    such work once the request that triggered it has ended.

    Returns:
        The binding's ``correlationId``, or ``''`` for none.
    """
    trace_id = _metrics.current_trace()
    if trace_id is not None:
        return _TRACE_BINDINGS.get(trace_id, '')
    held = _STEP_BINDING.get()
    return held.binding if held is not None else ''


def _traceComponent(label: str) -> str:
    """
    The trace component a label becomes: each character emitTrace does not take as ``_``, at most 256 of them.

    Args:
        label: The node id or call label.

    Returns:
        The component, never empty.
    """
    return _NOT_TRACE_COMPONENT.sub('_', label)[:256] or '_'


# =============================================================================
# TOOL TRACE CONSTANTS
# =============================================================================

# Cap on serialized input/output payloads embedded in tool trace events —
# trace events ride the run-log continuum, so unbounded tool payloads would
# bloat segments without adding replay value.
TOOL_TRACE_DATA_CAP = 2048


# =============================================================================
# LANE CONSTANTS
# =============================================================================

# Lane names as `_determine_lane` returns them, mapped to the binder method a
# write on that lane dispatches to. Only names that differ need an entry: the
# `tag` and `raw` lanes both ride the `tags` method (writeTag / writeTagData),
# so asking the pipe about `raw` would always answer "no listener".
LANE_BINDER_METHODS = {'tag': 'tags', 'raw': 'tags'}

# Binder methods that are lifecycle hooks, not data lanes. Every bound component
# listens on them, so they always come back from getListeners() and must be kept
# out of any "lanes you could send to" list.
LANE_LIFECYCLE_METHODS = frozenset({'open', 'closing', 'close'})

# Structured formats that are still plain text. When no component reads the
# format's own lane, a body in one of these goes to the text lane if some
# component reads text, instead of falling through to raw where an agent behind
# a text lane never sees it. `+json` and `+xml` suffix types count too.
TEXT_LANE_FALLBACK_TYPES = frozenset(
    {'application/json', 'application/xml', 'application/x-ndjson', 'application/yaml', 'application/x-yaml'}
)


def is_text_format(mime_base: str) -> bool:
    """
    Tell whether a MIME type without parameters is a structured text format.

    Args:
        mime_base: Lower-case MIME type with any ``;`` parameters removed.

    Returns:
        bool: True for the types in ``TEXT_LANE_FALLBACK_TYPES`` and any
        ``application/*+json`` or ``application/*+xml`` type.
    """
    if mime_base in TEXT_LANE_FALLBACK_TYPES:
        return True
    return mime_base.startswith('application/') and mime_base.endswith(('+json', '+xml'))


# The text lane holds a body until the pipe closes so it arrives as one text.
# Past this many bytes it stops holding: the text so far is written and the rest
# goes through chunk by chunk, as every text body did before, so a large upload
# costs no more memory than it used to.
TEXT_LANE_HOLD_BYTES = 8 * 1024 * 1024


def _trim_tool_data(value: Any) -> Any:
    """
    Bound a tool input/output payload for embedding in a trace event.

    Args:
        value: The raw payload (any JSON-serializable value).

    Returns:
        The payload unchanged when small, else its truncated JSON text.
    """
    try:
        text = json.dumps(value, default=str)
    except Exception:
        return '<unserializable>'
    if len(text) <= TOOL_TRACE_DATA_CAP:
        return value
    return text[:TOOL_TRACE_DATA_CAP] + '...'


class RequestCancelled(RuntimeError):
    """
    The caller cancelled the request a write or tool frame was running (``pipe.cancel()``).

    Raised in place of the engine's ``Ec.Cancelled`` error so the DAP error
    response carries ``code`` (the DAP base copies a string ``code`` onto the
    packet) and the server can hand the SDK a typed ``TaskError``.
    """

    code = CONST_TASK_CANCELLED_CODE


class PipeReclaimed(ValueError):
    """
    The frame names a pipe the idle reaper took back (``_monitor_pipes``).

    Carries ``code`` to the client as ``RequestCancelled`` does. It says the
    frame did not run and the pipe's request ended unfinished, so a database
    transaction held on the pipe was rolled back, never committed.
    """

    code = CONST_PIPE_RECLAIMED_CODE


#: Reaped pipes a connection remembers by their request id, to answer a late frame with ``PipeReclaimed``
MAX_RECLAIMED_PIPES = 1024


class RequestCut(RuntimeError):
    """
    The engine was told to stop (a stop from outside) while it ran the request, and the request did not complete.

    Its code tells the server that the engine's end cut it, so the caller is told that, not the node's inner words:
    it may have run in part (``TaskEngine._send_data``).
    """

    code = CONST_ENGINE_CUT_CODE


def _raise_if_cancelled(exc: BaseException, pipe_id: Any) -> None:
    """
    Turn the engine's ``Ec.Cancelled`` into ``RequestCancelled``; any other error passes.

    Args:
        exc: The exception a pipe call raised (the binder's ``Error`` arrives
            as a plain ``Exception`` with an integer ``code``).
        pipe_id: The slot, for the message.

    Raises:
        RequestCancelled: ``exc`` is the binder refusing a cancelled request.
    """
    if getattr(exc, 'code', None) == int(Ec.Cancelled):
        raise RequestCancelled(f'Pipe {pipe_id}: the request was cancelled') from exc


def _frame_bytes(data: Any) -> int:
    """
    The bytes one stream frame's data holds.

    Args:
        data: The frame's data: a view of the message it came in, bytes, or nothing.

    Returns:
        The byte count; 0 for a frame with no data.
    """
    if isinstance(data, memoryview):
        return data.nbytes
    return len(data) if isinstance(data, (bytes, bytearray, str)) else 0


#: Worker threads of the data path per engine thread. A request's steps run on the loop's default executor
#: (``asyncio.to_thread``), whose own size is min(32, CPUs + 4): fewer than the task's engine threads (64), so
#: the requests the pipe semaphore admits waited for a worker. Two per engine thread: a pipe's step, and the
#: cleanup of the pipe before it that still runs while the next request has the slot
WORKERS_PER_ENGINE_THREAD = 2

#: The size the loop's default executor was last given by ``_size_worker_pool`` (0: not yet); one per process
_worker_pool_size = 0


def _size_worker_pool(loop: asyncio.AbstractEventLoop, thread_count: Any) -> None:
    """
    Give the task's loop a default executor of ``WORKERS_PER_ENGINE_THREAD`` workers per engine thread.

    Called where the task's thread count is first known (``_ensure_pipe_sem``). Once per process: a later
    call with the same or a smaller count changes nothing. The threads keep the default executor's names
    (``asyncio_N``).

    Args:
        loop: The task's event loop.
        thread_count: The task's engine threads (``taskConfig['threadCount']``).
    """
    global _worker_pool_size
    if not isinstance(thread_count, int) or isinstance(thread_count, bool) or thread_count < 1:
        return
    # Never fewer than the executor asyncio would have made by itself: a task of few engine threads keeps the
    # workers its other to_thread calls had
    wanted = max(WORKERS_PER_ENGINE_THREAD * thread_count, min(32, (os.cpu_count() or 1) + 4))
    if wanted <= _worker_pool_size:
        return
    loop.set_default_executor(ThreadPoolExecutor(max_workers=wanted, thread_name_prefix='asyncio'))
    _worker_pool_size = wanted


def _tree_number(caller: Any) -> Dict[str, int]:
    """
    The ``getPipe`` argument that starts a request tree under the number the server gave it.

    The server numbers its requests and stamps the number on the ``_caller``
    of a frame that starts a binding (``caller_stamp.mint``), so the tree has
    its owner there before the request runs.

    Args:
        caller: The frame's server-set ``_caller``, or None.

    Returns:
        ``{'traceId': n}`` when the caller carries a number, else ``{}``: the
        engine numbers the tree itself.
    """
    number = caller.get('traceId') if isinstance(caller, dict) else None
    if isinstance(number, int) and not isinstance(number, bool) and number > 0:
        return {'traceId': number}
    return {}


@dataclass
class DataConnPipe:
    """
    DataConnPipe represents a data processing pipe within a DataConnection.

    This dataclass holds the pipe instance and its associated MIME type,
    allowing for efficient management of active data streams in the connection.
    It is used to track open pipes and their configurations for data operations.
    """

    pipe_id: int = None
    pipe: IServiceFilterPipe = None
    mime_type: str = None
    lane: str = None
    is_open: bool = False
    has_failed: bool = False
    size: int = None
    written: int = 0
    entry: Entry = None
    semaphore_acquired: bool = False  # Track if semaphore was acquired for this pipe
    created_time: float = field(default_factory=time.time)  # Track when pipe was created
    last_activity_time: float = field(default_factory=time.time)  # Track last write/close activity
    in_use: bool = False  # True while a sync operation (write) is actively running in a thread
    # One future per write or tool call running on the pipe in a worker thread, done when it has
    # ended: what a close waits for before the object goes to the engine (DataConn._work_settles)
    in_flight: Any = field(default_factory=set)
    # The task that puts the pipe back once the work a timed-out close left running ends (DataConn._release_after_work)
    released_after_work: Any = None
    cancelled: bool = False  # Set when the engine accepted a cancel frame; read by the close and the tool dispatch
    trace_id: int = None  # The request tree this binding started (plan 7.4)
    correlation_id: str = None  # The server-minted request id this pipe was opened for (ALB seam 7)
    caller: Optional[Dict[str, Any]] = None  # The server-set caller context stamped on the pipe (plan 5.3)
    hold_started: float = None  # perf_counter at getPipe(): the billable hold starts after admission (plan 8.1)
    text_decoder: Any = None  # Incremental decoder for the text lane in the declared charset, made on the first write
    text_parts: Any = None  # Text-lane body decoded so far, written as one text when the pipe closes
    text_bytes: int = 0  # Text-lane bytes received so far, checked against TEXT_LANE_HOLD_BYTES
    # A streamed pipe's frames, put in order here (DataConn._stream_put)
    stream_next: int = 0  # The streamSeq the pipeline takes next
    stream_pending: Dict[int, Any] = field(default_factory=dict)  # streamSeq -> (data, end, future or None), not taken
    stream_pending_bytes: int = 0  # The bytes stream_pending holds, kept under STREAM_PENDING_MAX_BYTES
    stream_error: Optional[BaseException] = None  # The first failure of a frame; every later frame is dropped
    stream_task: Any = None  # The asyncio task writing the frames that are in order, while there are any
    stream_open: bool = False  # A streamed write's frames were written and the frame that ends it was not yet
    stream_held: List[Any] = field(default_factory=list)  # A value lane's frames, written as one at their last
    stream_held_bytes: int = 0  # The bytes stream_held holds, kept under STREAM_VALUE_MAX_BYTES


@dataclass
class OneFrameRequest:
    """
    A one-frame request (``process``) while it runs: what a cancel by its request id needs to reach it.

    Made on the event loop when the frame arrives, before it waits for a slot,
    and kept under its ``correlationId`` until it has answered. The worker
    thread running it puts its pipe here once the pipe is open and takes it
    away before the pipe goes back; a cancel on the event loop reads it. Once
    the worker has the request, both sides read and change it only under the
    connection's ``DataConn._one_frame_lock``, so a cancel either lands before
    the pipe is here (and the worker cancels the pipe the moment it puts it
    here), or finds the pipe and cancels it, or finds the request ended (too
    late).
    """

    conn_pipe: Optional[DataConnPipe] = None  # The request's open pipe, while the worker has it open
    cancelled: bool = False  # A cancel was accepted: before the pipe, or by the engine on the pipe
    ended: bool = False  # The pipe is going back, or the request never got one: a cancel now is too late


@dataclass
class ToolCall:
    """One tool call: the tool, the node it targets, its input, and its name in the trace."""

    name: str  # The @tool_function to invoke
    node_id: str  # The node that owns it, or '' for the first node of the pipeline that does
    input: Dict[str, Any]  # The arguments forwarded to the tool
    label: str  # 'node.tool()' or 'tool()': the document name of the call's BEGIN/END
    tool_order: Tuple[str, ...] = ()  # Pipeline component ids in author order for broadcast calls


def declared_charset(mime_type: Optional[str]) -> Optional[str]:
    """
    The charset a MIME type declares (``text/plain; charset=ISO-8859-1``), or None.

    Args:
        mime_type: The MIME type the pipe was opened with.

    Returns:
        The charset as declared, unquoted; None when the type declares none.
    """
    # No type, no declaration
    if not mime_type:
        return None

    # The parameters as the standard library reads a Content-Type header: a quoted value is taken whole,
    # so a ';' or a 'charset=' inside another parameter's quotes is never read as a declaration
    header = Message()
    header['content-type'] = mime_type
    value = header.get_param('charset')

    # An RFC 2231 value (charset*=) arrives as (encoding, language, text): the text is the charset
    if isinstance(value, tuple):
        value = collapse_rfc2231_value(value)

    # Single quotes are no MIME quoting, but senders write them; an empty value declares nothing
    charset = (value or '').strip().strip('"\'')
    return charset or None


#: Charset names senders write that Python knows only under another name, keyed lowercase with ``_`` for ``-``.
#: ``windows-874`` (the Thai Windows code page) is Python's ``cp874``.
_CHARSET_NAMES = {'windows_874': 'cp874'}


#: Text codecs a body is never decoded in, by canonical name (``codecs.lookup(...).name``, ``-`` read as ``_``).
#: The escape codecs and UTF-7 let ASCII bytes stand for any character, so a body could carry text that no
#: byte of it shows; IDNA and Punycode are host-name encodings, not charsets; ``undefined`` refuses every
#: byte; ``mbcs`` and ``oem`` are the Windows code pages of whatever host runs the engine. The codecs that are
#: not text encodings at all (zlib, bz2, base64, ...) are refused by ``_is_text_encoding`` instead.
REFUSED_TEXT_CODECS = frozenset(
    {'unicode_escape', 'raw_unicode_escape', 'utf_7', 'idna', 'punycode', 'undefined', 'mbcs', 'oem'}
)


def text_decoder(charset: str) -> Any:
    """
    An incremental decoder for a body in ``charset``, when it is a plain text charset.

    The charset is whatever the sender declared, so it is checked before it
    is used: a codec that is no text encoding (``zlib``, ``bz2``, ``base64``)
    would decompress or transform the body, with no bound on what it
    expands to, and those in ``REFUSED_TEXT_CODECS`` would read ASCII bytes as
    other characters. Each is refused. A name Python does not know at all
    (``unknown-8bit`` and ``binary`` from libmagic, a vendor's own name) is
    read as UTF-8, the charset of a type that declares none: senders declare
    such names for bodies that are UTF-8 or ASCII, and invalid bytes still
    fail the write.

    Args:
        charset: The declared charset, as written.

    Returns:
        A fresh ``codecs.IncrementalDecoder`` for it, UTF-8's for a name Python does not know.

    Raises:
        LookupError: Python knows the codec, and it is not one a body is decoded in; the message names it.
    """
    # The one name senders write that Python knows only under another
    name = _CHARSET_NAMES.get(charset.strip().lower().replace('-', '_'), charset)

    # A name no codec answers to is read as UTF-8, as an undeclared charset is (a name holding a NUL
    # character raises ValueError rather than LookupError, and is no codec's name either)
    try:
        info = codecs.lookup(name)
    except (LookupError, ValueError):
        info = codecs.lookup('utf-8')

    # A text encoding, and not one of the refused ones, under any of its aliases
    if not info._is_text_encoding or info.name.replace('-', '_') in REFUSED_TEXT_CODECS:
        raise LookupError(f'{charset!r} is not a text charset a body can be decoded in')
    return info.incrementaldecoder()


class DataConn(DAPConn):
    """
    DataConnection handles DAP commands for data pipeline operations.

    This connection extends the standard DAP protocol to support data pipeline
    specific operations including operation management, authentication, and extended
    commands for data processing workflows.

    Key Features:
    - Token-based authentication and operation correlation
    - Command routing to backend data processing operations
    - Extended DAP command support for data operations
    - Integration with data server operation management
    - Event monitoring and forwarding capabilities
    - Standard DAP protocol compliance
    - Async semaphore-controlled pipe allocation to limit concurrent operations
    - Zombie pipe detection (60-second inactivity timeout with activity reset)

    The connection acts as a proxy between DAP clients and data processing
    backends, enabling remote control and monitoring of data pipelines
    through the familiar DAP interface.
    """

    _profile_owner: Optional[str] = None

    def __init__(self, server: 'DataServer', **kwargs) -> None:
        """Initialize a new DataConnection instance.

        The target endpoint is NOT captured here — it's resolved lazily on
        every access via the :pyattr:`_target` property so source nodes that
        bind ``state.target`` AFTER a WebSocket connect still produce a
        correct target lookup. The semaphore + thread-count are likewise
        deferred (see :pyfunc:`_ensure_pipe_sem`) — `target.taskConfig`
        isn't available at WebSocket-connect time on a cold subprocess.

        Args:
            server (DataServer): The data server managing operations and monitors.
            **kwargs: Additional arguments passed to parent DAPConn constructor.
        """
        module_name = 'DATA'
        super().__init__(module=module_name, **kwargs)

        # `self._server` must be set before reading `self._target` — the
        # property delegates to `self._server._target`.
        self._server = server
        # The engine's name for this connection, from the handshake
        self.channel_id: Optional[str] = None

        # Deferred to first `_open` via `_ensure_pipe_sem` — `state.target`
        self._thread_count: Optional[int] = None
        self._pipe_sem: Optional[asyncio.Semaphore] = None
        self._pipe_sem_init_lock = asyncio.Lock()

        # Mapping a pipe id to its DataConnPipe instance for tracking active data streams
        # This allows us to correlate DAP commands with specific pipe instances and their metadata
        # Key: pipe_id (int), Value: DataConnPipe instance
        self._pipe_map: Dict[int, DataConnPipe] = {}

        # The server-minted correlationId of each open pipe -> its pipe id, so
        # an open repeated for one request finds its binding in O(1) (ALB seam 7)
        self._open_by_correlation: Dict[str, int] = {}

        # Bindings whose close is in flight, by pipe id. A close takes its
        # binding out of the map above at once, and a text body's pipeline work
        # runs inside that close, so cancel looks here to reach it (see _close)
        self._closing: Dict[int, DataConnPipe] = {}

        # The correlationIds of the pipes the idle reaper took back, newest last, so a late frame for one is
        # told so (see _binding_for). Each holds the event set once its pipe is put back: only then is what it held
        # ended (_reclaim_settled). Capped: a forgotten one reads as a pipe that is not open
        self._reclaimed: Dict[str, asyncio.Event] = {}

        # The correlationIds of the one-frame requests running now (_process):
        # a second frame for one of them is refused, never run a second time
        self._processing: set = set()

        # The same requests by their correlationId, each with what a cancel by
        # that id reaches (a cancel frame naming no pipeId, see _cancel)
        self._one_frame: Dict[str, OneFrameRequest] = {}

        # Orders a cancel of a one-frame request, on the loop, against the worker thread running it: the cancel's
        # decision (ended, no pipe yet, or the engine's answer on the pipe, and the flag it sets) is seen whole by
        # the worker as it publishes its pipe, reads the flag before and after the engine's close, and ends.
        # One lock serves every request of the connection: each holder keeps it for a few attribute operations
        # and at most one atomic exchange on an engine pipe (pipe.cancel()), never across a wait or a node's code,
        # so a request never waits on another's work. Nothing else takes it
        self._one_frame_lock = threading.Lock()

        # Pipe timeout for zombie detection
        self._pipe_timeout = CONST_DATA_PIPE_TIMEOUT

        # Active cProfile owner claimed through this data connection, so disconnect releases it
        self._profile_owner: Optional[str] = None

        # Connection shutdown event
        self._shutdown_event = asyncio.Event()

        # Requests this task sent to the engine, awaiting their response by seq
        self._pending: Dict[int, asyncio.Future] = {}

        # Start cleanup task for zombie pipes
        self._monitor_task = asyncio.create_task(self._monitor_pipes())

        # Log initialization for debugging and monitoring
        self.debug_message(
            f'Initializing data connection (concurrency limit deferred, zombie timeout {self._pipe_timeout}s)...'
        )

    async def on_connected(self, connection_info: Optional[str] = None) -> None:
        """Hand this connection to ``task_channel`` once the socket is accepted.

        Args:
            connection_info: The peer, as the transport reports it.
        """
        await super().on_connected(connection_info)
        from .channel import task_channel

        task_channel.attach(self)

    async def on_closing(self) -> None:
        """Fail this task's pending requests and ask the engine to reconnect, before handlers are drained."""
        await self._server._closing(self, self.channel_id)

    async def on_receive(self, message: Optional[Dict[str, Any]] = None) -> None:
        """Resolve a response to one of this task's requests; route anything else as before.

        Args:
            message: The parsed DAP message.
        """
        if message is not None and message.get('type') == 'response':
            future = self._pending.pop(message.get('request_seq'), None)
            if future is not None and not future.done():
                future.set_result(message)
            return
        # A frame of a pipe's stream, sent as an event: no reply
        if message is not None and message.get('type') == 'event' and message.get('event') == STREAM_EVENT:
            self._stream_frame(message.get('body'))
            return
        await super().on_receive(message)

    # ==== Streamed writes ===============================================================
    #
    # A pipe's data may arrive as frames that name their place in the pipe's stream
    # (``streamSeq``, from 0): ``rrext_write_stream`` events, which nothing answers, and
    # every so often an ordinary ``write`` request, which is answered. The server forwards
    # each frame as it gets it and keeps no order, so they are put in order here: a frame
    # that arrives early waits in ``stream_pending`` until the ones before it are in.
    # One asyncio task per pipe writes the frames that are in order, as many as are ready
    # in one worker-thread hand-off. A ``write`` is answered when it has been written,
    # which is after every frame before it. The first failure is the stream's: the frames
    # after it are dropped, and every ``write`` from then on answers with it.
    #
    # One streamed write (``write_streamed`` in the SDKs) is a run of frames whose last one,
    # always a ``write``, says so (``streamEnd``). That is where a lane that takes one value
    # per write gets its value, so an ordinary write after it lands after it and the next
    # streamed write is a value of its own; and a close that finds a streamed write begun
    # and not ended fails, committing nothing: the frames that arrived are part of the
    # object. What a pipe keeps is bounded: the frames not yet written
    # (STREAM_PENDING_MAX_BYTES) and a value being put together (STREAM_VALUE_MAX_BYTES).

    @staticmethod
    def _stream_place(seq: Any, what: str) -> int:
        """
        The place in its pipe's stream a frame names, checked.

        Args:
            seq: The frame's ``streamSeq`` as it arrived.
            what: What the frame is, for the message (``frame`` or ``write``).

        Returns:
            The place: an integer from 0.

        Raises:
            ValueError: ``seq`` is no place in a stream.
        """
        if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
            raise ValueError(f'A stream {what} names its place in the stream, not {seq!r}')
        return seq

    @staticmethod
    def _stream_incomplete(conn_pipe: DataConnPipe) -> ValueError:
        """
        The failure of a stream whose next frame in order never arrived.

        Args:
            conn_pipe: The pipe.

        Returns:
            The error, naming the frame.
        """
        return ValueError(
            f'Pipe {conn_pipe.pipe_id}: the stream is incomplete: frame {conn_pipe.stream_next} never arrived'
        )

    def _stream_frame(self, body: Any) -> None:
        """
        Take one ``rrext_write_stream`` event: put its data in its place in the pipe's stream.

        Nothing answers an event, so a frame that names no open pipe, or a
        pipe open for another request, is dropped with a debug line: the
        server checked the pipe before it forwarded the frame, and the
        stream's next ``write`` would be refused the same way. A pipe that
        was closed, or whose close is running, is such a pipe: the binding
        left the map when its close began, so the frame is dropped here and
        the acknowledged ``write`` every streamed write ends on answers its
        sender with ``Write pipe with id N not found`` (``_binding_for``).

        Args:
            body: The event's body: ``pipeId``, ``streamSeq``, ``data``, and the server's ``_caller``.
        """
        if not isinstance(body, dict):
            return
        try:
            conn_pipe = self._binding_for(body.get('pipeId'), body, 'Write')
            seq = self._stream_place(body.get('streamSeq'), 'frame')
            if not conn_pipe.is_open:
                raise ValueError(f'Write pipe with id {conn_pipe.pipe_id} is not open')
        except Exception as e:
            self.debug_message(f'A stream frame was dropped: {e}')
            return
        self._stream_put(conn_pipe, seq, body.get('data'), body.get('streamEnd') is True, None)

    def _stream_put(
        self, conn_pipe: DataConnPipe, seq: int, data: Any, end: bool, answer: Optional[asyncio.Future]
    ) -> None:
        """
        Put one frame in its place in the pipe's stream, and start the pipe's writer if it is not running.

        Args:
            conn_pipe: The frame's pipe.
            seq: The frame's place in the stream.
            data: The frame's data.
            end: Whether the frame is the last of its streamed write (``streamEnd``).
            answer: Resolved when the frame has been written (or failed, or was dropped after a
                failure): an acknowledged ``write``'s future, None for an event.
        """
        if conn_pipe.stream_error is not None:
            # The stream has failed: nothing more is taken, and a write is answered with the failure now
            if answer is not None and not answer.done():
                answer.set_exception(conn_pipe.stream_error)
            return
        error = None
        size = _frame_bytes(data)
        if seq < conn_pipe.stream_next or seq in conn_pipe.stream_pending:
            # A place already taken: the frame is refused, and it fails the stream
            error = ValueError(f'Pipe {conn_pipe.pipe_id}: stream frame {seq} was sent twice')
        elif conn_pipe.stream_pending_bytes + size > STREAM_PENDING_MAX_BYTES:
            # More kept than a sender that waits for its acknowledgements ever has out: a frame is
            # missing and the ones after it keep coming, or nothing waits. Nothing more is kept
            error = ValueError(
                f'Pipe {conn_pipe.pipe_id}: the stream keeps more than {STREAM_PENDING_MAX_BYTES} bytes of frames '
                f'not yet written, waiting on frame {conn_pipe.stream_next}'
            )
        if error is not None:
            self._stream_fail(conn_pipe, error)
            if answer is not None and not answer.done():
                answer.set_exception(error)
            return
        conn_pipe.stream_pending[seq] = (data, end, answer)
        conn_pipe.stream_pending_bytes += size
        if conn_pipe.stream_task is None or conn_pipe.stream_task.done():
            conn_pipe.stream_task = asyncio.create_task(self._stream_drain(conn_pipe))

    def _stream_fail(self, conn_pipe: DataConnPipe, error: BaseException) -> None:
        """
        End the pipe's stream with ``error``: every frame still waiting is dropped and every write among them answered.

        The stream's first failure stays its failure. A write waiting behind a
        frame that never arrives would otherwise wait for ever: nothing else
        answers it, and its client may have no timeout.

        Args:
            conn_pipe: The pipe.
            error: Why the stream ends; kept only when the stream had not failed yet.
        """
        if conn_pipe.stream_error is None:
            conn_pipe.stream_error = error
        waiting, conn_pipe.stream_pending, conn_pipe.stream_pending_bytes = conn_pipe.stream_pending, {}, 0
        # The value being put together belongs to the worker thread while one writes
        # (_stream_write_sync): it sees the failure and drops the value itself, and the writer
        # drops it once the worker has returned. Emptied here only when nothing is writing
        if conn_pipe.stream_task is None or conn_pipe.stream_task.done():
            conn_pipe.stream_held, conn_pipe.stream_held_bytes = [], 0
        for _data, _end, answer in waiting.values():
            if answer is not None and not answer.done():
                answer.set_exception(conn_pipe.stream_error)

    async def _stream_drain(self, conn_pipe: DataConnPipe) -> None:
        """
        Write the pipe's frames that are in order, until the next one in order has not arrived.

        Every frame that is ready goes in one hand-off to a worker thread
        (``_exec_request``, bound to the request tree as a write is), so frames
        that arrive faster than the pipeline takes them cost one hand-off,
        not one each.

        Args:
            conn_pipe: The pipe.
        """
        while True:
            # The frames in order from the next one on; a gap ends the run
            batch = []
            while conn_pipe.stream_next in conn_pipe.stream_pending:
                frame = conn_pipe.stream_pending.pop(conn_pipe.stream_next)
                conn_pipe.stream_pending_bytes -= _frame_bytes(frame[0])
                batch.append(frame)
                conn_pipe.stream_next += 1
            if not batch:
                return

            # Written unless the stream already failed, or the pipe ended or was cancelled
            if conn_pipe.stream_error is None:
                if conn_pipe.cancelled:
                    conn_pipe.stream_error = RequestCancelled(f'Pipe {conn_pipe.pipe_id}: the request was cancelled')
                elif not conn_pipe.is_open or conn_pipe.has_failed:
                    conn_pipe.stream_error = ValueError(f'Write pipe with id {conn_pipe.pipe_id} is not open')
            if conn_pipe.stream_error is None:
                frames = [(data, end) for data, end, _answer in batch]
                conn_pipe.in_use = True
                try:
                    await asyncio.to_thread(
                        self._exec_request, conn_pipe.trace_id, lambda: self._stream_write_sync(conn_pipe, frames)
                    )
                    # A streamed write is open from its first frame until the frame that ends it is written
                    conn_pipe.stream_open = not frames[-1][1]
                except Exception as e:
                    # The stream's first failure stays its failure: a frame refused while these
                    # were being written (a duplicate, a cancel) already is
                    if conn_pipe.stream_error is None:
                        conn_pipe.stream_error = e
                finally:
                    conn_pipe.in_use = False
                    self._reset_pipe_activity(conn_pipe)

            # Each acknowledged write of the batch is answered: written, or the stream's failure
            for _data, _end, answer in batch:
                if answer is None or answer.done():
                    continue
                if conn_pipe.stream_error is None:
                    answer.set_result(None)
                else:
                    answer.set_exception(conn_pipe.stream_error)

            # A failed stream takes no more: what arrived after this batch is dropped and answered,
            # and so is a value still being put together (no worker holds it now)
            if conn_pipe.stream_error is not None:
                conn_pipe.stream_held, conn_pipe.stream_held_bytes = [], 0
                self._stream_fail(conn_pipe, conn_pipe.stream_error)
                return

    def _stream_write_sync(self, conn_pipe: DataConnPipe, frames: List[Any]) -> None:
        """
        Write a run of the stream's frames, in order (runs in a worker thread).

        Args:
            conn_pipe: The pipe.
            frames: Each frame's data and whether it ends its streamed write, in stream order.

        Raises:
            ValueError: A frame has no data, or a streamed value passes STREAM_VALUE_MAX_BYTES.
        """
        framed = conn_pipe.lane in STREAM_FRAME_LANES
        begun = conn_pipe.stream_open
        for data, end in frames:
            if data is None:
                raise ValueError('No data specified')
            # A frame's data is a view of the message it came in; the engine's writes take bytes
            if isinstance(data, memoryview):
                data = bytes(data)
            if framed:
                # An empty frame that ends a streamed write only ends it: a sender that learns
                # of the end after its last piece has no data left to send with it
                if data or not (end and begun):
                    self._write_sync(conn_pipe, data)
                begun = not end
                continue
            # A lane that takes one write as one value: the frames are kept until the one that ends
            # the streamed write, then written as one write, as an unstreamed send makes it. Only
            # this thread touches the value while it runs. A stream that failed meanwhile (a
            # duplicate frame, a cancel) writes no value: a whole one or none, never its last frames
            if conn_pipe.stream_error is not None:
                raise conn_pipe.stream_error
            conn_pipe.stream_held.append(data)
            conn_pipe.stream_held_bytes += len(data)
            if conn_pipe.stream_held_bytes > STREAM_VALUE_MAX_BYTES:
                raise ValueError(
                    f'Pipe {conn_pipe.pipe_id}: a streamed value is larger than the {STREAM_VALUE_MAX_BYTES} bytes '
                    'one write may carry'
                )
            if end:
                whole = b''.join(conn_pipe.stream_held)
                conn_pipe.stream_held, conn_pipe.stream_held_bytes = [], 0
                self._write_sync(conn_pipe, whole)

    async def send_request(
        self,
        command: str,
        arguments: Optional[Dict[str, Any]] = None,
        *,
        data: Optional[bytes] = None,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Send a request to the engine and wait for its response.

        Args:
            command: The command name.
            arguments: The command's arguments.
            data: Binary payload, sent as a DAP binary frame.
            timeout: Seconds to wait, or ``None`` for no limit.

        Returns:
            dict: The response message.

        Raises:
            ConnectionError: The socket is not open or closed while waiting.
            asyncio.TimeoutError: No response within ``timeout``.
        """
        request = self.build_request(command, arguments=dict(arguments or {}))
        if data is not None:
            request['arguments']['data'] = data

        future = asyncio.get_running_loop().create_future()
        self._pending[request['seq']] = future
        try:
            try:
                await self.send(request)
            except (RuntimeError, WebSocketDisconnect) as e:
                # The socket closed under the send
                raise ConnectionError(f'the engine connection closed: {e}') from e
            return await asyncio.wait_for(future, timeout)
        finally:
            self._pending.pop(request['seq'], None)

    def fail_pending(self, error: Exception) -> None:
        """Fail every request still waiting for a response.

        Args:
            error: The exception each waiter receives.
        """
        pending, self._pending = self._pending, {}
        for future in pending.values():
            if not future.done():
                future.set_exception(error)

    async def _wait_for_target(self) -> 'IServiceEndpoint':
        """Wait for the source node to bind ``state.target``, then return it.

        A client may open a pipe as soon as ``use()`` returns, while the source
        node is still starting and has not bound its target. This connection
        lives in the task's own process and cannot see the engine's task state,
        so it watches what it can see: it stops at once when the connection is
        closing or the task is being cancelled, and otherwise gives up after
        ``CONST_DATA_OPEN_TARGET_WAIT`` seconds (the task's ready time). Every
        waiter polls on its own, so none holds a lock or a pipe slot.

        Returns:
            IServiceEndpoint: The bound source target.

        Raises:
            RuntimeError: The connection closed or the task was cancelled while
                waiting, or no source bound a target within the wait.
        """
        deadline = time.monotonic() + CONST_DATA_OPEN_TARGET_WAIT
        while True:
            target = self._target
            if target is not None:
                return target
            if self._shutdown_event.is_set() or isCancelled():
                raise RuntimeError(
                    'The task stopped before its source node was ready, so the data operation was dropped.'
                )
            if time.monotonic() >= deadline:
                break
            await asyncio.sleep(0.05)
        raise RuntimeError(
            f'The pipeline source did not become ready within {CONST_DATA_OPEN_TARGET_WAIT:g} seconds, '
            'so the data operation was dropped. Check that the pipeline has a source node that accepts data '
            '(for example webhook, chat or dropper) and that it started without errors.'
        )

    async def _ensure_pipe_sem(self) -> asyncio.Semaphore:
        """Lazy-init `_thread_count` + `_pipe_sem` once `state.target` is bound.

        Folds two concerns:

        1. The wait for the source node to bind `state.target`, which can
           trail a client's first open (see :pyfunc:`_wait_for_target`).
        2. The semaphore size: read `target.taskConfig['threadCount']`
           once the target is bound, because it is not available when the
           connection is created.

        Idempotent. The lock guards against concurrent first-`_open`
        calls on the same connection racing to init the semaphore.

        Returns:
            asyncio.Semaphore: The semaphore limiting concurrent pipes.

        Raises:
            RuntimeError: No source bound a target; see :pyfunc:`_wait_for_target`.
        """
        if self._pipe_sem is not None:
            return self._pipe_sem
        # Outside the lock, so concurrent opens wait side by side
        target = await self._wait_for_target()
        async with self._pipe_sem_init_lock:
            if self._pipe_sem is not None:  # double-check after acquiring lock
                return self._pipe_sem
            self._thread_count = target.taskConfig.get('threadCount', 4)
            self._pipe_sem = asyncio.Semaphore(self._thread_count)
            self.debug_message(f'Initialized pipe semaphore: max {self._thread_count} concurrent pipes')
            _size_worker_pool(asyncio.get_running_loop(), self._thread_count)
            return self._pipe_sem

    @property
    def _target(self) -> Optional['IServiceEndpoint']:
        """Read the source target lazily — never snapshot at connection time."""
        return self._server._target

    def _require_target(self) -> 'IServiceEndpoint':
        """Return the registered source target, or raise a controlled error.

        Returns:
            The registered ``IServiceEndpoint`` target.

        Raises:
            RuntimeError: If no source node has registered a target.
        """
        if self._target is None:
            raise RuntimeError(
                'Data operation requires a registered source target, but none is set. '
                'This pipeline has no source node (e.g., agentic pipeline); '
                'data-bearing operations are not supported. Process-scope DAP '
                'commands such as rrext_cprofile_* are unaffected.'
            )
        return self._target

    async def disconnect(self):
        """
        Disconnect and clean up all resources.

        This method stops all background tasks and cleans up pipes. A pipe
        still open here is put back failed and cancelled (``_abandon``):
        nobody is left to close it, so no node's close hook may commit what
        it holds and no node's flush may produce output for it.
        """
        # Release the cProfile session this connection started (a control's, or the engine's PROFILE_OWNER)
        profiler.release(self._profile_owner or PROFILE_OWNER)
        self._profile_owner = None

        # Signal shutdown to monitoring task
        self._shutdown_event.set()

        # Wait for monitoring task to complete
        if self._monitor_task and not self._monitor_task.done():
            await self._monitor_task

        # Clean up any remaining pipes
        for pipe_id in list(self._pipe_map.keys()):
            # Take the binding out of the map, so no frame reaches it from here on
            self.debug_message(f'Cleaning up remaining pipe {pipe_id} during disconnect')
            conn_pipe = self._pop_binding(pipe_id)
            if conn_pipe:
                # Nobody is left to close it: failed and cancelled before
                # putPipe closes it, so no node flushes or commits it, and
                # counted failed
                self._abandon(conn_pipe, ConnectionError('the data connection closed'))
                await asyncio.to_thread(self._cleanup_pipe, conn_pipe)

                # Release semaphore for remaining pipe if it was acquired
                if conn_pipe.semaphore_acquired:
                    self._pipe_sem.release()
                    self.debug_message(f'Released semaphore for remaining pipe {pipe_id}')

    def _determine_lane(self, mime_type: str, pipe_instance: IServiceFilterPipe) -> str:
        """
        Determine the appropriate data lane based on MIME type and available listeners.

        Args:
            mime_type: MIME type of the content. Can be a standard MIME type or
                      a special 'lane/*' format to directly target a specific lane
                      (e.g., 'lane/text', 'lane/questions', 'lane/documents').
                      Parameters after the type (``; charset=...``) never
                      take part in routing: only the text decoder reads them.
            pipe_instance: The pipe instance to check for available listeners
        """
        # The type without its parameters (a declared charset is the text decoder's alone), and its
        # lowercase form, which every comparison below reads
        mime_bare = mime_type.split(';', 1)[0].strip()
        mime_base = mime_bare.lower()

        # Direct lane specification: 'lane/{lane_name}' bypasses MIME type detection
        # This allows callers to directly target a specific lane (useful for testing)
        if mime_base.startswith('lane/'):
            return mime_bare[5:]  # Extract lane name after 'lane/', as the caller wrote it

        # Get the listeners on this pipe
        listeners = pipe_instance.getListeners()

        # If this is rocketlib tag data, we can send it out directly on the tag lane
        if mime_base == 'application/rocketlib-tag':
            return 'tag'

        # If this is question and we have a question listener
        elif mime_base.startswith('application/rocketride-question') and 'questions' in listeners:
            return 'questions'

        # If this is json content and we have a json listener
        elif mime_base == 'application/json' and 'json' in listeners:
            return 'json'

        # If this is text content and we have a text listener
        elif mime_base.startswith('text/') and 'text' in listeners:
            return 'text'

        # If this is structured text (JSON, XML, ...) that would otherwise reach
        # nobody: no reader on its own lane and none on raw (tags, e.g. parse),
        # but a text listener. A question keeps its own path.
        elif (
            is_text_format(mime_base)
            and not mime_base.startswith('application/rocketride-question')
            and 'text' in listeners
            and 'tags' not in listeners
        ):
            return 'text'

        # If this is image content and we have an image listener
        elif mime_base.startswith('image/') and 'image' in listeners:
            return 'image'

        # If this is video content and we have a video listener
        elif mime_base.startswith('video/') and 'video' in listeners:
            return 'video'

        # If this is audio content and we have an audio listener
        elif mime_base.startswith('audio/') and 'audio' in listeners:
            return 'audio'

        # It is either an unrecognized type or no listener is available, so we
        # send it to the data lane - which requires us to encode it in tagged format
        # and output it to the data lane
        else:
            return 'raw'

    def _warn_on_unconsumed_lane(self, mime_type: str, lane: str, pipe_instance: IServiceFilterPipe):
        """
        Warn when the chosen lane has no consumer, so the data reaches nothing.

        A lane that no component reads is not an error — a source may legitimately
        offer several lanes while the pipeline wires up one. What is never intended
        is *this* object landing on one of the unread ones: it is accepted, counted
        as completed and answered with status OK, yet no component ever sees it.
        The warning is the only signal that separates that outcome from a real one.

        Args:
            mime_type (str): MIME type the sender supplied, as received.
            lane (str): Lane chosen for it by :pyfunc:`_determine_lane`.
            pipe_instance (IServiceFilterPipe): Pipe the data would be written to.

        Returns:
            None
        """
        method = LANE_BINDER_METHODS.get(lane, lane)
        if pipe_instance.hasListener(method):
            return

        data_lanes = set(pipe_instance.getListeners()) - LANE_LIFECYCLE_METHODS
        consumed = ', '.join(sorted(data_lanes)) or 'none'
        warning(
            f'Data sent as "{mime_type}" went to the "{lane}" lane, which no component in this '
            f'pipeline reads, so nothing received it. Lanes this pipeline reads: {consumed}. '
            'Send a Content-Type that maps to one of those instead.'
        )

    def _begin(self, pipe_conn: DataConnPipe):
        """
        Begin the pipe data transfer.
        """
        pipe = pipe_conn.pipe
        lane = pipe_conn.lane
        mime_type = pipe_conn.mime_type

        # Handle different lane types with appropriate initialization
        # Each lane type requires specific setup for data streaming
        # ONE UPLOAD AS ONE STREAM, so its number is 0 and its name is the
        # object's - a receiver reads that off the current object. The size is
        # the one the caller declared for this pipe (None when it declared
        # none, and then the key is omitted rather than guessed): the engine
        # fills it from the object today, and when that injection goes, a
        # stream with no declared size is one whose delivery nothing can
        # check. `origin` is `ingested` because the bytes come from outside.
        size = pipe_conn.size
        if lane == 'audio':
            pipe.writeAudio(
                AVI_ACTION.BEGIN,
                mime_type,
                description_to_payload(size=size, source_mime=mime_type, origin='ingested', stream_index=0),
            )
        elif lane == 'video':
            pipe.writeVideo(
                AVI_ACTION.BEGIN,
                mime_type,
                description_to_payload(size=size, source_mime=mime_type, origin='ingested', stream_index=0),
            )
        elif lane == 'image':
            pipe.writeImage(
                AVI_ACTION.BEGIN,
                mime_type,
                description_to_payload(size=size, source_mime=mime_type, origin='ingested', stream_index=0),
            )
        elif lane == 'raw':
            # Initialize data stream with structured tags
            # Begin object and stream tags for structured data processing
            pipe.writeTagBeginObject()
            pipe.writeTagBeginStream()
        else:
            # Other lanes don't need framing
            pass

    def _end(self, pipe_conn: DataConnPipe):
        """
        End the pipe data transfer.
        """
        pipe = pipe_conn.pipe
        lane = pipe_conn.lane
        mime_type = pipe_conn.mime_type

        # Handle different lane types with appropriate finalization
        # Each lane type requires specific cleanup and finalization
        if lane == 'audio':
            # Finalize audio stream with END action and MIME type
            # This completes audio processing for this pipe
            pipe.writeAudio(AVI_ACTION.END, mime_type)

        elif lane == 'video':
            # Finalize video stream with END action and MIME type
            # This completes video processing for this pipe
            pipe.writeVideo(AVI_ACTION.END, mime_type)

        elif lane == 'image':
            # Finalize image stream with END action and MIME type
            # This completes image processing for this pipe
            pipe.writeImage(AVI_ACTION.END, mime_type)

        elif lane == 'raw':
            # Finalize data stream with structured end tags
            # Close stream and object tags for structured data
            pipe.writeTagEndStream()
            pipe.writeTagEndObject()

        elif lane == 'text':
            # _close has normally written the text already; this covers any
            # other path that ends a text pipe. Idempotent.
            self._flush_text(pipe_conn)

        else:
            # Other lanes don't need framing
            pass

    def _pop_binding(self, pipe_id: int) -> Optional[DataConnPipe]:
        """
        Remove a binding from the pipe map and from the request-id index, in one step.

        Runs on the event loop with nothing in between, while the binding still
        holds its slot: no replacement for the same request id can exist yet, so
        the index entry retired here is necessarily this binding's. The old
        ``_cleanup_pipe`` comparison by slot id could outlive a replacement that
        reused the slot and delete the replacement's entry.

        Args:
            pipe_id: The slot of the binding to remove.

        Returns:
            The binding, or None when the slot was not open.
        """
        conn_pipe = self._pipe_map.pop(pipe_id, None)
        if conn_pipe is not None and conn_pipe.correlation_id:
            self._open_by_correlation.pop(conn_pipe.correlation_id, None)
        return conn_pipe

    def _binding_for(self, pipe_id: Any, args: Dict[str, Any], verb: str, *, closing: bool = False) -> DataConnPipe:
        """
        The open binding a write/close/tool frame names, checked against the frame's request.

        A slot is the engine's own number and is reused: a binding this
        connection reaped idle (``_monitor_pipes``) leaves the slot free for
        another control's open on the same engine, while the first control's
        record still names it. The server stamps every frame with its request's
        ``correlationId`` (``_caller``, plan 5.3), so a frame whose request is
        not the one the slot was opened for is refused here instead of
        operating on another request's pipe (plan 3.1 P1). A binding the
        engine opened itself carries no request id and is not checked.

        Args:
            pipe_id: The slot the frame names.
            args: The frame's arguments (``_caller`` as the server stamped it).
            verb: The frame's verb, for the message.
            closing: Also accept a binding whose close is in flight. Only
                cancel asks for it: a text body's work runs inside its close
                (see ``_flush_text``), and the request must stay cancellable
                for as long as it runs.

        Returns:
            The binding on that slot.

        Raises:
            PipeReclaimed: The frame's own pipe sat idle and was taken back.
            ValueError: The slot is not open, or is open for another request.
        """
        conn_pipe = self._pipe_map.get(pipe_id, None)
        if not conn_pipe and closing:
            conn_pipe = self._closing.get(pipe_id, None)
        caller = args.get('_caller')
        expected = caller.get('correlationId') if isinstance(caller, dict) else None
        # The request's own pipe was reaped: its slot is empty, or already another request's
        if expected in self._reclaimed and not (conn_pipe and conn_pipe.correlation_id == expected):
            raise PipeReclaimed(f'{verb} pipe with id {pipe_id} not found: it sat idle and the server took it back')
        if not conn_pipe:
            raise ValueError(f'{verb} pipe with id {pipe_id} not found')
        if expected and conn_pipe.correlation_id and expected != conn_pipe.correlation_id:
            raise ValueError(f'{verb} pipe with id {pipe_id} is open for another request')
        return conn_pipe

    async def _reclaim_settled(self, args: Dict[str, Any]) -> None:
        """
        Wait until the pipe of this frame's request is put back, when the idle reaper is taking it.

        ``PIPE_RECLAIMED`` tells the client that what the pipe held has ended
        (a database transaction, rolled back). That is so once the nodes'
        ``endInstance`` ran, which the reaper does in a thread.

        Args:
            args: The frame's arguments (``_caller`` as the server stamped it).
        """
        caller = args.get('_caller')
        put_back = self._reclaimed.get(caller.get('correlationId')) if isinstance(caller, dict) else None
        if put_back is not None:
            await put_back.wait()

    @staticmethod
    def _record_hold(hold_started: Optional[float], bytes_in: int, trace_id: Optional[int] = None) -> None:
        """
        Book one binding's hold time and bytes to its request tree, close the tree, and flush a snapshot (plan 8.1, 8.2).

        The billing period IS the pipe hold: the clock started after the
        semaphore admitted the binding (admission wait is never billed) and
        stops here, at putPipe. Occupancy, never contention: the model
        server's queue wait the request sat through is subtracted (P29).
        Metric names are STABLE (``hold_time`` in ms, ``bytes_in``); the
        request identity is the tree's bucket, never the key. The snapshot
        goes out NOW, so a subprocess killed before the next object end does
        not lose the hold.

        Args:
            hold_started: ``perf_counter`` at getPipe, or None when no pipe was taken.
            bytes_in: Bytes the binding received.
            trace_id: The engine's bare traceId of the binding's tree, when known.
        """
        # Step 1: no pipe was taken (the open failed before getPipe): nothing to bill
        if hold_started is None:
            return
        # The request's pipe is back (or its putPipe failed): the engine no
        # longer holds it for a request (R106)
        _REQUEST_PIPES.returned()
        # Step 2: the hold in milliseconds, less the queue wait the model
        # server reported inside this request, as a TIMER (float ms is what
        # bills against a metrics_conversions rate row); bytes as a counter;
        # both booked to the tree, which is final from here
        held_ms = (time.perf_counter() - hold_started) * 1000
        if trace_id is not None:
            held_ms = max(0.0, held_ms - _metrics._trace_timer(trace_id, 'gpu_queue_wait'))
        previous = _metrics._set_current_trace(trace_id)
        try:
            _metrics._add_engine_time({'hold_time': held_ms})
            if bytes_in:
                _metrics._count_engine('bytes_in', int(bytes_in))
        finally:
            _metrics._set_current_trace(previous)
        if trace_id is not None:
            # The tree's binding ends with it: work that outlives the request
            # names none (R396), a thread its steps
            # started included
            ended = _TRACE_BINDINGS.pop(trace_id, None)
            if ended:
                _release_step_binding(ended)
            # A pool item the request never put back goes back now: its
            # processes would otherwise hold the tree open for good. The tree
            # closes whatever the put-back does
            try:
                _HELD.request_ended(trace_id)
            finally:
                _metrics._close_trace(trace_id)
        # Step 3: flush the cumulative snapshot through the >MET* protocol now,
        # not at the next object end (the engine reads it from metrics, R389)
        _monitor()

    @staticmethod
    def _exec_request(trace_id: Optional[int], work: Callable[[], Any]) -> Any:
        """
        Run one step of a request (a write, a text flush, a close, a tool call) bound to its request tree.

        Everything the step books into ``metrics`` (hold time, model
        timings, counters) lands in that tree's bucket as well as the
        engine's totals. The step's own CPU, read from this thread's CPU
        clock, is booked as ``cpu_thread`` as it is used: the step is a frame
        of its request on this thread (``rocketlib.process._THREADS``), so
        every snapshot carries what it used so far, and a step that runs for
        minutes weighs in each window's split, not only in the one after it
        ends. The clock stands still while the thread waits (on a provider, a
        lock, a child process), so waiting books nothing. A node global built
        or ended inside the step (``beginGlobal``, ``endGlobal``) runs as
        engine work, a frame of no request (``rocketlib.process._engine_work``):
        it serves every control that shares it, so its CPU is not the step's.
        Pool threads are reused, so the binding is always restored. The step
        also marks its thread (``_metrics._begin_step``): work it runs in a
        context of its own on this thread is still the request's (R389).

        Args:
            trace_id: The engine's bare traceId of the binding's tree.
            work: The step's synchronous work.

        Returns:
            Whatever ``work`` returns.
        """
        step = _metrics._begin_step(trace_id)
        frame = _THREADS.begin(trace_id)
        try:
            # The engine work the step triggers names the step's binding (R396)
            with _step_binding(_TRACE_BINDINGS.get(trace_id, '') if trace_id is not None else ''):
                return work()
        finally:
            _THREADS.end(frame)
            _metrics._end_step(step)

    @staticmethod
    def _in_binding(binding: str, fn: Callable[..., Any], *args: Any) -> Any:
        """
        Run one request step (on a worker thread) with its binding current from its first line (R396).

        An open, or a tool call on a borrowed pipe, takes its pipe first, and
        taking it may build node globals (``beginGlobal``, engine work with no
        request current yet): they name the request that triggered them.

        Args:
            binding: The step's binding (its caller's ``correlationId``).
            fn: The step's synchronous work.
            *args: Its arguments.

        Returns:
            Whatever ``fn`` returns.
        """
        with _step_binding(binding):
            return fn(*args)

    def _write_text(self, conn_pipe: DataConnPipe, data: bytes) -> None:
        """
        Decode one text-lane chunk and keep it until the body is complete.

        The text lane gets the body as ONE text (see _flush_text): a node such as
        `question` turns every writeText into its own question, so a body that
        arrives in two chunks would otherwise become two half-questions. The
        decoder decodes in the charset the sender declared with the MIME type
        (``text/plain; charset=ISO-8859-1``), UTF-8 when it declared none; it keeps
        a character split between chunks intact, and invalid bytes still fail
        this write. A charset name Python does not know at all is read as
        UTF-8; a codec Python knows that is no plain text charset (``zlib``,
        ``base64``, ``unicode_escape``, ...: see text_decoder) fails the first
        write, naming it (LookupError).

        A body larger than TEXT_LANE_HOLD_BYTES is not held whole: the chunk that
        crosses the limit writes everything held so far, and each later chunk is
        written as it arrives.

        Args:
            conn_pipe: The pipe being written. Holds the decoder and the text so far.
            data: The raw bytes of this chunk.

        Raises:
            UnicodeDecodeError: The chunk holds bytes that are invalid in the body's charset.
            LookupError: The charset the MIME type declares is a codec Python knows that is not a text charset.
        """
        if conn_pipe.text_decoder is None:
            # The charset the sender declared with the type, else UTF-8: a body is decoded the way it was encoded
            conn_pipe.text_decoder = text_decoder(declared_charset(conn_pipe.mime_type) or 'utf-8')
            conn_pipe.text_parts = []
            conn_pipe.text_bytes = 0

        # The incremental decoder holds back the bytes of a character the chunk cuts, until the next chunk completes it
        text = conn_pipe.text_decoder.decode(data)
        conn_pipe.text_bytes += len(data)

        # Past the hold limit everything held goes out now, and later chunks as they arrive; below it the text waits
        if conn_pipe.text_bytes > TEXT_LANE_HOLD_BYTES:
            conn_pipe.text_parts.append(text)
            text = ''.join(conn_pipe.text_parts)
            conn_pipe.text_parts.clear()
            if text:
                conn_pipe.pipe.writeText(text)
        elif text:
            conn_pipe.text_parts.append(text)

    def _flush_text(self, conn_pipe: DataConnPipe) -> None:
        """
        Write the whole text-lane body as one text. Idempotent.

        A pipe whose write already failed has reported its error, so it writes
        nothing and raises nothing here. A request cancelled before its close
        (``pipe.cancel()``) drops the held body the same way: the binder would
        refuse it at the first node. What a body over ``TEXT_LANE_HOLD_BYTES``
        already sent on is not undone: that text reached the pipeline when the
        limit was crossed.

        This write is where a text request's pipeline work happens, so the
        caller runs it bound to the request tree (``_exec_request``) and keeps the
        binding reachable for cancel while it runs (``_closing``).

        Raises:
            UnicodeDecodeError: The body ends inside a character of its charset.
        """
        decoder = conn_pipe.text_decoder
        if decoder is None:
            return
        parts = conn_pipe.text_parts or []
        conn_pipe.text_decoder = None
        conn_pipe.text_parts = None
        if conn_pipe.has_failed or conn_pipe.cancelled:
            return
        try:
            parts.append(decoder.decode(b'', final=True))
        except UnicodeDecodeError as e:
            raise UnicodeDecodeError(
                e.encoding, e.object, e.start, e.end, 'the text body ends inside a character'
            ) from e
        text = ''.join(parts)
        if text:
            conn_pipe.pipe.writeText(text)

    def _close_cancelled(self, conn_pipe: DataConnPipe) -> None:
        """
        Close the object of a cancelled request without finishing it (runs in a worker thread).

        The caller withdrew the request, so nothing it left behind is the
        object. The text the lane still holds is dropped, never written, and
        the END framing that tells the pipeline a stream is whole is not sent.
        The object is marked failed with ``Ec.Cancelled`` before it closes:
        a node that commits what it holds when its object closes (a media lane
        settling a stream its producer never ended, a store writing a
        buffered object) stands down for a failed object, and the binder
        refuses whatever a node's close-time hook sends down a lane. The
        engine pipe's close still runs, as putPipe would run it otherwise:
        its flush pass is refused for the cancelled request, so no node
        flushes, and its close pass runs on every node, so each releases
        what it holds.

        Args:
            conn_pipe: The binding being closed, its request cancelled.
        """
        # Step 1: drop the held text body unread, so no lane ever receives it
        conn_pipe.text_decoder = None
        conn_pipe.text_parts = None

        # Step 2: the object did not complete. Marked before the close, so a
        # node finishing its object there sees it failed; an error the
        # pipeline already recorded (the binder refusing a write) is kept
        entry = conn_pipe.entry
        if entry is not None and not entry.objectFailed:
            entry.completionCode(Ec.Cancelled, 'Pipeline request cancelled')

        # Step 3: end the object on every node, for its release only. The
        # engine answers a cancelled request's close with Ec.Cancelled (its
        # flush pass was refused), which is what this close expects. Any
        # other error from a hook fails a request that is already over, so
        # it is logged and the close still answers as cancelled
        try:
            conn_pipe.pipe.close()
        except Exception as e:
            if getattr(e, 'code', None) != int(Ec.Cancelled):
                self.debug_message(f'Error closing the cancelled pipe {conn_pipe.pipe_id}: {e}')

        # Step 4: the binding is closed, and it ends counted failed (_cleanup_pipe)
        conn_pipe.has_failed = True
        conn_pipe.is_open = False

    @staticmethod
    def _fail_unfinished(conn_pipe: DataConnPipe, error: BaseException) -> None:
        """
        Fail an object that goes back to the engine without being handed to the pipeline's close.

        Three ways get here: a close that failed before the hand-off, a
        pipe the idle reaper reclaims (``_monitor_pipes``), and a pipe still
        open when the connection goes (``disconnect``). None of them reaches
        the object's result, yet putPipe still closes the object it finds
        open, and the nodes' close hooks run there. Failed first, the object
        is not committed by them (a store's upload, a file written, a media
        stream settled): it is partial, or the caller was told it failed, so
        a retry does not leave a second object. An error the pipeline
        already recorded (a node's own failure, the binder's refusal) is kept.

        Args:
            conn_pipe: The binding whose object goes back unfinished.
            error: Why it does, for the object's message.
        """
        # Step 1: nothing to fail when the binding holds no object, or the
        # pipeline's own error already failed it: that first error stands
        entry = conn_pipe.entry
        if entry is None or entry.objectFailed:
            return

        # Step 2: mark it before putPipe closes it, the engine's signal to
        # the nodes not to finish a failed object
        entry.completionCode(Ec.Failed, f'The object was not closed: {error}')

    def _abandon(self, conn_pipe: DataConnPipe, error: BaseException) -> None:
        """
        Fail and cancel a binding nobody will close, before it goes back to the engine.

        The two exits with nobody left to answer, the idle reaper
        (``_monitor_pipes``) and the connection going (``disconnect``), put
        the pipe back without a close. putPipe still closes the object it
        finds open, and a FAILED object still gets the nodes' flush pass,
        where a node finishes its output (a summary's LLM call, a webhook).
        A CANCELLED request does not: the engine skips the flush pass, and
        the close pass still runs on every node, so each releases what it
        holds and none produces output nobody will receive.

        Args:
            conn_pipe: The binding taken out of the map.
            error: Why nobody will close it, for the object's message.
        """
        # Step 1: an open object is partial: failed first, so no node's close hook commits it; a
        # stream's waiting writes are answered with the same failure, since no close will answer them
        self._stream_fail(conn_pipe, error)
        if conn_pipe.is_open:
            self._fail_unfinished(conn_pipe, error)

        # Step 2: the request cancelled, so the engine skips the flush pass.
        # Refused only once the engine's close pass has begun, when no flush
        # is left to skip
        if conn_pipe.pipe is not None and not conn_pipe.pipe.cancel():
            self.debug_message(f'Pipe {conn_pipe.pipe_id}: its close had begun; nothing left to cancel')

        # Step 3: the binding ends counted failed (_cleanup_pipe)
        conn_pipe.has_failed = True

    @staticmethod
    def _put_back(target: 'IServiceEndpoint', pipe: Any, trace_id: Optional[int]) -> None:
        """
        Return a pipe to the endpoint, booking the work putPipe runs to the request the pipe served.

        putPipe closes an object still open on the pipe (a close that failed
        before its hand-off, an idle reap, a disconnect), so the nodes' close
        hooks run there, and it ends the binding on every node
        (``endInstance``). That is the request's own work, so it runs bound
        to the request's tree as one of its steps (``_exec_request``). The
        caller books the hold after this returns, and the hold closes the
        tree, so the CPU lands before it does. A pipe whose tree is not known
        goes back unbound: there is no request to book it to.

        Args:
            target: The endpoint the pipe came from.
            pipe: The engine pipe to return.
            trace_id: The engine's bare traceId of the tree the pipe served,
                read before the pipe goes back (the slot may be re-stamped at
                once), or None.
        """
        if trace_id is None:
            target.putPipe(pipe)
            return
        DataConn._exec_request(trace_id, lambda: target.putPipe(pipe))

    def _cleanup_pipe(self, conn_pipe: DataConnPipe) -> None:
        """
        Execute synchronous pipe cleanup (runs in thread, no async semaphore operations).

        This method handles the complete cleanup of a pipe including:
        1. Monitoring metrics reporting
        2. Returning the pipe to the endpoint (which closes an object still
           open, ends the binding's instances and drops its caller context),
           its work booked to the request (``_put_back``), and booking its hold

        Note: Semaphore release is handled by the caller in async context.

        Args:
            conn_pipe: The DataConnPipe instance to clean up
        """
        try:
            # Figure out if the size was specified, or we use the written size
            if conn_pipe.size is not None:
                size = conn_pipe.size
            else:
                size = conn_pipe.written

            # Signal monitoring; a count that cannot be reported never keeps the pipe from going back
            try:
                if conn_pipe.has_failed:
                    monitorFailed(size)
                else:
                    monitorCompleted(size)
            except Exception as e:
                self.debug_message(f'Error reporting pipe {conn_pipe.pipe_id} to the monitor: {e}')

            # Return pipe to the endpoint for reuse, its close work booked to
            # the request; the hold ends here, and its snapshot goes out
            # outside the request's step. A put-back that fails (a
            # node's endInstance raising) still ends the request: its hold
            # is booked, its pool items go back and its tree closes
            if conn_pipe.pipe:
                try:
                    # Inside the try: a target already gone (the endpoint torn
                    # down) leaves no endpoint to put the pipe back into, but
                    # the hold is still booked, the request's held-pipe count
                    # released and its tree closed below
                    target = self._require_target()
                    self._put_back(target, conn_pipe.pipe, conn_pipe.trace_id)
                    self.debug_message(f'Returned pipe {conn_pipe.pipe_id} to endpoint')
                finally:
                    self._record_hold(conn_pipe.hold_started, conn_pipe.written, conn_pipe.trace_id)

            # Release the entry
            if conn_pipe.entry:
                conn_pipe.entry = None

        except Exception as e:
            # Log cleanup errors but don't re-raise to avoid masking original errors
            self.debug_message(f'Error during pipe cleanup for pipe {conn_pipe.pipe_id}: {e}')

    def _reset_pipe_activity(self, conn_pipe: DataConnPipe) -> None:
        """
        Reset the activity timer for a pipe when it's being used.

        This is called during write and close operations to prevent
        the pipe from being considered a zombie.

        Args:
            conn_pipe: The DataConnPipe instance to reset activity for
        """
        conn_pipe.last_activity_time = time.time()
        self.debug_message(f'Reset activity timer for pipe {conn_pipe.pipe_id}')

    async def _monitor_pipes(self):
        """
        Background task to clean up zombie pipes that haven't been used in 60 seconds.

        This prevents semaphore leaks when clients don't call close() and
        also handles zombie pipes that are opened but never used.
        A pipe is considered a zombie if it hasn't had any write or close activity
        for 60 seconds since its last activity. A zombie is failed and
        cancelled before the pipe goes back (``_abandon``): its client never
        closed it, so no node's close hook may commit what it holds and no
        node's flush may produce output for it.
        """
        while not self._shutdown_event.is_set():
            try:
                # Wait for shutdown event or timeout
                await asyncio.wait_for(self._shutdown_event.wait(), timeout=CONST_DATA_SHUTDOWN_TIMEOUT)
                if self._shutdown_event.is_set():
                    break
            except asyncio.TimeoutError:
                # Normal timeout, continue monitoring
                pass

            try:
                current_time = time.time()
                zombie_pipes = []

                # Find pipes that haven't been used in the timeout period
                for pipe_id, conn_pipe in list(self._pipe_map.items()):
                    # Skip pipes that are actively processing (e.g. long LLM calls)
                    if conn_pipe.in_use:
                        continue

                    time_since_last_activity = current_time - conn_pipe.last_activity_time

                    if time_since_last_activity > self._pipe_timeout:
                        zombie_pipes.append((pipe_id, time_since_last_activity))

                # Clean up zombie pipes
                for pipe_id, inactive_time in zombie_pipes:
                    # Take the binding out of the map, so no frame reaches it from here on
                    self.debug_message(
                        f'Cleaning up zombie pipe {pipe_id} after {inactive_time:.1f}s of inactivity (timeout: {self._pipe_timeout}s)'
                    )
                    conn_pipe = self._pop_binding(pipe_id)
                    if conn_pipe:
                        # A later frame of its request is answered PIPE_RECLAIMED, once the pipe is back
                        put_back = asyncio.Event()
                        if conn_pipe.correlation_id:
                            self._reclaimed[conn_pipe.correlation_id] = put_back
                            if len(self._reclaimed) > MAX_RECLAIMED_PIPES:
                                del self._reclaimed[next(iter(self._reclaimed))]
                        # Its client went quiet before closing it: failed and
                        # cancelled before putPipe closes it, so no node
                        # flushes or commits it, and counted failed
                        self._abandon(
                            conn_pipe,
                            TimeoutError(f'the pipe was idle for {inactive_time:.0f}s and was reclaimed'),
                        )
                        try:
                            await asyncio.to_thread(self._cleanup_pipe, conn_pipe)
                        finally:
                            put_back.set()

                        # Release semaphore for zombie pipe if it was acquired
                        if conn_pipe.semaphore_acquired:
                            self._pipe_sem.release()
                            self.debug_message(f'Released semaphore for zombie pipe {pipe_id}')

                # Log monitoring status if we have active pipes
                if self._pipe_map:
                    active_count = len(self._pipe_map)
                    self.debug_message(
                        f'Pipe monitor: {active_count} active pipes, cleaned {len(zombie_pipes)} zombies'
                    )

            except Exception as e:
                self.debug_message(f'Error in zombie pipe cleanup: {e}')

    async def on_rrext_process(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle extended data process commands for data operations.

        This method processes non-standard DAP commands that are specific to data
        pipeline operations. These commands extend the DAP protocol with data-specific
        functionality for managing data streams through processing pipelines.

        The method supports the following subcommands:
        - open: Initialize a new data pipe for processing
        - write: Write data to a specific lane of an active pipe (resets activity timer)
        - close: Close and finalize a pipe, returning processing results (resets activity timer)
        - cancel: Flag a pipe's request so its write unwinds at the next node boundary; with no pipeId, a
          one-frame request's, named by the correlationId the server stamped
        - tool: Invoke a @tool_function on a pipeline node (optionally using an open pipe)
        - release: End a control's IGlobals, every caller's, on every node (sent by the server only)

        Args:
            request (Dict[str, Any]): The extended command request containing:
                - arguments: Dict with subcommand and operation-specific parameters
                - subcommand: The specific data operation to perform

        Returns:
            Dict[str, Any]: Response containing operation results or error information; a failure that is a node
                that could not start for the request is answered, not raised, with ``failedStart``: ``{node, text}``

        Raises:
            ValueError: When required parameters are missing or invalid
            Exception: When pipe operations fail or system errors occur
            RequestCut: The engine was told to stop while the request ran, and it did not complete
        """
        # What fails while the engine ends is about the engine, never about the request. A failure that is a node
        # that could not start for the request names that node to the server, which tells its publisher
        caller = (request.get('arguments') or {}).get('_caller') or {}
        try:
            response = await self._run_subcommand(request)
        except Exception as exc:
            if isCancelled():
                raise RequestCut('The engine stopped') from exc
            failed_start = take_failed_start(caller.get('correlationId'), str(exc))
            if failed_start is None:
                raise
            return {**self.build_exception(request, exc), 'failedStart': failed_start}
        body = response.get('body') if isinstance(response, dict) else None
        if isinstance(body, dict) and 'error' in body:
            if isCancelled():
                raise RequestCut('The engine stopped')
            failed_start = take_failed_start(caller.get('correlationId'), body['error'])
            if failed_start is not None:
                return {**response, 'failedStart': failed_start}
        return response

    async def _run_subcommand(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Run the data operation the request names; see :meth:`on_rrext_process`."""
        # Extract arguments from the request for processing
        # All subcommands use the arguments structure for parameters
        args = request.get('arguments', {})

        # Get the subcommand to determine which operation to perform
        # This drives the routing to the appropriate handler function
        subcmd = args.get('subcommand', None)

        # A pipe being taken back is answered for once it is
        await self._reclaim_settled(args)

        # Route to the appropriate handler based on subcommand
        if subcmd == 'open':
            return await self._open(request, args)
        elif subcmd == 'write':
            return await self._write(request, args)
        elif subcmd == 'close':
            return await self._close(request, args)
        elif subcmd == 'process':
            return await self._process(request, args)
        elif subcmd == 'cancel':
            return await self._cancel(request, args)
        elif subcmd == 'tool':
            return await self._tool(request, args)
        elif subcmd == 'release':
            return await self._release(request, args)
        else:
            raise ValueError(f'Invalid subcommand {subcmd}')

    def _open_sync(
        self,
        obj: Any,
        mime_type: str,
        caller: Any,
        trace_level: Any,
        correlation_id: Optional[str],
        register: bool = True,
    ) -> 'DataConnPipe':
        """
        Take a pipe for a new request and open the object on it (runs in a worker thread).

        Args:
            obj: The object info the frame carried.
            mime_type: The MIME type of the data to come.
            caller: The frame's server-set ``_caller``.
            trace_level: The binding's trace level (the caller's).
            correlation_id: The server-minted request id, or None.
            register: Whether the pipe goes into the pipe map, where a later frame (write, close, cancel)
                and the zombie sweep find it. False for a one-frame request, which owns its pipe to the end.

        Returns:
            The open pipe.
        """
        pipe_instance = None
        hold_started = None
        frame = None  # the thread's frame of the binding's request tree, once it works for it (_THREADS)
        step = None  # the step's mark on this thread (_metrics._begin_step)
        entry = None
        open_started = False
        open_completed = False

        try:
            # Create an entry object from the provided object metadata
            entry = getObject(obj=obj)

            # The type the data was declared with, its charset included, rides on the object: a parser that reads
            # the raw bytes (parse, on the tags lane) takes it as its hint for the type and the charset, which a
            # text of plain ASCII bytes cannot show
            if mime_type:
                entry.mimeType = mime_type

            # Get a pipe from the target endpoint: the hold starts here,
            # after admission (plan 8.1), with the caller stamped on it.
            # The credit gate inside getPipe asks about THIS caller's
            # paying unit (plan 8.3), named for the thread beforehand
            hold_started = time.perf_counter()
            set_pending_caller(caller)
            # Held for a request from before getPipe until the hold
            # is booked after putPipe (_record_hold), R106
            _REQUEST_PIPES.taking()
            try:
                # The caller is named to getPipe, which stamps it on the
                # pipe as it hands it out: this opens a new request tree,
                # so there is no parent to carry one from
                pipe_instance = self._require_target().getPipe(trace_level, caller=caller, **_tree_number(caller))
            except BaseException:
                _REQUEST_PIPES.returned()
                raise
            finally:
                set_pending_caller(None)
            self.debug_message(f'Allocated pipe {pipe_instance.pipeId} from endpoint')

            # Get the ids and determine the lane; from here the thread
            # works for this binding's request tree (plan 8.2)
            pipe_id = pipe_instance.pipeId
            trace_id = pipe_instance.traceId
            # The tree's binding, before any node code of the request
            # runs: the binding its work names (R396)
            _bind_trace(trace_id, caller)
            step = _metrics._begin_step(trace_id)
            frame = _THREADS.begin(trace_id)
            lane = self._determine_lane(mime_type, pipe_instance)
            self._warn_on_unconsumed_lane(mime_type, lane, pipe_instance)

            # Open the object for processing
            open_started = True
            pipe_instance.open(entry)
            open_completed = True

            # Create and store the DataConnPipe instance
            current_time = time.time()
            conn_pipe = DataConnPipe(
                pipe_id=pipe_id,
                pipe=pipe_instance,
                mime_type=mime_type,
                lane=lane,
                is_open=True,
                has_failed=False,
                size=entry.size if entry.hasSize else None,
                written=0,
                entry=entry,
                semaphore_acquired=True,  # Mark as having semaphore
                created_time=current_time,
                last_activity_time=current_time,  # Initialize activity timer
                trace_id=trace_id,
                correlation_id=correlation_id,
                caller=caller,
                hold_started=hold_started,
            )

            # Begin the pipe
            self._begin(conn_pipe)

            # Store in pipe map (and by its request id, for the idempotent open). A one-frame request
            # (_process) keeps its pipe to itself: no later frame names it, so it is in no map
            if register:
                self._pipe_map[pipe_id] = conn_pipe
                if correlation_id is not None:
                    self._open_by_correlation[correlation_id] = pipe_id
                    self._reclaimed.pop(correlation_id, None)

            self.debug_message(
                f'Successfully opened pipe {pipe_id} with lane {lane}, zombie timeout: {self._pipe_timeout}s'
            )

            return conn_pipe

        except BaseException as exc:
            # Clean up pipe if allocated. The pipe was HELD from getPipe
            # to here, so the failed open books its hold like any other
            # (plan 8.1); a failure before the pipe was taken bills nothing.
            # BaseException: a cancellation (or SystemExit) from node code
            # must not leak the pipe and leave the held-pipe count up (R106)
            if pipe_instance:
                # Count the failed request and close any trace opened by pipe.open()
                # before putPipe clears the pipe's binding/traceId (R15-C11-01-b2).
                try:
                    size = entry.size if entry is not None and getattr(entry, 'hasSize', False) else 0
                    monitorFailed(size)
                except Exception:
                    pass
                if open_started:
                    if not open_completed:
                        try:
                            file_name = getattr(entry, 'fileName', None)
                            obj_name = obj.get('name') if isinstance(obj, dict) else None
                            entry_name = getattr(entry, 'name', None)
                            doc_name = (
                                (file_name if isinstance(file_name, str) and file_name else None)
                                or (obj_name if isinstance(obj_name, str) and obj_name else None)
                                or (entry_name if isinstance(entry_name, str) and entry_name else None)
                                or 'request'
                            )
                            pipe_instance.emitTrace(
                                'END',
                                _traceComponent(doc_name),
                                {'result': 'error', 'error': str(exc)},
                            )
                        except Exception:
                            pass
                    if isinstance(exc, Exception):
                        try:
                            monitorError(str(exc))
                        except Exception:
                            pass
                # Read before putPipe: the slot may be re-stamped by
                # another binding the moment it is back in the pool
                try:
                    failed_trace_id = pipe_instance.traceId
                except Exception:
                    failed_trace_id = None
                try:
                    failed_pipe_id = pipe_instance.pipeId
                except Exception:
                    failed_pipe_id = None
                try:
                    self._require_target().putPipe(pipe_instance)
                    self.debug_message(f'Returned pipe {failed_pipe_id} due to error')
                except Exception as cleanup_error:
                    self.debug_message(f'Error returning pipe during cleanup: {cleanup_error}')
                # The step's CPU goes to the tree before the hold closes it
                if frame is not None:
                    _THREADS.end(frame)
                    frame = None
                self._record_hold(hold_started, 0, failed_trace_id)
            raise
        finally:
            if frame is not None:
                _THREADS.end(frame)
            if step is not None:
                _metrics._end_step(step)
            _metrics._set_current_trace(None)

    def _write_sync(self, conn_pipe: DataConnPipe, data: Optional[bytes]) -> None:
        """Write this request's data to the pipe on its lane (runs in a worker thread).

        Args:
            conn_pipe: The request's open pipe.
            data: The frame's data.

        Raises:
            ValueError: The request has no data, the lane is unknown, or the data does not parse for its lane.
            UnicodeDecodeError: Text-lane data is not valid in its declared charset (UTF-8 when none is declared).
            LookupError: The text lane's declared charset is a codec Python knows that is not a text charset
                (text_decoder); a name Python does not know is read as UTF-8.
        """
        # Get the data to write
        if data is None:
            raise ValueError('No data specified')

        try:
            # Reset activity timer since pipe is being used
            self._reset_pipe_activity(conn_pipe)

            # Get pipe properties
            pipe = conn_pipe.pipe
            lane = conn_pipe.lane
            mime_type = conn_pipe.mime_type

            # Add to the written bytes count
            conn_pipe.written += len(data)

            # Handle different lane types with appropriate data writing
            if lane == 'text':
                self._write_text(conn_pipe, data)

            elif lane == 'json':
                # Only the parse is converted: an error from the write keeps
                # its code (the binder's Cancelled is recognised by the frame)
                try:
                    json_data = json.loads(data.decode('utf-8'))

                    # The lane carries one JSON container: IJson wraps an object
                    # or an array, and a bare number, string, boolean or null has
                    # nothing to wrap, so it is a bad body exactly as unparsable
                    # text is, refused before anything reaches the pipeline
                    if not isinstance(json_data, (dict, list)):
                        if json_data is None:
                            kind = 'null'
                        elif isinstance(json_data, bool):
                            kind = 'a boolean'
                        elif isinstance(json_data, str):
                            kind = 'a string'
                        else:
                            kind = 'a number'
                        raise ValueError(f'The json lane takes a JSON object or an array, not {kind}')
                except Exception as e:
                    raise ValueError(str(e))
                pipe.writeJson(IJson(json_data))

            elif lane == 'audio':
                pipe.writeAudio(AVI_ACTION.WRITE, mime_type, data)

            elif lane == 'video':
                pipe.writeVideo(AVI_ACTION.WRITE, mime_type, data)

            elif lane == 'image':
                pipe.writeImage(AVI_ACTION.WRITE, mime_type, data)

            elif lane == 'raw':
                pipe.writeTagData(data)

            elif lane == 'tag':
                pipe.writeTag(data)

            elif lane == 'questions':
                # The one place a sent Question is built: its inline media is stored in the caller's .tmp and
                # given by path before any node sees it, so no node, log or trace holds the bytes (question_of)
                question = question_of(data, conn_pipe.caller)
                pipe.writeQuestions(question)

            elif lane == 'documents':
                try:
                    doc_str = data.decode('utf-8')
                    doc_data = json.loads(doc_str)
                    # writeDocuments expects List[Doc], handle single or list
                    if isinstance(doc_data, list):
                        docs = [Doc.model_validate(d) for d in doc_data]
                    else:
                        docs = [Doc.model_validate(doc_data)]
                except Exception as e:
                    raise ValueError(str(e))
                pipe.writeDocuments(docs)

            elif lane == 'answers':
                try:
                    answer_str = data.decode('utf-8')
                    answer = Answer.model_validate_json(answer_str)
                except Exception as e:
                    raise ValueError(str(e))
                pipe.writeAnswers(answer)

            elif lane == 'classifications':
                try:
                    class_str = data.decode('utf-8')
                    class_data = json.loads(class_str)
                    # Expect: {classifications: {}, classificationPolicy: {}, classificationRules: {}}
                    classifications = class_data.get('classifications', {})
                    policy = class_data.get('classificationPolicy', {})
                    rules = class_data.get('classificationRules', {})
                except Exception as e:
                    raise ValueError(str(e))
                pipe.writeClassifications(classifications, policy, rules)

            else:
                raise ValueError(f'Invalid lane {lane}')

        except Exception as e:
            # Mark pipe as failed
            conn_pipe.has_failed = True
            # The OBJECT fails too, not only the binding: a write this server
            # refused (data that does not parse for its lane, bytes that are
            # not UTF-8) leaves an object that is not what the caller sent,
            # so the close answers with this error instead of a clean object.
            # A node's own error has already failed the object through the
            # engine and keeps it (the first error stands), and a cancelled
            # request is left to the cancel, which marks it itself
            entry = conn_pipe.entry
            if entry is not None and not conn_pipe.cancelled and not entry.objectFailed:
                entry.completionCode(Ec.Failed, f'The write was refused: {e}')
            self.debug_message(f'Error handling write request: {e}')
            raise

    def _close_sync(self, conn_pipe: DataConnPipe) -> Dict[str, Any]:
        """End and close the pipe, then collect the pipeline's results (runs in a worker thread).

        Args:
            conn_pipe: The request's open pipe.

        Returns:
            The object's response with its objectId, and its error when the object failed.
        """
        # End the pipe and close it.  If either step throws (e.g. a
        # node's writeText/writeAudio raised during the flush pass,
        # or the engine refused a step of a cancelled request),
        # we still need to extract whatever results and error info
        # the pipeline produced — so result extraction is OUTSIDE
        # the try/except.
        close_error: Optional[Exception] = None
        try:
            try:
                # End the pipe (sends END action to finalize streams)
                self._end(conn_pipe)
            except Exception as e:
                entry = conn_pipe.entry
                if entry is not None and not conn_pipe.cancelled and not entry.objectFailed:
                    entry.completionCode(Ec.Failed, str(e))
                raise
            finally:
                # Close the pipe to finalize all processing, even when
                # END failed (a node's END handler may raise). Its
                # flush pass may send buffered data through the
                # pipeline (if a downstream node throws, the
                # exception is caught below); its close pass always
                # runs, so every node releases what it holds.
                pipe = conn_pipe.pipe
                pipe.close()

        except Exception as e:
            # Pipeline error during end/close — log it, ensure the object is
            # marked failed when the engine did not already set a completionCode
            # (e.g. a Python node's close() raised), and continue to extract
            # results so the error info reaches the client
            conn_pipe.has_failed = True
            entry = conn_pipe.entry
            if entry is not None and not conn_pipe.cancelled and not entry.objectFailed:
                entry.completionCode(Ec.Failed, str(e))
            close_error = e
            self.debug_message(f'Error in close_sync end/close: {e}')

        # Mark pipe as closed
        conn_pipe.is_open = False

        # When end/close fails because the engine is stopping (SIGTERM / global
        # cancel tears down the pipe before close runs, raising outside the
        # binder without setting entry.objectFailed), refuse to return a bare
        # success dict. Caller-initiated cancels stay handled by _close's
        # RequestCancelled check (TASK_CANCELLED).
        shutdown = getattr(self, '_shutdown_event', None)
        stopping = (shutdown is not None and shutdown.is_set()) or isCancelled()
        if close_error is not None and not conn_pipe.cancelled and stopping:
            self.debug_message(f'Closed pipe {conn_pipe.pipe_id} (failed=True, stopping=True)')
            raise RuntimeError(
                'The task stopped while closing the pipe, so the request did not complete.'
            ) from close_error

        # Extract results regardless of whether end/close succeeded.
        # If the pipeline set a completionCode (via callMethods in
        # binder.cpp), objectFailed will be True and completionError
        # will contain the rich error details (message, file, line, function).
        results = conn_pipe.entry.response.toDict()
        results['objectId'] = conn_pipe.entry.objectId

        # Surface pipeline error to the client if the object failed
        if conn_pipe.entry.objectFailed:
            results['error'] = conn_pipe.entry.completionError

        self.debug_message(f'Closed pipe {conn_pipe.pipe_id} (failed={conn_pipe.has_failed})')
        return results

    async def _open(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Define open command with async semaphore acquisition.

        This operation:
        1. Acquires a semaphore slot to limit concurrent pipes (async, non-blocking)
        2. Validates required parameters and does sync pipe operations in thread
        3. Returns the pipe slot ID and the request tree's traceId on success

        The semaphore is acquired here and will be released in _close().
        The activity timer is set to current time when the pipe is created.

        Idempotent on ``correlationId`` (ALB seam 7, plan 3.1): when a binding
        is already open on this engine for the same server-minted
        ``correlationId``, its ``{pipe_id, traceId}`` is returned and no
        second pipe is taken. A no-op locally (the SDK never retries
        delivery); the retry path for a forwarding front end later. Clients
        cannot send the id: the server mints it (``cmd_data`` drops a
        client-sent one).
        """
        # Validate arguments first
        obj = args.get('object', None)
        if obj is None:
            raise ValueError('No object info specified')

        mime_type = args.get('mimeType', None)
        if mime_type is None:
            raise ValueError('No mimeType specified')

        # The server-set caller context (plan 5.3): stamped on the PIPE right
        # after getPipe, copied into each instance by the binder at
        # construction, cleared by putPipe. It never rides the Entry. The
        # binding's trace level is the caller's (its control's, plan 7.4).
        caller = args.pop('_caller', None)
        trace_level = (caller or {}).get('traceLevel')
        # An open already served for this request: hand back the same binding
        correlation_id = args.get('correlationId') or None
        if correlation_id is not None:
            served = self._pipe_map.get(self._open_by_correlation.get(correlation_id, -1))
            if served is not None and served.correlation_id == correlation_id and served.is_open:
                return self.build_response(request, body={'pipeId': served.pipe_id, 'traceId': served.trace_id})

        # Waits for the source to bind `state.target`, then sizes the semaphore
        # from its threadCount config; see `_ensure_pipe_sem`.
        pipe_sem = await self._ensure_pipe_sem()

        # Acquire semaphore in async context (non-blocking for event loop)
        self.debug_message(f'Waiting for semaphore slot (max: {self._thread_count})...')
        await pipe_sem.acquire()

        try:
            self.debug_message('Acquired semaphore slot for new pipe')

            # The pipe operations run in a worker thread (_open_sync)

            # Execute sync operations in thread
            # From before getPipe: a node global the open builds names this request (R396)
            conn_pipe = await asyncio.to_thread(
                DataConn._in_binding,
                _binding_of(caller),
                self._open_sync,
                obj,
                mime_type,
                caller,
                trace_level,
                correlation_id,
            )
            pipe_id, trace_id = conn_pipe.pipe_id, conn_pipe.trace_id

            # Return success response: the slot (pipe_id stays until the Step 3
            # wire rename moves the clients to pipeId) and the request tree
            return self.build_response(request, body={'pipeId': pipe_id, 'traceId': trace_id})

        except Exception as e:
            # Release semaphore on any error during open
            self._pipe_sem.release()
            self.debug_message(f'Released semaphore due to open error: {e}')
            raise

    async def _process(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle the process command: a whole small request in one frame (open, write and close).

        What an open, one write and a close do in three frames, three round
        trips and five hand-offs to a worker thread, done in one of each. The
        frame carries the object info, the MIME type and the data; the answer
        is the close's (the object's response, its ``objectId``, its ``error``
        when the object failed, and the tree's ``traceId``).

        The request's pipe is this request's alone: it is in no map, so no
        later frame names it by a pipe id and the zombie sweep never sees it.
        It is cancelled by its REQUEST instead: a cancel frame that names no
        ``pipeId``, which the server stamps with this request's
        ``correlationId`` (``_cancel``), finds it in ``_one_frame``. A cancel
        that lands while the request waits for its slot means it never takes
        a pipe; one that lands while its pipe is open is the engine's, as a
        pipe's cancel is, and the request answers ``TASK_CANCELLED``. The
        semaphore slot is held from before the pipe is taken until it is back.

        Args:
            request: The DAP request.
            args: Its arguments: ``object``, ``mimeType``, ``data``, the
                server's ``_caller`` and ``correlationId``.

        Returns:
            The response, its body the close body.

        Raises:
            ValueError: No object info, MIME type or data; or the request (its
                ``correlationId``) is already running here.
            RequestCancelled: The request was cancelled before the engine's
                close pass began.
        """
        # Step 1: what an open and a write check
        obj = args.get('object', None)
        if obj is None:
            raise ValueError('No object info specified')
        mime_type = args.get('mimeType', None)
        if mime_type is None:
            raise ValueError('No mimeType specified')
        data = args.get('data', None)
        if data is None:
            raise ValueError('No data specified')
        caller = args.pop('_caller', None)
        trace_level = (caller or {}).get('traceLevel')

        # Step 2: a request runs once: a second frame for one still running is
        # refused. The id is taken with no await after the check, so a second
        # frame that arrives while this one waits for its slot is refused too.
        # From here a cancel by the id reaches the request (_cancel_one_frame).
        # Nothing has been awaited since the frame arrived, and the frames of
        # this connection are taken in the order they arrive, so a cancel the
        # server sent after this frame finds it here
        correlation_id = args.get('correlationId') or None
        state = OneFrameRequest()
        if correlation_id is not None:
            if correlation_id in self._processing:
                raise ValueError('The request is already running')
            self._processing.add(correlation_id)
            self._one_frame[correlation_id] = state
        try:
            # Step 3: a slot, as an open takes one (see _ensure_pipe_sem)
            pipe_sem = await self._ensure_pipe_sem()
            await pipe_sem.acquire()
            try:
                # Step 4: a request cancelled while it waited for its slot never
                # takes a pipe. The cancel runs on this loop and no worker has
                # the request yet, so the flag is read without the lock and
                # nothing lands between this check and the worker taking it
                if state.cancelled:
                    raise RequestCancelled('The request was cancelled before it ran')

                # Step 5: the whole request in one worker job
                results = await asyncio.to_thread(
                    self._process_sync, obj, mime_type, caller, trace_level, correlation_id, data, state
                )
                return self.build_response(request, body=results)
            finally:
                pipe_sem.release()
        finally:
            # No cancel reaches the request once it has answered: it leaves the table with no await before, so a
            # cancel on this loop finds it whole or not at all (its worker, if it ran, marked it ended itself)
            self._processing.discard(correlation_id)
            if correlation_id is not None and self._one_frame.get(correlation_id) is state:
                del self._one_frame[correlation_id]

    def _process_sync(
        self,
        obj: Any,
        mime_type: str,
        caller: Any,
        trace_level: Any,
        correlation_id: Optional[str],
        data: bytes,
        state: OneFrameRequest,
    ) -> Dict[str, Any]:
        """
        Open, write and close one request on a pipe of its own (runs in a worker thread).

        The same steps the three frames run, under the same bindings: the
        open under the caller's (``_in_binding``), every step after it under
        the request tree's (``_exec_request``), the hold booked once when the
        pipe is back (``_cleanup_pipe``). An object that fails before it is
        handed to the engine's close is failed before the pipe goes back, so
        no node's close hook commits it (``_fail_unfinished``), as in a close.

        A cancel by the request's id (``_cancel_one_frame``) is handled as a
        pipe's cancel is in a close (``_close``): accepted before the engine's
        close, the object is released, not finished (``_close_cancelled``);
        accepted during the engine's flush pass, the engine fails the object;
        either way the request answers ``TASK_CANCELLED``. Once the close pass
        has begun the engine refuses the cancel and the result is returned.

        Args:
            obj: The object info.
            mime_type: The MIME type of the data.
            caller: The frame's server-set ``_caller``.
            trace_level: The binding's trace level.
            correlation_id: The server-minted request id, or None.
            data: The request's data.
            state: What a cancel by the request's id reaches (``_one_frame``;
                a request with no id has one that nothing reaches).

        Returns:
            The close body: the object's response with ``objectId``, ``error``
            when the object failed, and the tree's ``traceId``.

        Raises:
            RequestCancelled: The request was cancelled before the engine's close pass began.
        """
        # Step 1: the pipe, taken and opened; a failed open has put it back itself, and a cancel is too late from then
        try:
            conn_pipe = DataConn._in_binding(
                _binding_of(caller), self._open_sync, obj, mime_type, caller, trace_level, correlation_id, False
            )
        except BaseException:
            self._one_frame_ended(state)
            raise
        trace_id = conn_pipe.trace_id
        handed_off = False
        try:
            try:
                # Step 2: a cancel by the request's id reaches the pipe from here; one that came before it lands now
                self._one_frame_reached(state, conn_pipe)

                # Step 3: the data, on its lane; a text lane's body is written as one text. What the
                # write raised once the request was cancelled (the binder refusing the lane) is the cancel's
                write_error = None
                try:
                    self._exec_request(trace_id, lambda: self._write_sync(conn_pipe, data))
                    if conn_pipe.lane == 'text':
                        self._exec_request(trace_id, lambda: self._flush_text(conn_pipe))
                except Exception as exc:
                    if not self._one_frame_cancelled(state):
                        raise
                    write_error = exc

                # Step 4: cancelled before the engine's close: released, not finished, as a close
                # releases a cancelled pipe (no END framing, the object failed before the nodes close it)
                if self._one_frame_cancelled(state):
                    self._exec_request(trace_id, lambda: self._close_cancelled(conn_pipe))
                    raise RequestCancelled(f'Pipe {conn_pipe.pipe_id}: the request was cancelled') from write_error

                # Step 5: the engine's close decides the object from here. A cancel accepted in its
                # flush pass fails the object; once its close pass has begun a cancel is too late
                handed_off = True
                try:
                    results = self._exec_request(trace_id, lambda: self._close_sync(conn_pipe))
                except Exception as exc:
                    if self._one_frame_cancelled(state):
                        raise RequestCancelled(f'Pipe {conn_pipe.pipe_id}: the request was cancelled') from exc
                    raise
                if self._one_frame_cancelled(state):
                    raise RequestCancelled(f'Pipe {conn_pipe.pipe_id}: the request was cancelled')
                if isinstance(results, dict):
                    results['traceId'] = trace_id
                return results
            except Exception as e:
                conn_pipe.has_failed = True
                if not handed_off and conn_pipe.is_open:
                    self._fail_unfinished(conn_pipe, e)
                self.debug_message(f'Error handling process request: {e}')
                raise
        finally:
            # Step 6: no cancel reaches the pipe once it is going back; then it goes back and its hold is
            # booked, whatever happened
            self._one_frame_ended(state)
            self._cleanup_pipe(conn_pipe)

    def _one_frame_reached(self, state: OneFrameRequest, conn_pipe: DataConnPipe) -> None:
        """
        Make a one-frame request's open pipe reachable for a cancel by its id (runs in its worker thread).

        A cancel accepted while the request had no pipe yet lands on the pipe
        now: nothing has run on it, so the engine accepts it.

        Args:
            state: The request's record (``_one_frame``).
            conn_pipe: Its pipe, just opened.
        """
        with self._one_frame_lock:
            state.conn_pipe = conn_pipe
            if state.cancelled:
                conn_pipe.pipe.cancel()
                conn_pipe.cancelled = True

    def _one_frame_cancelled(self, state: OneFrameRequest) -> bool:
        """
        Whether a cancel was accepted for a one-frame request (runs in its worker thread).

        Read under the lock: a cancel sets the flag in the same step as the
        engine accepts it, so a lane the binder refused for it is never read
        as a failure of its own.

        Args:
            state: The request's record (``_one_frame``).

        Returns:
            True once a cancel was accepted.
        """
        with self._one_frame_lock:
            return state.cancelled

    def _one_frame_ended(self, state: OneFrameRequest) -> None:
        """
        Put a one-frame request out of a cancel's reach: its pipe is going back, or it never got one (worker thread).

        Args:
            state: The request's record (``_one_frame``).
        """
        with self._one_frame_lock:
            state.ended = True
            state.conn_pipe = None

    @staticmethod
    def _work_begins(conn_pipe: DataConnPipe) -> asyncio.Future:
        """
        Record that a write or a tool call starts running on the pipe in a worker thread.

        Called on the event loop before the work is handed to its thread, so a
        close that arrives at any moment after it finds the work recorded.

        Args:
            conn_pipe: The pipe the work runs on.

        Returns:
            The work's marker, to hand to ``_work_ends`` when the thread has returned.
        """
        # A future of this loop, so a close waiting on the loop wakes when the work's finally resolves it
        running = asyncio.get_running_loop().create_future()

        # In the pipe's set before the work's thread starts, so no close can miss it
        conn_pipe.in_flight.add(running)
        return running

    @staticmethod
    def _work_ends(conn_pipe: DataConnPipe, running: asyncio.Future) -> None:
        """
        Record that the work ``_work_begins`` marked has ended, whether it returned or raised.

        Args:
            conn_pipe: The pipe the work ran on.
            running: The marker ``_work_begins`` returned.
        """
        # Out of the set first, so whoever the marker wakes no longer finds it there
        conn_pipe.in_flight.discard(running)
        if not running.done():
            running.set_result(None)

    @staticmethod
    async def _work_settles(conn_pipe: DataConnPipe, timeout: Optional[float] = None) -> bool:
        """
        Wait until no write, no tool call and no streamed frame is running on the pipe, or until ``timeout`` passes.

        A write runs on a worker thread while the event loop takes the next
        frame, so a close can arrive while the write is still inside the
        pipeline. The engine pipe is one request's, worked by one thread at a
        time: END framing, the nodes' close hooks and putPipe must not run
        beside a write. A write or a tool call is tracked by its marker
        (``_work_begins``); a stream's frames are written by the pipe's
        stream writer (``stream_task``, ``_stream_drain``), which is work on
        the pipe until it returns.

        What ends a write ends the wait: its own return or failure, and a
        cancel, which reaches a binding whose close is in flight (``_cancel``).
        A write that never returns (a node blocked in its thread, which no
        cancel interrupts) ends a wait that has a ``timeout``; the work is
        still running then, and nothing may be done to the pipe until it ends.

        Args:
            conn_pipe: The pipe being closed, already out of the pipe map, so
                no new write can start on it.
            timeout: Seconds to wait at most; None waits for as long as the work runs.

        Returns:
            True once no work runs on the pipe; False when ``timeout`` passed with work still running.
        """
        # The moment the wait gives up, on the loop's clock; none without a timeout
        loop = asyncio.get_running_loop()
        deadline = None if timeout is None else loop.time() + timeout

        while True:
            # The work running now: the markers (copied, since each leaves the set as its work ends), and the
            # stream writer while it runs, which may hold a frame's worker thread inside the pipeline
            running = set(conn_pipe.in_flight)
            if conn_pipe.stream_task is not None and not conn_pipe.stream_task.done():
                running.add(conn_pipe.stream_task)
            if not running:
                return True

            # Until the deadline, then the work is left running
            remaining = None if deadline is None else deadline - loop.time()
            if remaining is not None and remaining <= 0:
                return False
            await asyncio.wait(running, timeout=remaining)

    async def _release_after_work(self, conn_pipe: DataConnPipe, error: BaseException) -> None:
        """
        Put back a pipe whose close answered before the work on it ended, once that work has ended.

        A close whose wait for the pipe's work timed out (``_close``) has
        already answered its caller with ``error``, so nobody will close this
        binding: when every work's thread has returned (each marker resolved in
        its ``finally``, the stream writer done), the object is failed and the request cancelled
        (``_abandon``), the pipe goes back (``_cleanup_pipe``), and the slot
        the open took is released. Until then the binding stays reachable for
        a cancel and keeps its slot, so nothing runs beside the work. A work
        that never returns keeps the slot, as it would with no deadline.

        Args:
            conn_pipe: The binding the close left, out of the pipe map and still in ``_closing``.
            error: What the close answered, for the object's message.
        """
        pipe_id = conn_pipe.pipe_id
        try:
            # Step 1: until the work's thread has returned; no deadline, nothing may run beside it
            await self._work_settles(conn_pipe)

            # Step 2: no longer reachable for cancel, before the pipe goes back (as a close does)
            if self._closing.get(pipe_id) is conn_pipe:
                del self._closing[pipe_id]

            # Step 3: nobody is left to answer: failed and cancelled before putPipe closes it, so no
            # node flushes or commits it, and counted failed; then the pipe goes back
            self._abandon(conn_pipe, error)
            await asyncio.to_thread(self._cleanup_pipe, conn_pipe)
        except Exception as e:
            # Nobody awaits this task: the failure is logged, and the slot is still released below
            self.debug_message(f'Error releasing pipe {pipe_id} after its work ended: {e}')
        finally:
            # Step 4: the binding is gone from _closing whatever failed above, and the slot goes back, once
            if self._closing.get(pipe_id) is conn_pipe:
                del self._closing[pipe_id]
            if conn_pipe.semaphore_acquired:
                self._pipe_sem.release()
                self.debug_message(f'Released semaphore for pipe {pipe_id} after its work ended')

    async def _write(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle write command (no semaphore operations needed).

        This resets the activity timer to prevent the pipe from being
        considered a zombie for another 60 seconds: once when the write
        starts, and again when it ends, as a tool call does, so a write that
        ran longer than the zombie timeout does not leave the pipe to be
        reaped before the client's next frame arrives.
        """
        # Resolve conn_pipe in the async scope so we can set in_use before dispatching
        pipe_id = args.get('pipeId', None)
        if pipe_id is None:
            raise ValueError('No pipe_id specified')

        conn_pipe = self._binding_for(pipe_id, args, 'Write')

        if not conn_pipe.is_open:
            raise ValueError(f'Write pipe with id {pipe_id} is not open')

        # A cancelled request takes no more data, and says so with its own
        # code. The binder would refuse the write at the first node, but a
        # text write never reaches the binder: it is held until the close, so
        # without this check it would be accepted and then dropped unseen.
        # Refused before dispatch, so the pipe is not marked failed by it
        if conn_pipe.cancelled:
            raise RequestCancelled(f'Pipe {pipe_id}: the request was cancelled')

        # The acknowledged write of a stream. It takes its
        # place among the stream's frames and is answered when it has been written, which is
        # after every frame before it; a frame that failed before it is this write's answer
        seq = args.get('streamSeq')
        if seq is not None:
            await self._stream_write(conn_pipe, self._stream_place(seq, 'write'), args)
            return self.build_response(request)

        if conn_pipe.has_failed:
            raise ValueError(f'Write pipe with id {pipe_id} has failed')

        # Execute in thread, marking pipe as in-use so the zombie detector skips it,
        # and recorded on the pipe so a close that arrives meanwhile waits for it
        conn_pipe.in_use = True
        running = self._work_begins(conn_pipe)
        try:
            await asyncio.to_thread(
                self._exec_request, conn_pipe.trace_id, lambda: self._write_sync(conn_pipe, args.get('data', None))
            )
        except Exception as exc:
            # A cancelled request answers with its own code; the pipe stays
            # open for the close that releases it
            _raise_if_cancelled(exc, pipe_id)
            raise
        finally:
            # The write is over, whether it succeeded or failed: the zombie
            # detector may look at the pipe again, and its idle clock restarts
            # now, as a tool call's does. The clock was last set when the write
            # started, so a write longer than the timeout would otherwise leave
            # the pipe already expired and the next sweep would reap it before
            # the client's close arrives. A close waiting for this write goes on
            self._work_ends(conn_pipe, running)
            conn_pipe.in_use = False
            self._reset_pipe_activity(conn_pipe)
        return self.build_response(request)

    async def _stream_write(self, conn_pipe: DataConnPipe, seq: int, args: Dict[str, Any]) -> None:
        """
        Take the acknowledged write of a stream, and return once it has been written.

        The write takes its place among the stream's frames and is written
        after every frame before it. It waits for as long as the stream
        moves: a whole ``STREAM_GAP_SECONDS`` in which the next frame in order
        neither arrived nor was being written is a frame that will not
        arrive, and fails the stream.

        Args:
            conn_pipe: The write's pipe.
            seq: The write's place in the stream.
            args: The write's arguments: ``data``, and ``streamEnd`` on the last frame of a streamed write.

        Raises:
            RequestCancelled: The request was cancelled.
            Exception: The stream's failure: the first error a frame of it hit.
        """
        answer = asyncio.get_running_loop().create_future()
        self._stream_put(conn_pipe, seq, args.get('data'), args.get('streamEnd') is True, answer)
        try:
            # Where the stream stands now: the first wait already measures a frame that does not come
            stuck_at = conn_pipe.stream_next
            while not answer.done():
                await asyncio.wait({answer}, timeout=STREAM_GAP_SECONDS)
                if answer.done():
                    break
                writing = conn_pipe.stream_task is not None and not conn_pipe.stream_task.done()
                if not writing and stuck_at == conn_pipe.stream_next:
                    self._stream_fail(conn_pipe, self._stream_incomplete(conn_pipe))
                    break
                stuck_at = None if writing else conn_pipe.stream_next
            await answer
        except Exception as exc:
            _raise_if_cancelled(exc, conn_pipe.pipe_id)
            raise

    async def _stream_finish(self, conn_pipe: DataConnPipe) -> None:
        """
        Settle the pipe's stream before its close: a close finishes only a whole stream.

        What is in order is written first. A frame that failed, one that never
        arrived (the frames after it are still waiting), or a streamed write
        whose last frame never arrived (the sender stopped part-way) fails the
        close before the object reaches the pipeline's close, as any close
        that cannot finish its object does, and the writes still waiting are
        answered with it. A cancelled request is left to the close's own
        cancel handling.

        Args:
            conn_pipe: The pipe being closed.

        Raises:
            Exception: The stream's failure, unless the request was cancelled.
        """
        if conn_pipe.stream_task is not None:
            await conn_pipe.stream_task
        if conn_pipe.stream_error is None:
            if conn_pipe.stream_pending:
                self._stream_fail(conn_pipe, self._stream_incomplete(conn_pipe))
            elif conn_pipe.stream_open:
                self._stream_fail(
                    conn_pipe,
                    ValueError(
                        f'Pipe {conn_pipe.pipe_id}: the stream is incomplete: the frame that ends it never arrived'
                    ),
                )
        if conn_pipe.stream_error is not None and not conn_pipe.cancelled:
            # A frame the binder refused as cancelled answers with the request's own code, as a write does
            _raise_if_cancelled(conn_pipe.stream_error, conn_pipe.pipe_id)
            raise conn_pipe.stream_error

    async def _cancel(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle the cancel command: cancel the request, so its work stops at the next node boundary.

        The engine decides (``pipe.cancel()``): one atomic exchange on the
        engine pipe, from the event loop while the request's work runs on its
        worker thread, with no lock and no wait, and the binding is NOT
        removed. A cancel is accepted until the engine's close pass begins:
        before the close, while a text body is worked on inside the close,
        and during the flush pass, where the nodes finish their output.
        Accepted, the work in flight fails with ``TASK_CANCELLED`` at the next
        node boundary, the flush pass skips every node not yet flushed, the
        object fails before any node's close hook runs, and the close answers
        ``TASK_CANCELLED`` (see ``_close``). A pipe with no write in flight is
        cancelled all the same: its next write fails at once, on every lane
        (``_write`` refuses it before dispatch, so a text write is not held
        for the close). Cancel is activity for the zombie timer.

        Once the engine's close pass has begun the command is complete: its
        close hooks may already have committed the object, which no cancel
        can undo, so the engine refuses the cancel as too late and the close
        answers with the object's real result.

        A frame that names no ``pipeId`` cancels a one-frame request
        (``process``) by its request instead: the server stamps it with that
        request's ``correlationId`` (``_caller``), and the request is found by
        it (``_cancel_one_frame``).

        Args:
            request: The DAP request.
            args: ``pipeId`` and the server's ``_caller`` stamp; no ``pipeId``
                for a one-frame request, named by its stamp's ``correlationId``.

        Returns:
            ``{pipeId, cancelled: True}``; ``{cancelled: True}`` for a one-frame request.

        Raises:
            ValueError: No ``pipe_id`` and no request id, no request running
                under the id, the slot is not open, it is open for another
                request, or the engine's close pass has begun (too late).
        """
        # The slot the frame names. A frame without one names a one-frame
        # request by the id the server stamped, or nothing to cancel
        pipe_id = args.get('pipeId', None)
        if pipe_id is None:
            caller = args.get('_caller')
            correlation_id = caller.get('correlationId') if isinstance(caller, dict) else None
            if not correlation_id:
                raise ValueError('No pipe_id specified')
            return self._cancel_one_frame(request, correlation_id)

        # The frame's own binding, checked like a write's. A binding that is
        # closing counts too: a text body's work and the flush pass run inside
        # its close
        conn_pipe = self._binding_for(pipe_id, args, 'Cancel', closing=True)
        if not conn_pipe.is_open:
            raise ValueError(f'Cancel pipe with id {pipe_id} is not open')

        # The engine's answer: refused once its close pass has begun, as
        # ordered against that moment by the engine itself, so the answer is
        # the truth about the object
        if not conn_pipe.pipe.cancel():
            raise ValueError(
                f'Cancel pipe with id {pipe_id} is too late: its close has begun, and the close answers with its result'
            )

        # Accepted: the record carries it for the close's answer and for the
        # tool dispatch (which calls tool functions directly). Set with nothing
        # awaited since the engine's answer, so the close, which reads it on
        # this loop once the engine's close returns, always sees it
        conn_pipe.cancelled = True
        # A stream ends with the request: its waiting writes are answered now, not left for a close
        self._stream_fail(conn_pipe, RequestCancelled(f'Pipe {pipe_id}: the request was cancelled'))
        self._reset_pipe_activity(conn_pipe)
        self.debug_message(f'Cancelled pipe {pipe_id}')
        return self.build_response(request, body={'pipeId': pipe_id, 'cancelled': True})

    def _cancel_one_frame(self, request: Dict[str, Any], correlation_id: str) -> Dict[str, Any]:
        """
        Cancel a one-frame request (``process``) by its request id, as ``_cancel`` cancels a pipe.

        Runs on the event loop, with no await, under the connection's
        ``_one_frame_lock`` (held for at most one atomic exchange on the engine
        pipe), so it is ordered against the worker running the request: a
        request still waiting for its slot or its pipe is cancelled before it
        runs (it never takes a pipe, or its pipe is cancelled the moment it is
        open); one whose pipe is open is cancelled by the engine, accepted
        until the engine's close pass begins; one whose pipe is going back is
        past cancelling.

        The server writes a cancel by request to this connection only after
        the request's own frame, and the request is in ``_one_frame`` from the
        first step that frame is taken in (``_process``). So an id no request
        here runs under is one whose request has answered (or was refused
        before it ran): the cancel is refused, and the request's answer stands.

        Args:
            request: The DAP request.
            correlation_id: The request's id, as the server stamped the cancel frame.

        Returns:
            ``{cancelled: True}``.

        Raises:
            ValueError: No request runs here under the id, or it is too late: the engine's close pass has begun, and
                the request answers with its result.
        """
        # Step 0: a request here under the id, or nothing this cancel can reach
        state = self._one_frame.get(correlation_id)
        if state is None:
            raise ValueError('Cancel request names no request running here: it has answered, or it never ran')

        # Step 1: the engine decides once the request has its pipe, as it does for an open pipe
        with self._one_frame_lock:
            if state.ended:
                accepted = False
            elif state.conn_pipe is None:
                accepted = True
            else:
                accepted = bool(state.conn_pipe.pipe.cancel())
                if accepted:
                    state.conn_pipe.cancelled = True
            if accepted:
                state.cancelled = True

        # Step 2: refused as too late, as a pipe's cancel is once its close pass has begun
        if not accepted:
            raise ValueError('Cancel request is too late: its close has begun, and the request answers with its result')
        self.debug_message('Cancelled a one-frame request')
        return self.build_response(request, body={'cancelled': True})

    async def _release(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle the release command: end a control's IGlobals on every node of this engine.

        An IGlobal belongs to ONE CALLER, so this ends EVERY caller's slot of
        the control named, and the configuration the control last sent goes
        with them.

        The server sends it when the control ends, and on every path that
        changes the control's resolved configuration or env - otherwise a
        caller would keep a client, or a credential, built from a
        configuration that is gone (a client's ``release`` is refused before
        it reaches the engine). It names the control and nothing else, needs
        no pipe and takes no pipe slot: a slot no binding holds ends now, one
        a binding holds ends at that binding's release, and the next frame of
        that control builds fresh ones. An unknown control does nothing. The
        engine call takes the slot locks and runs the nodes' ``endGlobal``, so
        it runs off the event loop, as the pipe calls do.

        The server keeps masking the control's values in this engine's text
        until the engine's output ends. The IGlobals' teardown prints on stdout
        and stderr, after this answer has gone on the data channel, and the
        engine may defer part of it (a pipe its ``putPipe`` kept back runs its
        ``endGlobal`` later), so no point in the output means the control's
        text is all out: the end of the output is that point.

        Args:
            request: The DAP request.
            args: ``controlId``: the control whose IGlobals end.

        Returns:
            ``{controlId, released: True}``.

        Raises:
            ValueError: No ``controlId``, or one that is not a non-empty string.
        """
        # Step 1: the control, and the configuration key when the server names
        # one. It sends `globalKey` on the release that follows a CONFIGURATION
        # CHANGE, carrying the key it is retiring, so only slots built from
        # that configuration go; the releases for a control leaving the
        # registry and for a dropped hold send none, and so does an older
        # server, which still means every slot of the control. Anything
        # that is not a non-empty string is treated as absent rather than
        # refused: a release must not fail over a key it did not need
        control_id = args.get('controlId')
        if not isinstance(control_id, str) or not control_id:
            raise ValueError('No controlId specified')
        global_key = args.get('globalKey')
        if not isinstance(global_key, str):
            global_key = ''
        # Step 2: the engine ends that control's slots on every node, off the
        # event loop: a node's endGlobal may take as long as it likes
        await asyncio.to_thread(releaseGlobals, control_id, global_key)
        self.debug_message(
            f'Released the IGlobals of the control {control_id}'
            + (f' built from the configuration {global_key}' if global_key else '')
        )

        # The response body is unchanged on purpose: test_data_conn asserts it
        # exactly, and the key the release carried belongs in the log line
        # rather than in an answer no caller reads
        return self.build_response(request, body={'controlId': control_id, 'released': True})

    async def _close(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle close command with semaphore release.

        This operation:
        1. Validates pipe_id and removes pipe from map
        2. Resets activity timer (close is considered activity)
        3. Waits for a write or a tool call still running on the pipe
        4. Closes the pipe and extracts results in thread
        5. Cleans up resources and releases semaphore

        The semaphore acquired in _open() is released here.

        A write (or a tool call, or a streamed frame) that is still running on
        the pipe when the close arrives ends first (``_work_settles``): the close and the write
        never work the engine pipe from two threads. A cancel ends the write,
        and the close then answers ``TASK_CANCELLED``. The wait lasts at most
        the pipe idle timeout (``CONST_DATA_PIPE_TIMEOUT``): a write still
        running then (a node blocked in its thread) gets the request
        cancelled, so the work stops at its next node boundary, and the close
        answers ``TimeoutError``; the binding keeps its slot and goes back
        failed when the work's thread returns (``_release_after_work``), never
        beside it. A frame that arrives once the close has begun finds no
        binding: an acknowledged write is refused with ``Write pipe with id N
        not found``, an event is dropped (``_stream_frame``).

        A request its caller cancelled (``_cancel``) is not finished, and the
        close answers ``TASK_CANCELLED``, so the binding counts as failed here
        and on the server, and the SDK's close raises that code: never a
        completed object. A cancel accepted before this close, or while a
        text body is worked on inside it, only releases the pipe
        (``_close_cancelled``). A cancel accepted later, while the END framing
        goes or during the engine's flush pass, is the engine's: it skips the
        flushes still to come and fails the object before any node's close
        hook runs. Once the engine's close pass has begun the engine refuses a
        cancel as too late (a hook may already have committed the object),
        and the close answers with the object's real result. So the answer
        always says what became of the object. A close that fails before
        handing the object to the engine's close, with no cancel accepted (a
        text body ending inside a character), answers with its error and fails
        the object before putPipe closes it (``_fail_unfinished``): no node's
        close hook commits an object whose close the caller was told failed.

        Raises:
            ValueError: No ``pipe_id``, or the slot is not open for this request.
            UnicodeDecodeError: A text body ends inside a UTF-8 character.
            RequestCancelled: The request was cancelled before the engine's
                close pass began.
            TimeoutError: A write, a tool call or a streamed frame on the pipe
                did not end within ``CONST_DATA_PIPE_TIMEOUT``.
        """
        # The slot the frame names; a frame without one names nothing to close
        pipe_id = args.get('pipeId', None)
        if pipe_id is None:
            raise ValueError('No pipe_id specified')

        # The frame's own binding, then removed from our mapping immediately.
        # It stays reachable for cancel, and only for cancel, until this close
        # ends: the slot is still held, so no other binding can take its id
        self._binding_for(pipe_id, args, 'Close')
        conn_pipe = self._pop_binding(pipe_id)
        self._closing[pipe_id] = conn_pipe

        # An abandoned-pipe close (session end or retiring control) must never
        # turn an unconfirmed cancel into a normal END/flush/commit.
        if args.get('abort') and not conn_pipe.cancelled:
            if conn_pipe.pipe is not None:
                conn_pipe.pipe.cancel()
            conn_pipe.cancelled = True
            self._stream_fail(conn_pipe, RequestCancelled(f'Pipe {pipe_id}: the request was cancelled'))

        # Whether the object went to the engine's close: from then on the
        # engine decides what becomes of it, and this close fails nothing
        handed_off = False

        # Whether the work on the pipe outlived this close's wait: its release
        # is then the work's own, when its thread returns
        work_left_running = False

        try:
            # Reset activity timer since close is considered activity
            self._reset_pipe_activity(conn_pipe)

            # A write, a tool call or a streamed frame still running on the pipe ends first: its
            # worker thread is inside the pipeline, and nothing below may work the pipe beside it. The
            # binding is out of the map, so no new one starts while this waits. The wait
            # lasts at most the pipe idle timeout (CONST_DATA_PIPE_TIMEOUT), the time the
            # zombie reaper gives a pipe with nothing running before it reclaims it
            if not await self._work_settles(conn_pipe, CONST_DATA_PIPE_TIMEOUT):
                # The work is still inside the pipeline: the request is cancelled, so a work
                # that is only slow stops at its next node boundary (a cancel is one atomic
                # exchange, safe beside the work), and the close answers now. An accepted
                # cancel is recorded as _cancel records it: a tool call still queued checks
                # the record, never the engine, before it invokes its tool function
                work_left_running = True
                if conn_pipe.pipe is not None and conn_pipe.pipe.cancel():
                    conn_pipe.cancelled = True
                raise TimeoutError(
                    f"Pipe {pipe_id}: the request's work did not finish within {CONST_DATA_PIPE_TIMEOUT}s; "
                    'its pipe is released when that work ends'
                )

            # A streamed pipe closes on a whole stream; a cancelled request is left to the
            # cancel handling below
            await self._stream_finish(conn_pipe)

            # Write the text lane's body as one text now, outside close_sync's
            # catch-all, so a body that ends inside a UTF-8 character reaches
            # the client as an error, as it did when each write decoded its own
            # chunk. This is the request's pipeline work: it runs bound to the
            # request tree like a write frame, so what it books lands in the
            # tree's bucket (plan 8.1), and a cancel that arrives while it runs
            # ends the close with the request's own code. A request cancelled
            # before this close writes nothing here (_flush_text drops the text).
            # What the flush raised is held for the cancel check below: a
            # cancel accepted while the body was worked on decides the object
            # whatever the flush raised
            flush_error = None
            if conn_pipe.lane == 'text':
                try:
                    await asyncio.to_thread(self._exec_request, conn_pipe.trace_id, lambda: self._flush_text(conn_pipe))
                except Exception as exc:
                    flush_error = exc

            # No node has flushed or closed the object yet. A request
            # cancelled before this close, or while its text was worked on
            # (its flush failing or not), is released, not finished: no END
            # framing goes, the object is failed before the nodes close it,
            # and the close answers with the request's own code (bound to the
            # request tree, as the nodes' hooks book what they do there)
            if conn_pipe.cancelled:
                await asyncio.to_thread(
                    self._exec_request, conn_pipe.trace_id, lambda: self._close_cancelled(conn_pipe)
                )
                raise RequestCancelled(f'Pipe {pipe_id}: the request was cancelled') from flush_error

            # A flush that failed with no cancel accepted answers with its own
            # error (the binder's Cancelled re-coded), and the handler below
            # fails the object, which never reaches the pipeline's close
            if flush_error is not None:
                _raise_if_cancelled(flush_error, pipe_id)
                raise flush_error

            # From here the engine's close decides the object's fate. A cancel
            # is still accepted while the END framing goes and during its
            # flush pass; the engine then skips the flushes still to come and
            # fails the object before any close hook runs. Once its close
            # pass has begun the engine refuses a cancel as too late (_cancel)
            # and the object closes with its real result
            handed_off = True

            # Execute close operations in thread; if _close_sync raises after a
            # cancel was accepted on this loop (before _cancel set
            # conn_pipe.cancelled), resolve to RequestCancelled so the cancel
            # still wins on the event loop.
            try:
                results = await asyncio.to_thread(
                    self._exec_request, conn_pipe.trace_id, lambda: self._close_sync(conn_pipe)
                )
            except Exception as exc:
                if conn_pipe.cancelled:
                    raise RequestCancelled(f'Pipe {pipe_id}: the request was cancelled') from exc
                raise

            # A cancel the engine accepted before its close pass began: the
            # object was failed before any close hook ran, so the close
            # answers with the request's own code, never a result. _cancel
            # sets the flag on this loop in the step the engine accepted the
            # cancel, before this close can resume, so it is set by now
            if conn_pipe.cancelled:
                raise RequestCancelled(f'Pipe {pipe_id}: the request was cancelled')

            # Return the complete processing results to the client
            # The close body names the request tree it closed, so EaaS can
            # route late events and retire the binding's record (plan 7.5)
            if isinstance(results, dict):
                results['traceId'] = conn_pipe.trace_id
            return self.build_response(request, body=results)

        except Exception as e:
            # A close that answers with an error, a cancelled request's
            # included, ends a binding that did not complete: it counts failed
            conn_pipe.has_failed = True

            # An object neither handed to the engine's close nor released as
            # cancelled is still open, and putPipe (below) closes it with the
            # nodes' hooks: failed first, so none commits an object the
            # caller is told failed. Nothing is awaited from the cancel check
            # to here, so no cancel lands in between. An object whose work is
            # still running is failed when that work ends, not beside it
            if not handed_off and conn_pipe.is_open and not work_left_running:
                self._fail_unfinished(conn_pipe, e)
            self.debug_message(f'Error handling close request: {e}')

            # The work still running releases the pipe when its thread returns:
            # the binding stays reachable for cancel and keeps its slot until
            # then, and the task is held on the binding, which _closing holds
            if work_left_running:
                conn_pipe.released_after_work = asyncio.ensure_future(self._release_after_work(conn_pipe, e))
            raise

        finally:
            # A binding whose work outlived the wait is released by that work
            # (_release_after_work, above), never here beside it
            if not work_left_running:
                # No longer reachable for cancel, before the slot goes back
                if self._closing.get(pipe_id) is conn_pipe:
                    del self._closing[pipe_id]

                # Always clean up and release semaphore
                await asyncio.to_thread(self._cleanup_pipe, conn_pipe)

                # Release semaphore if it was acquired in open()
                if conn_pipe.semaphore_acquired:
                    self._pipe_sem.release()
                    self.debug_message(f'Released semaphore for pipe {pipe_id}')

    def _emit_tool_trace(self, op: str, pipe: Any, component: str, trace: Dict[str, Any]) -> None:
        """
        Emit one ``>DBG`` trace event for a tool invocation.

        Written by the pipe's own trace emitter (``pipe.emitTrace``), the one
        the engine uses for data-lane trace ops, so the supervisor's stdio
        transport parses it into an ``apaevt_trace`` event and everything
        downstream follows for free: the derived ``apaevt_flow`` events, the
        live Trace/Flow panes, the run-log continuum, and replay. The engine
        stamps the line with the pipe's slot and request tree and gates it on
        the binding's trace level, exactly as it does its own. It takes a
        component of 1 to 256 letters, digits or ``_ . : - / @ ( )`` only, so a
        label outside that (a tool named with a space, a ``*`` or non-ASCII
        letters) goes with each other character as ``_``, and its own text
        rides the payload as ``name``.

        Args:
            op: Trace operation (BEGIN / ENTER / LEAVE / END).
            pipe: The REAL pipe the call runs on (the caller's open pipe or
                the borrowed pool pipe); the engine stamps the line with its
                binding, so the supervisor routes the trace by request tree.
            component: The component field — the target node id for
                enter/leave, the call label for begin/end.
            trace: Trace payload (lane/result/data).
        """
        name = _traceComponent(component)
        if name != component:
            trace = {**trace, 'name': component}
        # Observability is best-effort: the BEGIN call sits before the tool's
        # cleanup try and END inside its finally, so a failure writing the
        # trace line must never abort the call, skip returning a borrowed
        # pipe, or replace the tool's result or error.
        try:
            pipe.emitTrace(op, name, trace)
        except Exception:
            pass

    async def _tool(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        Invoke a @tool_function on a pipeline node.

        Dispatches an IInvokeTool.Invoke through the control plane, bypassing
        the Question/Answer data lane entirely.  If ``pipe_id`` is provided the
        caller's already-open pipe is reused; otherwise a pipe is borrowed from
        the endpoint pool for the duration of the call.

        Args:
            request: The DAP request envelope.
            args: Parsed arguments containing:
                - tool (str, required): Name of the @tool_function to invoke.
                - nodeId (str, optional): Target node ID.  When empty the
                  control plane broadcasts to all tool-lane nodes; the first
                  node that owns the tool handles the call.
                - input (dict, optional): Arguments forwarded to the tool.
                - pipe_id (int, optional): Pipe ID of an already-open pipe.

        Returns:
            DAP response with ``body.result`` set to the tool's return value.

        Raises:
            ValueError: If ``tool`` is missing, ``pipe_id`` is invalid, or no
                node handles the requested tool.
        """
        tool_name = args.get('tool')
        if not tool_name:
            raise ValueError('tool is required')

        node_id = args.get('nodeId', '')
        tool_input = args.get('input', {})
        pipe_id = args.get('pipeId', None)
        caller = args.pop('_caller', None)

        # Resolve conn_pipe in async scope so we can set in_use before
        # dispatching to the thread (mirrors _write pattern).
        conn_pipe = None
        if pipe_id is not None:
            conn_pipe = self._binding_for(pipe_id, {'_caller': caller}, 'Tool')
            if not conn_pipe.is_open:
                raise ValueError(f'Pipe {pipe_id} is not open')
            if conn_pipe.has_failed:
                raise ValueError(f'Pipe {pipe_id} has failed')
            self._reset_pipe_activity(conn_pipe)

        # Acquire semaphore when borrowing a pipe (no pipe_id) to prevent
        # tool traffic from saturating the endpoint beyond threadCount.
        borrowed = conn_pipe is None
        if borrowed:
            # Standalone tool calls open no pipe, so lazy-init the semaphore here.
            pipe_sem = await self._ensure_pipe_sem()
            await pipe_sem.acquire()

        # The trace label plays the document-name role in BEGIN/END (the same
        # slot a data-lane BEGIN carries the object name in). No node targeted
        # (broadcast, first handler wins) = just the call itself — a bare
        # 'tool()' reads naturally in the trace tree, and the DBG wire cannot
        # carry '*' in this field (it is the format's delimiter).
        call_label = f'{node_id}.{tool_name}()' if node_id else f'{tool_name}()'
        raw_order = caller.get('toolOrder') if not node_id and isinstance(caller, dict) else None
        tool_order = (
            tuple(cid for cid in raw_order if isinstance(cid, str) and cid) if isinstance(raw_order, list) else ()
        )
        call = ToolCall(name=tool_name, node_id=node_id, input=tool_input, label=call_label, tool_order=tool_order)

        # Execute in thread, marking pipe as in-use so the zombie detector skips it,
        # and recorded on the caller's pipe so a close that arrives meanwhile waits for it
        running = None
        if conn_pipe is not None:
            conn_pipe.in_use = True
            running = self._work_begins(conn_pipe)
        try:
            # From before a borrowed pipe is taken: a node global it builds names this request (R396)
            result, trace_id = await asyncio.to_thread(
                DataConn._in_binding, _binding_of(caller), self._tool_call, call, conn_pipe, caller
            )
            return self.build_response(request, body={'result': result, 'traceId': trace_id})
        except Exception as exc:
            # A tool call on a cancelled pipe answers with the request's code
            _raise_if_cancelled(exc, pipe_id)
            raise
        finally:
            if conn_pipe is not None:
                # The call is over: a close waiting for it goes on
                self._work_ends(conn_pipe, running)
                conn_pipe.in_use = False
                self._reset_pipe_activity(conn_pipe)
            if borrowed:
                self._pipe_sem.release()

    def _tool_call(
        self, call: ToolCall, conn_pipe: Optional[DataConnPipe], caller: Optional[Dict[str, Any]]
    ) -> Tuple[Any, int]:
        """
        Run one tool call on the caller's open pipe, or on a pipe borrowed for the call (on a worker thread).

        Either way the call runs through ``_exec_request``, bound to the
        tree of the pipe it runs on, so its CPU and everything it books land
        on that request. A borrowed pipe is put back, and its hold booked,
        however the call ends.

        Args:
            call: The tool, the node it targets, its input and its trace label.
            conn_pipe: The caller's open pipe, or None to borrow one.
            caller: The caller context stamped on a borrowed pipe.

        Returns:
            The tool's output, and the traceId of the tree it ran in.
        """
        # Step 1: the caller's open pipe: the call is one more step of that request
        if conn_pipe is not None:
            pipe = conn_pipe.pipe
            return self._exec_request(pipe.traceId, lambda: self._tool_exec(pipe, call, conn_pipe))

        # Step 2: a borrowed pipe is a binding like any other: the caller is
        # stamped on it, its gate asks about this caller's paying unit and its
        # hold is billed (plan 5.3, 8.1, 8.3)
        hold_started = time.perf_counter()
        set_pending_caller(caller)
        # Held for a request from before getPipe until the hold is booked (R106)
        _REQUEST_PIPES.taking()
        try:
            # The caller is named to getPipe, which stamps it on the pipe as it
            # hands it out: this opens a new request tree, so there is no parent
            # to carry one from
            pipe = self._target.getPipe((caller or {}).get('traceLevel'), caller=caller, **_tree_number(caller))
        except BaseException:
            _REQUEST_PIPES.returned()
            raise
        finally:
            set_pending_caller(None)
        try:
            # Inside the try: reading the traceId can raise, and the pipe is
            # taken already, so it must still go back and its hold be booked
            # (and the request's held-pipe count released)
            # The borrowed tree's binding: the one the call's work names (R396)
            _bind_trace(pipe.traceId, caller)
            return self._exec_request(pipe.traceId, lambda: self._tool_exec(pipe, call, None))
        finally:
            # Read before putPipe: the slot may be re-stamped by another binding at once.
            # Its endInstance pass is the call's work, booked before the hold closes the tree;
            # a put-back that fails still ends the request, and its error then propagates.
            # A traceId that cannot be read sends the pipe back unbound, its hold still booked
            trace_id = None
            try:
                trace_id = pipe.traceId
            except Exception as e:
                self.debug_message(f'Borrowed pipe has no readable traceId at put-back: {e}')
            try:
                self._put_back(self._target, pipe, trace_id)
            finally:
                self._record_hold(hold_started, 0, trace_id)

    def _tool_exec(self, pipe: Any, call: ToolCall, conn_pipe: Optional[DataConnPipe]) -> Tuple[Any, int]:
        """
        Invoke a tool on the first node of the pipe's chain that owns it, traced as one document.

        Args:
            pipe: The pipe the call runs on.
            call: The tool, the node it targets, its input and its trace label.
            conn_pipe: The caller's open pipe, whose cancel stops the dispatch
                between candidates; None for a borrowed pipe.

        Returns:
            The tool's output, and the traceId of the tree it ran in (a
            borrowed pipe's is otherwise unknown to EaaS).

        Raises:
            ValueError: The targeted node is not in the pipeline, or no node handles the tool.
            RequestCancelled: The caller's request was cancelled between candidates.
        """
        # Open the trace for this call ON ITS REAL PIPE — a plain nested
        # BEGIN/ENTER/LEAVE/END sequence, exactly like a document traversal
        # (the END in the finally below closes it)
        self._emit_tool_trace('BEGIN', pipe, call.label, {})
        # The binding's trace level decides what the lines carry: from metadata
        # up, which tool ran on which node, how it ended and how long it took;
        # its input and output (user data, credentials) only at full, as the
        # engine's own invoke trace carries its payload only at full
        payloads = getattr(pipe, 'traceLevel', None) == 'full'
        try:
            # Invoke the tool on the first node that handles it
            for node in self._tool_candidates(pipe, call.node_id, call.tool_order):
                # A cancel that arrived while the previous candidate ran
                # stops the dispatch here: tool functions are invoked
                # directly, so the binder's own check never runs for them
                if conn_pipe is not None and conn_pipe.cancelled:
                    raise RequestCancelled(f'Pipe {conn_pipe.pipe_id}: the request was cancelled')
                py_instance = getattr(node, 'pyInstance', None)
                if py_instance is None:
                    continue
                component = node.pipeType.id
                param = IInvokeTool.Invoke(tool_name=call.name, input=call.input)

                # Trace the attempt: enter the node with the tool (+ input at
                # full), leave with the outcome (return / skip / error) + timing
                # (+ output at full)
                entered: Dict[str, Any] = {'tool': call.name}
                if payloads:
                    entered['input'] = _trim_tool_data(call.input)
                self._emit_tool_trace('ENTER', pipe, component, {'lane': 'tool', 'data': entered})
                started = time.perf_counter()
                try:
                    py_instance.invoke(param)
                    returned: Dict[str, Any] = {'durationMs': round((time.perf_counter() - started) * 1000, 1)}
                    if payloads:
                        returned['output'] = _trim_tool_data(param.output)
                    self._emit_tool_trace(
                        'LEAVE', pipe, component, {'lane': 'tool', 'result': 'continue', 'data': returned}
                    )
                    # The result and the tree it ran in
                    return param.output, pipe.traceId
                except APERR as e:
                    if e.ec == Ec.PreventDefault:
                        # This node does not own the tool — record the probe
                        # and move on to the next candidate.
                        self._emit_tool_trace('LEAVE', pipe, component, {'lane': 'tool', 'result': 'skip'})
                        continue
                    self._emit_tool_trace(
                        'LEAVE',
                        pipe,
                        component,
                        {
                            'lane': 'tool',
                            'result': 'error',
                            'data': {
                                'durationMs': round((time.perf_counter() - started) * 1000, 1),
                                'error': str(e),
                            },
                        },
                    )
                    raise

            raise ValueError(f'No handler found for tool "{call.name}" on node "{call.node_id}"')

        finally:
            # Retire the synthetic document (removes it from byPipe)
            self._emit_tool_trace('END', pipe, call.label, {})

    @staticmethod
    def _tool_candidates(pipe: Any, node_id: str, tool_order: Tuple[str, ...] = ()) -> List[Any]:
        """
        The nodes of the pipe's chain that may own a tool: the one named, or every node (first handler wins).

        When ``node_id`` is empty and ``tool_order`` lists the pipeline's component ids in author
        order, candidates are sorted to follow that pipeline order (with any unranked chain nodes
        trailing in chain order) rather than the engine's canonical id-sorted chain order.

        Args:
            pipe: The head of the chain.
            node_id: The node to match exactly, or '' for every node.
            tool_order: Pipeline component ids in author order, or empty for chain order.

        Returns:
            The candidates, in pipeline order when ``tool_order`` is provided, else chain order.

        Raises:
            ValueError: ``node_id`` names no node of the chain.
        """
        if node_id:
            node = pipe
            while node is not None:
                if node.pipeType.id == node_id:
                    return [node]
                node = node.next
            raise ValueError(f'Node "{node_id}" not found in pipeline')
        candidates = []
        node = pipe
        while node is not None:
            candidates.append(node)
            node = node.next
        if tool_order:
            rank = {cid: idx for idx, cid in enumerate(tool_order)}
            candidates.sort(key=lambda candidate: rank.get(candidate.pipeType.id, len(rank)))
        return candidates

    # =========================================================================
    # CREDIT
    # =========================================================================

    async def on_rrext_spend_stop(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Forget this task's credit allows: an org that pays for work on this engine ran out of credit.

        EaaS sends it on its own (``TaskEngine.forget_credit``). The pipes
        already open run on; the next pipe each paying unit opens asks EaaS
        again (``data_server.require_credit``).

        Args:
            request (Dict[str, Any]): The DAP request; it carries no arguments.

        Returns:
            Dict[str, Any]: An empty DAP response.
        """
        from .data_server import forget_allows

        forget_allows()
        return self.build_response(request)

    # =========================================================================
    # CPROFILE COMMANDS
    # =========================================================================

    async def on_rrext_cprofile_start(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Start a cProfile profiling session on this engine subprocess.

        Args:
            request (Dict[str, Any]): DAP request containing:
                - arguments.session (str, optional): Human-readable session name

        Returns:
            Dict[str, Any]: DAP response with status, session, owner, start_time
        """
        # The owner the server names (control:<key>), else the engine's (PROFILE_OWNER), so a stop
        # through any data link ends it, also after the data channel reconnected
        args = request.get('arguments') or {}
        session = args.get('session', None)
        owner = args.get('_owner') or PROFILE_OWNER
        result = profiler.start(owner, session)
        if result.get('status') == 'started':
            self._profile_owner = owner
        return self.build_response(request, body=result)

    async def on_rrext_cprofile_stop(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Stop the active cProfile session on this engine subprocess.

        The owner is the one the server names (``control:<key>``), else the engine's (``PROFILE_OWNER``):
        neither is per data link, so a stop works also after the data channel reconnected.

        Args:
            request (Dict[str, Any]): DAP request containing:
                - arguments.session (str, optional): The session the stop
                  must end; a different active session is refused

        Returns:
            Dict[str, Any]: DAP response with status, session, runtime
        """
        args = request.get('arguments') or {}
        owner = args.get('_owner') or PROFILE_OWNER
        expected_session = args.get('session') or None
        result = profiler.stop(owner, expected_session=expected_session)
        if result.get('status') == 'completed':
            self._profile_owner = None
        return self.build_response(request, body=result)

    async def on_rrext_cprofile_release(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """Release an active cProfile session owned by the named owner without building a report."""
        args = request.get('arguments') or {}
        owner = args.get('_owner') or PROFILE_OWNER
        profiler.release(owner)
        if self._profile_owner == owner:
            self._profile_owner = None
        return self.build_response(request, body={'status': 'released'})

    async def on_rrext_cprofile_status(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Get cProfile profiling status for this engine subprocess.

        Any connection can call this regardless of ownership.

        Args:
            request (Dict[str, Any]): DAP request (no arguments required)

        Returns:
            Dict[str, Any]: DAP response with active, owner, session, runtime
        """
        result = profiler.status()
        return self.build_response(request, body=result)

    async def on_rrext_cprofile_report(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Get the full cProfile report from the last completed session.

        Any connection can call this regardless of ownership.

        Args:
            request (Dict[str, Any]): DAP request (no arguments required)

        Returns:
            Dict[str, Any]: DAP response with report text
        """
        result = profiler.report()
        return self.build_response(request, body=result)

    async def on_rrext_cprofile_report_tree(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Get a structured call tree from the last completed profiling session.

        Returns a hierarchical JSON tree suitable for flame graph, sunburst,
        and icicle visualisations.

        Args:
            request (Dict[str, Any]): DAP request containing:
                - arguments.max_depth (int, optional): Max tree depth (default 50)
                - arguments.min_pct (float, optional): Min cumtime % threshold (default 0.1)
                - arguments.thread (int, optional): Thread id from rrext_cprofile_threads;
                  all threads when omitted

        Returns:
            Dict[str, Any]: DAP response with tree, functions, total_time, total_calls
        """
        args = request.get('arguments', {})
        max_depth = args.get('max_depth', 50)
        min_pct = args.get('min_pct', 0.1)
        include_system = args.get('include_system', True)
        result = await asyncio.to_thread(
            profiler.report_tree,
            max_depth=max_depth,
            min_pct=min_pct,
            include_system=include_system,
            thread=args.get('thread'),
        )
        return self.build_response(request, body=result)

    async def on_rrext_cprofile_threads(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        List the threads profiled in the last completed session.

        Any connection can call this regardless of ownership.

        Args:
            request (Dict[str, Any]): DAP request (no arguments required)

        Returns:
            Dict[str, Any]: DAP response with threads
        """
        result = profiler.threads()
        return self.build_response(request, body=result)
