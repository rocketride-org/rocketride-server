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
Consent API namespace for the RocketRide Python SDK.

Before a run hands a connection to an agent another organization published, or to a node that is not a platform
node, the connection's owner allows it. A start that needs it is refused with ``TASK_AUTH_REQUIRED`` carrying the
question (``DAPException.consent``). The person answers for their own connections, an admin for a team's or the
workspace's; a member asks the admins instead. Every method sends one subcommand of the ``rrext_consent`` command,
for the caller, as the TypeScript SDK's ``client.consent``.

Usage:
    # Allow what a refused start asked, then start again.
    subject, uses = ConsentApi.answer_for(err.consent)
    await client.consent.answer(subject, uses)
    listing = await client.consent.list()
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Sequence, Tuple

from .types.consent import (
    ConsentAnswerResult,
    ConsentListing,
    ConsentQuestion,
    ConsentRequestResult,
    ConsentRevokeResult,
    ConsentScope,
    ConsentSubject,
    ConsentUseAnswer,
)

if TYPE_CHECKING:
    from .client import RocketRideClient

#: The keys of a question's use an answer sends back.
_ANSWER_KEYS = (
    'type',
    'name',
    'connectionId',
    'settings',
    'node',
    'title',
    'label',
    'provider',
    'platformNode',
    'nodeVersion',
    'nodeSha256',
    'pipe',
)


class ConsentApi:
    """
    The ``rrext_consent`` command and its subcommands on RocketRideClient.

    Accessed via ``client.consent``, not instantiated directly. All methods delegate to the parent client's
    ``call()`` method.
    """

    def __init__(self, client: RocketRideClient) -> None:
        """
        Bind this namespace to its parent client.

        Args:
            client: The RocketRideClient instance that owns this namespace.
        """
        self._client = client

    @staticmethod
    def answer_for(question: ConsentQuestion) -> Tuple[ConsentSubject, list[ConsentUseAnswer]]:
        """
        An answer's arguments from a question: its subject, and each use the person may answer for not allowed yet.

        Args:
            question: The question a refusal carried.

        Returns:
            The subject and the uses, for :meth:`answer`.
        """
        uses: list[ConsentUseAnswer] = [
            {key: use[key] for key in _ANSWER_KEYS if key in use}  # type: ignore[misc]
            for use in question['uses']
            if use.get('answerable') and not use.get('granted')
        ]
        return question['subject'], uses

    async def answer(
        self, subject: ConsentSubject, uses: Sequence[ConsentUseAnswer], *, scope: ConsentScope = 'subject'
    ) -> ConsentAnswerResult:
        """
        Allow uses: each whose connection the person may change, for this agent or every agent of its publisher.

        A person's own connection needs no role; a team's or the workspace's needs its admin. A trust of the
        publisher (``scope='publisher'``) covers platform nodes only. The others are refused, each named.

        Args:
            subject: The subject, as the question gave it.
            uses: The uses to allow, each as the question listed it.
            scope: ``subject`` (this agent) or ``publisher`` (every agent of its publisher).

        Returns:
            The grants written, one per owner, and the uses refused.
        """
        body = await self._client.call(
            'rrext_consent', subcommand='answer', subject=dict(subject), scope=scope, uses=[dict(use) for use in uses]
        )
        return {'grants': body.get('grants', []), 'refused': body.get('refused', [])}

    async def request(self, subject: ConsentSubject, uses: Sequence[ConsentUseAnswer]) -> ConsentRequestResult:
        """
        Ask the admins: a waiting request for each use whose connection is a team's or the workspace's.

        Only a use whose connection the person sees and may not change is asked for; it waits in that level's
        admins' :meth:`list`. The others are refused, each named. Asking again for the same use refreshes the
        request that waits; a start asked again says it waits (``ConsentUse.requested``).

        Args:
            subject: The subject, as the question gave it.
            uses: The uses an admin is asked to allow.

        Returns:
            The waiting requests written, one per owner, and the uses refused.
        """
        body = await self._client.call(
            'rrext_consent', subcommand='request', subject=dict(subject), uses=[dict(use) for use in uses]
        )
        return {'requests': body.get('requests', []), 'refused': body.get('refused', [])}

    async def list(self) -> ConsentListing:
        """
        The grants the person may revoke and the waiting requests they may answer.

        Their own; a team's or the workspace's they administer.

        Returns:
            Both, each the newest change first.
        """
        body = await self._client.call('rrext_consent', subcommand='list')
        return {'grants': body.get('grants', []), 'requests': body.get('requests', [])}

    async def revoke(self, id: str) -> ConsentRevokeResult:
        """
        Revoke a grant: the live runs that rested on it end, and the next start it covered asks again.

        The runs end in every server process; their listeners hear the run end with reason ``consent revoked``. A
        run another grant still covers goes on.

        Args:
            id: The grant's id, from :meth:`list`.

        Returns:
            The grant revoked, and ``ended``: how many of its live runs the server process that took the revoke ended.
        """
        return await self._client.call('rrext_consent', subcommand='revoke', id=id)

    async def refuse(self, id: str) -> None:
        """
        Refuse a waiting request: it goes, and nothing is allowed. Nothing ran on a request, so no run ends.

        Args:
            id: The request's id, from :meth:`list`.
        """
        await self._client.call('rrext_consent', subcommand='refuse', id=id)
