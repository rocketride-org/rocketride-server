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
        from .qdrant import QdrantClient

        ca = str(creds.fields.get('caCertificate') or '').strip()
        return QdrantClient(
            url=creds.fields['url'],
            api_key=creds.fields.get('apikey') or None,
            prefer_grpc=False,
            timeout=REQUEST_TIMEOUT,
            verify=_ca_context(ca) if ca else True,
        )

    def _open_store(self, logical_type: str, config: Mapping, bag: Dict[str, Any], client: Any = None):
        """Return the driver's Store on the caller's client."""
        from .qdrant import Store

        return Store(logical_type, config, bag, client)


def _ca_context(ca: str) -> Any:
    """
    The connection's own CA as httpx takes one in memory: an SSL context to check the server against.

    The usual roots are loaded first and the connection's CA added beside
    them, which is what the field promises: ``create_default_context(cadata=...)``
    would load that CA INSTEAD of the roots, so a server with a public
    certificate would stop verifying as soon as a private CA was saved.
    """
    import ssl

    import certifi

    context = ssl.create_default_context(cafile=certifi.where())
    context.load_verify_locations(cadata=ca)
    return context
