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
# Interface implementation for the Pinecone store
# ------------------------------------------------------------------------------
# We now have real requirements, so load them before we start
# loading our driver
import json
import os
from depends import depends

requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
depends(requirements)

# Load what we need
from typing import List, Callable, Dict, Any, Mapping
import threading
from uuid import uuid4

# The client class IGlobal._build_client builds, once the requirements above are installed
from pinecone.grpc import PineconeGRPC as Pinecone  # noqa: F401
from pinecone import ServerlessSpec, PodSpec

from rocketlib import debug, warning

from ai.common.schema import Doc, DocFilter, DocMetadata, QuestionText
from ai.common.store import CONTROL_OBJECT_ID, DocumentStoreBase

#: Where the key and the type of index are set: the node's Pinecone connection.
_CONNECTION = 'the connection chosen for this node in Agent Connections'

#: The connection's serverless credential modes (its "credentialMode"), each with the cloud its index is created on.
SERVERLESS_CLOUDS = {'serverlessAws': 'aws', 'serverlessGcp': 'gcp', 'serverlessAzure': 'azure'}

#: The connection's credential mode for a pod-based index.
POD = 'pod'

#: Every type of index a connection may state: what the node creates a collection that does not exist yet as.
INDEX_TYPES = (*SERVERLESS_CLOUDS, POD)

#: The pods a new pod-based index is created with.
_PODS = 1

#: The sentence a connection that states no type of index is refused with, when the pipeline starts.
NO_INDEX_TYPE = f'Pinecone: the connection states no type of Pinecone index: check {_CONNECTION}'


def _index_field(index: Any, name: str, default: Any = None) -> Any:
    """Read a field from an index description (``describe_index()`` or a ``list_indexes()`` entry).

    The shape of those entries is not stable across the pinecone client. Older
    releases yielded plain dicts; from v7 the description objects (``IndexModel``)
    are returned instead, and they expose attributes but no ``.get()``. Calling
    ``.get()`` on one raises ``'IndexModel' object has no attribute 'get'``.

    requirements.txt pins no version, so which shape arrives depends on when the
    dependency was resolved.

    Args:
        index: The description, a dict or a model object.
        name: The field to read.
        default: What a missing or None field reads as.

    Returns:
        The field's value; a nested model object comes back as a mapping.
    """
    if isinstance(index, dict):
        return index.get(name, default)
    value = getattr(index, name, None)
    if value is None:
        return default
    # Nested descriptions (``spec``) are themselves model objects; hand back a
    # mapping so callers can treat both shapes alike.
    if not isinstance(value, (str, int, float, bool, dict, list)):
        for converter in ('to_dict', 'model_dump', 'dict'):
            method = getattr(value, converter, None)
            if callable(method):
                try:
                    return method()
                except Exception:
                    continue
        return {
            key: getattr(value, key)
            for key in dir(value)
            if not key.startswith('_') and not callable(getattr(value, key, None))
        }
    return value


def _is_serverless(index: Any) -> bool:
    """Return True when an index description denotes a serverless index.

    The value has to be read, not just the key. ``IndexSpec.to_dict()`` emits
    every variant it knows about, unset ones included, so a pod-based index
    describes itself as ``{'serverless': None, 'pod': {...}, 'byoc': None}``.
    Testing for key membership therefore reports every pod-based index as
    serverless and produces the opposite compatibility warning to the one the
    user needs.

    Args:
        index: The index description.

    Returns:
        Whether the index is serverless.
    """
    spec = _index_field(index, 'spec', {}) or {}
    if isinstance(spec, dict):
        return bool(spec.get('serverless'))
    return bool(getattr(spec, 'serverless', None))


