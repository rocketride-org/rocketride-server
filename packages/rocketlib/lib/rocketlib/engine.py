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

# -----------------------------------------------------------------------------
# Declare the standard error misc types and functions
# -----------------------------------------------------------------------------
from enum import Enum
import logging
from pathlib import PurePosixPath
import re
import sys
import threading
import traceback
from typing import Any, Dict, List, Optional
from urllib.parse import urlparse, unquote

from .filters import IEndpointBase
from .types import Entry

import engLib


# -----------------------------------------------------------------------------
# Declare the original command line arguments
# -----------------------------------------------------------------------------
def args() -> List[str]:
    """
    Return the original command line arguments.
    """
    return engLib.args()  # noqa


# -----------------------------------------------------------------------------
# Declare the misc types and functions that are forwarded to engLib
# -----------------------------------------------------------------------------
def monitorStatus(*args) -> None:
    """
    Output the monitor status for long operations.
    """


globals()['monitorStatus'] = engLib.monitorStatus  # noqa


def monitorCompleted(size: int) -> None:
    """
    Add to the completed count/size.
    """


globals()['monitorCompleted'] = engLib.monitorCompleted  # noqa


def monitorFailed(size: int) -> None:
    """
    Add to the failed count/size.
    """


globals()['monitorFailed'] = engLib.monitorFailed  # noqa


def monitorDependencyDownload(*args) -> None:
    """
    Output the metrics.
    """


globals()['monitorDependencyDownload'] = engLib.monitorDependencyDownload  # noqa


def monitorMetrics() -> None:
    """
    Send the engine's metrics snapshot now: the engine builds it, writes it, and only then marks it written.

    It builds through the entry points ``ai.web.metrics`` bound once, as it
    was first imported, never through a name looked up now. It takes no
    snapshot: one handed in is refused (ValueError), logged, and never
    written, so no caller names a request tree or a figure the engine's
    metrics did not book. A snapshot that cannot be written is logged and
    raised, and its closed request trees ride the next one.
    """


globals()['monitorMetrics'] = engLib.monitorMetrics  # noqa


def busyCpuMs() -> float:
    """
    The engine's busy CPU in milliseconds: the CPU this process used while at least one pipe was out (a running total).
    """


globals()['busyCpuMs'] = engLib.busyCpuMs  # noqa


def monitorOther(*args) -> None:
    """
    Output a monitor line with a tag node code may write (``CHN``); every other tag is refused.

    An SSE event goes through the instance's ``sendSSE``, a trace line through
    the pipe's ``emitTrace`` and user notes through ``monitorUser``: the engine
    stamps those with the binding itself.
    """


globals()['monitorOther'] = engLib.monitorOther  # noqa


def monitorUser(notes: list = None) -> None:
    """
    Publish a source's notes for the status panel, or clear them with ``None`` when it shuts down.

    Args:
        notes: The note objects (dicts), or None to clear them.
    """


globals()['monitorUser'] = engLib.monitorUser  # noqa


class Lvl(Enum):
    """
    Engine logging levels.
    """

    Python = engLib.Lvl.Python
    Remoting = engLib.Lvl.Remoting
    DebugOut = engLib.Lvl.DebugOut
    DebugProtocol = engLib.Lvl.DebugProtocol


def isLevelEnabled(level: Lvl) -> bool:
    """
    Check if the specified Engine logging level is enabled.

    Args:
        level (Lvl): The Engine logging level to check.

    Returns:
        bool: True if the level is enabled, False otherwise.
    """
    pass


def isAppMonitor() -> bool:
    """
    Check if we are running with --monitor=app.
    """
    pass


globals()['Lvl'] = engLib.Lvl
globals()['isAppMonitor'] = engLib.isAppMonitor
globals()['isLevelEnabled'] = engLib.isLevelEnabled


def debug(*args) -> None:
    """
    Output debug messages. Shown when the appropriate trace level is enabled.
    """
    ...


def error(*args) -> None:
    """
    When an object fails, outputs the message to the job log.
    """
    ...


def warning(*args) -> None:
    """
    When an object has any type of warning, outputs the message to the job log.
    """
    ...


globals()['debug'] = engLib.debug
globals()['error'] = engLib.error
globals()['warning'] = engLib.warning


def readLine() -> str:
    """
    Read a line from the console.
    """
    ...


globals()['readLine'] = engLib.readLine  # noqa


