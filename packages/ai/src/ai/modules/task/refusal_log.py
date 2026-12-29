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
One server log line for each refused call (``TaskConn._call_method``, and the HTTP data door for what it refuses itself).

A call the server refuses is answered to the caller, and nothing else on the server tells the operator about it. This
module writes one line for it, at the level the server logs by default. The line says which refusal it was, what was
called and who called. The refusal's text, the parameters, the data and a run's id are left out. Of the address, each
part is written only if it has the form of a name; a part that looks like a key is not (``_is_name``: a check of the
form, so a key that looks like a plain name passes it). The caller's own developer id is written as it is.
"""

import re
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any, Dict, Iterable, Iterator, List, Optional

from rocketlib import debug, warning

from ai.account.base import OutOfCreditsError, SubscriptionRequiredError

from . import credential_scrub
from .address import SEGMENT_PATTERN, parse_target
from .caller_stamp import carries_config
from .task_control import is_control_id
from .types import SessionChanged, TaskError

if TYPE_CHECKING:
    from fastapi import Request

    from .task_conn import TaskConn

#: The codes a line can carry: the server's own, never a word a node's error brought along. A cancelled request
#: is the caller's own doing, not a refusal
CODES = frozenset(
    {value for name, value in vars(TaskError).items() if name.isupper() and isinstance(value, str)}
    - {TaskError.CANCELLED}
    | {OutOfCreditsError.code, SubscriptionRequiredError.code, credential_scrub.MASKING_FAILED}
)

#: These codes answer a name the server did NOT find: their ``address`` is the caller's own text
_NAME_NOT_FOUND = frozenset({TaskError.NOT_REGISTERED, TaskError.INVALID_ARGUMENT})

#: A version is written up to here: a longer number is something else pasted in its place
_VERSION_MAX = 999_999

_NOT_SHOWN = 'address not shown'
_ADDRESS_MAX = 200

#: An id that could be a key pasted in its place: a word of 12 or more mixing letters and digits, or 24 or more
#: characters with a small letter, a capital and a digit. A UUID, which the canvas names pipelines by, is not one
_KEY_LIKE = re.compile(
    r'(?<![A-Za-z0-9])(?=[A-Za-z]*[0-9])(?=[0-9]*[A-Za-z])[A-Za-z0-9]{12}'
    r'|^(?=.*[a-z])(?=.*[A-Z])(?=.*[0-9]).{24}'
)
_UUID = re.compile(r'[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')

#: What the handler of the request being dispatched was refused with (``note``)
_REFUSED_WITH: ContextVar[Optional[List[BaseException]]] = ContextVar('refused_with', default=None)


@contextmanager
def noted() -> Iterator[List[BaseException]]:
    """Collect what ``note`` is told while one request is dispatched: each request sees only its own."""
    errors: List[BaseException] = []
    token = _REFUSED_WITH.set(errors)
    try:
        yield errors
    finally:
        _REFUSED_WITH.reset(token)


def note(error: BaseException) -> None:
    """Keep the error a request is being answered with (``TaskConn.build_exception``)."""
    errors = _REFUSED_WITH.get()
    if errors is not None:
        errors.append(error)


def write(conn: 'TaskConn', request: Dict[str, Any], account: Any, error: BaseException) -> None:
    """
    Write the line for one refused call, if it is a call that starts work and a refusal of the server's own.

    The server's own in-process connection writes none (``TaskConn.logs_refusals``).

    Args:
        conn: The connection the call came in on.
        request: The call.
        account: Who sent it, read before its handler ran: the session may have changed since.
        error: What it was refused with.
    """
    if conn.logs_refusals:
        with _never_raises():
            _write(_called(request), conn._server, request, account, error, conn._connection_id)


def write_at_door(request: 'Request', address: Optional[str], error: BaseException) -> None:
    """
    Write the line for a request the HTTP data door refused itself, before or beside its connection to the server.

    An error the server answered that connection with has its line already (``write``). The SDK raises it as a class of
    its own, so it is none of the two the door's own checks raise.

    Args:
        request: The HTTP request.
        address: The address called: the path's, or the one the caller's key is scoped to; None when neither names one.
        error: What the door answers with.
    """
    if isinstance(error, (TaskError, PermissionError)):
        with _never_raises():
            call = {'arguments': {'token': address}}
            server = getattr(request.app.state, 'task', None)
            _write('webhook', server, call, request.state.account, error, 'http')


@contextmanager
def _never_raises() -> Iterator[None]:
    """The caller's answer does not depend on the line."""
    try:
        yield
    except Exception as e:
        debug(f'A refused call was not logged: {type(e).__name__}')


