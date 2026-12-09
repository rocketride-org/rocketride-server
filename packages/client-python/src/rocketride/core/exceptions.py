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
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
Custom Exception Classes for RocketRide Operations.

This module provides specialized exception classes for different types of errors
that can occur when working with RocketRide. These exceptions provide better error
context and make it easier to handle different failure scenarios appropriately.

The exception hierarchy helps you:
- Distinguish between different types of failures
- Access detailed error information from the server
- Handle errors at the appropriate level of specificity
- Debug issues with comprehensive error context

Usage:
    from rocketride.exceptions import ConnectionException, PipeException

    try:
        await client.connect()
        result = await client.send(token, data)
    except ConnectionException as e:
        print(f"Connection failed: {e}")
        # Handle connection-specific errors
    except PipeException as e:
        print(f"Data pipe error: {e}")
        # Handle data transfer errors
    except RocketRideException as e:
        print(f"General RocketRide error: {e}")
        # Handle any other RocketRide errors
"""

from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

from typing_extensions import NotRequired, TypedDict

#: The Settings section of the Agent Connections group's landing: where a
#: ``TASK_AUTH_REQUIRED`` refusal sends a person when it names no agent. The
#: server's ``CONNECTIONS_LANDING_SECTION``, the same value, so the section an
#: ``authUrl`` names is the one the Settings page lists.
CONNECTIONS_LANDING_SECTION = 'agent-connections:agents'

#: An agent's section is this prefix and its key (the server's ``CONNECTIONS_AGENT_SECTION``).
_CONNECTIONS_AGENT_SECTION = 'agent-connections:agent:'


def agent_connections_section(pipeline_key: str) -> str:
    """
    The Settings section of an agent's Agent Connections page: where a ``TASK_AUTH_REQUIRED`` refusal sends a person for its ``pipelineKey``.

    The key is escaped as ``encodeURIComponent`` escapes it, as the server
    writes it into ``authUrl``.

    Args:
        pipeline_key: The agent's key (a refusal's ``pipelineKey``).

    Returns:
        The section id, such as ``agent-connections:agent:dev%3AdocBrain``.
    """
    return _CONNECTIONS_AGENT_SECTION + quote(pipeline_key, safe="!~*'()")


class MissingCredential(TypedDict):
    """
    One node a run cannot start for want of a connection: one entry of a ``TASK_AUTH_REQUIRED`` refusal's ``missing``.

    Attributes:
        node: The node's component id in the pipeline.
        type: The credential type the node declares (a provider, such as ``qdrant``).
        reason: Why it cannot run, in words a person reads.
        scopes: The scope names and targets the node needs. Beside
            ``credentialId``: what that connection is missing. Without it:
            everything the node needs, read from the pipeline, never
            anything of a connection. A per-call node's can hold
            ``/per-call``: a marker for any target its connection lists,
            never a name to allow (``allow`` refuses it); for a connection
            the person can view that lists no target it is the whole list,
            and the connection must list a target, or another be chosen.
        credentialId: For a connection that does not allow enough: that
            connection's id. Absent when the connection chosen for the node
            is not one the person can view (their credentials ``list`` does
            not show it, or the run is another person's), and on every
            other reason.
        text: The node's sentence, as the refusal's message words it (the
            node id, its type and what it lacks, such as
            ``"db_1" (postgres: ...)``). Absent from an older server.
    """

    node: str
    type: str
    reason: str
    scopes: NotRequired[List[str]]
    credentialId: NotRequired[str]
    text: NotRequired[str]


def _missing_in(value: Any) -> Tuple[MissingCredential, ...]:
    """
    The ``missing`` entries of a packet: each with a string ``node``, ``type`` and ``reason``, copied.

    Args:
        value: The packet's ``missing`` (anything).

    Returns:
        The entries, in the server's order, with only the fields the type
        declares; none for anything that is not a list.
    """
    # Step 1: only a list lists nodes
    if not isinstance(value, (list, tuple)):
        return ()

    # Step 2: each well-formed entry, its optional fields kept only when they have their type
    entries: List[MissingCredential] = []
    for raw in value:
        if not isinstance(raw, dict):
            continue
        node, kind, reason = raw.get('node'), raw.get('type'), raw.get('reason')
        if not (isinstance(node, str) and isinstance(kind, str) and isinstance(reason, str)):
            continue
        entry: MissingCredential = {'node': node, 'type': kind, 'reason': reason}
        scopes = raw.get('scopes')
        if isinstance(scopes, (list, tuple)):
            entry['scopes'] = [scope for scope in scopes if isinstance(scope, str)]
        credential_id = raw.get('credentialId')
        if isinstance(credential_id, str):
            entry['credentialId'] = credential_id
        text = raw.get('text')
        if isinstance(text, str):
            entry['text'] = text
        entries.append(entry)
    return tuple(entries)


class DAPException(Exception):
    """
    Base exception class for Debug Adapter Protocol (DAP) errors.

    This exception wraps DAP error responses to provide structured access to
    error information including file locations, line numbers, and other
    contextual data returned by RocketRide servers.

    The class preserves the complete DAP result dictionary while extracting
    the error message for standard exception handling patterns.

    Attributes:
        dap_result: Complete DAP result dictionary containing detailed error
                   information and context from the server

    Example:
        try:
            result = await client.some_operation()
            if client.did_fail(result):
                raise DAPException(result)
        except DAPException as e:
            print(f"Error: {e}")

            # Access detailed error context
            if 'file' in e.dap_result and 'line' in e.dap_result:
                print(f"Location: {e.dap_result['file']}:{e.dap_result['line']}")

            # Access full error context
            print(f"Full details: {e.dap_result}")
    """

    def __init__(self, dap_result: Dict[str, Any]):
        """
        Initialize DAPException with a DAP result dictionary.

        Args:
            dap_result: DAP response dictionary containing error information.
                       Expected to have a 'message' field with the error description,
                       and may include additional context like 'file', 'line', etc.
        """
        # Extract error message for the base exception
        error_message = dap_result.get('message', 'Unknown DAP error')
        super().__init__(error_message)

        # Store complete DAP result for detailed error analysis
        self.dap_result = dap_result or {}

    def __reduce__(self):
        # Rebuilt from the DAP result its constructor takes, so it crosses a process boundary
        return (self.__class__, (self.dap_result,), self.__dict__)

    @property
    def code(self) -> Optional[str]:
        """
        Machine-readable error code sent by the server, or None.

        Task failures carry one (``TASK_NOT_REGISTERED``, ``TASK_AMBIGUOUS``,
        ``TASK_COMPLETED``, ``TASK_STOPPED`` (also a data request to a task
        that is stopping), and ``TASK_ENV_CHANGED`` when a ``use()`` of a
        pipeline already running with other
        ``ROCKETRIDE_*`` values is refused: restart the task to apply them,
        or pass ``use_existing``; that refusal lists the variables in
        ``names``; ``TASK_AUTH_REQUIRED`` when nodes have no connection to
        use, listed in ``missing``, with ``authUrl`` and ``pipelineKey``);
        classify on it rather than on the message text, which is written for
        people.
        """
        code = self.dap_result.get('code')
        return code if isinstance(code, str) else None

    @property
    def hint(self) -> Optional[str]:
        """
        Troubleshooting text the SDK attached for a developer, or None.

        Kept apart from the message so an application can show the message
        to an end user without the developer checklist.
        """
        hint = self.dap_result.get('hint')
        return hint if isinstance(hint, str) else None

    @property
    def names(self) -> Tuple[str, ...]:
        """
        The names the server's error packet lists beside its code, read instead of the message.

        A ``TASK_ENV_CHANGED`` refusal lists the ``ROCKETRIDE_*`` variables
        whose values differ from those the running pipeline uses (names
        only, never a value), so a caller can show them without parsing the
        message. Empty when the packet lists none (any other failure, or a
        server that predates the field).
        """
        # Step 1: only a list carries names; anything else reads as none
        names = self.dap_result.get('names')
        if not isinstance(names, (list, tuple)):
            return ()

        # Step 2: its string entries, in the server's order
        return tuple(name for name in names if isinstance(name, str))

    @property
    def missing(self) -> Tuple[MissingCredential, ...]:
        """
        The nodes a ``TASK_AUTH_REQUIRED`` refusal names, so a caller asks for them all at once.

        Every node of the pipeline that has no connection it may use, one
        entry each (:class:`MissingCredential`). Empty for any other failure,
        or a server that predates the field.
        """
        return _missing_in(self.dap_result.get('missing'))

    @property
    def authUrl(self) -> Optional[str]:
        """
        Where a person chooses the connections a ``TASK_AUTH_REQUIRED`` refusal names, or None.

        The cloud's Settings, at the agent's Agent Connections page. None on
        a server with no public web origin (OSS, desktop): open Settings ›
        Agent Connections there instead.
        """
        url = self.dap_result.get('authUrl')
        return url if isinstance(url, str) and url else None

    @property
    def pipelineKey(self) -> Optional[str]:
        """
        The agent (pipeline) a ``TASK_AUTH_REQUIRED`` refusal is about, or None.

        Its key as its connections are kept: the ``key`` of its
        ``AgentConnections`` entry (``client.credentials``).
        """
        key = self.dap_result.get('pipelineKey')
        return key if isinstance(key, str) and key else None

    @property
    def field(self) -> Optional[str]:
        """
        The argument a ``TASK_INVALID_ARGUMENT`` refusal names, by its name (``name``, ``scopes``, a node's id), or None.

        Never a value: it says which input to show the refusal at, as a form
        does for a connection name another connection of the type already has.
        """
        field = self.dap_result.get('field')
        return field if isinstance(field, str) and field else None

    @property
    def requires(self) -> Optional[str]:
        """
        The argument that answers a ``TASK_INVALID_ARGUMENT`` refusal, when one does, or None.

        ``secretFields`` when a connection update changes where its key goes,
        or how safely, without the key. A form keys on this, never on the
        message text.
        """
        requires = self.dap_result.get('requires')
        return requires if isinstance(requires, str) and requires else None

    @property
    def fields(self) -> Optional[List[str]]:
        """
        Every argument a ``TASK_INVALID_ARGUMENT`` refusal names, when it names several, or None.

        Each field a connection update moved without the key; ``field`` is
        the first. A form marks them all at once.
        """
        fields = self.dap_result.get('fields')
        if not isinstance(fields, list):
            return None
        named = [name for name in fields if isinstance(name, str) and name]
        return named or None


class RocketRideException(DAPException):
    """
    Base exception for all RocketRide operations.

    This is the root exception class for all RocketRide-specific errors.
    Catch this exception type to handle any error that originates from
    RocketRide operations while still having access to detailed error context.

    Example:
        client = RocketRideClient(uri)
        try:
            await client.connect(auth)
            result = await client.use(filepath="pipeline.json")
            await client.send(result['token'], data)
        except RocketRideException as e:
            print(f"RocketRide operation failed: {e}")
            # This catches all RocketRide-specific errors
        except Exception as e:
            print(f"Unexpected error: {e}")
            # This catches non-RocketRide errors
    """

    pass


class ConnectionException(RocketRideException):
    """
    Exception raised for connection-related issues.

    Raised when there are problems connecting to RocketRide servers,
    maintaining connections, or when connections are lost unexpectedly.

    Common scenarios:
    - Server is unreachable or offline
    - Network connectivity issues
    - Authentication failures
    - WebSocket connection problems
    - Connection timeouts

    Example:
        try:
            await client.connect()
        except ConnectionException as e:
            print(f"Failed to connect to RocketRide server: {e}")
            # Maybe retry with different settings or show user error
        except Exception as e:
            print(f"Unexpected connection error: {e}")
    """

    pass


class AuthenticationException(ConnectionException):
    """Raised when authentication fails (bad API key or credentials)."""

    pass


class CommandException(RocketRideException, RuntimeError):
    """
    A command the server refused, such as starting or validating a pipeline.

    ``code`` says why, e.g. ``NODE_NOT_ENTITLED``. Also a :class:`RuntimeError`,
    which is what these failures raised before ``code`` reached the caller.
    """


class PipeException(RocketRideException, RuntimeError):
    """
    Exception raised for data pipe operations.

    Raised when there are problems with data pipes used for sending
    data to pipelines, uploading files, or streaming operations.

    Note:
        Also inherits from :class:`RuntimeError` for backward compatibility with
        callers that previously caught ``RuntimeError`` from
        ``client.send()`` / ``client.pipe()`` / pipe ``open()``/``write()``/``close()``.

    Common scenarios:
    - Failed to open data pipe
    - Error writing data to pipe
    - Pipe closed unexpectedly
    - Data format or size issues
    - Server-side processing errors

    Example:
        try:
            pipe = await client.pipe(token, mimetype="text/csv")
            await pipe.open()
            await pipe.write(csv_data)
            result = await pipe.close()
        except PipeException as e:
            print(f"Data pipe error: {e}")
            # Handle data transfer failures
        except Exception as e:
            print(f"Unexpected pipe error: {e}")
    """

    pass


class ExecutionException(RocketRideException):
    """
    Exception raised for pipeline execution issues.

    Raised when there are problems starting, running, or managing
    RocketRide pipelines and processing tasks.

    Common scenarios:
    - Pipeline configuration errors
    - Failed to start pipeline
    - Pipeline crashed during execution
    - Resource allocation problems
    - Invalid pipeline parameters

    Example:
        try:
            result = await client.use(filepath="broken_pipeline.json")
            token = result['token']
        except ExecutionException as e:
            print(f"Pipeline execution failed: {e}")
            # Check pipeline configuration or server resources
        except Exception as e:
            print(f"Unexpected execution error: {e}")
    """

    pass


class ValidationException(RocketRideException):
    """
    Exception raised for input validation failures.

    Raised when input data, configurations, or parameters don't meet
    the requirements for RocketRide operations.

    Common scenarios:
    - Invalid file paths or missing files
    - Malformed configuration data
    - Invalid API keys or tokens
    - Unsupported data formats
    - Parameter value out of range

    Example:
        try:
            # This might raise ValidationException if file doesn't exist
            result = await client.use(filepath="nonexistent.json")
        except ValidationException as e:
            print(f"Input validation failed: {e}")
            # Check your inputs and fix the issue
        except Exception as e:
            print(f"Unexpected validation error: {e}")
    """

    pass
