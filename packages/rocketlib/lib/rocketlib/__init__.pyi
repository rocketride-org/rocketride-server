# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================
# rocketlib/__init__.pyi
# Auto-generated type stub — mirrors the public API declared in __init__.py,
# engine.py, error.py, filters.py, types.py, and the C++ engLib bindings.
# =============================================================================

from __future__ import annotations

from enum import Enum
from typing import (
    Any,
    Callable,
    Dict,
    Iterable,
    Iterator,
    List,
    Mapping,
    NamedTuple,
    Optional,
    Protocol,
    TypedDict,
    overload,
)

from .process import ProcessApi

# ---------------------------------------------------------------------------
# Re-exports — everything listed in __all__
# ---------------------------------------------------------------------------

# ---- error.py ----

class Ec:
    """Standard engine error codes (backed by C++ enum)."""

    NoErr: int
    AccessDenied: int
    AlreadyOpened: int
    BatchExceeded: int
    BatchThreshold: int
    BlobImmutable: int
    Bug: int
    Cancelled: int
    Cipher: int
    Classify: int
    ClassifyContent: int
    CoInit: int
    Completed: int
    ElevationRequired: int
    Empty: int
    End: int
    Error: int
    Exception: int
    Excluded: int
    Exists: int
    ExpiredAuthentication: int
    FactoryNotFound: int
    Failed: int
    Fatality: int
    FileChanged: int
    FileNotChanged: int
    Fuse: int
    Icu: int
    InvalidAuthentication: int
    InvalidCipher: int
    InvalidCommand: int
    InvalidDocument: int
    InvalidFormat: int
    InvalidJson: int
    InvalidKeyToken: int
    InvalidName: int
    InvalidParam: int
    InvalidRpc: int
    InvalidSchema: int
    InvalidSelection: int
    InvalidState: int
    InvalidSyntax: int
    InvalidUrl: int
    InvalidXml: int
    Java: int
    Json: int
    Locked: int
    MaxWords: int
    NoMatch: int
    NoPermissions: int
    NotFound: int
    NotOpen: int
    NotSupported: int
    OutOfMemory: int
    OutOfRange: int
    Overflow: int
    Read: int
    Recursion: int
    RemoteException: int
    RequestFailed: int
    ResultBufferTooSmall: int
    SQLite: int
    ShortRead: int
    Skipped: int
    PreventDefault: int
    StringParse: int
    TestFailure: int
    Timeout: int
    Unexpected: int
    Warning: int
    Write: int
    HandleInvalid: int
    HandleInvalidSeq: int
    HandleInvalidState: int
    HandleOutOfSlots: int
    TagInvalidClass: int
    TagInvalidFileSig: int
    TagInvalidHdr: int
    TagInvalidSig: int
    TagInvalidSize: int
    TagInvalidType: int
    PackInvalidSig: int
    PackInvalid: int
    Lz4Inflate: int
    Lz4Deflate: int
    LicenseLimit: int
    Retry: int
    InvalidFilename: int
    Crash: int

class APERR(Exception):
    """Raised when an engine error occurs."""

    ec: Ec
    msg: str

    def __init__(self, ec: Ec = ..., msg: str = '') -> None: ...
    def check_raise(self) -> None: ...
    def toDict(self) -> Dict[str, str]: ...
    @staticmethod
    def fromDict(data: Dict[str, str]) -> 'APERR': ...

# ---- types.py ----

class PROTOCOL_CAPS:
    """Protocol capability flags (backed by C++ enum)."""

    SECURITY: int
    FILESYSTEM: int
    SUBSTREAM: int
    NETWORK: int
    DATANET: int
    SYNC: int
    INTERNAL: int
    CATALOG: int
    NOMONITOR: int
    NOINCLUDE: int
    INVOKE: int
    REMOTING: int
    GPU: int
    DEPRECATED: int
    EXPERIMENTAL: int

    @staticmethod
    def getProtocolCaps(protocol: str) -> int: ...

class FLAGS:
    """Entry.flags bitmask values."""

    NONE: int
    INDEX: int
    CLASSIFY: int
    OCR: int
    MAGICK: int
    SIGNING: int
    OCR_DONE: int
    PERMISSIONS: int
    VECTORIZE: int

class OPEN_MODE:
    """IEndpoint.openMode values."""

    NONE: int
    TARGET: int
    SOURCE: int
    SOURCE_INDEX: int
    SCAN: int
    CONFIG: int
    INDEX: int
    CLASSIFY: int
    INSTANCE: int
    CLASSIFY_FILE: int
    HASH: int
    STAT: int
    REMOVE: int
    TRANSFORM: int
    PIPELINE: int
    PIPELINE_CONFIG: int

class SERVICE_MODE:
    """IEndpoint.serviceMode values."""

    NONE: int
    SOURCE: int
    TARGET: int
    NEITHER: int

class ENDPOINT_MODE:
    """IEndpoint.endpointMode values."""

    NONE: int
    SOURCE: int
    TARGET: int

class TAG_ID(Enum):
    """Stream tag identifiers."""

    INVALID = ...
    OBEG = ...
    OMET = ...
    OENC = ...
    SBGN = ...
    SDAT = ...
    SEND = ...
    OSIG = ...
    OEND = ...
    ENCK = ...
    ENCR = ...
    CMPR = ...
    HASH = ...

class TAG:
    """Represents a binary stream tag."""

    tagId: str
    asBytes: bytes
    size: int
    data: bytes
    value: str

    @staticmethod
    def fromBytes(data: bytes) -> 'TAG': ...

class AVI_ACTION:
    """Action codes for media (audio/video/image) calls."""

    BEGIN: int
    WRITE: int
    END: int

class IJson:
    """
    C++ json::Value wrapper exposed to Python via PyBind11.
    Supports dict-like and list-like access patterns.
    """

    @overload
    def __init__(self) -> None: ...
    @overload
    def __init__(self, data: Dict[str, Any]) -> None: ...
    @overload
    def __init__(self, data: List[Any]) -> None: ...
    @overload
    def __init__(self, data: 'IJson') -> None: ...
    def keys(self) -> List[str]: ...
    def values(self) -> List[Any]: ...
    def items(self) -> List[tuple[str, Any]]: ...
    def get(self, key: str, default: Any = None) -> Any: ...
    def __contains__(self, item: Any) -> bool: ...
    def __iter__(self) -> Iterator[Any]: ...
    def __len__(self) -> int: ...
    def __getitem__(self, key: Any) -> Any: ...
    def __setitem__(self, key: Any, value: Any) -> None: ...
    def __delitem__(self, key: Any) -> None: ...
    def __repr__(self) -> str: ...
    def __dir__(self) -> List[str]: ...
    def __getattr__(self, key: str) -> Any: ...
    def append(self, value: Any) -> None: ...
    def insert(self, index: int, value: Any) -> None: ...
    def remove(self, index: int) -> None: ...
    def clear(self) -> None: ...
    def toDict(self) -> Dict[str, Any] | List[Any] | Any: ...

