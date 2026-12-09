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
Type definitions of the doors' on-demand Test (``rrext_doors_probe``, R7 B17).

The RocketRide cloud database nodes hold no connection: the server reaches
each scope's database for them through its doors. A probe tests one door for
the signed-in person and answers in the shape of a credential's test
(``CredentialTestResult``), so the same view shows either. These mirror the
TypeScript SDK's ``types/doors.ts``.
"""

from typing import Literal

from typing_extensions import NotRequired, TypedDict

#: The door a probe tests.
DoorKind = Literal['database', 'vector', 'graph']


class DoorProbeRow(TypedDict):
    """
    One check of a probe, in order: the reach, then pgvector or Apache AGE, then the graph.

    Attributes:
        scope: The scope word the check ran for.
        ok: Whether it passed.
        message: What it found, in words a person reads; never a DSN, host,
            address, port, role or database name.
    """

    scope: NotRequired[str]
    ok: bool
    message: str


class DoorProbeResult(TypedDict):
    """
    The result of a probe: the shape of a credential's test.

    Attributes:
        ok: Whether every check passed (no verdict when ``available`` is False).
        available: False only when the server runs no doors listener; absent counts as available.
        message: A one-line summary in words a person reads.
        results: One per check, in order.
    """

    ok: bool
    available: NotRequired[bool]
    message: NotRequired[str]
    results: NotRequired[list[DoorProbeRow]]
