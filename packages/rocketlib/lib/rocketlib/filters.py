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

from __future__ import annotations  # Enables forward references
import contextvars
import copy
import functools
import json
import threading
from collections import OrderedDict
from collections.abc import Mapping
from types import MappingProxyType
from typing import TYPE_CHECKING, Dict, Any, List, NamedTuple, Optional, TypedDict, Callable, Protocol
from .types import AVI_ACTION, OPEN_MODE, ENDPOINT_MODE, SERVICE_MODE, Entry, IControl, IInvoke, IJson
from .error import APERR, Ec
from .config import CREDENTIAL_KEY, ConfigError, ConfigView, NodeInfo, resolveConfig
from .doors import NodeDatabase, NodeFiles, NodeGraph, NodeState, NodeVector
from .server import NodeServer, node_server
from .credentials import BindingServer, CredentialRefused

if TYPE_CHECKING:
    from ai.common.schema import Doc, Question, Answer
    from .process import ProcessApi


# =========================================================================
# Invoke / Tool decorator plumbing
#
# These primitives let any IInstanceBase subclass declare invoke handlers
# and tool entry points via decorators.  No external dependencies.
# =========================================================================


class ToolDescriptor(TypedDict, total=False):
    """Canonical tool descriptor returned by ``tool.query``."""

    name: str
    description: str
    inputSchema: Dict[str, Any]
    outputSchema: Dict[str, Any]


def invoke_function(fn: Callable) -> Callable:
    """Mark a method as an invoke handler.

    The method name becomes the op name.  When ``invoke()`` is called with
    a param whose ``op`` matches, this method is dispatched::

        @invoke_function
        def ask(self, param):
            return self._chat.chat(param.question)
    """
    fn.__invoke_op__ = fn.__name__
    return fn


def tool_function(
    *,
    input_schema: Any = None,
    description: Any = None,
    output_schema: Any = None,
) -> Callable:
    """Mark a method as a tool entry point.

    The method name becomes the bare tool ID.  Each parameter accepts either
    a static value or a ``callable(self)`` evaluated at ``tool.query`` time.

    ``@tool_function`` implicitly registers the method as an invoke handler
    for the ``tool.*`` ops — no separate ``@invoke_function`` needed::

        @tool_function(input_schema={...}, description='...')
        def get_data(self, args): ...
    """

    def decorator(fn: Callable) -> Callable:
        fn.__tool_meta__ = {
            'input_schema': input_schema,
            'description': description,
            'output_schema': output_schema,
        }
        return fn

    return decorator


class IKeyValueStore:
    pass


class IServiceEndpoint(Protocol):
    """
    Define the engine side of the endpoint.

    This is the interface that the engine uses to communicate with
    the endpoint. The python implementation of the endpoint will
    contain the instance of this class in IEndpoint.endpoint.
    """

    class IServiceEndpoint_JobConfig(TypedDict):
        """
        Define the shape of IEndpoint.jobConfig.
        """

        config: str
        nodeId: str
        paths: Dict
        taskId: str
        type: str

    class IServiceEndpoint_ServiceConfig(TypedDict):
        """
        Define the shape of IEndpoint.serviceConfig.
        """

        key: str
        mode: str
        name: str
        parameters: Dict
        type: str

    openMode: OPEN_MODE
    endpointMode: ENDPOINT_MODE
    level: int
    name: str
    key: str
    logicalType: str
    physicalType: str
    protocol: str
    serviceMode: SERVICE_MODE
    segmentSize: int
    storePath: str
    commonTargetPath: str
    exportUpdateBehavior: int
    exportUpdateBehaviorName: str
    jobConfig: IServiceEndpoint_JobConfig
    taskConfig: Dict[str, Any]
    serviceConfig: IServiceEndpoint_ServiceConfig
    parameters: Dict[str, Any]
    bag: Dict[str, Any]

    def insertFilter(self, filterName: str, filterConfig: Dict) -> None:  #
        ...

    def getToken(self, serviceConfig: IServiceEndpoint_ServiceConfig, key: str) -> str:  #
        ...

    def setToken(self, serviceConfig: IServiceEndpoint_ServiceConfig, key: str, value: str) -> None:  #
        ...

    def getPipe(
        self, traceLevel: Optional[str] = None, parent: Optional['IServiceFilterInstance'] = None
    ) -> 'IServiceFilterInstance':  #
        """
        Take a pipe as a new binding.

        Args:
            traceLevel: 'none' / 'metadata' / 'summary' / 'full'; None binds at the
                endpoint default (the task file's pipelineTraceLevel).
            parent: None mints a new id and starts a request tree; a node's
                ``self.instance`` joins the tree its binding serves: the pipe
                reports the same traceId and inherits its trace level. A tree is
                never named by its id, and a tree no pipe holds any more is
                refused. An instance kept after its call ended is refused
                (RuntimeError, R325): it acts for no caller any more.

        Returns:
            The pipe, held to this binding as a node's ``self.instance`` is
            (R351): kept and used after its ``putPipe`` it is refused
            (RuntimeError), and a second ``putPipe`` of it is refused too, as
            its slot may already serve another call.
        """
        ...

    def putPipe(self, pipe: 'IServiceFilterInstance'):  #
        ...


class IFilterEndpoint(IServiceEndpoint, Protocol):
    pass


class IEndpointBase:
    """
    Base class for all IEndpoints.

    These calls may all be overridden in derived
    classes. The engine will call these functions.
    """

    # The python IEndpoint points to the engine endpoint here
    endpoint: IFilterEndpoint = None

    def preventDefault(self) -> None:
        """
        Prevent default action.

        Raises an exception to prevent the engine from do it's
        default, which is usually to call the next filter.

        It sends the no default message in case there is no
        default to prevent.
        """
        raise APERR(Ec.PreventDefault, 'No default to prevent')

    @property
    def files(self) -> NodeFiles:
        """
        The ``.node-storage`` folder for engine-level work: a source's scan (plan 5.7).

        Engine-level work belongs to no binding and has no caller, so the
        server answers it only on an engine that exactly one control holds,
        and resolves the scope through the rung that control was started from
        (a person's run that person, a team deployment the team, an org
        deployment the org). Work inside a binding uses the instance's own
        ``self.files``. ``.tmp`` is that scope's ``.tmp`` folder.
        """
        return NodeFiles('')

    @property
    def server(self) -> NodeServer:
        """
        The engine-level ``self.server``, for work such as a source's scan.

        The same object every node without a credential of its own gets.
        """
        server = self.__dict__.get(_SERVER_KEY)
        if server is None:
            server = BindingServer(node_server, self)
            self.__dict__[_SERVER_KEY] = server
        return server

    @property
    def process(self) -> 'ProcessApi':
        """
        Processes, threads and event loops for engine-level work: a listener's connection, a source's scan.

        Engine-level work belongs to no binding, so what it starts is
        charged to no request. On its own engine (a listener's, a scan's) the
        owner pays for it as for the rest of the engine: the engine's own CPU
        only while a pipe is out (a binding, a scan's item), so a listener's
        connection loop between bindings is not charged, and all of the CPU
        of the child processes it starts. Work inside a binding uses the
        instance's own ``self.process``.
        """
        from .process import _process_api_of

        return _process_api_of(self)

    def beginEndpoint(self) -> None:
        """
        Begin the endpoint.

        This is called when the engine is starting the endpoint.
        """
        pass

    def getConfigSubKey(self) -> str:
        """
        Get the unique configuration key.

        The configuration subkey is a unique value, based on the
        configuration parameters of the endpoint.
        """
        pass

    def validateConfig(self, syntaxOnly: bool) -> None:
        """
        Validate the configuration.

        Validates the configuration of the endpoint contained
        in self.endpoint.serviceConfig.
        """
        pass

    def getPipeFilters(self) -> List[str | Dict]:
        """
        Get any additional pipe filters.

        Returns a list of containing either a string or dict object
        containing the confugration of any additional filters. Other
        filters may be needed based on the configuration of the endpoint.
        This is called after the endpoint is created, but before any
        global drivers are created. They are placed at the end of
        the driver stack, but before the actual endpoint definition.
        The preferred method now is to use the insertFilter method
        as each global driver is initialized.
        """
        pass

    def scanObjects(self, path: str, callback: Callable[[dict], int]) -> None:
        """
        Scan the objects.

        Scan objects on the endpoint and call the callback for each
        object found. The object is passed to the callback as a dict
        which contain pretty much the same keys as Entry. However,
        one key, isContainer, which is not in the Entry, must be
        set to True of False.
        """
        pass

    def endEndpoint(self) -> None:
        """
        End the endpoint.

        Notification that the engine is done with the endpoint. Cleanup
        any resources that were allocated.
        """
        pass


class IServiceGlobal(Protocol):
    """
    Define the basic C++ IServiceGlobal interface.
    """

    pass


class IFilterGlobal(IServiceGlobal, Protocol):
    """
    Define the engine side of the python global data.
    """

    """
    Empty for an IGlobal built under a global key: every control of the same
    resolved configuration shares that IGlobal (plan 4.1 rule 1), so it names
    none of them; a binding's own control is ``self.caller.controlId`` on
    the instance. Also empty for the default IGlobal of a binding the engine
    opened itself (a scan source). Transient, never a storage key.
    """
    controlId: str

    """
    The node configuration, as the server delivered it with the open of the
    IGlobal's first binding: a tree addressed by the schema's paths, an OWNED dict built by the engine at slot build (never a view
    into engine memory). One IGlobal, one resolved configuration: every
    control sharing it carries exactly this config.
    """
    connConfig: Dict

    """
    The component id in the pipeline, the author's display name (else the
    id) and the node's PROTOCOL_CAPS bitmask: with controlId, logicalType
    and physicalType they fill the reserved ``config.node`` record.
    """
    id: str
    name: str
    capabilities: int

    """
    Logical type of the driver as defined by your services.json.
    """
    logicalType: str

    """
    Physical type of the driver as defined by your services.json.
    For python based drivers, this will be "python".
    """
    physicalType: str


def _close_pools(node_global: Any, abandon: bool = False) -> None:
    """
    Close the pools a node global defined on ``self.process.iglobal``, if it made any.

    The pools serve every control that shares the node global, so closing
    them is engine work (``rocketlib.process._engine_work``), never the
    request that happened to end the node global.

    Args:
        node_global: The node global.
        abandon: Also close the items taken with no request and still out
            (after a ``beginGlobal`` that failed, nothing will give them back).
    """
    api = node_global.__dict__.get('_rr_process_api')
    if api is not None:
        from .process import _engine_work

        with _engine_work():
            api.close(abandon)


#: The (node global, hook name) pairs whose beginGlobal or endGlobal is running in this
#: context: a subclass hook's super() into the same hook runs plain
_IN_GLOBAL_HOOK: contextvars.ContextVar[frozenset] = contextvars.ContextVar('rr_in_global_hook', default=frozenset())


#: The node starts that failed, by the request they were built for, until the request's answer reads its mark
#: (``take_failed_start``): the first of each, for the last 256 requests. Nodes start on many threads
_FAILED_STARTS: 'OrderedDict[str, Dict[str, str]]' = OrderedDict()
_FAILED_STARTS_LOCK = threading.Lock()


