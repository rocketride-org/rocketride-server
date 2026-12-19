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
Credentials API namespace for the RocketRide Python SDK.

The signed-in person's keyring, as the Agent Connections screens use it. A
connection is a keyring credential owned by one level: the person, a team or
the workspace (the org). Each level has one default connection per type: the
one it set, else its oldest usable one. A use (a node of an app or agent
that reaches a service) resolves for its person by the ladder: the
connection of their own they chose for it, else their own default, else
their home team's, else the workspace's. Every method sends one subcommand
of the ``rrext_credentials`` command and acts for the connection's own
person, org and teams; none returns a secret.

Usage:
    # Pick the use by its agent key and node id, then one of its own selectable options.
    overview = await client.credentials.overview()
    use = next((u for u in overview['uses'] if u['agentKey'] == agent_key and u['nodeId'] == node_id), None)
    option = next((o for o in use['options'] if o['selectable']), None) if use else None
    if use and option:
        await client.credentials.use(use['agentKey'], use['nodeId'], option['credentialId'])
        await client.credentials.allow(option['credentialId'], ['invoices'])
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, Mapping, Optional, Sequence

from .types.credentials import (
    ConnectionsContext,
    CredentialRecord,
    CredentialScope,
    CredentialsOverview,
    CredentialStatus,
    CredentialSummary,
    CredentialTestResult,
    CredentialTypeInfo,
    CredentialUseChoice,
)

if TYPE_CHECKING:
    from .client import RocketRideClient


def _names(value: Sequence[str], argument: str) -> list[str]:
    """
    A list of names from an argument that takes several, refusing one bare text.

    A text is itself a sequence of its characters, so ``list('logs-*')`` would
    send ``l``, ``o``, ``g``, ``s``, ``-`` and ``*``: a scope of ``*`` admits
    every target. One name is passed as a list of one.

    Args:
        value: The names.
        argument: The argument's name, which the refusal names.

    Returns:
        The names, as a list.

    Raises:
        TypeError: ``value`` is a ``str`` (or ``bytes``) rather than a sequence of names.
    """
    if isinstance(value, (str, bytes)):
        raise TypeError(f'{argument} is a list of names, not one text: pass [{value!r}]')
    return list(value)