class IDict(dict[str, Any]):
    """Engine-managed dictionary (subclass of Python dict)."""

    ...

class Entry:
    """
    Metadata record for a single object passing through the pipe.
    The actual runtime type is the C++ Entry exposed via PyBind11.
    """

    accessTime: int
    attrib: int
    changeKey: str
    changeTime: int
    componentId: str
    completionError: Dict[str, Any]
    createTime: int
    fileName: str
    flags: int
    hasAccessTime: bool
    hasAttrib: bool
    hasChangeKey: bool
    hasChangeTime: bool
    hasComponentId: bool
    hasCreateTime: bool
    hasFileName: bool
    hasFlags: bool
    hasInstanceId: bool
    hasInstanceTags: bool
    hasKeyId: bool
    hasMetadata: bool
    hasModifyTime: bool
    hasName: bool
    hasObjectId: bool
    hasObjectTags: bool
    hasPath: bool
    hasPermissionId: bool
    hasResponse: bool
    hasServiceId: bool
    hasSize: bool
    hasStoreSize: bool
    hasUniqueName: bool
    hasUniquePath: bool
    hasUniqueUrl: bool
    hasUrl: bool
    hasVectorBatchId: bool
    hasVersion: bool
    hasWordBatchId: bool
    instanceId: str
    instanceTags: IJson
    keyId: str
    metadata: IJson
    modifyTime: int
    name: str
    objectFailed: bool
    objectSkipped: bool
    objectId: str
    objectTags: IJson
    path: str
    permissionId: int
    response: IJson
    serviceId: int
    size: int
    storeSize: int
    uniqueName: str
    uniquePath: str
    uniqueUrl: str
    url: str
    vectorBatchId: int
    version: int
    wordBatchId: int

    @overload
    def __init__(self) -> None: ...
    @overload
    def __init__(self, url: str) -> None: ...
    def completionCode(self, msg: str) -> None: ...
    def markChanged(self, msg: str) -> None: ...
    def toDict(self) -> Dict[str, Any]: ...
    def fromDict(self, data: Dict[str, Any]) -> None: ...

def getObject(
    filename: Optional[str] = None,
    defaultUrl: Optional[str] = None,
    obj: Optional[Dict[str, Any]] = None,
) -> Entry:
    """Create a fully-initialised Entry object ready to inject into a pipe."""
    ...

# ---- Pydantic control-plane models ----

class IControl:
    """Base model for engine control-channel messages."""

    control: str
    result: Any

class IInvokeOp:
    """Base class for invoke operation inner classes."""

    lane: str
    type: str  # computed from __qualname__

class IInvoke(IControl):
    """Envelope for invoke control-plane messages."""

    control: str

class IInvokeLLM(IInvoke):
    """LLM invoke operations namespace."""

    class Ask(IInvokeOp):
        lane: str
        op: str
        question: Any

    class GetContextLength(IInvokeOp):
        lane: str
        op: str

    class GetOutputLength(IInvokeOp):
        lane: str
        op: str

    class GetTokenCounter(IInvokeOp):
        lane: str
        op: str

class IInvokeTool(IInvoke):
    """Tool invoke operations namespace."""

    class Query(IInvokeOp):
        lane: str
        op: str
        tools: List[Any]

    class Invoke(IInvokeOp):
        lane: str
        op: str
        tool_name: str
        input: Any
        output: Any

    class Validate(IInvokeOp):
        lane: str
        op: str
        tool_name: str
        input: Any

class IInvokeMemory(IInvokeTool):
    """Memory invoke operations namespace (routes through tool lane)."""

    class Put(IInvokeTool.Invoke):
        lane: str
        tool_name: str

    class Get(IInvokeTool.Invoke):
        lane: str
        tool_name: str

    class List(IInvokeTool.Invoke):
        lane: str
        tool_name: str

    class Clear(IInvokeTool.Invoke):
        lane: str
        tool_name: str

class IInvokeCrew(IInvoke):
    """Crew/multi-agent invoke operations namespace."""

    class Describe(IInvokeOp):
        lane: str
        op: str
        agents: List[Any]

    class DescribeResponse:
        role: str
        task_description: str
        goal: str
        backstory: str
        expected_output: str
        instructions: List[str]
        node_id: str
        invoke: Any

class IInvokeDeepagent(IInvoke):
    """DeepAgent invoke operations namespace."""

    class Describe(IInvokeOp):
        lane: str
        op: str
        agents: List[Any]

    class DescribeResponse:
        name: str
        description: str
        system_prompt: str
        instructions: List[str]
        node_id: str
        invoke: Any

# ---- filters.py ----

class ToolDescriptor(TypedDict, total=False):
    """Canonical tool descriptor returned by tool.query."""

    name: str
    description: str
    inputSchema: Dict[str, Any]
    outputSchema: Dict[str, Any]

def invoke_function(fn: Callable) -> Callable:
    """Decorator: mark a method as an invoke handler (op name = method name)."""
    ...

def tool_function(
    *,
    input_schema: Any = None,
    description: Any = None,
    output_schema: Any = None,
) -> Callable:
    """Decorator: mark a method as a tool entry point discoverable by agents."""
    ...

def normalize_tool_input(
    input_obj: Any,
    *,
    extra_envelope_keys: Iterable[str] = (),
    strip_keys: Iterable[str] = ('security_context',),
    parse_json_strings: bool = True,
    unwrap_pydantic: bool = True,
    tool_name: str = 'tool',
) -> Dict[str, Any]:
    """Coerce agent-supplied tool input to a plain args dict."""
    ...

def require_str(args: Dict[str, Any], key: str, *, tool_name: str = '') -> str: ...
def require_int(
    args: Dict[str, Any],
    key: str,
    *,
    lo: Optional[int] = None,
    hi: Optional[int] = None,
    tool_name: str = '',
) -> int: ...
def require_bool(args: Dict[str, Any], key: str, *, tool_name: str = '') -> bool: ...
def optional_str(
    args: Dict[str, Any],
    key: str,
    *,
    default: Any = None,
    tool_name: str = '',
) -> Any: ...
def optional_int(
    args: Dict[str, Any],
    key: str,
    *,
    default: Any = None,
    lo: Optional[int] = None,
    hi: Optional[int] = None,
    tool_name: str = '',
) -> Any: ...
def optional_bool(
    args: Dict[str, Any],
    key: str,
    *,
    default: Any = None,
    tool_name: str = '',
) -> Any: ...
def validate_tool_input_schema(
    input_schema: Dict[str, Any],
    args: Dict[str, Any],
    *,
    tool_name: str = '',
) -> None: ...