def _first_use_reason(e: BaseException) -> str | None:
    """
    Classify a failed call to Pinecone into one fixed reason, never the SDK's own text.

    The exception, its ``reason`` and its cause chain are read: the client
    wraps a refused connection or a TLS failure in a retry error whose
    ``reason`` is the real cause.

    The names matched are the classes' own, checked against the installed
    pinecone 10.3: ``UnauthorizedError`` (401) carries ``status_code``; a
    ``ForbiddenError`` (403) is not classified, because pinecone documents it
    as a valid key whose roles, quota or a protection setting refuse the
    operation, which "refused the key" would misname, so ``_named_error``
    shows it with the server's own words. ``PineconeTimeoutError`` subclasses the built-in
    ``TimeoutError`` and ``PineconeConnectionError`` is a failed connection;
    the REST client raises them over httpx (``_internal/http_client.py``) and
    the gRPC data plane raises the same classes. Older clients raise urllib3's
    errors, and urllib3 2's ``NewConnectionError`` (a refused connection or an
    unknown host) subclasses ``ConnectTimeoutError``, so it is matched before
    the word ``timeout``: a refused connection is unreachable, not timed out.

    Args:
        e: What the SDK raised.

    Returns:
        ``'refused the key'``, ``'TLS refused'``, ``'timed out'`` or
        ``'unreachable'``; None when the failure is not about reaching
        Pinecone or signing in, which ``_named_error`` names by its status or class.
    """
    names: list[str] = []
    statuses: list = []
    current, depth = e, 0
    while current is not None and depth < 8:
        names += [cls.__name__.lower() for cls in type(current).__mro__]
        for attribute in ('status', 'status_code'):
            # A client's status property can raise on an error that carries none
            try:
                statuses.append(getattr(current, attribute, None))
            except Exception:
                pass
        reason = getattr(current, 'reason', None)
        current = reason if isinstance(reason, BaseException) else (current.__cause__ or current.__context__)
        depth += 1

    def named(*words: str) -> bool:
        return any(word in name for name in names for word in words)

    if 401 in statuses or named('unauthorized', 'authentic'):
        return 'refused the key'
    if named('ssl', 'tls', 'certificate'):
        return 'TLS refused'
    if named('newconnectionerror'):
        return 'unreachable'
    if named('timeout'):
        return 'timed out'
    if named('connect', 'maxretry', 'protocolerror', 'unavailable'):
        return 'unreachable'
    return None


#: What a sentence ends with when Pinecone or the SDK gave no words of its own.
_SEE_THE_LOG = 'the run log holds its message'


def _status_code(error: BaseException) -> int | None:
    """
    The HTTP status an error carries, or None for an error that is not an answer.

    pinecone 10.3's ``ApiError`` (``errors/exceptions.py``) and every
    status-specific subclass carry ``status_code``; older clients'
    ``PineconeApiException`` carried ``status``.

    Args:
        error: One link of the raised error's chain.

    Returns:
        The status as an int, or None.
    """
    for attribute in ('status_code', 'status'):
        # A client's status property can raise on an error that carries none
        try:
            status = getattr(error, attribute, None)
        except Exception:
            continue
        if isinstance(status, int) and not isinstance(status, bool):
            return status
    return None


def _answer(e: BaseException) -> BaseException | None:
    """
    The first error along the raised error's chain that is Pinecone's answer (it carries a status).

    Args:
        e: What the SDK raised.

    Returns:
        That error, or None when no link carries a status.
    """
    current, depth = e, 0
    while current is not None and depth < 8:
        if _status_code(current) is not None:
            return current
        reason = getattr(current, 'reason', None)
        current = reason if isinstance(reason, BaseException) else (current.__cause__ or current.__context__)
        depth += 1
    return None


def _pinecone_words(error: BaseException) -> str:
    """
    The error's own words, made safe to show: no URL, host or key, one bounded line.

    pinecone 10.3 keeps the server's message as ``message`` (``ApiError``
    takes it from the body's ``error.message``, its ``message``, ``detail``
    or ``description``, else the raw text: ``_internal/http_client.py``
    ``_extract_message_and_error_code``); the body's ``error.message`` is read
    when ``message`` is empty, then ``str(error)``. A transport error's text
    names the host it was sent to (``_raise_transport_error`` appends
    ``request to <origin>``), which the sanitizer replaces. The raw text is
    cut before sanitizing, its last partial run of key characters dropped, so
    a cut key cannot slip under the sanitizer's 24-character rule.

    Args:
        error: The error whose words are shown.

    Returns:
        The sanitized words; empty when there are none, or when the sanitizer cannot be loaded.
    """
    try:
        # Imported here: the egress module pulls in the egress client, which only a failed call needs
        from ai.common.egress_chat import sanitize_provider_message
    except ImportError:
        return ''
    text = ''
    message = getattr(error, 'message', None)
    if isinstance(message, str) and message.strip():
        text = message
    else:
        body = getattr(error, 'body', None)
        inner = body.get('error') if isinstance(body, dict) else None
        if isinstance(inner, dict) and isinstance(inner.get('message'), str):
            text = inner['message']
    if not text.strip():
        # str() of a client error is the SDK's own rendering; one that cannot render has no words to show
        try:
            text = str(error)
        except Exception:
            text = ''
    # The sanitizer bounds its own input (a key split by its cut is dropped whole)
    return sanitize_provider_message(text)


