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
Doors API namespace for the RocketRide Python SDK.

The RocketRide cloud database nodes (rocketride_sql, rocketride_vector,
rocketride_graph) hold no connection: the server reaches each scope's
database for them through its doors (R7). This namespace asks the server to
test one door for the signed-in person, on demand: whether the scope's
database can be reached, has what the door needs (pgvector, Apache AGE) and,
for the graph door, holds the graph. It never runs at save or validate.

Usage:
    result = await client.doors.probe('graph', '@org', graph='rocketride')
    if not result['ok']:
        # The first failing check; a server with no doors listener answers no rows, only its message
        failed = (row['message'] for row in result.get('results', []) if not row['ok'])
        print(next(failed, result.get('message')))
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from .types.doors import DoorKind, DoorProbeResult

if TYPE_CHECKING:
    from .client import RocketRideClient


class DoorsApi:
    """
    The ``rrext_doors_probe`` command on RocketRideClient.

    Accessed via ``client.doors`` -- not instantiated directly. Delegates to
    the parent client's ``call()``, which builds the envelope, sends it and
    raises on an error reply.
    """

    def __init__(self, client: RocketRideClient) -> None:
        """
        Bind this namespace to its parent client.

        Args:
            client: The RocketRideClient instance that owns this namespace.
        """
        self._client = client

    async def probe(self, door: DoorKind, scope: Optional[str] = None, graph: Optional[str] = None) -> DoorProbeResult:
        """
        Test one door for the signed-in person.

        The scope word is resolved as their own request (their personal
        database, home team, org, or a team they are a member of), the target
        authorized, and the checks run once.

        Args:
            door: ``'database'``, ``'vector'`` or ``'graph'``.
            scope: The scope word (``@org``, ``@team``, ``@me``,
                ``@<team name>``, or empty for the caller's own); None leaves
                it out, so the server's default (``@org``) applies.
            graph: The graph whose existence the graph door checks; None, none is checked.

        Returns:
            One row per check in order (reach, then pgvector or Apache AGE,
            then the graph), and ``ok`` when all passed; a refused scope is
            one failing row. ``available`` is False when the server runs no
            doors listener.
        """
        # An omitted scope is left out, so the server's default (@org) applies; an empty one is sent as given
        extra = {} if scope is None else {'scope': scope}
        if graph:
            extra['graph'] = graph
        return await self._client.call('rrext_doors_probe', door=door, **extra)
