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

# =============================================================================
# CMD CREDENTIALS — rrext_credentials, the keyring for the caller
#
# One command with subcommands: the per-node credential picker's (usable,
# state, pick, create, test; apps/shared credential-picker/api.ts) and the
# management of a person's credentials (list, update, delete). Each acts for
# the CALLER of the connection: the org, the person and their home team come
# from the session alone, never from the arguments, so nothing crosses an org.
# =============================================================================

"""
CredentialsCommands: ``rrext_credentials``, the keyring for the caller (egress proxy plan §4, E2).

A person picks a keyring credential for each node of a pipeline; the ``.pipe``
names none (credentials add-on spec §4). The picker on the canvas, and any
page that manages credentials, send one command, ``rrext_credentials``, whose
``subcommand`` says what to do, for the caller of the connection:

  - ``usable`` ``{type}``: the active credentials of a type the caller may
    pick (their own, their home team's, the org's);
  - ``state`` ``{projectId, nodeId, type}``: the caller's pick for one node of
    a dev pipeline, and whether it is usable;
  - ``pick`` ``{projectId, nodeId, credentialId}``: keep a pick, only of a
    credential the caller may use;
  - ``create`` ``{type, scope, name, fields?, secretFields, origin?}``: add a
    credential at the caller's own, home team's or org's scope; its secret
    fields are sealed together as one JSON object;
  - ``test`` ``{credentialId}``: run a credential's test, answering
    ``available: False`` while its type has none;
  - ``list`` ``{type?, scope?, status?}``: every credential the caller can
    see (their own, their home team's, the org's), whatever its status, with
    whether they may change it (``canEdit``);
  - ``update`` ``{credentialId, name?, fields?, secretFields?, origin?,
    status?}``: rename it, seal new secret fields, change its destination, or
    set it ``active`` or ``disabled``;
  - ``delete`` ``{credentialId}``: remove it, and every pick of it.

The org, person and home team are the session's (``_account_info``): the
arguments name none, so a request cannot reach another org's keyring, another
person's credentials or a team that is not the caller's home team. Changing
or deleting a credential takes what creating it at its scope takes: nothing
for the person's own, ``team.admin`` on the home team for the team's, an org
admin for the org's (``account.credential_scope_refusal``). A credential the
caller cannot see, or may not change, is refused with one message whatever
the reason, so no answer tells another org's or person's credential from
none. A role is checked against the session that sent the request: one that
signs in again, or out, while the request waits is refused. The picks of a
dev pipeline are kept under ``task_credentials.dev_pipeline_key``, the key
its run reads them under. No secret is logged, and none is returned: an
answer carries a credential's name, owner, origin and non-secret fields
only, and no error quotes a value. ``update`` opens a kept secret only to
read its fields' names, so no field ends both secret and not.
"""

import asyncio
import copy
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, Iterable, List, Mapping, Optional, Set, cast

from ai.account import account
from ai.account.models import home_team
from ai.common.dap import DAPConn, TransportBase
from ai.egress.keyring import AccountRef, KeyringAdmin, KeyringBackend, StoredRow, keyring_backend, secret_fields

from ..address import validate_segment
from ..task_credentials import SHORT_NAME, dev_pipeline_key
from ..types import TaskError

if TYPE_CHECKING:
    from ..task_server import TaskServer

#: Who a credential belongs to, as the picker names it, in the order its layers are listed.
SCOPE_KINDS = ('user', 'team', 'org')

#: Every status a credential may have. ``auth_required`` is the proxy's to set
#: (an OAuth refresh refused), so a person sets only :data:`SETTABLE_STATUSES`.
STATUSES = ('active', 'disabled', 'auth_required')

#: The statuses ``update`` sets.
SETTABLE_STATUSES = ('active', 'disabled')

#: The one refusal for a credential the caller may not use: gone, disabled,
#: another org's, another person's or another team's are not told apart.
NOT_YOURS = 'No credential with that id is yours to use'

#: The one refusal for a credential the caller may not change or delete: gone,
#: another org's, another person's, another team's, or one they see but have
#: not the role to change, are not told apart.
NOT_YOURS_TO_CHANGE = 'No credential with that id is yours to change'

#: The refusal of a credential to add when the connection signed in again, or
#: out, while the role check ran: the check no longer speaks for the caller.
SESSION_CHANGED = 'The session changed while the request ran, so nothing was added'

