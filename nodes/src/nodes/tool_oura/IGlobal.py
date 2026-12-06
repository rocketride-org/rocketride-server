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

The resolved node config's token chooses the auth mode:

* token mode (a token is set): reads the Oura API bearer token (an OAuth2
  access token, or a legacy personal access token issued before their Dec
  2025 deprecation) from the resolved node config, and every call sends it
  as today, with requests.
* connection mode (no token): the node holds no token. Its service declares
  an ``oura`` credential that applies only when no token is set
  (``"when": {"token": [null]}``), so the server resolves the connection its
  caller's levels chose, and the control's httpx client reaches the Oura API
  through the egress proxy, which writes the connection's access token into
  each request.
"""

from __future__ import annotations

from typing import Any, Optional

from rocketlib import IGlobalBase

#: What a connection-mode node with no connection says. The server chose its connection from the
#: stored config, where the token read as set, so it gave none; the node reads it empty. Two causes
#: read that way, and the node sees only the value, not which: a ``${...}`` reference whose variable
#: is empty (the server counts the reference as set, so clearing it or filling the variable is the
#: fix), and a value an older engine saved EMPTY and encrypted (the server never decrypts; saving
#: the pipe again leaves an empty value unencrypted). Choosing a connection fixes neither, so the
#: sentence names both remedies.
_SAVED_EMPTY = (
    'tool_oura: token is saved empty (or its variable is empty), so this pipe was given no connection: '
    'clear the variable reference to use an Oura connection or give the variable a token; '
    'a token saved empty is fixed by saving the pipe again'
)


class IGlobal(IGlobalBase):
    """Global state for tool_oura: the token (token mode), or the control's client on its connection."""

    token: str = ''

    # Connection mode only: an httpx.Client (ai.egress.client.http_client); typed loosely so this
    # module imports without the engine's packages, as the stubbed unit suite loads it
    client: Optional[Any] = None

    def beginGlobal(self) -> None:
        """Install dependencies, then read the token, or build the control's client on its connection without one.

        Raises:
            GatewayError: No token, and this engine has no egress proxy.
            NoConnectionError: No token, and the node has no connection: its token read as set
                where the connection was decided (:data:`_SAVED_EMPTY` says what to do).
        """
        from depends import load_depends

        load_depends(__file__)

        # The token reaches the node through its config (a ${ROCKETRIDE_OURA_TOKEN}
        # reference resolved per call); there is no process-env fallback
        self.token = str(self.config.token or '').strip()
        if self.token:
            return

        # Connection mode. Imported here: the stubbed unit suite imports this module without the
        # engine's packages
        from ai.egress.client import http_client
        from rocketlib import NoConnectionError

        # The connection's URL and label at the proxy; no token is in either
        try:
            credential = self.server.credential()
        except NoConnectionError as e:
            raise NoConnectionError(_SAVED_EMPTY) from e

        # The client's base URL is Oura's API (/v2) at the proxy, and its hook
        # adds the label and the engine's token to each request
        self.client = http_client(credential)

    def endGlobal(self) -> None:
        """Release shared state, and close the connection's client in connection mode."""
        self.token = ''
        client, self.client = self.client, None
        if client is not None:
            client.close()