class IServiceEndpoint(Protocol):
    """Engine-side endpoint interface (C++ side, accessed via self.endpoint)."""

    class IServiceEndpoint_JobConfig(TypedDict):
        config: str
        nodeId: str
        paths: Dict[str, Any]
        taskId: str
        type: str

    class IServiceEndpoint_ServiceConfig(TypedDict):
        key: str
        mode: str
        name: str
        parameters: Dict[str, Any]
        type: str

    openMode: int
    endpointMode: int
    level: int
    name: str
    key: str
    logicalType: str
    physicalType: str
    protocol: str
    serviceMode: int
    segmentSize: int
    storePath: str
    commonTargetPath: str
    exportUpdateBehavior: int
    exportUpdateBehaviorName: str
    jobConfig: 'IServiceEndpoint.IServiceEndpoint_JobConfig'
    taskConfig: Dict[str, Any]
    serviceConfig: 'IServiceEndpoint.IServiceEndpoint_ServiceConfig'
    parameters: Dict[str, Any]
    bag: Dict[str, Any]
    target: Any

    def insertFilter(self, filterName: str, filterConfig: Dict[str, Any]) -> None: ...
    def getToken(self, serviceConfig: 'IServiceEndpoint.IServiceEndpoint_ServiceConfig', key: str) -> str: ...
    def setToken(
        self, serviceConfig: 'IServiceEndpoint.IServiceEndpoint_ServiceConfig', key: str, value: str
    ) -> None: ...
    def getPipe(
        self, traceLevel: Optional[str] = None, parent: Optional['IServiceFilterPipe'] = None
    ) -> 'IServiceFilterPipe':
        """Take a pipe as a new binding: traceLevel none/metadata/summary/full (None = endpoint default); no parent starts a new tree, a node's self.instance joins the tree its binding serves (same id, inherited level). A tree is never named by its id; one no pipe holds is refused; an instance kept past its call is refused (RuntimeError, R325). The pipe is held to its binding (R351): used after its putPipe, or put back twice, it is refused."""
        ...
    def putPipe(self, pipe: 'IServiceFilterPipe') -> None: ...

class IServiceFilterPipe(Protocol):
    """Full engine filter-pipe interface (source + target combined)."""

    class IServiceFilterInstance_PipeType(TypedDict):
        id: str
        logicalType: str
        physicalType: str
        capabilities: int

    currentObject: Entry
    pipeType: 'IServiceFilterPipe.IServiceFilterInstance_PipeType'
    pipeId: int
    traceId: int
    traceLevel: str
    #: Whether this instance is bound to the pipe's current binding (a component
    #: the binding never touched is never constructed).
    bound: bool
    #: The binding's caller context, held on the pipe: set by the opener right
    #: after getPipe(), bound once into each instance at construction (where it
    #: freezes into a Caller), cleared by putPipe(). None = no caller.
    caller: Optional[Dict[str, Any]]
    next: Optional['IServiceFilterPipe']
    targetObjectPath: str
    targetObjectUrl: str

    # Source-mode helpers
    def sendOpen(self, obj: Entry) -> None: ...
    def sendTagMetadata(self, metadata: Dict[str, Any]) -> None: ...
    def sendTagBeginObject(self) -> None: ...
    def sendTagBeginStream(self) -> None: ...
    def sendTagData(self, data: Any) -> None: ...
    def sendTagEndObject(self) -> None: ...
    def sendTagEndStream(self) -> None: ...
    def sendText(self, text: str) -> None: ...
    def sendTable(self, table: str) -> None: ...
    def sendAudio(self, action: int, mimeType: str, buffer: bytes) -> None: ...
    def sendVideo(self, action: int, mimeType: str, buffer: bytes) -> None: ...
    def sendImage(self, action: int, mimeType: str, buffer: bytes) -> None: ...
    def sendQuestions(self, question: Any) -> None: ...
    def sendAnswers(self, answer: Any) -> None: ...
    def sendDocuments(self, documents: List[Any]) -> None: ...
    def sendClassifications(
        self,
        classifications: Dict[str, Any],
        classificationsPolicies: Dict[str, Any],
        classificationsRules: Dict[str, Any],
    ) -> None: ...
    def sendClassificationContext(self, classifications: Dict[str, Any]) -> None: ...
    def sendClose(self) -> None: ...
    def addPermissions(self, perm: Dict[str, Any], throwOnError: bool) -> None: ...
    def addUserGroupInfo(self, isUser: bool, id: str, authority: str, name: str, local: bool) -> bool: ...
    def addUserInfo(self, id: str, authority: str, name: str, local: bool) -> bool: ...
    def addGroupInfo(self, id: str, authority: str, name: str, local: bool, groupMembers: Any = None) -> bool: ...

    # Target-mode helpers
    def hasListener(self, lane: str) -> bool: ...
    def getListeners(self) -> List[str]: ...
    def getControllerNodeIds(self, classType: str) -> List[str]: ...
    def control(self, filter: str, control: IControl, nodeId: str = '') -> None: ...
    def open(self, obj: Entry) -> None: ...
    def writeTag(self, tag: Any) -> None: ...
    def writeTagBeginObject(self) -> None: ...
    def writeTagBeginStream(self) -> None: ...
    def writeTagData(self, data: Any) -> None: ...
    def writeTagEndStream(self) -> None: ...
    def writeTagEndObject(self) -> None: ...
    def writeText(self, text: str) -> None: ...
    def writeTable(self, table: str) -> None: ...
    def writeAudio(self, action: int, mimeType: str, buffer: bytes) -> None: ...
    def writeVideo(self, action: int, mimeType: str, buffer: bytes) -> None: ...
    def writeImage(self, action: int, mimeType: str, buffer: bytes) -> None: ...
    def writeQuestions(self, question: Any) -> None: ...
    def writeAnswers(self, answer: Any) -> None: ...
    def writeDocuments(self, documents: List[Any]) -> None: ...
    def writeClassifications(
        self,
        classifications: Dict[str, Any],
        classificationsPolicies: Dict[str, Any],
        classificationsRules: Dict[str, Any],
    ) -> None: ...
    def writeClassificationContext(self, classifications: Dict[str, Any]) -> None: ...
    def closing(self) -> None:
        """Run the flush pass on the nodes below; refused with Ec.Cancelled once the request is cancelled."""
        ...
    def close(self) -> None:
        """Run the close pass on the nodes below: each releases what it holds. Never refused."""
        ...
    def cancel(self) -> bool:
        """Cancel the request: True when it is cancelled, False once the close pass has begun (too late)."""
        ...
    def isRequestCancelled(self) -> bool:
        """Whether the caller cancelled the request this binding serves: one read, never blocks; stays True once set (not rocketlib.isCancelled(), the engine ending)."""
        ...

    def sendSSE(self, type: str, /, **data: Any) -> None:
        """Send a real-time SSE event for the binding this pipe serves; the engine stamps its slot and request tree."""
        ...
    def emitTrace(self, op: str, component: str, trace: Optional[Dict[str, Any]] = None) -> None:
        """Emit one trace line (BEGIN/ENTER/LEAVE/END) for the binding this pipe serves, stamped and gated on its trace level by the engine."""
        ...
    def captureBinding(self) -> 'IBindingStamp':
        """Capture the binding this pipe serves now, for a worker that outlives the call."""
        ...

    # Monkey-patched by _patch_classes() in filters.py
    def invoke(self, param: Any, component_id: str = '') -> Any: ...

