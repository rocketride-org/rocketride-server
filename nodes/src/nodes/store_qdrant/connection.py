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

"""
The pieces of the node's per-request connection that hold no credential and need no engine.

The node fetches its ``qdrant`` credential inside each request
(``self.server.credentials('qdrant', scopes=['collection'])``, IInstance.py)
and keeps what it builds from it in the binding's own store, never on the
IGlobal, a module or ``self``. What that path decides is here, as plain
functions a unit test runs with no server, keyring or engine:

- :func:`client_options`: the vendor client's arguments, from the fetch's
  ``fields`` (the type's property short names: ``url``, ``apikey``,
  ``caCertificate``), as the node built its client before the egress proxy;
- :func:`refuse_unlisted`: the connection's collection list, which the node
  keeps itself now that no proxy judges each request (credential call design
  §0, "a connection's target list is kept by node code");
- :func:`facts_key` and :class:`FactsCache`: a cache of collection FACTS
  (it exists, its vector size, its model, its distance) on the IGlobal, keyed
  by the connection's opaque id and the collection. Never a secret, never a
  client.
"""

import ssl
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, Mapping, Optional, Tuple

#: How long one request to Qdrant may take, in seconds (the node's value before the proxy)
REQUEST_TIMEOUT = 60

#: The connection names no server: the type requires a URL, so a row without one is broken
NO_URL = 'The Qdrant connection has no URL. Set the URL of the Qdrant server in the connection.'

#: The connection's CA certificate does not load as PEM (its text is never quoted)
BAD_CA = "The Qdrant connection's CA certificate is not a PEM certificate. Paste the CA's PEM text in the connection."

#: The request's collection is not one the connection lists: refused before anything is sent
NOT_LISTED = (
    'The Qdrant collection "{collection}" is not among the collections this connection lists ({listed}): '
    "nothing was sent to Qdrant. Add it to the connection's collections, or choose a collection it lists."
)

#: How long a collection's facts are served from the cache, in seconds. A collection deleted or rebuilt
#: outside RocketRide is noticed at most this long after the fact; a burst of requests skips the probes
FACTS_TTL = 60.0

#: The most collections' facts one control keeps; past it the oldest entry goes
FACTS_MAX = 256


class CollectionNotListed(Exception):
    """The request's collection is not one the connection lists; nothing was sent."""


def trust_context(pem: str) -> ssl.SSLContext:
    """
    Build the TLS context for a Qdrant behind a private CA: the CA trusted beside the usual roots, never instead.

    The usual roots are the ones httpx trusts by default (certifi's bundle), so
    a connection with a CA reaches a public Qdrant exactly as one without it.

    Args:
        pem: The connection's ``caCertificate``: one or more PEM certificates.

    Returns:
        The context to hand the client as ``verify``.

    Raises:
        ValueError: The text is not a PEM certificate (the message never quotes it).
    """
    try:
        import certifi

        context = ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        # No certifi in this interpreter: the system's roots are the usual ones
        context = ssl.create_default_context()
    try:
        context.load_verify_locations(cadata=pem)
    except (ssl.SSLError, ValueError):
        raise ValueError(BAD_CA) from None
    return context


def client_options(fields: Mapping[str, Any]) -> Dict[str, Any]:
    """
    Return the keyword arguments of the vendor ``QdrantClient``, from a fetched credential's fields.

    As the node built its client before the egress proxy (3e5a36883f^1,
    qdrant.py): ``QdrantClient(url=url, api_key=apikey, prefer_grpc=False,
    timeout=60)``. A URL with no port is reached on Qdrant's 6333, the SDK's
    default, as the old node always did. Two differences, both from the
    request-scoped life of the client:

    - ``check_compatibility`` is off: the SDK's check sends ``GET /`` on every
      client it builds, which is now every request. The node checks the
      version once per connection instead (``warn_if_incompatible``).
    - a connection's ``caCertificate`` (the type has one; the old node had
      none) becomes ``verify``, the CA trusted beside the usual roots, as the
      proxy trusted it.

    Args:
        fields: ``creds.fields``: ``url`` (required), ``apikey`` and ``caCertificate`` (both optional).

    Returns:
        The client's keyword arguments. The API key is among them: the caller
        builds the client at once and keeps only the client.

    Raises:
        ValueError: The connection names no URL, or its CA certificate is not PEM.
    """
    # Step 1: where the server is; a trailing "/" dropped as the old node dropped it from its host
    url = str(fields.get('url') or '').strip().rstrip('/')
    if not url:
        raise ValueError(NO_URL)

    # Step 2: the key, or none for a Qdrant that takes none (the type's placement is optional)
    apikey = str(fields.get('apikey') or '').strip()
    options: Dict[str, Any] = {
        'url': url,
        'api_key': apikey or None,
        'prefer_grpc': False,
        'timeout': REQUEST_TIMEOUT,
        'check_compatibility': False,
    }

    # Step 3: a private CA, trusted beside the usual roots
    ca = str(fields.get('caCertificate') or '').strip()
    if ca:
        options['verify'] = trust_context(ca)
    return options


