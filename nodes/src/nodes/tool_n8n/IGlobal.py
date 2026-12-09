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
selector picks) and TLS verification from the resolved node config. The run
options (default workflow, result mode and timeouts, payload mode, read-only)
are each call's settings (``IInstance._run_options``). Tool logic lives on
IInstance via @tool_function; pipeline lane handlers live there too (dual node).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Dict, Optional

from rocketlib import IGlobalBase

from ai.common.utils import refuse_key_in_clear

from . import n8n_client

DEFAULT_BASE_URL = 'http://localhost:5678'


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
        # beside the shared leaves, every value typed by the schema. The
        # credentials arrive as ${ROCKETRIDE_N8N_*} references resolved per call,
        # no process-env fallback.
        cfg = self.config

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

        # TLS verification is the node's setting, not a param: a call cannot turn it off. Fail safe:
        # only an explicit false turns it off; an absent or None value (a config the schema's default
        # did not fill) verifies
        self.verify_tls = cfg.verifyTls is not False

        # A key, password or token crossing a network unencrypted is refused before anything is sent; an n8n on
        # this machine (how the node is run in development) is excepted: the rule every node keeps
        secret = self._secret_sent(self.api_key, self.webhook_auth)
        if secret:
            refuse_key_in_clear(self.base_url, sender='The n8n node', secret=secret, field='base URL')

        # One HTTP session for every call this caller makes, to the API and the webhooks alike
        self.http = n8n_client.open_http_session()

    @staticmethod
    def _build_webhook_auth(cfg: Mapping) -> Optional[Dict[str, str]]:
        """Assemble the per-webhook auth dict (separate from the REST API key) from the active branch."""
        kind = cfg['webhookAuth']
        # The schema's `required` refuses a missing or empty value but lets a
        # whitespace-only one through; refuse it here so the failure names the
        # field instead of surfacing as an invalid header or a bare "Bearer ".
        if kind == 'header':
            name = cfg['webhookHeaderName'].strip()
            if not name:
                raise ValueError('tool_n8n: webhookHeaderName must not be blank')
            return {'type': 'header', 'name': name, 'value': str(cfg['webhookHeaderValue'])}
        if kind == 'basic':
            return {'type': 'basic', 'user': str(cfg['webhookUser']), 'password': str(cfg.get('webhookPassword') or '')}
        if kind in ('bearer', 'jwt'):
            token = str(cfg['webhookToken']).strip()
            if not token:
                raise ValueError('tool_n8n: webhookToken must not be blank')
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
