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

from typing import Any, Dict, List, Literal, Optional, Tuple, Union

from typing_extensions import NotRequired, TypedDict

from ..types.consent import ConsentQuestion, ConsentReason
from ..types.credentials import ScopeShortfall
from ..types.service import CREDENTIAL_BINDING_REASON

#: The Settings section of the Agent Connections page: where a
#: ``TASK_AUTH_REQUIRED`` refusal's ``authUrl`` sends a person. The server's
#: ``CONNECTIONS_LANDING_SECTION``, the same value, so the section an
#: ``authUrl`` names is the one the Settings page lists.
CONNECTIONS_LANDING_SECTION = 'agent-connections:agents'

#: The levels a connection may belong to, as a refusal names them.
_LEVELS = ('user', 'team', 'org')


class MissingCredential(TypedDict):
    """
    One node a run cannot start for want of its connection: one entry of a ``TASK_AUTH_REQUIRED`` refusal's ``missing``.

    A node names its connection in its config (``"connection": "<name>"``).
    The name is found as the caller's own, else their home team's, else the
    organization's; a connection of that name that is disabled, needs signing
    in again, or does not allow what the node asks for refuses the run. So
    does one its owner has not allowed for the run (a ``ConsentReason``), the
    question then carried by ``DAPException.consent``.

    Attributes:
        node: The node's component id in the pipeline.
        title: The node's title for people: the name the pipeline gives the
            component, else its service's title.
        type: The credential type the node declares (a provider, such as ``qdrant``).
        label: The type's display name (``Qdrant``).
        name: The connection name the node's config gives; absent for
            ``no_connection_name``.
        reason: Why the node cannot run (``CREDENTIAL_BINDING_REASON`` or ``ConsentReason``).
        pipe: For an app's question: the pipeline file the node is in.
        level: Whose connection the name found: ``user`` (the caller's own),
            ``team`` (their home team's) or ``org``; present when one was found.
        credentialId: The connection the name found, when the caller may see it.
        scopes: For ``not_allowed``: each setting the node asks for a value
            of that the connection does not allow, with that value.
        text: One sentence saying why, in the server's words, naming the
            node's connection (``Sales DB (yours) is disabled``).
    """

    node: str
    title: NotRequired[str]
    type: str
    label: str
    name: NotRequired[str]
    reason: Union[CREDENTIAL_BINDING_REASON, ConsentReason]
    pipe: NotRequired[str]
    level: NotRequired[Literal['user', 'team', 'org']]
    credentialId: NotRequired[str]
    scopes: NotRequired[List[ScopeShortfall]]
    text: str


