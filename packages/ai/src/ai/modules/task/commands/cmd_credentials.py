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
# CMD CREDENTIALS — the keyring commands the per-node credential picker calls
#
# Five commands, one per operation of the picker's seam (apps/shared
# credential-picker/api.ts). Each acts for the CALLER of the connection: the
# org, the person and their home team come from the session alone, never from
# the arguments, so nothing crosses an org.
# =============================================================================

"""
CredentialsCommands: the keyring commands of the per-node credential picker (egress proxy plan §4, E2).

A person picks a keyring credential for each node of a pipeline; the ``.pipe``
names none (credentials add-on spec §4). The picker on the canvas asks the
server, for the caller of the connection:

  - ``rrext_credentials_usable`` ``{type}``: the credentials of a type the
    caller may pick (their own, their home team's, the org's);
  - ``rrext_credentials_state`` ``{projectId, nodeId, type}``: the caller's
    pick for one node of a dev pipeline, and whether it is usable;
  - ``rrext_credentials_pick`` ``{projectId, nodeId, credentialId}``: keep a
    pick, only of a credential the caller may use;
  - ``rrext_credentials_create`` ``{type, scope, name, fields, secretFields,
    origin?}``: add a credential at the caller's own, home team's or org's
    scope; its secret fields are sealed together as one JSON object;
  - ``rrext_credentials_test`` ``{credentialId}``: run a credential's test,
    answering ``available: False`` while its type has none.

The org, person and home team are the session's (``_account_info``): the
arguments name none, so a request cannot reach another org's keyring, another
person's credentials or a team that is not the caller's home team. The picks
of a dev pipeline are kept under ``task_credentials.dev_pipeline_key``, the
key its run reads them under. No secret is logged, and none is returned: a
credential's summary carries its name, owner and origin only, and no error
quotes a value.
"""

import asyncio
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, List, Mapping

from ai.account import account
from ai.account.models import home_team
from ai.common.dap import DAPConn, TransportBase
from ai.egress.keyring import AccountRef, KeyringAdmin, KeyringBackend, keyring_backend, secret_fields

from ..address import validate_segment
from ..task_credentials import SHORT_NAME, dev_pipeline_key
from ..types import TaskError

if TYPE_CHECKING:
    from ..task_server import TaskServer

#: Who a credential belongs to, as the picker names it.
SCOPE_KINDS = ('user', 'team', 'org')

#: The one refusal for a credential the caller may not use: gone, disabled,
#: another org's, another person's or another team's are not told apart.
NOT_YOURS = 'No credential with that id is yours to use'

#: The longest credential id taken from a request.
_MAX_ID = 256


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


# =============================================================================
# CREDENTIALS COMMANDS MIXIN
# =============================================================================


