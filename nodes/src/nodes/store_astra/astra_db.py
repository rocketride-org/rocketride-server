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

import os
from depends import depends

requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
depends(requirements)

from typing import List, Callable, Dict, Iterator, Any, Mapping
import re

from astrapy import Collection, Database
from astrapy.data_types import DataAPIVector
from astrapy.exceptions import TooManyDocumentsToCountException
from astrapy.info import CollectionDefinition, CollectionVectorOptions, CollectionLexicalOptions

from ai.common.schema import Doc, DocFilter, DocMetadata, QuestionText
from ai.common.store import CONTROL_OBJECT_ID, DocumentStoreBase

from rocketlib import warning

# A bounded count is exact; past it, stats reports the server's estimate (see
# count_documents).
_COUNT_UPPER_BOUND = 10_000
# The Data API's default exact-count limit, Astra DB's: past it, countDocuments
# answers with the limit and moreData, and astrapy raises naming the limit.
_SERVER_COUNT_LIMIT = 1_000
# The most values the Data API takes in one $in
_IN_LIMIT = 100
# The documents in one page of a Data API find: a read bounded by it is one request
_PAGE_SIZE = 20


def close_handle(handle: Any) -> None:
    """
    Close the HTTP client astrapy opened for a database or collection handle.

    astrapy 2.3.2 gives neither handle a ``close()`` (``database.close`` would
    name a collection called "close"), so the client is closed where the
    handle keeps it: its ``_api_commander``, an internal of this version. The
    commander's async client is never used by the node and opened nothing.

    Args:
        handle: A ``Database`` or ``Collection``, or None.
    """
    # vars(), not getattr(): a Database answers an unknown attribute with a collection handle
    commander = vars(handle).get('_api_commander') if handle is not None else None
    client = getattr(commander, 'client', None)
    if client is not None:
        client.close()


def _count_floor(exc: TooManyDocumentsToCountException) -> int:
    """The number of rows a collection is known to exceed when astrapy refuses to count it."""
    if not exc.server_max_count_exceeded:
        return _COUNT_UPPER_BOUND
    # astrapy carries the server's limit only in its message ("Document count
    # exceeds 1000, the maximum allowed by the server"); the Data API default
    # stands in when the message does not name it.
    match = re.search(r'exceeds (\d+)', exc.text or '')
    return int(match.group(1)) if match else _SERVER_COUNT_LIMIT


