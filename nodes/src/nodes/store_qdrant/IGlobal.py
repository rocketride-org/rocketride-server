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

# How long one request to Qdrant may take, in seconds
REQUEST_TIMEOUT = 60


class IGlobal(StoreGlobalBase):
    """The Qdrant client of one caller, built from the node's ``qdrant`` connection, and the stores on it."""

    serverName: str = 'qdrant'

    CREDENTIAL_TYPE = 'qdrant'

    # Its connection lists the collections it may reach, and a call names one
    CREDENTIAL_TARGET = 'collection'

    def _build_client(self, creds: Any) -> Any:
        """Build the Qdrant client from the connection's URL, its key if it has one, and its CA if it names one."""
        # deferred: engine-path imports; a client one caller shares keeps no cookies, and trusts the usual
        # roots, the server's outbound CA and the connection's own CA
        from ai.common.utils import no_cookies, refuse_key_in_clear
        from ai.common.utils.outbound import connection_httpx_kwargs

        from .qdrant import QdrantClient

        url = str(creds.fields['url'])
        key = str(creds.fields.get('apikey') or '').strip() or None
        if key:
            # The SDK only warns; a key crossing a network unencrypted is refused, a Qdrant on this machine
            # (how the node is run in development) excepted: the rule every node keeps
            refuse_key_in_clear(url, sender='This Qdrant connection', secret='its API key')
        ca = str(creds.fields.get('caCertificate') or '').strip()
        return QdrantClient(
            url=url,
            api_key=key,
            prefer_grpc=False,
            timeout=REQUEST_TIMEOUT,
            # qdrant_client passes what it does not take itself to httpx: nothing from the engine's environment,
            # the operator's outbound proxy, and the usual roots with the operator's CA and the connection's own
            # beside them, as every other converted node builds its client
            **connection_httpx_kwargs(ca, base='certifi', pinned=True),
            cookies=no_cookies(),
            # The SDK's version check runs on a thread of its own with a bare httpx.get, which follows the
            # environment's proxy and sends the connection's API key with it; the node never needs the check
            check_compatibility=False,
        )

    def _open_store(self, logical_type: str, config: Mapping, bag: Dict[str, Any], client: Any = None):
        """Return the driver's Store on the caller's client."""
        from .qdrant import Store

        return Store(logical_type, config, bag, client)