#: The longest credential id taken from a request.
_MAX_ID = 256

#: What ``update`` may change, as the request names it.
_UPDATABLE = ('name', 'fields', 'secretFields', 'origin', 'status')


# =============================================================================
# THE CALLER
# =============================================================================


@dataclass(frozen=True)
class _Caller:
    """
    The person a request acts for, read from the connection's session.

    Attributes:
        org_id: Their org: the only one whose keyring the request reaches.
        user_id: The person.
        team_id: Their home team ('' when they have none).
        user_name: How the person is shown (their display name, else their id).
        team_name: How the home team is shown (its name, else its id).
        org_name: How the org is shown (its name, else its id).
    """

    org_id: str
    user_id: str
    team_id: str
    user_name: str
    team_name: str
    org_name: str

    def scope_name(self, scope: str) -> str:
        """
        The display name of a credential's owner.

        A usable credential is the caller's own, their home team's or their
        org's, so the session names each owner.

        Args:
            scope: ``user``, ``team`` or ``org``.

        Returns:
            The name, or '' for a scope the picker does not know.
        """
        return {'user': self.user_name, 'team': self.team_name, 'org': self.org_name}.get(scope, '')


# =============================================================================
# ARGUMENTS
# =============================================================================


def _refuse(field: str, message: str) -> TaskError:
    """A ``TASK_INVALID_ARGUMENT`` naming the argument; the message never quotes its value."""
    return TaskError(TaskError.INVALID_ARGUMENT, message, field=field)


def _credential_type(value: Any) -> str:
    """
    A credential type from a request: the rule a node's declared type follows.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT``, not 1 to 64 lowercase letters, digits or "_".
    """
    if not isinstance(value, str) or not SHORT_NAME.fullmatch(value):
        raise _refuse('type', 'type is a credential type: 1 to 64 lowercase letters, digits or "_"')
    return value


def _credential_id(value: Any) -> str:
    """
    A credential id from a request.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT``, not 1 to 256 printable characters.
    """
    if not isinstance(value, str) or not 0 < len(value) <= _MAX_ID or not value.isprintable():
        raise _refuse('credentialId', f'credentialId is 1 to {_MAX_ID} printable characters')
    return value


def _name(value: Any) -> str:
    """
    A credential's name from a request, trimmed; the keyring checks its form.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT``, not text or only blanks.
    """
    if not isinstance(value, str) or not value.strip():
        raise _refuse('name', 'name is required')
    return value.strip()


def _fields(value: Any) -> Dict[str, Any]:
    """
    A credential's non-secret fields from a request.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT``, not an object.
    """
    if not isinstance(value, dict):
        raise _refuse('fields', 'fields is an object of the non-secret fields')
    return value


def _origin(value: Any) -> str:
    """
    A credential's upstream origin from a request: ``''`` is the type's fixed one.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT``, not text.
    """
    if not isinstance(value, str):
        raise _refuse('origin', 'origin is text')
    return value


def _apart(fields: Iterable[str], secrets: Iterable[str], argument: str = 'fields') -> None:
    """
    Refuse a field that is both secret and not: a secret is never also stored in the clear.

    Args:
        fields: The non-secret fields' names (a mapping's keys).
        secrets: The secret fields' names (a mapping's keys).
        argument: The request's argument the refusal names.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` naming the fields, never a value.
    """
    both = sorted(set(fields) & set(secrets))
    if both:
        raise _refuse(argument, f'{", ".join(both)} cannot be both a secret field and a field')


def _timestamp(value: Any) -> Optional[str]:
    """
    A keyring time as the answers carry it: ISO 8601 in UTC to the second.

    Args:
        value: The keyring's: ISO 8601 text (the file keyring's; with an
            offset, a ``Z`` or none, which is UTC, and any fraction of a
            second), a datetime (the database's; naive is UTC), or None.

    Returns:
        The text (``2026-12-01T07:30:00Z``), or None when the keyring does
        not know or answers what is no time: never passed on as it came.
    """
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is not None:
        try:
            value = value.astimezone(timezone.utc)
        except OverflowError:
            # An offset that moves the time out of the calendar
            return None
    return value.strftime('%Y-%m-%dT%H:%M:%SZ')