class IBindingStamp:
    """A binding the engine captured (captureBinding()): read-only, never constructed from Python."""

    pipeId: int
    traceId: int

    def sendSSE(self, type: str, /, **data: Any) -> None: ...

class IEndpointBase:
    """Base class for all Python endpoint implementations."""

    endpoint: IServiceEndpoint

    def preventDefault(self) -> None: ...
    @property
    def files(self) -> NodeFiles:
        """The .node-storage folder for engine-level work (a source's scan): the rung's scope, on an engine one control holds."""
        ...
    @property
    def server(self) -> NodeServer:
        """The engine-level self.server (the same object as every node without a credential gets)."""
        ...
    @property
    def process(self) -> ProcessApi:
        """Processes, threads and event loops for engine-level work (a listener's connection, a source's scan); charged to no request."""
        ...
    def beginEndpoint(self) -> None: ...
    def getConfigSubKey(self) -> str: ...
    def validateConfig(self, syntaxOnly: bool) -> None: ...
    def getPipeFilters(self) -> List[str | Dict[str, Any]]: ...
    def scanObjects(self, path: str, callback: Callable[[Dict[str, Any]], int]) -> None: ...
    def endEndpoint(self) -> None: ...

# ---- doors.py ----

class DoorError(RuntimeError):
    """A door request failed: the server refused it, its transport failed, the process has none, or a scope word is bad."""

class DoorRefused(DoorError):
    """The server refused a database, vector or graph request (scope, authorization, a limit); args[0] is its sentence."""

class DoorQueryError(DoorError):
    """The database refused a statement; ``kind`` is query, aborted, aborted_commit, not_committed, lost, no_transaction, no_transaction_work, generated_in_transaction, overflow, timeout, cursor_gone, or busy (the request never ran: nothing changed)."""

    kind: str
    def __init__(self, message: str, kind: str = 'query') -> None: ...

class DoorMemoryError(DoorQueryError):
    """The server's memory for door results held the statement back: temporary, ask again; ``kind`` is busy, timeout, aborted or cursor_gone, and the words name what held it (the server's memory, or this pipeline's, the organization's or the person's share)."""

def setNodeChannel(
    request: Optional[Callable[[str, Dict[str, Any], Optional[bytes]], Any]], chunk: int = 1048576
) -> None:
    """Install the transport self.state and self.files send over (the task's data server does this)."""
    ...

class NodeState:
    """
    self.state: small JSON values that survive a call, in the scope the server resolves for the binding (plan 5.7).

    One pool of at most 64 keys per scope, shared by every node reaching it:
    name keys ``<provider>.<key>``. ``at('@team')`` (``@me``, ``@org``,
    ``@<team name>``) is the binding's door to another scope.
    """

    def __init__(self, binding: str, *, scope: str = '') -> None: ...
    def at(self, scope: Optional[str]) -> NodeState:
        """This binding's door to another scope (@me, @team, @org, @<team name>; '' for the default); one per word."""
        ...
    def scope(self, word: Optional[str]) -> NodeState:
        """The same call as at(word)."""
        ...
    @property
    def team(self) -> NodeState:
        """at('@team')."""
        ...
    @property
    def org(self) -> NodeState:
        """at('@org')."""
        ...
    def get(self, key: str, default: Any = None) -> Any: ...
    def put(self, key: str, value: Any, ttl: Optional[float] = None) -> None: ...
    def delete(self, key: str) -> bool: ...
    def incr(self, key: str, amount: int = 1, ttl: Optional[float] = None) -> int: ...
    def lock(self, key: str, timeout: float = ...) -> Any:
        """Context manager holding ``key`` for a read-modify-write."""
        ...

class NodeFiles:
    """
    self.files: the .node-storage (or .tmp) folder of the scope the server resolves for the binding (plan 5.7).

    Any path inside the folder, nothing outside it. The scope is the default
    one, a door's ``at('@team')``, or the word a path begins with
    (``'@team/x.txt'``), never two. The folder is ``.node-storage`` by
    default; ``tmp`` (``folder('.tmp')``) is the same scope's ``.tmp`` folder,
    with the same methods, and ``folder('.node-storage')`` the way back.
    """

    def __init__(self, binding: str, *, scope: str = '', folder: str = '.node-storage') -> None: ...
    def at(self, scope: Optional[str]) -> NodeFiles:
        """This binding's door to another scope's folder, the one this door is on (@me, @team, @org, @<team name>; '' for the default)."""
        ...
    def folder(self, name: str) -> NodeFiles:
        """This binding's door to another folder of this door's scope: '.node-storage' or '.tmp' (anything else raises DoorError)."""
        ...
    @property
    def tmp(self) -> NodeFiles:
        """This binding's door to this scope's .tmp folder: folder('.tmp')."""
        ...
    def scope(self, word: Optional[str]) -> NodeFiles:
        """The same call as at(word)."""
        ...
    @property
    def team(self) -> NodeFiles:
        """at('@team')."""
        ...
    @property
    def org(self) -> NodeFiles:
        """at('@org')."""
        ...
    def read(self, path: str, max_size: int = ...) -> bytes: ...
    def write(self, path: str, data: bytes) -> None: ...
    def put_json(self, path: str, value: Any) -> int: ...
    def create_json(self, path: str, value: Any) -> bool:
        """Create a JSON document only when no file is at ``path``, atomically; True when this call created it."""
        ...
    def get_json(self, path: str) -> Any: ...
    def open_write(self, path: str) -> str: ...
    def write_chunk(self, handle: str, data: bytes) -> int: ...
    def close_write(self, handle: str) -> None: ...
    def discard_write(self, handle: str) -> None: ...
    def delete(self, path: str) -> None: ...
    def list_dir(self, path: str = '') -> Dict[str, Any]: ...
    def mkdir(self, path: str) -> None: ...
    def stat(self, path: str) -> Dict[str, Any]: ...
    def rename(self, old_path: str, new_path: str, overwrite: bool = False) -> None: ...
    def get_url(self, path: str, expires_in: Optional[int] = None, download_name: Optional[str] = None) -> str: ...