def _note_failed_start(node_global: Any, failure: BaseException) -> None:
    """
    Mark that a node could not start for the request it was being built for. Never raises: the failure goes on.

    A refused connection is not such a failure (the server answers it itself), nor is anything raised while one was
    handled, nor a start for engine-level work, which has no request.
    """
    try:
        cause: Optional[BaseException] = failure
        seen = set()
        while cause is not None and id(cause) not in seen:
            if isinstance(cause, CredentialRefused):
                return
            seen.add(id(cause))
            cause = cause.__cause__ or cause.__context__
        request = getattr(node_global, '_rr_binding', None)
        if not request:
            return
        text = str(failure.msg if isinstance(failure, APERR) else failure)
        with _FAILED_STARTS_LOCK:
            if str(request) not in _FAILED_STARTS:
                _FAILED_STARTS[str(request)] = {'node': str(getattr(node_global, '_rr_node', '') or ''), 'text': text}
                while len(_FAILED_STARTS) > 256:
                    _FAILED_STARTS.popitem(last=False)
    except Exception as e:
        from .engine import debug

        debug(f'A failed node start was not marked: {type(e).__name__}')


def _without_place(text: str) -> str:
    """``text`` without where it was raised, when it ends with that (`` at (file:line)``)."""
    words, at, place = text.rpartition(' at (')
    return words if at and place.endswith(')') and ':' in place else text


def take_failed_start(request: Any, answer: Any) -> Optional[Dict[str, str]]:
    """
    The node start that failed ``request``, when one did and its answer gives that failure: ``{'node', 'text'}``.

    Read once. A start that failed and was dealt with by the node that asked for it did not fail the request, whose
    answer then gives another error: None.

    Args:
        request: The request's id (its caller's ``correlationId``).
        answer: The error the request is answered with: its text, or a result's ``error``, whose ``message`` is it.
    """
    with _FAILED_STARTS_LOCK:
        failed = _FAILED_STARTS.pop(str(request or ''), None)
    if failed is None:
        return None
    said = answer.get('message') if isinstance(answer, dict) else answer
    words = _without_place(failed['text'])
    return failed if words and words in str(said or '') else None


def _global_hook(fn: Callable[..., Any], name: str) -> Callable[..., Any]:
    """
    Wrap a node's ``beginGlobal`` or ``endGlobal`` to run as engine work.

    A node global is built and ended inside whichever request touches it
    first or last, but it serves every control that shares it: the hook runs
    with no request current (``rocketlib.process._engine_work``). After the
    outermost ``endGlobal`` the node global's pools close, however it ended;
    a subclass hook calling ``super()`` into the same hook runs the base's
    hook plain. Each hook is tracked on its own, so an ``endGlobal`` called
    inside ``beginGlobal`` (to undo a failed start) still closes the pools. A
    ``beginGlobal`` that raises closes them too, with the items it took and
    never gave back: the engine drops such a node global without ending it.

    Args:
        fn: The node's hook.
        name: The hook's name: ``beginGlobal`` or ``endGlobal``.

    Returns:
        The wrapped hook.
    """
    closes_pools = name == 'endGlobal'

    @functools.wraps(fn)
    def hook(self, *args: Any, **kwargs: Any) -> Any:
        running = _IN_GLOBAL_HOOK.get()
        key = (id(self), name)
        if key in running:
            return fn(self, *args, **kwargs)

        from .process import _defining_pools, _engine_work

        token = _IN_GLOBAL_HOOK.set(running | {key})
        had_binding = name == 'beginGlobal' and bool(getattr(self, '_rr_binding', None))
        if had_binding:
            self.__dict__['_rr_bound_build'] = True
        try:
            # Pools are defined in beginGlobal alone (R389)
            with _engine_work(), _defining_pools(name == 'beginGlobal'):
                try:
                    return fn(self, *args, **kwargs)
                except BaseException as failure:
                    if not closes_pools:
                        _note_failed_start(self, failure)
                    # The engine drops a node global whose beginGlobal fails without
                    # ending it: its pools close here, as after an endGlobal (closing
                    # them twice, after an endGlobal it called itself, is harmless),
                    # and the items it took and never gave back close with them
                    if not closes_pools:
                        try:
                            _close_pools(self, abandon=True)
                        except Exception as e:
                            # The start's own failure is the one raised
                            from .engine import warning

                            warning(f'Closing the pools of a node global whose start failed: {e}')
                    raise
                finally:
                    # Inside the same engine work as the hook, however it ended
                    if closes_pools:
                        _close_pools(self)
        finally:
            if had_binding:
                self.__dict__['_rr_binding'] = None
            _IN_GLOBAL_HOOK.reset(token)

    hook.__rr_global_hook__ = True
    return hook


class IGlobalBase:
    """
    Base class for all IGlobals.

    ONE IGLOBAL PER CALLER per node (plan 4.1 rule 1). The engine keys it by
    the control a request came through, the caller inside it (their org and
    their user) and the fingerprint of the configuration that request
    carried. So one caller's IGlobal is never another caller's, and to a
    caller the node looks like their own engine.

    That is what makes this the place to keep a caller's CONNECTIONS,
    CLIENTS, SESSIONS and CREDENTIALS: they are that caller's, they live as
    long as their slot, and nothing of theirs is ever handed to anyone else.
    Build them in ``beginGlobal`` from ``self.config`` and close them in
    ``endGlobal``. Module scope stays shared by everything in the process
    and holds none of it.

    Two callers with no user of one control and org share that control's own
    slot, so what an anonymous caller's IGlobal holds is the control's rather
    than one person's. The engine builds a slot on that caller's first
    request, from the configuration that request carried, and ends it when
    the server releases the control (it ended, or its configuration changed),
    when the cap on live callers of one control needs the room, or after it
    has been idle for a while. A connection changed while an IGlobal holds it
    takes effect when that IGlobal is next built.

    The engine's slot lock serializes the build, the end and the claim of a
    binding, not the node's own methods. One caller can still have several
    requests in flight on one IGlobal, so mutable state read across I/O that
    releases the GIL, and a client that is not thread-safe, still need their
    own lock here. Per-REQUEST state belongs on the instance
    (``self.caller``, ``self.state``), never here.

    These calls may all be overridden in derived
    classes. The engine will call these functions.
    """

    IEndpoint: IEndpointBase = None
    glb: IFilterGlobal = None
    _config_view: Optional[ConfigView] = None  #: Cached full resolution (see _resolved).
    _config_restricted: Optional[ConfigView] = None  #: Cached node-facing view (see config).

    def preventDefault(self) -> None:
        """
        Raise an exception indicating that there is no default behavior to prevent.
        """
        raise APERR(Ec.PreventDefault, 'No default to prevent')

    # ------------------------------------------------------------------
    # Configuration
    #
    # The engine sets self.glb (the node's identity and connConfig, the
    # control's configuration as an owned dict) before beginGlobal. The
    # schema is the engine-resolved service schema, so the resolver is the
    # schema validation: resolving IS validating. Until C.24 moves node
    # reads to self.config.node.*, glb's own fields keep answering too.
    # ------------------------------------------------------------------

    def _node_info(self) -> NodeInfo:
        """
        Return this node's identity record from glb, for ``config.node``.

        Returns:
            NodeInfo: id, name (else the id), provider (the logical type),
            physicalType, capabilities, controlId.
        """
        glb = self.glb
        node_id = str(getattr(glb, 'id', '') or '')
        return NodeInfo(
            id=node_id,
            name=str(getattr(glb, 'name', '') or node_id),
            provider=str(getattr(glb, 'logicalType', '') or ''),
            physicalType=str(getattr(glb, 'physicalType', '') or ''),
            capabilities=int(getattr(glb, 'capabilities', 0) or 0),
            controlId=str(getattr(glb, 'controlId', '') or ''),
        )

    def _schema(self) -> Dict[str, Any]:
        """
        Return this node's resolved service schema from the engine.

        Returns:
            dict: ``engLib.getServiceSchema(self.glb.logicalType)`` as native dicts.

        Raises:
            ConfigError: The engine knows no service of that logical type.
        """
        from . import engine

        logical_type = self.glb.logicalType
        schema = engine.getServiceSchema(logical_type)
        if schema is None:
            raise ConfigError(f'The service {logical_type} was not found')
        return IJson.toDict(schema)

    def _resolved(self) -> ConfigView:
        """
        Return the full resolved configuration, cached on first use.

        Framework accessor: every value, the param-flagged ones included,
        without the node-facing refusal of ``config``.

        Returns:
            ConfigView: Defaults + connConfig, validated and flattened.
        """
        if self._config_view is None:
            self._config_view = resolveConfig(self._schema(), self.glb.connConfig, node=self._node_info())
        return self._config_view

    @property
    def config(self) -> ConfigView:
        """
        The control's resolved configuration: defaults + connConfig, flattened to the active branch.

        The values are the control's, so a client built from them in
        ``beginGlobal`` is that control's client. Reading a ``param``-flagged key here raises
        ``ConfigError``: a parameter is per call and belongs in
        ``self.settings`` on the instance.
        """
        if self._config_restricted is None:
            self._config_restricted = self._resolved().restricted(refuse_params=True)
        return self._config_restricted

    @property
    def server(self) -> NodeServer:
        """
        This node's ``self.server``, bound to its credential when it has one.

        A node whose service declares ``credentials`` gets a server bound to
        its credential's resolved value (``credential`` in its config, written
        by the server), which names this IGlobal's control; ``beginGlobal`` is
        where it builds its clients and keeps them. Any other node gets the
        shared, unbound ``node_server``.
        """
        # The server's value, read from the control's own config: the resolver
        # skips the key, so self.config never serves it
        conn_config = getattr(self.glb, 'connConfig', None)
        account = conn_config.get(CREDENTIAL_KEY) if isinstance(conn_config, Mapping) else None
        inner = NodeServer(account) if isinstance(account, Mapping) else node_server

        # Wrapped, so credentials(type) can be asked for HERE: beginGlobal is
        # where a node asks for its credential and keeps it. Built on first
        # use and kept - but only once the control's own value is there to
        # build it from, for the reason the instance's property gives: a read
        # before that (a constructor's) is answered unbound and not kept
        if inner is node_server:
            return BindingServer(inner, self)

        server = self.__dict__.get(_SERVER_KEY)
        if server is None:
            server = BindingServer(inner, self)
            self.__dict__[_SERVER_KEY] = server
        return server

    @property
    def process(self) -> 'ProcessApi':
        """
        Processes, threads, event loops and pools for this node (``rocketlib.process``).

        Each call charges the request current when it is made. Pools defined
        on ``self.process.iglobal`` belong to this node global and close after
        its ``endGlobal``.
        """
        from .process import _process_api_of

        return _process_api_of(self)

    def __init_subclass__(cls, **kwargs):
        """Run the subclass's ``beginGlobal`` and ``endGlobal`` as engine work, close its pools after ``endGlobal``, and warn if ``config = None`` shadows ``IGlobalBase.config``."""
        super().__init_subclass__(**kwargs)
        if 'config' in cls.__dict__ and cls.__dict__['config'] is None:
            from .engine import warning

            warning(
                f"{cls.__name__} defines class attribute 'config = None', which shadows the read-only "
                f'IGlobalBase.config property. Remove `config = None` from {cls.__name__} and read `self.config` directly.'
            )
        for name in ('beginGlobal', 'endGlobal'):
            fn = cls.__dict__.get(name)
            if callable(fn) and not getattr(fn, '__rr_global_hook__', False):
                setattr(cls, name, _global_hook(fn, name))

    # -------------------
    # These the following are all overridable by
    # the python implementation driver
    # -------------------
    def beginGlobal(self) -> None:
        """
        Initialize global resources at the beginning of execution.
        """
        pass

    def endGlobal(self) -> None:
        """
        Clean up global resources at the end of execution.
        """
        # Reached through a subclass's super() from its endGlobal: the subclass
        # may still use its pools after this returns, and its wrapper closes
        # them when it ends
        if (id(self), 'endGlobal') not in _IN_GLOBAL_HOOK.get():
            _close_pools(self)


