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

The node holds no key: its service declares a ``twelvelabs`` credential, so
the server resolves the connection the caller's levels chose, and the client
reaches TwelveLabs through the egress proxy, which writes the connection's
key into each request.

The client is the SDK's ``BaseClient``, not its ``TwelveLabs`` wrapper: the
wrapper puts the ``TWELVELABS_BASE_URL`` environment variable in place of an
explicit base URL (twelvelabs 1.3.8, client.py:38-39), which would send the
node's requests around its connection. ``BaseClient`` reads no environment, and
the node needs nothing the wrapper adds (the driver calls ``assets`` and
``analyze`` only), so the node reads no environment variable at all.
"""

import os
from typing import Any

from rocketlib import IGlobalBase

from ai.egress.client import PLACEHOLDER_KEY
from ai.egress.sdk import sdk_http_client

#: Each request's timeout: the SDK's own default, 600 s, which it reads off an injected client
#: (base_client.py: httpx_client.timeout.read) and sends with every request (core/http_client.py).
REQUEST_TIMEOUT = 600.0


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
        Build the control's TwelveLabs client on the node's connection at the egress proxy.

        Raises:
            GatewayError: This engine has no egress proxy, or the node has no connection.
        """
        # install requirements
        from depends import depends  # type: ignore

        requirements = os.path.join(os.path.dirname(os.path.realpath(__file__)), 'requirements.txt')
        depends(requirements)

        # The base client, never the wrapper, which reads TWELVELABS_BASE_URL (see the module docstring)
        from twelvelabs.base_client import BaseClient

        # The connection's URL and label at the proxy; no key is in either
        credential = self.server.credential()

        # The SDK sends through the proxy's httpx client with the placeholder key,
        # which the proxy replaces with the connection's; the URL ends with the
        # type's clientBase, /v1.3, the SDK's own API base
        self._http_client = sdk_http_client(credential, timeout=REQUEST_TIMEOUT)
        self.client = BaseClient(api_key=PLACEHOLDER_KEY, base_url=credential.url, httpx_client=self._http_client)

    def endGlobal(self) -> None:
        """
        Close the client's HTTP client and let the client go.
        """
        self.client = None
        http_client, self._http_client = self._http_client, None
        if http_client is not None:
            http_client.close()