class CredentialsApi:
    """
    The ``rrext_credentials`` command and its subcommands on RocketRideClient.

    Accessed via ``client.credentials`` -- not instantiated directly. All
    methods delegate to the parent client's ``call()`` method which handles
    envelope construction, sending, error detection, and tracing.
    """

    def __init__(self, client: RocketRideClient) -> None:
        """
        Bind this namespace to its parent client.

        Args:
            client: The RocketRideClient instance that owns this namespace.
        """
        self._client = client

    # =========================================================================
    # THE SCREENS
    # =========================================================================

    async def context(self) -> ConnectionsContext:
        """
        Read who the person is to the Agent Connections screens.

        Returns:
            The person, their home team, the teams they administer, the
            workspace and whether they administer it.
        """
        return await self._client.call('rrext_credentials', subcommand='context')

    async def types(self) -> list[CredentialTypeInfo]:
        """
        List the credential types a connection can be of.

        Returns:
            Each type with its label, description and resolved fields, by label.
        """
        body = await self._client.call('rrext_credentials', subcommand='types')
        return body.get('types', [])

    async def overview(self) -> CredentialsOverview:
        """
        Read everything the Agent Connections screens show, resolved by the server for the person.

        Who they are, the connections they see (their own, their home team's
        and the workspace's) and the credential uses visible to them (a node
        of an app or agent that needs a connection), each with the connection
        it resolves to now. A use is listed once a validation or a run has
        recorded it: one of a published agent or app of the org, or of the
        person's own dev pipelines (never another person's). It is not an
        inventory of every published agent or app: one with no credentialed
        node, or never validated or run, has no use to list.

        Returns:
            ``{ctx, connections, uses}``: each use answers what it uses
            (``using``), what it still needs (``missing``), the person's own
            choice and the options it offers.
        """
        return await self._client.call('rrext_credentials', subcommand='overview')

    # =========================================================================
    # CHOOSING
    # =========================================================================

    async def use(self, agent_key: str, node_id: str, credential_id: Optional[str]) -> CredentialUseChoice:
        """
        Set or clear what the person's own runs use for one use.

        Only a connection of the person's own, active and of the use's type,
        can be chosen; the server refuses any other. Choosing their current
        default for the type stores nothing: the ladder gives the same
        answer.

        Args:
            agent_key: The app's or agent's key, from :meth:`overview`.
            node_id: The node's component id in the pipeline.
            credential_id: One of the person's own connections, or None to
                clear their choice.

        Returns:
            The use and the person's stored choice for it, None when none is
            stored.
        """
        return await self._client.call(
            'rrext_credentials', subcommand='use', agentKey=agent_key, nodeId=node_id, credentialId=credential_id
        )

    async def set_default(self, credential_id: str) -> CredentialRecord:
        """
        Make a connection its level's default for its type; the same roles as :meth:`update`.

        The default is the one every use of that level falls back to.

        Args:
            credential_id: The connection's id, from :meth:`list` or :meth:`overview`.

        Returns:
            The connection as it now is (``isDefault`` True); it never
            carries a secret.
        """
        return await self._client.call('rrext_credentials', subcommand='setDefault', credentialId=credential_id)

    async def allow(self, credential_id: str, scopes: Sequence[str]) -> CredentialRecord:
        """
        Add scopes or targets (a collection's name) to what a connection allows.

        What a refused run names as needing additional access is what this
        takes. The same roles as :meth:`update`.

        Args:
            credential_id: The connection's id, from :meth:`list`.
            scopes: The names and targets to add, at least one, as a list:
                each entry is granted exactly as given (``['logs-*']``).

        Returns:
            The connection as it now is; it never carries a secret.

        Raises:
            TypeError: ``scopes`` is one text rather than a list of them.
        """
        return await self._client.call(
            'rrext_credentials', subcommand='allow', credentialId=credential_id, scopes=_names(scopes, 'scopes')
        )

    async def test(
        self, credential_id: str, scopes: Optional[Sequence[str]] = None, node: Optional[str] = None
    ) -> CredentialTestResult:
        """
        Ask for a credential's test. The current server answers that testing is not available (``available`` false) for every type: a node reaches its provider itself, with its connection's fields.

        Args:
            credential_id: An active connection of one of the person's levels.
            scopes: For compatibility only; the current server ignores it.
                An older server tested these targets (a node's own; None,
                the connection's own), and a pattern among them ran the
                type's listing test.
            node: For compatibility only; the current server ignores it. An
                older server ran the Test for this component
                (``store_postgres``), and a database lacking what it needed
                (``needs``, pgvector) failed.

        Returns:
            From the current server: ``ok`` and ``available`` False and a
            message that testing is not available, with no provider
            verdict. An older server answered whether the provider accepted
            it, and why not, per target.

        Raises:
            TypeError: ``scopes`` is one text rather than a list of them.
        """
        # The optional arguments, only when given; scopes as a list, never one text read as its characters
        extra = {} if scopes is None else {'scopes': _names(scopes, 'scopes')}
        if node is not None:
            extra['node'] = node
        return await self._client.call('rrext_credentials', subcommand='test', credentialId=credential_id, **extra)

    # =========================================================================
    # MANAGING
    # =========================================================================

    async def create(
        self,
        *,
        type: str,
        scope: CredentialScope,
        name: str,
        secret_fields: Mapping[str, str],
        fields: Mapping[str, Any] | None = None,
        team_id: str | None = None,
    ) -> CredentialSummary:
        """
        Add a connection for the person, a team they administer or their org.

        A team connection needs ``team.admin`` on that team, an org
        connection an org admin. Its origin is its type's: the server takes
        none from the call.

        Args:
            type: The credential type.
            scope: ``user`` (the person's own), ``team`` or ``org``.
            name: The name people choose it by.
            secret_fields: The secret fields, keyed by the field's path, each
                non-empty; the keyring seals them together.
            fields: The non-secret fields, keyed by the field's path; for
                a type with scopes, ``scopes`` among them is what the
                connection allows.
            team_id: For ``team``: the team, one the person administers;
                their home team when omitted.

        Returns:
            The new credential's summary; it never carries a secret.
        """
        kwargs: dict = {
            'subcommand': 'create',
            'type': type,
            'scope': scope,
            'name': name,
            'fields': dict(fields or {}),
            'secretFields': dict(secret_fields),
        }
        if team_id is not None:
            kwargs['teamId'] = team_id
        return await self._client.call('rrext_credentials', **kwargs)

    async def list(
        self,
        *,
        type: str | None = None,
        scope: CredentialScope | None = None,
        status: CredentialStatus | None = None,
    ) -> list[CredentialRecord]:
        """
        List every connection the person can see, whatever its status, with whether they may change each.

        Their own, their home team's, those of the teams they administer
        and the org's; never a secret.

        Args:
            type: Only credentials of this type.
            scope: Only ``user`` (their own), ``team`` (their teams') or ``org``.
            status: Only credentials in this status.

        Returns:
            Their own first, then each team's, then the org's, each with how
            many node choices name it (``usedBy``).
        """
        filters = {'type': type, 'scope': scope, 'status': status}
        kwargs: dict = {name: value for name, value in filters.items() if value is not None}
        body = await self._client.call('rrext_credentials', subcommand='list', **kwargs)
        return body.get('credentials', [])

    async def get(self, credential_id: str) -> CredentialRecord:
        """
        One credential the caller can see, as :meth:`list` shows it, with which secret fields it holds.

        The record also carries ``secretFieldsHeld`` (the names of the secret
        fields it holds, sorted, never a value) or, when the server cannot say
        which (a credential not active, or a saved secret that does not open),
        ``heldUnknown: True`` and ``heldUnknownReason``, never both. One the
        caller cannot see is refused as an id no credential has.

        Args:
            credential_id: The credential's id, from :meth:`list`.

        Returns:
            The credential; it never carries a secret.
        """
        return await self._client.call('rrext_credentials', subcommand='get', credentialId=credential_id)

    async def update(
        self,
        credential_id: str,
        *,
        name: str | None = None,
        fields: Mapping[str, Any] | None = None,
        secret_fields: Mapping[str, str] | None = None,
        destination: Mapping[str, Any] | None = None,
        status: Literal['active', 'disabled'] | None = None,
        scopes_loaded: Sequence[str] | None = None,
        clear_secret_fields: Sequence[str] | None = None,
    ) -> CredentialRecord:
        """
        Change a credential: rename it, seal new secret fields, change its fields, or enable or disable it.

        Their own needs no role, a team's ``team.admin`` on it, the org's
        an org admin; the server refuses any other with one message.
        Only the changes given are sent; at least one is needed.

        Args:
            credential_id: The credential's id, from :meth:`list`.
            name: A new name.
            fields: New non-secret fields, replacing the old; for a type
                with scopes, ``scopes`` among them replaces what it allows.
            secret_fields: Secret fields to set, each non-empty: each
                replaces the field it names, and every other secret field the
                connection holds is kept; the keyring seals them together. On
                an update whose ``fields`` change where the key goes, they
                replace the held ones whole instead, every required one
                included. ``{}`` is refused: a field left out is kept, so it
                would change nothing (a connection's secret is removed by
                deleting the connection).
            destination: Beside ``secret_fields``, on a
                type whose fields decide where its key goes: those sending
                fields as the person entering the key sees them (as
                ``sendingTo`` reports them), such as ``{'url': 'https://...'}``.
                The server refuses the key when the connection will send it
                anywhere else after this update, and refuses
                ``secret_fields`` without it.
            status: ``active`` or ``disabled``.
            scopes_loaded: With ``scopes`` among the fields: the scopes as
                they were read before this edit (what a form loaded). Then
                only this edit's removals and additions are applied, to the
                scopes stored when the server writes, so a scope allowed
                meanwhile by someone else is kept.
            clear_secret_fields: Held optional secret fields to remove, by
                path, at least one, none of them in ``secret_fields`` (wire
                ``clearSecretFields``). A required one is refused: it can only
                be replaced. One the credential does not hold removes nothing;
                :meth:`get` says which it holds.

        Returns:
            The credential as it now is; it never carries a secret.

        Raises:
            TypeError: ``scopes_loaded`` or ``clear_secret_fields`` is one
                text rather than a list of them.
        """
        # Only the changes given are sent; a list of names given as one text is refused before any is sent
        kwargs: dict = {'subcommand': 'update', 'credentialId': credential_id}
        if clear_secret_fields is not None:
            kwargs['clearSecretFields'] = _names(clear_secret_fields, 'clear_secret_fields')
        if name is not None:
            kwargs['name'] = name
        if fields is not None:
            kwargs['fields'] = dict(fields)
        if secret_fields is not None:
            kwargs['secretFields'] = dict(secret_fields)
        if destination is not None:
            kwargs['destination'] = dict(destination)
        if status is not None:
            kwargs['status'] = status
        if scopes_loaded is not None:
            kwargs['scopesLoaded'] = _names(scopes_loaded, 'scopes_loaded')
        return await self._client.call('rrext_credentials', **kwargs)

    async def delete(self, credential_id: str) -> None:
        """
        Delete a credential and every choice of it; the same roles as :meth:`update`.

        Args:
            credential_id: The credential's id, from :meth:`list`.
        """
        await self._client.call('rrext_credentials', subcommand='delete', credentialId=credential_id)
