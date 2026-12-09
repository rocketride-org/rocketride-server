# =============================================================================
# RocketRide Engine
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

"""Abstract IGlobal layer shared by every vector store node.

Vector stores differ in transport (Qdrant REST/gRPC, Weaviate, Pinecone, ...)
and in how they validate a collection name, but they share a lifecycle: open
one client, open the store a call names on it and expose the agent tools. That
lifecycle lives here; the driver-specific piece lives in the hooks below.

The IGlobal is one caller's, so its client is too: a node naming a credential
type (``CREDENTIAL_TYPE``) has that caller's connection fetched in
``beginGlobal`` and builds the driver's client from it (``_build_client``),
every store the caller opens is opened on that client (``_open_store``), and
``endGlobal`` closes the stores and then the client.

The collection, the score threshold and the other values a store reads are
parameters: one control serves calls that name different collections. The
IGlobal therefore keeps a BOUNDED cache of driver stores on that one client,
keyed by the store-shaping values of the call's settings. It is a cache, never
state: an evicted store is dropped and opened again on its next use. A store
that holds a connection of its own (a database session, an index handle) is
not closed on eviction, since a call may still be using it: its connection is
released when the store is collected, and ``endGlobal`` closes every store
still cached.
The tool namespace and the two tool switches are read per call by the tool
mixin, so they are not part of the key.

A concrete node implements ``_open_store`` and ``_build_client`` and inherits
the rest. See ``nodes/src/nodes/store_qdrant/IGlobal.py`` for a worked
example. Save-time validation is not part of this class: the engine imports
the package's ``IValidator`` alone in CONFIG mode, so a driver with a
connectivity probe ships it in ``IValidator.py``.
"""

import hashlib
import json
import threading

from abc import ABC, abstractmethod
from collections import OrderedDict
from typing import Any, Dict, List, Mapping, Optional, Tuple

from rocketlib import IGlobalBase, warning

from ai.common.config import check_credential_resolved
from ai.common.targets import admit

from .document_store import DocumentStoreBase

# The most driver stores one control keeps open. A call names its collection
# (and its threshold and the like) as parameters; past this many distinct
# combinations the least recently used store is dropped and opened again when
# a call returns to it. A cache, never state (plan 4.1 rule 1).
STORE_CACHE_MAX = 8

# The settings the tool mixin reads per call. They shape the tool surface, not
# the store, so two calls that differ only in them share one store.
TOOL_SURFACE_KEYS = frozenset({'serverName', 'expose_tools', 'allow_write'})


def _close_store(store: Any) -> None:
    """Close a store that owns something closable; a store that fails to close is reported and let go."""
    close = getattr(store, 'close', None)
    if not callable(close):
        return
    try:
        close()
    except Exception as e:  # noqa: BLE001 - nothing more can be done with a store that will not close
        warning(f'A vector store did not close cleanly: {e}')


