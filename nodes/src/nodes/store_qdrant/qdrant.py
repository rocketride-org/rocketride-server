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
# Interface implementation for the Qdrant store
# ------------------------------------------------------------------------------
# We now have real requirements, so load them before we start
# loading our driver
import os
from depends import depends

requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
depends(requirements)

# Load what we need
from typing import List, Callable, Dict, Any, Mapping, Tuple
import sys
import numpy as np
from qdrant_client import QdrantClient
from qdrant_client.models import (
    PointStruct,
    Filter,
    FieldCondition,
    Record,
    MatchValue,
    Range,
    SearchParams,
    TextIndexParams,
    TokenizerType,
    PayloadSchemaType,
    TextIndexType,
    ScoredPoint,
)
from qdrant_client.http import models
from qdrant_client.conversions import common_types as types

from ai.common.schema import Doc, DocFilter, DocMetadata, QuestionText
from ai.common.store import CONTROL_OBJECT_ID, DocumentStoreBase


# The most points one objdir scroll request asks for. A collection can cap the
# size of a single request (max_query_limit), so a page is read in requests of
# this size, following next_page_offset, however large offset + limit is.
_OBJDIR_SCROLL_PAGE = 1000

# The most documents a listing or a count goes through. An exact facet counts each document with a request of
# its own on the server, and slows down faster than the collection grows: on a laptop 0.6 s for 50,000
# documents, 3 s for 100,000, 15 s for 200,000 and 33 s for 300,000.
_FACET_DOCUMENTS = 100_000

# How long stats waits for the count of the documents, in seconds: it answers without it
_COUNT_TIMEOUT = 10

# The chunks one read returns when it looks for which of some objects have any
_OBJECT_PAGE = 100

"""
NOTE: https://qdrant.tech/documentation/concepts/indexing/

This ***MAY*** be a problem, but since we provide our own embeddings, probably not...
However, this may affect the full text search and the parsing of words in the payload...

Qdrant does not support all languages out of the box:

multilingual - special type of tokenizer based on charabia package. It allows proper
tokenization and lemmatization for multiple languages, including those with non-latin
alphabets and non-space delimiters. See charabia documentation for full list of supported
languages supported normalization options. In the default build configuration, qdrant does
not include support for all languages, due to the increasing size of the resulting
binary. Chinese, Japanese and Korean languages are not enabled by default, but can be
enabled by building qdrant from source with
--features multiling-chinese,multiling-japanese,multiling-korean flags.
"""

# Minimum rescaled [0, 1] similarity for a result to count as relevant; below
# this it is dropped as noise regardless of the configured retrieval score.
MIN_RELEVANCE_SCORE = 0.20