def _missing_in(value: Any) -> Tuple[MissingCredential, ...]:
    """
    The ``missing`` entries of a packet: each with a string ``node``, ``type``, ``label``, ``reason`` and ``text``, copied.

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
        node, kind, label, reason, text = (raw.get(key) for key in ('node', 'type', 'label', 'reason', 'text'))
        if not all(isinstance(part, str) for part in (node, kind, label, reason, text)):
            continue
        entry: MissingCredential = {'node': node, 'type': kind, 'label': label, 'reason': reason, 'text': text}
        title = raw.get('title')
        if isinstance(title, str):
            entry['title'] = title
        name = raw.get('name')
        if isinstance(name, str):
            entry['name'] = name
        pipe = raw.get('pipe')
        if isinstance(pipe, str):
            entry['pipe'] = pipe
        level = raw.get('level')
        if level in _LEVELS:
            entry['level'] = level
        credential_id = raw.get('credentialId')
        if isinstance(credential_id, str):
            entry['credentialId'] = credential_id
        scopes = raw.get('scopes')
        if isinstance(scopes, (list, tuple)):
            # A shortfall names its setting; its value is kept as given
            entry['scopes'] = [
                {'field': scope['field'], 'value': scope.get('value')}
                for scope in scopes
                if isinstance(scope, dict) and isinstance(scope.get('field'), str)
            ]
        entries.append(entry)
    return tuple(entries)


#: The code of a refusal of a call's ``params``, whose ``errors`` say why per parameter.
_PARAM_REJECTED = 'TASK_PARAM_REJECTED'


class ParamRejection(TypedDict):
    """
    One parameter a call passed that the server refused: one entry of a ``TASK_PARAM_REJECTED`` refusal's ``errors``.

    Attributes:
        name: The parameter, by the public name the call gave it (``linkValidity``); empty when the call's
            ``params`` as a whole is refused (not a mapping).
        reason: Why, in the server's words: the choices, bounds or type the parameter allows, by its public
            name (``"linkValidity" must be one of [300, 900, 3600]``), or that the pipeline has no such parameter.
            Never the value sent.
    """

    name: str
    reason: str


def _rejections_in(value: Any) -> Tuple[ParamRejection, ...]:
    """
    The ``errors`` entries of a ``TASK_PARAM_REJECTED`` packet: each with a string ``name`` and a non-empty ``reason``.

    Args:
        value: The packet's ``errors`` (anything).

    Returns:
        The entries, in the server's order, with only the fields the type
        declares; none for anything that is not a list.
    """
    # Step 1: only a list lists parameters
    if not isinstance(value, (list, tuple)):
        return ()

    # Step 2: each well-formed entry, copied with its two fields
    entries: List[ParamRejection] = []
    for raw in value:
        if not isinstance(raw, dict):
            continue
        name, reason = raw.get('name'), raw.get('reason')
        if isinstance(name, str) and isinstance(reason, str) and reason:
            entries.append({'name': name, 'reason': reason})
    return tuple(entries)


def _consent_in(value: Any) -> Optional[ConsentQuestion]:
    """
    The question of a packet: its subject and each well-formed use, kept as the server sent them.

    Args:
        value: The packet's ``consent`` (anything).

    Returns:
        The question; None for anything that is not one, or one with no well-formed use.
    """
    # Step 1: a subject with its publisher and name
    if not isinstance(value, dict):
        return None
    subject, uses = value.get('subject'), value.get('uses')
    if not isinstance(subject, dict) or not isinstance(uses, (list, tuple)):
        return None
    if subject.get('kind') not in ('pipeline', 'app') or not all(
        isinstance(subject.get(key), str) for key in ('publisherOrgId', 'name')
    ):
        return None

    # Step 2: each use that names its node, its connection, whose it is and where its answer stands
    kept = [
        use
        for use in uses
        if isinstance(use, dict)
        and all(isinstance(use.get(key), str) for key in ('node', 'type', 'name', 'connectionId'))
        and use.get('level') in _LEVELS
        and isinstance(use.get('answerable'), bool)
        and isinstance(use.get('granted'), bool)
    ]
    return {'subject': subject, 'uses': kept} if kept else None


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
        error_message = dap_result.get('message') or 'Unknown DAP error'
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
        ``TASK_COMPLETED``, ``TASK_STOPPED``; ``TASK_AUTH_REQUIRED`` when
        nodes cannot run on the connection they name, listed in ``missing``,
        with ``authUrl``; ``TASK_PARAM_REJECTED`` when the call's ``params``
        are refused, each parameter's reason in ``errors``);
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
    def missing(self) -> Tuple[MissingCredential, ...]:
        """
        The nodes a ``TASK_AUTH_REQUIRED`` refusal names, so a caller fixes them all at once.

        Every node of the pipeline that cannot run on the connection it
        names, one entry each (:class:`MissingCredential`). Empty for any
        other failure.
        """
        return _missing_in(self.dap_result.get('missing'))

    @property
    def errors(self) -> Tuple[ParamRejection, ...]:
        """
        The parameters a ``TASK_PARAM_REJECTED`` refusal names, each with why, so a caller fixes them all at once.

        One entry per refused parameter (:class:`ParamRejection`), by the
        public name the call gave it. Empty for any other failure: another
        packet's ``errors`` (a validation's, whose entries have another shape)
        is not read as one.
        """
        if self.code != _PARAM_REJECTED:
            return ()
        return _rejections_in(self.dap_result.get('errors'))

    @property
    def reason(self) -> Optional[str]:
        """
        Why a refusal was made when no node is to blame, so ``missing`` is empty, or None.

        ``publisher_left`` on a ``TASK_AUTH_REQUIRED`` refusal of a personal
        publication's run with no person (a schedule, a webhook, a run-now)
        whose publisher is no longer a member of the organization. None when
        the packet carries none.
        """
        reason = self.dap_result.get('reason')
        return reason if isinstance(reason, str) and reason else None

    @property
    def authUrl(self) -> Optional[str]:
        """
        Where a person manages the connections a ``TASK_AUTH_REQUIRED`` refusal names, or None.

        The cloud's Settings, at the Agent Connections page. None on a
        server with no public web origin (OSS, desktop): open Settings ›
        Agent Connections there instead.
        """
        url = self.dap_result.get('authUrl')
        return url if isinstance(url, str) and url else None

    @property
    def consent(self) -> Optional[ConsentQuestion]:
        """
        The question a ``TASK_AUTH_REQUIRED`` refusal carries, or None.

        Sent when connections their owners have not allowed would be handed to an agent from another
        organization or to a node that is not a platform node: the subject and every use that needs consent, each
        with whether the person may answer for it (``answerable``) and whether it is allowed already
        (``granted``). Answer it with ``client.consent.answer``, or ``client.consent.request`` for the uses an
        admin must allow. None on any other failure.
        """
        return _consent_in(self.dap_result.get('consent'))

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
