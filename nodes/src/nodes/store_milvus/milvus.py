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
# Interface implementation for the Milvus store
#
# The store holds no address and no key: its service declares a "milvus"
# credential, so the server resolves the connection its caller's levels chose,
# and the client reaches Milvus or Zilliz Cloud through the egress proxy's gRPC
# listener, which writes the connection's key into each call's metadata.
# ------------------------------------------------------------------------------
# We now have real requirements, so load them before we start
# loading our driver
import base64
import functools
import os
from depends import depends  # type: ignore

requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
depends(requirements)

# Load what we need
from typing import List, Callable, Dict, Any, Mapping, cast
import numpy as np
from pymilvus import MilvusClient, DataType

import re
import json
import uuid
import random
import engLib
from rocketlib import warning

from ai.common.schema import Doc, DocFilter, DocMetadata, QuestionText
from ai.common.store import DocumentStoreBase
from ai.egress.client import Credential
from ai.egress.grpc_sdk import binding_interceptor, grpc_address, grpc_channel_options, grpc_slot_value

# Default batch size for bulk upsert operations
DEFAULT_BULK_INSERT_BATCH_SIZE = 50

# The client's timeout in seconds. pymilvus bounds the connection with it (the
# Connect call, and a reconnect after the channel fails); a call that names no
# timeout of its own (all but remove's delete) has no deadline.
DEFAULT_TIMEOUT = 60

# Plain reads (search, get, paths, count, render) see every write of this process at once, and
# what the server already holds of other processes' writes. The collection's default level
# (Bounded) reads a view up to 5 s old, so a chunk written a moment ago is not found yet.
READ_CONSISTENCY = 'Session'

# Reads that must see every completed write, from any process: the rows markDeleted and
# markActive change, a control row a Session read did not find, and all reads of a collection
# configured as Strong. A Strong read waits for the server's next time tick (about 0.4 s).
STRONG_CONSISTENCY = 'Strong'

# What stands in a connect error's text where the slot's label or engine token was
SCRUBBED = '<scrubbed>'

# The proxy gRPC listeners (host:port) pymilvus channels are bound to: only a
# channel aimed at one of them gets the binding interceptor, so no correlationId
# ever reaches a Milvus the node would dial directly
_PROXY_TARGETS: set = set()

# What is logged, once per process, when this pymilvus's channel setup is one the hook does not know (R396).
# The node still runs: its calls go out with no binding part (unhooked), which the proxy serves and counts by
# default (task_identity.UNHOOKED_REFUSED)
UNHOOKABLE = (
    "This pymilvus builds its gRPC channel in a way the egress proxy cannot add the request's binding to "
    '(GrpcHandler._setup_grpc_channel, _final_channel and _stub), so its calls could not be checked against '
    'the request they are made for'
)

# Whether UNHOOKABLE has been logged in this process
_unhookable_logged = False


def _log_unhookable() -> None:
    """Log :data:`UNHOOKABLE` as a warning, the first time only: no address, label or token is in it."""
    global _unhookable_logged
    if _unhookable_logged:
        return
    _unhookable_logged = True
    try:
        warning(f'{UNHOOKABLE}; they go out unhooked')
    except Exception:  # noqa: BLE001 - a log line never stops the node
        pass


def _channel_target(handler: Any, channel: Any) -> Any:
    """
    Where a channel ``_setup_grpc_channel`` builds on is aimed: the handler's own address, or the given channel's.

    pymilvus 3 builds a reconnect's channel apart (``reconnect`` hands it in,
    possibly for a new address) and stores it on the handler only after; grpcio
    keeps the address a channel was made for as ``_target``. A target that
    cannot be read is None, never the proxy's: no binding is added to it.
    """
    if channel is None:
        return getattr(handler, '_address', None)
    target = getattr(channel, '_target', None)
    return target if isinstance(target, str) else None


