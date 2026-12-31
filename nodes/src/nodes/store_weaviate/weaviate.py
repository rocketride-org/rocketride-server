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

from typing import List, Callable, Dict, Any, Mapping, NamedTuple, cast
from urllib.parse import urlsplit
import numpy as np
import re
import time

import weaviate
from weaviate.client import WeaviateClient
from weaviate.classes.init import AdditionalConfig, GrpcConfig, Timeout, Auth
from weaviate.classes.query import Filter, MetadataQuery, Sort
from weaviate.collections.collection import Collection
from weaviate.classes.config import VectorDistances
from weaviate.util import generate_uuid5
import weaviate.classes.config as wc

from weaviate.exceptions import UnexpectedStatusCodeError, WeaviateBaseError

from rocketlib import debug

from ai.common.schema import Doc, DocFilter, DocMetadata, QuestionText
from ai.common.store import DocumentStoreBase
from ai.common.utils.outbound import current as outbound_setting
from ai.common.utils.outbound import roots_pem


# How long a trash update pauses after a page that left the number of pending
# chunks where it was, so a lagging replica can catch up.
_REPEAT_PAUSE_SECONDS = 1.0

# How many such pages in a row a trash update tolerates before it fails.
_MAX_STALLS = 2

# A query rejected for asking for too many objects names the server's limit.
# This matches Weaviate's error text: if Weaviate rewords it, render on a server
# with a lower QUERY_MAXIMUM_RESULTS raises on the first page instead of retrying.
_QUERY_MAXIMUM_RESULTS = re.compile(r"QUERY_MAXIMUM_RESULTS '(\d+)'")

# What an answer's sentence ends with when Weaviate gave no words of its own.
_SEE_THE_LOG = 'the run log holds its message'

# Where the address, the host type, the gRPC port and the key are set: the node's Weaviate connection.
_CONNECTION = 'the connection chosen for this node in Agent Connections'

# The HTTP port a connection's URL with no port is reached on, as the node's own port field defaulted to.
_HTTP_PORT = 8080

# The gRPC port of a connection that names none.
_GRPC_PORT = 50051

# The connection's credential modes (its "credentialMode"): your own server, or Weaviate Cloud.
OWN = 'own'
CLOUD = 'cloud'

# The sentence a Weaviate Cloud connection with no key is refused with, before any client opens.
NO_CLOUD_KEY = f'Weaviate: Weaviate Cloud needs an API key: check {_CONNECTION}'

# The sentence a connection that states neither host type is refused with, before any client opens.
NO_HOST_TYPE = (
    f'Weaviate: the connection states no type of Weaviate host (your own server or Weaviate Cloud): check {_CONNECTION}'
)


