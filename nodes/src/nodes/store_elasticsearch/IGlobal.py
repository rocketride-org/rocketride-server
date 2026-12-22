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
from typing import Callable, Mapping

from rocketlib import IGlobalBase, debug

from ai.common.utils import refuse_login
from ai.common.utils.outbound import ssl_context, with_operator_roots

from .backend import normalize_opensearch_host, resolve_backend
from .constants import (
    BACKEND_ELASTICSEARCH,
    BACKEND_OPENSEARCH,
    CONNECTION_PROFILES,
    DEFAULT_HIGHLIGHT_FRAGMENT_SIZE,
    MODE_VSTORE,
    OPENSEARCH_CONNECTION_AUTH,
    OPENSEARCH_CONNECTION_TYPE,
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
        """
        Open the Elasticsearch store and load the search options.

        Raises:
            ValueError: A self-managed Host holds a login, or the Elasticsearch connection's URL is empty or holds a
                login, or its API key is empty. Names the setting, never its value.
        """
        from .elasticsearch_store import Store

        self.store = None
        # An Elastic Cloud deployment reaches its cluster on the node's Elasticsearch
        # connection (the service's credentials.when names the same two types); a
        # self-managed one at its own host and port, with no connection
        on_connection = config['profile'] in CONNECTION_PROFILES
        if on_connection:
            creds = self.server.credentials('elasticsearch')
            self._check_elasticsearch_connection(creds.fields)
        else:
            creds = None
            # The client makes a login in the host its own Basic header: a password in a plain setting of the node
            refuse_login(config['host'], 'Elasticsearch: the Host')
        self.store = Store(self.config.node.provider, config, bag, creds)

        # A start that fails from here on closes the store's client before the failure goes up
        try:
            self._check_elasticsearch(config, on_connection)
        except BaseException:
            self._close_elasticsearch()
            raise

    @staticmethod
    def _check_elasticsearch_connection(fields: Mapping) -> None:
        """
        Refuse an Elasticsearch connection the node cannot sign in with: no URL, a login in its URL, or no API key.

        Every request carries the key as ``Authorization: ApiKey``: an empty one is never sent.

        Args:
            fields: The connection's fields (``url``, ``apikey``).

        Raises:
            ValueError: Names the field, never its value.
        """
        url = str(fields.get('url') or '').strip()
        if not url:
            raise ValueError("Elasticsearch: the Elasticsearch connection's URL is empty")
        refuse_login(url, "Elasticsearch: the Elasticsearch connection's URL")
        if not str(fields.get('apikey') or '').strip():
            raise ValueError("Elasticsearch: the Elasticsearch connection's API key is empty")

    def _check_elasticsearch(self, config: Mapping, on_connection: bool) -> None:
        """Make the store's first call to the server, then load the search options."""
        # The save no longer probes: the start names what fails every call
        if on_connection:
            field = 'Elasticsearch connection'
            unreachable = "Elasticsearch: could not reach Elasticsearch ({reason}): check the node's " + field
        else:
            field = 'Deployment Type'
            unreachable = "Elasticsearch: could not reach Elasticsearch ({reason}): check the node's Host and Port"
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
        )

        self.mode = config['mode']
        debug(f'Elasticsearch mode: {self.mode}')
        self._load_search_flags(config)

    def _opensearch_connection(self) -> tuple:
        """
        The OpenSearch connection's server URL, user, password and CA, fetched from the server for this control.

        Returns:
            ``(url, username, password, ca_pem)``; the password as the connection holds it.

        Raises:
            ValueError: No connection could be had (the server's words, and what to do), or its URL, user or password
                is empty. Never quotes the password.
        """
        try:
            fields = self.server.credentials(OPENSEARCH_CONNECTION_TYPE).fields
        except Exception as e:
            raise ValueError(
                f'OpenSearch signs in with an OpenSearch connection, but none could be had ({e}); choose a connection '
                'for this node in its settings, or add one under Settings > Agent Connections'
            ) from None
        url = str(fields.get('url') or '').strip()
        username = str(fields.get('username') or '').strip()
        if not url:
            raise ValueError("OpenSearch: the OpenSearch connection's URL is empty")
        if not username:
            raise ValueError("OpenSearch: the OpenSearch connection's username is empty")
        # Kept exactly as given: a password's whitespace is its own. An empty one is never sent
        password = str(fields.get('password') or '')
        if not password:
            raise ValueError("OpenSearch: the OpenSearch connection's password is empty")
        return url, username, password, str(fields.get('caCertificate') or '')

    def _begin_opensearch(self, config: Mapping) -> None:
        """Open the OpenSearch client and load the search options."""
        from .opensearch_client import OpenSearchClient

        # The same rule as the services.json "when": basic authentication signs in with the node's OpenSearch
        # connection, no authentication reaches the node's Host with no login and takes no connection
        on_connection = config['auth'] == OPENSEARCH_CONNECTION_AUTH
        if on_connection:
            # The connection's server, user, password and CA. The node's Host is not used: the login goes only to
            # the connection's server, reached over HTTPS
            host, username, password, ca_pem = self._opensearch_connection()
            setting = "OpenSearch connection's URL"
        else:
            host, username, password, ca_pem = config['host'], None, None, ''
            setting = 'Host'

        # The client makes a login in the address its own Basic login, and the address is logged: neither holds one
        refuse_login(host, f'OpenSearch: the {setting}')
        self.host = normalize_opensearch_host(host, on_connection, setting)
        self.collection = (config['collection'] or '').strip()
        self.mode = config['mode']
        # The vector-store branch carries the dimension and the score
        self.vector_dim = int(config['dim']) if 'dim' in config else 0
        self.score = float(config['score']) if 'score' in config else 0.0
        debug(f'OpenSearch client init host={self.host} collection={self.collection} auth={on_connection}')
        # The server's certificate is always verified; nothing turns verification off. A cluster with a private
        # or self-signed certificate needs its CA trusted by the server (its outbound CA setting), which the
        # shared outbound helper adds beside the usual roots for an https host; until it is, the start check
        # below fails as TLS refused
        connect = {'host': self.host, 'username': username, 'password': password, 'verify_certs': True}
        if self.host.lower().startswith('https://'):
            # A connection's own CA is trusted beside the usual roots and the operator's, never instead of them
            trust = ssl_context(extra_pem=ca_pem) if ca_pem else with_operator_roots(True)
            if trust is not True:
                # opensearch-py takes a context in place of verify_certs: it verifies the certificate and its name
                connect = {'host': self.host, 'username': username, 'password': password, 'ssl_context': trust}
        self.client = OpenSearchClient(**connect)

        # A start that fails from here on closes the client before the failure goes up
        try:
            # The save no longer pings the server: the start names what fails every call
            field = 'OpenSearch connection' if on_connection else 'Authentication'
            # opensearch-py's query_params wrapper moves request_timeout into the
            # call's params, which the transport reads as that request's timeout
            # (opensearch-py 3.2 client/utils.py:166, transport.py:512). The timeout
            # bounds one attempt, and the transport retries a connection error and
            # 502, 503 and 504 up to max_retries (3) times; opensearch-py has no
            # per-call retry setting (no options(), and perform_request reads the
            # transport's own max_retries, transport.py:414), so the probe runs on
            # a client of its own that makes one attempt, closed after it. The
            # store's client keeps its retries
            probe = OpenSearchClient(**connect, max_retries=0, retry_on_status=(), retry_on_timeout=False)
            try:
                client = probe.client
                self._check_reachable(
                    lambda: client.info(request_timeout=START_CHECK_TIMEOUT),
                    "OpenSearch: OpenSearch refused the sign-in: check the node's " + field,
                    "OpenSearch: could not reach OpenSearch ({reason}): check the node's "
                    + ('OpenSearch connection' if on_connection else 'Host'),
                )
            finally:
                probe.close()

            self._load_search_flags(config)
        except BaseException:
            self._close_opensearch()
            raise
        debug(f'OpenSearch beginGlobal host={self.host} collection={self.collection}')

    def _check_reachable(
        self,
        first_call: Callable[[], object],
        refused: str,
        unreachable: str,
    ) -> None:
        """
        Make the node's first call to the server and name what fails every call after it.

        The call is ``info()`` with its own ``START_CHECK_TIMEOUT`` and no
        retries, so a host that never answers stops the start in the probe's
        10 seconds rather than the store client's 60; ``info()`` raises where a ping answers
        False. A refused credential, TLS, a timeout or no connection is raised
        as one fixed sentence that carries neither the host, the credential
        nor the client's text (that stays chained, for the log). Any other
        answer (a 403 for a key scoped to an index, a server that does not
        serve its root) means the server is there: the start goes on and the
        calls meet what they meet, as before the save stopped probing.

        Args:
            first_call: Calls ``info()`` on the raw Elasticsearch or OpenSearch client, bounded.
            refused: The sentence for a refused credential.
            unreachable: The sentence for the other reasons, with a ``{reason}`` slot.

        Raises:
            RuntimeError: The server refused the credential or could not be reached.
        """
        try:
            first_call()
        except Exception as e:
            reason = _first_use_reason(e)
            if reason is None:
                debug(f'Index search: the server answered the first call with {type(e).__name__}')
                return
            if reason == 'refused the key':
                raise RuntimeError(refused) from e
            raise RuntimeError(unreachable.format(reason=reason)) from e

    def endGlobal(self) -> None:
        """Close the store's client or the OpenSearch client and clear the references."""
        if self.backend == BACKEND_ELASTICSEARCH:
            self._close_elasticsearch()
        elif self.backend == BACKEND_OPENSEARCH:
            self._close_opensearch()
            debug('OpenSearch endGlobal cleaning up client')

    def _close_elasticsearch(self) -> None:
        """Close the Elasticsearch store's client and drop the store; a client that will not close is let go."""
        store, self.store = self.store, None
        if store is None:
            return
        try:
            store.close()
        except Exception as e:
            debug(f'Error closing Elasticsearch client: {type(e).__name__}')

    def _close_opensearch(self) -> None:
        """Close the OpenSearch client and drop it; a client that will not close is let go."""
        client, self.client = self.client, None
        if client is None:
            return
        try:
            client.close()
        except Exception as e:
            debug(f'Error closing OpenSearch client: {type(e).__name__}')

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