class Store(DocumentStoreBase):
    node: str = 'qdrant'
    collection: str = ''
    vectorSize: int = 0
    renderChunkSize: int = 32 * 1024 * 1024
    payload_limit: int = 32 * 1024 * 1024
    similarity: str = 'Cosine'
    threshold_search: float = 0.0
    client: QdrantClient | None = None

    # MatchAny and MatchValue compare the whole keyword, so an object ID matches only itself
    exact_object_match: bool = True
    supports_purge: bool = True
    records_ingestion_time: bool = True

    # Set once supports_document_listing found that this collection lists, with no cap to outgrow
    _lists_documents: bool = False

    def __init__(self, provider: str, config: Mapping, bag: Dict[str, Any], client: QdrantClient):
        """
        Initialize the qdrant vector store.

        The store holds no address and no key: the client is the control's,
        built by ``IGlobal.beginGlobal`` from the node's connection, and
        shared by every store the control opens.

        Args:
            provider: The node's logical type.
            config: The resolved node config (defaults applied).
            bag: The endpoint's shared bag.
            client: The control's Qdrant client; closed by the IGlobal, never here.
        """
        # Init the base
        super().__init__(provider, config, bag)

        # Save our parameters
        self.collection = config['collection']
        self.threshold_search = config['score']
        self.client = client
        return

    def __del__(self):
        """
        Let go of the control's client; the IGlobal closes it.
        """
        # Deinit everything we did
        self.collection = ''
        self.renderChunkSize = 0
        self.similarity = 'Cosine'
        self.client = None

    def _doesCollectionExist(self) -> bool:
        """
        Check if the collection exists.
        """
        if self.client is None:
            return False
        return self.client.collection_exists(collection_name=self.collection)

    def _createCollection(self, vectorSize: int) -> bool:
        """
        Create a collection, doesn't return anything.

        It must create a new collection even if one already exists.
        The reason for this is that there are actually three parts to
        an the collection:
            1. The collection itself
            2. The payload schema
            3. A bogus record containing the model/vector size
        If the creation fails somewhere along the way, the base Store class
        will recognize that the collection does not exists (intact anyway)
        and call this function to start setting it up again
        """
        # Build the parameters
        vector_params = types.VectorParams(size=vectorSize, distance=self.similarity)

        # Create the collection
        self.client.create_collection(collection_name=self.collection, vectors_config=vector_params)

        # See if we can get the collection info, throws if it does not exist or other error
        info = self.client.get_collection(collection_name=self.collection)

        # Ensure every payload key we filter/order by has an index. Qdrant under
        # strict mode (Qdrant Cloud sets strict_mode_config.enabled with
        # unindexed_filtering_retrieve=false) rejects filtering on an unindexed
        # key with a 400. We check per-key rather than all-or-nothing so an
        # already-built but under-indexed collection backfills missing indexes
        # on the next connect; create_payload_index is idempotent.
        # NOTE: meta.chunkId / meta.tableId are integer keys that getPaths() and
        # _convertFilter filter on; omitting them previously caused that 400.
        existing = set(info.payload_schema or {})

        keyword_keys = ('meta.nodeId', 'meta.objectId', 'meta.parent')
        integer_keys = ('meta.permissionId', 'meta.chunkId', 'meta.tableId')
        bool_keys = ('meta.isDeleted', 'meta.isTable')

        for field in keyword_keys:
            if field not in existing:
                self.client.create_payload_index(
                    collection_name=self.collection, field_name=field, field_type=PayloadSchemaType.KEYWORD
                )

        for field in integer_keys:
            if field not in existing:
                self.client.create_payload_index(
                    collection_name=self.collection, field_name=field, field_type=PayloadSchemaType.INTEGER
                )

        for field in bool_keys:
            if field not in existing:
                self.client.create_payload_index(
                    collection_name=self.collection, field_name=field, field_type=PayloadSchemaType.BOOL
                )

        # Setup a full text keyword search on our content
        if 'content' not in existing:
            self.client.create_payload_index(
                collection_name=self.collection,
                field_name='content',
                field_schema=TextIndexParams(
                    type=TextIndexType.TEXT,
                    tokenizer=TokenizerType.WORD,
                    min_token_len=2,
                    max_token_len=15,
                    lowercase=True,
                ),
            )

        return True

    def _convertFilter(self, docFilter: DocFilter) -> Filter:
        """
        Build the generic filter based on required permissions, node, parent, etc.
        """
        # Declare the mist list to start addding conditions
        must: List[models.Condition] = []

        # If a nodeId was specified
        if docFilter.nodeId is not None:
            must.append(models.FieldCondition(key='meta.nodeId', match=models.MatchValue(value=docFilter.nodeId)))

        if docFilter.isTable is not None:
            must.append(models.FieldCondition(key='meta.isTable', match=models.MatchValue(value=docFilter.isTable)))

        if docFilter.tableIds is not None:
            must.append(models.FieldCondition(key='meta.tableId', match=models.MatchAny(any=docFilter.tableIds)))

        # If a parent was specified
        if docFilter.parent is not None:
            must.append(models.FieldCondition(key='meta.parent', match=models.MatchText(text=docFilter.parent)))

        # If a permissionId list was specified
        if docFilter.permissions is not None:
            must.append(
                models.FieldCondition(key='meta.permissionId', match=models.MatchAny(any=docFilter.permissions))
            )

        # If a objectIds list was specified
        if docFilter.objectIds is not None:
            must.append(models.FieldCondition(key='meta.objectId', match=models.MatchAny(any=docFilter.objectIds)))

        # Exclude only docs explicitly marked deleted. A null/absent isDeleted
        # (the client strips None via exclude_none) must still count as not deleted.
        if docFilter.isDeleted is None or not docFilter.isDeleted:
            must.append(
                models.Filter(
                    must_not=[models.FieldCondition(key='meta.isDeleted', match=models.MatchValue(value=True))]
                )
            )

        # If we are not going after chunks, add a condition
        if docFilter.chunkIds is not None:
            must.append(models.FieldCondition(key='meta.chunkId', match=models.MatchAny(any=docFilter.chunkIds)))

        # If we are min chunk id, add a condition
        if docFilter.minChunkId is not None:
            must.append(models.FieldCondition(key='meta.chunkId', range=models.Range(gte=docFilter.minChunkId)))

        # If we are min chunk id, add a condition
        if docFilter.maxChunkId is not None:
            must.append(models.FieldCondition(key='meta.chunkId', range=models.Range(lte=docFilter.maxChunkId)))

        # Determine the basic must conditions
        return Filter(must=must)

    def _convertToDocs(self, points: List[ScoredPoint] | List[Record]) -> List[Doc]:
        """
        Convert a list of points or records to a docGroup.

        Groups all document chunks  together
        """
        docs: List[Doc] = []

        # Now, add the documents to the results
        for point in points:
            # If we don't have a payload, skip it
            if point.payload is None:
                continue

            # Get the payload content and meadata
            metadata = DocMetadata(**point.payload['meta'])
            content = point.payload['content']

            # Determine the score of this document
            if isinstance(point, ScoredPoint):
                # If we are return scaled scores, build it
                if self.similarity == 'Cosine':
                    score = (point.score + 1) / 2
                else:
                    score = float(1.0 / (1.0 + np.exp(point.score / -100)))

                # Ignore it if it doesn't have a high enough score
                if score < MIN_RELEVANCE_SCORE:
                    continue
            else:
                score = 0

            # Create asearc new document
            doc = Doc(score=score, page_content=content, metadata=metadata)

            # Append it to this documents chunks
            docs.append(doc)

        # Return it
        return docs

    def count_documents(self) -> int:
        """
        Return the number of vectors in the document store, not the number of documents themselves.

        Returns how many documents are present in the document store.
        """
        # If the collection does not exists, by definition there are
        # no documents in the collection
        if not self.doesCollectionExist():
            return 0

        # Get the collection info
        info: types.CollectionInfo = self.client.get_collection(collection_name=self.collection)

        # vectors_count was renamed to points_count in newer qdrant-client versions
        return getattr(info, 'points_count', None) or getattr(info, 'vectors_count', 0)

    def searchKeyword(self, query: QuestionText, docFilter: DocFilter) -> List[Doc]:
        """
        Keyword search.
        """
        # If the collection does not exists, by definition there are
        # no search results to return
        if not self.doesCollectionExist():
            return []

        # Declare the results list
        docs: List[Doc] = []

        # Build up the filter
        filter = self._convertFilter(docFilter)

        # Add a condition for the keyword
        if filter.must is None:
            filter.must = []

        filter.must.append(models.FieldCondition(key='content', match=models.MatchText(text=query.text)))

        # Perform the search
        records, nextURL = self.client.scroll(
            collection_name=self.collection,
            scroll_filter=filter,
            offset=docFilter.offset,
            limit=docFilter.limit,
            with_vectors=False,
        )

        # Convert the points into groups
        docs = self._convertToDocs(records)

        # Return them
        return docs

    def searchSemantic(self, query: QuestionText, docFilter: DocFilter) -> List[Doc]:
        """
        Semantic search.
        """
        # If the collection does not exists, by definition there are
        # no search results to return
        if not self.doesCollectionExist():
            return []

        # Declare the results list
        docs: List[Doc] = []

        # Build up the filter
        filter = self._convertFilter(docFilter)

        # We know the collection exists, now we can check to make sure the
        # embedding is correct. This will throw if the model doesn't match
        self.doesCollectionExist(query.embedding_model)

        # Check embedding
        if query.embedding is None:
            raise Exception('To use semantic search, you must bind to an embedding module')

        # We cannot support non-zero offsets
        if docFilter.offset:
            raise BaseException('Non-zero offset is not supported in semantic searching')

        # Don't pass score_threshold: Qdrant compares it against the raw similarity
        # score, but threshold_search is in the rescaled [0,1] space. The cut is
        # applied post-rescale by the base store (_addDoc).
        points = self.client.query_points(
            collection_name=self.collection,
            query=query.embedding,
            query_filter=filter,
            with_vectors=False,
            with_payload=True,
            limit=docFilter.limit if docFilter.limit is not None else 25,
            search_params=SearchParams(exact=True),
        ).points

        # Convert the points into groups
        docs = self._convertToDocs(points)

        # Return them
        return docs

    def get(self, docFilter: DocFilter, checkCollection: bool = True) -> List[Doc]:
        """
        Given a filter, this will return the document groups matching the filter.
        """
        # If the collection does not exists, by definition there are
        # no documents matching the get
        if checkCollection and not self.doesCollectionExist():
            return []

        # Build up the filter
        filter = self._convertFilter(docFilter=docFilter)

        # Perform the search
        records, nextPoint = self.client.scroll(
            collection_name=self.collection,
            scroll_filter=filter,
            offset=docFilter.offset,
            limit=docFilter.limit,
            with_vectors=False,
        )

        # Convert the points into documents
        docs = self._convertToDocs(records)
        return docs

    def _requestCap(self, info: types.CollectionInfo | None = None) -> int | None:
        """
        Return the most results the collection's strict mode lets one request ask for, or None without a cap.
        """
        info = info or self.client.get_collection(collection_name=self.collection)
        strict = info.config.strict_mode_config
        return (strict.max_query_limit or None) if strict is not None and strict.enabled else None

    @property
    def supports_document_listing(self) -> bool:
        """
        Whether this collection's documents can be listed in full.

        That needs the facet request (Qdrant 1.12) and the keyword index on meta.objectId this node
        creates, and no strict-mode cap below what a facet may have to return. Collections made
        elsewhere can lack either, and stats must keep answering for them.
        """
        if self._lists_documents:
            return True
        try:
            if not self._doesCollectionExist():
                return True
            info = self.client.get_collection(collection_name=self.collection)
            cap = self._requestCap(info)
            if cap is not None and (info.points_count or 0) >= cap:
                return False
            self.client.facet(collection_name=self.collection, key='meta.objectId', limit=1)
            self._lists_documents = cap is None
            return True
        except Exception as exc:  # noqa: BLE001 - the client raises its own types, by transport
            # A server that answered (with a status) refused the facet; any other failure is not about
            # listing, and the call that follows reports it
            return getattr(exc, 'status_code', None) is None

    def _documentCounts(self, parent: str | None, deleted: bool, timeout: int | None = None) -> Dict[str, int]:
        """
        Count the chunks of each document in one state, active or soft-deleted.

        Args:
            parent: An exact parent path to filter on, or None for every path.
            deleted: True counts the chunks in the trash. A missing or null flag counts as active, as in
                _convertFilter.
            timeout: Seconds to wait for the count, or None for the client's own timeout.

        Returns:
            Chunks by object ID, without the store's own control row.

        Raises:
            ValueError: More documents match than one request can count.
        """
        if not self._doesCollectionExist():
            return {}

        trashed = FieldCondition(key='meta.isDeleted', match=models.MatchValue(value=True))
        must: List[models.Condition] = [trashed] if deleted else []
        must_not: List[models.Condition] = [] if deleted else [trashed]
        must_not.append(FieldCondition(key='meta.objectId', match=models.MatchValue(value=CONTROL_OBJECT_ID)))
        if parent is not None:
            must.append(FieldCondition(key='meta.parent', match=models.MatchValue(value=parent)))

        info = self.client.get_collection(collection_name=self.collection)
        cap = self._requestCap(info)
        # One more than may be listed, so that an answer of that length means there are too many
        limit = min(_FACET_DOCUMENTS + 1, cap or _FACET_DOCUMENTS + 1)

        def facet(exact: bool) -> Dict[str, int]:
            """Count the chunks per object ID; an answer that reaches the limit has left documents out."""
            hits = self.client.facet(
                collection_name=self.collection,
                key='meta.objectId',
                facet_filter=Filter(must=must, must_not=must_not),
                limit=limit,
                exact=exact,
                timeout=timeout,
            ).hits
            if len(hits) >= limit:
                if limit <= _FACET_DOCUMENTS:
                    raise ValueError(
                        f"more documents match than the collection's strict mode lets a request return ({cap})"
                    )
                raise ValueError(
                    f'more than {_FACET_DOCUMENTS:,} documents match, which Qdrant takes too long to count; '
                    'narrow the listing with an exact parent path'
                )
            return {hit.value: hit.count for hit in hits}

        # The fast approximate facet is only asked whether there are too many: its counts can be wrong
        if (info.points_count or 0) >= limit:
            facet(exact=False)
        return facet(exact=True)

    def _pageLimit(self, wanted: int) -> int:
        """
        Return the chunks one read may ask for: the number wanted, or the collection's strict-mode cap if lower.
        """
        return min(wanted, self._requestCap() or wanted)

    def _parents(self, objectIds: List[str]) -> Dict[str, str]:
        """
        Read the parent path of each given object, from any one of its chunks.
        """
        parents: Dict[str, str] = {}
        limit = self._pageLimit(_OBJDIR_SCROLL_PAGE)

        def read(wanted: List[str]) -> List[str]:
            """Take the parents one page of chunks shows."""
            page = self._objectPage(wanted, limit=limit)
            parents.update((meta['objectId'], meta.get('parent')) for meta in page)
            return [meta['objectId'] for meta in page]

        self.objectsFound(objectIds, read)
        return parents

    def _ingestionTimes(self, objectIds: List[str], deleted: bool) -> Dict[str, str]:
        """
        Read the time stored with chunk 0, in one state, of each given object that has one.
        """
        trashed = FieldCondition(key='meta.isDeleted', match=models.MatchValue(value=True))
        state = Filter(must=[trashed]) if deleted else Filter(must_not=[trashed])
        first = FieldCondition(key='meta.chunkId', match=models.MatchValue(value=0))
        limit = self._pageLimit(_OBJDIR_SCROLL_PAGE)
        times: Dict[str, str] = {}

        def read(wanted: List[str]) -> List[str]:
            """Take the times one page of first chunks shows."""
            page = self._objectPage(wanted, first, state, limit=limit)
            times.update((meta['objectId'], meta['ingestedAt']) for meta in page if meta.get('ingestedAt'))
            return [meta['objectId'] for meta in page]

        self.objectsFound(objectIds, read)
        return times

    def listDocuments(
        self, parent: str | None = None, offset: int = 0, limit: int = 100, deleted: bool = False
    ) -> List[Dict[str, Any]]:
        """
        List documents one by one, ordered by object ID; see DocumentStoreBase.

        The order is that of the IDs' code points, whatever the server.
        """
        return self.listDocumentsPage(parent, offset, limit, deleted)[0]

    def countDocuments(self, parent: str | None = None, deleted: bool = False) -> int:
        """
        Count the documents listDocuments pages through for the same filter.
        """
        return len(self._documentCounts(parent, deleted, timeout=_COUNT_TIMEOUT))

    def listDocumentsPage(
        self, parent: str | None = None, offset: int = 0, limit: int = 100, deleted: bool = False
    ) -> Tuple[List[Dict[str, Any]], int]:
        """
        Return one page of listDocuments, and how many documents all pages hold.

        A facet has no offset and no order by value, so each page takes the count of every document
        from the server, one entry per document and not per chunk, and is cut here.
        """
        counts = self._documentCounts(parent, deleted)
        page = sorted(counts)[offset : offset + limit]
        if not page:
            return [], len(counts)
        parents = dict.fromkeys(page, parent) if parent is not None else self._parents(page)
        times = self._ingestionTimes(page, deleted)
        rows = [
            {
                'object_id': objectId,
                'parent': parents.get(objectId),
                'chunk_count': counts[objectId],
                **({'ingested_at': times[objectId]} if objectId in times else {}),
            }
            for objectId in page
        ]
        return rows, len(counts)

    def getPaths(self, parent: str | None = None, offset: int = 0, limit: int = 1000) -> Dict[str, str]:
        """
        Query and return all the unique parent paths.
        """
        # If the collection does not exists, by definition there are
        # no paths to return
        if not self.doesCollectionExist():
            return {}

        # Build the base: chunk 0 only, exclude the internal schema document
        # and the trash. The trash test is must_not isDeleted == True, as in
        # _convertFilter, so a missing or null flag counts as active here as it
        # does for get and search.
        must: List[models.Condition] = [
            FieldCondition(key='meta.chunkId', match=models.MatchValue(value=0)),
        ]
        must_not: List[models.Condition] = [
            FieldCondition(key='meta.objectId', match=models.MatchValue(value=CONTROL_OBJECT_ID)),
            FieldCondition(key='meta.isDeleted', match=models.MatchValue(value=True)),
        ]

        # If parent specified, match on it
        if parent is not None:
            must.append(FieldCondition(key='meta.parent', match=models.MatchText(text=parent)))

        # Build filter excluding schema docs
        filter = Filter(must=must, must_not=must_not)

        # Build up the path list
        paths: Dict[str, str] = {}

        # Scroll's offset is a point-ID cursor, not a count, and this driver
        # writes UUID point IDs, so an integer offset would never move
        # the start. Read the first offset + limit records instead (scroll
        # orders by point ID, so the order is stable), in requests of at most
        # _OBJDIR_SCROLL_PAGE points that follow next_page_offset, and keep the
        # requested page, as the Pinecone driver does. A page costs offset +
        # limit records, and no single request exceeds the server's cap.
        wanted = offset + limit
        records: List[Any] = []
        cursor = None
        while len(records) < wanted:
            batch, cursor = self.client.scroll(
                collection_name=self.collection,
                scroll_filter=filter,
                limit=min(_OBJDIR_SCROLL_PAGE, wanted - len(records)),
                offset=cursor,
                with_vectors=False,
                with_payload=True,
            )
            records.extend(batch)
            if cursor is None or not batch:
                break

        # Fill it in
        for record in records[offset:wanted]:
            # Get the payload
            payload = record.payload
            if payload is None:
                continue

            # Get the info — payload['meta'] is a plain dict from Qdrant, not a DocMetadata
            metadata = payload.get('meta', {})

            # Get the parent and objectId
            parent = metadata.get('parent', '/')
            object_id = metadata.get('objectId', '')

            # Add it
            paths[parent] = object_id

        # And return what we found
        return paths

    def _objectPage(self, objectIds: List[str], *conditions: models.Condition, limit: int) -> List[Dict[str, Any]]:
        """
        Read one page of the chunks of these objects.

        Args:
            objectIds: The object IDs to look for.
            conditions: More conditions the chunks must meet.
            limit: The most chunks to read.

        Returns:
            The objectId, parent and ingestedAt of each chunk read, each where the chunk has it.
        """
        records, _ = self.client.scroll(
            collection_name=self.collection,
            scroll_filter=Filter(
                must=[FieldCondition(key='meta.objectId', match=models.MatchAny(any=objectIds)), *conditions]
            ),
            limit=limit,
            with_payload=['meta.objectId', 'meta.parent', 'meta.ingestedAt'],
            with_vectors=False,
        )
        return [record.payload['meta'] for record in records]

    def _trashed(self, objectIds: List[str]) -> List[str]:
        """
        Return the object ID of each chunk on one page of these objects' chunks in the trash.
        """
        trashed = FieldCondition(key='meta.isDeleted', match=models.MatchValue(value=True))
        return [meta['objectId'] for meta in self._objectPage(objectIds, trashed, limit=self._pageLimit(_OBJECT_PAGE))]

    def addChunks(self, chunks: List[Doc], checkCollection: bool = True, reportTrash: bool = False) -> List[str] | None:
        """
        Add document chunks to the document store.

        Args:
            chunks: The batch to write.
            checkCollection: Create the collection if it is missing and check that the chunks match its
                embedding model and vector size; createCollection passes False when it writes its control row.
            reportTrash: Look for the batch's objects in the trash, which costs a request.

        Returns:
            The batch's objects that were in the trash; None when not asked, or when that could not be read.
        """
        # If no documents present, get out
        if not len(chunks):
            return []

        # Create the collection if needed
        if checkCollection and not self.createCollection(chunks):
            return None

        # The objects in the trash, read before anything is replaced, to report them
        trashed = self.trashedObjects(chunks, self._trashed) if reportTrash else None

        # Clear the points
        points: List[models.PointStruct] = []

        # The objects this batch starts over
        objectIds = self.objectIdsToReplace(chunks)

        def flush():
            """Send one batch: delete the replaced objects (first call only), then upsert the queued points."""
            nonlocal points
            nonlocal objectIds
            ops = []

            # Build the batch operation for deletion
            if len(objectIds):
                ops.append(
                    models.DeleteOperation(
                        delete=models.FilterSelector(
                            filter=Filter(
                                must=[FieldCondition(key='meta.objectId', match=models.MatchAny(any=objectIds))]
                            )
                        )
                    )
                )

            # Build the batch operation for insert
            if len(points):
                ops.append(models.UpsertOperation(upsert=models.PointsList(points=points)))

            # If we have nothing to do, done
            if not len(ops):
                return

            # Perform the batch
            self.client.batch_update_points(collection_name=self.collection, update_operations=ops)

            # Clear them
            objectIds = []
            points = []

        sum_size = 0
        cur_size = 0
        ingestedAt = self.ingestionTime()
        # For each document, under its key (chunkKeys): a chunk sent again replaces its stored copy
        for chunk, key in zip(chunks, self.chunkKeys(chunks)):
            # Get the embedding
            embedding = chunk.embedding

            # If we do not have an embedding
            if embedding is None:
                raise Exception('No embedding in document')

            # Append the points
            tmp_struct = PointStruct(
                id=str(key),
                vector=embedding,
                payload={
                    'content': chunk.page_content,
                    'meta': self.storedMetadata(chunk.metadata.toDict(), ingestedAt),
                },
            )
            cur_size = sys.getsizeof(tmp_struct)
            sum_size += cur_size
            points.append(tmp_struct)

            if (len(points) >= 500) or (sum_size + cur_size > self.payload_limit):
                flush()
                cur_size = 0
                sum_size = 0

        # Flush any stragglers
        flush()
        return trashed

    def remove(self, objectIds: List[str]) -> None:
        """
        Delete all documents with a matching objectIds from the document store.
        """
        # By definition, if the collection does not exists, there
        # is nothing to delete
        if not self.doesCollectionExist():
            return

        # Build a filter for an object id
        filter_objectId = Filter(must=[FieldCondition(key='meta.objectId', match=models.MatchAny(any=objectIds))])

        # Delete the points with the given object Id
        self.client.delete(collection_name=self.collection, points_selector=filter_objectId, wait=True)
        return

    def removeTrashed(self, objectIds: List[str]) -> List[str]:
        """
        Delete the chunks of the given objects that are still in the trash.

        Qdrant tests the filter and deletes the points in one update of the shard, so on a server without
        replicas a chunk restored or written live first stays. Replicas may apply a purge and a restore that
        overlap in different orders, since both go out with Qdrant's default (weak) write ordering.

        Args:
            objectIds: The object IDs, matched exactly as given.

        Returns:
            The given object IDs that still have chunks afterwards.
        """
        if not self._doesCollectionExist():
            return []

        # Read before the delete, so that a failure here leaves the trash as it was
        limit = self._pageLimit(_OBJECT_PAGE)
        trashed = Filter(
            must=[
                FieldCondition(key='meta.objectId', match=models.MatchAny(any=objectIds)),
                FieldCondition(key='meta.isDeleted', match=models.MatchValue(value=True)),
            ]
        )
        self.client.delete(collection_name=self.collection, points_selector=trashed, wait=True)
        return self.objectsFound(
            objectIds, lambda wanted: [meta['objectId'] for meta in self._objectPage(wanted, limit=limit)]
        )

    def markDeleted(self, objectIds: List[str]) -> None:
        """
        Mark the set of documents with the given objectId as deleted.

        They then will not be returned from the search without specifying deleted=True
        """
        # By definition, if the collection does not exists, there
        # is nothing to mark
        if not self.doesCollectionExist():
            return

        # Build a filter for an object id
        filter_objectId = Filter(must=[FieldCondition(key='meta.objectId', match=models.MatchAny(any=objectIds))])

        # Set all the objects with the given objectId to true
        self.client.set_payload(
            collection_name=self.collection, payload={'isDeleted': True}, key='meta', points=filter_objectId
        )
        return

    def markActive(self, objectIds: List[str]) -> None:
        """
        Mark the set of documents with the given objectId as active.

        This occurs if a document now "comes back" after begin deleted
        """
        # By definition, if the collection does not exists, there
        # is nothing to mark
        if not self.doesCollectionExist():
            return

        # Build a filter for an object id
        filter_objectId = Filter(must=[FieldCondition(key='meta.objectId', match=models.MatchAny(any=objectIds))])

        # Set all the objects with the given objectId to false
        self.client.set_payload(
            collection_name=self.collection, payload={'isDeleted': False}, key='meta', points=filter_objectId
        )
        return

    def render(self, objectId: str, callback: Callable[[str], None]) -> None:
        """
        Given an object id, render the complete document.

        Rehydrates all the chunks into the proper order.
        """
        # By definition, if the collection does not exists, there
        # is nothing to render
        if not self.doesCollectionExist():
            return

        # Since chunks are returned in any order, and a single objectId
        # may contain tens of thousands of chunks, we grave them one
        # group at a time (renderChunkSize), put them into an array,
        # join them and call the callback
        offset = 0
        while True:
            # Build  filter for getting a set of chunks
            filter_range = FieldCondition(key='meta.chunkId', range=Range(gte=offset, lt=offset + self.renderChunkSize))

            # Build a filter for an object id
            filter_objectId = FieldCondition(key='meta.objectId', match=MatchValue(value=objectId))

            # Perform the query
            records, nextPoint = self.client.scroll(
                collection_name=self.collection,
                scroll_filter=Filter(must=[filter_objectId, filter_range]),
                limit=self.renderChunkSize,
                with_payload=True,
            )

            # Create a renderChunkSize array with empty
            # entries. This will allow us to join even when
            # a chunk doesn't come back
            text: List[str] = [''] * self.renderChunkSize
            lastIndex = -1

            # Now, add the documents to the results
            for record in records:
                # Get the payload
                payload = record.payload
                if payload is None:
                    continue

                # Get the info
                metadata = DocMetadata(**payload['meta'])
                content = payload['content']
                chunk = metadata.chunkId

                # Should never happen since we gave it an offset
                if chunk < offset:
                    continue

                # Should never happen since we gave it a range
                if chunk >= offset + self.renderChunkSize:
                    continue

                # Get the index into the array
                index = chunk - offset

                # Add it to our array
                text[index] = content

                # Determine the highest index we use
                if index > lastIndex:
                    lastIndex = index

            # Compute the number of items we are going to process
            numberOfItems = lastIndex + 1

            # If we got no items back, we are done
            if numberOfItems < 1:
                break

            # Join it together
            fullText = ''.join(text[0:numberOfItems])

            # Call the output function
            callback(fullText)

            # If we got less than we asked for, must be done
            if numberOfItems < self.renderChunkSize:
                break

            offset += self.renderChunkSize
