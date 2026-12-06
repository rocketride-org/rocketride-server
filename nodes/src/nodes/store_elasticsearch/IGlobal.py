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
# Unified IGlobal for Elasticsearch and OpenSearch index search nodes.
#
# The backend (elasticsearch or opensearch) is the registration the node runs
# under: both share the same search-option handling and lifecycle.
# ------------------------------------------------------------------------------
from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Callable, Mapping

from rocketlib import IGlobalBase, debug

from ai.common.config import check_credential_resolved
from ai.egress.client import proxy_refusal

from .backend import normalize_opensearch_host, resolve_backend
from .constants import (
    BACKEND_ELASTICSEARCH,
    BACKEND_OPENSEARCH,
    CONNECTION_PROFILES,
    DEFAULT_HIGHLIGHT_FRAGMENT_SIZE,
    MODE_VSTORE,
    OPENSEARCH_CONNECTION_AUTH,
)

# The start check's own bound, in seconds: the save-time probe it replaces gave
# up after 10, where the store's client waits 60 for a bulk write
START_CHECK_TIMEOUT = 10


def _first_use_reason(e: BaseException) -> str | None:
    """
    Classify a failed first call to the server into one fixed reason, never the client's own text.

    The exception and its cause chain are read: the transport wraps a refused
    connection or a TLS failure in its own error. Only what fails every later
    call too is classified: a 401 (the server does not know the credential),
    TLS, a timeout or no connection. A 403 is not: the credential signed in,
    and a key scoped to an index may lack the privilege the probing call needs.

    The names matched are the classes' own, checked against the installed
    clients: elasticsearch 8.19 re-exports elastic_transport 8.19's
    ``ConnectionError``, ``ConnectionTimeout`` and ``TlsError`` and raises
    ``AuthenticationException`` for a 401; opensearch-py 3.2 raises
    ``ConnectionError``, ``ConnectionTimeout``, ``SSLError`` and
    ``AuthenticationException``. Both chain urllib3's error, and urllib3 2's
    ``NewConnectionError`` (a refused connection or an unknown host)
    subclasses ``ConnectTimeoutError``, so it is matched before the word
    ``timeout``: a refused connection is unreachable, not timed out.

    Args:
        e: What the client raised.

    Returns:
        ``'refused the key'``, ``'TLS refused'``, ``'timed out'`` or
        ``'unreachable'``; None when the server answered, so the start goes on.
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
    if named('connect'):
        return 'unreachable'
    return None


def _proxy_refusal(e: BaseException) -> str | None:
    """
    The egress proxy's own reason, when it (not the cluster) refused the first call; None otherwise.

    elasticsearch-py raises an ``ApiError`` for any answer that is not 2xx,
    holding the answer's headers (``meta.headers``) and its parsed body
    (``body``); opensearch-py raises a ``TransportError`` holding its status
    (``status_code``) and parsed body (``info``), to which the OpenSearch
    client on its connection adds the answer's headers
    (``answer_headers``, ``opensearch_client._proxy_connection_class``). A
    refusal is the proxy's when it carries ``x-rr-proxy: refused``, which
    the relay strips from every upstream answer. Read as
    :func:`ai.egress.client.proxy_refusal` reads an httpx answer: the body's
    sentence, else ``x-rr-proxy-error`` (a HEAD's answer has no body). The
    sentence names the connection's type and what was refused, never a key,
    a label or a value. The cause chain is read as ``_first_use_reason``
    reads it.

    Args:
        e: What the client raised.

    Returns:
        The proxy's sentence, or None when no error in the chain is its refusal.
    """
    current, depth = e, 0
    while current is not None and depth < 8:
        meta = getattr(current, 'meta', None)
        headers = getattr(meta, 'headers', None)
        body = getattr(current, 'body', None)
        status = getattr(meta, 'status', 0)
        if headers is None:
            # opensearch-py's error, its headers kept by the connection to the proxy
            headers = getattr(current, 'answer_headers', None)
            body = getattr(current, 'info', None) if headers is not None else None
            status = getattr(current, 'status_code', 0) if headers is not None else 0
        if headers is not None and hasattr(headers, 'get'):
            answer = SimpleNamespace(headers=headers, status_code=status, json=lambda body=body: body)
            reason = proxy_refusal(answer)
            if reason:
                return reason
        current = current.__cause__ or current.__context__
        depth += 1
    return None


class IGlobal(IGlobalBase):
    """
    Global state for the index_search node.

    Holds either an Elasticsearch Store or an OpenSearch client, plus shared
    search options (match operator, highlight, etc.). The backend follows the
    registration the node runs under.
    """

    backend: str = ''
    store = None  # Set when backend == BACKEND_ELASTICSEARCH
    client = None  # Set when backend == BACKEND_OPENSEARCH

    search_enabled: bool = False
    search_match_operator: str = 'or'
    search_exact_slop: int = 0
    search_highlight_enabled: bool = False
    search_highlight_fragment_size: int = DEFAULT_HIGHLIGHT_FRAGMENT_SIZE

    mode: str = MODE_VSTORE  # MODE_INDEX or MODE_VSTORE

    collection: str = ''
    host: str = ''
    vector_dim: int = 0
    score: float = 0.0

    def beginGlobal(self) -> None:
        """Initialize the backend (Elasticsearch or OpenSearch) from the resolved config."""
        self._ensure_dependencies()
        bag = self.IEndpoint.endpoint.bag
        # The resolved config: defaults applied, the active branch flattened
        config = self.config
        self.backend = resolve_backend(self.config.node.provider)
        debug(f'Index search backend: {self.backend}')

        if self.backend == BACKEND_ELASTICSEARCH:
            self._begin_elasticsearch(config, bag)
        else:
            self._begin_opensearch(config)

    def _begin_elasticsearch(self, config: Mapping, bag: dict) -> None:
        """Open the Elasticsearch store and load the search options."""
        from .elasticsearch_store import Store

        self.store = None
        # An Elastic Cloud deployment reaches its cluster on the node's Elasticsearch
        # connection (the service's credentials.when names the same two types); a
        # self-managed one at its own host and port, with no connection
        on_connection = config['profile'] in CONNECTION_PROFILES
        credential = self.server.credential() if on_connection else None
        self.store = Store(self.config.node.provider, config, bag, credential)

        # The save no longer probes (R418): the start names what fails every call
        if on_connection:
            field = 'Elasticsearch connection'
            unreachable = "Elasticsearch: could not reach Elasticsearch ({reason}): check the node's " + field
            proxy_refused = "Elasticsearch: the egress proxy refused the request ({reason}): check the node's " + field
        else:
            field = 'Deployment Type'
            unreachable = "Elasticsearch: could not reach Elasticsearch ({reason}): check the node's Host and Port"
            proxy_refused = None
        # elasticsearch-py's info() takes no timeout; options() returns a copy of
        # the client on the same transport with its own request timeout and
        # retry settings (elasticsearch 8.19 _sync/client/__init__.py:503,
        # request_timeout at :511, max_retries, retry_on_status and
        # retry_on_timeout at :513-515). The timeout bounds one attempt and the
        # transport retries 3 times (429, 502, 503 and 504 among them), so the
        # probe makes one attempt; the store's own calls keep their retries
        client = self.store.client
        self._check_reachable(
            lambda: client.options(
                request_timeout=START_CHECK_TIMEOUT,
                max_retries=0,
                retry_on_status=(),
                retry_on_timeout=False,
            ).info(),
            "Elasticsearch: Elasticsearch refused the key: check the node's " + field,
            unreachable,
            proxy_refused,
        )

        self.mode = config['mode']
        debug(f'Elasticsearch mode: {self.mode}')
        self._load_search_flags(config)

    def _begin_opensearch(self, config: Mapping) -> None:
        """Open the OpenSearch client and load the search options."""
        # The OpenSearch connection (the service's credentials.when names the same value) is its
        # own path; basic and no authentication run below exactly as before
        if config['auth'] in OPENSEARCH_CONNECTION_AUTH:
            self._begin_opensearch_connection(config)
            return

        from .opensearch_client import OpenSearchClient

        use_auth = config['auth'] == 'basic'
        username = (config['username'] or '').strip() if use_auth else None
        password = config['password'] if use_auth else None
        if use_auth:
            # An unfilled password names the missing variable instead of reaching the server.
            check_credential_resolved(self.config.node.provider, 'password', password)

        self.host = normalize_opensearch_host(config['host'], use_auth)
        self.collection = (config['collection'] or '').strip()
        self.mode = config['mode']
        # The vector-store branch carries the dimension and the score
        self.vector_dim = int(config['dim']) if 'dim' in config else 0
        self.score = float(config['score']) if 'score' in config else 0.0
        debug(f'OpenSearch client init host={self.host} collection={self.collection} auth={use_auth}')
        self.client = OpenSearchClient(
            host=self.host,
            username=username,
            password=password,
            verify_certs=False,
            ssl_show_warn=False,
        )

        # The save no longer pings the server (R418): the start names what fails every call
        field = 'Username and Password' if use_auth else 'Authentication'
        # opensearch-py's query_params wrapper moves request_timeout into the
        # call's params, which the transport reads as that request's timeout
        # (opensearch-py 3.2 client/utils.py:166, transport.py:512). The timeout
        # bounds one attempt, and the transport retries a connection error and
        # 502, 503 and 504 up to max_retries (3) times; opensearch-py has no
        # per-call retry setting (no options(), and perform_request reads the
        # transport's own max_retries, transport.py:414), so the probe runs on
        # a client of its own that makes one attempt, closed after it. The
        # store's client keeps its retries
        probe = OpenSearchClient(
            host=self.host,
            username=username,
            password=password,
            verify_certs=False,
            ssl_show_warn=False,
            max_retries=0,
            retry_on_status=(),
            retry_on_timeout=False,
        )
        try:
            client = probe.client
            self._check_reachable(
                lambda: client.info(request_timeout=START_CHECK_TIMEOUT),
                "OpenSearch: OpenSearch refused the sign-in: check the node's " + field,
                "OpenSearch: could not reach OpenSearch ({reason}): check the node's Host",
            )
        finally:
            probe.close()

        self._load_search_flags(config)
        debug(f'OpenSearch beginGlobal host={self.host} collection={self.collection}')

    def _begin_opensearch_connection(self, config: Mapping) -> None:
        """
        Open the OpenSearch client on the node's OpenSearch connection and load the search options.

        The connection holds the cluster's URL, user name and password: the
        client goes to the egress proxy with the connection's label and no
        credential (``opensearch_client.connection_client``), and the proxy
        writes ``Authorization: Basic``. The node's root Host, user name and
        password are not read. The start check is the one the other modes
        make (one attempt, ``START_CHECK_TIMEOUT``, on a probe client closed
        after it), its sentences naming the connection, and a call the proxy
        refuses is named in the proxy's own words.

        Args:
            config: The resolved node config.
        """
        from .opensearch_client import connection_client

        credential = self.server.credential()
        self.host = ''
        self.collection = (config['collection'] or '').strip()
        self.mode = config['mode']
        # The vector-store branch carries the dimension and the score
        self.vector_dim = int(config['dim']) if 'dim' in config else 0
        self.score = float(config['score']) if 'score' in config else 0.0
        debug(f'OpenSearch client init on the connection collection={self.collection}')
        self.client = connection_client(credential)

        # The probe of the other modes: its own client, one attempt, closed after it
        probe = connection_client(credential, max_retries=0, retry_on_status=(), retry_on_timeout=False)
        field = 'OpenSearch connection'
        try:
            client = probe.client
            self._check_reachable(
                lambda: client.info(request_timeout=START_CHECK_TIMEOUT),
                "OpenSearch: OpenSearch refused the sign-in: check the node's " + field,
                "OpenSearch: could not reach OpenSearch ({reason}): check the node's " + field,
                "OpenSearch: the egress proxy refused the request ({reason}): check the node's " + field,
            )
        finally:
            probe.close()

        self._load_search_flags(config)
        debug(f'OpenSearch beginGlobal on the connection collection={self.collection}')

    def _check_reachable(
        self,
        first_call: Callable[[], object],
        refused: str,
        unreachable: str,
        proxy_refused: str | None = None,
    ) -> None:
        """
        Make the node's first call to the server and name what fails every call after it.

        The call is ``info()`` with its own ``START_CHECK_TIMEOUT`` and no
        retries, so a host that never answers stops the start in the probe's
        10 seconds rather than the store client's 60; ``info()`` raises where a ping answers
        False. A refused credential, TLS, a timeout or no connection is raised
        as one fixed sentence that carries neither the host, the credential
        nor the client's text (that stays chained, for the log). The egress
        proxy's refusal (an Elastic Cloud deployment's calls, and an OpenSearch
        connection's, go through it) is
        raised with the proxy's own sentence: it is a 403, which from the
        cluster would mean the cluster is there, but from the proxy means the
        call never left. Any other answer (a 403 for a key scoped to an
        index, a server that does not serve its root) means the server is
        there: the start goes on and the calls meet what they meet, as
        before the save stopped probing.

        Args:
            first_call: Calls ``info()`` on the raw Elasticsearch or OpenSearch client, bounded.
            refused: The sentence for a refused credential (a 401: on a connection, the cluster
                refused the user or key the proxy wrote).
            unreachable: The sentence for the other reasons, with a ``{reason}`` slot.
            proxy_refused: The sentence for the egress proxy's refusal, with a
                ``{reason}`` slot for the proxy's own; None for a client that
                does not go through the proxy, whose 403 is the server's.

        Raises:
            RuntimeError: The server refused the credential or could not be
                reached, or the egress proxy refused the call.
        """
        try:
            first_call()
        except Exception as e:
            refusal = _proxy_refusal(e) if proxy_refused is not None else None
            if refusal is not None:
                raise RuntimeError(proxy_refused.format(reason=refusal)) from e
            reason = _first_use_reason(e)
            if reason is None:
                debug(f'Index search: the server answered the first call with {type(e).__name__}')
                return
            if reason == 'refused the key':
                raise RuntimeError(refused) from e
            raise RuntimeError(unreachable.format(reason=reason)) from e

    def endGlobal(self) -> None:
        """Release the store or client and clear the references."""
        if self.backend == BACKEND_ELASTICSEARCH:
            self.store = None
        elif self.backend == BACKEND_OPENSEARCH:
            if self.client is not None:
                try:
                    self.client.close()
                except Exception:
                    pass
            self.client = None
            debug('OpenSearch endGlobal cleaning up client')

    def _ensure_dependencies(self) -> None:
        """Load the node dependencies once (shared by the Elasticsearch and OpenSearch backends)."""
        from depends import depends  # type: ignore

        requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
        depends(requirements)

    def _load_search_flags(self, config: Mapping) -> None:
        """Read the text-search options: match operator, slop, highlight, fragment size.

        They apply only while the customize switch (``search``) is on; off, the
        class defaults stand. The schema validated the values (the operator is
        an enum, slop and the fragment size are bounded integers), so they are
        read as they are.
        """
        self.search_enabled = bool(config['search'])
        if not self.search_enabled:
            return
        self.search_match_operator = config['matchOperator']
        self.search_exact_slop = int(config['slop']) if self.search_match_operator == 'exact' else 0
        self.search_highlight_enabled = bool(config['highlight'])
        self.search_highlight_fragment_size = int(config['fragment_size'])
        debug(
            f'Search options: enabled={self.search_enabled} matchOperator={self.search_match_operator} '
            f'slop={self.search_exact_slop} highlight={self.search_highlight_enabled} '
            f'fragment_size={self.search_highlight_fragment_size}'
        )
