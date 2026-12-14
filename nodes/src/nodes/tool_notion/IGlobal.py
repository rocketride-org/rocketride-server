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
Notion tool node - global (shared) state.

Holds the control's HTTP client, built from the integration secret of the
node's Notion connection. Tool logic lives on IInstance via @tool_function.
"""

from __future__ import annotations

from typing import Optional

import httpx

from rocketlib import IGlobalBase

#: Notion's API (a path in notion_client is ``/search``, not ``/v1/search``).
NOTION_API_URL = 'https://api.notion.com/v1'


class IGlobal(IGlobalBase):
    """Global state for tool_notion: the HTTP client on the secret of the node's ``notion`` connection."""

    client: Optional[httpx.Client] = None

    def beginGlobal(self) -> None:
        """Fetch the node's Notion connection and build the control's HTTP client from its secret."""
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies
        from ai.common.utils.outbound import httpx_kwargs

        creds = self.server.credentials('notion')
        self.client = httpx.Client(
            **httpx_kwargs(),
            cookies=no_cookies(),
            base_url=NOTION_API_URL,
            headers={'Authorization': f'Bearer {creds.fields["apikey"]}'},
        )

    def endGlobal(self) -> None:
        """Close the control's HTTP client and let it go."""
        client, self.client = self.client, None
        if client is not None:
            client.close()
