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
# RocketRide cloud vector store, on the vector door.
#
# A DocumentStoreBase backend whose primitives are calls on the instance's
# vector door (rocketlib's NodeVector, ``self.vector``), one Store per
# instance. The pgvector SQL, the HNSW index, the filtered-scan settings and
# the store's control row all live in the server's vector backend now
# (ai.doors.vector), with the table layout and names it had before the doors (C10): no
# driver, no DSN and no connection is in the engine.
#
# What stays here is what the base asks of a backend, mapped one to one:
#
#   count_documents                           -> info (count)
#   _checkCollectionExists (model, size)      -> info
#   createCollection / _createCollection      -> info, then ensure
#   addChunks                                 -> upsert (in slices)
#
# No read, delete or trash mark asks ``info`` first: each of those
# operations answers an absent collection on the server with the empty result
# the node's existence check returned, and ``info`` reads the setup record,
# which costs a scan of the table. Only a write, the stats tool's model read
# and the row count need what ``info`` says.
#   searchSemantic                            -> search
#   searchKeyword                             -> keyword
#   get                                       -> get
#   remove                                    -> delete
#   removeTrashed                             -> purge
#   markDeleted / markActive                  -> set_deleted
#   listDocuments / countDocuments            -> list
#   getPaths                                  -> paths
#   sampleChunks / projectChunks              -> sample / project
#   render                                    -> render
#
# The score threshold, similarity metric and HNSW settings are this call's
# settings (per-call parameters with config defaults); the collection is the
# node's Table setting, which IInstance hands the Store from the control.
# ------------------------------------------------------------------------------
import json
from typing import Any, Callable, Dict, List, Mapping, Optional

from rocketlib import DoorError, DoorQueryError, DoorRefused, warning
from ai.common.schema import Doc, DocFilter, QuestionText
from ai.common.store import CONTROL_OBJECT_ID, DocumentStoreBase
from ai.common.store.pgvector_store import MIN_SIMILARITY_SCORE

from .IValidator import table_problem

# pgvector HNSW cannot index vectors wider than this many dimensions; the
# server's backend then leaves the collection unindexed, and the node says so.
HNSW_MAX_DIMS = 2000

# The similarity metrics the schema offers, sent to the door as is.
METRICS = ('cosine', 'l2', 'inner_product')

# The chunk fields the door writes (NodeVector.upsert's chunk shape). isDeleted
# is the backend's optional field: the psycopg2 driver stored the document's own
# isDeleted, so a document handed in trashed stayed out of every read.
CHUNK_FIELDS = (
    'objectId',
    'chunkId',
    'content',
    'embedding',
    'parent',
    'nodeId',
    'permissionId',
    'isTable',
    'tableId',
    'isDeleted',
)

# The chunk fields sent only when the document's metadata holds a usable value (DocMetadata extras): the psycopg2
# driver stored a producer's own vectorSize and modelName as given. A vectorSize is sent only as a whole number above
# 0 and a modelName only as a non-empty string; any other value (absent, None, another type, or the 0 and '' a
# document read back from this store carries) is left out, and the server writes the embedding's width and ''.
OPTIONAL_CHUNK_FIELDS = ('vectorSize', 'modelName')

# The most chunks the server's backend takes in one upsert (ai.doors.vector
# MAX_UPSERT_CHUNKS); a larger batch is written in slices of at most this many.
UPSERT_MAX_CHUNKS = 25_000

# The estimated wire bytes one upsert slice may hold. A door frame holds at most
# 65 MiB (ai.doors MAX_FRAME); the estimate below is close but not exact
# (the request's envelope and any re-encoding on the way are not counted), so a
# slice is kept to 48 MiB to stay clear of the frame limit.
UPSERT_TARGET_BYTES = 48 * 1024 * 1024

# The bytes a chunk's JSON spends on the embedding's key, quotes and separators,
# which the estimate adds to the packed vector and the other fields.
_CHUNK_WIRE_OVERHEAD = 32

# A row's column names as Postgres folds them, to the metadata names. The door
# returns the table's rows; a backend that hands back the folded spelling reads
# the same as one that does not.
_KEY_MAP = {
    'objectid': 'objectId',
    'nodeid': 'nodeId',
    'permissionid': 'permissionId',
    'isdeleted': 'isDeleted',
    'chunkid': 'chunkId',
    'istable': 'isTable',
    'tableid': 'tableId',
    'modelname': 'modelName',
    'vectorsize': 'vectorSize',
}