class Store(DocumentStoreBase):
    node: str = 'astra_db'
    collection_name: str = ''
    similarity: str = 'cosine'
    database: Database | None = None
    collection: Collection | None = None

    # $in and equality compare the whole string, so an object ID matches only itself.
    # supports_document_listing stays off: the Data API has no grouping or distinct command, so a
    # page of documents would mean reading every chunk's metadata.
    exact_object_match: bool = True
    supports_purge: bool = True
    records_ingestion_time: bool = True

    def __init__(self, provider: str, config: Mapping, bag: Dict[str, Any], client: Any):
        """
        Initialize the astradb vector store.

        The store holds no endpoint and no token: they belong to the database
        handle the IGlobal opened on the caller's connection, which every
        store of that caller shares. The collection's handle is built once
        here from it (astrapy sends no request for it) and kept, so every
        operation reuses it.

        Args:
            provider: The node's logical type.
            config: The resolved node config (defaults applied, active branch flattened).
            bag: The endpoint's shared bag.
            client: The caller's Data API database handle, opened by the
                IGlobal on the caller's connection.
        """
        # Init the base
        super().__init__(provider, config, bag)

        # Save our parameters
        self.collection_name = config['collection']

        if not re.match(r'^[A-Za-z0-9][A-Za-z0-9_]*$', self.collection_name):
            raise Exception(f'Invalid collection name: {self.collection_name}')

        self.threshold_search = config['score']

        # Init the store on the caller's database handle: the collection's
        # handle, which carries the documents' commands
        self.database = client
        self.collection = self.database.get_collection(self.collection_name)
        return

    def close(self) -> None:
        """
        Close the HTTP client of this store's collection handle; the IGlobal closes the database handle's.
        """
        collection, self.collection = self.collection, None
        close_handle(collection)

    def __del__(self):
        """
        Let go of the caller's handles; the IGlobal holds the database handle.
        """
        # Deinit everything we did
        self.database = None
        self.collection = None
        return

    def _doesCollectionExist(self) -> bool:
        """
        Check if the collection exists.
        """
        if self.database is None:
            return False
        return self.collection_name in self.database.list_collection_names()

    def doesCollectionExist(self, modelName: str = None) -> bool:
        """
        Override base class to handle AstraDB-specific collection validation.

        Returns False if collection doesn't exist or doesn't have control document,
        allowing base class to create it properly.
        """
        try:
            return super().doesCollectionExist(modelName)
        except Exception:
            # If validation fails (e.g., no control document), return False
            # so base class will attempt to create/fix the collection
            return False

    def _createCollection(self, vectorSize: int) -> bool:
        """
        Create a collection with proper vector configuration.

        The base class will handle creating the control document separately.
        """
        try:
            # Define collection with custom embedding support
            collection_definition = CollectionDefinition(
                vector=CollectionVectorOptions(dimension=vectorSize, metric=self.similarity),
                lexical=CollectionLexicalOptions(enabled=True, analyzer='standard'),
            )

            # Create the collection; the handle it answers with is not used, so its HTTP client is closed
            close_handle(self.database.create_collection(name=self.collection_name, definition=collection_definition))

            return True

        except Exception as e:
            warning(f'Collection creation failed: {e}')
            return False

    def _convertFilter(self, docFilter: DocFilter) -> Dict:
        """
        Build the generic filter based on required permissions, node, parent, etc.

        Convert DocFilter to AstraDB query format.
        """
        filter_dict = {}

        # If a nodeId was specified
        if docFilter.nodeId is not None:
            filter_dict['meta.nodeId'] = docFilter.nodeId

        if docFilter.isTable is not None:
            filter_dict['meta.isTable'] = docFilter.isTable

        if docFilter.tableIds is not None:
            filter_dict['meta.tableId'] = {'$in': docFilter.tableIds}

        # If a parent was specified
        if docFilter.parent is not None:
            filter_dict['meta.parent'] = {'$regex': docFilter.parent}

        # If a permissionId list was specified
        if docFilter.permissions is not None:
            filter_dict['meta.permissionId'] = {'$in': docFilter.permissions}

        # If a objectIds list was specified
        if docFilter.objectIds is not None:
            filter_dict['meta.objectId'] = {'$in': docFilter.objectIds}

        # Match other document stores (Qdrant, Postgres, Elasticsearch): default
        # queries must not return soft-deleted rows. When isDeleted is True, omit this
        # clause so callers can include deleted documents in the result set.
        if docFilter.isDeleted is None or not docFilter.isDeleted:
            filter_dict['meta.isDeleted'] = False

        # If we are going after specific chunks
        if docFilter.chunkIds is not None:
            filter_dict['meta.chunkId'] = {'$in': docFilter.chunkIds}

        # If we have min chunk id
        if docFilter.minChunkId is not None:
            if 'meta.chunkId' not in filter_dict:
                filter_dict['meta.chunkId'] = {}
            filter_dict['meta.chunkId']['$gte'] = docFilter.minChunkId

        # If we have max chunk id
        if docFilter.maxChunkId is not None:
            if 'meta.chunkId' not in filter_dict:
                filter_dict['meta.chunkId'] = {}
            filter_dict['meta.chunkId']['$lte'] = docFilter.maxChunkId

        return filter_dict

    def _convertToDocs(self, documents: List[Dict]) -> List[Doc]:
        """
        Convert a list of AstraDB documents to Doc objects.
        """
        docs: List[Doc] = []

        # Now, add the documents to the results
        for document in documents:
            # Check for required fields - updated field name
            if 'content' not in document or 'meta' not in document:
                continue

            # Get the content and metadata - updated field name
            metadata = DocMetadata(**document['meta'])
            content = document['content']

            # Determine the score of this document
            if '$similarity' in document:
                score = document['$similarity']
                # Ignore if score too low
                if score < 0.20:
                    continue
            else:
                score = 0

            # Create a new document
            doc = Doc(score=score, page_content=content, metadata=metadata)

            # Append it to this documents chunks
            docs.append(doc)

        # Return it
        return docs

    def count_documents(self) -> int:
        """
        Return the number of documents in the document store.
        """
        # If the collection does not exist, by definition there are
        # no documents in the collection
        if not self._doesCollectionExist():
            return 0

        # Get the collection
        collection = self.collection

        try:
            return collection.count_documents({}, upper_bound=_COUNT_UPPER_BOUND)
        except TooManyDocumentsToCountException as exc:
            # Past the exact-count ceiling (this node's bound, or the server's
            # limit), report the server's estimate rather than paging through
            # every row ID on each stats call. The estimate can lag recent
            # writes, so never report less than the count known to be exceeded.
            return max(collection.estimated_document_count(), _count_floor(exc) + 1)

    def searchKeyword(self, query: QuestionText, docFilter: DocFilter) -> List[Doc]:
        """
        Keyword search using AstraDB's native lexical search.
        """
        if not self._doesCollectionExist():
            return []

        docs: List[Doc] = []

        # Convert docFilter to AstraDB filter format
        filter_dict = self._convertFilter(docFilter)

        # Pure lexical search using $lexical sort
        cursor = self.collection.find(
            filter_dict,
            sort={'$lexical': query.text},  # Native BM25 lexical search
            limit=docFilter.limit,
            skip=docFilter.offset,
            projection={'$vector': 0},
        )

        # Convert results to your Doc format
        docs = self._convertToDocs(cursor)

        return docs

    def searchSemantic(self, query: QuestionText, docFilter: DocFilter) -> List[Doc]:
        """
        Semantic search.
        """
        if not self._doesCollectionExist():
            return []

        filter_dict = self._convertFilter(docFilter)

        # Combine both lexical and vector search
        cursor = self.collection.find(
            filter_dict,
            sort={'$vector': query.embedding},  # Automatic embedding generation + search
            limit=docFilter.limit,
            projection={'$lexical': 0},
            include_similarity=True,
            include_sort_vector=True,
        )

        # Convert results to your Doc format
        docs = self._convertToDocs(cursor)

        return docs

    def get(self, docFilter: DocFilter, checkCollection: bool = True) -> List[Doc]:
        """
        Retrieve documents matching the filter.
        """
        if checkCollection and not self._doesCollectionExist():
            return []

        collection = self.collection

        filter_dict = self._convertFilter(docFilter)

        # Execute query
        cursor = collection.find(filter=filter_dict, limit=docFilter.limit or 100)

        # Convert to Doc objects
        documents = list(cursor)
        return self._convertToDocs(documents)

    def getPaths(self, parent: str | None = None, offset: int = 0, limit: int = 1000) -> Dict[str, str]:
        """
        List distinct active parent paths, ordered by path, then paged locally.

        Astra collections have no aggregation API. An unsorted cursor follows
        every server page; a server-side sort or limit could truncate the input
        before paths are grouped. Only chunk-zero parent/object metadata is read.
        """
        if not self._doesCollectionExist():
            return {}

        # Build match stage filter
        match_filter = {'meta.chunkId': 0, 'meta.isDeleted': False}

        if parent is not None:
            match_filter['meta.parent'] = parent

        collection = self.collection
        results = collection.find(
            filter=match_filter, projection={'meta.parent': True, 'meta.objectId': True, '_id': False}
        )

        # Choose the lowest object ID for each path so result order does not
        # change page boundaries when Astra returns chunks in a different order.
        paths: Dict[str, str] = {}
        for result in results:
            metadata = result.get('meta') or {}
            if not isinstance(metadata, dict):
                continue
            parent_path = metadata.get('parent')
            object_id = metadata.get('objectId')
            if not isinstance(parent_path, str) or not parent_path:
                continue
            if not isinstance(object_id, str) or not object_id or object_id == CONTROL_OBJECT_ID:
                continue
            if parent_path not in paths or object_id < paths[parent_path]:
                paths[parent_path] = object_id

        return dict(sorted(paths.items())[offset : offset + limit])

    def _objectPage(self, objectIds: List[str], **conditions: Any) -> List[str]:
        """
        Read one page of the chunks of these objects.

        Args:
            objectIds: The object IDs to look for, at most _IN_LIMIT.
            conditions: More metadata fields the chunks must have, by value.

        Returns:
            The object ID of each chunk read.
        """
        found = self.collection.find(
            {'meta.objectId': {'$in': objectIds}, **{f'meta.{field}': value for field, value in conditions.items()}},
            projection={'meta.objectId': True, '_id': False},
            limit=_PAGE_SIZE,
        )
        return [row['meta']['objectId'] for row in found]

    def _trashed(self, objectIds: List[str]) -> List[str]:
        """
        Read one page of the chunks of these objects that are in the trash; see _objectPage.
        """
        return self._objectPage(objectIds, isDeleted=True)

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
        if not chunks:
            return []

        if checkCollection and not self.createCollection(chunks):
            return None

        collection = self.collection

        # Clear the documents list
        documents: List[Dict] = []

        # The objects in the trash, read before anything is replaced, to report them
        trashed = self.trashedObjects(chunks, self._trashed, _IN_LIMIT) if reportTrash else None

        # The objects this batch starts over
        objectIds = self.objectIdsToReplace(chunks)

        def flush():
            """Delete the replaced objects (first call only), then insert the queued documents that have a vector."""
            nonlocal documents
            nonlocal objectIds

            # First, delete existing documents if we have objectIds to delete
            if len(objectIds):
                # Delete all documents with these object IDs
                for objectId in objectIds:
                    collection.delete_many({'meta.objectId': objectId})

            def is_valid_vector(vector):
                magnitude = sum(x * x for x in vector) ** 0.5
                return magnitude > 1e-6

            valid_docs = [doc for doc in documents if is_valid_vector(doc.get('$vector', [1]))]

            # Insert the new documents and replace each stored copy in one request, so a failed write never
            # leaves a chunk missing: the Data API takes at most 100 ids in one $in
            if len(valid_docs):
                ids = [doc['_id'] for doc in valid_docs]
                stored = set()
                for start in range(0, len(ids), 100):
                    found = collection.find({'_id': {'$in': ids[start : start + 100]}}, projection={'_id': True})
                    stored.update(row['_id'] for row in found)
                fresh = [doc for doc in valid_docs if doc['_id'] not in stored]
                if fresh:
                    collection.insert_many(fresh)
                for doc in valid_docs:
                    if doc['_id'] in stored:
                        replacement = {key: value for key, value in doc.items() if key != '_id'}
                        collection.replace_one({'_id': doc['_id']}, replacement, upsert=True)

            # Clear them
            objectIds = []
            documents = []

        ingestedAt = self.ingestionTime()

        # For each document, under its key (chunkKeys): a chunk sent again replaces its stored copy
        for chunk, key in zip(chunks, self.chunkKeys(chunks)):
            # Get the embedding
            embedding = chunk.embedding

            # If we do not have an embedding
            if embedding is None:
                raise Exception('No embedding in document')

            # Handle control document with zero vectors
            if chunk.metadata.objectId == CONTROL_OBJECT_ID and all(x == 0 for x in embedding):
                embedding = [1e-8] * len(embedding)

            # Create the document structure for AstraDB
            document = {
                '_id': str(key),
                '$vector': DataAPIVector(embedding),
                'content': chunk.page_content,
                'meta': self.storedMetadata(chunk.metadata.__dict__, ingestedAt),
            }

            documents.append(document)

            if len(documents) >= 500:
                flush()

        # Flush any remaining documents
        flush()
        return trashed

    @staticmethod
    def _objectFilters(objectIds: List[str]) -> Iterator[Dict]:
        """Yield filters that together match every chunk of the given objects, each with a list the Data API takes."""
        for start in range(0, len(objectIds), _IN_LIMIT):
            yield {'meta.objectId': {'$in': objectIds[start : start + _IN_LIMIT]}}

    def remove(self, objectIds: List[str]) -> None:
        """
        Delete all documents with a matching objectIds from the document store.
        """
        # By definition, if the collection does not exists, there
        # is nothing to delete
        if not self._doesCollectionExist():
            return

        for objectFilter in self._objectFilters(objectIds):
            self.collection.delete_many(objectFilter)
        return

    def removeTrashed(self, objectIds: List[str]) -> List[str]:
        """
        Delete the chunks of the given objects that are still in the trash.

        The Data API deletes each chunk on the condition that it is unchanged since the filter
        matched it, and tests the filter again when it is not, so a chunk restored or written live
        in the meantime stays.

        Args:
            objectIds: The object IDs, matched exactly as given.

        Returns:
            The given object IDs that still have chunks afterwards.
        """
        if not self._doesCollectionExist():
            return []

        for objectFilter in self._objectFilters(objectIds):
            self.collection.delete_many({**objectFilter, 'meta.isDeleted': True})
        return self.objectsFound(objectIds, self._objectPage, _IN_LIMIT)

    def markDeleted(self, objectIds: List[str]) -> None:
        """
        Mark the set of documents with the given objectId as deleted.

        They then will not be returned from the search without specifying deleted=True
        """
        # By definition, if the collection does not exists, there
        # is nothing to mark
        if not self._doesCollectionExist():
            return

        for objectFilter in self._objectFilters(objectIds):
            self.collection.update_many(objectFilter, {'$set': {'meta.isDeleted': True}})
        return

    def markActive(self, objectIds: List[str]) -> None:
        """
        Mark the set of documents with the given objectId as active.

        This occurs if a document now 'comes back' after begin deleted
        """
        # By definition, if the collection does not exists, there
        # is nothing to mark
        if not self._doesCollectionExist():
            return

        for objectFilter in self._objectFilters(objectIds):
            self.collection.update_many(objectFilter, {'$set': {'meta.isDeleted': False}})
        return

    # Since chunks are returned in any order, and a single objectId
    # may contain tens of thousands of chunks, we grave them one
    # group at a time (renderChunkSize), put them into an array,
    # join them and call the callback
    def render(self, objectId: str, callback: Callable[[str], None]) -> None:
        """
        Given an object id, render the complete document.

        Rehydrates all the chunks into the proper order.
        """
        # By definition, if the collection does not exists, there
        # is nothing to render
        if not self._doesCollectionExist():
            return

        # Get the collection
        collection = self.collection

        # Find all chunks for the objectId
        cursor = collection.find(
            {
                'meta.objectId': objectId,
                'meta.isDeleted': False,  # Only get non-deleted chunks
            }
        )

        # Collect all chunks
        chunks = []
        for document in cursor:
            if 'content' not in document or 'meta' not in document:
                continue

            chunks.append({'chunkId': document['meta']['chunkId'], 'content': document['content']})

        # Sort by chunkId in application code (since AstraDB doesn't guarantee order)
        chunks.sort(key=lambda x: x['chunkId'])

        # Reconstruct document
        full_text = ''.join([chunk['content'] for chunk in chunks])
        callback(full_text)