class _LvlHandler(logging.Handler):
    """
    A custom logging handler that integrates with the Engine's logging system.

    This handler formats log records and routes them to the appropriate Engine logging
    functions (e.g., debug, warning, error) based on their severity levels.
    """

    def __init__(self, level: Lvl):
        super().__init__()

        self.engineLevel = level

        # Set logging level
        self.setLevel(logging.DEBUG)

        # Create and attach formatter
        levelName = str(level).upper()
        levelName = levelName[levelName.index('.') + 1 :]  # Skip leading 'LVL.'
        formatter = logging.Formatter(f'{levelName} %(message)s')
        self.setFormatter(formatter)

    def emit(self, record: logging.LogRecord):
        log_entry = self.format(record)
        if record.levelno >= logging.ERROR:
            error(log_entry)
        elif record.levelno >= logging.WARNING:
            warning(log_entry)
        else:
            debug(self.engineLevel, log_entry)


def configureLogger(name_: (str | tuple), level: Lvl):
    """
    Configure the logger with a custom logging handler for the specified Engine level.

    Args:
        name_ (str | tuple): The name(s) of the module(s) to attach the logging handler to.
        level: The Engine level to log to.
    """
    names = (name_,) if isinstance(name_, str) else name_

    # Create Engine logging handler if enabled
    handler = _LvlHandler(level) if level and isLevelEnabled(level) else None

    for name in names:
        # Configure logger for specified module
        logger = logging.getLogger(name)

        # Add Engine handler if enabled
        if handler:
            # Remove existing handlers
            while logger.handlers:
                logger.removeHandler(logger.handlers[0])

            logger.setLevel(logging.DEBUG)
            logger.addHandler(handler)

        # Let's only output errors otherwise
        else:
            logger.setLevel(logging.WARNING)
            for handler in logger.handlers:
                handler.setLevel(logging.WARNING)


# -----------------------------------------------------------------------------
# Python's own writes to stderr in the engine process: a node thread's uncaught
# exception and a logger nothing configured. The server reads the engine's
# stderr like its stdout, a line beginning with '>' as a monitor frame, so text
# a node chose (an exception's message) must never begin a line with it
# -----------------------------------------------------------------------------
def _escapeFrameStarts(text: str) -> str:
    """
    Give every line of ``text`` that begins with '>' a backslash before it, so it never reads as a monitor frame.

    Args:
        text: Text bound for the engine's stderr.

    Returns:
        The text, escaped; unchanged when no line begins with '>'.
    """
    return re.sub(r'(?m)^>', r'\\>', text)


def _threadExcepthook(args: Any) -> None:
    """
    Write a thread's uncaught exception to stderr as Python's default hook does, escaped.

    Args:
        args: The ``threading.ExceptHookArgs`` of the exception.
    """
    if args.exc_type is SystemExit or sys.stderr is None:
        return
    name = args.thread.name if args.thread is not None else threading.get_ident()
    text = ''.join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback))
    sys.stderr.write(_escapeFrameStarts(f'Exception in thread {name}:\n{text}'))
    sys.stderr.flush()


class _EscapedStderrHandler(logging._StderrHandler):
    """Python's last-resort handler (a record on a logger nothing configured), its text escaped."""

    def format(self, record: logging.LogRecord) -> str:
        """Format the record as the last-resort handler does, escaped."""
        return _escapeFrameStarts(super().format(record))


threading.excepthook = _threadExcepthook
logging.lastResort = _EscapedStderrHandler(logging.WARNING)


def expand(value: str) -> str:
    """
    Expand %key% values in the engine environment to a string.
    """
    ...


expand = engLib.expand  # noqa


def validatePipeline(config: dict, custom: list = []) -> dict:
    """
    Validate the pipeline configuration, with the caller's custom service definitions if any.

    ``custom`` is a list of service definitions in the services.json
    format, seen by this call only. A non-empty list replaces the custom
    services of any call this one runs inside; an empty list brings none,
    so a call made from a node's code during a call with custom services
    still sees those. A definition may nest at most 64 levels deep.
    """
    pass


globals()['validatePipeline'] = engLib.validatePipeline  # noqa


def getServiceDefinition(logicalType: str) -> Dict:
    """
    Return a service definition given a logical name.
    """
    ...


getServiceDefinition = engLib.getServiceDefinition  # noqa


def getServiceSchema(logicalType: str) -> Dict:
    """
    Return the RESOLVED service schema for a logical name: ``properties``
    with a ``path`` on every leaf, the ``params`` descriptors and the
    ``capabilities`` bitmask. This is what ``resolveConfig`` consumes.
    """
    ...


getServiceSchema = engLib.getServiceSchema  # noqa


def loadInstalledNodes(folders: Optional[List[str]] = None) -> None:
    """
    Load nodes into this engine.

    An engine starts with no node. This scans the folder of node sources
    (once, in an engine started ``--nodes=<folder>``) and then installed
    nodes, and registers every node type that is not registered yet. It may
    be called again after more nodes are installed.

    Args:
        folders: The names of the node folders under the installed nodes
            folder to load, with the shared core; no other installed folder
            is read. A run passes the nodes its pipeline names, once they
            are installed and before the pipeline is loaded, so a folder
            another run installed beside them is never read; the server
            passes an empty list. None loads every installed node, which is
            also what a process that never calls this gets on its first
            read of the registry.

    Raises:
        Exception: A definition the scan found is refused.
    """
    ...


