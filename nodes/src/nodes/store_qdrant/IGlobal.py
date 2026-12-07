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
# This class controls the data shared between all threads for the task
# ------------------------------------------------------------------------------
from typing import Any, Dict, Mapping, Optional

from rocketlib import warning

from ai.common.store import StoreGlobalBase

from .connection import FactsCache

# The version check's words, as qdrant_client's own check says them
NO_SERVER_VERSION = 'Failed to obtain server version. Unable to check client-server compatibility.'
INCOMPATIBLE = (
    'Qdrant client version {client} is incompatible with server version {server}. '
    'Major versions should match and minor version difference must not exceed 1.'
)

# A store is opened per request, on the request's own client, never by the control
PER_REQUEST_STORE = 'A Qdrant store is opened per request on its own client (IInstance._store), never by the control.'


def warn_if_incompatible(client: Any) -> None:
    """
    Warn when the Qdrant server's version is one this client does not support, as qdrant_client's own check does.

    The server's version comes from ``GET /`` on the request's client. The
    SDK's own check is off (``check_compatibility=False``) because it would
    run on every client built, which is every request now; the node runs this
    one once per connection per control instead (``FactsCache.claim_version_check``),
    inside the request, so no thread outlives the binding with its client.
    Like the SDK's, the check only warns and never raises: a server that does
    not answer, or answers with no version, is reported as such.

    Args:
        client: The request's Qdrant client.
    """
    try:
        from importlib.metadata import version

        from qdrant_client.common.version_check import is_compatible

        client_version = version('qdrant-client')
        server_version = client.info().version
    except Exception:
        warning(NO_SERVER_VERSION)
        return
    if not server_version:
        warning(NO_SERVER_VERSION)
    elif not is_compatible(client_version, server_version):
        warning(INCOMPATIBLE.format(client=client_version, server=server_version))


class IGlobal(StoreGlobalBase):
    """
    The control's share of the Qdrant node: collection facts, and nothing credentialed.

    The node holds no address and no key in its config: its service declares
    a ``qdrant`` credential, and each request fetches it in the instance
    (``self.server.credentials``), builds its own vendor client and store from
    it and keeps both in the binding's store until the request ends
    (IInstance.py). The control keeps no client, no store built on one and no
    credential (Rod: nothing credentialed at module scope or on the IGlobal).

    What the control does keep is :attr:`facts`: a cache of collection facts
    (exists, vector size, model, distance) keyed by the connection's opaque id
    and the collection, so a request skips the existence and schema probes a
    recent request already made. It never holds a secret or a client.

    The shared store base's per-settings store cache stays empty for this
    node: its ``_open_store`` refuses, because the instance opens every Qdrant
    store itself. The base's ``beginGlobal`` still starts it, and the shared
    lanes read it as the sign that the control is begun.
    """

    serverName: str = 'qdrant'

    # The collection facts, by (connection id, collection); None outside beginGlobal..endGlobal
    facts: Optional[FactsCache] = None

    def beginGlobal(self) -> None:
        """Start the shared store lifecycle and an empty collection-facts cache. No credential is fetched here."""
        super().beginGlobal()
        self.facts = FactsCache()

    def _open_store(self, logical_type: str, config: Mapping, bag: Dict[str, Any]):
        """
        Refuse: a Qdrant store is built per request on the request's client, never by the control.

        Raises:
            Exception: Always; ``IInstance._store`` opens the store instead.
        """
        raise Exception(PER_REQUEST_STORE)

    def endGlobal(self) -> None:
        """Drop the store lifecycle and the collection facts."""
        super().endGlobal()
        self.facts = None
