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
Aparavi AQL tool node — global (shared) state.

Reads configuration and creates the AqlClient HTTP client for Aparavi REST API access.

Two modes, chosen by the resolved config:

* a URL is set: the node's own fields, exactly as before the connection existed
  (the URL, and the user and password sent as HTTP Basic);
* no URL and no password: the node holds no key. Its service declares an
  ``aparavi`` credential whose ``when`` holds then, so the server resolves the
  connection its caller's levels chose, and the client reaches the Aparavi
  server through the egress proxy, which writes the connection's user and
  password into each request as HTTP Basic.
"""

from __future__ import annotations

from rocketlib import IGlobalBase, NoConnectionError

from ai.egress.sdk import sdk_requests_session

from .aql_client import AqlClient

#: What a node with neither a URL nor a connection says. The server decided from the stored
#: config, where the URL (or the password) read as set: a ``${...}`` reference whose variable
#: is empty, which the server counts as set, so it gave no connection. The node sees only the
#: resolved value, so the sentence names both remedies.
_NO_URL = (
    'aparavi_aql: the Aparavi Server URL is empty (or its variable is empty), so this pipe was given no '
    'connection: give the variable a URL, or clear the URL and password references to use an Aparavi '
    'connection (Settings > Agent Connections)'
)

#: A password with no URL: the connection is used only with both empty, so the password would go nowhere.
_PASSWORD_WITHOUT_URL = (
    'aparavi_aql: a password is set but the Aparavi Server URL is empty: give the URL, or clear the '
    'password to use an Aparavi connection (Settings > Agent Connections)'
)


class IGlobal(IGlobalBase):
    """Global state for aparavi_aql.

    Manages the shared AqlClient instance and configuration values
    that are shared across all pipeline instances.
    """

    client: AqlClient | None = None
    _session = None

    def beginGlobal(self) -> None:
        """Initialize the Aparavi HTTP client from node configuration, or on the node's connection.

        Raises:
            ValueError: A password is set with no URL.
            GatewayError: No URL and no password, and this engine has no egress proxy or
                the node has no connection (:data:`_NO_URL` says what to do).
        """
        cfg = self.config

        if (cfg.get('url') or '').strip():
            # The node's own fields: today's path, unchanged
            self.client = AqlClient(
                url=cfg.url.strip(),
                user=cfg.user,
                password=cfg.password or '',
            )
            return

        if cfg.get('password'):
            raise ValueError(_PASSWORD_WITHOUT_URL)

        # The connection's URL and label at the proxy; no user name or password is in
        # either. The session sends to the proxy's origin only, adds the label and the
        # engine's token to each request, and raises the proxy's own refusal in its words
        try:
            credential = self.server.credential()
        except NoConnectionError as e:
            raise NoConnectionError(_NO_URL) from e
        self._session = sdk_requests_session(credential)
        self.client = AqlClient(url=credential.url, session=self._session)

    def endGlobal(self) -> None:
        """Release the HTTP client, and close the connection's egress session."""
        self.client = None
        session, self._session = self._session, None
        if session is not None:
            session.close()
