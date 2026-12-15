# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
The MCP protocol versions the node's clients speak, shared by the three transports.

Each client offers ``LATEST_PROTOCOL_VERSION`` at ``initialize`` and uses the
version the server answers: the spec lets a server answer an older version it
supports, and a client that does not speak the answer must not go on. The HTTP
clients then name the agreed version in the ``MCP-Protocol-Version`` header of
every later request, as the spec requires from 2025-06-18.

Only the revisions reached by the ``initialize`` handshake are listed. The
stateless revisions, 2026-07-28 on, have no ``initialize`` and are not spoken:
a server that serves only those cannot be used by these clients.
"""

from __future__ import annotations

from typing import Any, Type

#: The ``initialize`` revisions the clients speak, oldest to newest; they offer the last
PROTOCOL_VERSIONS = ('2024-11-05', '2025-03-26', '2025-06-18', '2025-11-25')
LATEST_PROTOCOL_VERSION = PROTOCOL_VERSIONS[-1]


def negotiated_version(init_result: Any, error_cls: Type[Exception]) -> str:  # noqa: ANN401
    """The version a server answered ``initialize`` with; ``error_cls`` when the result is no object or names a version the clients do not speak."""
    # Step 1: the result must be an object
    if not isinstance(init_result, dict):
        raise error_cls(f'initialize result expected object, got {type(init_result)}')

    # Step 2: a version the clients do not speak ends the start, as the spec says a client should
    version = init_result.get('protocolVersion')
    if version not in PROTOCOL_VERSIONS:
        raise error_cls(
            f'The MCP server answered initialize with protocol version {version!r}, which this client does not '
            f'speak (it speaks {", ".join(PROTOCOL_VERSIONS)}). Use a server that supports one of them.'
        )
    return version
