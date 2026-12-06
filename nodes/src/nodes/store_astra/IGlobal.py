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

# ------------------------------------------------------------------------------
# This class controls the data shared between all threads for the task
# ------------------------------------------------------------------------------
from typing import Any, Dict, Mapping, Tuple

from ai.common.store import StoreGlobalBase


class IGlobal(StoreGlobalBase):
    """
    The control's client to the egress proxy, and its stores.

    The node holds no endpoint and no token: its service declares an
    ``astra`` credential, so the server resolves the connection its caller's
    levels chose, and the node reaches the Data API through the egress proxy,
    which sends each request to the connection's endpoint with its
    application token written in. The collection is a per-call parameter: the
    grant is every collection the connection lists, and the proxy judges each
    request's. One httpx client per control, built in ``beginGlobal`` and
    shared by every store this control opens.
    """

    serverName: str = 'astra'

    # The proxy's URL for the connection; empty outside beginGlobal..endGlobal
    endpoint: str = ''

    # The control's httpx client, aimed at the egress proxy; None outside beginGlobal..endGlobal
    http: Any = None

    def beginGlobal(self) -> None:
        """Start the store cache and build the control's client to the proxy."""
        super().beginGlobal()
        self.endpoint, self.http = self._connect()

    def _connect(self) -> Tuple[str, Any]:
        """
        Build the httpx client every store's astrapy handles send through, aimed at the egress proxy.

        astrapy builds an ``httpx.Client`` of its own for every handle and
        takes no client from its caller; its clients keep ``trust_env`` on,
        so the engine's ``HTTPS_PROXY`` would carry a request around the
        proxy's hooks. Each store puts this client in their place
        (``astra_db._through_proxy``): ``auth`` adds the node's label and the
        engine's token to each request, the request hook strips them from any
        request that leaves the proxy's origin, ``verify`` is the hop's TLS
        setting and ``trust_env`` is off. No timeout of its own: astrapy sends
        its own with every request, as it did before the proxy.

        The response hook names the proxy's own refusals (a collection the
        connection does not list, a request its type does not allow) in the
        error the node reports, in place of astrapy's bare HTTP status.

        Returns:
            ``(the proxy's URL for the connection, the client)``.

        Raises:
            GatewayError: This engine has no egress proxy, or the control has no connection.
        """
        # Imported here, as the driver is: the egress hooks are part of the
        # engine's own process, and nothing here is needed before a run starts
        from ai.egress.sdk import sdk_http_client

        credential = self.server.credential()
        client = sdk_http_client(credential)
        client.event_hooks = {**client.event_hooks, 'response': [_name_refusal]}
        return credential.url, client

    def _open_store(self, logical_type: str, config: Mapping, bag: Dict[str, Any]):
        """Return the driver's Store on the control's client, imported lazily so the validator path never loads the driver."""
        from .astra_db import Store

        return Store(logical_type, config, bag, self.endpoint, self.http)

    def endGlobal(self) -> None:
        """Drop every cached store, then close the control's client."""
        super().endGlobal()
        client, self.http, self.endpoint = self.http, None, ''
        if client is not None:
            try:
                client.close()
            except Exception:
                # A client that will not close cleanly is still let go
                pass


def _name_refusal(response: Any) -> None:
    """
    Raise the egress proxy's own reason when it, not Astra, refused a request.

    An httpx response hook. A refusal is the proxy's (``x-rr-proxy:
    refused``); its sentence names the connection's type and what was
    refused, never a token, a label or a value, so it may be shown. Any other
    response, Astra's own errors included, goes on to astrapy unchanged.

    Args:
        response: The response, its body not yet read.

    Raises:
        RuntimeError: The proxy refused the request.
    """
    from ai.egress.client import REFUSED_HEADER, proxy_refusal

    if response.headers.get(REFUSED_HEADER) != 'refused':
        return
    response.read()
    raise RuntimeError(f'Astra DB request refused by the egress proxy: {proxy_refusal(response)}')