class CredentialsCommands(DAPConn):
    """
    The ``rrext_credentials_*`` commands: the per-node credential picker's keyring, for the caller.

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
        """No-op — all state lives on TaskConn via the other mixins."""
        pass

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

    # ── rrext_credentials_usable ────────────────────────────────────────────

    async def on_rrext_credentials_usable(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        The credentials of one type the caller may pick.

        Args:
            request: ``arguments``: ``type``, the credential type.

        Returns:
            ``{credentials: [{id, scope, scopeName, type, name, origin, status}]}``:
            their own first, then their home team's, then the org's.
        """
        args = request.get('arguments') or {}
        caller = self._credentials_caller()
        kind = _credential_type(args.get('type'))
        rows = await _usable(_backend(), caller, kind)
        return self.build_response(request, body={'credentials': [_summary(row, caller) for row in rows]})

    # ── rrext_credentials_state ─────────────────────────────────────────────

    async def on_rrext_credentials_state(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        The caller's credential for one node of a dev pipeline.

        Args:
            request: ``arguments``: ``projectId`` (the pipeline's), ``nodeId``
                (the component's id in it) and ``type`` (the credential type
                the node declares).

        Returns:
            ``{nodeId, type, pickId?, scopes, state}``. ``pickId`` is the
            caller's pick for the node, when they have one; ``state`` is
            ``satisfied`` when it is among their usable credentials of the
            type, else ``missing``.
        """
        args = request.get('arguments') or {}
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

    # ── rrext_credentials_pick ──────────────────────────────────────────────

    async def on_rrext_credentials_pick(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Keep the caller's pick of a credential for one node of a dev pipeline, replacing an earlier one.

        Args:
            request: ``arguments``: ``projectId``, ``nodeId`` and
                ``credentialId``, which must be among the caller's usable
                credentials.

        Returns:
            ``{nodeId, pickId}``.

        Raises:
            PermissionError: :data:`NOT_YOURS`; nothing is kept.
        """
        args = request.get('arguments') or {}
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

    # ── rrext_credentials_create ────────────────────────────────────────────

    async def on_rrext_credentials_create(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Add a credential at the caller's own, home team's or org's scope.

        Args:
            request: ``arguments``: ``type``; ``scope`` (``user``, ``team``
                for the caller's home team, ``org`` for their org); ``name``;
                ``fields`` (the non-secret fields, optional); ``secretFields``
                (every secret field, each non-empty text, sealed together as
                one JSON object; one field for now, the one key the proxy
                places); ``origin`` (optional: the upstream origin,
                when the type has no fixed one).

        Returns:
            The new credential's summary, as ``usable`` lists it.

        Raises:
            TaskError: ``TASK_INVALID_ARGUMENT`` for an argument that is not
                well formed, or a field that is both secret and not.
            PermissionError: The caller has no home team (``team``), or may
                not add a credential at that scope (the account's refusal).
            RuntimeError: The keyring cannot add credentials.
            ValueError: The keyring refuses an argument or the name is taken.
        """
        args = request.get('arguments') or {}
        caller = self._credentials_caller()

        # Step 1: the arguments, each checked before anything is stored
        kind = _credential_type(args.get('type'))
        scope_kind = args.get('scope')
        if scope_kind not in SCOPE_KINDS:
            raise _refuse('scope', 'scope is user, team or org')
        name = args.get('name')
        if not isinstance(name, str) or not name.strip():
            raise _refuse('name', 'name is required')
        fields = args.get('fields') or {}
        if not isinstance(fields, dict):
            raise _refuse('fields', 'fields is an object of the non-secret fields')
        origin = args.get('origin') or ''
        if not isinstance(origin, str):
            raise _refuse('origin', 'origin is text')
        secrets = args.get('secretFields')
        sealed = _sealed_secret(secrets)

        # Step 2: a field is secret or not, never both: a secret is never also
        # stored in the clear. Names only: never a value
        both = sorted(set(fields) & set(secrets))
        if both:
            raise _refuse('fields', f'{", ".join(both)} cannot be both a secret field and a field')

        # Step 3: whose it becomes: the caller, their home team or their org
        scope_id = {'user': caller.user_id, 'team': caller.team_id, 'org': caller.org_id}[scope_kind]
        if not scope_id:
            raise PermissionError('You have no home team to add a credential for')
        refusal = await account.credential_scope_refusal(self, scope_kind, scope_id)
        if refusal:
            raise PermissionError(refusal)

        # Step 4: add it, to a keyring a person can add to
        backend = _backend()
        if not isinstance(backend, KeyringAdmin):
            raise RuntimeError("This server's keyring cannot add credentials")
        created = await asyncio.to_thread(
            backend.create,
            org_id=caller.org_id,
            scope_kind=scope_kind,
            scope_id=scope_id,
            provider=kind,
            name=name.strip(),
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

    # ── rrext_credentials_test ──────────────────────────────────────────────

    async def on_rrext_credentials_test(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Run a credential's test: one cheap request to its provider.

        Args:
            request: ``arguments``: ``credentialId``, one the caller may use.

        Returns:
            ``{ok, available, message}``. ``available`` says whether the type
            has a test at all: ``False`` while the catalog names none, when
            ``ok`` is ``False`` and says nothing about the credential;
            ``True`` on a real result, when ``ok`` is the provider's verdict.

        Raises:
            PermissionError: :data:`NOT_YOURS`.
        """
        args = request.get('arguments') or {}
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