def _sealed_secret(value: Any) -> str:
    """
    A credential's secret fields as the one form every keyring keeps them in: one JSON object's text.

    Args:
        value: The request's ``secretFields``: each secret field's name to its value.

    Returns:
        The JSON text, which ``keyring.secret_fields`` reads back as ``value``.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT``, not an object of non-empty text
            values, or more than one; the message never says which value or
            what it was.
    """
    sealed = json.dumps(value) if isinstance(value, dict) else ''
    if secret_fields(sealed) is None:
        raise _refuse(
            'secretFields', "secretFields is an object of the credential's secret fields, each non-empty text"
        )

    # The proxy places one key per request, so a credential with several
    # would be kept and then refused at every request: refused here, before
    # any keyring holds it
    if len(value) > 1:
        raise _refuse(
            'secretFields', 'secretFields has one field: multi-field secrets are not supported by the proxy yet'
        )
    return sealed


# =============================================================================
# THE KEYRING, FOR THE CALLER
# =============================================================================


def _backend() -> KeyringBackend:
    """
    The registered keyring.

    Raises:
        RuntimeError: The server has none.
    """
    backend = keyring_backend()
    if backend is None:
        raise RuntimeError('This server has no keyring, so it holds no credentials')
    return backend


def _admin(verb: str, *calls: str) -> KeyringAdmin:
    """
    The registered keyring, as one that has every management call a subcommand makes.

    Checked per subcommand, not for :class:`~ai.egress.keyring.KeyringAdmin`
    as a whole: a store that has ``create`` alone (one registered before it
    implemented the rest) still adds credentials, and refuses the rest.

    Args:
        verb: What the request would do (``add``, ``list``, ``change``,
            ``delete``), for the refusal.
        calls: The ``KeyringAdmin`` calls the subcommand makes.

    Raises:
        RuntimeError: The server has no keyring, or one without one of those calls.
    """
    backend = _backend()
    if not all(callable(getattr(backend, call, None)) for call in calls):
        raise RuntimeError(f"This server's keyring cannot {verb} credentials")
    return cast(KeyringAdmin, backend)


async def _usable(backend: KeyringBackend, caller: _Caller, kind: str) -> List[AccountRef]:
    """
    The credentials of one type the caller may pick: their own, their home team's, the org's.

    Read off the event loop: the keyring may block. A row of another type is
    left out, as the run's selection leaves it out.
    """
    rows = await asyncio.to_thread(
        backend.usable,
        org_id=caller.org_id,
        user_id=caller.user_id,
        team_id=caller.team_id or None,
        provider=kind,
    )
    return [row for row in rows if row.provider == kind]


async def _owned(backend: KeyringBackend, caller: _Caller, row_id: str) -> AccountRef:
    """
    A credential the caller may use, by its id.

    Raises:
        PermissionError: :data:`NOT_YOURS`, for a row that is gone, inactive,
            or not among the caller's usable rows of its type (another org's,
            another person's, a team's other than their home team's).
    """
    row = await asyncio.to_thread(backend.get, row_id)
    if row is not None:
        for usable in await _usable(backend, caller, row.provider):
            if usable.row_id == row_id:
                return usable
    raise PermissionError(NOT_YOURS)


def _summary(row: AccountRef, caller: _Caller) -> Dict[str, Any]:
    """
    A credential as the picker shows it: everything but its fields and secret.

    The keyring's ``get`` and ``usable`` answer active rows only, so the
    status is ``active``.
    """
    return {
        'id': row.row_id,
        'scope': row.scope,
        'scopeName': caller.scope_name(row.scope),
        'type': row.provider,
        'name': row.name,
        'origin': row.origin,
        'status': 'active',
    }


async def _visible(
    backend: KeyringAdmin, caller: _Caller, *, provider: Optional[str] = None, scope_kind: Optional[str] = None
) -> List[StoredRow]:
    """
    The credentials the caller can see, whatever their status: their own, their home team's, the org's.

    One keyring list per layer, each filtered by the caller's org and that
    layer's owner, read off the event loop. A row the keyring answers beyond
    its filters is left out, so a store that over-answers shows nothing more.

    Args:
        backend: The keyring.
        caller: Whose credentials.
        provider: Only this credential type, or None for every type.
        scope_kind: Only this layer, or None for all three.

    Returns:
        Their own first, then their home team's, then the org's; within each,
        by type and then name.
    """
    found: List[StoredRow] = []
    for kind, owner in zip(SCOPE_KINDS, (caller.user_id, caller.team_id, caller.org_id)):
        if not owner or (scope_kind is not None and kind != scope_kind):
            continue
        rows = await asyncio.to_thread(
            backend.list, org_id=caller.org_id, scope_kind=kind, scope_id=owner, provider=provider
        )
        layer = [
            row
            for row in rows
            if row.org_id == caller.org_id
            and row.scope_kind == kind
            and row.scope_id == owner
            and (provider is None or row.provider == provider)
        ]
        found.extend(sorted(layer, key=lambda row: (row.provider, row.name)))
    return found


