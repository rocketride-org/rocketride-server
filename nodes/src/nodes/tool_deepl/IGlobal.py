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
DeepL tool node - global (shared) state.

Holds the control's HTTP client, built from the key of the node's DeepL
connection, on the API of the connection's region (DeepL API Pro at
api.deepl.com, or DeepL API Free at api-free.deepl.com). Tool logic lives on
IInstance via @tool_function.
"""

from __future__ import annotations

from typing import Optional

import httpx

from rocketlib import IGlobalBase

#: DeepL's API for each region of the deepl type; Pro is the default.
DEEPL_API_URLS = {'pro': 'https://api.deepl.com', 'free': 'https://api-free.deepl.com'}


class IGlobal(IGlobalBase):
    """
    Global state for tool_deepl: the HTTP client on the key of the node's ``deepl`` connection.

    targetLang, formality and modelType are per-call parameters the instance
    reads from its settings: an argument wins, the setting is the fallback (a
    cleared targetLang falls back to EN-US, a cleared formality or modelType
    omits the parameter).
    """

    client: Optional[httpx.Client] = None

    def beginGlobal(self) -> None:
        """Fetch the node's DeepL connection and build the control's HTTP client from its key and region."""
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies
        from ai.common.utils.outbound import httpx_kwargs

        creds = self.server.credentials('deepl')
        base_url = DEEPL_API_URLS.get(creds.fields.get('region'), DEEPL_API_URLS['pro'])
        self.client = httpx.Client(
            **httpx_kwargs(),
            cookies=no_cookies(),
            base_url=base_url,
            headers={'Authorization': f'DeepL-Auth-Key {creds.fields["apikey"]}'},
        )

    def endGlobal(self) -> None:
        """Close the control's HTTP client and let it go."""
        client, self.client = self.client, None
        if client is not None:
            client.close()
