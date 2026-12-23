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
# Interface implementation for the Postgres store
# ------------------------------------------------------------------------------
import json
import os
from contextlib import contextmanager
from depends import depends

requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
depends(requirements)

from typing import List, Callable, Dict, Any, Iterator, Mapping, cast

import psycopg2

from ai.common.schema import Doc, DocFilter, DocMetadata, QuestionText
from ai.common.store import CONTROL_OBJECT_ID, vector_map
from ai.common.store.pgvector_store import MIN_SIMILARITY_SCORE, PgVectorStoreBase
from .IValidator import VALID_TABLE

# SQL Queries
SQL_QUERIES = {
    'check_collection_exists': "SELECT EXISTS (SELECT FROM pg_tables WHERE schemaname = 'public' AND tablename = %s)",
    # fmt: off
    'create_collection': (
        'CREATE TABLE IF NOT EXISTS {collection} (id bigserial PRIMARY KEY, content text, objectId text, nodeId text, parent text, permissionId int, isDeleted boolean, chunkId int, isTable boolean, tableId int, vectorSize int, modelName text, embedding vector({vector_size}));'
    ),
    # fmt: on
    'count_documents': 'SELECT COUNT(*) FROM {collection}',
    'search_keyword': 'SELECT * FROM {collection} WHERE content LIKE %s {where_clause} LIMIT %s',
    'get_documents': 'SELECT * FROM {collection} {where_clause} ORDER BY objectId, chunkId, id LIMIT %s OFFSET %s',
    # One row per distinct parent (the first document under it), so offset and
    # limit count paths, which is what the objdir tool pages over.
    'get_paths': 'SELECT DISTINCT ON (parent) parent, objectId FROM {collection} WHERE {where_clause} ORDER BY parent, objectId, id OFFSET %s LIMIT %s',
    'list_documents': 'SELECT objectId, MIN(parent), COUNT(*) FROM {collection} WHERE {where_clause} GROUP BY objectId ORDER BY objectId OFFSET %s LIMIT %s',
    'count_listed_documents': 'SELECT COUNT(DISTINCT objectId) FROM {collection} WHERE {where_clause}',
    'insert_chunk': 'INSERT INTO {collection} ({columns}) VALUES ({placeholders})',
    'delete_by_object_ids': 'DELETE FROM {collection} WHERE objectId = ANY(%s)',
    'delete_trashed': 'DELETE FROM {collection} WHERE objectId = ANY(%s) AND isDeleted',
    'delete_by_chunk_keys': (
        'DELETE FROM {collection} WHERE (objectId, chunkId) IN '
        '(SELECT k->>0, (k->>1)::bigint FROM jsonb_array_elements(%s::jsonb) AS k)'
    ),
    'trashed_object_ids': 'SELECT DISTINCT objectId FROM {collection} WHERE objectId = ANY(%s) AND isDeleted',
    'mark_deleted': 'UPDATE {collection} SET isDeleted = TRUE WHERE objectId = ANY(%s)',
    'mark_active': 'UPDATE {collection} SET isDeleted = FALSE WHERE objectId = ANY(%s)',
    'render_document': 'SELECT content, chunkId FROM {collection} WHERE objectId = %s AND chunkId >= %s AND chunkId < %s ORDER BY chunkId',
}


# The writable columns defined by create_collection. DocMetadata carries
# fields the table has no column for (signature, and anything its
# extra='allow' config lets through), so an insert must take these only.
CHUNK_COLUMNS = (
    'content',
    'objectId',
    'nodeId',
    'parent',
    'permissionId',
    'isDeleted',
    'chunkId',
    'isTable',
    'tableId',
    'vectorSize',
    'modelName',
    'embedding',
)