def _write(
    called: Optional[str], server: Any, request: Dict[str, Any], account: Any, error: BaseException, connection: Any
) -> None:
    code = _code_of(error)
    if code is None or called is None:
        return
    try:
        address = _address(server, request, account, error)
    except Exception:
        # Whatever was sent in the address's place, the refusal has its line (_address)
        address = _NOT_SHOWN
    warning(
        f'Refused: {called} {code}, {address}, '
        f'user {_id(getattr(account, "userId", None))}, org {_id(_org(account, "id"))}, connection {connection}'
    )


def _code_of(error: BaseException) -> Optional[str]:
    """The word a refusal is logged by, or None for an error that is none of the server's refusals."""
    if isinstance(error, SessionChanged) or getattr(error, 'from_engine', False):
        return None
    code = getattr(error, 'code', None)
    if isinstance(code, str) and code in CODES:
        return code
    # A refused permission or plan; a PermissionError with an errno is the disk's
    return 'permission' if isinstance(error, PermissionError) and error.errno is None else None


def _called(request: Dict[str, Any]) -> Optional[str]:
    """Which call that starts work the request is, or None for any other."""
    command = request.get('command')
    if command == 'execute':
        return 'execute'
    if command == 'rrext_submit':
        return 'submit'
    arguments = request.get('arguments')
    if command == 'rrext_process' and isinstance(arguments, dict):
        subcommand = arguments.get('subcommand')
        if subcommand in ('open', 'process', 'tool') and carries_config(subcommand, arguments.get('pipeId')):
            return subcommand
    return None


def _address(server: Any, request: Dict[str, Any], account: Any, error: BaseException) -> str:
    """
    What was called, as far as it is known to be a pipeline's name and not something pasted in its place.

    Raises:
        Exception: What was sent cannot be read as an address, or is a run that is gone or not the caller's.
    """
    # Step 1: what the command reads: a frame names its pipe by the token alone, and the server ignores the rest
    command, arguments = request.get('command'), request['arguments']
    if command == 'rrext_process':
        arguments = {'token': arguments.get('token')}

    # Step 2: an app names no address, and a pipeline sent along has the ids in it; a token replaces its project id
    if arguments.get('app') is not None:
        return _NOT_SHOWN
    pipeline = arguments.get('pipeline')
    if isinstance(pipeline, dict):
        token = arguments.get('token')
        project_id = pipeline.get('project_id') if token is None else token
        ids = project_id, arguments.get('source') or pipeline.get('source')
        return 'pipeline ' + _shown('(none)' if part is None else part for part in ids)

    # Step 3: the server found the pipeline and says which one it refused
    own = _org(account, 'developerId')
    found = getattr(error, 'address', None)
    if isinstance(found, str) and found and getattr(error, 'code', None) not in _NAME_NOT_FOUND:
        return _shown(found.split('.'), own)

    # Step 4: a run named by its id: the address of the caller's own run
    text = arguments.get('name') if command == 'rrext_submit' else arguments.get('token')
    if is_control_id(text):
        control = server._verify_control(server._task_control[text], account, None)
        return _shown(control.address.split('.'), own)

    # Step 5: a name: of the caller's own developer id, or of a pipeline registered here. The root is left out
    target = parse_target(text).with_source(arguments.get('source'))
    developer_id, pipe_id, source = target.address
    if developer_id != own and not server._task_control.sources_of(developer_id, pipe_id):
        return _NOT_SHOWN
    version = target.version if target.version is not None and target.version <= _VERSION_MAX else None
    return _shown(target.dotted.split('.'), own) + (f':{version}' if version is not None else '')


def _shown(parts: Iterable[Any], own: Any = None) -> str:
    """An address as the line writes it: each part that has the form of a name, or is the caller's developer id."""
    shown = (part if part in ('(none)', own) or _is_name(part) else '(not shown)' for part in parts)
    return '.'.join(shown)[:_ADDRESS_MAX]


def _is_name(value: Any) -> bool:
    """Whether a value has the form of an id, and not that of a key."""
    if not isinstance(value, str) or not SEGMENT_PATTERN.fullmatch(value):
        return False
    if _UUID.fullmatch(value):
        return True
    # A key written in groups: three or more of one length, 15 characters or more in all, a digit among them
    groups = re.split('[-_]', value)
    in_groups = len(groups) > 2 and len({len(group) for group in groups}) == 1 and len(''.join(groups)) >= 15
    return not _KEY_LIKE.search(value) and not (in_groups and any(letter.isdigit() for letter in value))


def _org(account: Any, field: str) -> Any:
    """A field of the caller's organization, which an older model shape holds as an object."""
    org = getattr(account, 'organization', None)
    return org.get(field) if isinstance(org, dict) else getattr(org, field, None)


def _id(value: Any) -> str:
    """A user's or an org's id in one word, whatever the account service put in it."""
    return re.sub(r'[^A-Za-z0-9_.@:-]', '_', str(value or 'none'))[:100]