def _named_error(e: BaseException) -> RuntimeError:
    """
    The one sentence a failed call to Pinecone raises, never the SDK's raw text.

    In order: a refused key, or Pinecone not reached (``_first_use_reason``),
    each a fixed sentence with no words of Pinecone's; then any other answer
    with a status, a 403 included, with its status and Pinecone's own words
    (pinecone documents a 403 as a valid key that its roles, a quota or a
    protection setting such as deletion protection refuse, and the words say
    which); then any other failure (no answer: the SDK's own checks, a
    decoding failure), with its class name and its words. Words pass through
    ``ai.common.egress_chat.sanitize_provider_message``: no URL, host or key.
    The caller raises it ``from`` the SDK's error, so the whole error stays in
    the log.

    Args:
        e: What the SDK raised.

    Returns:
        The error to raise.
    """
    reason = _first_use_reason(e)
    if reason == 'refused the key':
        return RuntimeError(
            'Pinecone: Pinecone refused the key: check the connection chosen for this node in Agent Connections'
        )
    if reason is not None:
        return RuntimeError(
            f"Pinecone: could not reach Pinecone ({reason}): check this server's network access to Pinecone"
        )
    answer = _answer(e)
    if answer is not None:
        said = _pinecone_words(answer) or _SEE_THE_LOG
        return RuntimeError(f'Pinecone: Pinecone answered with an error (HTTP {_status_code(answer)}): {said}')
    said = _pinecone_words(e) or _SEE_THE_LOG
    return RuntimeError(f'Pinecone: the call to Pinecone failed ({type(e).__name__}): {said}')


class _NamedIndex:
    """
    A Pinecone index whose failed calls name the problem as the first call does.

    Every data-plane call (query, upsert, update, delete, describe_index_stats)
    goes through here, gRPC or REST, so a key revoked, a network lost or any
    other failure after the store's first call is named in the same sentence
    (``_named_error``), never the SDK's raw text.
    """

    def __init__(self, index: Any) -> None:
        """
        Wrap an index the client opened.

        Args:
            index: What ``client.Index(name)`` returned.
        """
        self._index = index

    def __getattr__(self, name: str) -> Any:
        """
        Return the index's attribute; a method comes back with its failures named.

        Args:
            name: The attribute asked for.

        Returns:
            The attribute, or a callable that calls the method and names a failure.
        """
        attribute = getattr(self._index, name)
        if not callable(attribute):
            return attribute

        def call(*args: Any, **kwargs: Any) -> Any:
            try:
                return attribute(*args, **kwargs)
            except Exception as e:
                raise _named_error(e) from e

        return call


def index_spec(index: Mapping) -> Any:
    """
    The spec a new index is created with, from the type of index the connection states and its fields.

    A serverless type (``serverlessAws``, ``serverlessGcp``, ``serverlessAzure``) creates a
    serverless index on that cloud in the connection's ``region``; ``pod`` creates a pod-based
    index of one pod in the connection's ``environment`` on its ``podType``.

    Args:
        index: What the IGlobal hands the store from the connection: ``credentialMode`` and the
            fields of that mode, by short name (``region``, or ``environment`` and ``podType``).

    Returns:
        A ``ServerlessSpec`` or a ``PodSpec``.

    Raises:
        ValueError: The connection states no type of index, or lacks a field its type needs; the
            sentence names the connection, never a value.
    """
    mode = index.get('credentialMode')
    if mode in SERVERLESS_CLOUDS:
        region = str(index.get('region') or '').strip()
        if not region:
            raise ValueError(
                f'Pinecone: the connection names no region for a new serverless index: check {_CONNECTION}'
            )
        return ServerlessSpec(cloud=SERVERLESS_CLOUDS[mode], region=region)
    if mode == POD:
        environment = str(index.get('environment') or '').strip()
        pod_type = str(index.get('podType') or '').strip()
        if not environment or not pod_type:
            raise ValueError(
                'Pinecone: the connection names no environment or pod type for a new pod-based index: '
                f'check {_CONNECTION}'
            )
        return PodSpec(environment=environment, pods=_PODS, pod_type=pod_type)
    raise ValueError(NO_INDEX_TYPE)