class Store(PgVectorStoreBase):
    # listDocuments and countDocuments below implement the optional listing
    # of DocumentStoreBase, so the list_documents tool is offered on this store.
    supports_document_listing = True
    # objectId is a text column matched with =, so a write can find exactly one object's rows.
    exact_object_match = True
    # removeTrashed below deletes only rows still in the trash, in one statement.
    supports_purge = True
    # sampleChunks and projectChunks below; the vectors are read into this process and go no further.
    supports_vector_map = True

    apikey: str | None = None
    node: str = 'postgres'
    collection: str = ''
    database: str = ''
    vectorSize: int = 0
    renderChunkSize: int = 32 * 1024 * 1024
    similarity: str = 'Cosine'
    client: Any | None = None
    server: Any | None = None
    similarityDict: dict = {'cosine': '<=>', 'l2': '<->', 'inner_product': '<#>'}

    def __init__(self, provider: str, config: Mapping, bag: Dict[str, Any], client: Any):
        """
        Initialize the postgres vector store on the caller's connection.

        The node holds no address, user or password: it works on the session
        the IGlobal opened with the caller's connection, which every store of
        that caller shares.

        @param provider: The name of the provider.
        @param config: The resolved node config (defaults applied, keys by short name).
        @param bag: A dictionary of additional parameters.
        @param client: The caller's login (``IGlobal.Login``), which opens
            this store's own session.
        """
        # Init the base
        super().__init__(provider, config, bag)

        # Save our parameters - validate to prevent SQL injection via .format()
        self.collection = (config['collection'] or '').strip()
        if not self.collection or not VALID_TABLE.fullmatch(self.collection):
            raise ValueError(
                f'Invalid collection name: {self.collection!r}. Must be a valid PostgreSQL identifier (letters, digits, underscores; max 63 chars).'
            )

        # The database is the node's own field, which its connection must allow
        self.database = (config['database'] or '').strip()

        self.threshold_search = config['score']

        # The similarity metric is an enum of the schema: the operator class follows it
        self.similarity = self.similarityDict[config['similarity']]

        # This store's own session, opened with the caller's login. Reads must not
        # hold transactions between calls, and the base's lock keeps a search's
        # SET LOCAL and its query to themselves on this connection.
        self.client = client.connect()

        return

    def close(self) -> None:
        """
        Close this store's session; the IGlobal closes every store it holds when the control ends.
        """
        connection, self.client = self.client, None
        if connection is not None:
            connection.close()

    def __del__(self):
        """
        Deinitializes the postgres client.
        """
        # Deinit everything we did
        self.collection = ''
        self.renderChunkSize = 0
        self.similarity = 'cosine'

        # Close the client to omit memory leaks
        if self.client is not None:
            self.client.close()
        self.client = None

        self.vectorSize = 0

    def _doesCollectionExist(self) -> bool:
        """
        Check if the collection exists.

        @returns: True if the collection exists, False otherwise.
        """
        with self._cursor() as cur:
            cur.execute(SQL_QUERIES['check_collection_exists'], (self.collection,))
            return cur.fetchone()[0]

    def _createCollection(self, vectorSize: int = 0) -> None:
        """
        Create a collection.

        @param vectorSize: The size of the vector.
        """
        with self._cursor() as cur:
            cur.execute(SQL_QUERIES['create_collection'].format(collection=self.collection, vector_size=vectorSize))

    def _convertFilter(self, docFilter: DocFilter) -> tuple[str, list]:
        """
        Build the generic filter based on required permissions, node, parent, etc.

        @param docFilter: The document filter.
        @returns: A tuple containing the WHERE clause string and a list of parameters.
        """
        where_clauses = []
        params = []

        if docFilter.nodeId is not None:
            where_clauses.append('nodeId = %s')
            params.append(docFilter.nodeId)

        if docFilter.isTable is not None:
            where_clauses.append('isTable = %s')
            params.append(docFilter.isTable)

        if docFilter.tableIds is not None:
            where_clauses.append('tableId = ANY(%s)')
            params.append(list(docFilter.tableIds))

        if docFilter.parent is not None:
            where_clauses.append('parent = %s')
            params.append(docFilter.parent)

        if docFilter.permissions is not None:
            where_clauses.append('permissionId = ANY(%s)')
            params.append(list(docFilter.permissions))

        if docFilter.objectIds is not None:
            where_clauses.append('objectId = ANY(%s)')
            params.append(list(docFilter.objectIds))

        if docFilter.isDeleted is None or not docFilter.isDeleted:
            where_clauses.append('isDeleted = %s')
            params.append(False)

        if docFilter.chunkIds is not None:
            where_clauses.append('chunkId = ANY(%s)')
            params.append(list(docFilter.chunkIds))

        if docFilter.minChunkId is not None:
            where_clauses.append('chunkId >= %s')
            params.append(docFilter.minChunkId)

        if docFilter.maxChunkId is not None:
            where_clauses.append('chunkId <= %s')
            params.append(docFilter.maxChunkId)

        if not where_clauses:
            return '', []

        where_sql = ' AND '.join(where_clauses)
        return 'WHERE ' + where_sql, params

    def _convertToDocs(self, points: List[Any]) -> List[Doc]:
        """
        Convert a list of points or records to a docGroup.

        @param points: A list of points or records.
        @returns: A list of documents.
        """
        docs: List[Doc] = []

        # Now, add the documents to the results
        for point in points:
            # Get the payload content and metadata
            metadata_dict = {k: v for k, v in point.items() if k not in {'content', 'embedding', 'distance'}}

            key_map = {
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

            renamed_metadata = {key_map.get(k, k): v for k, v in metadata_dict.items()}

            # Create a new dictionary with only the expected keys
            expected_keys = [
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
            ]
            filtered_metadata = {k: v for k, v in renamed_metadata.items() if k in expected_keys}

            # Ensure modelName and vectorSize have default values if not present or None
            if 'modelName' not in filtered_metadata or filtered_metadata['modelName'] is None:
                filtered_metadata['modelName'] = ''
            if 'vectorSize' not in filtered_metadata or filtered_metadata['vectorSize'] is None:
                filtered_metadata['vectorSize'] = 0

            # Ensure other fields have default values if not present or None
            if 'nodeId' not in filtered_metadata or filtered_metadata['nodeId'] is None:
                filtered_metadata['nodeId'] = ''
            if 'parent' not in filtered_metadata or filtered_metadata['parent'] is None:
                filtered_metadata['parent'] = ''
            if 'permissionId' not in filtered_metadata or filtered_metadata['permissionId'] is None:
                filtered_metadata['permissionId'] = 0
            if 'isTable' not in filtered_metadata or filtered_metadata['isTable'] is None:
                filtered_metadata['isTable'] = False
            if 'tableId' not in filtered_metadata or filtered_metadata['tableId'] is None:
                filtered_metadata['tableId'] = 0

            metadata = cast(DocMetadata, filtered_metadata)
            content = point.get('content')

            score = 0.0
            if 'distance' in point and point['distance'] is not None:
                distance = point['distance']
                if self.similarity == '<=>':  # cosine
                    score = 1 - distance
                elif self.similarity == '<->':  # l2
                    score = 1 / (1 + distance)
                elif self.similarity == '<#>':  # inner product
                    score = -distance
                else:
                    score = 1 - distance

                # Ignore it if it doesn't have a high enough score
                if score < MIN_SIMILARITY_SCORE:
                    continue
            else:
                score = 0.0

            # Create a new document
            doc = Doc(score=score, page_content=content, metadata=metadata)

            # Append it to this documents chunks
            docs.append(doc)

        # Return it
        return docs

    def count_documents(self) -> int:
        """
        Return the number of vectors in the document store, not the number of documents themselves.

        @returns: The number of documents in the document store.
        """
        if not self._doesCollectionExist():
            return 0

        with self._cursor() as cur:
            cur.execute(SQL_QUERIES['count_documents'].format(collection=self.collection))
            return cur.fetchone()[0]

    def searchKeyword(self, query: QuestionText, docFilter: DocFilter) -> List[Doc]:
        """
        Perform a keyword search.

        @param query: The query to search for.
        @param docFilter: The document filter.
        @returns: A list of documents that match the query.
        """
        if not self._doesCollectionExist():
            return []

        where_sql, params = self._convertFilter(docFilter)
        query_params = [f'%{query}%'] + params

        with self._cursor() as cur:
            where_clause = ('AND ' + where_sql.split('WHERE ')[1]) if where_sql else ''
            cur.execute(
                SQL_QUERIES['search_keyword'].format(collection=self.collection, where_clause=where_clause),
                query_params + [docFilter.limit],
            )
            results = cur.fetchall()

        # Convert results to dictionary
        points = [dict(zip([desc[0] for desc in cur.description], row)) for row in results]
        return self._convertToDocs(points)

    def get(self, docFilter: DocFilter, checkCollection: bool = True) -> List[Doc]:
        """
        Retrieve document groups matching a given filter.

        @param docFilter: The document filter.
        @param checkCollection: Whether to check if the collection exists.
        @returns: A list of documents that match the filter.
        """
        if checkCollection and not self._doesCollectionExist():
            return []

        where_sql, params = self._convertFilter(docFilter)

        with self._cursor() as cur:
            cur.execute(
                SQL_QUERIES['get_documents'].format(collection=self.collection, where_clause=where_sql),
                params + [docFilter.limit, docFilter.offset],
            )
            results = cur.fetchall()

        points = [dict(zip([desc[0] for desc in cur.description], row)) for row in results]
        return self._convertToDocs(points)

    def _listingFilter(self, parent: str | None, deleted: bool) -> tuple[str, list]:
        """
        Build the WHERE clause shared by listDocuments and countDocuments.

        Selects the chunks in one state (active or soft-deleted) and never the
        store's own control row, which carries isDeleted like a trashed document.
        All values are bound parameters; the collection name is validated in __init__.
        """
        where_clauses = ['isDeleted = %s', 'objectId <> %s']
        params: list = [bool(deleted), CONTROL_OBJECT_ID]
        if parent is not None:
            where_clauses.append('parent = %s')
            params.append(parent)
        return ' AND '.join(where_clauses), params

    def listDocuments(
        self, parent: str | None = None, offset: int = 0, limit: int = 100, deleted: bool = False
    ) -> List[Dict[str, Any]]:
        """
        List documents one by one, ordered by object ID.

        @param parent: An exact parent path to filter on, or None for every path.
        @param offset: The number of documents to skip.
        @param limit: The maximum number of documents to return.
        @param deleted: False lists active documents, True the soft-deleted ones.
        @returns: One dict per document: object_id, parent (the lowest of its chunks' parents) and chunk_count.
        """
        if not self._doesCollectionExist():
            return []

        where_sql, params = self._listingFilter(parent, deleted)
        with self._cursor() as cur:
            cur.execute(
                SQL_QUERIES['list_documents'].format(collection=self.collection, where_clause=where_sql),
                params + [offset, limit],
            )
            rows = cur.fetchall()

        return [
            {'object_id': object_id, 'parent': parent_path, 'chunk_count': count}
            for object_id, parent_path, count in rows
        ]

    def countDocuments(self, parent: str | None = None, deleted: bool = False) -> int:
        """
        Count the documents listDocuments pages through for the same filter.

        @param parent: An exact parent path to filter on, or None for every path.
        @param deleted: False counts active documents, True the soft-deleted ones.
        @returns: The number of distinct object IDs.
        """
        if not self._doesCollectionExist():
            return 0

        where_sql, params = self._listingFilter(parent, deleted)
        with self._cursor() as cur:
            cur.execute(
                SQL_QUERIES['count_listed_documents'].format(collection=self.collection, where_clause=where_sql),
                params,
            )
            return cur.fetchone()[0]

    def getPaths(self, parent: str | None = None, offset: int = 0, limit: int = 1000) -> Dict[str, str]:
        """
        Retrieve unique parent paths.

        @param parent: The parent path.
        @param offset: The offset to start from.
        @param limit: The maximum number of paths to return.
        @returns: A dictionary of parent paths and their object IDs.
        """
        if not self._doesCollectionExist():
            return {}

        # Never the store's own control row or a soft-deleted document (both
        # carry isDeleted). DISTINCT ON keeps one row per parent, so a document
        # is listed whatever chunk IDs it has.
        where_clauses = ['isDeleted = FALSE']
        params = []

        if parent is not None:
            where_clauses.append('parent = %s')
            params.append(parent)

        where_sql = ' AND '.join(where_clauses)

        with self._cursor() as cur:
            cur.execute(
                SQL_QUERIES['get_paths'].format(collection=self.collection, where_clause=where_sql),
                params + [offset, limit],
            )
            results = cur.fetchall()

        paths = {row[0]: row[1] for row in results}
        return paths

    def addChunks(self, chunks: List[Doc], checkCollection: bool = True, reportTrash: bool = False) -> List[str] | None:
        """
        Add document chunks to the document store.

        @param chunks: A list of documents to add.
        @param checkCollection: Whether to check if the collection exists.
        @param reportTrash: Look for the batch's objects in the trash, which scans the table.
        @return: The batch's objects that were in the trash; None when not asked.
        """
        if not chunks:
            return

        if checkCollection and not self.createCollection(chunks):
            return

        objectIds = self.objectIdsToReplace(chunks)
        keys = [list(self._getDocKey(chunk)) for chunk in chunks if chunk.metadata.objectId not in objectIds]
        # Replace in one transaction: an invalid new chunk must leave the
        # previously stored document intact.
        with self._transaction() as cur:
            # The objects in the trash, read before anything is replaced, to report them
            objects = list(dict.fromkeys(chunk.metadata.objectId for chunk in chunks))
            in_trash = set()
            if reportTrash:
                cur.execute(SQL_QUERIES['trashed_object_ids'].format(collection=self.collection), (objects,))
                in_trash = {row[0] for row in cur.fetchall()}
            if objectIds:
                cur.execute(SQL_QUERIES['delete_by_object_ids'].format(collection=self.collection), (objectIds,))
            if keys:
                cur.execute(SQL_QUERIES['delete_by_chunk_keys'].format(collection=self.collection), (json.dumps(keys),))
            for chunk in chunks:
                data = {'content': chunk.page_content, **chunk.metadata.model_dump(), 'embedding': chunk.embedding}
                if 'vectorSize' not in data or data['vectorSize'] is None:
                    data['vectorSize'] = len(chunk.embedding) if chunk.embedding else 0
                if 'modelName' not in data or data['modelName'] is None:
                    data['modelName'] = ''
                # Only the table's columns: DocMetadata.model_dump() also
                # yields signature and any extra keys, which have none.
                data = {key: value for key, value in data.items() if key in CHUNK_COLUMNS}
                columns = ', '.join(data.keys())
                placeholders = ', '.join(['%s'] * len(data))
                cur.execute(
                    SQL_QUERIES['insert_chunk'].format(
                        collection=self.collection, columns=columns, placeholders=placeholders
                    ),
                    list(data.values()),
                )
        return [object_id for object_id in objects if object_id in in_trash] if reportTrash else None

    def remove(self, objectIds: List[str]) -> None:
        """
        Delete all documents with matching objectIds from the document store.

        @param objectIds: A list of object IDs to delete.
        """
        if not self._doesCollectionExist():
            return

        with self._cursor() as cur:
            cur.execute(SQL_QUERIES['delete_by_object_ids'].format(collection=self.collection), (objectIds,))

    def removeTrashed(self, objectIds: List[str]) -> List[str]:
        """
        Delete the rows of the given objects that are still in the trash.

        @param objectIds: A list of object IDs.
        @returns: The given object IDs that still have rows afterwards.
        """
        if not self._doesCollectionExist():
            return []

        # The trash test is per row, inside the DELETE: a restore that commits first keeps its object
        with self._transaction() as cur:
            cur.execute(SQL_QUERIES['delete_trashed'].format(collection=self.collection), (objectIds,))
            statement = SQL_QUERIES['list_documents'].format(
                collection=self.collection, where_clause='objectId = ANY(%s)'
            )
            cur.execute(statement, (objectIds, 0, len(objectIds)))
            return [row[0] for row in cur.fetchall()]

    @contextmanager
    def _mapReader(self) -> Iterator[Any]:
        """
        Yield a cursor for one sample or map, each statement of which has a time limit.

        @raises ValueError: A statement ran out of time.
        """
        try:
            with self._transaction() as cur:
                cur.execute(f'SET LOCAL statement_timeout = {vector_map.STATEMENT_SECONDS * 1000}')
                yield cur
        except psycopg2.errors.QueryCanceled:
            raise ValueError(
                f'the database took longer than {vector_map.STATEMENT_SECONDS} seconds; narrow it with a parent path'
            ) from None

    def _sampled(self, cur: Any, parent: str | None, limit: int, seed: int) -> tuple[list, int]:
        """
        Read the first chunks by a hash of their key under the seed, and how many live chunks there are.
        """
        where_sql, params = self._listingFilter(parent, False)
        parts = {'collection': self.collection, 'where_clause': where_sql}
        cur.execute(vector_map.PG_SQL['sample_chunks'].format(**parts), [*params, seed, limit])
        rows = cur.fetchall()
        cur.execute(vector_map.PG_SQL['count_chunks'].format(**parts), params)
        return rows, cur.fetchone()[0]

    def sampleChunks(self, parent: str | None, limit: int, seed: int) -> Dict[str, Any]:
        """Return a seeded sample of the live chunks; see DocumentStoreBase."""
        if not self._doesCollectionExist():
            return {'chunks': [], 'total': 0}
        with self._mapReader() as cur:
            rows, total = self._sampled(cur, parent, limit, seed)
        names = ('object_id', 'chunk_id', 'parent')
        return {'chunks': [dict(zip(names, row[1:])) for row in rows], 'total': total}

    def projectChunks(
        self, parent: str | None, limit: int, seed: int, chunks: List[tuple] | None = None
    ) -> Dict[str, Any]:
        """Return positions on a map of that sample; see DocumentStoreBase."""
        if not self._doesCollectionExist():
            raise ValueError(f'the collection {self.collection} does not exist yet')
        with self._mapReader() as cur:
            cur.execute(f'SELECT vectorSize FROM {self.collection} WHERE objectId = %s LIMIT 1', (CONTROL_OBJECT_ID,))
            setup = cur.fetchone()
            if not setup or not setup[0]:
                raise ValueError(f'the collection {self.collection} has no setup record with the width of its vectors')
            rows, total = self._sampled(cur, parent, vector_map.sample_size(limit, setup[0]), seed)
            named = None
            if chunks is not None:
                where_sql, params = self._listingFilter(parent, False)
                statement = vector_map.PG_SQL['named_chunks'].format(collection=self.collection, where_clause=where_sql)
                cur.execute(statement, [*params, json.dumps(chunks)])
                named = cur.fetchall()

            def read(ids: list) -> dict:
                """Read the vectors of some rows, by id."""
                cur.execute(vector_map.PG_SQL['chunk_vectors'].format(collection=self.collection), (ids,))
                return {row_id: vector_map.pg_vector_values(raw) for row_id, raw in cur.fetchall()}

            answer = vector_map.project(rows, named, read, setup[0])
        names = ('object_id', 'chunk_id', 'parent', 'x', 'y')
        points = [dict(zip(names, point)) for point in answer.pop('points')]
        return {'points': points, 'total': total, 'sampled': len(rows), **answer}

    def markDeleted(self, objectIds: List[str]) -> int | None:
        """
        Mark the set of documents with the given objectId as deleted.

        @param objectIds: A list of object IDs to mark as deleted.
        @returns: The number of chunk rows matched (0 when none of the IDs exists or the collection does not),
            or None when psycopg2 does not know the statement's row count.
        """
        if not self._doesCollectionExist():
            return 0

        with self._cursor() as cur:
            cur.execute(SQL_QUERIES['mark_deleted'].format(collection=self.collection), (objectIds,))
            matched = cur.rowcount
        # psycopg2 reports -1 when a statement's row count is not known; say so
        # rather than claim no rows matched.
        return matched if matched >= 0 else None

    def markActive(self, objectIds: List[str]) -> int | None:
        """
        Mark the set of documents with the given objectId as active.

        @param objectIds: A list of object IDs to mark as active.
        @returns: The number of chunk rows matched (0 when none of the IDs exists or the collection does not),
            or None when psycopg2 does not know the statement's row count.
        """
        if not self._doesCollectionExist():
            return 0

        with self._cursor() as cur:
            cur.execute(SQL_QUERIES['mark_active'].format(collection=self.collection), (objectIds,))
            matched = cur.rowcount
        # psycopg2 reports -1 when a statement's row count is not known; say so
        # rather than claim no rows matched.
        return matched if matched >= 0 else None

    def render(self, objectId: str, callback: Callable[[str], None]) -> None:
        """
        Given an object id, renders the complete document.

        @param objectId: The object ID to render.
        @param callback: The callback function to call with the rendered text.
        """
        if not self._doesCollectionExist():
            return

        offset = 0
        while True:
            with self._cursor() as cur:
                cur.execute(
                    SQL_QUERIES['render_document'].format(collection=self.collection),
                    (objectId, offset, offset + self.renderChunkSize),
                )
                results = cur.fetchall()

            if not results:
                break

            text = [''] * self.renderChunkSize
            lastIndex = -1

            for content, chunkId in results:
                index = chunkId - offset
                if index >= 0:
                    text[index] = content
                    if index > lastIndex:
                        lastIndex = index

            if lastIndex == -1:
                break

            fullText = ''.join(text[: lastIndex + 1])
            callback(fullText)

            if len(results) < self.renderChunkSize:
                break

            offset += self.renderChunkSize