loadInstalledNodes = engLib.loadInstalledNodes  # noqa


def nodesSourceDir() -> str:
    """
    Return the folder of node sources this engine was started with
    (``--nodes=<folder>``, resolved to a full path), or '' when it was given
    none. A node found there is used before one in the installed nodes
    folder. The server gives its runs the same folder.
    """
    ...


nodesSourceDir = engLib.nodesSourceDir  # noqa


def requiredNodes(task: Dict) -> list:
    """
    Return the nodes a task's pipeline needs: every node type its components
    name, in lower case and sorted, each once.

    A run asks this of the task file it was started with before it loads its
    nodes: these are the nodes to install. No node inserts another, so the
    components' providers are the whole list. A built-in is named by its type
    (``llm_openai``), a published node by ``<developerId>.<name>``.

    Args:
        task: The task JSON, as the engine's task file holds it
            (``{config: {pipeline: {components: [...]}}}``).

    Returns:
        The names; empty for a task with no pipeline.
    """
    config = task.get('config') if isinstance(task, dict) else None
    pipeline = config.get('pipeline') if isinstance(config, dict) else None
    components = pipeline.get('components') if isinstance(pipeline, dict) else None
    names = {
        str(component.get('provider') or '').lower() for component in components or [] if isinstance(component, dict)
    }
    names.discard('')
    return sorted(names)


def getServiceDefinitions(custom: list = [], internal: bool = False) -> Dict:
    """
    Return every service schema, plus the caller's custom service definitions if any.

    ``custom`` is a list of service definitions in the services.json
    format, seen by this call only. A non-empty list replaces the custom
    services of any call this one runs inside; an empty list brings none,
    so a call made from a node's code during a call with custom services
    still sees those. A definition may nest at most 64 levels deep.

    A service marked ``internal`` is left out, since the listing is what a
    UI shows, unless ``internal`` is true. A caller that serves custom
    definitions asks for them: ``getServiceSchema`` sees only registered
    services, so the listing is the one source of a custom service's
    resolved schema.
    """
    ...


getServiceDefinitions = engLib.getServiceDefinitions  # noqa


def getCredentialTypes(custom: list = []) -> Dict[str, Dict]:
    """
    Return every credential type, resolved, by name.

    Every registered node's form of a type, merged, and the forms the
    ``custom`` service definitions declare (seen by this call only). Each is
    a dict: ``type``, ``label``, ``description`` and ``properties`` (the
    connection's fields, top-level fields expanded as in a resolved schema:
    ``name``, ``path``, ``type``, ``title``, ``secret`` ...), and ``oneOf``
    when the type has groups only one of which a connection holds. The
    engine is the one parser of the forms; a custom service that does not
    parse raises.
    """
    ...


getCredentialTypes = engLib.getCredentialTypes  # noqa


def getVersion() -> dict:
    """
    Return Engine version information.
    """
    pass


globals()['getVersion'] = engLib.getVersion


def processArguments(args: List[str]):
    """
    Process command line arguments.
    """
    ...


processArguments = engLib.processArguments  # noqa


def getTask() -> 'Optional[dict]':
    """
    Return the task JSON of the task currently executing in this process,
    or None when no task is running. Published by the engine around the
    task's begin/end window, never sourced from the environment. It carries
    no identity: whose state and files a node reaches is decided by the
    server per binding (``self.state`` / ``self.files``).

    It is the task AS THE ENGINE RUNS IT, which is not always the file
    byte for byte. One difference is worth naming: a single-job ``.task``
    manifest carrying a top-level ``egress`` object used to publish that
    object here; the engine's conversion of such a manifest no longer
    copies it, so the snapshot omits ``egress``. Nothing in the engine
    reads that section any more, and the one thing that does - the data
    server's doors gateway - takes it from the launch line the engine
    holds, or reads the task file itself. The section carries the gateway's
    token, so it does not belong in a snapshot node code can read.
    """
    ...


getTask = engLib.getTask  # noqa


def isCancelled() -> bool:
    """Return whether the engine or the calling engine thread is cancelled.

    Long-running sources should poll this between bounded waits and return
    from scanObjects when it becomes true, allowing node teardown to run.
    """
    return engLib.isCancelled()


