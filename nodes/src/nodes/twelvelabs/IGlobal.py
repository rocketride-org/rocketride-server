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
TwelveLabs node - global (shared) state.

Builds the control's TwelveLabs client on its TwelveLabs connection once,
making it available to all instances (the instructions are per call).

The node fetches its key when the pipeline starts.

The client is the SDK's ``BaseClient``, not its ``TwelveLabs`` wrapper: the
wrapper puts the ``TWELVELABS_BASE_URL`` environment variable in place of an
explicit base URL (twelvelabs 1.3.8, client.py:38-39), which would send the
node's requests elsewhere than its connection names. ``BaseClient`` reads no
environment, and the node needs nothing the wrapper adds (the driver calls
``assets`` and ``analyze`` only), so the node reads no environment variable at all.
"""

import os
from typing import Any

import httpx
from rocketlib import IGlobalBase

#: Each request's timeout: the SDK's own default, 600 s, which it reads off an injected client
#: (base_client.py: httpx_client.timeout.read) and sends with every request (core/http_client.py).
REQUEST_TIMEOUT = 600.0

#: The API version path under the connection's custom endpoint (the SDK's own base ends with it).
API_VERSION_PATH = '/v1.3'


class IGlobal(IGlobalBase):
    """
    Global configuration for the TwelveLabs node: the control's client on its connection.
    """

    client: Any = None
    _http_client: Any = None

    def __init__(self) -> None:
        """
        Initialize the global configuration for the TwelveLabs node.
        """
        super().__init__()

    def beginGlobal(self) -> None:
        """
        Fetch the node's TwelveLabs connection and build the control's client from its key.

        The client goes to the connection's custom endpoint when it names one, else to
        the SDK's own TwelveLabs API. A custom endpoint's CA, when the connection names
        one, is trusted beside the usual roots.
        """
        # deferred: an engine-path import; a client one caller shares keeps no cookies
        from ai.common.utils import no_cookies, refuse_key_in_clear
        from ai.common.utils.outbound import connection_httpx_kwargs

        # install requirements
        from depends import depends  # type: ignore

        requirements = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'requirements.txt')
        depends(requirements)

        # The base client, never the wrapper, which reads TWELVELABS_BASE_URL (see the module docstring)
        from twelvelabs.base_client import BaseClient

        creds = self.server.credentials('twelvelabs')
        custom = str(creds.fields.get('customEndpoint') or '').strip().rstrip('/')
        base_url = custom + API_VERSION_PATH if custom else None
        # A custom endpoint's own CA; TwelveLabs' API holds a public certificate, so with none it is not used
        ca = str(creds.fields.get('caCertificate') or '').strip() if custom else ''
        key = creds.fields['apikey']
        if key and custom:
            # The key crossing a network unencrypted is refused before a client holds it; a server on this machine
            # (an emulator in development) is excepted: the rule every node keeps. The SDK's own API is https://
            refuse_key_in_clear(
                custom, sender='This TwelveLabs connection', secret='its API key', field='custom endpoint'
            )

        # certifi's roots, which httpx verified with before, with the server's outbound CA and the connection's
        # own beside them
        self._http_client = httpx.Client(
            **connection_httpx_kwargs(ca, base='certifi'), cookies=no_cookies(), timeout=REQUEST_TIMEOUT
        )
        self.client = BaseClient(api_key=key, base_url=base_url, httpx_client=self._http_client)

    def endGlobal(self) -> None:
        """
        Close the client's HTTP client and let the client go.
        """
        self.client = None
        http_client, self._http_client = self._http_client, None
        if http_client is not None:
            http_client.close()
