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
from typing import Any, Dict, Mapping

from ai.common.store import StoreGlobalBase


class IGlobal(StoreGlobalBase):
    """
    The control's Chroma client and its stores.

    The node holds no address and no key: its service declares a ``chroma``
    credential, so the server resolves the connection its caller's levels
    chose, and the node reaches Chroma through the egress proxy, which sends
    each request to the connection's URL with its token written in. One
    client per control, opened by the first store the control opens (opening
    asks the server for its identity, the tenant and the database, so a
    failure is that call's, as before) and shared by every store after it;
    ``endGlobal`` closes it.
    """

    serverName: str = 'chroma'

    # The control's client, aimed at the egress proxy; None until a store opens it and after endGlobal
    client: Any = None

    def _open_store(self, logical_type: str, config: Mapping, bag: Dict[str, Any]):
        """
        Return the driver's Store on the control's client, opening the client on first use.

        Imported lazily, so the validator path never loads the driver. The
        store cache's lock is held here (``store_for``), so two calls never
        open two clients. The tenant and the database are configuration,
        never a call's parameter: every call names the ones the client opened.

        Raises:
            GatewayError: This engine has no egress proxy, or the control has no connection.
            Exception: The client did not open, naming why (``client.connect``).
        """
        from .chroma import Store

        if self.client is None:
            from .client import connect

            self.client = connect(self.server.credential(), config['tenant'], config['database'])
        return Store(logical_type, config, bag, self.client)

    def endGlobal(self) -> None:
        """Drop every cached store, then close the control's client."""
        super().endGlobal()
        client, self.client = self.client, None
        if client is not None:
            try:
                client.close()
            except Exception:
                # A client that will not close cleanly is still let go
                pass