IGlobalBase.beginGlobal = _global_hook(IGlobalBase.beginGlobal, 'beginGlobal')


class IValidatorBase(IGlobalBase):
    """
    Framework default for a node package's ``IValidator``.

    In CONFIG mode the engine constructs this (or the node's own
    ``IValidator`` subclass) instead of ``IGlobal`` and calls
    ``validateConfig``. The default resolves ``self.config``, which is the
    schema validation; a node overrides it only for semantic checks
    (a connectivity probe) and keeps its imports light - rocketlib, stdlib
    and light clients - because ``IGlobal.py``/``IInstance.py`` are never
    imported here.
    """

    def validateConfig(self, syntaxOnly: bool = False) -> None:
        """
        Validate the node's configuration against its schema.

        Args:
            syntaxOnly (bool): True when only the shape is checked (no probes).
                The default has no probes, so the flag changes nothing here.

        Raises:
            ConfigError: The stored configuration does not fit the schema.
        """
        self.config


class IServiceFilterInstance(Protocol):
    """
    Define the engine side of the instance data.
    """

    class IServiceFilterInstance_PipeType(TypedDict):
        """
        Define the shape of pipeType.
        """

        id: str
        logicalType: str
        physicalType: str
        capabilities: int

    currentObject: Entry
    pipeType: IServiceFilterInstance_PipeType
    pipeId: int  #: The pipe SLOT (0..n, reused).
    traceId: int  #: The request tree this instance is serving (monotonic, never reused).
    traceLevel: str  #: The binding's trace level: 'none' / 'metadata' / 'summary' / 'full'.
    next: 'IServiceFilterInstance | None'

    """
    send* functions are used to send data when you are the
    source endpoint.

    write* functions are used to send data to the next filter
    driver in line.
    """

    """
    SOURCE MODE ENDPOINTS
    """

    def sendOpen(self, obj: Entry) -> None:
        """Send an open event for the given object."""
        pass

    def sendTagMetadata(self, metadata: Dict[str, Any]) -> None:
        """Send metadata associated with a tag."""
        pass

    def sendTagBeginObject(self) -> None:
        """Send a signal to begin processing an object."""
        pass

    def sendTagBeginStream(self) -> None:
        """Send a signal to begin a data stream."""
        pass

    def sendTagData(self, data: Any) -> None:
        """Send a chunk of tagged data."""
        pass

    def sendTagEndObject(self) -> None:
        """Send a signal to end processing an object."""
        pass

    def sendTagEndStream(self) -> None:
        """Send a signal to end a data stream."""
        pass

    def sendText(self, text: str) -> None:
        """Send a text string."""
        pass

    def sendTable(self, table: str) -> None:
        """Send a table structure."""
        pass

    def sendJson(self, data: IJson) -> None:
        """Send a JSON object."""
        pass

    def sendAudio(self, action: int, mimeType: str, buffer: bytes) -> None:
        """Send an audio buffer with the given action and MIME type."""
        pass

    def sendVideo(self, action: int, mimeType: str, buffer: bytes) -> None:
        """Send a video buffer with the given action and MIME type."""
        pass

    def sendImage(self, action: int, mimeType: str, buffer: bytes) -> None:
        """Send an image buffer with the given action and MIME type."""
        pass

    def sendQuestions(self, question: 'Question') -> None:
        """Send a question to the engine."""
        pass

    def sendAnswers(self, answer: 'Answer') -> None:
        """Send a single answer to the engine."""
        pass

    def sendDocuments(self, documents: List['Doc']) -> None:
        """Send a list of documents."""
        pass

    def sendClassifications(
        self,
        classifications: Dict[str, Any],
        classificationsPolicies: Dict[str, Any],
        classificationsRules: Dict[str, Any],
    ) -> None:
        """Send classification data."""
        pass

    def sendClassificationContext(self, classifications: Dict[str, Any]) -> None:
        """Send classification context data."""
        pass

    def sendClose(self) -> None:
        """Send a close event."""
        pass

    def addPermissions(self, perm: Dict[str, Any], throwOnError: bool) -> None:
        """Add permissions with error handling based on the throwOnError flag."""
        pass

    def addUserGroupInfo(self, isUser: bool, id: str, authority: str, name: str, local: bool) -> bool:
        """Add user or group information to the system."""
        pass

    def addUserInfo(self, id: str, authority: str, name: str, local: bool) -> bool:
        """Add user information."""
        pass

    def addGroupInfo(self, id: str, authority: str, name: str, local: bool) -> bool:
        """Add group information."""
        pass

    """
    TARGET MODE ENDPOINTS
    """

    def hasListener(self, lane: str) -> bool:
        """
        Return T/F if there are any listeners on the given lane.
        """
        pass

    def getListeners(self) -> List[str]:
        """
        Get the lanes that are being listened to.
        """
        pass

    def getControllerNodeIds(self, classType: str) -> List[str]:
        """
        Get the pipeline node IDs of all nodes connected for a given
        control class type (e.g. ``"tool"``, ``"llm"``).
        """
        pass

    def control(self, filter: str, control: IControl, nodeId: str = '') -> None:
        """Control the instance using the parameters in control.

        When *nodeId* is provided, the control is dispatched directly to that
        specific node instead of walking the full chain.
        """
        pass

    def open(self, obj: Entry) -> None:
        """Open an object."""
        pass

    def writeTag(self, tag: Any) -> None:
        """
        Write the object to the TARGET service.
        """
        pass

    def writeTagBeginObject(self) -> None:
        """
        Send a signal to begin processing an object.
        """
        pass

    def writeTagBeginStream(self) -> None:
        """
        Send a signal to begin a data stream.
        """
        pass

    def writeTagData(self, data: Any) -> None:
        """
        Send a chunk of tagged data.
        """
        pass

    def writeText(self, text: str) -> None:
        """Send a text string."""
        pass

    def writeTable(self, table: str) -> None:
        """Send a table structure."""
        pass

    def writeJson(self, data: IJson) -> None:
        """Send a JSON object."""
        pass

    def writeAudio(self, action: int, mimeType: str, buffer: bytes) -> None:
        """Send an audio buffer with the given action and MIME type."""
        pass

    def writeVideo(self, action: int, mimeType: str, buffer: bytes) -> None:
        """Send a video buffer with the given action and MIME type."""
        pass

    def writeImage(self, action: int, mimeType: str, buffer: bytes) -> None:
        """Send an image buffer with the given action and MIME type."""
        pass

    def writeQuestions(self, question: Question) -> None:
        """Send a question to the engine."""
        pass

    def writeAnswers(self, answer: Answer) -> None:
        """Send a single answer to the engine."""
        pass

    def writeDocuments(self, documents: List[Doc]) -> None:
        """Send a list of documents."""
        pass

    def writeClassifications(
        self, classifications: Dict[str, Any], classificationPolicy: Dict[str, Any], classificationRules: Dict[str, Any]
    ) -> None:
        """Send classification data."""
        pass

    def writeClassificationContext(self, classifications: Dict[str, Any]) -> None:
        """Send classification context data."""
        pass

    def writeTagEndStream(self) -> None:
        """
        Send a signal to end a data stream.
        """
        pass

    def writeTagEndObject(self) -> None:
        """
        Send a signal to end processing an object.
        """
        pass

    def closing(self) -> None:
        """Run the flush pass on the nodes below: each finishes producing its output.

        Refused with ``Ec.Cancelled`` once the request is cancelled.
        """
        pass

    def close(self) -> None:
        """Run the close pass on the nodes below: each releases what it holds. Never refused."""
        pass

    def cancel(self) -> bool:
        """
        Cancel the request this pipe serves, from any thread.

        Accepted until the pipe's close pass begins: the call in flight fails at
        its next node boundary with ``Ec.Cancelled``, the flush pass stops at the
        next node, and the object fails before any node's ``close()``. Refused
        once the close pass has begun: the command is complete, and its real
        result is returned.

        Returns:
            bool: True when the request is cancelled; False when the cancel is too late.
        """
        pass

    def isRequestCancelled(self) -> bool:
        """
        Whether the caller cancelled the request this binding serves.

        A node that waits inside its own code (a provider's long job) asks this
        to see its caller's cancel: the engine checks it only between nodes.
        One read of the pipe's cancel state: it never blocks, and it may be
        called as often as needed, from the node's thread or a worker of the
        call. Once True it stays True for the binding, and every lane write but
        ``close`` is refused with ``Ec.Cancelled``. Not
        ``rocketlib.isCancelled()``, which is the engine or its thread ending.

        Returns:
            bool: True once a cancel was accepted for this request.
        """
        pass

    def sendSSE(self, type: str, /, **data) -> None:
        """
        Send a real-time SSE event for the binding this pipe is serving.

        The engine stamps the event with the binding's slot and request tree; a
        node names only the event's type and fields.
        """
        pass

    def emitTrace(self, op: str, component: str, trace: Optional[Dict[str, Any]] = None) -> None:
        """
        Emit one trace line for the binding this pipe is serving.

        Stamped with the binding's slot and request tree and gated on its trace
        level, like the engine's own trace lines.

        Args:
            op: BEGIN, ENTER, LEAVE or END.
            component: The component the line names: 1 to 256 letters, digits or
                ``_ . : - / @ ( )``; anything else raises ``ValueError``.
            trace: The trace payload.
        """
        pass

    def captureBinding(self) -> Any:
        """
        Capture the binding this pipe is serving now, for a worker that outlives the call.

        Returns:
            The engine's ``IBindingStamp``: read-only ``pipeId`` and ``traceId``, and ``sendSSE``.
        """
        pass


class IServiceFilterPipe(IServiceFilterInstance, Protocol):
    pass


class IFilterInstance(IServiceFilterInstance, Protocol):
    targetObjectPath: str  #: The target object path as a string.
    targetObjectUrl: str  #: The target object URL as a string.

    def invoke(self, classType: str, *args, **kwargs) -> Any:
        """Send a control to invoke a process on another filter.

        This is a convenience wrapper around self.control
        """
        ...

    def sendSSE(self, type: str, /, **data) -> None:
        """Send a real-time SSE event to the UI for this pipe."""
        ...