def refuse_unlisted(collection: Any, targets: Iterable[str]) -> None:
    """
    Refuse a collection the connection does not list, before anything is sent.

    The connection lists the collections it may reach (its ``scopes``); the
    fetch's reply carries them as ``creds.targets``. With no proxy judging each
    request, this check is the only place the list is kept (credential call
    design §0 and §7.2, "``targets`` is load-bearing"). A name is matched
    exactly, as Qdrant names a collection.

    Args:
        collection: The request's collection (``self.settings['collection']``).
        targets: ``creds.targets``.

    Raises:
        CollectionNotListed: ``collection`` is not in ``targets``.
    """
    listed = tuple(targets or ())
    if isinstance(collection, str) and collection in listed:
        return
    raise CollectionNotListed(NOT_LISTED.format(collection=collection, listed=', '.join(listed) if listed else 'none'))


def facts_key(connection: Optional[str], collection: str) -> Optional[Tuple[str, str]]:
    """
    Return the facts cache's key for a collection of a connection, or None when there is no safe key.

    The key is the connection's opaque id (``creds.connection``, credential
    call design §1: an HMAC of the keyring row's id and its non-secret
    members, different for two rows even on one host, changed when the URL
    changes) and the collection. Two callers reading one row share an entry,
    which is safe because an entry is served only after the request's
    collection passed :func:`refuse_unlisted` against that request's own
    targets (security review N6).

    Without a connection id there is no key: the cache is skipped rather than
    keyed on anything else, because the only other candidates (the URL from
    ``creds.fields``, the host) are coarser, so two different rows could share
    one entry and serve each other's facts.

    Args:
        connection: ``creds.connection``, or None where the fetch carries none.
        collection: The request's collection.

    Returns:
        ``(connection, collection)``, or None.
    """
    if not connection or not isinstance(connection, str):
        return None
    return (connection, collection)


@dataclass(frozen=True)
class CollectionFacts:
    """
    What the node learns about a collection on its first probe: facts, never a secret.

    The collection exists (an entry is made only for one that does), the
    vector size and the embedding model its control row records, and its
    distance metric.
    """

    vector_size: int
    model_name: str
    distance: str


class FactsCache:
    """
    Collection facts by ``(connection id, collection)``, held on the IGlobal for the control's life.

    It holds no credential and no client: a request builds its own client and
    store, and the cache only spares that store the existence and schema
    probes (two round trips) on a collection a recent request already checked.
    Bounded (:data:`FACTS_MAX`) and aged (:data:`FACTS_TTL`); safe from any thread.
    """

    def __init__(self, ttl: float = FACTS_TTL, limit: int = FACTS_MAX, clock: Callable[[], float] = time.monotonic):
        """
        Start the cache empty.

        Args:
            ttl: How long an entry is served, in seconds.
            limit: The most entries kept.
            clock: The time source, in seconds (a test passes its own).
        """
        self._ttl = ttl
        self._limit = limit
        self._clock = clock
        self._lock = threading.Lock()
        self._entries: 'OrderedDict[Tuple[str, str], Tuple[float, CollectionFacts]]' = OrderedDict()
        self._version_checked: 'OrderedDict[str, None]' = OrderedDict()

    def get(self, key: Tuple[str, str]) -> Optional[CollectionFacts]:
        """Return the facts kept for ``key`` while they are fresh, else None (a stale entry is dropped)."""
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            stamped, facts = entry
            if self._clock() - stamped >= self._ttl:
                del self._entries[key]
                return None
            return facts

    def put(self, key: Tuple[str, str], facts: CollectionFacts) -> None:
        """Keep ``facts`` for ``key``, the oldest entry dropped past the limit."""
        with self._lock:
            self._entries[key] = (self._clock(), facts)
            self._entries.move_to_end(key)
            while len(self._entries) > self._limit:
                self._entries.popitem(last=False)

    def forget(self, key: Tuple[str, str]) -> None:
        """Drop the entry for ``key``, if any."""
        with self._lock:
            self._entries.pop(key, None)

    def claim_version_check(self, connection: str) -> bool:
        """
        Return True the first time a connection asks, so its server's version is checked once per control.

        Args:
            connection: ``creds.connection``.
        """
        with self._lock:
            if connection in self._version_checked:
                return False
            self._version_checked[connection] = None
            while len(self._version_checked) > self._limit:
                self._version_checked.popitem(last=False)
            return True

    def view(self, key: Tuple[str, str]) -> 'FactsView':
        """Return the entry for ``key`` as the request's store reads and writes it."""
        return FactsView(self, key)


class FactsView:
    """One collection's entry of a :class:`FactsCache`, as a request's store sees it."""

    def __init__(self, cache: FactsCache, key: Tuple[str, str]):
        """Bind the view to its cache and key."""
        self._cache = cache
        self._key = key

    def get(self) -> Optional[CollectionFacts]:
        """The collection's facts while fresh, else None."""
        return self._cache.get(self._key)

    def put(self, vector_size: int, model_name: str, distance: str) -> None:
        """Record the collection's facts after a probe found it."""
        self._cache.put(self._key, CollectionFacts(int(vector_size), str(model_name), str(distance)))

    def forget(self) -> None:
        """Drop the collection's facts."""
        self._cache.forget(self._key)
