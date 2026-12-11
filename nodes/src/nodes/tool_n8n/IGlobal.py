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

Reads the n8n instance URL, API key, webhook auth (the credential set its
selector picks) and TLS verification from the resolved node config. Signing in
with an n8n connection (``authMode`` "connection"), the URL, API key and webhook
credential are the connection's instead, held on the instance; the webhook auth
mode, its header name and TLS verification stay the node's. The run options
(default workflow, result mode and timeouts, payload mode, read-only) are each
call's settings (``IInstance._run_options``). Tool logic lives on IInstance via
@tool_function; pipeline lane handlers live there too (dual node).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Dict, Optional

from rocketlib import ConfigError, IGlobalBase

from ai.common.utils import refuse_key_in_clear, refuse_url_userinfo

from . import n8n_client

DEFAULT_BASE_URL = 'http://localhost:5678'

#: The credential type the connection mode asks the server for (services.json "credentials")
CONNECTION_TYPE = 'n8n'

#: Each webhook auth kind's credential fields, named alike on the node and on the connection
_WEBHOOK_FIELDS = {
    'header': ('webhookHeaderValue',),
    'basic': ('webhookUser', 'webhookPassword'),
    'bearer': ('webhookToken',),
    'jwt': ('webhookToken',),
}

#: The webhook credential each kind cannot do without, which the schema required before the connection mode existed
_WEBHOOK_REQUIRED = {
    'header': 'webhookHeaderValue',
    'basic': 'webhookUser',
    'bearer': 'webhookToken',
    'jwt': 'webhookToken',
}


def _missing(value: Any) -> bool:
    """Whether a value is missing as the schema's ``required`` reads it: absent or empty (whitespace is a value)."""
    return value is None or value == ''