"""
Note: a 'collection' as we know it is referred to as an index in pinecone
    * There are objects called 'collectons' within the pinecone architecture and can be found here:
    * https://docs.pinecone.io/guides/indexes/pods/understanding-collections

    From this point forward, any function calls dealing with checking existence of a collection or reffering to a
    collection are actually referring to an index. If the pinecone specific 'collection' is used, it will be referred
    to as pinecone_collection
"""


def _sanitizeMetadata(metadata: Dict[str, Any]) -> Dict[str, Any]:
    """Coerce a metadata mapping into what Pinecone accepts.

    Pinecone takes a string, number, boolean or list of strings, and rejects the
    WHOLE upsert on the first value that is not one of those:
    "Metadata value must be a string, number, boolean or list of strings, got
    'null' for field '<name>'". One unset field therefore loses the entire batch
    of 50 vectors, not the field.

    Two shapes hit this in practice. Several DocMetadata fields are declared
    non-optional but default to None, so anything left unset is a null. And
    attach_source() stores a dict under 'source', which extra='allow' lets
    through -- so every image- or video-derived document (embedding_image,
    thumbnail, frame_grabber) carries a nested value.

    Nulls are dropped, since omitting the key reads back the same:
    DocMetadata(**record) restores the declared default. Nested values are
    JSON-encoded rather than dropped, because they carry provenance worth
    keeping and a string round-trips.
    """
    clean: Dict[str, Any] = {}
    for key, value in metadata.items():
        if value is None:
            continue
        if isinstance(value, (str, bool, int, float)):
            clean[key] = value
        elif isinstance(value, (list, tuple)):
            # Pinecone allows lists of strings only, so render the elements.
            clean[key] = [item if isinstance(item, str) else json.dumps(item, default=str) for item in value]
        else:
            clean[key] = json.dumps(value, default=str)
    return clean


