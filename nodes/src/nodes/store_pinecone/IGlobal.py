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
from ai.common.utils.outbound import pinecone_kwargs

# What the store is handed from the connection: its type of index (its credential mode) and that mode's
# fields, by short name; never the key, which only the client holds
INDEX_FIELDS = ('credentialMode', 'region', 'environment', 'podType')


class IGlobal(StoreGlobalBase):
    """The Pinecone client of one caller, built from the node's ``pinecone`` connection, and the stores on it."""

    serverName: str = 'pinecone'

    CREDENTIAL_TYPE = 'pinecone'

    # Its service scopes the collection: a call names one, which its connection must allow
    SCOPED_SETTINGS = ('collection',)

    def _build_client(self, creds: Any) -> Any:
        """Refuse a blank key or no type of index, then build the caller's one Pinecone client from the connection's key; the base closes it at the end.

        Raises:
            ValueError: The connection's key is blank, or it states no type of index; no Pinecone client
                is built with it.
        """
        # A blank key would reach the SDK constructor, whose own complaint does
        # not say where the key comes from; refuse it here, before any client exists
        key = str(creds.fields.get('apikey') or '').strip()
        if not key:
            raise ValueError('Pinecone: no API key: check the connection chosen for this node in Agent Connections')

        from .pinecone import INDEX_TYPES, NO_INDEX_TYPE, Pinecone

        # The type of index is the connection's: one that states none is refused when the pipeline starts,
        # not at the first new collection; the region or the environment is read when an index is created
        if creds.fields.get('credentialMode') not in INDEX_TYPES:
            raise ValueError(NO_INDEX_TYPE)

        return Pinecone(api_key=key, **pinecone_kwargs())

    def _open_store(self, logical_type: str, config: Mapping, bag: Dict[str, Any], client: Any = None):
        """Return the driver's Store on the caller's client, with the connection's type of index; imported lazily so the validator path never loads the driver.

        The shared store base hands a store the client alone, so the type of
        index and its fields (what a new collection is created as) are
        handed here from the caller's connection.
        """
        from .pinecone import Store

        fields = self.connection.fields
        index = {name: fields[name] for name in INDEX_FIELDS if name in fields}
        return Store(logical_type, config, bag, client, index)
