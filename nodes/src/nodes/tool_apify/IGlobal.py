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
Apify tool node - global (shared) state.

Creates the control's ApifyClient on its Apify connection. Tool logic lives
on IInstance via @tool_function, and so do the run bounds (max items, run
timeout, max cost): they are per-call parameters the instance reads from
``self.settings``.

The node holds no key: its service declares an ``apify`` credential, so the
server resolves the connection the caller's levels chose, and the client
reaches Apify through the egress proxy, which writes the connection's token
into each request.
"""

from __future__ import annotations

import os

from rocketlib import IGlobalBase

from ai.egress.client import PLACEHOLDER_KEY

from depends import depends

# apify_client is imported at module scope, so the requirements are installed
# before that happens. This module is only imported on the run path (config mode
# imports the validator alone), so the install never runs while a user is merely
# opening the node's settings panel.
depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

from apify_client import ApifyClient

from .egress_http import EgressHttpClient


class IGlobal(IGlobalBase):
    """Global state for tool_apify: the control's ApifyClient on its connection."""

    client: ApifyClient | None = None

    def beginGlobal(self) -> None:
        """
        Build the control's ApifyClient on the node's connection at the egress proxy.

        Raises:
            GatewayError: This engine has no egress proxy, or the node has no connection.
        """
        # The connection's URL and label at the proxy; no key is in either
        credential = self.server.credential()

        # The SDK's requests go through the proxy's httpx client with the
        # placeholder token, which the proxy replaces with the connection's.
        # The URL ends with the type's clientBase, /v2, which the SDK keeps
        # as the API version rather than adding another (to_api_base_url).
        self.client = ApifyClient.with_custom_http_client(
            token=PLACEHOLDER_KEY,
            api_url=credential.url,
            http_client=EgressHttpClient(credential),
        )

    def endGlobal(self) -> None:
        """Close the client's transport and let the client go."""
        client, self.client = self.client, None
        if client is not None:
            client.http_client.close()
