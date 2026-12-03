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
Bland AI tool node - global (shared) state.

Holds the control's HTTP client on its Bland AI connection and its tool
namespace. The call defaults (voice, maximum duration, recording, language)
are each call's: the instance builds its ``BlandDriver`` from its settings
over this client.

The node holds no key: its service declares a ``bland`` credential, so the
server resolves the connection the caller's levels chose, and the client
reaches Bland AI through the egress proxy, which writes the connection's key
into each request.
"""

from __future__ import annotations

from typing import Any

from rocketlib import IGlobalBase

from ai.egress.client import http_client


class IGlobal(IGlobalBase):
    """Global state for tool_bland_ai: the connection's HTTP client and the tool namespace."""

    client: Any = None
    server_name: str = ''

    def beginGlobal(self) -> None:
        """
        Build the control's HTTP client on the node's connection at the egress proxy.

        Raises:
            GatewayError: This engine has no egress proxy, or the node has no connection.
        """
        self.server_name = self.config.serverName

        # The connection's URL and label at the proxy; no key is in either
        credential = self.server.credential()

        # The client's base URL is the Bland AI API base at the proxy, and its
        # hook adds the label and the engine's token to each request
        self.client = http_client(credential)

    def endGlobal(self) -> None:
        """Close the control's HTTP client and let it go."""
        client, self.client = self.client, None
        self.server_name = ''
        if client is not None:
            client.close()