class DatabaseCursor:
    """
    One query's whole result, read page by page through the door's caps (NodeDatabase.cursor).

    One statement and one snapshot in a read-only transaction of its own;
    each page holds at most page_rows rows and under 64 MiB, and the pages
    together have no cap. It holds one of the target's three open-transaction
    slots until it ends, and lives at most 600 s.
    """

    @property
    def columns(self) -> List[str]: ...
    def __iter__(self) -> DatabaseCursor: ...
    def __next__(self) -> List[Any]: ...
    def __enter__(self) -> DatabaseCursor: ...
    def __exit__(self, *exc_info: Any) -> None: ...
    def close(self) -> None: ...

class NodeDatabase:
    """
    self.database: SQL on the database of the scope the server resolves for the binding (R7).

    ``$1..$n`` placeholders on both dialects; bytes, Decimal, datetime, date
    and time travel both ways. The handle opens on the first operation and
    closes with close() (endInstance closes it).
    """

    def __init__(self, binding: str, *, scope: str = '') -> None: ...
    def at(self, scope: Optional[str]) -> NodeDatabase:
        """This binding's door to another scope's database (@me, @team, @org, @<team name>; '' for the default)."""
        ...
    def scope(self, word: Optional[str]) -> NodeDatabase: ...
    @property
    def team(self) -> NodeDatabase: ...
    @property
    def org(self) -> NodeDatabase: ...
    @property
    def in_transaction(self) -> bool:
        """The door's own record of begin, ended by commit, rollback or close."""
        ...
    def dialect(self) -> str:
        """'postgresql' or 'sqlite' (opens the handle if it is not open)."""
        ...
    def execute(
        self,
        sql: str,
        params: Optional[List[Any]] = None,
        *,
        row_mode: str = 'object',
        max_rows: int = 25000,
        timeout: float = 300,
    ) -> Dict[str, Any]:
        """{columns, rows, affected_rows}; in the open transaction, or a unit of its own."""
        ...
    def read(
        self,
        sql: str,
        params: Optional[List[Any]] = None,
        *,
        max_rows: int = 250,
        timeout: float = 30,
        generated: bool = False,
        row_mode: str = 'object',
    ) -> Dict[str, Any]:
        """{columns, rows, affected_rows}; read-only, in a savepoint of an open transaction."""
        ...
    def cursor(
        self,
        sql: str,
        params: Optional[List[Any]] = None,
        *,
        generated: bool = False,
        row_mode: str = 'object',
        timeout: float = 30,
        page_rows: int = 25000,
    ) -> DatabaseCursor:
        """A query's whole result, page by page, one snapshot (a context manager and an iterator of pages)."""
        ...
    def explain(self, sql: str, *, generated: bool = False) -> Dict[str, Any]:
        """{valid, error}."""
        ...
    def schema(self, tables: Optional[List[str]] = None, *, refresh: bool = False) -> Dict[str, Any]:
        """{tables: {name: [{name, type, nullable}]}}."""
        ...
    def begin(
        self, isolation: Optional[str] = None, read_only: Optional[bool] = None, deferrable: Optional[bool] = None
    ) -> None:
        """A transaction in the modes named: isolation 'read committed', 'repeatable read' or 'serializable'."""
        ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...
    def close(self) -> None:
        """Idempotent; rolls back an open transaction; never raises."""
        ...

