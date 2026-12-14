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
Bland AI tool node - global (shared) state.

Holds the control's HTTP client on its Bland AI connection and its tool
namespace. The call defaults (voice, maximum duration, recording, language)
are each call's: the instance builds its ``BlandDriver`` from its settings
over this client, which is built from the key of the node's ``bland``
connection.
"""

from __future__ import annotations

from typing import Any

import httpx

from rocketlib import IGlobalBase

#: Bland AI's API.
BLAND_API_URL = 'https://api.bland.ai/v1'


class IGlobal(IGlobalBase):
    """Global state for tool_bland_ai: the connection's HTTP client and the tool namespace."""

    client: Any = None
    server_name: str = ''

    def beginGlobal(self) -> None:
        """Fetch the node's Bland AI connection and build the control's HTTP client from its key."""
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies
        from ai.common.utils.outbound import httpx_kwargs

        self.server_name = self.config.serverName

        # Bland AI takes the key raw in the authorization header, with no Bearer
        creds = self.server.credentials('bland')
        self.client = httpx.Client(
            **httpx_kwargs(),
            cookies=no_cookies(),
            base_url=BLAND_API_URL,
            headers={'authorization': creds.fields['apikey']},
        )

    def endGlobal(self) -> None:
        """Close the control's HTTP client and let it go."""
        client, self.client = self.client, None
        self.server_name = ''
        if client is not None:
            client.close()
