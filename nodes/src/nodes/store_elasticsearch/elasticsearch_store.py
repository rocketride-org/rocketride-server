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
# Elasticsearch store: DocumentStoreBase implementation for index_search.
#
# Loads requirements.txt before importing so node dependencies are available.
# ------------------------------------------------------------------------------
import re
import sys
from typing import Any, Callable, Dict, List, Mapping, Optional
from urllib.parse import urlsplit
from uuid import uuid4

import numpy as np
from elasticsearch import Elasticsearch
from elasticsearch.helpers import bulk, scan, BulkIndexError

from ai.common.schema import Doc, DocFilter, DocMetadata, QuestionText
from ai.common.store import DocumentStoreBase
from ai.common.utils.outbound import connection_context, with_operator_roots

from .constants import (
    CONTENT_FIELD,
    DEFAULT_HIGHLIGHT_FRAGMENT_SIZE,
    DEFAULT_SCROLL,
    DEFAULT_TEXT_BATCH_SIZE,
)


# A search rejected for asking for too many hits names the index's limit.
# This matches Elasticsearch's error text: if Elasticsearch rewords it, render on an
# index with a lower index.max_result_window raises on the first page instead of retrying.
_MAX_RESULT_WINDOW = re.compile(r'Result window is too large, from \+ size must be less than or equal to: \[(\d+)\]')


def _build_highlight_config(field: str, fragment_size: int) -> Dict[str, Any]:
    """Highlight configuration for text search (Elasticsearch/OpenSearch DSL)."""
    return {
        'fields': {
            field: {
                'type': 'unified',
                'fragment_size': fragment_size,
                'no_match_size': 0,
            }
        },
        'pre_tags': ['<mark class="ap-highlight">'],
        'post_tags': ['</mark>'],
    }


def connection_client(creds: Any) -> Elasticsearch:
    """
    The Elasticsearch client for an Elastic Cloud deployment, on the caller's own connection.

    The connection holds the cluster's URL and its API key, which every
    request carries as ``Authorization: ApiKey``, as Elastic Cloud takes it,
    and may hold the CA behind the cluster's certificate, trusted beside the
    usual roots and the operator's.
    The client keeps elasticsearch-py's default transport, urllib3, as the
    self-managed client does. The URL is given as a host mapping, its path
    the client's path prefix, so a URL with no port takes its scheme's.

    Args:
        creds: The caller's ``elasticsearch`` credential.

    Returns:
        The client, which makes no request until it is used.
    """
    parts = urlsplit(str(creds.fields['url']))
    https = parts.scheme == 'https'
    host = {
        'scheme': parts.scheme,
        'host': parts.hostname,
        'port': parts.port or (443 if https else 80),
        'path_prefix': parts.path,
    }
    ca = str(creds.fields.get('caCertificate') or '').strip()
    return Elasticsearch(
        [host],
        headers={'authorization': f'ApiKey {creds.fields["apikey"]}'},
        request_timeout=60,
        **_trust(https, ca),
    )


def _trust(https: bool, ca_pem: str = '') -> Dict[str, Any]:
    """
    The client's TLS argument for a cluster: the operator's CA and the connection's beside the usual roots, for an
    https:// one.

    The shared outbound helper adds the CA the operator set at the server (its
    outbound CA setting) to the roots verification trusts, and the
    connection's own CA beside it; with neither set it leaves the client as it
    is, verifying against elasticsearch-py's default roots (certifi's). Over
    http there is no certificate. Verification stays on either way.

    Args:
        https: Whether the cluster is reached over https.
        ca_pem: The connection's own CA (PEM text); '' for none, as a self-managed cluster always has.

    Returns:
        ``{'ssl_context': ...}`` when the operator or the connection set a CA and the cluster is https, else nothing.
    """
    if not https:
        return {}
    if ca_pem:
        # Beside certifi's roots, which elasticsearch-py verifies with, and the operator's: never instead of them
        return {'ssl_context': connection_context(ca_pem, base='certifi')}
    trust = with_operator_roots(True)
    return {} if trust is True else {'ssl_context': trust}