def releaseGlobals(controlId: str, globalKey: str = '') -> None:
    """Release a control's IGlobals on every node of this engine: every caller's.

    An IGlobal belongs to ONE CALLER, so this ends every caller's slot of the
    control named, and the configuration the control last sent goes with
    them. A slot no binding holds is ended (``endGlobal``) now; a held one
    ends at its last binding's release, and the next frame of that control
    builds fresh ones.

    The server sends this, over the data channel, when the control ends and
    whenever its resolved configuration or env changes - otherwise a caller
    would keep a client, or a credential, built from a configuration that is
    gone. An unknown control does nothing, and the empty control (the default
    slot) is never released. Blocking: call it off the event loop.

    Args:
        controlId: The control whose IGlobals are released, for every caller.
        globalKey: ONE configuration's slots, by the fingerprint the server
            stamps on every frame as ``_caller.globalKey``; it names the key
            it is RETIRING on a release that follows a configuration change.
            Empty (the default) releases every slot of the control, which is
            what a control leaving the registry, a dropped hold, and an older
            server all mean. Naming it leaves a caller whose configuration did
            not change holding its IGlobal, instead of rebuilding it.
    """
    # Bound at call time, as isCancelled is: an engine without the function
    # fails the call, never the import of rocketlib
    engLib.releaseGlobals(controlId, globalKey)


# -----------------------------------------------------------------------------
# Additional functionality
# -----------------------------------------------------------------------------
def _masked(value: Any) -> Any:
    """A config with every scalar leaf replaced by ***: its keys and shape only (a config may carry secrets)."""
    if isinstance(value, dict):
        return {key: _masked(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_masked(item) for item in value]
    return value if value is None else '***'


def outputEndpointParameters(endpoint: IEndpointBase):
    """
    Output all the configuration parameters passed, the service config and parameters as keys only.
    """
    debug(endpoint.protocol + endpoint.name)
    debug('    openMode          :', endpoint.openMode)
    debug('    endpointMode      :', endpoint.endpointMode)
    debug('    level             :', endpoint.level)
    debug('    name              :', endpoint.name)
    debug('    key               :', endpoint.key)
    debug('    physicalType      :', endpoint.physicalType)
    debug('    logicalType       :', endpoint.logicalType)
    debug('    protocol          :', endpoint.protocol)
    debug('    serviceMode       :', endpoint.serviceMode)
    debug('    segmentSize       :', endpoint.segmentSize)
    debug('    storePath         :', endpoint.storePath)
    debug('    commonTargetPath  :', endpoint.commonTargetPath)
    debug('    serviceConfig     :', _masked(endpoint.serviceConfig))
    debug('    parameters        :', _masked(endpoint.parameters))


def outputField(object: Entry, item):
    """
    Output all the fields that have values set on the object.
    """
    mixed = item[:1].capitalize() + item[1:]

    hasValue = getattr(object, 'has' + mixed)
    if not hasValue:
        return

    value = getattr(object, item)
    debug('        ', item.ljust(18) + ':', value)


def outputEntry(object: Entry):
    """
    Output an object Entry.
    """
    debug('    ', object.url)
    outputField(object, 'path')
    outputField(object, 'fileName')
    outputField(object, 'objectId')
    outputField(object, 'instanceId')
    outputField(object, 'version')
    outputField(object, 'flags')
    outputField(object, 'attrib')
    outputField(object, 'size')
    outputField(object, 'storeSize')
    outputField(object, 'wordBatchId')
    outputField(object, 'keyId')
    outputField(object, 'createTime')
    outputField(object, 'accessTime')
    outputField(object, 'modifyTime')


def outputException():
    """
    Output an exception into a user readable form and log it to the engine.
    """
    # Get current system exception
    ex_type, ex_value, ex_traceback = sys.exc_info()

    # Extract unformatter stack traces as tuples
    trace_back = traceback.extract_tb(ex_traceback)

    debug('Exception type     : %s ' % ex_type.__name__)
    debug('Exception message : %s' % ex_value)
    for trace in trace_back:
        debug('    File : %s , Line : %d, Func.Name : %s, Message : %s' % (trace[0], trace[1], trace[2], trace[3]))


def hasInvalidCharacters(filepath: str):
    r"""
    Check if any part of the given file path (excluding the first component) contains invalid characters.

    Windows does not allow the following characters in filenames:
    < > : " / \ | ? * ;

    The first component is ignored unless it's a drive letter (e.g., "C:").

    :param filepath: The full file path to validate.
    :return: True if any invalid characters are found in any directory or filename (excluding the first component), otherwise False.
    """
    invalid_chars = r'[<>:"/\\|?*]'

    # Normalize and remove the scheme (e.g., aws://, file://)
    parsed = urlparse(filepath)
    path = unquote(parsed.path.strip('/'))  # Decode URL and remove leading slash

    # Use PurePosixPath to split path reliably
    parts = PurePosixPath(path).parts

    if not parts:
        return False  # No path components

    for part in parts:
        # Check for invalid characters
        if re.search(invalid_chars, part):
            return True
    return False