async def _secret_names(backend: KeyringBackend, row: StoredRow) -> Set[str]:
    """
    The names of the secret fields a credential keeps, never their values.

    Read through the keyring's ``secret``, off the event loop. Only the names
    are kept: the text and its values are dropped in the expression that
    reads them, never logged, returned or quoted.

    Args:
        backend: The keyring.
        row: The credential, one the caller may change.

    Returns:
        The names; none for a secret that is not one JSON object of fields.

    Raises:
        TaskError: ``TASK_INVALID_ARGUMENT`` (``fields``) for a credential
            that is not active: the keyring opens no such secret, so its
            fields change only with new ``secretFields``.
        PermissionError: :data:`NOT_YOURS_TO_CHANGE`, for one deleted or
            disabled since it was read.
    """
    # A credential that is not active is refused before its secret is asked
    # for: the protocol does not require a backend to refuse it there
    if row.status != 'active':
        raise _refuse(
            'fields', 'fields of a credential that is not active change only with secretFields: enable it first'
        )
    try:
        return set(secret_fields(await asyncio.to_thread(backend.secret, row.id)) or ())
    except KeyError:
        # Active when listed, gone or disabled by the time it was read
        raise PermissionError(NOT_YOURS_TO_CHANGE) from None


def _listed(row: StoredRow, caller: _Caller, can_edit: bool) -> Dict[str, Any]:
    """
    A credential as ``list`` and ``update`` answer it: everything but its secret.

    Args:
        row: The keyring's row.
        caller: Who asked, who names the row's owner.
        can_edit: Whether the caller may change or delete it.

    Returns:
        ``{id, scope, scopeName, type, name, origin, fields, scopes, status,
        createdAt, updatedAt, canEdit}``; the fields and scopes are copies.
    """
    return {
        'id': row.id,
        'scope': row.scope_kind,
        'scopeName': caller.scope_name(row.scope_kind),
        'type': row.provider,
        'name': row.name,
        'origin': row.origin or '',
        'fields': copy.deepcopy(dict(row.fields or {})),
        'scopes': list(row.scopes or ()),
        'status': row.status,
        'createdAt': _timestamp(row.created_at),
        'updatedAt': _timestamp(row.updated_at),
        'canEdit': can_edit,
    }


# =============================================================================
# CREDENTIALS COMMANDS MIXIN
# =============================================================================