def bind_pymilvus_calls(target: str) -> None:
    """
    Have every pymilvus channel aimed at the proxy's gRPC listener ``target`` add the binding to each call (R396).

    pymilvus carries the label and the engine's token in its token slot, fixed
    when its client is built, and takes no per-call metadata. Every channel it
    builds (at connect, at a reconnect, at a change of log level, in a handler
    its connection manager makes anew) comes from
    ``GrpcHandler._setup_grpc_channel``, so that one method is wrapped, once
    per process: after it builds the channel, a channel aimed at a proxy
    target gets :func:`~ai.egress.grpc_sdk.binding_interceptor` around it,
    before any call is made on it (pymilvus's own Connect included), and the
    identifier interceptor pymilvus adds later wraps it. Every other channel
    is left as pymilvus built it.

    Two shapes are known:

    - pymilvus 2: ``_setup_grpc_channel(self)`` builds the channel from the
      handler's own and stores ``_final_channel`` and ``_stub`` on it.
    - pymilvus 3 (3.0.4 checked): ``_setup_grpc_channel(self, channel=None)``
      returns ``(final_channel, stub)``; with no channel it also stores them
      on the handler, and with one (``reconnect``) it stores nothing, the
      caller does.

    Never fails the node: a pymilvus of another shape (or none at all) is
    logged once (:data:`UNHOOKABLE`, a warning) and its calls go out
    unhooked, which the proxy serves and counts by default.

    Args:
        target: The proxy's gRPC listener as pymilvus addresses it (``grpc_address``).
    """
    # Step 1: the target, then the hook, installed once
    _PROXY_TARGETS.add(target)
    try:
        import grpc
        from pymilvus.client.grpc_handler import GrpcHandler
        from pymilvus.grpc_gen import milvus_pb2_grpc
    except ImportError:
        _log_unhookable()
        return
    if getattr(GrpcHandler, '_rr_binding_hook', False):
        return
    original = getattr(GrpcHandler, '_setup_grpc_channel', None)
    if not callable(original):
        _log_unhookable()
        return

    def bound(channel: Any) -> Any:
        """The channel wrapped in the binding interceptor."""
        return grpc.intercept_channel(channel, binding_interceptor())

    # Step 2: the channel as pymilvus built it, wrapped in the binding interceptor when it is the proxy's
    @functools.wraps(original)
    def setup_grpc_channel(handler: Any, *args: Any, **kwargs: Any) -> Any:
        result = original(handler, *args, **kwargs)
        given = args[0] if args else kwargs.get('channel')
        try:
            if _channel_target(handler, given) not in _PROXY_TARGETS:
                return result

            # pymilvus 3, a channel handed in: only the returned pair is the new channel's
            if given is not None:
                if not (isinstance(result, tuple) and len(result) == 2 and result[0] is not None):
                    _log_unhookable()
                    return result
                final_channel = bound(result[0])
                return final_channel, milvus_pb2_grpc.MilvusServiceStub(final_channel)

            # pymilvus 2 and 3 with the handler's own channel: it is stored on the handler
            channel = getattr(handler, '_final_channel', None)
            if channel is None:
                _log_unhookable()
                return result
            final_channel = bound(channel)
            stub = milvus_pb2_grpc.MilvusServiceStub(final_channel)
            handler._final_channel, handler._stub = final_channel, stub
            if isinstance(result, tuple) and len(result) == 2:
                return handler._final_channel, handler._stub
            return result
        except Exception:  # noqa: BLE001 - never fail the node: the calls go out as pymilvus built them, unhooked
            _log_unhookable()
            return result

    GrpcHandler._setup_grpc_channel = setup_grpc_channel
    GrpcHandler._rr_binding_hook = True