class StoreGlobalBase(IGlobalBase, ABC):
    """
    Abstract base for the IGlobal layer of any vector store node.

    One caller's client, built once in ``beginGlobal``, the stores opened on
    it, and both closed in ``endGlobal``.
    """

    # The credential type the node's service declares. Empty means the node's
    # secret is a field of the pipeline's configuration, or its stores open
    # their own connection: ``_build_client`` is then called with None.
    CREDENTIAL_TYPE: str = ''

    # The call setting holding what the connection's scopes list, where they list what a call names: the
    # collection, for a type whose scopes are collections. A call naming one the connection does not
    # list is refused before anything is sent, since nothing in front of the node judges that now.
    # Empty for a node whose connection lists something its calls do not name (a tenant, a database).
    CREDENTIAL_TARGET: str = ''

    # The node's own settings whose values the connection's list must admit: a tenant or a database the
    # node names rather than a call. They are known when the control starts, so one the connection does
    # not list fails the start instead of every call.
    CREDENTIAL_CONFIG_TARGETS: Tuple[str, ...] = ()

    # What the caller's connection lists, as the fetch reported it; empty for a type with no scopes
    scopes: Tuple[str, ...] = ()

    # The driver's default namespace prefix for agent-facing tool names
    # (``<serverName>.search`` ...); a call's ``serverName`` setting overrides it.
    serverName: str = ''

    # Whether the write tools (upsert, delete, soft_delete, restore) may change
    # the store when the node declares no ``allow_write`` field (read by
    # VectorStoreToolMixin). True keeps every existing driver as it was; a
    # driver whose store is shared or managed sets the class default to False
    # and declares the field, which a call then sets.
    allow_write: bool = True

    # Whether the node offers its tool surface at all when the node declares
    # no ``expose_tools`` field (read by VectorStoreToolMixin), like
    # allow_write.
    expose_tools: bool = True

    # The caller's client, built in beginGlobal and shared by every store it
    # opens; None before beginGlobal and after endGlobal.
    client: Any = None

    # Driver stores by the digest of the store-shaping settings, least
    # recently used first; created in beginGlobal, bounded by STORE_CACHE_MAX.
    _stores: Optional['OrderedDict[str, DocumentStoreBase]'] = None

    # Guards the cache: one store is opened per key, even when the calls of a
    # control that name a new collection arrive together.
    _stores_lock: Optional[threading.Lock] = None

    # Embedder hook for the control-plane tool path (search/upsert). Nothing
    # binds it today: the store embeds in the data lane only, and the tool
    # path reports semantic search as unavailable. A query-embedding provider
    # on the store node is a planned addition (plan section 15, item 13).
    embed_query = None
    embed_model_name: Optional[str] = None

    # ------------------------------------------------------------------
    # Abstract interface - every store driver must implement this
    # ------------------------------------------------------------------

    @abstractmethod
    def _open_store(
        self, logical_type: str, config: Mapping, bag: Dict[str, Any], client: Any = None
    ) -> DocumentStoreBase:
        """Instantiate and return the driver's ``DocumentStoreBase`` for one set of store settings.

        Called from ``store_for`` on the first call whose store-shaping
        settings no cached store matches. Must raise if the store cannot be
        constructed so the failure surfaces on that call.

        Args:
            logical_type: The service's logical type.
            config: The CALL's settings (``IInstance.settings``): the
                control's config with the call's parameters over it, defaults
                applied, the active branch flattened, keys read by their short
                name.
            bag: The endpoint's shared bag.
            client: The caller's client, built in ``beginGlobal``. The store
                sends on it and never closes it; the IGlobal does.
        """

    def _build_client(self, creds: Any) -> Any:
        """Build the driver's client from the caller's connection (``creds.fields``), once, in ``beginGlobal``.

        None for a driver whose stores still open their own connection, which
        is then what ``_open_store`` receives.
        """
        return None

    def _close_client(self, client: Any) -> None:
        """Close a client ``_build_client`` built, after its stores; a client that fails to close is let go."""
        close = getattr(client, 'close', None)
        if not callable(close):
            return
        try:
            close()
        except Exception as e:  # noqa: BLE001 - nothing more can be done with a client that will not close
            warning(f'A vector store client did not close cleanly: {e}')

    # The config fields holding what the driver sends its server to sign in.
    # A driver that uses one in some modes only overrides ``_credentials``.
    credential_fields: Tuple[str, ...] = ()

    def _credentials(self, config: Mapping) -> List[Tuple[str, Any]]:
        """The credentials this config has the driver send, as ``(field, value)``."""
        return [(field, config.get(field)) for field in self.credential_fields]

    def _check_credentials(self, config: Mapping) -> None:
        """Raise when a credential is still a ${...} that no saved variable filled.

        Sent as is, the server's "unauthorized" reply would not say which variable is missing.
        """
        for field, value in self._credentials(config):
            check_credential_resolved(self.config.node.provider, field, value)

    # ------------------------------------------------------------------
    # Lifecycle - identical across vector stores
    # ------------------------------------------------------------------

    def beginGlobal(self) -> None:
        """Fetch the caller's connection where the node names a type, build its one client, and start the store cache.

        Nothing a call decides is read here: the collection and the other
        store settings are parameters, so a store is opened by ``store_for``
        on the first call that names its settings. The client is built once
        and is the caller's: a connection edited afterwards reaches that
        caller in its next IGlobal.
        """
        self._stores_lock = threading.Lock()
        self._stores = OrderedDict()

        # A key left as an unfilled ${ROCKETRIDE_...} fails here, before the driver sends it.
        self._check_credentials(self.config)

        creds = None
        if self.CREDENTIAL_TYPE:
            creds = self.server.credentials(self.CREDENTIAL_TYPE)
            self.scopes = tuple(creds.fields.get('scopes') or ())
            # What the node itself names must be covered, before anything is built on the connection
            self._admit_config_targets()
        self.client = self._build_client(creds)

    def _admit_config_targets(self) -> None:
        """Refuse at the start what the connection does not list among the node's own settings (a tenant, a database)."""
        for setting in self.CREDENTIAL_CONFIG_TARGETS:
            admit(self.scopes, setting, str(self.config[setting] or ''))

    def _admit_target(self, settings: Mapping) -> None:
        """Refuse a call naming what the caller's connection does not list, before anything is sent.

        Only for a node whose connection lists what its calls name
        (``CREDENTIAL_TARGET``): a collection, for a type whose scopes are
        collections.

        Args:
            settings: The call's settings.

        Raises:
            TargetRefused: The connection does not list what the call names.
        """
        if not self.CREDENTIAL_TYPE or not self.CREDENTIAL_TARGET:
            return
        admit(self.scopes, self.CREDENTIAL_TARGET, str(settings.get(self.CREDENTIAL_TARGET) or ''))

    def store_for(self, settings: Mapping) -> DocumentStoreBase:
        """Return the driver store for this call's settings, opening it on the caller's client on first use.

        Two calls whose store-shaping settings are equal share one store; the
        tool-surface settings are not part of the key. The key is a digest, so
        no setting value is kept as a key.

        Args:
            settings: The calling instance's ``self.settings``.

        Returns:
            DocumentStoreBase: The store for those settings.
        """
        # Step 1: the call may only name what the caller's connection lists
        self._admit_target(settings)

        # Step 2: the store-shaping settings, as one digest
        shape = {key: settings[key] for key in settings if key not in TOOL_SURFACE_KEYS}
        key = hashlib.sha256(json.dumps(shape, sort_keys=True, default=str).encode('utf-8')).hexdigest()

        with self._stores_lock:
            # Step 3: a store already open for these settings is served from the cache
            store = self._stores.get(key)
            if store is not None:
                self._stores.move_to_end(key)
                return store

            # Step 4: open it from the call's settings on the caller's client and keep it, bounded.
            # An evicted store is dropped unclosed on purpose: closing one here could pull it out
            # from under a call still using it. A connection of its own goes when it is collected.
            store = self._open_store(self.config.node.provider, settings, self.IEndpoint.endpoint.bag, self.client)
            self._stores[key] = store
            while len(self._stores) > STORE_CACHE_MAX:
                self._stores.popitem(last=False)
            return store

    def endGlobal(self) -> None:
        """Close every cached store, then the caller's client."""
        stores, self._stores = self._stores, None
        for store in list(stores.values()) if stores else []:
            _close_store(store)
        client, self.client = self.client, None
        if client is not None:
            self._close_client(client)
