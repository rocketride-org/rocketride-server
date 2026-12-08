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
The server side of a node's credential fetch (``credential.get``).

A node asks for its connection once, when its IGlobal is built. The engine sends the request on its data
channel, naming the binding by its ``correlationId``, the node by its component id and the credential type the
node declares. The reply is ``{type, fields}``: every field the connection holds, secrets included, as stored.
A connection changed later reaches the node when its IGlobal is next built.

Nothing in the request is trusted for identity:

1. The binding is looked up in the server's own record of the engine that carried the request, so an id another
   engine holds, or one that has ended, names none. A request naming no binding is engine-level work (a
   self-driven source's IGlobals, a C++ node's endpoint), answered only on a private engine that holds exactly
   one control, as that control's own: an endpoint-level client runs on the control's own connection for every
   caller of that control.
2. The node must be in the control's pipeline, and its declaration (``when`` included) must name the type.
3. The row is the one chosen for the binding's caller: for the control's own caller (and work with no caller)
   the row the control's start chose; for any other caller the control admits, the choice ladder walked again
   for them (their own choice, their home team's, the org's), so a person is never handed another person's row.
   That caller's row is held to the checks the start made of the control's own: it allows every name and target
   the node needs, and lists a target for a per-call node.

On the hosted server a database login type is served ``sslmode`` ``verify-full`` whatever the row says. Each
served fetch is logged by its ids and type, never a value. Every refusal is fixed text that quotes no value. The
reply travels on the data channel only.
"""

import asyncio
from typing import TYPE_CHECKING, Any, Dict, Mapping, Optional, Tuple

from rocketlib import debug

from .task_channel import ChannelRefused, ChannelReply, register_channel_command

if TYPE_CHECKING:
    from ai.account.models import AccountInfo

    from .task_control import TaskControl
    from .task_engine import TaskEngine

#: The command's name on the data channel
COMMAND = 'credential.get'

#: The refusal for a caller with no usable connection for the node: the same whether or not the control's own
#: caller has one, so it says nothing about another person's rows
_NO_CONNECTION = ('unavailable', 'the node has no connection of this type in this run')


def _refused(code: str, sentence: str) -> ChannelRefused:
    """A refusal the node reads as ``credential.get: <code>: <sentence>``: fixed text, never a value."""
    return ChannelRefused(f'{COMMAND}: {code}: {sentence}')


def _control_of(task: 'TaskEngine', arguments: Mapping[str, Any]) -> Tuple['TaskControl', Optional['AccountInfo']]:
    """
    The control a fetch is answered for, and the binding's caller, from this engine's own binding record.

    Args:
        task: The engine the request came from.
        arguments: The request.

    Returns:
        ``(control, caller)``: the caller is None for a binding opened with no caller and for engine-level work.

    Raises:
        ChannelRefused: ``no_binding`` for a binding this engine does not hold, or engine-level work on an engine
            that is shared or holds more than one control.
    """
    correlation_id = arguments.get('correlationId')
    if correlation_id:
        control = task.binding_control(correlation_id)
        if control is None:
            raise _refused('no_binding', 'this request names no binding the server knows')
        return control, task.binding_caller(correlation_id)
    control = task.binding_control(None)
    if control is None:
        raise _refused('no_binding', 'this engine-level request belongs to no control the server can name')
    return control, None


def _declaration(control: 'TaskControl', node_id: str, type_name: str) -> Tuple[Any, Mapping[str, Any]]:
    """
    The node's credential declaration and stored config, from the control's own pipeline.

    Raises:
        ChannelRefused: ``not_declared`` for a node not in the pipeline, or whose declaration (its ``when``
            included) does not name the type.
    """
    from .task_credentials import node_credential

    components = control.index_map.order((control.pipeline or {}).get('components', []) or [])
    for component, stored in zip(components, control.config):
        if str(component.get('id') or '') != node_id:
            continue
        decl = node_credential(str(component.get('provider') or ''), stored)
        if decl is None or decl.type != type_name:
            break
        return decl, stored
    raise _refused('not_declared', 'the node does not declare this credential type')


def _speaks_for_control(control: 'TaskControl', caller: Optional['AccountInfo']) -> bool:
    """
    Whether a fetch gets the row the control's start chose: no caller, or the control's own caller in its own org.

    The same person acting in another org is another caller: their ladder is walked, which refuses another org
    before anything is read.
    """
    if caller is None:
        return True
    user_id = str(getattr(caller, 'userId', '') or '')
    organization = getattr(caller, 'organization', None) or {}
    org_id = str(organization.get('id') or '') if isinstance(organization, dict) else ''
    return bool(user_id) and user_id == str(control.caller_id or '') and org_id == str(control.orgId or '')


async def _callers_account(
    control: 'TaskControl', caller: 'AccountInfo', node_id: str, decl: Any, stored: Mapping[str, Any], scopes: Any
) -> Any:
    """
    The row a start for this caller would choose for the node: their own choice, their home team's, the org's.

    Each level chooses only among its own rows, so the control caller's personal row, and a team's the caller is
    not a home member of, are never reached; a caller of another org is refused before anything is read. The row
    chosen is held to the checks the run's start made of the control's own row
    (:func:`~.task_credentials.resolve_credentials`): it lists a target for a per-call node, and it allows every
    name and target the node needs.

    Args:
        control: The control the fetch is answered for.
        caller: The binding's caller, who is not the control's own.
        node_id: The node's id.
        decl: The node's credential declaration.
        stored: The node's config as the pipeline stores it.
        scopes: The node's scopes, as the run's start resolved them (``NodeCredential.scopes``): read from the
            ``.pipe`` alone, so the same for every caller.

    Returns:
        The row (``keyring.AccountRef``).

    Raises:
        ChannelRefused: ``unavailable`` when no level of theirs chose a usable row, it is not the one the node's
            config names, or it does not allow what the node needs.
    """
    from ai.account.models import home_team
    from ai.egress.credential_types import credential_types

    from .task_credentials import (
        CredentialMissing,
        ladder_account,
        lists_no_target,
        match_problem,
        needs_beyond,
        pipeline_key,
    )

    organization = getattr(caller, 'organization', None) or {}
    org_id = str(organization.get('id') or '') if isinstance(organization, dict) else ''
    if not org_id or org_id != str(control.orgId or ''):
        raise _refused(*_NO_CONNECTION)
    try:
        account = await ladder_account(
            org_id=org_id,
            user_id=str(getattr(caller, 'userId', '') or '') or None,
            team_id=home_team(caller) or None,
            key=pipeline_key(control),
            node_id=node_id,
            decl=decl,
        )
    except CredentialMissing:
        raise _refused(*_NO_CONNECTION) from None
    if match_problem(node_id, decl, account, stored) is not None:
        raise _refused(*_NO_CONNECTION)
    # The start's checks of the control's own row, made of this caller's: a per-call node's row lists a target,
    # and the row allows every name and target the node needs. A row that fails either is refused with the same
    # text as no row at all, so the refusal says nothing about what the caller's row holds
    ctype = credential_types().get(decl.type)
    if ctype is None or lists_no_target(ctype, account.scopes, scopes) or needs_beyond(ctype, account.scopes, scopes):
        raise _refused(*_NO_CONNECTION)
    return account


def _read_row(row_id: str, type_name: str, *, hosted: bool = False) -> Optional[Dict[str, Any]]:
    """
    A keyring row's fields and its secret fields, as stored: blocking, run off the loop.

    A type with a ``scopes`` field is served the list the row allows there. A form with a read-only login
    (``readUser``) serves only the logins of the tiers the connection is granted (read only: the read-only user,
    never the write one). A row saved before its type had a ``url`` field holds its URL in the row's origin
    instead: it is served as ``url``. On the hosted server a login type's ``sslmode`` is served as
    ``verify-full`` whatever the row says, as the hosted server's own database logins were made.

    Args:
        row_id: The keyring row.
        type_name: The credential type the node declares.
        hosted: True on the hosted server (``task_engine._is_saas_engine``).

    Returns:
        The fields by short name; None when the row is gone, inactive, of another type, or its secret is not in
        the form every keyring keeps.
    """
    from ai.egress.credential_types import credential_types
    from ai.egress.credentials_file import CredentialsError
    from ai.egress.keyring import keyring_backend, secret_fields

    backend = keyring_backend()
    try:
        row = backend.get(row_id) if backend is not None else None
        sealed = backend.secret(row_id) if row is not None else None
    except (KeyError, CredentialsError):
        # A row gone or made inactive between the reads, or a key file the keyring cannot read: no connection
        return None
    # A backend answers None for a row that is gone or no longer active; a row that still says it is not active
    # is refused here too
    if row is None or row.provider != type_name or getattr(row, 'status', 'active') != 'active':
        return None
    # Two reads, the row and then its secret: the keyring has no call returning both, so a change committed
    # between them can pair the row with the secret it was changed to (the next IGlobal build reads both again)
    secrets = secret_fields(sealed)
    if secrets is None:
        return None
    fields = {**row.fields, **secrets}
    ctype = credential_types().get(type_name)
    # A form with a read-only login (readUser) has two tiers: the user and password log in to write, the read
    # ones to read, and a connection is handed only those of the tiers it is granted
    if ctype is not None and 'readUser' in ctype.fields:
        for tier, names in (('write', ('user', 'password')), ('read', ('readUser', 'readPassword'))):
            if tier not in row.scopes:
                for name in names:
                    fields.pop(name, None)
    # A database login on the hosted server is made over TLS that checks the server's certificate and name, whatever
    # mode the connection names (PostgreSQL and the MySQL family read the same field): the node logs in with the
    # mode it is served
    if hosted and ctype is not None and ctype.protocol and 'sslmode' in ctype.fields:
        fields['sslmode'] = 'verify-full'
    if ctype is not None and 'url' in ctype.fields and not fields.get('url') and row.origin:
        fields['url'] = row.origin
    # What the connection allows (its buckets, collections, users, databases), as the row stores it
    if ctype is not None and 'scopes' in ctype.fields:
        fields['scopes'] = list(row.scopes)
    return fields


async def _credential_get(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    """
    Answer one node's credential fetch: ``correlationId``, ``node`` and ``type`` in, ``{type, fields}`` out.

    Raises:
        ChannelRefused: Every refusal, as fixed text; anything unexpected is ``internal``.
    """
    try:
        return await _answer(task, arguments)
    except ChannelRefused:
        raise
    except Exception as e:
        # Only the type is logged, never the text, which could quote a value
        debug(f'Task {getattr(task, "id", "?")}: {COMMAND} failed: {type(e).__name__}')
        raise _refused('internal', 'the credential could not be read') from None


async def _answer(task: 'TaskEngine', arguments: Mapping[str, Any]) -> ChannelReply:
    """The steps of :func:`_credential_get`."""
    node_id, type_name = arguments.get('node'), arguments.get('type')
    if not isinstance(node_id, str) or not node_id or not isinstance(type_name, str) or not type_name:
        raise _refused('not_declared', 'the request names no node or no credential type')

    # Step 1: the binding's control and caller, from this engine's own record
    control, caller = _control_of(task, arguments)

    # Step 2: the node's declaration, from the control's own pipeline
    decl, stored = _declaration(control, node_id, type_name)

    # Step 3: the row: the control's start-time choice for its own caller, the ladder walked again for any other
    entry = (control.credentials or {}).get(node_id)
    if entry is None or entry.account.provider != type_name:
        raise _refused(*_NO_CONNECTION)
    own = _speaks_for_control(control, caller)
    account = entry.account if own else await _callers_account(control, caller, node_id, decl, stored, entry.scopes)

    # Step 4: the row's fields as stored, read now; the hosted server's TLS rule for a login applied
    from .task_engine import _is_saas_engine

    fields = await asyncio.to_thread(_read_row, account.row_id, type_name, hosted=_is_saas_engine())
    if fields is None:
        raise _refused('unavailable', 'the connection is gone, inactive or of another type now')

    # Step 5: a record of what was served to whom, at the level the failure line uses: ids and the type only,
    # never a field's value nor the row's scopes
    who = 'control' if own else str(getattr(caller, 'userId', '') or '?')
    debug(
        f'Task {getattr(task, "id", "?")}: {COMMAND} served: control {getattr(control, "control_id", "?")}, '
        f'node {node_id}, caller {who}, row {account.row_id}, type {type_name}'
    )
    return ChannelReply(body={'type': type_name, 'fields': fields})


register_channel_command(COMMAND, _credential_get)
