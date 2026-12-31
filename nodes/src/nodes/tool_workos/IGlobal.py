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
WorkOS tool node - global (shared) state.

Fetches the node's ``workos`` Agent Connection once when the pipeline starts,
builds the control's shared ``httpx.Client`` against ``https://api.workos.com``
with the connection's API key, and wraps it in a ``WorkOSClient`` carrying the
node's guardrail settings (``readOnly``, ``organizations``, ``maxResults``).
"""

from __future__ import annotations

from typing import Optional

import httpx

from rocketlib import IGlobalBase

from .workos_client import (
    WORKOS_API_BASE,
    WorkOSClient,
    clamp_max_results,
    detect_environment,
    parse_organizations,
    validate_credential_value,
)

#: The credential type declared in services.json ("credentials.type").
CONNECTION_TYPE = 'workos'


class IGlobal(IGlobalBase):
    """Global state for tool_workos."""

    _http: Optional[httpx.Client] = None
    _workos: Optional[WorkOSClient] = None

    def beginGlobal(self) -> None:
        """Read node guardrails, fetch the WorkOS connection, and build the shared client.

        Raises:
            CredentialRefused: The server refused the WorkOS connection.
            ValueError: Missing/redacted credential fields or invalid guardrail settings.
        """
        # deferred: engine-path imports; keeps outbound proxy/CA and cookie policy consistent.
        from ai.common.utils import no_cookies
        from ai.common.utils.outbound import httpx_kwargs

        cfg = self.config
        read_only = cfg.get('readOnly') is not False
        allowed_orgs = parse_organizations(cfg.get('organizations'))
        max_results = clamp_max_results(cfg.get('maxResults'))

        fields = self.server.credentials(CONNECTION_TYPE).fields
        api_key = validate_credential_value('API key', str(fields.get('apiKey') or ''))
        client_id = validate_credential_value('Client ID', str(fields.get('clientId') or ''))

        http_client = httpx.Client(
            **httpx_kwargs(),
            cookies=no_cookies(),
            base_url=WORKOS_API_BASE,
            headers={'Authorization': f'Bearer {api_key}'},
        )
        self._http = http_client
        self._workos = WorkOSClient(
            client=http_client,
            environment=detect_environment(api_key),
            client_id=client_id,
            allowed_orgs=allowed_orgs,
            max_results=max_results,
            read_only=read_only,
        )

    def endGlobal(self) -> None:
        """Release the WorkOS wrapper and close the shared HTTP client."""
        http_client, self._http = self._http, None
        self._workos = None
        if http_client is not None:
            http_client.close()
