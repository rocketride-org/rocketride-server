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
# This class controls the data for each thread of the task
# ------------------------------------------------------------------------------
import threading

from rocketlib import Entry

from ai.common.store import DocumentStoreBase, StoreInstanceBase

from .connection import client_options, facts_key, refuse_unlisted
from .IGlobal import IGlobal, warn_if_incompatible

# The credential type the node declares, and the scope it asks for (services.json "credentials")
CREDENTIAL_TYPE = 'qdrant'
CREDENTIAL_SCOPES = ['collection']

# The names the request's client and store are kept under in the binding's store
CLIENT = 'client'
STORE = 'store'

# Raised when a request arrives before the control began or after it ended
NO_CONTROL = 'Vector store connection is unavailable. Check its connection settings and startup errors.'


class IInstance(StoreInstanceBase):
    """
    One request's Qdrant: its credential, its client and its store, all gone when the request ends.

    The credential is fetched inside the request (``open``, the first thing a
    request does, or the first tool call of a request that opens no object),
    the vendor client and the store are built from it, and both are kept in
    the binding's store (``self.binding.keep``), never on ``self``: a kept
    instance outlives its binding, and the binding's store is what the engine
    clears at the request's end, closing the client after ``endInstance``.

    The engine memoises ``credentials()`` per binding, so a request makes one
    real fetch however many objects it opens; the client and store are built
    once per request and read back from the binding after that.

    Before anything is sent, the request's collection must be one the
    connection lists (``creds.targets``): with no proxy judging each request,
    this is the only place the list is kept.

    End of request: the store writes each batch synchronously inside
    ``writeDocuments`` (``Store.addChunks`` sends its batches before it
    returns: no queue, no thread), so nothing is pending when the request ends
    and ``endInstance`` has nothing to flush; the engine then closes the kept
    client. Nothing the node starts outlives the binding: the server's version
    is checked inside the request, not on a background thread.
    """

    IGlobal: IGlobal

    def open(self, object: Entry) -> None:
        """
        Start a new object, fetching the request's credential at its first one.

        The fetch is here, first in the request, so a refusal (no connection,
        a collection the connection does not list) fails the request before
        any lane writes; every later object reads the kept store.

        Args:
            object: The object the engine opens.
        """
        super().open(object)
        self._store()

    def _store(self) -> DocumentStoreBase:
        """
        Return this request's store, building it (and its client) at the request's first use.

        Every lane and tool reaches the store through here, so a tool call in a
        request that opened no object fetches here too.

        Returns:
            The request's store, on the request's own client.

        Raises:
            Exception: The control is not begun; the fetch was refused (its ``.code`` says why);
                the request's collection is not one the connection lists.
        """
        store = self.binding.get(STORE)
        if store is not None:
            return store

        # One build per request, even when two tool calls of it arrive together. The lock holds no
        # credential and lives with the instance, which is per binding
        with self.__dict__.setdefault('_build_lock', threading.Lock()):
            store = self.binding.get(STORE)
            if store is None:
                store = self._open_request_store()
        return store

    def _open_request_store(self) -> DocumentStoreBase:
        """
        Fetch the credential, refuse an unlisted collection, and keep the request's client and store.

        Returns:
            The request's store.
        """
        # Step 1: the control must be begun: its facts cache is the one thing it keeps
        facts_cache = self.IGlobal.facts
        if facts_cache is None:
            raise Exception(NO_CONTROL)

        # Step 2: the credential, inside the request (the engine's memo makes a repeat in this binding free)
        creds = self.server.credentials(CREDENTIAL_TYPE, scopes=CREDENTIAL_SCOPES)

        # Step 3: the request's collection must be one the connection lists, before anything is sent
        settings = self.settings
        collection = settings['collection']
        refuse_unlisted(collection, creds.targets)

        # Step 4: the vendor client, as before the proxy, kept only in the binding's store (the engine
        # closes it after endInstance). The driver is imported here so the validator never loads it
        from .qdrant import QdrantClient, Store

        client = QdrantClient(**client_options(creds.fields))
        self.binding.keep(CLIENT, client)

        # Step 5: the collection's facts, keyed by the connection's opaque id and the collection. With no
        # id the cache is skipped: anything else to key it on (the URL, the host) is coarser, so two
        # connection rows could share an entry. Served only after step 3 passed for this request's targets
        key = facts_key(getattr(creds, 'connection', None), collection)
        facts = facts_cache.view(key) if key is not None else None
        if key is not None and facts_cache.claim_version_check(key[0]):
            warn_if_incompatible(client)

        # Step 6: the store on the request's client, kept beside it
        store = Store(self.IGlobal.config.node.provider, settings, self.IEndpoint.endpoint.bag, client, facts)
        self.binding.keep(STORE, store)
        return store
