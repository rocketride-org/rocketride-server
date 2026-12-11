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
Google Sheets tool node global state backed by the shared Workspace lifecycle.

The service account and user modes build from the node's own settings, as every
Google Workspace service does. The connection mode (authType ``connection``)
holds no credential of its own: the node fetches its Google Sheets connection
(the ``google_sheets`` type), a service account's key, when the control starts,
holds it on this instance, and builds each tier's service from it as that
service account.
"""

from __future__ import annotations

import json
from typing import Mapping, Tuple

from ..google_client import _decode_blob
from ..IGlobal import GoogleToolGlobalBase
from .client import SERVICE

#: The credential type a node in connection mode asks the server for (services.sheets.json "credentials")
CONNECTION_TYPE = 'google_sheets'

#: The authentication type whose credential is the connection's (services.sheets.json "when")
CONNECTION_MODE = 'connection'

#: Google's token endpoint, for a connection's key that names none (Google's own key files name it; a hand-edited one
#: may not, and the SDK requires one)
GOOGLE_TOKEN_URI = 'https://oauth2.googleapis.com/token'


class IGlobal(GoogleToolGlobalBase):
    """Global state for Google Sheets: resolved access plus a Sheets v4 service per tier."""

    SERVICE = SERVICE
    SPEC_NAME = 'SHEETS'

    #: The connection's service account key (its JSON text), held on the instance in connection mode
    connection_key: str = ''

    def _after_begin(self, cfg: Mapping) -> None:
        """
        Fetch the connection in connection mode.

        Args:
            cfg: The control's resolved config.

        Raises:
            ValueError: In connection mode, no connection could be had (the server's words), or its key is empty
                or no JSON key file. Never quotes the key.
        """
        if cfg['authType'] == CONNECTION_MODE:
            self.connection_key = self._fetch_connection()

    def _credential(self, cfg: Mapping) -> Tuple[str, Mapping]:
        """
        The auth type and the settings each tier's service is built from.

        Args:
            cfg: The control's resolved config.

        Returns:
            In connection mode, a service account built from the connection's key alone: no subject is taken
            from the node, so the connection's account acts as itself. Otherwise the node's own settings.
        """
        if cfg['authType'] == CONNECTION_MODE:
            return 'service', {'serviceKey': self.connection_key}
        return super()._credential(cfg)

    def _fetch_connection(self) -> str:
        """
        The Google Sheets connection's service account key, fetched from the server for this control.

        Returns:
            The key as JSON text, with Google's token endpoint when it names none.

        Raises:
            ValueError: No connection could be had (the server's words, and what to do), or its key is empty or
                no JSON key file. Never quotes the key.
        """
        try:
            fields = self.server.credentials(CONNECTION_TYPE).fields
        except Exception as e:
            raise ValueError(
                f'Google Sheets signs in with a Google Sheets connection, and none could be had ({e}); choose a '
                'connection for this node in its settings, or add one under Settings > Agent Connections'
            ) from None
        text = str(fields.get('serviceAccountKey') or '').strip()
        if not text:
            raise ValueError("Google Sheets: the Google Sheets connection's service account key is empty")
        try:
            info = json.loads(_decode_blob(text))
        except ValueError:
            info = None
        if not isinstance(info, dict):
            # The parser's own message can quote the text it read: the key is never repeated
            raise ValueError(
                "Google Sheets: the Google Sheets connection's service account key is not a JSON key file "
                '(paste the whole file, as Google downloads it)'
            )
        # The SDK requires token_uri, which the connection's save check does not: Google's endpoint when it is absent
        if not info.get('token_uri'):
            info['token_uri'] = GOOGLE_TOKEN_URI
        return json.dumps(info)

    def endGlobal(self) -> None:
        """Close every service and transport, then let the connection's key go."""
        try:
            super().endGlobal()
        finally:
            self.connection_key = ''