class IGlobal(IGlobalBase):
    """Global state for tool_n8n: one caller's HTTP session to n8n, built once and closed in endGlobal."""

    base_url: str = DEFAULT_BASE_URL
    api_key: str = ''
    webhook_auth: Optional[Dict[str, str]] = None
    #: Whether every request verifies the server's TLS certificate (the node's setting)
    verify_tls: bool = True
    #: The caller's one ``requests.Session``; the key and webhook auth ride each call as headers
    http: Any = None

    def beginGlobal(self) -> None:
        # The resolved config: the selected webhook auth's credential flattened
        # beside the shared leaves, every value typed by the schema, no
        # process-env fallback
        cfg = self.config

        # Where the URL and credentials come from: the root setting authMode, "settings" by default, so a stored
        # configuration with none runs on its own settings exactly as before the connection mode existed
        on_connection = cfg.authMode == 'connection'
        if on_connection:
            # The URL, API key and webhook credential of the node's n8n connection, held on this instance. The
            # node's own base URL is not used: it has a default, so it cannot be required empty
            self._refuse_own_credentials_beside_connection(cfg)
            fields = self._fetch_connection()
            self.base_url = str(fields.get('url') or '').strip().rstrip('/')
            if not self.base_url:
                raise ValueError("tool_n8n: the n8n connection's URL is empty")
            self.api_key = str(fields.get('apikey') or '').strip()
            self.webhook_auth = self._build_webhook_auth(cfg, fields)
        else:
            # The webhook credential the selected kind needs: no longer `required` in the schema (the connection
            # mode holds none of its own), so refused here in the schema's own words, before anything else, as the
            # schema refused it
            self._require_own_webhook_credential(cfg)

            # NOTE: deliberately NOT validated via validate_public_url: n8n is
            # commonly self-hosted on localhost / a private IP, which that SSRF guard
            # rejects. Like the database / vector-store nodes, we accept the user's
            # host as-is. SSRF is contained at the tool face instead (IInstance).
            # The schema's minLength counts whitespace, so a blank or bare '/' value
            # passes it and would only fail on the first tool call: refuse it here.
            self.base_url = cfg.baseUrl.strip().rstrip('/')
            if not self.base_url:
                raise ValueError('tool_n8n: baseUrl must not be blank')
            self.api_key = str(cfg.apiKey or '').strip()
            self.webhook_auth = self._build_webhook_auth(cfg)

        # A login written into the URL (https://user:pass@host) would be sent as Basic auth and printed wherever the
        # URL is (an unreachable or 404 message, an execution's link): refused before either, on either path
        refuse_url_userinfo(
            self.base_url,
            sender='This n8n connection' if on_connection else 'The n8n node',
            field='URL' if on_connection else 'base URL',
        )

        # TLS verification is the node's setting, not a param: a call cannot turn it off. Fail safe:
        # only an explicit false turns it off; an absent or None value (a config the schema's default
        # did not fill) verifies
        self.verify_tls = cfg.verifyTls is not False

        # A key, password or token crossing a network unencrypted is refused before anything is sent; an n8n on
        # this machine (how the node is run in development) is excepted: the rule every node keeps, on the
        # connection's URL as on the node's own base URL
        secret = self._secret_sent(self.api_key, self.webhook_auth)
        if secret:
            refuse_key_in_clear(
                self.base_url,
                sender='This n8n connection' if on_connection else 'The n8n node',
                secret=secret,
                field='URL' if on_connection else 'base URL',
            )

        # One HTTP session for every call this caller makes, to the API and the webhooks alike
        self.http = n8n_client.open_http_session()

    def _fetch_connection(self) -> Mapping:
        """
        The n8n connection's fields, fetched from the server for this control.

        Returns:
            The connection's fields: ``url``, and the optional ``apikey``, ``webhookUser``, ``webhookPassword``,
            ``webhookHeaderValue`` and ``webhookToken``. Its credentials go only to its ``url``.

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
    def _refuse_own_credentials_beside_connection(cfg: Mapping) -> None:
        """
        Refuse an API key or webhook credential of the node's own on a node that signs in with a connection.

        The connection's credentials go only to the connection's URL, and a credential of the node's own beside them
        would leave unclear which one is sent where: refused rather than either one silently winning. The refusal
        names the setting, never its value.

        Args:
            cfg: The node's resolved config (the selected webhook auth's fields flattened beside the shared leaves).

        Raises:
            ValueError: The node's API key, or a credential of its selected webhook auth kind, is set.
        """
        names = ('apiKey', *_WEBHOOK_FIELDS.get(cfg['webhookAuth'], ()))
        for name in names:
            if str(cfg.get(name) or '').strip():
                raise ValueError(
                    f'tool_n8n signs in with an n8n connection, so its own {name} must be empty; clear it, or set '
                    'Sign in with to these settings'
                )

    @staticmethod
    def _require_own_webhook_credential(cfg: Mapping) -> None:
        """
        Refuse, in the schema's words, a selected webhook auth kind with no credential of the node's own.

        Args:
            cfg: The node's resolved config.

        Raises:
            ConfigError: The credential the selected kind needs is absent or empty, named by its config path
                (``"bearer.webhookToken" is required``), as the schema named it when it required the field.
        """
        kind = cfg['webhookAuth']
        name = _WEBHOOK_REQUIRED.get(kind)
        if name and _missing(cfg.get(name)):
            raise ConfigError(f'"{kind}.{name}" is required')

    @staticmethod
    def _build_webhook_auth(cfg: Mapping, connection: Optional[Mapping] = None) -> Optional[Dict[str, str]]:
        """
        Assemble the per-webhook auth dict (separate from the REST API key) from the active branch.

        Args:
            cfg: The node's resolved config: the auth kind and the header name are always the node's.
            connection: The n8n connection's fields, whose credential is sent in the connection mode; None reads
                the node's own (present: ``_require_own_webhook_credential`` ran first).

        Returns:
            The auth dict ``n8n_client`` sends, or None for no webhook auth.

        Raises:
            ValueError: The header name or token is blank, or the connection lacks the credential the selected kind
                sends; the message names the field, never the value.
        """
        kind = cfg['webhookAuth']
        source = cfg if connection is None else connection
        # Where a missing credential is to be set, for the refusal
        owner = '' if connection is None else "the n8n connection's "
        # The schema's `required` refuses a missing or empty header name but lets a
        # whitespace-only one through; refuse it here so the failure names the
        # field instead of surfacing as an invalid header or a bare "Bearer ".
        if kind == 'header':
            name = cfg['webhookHeaderName'].strip()
            if not name:
                raise ValueError('tool_n8n: webhookHeaderName must not be blank')
            value = source.get('webhookHeaderValue')
            if _missing(value):
                raise ValueError(f'tool_n8n: {owner}webhookHeaderValue is required for Webhook auth = Header auth')
            return {'type': 'header', 'name': name, 'value': str(value)}
        if kind == 'basic':
            user = source.get('webhookUser')
            if _missing(user):
                raise ValueError(f'tool_n8n: {owner}webhookUser is required for Webhook auth = Basic auth')
            return {'type': 'basic', 'user': str(user), 'password': str(source.get('webhookPassword') or '')}
        if kind in ('bearer', 'jwt'):
            token = str(source.get('webhookToken') or '').strip()
            if not token:
                raise ValueError(f'tool_n8n: {owner}webhookToken must not be blank')
            return {'type': kind, 'value': token}
        return None

    @staticmethod
    def _secret_sent(api_key: str, webhook_auth: Optional[Dict[str, str]]) -> str:
        """
        Name what the node would send to its base URL, for the clear-text refusal.

        Args:
            api_key: The REST API key, or '' when none is set.
            webhook_auth: The webhook auth ``_build_webhook_auth`` assembled, or None.

        Returns:
            ``'its API key'``, the webhook credential the selected auth sends (``'its webhook token'``, ...), both
            joined, or '' when the node sends no credential.
        """
        secrets = []
        if api_key:
            secrets.append('its API key')
        auth = webhook_auth or {}
        kind = auth.get('type')
        if kind == 'header' and auth.get('value'):
            secrets.append('its webhook header value')
        elif kind == 'basic' and auth.get('password'):
            secrets.append('its webhook password')
        elif kind in ('bearer', 'jwt') and auth.get('value'):
            secrets.append('its webhook token')
        return ' and '.join(secrets)

    def endGlobal(self) -> None:
        """Close the caller's HTTP session and drop the credentials."""
        http, self.http = self.http, None
        if http is not None:
            http.close()
        self.api_key = ''
        self.webhook_auth = None
