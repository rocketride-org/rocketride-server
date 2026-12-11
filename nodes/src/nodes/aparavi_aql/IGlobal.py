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

Reads configuration (or, with no server URL and no password of the node's own, its Aparavi connection) and creates
the AqlClient HTTP client for Aparavi REST API access.
"""

from __future__ import annotations

from rocketlib import IGlobalBase

from ai.common.utils import refuse_key_in_clear

from .aql_client import AqlClient

#: The credential type a node with no server URL and no password asks the server for (services.json "credentials")
CONNECTION_TYPE = 'aparavi'


class IGlobal(IGlobalBase):
    """Global state for aparavi_aql.

    Manages the shared AqlClient instance and configuration values
    that are shared across all pipeline instances.
    """

    client: AqlClient | None = None

    def beginGlobal(self) -> None:
        """Initialize the Aparavi HTTP client from node configuration, or from its Aparavi connection.

        A node with neither a server URL nor a password runs on its Aparavi connection: the connection's server and
        login, held in this instance's client. A node with a password and no URL is refused, as the resolver refused
        an empty URL before the connection mode existed.

        Raises:
            Exception: No URL beside a password, or (on a connection) no connection to be had, an unusable one, or a
                username of the node's own that is not the connection's. Never quotes the password.
            CleartextCredentialError: A password would go over plain http:// to a server that is not this machine.
        """
        cfg = self.config
        # Decided on the URL as stored, so every stored configuration starts as it did: an absent or empty URL was
        # the schema's refusal before the connection existed; a whitespace-only one passed it and still starts
        raw_url = str(cfg.url or '')
        url = raw_url.strip()
        user = cfg.user or ''
        password = cfg.password or ''
        on_connection = not raw_url and not password
        if on_connection:
            url, user, password = self._fetch_connection(user)
        elif not raw_url:
            raise Exception(
                'aparavi_aql: the Aparavi Server URL is required (leave the URL and the password empty to use an '
                'Aparavi connection)'
            )

        if password:
            # Every query carries the login as HTTP Basic auth, readable in transit on plain http://; refused before
            # the session holding it is built, an Aparavi server on this machine excepted
            refuse_key_in_clear(
                url,
                sender='This Aparavi connection' if on_connection else 'The Aparavi AQL node',
                secret='its password',
                field='Aparavi Server URL',
            )

        # Create the HTTP client
        self.client = AqlClient(url=url, user=user, password=password)

    def _fetch_connection(self, node_user: str) -> tuple:
        """
        The Aparavi connection's server URL, username and password, fetched from the server for this control.

        The login goes only to the connection's server. A username set on the node beside a connection must be the
        connection's: a different one is refused rather than either one silently winning.

        Args:
            node_user: The node's own username (may be empty).

        Returns:
            ``(url, user, password)``; the password as the connection holds it.

        Raises:
            Exception: No connection could be had (the server's words, and what to do), its URL is empty, or the
                node names another user.
        """
        try:
            fields = self.server.credentials(CONNECTION_TYPE).fields
        except Exception as e:
            raise Exception(
                f'aparavi_aql has no server URL or password of its own, and no Aparavi connection could be had ({e}); '
                'set its server URL, or choose a connection for this node in its settings, or add one under Settings '
                '> Agent Connections'
            ) from None
        url = str(fields.get('url') or '').strip()
        user = str(fields.get('user') or '')
        if not url:
            raise Exception("aparavi_aql: the Aparavi connection's server URL is empty")
        if node_user and node_user != user:
            raise Exception(
                "aparavi_aql runs on an Aparavi connection, so its login is the connection's; clear the node's "
                "Username, or set it to the connection's"
            )
        return url, user, str(fields.get('password') or '')

    def endGlobal(self) -> None:
        """Close and release the HTTP client."""
        if self.client is not None:
            self.client.close()
        self.client = None