# =========================================================================
# Media lane normalization
#
# A media lane delivers BEGIN / WRITE... / END, and the call carries no stream
# identifier — only the lane and the MIME type. A consumer therefore keeps one
# slot of state per lane, and reads a fresh BEGIN as proof the previous stream
# ended. When a single object emits several streams on one lane, that next
# BEGIN can arrive while the previous stream's END is still outstanding even
# though every byte has already been delivered, and the consumer throws away a
# complete stream.
#
# The wrapper below closes that for every node at once. It counts the bytes a
# stream receives, compares them against the size the stream's own BEGIN
# declared, and calls the node's own END handler for a stream that got
# everything it promised — before letting the next BEGIN through, and before
# the node's flush, where it writes its output. Consumers see whole streams and
# need no bookkeeping of their own.
# =========================================================================

#: Media handlers wrapped on every subclass, mapped to the lane they serve.
_AVI_MEDIA_METHODS = {'writeImage': 'image', 'writeAudio': 'audio', 'writeVideo': 'video'}


def _avi_declared_size(payload: Any) -> Optional[int]:
    """
    Read the byte count a media BEGIN payload declares, if it declares one.

    A producer describes its stream in whatever JSON it chooses, or not at all, so this
    asks one question of that JSON - does it name a ``size``? - and answers None to
    everything else: no payload, bytes that are not JSON, JSON that is not an object, no
    ``size`` key, or a ``size`` that is not a non-negative whole number. A stream whose
    size is unknown is simply not checked, which is the whole of the rule: this lane may
    hold a producer to a number it declared and to nothing else.

    No key is required of a producer here and none is inferred. There is no marker to
    recognise a description by and nothing to recognise: the LANE already says whether
    these bytes are audio, video or an image.

    Args:
        payload (Any): The raw BEGIN byte slot.

    Returns:
        Optional[int]: The declared size, or None when none was declared.
    """
    if not payload:
        return None
    try:
        data = json.loads(bytes(payload).decode('utf-8'))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    size = data.get('size')
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        return None
    return size


def _avi_object_failed(obj: Any) -> bool:
    """
    Report whether an object is explicitly marked failed.

    Compared with ``is True`` rather than tested for truth on purpose: test harnesses
    build ``currentObject`` from a MagicMock, where every unset attribute is a truthy
    Mock, and a plain truthiness test would read each of them as failed and disable
    the settle everywhere while the tests still passed.

    Args:
        obj (Any): The object to inspect, never None here.

    Returns:
        bool: True only when the flag is genuinely set.
    """
    return getattr(obj, 'objectFailed', False) is True


class _AviLane:
    """One media lane's view of the stream currently travelling over it."""

    __slots__ = ('open', 'mime', 'owner', 'declared', 'written', 'late')

    def __init__(self):
        self.reset()

    def reset(self) -> None:
        """Forget everything about this lane, including any outstanding END debt."""
        self.open = False
        self.mime = ''
        self.owner = None
        self.declared = None
        self.written = 0
        self.late = 0

    @property
    def complete(self) -> bool:
        """
        Whether the stream received exactly the bytes its BEGIN declared, and at least one.

        The declared size is the only completeness signal a lane has: a stream that declared none, fell short,
        ran over or carried nothing is not complete, so nothing is ever committed on a guess.

        Returns:
            bool: True when an END may be delivered in the producer's place.
        """
        # A known size, met exactly, by a stream that carried something
        return self.declared is not None and self.written == self.declared and self.written > 0


def _avi_media_wrapper(method: Callable, lane: str) -> Callable:
    """
    Wrap one media handler so the node sees whole streams.

    Args:
        method (Callable): The subclass's own handler.
        lane (str): The lane it serves — 'image', 'audio' or 'video'.

    Returns:
        Callable: The wrapping handler, stamped so it is never wrapped twice.
    """

    @functools.wraps(method)
    def wrapper(self, action, mimeType, buffer=b''):
        # A sub-subclass calling super() reaches a second live wrapper; the inner one
        # delegates so the bytes are counted once.
        if getattr(self, '_avi_reentrant', False):
            return method(self, action, mimeType, buffer)

        self._avi_reentrant = True
        try:
            state = self._avi_lane(lane)

            if action == AVI_ACTION.BEGIN:
                if state.open:
                    self._avi_settle(lane, state, method)
                    # The displaced stream may still send its own END; owe one swallow.
                    state.late += 1
                state.open = True
                state.mime = mimeType
                state.owner = self._avi_owner()
                state.declared = _avi_declared_size(buffer)
                state.written = 0

            elif action == AVI_ACTION.WRITE:
                state.written += len(buffer) if buffer else 0

            elif action == AVI_ACTION.END:
                if state.open:
                    state.open = False
                elif state.late > 0:
                    state.late -= 1
                    return None

            return method(self, action, mimeType, buffer)
        finally:
            self._avi_reentrant = False

    wrapper.__avi_normalized__ = True
    return wrapper


def _avi_open_wrapper(method: Callable) -> Callable:
    """Wrap open() so media state never crosses an object boundary.

    Takes the node's arguments through untouched: nodes spell this parameter several
    ways, and the wrapper has no interest in it.
    """

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        self._avi_reset_lanes()
        return method(self, *args, **kwargs)

    wrapper.__avi_normalized__ = True
    return wrapper


