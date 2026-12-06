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
Pipedrive tool node - global (shared) state.

Reads the API token and the company domain from the resolved node config.
With no API token, the node runs on its Pipedrive connection instead: its
service declares the ``pipedrive`` credential for a node whose ``apiToken`` is
empty, and the egress proxy writes the connection's token into each request.
The read-only gate, the published tool groups and the raw-request switch
are each call's settings (``PipedriveToolsBase._options``).
"""

from __future__ import annotations

from typing import Any

from rocketlib import IGlobalBase

from .pipedrive_client import (
    API_V1,
    API_V2,
    BASE_URL,
    BASE_URL_V2,
    ConnectionRoute,
    base_url_for,
    base_url_v2_for,
)


class IGlobal(IGlobalBase):
    """Global state for tool_pipedrive: the account token (or the connection's route) and its API bases."""

    #: The node's API token, or a ConnectionRoute (no secret, ``''`` as text) on the connection.
    token: str = ''
    company_domain: str = ''
    base_url: str = BASE_URL
    #: Search tools only - Pipedrive retired the v1 search routes.
    base_url_v2: str = BASE_URL_V2
    #: The control's ``requests`` session at the egress proxy, on the connection only.
    session: Any = None

    def beginGlobal(self) -> None:
        # The resolved config: the token a secret (a ${ROCKETRIDE_PIPEDRIVE_TOKEN}
        # reference resolved per call); empty, the node runs on its connection
        cfg = self.config
        self.token = str(cfg.apiToken or '').strip()
        self.company_domain = str(cfg.companyDomain or '').strip()
        self.base_url = base_url_for(self.company_domain)
        self.base_url_v2 = base_url_v2_for(self.company_domain)

        if not self.token:
            self._begin_on_connection()

    def _begin_on_connection(self) -> None:
        """Build the control's session on the node's Pipedrive connection (``apiToken`` empty).

        The connection names the company host (its ``company`` field), so the node's own
        ``companyDomain`` is not read in this mode.

        Raises:
            GatewayError: This engine has no egress proxy, or the node was given no connection.
        """
        # Imported here: the stubbed unit suite imports this module without the engine's packages
        from ai.egress.sdk import sdk_requests_session

        # The connection's URL and label at the proxy; no token is in either
        credential = self.server.credential()
        root = credential.url.rstrip('/')
        self.base_url = root + API_V1
        self.base_url_v2 = root + API_V2
        # The session sends to the proxy's origin only, adds the label and the engine's
        # token to each request, and raises the proxy's own refusal in its words
        self.session = sdk_requests_session(credential)
        self.token = ConnectionRoute(self.session)

    def endGlobal(self) -> None:
        session, self.session = self.session, None
        if session is not None:
            session.close()
        self.token = ''
        self.company_domain = ''
        self.base_url = BASE_URL
        self.base_url_v2 = BASE_URL_V2