class CredentialsCommands(DAPConn):
    """
    ``rrext_credentials``: the keyring for the caller, one subcommand per operation.

    Reads ``_account_info`` (the session) and the registered keyring
    (``ai.egress.keyring``); the role check for a team or org credential is
    the account's (``account.credential_scope_refusal``).
    """

    def __init__(
        self,
        connection_id: int,
        server: 'TaskServer',
        transport: TransportBase,
        **kwargs,
    ) -> None:
        """Initialise the subcommand lookup table; all other state lives on TaskConn via the other mixins."""
        # Each subcommand's handler, in the order an unknown subcommand's refusal names them
        self._credentials_subcommands: Dict[
            str, Callable[[Dict[str, Any], Dict[str, Any]], Awaitable[Dict[str, Any]]]
        ] = {
            'usable': self._credentials_usable,
            'state': self._credentials_state,
            'pick': self._credentials_pick,
            'create': self._credentials_create,
            'test': self._credentials_test,
            'list': self._credentials_list,
            'update': self._credentials_update,
            'delete': self._credentials_delete,
        }

    # =========================================================================
    # DISPATCHER
    # =========================================================================

    async def on_rrext_credentials(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle ``rrext_credentials``: route ``arguments.subcommand`` to its handler.

        Args:
            request: The DAP request: ``arguments.subcommand`` and that
                subcommand's arguments (camelCase).

        Returns:
            The subcommand's response.

        Raises:
            TaskError: ``TASK_INVALID_ARGUMENT`` (``field`` ``subcommand``) for
                a missing or unknown subcommand, naming the valid ones.
        """
        args = request.get('arguments') or {}
        subcommand = args.get('subcommand')
        handler = self._credentials_subcommands.get(subcommand) if isinstance(subcommand, str) else None
        if handler is None:
            raise _refuse(
                'subcommand', f'rrext_credentials takes a subcommand: {", ".join(self._credentials_subcommands)}'
            )
        return await handler(request, args)

    # =========================================================================
    # THE CALLER AND WHAT THEY MAY CHANGE
    # =========================================================================

    def _credentials_caller(self) -> _Caller:
        """
        The person this connection's requests act for, from its session alone.

        Raises:
            PermissionError: The session has no org or no person: a credential
                belongs to a person in an org.
        """
        info = getattr(self, '_account_info', None)
        org: Mapping[str, Any] = (getattr(info, 'organization', None) or {}) if info is not None else {}
        org_id = str(org.get('id') or '')
        user_id = str(getattr(info, 'userId', '') or '')
        if not org_id or not user_id:
            raise PermissionError('Credentials belong to a person in an org, and this session has no org or no person')
        team_id = home_team(info)
        team_name = next(
            (str(team.get('name') or '') for team in org.get('teams') or [] if str(team.get('id') or '') == team_id),
            '',
        )
        return _Caller(
            org_id=org_id,
            user_id=user_id,
            team_id=team_id,
            user_name=str(getattr(info, 'displayName', '') or '') or user_id,
            team_name=team_name or team_id,
            org_name=str(org.get('name') or '') or org_id,
        )

    def _credentials_acts_for(self, caller: _Caller) -> bool:
        """
        Whether the connection's session is still the caller's: the same person, org and home team.

        A connection may sign in again, or out, while a request waits
        (``task_conn`` replaces ``_account_info``), and the role check reads
        the session, so a request goes on past a role check, and on to a
        change, only while this holds. A refresh of the same person's
        session (their roles now) still holds.

        Args:
            caller: Who the request began for.

        Returns:
            True while the session is theirs.
        """
        try:
            now = self._credentials_caller()
        except PermissionError:
            return False
        return (now.org_id, now.user_id, now.team_id) == (caller.org_id, caller.user_id, caller.team_id)

    async def _credentials_may_change(self, caller: _Caller, scope_kind: str) -> bool:
        """
        Whether the caller may add, change or delete a credential of one of their layers.

        Their own needs no role; their home team's needs ``team.admin`` on it;
        their org's an org admin: the account's rule
        (``account.credential_scope_refusal``), the one ``create`` follows.
        The rule reads the session, so it counts only while the session is
        the caller's, before the check and after it.

        Args:
            caller: Who asks.
            scope_kind: ``user``, ``team`` or ``org``: the layer, whose owner is the caller's.

        Returns:
            True when they may.
        """
        scope_id = {'user': caller.user_id, 'team': caller.team_id, 'org': caller.org_id}.get(scope_kind, '')
        if not scope_id or not self._credentials_acts_for(caller):
            return False
        allowed = await account.credential_scope_refusal(self, scope_kind, scope_id) is None
        return allowed and self._credentials_acts_for(caller)

    async def _credentials_changeable(self, backend: KeyringAdmin, caller: _Caller, row_id: str) -> StoredRow:
        """
        A credential the caller may change or delete, by its id.

        Raises:
            PermissionError: :data:`NOT_YOURS_TO_CHANGE`, for a row that is
                gone, another org's, another person's, a team's other than
                their home team's, or one of theirs they have not the role to
                change: one message for all, so none is told from another.
        """
        for row in await _visible(backend, caller):
            if row.id == row_id:
                if await self._credentials_may_change(caller, row.scope_kind):
                    return row
                break
        raise PermissionError(NOT_YOURS_TO_CHANGE)

    # =========================================================================
    # PICKING: usable, state, pick, test
    # =========================================================================

    async def _credentials_usable(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``usable``: the active credentials of one type the caller may pick.

        Args:
            request: The DAP request.
            args: ``type``, the credential type.

        Returns:
            ``{credentials: [{id, scope, scopeName, type, name, origin, status}]}``:
            their own first, then their home team's, then the org's.
        """
        caller = self._credentials_caller()
        kind = _credential_type(args.get('type'))
        rows = await _usable(_backend(), caller, kind)
        return self.build_response(request, body={'credentials': [_summary(row, caller) for row in rows]})

    async def _credentials_state(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``state``: the caller's credential for one node of a dev pipeline.

        Args:
            request: The DAP request.
            args: ``projectId`` (the pipeline's), ``nodeId`` (the component's
                id in it) and ``type`` (the credential type the node declares).

        Returns:
            ``{nodeId, type, pickId?, scopes, state}``. ``pickId`` is the
            caller's pick for the node, when they have one; ``state`` is
            ``satisfied`` when it is among their usable credentials of the
            type, else ``missing``.
        """
        caller = self._credentials_caller()
        project_id = validate_segment(args.get('projectId'), 'projectId')
        node_id = validate_segment(args.get('nodeId'), 'nodeId')
        kind = _credential_type(args.get('type'))
        backend = _backend()

        # Step 1: the pick, under the key the dev run reads it under
        picked = await asyncio.to_thread(
            backend.pick,
            org_id=caller.org_id,
            user_id=caller.user_id,
            pipeline_key=dev_pipeline_key(project_id),
            node_id=node_id,
        )

        # Step 2: satisfied only while the pick is one the caller may use
        usable = await _usable(backend, caller, kind)
        satisfied = picked is not None and any(row.row_id == picked for row in usable)

        # TODO(E7): resolve the node's scopes from its config and compare them
        # with the caller's approval, answering `scope_upgrade` for a pick whose
        # approval does not hold them (credentials add-on spec §6)
        body: Dict[str, Any] = {
            'nodeId': node_id,
            'type': kind,
            'scopes': [],
            'state': 'satisfied' if satisfied else 'missing',
        }
        if picked is not None:
            body['pickId'] = picked
        return self.build_response(request, body=body)

    async def _credentials_pick(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``pick``: keep the caller's pick of a credential for one node of a dev pipeline, replacing an earlier one.

        Args:
            request: The DAP request.
            args: ``projectId``, ``nodeId`` and ``credentialId``, which must be
                among the caller's usable credentials.

        Returns:
            ``{nodeId, pickId}``.

        Raises:
            PermissionError: :data:`NOT_YOURS`; nothing is kept.
        """
        caller = self._credentials_caller()
        project_id = validate_segment(args.get('projectId'), 'projectId')
        node_id = validate_segment(args.get('nodeId'), 'nodeId')
        row_id = _credential_id(args.get('credentialId'))
        backend = _backend()

        # Step 1: only a credential the caller may use is ever kept as their pick
        row = await _owned(backend, caller, row_id)

        # Step 2: keep it; a row deleted since it was read is the protocol's KeyError
        try:
            await asyncio.to_thread(
                backend.set_pick,
                org_id=caller.org_id,
                user_id=caller.user_id,
                pipeline_key=dev_pipeline_key(project_id),
                node_id=node_id,
                row_id=row.row_id,
            )
        except KeyError:
            raise PermissionError(NOT_YOURS) from None
        return self.build_response(request, body={'nodeId': node_id, 'pickId': row.row_id})

    async def _credentials_test(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``test``: run a credential's test, one cheap request to its provider.

        Args:
            request: The DAP request.
            args: ``credentialId``, one the caller may use.

        Returns:
            ``{ok, available, message}``. ``available`` says whether the type
            has a test at all: ``False`` while the catalog names none, when
            ``ok`` is ``False`` and says nothing about the credential;
            ``True`` on a real result, when ``ok`` is the provider's verdict.

        Raises:
            PermissionError: :data:`NOT_YOURS`.
        """
        caller = self._credentials_caller()
        row = await _owned(_backend(), caller, _credential_id(args.get('credentialId')))

        # TODO(catalog): run the catalog entry's test request for the type
        # (egress proxy plan §4, "The credential test") through the proxy, and
        # answer what the provider said as {ok, available: True, message}. No
        # entry names one yet, so the answer is that there is no test: not a
        # failure, which a person would read as a bad credential
        return self.build_response(
            request,
            body={'ok': False, 'available': False, 'message': f'Testing is not available for {row.provider} yet'},
        )

    # =========================================================================
    # MANAGING: create, list, update, delete
    # =========================================================================

    async def _credentials_create(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``create``: add a credential at the caller's own, home team's or org's scope.

        Args:
            request: The DAP request.
            args: ``type``; ``scope`` (``user``, ``team`` for the caller's
                home team, ``org`` for their org); ``name``; ``fields`` (the
                non-secret fields, optional); ``secretFields`` (every secret
                field, each non-empty text, sealed together as one JSON
                object; one field for now, the one key the proxy places);
                ``origin`` (optional: the upstream origin, when the type has
                no fixed one).

        Returns:
            The new credential's summary, as ``usable`` lists it.

        Raises:
            TaskError: ``TASK_INVALID_ARGUMENT`` for an argument that is not
                well formed, or a field that is both secret and not.
            PermissionError: The caller has no home team (``team``), may
                not add a credential at that scope (the account's refusal),
                or the session changed during the check (:data:`SESSION_CHANGED`).
            RuntimeError: The keyring cannot add credentials.
            ValueError: The keyring refuses an argument or the name is taken.
        """
        caller = self._credentials_caller()

        # Step 1: the arguments, each checked before anything is stored
        kind = _credential_type(args.get('type'))
        scope_kind = args.get('scope')
        if scope_kind not in SCOPE_KINDS:
            raise _refuse('scope', 'scope is user, team or org')
        name = _name(args.get('name'))
        fields = _fields(args.get('fields') or {})
        origin = _origin(args.get('origin') or '')
        secrets = args.get('secretFields')
        sealed = _sealed_secret(secrets)

        # Step 2: a field is secret or not, never both
        _apart(fields, secrets)

        # Step 3: whose it becomes: the caller, their home team or their org
        scope_id = {'user': caller.user_id, 'team': caller.team_id, 'org': caller.org_id}[scope_kind]
        if not scope_id:
            raise PermissionError('You have no home team to add a credential for')
        refusal = await account.credential_scope_refusal(self, scope_kind, scope_id)
        if refusal:
            raise PermissionError(refusal)
        # The check read the session: it speaks for the caller only while that is still theirs
        if not self._credentials_acts_for(caller):
            raise PermissionError(SESSION_CHANGED)

        # Step 4: add it, to a keyring that can add credentials
        backend = _admin('add', 'create')
        created = await asyncio.to_thread(
            backend.create,
            org_id=caller.org_id,
            scope_kind=scope_kind,
            scope_id=scope_id,
            provider=kind,
            name=name,
            secret=sealed,
            origin=origin,
            fields=fields,
            scopes=(),
        )

        # Step 5: the summary, as the keyring holds the row now
        row = await asyncio.to_thread(backend.get, created.id)
        if row is None:
            raise RuntimeError('The credential was added, but the keyring no longer lists it')
        return self.build_response(request, body=_summary(row, caller))

    async def _credentials_list(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``list``: every credential the caller can see, whatever its status, never a secret.

        Args:
            request: The DAP request.
            args: Each optional: ``type`` (only this credential type),
                ``scope`` (only ``user``, ``team`` or ``org``) and ``status``
                (only ``active``, ``disabled`` or ``auth_required``).

        Returns:
            ``{credentials: [{id, scope, scopeName, type, name, origin,
            fields, scopes, status, createdAt, updatedAt, canEdit}]}``: their
            own first, then their home team's, then the org's; within each,
            by type and then name. ``canEdit`` is whether they may change or
            delete it, by the rule ``create`` follows.

        Raises:
            TaskError: ``TASK_INVALID_ARGUMENT`` for a filter that is not well formed.
            RuntimeError: The keyring cannot manage credentials.
        """
        caller = self._credentials_caller()

        # Step 1: the filters, each optional
        kind = None if args.get('type') is None else _credential_type(args.get('type'))
        scope_kind = args.get('scope')
        if scope_kind is not None and scope_kind not in SCOPE_KINDS:
            raise _refuse('scope', 'scope is user, team or org')
        status = args.get('status')
        if status is not None and status not in STATUSES:
            raise _refuse('status', f'status is {", ".join(STATUSES)}')

        # Step 2: the caller's layers, then the status asked for
        rows = await _visible(_admin('list', 'list'), caller, provider=kind, scope_kind=scope_kind)
        if status is not None:
            rows = [row for row in rows if row.status == status]

        # Step 3: whether each layer is theirs to change, asked once per layer
        editable: Set[str] = set()
        for layer in {row.scope_kind for row in rows}:
            if await self._credentials_may_change(caller, layer):
                editable.add(layer)
        return self.build_response(
            request, body={'credentials': [_listed(row, caller, row.scope_kind in editable) for row in rows]}
        )

    async def _credentials_update(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``update``: change a credential the caller may change.

        Args:
            request: The DAP request.
            args: ``credentialId``, and at least one of: ``name`` (a new name);
                ``fields`` (new non-secret fields, replacing the old);
                ``secretFields`` (new secret fields, sealed as ``create``
                seals them, replacing the old); ``origin`` (a new upstream
                origin; ``''`` is the type's fixed one); ``status``
                (``active`` or ``disabled``).

        Returns:
            The credential as it is now, as ``list`` shows it.

        Raises:
            TaskError: ``TASK_INVALID_ARGUMENT`` for an argument that is not
                well formed, nothing to change, or a field both secret and
                not as the credential would be: the fields given, else those
                it keeps, against the secret fields given, else those it
                keeps (whose names alone are read, so ``fields`` without
                ``secretFields`` is refused for a credential not active).
            PermissionError: :data:`NOT_YOURS_TO_CHANGE`, also when the
                session changed while the request ran; nothing changes.
            RuntimeError: The keyring cannot manage credentials.
            ValueError: The keyring refuses an argument or the new name is taken.
        """
        caller = self._credentials_caller()
        row_id = _credential_id(args.get('credentialId'))

        # Step 1: every argument given, checked before any credential is
        # looked up, so a malformed request is refused alike for every id
        changes: Dict[str, Any] = {}
        if args.get('name') is not None:
            changes['name'] = _name(args['name'])
        if args.get('fields') is not None:
            changes['fields'] = _fields(args['fields'])
        if args.get('origin') is not None:
            changes['origin'] = _origin(args['origin'])
        if args.get('status') is not None:
            if args['status'] not in SETTABLE_STATUSES:
                raise _refuse('status', f'status is {" or ".join(SETTABLE_STATUSES)}')
            changes['status'] = args['status']
        secrets = args.get('secretFields')
        if secrets is not None:
            changes['secret'] = _sealed_secret(secrets)
            _apart(changes.get('fields') or {}, secrets)
        if not changes:
            raise TaskError(TaskError.INVALID_ARGUMENT, f'update changes at least one of {", ".join(_UPDATABLE)}')

        # Step 2: only a credential the caller may change, whatever else it is
        backend = _admin('change', 'list', 'update')
        row = await self._credentials_changeable(backend, caller, row_id)

        # Step 3: a field is secret or not, never both, as the credential will
        # be: the fields given, else those it keeps; the secret fields given,
        # else the names of those it keeps, read without their values
        if 'fields' in changes or secrets is not None:
            plain = changes['fields'] if 'fields' in changes else (row.fields or {})
            secret_names = secrets if secrets is not None else await _secret_names(backend, row)
            _apart(plain, secret_names, 'fields' if 'fields' in changes else 'secretFields')

        # Step 4: the role was checked before that read: changed only while the session is still the caller's
        if not self._credentials_acts_for(caller):
            raise PermissionError(NOT_YOURS_TO_CHANGE)

        # Step 5: change it in the caller's org; one deleted meanwhile is the protocol's KeyError
        try:
            updated = await asyncio.to_thread(backend.update, row.id, org_id=caller.org_id, **changes)
        except KeyError:
            raise PermissionError(NOT_YOURS_TO_CHANGE) from None
        return self.build_response(request, body=_listed(updated, caller, True))

    async def _credentials_delete(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``delete``: remove a credential the caller may change, and every pick of it.

        Args:
            request: The DAP request.
            args: ``credentialId``.

        Returns:
            ``{id}``, the credential removed.

        Raises:
            PermissionError: :data:`NOT_YOURS_TO_CHANGE`; nothing is removed.
            RuntimeError: The keyring cannot manage credentials.
        """
        caller = self._credentials_caller()
        row_id = _credential_id(args.get('credentialId'))

        # Step 1: only a credential the caller may change, whatever else it is
        backend = _admin('delete', 'list', 'delete')
        row = await self._credentials_changeable(backend, caller, row_id)

        # Step 2: remove it from the caller's org; its picks go with it (the keyring's rule)
        try:
            await asyncio.to_thread(backend.delete, row.id, org_id=caller.org_id)
        except KeyError:
            raise PermissionError(NOT_YOURS_TO_CHANGE) from None
        return self.build_response(request, body={'id': row.id})
