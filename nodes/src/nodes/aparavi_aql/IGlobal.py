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

Fetches the node's Aparavi connection and creates the AqlClient HTTP client for Aparavi REST API access on its server
and login.
"""

from __future__ import annotations

from rocketlib import IGlobalBase

from ai.common.utils import refuse_login

from .aql_client import AqlClient

#: The credential type the node asks the server for (services.json "credentials")
CONNECTION_TYPE = 'aparavi'


class IGlobal(IGlobalBase):
    """Global state for aparavi_aql.

    Manages the shared AqlClient instance and configuration values
    that are shared across all pipeline instances.
    """

    client: AqlClient | None = None

    def beginGlobal(self) -> None:
        """Fetch the node's Aparavi connection and open the HTTP client on its server and login.

        The client is held on this instance until the control ends.

        Raises:
            Exception: No connection could be had, or it lacks what the node needs (``_fetch_connection``). Never
                quotes the password.
        """
        url, user, password = self._fetch_connection()
        self.client = AqlClient(url=url, user=user, password=password)

    def _fetch_connection(self) -> tuple:
        """
        The Aparavi connection's server URL, username and password, fetched from the server for this control.

        The login goes only to the connection's server. The Aparavi REST API has no anonymous mode, so a connection
        missing its username or password is refused here, before anything is sent.

        Returns:
            ``(url, user, password)``; the password as the connection holds it.

        Raises:
            Exception: No connection could be had (the server's words, and what to do), or its URL is empty or holds
                a login, or its username or password is empty. Names the field, never its value.
        """
        try:
            fields = self.server.credentials(CONNECTION_TYPE).fields
        except Exception as e:
            raise Exception(
                f'aparavi_aql connects with an Aparavi connection, but none could be had ({e}); choose a connection '
                'for this node in its settings, or add one under Settings > Agent Connections'
            ) from None
        url = str(fields.get('url') or '').strip()
        if not url:
            raise Exception("aparavi_aql: the Aparavi connection's server URL is empty")
        # The URL is a plain field, quoted wherever the URL is: the login is the connection's own two fields
        refuse_login(url, "aparavi_aql: the Aparavi connection's server URL")
        user = str(fields.get('user') or '').strip()
        if not user:
            raise Exception("aparavi_aql: the Aparavi connection's username is empty")
        # Kept exactly as given: a password's whitespace is its own
        password = str(fields.get('password') or '')
        if not password:
            raise Exception("aparavi_aql: the Aparavi connection's password is empty")
        return url, user, password

    def endGlobal(self) -> None:
        """Close and release the HTTP client."""
        if self.client is not None:
            self.client.close()
        self.client = None