class NodeVector:
    """self.vector: the vector collections of the scope the server resolves for the binding (R7); embeddings are lists of floats."""

    def __init__(self, binding: str, *, scope: str = '') -> None: ...
    def at(self, scope: Optional[str]) -> NodeVector: ...
    def scope(self, word: Optional[str]) -> NodeVector: ...
    @property
    def team(self) -> NodeVector: ...
    @property
    def org(self) -> NodeVector: ...
    def ensure(
        self,
        collection: str,
        *,
        dims: int,
        metric: str = 'cosine',
        model: str = '',
        index: Optional[Dict[str, Any]] = None,
        keywords: bool = False,
    ) -> Dict[str, Any]:
        """{created, dims, metric, model}; refuses an existing collection whose dims or model differ, or that lacks the keyword index keywords=True asks for."""
        ...
    def info(self, collection: str, *, count: bool = False) -> Dict[str, Any]:
        """{exists, dims, model, setupRows}, and count (COUNT(*)) when count=True."""
        ...
    def upsert(self, collection: str, chunks: List[Dict[str, Any]], *, model: Optional[str] = None) -> Dict[str, Any]:
        """{written}; replaces every chunk of each objectId named; refused when model is not the collection's."""
        ...
    def search(
        self,
        collection: str,
        embedding: Iterable[float],
        *,
        limit: Optional[int] = 10,
        filter: Optional[Dict[str, Any]] = None,
        min_score: Optional[float] = None,
        ef_search: Optional[int] = None,
        metric: Optional[str] = None,
        exact_retry_below: Optional[float] = None,
        with_embeddings: bool = False,
    ) -> List[Dict[str, Any]]:
        """The nearest chunks, each with its score; embeddings only with with_embeddings=True."""
        ...
    def hybrid(
        self,
        collection: str,
        text: str,
        embedding: Iterable[float],
        *,
        limit: Optional[int] = 10,
        filter: Optional[Dict[str, Any]] = None,
        min_score: Optional[float] = None,
        ef_search: Optional[int] = None,
        metric: Optional[str] = None,
        with_embeddings: bool = False,
        ranking: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Keyword matches and nearest chunks merged by rank, each with score, keywordRank, meaningRank and meaningScore; needs a collection made with keywords=True."""
        ...
    def keyword(
        self,
        collection: str,
        text: str,
        *,
        limit: Optional[int] = 10,
        filter: Optional[Dict[str, Any]] = None,
        offset: Optional[int] = 0,
        with_embeddings: bool = False,
    ) -> List[Dict[str, Any]]: ...
    def get(
        self,
        collection: str,
        *,
        filter: Optional[Dict[str, Any]] = None,
        limit: Optional[int] = 100,
        offset: Optional[int] = 0,
        with_embeddings: bool = False,
    ) -> List[Dict[str, Any]]: ...
    def delete(self, collection: str, object_ids: List[str]) -> Dict[str, Any]:
        """{deleted}."""
        ...
    def set_deleted(self, collection: str, object_ids: List[str], deleted: bool) -> Dict[str, Any]:
        """{updated}."""
        ...
    def list(
        self,
        collection: str,
        *,
        parent: Optional[str] = None,
        deleted: bool = False,
        offset: Optional[int] = 0,
        limit: int = 100,
    ) -> Dict[str, Any]:
        """{items: [{objectId, parent, chunks}], total}."""
        ...
    def paths(
        self, collection: str, *, parent: Optional[str] = None, offset: Optional[int] = 0, limit: int = 1000
    ) -> Dict[str, Any]:
        """{parent: objectId}."""
        ...
    def render(self, collection: str, object_id: str) -> str:
        """The object's content, its chunks' content in chunk order, as one text."""
        ...
    def drop(self, collection: str) -> None: ...
    @property
    def in_transaction(self) -> bool:
        """The door's own record of begin, ended by commit, rollback or close."""
        ...
    def begin(self) -> None:
        """Open a transaction on the handle (a sliced upsert); the operations run in it until commit or rollback."""
        ...
    def commit(self) -> None: ...
    def rollback(self) -> None: ...
    def close(self) -> None:
        """Idempotent; rolls back an open transaction; never raises."""
        ...

class NodeGraph:
    """self.graph: Cypher on the graphs of the scope the server resolves for the binding (R7); one transaction per query."""

    def __init__(self, binding: str, *, scope: str = '') -> None: ...
    def at(self, scope: Optional[str]) -> NodeGraph: ...
    def scope(self, word: Optional[str]) -> NodeGraph: ...
    @property
    def team(self) -> NodeGraph: ...
    @property
    def org(self) -> NodeGraph: ...
    def graphs(self) -> List[str]: ...
    def ensure(self, graph: str) -> Dict[str, Any]:
        """{created}."""
        ...
    def query(
        self,
        cypher: str,
        params: Optional[Dict[str, Any]] = None,
        *,
        graph: str = 'rocketride',
        read_only: bool = True,
        max_rows: int = 1000,
        timeout: float = 30,
    ) -> Dict[str, Any]:
        """{columns, rows, more}; more is true when a read was cut at max_rows."""
        ...
    def explain(self, cypher: str, *, graph: str = 'rocketride') -> Dict[str, Any]:
        """{valid, error}."""
        ...
    def schema(self, graph: str = 'rocketride', *, refresh: bool = False) -> Dict[str, Any]:
        """{nodes, edges}."""
        ...
    def info(self) -> Dict[str, Any]:
        """{engine: 'age', version}."""
        ...
    def close(self) -> None:
        """Idempotent; never raises."""
        ...

# ---- gateway.py ----

class GatewayError(RuntimeError):
    """This engine has no gateway installed, so self.server cannot answer."""

class NoConnectionError(GatewayError):
    """The node has no connection of its own: its service declares none, or its config selects a mode that uses none."""

def setNodeGateway(gateway: Optional[Any]) -> None:
    """Install what self.server answers with (the task's data server does this, from the task file)."""
    ...

class NodeServer:
    """
    self.server: the node's own credential's value, and the gateway the engine's host installed.

    A node with a credential of its own gets a server bound to it (``account``).
    """

    def __init__(self, account: Optional[Mapping[str, Any]] = None) -> None: ...
    @property
    def account(self) -> Optional[Mapping[str, Any]]:
        """The node's own credential's resolved value; None when it has none."""
        ...

# ---- credentials.py ----

#: The channel command the server answers for a credential.
CREDENTIAL_GET: str

class CredentialRefused(RuntimeError):
    """The server did not serve a credential; the message is the server's own sentence.

    ``code`` is the refusal in a word, for a node that branches on why: the
    sentence is for a person and may be reworded, the code is what code tests.
    """

    code: str
    def __init__(self, message: str, code: str = ...) -> None: ...

class CredentialUnavailable(CredentialRefused):
    """The request could not be made: ``no_node`` to ask for, or ``no_channel``."""

class Credential(Mapping[str, Any]):
    """What the server served: a read-only mapping, with ``fields``, ``type``, ``scopes``, ``name`` and ``level`` as attributes too."""

    def __init__(self, body: Mapping[str, Any]) -> None: ...
    @property
    def fields(self) -> Mapping[str, Any]:
        """The credential's fields by short name, read-only."""
        ...
    @property
    def type(self) -> str:
        """The credential type served."""
        ...
    @property
    def scopes(self) -> Mapping[str, Any]:
        """What the connection allows, by setting name, read-only."""
        ...
    @property
    def name(self) -> str:
        """The connection's name."""
        ...
    @property
    def level(self) -> str:
        """Whose the connection is: ``user``, ``team`` or ``org``."""
        ...
    def allows(self, setting: str, value: Any) -> bool:
        """Whether the connection allows a value for one of the node's settings."""
        ...
    def require(self, setting: str, value: Any) -> None:
        """Refuse (``CredentialRefused``, code ``not_allowed``) a value the connection does not allow."""
        ...
    def only(self, setting: str) -> Any:
        """The one value the connection allows for a setting when it allows exactly one exact value, else None."""
        ...

class BindingServer:
    """``self.server``: the engine's server, plus ``credentials`` for this node's credential."""

    def __init__(self, global_server: NodeServer, owner: Any = None) -> None: ...
    def __getattr__(self, name: str) -> Any: ...
    def credentials(self, type: str) -> Credential:
        """Ask the server for this node's credential; blocks for one round trip."""
        ...

# ---- config.py ----

class ConfigError(ValueError):
    """A node configuration does not fit its schema, or a param-flagged key was read from IGlobal.config."""

    #: For a refused parameter overlay: the reason per key the caller named.
    problems: Dict[str, str]

class NodeInfo(NamedTuple):
    """The reserved ``config.node`` record: the node's identity, filled by the engine (plan 5.6.4)."""

    id: str
    name: str
    provider: str
    physicalType: str
    capabilities: int
    controlId: str

class ConfigView(Mapping[str, Any]):
    """Read-only, schema-only node configuration with attribute and item access; ``node`` is the identity record."""

    node: NodeInfo
    def __getitem__(self, key: str) -> Any: ...
    def __getattr__(self, name: str) -> Any: ...
    def __iter__(self) -> Iterator[str]: ...
    def __len__(self) -> int: ...
    @property
    def param_keys(self) -> frozenset[str]: ...
    @property
    def param_paths(self) -> frozenset[str]: ...
    @property
    def params(self) -> List[Dict[str, Any]]: ...
    @property
    def capabilities(self) -> int: ...
    def path_of(self, key: str) -> str: ...
    def descriptor_of(self, key: str) -> Dict[str, Any]: ...
    def leaf_path(self, key: str) -> Optional[str]: ...
    def to_dict(self) -> Dict[str, Any]: ...
    def restricted(self, *, refuse_params: bool) -> ConfigView: ...
    def overlay(self, params: Optional[Mapping[str, Any]], names: Optional[Mapping[str, str]] = None) -> ConfigView:
        """The call's view: selector params first (re-resolving, cached per params map), then reachable leaves; ``names`` (path -> public name) words the refusals."""
        ...

def resolveConfig(schema: Dict[str, Any], connConfig: Any, node: Optional[NodeInfo] = None) -> ConfigView: ...
def reserved_problems(view: ConfigView) -> List[str]:
    """The values a node's ``reserved`` declarations forbid in a resolved configuration, one sentence per declaration."""
    ...

class IGlobalBase:
    """Base class for all Python global driver implementations: one object PER CALLER per node (its control, org and user, and its configuration)."""

    IEndpoint: IEndpointBase
    # IFilterGlobal: controlId ('' for an IGlobal shared under a global key), id, name,
    # logicalType, physicalType, capabilities (the config.node record) and connConfig,
    # the configuration as an owned dict
    glb: Any

    @property
    def config(self) -> ConfigView: ...
    @property
    def server(self) -> NodeServer:
        """This node's self.server, bound to its credential when it has one; build clients in beginGlobal."""
        ...
    @property
    def process(self) -> ProcessApi:
        """Processes, threads, event loops and pools for this node, charged to the request current at each call; iglobal pools close after endGlobal."""
        ...
    def preventDefault(self) -> None: ...
    def beginGlobal(self) -> None: ...
    def endGlobal(self) -> None: ...

class IValidatorBase(IGlobalBase):
    """Framework default IValidator: resolving self.config is the schema validation."""

    def validateConfig(self, syntaxOnly: bool = ...) -> None: ...

class BindingLogger:
    """A node's message channel captured for ONE binding (IInstanceBase.logger())."""

    pipeId: int
    traceId: int

    def __init__(self, stamp: IBindingStamp) -> None: ...
    def debug(self, *args: Any) -> None: ...
    def warning(self, *args: Any) -> None: ...
    def error(self, *args: Any) -> None: ...
    def sendSSE(self, type: str, /, **data: Any) -> None: ...

class Caller(NamedTuple):
    """Who a binding serves: the server-set caller context, frozen and read-only (plan 4.1 rule 7)."""

    controlId: str
    #: The fingerprint of the control's resolved configuration: part of the
    #: key the engine runs this binding's IGlobal under, not a shared set.
    globalKey: str
    userId: str
    teamId: str
    orgId: str
    address: str
    rung: str
    traceLevel: str
    correlationId: str
    params: Mapping[str, Mapping[str, Any]]

NO_CALLER: Caller

def freeze_caller(envelope: Any) -> Caller: ...

class IInstanceBase:
    """Base class for all Python instance driver implementations."""

    IEndpoint: IEndpointBase
    IGlobal: IGlobalBase  # The IGlobal of this binding's control
    instance: IServiceFilterPipe
    _settings: Optional[ConfigView]

    @property
    def _caller(self) -> Optional[Caller]:
        """The engine's write-once door: the pipe's caller context, frozen on the one write."""
        ...
    @_caller.setter
    def _caller(self, envelope: Any) -> None: ...
    @property
    def caller(self) -> Caller:
        """Who this binding serves (NO_CALLER when none); never what persists or bills."""
        ...
    @property
    def settings(self) -> ConfigView: ...
    @property
    def state(self) -> NodeState: ...
    @property
    def files(self) -> NodeFiles: ...
    @property
    def database(self) -> NodeDatabase:
        """SQL on the scope's database (R7); closed at endInstance."""
        ...
    @property
    def vector(self) -> NodeVector:
        """The scope's vector collections (R7); closed at endInstance."""
        ...
    @property
    def graph(self) -> NodeGraph:
        """The scope's graphs (R7); closed at endInstance."""
        ...
    @property
    def server(self) -> NodeServer:
        """The IGlobal's self.server; build clients in beginGlobal and keep them there."""
        ...
    @property
    def process(self) -> ProcessApi:
        """This binding's node global's self.process: each call charges the request current when it is made."""
        ...
    @property
    def traceId(self) -> int: ...
    def getPipe(self, traceLevel: Optional[str] = None) -> IServiceFilterPipe:
        """Open a sub-pipe in this binding's tree (same traceId, inherited trace level, caller set on the pipe)."""
        ...
    def putPipe(self, pipe: IServiceFilterPipe) -> None: ...
    def logger(self) -> BindingLogger: ...
    def preventDefault(self) -> None: ...
    def invoke(self, *args: Any, **kwargs: Any) -> Any: ...
    def control(self, control: IControl) -> None: ...
    def beginInstance(self) -> None: ...
    def endInstance(self) -> None: ...
    def checkChanged(self, obj: Entry) -> None: ...
    def removeObject(self, obj: Entry) -> None: ...
    def renderObject(self, obj: Entry) -> None: ...
    def getPermissions(self, obj: Entry) -> None: ...
    def stat(self, obj: Entry) -> None: ...
    def open(self, obj: Entry) -> None: ...
    def writeText(self, text: str) -> None: ...
    def writeTable(self, table: str) -> None: ...
    def writeAudio(self, action: int, mimeType: str, buffer: bytes) -> None: ...
    def writeVideo(self, action: int, mimeType: str, buffer: bytes) -> None: ...
    def writeImage(self, action: int, mimeType: str, buffer: bytes) -> None: ...
    def writeQuestions(self, question: Any) -> None: ...
    def writeAnswers(self, answer: Any) -> None: ...
    def writeDocuments(self, documents: List[Any]) -> None: ...
    def writeClassifications(
        self,
        classifications: Dict[str, Any],
        classificationsPolicies: Dict[str, Any],
        classificationsRules: Dict[str, Any],
    ) -> None: ...
    def writeClassificationContext(self, classifications: Dict[str, Any]) -> None: ...
    def flush(self) -> None:
        """Finish producing this node's output; may run more than once between open and close; releases nothing."""
        ...
    def closing(self) -> None:
        """Deprecated older name of flush(): define flush()."""
        ...
    def close(self) -> None:
        """Release what this node holds; always runs, completed, failed or cancelled."""
        ...

    # Internal dispatch helpers (not typically overridden)
    def _collect_invoke_methods(self) -> Dict[str, Callable]: ...
    def _collect_tool_methods(self) -> Dict[str, Callable]: ...
    def _build_tool_descriptors(self, methods: Dict[str, Callable]) -> List[ToolDescriptor]: ...
    def _dispatch_tool(self, param: Any, op: str) -> Any: ...
    def _tool_query_dynamic(self) -> List[ToolDescriptor]: ...
    def _tool_invoke_dynamic(self, *, tool_name: str, input_obj: Any) -> Any: ...
    def _tool_config_description(self) -> str: ...

class ILoader(Protocol):
    """Creates / destroys pipes; used for loading operations."""

    target: IEndpointBase

    def beginLoad(self, pipeConfig: Dict[str, Any]) -> None: ...
    def endLoad(self) -> None: ...

# ---- engine.py ----

class Lvl(Enum):
    """Engine trace/logging levels."""

    Python = ...
    Remoting = ...
    DebugOut = ...
    DebugProtocol = ...

def args() -> List[str]:
    """Return the original command-line arguments."""
    ...

def monitorStatus(*args: Any) -> None:
    """Emit a monitor status update for long-running operations."""
    ...

def monitorCompleted(size: int) -> None:
    """Increment the completed byte/object counter."""
    ...

def monitorFailed(size: int) -> None:
    """Increment the failed byte/object counter."""
    ...

def monitorDependencyDownload(*args: Any) -> None:
    """Emit a dependency-download progress event."""
    ...

def monitorMetrics() -> None:
    """Send the engine's metrics snapshot now, read by the engine from ai.web.metrics; a snapshot handed in is refused with ValueError."""
    ...

def busyCpuMs() -> float:
    """The engine's busy CPU in milliseconds: this process's CPU while at least one pipe was out (a running total)."""
    ...

def monitorOther(*args: Any) -> None:
    """Emit a monitor line with a tag node code may write (CHN); every other tag is refused with ValueError."""
    ...

def monitorUser(notes: Optional[List[Dict[str, Any]]] = None) -> None:
    """Publish a source's notes for the status panel, or clear them with None."""
    ...

def isLevelEnabled(level: Lvl) -> bool:
    """Return True if the given engine logging level is active."""
    ...

def isAppMonitor() -> bool:
    """Return True when running with --monitor=app."""
    ...

def debug(*args: Any) -> None:
    """Emit a debug-level log message (shown when trace level is enabled)."""
    ...

def error(*args: Any) -> None:
    """Emit an error log message for a failed object."""
    ...

def warning(*args: Any) -> None:
    """Emit a warning log message."""
    ...

def readLine() -> str:
    """Read a line from the console."""
    ...

def configureLogger(name_: str | tuple[str, ...], level: Lvl) -> None:
    """Attach an engine-level logging handler to the named Python logger(s)."""
    ...

def expand(value: str) -> str:
    """Expand %key% environment tokens in *value* using the engine environment."""
    ...

def validatePipeline(config: Dict[str, Any], custom: List[Dict[str, Any]] = ...) -> Dict[str, Any]:
    """Validate a pipeline configuration dict, seeing the custom service definitions too; returns it annotated with errors."""
    ...

def getServiceSchema(logicalType: str) -> Dict[str, Any]:
    """The RESOLVED schema (properties with `path`, `params`, `capabilities` bitmask); None for an unknown type."""
    ...

def getServiceDefinition(logicalType: str) -> Dict[str, Any]:
    """Return the service definition for the given logical type name."""
    ...

def loadInstalledNodes(folders: Optional[List[str]] = None) -> None:
    """Load nodes into the engine: the node sources (--nodes=<folder>) once, then the shared core and the installed node folders named (every installed folder for None); adds the node types not registered yet."""
    ...

def nodesSourceDir() -> str:
    """The folder of node sources the engine was started with (--nodes=<folder>, resolved), or '' for none."""
    ...

def requiredNodes(task: Dict[str, Any]) -> List[str]:
    """The nodes a task's pipeline needs: every node type its components name, lower case, sorted, each once."""
    ...

def getServiceDefinitions(custom: List[Dict[str, Any]] = ..., internal: bool = ...) -> Dict[str, Any]:
    """Return all registered service definitions, plus the custom ones passed in; internal ones only when asked for."""
    ...

def getCredentialTypes(custom: List[Dict[str, Any]] = ...) -> Dict[str, Dict[str, Any]]:
    """Every credential type, resolved, by name: shared, declared by registered nodes, and by the custom ones passed in."""
    ...

def getVersion() -> Dict[str, Any]:
    """Return engine version information."""
    ...

def processArguments(args: List[str]) -> None:
    """Process engine command-line arguments."""
    ...

def setPipeGate(gate: Optional[Callable[[], None]]) -> None:
    """The engine's: set the callable run before every getPipe() (raising refuses the pipe), or None for none; only the first call, at the engine's start, is taken (R389)."""
    ...

def isCancelled() -> bool:
    """Return whether the engine or the calling engine thread is cancelled."""
    ...

def releaseGlobals(controlId: str, globalKey: str = '') -> None:
    """Release a control's IGlobals on every node - every caller's: idle ones end now, held ones at their last binding's release. A globalKey narrows the release to the slots built from that configuration; no key releases every slot of the control."""
    ...

def getTask() -> Optional[Dict[str, Any]]:
    """Return the task JSON of the task currently executing in this
    process, or None when no task is running.

    Published by the engine around the task's begin/end window, never
    sourced from the environment. It carries no identity: whose state and
    files a node reaches is decided by the server per binding.

    It is the task as the ENGINE RUNS it, not always the file byte for
    byte: a single-job ``.task`` manifest carrying a top-level ``egress``
    object no longer has it copied into the running task, so the snapshot
    omits ``egress``. That section carries the doors gateway's token, and
    the gateway reads it from the held launch line or the file itself.
    """
    ...

def outputEndpointParameters(endpoint: IEndpointBase) -> None:
    """Log all configuration parameters of the given endpoint (debug helper)."""
    ...

def outputField(object: Entry, item: str) -> None:
    """Log a single Entry field if it has a value."""
    ...

def outputEntry(object: Entry) -> None:
    """Log all set fields of an Entry (debug helper)."""
    ...

def outputException() -> None:
    """Log the current exception in human-readable form."""
    ...

# ---- paths.py ----

DEFAULT_MAX_COMPONENT: int

def extended_length_path(path: str) -> str:
    r"""Return *path* usable beyond the Windows 260-char MAX_PATH (\\?\ prefix)."""
    ...

def shorten_path_component(name: str, max_len: int = ...) -> str:
    """Hash-truncate a single path component that exceeds *max_len* characters."""
    ...

def shorten_path_components(path: str, max_len: int = ...) -> str:
    """Apply shorten_path_component to every component of *path*."""
    ...

# ---- C++ engLib classes (imported directly in __init__.py) ----

class IPipeType:
    """Pipeline node metadata (C++ class exposed via PyBind11); the configuration itself rides glb.connConfig."""

    id: str
    logicalType: str
    physicalType: str

class IOBuffer:
    """Target-mode I/O buffer (C++ class exposed via PyBind11)."""

    name: str
    segmentId: int
    data: bytes

class Paths:
    """Static configuration paths (C++ class exposed via PyBind11)."""

    DATA: str
    CACHE: str
    CONTROL: str
    LOG: str

class Filters:
    """
    C++ Filters helper class exposed by engLib.
    Provides utility methods for operating on filter pipelines.
    """

    ...

# ---- Public re-export declarations (mirrors __all__) ----

__all__: List[str]
