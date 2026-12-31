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
The server side of a node's ``self.state`` and ``self.files`` (plan 5.7).

The engine subprocess asks over its data channel (``state.*`` and ``fs_*``
channel commands) carrying ONLY the binding (the server-minted
``correlationId`` its frozen caller carries), the scope word its door is
bound to (``scope``, absent for the unscoped door) and the node's own key or
path. Identity is decided HERE: the engine the request came from is the
connection's, never the request's; ``TaskEngine.binding_control`` and
``TaskEngine.binding_caller`` name the control and the caller of the binding
from the server's own records, and ``ai.doors.scope.resolve_door_scope_live`` turns
them and the word into the scope (a user, a team or an org, always in the
caller's own org). A node that lies about its caller can mislabel its own
logs and nothing else. A request with no ``correlationId`` is engine-level
work, served only on an engine that drives itself (a listener, a scan;
``TaskEngine.self_driven``) and refused on every other, as the doors
listener refuses it. Every word but the unscoped door and
``@me`` (``@team``, ``@org``, ``@<team name>``, ``=team/<tid>``) is then
decided by the account, live, as the database, vector and graph doors decide
it (``ai.doors.authorize``), and audited there; the unscoped door and
``@me``, the caller's own, ask the account nothing.

- ``state.get`` / ``state.put`` / ``state.delete`` / ``state.incr``: JSON values
  in the server's ``StateStore``, under ``state_key(org, scope, key)``: the
  node's key AS GIVEN, with no pipeline address and no node id, so every
  node of every pipeline resolving to one scope shares one pool (nodes keep
  apart by naming ``<provider>.<key>``). Every value expires: a ``ttl`` the
  node does not name follows the control's idle policy, and no value
  outlives ``CONST_STATE_MAX_TTL_SECONDS`` without being written again. A
  scope holds at most ``CONST_STATE_MAX_KEYS_PER_SCOPE`` live keys; a write
  that would add one more is refused, naming the prefixes that hold the most.
- ``state.lock`` / ``state.unlock``: a lease per physical key that never
  blocks here (the node's client retries), so a waiting node never holds a
  channel slot the holder needs.
- ``fs_open`` / ``fs_read`` / ``fs_write`` / ``fs_close`` and the whole-path
  operations, with the same arguments ``rrext_store`` takes from a client,
  plus ``fs_discard``, a write handle closed uncommitted (the node's write
  failed partway, so the file keeps its old content),
  inside the ``.node-storage`` folder of the resolved scope's file space, or
  its ``.tmp`` folder for a request that names ``folder: ".tmp"``, and
  nowhere else. ``.tmp`` is the folder a client's own ``.tmp/...`` path
  names (``file_store.node_tmp_root``), so a node reads what its caller
  uploaded and writes what the caller reads back. A team's or the org's
  ``.tmp`` is the folder the caller's ``@<team>/.tmp`` or ``@org/.tmp``
  names, so a request with a caller reaches it only as that caller's file
  API does (``file_store.resolve_scope``: ``task.store`` in the team,
  ``org.admin`` in the org); a run with no caller keeps its rung's reach.
  A caller holding a key limited to endpoints (its owner's ``.tmp``, no file
  API) names in ``.tmp`` only what its own request created there and has not
  deleted or renamed away, writes there only where no file is yet (a name it
  cannot take, because a file is there, a write of it is open or the store
  failed, answers one sentence; an error of its own value is told as it
  is, its handle limit in the door's own words), and holds nothing once the binding ends
  (``_same_request_only``). A store's error reaches a node naming the node's
  own path, never the server's, on the filesystem, S3 and Azure stores
  alike, whether the store wrapped the backend's failure or let a transport
  error through raw: a backend's failure is told by its short reason
  (``_store_refusal``), never by the backend's text, which the server's log
  keeps (``_for_log``). Text the file store composes from an earlier
  failure (a directory rename's partial-failure list, a write handle's
  earlier failure) is the one exception and goes as it is.
  A path may begin with a
  scope word (``@team/x``) on the
  unscoped door; every other root, ``..`` and every escape is refused here
  and again by the file store. Handles belong to (engine, control, binding):
  no other call can use one, and each closes when its binding ends (DA-6).
  A handle's reads and writes ride its open's decision, so its binding's
  life bounds how long a revoked membership can still be read or written
  through it.
- ``fs_create_json``: a JSON document created only when no file is at the
  path, by the backend's atomic create-if-absent (``{created}``), so racing
  first uses of one file settle on one value.
"""

import asyncio
import functools
import json
import logging
import re
import secrets
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

from ai.account.audience import parse_owner
from ai.account.file_store import NODE_FOLDERS, NODE_STORAGE, TMP, normalize_path, resolve_scope
from ai.account.models import RequestContext
from ai.account.roots import KIND_ORG, KIND_USER
from ai.account.state_store import StateError, encode_value, state_key, state_scope, state_store
from ai.account.store import (
    HandleLimitError,
    PathInUseError,
    StorageError,
    StorageNotFoundError,
    Store,
    VersionMismatchError,
    run_to_end,
)
from ai.constants import (
    CONST_CHANNEL_CHUNK,
    CONST_STATE_MAX_KEYS_PER_SCOPE,
    CONST_STATE_MAX_LEASE_SECONDS,
    CONST_STATE_MAX_TTL_SECONDS,
)

from .scope import (
    WORD_ME,
    WORD_NAMED,
    WORD_NONE,
    WORD_ORG,
    WORD_TEAM_ID,
    DoorScope,
    ScopeRefused,
    resolve_door_scope_live,
    scope_word,
    split_scope_word,
)
from ai.modules.task.task_channel import ChannelRefused, ChannelReply, register_channel_command

from .backend import door_commands

if TYPE_CHECKING:
    from ai.account.file_store import FileStore
    from ai.account.models import AccountInfo

    from ai.modules.task.task_control import TaskControl
    from ai.modules.task.task_engine import TaskEngine

_log = logging.getLogger(__name__)

# ==== Constants ==================================================================

#: Seconds a lock lease lasts when the node names none.
CONST_DEFAULT_LEASE_SECONDS = 30.0

#: The errors a store raises that a node may read: its own path or value was refused.
_NODE_ERRORS = (StorageError, StateError, PermissionError, FileNotFoundError, ValueError)

#: The refusal of engine-level work (no ``correlationId``) on an engine that does not drive itself (R7 review A2,
#: as the doors service refuses it).
NO_BINDING_REFUSAL = (
    '{command}: this request names no binding (its correlationId is empty); only an engine that drives itself '
    '(a listener or a scan) does engine-level work, and every other request reaches self.state and self.files '
    'through its own binding'
)

#: FileStore's refusal of a handle another connection opened (account/file_store.py _get_handle)
_FOREIGN_HANDLE = 'Handle belongs to another connection'

#: The commands that only release a handle: they read nothing live, so a handle can always be let go (_files)
_RELEASES = ('fs_close', 'fs_discard')

# The handle owners (conn ids) each engine launch opened through self.files,
# so its handles close with it (release_engine). A binding's owner leaves it
# once that binding's handles are closed and no fs_open of it is in flight
# (_forget_conn), so the set holds live bindings, not every binding the
# engine ever served
_engine_conns: Dict[int, Set[str]] = {}

# fs_open calls in flight, by handle owner (conn id): an owner with one running
# stays in _engine_conns, because its handle may be registered after its
# binding's end closed the others (the open then closes it itself, Step 3)
_opening: Dict[str, int] = {}

# The handle owner of each binding, by engine and correlationId: a file handle belongs to the BINDING that opened
# it, and closes when that binding ends (release_binding, from TaskEngine.end_binding) (Doors Audit DA-6)
_binding_conns: Dict[int, Dict[str, str]] = {}

# The .tmp files each binding of a key limited to endpoints created there, by engine and correlationId, as (scope
# owner, path inside .tmp): the only .tmp paths that binding may name (_same_request_only). A path joins only once
# the store call that created it succeeded (_own), and leaves once the binding deleted it or renamed it away
# (_disown); all dropped when the binding ends (release_binding) and with its engine (release_engine)
_request_media: Dict[int, Dict[str, Set[Tuple[str, str]]]] = {}

# The new names such a binding holds open for writing, by engine, correlationId and write handle, as (scope owner,
# path inside .tmp): each was claimed at its open by an exclusive create (_claim) and joins _request_media only when
# its write is committed (fs_close); a discard, a failed commit, or the binding's end with the write still open,
# removes the claim (one whose removal failed stays here for the binding's end to try again). A server killed
# mid-write leaves the claim's 4-byte placeholder: this record is in memory only
_claimed: Dict[int, Dict[str, Dict[str, Tuple[str, str]]]] = {}

#: The commands that create the file their ``path`` names: such a binding may create a file at a name where none is,
#: and only by the store's exclusive create (``fs_open`` only in mode ``w``)
_CREATES = frozenset({'fs_open', 'fs_put_json', 'fs_create_json'})

#: The refusal of any other .tmp path to a key limited to endpoints: one sentence whether the file is there or not
SAME_REQUEST_REFUSAL = (
    '{command}: a key limited to endpoints can name in .tmp only the media sent or made in the same request: '
    'send the file with the question'
)


def _binding_conn(task: 'TaskEngine', control: 'TaskControl', correlation_id: str) -> str:
    """
    The FileStore connection id a binding's file handles belong to: its engine, its control AND its binding.

    One control serves every caller of a public (or spec, or @me) rung on one
    engine, of any org; a handle keyed by engine and control alone was
    readable and writable from another caller's binding after the first one's
    call (Doors Audit DA-6, proven). With the binding in the id, FileStore's own
    check (a handle answers only the connection that opened it) refuses any
    other binding's request, whatever scope that request resolves to.

    Args:
        task: The engine.
        control: The binding's control.
        correlation_id: The binding ('' for engine-level work, which is the control's own).

    Returns:
        The connection id.
    """
    conn_id = f'engine:{task.engine_id}:{control.key}:{correlation_id}'
    _engine_conns.setdefault(task.engine_id, set()).add(conn_id)
    _binding_conns.setdefault(task.engine_id, {})[correlation_id] = conn_id
    return conn_id


def _cloud_errors() -> Tuple[type, ...]:
    """
    The base error types of the cloud stores' SDKs that are installed: botocore's (S3) and azure-core's (Azure).

    ``ClientError`` (S3 answered with an error code) and ``BotoCoreError``
    (botocore's own failures: a connection, a timeout, an endpoint) share no
    base but ``Exception``; ``AzureError`` is every azure-core error
    (``HttpResponseError`` with the service's code, and the transport's
    ``ServiceRequestError`` / ``ServiceResponseError``). Each SDK is optional,
    so each is imported here, when an error is read, as the stores import
    them; one that is not installed (or a name that is not its exception
    class) adds nothing.

    Returns:
        The types, possibly none.
    """
    found: List[type] = []
    try:
        from botocore.exceptions import BotoCoreError, ClientError

        found += [BotoCoreError, ClientError]
    except ImportError:
        pass
    try:
        from azure.core.exceptions import AzureError

        found.append(AzureError)
    except ImportError:
        pass
    return tuple(kind for kind in found if isinstance(kind, type) and issubclass(kind, BaseException))


def _store_errors() -> Tuple[type, ...]:
    """
    What a store call may raise that the door answers (every fs handler) or survives (its own cleanup).

    The store's errors (``_NODE_ERRORS``), and the transport errors a cloud
    store re-raises as they are once its retries run out (the built-in
    ``ConnectionError`` and ``TimeoutError``, and the SDKs' own,
    ``_cloud_errors``): S3 lets botocore's through raw. Each is answered
    through ``_store_refusal`` (the node's path and the failure's type) and
    logged through ``_for_log``, never left to the channel's catch-all.
    """
    return _NODE_ERRORS + (ConnectionError, TimeoutError) + _cloud_errors()


def _backend_failure(error: BaseException) -> Optional[str]:
    """
    The reason a store backend failed, when the store error was raised from its failure: a short word, never its text.

    Each backend wraps its own failure (``raise StorageError(...) from e``),
    and both texts name the server's side: the wrapper names the file's key
    in the store; an ``OSError`` names the path on the server's disk; S3's
    ``ClientError`` names the bucket (an ``AccessDenied`` message carries its
    ARN); an Azure error the account's host. The reason is the operating
    system's (``OSError.strerror``), or the service's error code (S3's
    ``Error.Code``, Azure's ``error_code``), or else the failure's type. The
    errors are known by their types (``_cloud_errors``), never by their text.
    An ``OSError`` raised as it is counts when it names a path or is a
    transport error (``ConnectionError``, ``TimeoutError``: a cloud store
    lets those through raw), and so does an SDK error raised as it is; any
    other error raised as it is, with no backend failure behind it, is the
    file store's own words.

    Args:
        error: What the store raised.

    Returns:
        The reason, or None for an error the file store phrased itself.
    """
    cloud = _cloud_errors()
    failure: Optional[BaseException] = error
    if isinstance(error, OSError) and error.filename is None and not isinstance(error, (ConnectionError, TimeoutError)):
        failure = error.__cause__
    while failure is not None:
        if isinstance(failure, OSError) and not isinstance(failure, cloud):
            return failure.strerror or type(failure).__name__
        if cloud and isinstance(failure, cloud):
            response = getattr(failure, 'response', None)
            code = (response.get('Error') or {}).get('Code') if isinstance(response, dict) else None
            code = code or getattr(failure, 'error_code', None)
            # azure-storage-blob gives a code it knows as an enum member; its value is the service's own word
            code = getattr(code, 'value', code)
            return code if isinstance(code, str) and code else type(failure).__name__
        failure = failure.__cause__
    return None


#: A URL's query in a store error's text: an Azure store set up with a SAS carries its signature there
_URL_QUERY = re.compile(r"""(https?://[^\s?'"<>]+)\?[^\s'"<>)]*""")


def _for_log(error: BaseException) -> str:
    """
    A store error's text for the server's log: whole, but for the query of any URL in it.

    A transport failure's text names the request's URL, and on an Azure store
    configured with a shared access signature that URL carries the signature
    in its query: a credential, which a log must not hold.

    Args:
        error: What the store raised.

    Returns:
        Its text, each URL's query replaced by ``?...``.
    """
    return _URL_QUERY.sub(r'\1?...', str(error))


def _store_refusal(command: str, error: Exception, *paths: Any) -> ChannelRefused:
    """
    A store error in words a node may read: they name the node's own path, never the server's.

    The file store phrases its own refusals with the path the node named (a
    write lock, a version, a value, a destination already there), and those go
    to the node as they are. Two kinds are the backend's own words and name
    the server's side instead: a missing file (``StorageNotFoundError``, the
    file's key in the store) and a failure of the backend (the server's file
    system, S3 or Azure: ``_backend_failure``, whose text names the disk
    path, the bucket or the host). Those are answered with the node's path
    and, for a failure, its short reason (the system's ``strerror``, or the
    service's error code); the store's own text goes to the server's log, as
    one warning. Another binding's handle is named as such.

    Args:
        command: The command, named first.
        error: What the store raised.
        paths: The paths the request named, as the node sent them (none for a handle command).

    Returns:
        The refusal to raise.
    """
    named = [str(path) for path in paths]
    if str(error) == _FOREIGN_HANDLE:
        return ChannelRefused(
            f'{command}: this handle was not opened by this call; a file handle answers only the call that opened it'
        )
    if isinstance(error, StorageNotFoundError):
        return ChannelRefused(f'{command}: File not found: {named[0]}' if named else f'{command}: File not found')
    if isinstance(error, HandleLimitError):
        # The store's text names the door's connection id (engine, control, binding): the log has it
        _log.warning('files door: %s refused: %s', command, _for_log(error))
        return ChannelRefused(f'{command}: too many files are open in this call; close one before opening another')
    reason = _backend_failure(error)
    if reason is not None:
        where = ' to '.join(named) if named else "this handle's file"
        _log.warning('files door: %s %s failed: %s', command, where, _for_log(error))
        return ChannelRefused(f'{command}: {where}: {reason}')
    return ChannelRefused(f'{command}: {error}')


# ==== The binding and its scope ==================================================


def _binding(
    task: 'TaskEngine', arguments: Dict[str, Any], command: str
) -> Tuple['TaskControl', Optional['AccountInfo']]:
    """
    The control that owns the request's binding, and the binding's caller.

    Both are read from the server's record with no await between them, so
    they describe one binding; a caller awaits only after this returns.

    Args:
        task: The engine the request came from (the connection's).
        arguments: The request; only ``correlationId`` is read for identity.
        command: The command, named in a refusal.

    Returns:
        ``(control, caller)``; the caller is None for engine-level work (a
        listener, a scan), which resolves through its control's rung.

    Raises:
        ChannelRefused: Engine-level work (no ``correlationId``) on an engine
            that does not drive itself, or a binding with no owner the server
            can name.
    """
    # Step 1: engine-level work (no correlationId) is a self-driven engine's only (a listener, a scan): on any
    # other engine '' would reach the engine's one holder with no caller, through its rung
    correlation_id = arguments.get('correlationId')
    if not correlation_id and not bool(getattr(task, 'self_driven', False)):
        raise ChannelRefused(NO_BINDING_REFUSAL.format(command=command))

    # Step 2: the control, from the server's record of the binding
    control = task.binding_control(correlation_id)
    if control is None:
        raise ChannelRefused(
            f'{command}: this binding belongs to no control the server can name; '
            'self.state and self.files work inside a call through a control'
        )

    # Step 3: its caller, from the same record
    return control, task.binding_caller(correlation_id)


async def _resolve(control: 'TaskControl', caller: Optional['AccountInfo'], word: Any, command: str) -> DoorScope:
    """
    The scope a request reaches (``ai.doors.scope.resolve_door_scope_live``), its refusal worded for the node.

    A person's own run with no caller that names ``=team/<tid>`` reads the
    person's teams from the account here, live, as the database, vector and
    graph doors do, so every door gives one answer.

    Args:
        control: The control that owns the binding.
        caller: The binding's caller, or None.
        word: The scope word (None or ``''`` for the unscoped door).
        command: The command, named in a refusal.

    Returns:
        The resolved scope.

    Raises:
        ChannelRefused: The word, or a scope this binding does not have.
    """
    try:
        return await resolve_door_scope_live(control, caller, word)
    except ScopeRefused as e:
        raise ChannelRefused(f'{command}: {e}') from None


async def _authorize(
    task: 'TaskEngine',
    arguments: Dict[str, Any],
    control: 'TaskControl',
    caller: Optional['AccountInfo'],
    scope: DoorScope,
    word: Any,
    command: str,
) -> None:
    """
    The account's live decision on every word but the caller's own, as the database, vector and graph doors take it.

    The resolver judged the word against the teams and org the caller's
    session lists, which is not the live truth for every credential (a
    delegated OAuth token lists every team of its org, and a session outlives
    a membership), so ``@team``, ``@org``, ``@<team name>`` and
    ``=team/<tid>`` are decided again by the account
    (``ai.doors.authorize.authorize_door``), as the database door
    decides every word. Every denial is audited there, and a named team's
    allow once per binding and target a minute. The unscoped door and
    ``@me`` (the caller's own) ask the account nothing. Every state request
    is its own open (there is no handle open step), so each is decided.

    Args:
        task: The engine the request came from.
        arguments: The request; ``correlationId`` is read.
        control: The control that owns the binding.
        caller: The binding's caller, or None.
        scope: The scope the word resolved to.
        word: The scope word.
        command: The command; ``state.*`` is the ``state`` door, ``fs_*`` the ``files`` door.

    Raises:
        ChannelRefused: The account refused the scope, or the caller's
            credential limits could not be read.
    """
    from ai.doors.authorize import LIMITS_UNREADABLE, DoorTargetRefused, authorize_door

    # Step 1: every word but the caller's own; the word was already accepted by the resolver
    kind, _ = scope_word(word)
    if kind in (WORD_NONE, WORD_ME):
        return

    # Step 2: the account's decision on the target (the server's account, read at the call, as door_scope reads it)
    from ai.account import account as layer

    door, surface = ('state', 'self.state') if command.startswith('state.') else ('files', 'self.files')
    try:
        await authorize_door(layer, task, arguments.get('correlationId'), control, caller, scope, word, door)
    except DoorTargetRefused as refused:
        # Step 3: the refusal in words, the account's code alone; an account that does not know this door yet
        # (a SaaS half older than the state and files doors) answers invalid_door
        if refused.code == 'invalid_door':
            if kind in (WORD_NAMED, WORD_TEAM_ID):
                raise ChannelRefused(
                    f'{command}: {word}: naming another team on {surface} is not available on this server yet; '
                    'use your own scope'
                ) from None
            raise ChannelRefused(
                f'{command}: {word}: {word} on {surface} is not available on this server yet; use your own scope'
            ) from None
        if refused.code == LIMITS_UNREADABLE:
            raise ChannelRefused(f"{command}: {word}: the caller's credential limits could not be read") from None
        noun = 'org' if kind == WORD_ORG else 'team'
        raise ChannelRefused(
            f'{command}: {word}: this binding may not reach that {noun} on {surface} ({refused.code})'
        ) from None


def _tmp_as_file_api(caller: 'AccountInfo', scope: DoorScope, word: str, command: str) -> None:
    """
    Refuse a team's or the org's ``.tmp`` to a caller whose own file API refuses it.

    A team's and the org's ``.tmp`` are the folders the caller's own
    ``@<team>/.tmp/...`` and ``@org/.tmp/...`` name (``file_store.node_tmp_root``),
    so a node working for the caller reaches them only as the file API lets
    the caller: the decision is that API's own (``file_store.resolve_scope``,
    asked for the scope's ``=team/<tid>/.tmp`` or ``=org/<oid>/.tmp`` in the
    caller's session), which allows a team's to a member holding ``task.store``
    there and the org's to an ``org.admin``. The account's door rule
    (``_authorize``) never sees the folder, so it cannot tell ``.tmp`` from
    ``.node-storage``. The caller's own ``.tmp`` is theirs and asks nothing,
    as their file API's own tree asks nothing.

    Args:
        caller: The binding's caller.
        scope: The scope the request resolved to.
        word: A scope word the request named, for the refusal.
        command: The command, named in a refusal.

    Raises:
        ChannelRefused: The caller's file API refuses that folder.
    """
    owner = parse_owner(scope.owner)
    if owner.kind == KIND_USER:
        return
    try:
        resolve_scope(
            RequestContext(account_info=caller), str(caller.userId or ''), normalize_path(f'{scope.owner}/{TMP}')
        )
    except PermissionError:
        needs = 'org.admin in the org' if owner.kind == KIND_ORG else 'task.store in the team'
        raise ChannelRefused(
            f"{command}: {word}: the {owner.kind}'s {TMP} is reached only as this caller's file API reaches it "
            f'(with {needs})'
        ) from None


def _same_request_only(
    engine_id: int,
    binding: str,
    arguments: Dict[str, Any],
    command: str,
    scope: DoorScope,
    rests: List[str],
) -> Optional[Tuple[str, str]]:
    """
    Hold a key limited to endpoints to the ``.tmp`` files its own request created, and say what it may create.

    Such a key is its owner's (its caller is the owner, with ``endpoints``), so
    its ``.tmp`` is the owner's, and it may not use the file API. Its request
    may create files in ``.tmp`` at names where none is (its inline media,
    stored by ``question_media``, and what its media nodes and Return nodes
    make, all through this door, each at a fresh name) and then name them, by
    path, until the binding ends. Every other path (the owner's files,
    another request's, another key's) is refused before any store is opened,
    in one sentence whether the file is there or not, and so is a listing, a
    folder (no shipped writer makes one) and a rename onto a name not its own
    (the store's rename has no exclusive form). A path is the request's own
    only once the store created it (``_own``), and no longer once the request
    deleted it or renamed it away (``_disown``): a file someone writes at that
    name later is not the request's. A create at a name the request cannot
    take (a file there, a write of it open, a failure of the store) answers
    the same sentence; an error of the request's own value is told as it is,
    its handle limit in the door's own words (``_create_refusal``).
    Nothing is stored elsewhere: a file stays in the owner's ``.tmp``, and a
    link it was given still fetches.

    Args:
        engine_id: The engine the request came from.
        binding: The request's binding (``correlationId``).
        arguments: The request; ``mode`` is read for ``fs_open``.
        command: The command.
        scope: The scope the request resolved to.
        rests: Each path inside ``.tmp``, in the order the command takes them.

    Returns:
        The path a creating command names when it is not yet the request's own: the handler creates it only
        where no file is, by the store's exclusive create, and makes it the request's own once that succeeded.
        None when every path is already the request's own.

    Raises:
        ChannelRefused: A listing, a folder, or a path this request did not create and may not create.
    """
    # Step 1: a listing and a folder name what the request did not create
    if command in ('fs_list_dir', 'fs_mkdir'):
        raise ChannelRefused(SAME_REQUEST_REFUSAL.format(command=command))

    # Step 2: every path the request's own, but the one a creating command names
    record = _request_media.get(engine_id, {}).get(binding, set())
    keys = [(scope.owner, rest) for rest in rests]
    creates = command in _CREATES and (command != 'fs_open' or arguments.get('mode', 'r') == 'w')
    new = [key for key in keys if key not in record]
    if not new:
        return None
    if not creates:
        raise ChannelRefused(SAME_REQUEST_REFUSAL.format(command=command))
    return new[0]


def _own(task: 'TaskEngine', binding: str, key: Tuple[str, str]) -> None:
    """
    Make a path the request's own, after the store call that created it succeeded.

    Added only while the binding is live: one that ended while the store worked was already forgotten by its end
    (``release_binding``), and nothing may be added after that.

    Args:
        task: The engine the request came from.
        binding: The request's binding (``correlationId``).
        key: ``(scope owner, path inside .tmp)``.
    """
    if task.binding_control(binding) is not None:
        _request_media.setdefault(task.engine_id, {}).setdefault(binding, set()).add(key)


def _disown(task: 'TaskEngine', binding: str, keys: List[Tuple[str, str]]) -> None:
    """
    Make paths no longer the request's own: it deleted the file there, or renamed it away.

    The record is kept by name, so a file someone writes at that name later would otherwise be the request's to
    read. A request without a record (any caller but a key limited to endpoints) names no keys.

    Args:
        task: The engine the request came from.
        binding: The request's binding (``correlationId``).
        keys: ``(scope owner, path inside .tmp)`` of each such path.
    """
    record = _request_media.get(task.engine_id, {}).get(binding)
    if record is not None:
        record.difference_update(keys)


def _create_refusal(command: str, error: Exception, path: Any) -> ChannelRefused:
    """
    The answer to a create of a key limited to endpoints, at a name new to its request, that did not create.

    A file already there (``VersionMismatchError``), a write of that name open
    now (``PathInUseError``) and a failure of the backend (a name inside an
    existing file is one on the filesystem store: a folder cannot be made
    where a file is) each tell something of what the owner holds, so each
    answers the one sentence a read of a name not its own answers. Any other
    failure of the backend answers it too (a full disk, S3's or Azure's
    refusal or transport failure, ``_backend_failure``): the door cannot tell
    it from a file in the way, so the server's log has it, as one warning
    with the store's own words. Any other error (the value, the handle limit)
    depends on the request alone and is answered as it is.

    Args:
        command: The creating command.
        error: What the store raised.
        path: The path as the node sent it.

    Returns:
        The refusal to raise.
    """
    if isinstance(error, (VersionMismatchError, PathInUseError)):
        return ChannelRefused(SAME_REQUEST_REFUSAL.format(command=command))
    if _backend_failure(error) is not None:
        _log.warning(
            'files door: %s %s failed (a keyed create, answered as refused): %s', command, path, _for_log(error)
        )
        return ChannelRefused(SAME_REQUEST_REFUSAL.format(command=command))
    return _store_refusal(command, error, path)


async def _create_new(store: 'FileStore', path: str, create: Callable[[], Awaitable[Any]]) -> Any:
    """
    Run a keyed request's exclusive create at a new name to its end, even when the request is cancelled meanwhile.

    A cancel (the channel's deadline) does not stop a create already sent:
    the filesystem store's runs on in a worker thread and may land after the
    caller gave up, leaving a file at the name that is no one's to read or to
    remove. So the create runs in a task of its own; a cancel waits for its
    end, removes what it made, and then goes on.

    Args:
        store: The store of the request's scope.
        path: The path inside ``.tmp``.
        create: Starts the create (``put_json`` with ``if_version=None``, or ``create_json``).

    Returns:
        What the create answered.

    Raises:
        asyncio.CancelledError: The request was cancelled; whatever the create made is gone.
        StorageError: The create's own failure or refusal (``_create_refusal`` words it).
    """
    creating = asyncio.ensure_future(create())
    try:
        return await asyncio.shield(creating)
    except asyncio.CancelledError:
        await run_to_end(_remove_created(creating, store, path))
        raise


async def _remove_created(creating: 'asyncio.Future[Any]', store: 'FileStore', path: str) -> None:
    """
    Once a cancelled request's create has ended, remove the file it made (``_create_new``).

    Args:
        creating: The create, running on.
        store: The store it writes in.
        path: The path inside ``.tmp``.
    """
    try:
        created = await creating
    except _store_errors():
        # Refused (a file was there) or failed: nothing of this request's is at the name (an Azure create that
        # failed in transit may have been stored: the door cannot know, and leaves it)
        _log.debug('files door: a cancelled create of %s ended without a file of this request', path)
        return
    # create_json answers False when a file was already there; every other create answers what it wrote
    if created is not False:
        await _remove_claim(store, path, 'a cancelled create')


async def _claim(store: 'FileStore', path: str) -> None:
    """
    Claim a new name for a write handle of a key limited to endpoints, only where no file is, atomically.

    The handle API (``open_write``) has no exclusive form: its commit replaces
    whatever is at the path. So the name is first created by the store's
    exclusive create (``put_json`` with ``if_version=None``, the backend's
    create-if-absent), which the write's commit then replaces: a 4-byte
    ``null`` placeholder until then. A cancel of the open meanwhile removes
    it (``_create_new``).

    Args:
        store: The store of the request's scope.
        path: The path inside ``.tmp``.

    Raises:
        StorageError: The store did not create it (a file is there, a write of it is open, or the store failed);
            ``_create_refusal`` words it.
    """
    await _create_new(store, path, functools.partial(store.put_json, path, None, if_version=None))


async def _remove_claim(store: 'FileStore', path: str, when: str) -> bool:
    """
    Remove what is at a claimed name whose write was not committed: the placeholder, or what a failed commit left.

    Never raises for the store: a removal that fails (a store error, or a
    cloud store's transport error it re-raises as it is, ``_store_errors``)
    is logged and answered False, so one failure never stops the removal of
    another claim, or the rest of a binding's end. A file already gone counts
    as removed. The removal runs to its end even when its caller is cancelled
    meanwhile.

    Args:
        store: The store of the claim's scope.
        path: The path inside ``.tmp``.
        when: What removes it, for the log.

    Returns:
        True when nothing is left at the name.
    """
    try:
        await run_to_end(store.delete(path))
    except StorageNotFoundError:
        return True
    except _store_errors() as error:
        _log.warning('files door: %s left the claimed name %s in .tmp in place: %s', when, path, _for_log(error))
        return False
    return True


async def _unclaim(conn_id: str, claim: Tuple[str, str], when: str) -> bool:
    """
    Remove a claimed name whose write was not committed (discarded, failed, or left open at the binding's end).

    Args:
        conn_id: The binding's handle owner.
        claim: ``(scope owner, path inside .tmp)``.
        when: What removes it, for the log.

    Returns:
        True when nothing is left at the name; a failure is logged (``_remove_claim``).
    """
    owner, path = claim
    try:
        store = Store.node_tmp_file_store(owner, conn_id)
    except ValueError as error:
        _log.warning('files door: %s left a claimed name in .tmp in place (%s)', when, type(error).__name__)
        return False
    return await _remove_claim(store, path, when)


async def _drop_claim(task: 'TaskEngine', binding: str, handle: str, when: str) -> None:
    """
    Remove the name a write handle claimed, now that its write will never be committed (discarded, or failed).

    The claim leaves the binding's record only once its name is removed: one
    whose removal failed stays, and the binding's end tries it again
    (``release_binding``).

    Args:
        task: The engine the request came from.
        binding: The request's binding (``correlationId``).
        handle: The write handle.
        when: What removes it, for the log.
    """
    claims = _claimed.get(task.engine_id, {}).get(binding, {})
    claim = claims.get(handle)
    conn_id = _binding_conns.get(task.engine_id, {}).get(binding)
    if claim is None or conn_id is None:
        return
    if await _unclaim(conn_id, claim, when):
        claims.pop(handle, None)


def _ttl(control: 'TaskControl', arguments: Dict[str, Any], command: str) -> float:
    """
    The expiry of a write; every value has one.

    Args:
        control: The control that owns the binding.
        arguments: The request; ``ttl`` is read.
        command: The command, named in a refusal.

    Returns:
        The node's ``ttl`` when it names one. Otherwise the control's idle
        policy, capped at ``CONST_STATE_MAX_TTL_SECONDS``, and that maximum
        for a control with no idle limit.

    Raises:
        ChannelRefused: The node's ``ttl`` is not a number of seconds in
            ``(0, CONST_STATE_MAX_TTL_SECONDS]``.
    """
    ttl = arguments.get('ttl')
    if ttl is None:
        policy = control.ttl
        if not policy or policy <= 0:
            return float(CONST_STATE_MAX_TTL_SECONDS)
        return min(float(policy), float(CONST_STATE_MAX_TTL_SECONDS))
    if isinstance(ttl, bool) or not isinstance(ttl, (int, float)) or not 0 < ttl <= CONST_STATE_MAX_TTL_SECONDS:
        raise ChannelRefused(f'{command}: ttl is a number of seconds in (0, {CONST_STATE_MAX_TTL_SECONDS}]')
    return float(ttl)


async def _key(task: 'TaskEngine', arguments: Dict[str, Any], command: str) -> Tuple['TaskControl', str, str]:
    """
    The control, the scope and the physical key of the node's key.

    The scope is resolved from the binding and the door's scope word; the
    node's key joins it as given, so no pipeline address and no node id
    take part: one key names one value for every node of the scope.

    Args:
        task: The engine the request came from.
        arguments: The request; ``correlationId``, ``scope`` and ``key`` are read.
        command: The command, named in a refusal.

    Returns:
        ``(control, scope, key)``: the owning control (its idle policy sets
        a write's default ttl), the scope's prefix and the physical key.

    Raises:
        ChannelRefused: No owner, a scope the binding does not have, a
            binding that ended while its scope was decided, or a key that is
            missing, not a string, empty or too long.
    """
    # Step 1: the binding (control and caller read together, before any await), the scope its door names, and
    # the account's live decision on it unless it is the caller's own (unscoped, @me)
    control, caller = _binding(task, arguments, command)
    word = arguments.get('scope')
    scope = await _resolve(control, caller, word, command)
    await _authorize(task, arguments, control, caller, scope, word, command)

    # Step 2: a binding that ended while the scope or the account was awaited reaches no state after its end
    # (TaskEngine.end_binding): its owner is read again with no await before the store is touched, as _files does
    now_owner = task.binding_control(str(arguments.get('correlationId') or ''))
    if now_owner is None or now_owner.key != control.key:
        raise ChannelRefused(_ended_refusal(command))

    # Step 3: the scope's pool and the node's key in it
    try:
        return (
            control,
            state_scope(scope.org_id, scope.owner),
            state_key(scope.org_id, scope.owner, arguments.get('key')),
        )
    except StateError as e:
        raise ChannelRefused(f'{command}: {e}') from None


# ==== state.* ====================================================================


async def _state_get(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """Return the value under the node's key: ``{found, value}``."""
    # Step 1: the physical key of the scope the binding resolves to
    _, _, key = await _key(task, arguments, 'state.get')

    # Step 2: the stored text, decoded; absence is an answer, not an error
    text = await state_store().get(key)
    if text is None:
        return ChannelReply(body={'found': False})
    return ChannelReply(body={'found': True, 'value': json.loads(text)})


def _token(arguments: Dict[str, Any], command: str) -> Optional[str]:
    """The lock token a write under ``state.lock`` names (it is fenced by it), or None."""
    token = arguments.get('token')
    if token is not None and (not isinstance(token, str) or not token):
        raise ChannelRefused(f'{command}: token is the string state.lock returned')
    return token


async def _state_put(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """Store a JSON value under the node's key, within its scope's limit."""
    # Step 1: the scope, the key and the write's expiry
    control, scope, key = await _key(task, arguments, 'state.put')
    ttl = _ttl(control, arguments, 'state.put')

    # Step 2: the write, counted against the scope's one pool
    try:
        await state_store().put(
            scope,
            key,
            encode_value(arguments.get('value')),
            ttl,
            CONST_STATE_MAX_KEYS_PER_SCOPE,
            _token(arguments, 'state.put'),
        )
    except StateError as e:
        raise ChannelRefused(f'state.put: {e}') from None
    return ChannelReply(body={})


async def _state_delete(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """Remove the node's key: ``{deleted}``."""
    # Step 1: the scope and the key
    _, scope, key = await _key(task, arguments, 'state.delete')

    # Step 2: the delete, fenced by the token a lock block names
    try:
        deleted = await state_store().delete(scope, key, _token(arguments, 'state.delete'))
    except StateError as e:
        raise ChannelRefused(f'state.delete: {e}') from None
    return ChannelReply(body={'deleted': deleted})


async def _state_incr(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """Add to the integer under the node's key: ``{value}``."""
    # Step 1: the scope, the key, the expiry and the amount
    control, scope, key = await _key(task, arguments, 'state.incr')
    ttl = _ttl(control, arguments, 'state.incr')
    amount = arguments.get('amount', 1)
    if isinstance(amount, bool) or not isinstance(amount, int):
        raise ChannelRefused('state.incr: amount is an integer')

    # Step 2: the increment, counted against the scope's one pool like a put
    try:
        value = await state_store().incr(
            scope, key, amount, ttl, CONST_STATE_MAX_KEYS_PER_SCOPE, _token(arguments, 'state.incr')
        )
    except StateError as e:
        # The store's own message names state.incr only for a non-integer value
        text = str(e)
        raise ChannelRefused(text if text.startswith('state.incr') else f'state.incr: {text}') from None
    return ChannelReply(body={'value': value})


async def _state_lock(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """Try to take the lease on the node's key, never waiting: ``{acquired, token}``."""
    # Step 1: the physical key (a lease is per key of one scope) and the lease asked for
    _, _, key = await _key(task, arguments, 'state.lock')
    lease = arguments.get('lease', CONST_DEFAULT_LEASE_SECONDS)
    if isinstance(lease, bool) or not isinstance(lease, (int, float)) or lease <= 0:
        raise ChannelRefused('state.lock: lease is a positive number of seconds')

    # Step 2: one try under a fresh token, the lease capped
    token = secrets.token_hex(16)
    try:
        acquired = await state_store().try_lock(key, token, min(float(lease), CONST_STATE_MAX_LEASE_SECONDS))
    except StateError as e:
        raise ChannelRefused(f'state.lock: {e}') from None
    return ChannelReply(body={'acquired': acquired, 'token': token if acquired else None})


async def _state_unlock(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """Release the lease the token holds: ``{released}``."""
    # Step 1: the physical key, resolved as the lock's was
    _, _, key = await _key(task, arguments, 'state.unlock')

    # Step 2: released only by the token that holds it
    released = await state_store().unlock(key, str(arguments.get('token') or ''))
    return ChannelReply(body={'released': released})


# ==== fs_* =======================================================================


def _folder(arguments: Dict[str, Any], command: str) -> str:
    """
    The node folder a request names: ``.node-storage`` when it names none, or ``.tmp``.

    Args:
        arguments: The request; ``folder`` is read.
        command: The command, named in a refusal.

    Returns:
        ``.node-storage`` or ``.tmp``.

    Raises:
        ChannelRefused: Any other value: a node reaches these two folders of its scope and nothing else.
    """
    folder = arguments.get('folder')
    if folder is None:
        return NODE_STORAGE
    if not isinstance(folder, str) or folder not in NODE_FOLDERS:
        raise ChannelRefused(f'{command}: folder is {NODE_STORAGE} or {TMP}, got {folder!r}')
    return folder


def _node_store(scope: DoorScope, conn_id: str, folder: str) -> 'FileStore':
    """
    The engine-context FileStore over one node folder of a resolved scope.

    Args:
        scope: The scope the request resolved to.
        conn_id: The handle owner (engine, control, binding).
        folder: ``.node-storage`` or ``.tmp`` (``_folder``).

    Returns:
        A FileStore rooted at ``node_storage_root(owner, org_id)`` or ``node_tmp_root(owner)``.

    Raises:
        ValueError: The owner is not a kind-qualified identity with a path-safe id.
    """
    if folder == NODE_STORAGE:
        return Store.node_file_store(scope.owner, conn_id, scope.org_id)
    return Store.node_tmp_file_store(scope.owner, conn_id)


def _path(
    arguments: Dict[str, Any], name: str, command: str, required: bool, folder: str = NODE_STORAGE
) -> Tuple[str, str]:
    """
    A path argument, normalized, split into the scope word it begins with and the rest.

    Args:
        arguments: The request.
        name: The argument (``path``, ``old_path``, ``new_path``).
        command: The command, named in a refusal.
        required: True when the operation needs a file or folder below the
            folder's root (every one but a listing and a stat).
        folder: The node folder the path is inside (``_folder``), for a refusal's words.

    Returns:
        ``(word, rest)``: the scope word (``''`` for none) and the path inside
        the folder.

    Raises:
        ChannelRefused: Not a string, a ``..`` or an invalid character, or no
            path inside the folder where one is required.
    """
    # Step 1: a string; an absent optional path is the folder itself
    value = arguments.get(name)
    if value is None and not required:
        value = ''
    if not isinstance(value, str):
        raise ChannelRefused(f'{command}: "{name}" is a path string')

    # Step 2: THE normalization, so no spelling can decide differently here
    # and in the file store ('..' and invalid characters are refused)
    try:
        normalized = normalize_path(value)
    except ValueError as e:
        raise ChannelRefused(f'{command}: {value!r} is not a path inside {folder}: {e}') from None

    # Step 3: the scope word it begins with, and a path below the folder where one is needed
    word, rest = split_scope_word(normalized)
    if required and not rest:
        raise ChannelRefused(f'{command}: "{name}" names a file or folder inside {folder}')
    return word, rest


async def _files(
    task: 'TaskEngine',
    arguments: Dict[str, Any],
    command: str,
    *paths: Tuple[str, bool],
    new: Optional[List[Tuple[str, str]]] = None,
    named: Optional[List[Tuple[str, str]]] = None,
) -> Tuple['FileStore', List[str]]:
    """
    The file store of the request's scope, and its paths inside that scope's ``.node-storage`` or ``.tmp``.

    The scope is the door's word (``scope``) or the word a path begins with,
    never both: one request names its scope once. Every path of one request
    resolves to one scope (a rename stays inside one folder). The folder is
    ``.node-storage`` unless the request names ``folder: ".tmp"``; every path
    of one request is inside that one folder.

    Args:
        task: The engine the request came from.
        arguments: The request.
        command: The command, named in a refusal.
        paths: ``(argument name, required)`` of each path the command takes.
        new: For a command that creates a file, a list given empty: for a key limited to endpoints it receives the
            ``(scope owner, path)`` the command may create only where no file is (``_same_request_only``); a
            command that passes none is refused such a path.
        named: For a command that can take a file from its name (``fs_delete``, ``fs_rename``), a list given empty:
            for a key limited to endpoints it receives each path's ``(scope owner, path)``, in order, for the
            handler to drop from the request's record once the file is gone from there (``_disown``).

    Returns:
        ``(store, rests)``: an engine-context FileStore rooted at the scope's
        ``.node-storage`` or ``.tmp``, its handles owned by (engine, control,
        binding), and each path with its scope word removed, in order.

    Raises:
        ChannelRefused: No owner, a folder, path or word the door refuses, two
            scopes in one request, a scope this binding does not have, or a
            team's or the org's ``.tmp`` the caller's own file API refuses.
    """
    # Step 1: the binding, and the scope word the door is bound to: None and '' are the unscoped door, and any
    # other value that is not a word is refused here in the words the state commands answer it with, before a
    # path's own word could stand in for it. Control and caller are read together, before any await. The folder
    # is read with no await too, and a folder that is neither node folder is refused before anything is resolved
    control, caller = _binding(task, arguments, command)
    folder = _folder(arguments, command)
    bound = arguments.get('scope')
    if bound is None:
        bound = ''
    elif not isinstance(bound, str):
        await _resolve(control, caller, bound, command)

    # Step 2: each path's own word; a word on a path of a bound door is a second scope
    words, rests = [], []
    for name, required in paths:
        word, rest = _path(arguments, name, command, required, folder)
        if word and bound:
            raise ChannelRefused(
                f'{command}: this door is bound to {bound} and "{name}" names {word}; name a scope once'
            )
        words.append(word or bound)
        rests.append(rest)

    # Step 3: one scope for the request (a handle-only command has the door's word alone); each word once, and
    # the account's live decision on each word but the caller's own (unscoped, @me). A command that only releases
    # a handle (fs_close, fs_discard) reads nothing live: its handle was resolved and decided at its fs_open,
    # FileStore finds it by its id and its binding's connection (never under the store's folder), and a membership
    # that changed or an account that cannot be read must not keep the handle and its path's write lock open until
    # the binding ends. Its word is still checked as a word, and its store is built over the binding's own scope
    targets = words or [bound]
    if command in _RELEASES:
        try:
            scope_word(bound)
        except ScopeRefused as e:
            raise ChannelRefused(f'{command}: {e}') from None
        targets = ['']
    resolved = {word: await _resolve(control, caller, word, command) for word in dict.fromkeys(targets)}
    scopes = set(resolved.values())
    if len(scopes) != 1:
        raise ChannelRefused(f'{command}: both paths stay inside one scope')
    scope = scopes.pop()
    # The account's decision on every open (a command naming a path); a handle-only command (fs_read, fs_write,
    # fs_close) works on a handle its fs_open was decided for, which belongs to its binding and closes when that
    # binding ends: asked again, each chunk of a stream would cost two account calls
    if paths:
        for word in resolved:
            await _authorize(task, arguments, control, caller, scope, word, command)
        # A team's or the org's .tmp, for a request with a caller: only as that caller's file API reaches it. A run
        # with no caller has no file API session to judge by and keeps its rung's reach
        if folder == TMP and caller is not None:
            _tmp_as_file_api(caller, scope, next(iter(resolved)), command)

    # Step 4: a binding that ended while the scope or the account was awaited: release_binding ran before this
    # request registered its connection, so nothing would close what it opens until the engine ends. Its owner is
    # read again with no await before the registration below, and the request is refused, nothing opened
    # (_fs_open's Step 3 is the same check for an end during the backend's own open)
    correlation_id = str(arguments.get('correlationId') or '')
    now_owner = task.binding_control(correlation_id)
    if now_owner is None or now_owner.key != control.key:
        raise ChannelRefused(_ended_refusal(command))

    # A key limited to endpoints names in .tmp only what its own request created there; a new name it may create
    # is handed to the handler (`new`), which creates it exclusively and makes it the request's own after
    if paths and folder == TMP and caller is not None and caller.endpoints is not None:
        claim = _same_request_only(task.engine_id, correlation_id, arguments, command, scope, rests)
        if claim is not None:
            if new is None:
                raise ChannelRefused(SAME_REQUEST_REFUSAL.format(command=command))
            new.append(claim)
        if named is not None:
            named.extend((scope.owner, rest) for rest in rests)

    # Step 5: the store over that scope's folder. Handles belong to (engine,
    # control, binding): FileStore authorizes a handle by its connection id, so
    # a handle opened in one binding is never usable from another, of the same
    # control or not (DA-6), and closes with its binding (release_binding),
    # whichever folder it was opened in
    conn_id = _binding_conn(task, control, correlation_id)
    try:
        store = _node_store(scope, conn_id, folder)
    except ValueError as e:
        raise ChannelRefused(f'{command}: {e}') from None
    return store, rests


async def _fs_open(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """Open a file for reading (``{handle, size}``) or writing (``{handle}``)."""
    # Step 1: the scope's store and the path inside its folder, and the handle owner of this binding
    new: List[Tuple[str, str]] = []
    store, (path,) = await _files(task, arguments, 'fs_open', ('path', True), new=new)
    binding = str(arguments.get('correlationId') or '')
    conn_id = _binding_conns.get(task.engine_id, {}).get(binding)

    # Counted in flight with no await since _files registered the owner, so release_binding never forgets an owner
    # whose handle this open may still register
    if conn_id is not None:
        _opening[conn_id] = _opening.get(conn_id, 0) + 1
    closed = False
    try:
        # Step 2: a write handle, or a read handle with the file's size. A new name of a key limited to endpoints
        # is claimed first, where no file is, by the store's exclusive create: the handle API has no exclusive form.
        # A claim whose handle is not opened goes again; a name it cannot take answers the one sentence
        try:
            if arguments.get('mode', 'r') == 'w':
                if new:
                    await _claim(store, path)
                try:
                    body: Dict[str, Any] = {'handle': await store.open_write(path)}
                except BaseException:
                    if new:
                        await _remove_claim(store, path, 'an open that failed')
                    raise
            else:
                body = await store.open_read(path)
        except _store_errors() as e:
            if new:
                raise _create_refusal('fs_open', e, arguments.get('path')) from None
            raise _store_refusal('fs_open', e, arguments.get('path')) from None

        # Step 3: a binding that ended while the backend opened the file (release_binding ran before the handle
        # existed, so it could not close it): the handle closes now, as at the binding's end (a write handle is
        # discarded, so the file keeps its old content, and a claimed name goes), and the node is told
        # A claimed name goes even when the request is cancelled while the handles close (close_all_handles
        # finishes its teardown, then raises the cancel): no record holds it any more
        if conn_id is None or _binding_conns.get(task.engine_id, {}).get(binding) != conn_id:
            try:
                if conn_id is not None:
                    await Store.instance().close_all_handles(conn_id, discard=True)
                    closed = True
            finally:
                if new:
                    await _remove_claim(store, path, 'an open whose call ended')
            raise ChannelRefused(_ended_refusal('fs_open'))
        # The claimed name is the request's once its write is committed (fs_close)
        if new:
            _claimed.setdefault(task.engine_id, {}).setdefault(binding, {})[body['handle']] = new[0]
        return ChannelReply(body=body)
    finally:
        if conn_id is not None:
            left = _opening.get(conn_id, 1) - 1
            if left > 0:
                _opening[conn_id] = left
            else:
                _opening.pop(conn_id, None)
                # The last open of an ended binding, whether it closed what it opened or the backend refused the
                # open: its owner is nothing to the engine now (release_binding left it for this open to forget)
                if closed or _binding_conns.get(task.engine_id, {}).get(binding) != conn_id:
                    _forget_conn(task.engine_id, conn_id)


def _ended_refusal(command: str) -> str:
    """
    The words a file request is refused with when its binding ended while it was decided or opened.

    Args:
        command: The command.

    Returns:
        The refusal, naming the command.
    """
    if command == 'fs_open':
        return 'fs_open: the call this open belongs to has ended, and its file is not kept open'
    return f'{command}: the call this request belongs to has ended'


async def _fs_read(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """Read at most one channel chunk from a read handle; the bytes ride the reply's data."""
    # Step 1: the store the handle is looked up in (its path was fixed at open)
    store, _ = await _files(task, arguments, 'fs_read')

    # Step 2: the window asked for, bounded by one channel chunk
    offset, length = arguments.get('offset', 0), arguments.get('length', CONST_CHANNEL_CHUNK)
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        offset = 0
    if isinstance(length, bool) or not isinstance(length, int) or length <= 0:
        length = CONST_CHANNEL_CHUNK

    # Step 3: the bytes
    try:
        chunk = await store.read_chunk(str(arguments.get('handle') or ''), offset, min(length, CONST_CHANNEL_CHUNK))
    except _store_errors() as e:
        raise _store_refusal('fs_read', e) from None
    return ChannelReply(body={'size': len(chunk)}, data=chunk)


async def _fs_write(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """Append the request's data to a write handle: ``{bytesWritten}``."""
    # Step 1: the store the handle is looked up in
    store, _ = await _files(task, arguments, 'fs_write')

    # Step 2: the append
    try:
        written = await store.write_chunk(str(arguments.get('handle') or ''), bytes(data or b''))
    except _store_errors() as e:
        raise _store_refusal('fs_write', e) from None
    return ChannelReply(body={'bytesWritten': written})


async def _fs_close(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """Close a handle; a write handle commits."""
    # Step 1: the store the handle is looked up in
    store, _ = await _files(task, arguments, 'fs_close')
    handle = str(arguments.get('handle') or '')

    # Step 2: commit a write handle, release a read handle
    binding = str(arguments.get('correlationId') or '')
    write = arguments.get('mode', 'r') == 'w'
    try:
        if write:
            await store.close_write(handle)
        else:
            await store.close_read(handle)
    except _store_errors() as e:
        # A claimed name whose commit failed is not the request's: the write never happened as asked, and what is
        # at the name (the placeholder, or what the failed commit left) goes, now or at the binding's end
        if write:
            await _drop_claim(task, binding, handle, 'a commit that failed')
        raise _store_refusal('fs_close', e) from None

    # Step 3: a name a key limited to endpoints claimed is its request's own now that its write is committed
    if write:
        claim = _claimed.get(task.engine_id, {}).get(binding, {}).pop(handle, None)
        if claim is not None:
            _own(task, binding, claim)
    return ChannelReply(body={})


async def _fs_discard(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """
    Close a write handle without committing it: the file keeps its old content.

    What a node's write sends when its source fails partway (``FilesDoor.write``):
    the bytes written so far never reach the file. Only the binding that
    opened the handle may discard it, as only it may close it (DA-6); a read
    handle is refused (``Wrong handle mode``) and stays open.
    """
    # Step 1: the store the handle is looked up in
    store, _ = await _files(task, arguments, 'fs_discard')
    handle = str(arguments.get('handle') or '')

    # Step 2: drop the write, release the handle and its write lock
    binding = str(arguments.get('correlationId') or '')
    try:
        await store.discard_write(handle)
    except _store_errors() as e:
        # Uncommitted either way: a name it claimed goes as below
        await _drop_claim(task, binding, handle, 'a discard that failed')
        raise _store_refusal('fs_discard', e) from None

    # Step 3: a name a key limited to endpoints claimed for this write goes with it: no file was there before. The
    # discard is done whatever the removal answers: one the store refuses now is tried again at the binding's end
    await _drop_claim(task, binding, handle, 'a discard')
    return ChannelReply(body={})


async def _fs_delete(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """Delete a file."""
    # Step 1: the scope's store and the path
    named: List[Tuple[str, str]] = []
    store, (path,) = await _files(task, arguments, 'fs_delete', ('path', True), named=named)
    binding = str(arguments.get('correlationId') or '')

    # Step 2: the delete. A key limited to endpoints names the path no more once no file of its is there (deleted
    # now, or already gone): what anyone writes at that name later is not its own
    try:
        await store.delete(path)
    except _store_errors() as e:
        if isinstance(e, StorageNotFoundError):
            _disown(task, binding, named)
        raise _store_refusal('fs_delete', e, arguments.get('path')) from None
    _disown(task, binding, named)
    return ChannelReply(body={})


async def _fs_list_dir(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """List a folder (the scope's ``.node-storage`` or ``.tmp`` itself for an empty path): ``{entries, count}``."""
    # Step 1: the scope's store and the folder ('' is the node folder itself)
    store, (path,) = await _files(task, arguments, 'fs_list_dir', ('path', False))

    # Step 2: the listing; a folder nothing was written to yet lists empty
    try:
        return ChannelReply(body=await store.list_dir(path))
    except _store_errors() as e:
        raise _store_refusal('fs_list_dir', e, arguments.get('path') or '.') from None


async def _fs_mkdir(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """Create a folder."""
    # Step 1: the scope's store and the path
    store, (path,) = await _files(task, arguments, 'fs_mkdir', ('path', True))

    # Step 2: the folder
    try:
        await store.mkdir(path)
    except _store_errors() as e:
        raise _store_refusal('fs_mkdir', e, arguments.get('path')) from None
    return ChannelReply(body={})


async def _fs_stat(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """Describe a path: ``{exists, type, size, ...}``."""
    # Step 1: the scope's store and the path ('' is the node folder itself)
    store, (path,) = await _files(task, arguments, 'fs_stat', ('path', False))

    # Step 2: what is there
    try:
        return ChannelReply(body=await store.stat(path))
    except _store_errors() as e:
        raise _store_refusal('fs_stat', e, arguments.get('path') or '.') from None


async def _fs_rename(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """Move a file or folder inside one scope's folder; ``overwrite`` replaces an existing target."""
    # Step 1: the scope's store and both paths, which resolve to one scope
    named: List[Tuple[str, str]] = []
    store, (old_path, new_path) = await _files(
        task, arguments, 'fs_rename', ('old_path', True), ('new_path', True), named=named
    )

    # Step 2: the move
    try:
        await store.rename(old_path, new_path, overwrite=arguments.get('overwrite') is True)
    except _store_errors() as e:
        raise _store_refusal('fs_rename', e, arguments.get('old_path'), arguments.get('new_path')) from None

    # Step 3: a key limited to endpoints names the old path no more: its file is at the new one now, and what anyone
    # writes at the old name later is not its own
    if named and named[0] != named[1]:
        _disown(task, str(arguments.get('correlationId') or ''), named[:1])
    return ChannelReply(body={})


async def _fs_geturl(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """
    A link that fetches the file without a session: ``{url}``.

    Unlike the client-facing ``rrext_store`` and MCP ``store_get_url`` doors
    (which refuse ``expires_in`` above ``MAX_URL_EXPIRES_IN``), this node-side
    door deliberately clamps overlong lifetimes through ``FileStore.get_url``
    so a node requesting a longer TTL receives an hour-bounded bearer link
    rather than aborting its pipeline binding.
    """
    # Step 1: the scope's store, the path and the link's life
    store, (path,) = await _files(task, arguments, 'fs_geturl', ('path', True))
    expires_in = arguments.get('expires_in')
    if isinstance(expires_in, bool) or not isinstance(expires_in, int):
        raise ChannelRefused('fs_geturl: expires_in is a whole number of seconds')
    name = arguments.get('download_name')

    # Step 2: the signed link
    try:
        url = await store.get_url(path, expires_in, name if isinstance(name, str) and name else None)
    except _store_errors() as e:
        raise _store_refusal('fs_geturl', e, arguments.get('path')) from None
    return ChannelReply(body={'url': url})


async def _fs_put_json(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """Write a JSON document in one operation: ``{bytesWritten}``."""
    # Step 1: the scope's store, the path and the document
    new: List[Tuple[str, str]] = []
    store, (path,) = await _files(task, arguments, 'fs_put_json', ('path', True), new=new)
    if 'value' not in arguments:
        raise ChannelRefused('fs_put_json: requires a "value"')

    # Step 2: one backend write; a new name of a key limited to endpoints only where no file is (if_version None),
    # refused in the words a read of it is when it cannot be taken (_create_refusal: a value error is told as it
    # is), and its request's own once written
    try:
        if new:
            written = await _create_new(
                store, path, functools.partial(store.put_json, path, arguments['value'], if_version=None)
            )
        else:
            written = await store.put_json(path, arguments['value'])
    except _store_errors() as e:
        if new:
            raise _create_refusal('fs_put_json', e, arguments.get('path')) from None
        raise _store_refusal('fs_put_json', e, arguments.get('path')) from None
    if new:
        _own(task, str(arguments.get('correlationId') or ''), new[0])
    return ChannelReply(body={'bytesWritten': written})


async def _fs_create_json(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """Create a JSON document only when no file is at the path, atomically: ``{created}``."""
    # Step 1: the scope's store and the document, refused as fs_put_json refuses them
    new: List[Tuple[str, str]] = []
    store, (path,) = await _files(task, arguments, 'fs_create_json', ('path', True), new=new)
    if 'value' not in arguments:
        raise ChannelRefused('fs_create_json: requires a "value"')

    # Step 2: the backend's create-if-absent decides: exactly one of racing calls creates the document. For a new
    # name of a key limited to endpoints, a name it cannot take is refused in the words a read of it is
    # (_create_refusal: a value error is told as it is)
    try:
        if new:
            created = await _create_new(store, path, functools.partial(store.create_json, path, arguments['value']))
        else:
            created = await store.create_json(path, arguments['value'])
    except _store_errors() as e:
        if new:
            raise _create_refusal('fs_create_json', e, arguments.get('path')) from None
        raise _store_refusal('fs_create_json', e, arguments.get('path')) from None

    # Step 3: a new name of a key limited to endpoints is its request's own only when this call created it; a file
    # already there is refused in the words a read of it is, so the answer tells nothing of what the owner holds
    if new:
        if not created:
            raise ChannelRefused(SAME_REQUEST_REFUSAL.format(command='fs_create_json'))
        _own(task, str(arguments.get('correlationId') or ''), new[0])
    return ChannelReply(body={'created': created})


async def _fs_get_json(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """Read a JSON document in one operation: ``{value}``."""
    # Step 1: the scope's store and the path
    store, (path,) = await _files(task, arguments, 'fs_get_json', ('path', True))

    # Step 2: the document
    try:
        value = await store.get_json(path)
    except _store_errors() as e:
        raise _store_refusal('fs_get_json', e, arguments.get('path')) from None
    return ChannelReply(body={'value': value})


# ==== The engine's end ===========================================================


async def release_engine(task: 'TaskEngine') -> None:
    """
    Close every file handle a launch's nodes left open through ``self.files``.

    Called once from the engine's teardown: a write handle still open was
    abandoned before its own ``fs_close`` (the node died mid-write), so it is
    discarded, never committed, and the file keeps its old content; its path
    lock goes, so it blocks nobody. A name a key limited to endpoints claimed
    for such a write goes too, each by itself (``_unclaim``).

    Args:
        task: The engine that ended.
    """
    conns = _binding_conns.pop(task.engine_id, None) or {}
    _request_media.pop(task.engine_id, None)
    claimed = _claimed.pop(task.engine_id, None) or {}
    for conn_id in _engine_conns.pop(task.engine_id, set()):
        await Store.instance().close_all_handles(conn_id, discard=True)
    # The names claimed for writes the engine's end discarded go too: no file was there before. Each by itself: one
    # the store refuses is logged and left, and the others still go
    for binding, claims in claimed.items():
        conn_id = conns.get(binding)
        if conn_id is None:
            continue
        for claim in claims.values():
            await _unclaim(conn_id, claim, "the engine's end")


async def release_binding(task: 'TaskEngine', correlation_id: str) -> None:
    """
    Close every file handle one binding's nodes left open through ``self.files`` (Doors Audit DA-6).

    Called when the binding ends (``TaskEngine.end_binding``): a file handle
    lives no longer than the binding that opened it, so no later caller's
    binding on the same control can read or write through it. A write handle
    still open was abandoned before its own ``fs_close`` (the call ended in an
    exception, a cancel or a timeout), so it is discarded, never committed,
    and the file keeps its old content, as at the engine's end. What a key
    limited to endpoints created in ``.tmp`` in this binding is no longer its
    to name (``_same_request_only``), and a name it claimed for a write still
    open (or one a discard or a failed commit could not remove) goes with that
    write (``_claim``); one the store refuses to remove is logged and left,
    and the rest of the end goes on.

    Args:
        task: The engine the binding was on.
        correlation_id: The binding.
    """
    # What the binding wrote in .tmp it names no more: the request ended (_same_request_only)
    engine_media = _request_media.get(task.engine_id)
    if engine_media is not None:
        engine_media.pop(str(correlation_id or ''), None)
        if not engine_media:
            del _request_media[task.engine_id]
    engine_claims = _claimed.get(task.engine_id)
    claims = engine_claims.pop(str(correlation_id or ''), {}) if engine_claims is not None else {}
    if engine_claims is not None and not engine_claims:
        del _claimed[task.engine_id]
    conn_id = _binding_conns.get(task.engine_id, {}).pop(str(correlation_id or ''), None)
    if conn_id is None:
        return
    # An open still waiting on the backend closes its own handle when it finds its binding gone (_fs_open, Step
    # 3), and the last such open forgets the owner; until then the owner stays among the engine's, so
    # release_engine is the backstop for whatever this misses (#3754). With none in flight, the owner's handles
    # are all closed here and it leaves the engine's set
    await Store.instance().close_all_handles(conn_id, discard=True)
    # A name claimed for a write this end discarded goes too: no file was there before. Each by itself: one the store
    # refuses is logged and left, and neither the others nor the owner's forgetting below are skipped
    for claim in claims.values():
        await _unclaim(conn_id, claim, "the binding's end")
    if not _opening.get(conn_id):
        _forget_conn(task.engine_id, conn_id)


def _forget_conn(engine_id: int, conn_id: str) -> None:
    """
    Drop an ended binding's handle owner from its engine's set, once its handles are closed and no open is in flight.

    Args:
        engine_id: The engine.
        conn_id: The binding's handle owner.
    """
    conns = _engine_conns.get(engine_id)
    if conns is None:
        return
    conns.discard(conn_id)
    if not conns:
        del _engine_conns[engine_id]


# ==== Registration ===============================================================

#: The commands whose store operation runs to its end once begun (``run_to_end``:
#: FileStore.write_chunk's append, close_write's commit, discard_write's drop). At
#: the deadline the node is told ``timeout`` at once and the operation finishes on,
#: holding the handle's lock: the node's next request on that handle waits for it
#: (``FileHandle.lock``) and then finds the handle as that operation left it
#: (``_check_still_open``). Every other command is answered once its handler ends.
_OUTLIVES_DEADLINE = frozenset({'fs_write', 'fs_close', 'fs_discard'})

for _name, _handler in (
    ('state.get', _state_get),
    ('state.put', _state_put),
    ('state.delete', _state_delete),
    ('state.incr', _state_incr),
    ('state.lock', _state_lock),
    ('state.unlock', _state_unlock),
    ('fs_open', _fs_open),
    ('fs_read', _fs_read),
    ('fs_write', _fs_write),
    ('fs_close', _fs_close),
    ('fs_discard', _fs_discard),
    ('fs_delete', _fs_delete),
    ('fs_list_dir', _fs_list_dir),
    ('fs_mkdir', _fs_mkdir),
    ('fs_stat', _fs_stat),
    ('fs_rename', _fs_rename),
    ('fs_geturl', _fs_geturl),
    ('fs_put_json', _fs_put_json),
    ('fs_create_json', _fs_create_json),
    ('fs_get_json', _fs_get_json),
):
    register_channel_command(_name, _handler, outlives_deadline=_name in _OUTLIVES_DEADLINE)


# ==== self.database, self.vector, self.graph =====================================


async def _door(command: str, task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """
    Answer one database, vector or graph request of the engine the connection belongs to.

    The reply is the door's body: its success body, or ``{error: {class, kind?, message}}`` for a refusal or a
    failure, which the node's door turns into its exception. Nothing here raises for either, so a refusal
    reaches the node with its class and kind, not as a line of text.

    Args:
        command: The command this handler is registered under (``door.open``, ``db.read`` ...).
        task: The engine the request came from: the connection's, never one the request names.
        arguments: The command's arguments.
        data: Its binary payload.
    """
    # Imported here: the doors service loads its backends' drivers, and the task engine imports this module
    from ai.modules.task.task_engine import _is_saas_engine

    from . import service as doors_service

    body, payload = await doors_service.serve(task, command, arguments, data, hosted=_is_saas_engine())
    return ChannelReply(body=body, data=payload)


for _command in door_commands():
    register_channel_command(_command, functools.partial(_door, _command))