class Store(DocumentStoreBase):
    node: str = 'pinecone'
    collection: str = ''
    host: str = ''
    port: int = 0
    vectorSize: int = 0
    renderChunkSize: int = 32 * 1024 * 1024
    payload_limit: int = 32 * 1024 * 1024
    similarity: str = 'cosine'
    metric: str | None = None
    threshold_search: float = 0.0
    client = None
    # The type of index the connection states and its fields (``credentialMode`` and its mode's own), never the key
    index: Mapping = {}
    # Whether the existing index's type was compared with the connection's, which is done once per store
    _index_type_checked: bool = False
    # The store's index handle (its own data-plane connection), opened on first use and closed by close()
    _opened_index: Any = None

    def __init__(self, provider: str, config: Mapping, bag: Dict[str, Any], client: Any, index: Mapping):
        """
        Initialize the pinecone vector store. We use our own custom DocumentStoreBase.

        Args:
            provider: The node's logical type.
            config: The resolved node config (defaults applied).
            bag: The endpoint's shared bag.
            client: The caller's Pinecone client, built once by the IGlobal; the store keeps no key.
            index: The type of index the caller's connection states and that mode's fields
                (``credentialMode``, and ``region`` or ``environment`` and ``podType``), handed over by
                the IGlobal: what a collection that does not exist yet is created as.
        """
        # Init the base
        super().__init__(provider, config, bag)

        # Save our parameters
        self.collection = config['collection']  # name of our pinecone index

        # The connection's type of index: a serverless one on a cloud, or a pod-based one
        self.index = dict(index)
        self.threshold_search = config['score']

        # The metric is pinned for new indexes: Pinecone accepts cosine,
        # euclidean or dotproduct; an index created before the pin keeps its
        # own metric, which _indexMetric reads back for the score conversion
        self.similarity = 'cosine'

        # The caller's client
        self.client = client

        # Guards opening the index handle once, however many calls share the store
        self._index_lock = threading.Lock()
        return

    def close(self) -> None:
        """
        Close the store's index handle; the IGlobal closes every store it holds, then the client.
        """
        with self._index_lock:
            index, self._opened_index = self._opened_index, None
        if index is not None:
            index.close()

    def __del__(self):
        """
        Deinitialize the store; the client is the IGlobal's.
        """
        # Deinit everything we did
        self.collection = ''
        self.renderChunkSize = 0
        self.similarity = 'cosine'
        self.metric = None
        self.client = None

    def _doesCollectionExist(self) -> bool:
        """
        Check if the collection exists: the store's first call to Pinecone.

        Every operation passes here first, so this is where a wrong key or an
        unreachable service is named (the save no longer probes), and
        where an existing index of the other type than the connection's is
        reported, once per store.

        Returns:
            Whether the index exists.

        Raises:
            RuntimeError: Pinecone refused the key, could not be reached, or
                answered with an error, named in one sentence (``_named_error``);
                the SDK's own error is chained for the log.
        """
        if self.client is None:
            return False

        try:
            exists = self.client.has_index(self.collection)
        except Exception as e:
            raise _named_error(e) from e

        if exists and not self._index_type_checked:
            self._warn_index_type_mismatch()
        return exists

    def _index(self) -> _NamedIndex:
        """
        Return the store's index for data-plane calls, every failure named as the first call names it.

        The index is opened once per store and reused by every call (it holds
        its own connection); ``close`` closes it. Opening it can itself ask
        Pinecone for the index's host, so that call is named too, and a failed
        open is tried again by the next call.

        Returns:
            The index, its calls' failures named.

        Raises:
            RuntimeError: The call failed, named in one sentence (``_named_error``).
        """
        with self._index_lock:
            if self._opened_index is None:
                try:
                    self._opened_index = _NamedIndex(self.client.Index(self.collection))
                except Exception as e:
                    raise _named_error(e) from e
            return self._opened_index

    def _warn_index_type_mismatch(self) -> None:
        """
        Warn, once per store, when the existing index is not of the type the connection states.

        The store keeps using the index as it is (the type only shapes a new
        index); the warning tells the user which type of connection matches
        it. The check is advisory: a description Pinecone does not give skips
        it and never fails the operation that asked whether the index exists.
        """
        self._index_type_checked = True
        try:
            description = self.client.describe_index(self.collection)
        except Exception as e:
            debug(f'Pinecone: the index type was not compared ({type(e).__name__})')
            return
        serverless = _is_serverless(description)
        mode = self.index.get('credentialMode')
        if mode in SERVERLESS_CLOUDS and not serverless:
            warning(
                f"Collection '{self.collection}' exists and is pod-based but the connection's type of Pinecone "
                "index is serverless. Please choose a Pinecone connection of type 'Pod-based index' to use this "
                'collection'
            )
        elif mode == POD and serverless:
            warning(
                f"Collection '{self.collection}' exists and is serverless but the connection's type of Pinecone "
                'index is pod-based. Please choose a Pinecone connection of a serverless type to use this collection'
            )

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

        Args:
            vectorSize: The dimension of the index to create.

        Returns:
            True.

        Raises:
            RuntimeError: A call to Pinecone failed (a 403 for a project at its
                index quota is the usual one), named in one sentence (``_named_error``).
            ValueError: The connection lacks what its type of index needs (``index_spec``).
        """
        if not self._doesCollectionExist():
            # The connection's type of index, and where it is created
            spec = index_spec(self.index)

            # Create the collection
            try:
                self.client.create_index(name=self.collection, dimension=vectorSize, metric=self.similarity, spec=spec)
            except Exception as e:
                raise _named_error(e) from e

        return True

    def _indexMetric(self) -> str:
        """
        Return the metric the index was created with, read once from Pinecone.

        New indexes take the pinned cosine metric. An index created while the
        metric was still a setting keeps the euclidean or dotproduct metric it
        was built with, and Pinecone scores its matches in that metric, so the
        score conversion must follow the index, not the pin.

        Returns:
            The index's metric.

        Raises:
            RuntimeError: The call to Pinecone failed, named in one sentence (``_named_error``).
        """
        # Ask Pinecone the first time only; the metric of an index never changes
        if self.metric is None:
            try:
                description = self.client.describe_index(self.collection)
            except Exception as e:
                raise _named_error(e) from e
            metric = getattr(description, 'metric', None)

            # Fall back to the pin when the description does not report one
            self.metric = metric if isinstance(metric, str) else self.similarity

        return self.metric

    @staticmethod
    def _similarity(score: float, metric: str) -> float:
        """
        Convert a raw Pinecone match score to a similarity where higher is closer.

        cosine: Pinecone returns the cosine similarity, in [-1, 1]; kept as is.
        dotproduct: Pinecone returns the raw dot product, already higher for a
            closer match; kept as is. It equals the cosine similarity for
            unit-length embeddings, which is what the threshold assumes.
        euclidean: Pinecone returns the squared euclidean distance, lower for a
            closer match; mapped to 1 / (1 + d), so an identical vector scores
            1.0 and the score falls toward 0.0 as the distance grows.
        """
        if metric == 'euclidean':
            return 1.0 / (1.0 + score)
        return score

    def _convertFilter(self, docFilter: DocFilter) -> str:
        """
        Build the generic filter based on required permissions, node, parent, etc.
        """
        # Start with isDeleted to handle none and isDeleted
        finalFilterList = [{'isDeleted': {'$eq': docFilter.isDeleted is not None and docFilter.isDeleted}}]
        # Declare the filters we could be filtering the collection on and how we filter them
        filters = {
            '$eq': {'nodeId': docFilter.nodeId, 'isTable': docFilter.isTable, 'parent': docFilter.parent},
            '$in': {
                'tableId': docFilter.tableIds,
                'permissionId': docFilter.permissions,
                'objectId': docFilter.objectIds,
                'chunkId': docFilter.chunkIds,
            },
            '$gte': {'chunkId': docFilter.minChunkId},
            '$lte': {'chunkId': docFilter.maxChunkId},
        }

        # Looping through filter types to get all filter attributes that are not None
        for filter_type in filters:
            for doc_filter_attribute in filters[filter_type]:
                if filters[filter_type][doc_filter_attribute] is not None:
                    finalFilterList.append(
                        {doc_filter_attribute: {filter_type: filters[filter_type][doc_filter_attribute]}}
                    )

        # Return full filter
        return {'$and': finalFilterList}

    def _convertToDocs(self, points: List[dict]) -> List[Doc]:
        """
        Convert a list of points or records to a docGroup.

        Groups all document chunks  together
        """
        docs: List[Doc] = []

        # Now, add the documents to the results
        for point in points:
            # Get the point's content and meadata
            metadata = DocMetadata(**point['metadata'])
            content = point['metadata']['content']

            # Determine the score of this document
            score = point['score']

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

        index = self._index()
        return int(index.describe_index_stats()['total_vector_count'])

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

        # Adding keyword search to filters
        filter['$and'].append({'content': {'$contains': query.text}})

        # Convert the points into groups
        docs = self.get(filter)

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

        # Getting index
        index = self._index()

        # Check embedding
        if query.embedding is None:
            raise Exception('To use semantic search, you must bind to an embedding module')

        # We cannot support non-zero offsets
        if docFilter.offset:
            raise BaseException('Non-zero offset is not supported in semantic searching')

        # Resolve the index metric before the query, so a failed lookup
        # surfaces as the search error instead of discarding fetched results;
        # it is cached after the first success
        metric = self._indexMetric()

        # Perform the search
        points = index.query(
            vector=query.embedding,
            top_k=docFilter.limit if docFilter.limit is not None else 25,
            filter=filter,
            include_metadata=True,
            include_values=False,
        )['matches']

        # Convert each raw score to a higher-is-closer similarity in the
        # index's own metric, so the threshold and the returned score mean
        # the same thing on a legacy euclidean index as on a cosine one
        points = [
            {'score': self._similarity(point['score'], metric), 'metadata': point['metadata']} for point in points
        ]

        # Apply the score threshold post query. A cosine match score can be
        # negative, so 0.0 ("All results" in vector.score) skips the filter
        # rather than dropping the negative matches
        if self.threshold_search > 0.0:
            points_satisfy_threshold = [point for point in points if point['score'] >= self.threshold_search]
        else:
            points_satisfy_threshold = points

        # Convert the points into groups
        docs = self._convertToDocs(points_satisfy_threshold)

        # Return them
        return docs

    def get(self, docFilter: DocFilter, checkCollection: bool = True) -> List[Doc]:
        """
        Given a filter, return the document groups matching the filter.
        """
        # If the collection does not exists, by definition there are
        # no documents matching the get
        if checkCollection and not self.doesCollectionExist():
            return []

        # Build up the filter
        filter = self._convertFilter(docFilter=docFilter)

        # Getting index
        index = self._index()
        vector_size = int(index.describe_index_stats()['dimension'])

        # Perform the search
        records = index.query(
            vector=[1] * vector_size, top_k=10000, filter=filter, include_metadata=True, include_values=False
        )['matches']

        # Convert the points into documents
        docs = self._convertToDocs(records)
        return docs

    def getPaths(self, parent: str | None = None, offset: int = 0, limit: int = 1000) -> Dict[str, str]:
        """
        Query and return all the unique parent paths.
        """
        # If the collection does not exists, by definition there are
        # no paths to return
        if not self.doesCollectionExist():
            return {}

        # Build up the filter for chunkId = 0
        filterList = [{'chunkId': {'$eq': 0}}, {'isDeleted': {'$eq': False}}]

        # If parent specified, add it to the filter
        if parent is not None:
            filterList.append({'parent': {'$eq': parent}})

        # Build the full filter
        filter = {'$and': filterList}

        # Getting index
        index = self._index()
        vector_size = int(index.describe_index_stats()['dimension'])

        # Pinecone doesn't support offset directly, so we need to query with a larger top_k
        # and handle pagination manually. We'll query for offset + limit results and slice
        top_k = offset + limit if limit > 0 else 10000

        # Perform the query
        records = index.query(
            vector=[1] * vector_size,
            top_k=top_k,
            filter=filter,
            include_metadata=True,
            include_values=False,
        )['matches']

        # Apply offset and limit manually
        paginated_records = records[offset : offset + limit] if limit > 0 else records[offset:]

        # Build up the path list
        paths: Dict[str, str] = {}

        # Fill it in
        for record in paginated_records:
            # Get the metadata
            metadata_dict = record.get('metadata')
            if metadata_dict is None:
                continue

            # Convert to DocMetadata to access fields
            metadata = DocMetadata(**metadata_dict)

            # Get the parent and objectId
            parent_path = metadata.parent
            object_id = metadata.objectId

            # Add it to the paths dict
            if parent_path is not None:
                paths[parent_path] = object_id

        # And return what we found
        return paths

    def addChunks(self, chunks: List[Doc], checkCollection: bool = True) -> None:
        """
        Add document chunks to the document store.

        (currently doing it chunk by chunk but will upgrade to batch additions with payload limits like others)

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

        points_to_upsert = []

        # The objects this batch starts over; the control row is never deleted
        objectIds = [objectId for objectId in self.objectIdsToReplace(chunks) if objectId != CONTROL_OBJECT_ID]

        def flush():
            """Delete the replaced objects on the first call, then upsert the queued points."""
            nonlocal points_to_upsert
            nonlocal objectIds

            # Getting index
            index = self._index()

            # Batch operation for deletion
            if len(objectIds):
                self.remove(objectIds)

            # Batch operation for upsert
            if len(points_to_upsert):
                index.upsert(vectors=points_to_upsert)

            # Clear them
            objectIds = []
            points_to_upsert = []

        sum_size = 0
        # For each document
        for chunk in chunks:
            # Get the embedding
            embedding = chunk.embedding

            # If we do not have an embedding
            if embedding is None:
                raise Exception('No embedding in document')

            metadata = dict(chunk.metadata)
            # Never None: the sanitizer below drops null values, and readers index
            # metadata['content'] directly, so a missing key breaks every later read.
            metadata['content'] = chunk.page_content or ''

            # Bogus document which is not compatible with pinecone because it can't accept all zeroes
            if chunk.metadata.objectId == CONTROL_OBJECT_ID:
                embedding[-1] = 1
                metadata['nodeId'] = ''
                metadata['parent'] = ''
                metadata['permissionId'] = 0
                metadata['isTable'] = False
                metadata['tableId'] = 0

            metadata = _sanitizeMetadata(metadata)

            # Append the points // create a unique identifier that fits into an int64 id field
            vector_struct = {
                'id': str(uuid4()),
                'values': embedding,
                'metadata': metadata,
            }

            cur_size = self.estimatePayloadBytes(metadata=metadata, embedding=embedding)

            # Pinecone maxes out at 100 for bulk upsert but chose 50 to ensure it doesn't hit the limit
            if points_to_upsert and (len(points_to_upsert) >= 50 or sum_size + cur_size > self.payload_limit):
                flush()
                sum_size = 0

            points_to_upsert.append(vector_struct)
            sum_size += cur_size

        flush()

    def updateRecords(
        self, objectIds: List[str], metadataUpdates: Dict[str, Any] = None, isDeleteOperation: bool = False
    ) -> None:
        """
        Collect the ids of records in a list of objectIds to update or delete the records.
        """
        if not objectIds:
            return

        # By definition, if the collection does not exists, there
        # is nothing to update
        if not self.doesCollectionExist():
            return

        # Getting index
        index = self._index()
        object_ids_filter = {'objectId': {'$in': objectIds}}

        # Deleting if we need to fully remove documents
        if isDeleteOperation:
            index.delete(filter=object_ids_filter)
            return

        if not metadataUpdates:
            return

        vector_size = int(index.describe_index_stats()['dimension'])
        batch_size = 1000

        # Query only records that still differ from the target metadata state.
        # This makes every loop iteration monotonic: updated records are excluded
        # from subsequent queries, so we can safely process batches until complete.
        pending_conditions = [{key: {'$ne': value}} for key, value in metadataUpdates.items()]
        pending_filter = {
            '$and': [
                object_ids_filter,
                pending_conditions[0] if len(pending_conditions) == 1 else {'$or': pending_conditions},
            ]
        }

        # Updating the metadata fields we want changed for the batch update
        while True:
            records = index.query(
                vector=[1] * vector_size,
                top_k=batch_size,
                filter=pending_filter,
                include_metadata=False,
                include_values=False,
            )['matches']
            if not records:
                break

            batch_ids = [record['id'] for record in records]
            for id_to_update in batch_ids:
                index.update(id=id_to_update, set_metadata=metadataUpdates)
            if len(batch_ids) < batch_size:
                break
        return

    def remove(self, objectIds: List[str]) -> None:
        """
        Delete all documents with a matching objectIds from the document store.
        """
        self.updateRecords(objectIds, isDeleteOperation=True)
        return

    def markDeleted(self, objectIds: List[str]) -> None:
        """
        Mark the set of documents with the given objectId as deleted.

        They then will not be returned from the search without specifying deleted=True
        """
        self.updateRecords(objectIds, {'isDeleted': True})
        return

    def markActive(self, objectIds: List[str]) -> None:
        """
        Mark the set of documents with the given objectId as active.

        This occurs if a document now "comes back" after begin deleted
        """
        self.updateRecords(objectIds, {'isDeleted': False})
        return

    def render(self, objectId: str, callback: Callable[[str], None]) -> None:
        """
        Render the complete document.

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
            # Building the docFilter to grab chunks matching the objectId and within current chunkId renderSize range
            chunk_range_objectId_filter = DocFilter()
            chunk_range_objectId_filter.objectIds = [objectId]
            chunk_range_objectId_filter.minChunkId = offset
            chunk_range_objectId_filter.maxChunkId = offset + self.renderChunkSize

            # Perform the query
            chunks_in_range = self.get(chunk_range_objectId_filter)

            # Create a renderChunkSize array with empty
            # entries. This will allow us to join even when
            # a chunk doesn't come back
            text: List[str] = [''] * self.renderChunkSize
            lastIndex = -1

            # Now, add the documents to the results
            for chunk in chunks_in_range:
                # Get the info
                # Get the point's content and meadata
                metadata = chunk.metadata
                content = chunk.page_content

                # Should never happen since we gave it an offset
                if metadata.chunkId < offset or metadata.chunkId >= offset + self.renderChunkSize:
                    continue

                # Get the index into the array
                chunk_offset_index = metadata.chunkId - offset

                # Add it to our array
                text[chunk_offset_index] = content

                # Determine the highest index we use
                if chunk_offset_index > lastIndex:
                    lastIndex = chunk_offset_index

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
