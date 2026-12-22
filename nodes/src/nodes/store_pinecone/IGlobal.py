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
    """The Pinecone client of one caller, built from the node's ``pinecone`` connection, and the stores on it."""

    serverName: str = 'pinecone'

    CREDENTIAL_TYPE = 'pinecone'

    # Its service scopes the collection: a call names one, which its connection must allow
    SCOPED_SETTINGS = ('collection',)

    def _build_client(self, creds: Any) -> Any:
        """Refuse a blank key, then build the caller's one Pinecone client from the connection's key; the base closes it at the end.

        Raises:
            ValueError: The connection's key is blank; no Pinecone client is built with it.
        """
        # A blank key would reach the SDK constructor, whose own complaint does
        # not say where the key comes from; refuse it here, before any client exists
        key = str(creds.fields.get('apikey') or '').strip()
        if not key:
            raise ValueError('Pinecone: no API key: check the connection chosen for this node in Agent Connections')

        from .pinecone import Pinecone

        return Pinecone(api_key=key)

    def _open_store(self, logical_type: str, config: Mapping, bag: Dict[str, Any], client: Any = None):
        """Return the driver's Store on the caller's client, imported lazily so the validator path never loads the driver."""
        from .pinecone import Store

        return Store(logical_type, config, bag, client)