# The metadata a returned chunk carries into its Doc: the row's own fields,
# as the psycopg2 driver kept them, so the get tool's metadata reads the same
# when the backend returns the whole row.
_METADATA_KEYS = frozenset(
    {
        'objectId',
        'nodeId',
        'parent',
        'permissionId',
        'isDeleted',
        'chunkId',
        'isTable',
        'tableId',
        'modelName',
        'vectorSize',
        'id',
    }
)

# The value of a metadata field the row does not have or holds as None, as the psycopg2 driver filled it. isDeleted
# NULL (a document stored with no isDeleted) is no trashed document: DocMetadata holds it as a bool, so it reads False
# (the driver handed the row's dict on unchecked, None included; a Doc is now built, which checks it)
_METADATA_DEFAULTS: Dict[str, Any] = {
    'modelName': '',
    'vectorSize': 0,
    'nodeId': '',
    'parent': '',
    'permissionId': 0,
    'isDeleted': False,
    'isTable': False,
    'tableId': 0,
}


def _filter_json(docFilter: DocFilter) -> Dict[str, Any]:
    """
    Return a DocFilter as the JSON the door takes (its pydantic dump, every field).

    None values are kept: ``limit=None`` is an unbounded read and
    ``isDeleted=None`` the active rows, which a dropped key would not say.

    Args:
        docFilter: The base's filter.

    Returns:
        The filter as a JSON-safe dict.
    """
    return docFilter.model_dump(mode='json')