def connect_failure(error: BaseException, credential: Credential) -> str:
    """
    The words of a failed connect through the egress proxy: its kind, its status and its text, the slot scrubbed.

    pymilvus wraps a failed connect in its own ``MilvusException`` ("Fail
    connecting to server ..."), with the gRPC error that says why in its
    chain: that ``RpcError`` is preferred, its status code and details. With
    none in the chain, pymilvus's own code and message are used. Either can
    quote the connection settings, the token among them, and the token here
    is the slot value (the node's label and the engine's token), so every
    form of it (the whole value, each part, and the base64 pymilvus sends) is
    replaced before the text is shown. What is left names the cause: the
    proxy's own refusal (``UNAUTHENTICATED``, ``PERMISSION_DENIED`` or
    ``UNAVAILABLE`` with a text that names the type, never a value), or
    Milvus's answer.

    Args:
        error: What the connect raised.
        credential: The node's connection at the egress proxy.

    Returns:
        ``Failed to connect to Milvus through the egress proxy (<kind> <status>): <text>``.
    """
    # Step 1: the gRPC error in the chain (a status code and details), else pymilvus's own
    status, text = None, ''
    seen, depth = error, 0
    while seen is not None and depth < 10:
        code, details = getattr(seen, 'code', None), getattr(seen, 'details', None)
        if callable(code) and callable(details):
            try:
                status, text = getattr(code(), 'name', None), details()
            except Exception:
                status, text = None, ''
            break
        seen, depth = seen.__cause__ or seen.__context__, depth + 1
    if not status and not text:
        code = getattr(error, 'code', None)
        status = None if callable(code) else getattr(code, 'name', code)
        text = getattr(error, 'message', None)
    text = text if isinstance(text, str) and text else str(error)

    # Step 3: every form of the slot value out of it, longest first
    slot = grpc_slot_value(credential)
    secrets = {slot, credential.key, credential.token, base64.b64encode(slot.encode('utf-8')).decode('ascii')}
    for secret in sorted((s for s in secrets if isinstance(s, str) and s), key=len, reverse=True):
        text = text.replace(secret, SCRUBBED)

    kind = type(error).__name__ if status in (None, '') else f'{type(error).__name__} {status}'
    return f'Failed to connect to Milvus through the egress proxy ({kind}): {text.strip()}'


def _escape_milvus_str(value: object) -> str:
    """Escape a value for a single-quoted Milvus string literal.

    The filter grammar rejects a raw backslash, quote, CR or LF inside the literal.

    Args:
        value: The value to put in the literal.

    Returns:
        The literal's text, without the quotes.
    """
    return str(value).replace('\\', '\\\\').replace("'", "\\'").replace('\r', '\\r').replace('\n', '\\n')


def _like_contains(text: str) -> str:
    """Build a Milvus LIKE pattern that matches content containing text.

    A backslash makes ``%`` and ``_`` literal. Milvus trims the trailing ``%`` of a
    pattern before it reads escapes, so an escaped ``%`` at the end would match nothing:
    for text that ends with ``%``, every ``%``, ``_`` and backslash becomes the
    one-character wildcard ``_``, and the search can also return content that has
    another character in those places.

    Args:
        text: The text to look for.

    Returns:
        The pattern, still to be escaped as a string literal.
    """
    if text.endswith('%'):
        return '%' + re.sub(r'[\\%_]', '_', text) + '%'
    return '%' + text.replace('%', '\\%').replace('_', '\\_') + '%'