def _avi_close_wrapper(method: Callable) -> Callable:
    """Wrap close() so a stream the producer never ended is still settled."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        self._avi_settle_lanes()
        return method(self, *args, **kwargs)

    wrapper.__avi_normalized__ = True
    return wrapper


def _avi_flush_wrapper(method: Callable) -> Callable:
    """
    Wrap flush(), or its older name closing(), so a byte-complete stream gets its END before the node's own flush.

    The engine calls one of the two names; a call under the other reaches the node's hook through the base's
    ``flush`` or ``closing``, and a node subclassing another reaches the parent's wrapper through ``super()``.
    However the call arrives, the settle runs once per flush call, in the outermost wrapper.

    Args:
        method (Callable): The subclass's own ``flush`` or ``closing``.

    Returns:
        Callable: The wrapping hook, stamped so it is never wrapped twice.
    """

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        # Step 1: reached from inside another flush wrapper (super(), or the base running one name as the other):
        # that one settled already, so this passes straight through
        if getattr(self, '_avi_flushing', False):
            return method(self, *args, **kwargs)

        # Step 2: the complete streams are ended first, so the node's flush writes their output with the rest;
        # then the node's own body, with the flag held so an inner wrapper does not settle again
        self._avi_flushing = True
        try:
            self._avi_settle_complete_lanes()
            return method(self, *args, **kwargs)
        finally:
            self._avi_flushing = False

    wrapper.__avi_normalized__ = True
    return wrapper


def _avi_default_hook(self, *args, **kwargs) -> None:
    """
    The body of a per-object hook a media node does not define: nothing of its own.

    The wrapper around it (``_avi_open_wrapper``, ``_avi_flush_wrapper``, ``_avi_close_wrapper``) does the work;
    this only stands where the node's own body would.

    Args:
        *args: What the engine passes the hook (``open`` gets the object), unused.
        **kwargs: Unused.
    """
    return None


def _avi_default_hooks(cls: type) -> None:
    """
    Give a node class that consumes a media lane the per-object hooks it does not define, so the engine calls them.

    The engine calls a node's ``open``, its flush hook (``flush``, or ``closing``, the older name) and ``close`` only
    when the node's class defines them: it probes each name against ``IInstanceBase``'s (python-instance.cpp). The
    settle those base bodies carry therefore never ran for a node defining none of them, though it consumes media:
    a byte-complete stream got no END before the flush pass (so text its END produces missed a downstream node that
    writes at its own flush), an unfinished one was never settled or reported at close, and an object's leftover
    END debt crossed into the next object. Each missing hook is given here as the normalization's wrapper around a
    body that does nothing else, which the engine's probe counts as defined. A node that consumes no media lane has
    no stream to settle, and is left with the hooks it defines.

    Each is decided by plain lookup, the engine's own test (``_overrides``): a default is given only under a name the
    class resolves to the base's. The one correction after that is for a subclass defining ``closing`` under a parent
    given the default ``flush``: it takes the base's ``flush`` back, so the engine, which calls ``flush`` when it
    finds both names, calls that ``closing``. This follows single inheritance of node classes (``IInstanceBase``).

    Args:
        cls: The node class being created.
    """
    # Step 1: only a node that consumes a media lane has streams to settle
    if not any(_overrides(cls, name) for name in _AVI_MEDIA_METHODS):
        return

    # Step 2: open clears what the last object left and close settles what is still open, where the node (or a
    # class between it and the base) defines neither
    for name, wrap in (('open', _avi_open_wrapper), ('close', _avi_close_wrapper)):
        if not _overrides(cls, name):
            hook = wrap(_avi_default_hook)
            hook.__avi_default__ = True
            setattr(cls, name, hook)

    # Step 3: the flush hook, under the name the engine calls first, where the node defines neither name: it
    # ends every byte-complete stream before the flush pass reaches the nodes downstream
    if not _overrides(cls, 'flush') and not _overrides(cls, 'closing'):
        hook = _avi_flush_wrapper(_avi_default_hook)
        hook.__avi_default__ = True
        setattr(cls, 'flush', hook)

    # Step 4: a class defining closing under a parent given that default flush takes the base's flush back, so the
    # engine finds no flush in front of the closing and calls the closing, which its own wrapper settles
    if _overrides(cls, 'closing') and getattr(cls.flush, '__avi_default__', False):
        setattr(cls, 'flush', IInstanceBase.flush)


# =========================================================================
# The caller of a binding (plan 4.1 rule 7)
#
# The server stamps who is calling on every frame (_caller, plan 5.3); the
# engine copies it from the pipe onto each instance it constructs, ONCE,
# before beginInstance(). The instance freezes it into a Caller: a tuple
# whose mappings are read-only views over its own copies, so nothing a node
# does to it reaches another instance, the pipe or a later binding. Nothing
# that persists or bills reads identity from here: self.state and
# self.files are stamped by the server from the binding (plan 5.7).
# =========================================================================


class Caller(NamedTuple):
    """
    Who a binding serves: the server-set caller context, frozen (plan 4.1 rule 7).

    Read-only: assigning a field raises, and ``params`` is a read-only
    mapping view (per node id, each a read-only view of that
    node's values by leaf path, read-only at every depth: an object value is
    a read-only view and an array value a tuple).
    """

    controlId: str  #: The control the call came through (transient; never a storage key).
    #: The fingerprint of the control's resolved configuration. The engine
    #: keys an IGlobal by control, org, user AND this, so it no longer names
    #: a set of IGlobals shared by several controls: it says which
    #: configuration this binding's IGlobal was built from.
    globalKey: str
    userId: str  #: The calling user.
    teamId: str  #: The team the control runs under.
    orgId: str  #: The caller's organization.
    address: str  #: The pipe address the call resolved (developerId.pipelineId[.source]).
    rung: str  #: The rung that answered: spec, me, team or public.
    traceLevel: str  #: The binding's trace level ('' = the engine default).
    correlationId: str  #: The server-minted request id.
    params: Mapping  #: Node id -> the call's admitted parameters for that node, by leaf path.


#: The caller of a binding that has none (a scan source's own binding, a test).
NO_CALLER = Caller(
    controlId='',
    globalKey='',
    userId='',
    teamId='',
    orgId='',
    address='',
    rung='',
    traceLevel='',
    correlationId='',
    params=MappingProxyType({}),
)


def _frozen(value: Any) -> Any:
    """
    A read-only copy of a parameter value, at every depth.

    Mappings become read-only views over private dicts and lists become
    tuples, so no part of a caller's params can be changed through the
    caller; ``ConfigView.overlay`` takes a plain copy back.
    """
    if isinstance(value, Mapping):
        return MappingProxyType({str(name): _frozen(member) for name, member in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_frozen(member) for member in value)
    return copy.deepcopy(value)


def freeze_caller(envelope: Any) -> Caller:
    """
    Freeze a server-set ``_caller`` envelope into a ``Caller``.

    Args:
        envelope: The dict the server stamped (or a ``Caller`` already frozen).

    Returns:
        Caller: Strings for the identity fields, and a read-only view over a
        private copy of ``params``.

    Raises:
        TypeError: ``envelope`` is not a mapping.
    """
    if isinstance(envelope, Caller):
        return envelope
    if not isinstance(envelope, Mapping):
        raise TypeError(f'a caller context is a mapping, got {type(envelope).__name__}')

    def text(name: str) -> str:
        value = envelope.get(name)
        return '' if value is None else str(value)

    params = envelope.get('params') if isinstance(envelope.get('params'), Mapping) else {}
    return Caller(
        controlId=text('controlId'),
        globalKey=text('globalKey'),
        userId=text('userId'),
        teamId=text('teamId'),
        orgId=text('orgId'),
        address=text('address'),
        rung=text('rung'),
        traceLevel=text('traceLevel'),
        correlationId=text('correlationId'),
        params=MappingProxyType(
            {str(node): _frozen(values) for node, values in params.items() if isinstance(values, Mapping)}
        ),
    )


#: Where an instance keeps its frozen caller and its doors (instance dict keys).
_CALLER_KEY = '_rocketlib_caller'
_STATE_KEY = '_rocketlib_state'
_FILES_KEY = '_rocketlib_files'
_DATABASE_KEY = '_rocketlib_database'
_VECTOR_KEY = '_rocketlib_vector'
_GRAPH_KEY = '_rocketlib_graph'

#: The doors that hold a handle on the server, which ``endInstance`` closes (each for every scope word taken).
_HANDLE_DOOR_KEYS = (_DATABASE_KEY, _VECTOR_KEY, _GRAPH_KEY)


def _close_instance_doors(instance: Any) -> None:
    """
    Close every database, vector and graph door an instance built, for every scope word; never raises.

    The doors an instance built are the ones under its door keys: each holds
    the binding's door of its kind for every word taken through ``team``,
    ``org``, ``at()`` or ``scope()``, so closing each of those closes them all.

    Args:
        instance: The node's IInstance.
    """
    doors = getattr(instance, '__dict__', None) or {}
    for key in _HANDLE_DOOR_KEYS:
        door = doors.get(key)
        if door is None:
            continue
        try:
            door._close_every_scope()
        except Exception:  # noqa: BLE001 - a close failure never escapes endInstance; the server closes the handle at the binding's end
            pass


#: Where an instance keeps its server (``self.server``), built on first use
#: and cached, on the same terms as the doors above
_SERVER_KEY = '_rocketlib_server'


class BindingLogger:
    """
    A node's message channel bound to ONE binding.

    Taken with ``IInstanceBase.logger()`` inside a call, it keeps emitting under
    that binding from a worker thread or asyncio task after the pipe has moved on
    to the next holder. ``debug`` / ``warning`` / ``error`` go to the engine log
    like the module-level functions; ``sendSSE`` names the captured binding.
    The binding is the engine's stamp (``captureBinding``): a node cannot make
    one or change it, so its events name only a binding it was given.
    """

    def __init__(self, stamp: Any):
        """
        Hold a binding the engine captured.

        Args:
            stamp: The engine's ``IBindingStamp`` from ``instance.captureBinding()``.
        """
        self._stamp = stamp

    @property
    def pipeId(self) -> int:
        """The pipe slot at capture."""
        return self._stamp.pipeId

    @property
    def traceId(self) -> int:
        """The request tree at capture."""
        return self._stamp.traceId

    def debug(self, *args) -> None:
        """Output a debug message to the engine log (not binding-tagged; the module-level ``debug``)."""
        from .engine import debug

        debug(*args)

    def warning(self, *args) -> None:
        """Output a warning to the engine log (not binding-tagged; the module-level ``warning``)."""
        from .engine import warning

        warning(*args)

    def error(self, *args) -> None:
        """Output an error to the engine log (not binding-tagged; the module-level ``error``)."""
        from .engine import error

        error(*args)

    def sendSSE(self, type: str, /, **data) -> None:
        """Send a real-time SSE event for the captured binding; the engine stamps its ids."""
        self._stamp.sendSSE(type, **data)


def _overrides(cls: type, name: str) -> bool:
    """
    Whether a node class defines its own ``name`` rather than inheriting ``IInstanceBase``'s.

    The test the engine makes when it probes a node class (python-instance.cpp):
    the attribute read through the class is not the base's own function. A
    method defined anywhere between the node class and the base counts.

    Args:
        cls: The node's class.
        name: The method name.

    Returns:
        bool: True when the class resolves ``name`` to something other than the base's.
    """
    return getattr(cls, name, None) is not getattr(IInstanceBase, name)


class IInstanceBase:
    """
    Base class for all IInstances.

    These calls may all be overridden in derived
    classes. The engine will call these functions.

    Media lanes are normalized for every subclass (see the block above). A handler
    for ``writeImage``/``writeAudio``/``writeVideo`` receives, per stream, exactly
    one BEGIN, zero or more WRITEs, and at most one END. That END is either the
    producer's own, forwarded exactly as it arrives, or one this base supplies in its
    place — when the next stream begins on the lane, before the node's flush, or as
    the object closes.

    The base supplies one only for a stream that received every byte its BEGIN
    declared, so the guarantee is this and no more: a stream displaced by the next
    BEGIN, or still open when the object closes, is either ended or reported — never
    dropped in silence. One case is deliberately left out of that: a stream that
    neither promised bytes nor delivered any goes without an END and without a word,
    having lost nothing. A producer's own END is never checked against the declared
    size, so a handler that must know its bytes are whole still checks them itself.

    Before each flush the base ends only a stream that has all its declared bytes, so
    the output the node writes in ``flush`` includes it. A stream still short of its
    size is left as it is there, neither ended nor reported: flush may run more than
    once and the stream may still be arriving. The close settles or reports it.

    A displaced stream that carried no bytes, fell short of what it declared, or
    declared nothing at all gets no END; the handler learns of it from the next BEGIN
    on that lane, or from ``open()``, and must release whatever it holds there. A
    handler owning an external resource (a write handle, a decoder) should also
    release it in its own ``close()``, which always runs.

    All of this follows single inheritance of node classes. A media handler or a
    per-object hook (``open``, ``flush`` or ``closing``, ``close``) is wrapped where
    a node class defines it in its own body, and a subclass inherits that wrapper.
    One a node takes from a class outside this hierarchy (a mixin among its bases)
    is not wrapped, and under multiple inheritance a media base's default hook can
    resolve ahead of a hook another base defines. A node combining classes that
    define any of these methods defines the method in its own body and calls
    theirs from it, so the normalization runs around them.
    """

    IEndpoint: IEndpointBase = None  #: Endpoint instance for communication.
    IGlobal: IGlobalBase = None  #: The IGlobal of this binding's CONTROL, assigned by the engine.
    #: The engine's filter instance for this binding, through a handle
    #: (``engLib.IBoundInstance``) that forwards to it while this call lasts
    #: and refuses any use once its pipe is put back (R325).
    instance: IFilterInstance = None

    # An instance lives exactly ONE binding (plan 4.1 rule 2): the engine
    # constructs it on the binding's first touch, binds the pipe's caller
    # context in before beginInstance() (the one write to _caller), and drops
    # it at putPipe(). The caller never changes on a live instance and the
    # settings view is computed once; a worker thread keeps the instance it
    # captured.
    _settings: Optional[ConfigView] = None  #: The settings view, built on first read.

    """
    These are all the overrides to provide
    the driver funtionality.
    """

    # ------------------------------------------------------------------
    # The caller (plan 4.1 rule 7)
    #
    # _caller is the engine's door in: python-instance.cpp writes the pipe's
    # caller context to it once, and it freezes into a Caller. caller is the
    # node's door out. A second write raises, and so does every assignment
    # to the Caller or its mappings.
    # ------------------------------------------------------------------

    @property
    def _caller(self) -> Optional[Caller]:
        """The binding's caller as the engine bound it, frozen; None when the binding has none."""
        return self.__dict__.get(_CALLER_KEY)

    @_caller.setter
    def _caller(self, envelope: Any) -> None:
        """
        Bind the binding's caller, once.

        Args:
            envelope: The server-set ``_caller`` dict from the pipe.

        Raises:
            AttributeError: A caller is already bound to this instance.
            TypeError: ``envelope`` is not a caller context.
        """
        if _CALLER_KEY in self.__dict__:
            raise AttributeError(
                'the caller is bound once, by the engine, before beginInstance(); it cannot be replaced'
            )
        self.__dict__[_CALLER_KEY] = freeze_caller(envelope)

    @property
    def caller(self) -> Caller:
        """
        Who this binding serves: read-only, bound once by the engine (plan 4.1 rule 7).

        For the node's own decisions and logs only: what persists is stamped by
        the server from the binding (``self.state``, ``self.files``), never
        from here. ``NO_CALLER`` when the binding has no caller.
        """
        return self._caller or NO_CALLER

    @property
    def settings(self) -> ConfigView:
        """
        This call's effective configuration: IGlobal.config (+) the caller's params for this node.

        Returns:
            ConfigView: Flattened to the active branch of THIS call (a
            selector among the params re-resolves it, plan 5.1);
            ``param``-flagged keys are served here (and only here). With no
            caller this is the control's config unchanged.
        """
        if self._settings is None:
            # The server keys a node's params by its component id: config.node.id
            config = self.IGlobal.config
            self._settings = config.overlay(self.caller.params.get(config.node.id))
        return self._settings

    # ------------------------------------------------------------------
    # The storage doors (plan 5.7)
    #
    # Each names this instance's OWN binding: the correlationId of the caller
    # the engine froze into it at bind, never anything read off the shared
    # pipe (which serves the next binding after putPipe()). The server ends
    # that id with the binding, so an instance kept past it reaches nothing.
    # Whose scope each reaches the server decides from the binding; a node
    # names a scope word at most (``self.state.at('@team')``,
    # ``self.database.team``). The database, vector and graph doors hold a
    # handle on the server, which the server closes when the binding ends
    # (rolling back an open transaction); the base endInstance closes them
    # sooner for a node that reaches it.
    # ------------------------------------------------------------------

    @property
    def process(self) -> 'ProcessApi':
        """
        ``self.process`` of this binding's node global: processes, threads, event loops and pools.

        Each call charges the request current when it is made, which inside a
        binding's work is this binding's request.
        """
        from .process import _process_api_of

        return _process_api_of(self.IGlobal if self.IGlobal is not None else self)

    @property
    def state(self) -> NodeState:
        """Small JSON values that survive a call, in the scope the server resolves for this binding (plan 5.7)."""
        # One door per instance, built on first use. It reads the binding frozen
        # at bind at each request, never at its own construction: the engine
        # binds the caller after the node's constructor ran, so a door a
        # constructor built is the one kept and still names the binding. Two
        # threads building it at once keep one: the door holds its locks' tokens
        door = self.__dict__.get(_STATE_KEY)
        if door is None:
            door = self.__dict__.setdefault(_STATE_KEY, NodeState(self._bound_correlation_id))
        return door

    @property
    def files(self) -> NodeFiles:
        """
        The ``.node-storage`` folder of the scope the server resolves for this binding (plan 5.7).

        ``self.files.tmp`` is the same scope's ``.tmp`` folder: the one a
        client's own ``.tmp/...`` path names, for what a caller uploads and
        what a node generates.
        """
        # One door per instance, built on first use; like the state door it reads the binding at each request
        door = self.__dict__.get(_FILES_KEY)
        if door is None:
            door = self.__dict__.setdefault(_FILES_KEY, NodeFiles(self._bound_correlation_id))
        return door

    @property
    def database(self) -> NodeDatabase:
        """SQL on the database of the scope the server resolves for this binding (R7); closed at ``endInstance``."""
        # One door per instance, built on first use, reading the binding at each
        # request like the state door. Two threads building it at once keep one,
        # so endInstance finds every handle it opened
        door = self.__dict__.get(_DATABASE_KEY)
        if door is None:
            door = self.__dict__.setdefault(_DATABASE_KEY, NodeDatabase(self._bound_correlation_id))
        return door

    @property
    def vector(self) -> NodeVector:
        """The vector collections of the scope the server resolves for this binding (R7); closed at ``endInstance``."""
        door = self.__dict__.get(_VECTOR_KEY)
        if door is None:
            door = self.__dict__.setdefault(_VECTOR_KEY, NodeVector(self._bound_correlation_id))
        return door

    @property
    def graph(self) -> NodeGraph:
        """The graphs of the scope the server resolves for this binding (R7); closed at ``endInstance``."""
        door = self.__dict__.get(_GRAPH_KEY)
        if door is None:
            door = self.__dict__.setdefault(_GRAPH_KEY, NodeGraph(self._bound_correlation_id))
        return door

    @property
    def server(self) -> NodeServer:
        """
        The IGlobal's ``self.server``; build clients in ``beginGlobal`` and keep them there.

        Unlike the storage doors it names no binding: it is the IGlobal's,
        bound to the node's credential when it has one, which names the
        control. ``credentials(type)`` asks the server for this node's
        credential, which a node calls in ``beginGlobal`` and keeps on the
        IGlobal.
        """
        # The engine builds this object and only THEN binds its IGlobal
        # (python-instance.cpp), so a node that reads self.server in its own
        # constructor has no IGlobal yet. Such a read is answered from the
        # unbound server and NOT kept: caching it there would serve the
        # unbound one for the rest of the binding, which is what the IGlobal
        # exists to replace
        if self.IGlobal is None:
            return BindingServer(node_server, self)

        server = self.__dict__.get(_SERVER_KEY)
        if server is None:
            # The engine handle rides with it: the ENGINE names the node and
            # the binding for a credential request, so neither comes from
            # anything node code passes
            server = BindingServer(self.IGlobal.server, self)
            self.__dict__[_SERVER_KEY] = server
        return server

    def _bound_correlation_id(self) -> str:
        """
        The ``correlationId`` of the binding the engine bound to this instance, read when a door sends a request.

        Returns:
            The id frozen with the caller at bind; ``''`` before the bind and for a binding with no caller.
        """
        return self.caller.correlationId

    # ------------------------------------------------------------------
    # Binding identity
    #
    # Every instance of one getPipe() shares one pipe object, so the id
    # below is the same for the whole chain. The slot (pipeId) is reused;
    # the trace id never is.
    # ------------------------------------------------------------------

    @property
    def traceId(self) -> int:
        """The request tree this instance is serving: one id for every pipe the request opens."""
        return self.instance.traceId

    def getPipe(self, traceLevel: Optional[str] = None) -> IServiceFilterPipe:
        """
        Open a sub-pipe from inside this binding.

        The sub-pipe joins this binding's tree: it reports the same ``traceId``
        and inherits its trace level, so its trace and SSE reach the same control as
        the request that caused them. The binding's caller context comes with it:
        the engine carries this pipe's caller onto the sub-pipe as it hands it
        out, and binds it into each of its instances as it constructs them, so
        its nodes read this call's ``settings``. Nothing here sets it, and the
        caller cannot be set from Python at all.

        Args:
            traceLevel: Ignored when inside a binding (the joined pipe inherits);
                kept for the case where the instance has no binding yet.

        Returns:
            IServiceFilterPipe: The bound pipe; return it with ``putPipe``.
        """
        return self.IEndpoint.endpoint.getPipe(traceLevel, parent=self.instance)

    def putPipe(self, pipe: IServiceFilterPipe) -> None:
        """Return a sub-pipe taken with ``getPipe``; the engine ends its instances and clears the caller."""
        self.IEndpoint.endpoint.putPipe(pipe)

    def logger(self) -> 'BindingLogger':
        """
        Capture this binding for a worker thread or asyncio task.

        ``self.instance`` refuses any use once the call's pipe is put back
        (R325); a thread the node spawns can outlive that. Take the logger
        inside the call and use it from the worker instead: ``sendSSE`` names
        the captured binding. ``debug`` / ``warning`` /
        ``error`` write to the engine log, which carries no binding, exactly like
        the module-level functions; they are on the logger so a worker holds one
        object for all its output.

        Returns:
            BindingLogger: sendSSE tagged with this binding, plus the engine log calls.
        """
        return BindingLogger(self.instance.captureBinding())

    # ------------------------------------------------------------------
    # Media lane normalization
    #
    # Wrapping every subclass, rather than offering a mixin or a hook to
    # inherit from, is the point: a node that merely defines writeImage()
    # would silently miss any scheme it had to remember to join, and that
    # silence is the failure this exists to remove.
    # ------------------------------------------------------------------

    def __init_subclass__(cls, **kwargs):
        """Wrap the subclass's media and per-object handlers with the AVI normalization.

        Only what the subclass defines itself is wrapped, once: an inherited handler is already its parent's
        wrapper. Both names of the flush hook are wrapped, since the engine calls whichever one the node defines.
        A subclass that consumes a media lane is then given the per-object hooks it lacks (``_avi_default_hooks``),
        since the engine calls only the hooks a node defines.

        """
        super().__init_subclass__(**kwargs)
        if 'settings' in cls.__dict__ and cls.__dict__['settings'] is None:
            from .engine import warning

            warning(
                f"{cls.__name__} defines class attribute 'settings = None', which shadows the read-only "
                f'IInstanceBase.settings property. Remove `settings = None` from {cls.__name__} and read `self.settings` directly.'
            )

        # Step 1: each media handler counts its stream's bytes and settles a displaced one
        for name, lane in _AVI_MEDIA_METHODS.items():
            fn = cls.__dict__.get(name)
            if callable(fn) and not getattr(fn, '__avi_normalized__', False):
                setattr(cls, name, _avi_media_wrapper(fn, lane))

        # Step 2: the per-object hooks: open clears what the last object left, flush ends what is complete before
        # the node writes its output, close settles or reports what is left
        hooks = (
            ('open', _avi_open_wrapper),
            ('flush', _avi_flush_wrapper),
            ('closing', _avi_flush_wrapper),
            ('close', _avi_close_wrapper),
        )
        for name, wrap in hooks:
            fn = cls.__dict__.get(name)
            if callable(fn) and not getattr(fn, '__avi_normalized__', False):
                setattr(cls, name, wrap(fn))

        # Step 3: a media node is given the per-object hooks it lacks, so the engine calls the settle in them
        _avi_default_hooks(cls)

    def _avi_lane(self, lane: str) -> '_AviLane':
        """
        Return this lane's stream state, created on first use.

        Built lazily because not every node calls ``super().__init__()`` — several
        define no ``__init__`` at all — so there is no constructor to rely on.

        Args:
            lane (str): The media lane.

        Returns:
            _AviLane: The lane's state, owned by this instance alone.
        """
        lanes = getattr(self, '_avi_lanes', None)
        if lanes is None:
            lanes = {}
            self._avi_lanes = lanes
        state = lanes.get(lane)
        if state is None:
            state = lanes[lane] = _AviLane()
        return state

    def _avi_current_object(self) -> Any:
        """
        Return the object a stream should be attributed to, or None.

        Both hops are genuinely nullable: ``instance`` defaults to None on this
        class, and the engine clears ``currentEntry`` again when an object fails
        to open.

        Returns:
            Any: The current object, or None when there is not one.
        """
        return getattr(getattr(self, 'instance', None), 'currentObject', None)

    def _avi_owner(self) -> Optional[str]:
        """
        Return a label for the object owning a stream, for the log line.

        Captured at BEGIN and kept on the lane, never read back later: by the time
        ``open()`` reports a lost stream the current object has already advanced to
        the next one, and naming that one would send a reader to the wrong input.

        Returns:
            Optional[str]: The object's name, else its id, else None.
        """
        obj = self._avi_current_object()
        if obj is None:
            return None
        if getattr(obj, 'hasName', False):
            name = getattr(obj, 'name', None)
            if name:
                return str(name)
        objectId = getattr(obj, 'objectId', None)
        return str(objectId) if objectId else None

    def _avi_invoke(self, method: Callable, action: int, mimeType: str, buffer: bytes) -> None:
        """
        Call a media handler for a stream the engine is not waiting on.

        Handlers commonly end in ``preventDefault()``, which raises; nothing is
        waiting on a synthesized call, so that signal is swallowed. Every other
        error propagates exactly as it would from a real END — a decoder reporting
        a failure off its background thread still fails the object.

        Args:
            method (Callable): The subclass's own (unwrapped) handler.
            action (int): The AVI action to deliver.
            mimeType (str): The MIME type of the stream being closed out.
            buffer (bytes): The payload slot, empty for a synthesized END.
        """
        # Held for the whole call: a node subclassing another node reaches the parent's
        # wrapper through super(), and that wrapper must pass straight through rather
        # than run the state machine a second time for an END this code already handled.
        previous = getattr(self, '_avi_reentrant', False)
        self._avi_reentrant = True
        try:
            method(self, action, mimeType, buffer)
        except APERR as e:
            if e.ec != Ec.PreventDefault:
                raise
        finally:
            self._avi_reentrant = previous

    def _avi_warn_lost(self, lane: str, state: '_AviLane', reason: str = 'it could not be settled') -> None:
        """
        Report a pending stream that was dropped.

        Silent for a stream that promised nothing and delivered nothing: that is an
        empty stream rather than a loss, and a line firing on ordinary traffic is
        one nobody reads.

        Args:
            lane (str): The media lane.
            state (_AviLane): The lane's state, still holding the lost stream.
            reason (str): Why the stream went unsettled. Named rather than assumed:
                a complete stream held back because its object failed reads as a
                truncated one otherwise, and sends the reader hunting for a cut-off
                that never happened.
        """
        if not state.written and not state.declared:
            return

        # Imported here: engine.py imports this module, so a module-level import
        # would be circular.
        from .engine import warning

        warning(
            f'media lane {lane}: dropped a stream, {reason} '
            f'(object={state.owner}, mime={state.mime}, '
            f'declared={state.declared}, written={state.written})'
        )

    def _avi_settle(self, lane: str, state: '_AviLane', method: Callable) -> None:
        """
        Close out a pending stream that received every byte it declared.

        Delivers the END the producer never sent, so the commit path the stream
        would have taken anyway is the one that runs. A stream that fell short,
        carried no bytes, or declared no size gets no END and is reported instead:
        the declared size is the only completeness signal available, so nothing is
        committed on a guess.

        Args:
            lane (str): The media lane.
            state (_AviLane): The lane's state.
            method (Callable): The subclass's own (unwrapped) handler.
        """
        # A stream with every byte it declared gets the END its producer never sent; any other is reported lost
        if state.complete:
            self._avi_invoke(method, AVI_ACTION.END, state.mime, b'')
            return
        self._avi_warn_lost(lane, state)

    def _avi_handler(self, lane: str) -> Optional[Callable]:
        """
        Return the subclass's own handler for a lane, unwrapped.

        Args:
            lane (str): The media lane.

        Returns:
            Optional[Callable]: The underlying function, or None when this node does
            not consume the lane.
        """
        for name, served in _AVI_MEDIA_METHODS.items():
            if served != lane:
                continue
            fn = getattr(type(self), name, None)
            return getattr(fn, '__wrapped__', fn)
        return None

    def _avi_settle_lanes(self) -> None:
        """
        Settle whatever is still open as the object closes.

        ``close()`` is the last point at which ``currentObject`` is still the
        stream's own object: the engine clears it right after the close pass and
        ``open()`` advances it to the next one, so this is the last per-object place
        a synthesized END can be attributed correctly. A failed object settles nothing — it must
        not publish output it would never otherwise have produced — and its pending
        streams are reported with that as the stated reason.

        Every open lane is marked closed here, whichever way it went, so ``open()``
        does not report the same loss a second time.
        """
        lanes = getattr(self, '_avi_lanes', None)
        if not lanes:
            return

        obj = self._avi_current_object()
        reason = None
        if obj is None:
            reason = 'its object is no longer current'
        elif _avi_object_failed(obj):
            reason = 'its object failed'

        for lane, state in lanes.items():
            if not state.open:
                continue
            if reason is not None:
                self._avi_warn_lost(lane, state, reason)
            else:
                method = self._avi_handler(lane)
                if method is not None:
                    self._avi_settle(lane, state, method)
            state.open = False

    def _avi_settle_complete_lanes(self) -> None:
        """
        End every open stream that has received all its declared bytes, before the node flushes.

        ``flush`` runs before ``close``, while the object is current, and is where a node writes its output. A
        stream whose producer never sent its END would otherwise be ended only at close, after that output went,
        and its content would be lost to it. Only a byte-complete stream is touched here: flush may run more than
        once, and a stream short of its declared size may still be arriving, so it stays open and unreported for a
        later flush, or for the close-time settle (``_avi_settle_lanes``), which ends or reports whatever is left.
        A failed object, or no current object, settles nothing: it must not publish output it would never
        otherwise have produced, and the close reports its streams with that reason.
        """
        # Step 1: nothing has streamed through this node
        lanes = getattr(self, '_avi_lanes', None)
        if not lanes:
            return

        # Step 2: only the stream's own object, current and not failed, may have its output written
        obj = self._avi_current_object()
        if obj is None or _avi_object_failed(obj):
            return

        # Step 3: each open, byte-complete lane gets its END through the node's own handler
        for lane, state in lanes.items():
            if not state.open or not state.complete:
                continue
            method = self._avi_handler(lane)
            if method is None:
                continue
            # Closed before the END runs, as the producer's own END closes it, and owed one swallow: the producer
            # may still send that END later, and the node must not receive a second one for the stream
            state.open = False
            state.late += 1
            self._avi_invoke(method, AVI_ACTION.END, state.mime, b'')

    def _avi_reset_lanes(self) -> None:
        """
        Report and clear whatever the finished object left pending, and start the numbering again.

        Runs from ``open()``, which reports but never commits: the current object is
        already the next one by then. The reset matters in its own right — an object
        can end still owing trailing ENDs, and carrying that debt across the boundary
        would swallow the next object's genuine ones.

        It also clears the producer's stream numbering (``descriptor.next_stream_index``
        keeps its count under ``_stream_counts``), because ``stream_index`` counts per
        OBJECT and this is the object boundary. That helper also starts again when the
        current object's id changes, but an id is not a boundary: a held pipe can close an
        object and reopen THE SAME id on this same instance, and then the id has not
        changed while the object has. The open is the boundary, so the open clears it.
        """
        for lane, state in (getattr(self, '_avi_lanes', None) or {}).items():
            if state.open:
                self._avi_warn_lost(lane, state)
            state.reset()
        # The next object's first stream on any lane is 0 again
        if getattr(self, '_stream_counts', None) is not None:
            self._stream_counts = {}

    def preventDefault(self) -> None:
        """Prevent the default action from occurring."""
        raise APERR(Ec.PreventDefault, 'No default to prevent')

    def invoke(self, *args, **kwargs) -> Any:
        """Handle an incoming invoke call from the engine control-plane.

        The engine calls control() -> invoke() on each driver in the chain
        until one handles the request (returns without raising) or all raise
        PreventDefault.

        This base implementation auto-dispatches using decorator metadata:

        1. ``tool.*`` ops — routed to ``@tool_function`` decorated methods.
           These are the tool entry points that agents discover and call.
           tool.query returns descriptors; tool.invoke calls the method.

        2. Any other op — routed to ``@invoke_function`` decorated methods.
           The method name IS the op name (e.g. ``def ask(self, param)``
           handles ``op='ask'``).

        3. No match — raises PreventDefault so the engine tries the next
           driver in the chain.

        Subclasses can still override invoke() directly for custom routing.
        If no decorators are present, the behaviour is identical to the
        original: raise InvalidParam.
        """
        param = args[0] if args else None
        op = self._get_op(param)

        if isinstance(op, str):
            # Tool ops get special handling: tool.query aggregates
            # descriptors across nodes; tool.invoke dispatches by
            # tool_name.  See _dispatch_tool() for the full protocol.
            if op.startswith('tool.'):
                return self._dispatch_tool(param, op)

            # Simple invoke dispatch: op name maps directly to method
            # name.  e.g. op='ask' dispatches to @invoke_function 'ask'.
            invoke_methods = self._collect_invoke_methods()
            if op in invoke_methods:
                return invoke_methods[op](param)

        # Nothing matched — tell the engine to try the next driver.
        driver_name = getattr(getattr(self.IGlobal, 'glb', None), 'logicalType', type(self).__name__)
        raise APERR(Ec.InvalidParam, f'Driver {driver_name} does not accept invoke calls')

    # ------------------------------------------------------------------
    # Decorator introspection
    #
    # These walk the class MRO looking for methods stamped by
    # @invoke_function or @tool_function and return them as dicts
    # keyed by their dispatch name (op name or tool name).
    # ------------------------------------------------------------------

    def _collect_invoke_methods(self) -> Dict[str, Callable]:
        """Find all @invoke_function methods on this instance.

        Returns: { op_name: bound_method }
        e.g. { 'ask': <bound method ask>, 'getContextLength': <bound method ...> }
        """
        methods: Dict[str, Callable] = {}
        for name in dir(type(self)):
            attr = getattr(type(self), name, None)
            if attr is not None and hasattr(attr, '__invoke_op__'):
                methods[attr.__invoke_op__] = getattr(self, name)
        return methods

    def _collect_tool_methods(self) -> Dict[str, Callable]:
        """Find all @tool_function methods on this instance.

        Returns: { tool_name: bound_method }
        e.g. { 'get_data': <bound method get_data>, 'get_schema': <bound method ...> }
        """
        methods: Dict[str, Callable] = {}
        for name in dir(type(self)):
            attr = getattr(type(self), name, None)
            if attr is not None and hasattr(attr, '__tool_meta__'):
                methods[name] = getattr(self, name)
        return methods

    # ------------------------------------------------------------------
    # Tool descriptor building
    #
    # Reads the __tool_meta__ stamped by @tool_function on each method
    # and assembles ToolDescriptor dicts for tool.query responses.
    #
    # Each @tool_function parameter (input_schema, description, etc.)
    # can be either a static value or a callable(self) that is resolved
    # here at query time — this lets descriptors reference runtime config
    # like self.IGlobal.db_description or self._db_display_name().
    # ------------------------------------------------------------------

    def _build_tool_descriptors(self, methods: Dict[str, Callable]) -> List[ToolDescriptor]:
        """Build ToolDescriptor dicts from @tool_function metadata.

        The user-entered tool description (from the node's "tool" config
        field) is auto-prepended to every tool's description so the LLM
        sees context like "Database of world cities" before the fixed
        tool description.
        """
        # The user-entered description from the node config panel.
        # e.g. "This is a database of world cities and populations"
        user_desc = self._tool_config_description()
        descriptors: List[ToolDescriptor] = []

        for tool_name, method in methods.items():
            meta = method.__tool_meta__

            # --- Description ---
            # Resolve: static string, callable(self), or fall back to docstring.
            raw_desc = meta['description']
            raw_desc = raw_desc(self) if callable(raw_desc) else raw_desc
            if raw_desc is None:
                raw_desc = (method.__doc__ or '').strip()

            # Prepend the user's config description if present.
            # Result: "Database of world cities Accepts natural language..."
            if user_desc:
                full_desc = f'{user_desc} {raw_desc}'
            else:
                full_desc = raw_desc

            # --- Input schema ---
            # Resolve: static dict or callable(self) for dynamic schemas.
            input_schema = meta['input_schema']
            input_schema = input_schema(self) if callable(input_schema) else input_schema

            descriptor: ToolDescriptor = {
                'name': tool_name,
                'description': full_desc,
                'inputSchema': input_schema,
            }

            # --- Output schema (optional) ---
            output_schema = meta['output_schema']
            output_schema = output_schema(self) if callable(output_schema) else output_schema
            if output_schema:
                descriptor['outputSchema'] = output_schema

            descriptors.append(descriptor)
        return descriptors

    # ------------------------------------------------------------------
    # Tool dispatch
    #
    # Handles the tool.* control-plane protocol:
    #
    # - tool.query: Every tool node in the chain appends its descriptors
    #   to param.tools, then raises PreventDefault so the engine continues
    #   to the next node. The caller collects the full catalog.
    #
    # - tool.invoke: Finds the @tool_function method matching tool_name
    #   and calls it with the input payload. If this node doesn't own the
    #   tool, raises PreventDefault so the next node can try.
    # ------------------------------------------------------------------

    def _dispatch_tool(self, param: Any, op: str) -> Any:
        """Route tool.query and tool.invoke to the appropriate handler."""
        methods = self._collect_tool_methods()
        has_dynamic = type(self)._tool_query_dynamic is not IInstanceBase._tool_query_dynamic

        # Nothing to dispatch — let the next node in the chain try.
        if not methods and not has_dynamic:
            raise APERR(Ec.PreventDefault, 'no tool methods')

        if op == 'tool.query':
            # Build descriptors from all @tool_function methods on this node,
            # plus any dynamically discovered tools (e.g. MCP).
            descriptors = self._build_tool_descriptors(methods)
            descriptors.extend(self._tool_query_dynamic())

            # Add our descriptors to the shared param.tools list.
            # The engine walks every tool node in the chain — each one
            # appends here, building the full catalog.
            existing = self._get_param_field(param, 'tools')
            if isinstance(existing, list):
                existing.extend(descriptors)
                self._set_param_field(param, 'tools', existing)

            # PreventDefault tells the engine to continue to the next
            # tool node in the chain (every node contributes).
            raise APERR(Ec.PreventDefault, 'tool.query: continue chain')

        elif op == 'tool.invoke':
            tool_name = self._get_param_field(param, 'tool_name')
            input_obj = self._get_param_field(param, 'input')

            if not isinstance(tool_name, str) or not tool_name.strip():
                raise ValueError('tool_name must be a non-empty string')
            tool_name = tool_name.strip()

            # Try static @tool_function methods first
            if tool_name in methods:
                output = methods[tool_name](input_obj)

            # Then try dynamic tools (MCP etc.)
            elif has_dynamic:
                output = self._tool_invoke_dynamic(tool_name=tool_name, input_obj=input_obj)

            # This node doesn't own this tool — let the next node try.
            else:
                raise APERR(Ec.PreventDefault, f'tool.invoke: {tool_name} not owned')

            # Write the output back into the param object so the caller
            # can read it from param.output after the invoke returns.
            self._set_param_field(param, 'output', output)
            return param

        raise ValueError(f'tools: invoke operation {op} is not defined')

    # ------------------------------------------------------------------
    # Dynamic tool overrides
    #
    # Most tool nodes define tools statically with @tool_function.
    # MCP is the exception — it discovers tools at runtime from an
    # external server. These two methods provide the escape hatch:
    # override them in a subclass to provide dynamic tool discovery
    # and invocation.
    # ------------------------------------------------------------------

    def _tool_query_dynamic(self) -> list:
        """Override to return dynamically discovered tool descriptors.

        Called during tool.query after static @tool_function descriptors
        are collected. Return a list of ToolDescriptor dicts.
        """
        return []

    def _tool_invoke_dynamic(self, *, tool_name: str, input_obj: Any) -> Any:  # noqa: ARG002
        """Override to dispatch dynamically discovered tools.

        Called during tool.invoke when tool_name doesn't match any
        @tool_function method. Raise ValueError if not recognized.
        """
        raise ValueError(f'Unknown dynamic tool: {tool_name}')

    def _tool_config_description(self) -> str:
        """Return the user-entered tool description from the node config.

        This is the "tool" field from the node definition, written by the
        user in the UI (e.g. "This is a database of world cities").
        It is auto-prepended to every @tool_function's description during
        tool.query so the LLM sees the user context first.

        Override in a subclass or set self.IGlobal.tool_description.
        """
        return (getattr(self.IGlobal, 'tool_description', None) or '').strip()

    # ------------------------------------------------------------------
    # Param field helpers
    #
    # Invoke params can be either plain dicts or pydantic BaseModel
    # objects (e.g. IInvokeTool, IInvokeLLM). These helpers abstract
    # the access pattern so dispatch code doesn't care which it gets.
    # ------------------------------------------------------------------

    @staticmethod
    def _get_op(param: Any) -> Any:
        """Extract the op field from a param (dict or object)."""
        if param is None:
            return None
        if isinstance(param, dict):
            return param.get('op')
        return getattr(param, 'op', None)

    @staticmethod
    def _get_param_field(param: Any, name: str) -> Any:
        """Read a named field from a param (dict or object)."""
        if param is None:
            return None
        if isinstance(param, dict):
            return param.get(name)
        return getattr(param, name, None)

    @staticmethod
    def _set_param_field(param: Any, name: str, value: Any) -> None:
        """Write a named field to a param (dict or object)."""
        if param is None:
            return
        if isinstance(param, dict):
            param[name] = value
            return
        try:
            setattr(param, name, value)
        except Exception:
            pass

    def control(self, control: IControl) -> None:
        """
        Process called by someone in our pipeline.

        Normally, you do not need to override this. It is the dispatcher, which
        usually calls invoke. If you do override, make sure you call super.control
        if it is an invoke call.
        """
        if control.control == 'invoke':
            control.result = self.invoke(control.param)
        else:
            raise APERR(
                Ec.InvalidParam, f'Unrecognized control {control.control} sent to {self.IGlobal.glb.logicalType}'
            )

    def beginInstance(self) -> None:
        """Begin the instance lifecycle."""
        pass

    def endInstance(self) -> None:
        """
        End the instance lifecycle.

        Closes the database, vector and graph doors the instance built, for
        every scope word, rolling back a transaction left open. A node that
        overrides it calls ``super().endInstance()`` for that; whether or not
        it does, the server closes the binding's handles when the binding
        ends (R7, plan Appendix K §7.2), so nothing outlives the binding. The
        engine calls ``endInstance`` only on a node that defines one, so
        every node keeps its own lifecycle unchanged.
        """
        _close_instance_doors(self)

    def checkChanged(self, obj: Entry) -> None:
        """Check if the given object has changed."""
        pass

    def removeObject(self, obj: Entry) -> None:
        """Remove an object."""
        pass

    def renderObject(self, obj: Entry) -> None:
        """Render an object."""
        pass

    def getPermissions(self, obj: Entry) -> None:
        """Retrieve permissions for an object."""
        pass

    def stat(self, obj: Entry) -> None:
        """Retrieve status information for an object."""
        pass

    def open(self, obj: Entry) -> None:
        """Open an object.

        A subclass defining its own ``open()`` gets the same sweep wrapped around it;
        this body carries it for the nodes that define none.
        """
        self._avi_reset_lanes()

    def writeText(self, text: str) -> None:
        """Send a text string."""
        pass

    def writeTable(self, table: str) -> None:
        """Send a table structure."""
        pass

    def writeJson(self, data: IJson) -> None:
        """Send a JSON object."""
        pass

    def writeAudio(self, action: int, mimeType: str, buffer: bytes) -> None:
        """Send an audio buffer with the given action and MIME type."""
        pass

    def writeVideo(self, action: int, mimeType: str, buffer: bytes) -> None:
        """Send a video buffer with the given action and MIME type."""
        pass

    def writeImage(self, action: int, mimeType: str, buffer: bytes) -> None:
        """Send an image buffer with the given action and MIME type."""
        pass

    def writeQuestions(self, question: Question) -> None:
        """Send a question to the engine."""
        pass

    def writeAnswers(self, answer: Answer) -> None:
        """Send a single answer to the engine."""
        pass

    def writeDocuments(self, documents: List[Doc]) -> None:
        """Send a list of documents."""
        pass

    def writeClassifications(
        self, classifications: Dict[str, Any], classificationPolicy: Dict[str, Any], classificationRules: Dict[str, Any]
    ) -> None:
        """Send classification data."""
        pass

    def writeClassificationContext(self, classifications: Dict[str, Any]) -> None:
        """Send classification context data."""
        pass

    def flush(self) -> None:
        """Finish producing this node's output for the current object.

        The engine's flush pass calls it on every node before the close pass,
        while the object is still current: a node that buffers its input (a
        summary over the whole text, a batch of rows) writes its output here.
        It may be called MORE THAN ONCE between ``open()`` and ``close()``, so it
        must leave the node ready for more input. It releases nothing: resources
        are released in ``close()``, which always runs.

        A cancelled request skips the flush of every node not yet flushed, and a
        node's write from here is refused once its request is cancelled.

        A node written against the older name defines ``closing()`` instead; for
        such a node this runs that ``closing()``, so either spelling reaches the
        node's hook. The engine itself looks ``flush`` up first and falls back to
        ``closing``, and calls only one of them.

        Before the node's own flush, every media stream that received all the
        bytes its BEGIN declared but no END gets that END, so the node's output
        includes it (``_avi_settle_complete_lanes``). A subclass defining either
        name gets that wrapped around its hook; this body carries it for the
        nodes that define neither.
        """
        # Step 1: a node that kept the older name has its hook there: run it, so
        # a caller using the new name reaches it, and its wrapper settles. Not
        # when the node defines flush itself: then this is its own
        # super().flush(), and its wrapper settled already
        if _overrides(type(self), 'closing') and not _overrides(type(self), 'flush'):
            self.closing()
        # Step 2: a node with neither hook has no wrapper, so the settle runs here
        elif not _overrides(type(self), 'flush'):
            self._avi_settle_complete_lanes()

    def closing(self) -> None:
        """Older name of ``flush()``: deprecated, define ``flush()``.

        For a node that defines ``flush()``, this runs it, so code calling the
        older name still reaches the node's hook. A node that defines neither has
        nothing of its own to flush, and gets the settle of complete media
        streams that ``flush()`` describes, here as there.
        """
        # Step 1: a node renamed to flush has its hook there: run it, so a
        # caller using the older name reaches it, and its wrapper settles. Not
        # when the node defines closing itself: then this is its own
        # super().closing(), and its wrapper settled already
        if _overrides(type(self), 'flush') and not _overrides(type(self), 'closing'):
            self.flush()
        # Step 2: a node with neither hook has no wrapper, so the settle runs here
        elif not _overrides(type(self), 'closing'):
            self._avi_settle_complete_lanes()

    def close(self) -> None:
        """Release what this node holds for the current object.

        Always runs, for every node, after the flush pass: on a completed object,
        a failed one and a cancelled one alike, so a node releases its resources
        here and nowhere else. A node that commits what it holds at close must
        check ``self.instance.currentObject.objectFailed`` first: a failed or
        cancelled object is not committed.

        A subclass defining its own ``close()`` gets the same settle wrapped around
        it; this body carries it for the nodes that define none.
        """
        self._avi_settle_lanes()


