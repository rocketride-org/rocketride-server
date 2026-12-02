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

The signed-in person's keyring: the credentials of a type they may pick,
their pick for one node of a dev pipeline, keeping a pick and testing a
credential; and managing their credentials: adding, listing, changing and
deleting them. Every method sends one subcommand of the ``rrext_credentials``
command and acts for the connection's own person, org and home team; none
returns a secret.

Usage:
    usable = await client.credentials.usable('qdrant')
    await client.credentials.pick('docBrain', 'qdrant_1', usable[0]['id'])
    state = await client.credentials.state('docBrain', 'qdrant_1', 'qdrant')
    mine = await client.credentials.list(scope='user')
    await client.credentials.update(mine[0]['id'], status='disabled')
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal, Mapping

from .types.credentials import (
    CredentialRecord,
    CredentialScope,
    CredentialStatus,
    CredentialSummary,
    CredentialTestResult,
    NodeCredentialState,
)

if TYPE_CHECKING:
    from .client import RocketRideClient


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
    # PICKING
    # =========================================================================

    async def usable(self, type: str) -> list[CredentialSummary]:
        """
        List the active credentials of one type the person may pick.

        Args:
            type: The credential type a node declares (such as ``qdrant``).

        Returns:
            Their own credentials first, then their home team's, then the org's.
        """
        body = await self._client.call('rrext_credentials', subcommand='usable', type=type)
        return body.get('credentials', [])

    async def state(self, project_id: str, node_id: str, type: str) -> NodeCredentialState:
        """
        Read the person's credential for one node of a dev pipeline.

        Args:
            project_id: The pipeline's project id.
            node_id: The node's component id in the pipeline.
            type: The credential type the node declares.

        Returns:
            The node's state: ``satisfied`` when a usable credential is picked, else ``missing``.
        """
        return await self._client.call(
            'rrext_credentials', subcommand='state', projectId=project_id, nodeId=node_id, type=type
        )

    async def pick(self, project_id: str, node_id: str, credential_id: str) -> None:
        """
        Pick a credential for the person's use of one node of a dev pipeline, replacing an earlier pick.

        The server refuses a credential the person may not use.

        Args:
            project_id: The pipeline's project id.
            node_id: The node's component id in the pipeline.
            credential_id: The credential's id, from :meth:`usable`.
        """
        await self._client.call(
            'rrext_credentials', subcommand='pick', projectId=project_id, nodeId=node_id, credentialId=credential_id
        )

    async def test(self, credential_id: str) -> CredentialTestResult:
        """
        Run a credential's test: one cheap request to its provider.

        Args:
            credential_id: A credential the person may use.

        Returns:
            Whether the provider accepted it, and why not; ``available`` is
            False when its type has no test yet.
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
        origin: str | None = None,
    ) -> CredentialSummary:
        """
        Add a credential for the person, their home team or their org.

        A team credential needs ``team.admin`` on the home team, an org
        credential an org admin.

        Args:
            type: The credential type.
            scope: ``user`` (the person's own), ``team`` (their home team's) or ``org``.
            name: The name people choose it by.
            secret_fields: The secret fields, keyed by the field's path, each
                non-empty; the keyring seals them together.
            fields: The non-secret fields, keyed by the field's path.
            origin: The upstream origin it names (``https://host[:port]``),
                when the type has no fixed one.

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
        if origin is not None:
            kwargs['origin'] = origin
        return await self._client.call('rrext_credentials', **kwargs)

    async def list(
        self,
        *,
        type: str | None = None,
        scope: CredentialScope | None = None,
        status: CredentialStatus | None = None,
    ) -> list[CredentialRecord]:
        """
        List every credential the person can see, whatever its status, with whether they may change each.

        Their own, their home team's and the org's; never a secret.

        Args:
            type: Only credentials of this type.
            scope: Only ``user`` (their own), ``team`` (their home team's) or ``org``.
            status: Only credentials in this status.

        Returns:
            Their own first, then their home team's, then the org's.
        """
        filters = {'type': type, 'scope': scope, 'status': status}
        kwargs: dict = {name: value for name, value in filters.items() if value is not None}
        body = await self._client.call('rrext_credentials', subcommand='list', **kwargs)
        return body.get('credentials', [])

    async def update(
        self,
        credential_id: str,
        *,
        name: str | None = None,
        fields: Mapping[str, Any] | None = None,
        secret_fields: Mapping[str, str] | None = None,
        origin: str | None = None,
        status: Literal['active', 'disabled'] | None = None,
    ) -> CredentialRecord:
        """
        Change a credential: rename it, seal new secret fields, change its destination or fields, or enable or disable it.

        Their own needs no role, their home team's ``team.admin`` on it, the
        org's an org admin; the server refuses any other with one message.
        Only the changes given are sent; at least one is needed.

        Args:
            credential_id: The credential's id, from :meth:`list`.
            name: A new name.
            fields: New non-secret fields, replacing the old.
            secret_fields: New secret fields, replacing the old, each
                non-empty; the keyring seals them together.
            origin: A new upstream origin; ``''`` is the type's fixed one.
            status: ``active`` or ``disabled``.

        Returns:
            The credential as it now is; it never carries a secret.
        """
        kwargs: dict = {'subcommand': 'update', 'credentialId': credential_id}
        if name is not None:
            kwargs['name'] = name
        if fields is not None:
            kwargs['fields'] = dict(fields)
        if secret_fields is not None:
            kwargs['secretFields'] = dict(secret_fields)
        if origin is not None:
            kwargs['origin'] = origin
        if status is not None:
            kwargs['status'] = status
        return await self._client.call('rrext_credentials', **kwargs)

    async def delete(self, credential_id: str) -> None:
        """
        Delete a credential and every pick of it; the same roles as :meth:`update`.

        Args:
            credential_id: The credential's id, from :meth:`list`.
        """
        await self._client.call('rrext_credentials', subcommand='delete', credentialId=credential_id)