class Store(DocumentStoreBase):
    collection: str = ''
    vectorSize: int = 0
    renderChunkSize: int = 32 * 1024 * 1024
    similarity: str = 'COSINE'
    client: MilvusClient | None = None
    vectorSizePos: int = 1
    vectorIndexType: str = 'IVF_FLAT'
    scalarIndexType: str = 'STL_SORT'
    # The level of plain reads: Strong once the collection turns out to be configured as Strong
    readConsistency: str = READ_CONSISTENCY
    levelChecked: bool = False

    def __init__(self, provider: str, config: Mapping, bag: Dict[str, Any], credential: Credential):
        """
        Initialize the milvus vector store on the node's connection at the egress proxy.

        Args:
            provider: The node's logical type.
            config: The resolved node config (defaults applied).
            bag: The endpoint's shared bag.
            credential: The node's connection at the egress proxy
                (``self.server.credential()`` in the IGlobal). Its values go
                straight into the client and are kept nowhere else.
        """
        # Init the base
        super().__init__(provider, config, bag)

        # Save our parameters
        self.collection = config['collection']

        self.threshold_search = config['score']

        # The metric is pinned: Milvus documents COSINE, L2 and IP, and the
        # score rescaling in _convertToDocs assumes COSINE
        self.similarity = 'COSINE'

        # Request timeout (seconds) and bulk insert batch size
        self.timeout = DEFAULT_TIMEOUT
        self.bulkInsertBatchSize = DEFAULT_BULK_INSERT_BATCH_SIZE

        # Connect through the proxy's gRPC listener: cleartext HTTP/2 on loopback
        # (http://, so pymilvus opens no TLS channel). pymilvus takes no extra
        # metadata, so the label and the engine's token ride where its token goes
        # (it sends base64(token) as "authorization", which the proxy decodes,
        # checks and replaces with the connection's key, or drops for a keyless
        # one). The channel never follows the environment's HTTPS_PROXY, which
        # names the proxy's CONNECT listener. The slot is fixed here, so the
        # request each call is made for rides beside it, added per call by the
        # hook on pymilvus's channel setup (bind_pymilvus_calls, R396). A pymilvus
        # the hook does not know is logged once and its calls go out unhooked.
        bind_pymilvus_calls(grpc_address(credential))
        try:
            self.client = MilvusClient(
                uri=f'http://{grpc_address(credential)}',
                token=grpc_slot_value(credential),
                grpc_options=dict(grpc_channel_options()),
                timeout=self.timeout,
            )
        except Exception as e:
            self.client = None
            # Its kind, status and text, the slot scrubbed (connect_failure), and
            # not chained: pymilvus's own error can quote its connection settings,
            # the token among them, which here carries the label and the engine's token
            raise Exception(connect_failure(e, credential)) from None

        return

    def __del__(self):
        """
        Deinitialize the milvus client.
        """
        # Deinit everything we did
        self.collection = ''
        self.vectorSize = 0
        self.renderChunkSize = 0
        self.similarity = 'COSINE'
        self.client = None

    def _doesCollectionExist(self) -> bool:
        """
        Check if the collection exists.

        The first time it finds the collection, it reads the level the collection is configured
        with, so that reads of a Strong collection stay Strong.

        Returns:
            True if the collection exists.
        """
        if self.client is None:
            return False
        if not self.client.has_collection(collection_name=self.collection):
            return False
        if not self.levelChecked:
            # describe_collection reports the level as an int, and 0 is Strong
            level = self.client.describe_collection(collection_name=self.collection).get('consistency_level')
            self.readConsistency = STRONG_CONSISTENCY if level in (0, STRONG_CONSISTENCY) else READ_CONSISTENCY
            self.levelChecked = True
        return True

    def _createCollection(self, vectorSize: int) -> bool:
        """
        Create a collection, returning True on success and raising on failure.
        """
        # no collection present so far -> Let's build by starting with the parameters for the schema

        schema = MilvusClient.create_schema(
            auto_id=False,
            enable_dynamic_field=False,
        )

        # ID field
        schema.add_field(field_name='id', datatype=DataType.INT64, is_primary=True, max_length=300)

        # create the vector field
        schema.add_field(field_name='vector', datatype=DataType.FLOAT_VECTOR, dim=vectorSize)

        # this is the field for the complete context
        schema.add_field(
            field_name='content',
            datatype=DataType.VARCHAR,
            max_length=65535,  # max length
        )

        # Setup our metadata for filtering
        schema.add_field(field_name='meta', datatype=DataType.JSON)

        # Prepare index parameters
        index_params = self.client.prepare_index_params()

        # Add indexes
        index_params.add_index(field_name='id', index_type=self.scalarIndexType)

        index_params.add_index(
            field_name='vector',
            index_type=self.vectorIndexType,
            metric_type=self.similarity,
            params={'nlist': 1024},  # number of cells in the inverted index
        )

        # Create a collection
        # Note: Use _doesCollectionExist() instead of doesCollectionExist() because
        # this method is called from the base class createCollection() which already
        # holds collectionLock. Using doesCollectionExist() would cause a deadlock.
        if not self._doesCollectionExist():
            self.client.create_collection(collection_name=self.collection, schema=schema, index_params=index_params)
        return True

    def _convertFilter(self, docFilter: DocFilter) -> str:
        """
        Build the generic filter expression based on required permissions, node, parent, etc.
        """
        # Declare the must list to start adding conditions
        must_conditions = []

        if docFilter.nodeId is not None:
            must_conditions.append(f"meta['nodeId'] == '{_escape_milvus_str(docFilter.nodeId)}'")

        # meta holds isTable as a bool and tableId/permissionId as ints: a quoted value never matches
        if docFilter.isTable is not None:
            must_conditions.append(f"meta['isTable'] == {bool(docFilter.isTable)}")

        if docFilter.tableIds is not None:
            table_ids = ', '.join(str(int(t)) for t in docFilter.tableIds)
            must_conditions.append(f"meta['tableId'] in [{table_ids}]")

        if docFilter.parent is not None:
            must_conditions.append(f"meta['parent'] == '{_escape_milvus_str(docFilter.parent)}'")

        if docFilter.permissions is not None:
            permission_ids = ', '.join(str(int(p)) for p in docFilter.permissions)
            must_conditions.append(f"meta['permissionId'] in [{permission_ids}]")

        if docFilter.objectIds is not None:
            object_ids = ', '.join(f"'{_escape_milvus_str(o)}'" for o in docFilter.objectIds)
            must_conditions.append(f"meta['objectId'] in [{object_ids}]")

        # If we are not going after deleted docs, add a condition
        if docFilter.isDeleted is None or not docFilter.isDeleted:
            must_conditions.append("meta['isDeleted'] == False")

        if docFilter.chunkIds is not None:
            chunk_ids = ', '.join(map(str, docFilter.chunkIds))
            must_conditions.append(f"meta['chunkId'] in [{chunk_ids}]")

            # If we are min chunk id, add a condition
        if docFilter.minChunkId is not None:
            must_conditions.append(f"meta['chunkId'] >= {docFilter.minChunkId}")

        # If we are min chunk id, add a condition
        if docFilter.maxChunkId is not None:
            must_conditions.append(f"meta['chunkId'] <= {docFilter.maxChunkId}")

        return must_conditions

    def _convertToDocs(self, points: List[dict]) -> List[Doc]:
        """
        Convert a list of points or records to a docGroup.

        Groups all document chunks  together
        """
        docs: List[Doc] = []

        # Now, add the documents to the results
        for point in points:
            # Check it
            if not isinstance(point, dict):
                raise Exception('scored search is not a dictionary')

            if not isinstance(point.get('id'), int):
                raise Exception('scored id is not an integer')

            # Get the payload
            entity = point.get('entity')
            if entity is None:
                entity = point
                score = 0
            else:
                # Milvus COSINE distance returns values in the range [0, 2] where 0 is
                # identical. We rescale to [0, 1] with 1 meaning most similar to stay
                # consistent with the rest of the codebase score convention.
                if self.similarity == 'COSINE':
                    score = (point.get('distance') + 1) / 2
                else:
                    score = float(1.0 / (1.0 + np.exp(point.get('distance') / -100)))  # expit function unwrapped
                # Ignore it if it doesn't have a high enough score
                if score < self.threshold_search:
                    continue

            # Process the entity as needed
            content = entity.get('content')
            # Process the entity as needed
            metadata = entity.get('meta')

            # Get the payload content and metadata
            metadata = cast(DocMetadata, metadata)

            # Create a new document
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

        # Get cound documents using query
        res = self.client.query(
            collection_name=self.collection, output_fields=['count(*)'], consistency_level=self.readConsistency
        )

        # Parse query result
        return res[0]['count(*)']

    def searchKeyword(self, query: QuestionText, docFilter: DocFilter) -> List[Doc]:
        """
        Keyword search.
        """
        # If the collection does not exists, by definition there are
        # no search results to return
        if not self.doesCollectionExist():
            return []

        # Declare the docs list
        docs: List[Doc] = []

        # Build up the conditions
        must_conditions = self._convertFilter(docFilter=docFilter)

        # Append it
        must_conditions.append(f"content like '{_escape_milvus_str(_like_contains(query.text))}'")

        # Combine all conditions into a single filter expression
        filter_expression = ' and '.join(must_conditions) if must_conditions else None

        # Perform the keyword solo search
        points = self.client.query(
            collection_name=self.collection,
            filter=filter_expression,
            limit=docFilter.limit,
            output_fields=['meta', 'content'],
            consistency_level=self.readConsistency,
        )

        docs = self._convertToDocs(points)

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

        # Declare the docs list
        docs: List[Doc] = []

        # Build up the conditions
        must_conditions = self._convertFilter(docFilter=docFilter)

        # We know the collection exists, now we can check to make sure the
        # embedding is correct. This will throw if the model doesn't match
        self.doesCollectionExist(query.embedding_model)

        # Check embedding
        if query.embedding is None:
            raise Exception('To use semantic search, you must bind to an embedding module')

        # We cannot support non-zero offsets
        if docFilter.offset:
            raise BaseException('Non-zero offset is not supported in semantic searching')

        # Combine all conditions into a single filter expression
        filter_expression = ' and '.join(must_conditions) if must_conditions else None

        # Perform the search
        points = self.client.search(
            collection_name=self.collection,
            data=[query.embedding],
            filter=filter_expression,
            limit=25 if docFilter.limit <= 10 else docFilter.limit,
            output_fields=['meta', 'content'],
            consistency_level=self.readConsistency,
        )

        docs = self._convertToDocs(points[0])

        # Filter results based on retrieval_score_threshold (self.threshold_search)
        docs = [doc for doc in docs if doc.score >= self.threshold_search]

        # Return the results
        return docs

    def get(self, docFilter: DocFilter, checkCollection: bool = True) -> List[Doc]:
        """
        Retrieve document groups matching a given filter.
        """
        # If the collection does not exists, by definition there are
        # no documents matching the get
        if checkCollection and not self.doesCollectionExist():
            return []

        # Convert filter to Milvus format
        must_conditions = self._convertFilter(docFilter)

        # Combine all conditions into a single filter expression
        filter_expression = ' and '.join(must_conditions) if must_conditions else None

        def query(level: str) -> List[dict]:
            """Run the query at a consistency level.

            Args:
                level: The consistency level of the read.

            Returns:
                The matching rows.
            """
            return self.client.query(
                collection_name=self.collection,
                filter=filter_expression,
                output_fields=['meta', 'content'],
                offset=docFilter.offset,
                limit=docFilter.limit,
                consistency_level=level,
            )

        results = query(self.readConsistency)

        # checkCollection=False is the control-row check: a Session read may not show yet the
        # control row another process wrote a moment ago, and a missing row fails the store
        if not results and not checkCollection and self.readConsistency != STRONG_CONSISTENCY:
            results = query(STRONG_CONSISTENCY)

        # Convert results to Docs
        return self._convertToDocs(results)

    def getPaths(self, parent: str | None = None, offset: int = 0, limit: int = 1000) -> Dict[str, str]:
        """
        Retrieve unique parent paths.
        """
        # If the collection does not exists, by definition there are
        # no paths to return
        if not self.doesCollectionExist():
            return {}

        # Base filter: Only chunk 0
        filter_expr = "meta['chunkId'] == 0 and meta['isDeleted'] == false"

        # If parent specified, add condition
        if parent is not None:
            filter_expr += f' and meta["parent"] == {json.dumps(parent)}'

        # Perform the query
        results = self.client.query(
            collection_name=self.collection,
            filter=filter_expr,
            output_fields=['meta'],
            offset=offset,
            limit=limit,
            consistency_level=self.readConsistency,
        )

        # Build paths dictionary
        paths = {}
        for record in results:
            metadata = record.get('meta', {})
            parent_id = metadata.get('parent', None)
            object_id = metadata.get('objectId', None)

            if parent_id and object_id:
                paths[parent_id] = object_id

        return paths

    def addChunks(self, chunks: List[Doc], checkCollection: bool = True) -> None:
        """
        Add document chunks to the document store using batched bulk upsert.

        Args:
            chunks: The batch to write.
            checkCollection: Create the collection if it is missing and check that the chunks match its
                embedding model and vector size; createCollection passes False when it writes its control row.
        """
        # If no documents present, get out
        if not len(chunks):
            return

        # Create the collection if needed
        if checkCollection and not self.createCollection(chunks):
            return

        # The objects this batch starts over
        objectIds = self.objectIdsToReplace(chunks)

        # Erase all documents/chunks associated with those ObjectIds in one operation
        # so we can cleanly insert the new version
        if len(objectIds):
            filter_condition = f"meta['objectId'] in [{', '.join(json.dumps(k) for k in objectIds)}]"
            try:
                # Delete entities
                self.client.delete(collection_name=self.collection, filter=filter_condition)
            except Exception as e:
                engLib.debug(f'Error deleting old chunks: {e}')

        # Collect chunks into batches for bulk upsert instead of one-at-a-time
        batch: List[dict] = []

        def flush_batch():
            nonlocal batch
            if not batch:
                return
            try:
                self.client.upsert(collection_name=self.collection, data=batch)
                engLib.debug(f'Milvus bulk upsert: {len(batch)} chunks inserted')
            except Exception as e:
                engLib.debug(f'Error during bulk upsert ({len(batch)} chunks): {e}')
                raise
            batch = []

        # For each document
        for chunk in chunks:
            # Get the embedding
            embedding = chunk.embedding

            # If we do not have an embedding
            if embedding is None:
                raise Exception('No embedding in document')

            # Append the points // create a unique identifier that fits into an int64 id field
            tmp_struct = {
                'id': np.int64(((uuid.uuid1().time & 0x1FFFFFFFF) << 27) | random.getrandbits(27)),
                'vector': embedding,
                'content': chunk.page_content,
                # A plain dict without the None fields: pymilvus encodes the JSON field itself, and Doc
                # rejects a None it reads back for a field such as nodeId (the control row has many).
                # A chunk without isDeleted is live: default reads match only isDeleted == False.
                'meta': {'isDeleted': False, **chunk.metadata.toDict()},
            }

            batch.append(tmp_struct)

            # Flush when batch reaches configured size
            if len(batch) >= self.bulkInsertBatchSize:
                flush_batch()

        # Flush any remaining chunks
        flush_batch()

    def remove(self, objectIds: List[str]) -> None:
        """
        Delete all documents with a matching objectIds from the document store.
        """
        # By definition, if the collection does not exists, there
        # is nothing to delete
        if not self.doesCollectionExist():
            return

        must_conditions = []

        # If a permissionId list was specified
        if objectIds:
            objectIdsJoint = ', '.join(f"'{_escape_milvus_str(o)}'" for o in objectIds)
            must_conditions.append(f"meta['objectId'] in [{objectIdsJoint}]")

        filter_expression = ' and '.join(must_conditions) if must_conditions else None
        if filter_expression:
            try:
                self.client.delete(collection_name=self.collection, filter=filter_expression, timeout=self.timeout)
            except Exception as e:
                engLib.debug(f'Error removing documents: {e}')
                raise

        return

    def _batchUpsertResults(self, results: List[dict], *, isDeleted: bool) -> None:
        """
        Batch-update the isDeleted metadata field on a list of query results.

        Collects results into batches of bulkInsertBatchSize and upserts them
        together, avoiding the performance bottleneck of one-at-a-time upserts.
        """
        batch: List[dict] = []

        for result in results:
            meta = result.get('meta', {})
            meta['isDeleted'] = isDeleted
            result['meta'] = meta
            batch.append(result)

            if len(batch) >= self.bulkInsertBatchSize:
                self.client.upsert(collection_name=self.collection, data=batch)
                batch = []

        # Flush remaining
        if batch:
            self.client.upsert(collection_name=self.collection, data=batch)

    def markDeleted(self, objectIds: List[str]) -> None:
        """
        Mark the set of documents with the given objectId as deleted.

        They then will not be returned from the search without specifying deleted=True
        """
        # By definition, if the collection does not exists, there
        # is nothing to mark
        if not self.doesCollectionExist():
            return

        must_conditions = []

        # If a permissionId list was specified
        if objectIds:
            objectIdsJoint = ', '.join(f"'{_escape_milvus_str(o)}'" for o in objectIds)
            must_conditions.append(f"meta['objectId'] in [{objectIdsJoint}]")

        filter_expression = ' and '.join(must_conditions) if must_conditions else None
        if not filter_expression:
            return

        results = self.client.query(
            collection_name=self.collection,
            filter=filter_expression,
            output_fields=['id', 'vector', 'content', 'meta'],
            # These rows decide what to change, so they include other processes' writes
            consistency_level=STRONG_CONSISTENCY,
        )

        # Batch-update instead of one-at-a-time to avoid performance bottleneck
        self._batchUpsertResults(results, isDeleted=True)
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

        must_conditions = []

        # If a permissionId list was specified
        if objectIds:
            objectIdsJoint = ', '.join(f"'{_escape_milvus_str(o)}'" for o in objectIds)
            must_conditions.append(f"meta['objectId'] in [{objectIdsJoint}]")

        filter_expression = ' and '.join(must_conditions) if must_conditions else None
        if not filter_expression:
            return

        results = self.client.query(
            collection_name=self.collection,
            filter=filter_expression,
            output_fields=['id', 'vector', 'content', 'meta'],
            # These rows decide what to change, so they include other processes' writes
            consistency_level=STRONG_CONSISTENCY,
        )

        # Batch-update instead of one-at-a-time to avoid performance bottleneck
        self._batchUpsertResults(results, isDeleted=False)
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

        must_condition = []

        # Since chunks are returned in any order, and a single objectId
        # may contain tens of thousands of chunks, we grave them one
        # group at a time (renderChunkSize), put them into an array,
        # join them and call the callback
        offset = 0
        while True:
            # Build filter for getting a set of chunks within the offset range
            must_condition = f"(meta['objectId'] == '{_escape_milvus_str(objectId)}') && ({offset - 1} < meta['chunkId'] < {offset + self.renderChunkSize})"

            results = self.client.query(
                collection_name=self.collection,
                filter=must_condition,
                output_fields=['meta', 'content'],
                consistency_level=self.readConsistency,
            )

            # Create a renderChunkSize array with empty
            # entries. This will allow us to join even when
            # a chunk doesn't come back
            # Process the results
            text = [''] * self.renderChunkSize
            lastIndex = -1

            for point in results:
                content = point['content']
                chunk = point['meta']['chunkId']
                index = chunk - offset

                # Should never happen since we gave it an offset
                if chunk < offset:
                    continue

                text[index] = content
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
