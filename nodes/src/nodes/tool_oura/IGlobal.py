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
Oura tool node - global (shared) state.

Reads the Oura API bearer token (an OAuth2 access token, or a legacy personal
access token issued before their Dec 2025 deprecation) from the resolved node
config, or, with none of the node's own, from its Oura connection (held on the
instance), and opens the HTTP client every request goes through.
"""

from __future__ import annotations

import httpx
from rocketlib import IGlobalBase

from .oura_client import open_client

#: The credential type a node with no token of its own asks the server for (services.json "credentials")
CONNECTION_TYPE = 'oura'


class IGlobal(IGlobalBase):
    """Global state for tool_oura."""

    token: str = ''
    client: httpx.Client | None = None

    def beginGlobal(self) -> None:
        """Install dependencies for execution mode, read the token and open the HTTP client.

        Raises:
            Exception: If the token is blank after stripping, so the pipeline
                fails early with a node-specific message.
        """
        from depends import load_depends

        load_depends(__file__)

        # The token reaches the node through its config (written in its Access Token
        # setting), or, left empty, from its Oura connection, held on this instance;
        # there is no process-env fallback
        token = str(self.config.token or '').strip()
        if not token:
            token = self._fetch_connection()
        self.token = token
        if not self.token:
            raise Exception(
                "tool_oura: token is required - write it in the node's Access Token setting, or choose an Oura "
                'connection for the node'
            )

        # The one client (base URL and bearer) every request of this configuration goes through
        self.client = open_client(self.token)

    def _fetch_connection(self) -> str:
        """
        The Oura connection's access token, fetched from the server for this control.

        Returns:
            The token; it goes only to the Oura API (``open_client``'s fixed base URL).

        Raises:
            Exception: No connection could be had (the server's words, and what to do), or its token is empty.
                Never quotes the token.
        """
        try:
            fields = self.server.credentials(CONNECTION_TYPE).fields
        except Exception as e:
            raise Exception(
                f'tool_oura has no access token of its own, and no Oura connection could be had ({e}); set its '
                'access token, or choose a connection for this node in its settings, or add one under Settings > '
                'Agent Connections'
            ) from None
        token = str(fields.get('token') or '').strip()
        if not token:
            raise Exception("tool_oura: the Oura connection's access token is empty")
        return token

    def endGlobal(self) -> None:
        """Close the HTTP client and release shared state."""
        if self.client is not None:
            self.client.close()
        self.client = None
        self.token = ''
