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

The signed-in person's connections, as the Agent Connections screens use
them. A connection is a keyring credential of one type, owned by one level
(the person, a team or the organization), with a name. A node names its
connection in its config (``"connection": "<name>"``); a run finds that name
of the node's type as the caller's own, else their home team's, else the
organization's. A connection of that name that is disabled, or does not allow
what the node asks for, refuses the run. Every method sends one subcommand of
the ``rrext_credentials`` command, for the caller; none returns a secret.

Usage:
    # Add a connection a node can name, then see which one each name finds for you.
    await client.credentials.create(type='anthropic', scope='user', name='Anthropic', secret_fields={'apikey': key})
    used = [c for c in await client.credentials.list(type='anthropic') if c['used']]
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, Mapping, Sequence

from .types.credentials import (
    ConnectionsContext,
    CredentialRecord,
    CredentialScope,
    CredentialScopes,
    CredentialStatus,
    CredentialSummary,
    CredentialTestResult,
    CredentialTypeInfo,
)

if TYPE_CHECKING:
    from .client import RocketRideClient


def _names(value: Sequence[str], argument: str) -> list[str]:
    """
    A list of names from an argument that takes several, refusing one bare text or mapping.

    A text is itself a sequence of its characters, so ``list('sslkey')`` would
    send ``s``, ``s``, ``l``, ``k``, ``e`` and ``y`` as six names. A mapping
    iterated as a list sends its keys and drops its values. One name is passed
    as a list of one.

    Args:
        value: The names.
        argument: The argument's name, which the refusal names.

    Returns:
        The names, as a list.

    Raises:
        TypeError: ``value`` is a ``str``, ``bytes``, ``bytearray``, or ``Mapping``
            rather than a sequence of names.
    """
    if isinstance(value, (str, bytes, bytearray)):
        raise TypeError(f'{argument} is a list of names, not one text: pass [{value!r}]')
    if isinstance(value, Mapping):
        raise TypeError(f'{argument} is a list of names, not a mapping')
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
            Each type with its label, standard name, description and resolved fields, by label.
        """
        body = await self._client.call('rrext_credentials', subcommand='types')
        return body.get('types', [])

    async def test(self, credential_id: str) -> CredentialTestResult:
        """
        Ask for a credential's test.

        The server answers that testing is not available (``available``
        False) for every type: a node reaches its provider itself, with its
        connection's fields.

        Args:
            credential_id: An active connection of one of the person's levels.

        Returns:
            ``ok`` and ``available`` False and a message that testing is not
            available, with no provider verdict.
        """
        return await self._client.call('rrext_credentials', subcommand='test', credentialId=credential_id)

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
        scopes: CredentialScopes | None = None,
    ) -> CredentialSummary:
        """
        Add a connection for the person, a team they administer or their org.

        A team connection needs ``team.admin`` on that team, an org
        connection an org admin. Its origin is its type's: the server takes
        none from the call. A team's or the organization's connection is
        shared with every member of that level, in any pipeline they run that
        names it. One of the person's own with the name of a team's or the
        organization's overrides it for them.

        Args:
            type: The credential type.
            scope: ``user`` (the person's own), ``team`` or ``org``.
            name: Its name: what a node's config names
                (``"connection": "<name>"``) to use it. One owner has one
                connection of a type by a name, compared without regard to case.
            secret_fields: The secret fields, keyed by the field's path, each
                non-empty; the keyring seals them together.
            fields: The non-secret fields, keyed by the field's path.
            team_id: For ``team``: the team, one the person administers;
                their home team when omitted.
            scopes: What the connection allows, by setting name
                (:data:`~rocketride.types.credentials.CredentialScopes`).
                Each setting it leaves out, every one when it is absent,
                allows everything: every choice, a number setting's whole
                range and every text value (``['*']``). An empty list
                allows nothing.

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
        if scopes is not None:
            kwargs['scopes'] = dict(scopes)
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
            Their own first, then each team's, then the org's, each with
            whether the person may change it (``canEdit``) and whether it is
            the one its name finds for them (``used``).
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
        scopes: CredentialScopes | None = None,
        clear_secret_fields: Sequence[str] | None = None,
        revision: str | None = None,
    ) -> CredentialRecord:
        """
        Change a credential: rename it, seal new secret fields, change its fields or what it allows, or enable or disable it.

        Their own needs no role, a team's ``team.admin`` on it, the org's
        an org admin; the server refuses any other with one message.
        Only the changes given are sent; at least one is needed.

        Args:
            credential_id: The credential's id, from :meth:`list`.
            name: A new name. A node's config that names the old one no
                longer finds it.
            fields: New non-secret fields, replacing the old.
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
            status: ``active`` or ``disabled``. A disabled connection
                refuses every run whose node names it.
            scopes: What the connection allows from now, by setting name
                (:data:`~rocketride.types.credentials.CredentialScopes`): it
                replaces the whole map. A setting or a choice no node of the
                type knows now is dropped, with a warning, when the connection
                already holds it.
            clear_secret_fields: Held secret fields to remove, by path, at
                least one, none of them in ``secret_fields`` (wire
                ``clearSecretFields``). A field the connection's credential
                mode requires, the mode it is in after this update, is
                refused: it can only be replaced. A field of another mode is
                not required there: an update that changes the credential
                mode names here every secret field of the old mode the
                connection holds, a required one included, since a connection
                holds no field of another mode and a save that keeps one is
                refused (unless its ``secret_fields`` replace the held ones
                whole, which drops them). One the credential does not hold
                removes nothing; :meth:`get` says which it holds.
            revision: The credential's ``revision`` as the editor loaded it.
                When it has been written since, nothing is written and the
                update is refused naming ``revision``: reload it. Without it
                the last write wins.

        Returns:
            The credential as it now is; it never carries a secret.

        Raises:
            TypeError: ``clear_secret_fields`` is one text rather than a list of them.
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
        if scopes is not None:
            kwargs['scopes'] = dict(scopes)
        if revision is not None:
            kwargs['revision'] = revision
        return await self._client.call('rrext_credentials', **kwargs)

    async def delete(self, credential_id: str) -> None:
        """
        Delete a credential; the same roles as :meth:`update`.

        A node's config that names it then finds the next one of that name:
        the home team's after the person's own, then the organization's.

        Args:
            credential_id: The credential's id, from :meth:`list`.
        """
        await self._client.call('rrext_credentials', subcommand='delete', credentialId=credential_id)