def _wire_bytes(chunk: Dict[str, Any]) -> int:
    """
    Estimate one door chunk's bytes on the wire.

    The door packs the embedding as base64 of little-endian float32 (4 bytes a
    dimension, 4 characters per 3 bytes); the other fields travel as JSON. The
    JSON is measured with ``ensure_ascii``, which escapes every non-ASCII
    character and so never undercounts its UTF-8.

    Args:
        chunk: The door's chunk dict (``Store._chunk``).

    Returns:
        The estimated bytes.
    """
    embedding = chunk.get('embedding')
    dims = 0 if embedding is None else len(embedding)
    packed = 4 * ((dims * 4 + 2) // 3)
    rest = {key: value for key, value in chunk.items() if key != 'embedding'}
    return packed + len(json.dumps(rest, default=str)) + _CHUNK_WIRE_OVERHEAD


def _replace_units(chunks: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """
    Group a batch into the units no slice may split: each replaced object's chunk 0s, together, at its first chunk.

    The server replaces each object whose chunk 0 is in an upsert: one DELETE of
    those objects, then every row inserted (``_upsert``). Unsliced, a batch
    therefore replaces an object once, however many chunk 0s of it the batch
    holds, and keeps them all. Sliced, every slice holding a chunk 0 of the
    object would replace it again and delete what the earlier slices of this
    batch wrote. So the batch's replacement of an object is placed
    once: all of the object's chunk 0s, in batch order, as one unit at the
    object's first chunk, which no later chunk 0 of it follows. The slice that
    holds the unit replaces the object, before any slice adds to it, and no
    later slice holds a chunk 0 of it, so none replaces it again.

    Every other chunk is a unit of its own, in batch order. A batch whose
    objects each start at their one chunk 0 (every producer's order) keeps its order.

    Args:
        chunks: The door's chunk dicts, in batch order.

    Returns:
        The units, in order; together they hold every chunk once.
    """
    # Step 1: every chunk 0 of each object, in batch order
    zeros: Dict[str, List[Dict[str, Any]]] = {}
    for chunk in chunks:
        if chunk['chunkId'] == 0:
            zeros.setdefault(chunk['objectId'], []).append(chunk)

    # Step 2: an object's chunk 0s as one unit at its first chunk; the objects already placed are not replaced again
    units: List[List[Dict[str, Any]]] = []
    replaced = set()
    for chunk in chunks:
        objectId = chunk['objectId']
        group = zeros.get(objectId)
        if group is not None and objectId not in replaced:
            replaced.add(objectId)
            units.append(group)
        if group is None or chunk['chunkId'] != 0:
            units.append([chunk])
    return units


def _upsert_slices(units: List[List[Dict[str, Any]]]) -> List[List[Dict[str, Any]]]:
    """
    Pack a batch's units into the upserts that carry it, each within the server's bounds.

    A slice holds at most :data:`UPSERT_MAX_CHUNKS` chunks and at most
    :data:`UPSERT_TARGET_BYTES` estimated bytes, in order; a unit is never split.
    A unit over either bound by itself goes alone, and the door refuses it.

    Args:
        units: The chunks, grouped as no slice may split them (one chunk a unit
            when nothing groups them).

    Returns:
        The slices, in order; one slice when the batch fits in one upsert.
    """
    slices: List[List[Dict[str, Any]]] = []
    current: List[Dict[str, Any]] = []
    size = 0
    for unit in units:
        bytes_ = sum(_wire_bytes(chunk) for chunk in unit)
        if current and (len(current) + len(unit) > UPSERT_MAX_CHUNKS or size + bytes_ > UPSERT_TARGET_BYTES):
            slices.append(current)
            current, size = [], 0
        current.extend(unit)
        size += bytes_
    if current:
        slices.append(current)
    return slices


def _reference(chunk: Dict[str, Any]) -> Dict[str, Any]:
    """Name one chunk of a server answer as the tools do."""
    return {'object_id': chunk['objectId'], 'chunk_id': chunk['chunkId'], 'parent': chunk['parent']}


class Store(DocumentStoreBase):
    """The base's primitives over one vector door: the store of one instance, for one call's settings."""

    # listDocuments and countDocuments below implement the optional listing
    # of DocumentStoreBase, so the list_documents tool is offered on this store.
    supports_document_listing = True
    # The server matches objectId exactly, so its upsert names the batch's objects that were in the trash.
    exact_object_match = True
    # The server's purge deletes only rows still in the trash, in one operation.
    supports_purge = True
    # The server samples and projects; only names and positions come back.
    supports_vector_map = True

    def __init__(self, door: Any, config: Mapping):
        """
        Hold the door and this call's settings; nothing is opened until a primitive runs.

        Args:
            door: The instance's vector door for the configured scope
                (``self.vector.scope(word)``, a rocketlib ``NodeVector``).
            config: The call's settings (``IInstance.settings``) with the
                control's collection: collection, score, similarity, hnsw_m
                and hnsw_ef_construction.

        Raises:
            ValueError: The collection is not a valid table name, or the
                similarity metric is not one the schema offers.
        """
        super().__init__('rocketride_vector', config, {})
        self.door = door

        # The collection is interpolated into the server's DDL; it is refused
        # here too so a bad value fails before a door call is made.
        self.collection = (config['collection'] or '').strip()
        if table_problem(self.collection) is not None:
            raise ValueError(
                f'Invalid collection name: {self.collection!r}. Must be a valid PostgreSQL identifier '
                '(letters, digits, underscores; max 63 chars).'
            )

        # The lane's score threshold (DocumentStoreBase._queryDocuments reads it)
        self.threshold_search = config['score']

        # The metric picks the index operator class when the collection is created
        self.metric = config['similarity']
        if self.metric not in METRICS:
            raise ValueError(f'Unsupported similarity metric; use one of {list(METRICS)}')

        # HNSW build settings, used when the collection is first created. The
        # schema bounds them (m in [2, 100], ef_construction in [4, 1000]);
        # pgvector also needs ef_construction >= 2 * m, or CREATE INDEX errors.
        self.hnsw_m = int(config['hnsw_m'])
        self.hnsw_ef_construction = max(int(config['hnsw_ef_construction']), 2 * self.hnsw_m)

        # A collection with more than one setup record is named once per Store,
        # not on every read that finds it
        self._warnedSetupRows = False

    # ------------------------------------------------------------------
    # The collection
    # ------------------------------------------------------------------

    def _info(self, count: bool = False) -> Dict[str, Any]:
        """
        Return the door's ``info`` for this collection: ``{exists, dims, model, setupRows}``, and ``count`` when asked.

        ``info`` is not a cheap catalog lookup: besides the ``pg_tables`` check,
        the server reads the setup record (``WHERE objectId = 'schema'``, a
        column without an index), a scan of the whole table, and ``count``
        adds a ``COUNT(*)``. So no read, delete or trash mark calls it;
        only a write (``_checkCollectionExists``), the stats tool's model
        read (the same), ``count_documents`` and a semantic search without an
        embedding (``_doesCollectionExist``) do.

        A collection with several setup records (two pipelines that created it
        at once, or a mixed-case name the driver kept re-creating) still reads,
        as it did; it is named once in a warning, since its writes are refused.
        The warning comes only from those callers of ``info``: a Store that
        only reads, deletes or marks never says it.

        Args:
            count: Whether to count the collection's rows.

        Returns:
            The door's ``info``.
        """
        info = self.door.info(self.collection, count=count)
        # Once per Store, and only where info still runs (writes, the stats tool, the row count)
        setupRows = info.get('setupRows')
        if info.get('exists') and isinstance(setupRows, int) and setupRows > 1 and not self._warnedSetupRows:
            self._warnedSetupRows = True
            warning(
                f'The collection {self.collection!r} has {setupRows} setup records instead of one: it can be read, '
                'but writes to it are refused. Choose a new collection or table name.'
            )
        return info

    def _doesCollectionExist(self) -> bool:
        """
        Return whether the collection exists, whatever its setup records.

        No read, delete or trash mark asks it first: the server
        answers each of them on an absent collection with the empty result
        this check gave, and goes on a collection with zero or several setup
        records, as the driver's ``pg_tables`` check let them. Its one caller
        is a semantic search without an embedding, which answers ``[]`` on an
        absent collection and refuses on one that exists, as it did.

        Returns:
            True when the door reports it.
        """
        return bool(self._info().get('exists'))

    def _checkCollectionExists(self) -> bool:
        """
        Read the collection's model name and vector size from the door, the way the base reads its control row.

        The control row is the server's now (``ensure`` writes it, ``info``
        reads it), so the base's read of it through ``get`` is replaced here,
        with the base's rule: exactly one setup record, or a refusal. Only a
        write (``createCollection``) and the stats tool's model read come here.

        Returns:
            True when the collection exists; ``vectorSize`` and ``modelName`` are then set.

        Raises:
            Exception: The door failed, or the collection has no setup record or several.
        """
        try:
            info = self._info()
            if not info.get('exists'):
                return False

            # A server without setupRows reports a missing record as no dims
            setupRows = info.get('setupRows')
            if not isinstance(setupRows, int):
                setupRows = 1 if info.get('dims') else 0
            if setupRows != 1 or not info.get('dims'):
                raise Exception(
                    f'Collection setup record is missing or invalid (found {setupRows}, expected 1). '
                    'Choose a new collection or table name.'
                )
            self.vectorSize = int(info['dims'])
            self.modelName = info.get('model') or ''
            return True
        except Exception as e:
            raise Exception(f'Error checking collection: {str(e)}')

    def _createCollection(self, vectorSize: int = 0, modelName: str = '') -> None:
        """
        Create the collection and its HNSW index through the door.

        The server creates the table, the index (with this call's metric and
        HNSW settings) and the control row in one step, and refuses a
        collection that exists with other dims or another model.

        Args:
            vectorSize: The embedding width.
            modelName: The embedding model of the first batch.
        """
        result = self.door.ensure(
            self.collection,
            dims=vectorSize,
            metric=self.metric,
            model=modelName,
            index={'m': self.hnsw_m, 'ef_construction': self.hnsw_ef_construction},
        )
        if result.get('created') and vectorSize > HNSW_MAX_DIMS:
            warning(
                f'pgvector HNSW supports at most {HNSW_MAX_DIMS} dimensions; got {vectorSize} for table '
                f'{self.collection!r}. No index was created; semantic search will use a sequential scan.'
            )

    def createCollection(self, documents: List[Doc]) -> bool:
        """
        Create the collection on first write, or check a batch against the existing one.

        The base's rules and messages, with the control row left to the door:
        ``ensure`` records the model and width, so nothing is written here.

        Args:
            documents: The batch about to be written.

        Returns:
            True when the batch may be written.

        Raises:
            Exception: A document lacks its embedding or model, or does not match the collection or the batch.
        """
        with self.collectionLock:
            # Step 1: an existing collection fixes the model and the width
            if self._checkCollectionExists():
                for doc in documents:
                    self._checkDocumentEmbedding(doc)
                    if doc.embedding_model != self.modelName:
                        raise Exception(
                            f'The collection uses {self.modelName} but the document was encoded with {doc.embedding_model}'
                        )
                    if len(doc.embedding) != self.vectorSize:
                        raise Exception(
                            f'The collection uses a vector size of {self.vectorSize} but the document has {len(doc.embedding)} vector size'
                        )
                return True

            if not len(documents):
                return True

            # Step 2: a new collection takes the first document's model and width;
            # the whole batch is checked before the collection is created
            for doc in documents:
                self._checkDocumentEmbedding(doc)
            modelName = documents[0].embedding_model
            vectorSize = len(documents[0].embedding)
            for doc in documents:
                if doc.embedding_model != modelName:
                    raise Exception('All documents must have the same embedding model')
                if len(doc.embedding) != vectorSize:
                    raise Exception('All documents must have the same vector size')

            # Step 3: create it, and remember what it holds
            self._createCollection(vectorSize, modelName)
            self.vectorSize = vectorSize
            self.modelName = modelName
        return True

    def count_documents(self) -> int:
        """
        Return the number of rows (chunks) in the collection, as the door counts them.

        The one caller that asks the door to count (``COUNT(*)``); every other
        ``info`` is the existence check and the setup record alone.

        Returns:
            The row count; 0 when the collection does not exist.
        """
        info = self._info(count=True)
        return int(info.get('count') or 0) if info.get('exists') else 0

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    def _to_docs(self, chunks: List[Dict[str, Any]], scored: bool) -> List[Doc]:
        """
        Turn the door's chunks into Docs, with the metadata the psycopg2 driver gave.

        A returned Doc carries no embedding, as the driver's never did, so no
        read asks the door for embeddings (``with_embeddings`` stays False):
        the vectors would only fill the reply's size cap.

        Args:
            chunks: The rows the door returned.
            scored: True for a semantic search: its rows carry ``score``, and
                one below the fixed floor is dropped, as before.

        Returns:
            The documents, in the door's order.
        """
        docs: List[Doc] = []
        for chunk in chunks:
            # Step 1: the metadata, under the metadata names, defaults filled
            renamed = {_KEY_MAP.get(key, key): value for key, value in chunk.items()}
            metadata = {key: value for key, value in renamed.items() if key in _METADATA_KEYS}
            for key, default in _METADATA_DEFAULTS.items():
                if metadata.get(key) is None:
                    metadata[key] = default

            # Step 2: the score; a search below the floor is not a match
            score = 0.0
            if scored and chunk.get('score') is not None:
                score = float(chunk['score'])
                if score < MIN_SIMILARITY_SCORE:
                    continue

            docs.append(Doc(score=score, page_content=chunk.get('content'), metadata=metadata))
        return docs

    def searchSemantic(self, query: QuestionText, docFilter: DocFilter) -> List[Doc]:
        """
        Search the collection by embedding.

        The call's similarity metric ranks this search (a per-call metric
        works on an existing collection, as the operator did). The results
        are cut at the fixed 0.20 floor, as the psycopg2 driver cut them; the
        call's score threshold only decides the exact retry: when nothing
        scores at or above max(0.20, threshold), the backend retries without
        the index, as the driver's searchSemantic did.

        Args:
            query: The question; its ``embedding`` (a list or a numpy array) is sent as is.
            docFilter: The filter; its ``limit`` is the search limit (None: unbounded, exact).

        Returns:
            The matches with their scores, at or above the 0.20 floor.

        Raises:
            Exception: The question has no embedding.
        """
        # No info first: the server answers an absent collection with no rows. Without an
        # embedding there is nothing to send, and the answer is still [] on an absent collection
        if query.embedding is None:
            if not self._doesCollectionExist():
                return []
            raise Exception('To use semantic search, you must bind to an embedding module')

        chunks = self.door.search(
            self.collection,
            query.embedding,
            limit=docFilter.limit,
            filter=_filter_json(docFilter),
            min_score=MIN_SIMILARITY_SCORE,
            ef_search=None,
            metric=self.metric,
            exact_retry_below=self._retry_threshold(),
        )
        return self._to_docs(chunks, scored=True)

    def _retry_threshold(self) -> float:
        """
        Return the score below which a search with no match retries exactly: max(0.20, the call's threshold).

        A threshold that is not a number counts as the floor, as the driver's searchSemantic read it.

        Returns:
            The retry threshold.
        """
        try:
            return max(MIN_SIMILARITY_SCORE, float(self.threshold_search))
        except (TypeError, ValueError):
            return MIN_SIMILARITY_SCORE

    def searchKeyword(self, query: QuestionText, docFilter: DocFilter) -> List[Doc]:
        """
        Search the collection's content for the question's text.

        Args:
            query: The question; its ``text`` is what the content must contain.
            docFilter: The filter; its ``limit`` is the search limit.

        Returns:
            The matching chunks, unscored.
        """
        # No info first: the server answers an absent collection with no rows.
        # The question's text, not the object: the psycopg2 driver formatted the
        # QuestionText itself into its LIKE pattern, which no content contained
        chunks = self.door.keyword(self.collection, query.text, limit=docFilter.limit, filter=_filter_json(docFilter))
        return self._to_docs(chunks, scored=False)

    def get(self, docFilter: DocFilter, checkCollection: bool = True) -> List[Doc]:
        """
        Return the chunks a filter selects, ordered by object and chunk.

        Args:
            docFilter: The filter, with its ``limit`` and ``offset``.
            checkCollection: The base's argument, taken and not needed: no check is
                made first, as the server answers an absent collection with no rows.

        Returns:
            The chunks.
        """
        chunks = self.door.get(
            self.collection, filter=_filter_json(docFilter), limit=docFilter.limit, offset=docFilter.offset
        )
        return self._to_docs(chunks, scored=False)

    def listDocuments(
        self, parent: str | None = None, offset: int = 0, limit: int = 100, deleted: bool = False
    ) -> List[Dict[str, Any]]:
        """
        List documents one by one, ordered by object ID.

        Args:
            parent: An exact parent path to filter on, or None for every path.
            offset: The number of documents to skip.
            limit: The maximum number of documents to return.
            deleted: False lists active documents, True the soft-deleted ones.

        Returns:
            One dict per document: object_id, parent (the lowest of its chunks' parents) and chunk_count.
        """
        # No info first: the server lists an absent collection as no items
        listing = self.door.list(self.collection, parent=parent, deleted=deleted, offset=offset, limit=limit)
        return [
            {'object_id': item['objectId'], 'parent': item.get('parent'), 'chunk_count': item.get('chunks', 0)}
            for item in listing.get('items', [])
        ]

    def countDocuments(self, parent: str | None = None, deleted: bool = False) -> int:
        """
        Count the documents listDocuments pages through for the same filter.

        Args:
            parent: An exact parent path to filter on, or None for every path.
            deleted: False counts active documents, True the soft-deleted ones.

        Returns:
            The number of distinct object IDs: the listing's ``total``.
        """
        # No info first: the server lists an absent collection with a total of 0.
        # The listing carries the total of its filter; one row is the least a page asks for
        listing = self.door.list(self.collection, parent=parent, deleted=deleted, offset=0, limit=1)
        return int(listing.get('total') or 0)

    def getPaths(self, parent: str | None = None, offset: int = 0, limit: int = 1000) -> Dict[str, str]:
        """
        Return one object ID per distinct parent path (active documents, never the control row).

        Args:
            parent: An exact parent path, or None for every path.
            offset: The number of paths to skip.
            limit: The maximum number of paths to return.

        Returns:
            Parent path to object ID.
        """
        # No info first: the server answers an absent collection with no paths
        return dict(self.door.paths(self.collection, parent=parent, offset=offset, limit=limit))

    def render(self, objectId: str, callback: Callable[[str], None]) -> None:
        """
        Send an object's text, its chunks joined in chunk order, to ``callback``.

        Args:
            objectId: The object to render.
            callback: Called once with the text; not called when the object has none.
        """
        # No info first: the server renders an absent collection's object as '', and '' calls nothing
        text = self.door.render(self.collection, objectId)
        if text:
            callback(text)

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    @staticmethod
    def _chunk(doc: Doc) -> Dict[str, Any]:
        """
        Return one Doc as the door's chunk: the table's writable fields, nothing else.

        DocMetadata carries fields the table has no column for (signature,
        and anything its extra='allow' config lets through), so only the
        chunk fields are sent. The embedding goes as the Doc holds it (a list
        or a numpy array); the door packs it as float32.

        ``isDeleted`` is always sent, as the metadata holds it: True stores a
        trashed document, and None (also a metadata without it) is the NULL
        the driver stored, which no read returns as active.

        ``vectorSize`` is sent only when the metadata holds a whole number
        above 0 (a bool is no number here), and ``modelName`` only when it
        holds a non-empty string, so a producer's own values are stored as
        the driver stored them. Any other value is left out and the server
        writes the embedding's width and ``''``: a producer whose metadata
        holds them as another type writes as it did when they were dropped,
        and a document read back from this store (0 and ``''`` where the row
        held nothing) is written again with the server's values.

        Args:
            doc: The document chunk.

        Returns:
            The chunk dict.
        """
        meta = doc.metadata
        chunk = {
            'objectId': meta.objectId,
            'chunkId': meta.chunkId,
            'content': doc.page_content,
            'embedding': doc.embedding,
            'parent': meta.parent,
            'nodeId': meta.nodeId,
            'permissionId': meta.permissionId,
            'isTable': meta.isTable,
            'tableId': meta.tableId,
            'isDeleted': meta.isDeleted,
        }
        size = getattr(meta, 'vectorSize', None)
        if isinstance(size, int) and not isinstance(size, bool) and size > 0:
            chunk['vectorSize'] = size
        model = getattr(meta, 'modelName', None)
        if isinstance(model, str) and model:
            chunk['modelName'] = model
        return chunk

    def addChunks(
        self, chunks: List[Doc], checkCollection: bool = True, reportTrash: bool = False
    ) -> Optional[List[str]]:
        """
        Write a batch through ``upsert``, in which the server replaces each object whose chunk 0 the batch holds.

        Any other chunk replaces the stored row of its object and chunk ID.

        A batch within the server's bounds (:data:`UPSERT_MAX_CHUNKS` chunks,
        :data:`UPSERT_TARGET_BYTES` on the wire) is one upsert, and the
        replacement and the insert are one unit there: an invalid new chunk
        leaves the stored document as it was. A larger batch, which the
        driver wrote in one transaction, is written in slices, in batch order,
        with every chunk 0 of each replaced object together, ahead of its other
        chunks (:func:`_replace_units`), so the one slice that replaces an
        object comes before the slices that add to it and no later slice
        replaces it again: the rows kept are the unsliced upsert's, which
        replaces an object once a batch however many chunk 0s of it the batch
        holds (one chunk ID sent twice in one batch is the exception: a later
        slice replaces an earlier slice's copy). Every slice goes inside ONE transaction on the door: a slice that
        fails rolls back every slice, so the
        batch is whole or not written, as the driver's was. The transaction
        takes one of the target's open transaction slots only for a sliced
        batch; a batch that fits is its own unit, as before.

        A document whose objectId is the collection's setup record id is
        refused before anything is written: that object holds the
        collection's model and width, which only ``ensure`` writes.

        A checked batch names its embedding model on every upsert: the server
        refuses the write when the collection holds another model, so the
        check ``createCollection`` made on reading the collection is made again
        where the rows are written. An unchecked batch names none, as the
        driver checked nothing for it.

        Args:
            chunks: The batch to write.
            checkCollection: Whether to create or check the collection first.
            reportTrash: Not read: the server's answer names the objects either way.

        Returns:
            The batch's objects that were in the trash, as the server's upserts name them; None from an
            older server, whose answer does not say.

        Raises:
            ValueError: A document's objectId is the setup record's id.
        """
        if not chunks:
            return
        for chunk in chunks:
            if chunk.metadata.objectId == CONTROL_OBJECT_ID:
                raise ValueError(
                    f"objectId '{CONTROL_OBJECT_ID}' is reserved for the collection's setup record; "
                    'a document cannot be written under it'
                )
        if checkCollection and not self.createCollection(chunks):
            return

        # The model every document of a checked batch was found to be encoded with
        model = chunks[0].embedding_model if checkCollection else None
        rows = [self._chunk(chunk) for chunk in chunks]
        slices = _upsert_slices([[row] for row in rows])
        if len(slices) == 1:
            return self.door.upsert(self.collection, slices[0], model=model).get('wasTrashed')

        # Each replaced object's chunk 0s as one unit at its first chunk; moving them can
        # change where the slices fall, so slice again
        slices = _upsert_slices(_replace_units(rows))

        # Every slice in one transaction: the whole batch or none of it
        was_trashed: List[str] = []
        checked = True
        self.door.begin()
        try:
            for part in slices:
                answer = self.door.upsert(self.collection, part, model=model)
                named = answer.get('wasTrashed')
                checked = checked and named is not None
                was_trashed += [name for name in named or [] if name not in was_trashed]
            self.door.commit()
        except BaseException:
            # A failed commit leaves no transaction to roll back; anything else is rolled back here. A rollback
            # that fails does not replace the error that stopped the write: it is named in a warning, and a
            # transaction the door still holds open is let go with its handle (the server rolls it back on close)
            if self.door.in_transaction:
                try:
                    self.door.rollback()
                except Exception as e:
                    warning(f'Rolling back the vector write failed: {e}')
                    if self.door.in_transaction:
                        self.door.close()
            raise
        return was_trashed if checked else None

    def remove(self, objectIds: List[str]) -> None:
        """
        Delete every chunk of the given objects for good.

        Args:
            objectIds: The object IDs.
        """
        # No info first: the server deletes nothing from an absent collection, without an error
        self.door.delete(self.collection, list(objectIds))

    def removeTrashed(self, objectIds: List[str]) -> List[str]:
        """
        Delete the chunks of the given objects that are still in the trash.

        Args:
            objectIds: The object IDs.

        Returns:
            The given object IDs that still have chunks afterwards.
        """
        return list(self._newer(self.door.purge, object_ids=list(objectIds)).get('kept') or [])

    def sampleChunks(self, parent: Optional[str], limit: int, seed: int) -> Dict[str, Any]:
        """Return a seeded sample of the live chunks; see DocumentStoreBase."""
        answer = self._mapped(self.door.sample, parent=parent, limit=limit, seed=seed)
        return {'chunks': [_reference(chunk) for chunk in answer['chunks']], 'total': answer['total']}

    def projectChunks(self, parent: Optional[str], limit: int, seed: int) -> Dict[str, Any]:
        """Return positions on a map of that sample; see DocumentStoreBase."""
        answer = self._mapped(self.door.project, parent=parent, limit=limit, seed=seed)
        points = [{**_reference(point), 'x': point['x'], 'y': point['y']} for point in answer.pop('points')]
        return {'points': points, **answer}

    def _mapped(self, operation: Callable[..., Dict[str, Any]], **arguments: Any) -> Dict[str, Any]:
        """
        Run one of the server's map operations.

        Raises:
            ValueError: The server refused it, or it was too much for one reply or for the time limit; the
                text is the server's.
        """
        try:
            return self._newer(operation, **arguments)
        except DoorRefused as e:
            raise ValueError(str(e)) from None
        except DoorQueryError as e:
            if e.kind not in ('overflow', 'timeout'):
                raise
            raise ValueError(str(e)) from None

    def _newer(self, operation: Callable[..., Dict[str, Any]], **arguments: Any) -> Dict[str, Any]:
        """
        Run an operation that a server from before it does not have.

        Raises:
            NotImplementedError: The server is from before it: nothing ran, and the tools return the text.
        """
        try:
            return operation(self.collection, **arguments)
        except DoorError as e:
            # What a server's channel answers to a command it does not have, before any door is asked
            if 'command not allowed' not in str(e):
                raise
            sentence = 'the server this pipeline runs on is too old for it; update the server'
            raise NotImplementedError(sentence) from None

    def _set_deleted(self, objectIds: List[str], deleted: bool) -> Optional[int]:
        """
        Set or clear the deleted mark of the given objects.

        Args:
            objectIds: The object IDs.
            deleted: True moves them to the trash, False takes them out.

        Returns:
            The chunk rows the door matched (0 when the collection does not
            exist), or None when the door did not report a count.
        """
        # No info first: the server answers an absent collection with {'updated': 0}
        updated = self.door.set_deleted(self.collection, list(objectIds), deleted).get('updated')
        return updated if isinstance(updated, int) and not isinstance(updated, bool) and updated >= 0 else None

    def markDeleted(self, objectIds: List[str]) -> Optional[int]:
        """
        Move the given objects to the trash.

        Args:
            objectIds: The object IDs.

        Returns:
            The chunk rows matched, or None when not reported.
        """
        return self._set_deleted(objectIds, True)

    def markActive(self, objectIds: List[str]) -> Optional[int]:
        """
        Take the given objects out of the trash.

        Args:
            objectIds: The object IDs.

        Returns:
            The chunk rows matched, or None when not reported.
        """
        return self._set_deleted(objectIds, False)
