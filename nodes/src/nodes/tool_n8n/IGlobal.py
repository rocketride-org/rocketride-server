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
n8n tool node - global (shared) state.

The n8n instance URL, API key, TLS verification and webhook authentication are
the node's n8n connection's, held on the instance: the connection's credential
mode (``credentialMode``) is the webhook auth kind, and the mode's own fields
are its credential (header auth's header name and value, basic auth's user and
password, a bearer or JWT token). The run options (default workflow,
result mode and timeouts, payload mode, read-only) are each call's settings
(``IInstance._run_options``). Tool logic lives on IInstance via
@tool_function; pipeline lane handlers live there too (dual node).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Dict, Optional

from ai.common.utils import parse_bool
from rocketlib import IGlobalBase

from . import n8n_client

#: The credential type the node asks the server for (services.json "credentials")
CONNECTION_TYPE = 'n8n'

#: The connection's credential modes: the webhook auth kinds, each the mode of the same name
WEBHOOK_MODES = ('none', 'header', 'basic', 'bearer', 'jwt')


def _missing(value: Any) -> bool:
    """Whether a value is missing as the schema's ``required`` reads it: absent or empty (whitespace is a value)."""
    return value is None or value == ''


class IGlobal(IGlobalBase):
    """Global state for tool_n8n: one caller's HTTP session to n8n, built once and closed in endGlobal."""

    base_url: str = ''
    api_key: str = ''
    webhook_auth: Optional[Dict[str, str]] = None
    #: Whether every request verifies the server's TLS certificate (the connection's field)
    verify_tls: bool = True
    #: The caller's one ``requests.Session``; the key and webhook auth ride each call as headers
    http: Any = None

    def beginGlobal(self) -> None:
        """Fetch the node's n8n connection, hold its URL and credentials here, and open the caller's HTTP session.

        Raises:
            ValueError: No connection could be had, its URL is empty, it states no webhook auth this node knows, or
                it lacks the webhook credential its auth sends. Never quotes a credential.
            ConfigError: The stored config does not fit the schema (a setting it no longer declares among them).
        """
        # The node's config is resolved first: one its schema refuses stops the start before anything is fetched
        _ = self.config

        # The URL, API key and webhook authentication of the node's n8n connection, held on this instance.
        # NOTE: deliberately NOT validated via validate_public_url: n8n is commonly self-hosted on localhost or a
        # private IP, which that SSRF guard rejects. Like the database / vector-store nodes, the host is accepted
        # as given; SSRF is contained at the tool face instead (IInstance).
        fields = self._fetch_connection()
        self.base_url = str(fields.get('url') or '').strip().rstrip('/')
        if not self.base_url:
            raise ValueError("tool_n8n: the n8n connection's URL is empty")
        self.api_key = str(fields.get('apikey') or '').strip()
        self.webhook_auth = self._build_webhook_auth(fields)

        # TLS verification is the connection's: the pipeline cannot turn it off for the connection's credentials,
        # and a call cannot either. Fail safe: only a false value turns it off; an absent, None or unreadable one
        # verifies
        self.verify_tls = parse_bool(fields.get('verifyTls'), default=True)

        # One HTTP session for every call this caller makes, to the API and the webhooks alike
        self.http = n8n_client.open_http_session()

    def _fetch_connection(self) -> Mapping:
        """
        The n8n connection's fields, fetched from the server for this control.

        Returns:
            The connection's fields: ``url``, the optional ``apikey`` and ``verifyTls``, its ``credentialMode`` (the
            webhook auth) and that mode's own fields (``webhookHeaderName`` and ``webhookHeaderValue``,
            ``webhookUser`` and ``webhookPassword``, or ``webhookToken``). Its credentials go only to its ``url``.

        Raises:
            ValueError: No connection could be had: the server's words, and what to do. Never quotes a credential.
        """
        try:
            return self.server.credentials(CONNECTION_TYPE).fields
        except Exception as e:
            raise ValueError(
                f'tool_n8n signs in with an n8n connection, but none could be had ({e}); choose a connection for '
                'this node in its settings, or add one under Settings > Agent Connections'
            ) from None

    @staticmethod
    def _build_webhook_auth(connection: Mapping) -> Optional[Dict[str, str]]:
        """
        Assemble the per-webhook auth dict (separate from the REST API key) from the connection's credential mode.

        Args:
            connection: The n8n connection's fields: its ``credentialMode`` names the webhook auth kind, and that
                mode's own fields are the credential sent.

        Returns:
            The auth dict ``n8n_client`` sends, or None for no webhook auth.

        Raises:
            ValueError: The connection states no webhook auth this node knows, its header name or token is blank,
                or it lacks the credential its auth sends; the message names the field, never the value.
        """
        kind = connection.get('credentialMode')
        if kind not in WEBHOOK_MODES:
            raise ValueError(
                'tool_n8n: the n8n connection states no webhook auth this node knows (its credentialMode is not one '
                f'of {", ".join(WEBHOOK_MODES)}); choose one in the connection (Settings > Agent Connections)'
            )
        # The server refuses a connection missing a field its mode requires but lets a
        # whitespace-only one through; refuse it here so the failure names the
        # field instead of surfacing as an invalid header or a bare "Bearer ".
        if kind == 'header':
            name = str(connection.get('webhookHeaderName') or '').strip()
            if not name:
                raise ValueError("tool_n8n: the n8n connection's webhookHeaderName must not be blank")
            value = connection.get('webhookHeaderValue')
            if _missing(value):
                raise ValueError(
                    "tool_n8n: the n8n connection's webhookHeaderValue is required for Webhook auth = Header auth"
                )
            return {'type': 'header', 'name': name, 'value': str(value)}
        if kind == 'basic':
            user = connection.get('webhookUser')
            if _missing(user):
                raise ValueError("tool_n8n: the n8n connection's webhookUser is required for Webhook auth = Basic auth")
            return {'type': 'basic', 'user': str(user), 'password': str(connection.get('webhookPassword') or '')}
        if kind in ('bearer', 'jwt'):
            token = str(connection.get('webhookToken') or '').strip()
            if not token:
                raise ValueError("tool_n8n: the n8n connection's webhookToken must not be blank")
            return {'type': kind, 'value': token}
        return None

    def endGlobal(self) -> None:
        """Close the caller's HTTP session and drop the credentials."""
        http, self.http = self.http, None
        if http is not None:
            http.close()
        self.api_key = ''
        self.webhook_auth = None