class ILoader(Protocol):
    """
    Creates a new loader task.

    The loader class is used to create/destroy pipes.
    """

    target: IEndpointBase  #: The target endpoint.

    def beginLoad(self, pipeConfig: Dict) -> None:
        """
        Begin the loading operation by creating an endpoint.
        """
        pass

    def endLoad(self) -> None:
        """
        Begins the loading operation by destroying the endpoint.
        """
        pass


"""
Monkey patch the C++ methods as needed
"""


def _patch_classes():
    """Add Python methods to C++ classes.

    These are monkey patched on to the C++ so we can maintain our
    pattern of calling into the engine's self.instance.*.
    """

    def invoke(self, param, component_id: str = '') -> Any:
        control = IInvoke(param=param, result=None)
        self.control(param.lane, control, nodeId=component_id)
        return control.result

    # Add to the actual C++ classes: a node's own instance, and the handle its
    # IInstance holds it through (R325), which carries the same API
    from engLib import IFilterInstance as Impl_IFilterInstance

    Impl_IFilterInstance.invoke = invoke
    try:
        from engLib import IBoundInstance as Impl_IBoundInstance
    except ImportError:  # an engine from before R325
        Impl_IBoundInstance = None
    if Impl_IBoundInstance is not None:
        Impl_IBoundInstance.invoke = invoke


# Apply patches
_patch_classes()