def _exception_names(e: BaseException) -> tuple[list[str], list]:
    """
    The class names (lowercase, bases included) and HTTP statuses along an exception's cause chain.

    The client wraps the real cause (a refused connection, a TLS failure, a
    401) in its own start-up error, so the chain is read, not the top alone.

    Args:
        e: What the client raised.

    Returns:
        The names and the statuses found, in chain order.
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
        current = current.__cause__ or current.__context__
        depth += 1
    return names, statuses


def _first_use_reason(e: BaseException) -> str | None:
    """
    Classify a failed client start into one fixed reason, never the client's own text.

    The names matched are the classes' own, checked against weaviate-client
    4.25.1 (``weaviate/exceptions.py``, ``weaviate/connect/v4.py``): a 401 is
    an ``UnexpectedStatusCodeError`` whose ``status_code`` is 401, and an OIDC
    sign-in that fails is ``AuthenticationFailedError``. A 403 is not a refused
    key: the client raises ``InsufficientPermissionsError`` (an
    ``UnexpectedStatusCodeError`` with ``status_code`` 403, its message
    ``forbidden``) for every 403 (``_ConnectionBase.__handle_response``), which
    Weaviate sends for a key it knows whose roles do not permit the call, so it
    is left unclassified and ``_answered_message`` shows Weaviate's words. No
    weaviate class name holds ``forbidden``, so that word is not matched.

    The client reaches the REST API over httpx: a refused connection or an
    unknown host is httpx's ``ConnectError`` (wrapped in
    ``WeaviateConnectionError``, then ``WeaviateStartUpError``), a timeout
    httpx's ``ConnectTimeout`` or ``ReadTimeout`` (``WeaviateTimeoutError``),
    and a failed gRPC health check ``WeaviateGRPCUnavailableError``. urllib3 is
    not on 4.25.1's path, but an error chain that carries it is read the same
    way as the Elasticsearch and Pinecone stores read it: urllib3 2.8's
    ``NewConnectionError`` (and ``NameResolutionError`` under it) subclasses
    ``ConnectTimeoutError``, so it is matched before the word ``timeout``: a
    refused connection is unreachable, not timed out.

    Args:
        e: What the client raised.

    Returns:
        ``'refused the key'``, ``'TLS refused'``, ``'timed out'`` or
        ``'unreachable'``; None when the failure is not about reaching
        Weaviate or signing in.
    """
    names, statuses = _exception_names(e)

    def named(*words: str) -> bool:
        return any(word in name for name in names for word in words)

    if 401 in statuses or named('authentic', 'unauthorized'):
        return 'refused the key'
    if named('ssl', 'tls', 'certificate'):
        return 'TLS refused'
    if named('newconnectionerror'):
        return 'unreachable'
    if named('timeout'):
        return 'timed out'
    if named('connect', 'startup', 'unavailable', 'grpc'):
        return 'unreachable'
    return None


def _answered_message(e: BaseException) -> str | None:
    """
    The sentence for a client start Weaviate answered with an HTTP error (a 403 above all), with its own words.

    The first link of the chain with an HTTP status (400 or above: a gRPC
    status code the client also keeps as ``status_code`` is 0 to 16, never
    taken for one) is read. Weaviate's words are its body's ``error`` list of
    ``{'message': ...}`` items (``UnexpectedStatusCodeError.error`` keeps the
    parsed body; for a gRPC answer it is the details text), else the
    exception's ``message``. They pass through
    ``ai.common.egress_chat.sanitize_provider_message``: no URL, host or key,
    one bounded line. The raw text is cut before sanitizing, its last partial
    run of key characters dropped, so a cut key cannot slip under the
    sanitizer's 24-character rule.

    Args:
        e: What the client raised.

    Returns:
        ``"Weaviate: Weaviate answered with an error (HTTP <n>): <words>"``, or
        None when no link of the chain is an HTTP answer.
    """
    answer, status = None, None
    current, depth = e, 0
    while current is not None and depth < 8:
        # A client's status property can raise on an error that carries none
        try:
            status = getattr(current, 'status_code', None)
        except Exception:
            status = None
        if isinstance(status, int) and not isinstance(status, bool) and status >= 400:
            answer = current
            break
        current = current.__cause__ or current.__context__
        depth += 1
    if answer is None:
        return None

    text = ''
    try:
        body = getattr(answer, 'error', None)
    except Exception:
        body = None
    if isinstance(body, dict):
        inner = body.get('error', body.get('message'))
        if isinstance(inner, list):
            text = '; '.join(
                item['message'] for item in inner if isinstance(item, dict) and isinstance(item.get('message'), str)
            )
        elif isinstance(inner, dict) and isinstance(inner.get('message'), str):
            text = inner['message']
        elif isinstance(inner, str):
            text = inner
    elif isinstance(body, str):
        text = body
    if not text.strip():
        message = getattr(answer, 'message', None)
        text = message if isinstance(message, str) else ''

    said = ''
    try:
        # Imported here: the egress module pulls in the egress client, which only a failed start needs
        from ai.common.egress_chat import sanitize_provider_message
    except ImportError:
        pass
    else:
        # The sanitizer bounds its own input (a key split by its cut is dropped whole)
        said = sanitize_provider_message(text)
    return f'Weaviate: Weaviate answered with an error (HTTP {status}): {said or _SEE_THE_LOG}'


def _log_failed_start(e: BaseException) -> None:
    """
    Write what the client raised to the engine log, sanitized, before a sentence replaces it.

    The engine keeps only ``str()`` of what a node raises, not its
    ``__cause__``, so the client's own error reaches no log unless it is
    written here. Its type and its text go to ``debug``, the text through
    ``ai.common.egress_chat.sanitize_provider_message`` (no URL, host or
    key, one bounded line); never the raw text.

    Args:
        e: What the client raised.
    """
    said = ''
    try:
        # Imported here, as in _answered_message: only a failed start needs the egress module
        from ai.common.egress_chat import sanitize_provider_message
    except ImportError:
        pass
    else:
        said = sanitize_provider_message(str(e))
    debug(f'Weaviate: the client start raised {type(e).__name__}: {said or "(no message)"}')


def _first_use_message(mode: str, reason: str, e: BaseException) -> str:
    """
    The sentence a failed client start raises: the cause, and the connection's field to fix.

    The address, the host type, the gRPC port and the key are the fields of
    the node's Weaviate connection, so the sentence points there. Never the
    host, the key or the client's text: ``_log_failed_start`` writes the
    client's error to the engine log, sanitized.

    Args:
        mode: The connection's host type (its credential mode), ``'cloud'`` or ``'own'``.
        reason: What ``_first_use_reason`` returned.
        e: What the client raised (a gRPC failure names the gRPC port).

    Returns:
        The message.
    """
    if reason == 'refused the key':
        # Either host type: the key, or the lack of one, is the connection's
        return f'Weaviate: Weaviate refused the key: check the API key of {_CONNECTION}'
    if mode != CLOUD and any('grpc' in name for name in _exception_names(e)[0]):
        # Only an own server is reached on the connection's gRPC port
        return f'Weaviate: could not reach Weaviate ({reason}): check the gRPC port of {_CONNECTION}'
    return f'Weaviate: could not reach Weaviate ({reason}): check the URL of {_CONNECTION}'


#: gRPC reads grpc_proxy, https_proxy and http_proxy from the environment unless a channel turns that off.
_NO_ENVIRONMENT_PROXY = ('grpc.enable_http_proxy', 0)


def _additional_config() -> AdditionalConfig:
    """
    The client's timeouts, and nothing taken from the engine's environment.

    REST goes over httpx with ``trust_env`` off (no proxy and no trust roots
    from the environment). The gRPC channel turns off the proxy variables
    gRPC reads, and its trust roots are certifi's, which a secure channel
    otherwise takes from ``GRPC_DEFAULT_SSL_ROOTS_FILE_PATH`` when it is set.

    The operator's outbound setting (ai.common.utils.outbound), when the
    install names one: REST sends through its proxy, and gRPC trusts its CA
    beside certifi's roots. REST's own roots stay httpx's (the driver takes
    none), and gRPC takes no proxy (``grpc.enable_http_proxy`` stays off).

    Returns:
        The configuration every client mode is opened with.
    """
    from grpc import ssl_channel_credentials

    outbound = outbound_setting()
    # certifi's roots, with the operator's CA beside them when the install names one
    credentials = ssl_channel_credentials(root_certificates=roots_pem().encode('ascii'))
    # Only when the install names a proxy: unset, the client takes none, as before
    proxies: Dict[str, Any] = {}
    if outbound is not None and outbound.proxy:
        # Imported only here, so a client with no proxy loads exactly what it did before
        from weaviate.classes.init import Proxies

        proxies['proxies'] = Proxies(http=outbound.proxy_url(), https=outbound.proxy_url())
    return AdditionalConfig(
        timeout=Timeout(init=30, query=60, insert=120),  # Values in seconds
        trust_env=False,
        grpc_config=GrpcConfig(channel_options=[_NO_ENVIRONMENT_PROXY], credentials=credentials),
        **proxies,
    )


class _Endpoint(NamedTuple):
    """Where the connection says Weaviate answers, and its key."""

    # The URL with no scheme, spaces or trailing slashes: Weaviate Cloud's cluster address
    cluster: str
    # An own server's host and HTTP port, read from the URL
    host: str
    port: int
    # An own server's gRPC port
    grpc_port: int
    # The key, stripped; empty when the connection holds none
    key: str
    # The URL said https://: an own server is reached over TLS, REST and gRPC both
    secure: bool


def _endpoint(fields: Mapping) -> _Endpoint:
    """
    Read the connection's fields: the URL, the gRPC port and the key.

    The URL loses its surrounding spaces, a leading ``http://`` or
    ``https://`` and its trailing slashes, as the node's host always did; an
    own server's host and HTTP port are read from what is left, 8080 when it
    names no port. Whether the URL said ``https://`` is kept, so an own
    server named that way is reached over TLS. A connection naming no gRPC
    port takes 50051 (a Weaviate Cloud connection has no gRPC port field).

    Args:
        fields: The connection's fields (``creds.fields``), by their short names: the URL, and the
            chosen host type's own fields (``grpcPort`` and ``apikey`` for your own server, ``apikey``
            for Weaviate Cloud).

    Returns:
        The endpoint.

    Raises:
        ValueError: The URL's port is not a port; the sentence names the connection, not the URL.
    """
    url = str(fields.get('url') or '').strip()
    # Remove leading and trailing spaces, leading http/https and :// and trailing slashes
    cluster = re.sub(r'^https?://', '', url).rstrip('/')
    parts = urlsplit(f'//{cluster}')
    try:
        port = parts.port or _HTTP_PORT
    except ValueError:
        # Never the URL itself: the sentence names where to fix it
        raise ValueError(f'Weaviate: the URL names no usable port: check the URL of {_CONNECTION}') from None
    return _Endpoint(
        cluster=cluster,
        host=parts.hostname or '',
        port=port,
        grpc_port=int(fields.get('grpcPort') or _GRPC_PORT),
        key=str(fields.get('apikey') or '').strip(),
        secure=url.startswith('https://'),
    )


def _connect(mode: str, endpoint: _Endpoint) -> WeaviateClient:
    """
    Open the client for the connection's host type at its endpoint; the client connects as it opens.

    Weaviate Cloud with the connection's key; an own server with the
    connection's key or none. An own server whose URL said ``https://`` is
    reached over TLS for REST and gRPC (``connect_to_local`` only speaks
    plain HTTP and an insecure gRPC channel, which would send a key in the
    clear); one whose URL said ``http://`` or named no scheme is reached as
    written, since a local server with a key commonly answers that way.

    Args:
        mode: The connection's host type (its credential mode), ``'cloud'`` or ``'own'``.
        endpoint: What the connection holds (``_endpoint``).

    Returns:
        The connected client.
    """
    if mode == CLOUD:
        return weaviate.connect_to_weaviate_cloud(
            cluster_url=endpoint.cluster,
            auth_credentials=Auth.api_key(endpoint.key),
            additional_config=_additional_config(),
        )
    if endpoint.secure:
        return weaviate.connect_to_custom(
            http_host=endpoint.host,
            http_port=endpoint.port,
            http_secure=True,
            grpc_host=endpoint.host,
            grpc_port=endpoint.grpc_port,
            grpc_secure=True,
            auth_credentials=Auth.api_key(endpoint.key) if endpoint.key else None,
            additional_config=_additional_config(),
        )
    if not endpoint.key:
        return weaviate.connect_to_local(
            host=endpoint.host,
            port=endpoint.port,
            grpc_port=endpoint.grpc_port,
            additional_config=_additional_config(),
        )
    return weaviate.connect_to_local(
        host=endpoint.host,
        port=endpoint.port,
        grpc_port=endpoint.grpc_port,
        auth_credentials=Auth.api_key(endpoint.key),
        additional_config=_additional_config(),
    )


def open_client(fields: Mapping) -> WeaviateClient:
    """
    Open the caller's one client, once, when the pipeline starts (``IGlobal._build_client``).

    Everything about the server is the connection's: its host type (its
    credential mode, ``credentialMode``: your own server or Weaviate Cloud),
    the URL, the gRPC port of your own server and the key. A connection that
    states neither host type, and Weaviate Cloud on a connection with no
    key, are refused before any client opens. Opening the client is the
    node's first call to Weaviate (the save does not probe): a failure is
    named here, never in the client's raw words, which can carry the
    address. An HTTP answer that is not a refused key (a 403: the key's
    roles) shows Weaviate's own words, sanitized, since they say which
    permission is missing.

    Args:
        fields: The node's Weaviate connection (``creds.fields``), by short name.

    Returns:
        The connected client; the IGlobal closes it in ``endGlobal``.

    Raises:
        ValueError: A connection that states no host type, Weaviate Cloud on a connection with no key, or a
            URL whose port is not a port.
    """
    mode = fields.get('credentialMode')
    if mode not in (OWN, CLOUD):
        raise ValueError(NO_HOST_TYPE)
    endpoint = _endpoint(fields)
    if mode == CLOUD and not endpoint.key:
        raise ValueError(NO_CLOUD_KEY)
    try:
        return _connect(mode, endpoint)
    except Exception as e:
        reason = _first_use_reason(e)
        if reason is not None:
            # The engine keeps only the sentence's str(), not the chained error
            _log_failed_start(e)
            raise RuntimeError(_first_use_message(mode, reason, e)) from e
        answered = _answered_message(e)
        if answered is not None:
            _log_failed_start(e)
            raise RuntimeError(answered) from e
        raise


class Store(DocumentStoreBase):
    node: str = 'weaviate'
    collection: str = ''
    vectorSize: int = 0
    renderChunkSize: int = 32 * 1024 * 1024
    # The most chunks render asks Weaviate for in one page. Weaviate rejects a
    # query whose offset + limit exceeds QUERY_MAXIMUM_RESULTS (10000 by default).
    # A server configured lower lowers this to its limit on the first rejection.
    renderPageSize: int = 10000
    similarity: str = 'Cosine'
    client: WeaviateClient | None = None
    collectionObj: Collection | None = None
    similarityDict: dict = {
        'cosine': VectorDistances.COSINE,
        'dot': VectorDistances.DOT,
        'l2-squared': VectorDistances.L2_SQUARED,
        'hamming': VectorDistances.HAMMING,
        'manhattan': VectorDistances.MANHATTAN,
    }
    # Distance metrics the hfresh vector index supports. hnsw takes every metric
    # in similarityDict above, hfresh does not, so the Cloud fallback in
    # _createCollection is only attempted for these two.
    HFRESH_DISTANCES: frozenset = frozenset(
        {
            VectorDistances.COSINE,
            VectorDistances.L2_SQUARED,
        }
    )

    def __init__(self, provider: str, config: Mapping, bag: Dict[str, Any], client: WeaviateClient):
        """
        Initialize the weaviate vector store.

        The store holds no address and no key: the client is the caller's,
        opened once by ``IGlobal.beginGlobal`` and shared by every store the
        caller opens.

        Args:
            provider: The node's logical type.
            config: The resolved node config (defaults applied, active branch flattened).
            bag: The endpoint's shared bag.
            client: The caller's Weaviate client; closed by the IGlobal, never here.
        """
        # Init the base
        super().__init__(provider, config, bag)

        # Save our parameters
        self.collection = config['collection']
        self.threshold_search = config['score']
        self.similarity = self.similarityDict['cosine']
        self.client = client

    def _doesCollectionExist(self) -> bool:
        """
        Check if the collection exists.
        """
        if self.client is None:
            return False
        if self.client.collections.exists(name=self.collection):
            if self.collectionObj is None:
                self.collectionObj = self.client.collections.get(name=self.collection)
            return True
        else:
            return False

    def _createCollection(self, vectorSize: int = 0) -> None:
        """
        Create a collection, doesn't return anything.

        Function has the same parameters for consistency
        """
        properties = [
            wc.Property(name='content', data_type=wc.DataType.TEXT),
            wc.Property(name='objectId', data_type=wc.DataType.TEXT),
            wc.Property(name='nodeId', data_type=wc.DataType.TEXT),
            wc.Property(name='parent', data_type=wc.DataType.TEXT),
            wc.Property(name='permissionId', data_type=wc.DataType.INT),
            wc.Property(name='isDeleted', data_type=wc.DataType.BOOL),
            wc.Property(name='chunkId', data_type=wc.DataType.INT),
            wc.Property(name='isTable', data_type=wc.DataType.BOOL),
            wc.Property(name='tableId', data_type=wc.DataType.INT),
            wc.Property(name='vectorSize', data_type=wc.DataType.INT),
            wc.Property(name='modelName', data_type=wc.DataType.TEXT),
        ]

        # Shared across both index types; only vector_index_config differs.
        createArgs = {
            'name': self.collection,
            'properties': properties,
            # Define the vectorizer module (none, as we will add our own vectors)
            'vectorizer_config': wc.Configure.Vectorizer.none(),
        }

        try:
            self.collectionObj = self.client.collections.create(
                **createArgs,
                vector_index_config=wc.Configure.VectorIndex.hnsw(
                    distance_metric=self.similarity,
                ),
            )
        except UnexpectedStatusCodeError as hnswError:
            # Newer Weaviate Cloud clusters restrict the vector index type and
            # reject hnsw with 422 CONFIG_NOT_ALLOWED (only their hfresh index
            # is allowed). Retry with hfresh, keeping the distance metric.
            if hnswError.status_code != 422:
                raise
            hfresh = wc.Configure.VectorIndex.hfresh

            # hfresh accepts fewer distance metrics than hnsw. Retrying with one
            # it cannot take would bury the actionable "hnsw not allowed" error
            # under a second, more confusing rejection, so stop here instead.
            if self.similarity not in self.HFRESH_DISTANCES:
                raise

            try:
                self.collectionObj = self.client.collections.create(
                    **createArgs,
                    vector_index_config=hfresh(
                        distance_metric=self.similarity,
                    ),
                )
            except WeaviateBaseError as hfreshError:
                # The hfresh attempt is the workaround, not the diagnosis. A 422
                # that was never about the index type (a rejected property, say)
                # fails both calls, and the first error is the one that explains
                # why, so report it and keep this one as context.
                #
                # Catching the base class rather than UnexpectedStatusCodeError:
                # a connection or timeout error on the retry derives from
                # WeaviateBaseError, not from it, and would otherwise propagate
                # and replace the actionable "hnsw not allowed" error with a
                # network failure that says nothing about the real cause.
                raise hnswError from hfreshError

    def _convertFilter(self, docFilter: DocFilter) -> Filter:
        """
        Build the generic filter based on required permissions, node, parent, etc.
        """
        # Declare the must list to start addding conditions
        must: List[Filter] = []

        # If a nodeId was specified
        if docFilter.nodeId is not None:
            must.append(Filter.by_property('nodeId').equal(docFilter.nodeId))

        if docFilter.isTable is not None:
            must.append(Filter.by_property('isTable').equal(docFilter.isTable))

        if docFilter.tableIds is not None:
            may: List[Filter] = []
            for tableId in docFilter.tableIds:
                may.append(Filter.by_property('tableId').equal(tableId))
            must.append(Filter.any_of(may))

        if docFilter.parent is not None:
            must.append(Filter.by_property('parent').equal(docFilter.parent))

        if docFilter.permissions is not None:
            may: List[Filter] = []
            for permissionId in docFilter.permissions:
                may.append(Filter.by_property('permissionId').equal(permissionId))
            must.append(Filter.any_of(may))

        if docFilter.objectIds is not None:
            may: List[Filter] = []
            for objectId in docFilter.objectIds:
                may.append(Filter.by_property('objectId').equal(objectId))
            must.append(Filter.any_of(may))

        if docFilter.isDeleted is None or not docFilter.isDeleted:
            must.append(Filter.by_property('isDeleted').equal(False))

        if docFilter.chunkIds is not None:
            may: List[Filter] = []
            for chunkId in docFilter.chunkIds:
                may.append(Filter.by_property('chunkId').equal(chunkId))
            must.append(Filter.any_of(may))

        if docFilter.minChunkId is not None:
            must.append(Filter.by_property('chunkId').greater_or_equal(docFilter.minChunkId))

        if docFilter.maxChunkId is not None:
            must.append(Filter.by_property('chunkId').less_or_equal(docFilter.maxChunkId))

        return Filter.all_of(must)

    def _convertToDocs(self, points: Dict) -> List[Doc]:
        """
        Convert a list of points or records to a docGroup.

        Groupsall document chunks  together
        """
        docs: List[Doc] = []

        # Now, add the documents to the results
        for point in points:
            # Get the payload content and metadata
            metadata = cast(
                DocMetadata, {k: v for k, v in point.properties.items() if k not in {'content'} and v is not None}
            )
            content = point.properties.get('content')

            if point.metadata.distance is not None:
                if self.similarity == VectorDistances.COSINE:
                    # Weaviate answers a cosine DISTANCE: 1 - cos(a, b), 0 for an identical
                    # vector and 2 for an opposite one. Rescaled to [0, 1] with 1 as the
                    # best match, the space the retrieval score threshold is set in.
                    score = 1.0 - point.metadata.distance / 2
                else:
                    score = float(1.0 / (1.0 + np.exp(point.metadata.distance / -100)))

                # Ignore it if it doesn't have a high enough score
                if score < 0.20:
                    continue
            else:
                score = 0.0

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

        response = self.collectionObj.aggregate.over_all(total_count=True)
        return response.total_count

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

        # Build up the filters
        filter = self._convertFilter(docFilter=docFilter)

        points = self.collectionObj.query.fetch_objects(
            filters=(filter & Filter.by_property('content').like(f'*{query}*')),
            limit=docFilter.limit,
        )

        # Convert the points into groups
        docs = self._convertToDocs(points.objects)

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

        # Build up the filters
        filter = self._convertFilter(docFilter=docFilter)

        # We know the collection exists, now we can check to make sure the
        # embedding is correct. This will throw if the model doesn't match
        self.doesCollectionExist(query.embedding_model)

        # Check embedding
        if query.embedding is None:
            raise Exception('To use semantic search, you must bind to an embedding module')

        # We cannot support non-zero offsets
        if docFilter.offset:
            raise BaseException('Non-zero offset is not supported in semantic searching')

        points = self.collectionObj.query.near_vector(
            near_vector=query.embedding,
            filters=filter,
            limit=25 if docFilter.limit <= 10 else docFilter.limit,
            return_metadata=MetadataQuery(distance=True),
        )

        # Convert the points into groups
        docs = self._convertToDocs(points.objects)

        # Return them
        return docs

    def get(self, docFilter: DocFilter, checkCollection: bool = True) -> List[Doc]:
        """
        Retrieve document groups matching a given filter.
        """
        # If the collection does not exists, by definition there are
        # no documents matching the get
        if checkCollection and not self.doesCollectionExist():
            return []

        # Convert filter to Weaviate format
        filter_expr = self._convertFilter(docFilter)

        results = self.collectionObj.query.fetch_objects(filters=filter_expr, limit=docFilter.limit)
        # Convert results to Docs
        return self._convertToDocs(results.objects)

    def getPaths(self, parent: str | None = None, offset: int = 0, limit: int = 1000) -> Dict[str, str]:
        """
        Retrieve unique parent paths.
        """
        # If the collection does not exists, by definition there are
        # no paths to return
        if not self.doesCollectionExist():
            return {}

        must: List[Filter] = []
        must.append(Filter.by_property('chunkId').equal(0))
        must.append(Filter.by_property('isDeleted').equal(False))

        # If parent specified, add condition
        if parent is not None:
            must.append(Filter.by_property('parent').equal(parent))

        # Perform the query
        results = self.collectionObj.query.fetch_objects(filters=Filter.all_of(must), offset=offset, limit=limit)

        docs = self._convertToDocs(results.objects)

        # Build paths dictionary
        paths = {}
        for record in docs:
            parent_id = record.metadata.parent
            object_id = record.metadata.objectId

            if parent_id and object_id:
                paths[parent_id] = object_id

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

        # Create the collection if needed
        if checkCollection and not self.createCollection(chunks):
            return

        # The objects this batch starts over
        objectIds = self.objectIdsToReplace(chunks)

        # Erase all documents/chunks associated with those ObjectIds in one operation
        # TODO: Start discussion about better use of upsert() method to increase performance)
        if len(objectIds):
            # Delete entities
            objectIdFilter: List[Filter] = []
            for objectId in objectIds:
                objectIdFilter.append(Filter.by_property('objectId').equal(objectId))
            self.collectionObj.data.delete_many(where=Filter.any_of(objectIdFilter))

        # Enter context manager
        with self.collectionObj.batch.dynamic() as batch:
            # For each document
            for chunk in chunks:
                # Build the object payload
                data = {
                    'content': chunk.page_content,
                }
                data.update(chunk.metadata)

                unique_identifier = ','.join([f'{key}={value}' for key, value in data.items()])
                # Get the embedding
                embedding = chunk.embedding

                # If we do not have an embedding
                if embedding is None:
                    raise Exception('No embedding in document')

                # Add object (including vector) to batch queue
                batch.add_object(properties=data, uuid=generate_uuid5(unique_identifier), vector=chunk.embedding)

        # Check for failed objects
        if len(self.collectionObj.batch.failed_objects) > 0:
            raise Exception(f'Failed to import {len(self.collectionObj.batch.failed_objects)} objects')

        return

    def remove(self, objectIds: List[str]) -> None:
        """
        Delete all documents with a matching objectIds from the document store.
        """
        # By definition, if the collection does not exists, there
        # is nothing to delete
        if not self.doesCollectionExist():
            return

        if not objectIds:
            return

        objectIdsFilter: List[Filter] = []
        for objectId in objectIds:
            objectIdsFilter.append(Filter.by_property('objectId').equal(objectId))
        self.collectionObj.data.delete_many(where=Filter.any_of(objectIdsFilter))
        return

    def _setDeleted(self, objectIds: List[str], deleted: bool) -> None:
        """Update every matching chunk, draining batches in the opposite state.

        Filtering out chunks already updated keeps each query bounded without
        using offsets into a shrinking result set or the server's result window.
        """
        if not objectIds or not self.doesCollectionExist():
            return

        pending = Filter.all_of(
            [
                Filter.any_of([Filter.by_property('objectId').equal(oid) for oid in objectIds]),
                Filter.by_property('isDeleted').equal(not deleted),
            ]
        )
        # Progress is the number of chunks still pending, recounted after each
        # page: O(1) state however many chunks the call touches. A page that
        # leaves the count where it was is a stall (a lagging replica, or an
        # update that does not persist); pause and go on for up to _MAX_STALLS
        # stalls in a row, and fail on the next one instead of looping.
        remaining = self.collectionObj.aggregate.over_all(filters=pending, total_count=True).total_count or 0
        stalls = 0
        while True:
            points = self.collectionObj.query.fetch_objects(filters=pending, limit=1000)
            if not points.objects:
                return
            for point in points.objects:
                self.collectionObj.data.update(uuid=point.uuid, properties={'isDeleted': deleted})
            left = self.collectionObj.aggregate.over_all(filters=pending, total_count=True).total_count or 0
            if left < remaining:
                remaining, stalls = left, 0
                continue
            stalls += 1
            if stalls > _MAX_STALLS:
                raise Exception(
                    f'isDeleted={deleted} did not persist on {left} chunk(s); the change is partly applied, retry to finish'
                )
            time.sleep(_REPEAT_PAUSE_SECONDS)

    def markDeleted(self, objectIds: List[str]) -> None:
        """Hide every chunk of the named documents from ordinary retrieval."""
        self._setDeleted(objectIds, True)

    def markActive(self, objectIds: List[str]) -> None:
        """Restore every soft-deleted chunk of the named documents."""
        self._setDeleted(objectIds, False)

    def render(self, objectId: str, callback: Callable[[str], None]) -> None:
        """
        Given an object id, render the complete document.

        Rehydrates all the chunks into the proper order.
        """
        # By definition, if the collection does not exists, there
        # is nothing to render
        if not self.doesCollectionExist():
            return

        # A document may hold tens of thousands of chunks. Weaviate returns 10
        # objects when no limit is given and rejects a limit above
        # QUERY_MAXIMUM_RESULTS, so page through the document in chunkId
        # order with a keyset cursor. ChunkIds need not be contiguous, and a
        # chunk number can be stored more than once (an upsert without chunk 0
        # that repeats one), so neither a gap nor a page's chunkId span says
        # where the document ends; only a short page does.
        #
        # Render keeps one copy of each chunk number, so after a full page the
        # next one starts at that page's last chunkId (whose copies may not all
        # have fit), or past it when the page held copies of that one chunkId
        # only. The cursor moves forward on every full page, so any number of
        # copies is passed, and re-reading a copy only replaces it in place.
        groupSize = self.renderChunkSize
        groupStart = 0
        pieces: Dict[int, str] = {}

        cursor = 0
        while True:
            objects = self._fetchRenderPage(objectId, cursor)

            lastChunk = cursor
            for point in objects:
                chunk = point.properties.get('chunkId')

                # chunkId is an INT property and the greater_or_equal filter only
                # matches objects that have one, so this skips only a malformed
                # object that has no place in the document's order
                if not isinstance(chunk, int) or chunk < cursor:
                    continue
                lastChunk = max(lastChunk, chunk)

                # Chunks arrive in order, so a chunk past the current group completes it
                if chunk >= groupStart + groupSize:
                    self._emitRenderGroup(pieces, callback)
                    pieces = {}
                    groupStart = chunk - chunk % groupSize

                # Of several copies of one chunk number, the last one read is kept
                pieces[chunk] = point.properties.get('content') or ''

            # Compared after the fetch, which may have lowered the page size to the server's limit
            if len(objects) < self.renderPageSize:
                break
            cursor = self._nextRenderCursor(cursor, lastChunk)

        self._emitRenderGroup(pieces, callback)

    def _fetchRenderPage(self, objectId: str, cursor: int) -> List[Any]:
        """
        Return up to renderPageSize objects of one document from chunkId cursor on, in chunkId order.

        A server whose QUERY_MAXIMUM_RESULTS is below renderPageSize rejects the
        query and names its limit. renderPageSize then drops to that limit, for
        this page and every later render, and the page is fetched again.

        The store is shared by every render with the same settings, so another
        render may lower renderPageSize while this one waits: the limit is
        compared with the page size this request asked for, not the current one.
        """
        while True:
            pageSize = self.renderPageSize
            try:
                points = self.collectionObj.query.fetch_objects(
                    filters=(
                        Filter.by_property('objectId').equal(objectId)
                        & Filter.by_property('chunkId').greater_or_equal(cursor)
                    ),
                    sort=Sort.by_property('chunkId', ascending=True),
                    limit=pageSize,
                )
                return points.objects
            except WeaviateBaseError as error:
                match = _QUERY_MAXIMUM_RESULTS.search(str(error))
                if match is None:
                    raise
                limit = int(match.group(1))

                # Only a limit below the one this request asked for is retried, so the retries end
                if not 0 < limit < pageSize:
                    raise
                self.renderPageSize = min(self.renderPageSize, limit)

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
