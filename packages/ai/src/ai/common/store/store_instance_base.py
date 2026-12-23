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

"""Abstract IInstance layer shared by every vector store node.

The three pipeline lane handlers are byte-identical across the store drivers:
questions run a search, documents are written as chunks, and rendering rehydrates
an object's chunks. They all delegate to the call's store (the
``DocumentStoreBase`` the IGlobal opens for this call's settings, see
``StoreGlobalBase.store_for``), so they live here once. Subclassing
``VectorStoreToolMixin`` also gives every node the agent tools (``search``,
``objdir``, ``get``, ``stats``, the write tools, and ``list_documents`` where the
driver supports it) uniformly.

A concrete node inherits this class with no per-driver overrides. See
``nodes/src/nodes/store_qdrant/IInstance.py``.
"""

from abc import ABC
from typing import List, Set

from rocketlib import Entry, IInstanceBase, debug, monitorUser, warning

from ai.common.schema import Doc, Question

from .document_store import DocumentStoreBase, VectorStoreToolMixin
from .store_global_base import StoreGlobalBase

# Raised by the three lanes when the node's store is not open: data arrived
# after the control was ended, or before it began. Public so a
# store node with its own lane code (store_elasticsearch) raises the same text.
NO_STORE_MESSAGE = 'Vector store connection is unavailable. Check its connection settings and startup errors.'


class StoreInstanceBase(VectorStoreToolMixin, IInstanceBase, ABC):
    """Abstract base for the IInstance layer of any vector store node."""

    IGlobal: StoreGlobalBase

    # Object IDs the documents lane has written since the current object opened; set by open(), which the
    # engine calls on every node of the pipe before any lane writes to it
    _objectIdsWritten: Set[str]

    def beginInstance(self) -> None:
        """Publish the node's Explore button once per control: the ``open-tool`` note that names Vector Explorer.

        The app reads and writes a store through the node's tools alone, so a node whose tools are off
        publishes nothing. As on a database node (``DatabaseInstanceBase._announceOpenTool``), the server fills
        in ``{address}``, a failure costs the button and never the call, and the control counts as announced
        only once the note went out.
        """
        glb = self.IGlobal
        if glb is None or getattr(glb, 'open_tool_announced', False):
            return
        try:
            node_id = glb.config.node.id
            if not node_id or not self._vectordb_expose_tools():
                return
            monitorUser(
                [
                    {
                        'button-text': 'Explore',
                        'open-tool': 'rocketride.vector',
                        'nodeId': node_id,
                        'address': '{address}',
                    }
                ]
            )
        except Exception as e:
            debug(f'Could not publish the open-tool note: {e}')
            return
        glb.open_tool_announced = True

    def _require_store_open(self) -> None:
        """Raise when the control's store cache is not open: data arrived after the control ended, or before it began.

        A node whose store belongs to the instance rather than to the IGlobal's
        cache (``rocketride_vector``, on the instance's vector door) has no
        cache to check and overrides this, with ``_store``.

        Raises:
            Exception: ``NO_STORE_MESSAGE``.
        """
        if self.IGlobal._stores is None:
            raise Exception(NO_STORE_MESSAGE)

    def _store(self) -> DocumentStoreBase:
        """Return the store for this call's settings: its collection, its threshold, its driver options.

        Raises:
            Exception: The control's store cache is not open, or the driver cannot open the store.
        """
        self._require_store_open()
        return self.IGlobal.store_for(self.settings)

    def open(self, object: Entry) -> None:
        """Start a new object: forget the object IDs the previous one wrote.

        Args:
            object: The object the engine opens.
        """
        super().open(object)
        self._objectIdsWritten = set()

    def writeQuestions(self, question: Question) -> None:
        """Take a question, perform a search, and write the results as documents."""
        # Dispatch to the search handler of the call's store
        self._store().dispatchSearch(self, question)

    def writeDocuments(self, documents: List[Doc]) -> None:
        """Take a list of documents and add them to the vector store.

        A batch that holds an object's chunk 0 replaces the chunks stored for that object; a later batch of
        the object adds to them (see ``DocumentStoreBase.addChunks``). So chunk 0 must come first: when it
        arrives after other chunks of the same object, the store deletes those too, and this warns (#1986).

        Args:
            documents: The batch from the documents lane.

        Raises:
            CredentialRefused: The caller's connection does not let the node write (code ``not_allowed``).
        """
        # A connection that handed the node no write login: nothing is written, and nothing is sent
        if not self.IGlobal.may_write:
            from ai.common.database.logins import write_refused

            raise write_refused(self.IGlobal.connection)

        # The call's store: its collection
        store = self._store()

        self._warnOnLateChunkZero(documents)

        # Add the document chunks
        store.addChunks(documents)

    def _warnOnLateChunkZero(self, documents: List[Doc]) -> None:
        """Warn when the batch holds chunk 0 of an object an earlier batch wrote since open(); then note its objects.

        The store deletes those earlier chunks, so say so instead of losing them silently.

        Args:
            documents: The batch about to be written.
        """
        late = [
            objectId
            for objectId in DocumentStoreBase.objectIdsToReplace(documents)
            if objectId in self._objectIdsWritten
        ]
        if late:
            warning(
                f'Chunk 0 of {", ".join(late)} arrived after other chunks of the same object; '
                'the vector store deletes those earlier chunks. Send the batch with chunk 0 first.'
            )
        self._objectIdsWritten.update(document.metadata.objectId for document in documents)

    def renderObject(self, object: Entry) -> None:
        """Output the document text to the writeText lane."""

        def callback(text: str) -> None:
            self.instance.sendText(text)

        # Check it: the control's store cache is open (as before, for every object)
        self._require_store_open()

        # If we do not have a vectorize flag, or we have not vectorized
        # it, allow the next driver to render
        if not object.hasVectorBatchId or not object.vectorBatchId:
            return

        # Render the data on this object from the call's store (its
        # collection, opened only now) and send it to the renderData function
        self._store().render(objectId=object.objectId, callback=callback)

        # Stop right here
        self.preventDefault()