class Store(DocumentStoreBase):
    """
    Elasticsearch document store: vector and text index, search, and lifecycle.

    Implements DocumentStoreBase for the index_search node. Supports
    self-managed, cloud-hosted, and cloud-serverless Elasticsearch: a
    self-managed cluster at the node's own host and port, an Elastic Cloud
    one on the node's Elasticsearch connection.
    """

    node: str = 'elasticsearch'
    index: str = ''
    host: str = ''
    port: int = 0
    vectorSize: int = 0
    renderChunkSize: int = 32 * 1024 * 1024
    # The most hits render asks for in one search. Elasticsearch rejects a search
    # whose from + size exceeds index.max_result_window (10000 by default).
    # An index configured lower lowers this to its limit on the first rejection.
    renderPageSize: int = 10000
    payload_limit: int = 32 * 1024 * 1024
    similarity: str = 'cosine'
    threshold_search: float = 0.0
    client: Elasticsearch | None = None
    mode: str = 'self-managed'

    def __init__(self, provider: str, config: Mapping, bag: Dict[str, Any], creds: Any = None) -> None:
        """Initialize the Elasticsearch store from the resolved node config.

        Args:
            provider: The node's logical type.
            config: The resolved node config (defaults applied, active branch flattened).
            bag: The endpoint's shared bag.
            creds: The caller's Elasticsearch connection on an Elastic Cloud
                deployment type; None on a self-managed one, which has none.
        """
        super().__init__(provider, config, bag)

        self.index = config['index']
        # The deployment type: self-managed, cloud-hosted or cloud-serverless
        self.mode = config['profile']
        self.threshold_search = config['score']

        # An Elastic Cloud deployment is the connection's: its branch holds no host, port or key
        if creds is not None:
            self.client = connection_client(creds)
            return

        raw_host = (config['host'] or '').strip()
        self.host = re.sub(r'^https?://', '', raw_host).rstrip('/')
        self.port = config['port']

        # Use explicit scheme from host if present; else http, as a self-managed cluster always had
        if raw_host.lower().startswith('https://'):
            scheme = 'https'
        else:
            scheme = 'http'
        url = f'{scheme}://{self.host}:{self.port}'
        # A self-managed cluster takes no key: its branch never had one
        self.client = Elasticsearch(
            [url],
            request_timeout=60,
            **_trust(scheme == 'https'),
        )

    def close(self) -> None:
        """
        Close the store's Elasticsearch client and its connections; the IGlobal calls it at the end and on a failed start.
        """
        client, self.client = self.client, None
        if client is not None:
            client.close()

    def __del__(self):
        """
        Deinitializes the Elasticsearch client.
        """
        # Deinit everything we did
        self.index = ''
        self.renderChunkSize = 0
        self.similarity = 'cosine'
        self.client = None

    def _doesCollectionExist(self) -> bool:
        """
        Check if the index exists.
        """
        if self.client is None:
            return False
        return self.client.indices.exists(index=self.index)

    def _createCollection(self, vectorSize: int) -> bool:
        """
        Create an index with vector field configuration.

        The base class will only call this if the index doesn't exist or
        is corrupted. We create the index with the proper mapping.
        """
        self.vectorSize = vectorSize

        # Check if index already exists (shouldn't happen, but be safe)
        if self.client.indices.exists(index=self.index):
            # If it exists, we assume the base class has verified it's corrupted
            # and needs to be recreated. Delete it.
            self.client.indices.delete(index=self.index)

        mapping = {
            'mappings': {
                'properties': {
                    'embedding': {
                        'type': 'dense_vector',
                        'dims': vectorSize,
                        'index': True,
                        'similarity': self.similarity,
                    },
                    CONTENT_FIELD: {'type': 'text', 'analyzer': 'standard'},
                    'meta': {
                        'type': 'object',
                        'properties': {
                            'nodeId': {'type': 'keyword'},
                            'objectId': {'type': 'keyword'},
                            'parent': {'type': 'keyword'},
                            'permissionId': {'type': 'integer'},
                            'isDeleted': {'type': 'boolean'},
                            'isTable': {'type': 'boolean'},
                            'chunkId': {'type': 'integer'},
                            'tableId': {'type': 'integer'},
                            'vectorSize': {'type': 'integer'},
                            'modelName': {'type': 'keyword'},
                        },
                    },
                }
            }
        }

        # Create the index (Elasticsearch 8.x uses body parameter)
        self.client.indices.create(index=self.index, body=mapping)

        # Verify it exists
        if not self.client.indices.exists(index=self.index):
            return False

        return True

    def _checkCollectionExists(self) -> bool:
        """
        Check if the collection exists and has the control (schema) document.
        If the index exists but is empty, treat as missing so createCollection can initialize it.
        """
        if not self._doesCollectionExist():
            return False
        doc_filter = DocFilter()
        doc_filter.objectIds = ['schema']
        doc_filter.isDeleted = True
        doc = self.get(doc_filter, checkCollection=False)
        if len(doc) != 1:
            if self.count_documents() == 0:
                return False
            raise Exception(
                f'Index setup record is missing or invalid (found {len(doc)}, expected 1). Choose a new index name.'
            )
        self.vectorSize = doc[0].metadata.vectorSize
        self.modelName = doc[0].metadata.modelName
        return True

    def _convertFilter(self, docFilter: DocFilter) -> Dict[str, Any]:
        """
        Build the Elasticsearch query filter based on required permissions, node, parent, etc.
        """
        must_clauses = []

        # If a nodeId was specified
        if docFilter.nodeId is not None:
            must_clauses.append({'term': {'meta.nodeId': docFilter.nodeId}})

        if docFilter.isTable is not None:
            must_clauses.append({'term': {'meta.isTable': docFilter.isTable}})

        if docFilter.tableIds is not None:
            must_clauses.append({'terms': {'meta.tableId': docFilter.tableIds}})

        # If a parent was specified
        if docFilter.parent is not None:
            must_clauses.append({'term': {'meta.parent': docFilter.parent}})

        # If a permissionId list was specified
        if docFilter.permissions is not None:
            must_clauses.append({'terms': {'meta.permissionId': docFilter.permissions}})

        # If a objectIds list was specified
        if docFilter.objectIds is not None:
            must_clauses.append({'terms': {'meta.objectId': docFilter.objectIds}})

        # If we are not going after deleted docs, add a condition
        if docFilter.isDeleted is None or not docFilter.isDeleted:
            must_clauses.append({'term': {'meta.isDeleted': False}})

        # If we are not going after chunks, add a condition
        if docFilter.chunkIds is not None:
            must_clauses.append({'terms': {'meta.chunkId': docFilter.chunkIds}})

        # If we are min chunk id, add a condition
        if docFilter.minChunkId is not None:
            must_clauses.append({'range': {'meta.chunkId': {'gte': docFilter.minChunkId}}})

        # If we are max chunk id, add a condition
        if docFilter.maxChunkId is not None:
            must_clauses.append({'range': {'meta.chunkId': {'lte': docFilter.maxChunkId}}})

        return {'bool': {'must': must_clauses}} if must_clauses else {'match_all': {}}

    def _convertToDocs(self, hits: List[Dict[str, Any]]) -> List[Doc]:
        """
        Convert a list of Elasticsearch hits to a list of Docs.

        Groups all document chunks together
        """
        docs: List[Doc] = []

        # Now, add the documents to the results
        for hit in hits:
            # Get the source
            source = hit.get('_source', {})
            if not source:
                continue

            metadata_dict = source.get('meta', {})
            content = source.get(CONTENT_FIELD, '')

            # Create metadata object
            metadata = DocMetadata(**metadata_dict)

            # Determine the score of this document
            score = hit.get('_score', 0.0)
            if score > 0:
                # Normalize score based on similarity metric
                if self.similarity == 'cosine':
                    # Elasticsearch cosine similarity returns 0-1 for dense_vector with cosine
                    score = float(score)
                elif self.similarity == 'dot_product':
                    # Dot product scores can be negative or positive, normalize to 0-1
                    score = float((score + 1) / 2) if score >= -1 else 0.0
                else:
                    # For l2_norm and others, use sigmoid normalization
                    score = float(1.0 / (1.0 + np.exp(score / -100)))

                # Ignore it if it doesn't have a high enough score
                if score < self.threshold_search:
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
        Return the number of documents in the index.

        Returns how many documents are present in the document store.
        """
        # If the index does not exist, by definition there are
        # no documents in the index
        if not self._doesCollectionExist():
            return 0

        # Get the count
        result = self.client.count(index=self.index)
        return result['count']

    def searchKeyword(self, query: QuestionText, docFilter: DocFilter) -> List[Doc]:
        """
        Keyword search using Elasticsearch text search.
        """
        # If the index does not exist, by definition there are
        # no search results to return
        if not self._doesCollectionExist():
            return []

        # Declare the results list
        docs: List[Doc] = []

        # Build up the filter
        filter_query = self._convertFilter(docFilter)

        limit = docFilter.limit if docFilter.limit is not None else 25
        from_ = docFilter.offset if docFilter.offset is not None else 0
        search_body = {
            'query': {'bool': {'must': [{'match': {CONTENT_FIELD: query.text}}, filter_query]}},
            'size': limit,
            'from': from_,
        }

        # Perform the search (Elasticsearch 8.x uses body parameter)
        response = self.client.search(index=self.index, body=search_body)

        # Convert the hits into documents
        hits = response.get('hits', {}).get('hits', [])
        docs = self._convertToDocs(hits)

        # Return them
        return docs

    def searchSemantic(self, query: QuestionText, docFilter: DocFilter) -> List[Doc]:
        """
        Semantic search using vector similarity.
        """
        # If the index does not exist, by definition there are
        # no search results to return
        if not self._doesCollectionExist():
            return []

        # Declare the results list
        docs: List[Doc] = []

        # Build up the filter
        filter_query = self._convertFilter(docFilter)

        # We know the index exists, now we can check to make sure the
        # embedding is correct. This will throw if the model doesn't match
        self.doesCollectionExist(query.embedding_model)

        # Check embedding
        if query.embedding is None:
            raise Exception('To use semantic search, you must bind to an embedding module')

        # We cannot support non-zero offsets
        if docFilter.offset:
            raise BaseException('Non-zero offset is not supported in semantic searching')

        # Build the search query with vector search using knn
        # For Elasticsearch 8.x, use knn query for vector search
        search_body = {
            'knn': {
                'field': 'embedding',
                'query_vector': query.embedding,
                'k': docFilter.limit if docFilter.limit is not None else 25,
                'num_candidates': (docFilter.limit if docFilter.limit is not None else 25) * 10,
                'filter': filter_query,
            },
            'size': docFilter.limit if docFilter.limit is not None else 25,
        }

        # Perform the search (Elasticsearch 8.x uses body parameter)
        response = self.client.search(index=self.index, body=search_body)

        # Convert the hits into documents
        hits = response.get('hits', {}).get('hits', [])
        docs = self._convertToDocs(hits)

        # Return them
        return docs

    def get(self, docFilter: DocFilter, checkCollection: bool = True) -> List[Doc]:
        """
        Given a filter, this will return the document groups matching the filter.
        """
        # If the index does not exist, by definition there are
        # no documents matching the get
        if checkCollection and not self._doesCollectionExist():
            return []

        # Build up the filter
        filter_query = self._convertFilter(docFilter=docFilter)

        # Build the search query
        search_body = {
            'query': filter_query,
            'size': docFilter.limit if docFilter.limit is not None else 1000,
            'from': docFilter.offset if docFilter.offset is not None else 0,
            'sort': [{'meta.chunkId': {'order': 'asc'}}],
        }

        # Perform the search (Elasticsearch 8.x uses body parameter)
        response = self.client.search(index=self.index, body=search_body)

        # Convert the hits into documents
        hits = response.get('hits', {}).get('hits', [])
        docs = self._convertToDocs(hits)
        return docs

    def getPaths(self, parent: str | None = None, offset: int = 0, limit: int = 1000) -> Dict[str, str]:
        """
        Query and return all the unique parent paths.
        """
        # If the index does not exist, by definition there are
        # no paths to return
        if not self._doesCollectionExist():
            return {}

        # Build the query
        must_clauses = [{'term': {'meta.chunkId': 0}}]

        # If parent specified, match on it
        if parent is not None:
            must_clauses.append({'term': {'meta.parent': parent}})

        filter_query = {'bool': {'must': must_clauses}}

        # Build up the path list
        paths: Dict[str, str] = {}

        # Build the search query
        search_body = {
            'query': filter_query,
            'size': limit,
            'from': offset,
            '_source': ['meta.parent', 'meta.objectId'],
        }

        # Perform the search (Elasticsearch 8.x uses body parameter)
        response = self.client.search(index=self.index, body=search_body)

        # Fill it in
        hits = response.get('hits', {}).get('hits', [])
        for hit in hits:
            # Get the source
            source = hit.get('_source', {})
            if not source:
                continue

            # Get the info
            meta = source.get('meta', {})
            parent_path = meta.get('parent', '')
            objectId = meta.get('objectId', '')

            # Add it
            if parent_path and objectId:
                paths[parent_path] = objectId

        # And return what we found
        return paths

    def addChunks(self, chunks: List[Doc], checkCollection: bool = True) -> None:
        """
        Add document chunks to the document store.

        Args:
            chunks: The batch to write.
            checkCollection: Create the collection if it is missing and check that the chunks match its
                embedding model and vector size; createCollection passes False when it writes its control row.
        """
        # If no documents present, get out
        if not len(chunks):
            return

        # Create the index if needed
        if checkCollection and not self.createCollection(chunks):
            return

        # The objects this batch starts over
        objectIds = self.objectIdsToReplace(chunks)

        # Delete existing documents with matching objectIds
        if objectIds:
            delete_query = {'query': {'terms': {'meta.objectId': objectIds}}}
            self.client.delete_by_query(index=self.index, body=delete_query)

        # Prepare bulk operations
        actions = []
        sum_size = 0

        def _meta_for_es(md: DocMetadata) -> Dict[str, Any]:
            """Build meta dict for ES: only non-None fields, correct types (ES rejects null for int/bool in strict mapping)."""
            meta: Dict[str, Any] = {
                'objectId': md.objectId,
                'chunkId': md.chunkId,
            }
            if md.nodeId is not None:
                meta['nodeId'] = md.nodeId
            if md.parent is not None:
                meta['parent'] = md.parent
            if md.permissionId is not None:
                meta['permissionId'] = md.permissionId
            if md.isDeleted is not None:
                meta['isDeleted'] = md.isDeleted
            if md.isTable is not None:
                meta['isTable'] = md.isTable
            if md.tableId is not None:
                meta['tableId'] = md.tableId
            if getattr(md, 'vectorSize', None) is not None:
                meta['vectorSize'] = md.vectorSize
            if getattr(md, 'modelName', None) is not None:
                meta['modelName'] = md.modelName
            return meta

        def _run_bulk(actions_batch: List[Dict[str, Any]]) -> None:
            try:
                bulk(self.client, actions_batch)
            except BulkIndexError as e:
                errors = getattr(e, 'errors', []) or []
                for item in errors:
                    if not isinstance(item, dict):
                        continue
                    # Bulk item can be under 'index' or 'create'
                    op = item.get('index') or item.get('create') or {}
                    err = op.get('error', {})
                    reason = err.get('reason') or err.get('type') or str(err) or str(e)
                    doc_id = op.get('_id', '?')
                    raise Exception(f'Elasticsearch index failed (id={doc_id}): {reason}') from e
                raise

        # For each document
        for chunk in chunks:
            # Get the embedding (ensure list for ES; numpy arrays must be converted)
            embedding = chunk.embedding
            if embedding is None:
                raise Exception('No embedding in document')
            if hasattr(embedding, 'tolist'):
                embedding = embedding.tolist()
            elif not isinstance(embedding, list):
                embedding = list(embedding)
            # Control/schema document uses zero vector; ES cosine similarity rejects zero magnitude
            if getattr(chunk.metadata, 'objectId', None) == 'schema' and all(x == 0 for x in embedding):
                embedding = [1.0] + [0.0] * (len(embedding) - 1) if len(embedding) else [1.0]

            doc = {
                '_index': self.index,
                '_id': str(uuid4()),
                '_source': {
                    'embedding': embedding,
                    CONTENT_FIELD: chunk.page_content or '',
                    'meta': _meta_for_es(chunk.metadata),
                },
            }

            cur_size = sys.getsizeof(doc)
            sum_size += cur_size
            actions.append(doc)

            # Flush if we hit batch size or payload limit
            if (len(actions) >= 500) or (sum_size > self.payload_limit):
                _run_bulk(actions)
                actions = []
                sum_size = 0

        # Flush any stragglers
        if actions:
            _run_bulk(actions)

    def remove(self, objectIds: List[str]) -> None:
        """
        Delete all documents with a matching objectIds from the document store.
        """
        # By definition, if the index does not exist, there
        # is nothing to delete
        if not self._doesCollectionExist():
            return

        # Build a query for object ids
        delete_query = {'query': {'terms': {'meta.objectId': objectIds}}}

        # Delete the documents with the given object Id
        self.client.delete_by_query(index=self.index, body=delete_query, wait_for_completion=True)
        return

    def markDeleted(self, objectIds: List[str]) -> None:
        """
        Mark the set of documents with the given objectId as deleted.

        They then will not be returned from the search without specifying deleted=True
        """
        # By definition, if the index does not exist, there
        # is nothing to mark
        if not self._doesCollectionExist():
            return

        # Build a query for object ids
        update_query = {
            'query': {'terms': {'meta.objectId': objectIds}},
            'script': {'source': 'ctx._source.meta.isDeleted = true', 'lang': 'painless'},
        }

        # Update all the objects with the given objectId to deleted
        self.client.update_by_query(index=self.index, body=update_query, wait_for_completion=True)
        return

    def markActive(self, objectIds: List[str]) -> None:
        """
        Mark the set of documents with the given objectId as active.

        This occurs if a document now "comes back" after being deleted
        """
        # By definition, if the index does not exist, there
        # is nothing to mark
        if not self._doesCollectionExist():
            return

        # Build a query for object ids
        update_query = {
            'query': {'terms': {'meta.objectId': objectIds}},
            'script': {'source': 'ctx._source.meta.isDeleted = false', 'lang': 'painless'},
        }

        # Update all the objects with the given objectId to active
        self.client.update_by_query(index=self.index, body=update_query, wait_for_completion=True)
        return

    def render(self, objectId: str, callback: Callable[[str], None]) -> None:
        """
        Given an object id, render the complete document.

        Rehydrates all the chunks into the proper order.
        """
        # By definition, if the index does not exist, there
        # is nothing to render
        if not self._doesCollectionExist():
            return

        # A document may hold tens of thousands of chunks, and Elasticsearch
        # rejects a search whose from + size exceeds index.max_result_window
        # (10000 by default). So page through the document in chunkId order
        # with a cursor, at most renderPageSize hits a page. ChunkIds need
        # not be contiguous, and a chunk number can be stored more than once
        # (an upsert without chunk 0 that repeats one), so neither a gap nor a
        # page's chunkId span says where the document ends; only a short page
        # does.
        #
        # Render keeps one copy of each chunk number, so after a full page the
        # next one starts at that page's last chunkId (whose copies may not all
        # have fit), or past it when the page held copies of that one chunkId
        # only. The cursor moves forward on every full page, and re-reading a
        # copy only replaces it in place. The callback gets the joined text one
        # renderChunkSize group of chunkIds at a time.
        groupSize = self.renderChunkSize
        groupStart = 0
        pieces: Dict[int, str] = {}

        cursor = 0
        while True:
            hits = self._searchRenderPage(objectId, cursor)

            lastChunk = cursor
            for hit in hits:
                source = hit.get('_source') or {}
                chunk = (source.get('meta') or {}).get('chunkId')

                # meta.chunkId is mapped as an integer and the range query only
                # matches hits that have one, so this skips only a malformed hit
                # that has no place in the document's order
                if not isinstance(chunk, int) or chunk < cursor:
                    continue
                lastChunk = max(lastChunk, chunk)

                # Hits arrive in chunkId order, so a chunk past the current group completes it
                if chunk >= groupStart + groupSize:
                    self._emitRenderGroup(pieces, callback)
                    pieces = {}
                    groupStart = chunk - chunk % groupSize

                # Of several copies of one chunk number, the last one read is kept
                pieces[chunk] = source.get(CONTENT_FIELD) or ''

            # Compared after the search, which may have lowered the page size to the index's limit
            if len(hits) < self.renderPageSize:
                break
            cursor = self._nextRenderCursor(cursor, lastChunk)

        self._emitRenderGroup(pieces, callback)

    def _searchRenderPage(self, objectId: str, cursor: int) -> List[Dict[str, Any]]:
        """
        Return up to renderPageSize hits of one document from chunkId cursor on, in chunkId order.

        An index whose index.max_result_window is below renderPageSize rejects
        the search and names its limit. renderPageSize then drops to that limit,
        for this page and every later render, and the page is searched again.
        """
        while True:
            try:
                return self._searchRenderPageOnce(objectId, cursor, self.renderPageSize)
            except Exception as error:
                # Matched on the message, not the class: the error is whatever the
                # client raises, and anything else is raised unchanged
                match = _MAX_RESULT_WINDOW.search(str(error))
                if match is None:
                    raise
                limit = int(match.group(1))

                # Only a lower, usable limit is retried, so the retries end
                if not 0 < limit < self.renderPageSize:
                    raise
                self.renderPageSize = limit

    def _searchRenderPageOnce(self, objectId: str, cursor: int, pageSize: int) -> List[Dict[str, Any]]:
        """
        Search once for up to pageSize hits of one document from chunkId cursor on, in chunkId order.
        """
        search_body = {
            'query': {
                'bool': {
                    'must': [
                        {'term': {'meta.objectId': objectId}},
                        {'range': {'meta.chunkId': {'gte': cursor}}},
                    ]
                }
            },
            'size': pageSize,
            'sort': [{'meta.chunkId': {'order': 'asc'}}],
            '_source': [CONTENT_FIELD, 'meta.chunkId'],
        }

        # Perform the query (Elasticsearch 8.x uses body parameter)
        response = self.client.search(index=self.index, body=search_body)
        return response.get('hits', {}).get('hits', [])

    @staticmethod
    def _nextRenderCursor(cursor: int, lastChunk: int) -> int:
        """
        Return where the page after a full page starts.

        Every full page moves the cursor forward, so render always ends.
        """
        if lastChunk > cursor:
            # Start at the page's last chunkId: its copies may not all have fit
            return lastChunk

        # A full page of copies of one chunkId: step past it
        return cursor + 1

    @staticmethod
    def _emitRenderGroup(pieces: Dict[int, str], callback: Callable[[str], None]) -> None:
        """
        Send one render group's text to the callback, joined in chunkId order.

        A missing chunk adds no text, and the join walks only the chunks present,
        not the gaps between them.
        """
        if pieces:
            callback(''.join(pieces[chunk] for chunk in sorted(pieces)))

    # -------------------------------------------------------------------------
    # Text/Index mode (BM25, no embeddings)
    # -------------------------------------------------------------------------

    def ensure_index_text(self, mappings: Optional[Dict[str, Any]] = None) -> None:
        """Create a text/BM25 index if missing. Used for index mode."""
        if self.client is None:
            return
        if not self.client.indices.exists(index=self.index):
            body: Dict[str, Any] = {}
            if mappings:
                body['mappings'] = mappings
            else:
                body['mappings'] = {'properties': {CONTENT_FIELD: {'type': 'text'}}}
            self.client.indices.create(index=self.index, body=body, ignore=[400])

    def upsert_text_document(self, doc_id: Optional[str], body: Dict[str, Any], refresh: bool = False) -> None:
        """Index or update a single text document (index mode ingestion)."""
        if self.client is None:
            return
        self.client.index(index=self.index, id=doc_id, body=body, refresh=refresh)

    def search_text_all(
        self,
        query: str,
        batch_size: int = DEFAULT_TEXT_BATCH_SIZE,
        scroll: str = DEFAULT_SCROLL,
        filters: Optional[Dict[str, Any]] = None,
        source: Optional[List[str]] = None,
        match_operator: str = 'or',
        match_operator_slop: int = 0,
        highlight: bool = False,
        highlight_fragment_size: int = 0,
        body: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Scroll/scan all matching documents and return every hit (elasticsearch.helpers.scan)."""
        if self.client is None:
            return []
        if body is None:
            body = self._build_text_search_body(
                query=query,
                filters=filters,
                source=source,
                match_operator=match_operator,
                match_operator_slop=match_operator_slop,
                size=batch_size,
                include_source=False,
                highlight=highlight,
                highlight_fragment_size=highlight_fragment_size,
            )
        hits: List[Dict[str, Any]] = []
        for hit in scan(
            self.client,
            index=self.index,
            query=body,
            scroll=scroll,
            size=batch_size,
            _source=source,
        ):
            hits.append(hit)
        return hits

    def _build_text_search_body(
        self,
        query: str,
        filters: Optional[Dict[str, Any]],
        source: Optional[List[str]],
        match_operator: str,
        match_operator_slop: int,
        size: int,
        include_source: bool = True,
        highlight: bool = False,
        highlight_fragment_size: int = 0,
    ) -> Dict[str, Any]:
        """Build Elasticsearch search body for text query (match / match_phrase)."""
        op = (match_operator or 'or').strip().lower()
        if op not in ('and', 'or', 'exact', ''):
            op = 'or'
        slop = max(int(match_operator_slop or 0), 0)
        if op == 'exact':
            base_query: Dict[str, Any] = {'match_phrase': {CONTENT_FIELD: {'query': query, 'slop': slop}}}
        elif op == 'and':
            base_query = {'match': {CONTENT_FIELD: {'query': query, 'operator': 'and'}}}
        elif op == 'or':
            base_query = {'match': {CONTENT_FIELD: {'query': query, 'operator': 'or'}}}
        else:
            base_query = {'match': {CONTENT_FIELD: query}}

        if filters:
            body = {'query': {'bool': {'must': base_query, 'filter': filters}}, 'size': size}
        else:
            body = {'query': base_query, 'size': size}
        if include_source and source is not None:
            body['_source'] = source
        if highlight:
            frag_size = max(int(highlight_fragment_size or 0), 0) or DEFAULT_HIGHLIGHT_FRAGMENT_SIZE
            body['highlight'] = _build_highlight_config(CONTENT_FIELD, frag_size)
        return body
