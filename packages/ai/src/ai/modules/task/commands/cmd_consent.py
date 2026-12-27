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
ConsentCommands: ``rrext_consent``, a connection owner's answers to the questions a run asks (``task_consent``).

One command, whose ``subcommand`` says what to do, for the person the connection's session is:

- ``answer`` ``{subject, scope, uses}``: allow each use whose connection the caller may change, for the subject
  (``scope`` ``subject``) or for every agent of its publisher (``publisher``, platform nodes only). The others
  are refused, each named.
- ``request`` ``{subject, uses}``: for each use whose connection the caller sees but may not change (a team's or
  the organization's), a request that waits for that level's admins. The others are refused, each named. A second
  request for the same use refreshes the one waiting. What the admins are shown of each use is the server's, never
  the member's (``_consent_described``).
- ``list``: the grants the caller gave or may revoke (their own; a team's or the organization's they administer)
  and the waiting requests they may answer, ``{grants, requests}``.
- ``revoke`` ``{id}``: delete a grant the caller may revoke, and end the live runs that rested on it; ``refuse``
  ``{id}``: delete a waiting request they may answer, which ends nothing.

Who may answer for a connection is who may change it (``CredentialsCommands._credentials_reach``,
``_Reach.may_change``): the person for their own; an admin of a team or of the organization, with a credential that
carries that role, for the level's. A key whose endpoints scope is fixed cannot send this command (``task_conn``).
Each use is checked against the connection the caller names by id, read from the keyring: its type and name must
be the use's. A revoked grant ends the live runs that rested on it, in every server process, and stops the next
start of a run it covered. An answer or a refusal that settles a member's waiting request pushes that member's
identity to their open connections on this server process, so a screen waiting on the request hears it.
"""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING, Any, Dict, List, Mapping, Optional, Tuple

from rocketlib import warning

from ai.account.audience import AUDIENCE_MAX_LENGTH
from ai.common.dap import DAPConn, TransportBase
from ai.credentials.consent import (
    APP,
    GRANTED,
    PIPELINE,
    PUBLISHER,
    WAITING,
    ConsentRecord,
    ConsentSubject,
    consent_backend,
    iso_time,
)
from ai.credentials.keyring import CredentialsFileError, keyring_backend, name_key

from ..types import SessionChanged, TaskError

if TYPE_CHECKING:
    from ..task_server import TaskServer

#: Every subcommand, in the order an unknown one's refusal names them.
SUBCOMMANDS = ('answer', 'request', 'list', 'revoke', 'refuse')

#: The refusal of a record id the caller may not revoke or refuse: gone, another org's or another owner's alike.
NOT_YOURS_TO_ANSWER = 'No consent with that id is yours to answer'

#: The refusal of a read or a single change when the session changed while the request ran.
SESSION_CHANGED = 'The session changed while the request ran, so nothing was changed'

#: The refusal of an answer or a request, one write per level, when the session changed between two writes.
SESSION_CHANGED_PART_WAY = (
    'The session changed while the request ran: what was written before the change stands, and nothing after it'
)

#: The refusal on a server that keeps no consents (it never asks).
NO_CONSENT_STORE = 'This server asks for no consent, so it keeps none'

#: The most uses one request names, and the longest text one of its values holds.
_MAX_USES = 256
_MAX_TEXT = 256

#: The longest developer id a subject's name may be in: the length a record keeps its publisher in.
_MAX_DEVELOPER_ID = 64

#: The longest level a node is served from (``task_consent.node_level``): an audience.
_LEVEL_LENGTH = AUDIENCE_MAX_LENGTH

#: The two scopes an answer may have.
_SCOPES = ('subject', PUBLISHER)


def _refuse(field: str, message: str) -> TaskError:
    """A ``TASK_INVALID_ARGUMENT`` naming the argument; the message never quotes its value."""
    return TaskError(TaskError.INVALID_ARGUMENT, message, field=field)


def _text(value: Any, field: str, *, empty: bool = False, longest: int = _MAX_TEXT) -> str:
    """
    A text argument, checked.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT for a value that is not text, too long, or empty where it may not be.
    """
    if not isinstance(value, str) or len(value) > longest or (not empty and not value.strip()):
        raise _refuse(field, f'{field} is text of 1 to {longest} characters')
    return value


def _subject(args: Mapping[str, Any]) -> ConsentSubject:
    """
    The subject an answer or a request is for, from its arguments.

    The publisher is shown by the developer id the name is in; who it is, is its organization id.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT for a subject that is not ``{kind, publisherOrgId, name, version?}``.
    """
    given = args.get('subject')
    if not isinstance(given, Mapping):
        raise _refuse('subject', 'subject is {kind, publisherOrgId, name, version}, as the question gave it')
    kind = given.get('kind')
    if kind not in (PIPELINE, APP):
        raise _refuse('subject', f'subject.kind is {PIPELINE!r} or {APP!r}')
    version = given.get('version')
    if version is not None and (isinstance(version, bool) or not isinstance(version, int)):
        raise _refuse('subject', 'subject.version is a whole number, or none')
    name = _text(given.get('name'), 'subject.name', longest=255)
    namespace, dot, _ = name.partition('.')
    if len(namespace) > _MAX_DEVELOPER_ID:
        raise _refuse('subject', f'subject.name is in a developer id of at most {_MAX_DEVELOPER_ID} characters')
    return ConsentSubject(
        kind=kind,
        publisher_org_id=_text(given.get('publisherOrgId'), 'subject.publisherOrgId', longest=64),
        publisher=namespace if dot else '',
        name=name,
        version=version,
    )


def _uses(args: Mapping[str, Any]) -> List[Dict[str, Any]]:
    """
    The uses an answer or a request names, each checked for its shape.

    Raises:
        TaskError: TASK_INVALID_ARGUMENT for ``uses`` that is not a list of 1 to 256 uses, each ``{type, name,
            connectionId, settings?, node?, title?, label?, provider?, platformNode?, nodeLevel?, pipe?}``.
    """
    given = args.get('uses')
    if not isinstance(given, list) or not given or len(given) > _MAX_USES:
        raise _refuse('uses', f'uses is a list of 1 to {_MAX_USES} uses, as the question listed them')
    uses: List[Dict[str, Any]] = []
    for use in given:
        if not isinstance(use, Mapping):
            raise _refuse('uses', 'each use is {type, name, connectionId, settings}')
        settings = use.get('settings', {})
        if not isinstance(settings, Mapping):
            raise _refuse('uses', "a use's settings map each setting to its value")
        checked: Dict[str, Any] = {
            'type': _text(use.get('type'), 'uses.type'),
            'name': _text(use.get('name'), 'uses.name'),
            'connectionId': _text(use.get('connectionId'), 'uses.connectionId'),
            'settings': dict(settings),
            'platformNode': bool(use.get('platformNode')),
        }
        for key in ('node', 'title', 'label', 'provider', 'pipe'):
            if use.get(key) is not None:
                checked[key] = _text(use.get(key), f'uses.{key}', empty=True)
        if not checked['platformNode']:
            checked['nodeLevel'] = _text(use.get('nodeLevel', ''), 'uses.nodeLevel', empty=True, longest=_LEVEL_LENGTH)
        uses.append(checked)
    return uses


def _named(use: Mapping[str, Any]) -> Dict[str, Any]:
    """A use as a refusal names it: its connection's type, name and id."""
    return {'type': use['type'], 'name': use['name'], 'connectionId': use['connectionId']}


class ConsentCommands(DAPConn):
    """
    ``rrext_consent``: a connection owner's answers, one subcommand per operation.

    Reads ``_account_info`` (the session) through the credentials commands' caller and reach
    (``CredentialsCommands``, the same connection's), the registered keyring and the registered consent store.
    """

    def __init__(self, connection_id: int, server: 'TaskServer', transport: TransportBase, **kwargs) -> None:
        """Nothing of its own: every state lives on TaskConn through the other mixins."""

    async def on_rrext_consent(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """
        Handle ``rrext_consent``: route ``arguments.subcommand`` to its handler.

        Args:
            request: The DAP request: ``arguments.subcommand`` and that subcommand's arguments (camelCase).

        Returns:
            The subcommand's response.

        Raises:
            TaskError: ``TASK_INVALID_ARGUMENT`` (``field`` ``subcommand``) for a missing or unknown subcommand, or
                on a server that keeps no consents.
            RuntimeError: ``KEYRING_FAULT_TEXT`` (``cmd_credentials``) when the keyring file or its key file cannot
                be read; the fault itself is logged.
        """
        args = request.get('arguments') or {}
        subcommand = args.get('subcommand')
        if subcommand not in SUBCOMMANDS:
            raise _refuse('subcommand', f'rrext_consent takes a subcommand: {", ".join(SUBCOMMANDS)}')
        if consent_backend() is None:
            raise _refuse('subcommand', NO_CONSENT_STORE)
        handler = getattr(self, f'_consent_{subcommand}')
        try:
            return await handler(request, args)
        except CredentialsFileError as exc:
            # The fault's own words name the keyring's files by their host paths: the server log has them, the
            # caller only that the keyring cannot be read, as rrext_credentials says it
            from .cmd_credentials import KEYRING_FAULT_TEXT

            warning(f'Server keyring fault during consent.{subcommand}: {exc}')
            raise RuntimeError(KEYRING_FAULT_TEXT) from None

    # =========================================================================
    # WHO ASKS, AND THE CONNECTIONS A USE NAMES
    # =========================================================================

    async def _consent_caller(self) -> Tuple[Any, Any]:
        """The caller and their reach (``CredentialsCommands``), read once per request."""
        caller = self._credentials_caller()
        return caller, await self._credentials_reach(caller)

    async def _consent_connections(self, reach: Any, uses: List[Dict[str, Any]]) -> List[Tuple[Dict[str, Any], Any]]:
        """
        The connection each use names by id, among those the caller sees (``rrext_credentials`` ``list``'s reach).

        Args:
            reach: The caller's reach.
            uses: The uses.

        Returns:
            ``(use, row)`` for each use; ``row`` None for a connection the caller does not see, or one whose type or
            name is not the use's.
        """
        # Imported here: cmd_credentials imports the task package's modules this one does
        from .cmd_credentials import _visible

        backend = keyring_backend()
        rows = {row.id: row for row in await _visible(backend, reach)} if backend is not None else {}
        pairs: List[Tuple[Dict[str, Any], Any]] = []
        for use in uses:
            row = rows.get(use['connectionId'])
            if row is not None and (row.provider != use['type'] or name_key(row.name) != name_key(use['name'])):
                row = None
            pairs.append((use, row))
        return pairs

    async def _consent_described(self, uses: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Each use of a member's request as the server describes it: the admins read and answer the stored request.

        The keys that pick what a grant covers (the connection's type, name and id, the settings, the node, its
        provider and whether it is a platform node, the pipe) are the member's: a wrong one gives a grant that covers
        nothing. What the admins are shown is the server's: the node's title from its service, the type's label,
        and for a node that is not a platform node which node the node store serves the member (``nodeLevel``,
        ``task_consent.node_level``, as their run is handed it; ``''`` when it serves them none).

        Args:
            uses: The uses as :func:`_uses` checked them.

        Returns:
            New entries, in order.
        """
        # Imported here: the task package's modules import the commands
        from .. import node_store
        from ..task_consent import node_level
        from ..task_credentials import _type_label, node_title

        providers = sorted(
            {str(use.get('provider')) for use in uses if not use['platformNode'] and use.get('provider')}
        )
        served: Dict[str, Dict[str, Any]] = {}
        if providers:
            components = [{'id': provider, 'provider': provider} for provider in providers]
            try:
                published, seeded = await node_store.resolve_kinds(
                    self._account_info, {'components': components}, strict=False
                )
                served = {str(name).lower(): row for name, row in {**seeded, **published}.items()}
            except Exception as exc:  # noqa: BLE001 - the request then names no node, so an answer covers none
                warning(f'The nodes of a consent request were not read: {type(exc).__name__}')
        described: List[Dict[str, Any]] = []
        with node_store.using(served):
            for use in uses:
                kept = {
                    key: use[key] for key in ('type', 'name', 'connectionId', 'settings', 'platformNode') if key in use
                }
                kept.update({key: use[key] for key in ('node', 'provider', 'pipe') if key in use})
                kept['label'] = _type_label(use['type'])
                if use.get('provider'):
                    kept['title'] = node_title({}, use['provider'])
                if not use['platformNode']:
                    kept['nodeLevel'] = node_level(served.get(str(use.get('provider') or '').lower()))
                described.append(kept)
        return described

    @staticmethod
    async def _consent_names(
        records: List[ConsentRecord], caller: Any
    ) -> Tuple[Dict[str, str], Dict[Tuple[str, str, int], str]]:
        """
        How each record's publisher and agent are shown to the caller (``task_consent.display_names``), read once.

        A record's subject is the client's to name, so an agent is named only from a version the caller may be shown:
        their own organization's, or one the store serves.
        """
        # Imported here: task_consent imports the task package's modules this one does
        from ..task_consent import display_names

        return await display_names(
            ((record.publisher_org_id, record.subject_name, record.version) for record in records),
            shown_to=caller.org_id,
        )

    def _consent_listed(
        self,
        record: ConsentRecord,
        caller: Any,
        names: Tuple[Dict[str, str], Dict[Tuple[str, str, int], str]],
    ) -> Dict[str, Any]:
        """
        A record as ``list``, ``answer`` and ``request`` answer it.

        Args:
            record: The record.
            caller: Whose list it is.
            names: How publishers and agents are shown (:meth:`_consent_names`).

        Returns:
            ``{id, state, owner: {kind, id, name}, subject: {kind, publisherOrgId, publisher, publisherName, name,
            title, version}, uses, requestedBy, requestedByName, answeredBy, createdAt, updatedAt}``; ``subject.name``
            is ``''`` for a publisher; ``publisherName`` is the publishing organization's display name and ``title``
            the agent's or app's, each None when unknown; ``requestedByName`` is how the member who asked is shown
            (the store's name for them), or None.
        """
        org_names, titles = names
        return {
            'id': record.id,
            'state': record.state,
            'owner': {
                'kind': record.owner_kind,
                'id': record.owner_id,
                'name': caller.scope_name(record.owner_kind, record.owner_id),
            },
            'subject': {
                'kind': record.subject_kind,
                'publisherOrgId': record.publisher_org_id,
                'publisher': record.publisher,
                'publisherName': org_names.get(record.publisher_org_id),
                'name': record.subject_name,
                'title': titles.get((record.publisher_org_id, record.subject_name, record.version)),
                'version': record.version,
            },
            'uses': [dict(use) for use in record.grants],
            'requestedBy': record.requested_by or None,
            'requestedByName': record.requested_by_name or None,
            'answeredBy': record.answered_by or None,
            'createdAt': iso_time(record.created_at),
            'updatedAt': iso_time(record.updated_at),
        }

    @staticmethod
    def _consent_owners(caller: Any, reach: Any) -> List[Tuple[str, str]]:
        """The levels whose records the caller may see and change: their own, each team they administer, the org's as its admin."""
        owners = [('user', caller.user_id), *(('team', team) for team in sorted(reach.admin_teams))]
        if reach.org_admin:
            owners.append(('org', caller.org_id))
        return owners

    # =========================================================================
    # ANSWER AND REQUEST
    # =========================================================================

    async def _consent_answer(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``answer``: allow each use whose connection the caller may change; refuse the others, naming them.

        Args:
            request: The DAP request.
            args: ``subject``, ``scope`` (``subject`` or ``publisher``), ``uses``.

        Returns:
            ``{grants: [record], refused: [{type, name, connectionId, text}]}``: the records written, one per owner.

        Raises:
            TaskError: TASK_INVALID_ARGUMENT for a malformed argument.
            SessionChanged: The session changed while the request ran; no grant is written after the change, and
                each member whose request a grant written before it answered is still told.
        """
        subject = _subject(args)
        scope = args.get('scope', 'subject')
        if scope not in _SCOPES:
            raise _refuse('scope', 'scope is "subject" (this agent) or "publisher" (every agent of its publisher)')
        uses = _uses(args)
        caller, reach = await self._consent_caller()

        # Step 1: each use the caller may answer for, by its connection's owner; the others refused, named
        by_owner: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        refused: List[Dict[str, Any]] = []
        for use, row in await self._consent_connections(reach, uses):
            if row is None or not reach.may_change(row.scope_kind, row.scope_id):
                refused.append({**_named(use), 'text': 'is not a connection you may allow'})
            elif scope == PUBLISHER and not use['platformNode']:
                refused.append(
                    {**_named(use), 'text': 'goes to a node that is not a platform node: allow it for this agent alone'}
                )
            else:
                by_owner.setdefault((row.scope_kind, row.scope_id), []).append({**use, 'name': row.name})

        # Step 2: each owner's grant written only while the session is still the caller's. Each member whose request
        # a written grant answered is told, however the writing ends
        backend = consent_backend()
        grants: List[ConsentRecord] = []
        try:
            for (kind, owner), owned in by_owner.items():
                if not self._credentials_acts_for(caller):
                    raise SessionChanged(SESSION_CHANGED_PART_WAY)
                grants.append(
                    await asyncio.to_thread(
                        backend.grant,
                        org_id=caller.org_id,
                        owner_kind=kind,
                        owner_id=owner,
                        subject=subject,
                        scope=scope,
                        uses=owned,
                        by=caller.user_id,
                    )
                )
        finally:
            await self._consent_tell_askers(grants, caller)
        names = await self._consent_names(grants, caller)
        body = {'grants': [self._consent_listed(record, caller, names) for record in grants], 'refused': refused}
        return self.build_response(request, body=body)

    async def _consent_request(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``request``: for each use whose connection the caller sees but may not change, a request for its admins.

        One request waits per level and subject: a second request for the same use refreshes it (its time is now)
        and never writes a second record; a start that asks again says it waits (``task_consent.requested_before``).

        Args:
            request: The DAP request.
            args: ``subject``, ``uses``.

        Returns:
            ``{requests: [record], refused: [{type, name, connectionId, text}]}``: the waiting records, one per
            owner; a use the caller may answer themself, or a connection they do not see, refused.

        Raises:
            TaskError: TASK_INVALID_ARGUMENT for a malformed argument.
            SessionChanged: The session changed while the request ran; no request is written after the change, and
                those written before it stand.
        """
        subject = _subject(args)
        uses = await self._consent_described(_uses(args))
        caller, reach = await self._consent_caller()

        by_owner: Dict[Tuple[str, str], List[Dict[str, Any]]] = {}
        refused: List[Dict[str, Any]] = []
        for use, row in await self._consent_connections(reach, uses):
            if row is None or row.scope_kind == 'user':
                refused.append({**_named(use), 'text': 'is not a connection an admin answers for'})
            elif reach.may_change(row.scope_kind, row.scope_id):
                refused.append({**_named(use), 'text': 'is yours to allow: answer it'})
            else:
                by_owner.setdefault((row.scope_kind, row.scope_id), []).append({**use, 'name': row.name})

        # Each owner's request written only while the session is still the caller's
        backend = consent_backend()
        requests: List[ConsentRecord] = []
        for (kind, owner), owned in by_owner.items():
            if not self._credentials_acts_for(caller):
                raise SessionChanged(SESSION_CHANGED_PART_WAY)
            requests.append(
                await asyncio.to_thread(
                    backend.request,
                    org_id=caller.org_id,
                    owner_kind=kind,
                    owner_id=owner,
                    subject=subject,
                    uses=owned,
                    by=caller.user_id,
                )
            )
        names = await self._consent_names(requests, caller)
        body = {'requests': [self._consent_listed(record, caller, names) for record in requests], 'refused': refused}
        return self.build_response(request, body=body)

    async def _consent_tell_askers(self, records: List[ConsentRecord], caller: Any) -> None:
        """
        Refresh the sessions of each member whose waiting request an admin's answer or refusal settled.

        Each such member's open connections get their identity pushed again (``TaskServer.push_account_update``),
        the event a client already reads again on: a screen that waits on the request hears that it was answered and
        starts the run again, which asks the server. This process refreshes its own; every other server process is
        told on the server bus (``TaskServer.publish_consent_answered``) and refreshes the member's there. Nobody else
        is told, and nothing is told for an answer the person gave themself.

        Args:
            records: The records the answer wrote, or the request the refusal deleted.
            caller: Who answered.

        Returns:
            None. Never raises: the answer stands either way, and a failure here is logged.
        """
        server = getattr(self, '_server', None)
        push = getattr(server, 'push_account_update', None)
        if not callable(push):
            return
        askers = sorted({r.requested_by for r in records if r.requested_by and r.requested_by != caller.user_id})
        publish = getattr(server, 'publish_consent_answered', None)
        for user_id in askers:
            try:
                await push(user_id)
            except Exception as exc:  # noqa: BLE001 - the answer stands; the member reads it on their next start
                warning(f'The member who asked was not told of the answer ({type(exc).__name__})')
            # The member's sessions on the other server processes (TaskServer.publish_consent_answered)
            if callable(publish):
                try:
                    publish(user_id)
                except Exception as exc:  # noqa: BLE001 - the answer stands; the member reads it on their next start
                    warning(f'The other server processes were not told of the answer ({type(exc).__name__})')

    # =========================================================================
    # LIST, REVOKE, REFUSE
    # =========================================================================

    async def _consent_list(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``list``: the grants the caller may revoke and the waiting requests they may answer.

        Args:
            request: The DAP request.
            args: None read.

        Returns:
            ``{grants: [record], requests: [record]}``, each the newest change first.

        Raises:
            SessionChanged: The session changed while the request ran; nothing is answered.
        """
        caller, reach = await self._consent_caller()
        records = await asyncio.to_thread(
            consent_backend().listing, org_id=caller.org_id, owners=self._consent_owners(caller, reach)
        )
        names = await self._consent_names(records, caller)
        # The records are the levels the session held when the list began; answered only while it still does
        if not self._credentials_acts_for(caller):
            raise SessionChanged(SESSION_CHANGED)
        body = {
            'grants': [self._consent_listed(r, caller, names) for r in records if r.state == GRANTED],
            'requests': [self._consent_listed(r, caller, names) for r in records if r.state == WAITING],
        }
        return self.build_response(request, body=body)

    async def _consent_drop(self, args: Dict[str, Any], state: str) -> ConsentRecord:
        """
        Delete one record of a state the caller may answer for (``revoke`` a grant, ``refuse`` a request).

        Returns:
            The record as it was before it was deleted.

        Raises:
            PermissionError: :data:`NOT_YOURS_TO_ANSWER` for a record that is gone, another org's or another
                owner's, or of the other state.
            SessionChanged: The session changed while the request ran; nothing was deleted.
        """
        record_id = _text(args.get('id'), 'id')
        caller, reach = await self._consent_caller()
        backend = consent_backend()
        records = await asyncio.to_thread(
            backend.listing, org_id=caller.org_id, owners=self._consent_owners(caller, reach)
        )
        found = next((record for record in records if record.id == record_id and record.state == state), None)
        if found is None:
            raise PermissionError(NOT_YOURS_TO_ANSWER)
        if not self._credentials_acts_for(caller):
            raise SessionChanged(SESSION_CHANGED)
        drop = backend.revoke if state == GRANTED else backend.refuse
        if not await asyncio.to_thread(drop, org_id=caller.org_id, record_id=record_id):
            raise PermissionError(NOT_YOURS_TO_ANSWER)
        return found

    async def _consent_end_runs(self, record: ConsentRecord) -> Optional[int]:
        """
        After a grant is revoked, end the live runs that rested on it, in this process and every other.

        This process's runs are checked and ended here (``TaskServer.consent_revoked``); then every other server
        process is told (``TaskServer.publish_consent_revoked``) and ends its own the same way.

        Args:
            record: The grant, as it was before the revoke.

        Returns:
            How many of this process's runs are ending, or None when no task server is attached (the reply then
            carries no count). Never raises: the revoke stands either way, and a failure here is logged.
        """
        # Imported here: task_consent imports the task package's modules this one does
        from ..task_consent import Revoked

        server = getattr(self, '_server', None)
        if server is None or not hasattr(server, 'consent_revoked'):
            return None
        revoked = Revoked.of(record)
        try:
            return await server.consent_revoked(revoked)
        except Exception as exc:  # noqa: BLE001 - the revoke stands; its reach is reported in the log
            warning(f'The revoked consent could not reach its live runs ({type(exc).__name__})')
            return None
        finally:
            publish = getattr(server, 'publish_consent_revoked', None)
            if callable(publish):
                try:
                    publish(revoked)
                except Exception as exc:  # noqa: BLE001 - the revoke stands; its reach is reported in the log
                    warning(
                        f'The revoked consent could not be sent to the other server processes ({type(exc).__name__})'
                    )

    async def _consent_revoke(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``revoke``: delete a grant the caller may revoke, and end the live runs that rested on it.

        A run rests on it when a use its start asked consent for is on a connection of the grant's owner and no
        grant of that owner covers it now (``task_consent.rests_on``): a run another grant still covers goes on.
        Each run ended, in any server process, is stopped with reason ``consent revoked``; its person's next start
        asks again.

        Args:
            request: The DAP request.
            args: ``id``.

        Returns:
            ``{id, revoked: true, ended}``: ``ended`` the number of this process's runs ending, their stops begun
            and not waited for (absent when no task server is attached).
        """
        record = await self._consent_drop(args, GRANTED)
        body: Dict[str, Any] = {'id': record.id, 'revoked': True}
        ended = await self._consent_end_runs(record)
        if ended is not None:
            body['ended'] = ended
        return self.build_response(request, body=body)

    async def _consent_refuse(self, request: Dict[str, Any], args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``refuse``: delete a waiting request the caller may answer. Nothing ran on a request, so no run ends.

        Args:
            request: The DAP request.
            args: ``id``.

        Returns:
            ``{id, refused: true}``.
        """
        record = await self._consent_drop(args, WAITING)
        await self._consent_tell_askers([record], caller=self._credentials_caller())
        return self.build_response(request, body={'id': record.id, 'refused': True})
