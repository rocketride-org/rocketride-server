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
from typing import Any, Dict, Mapping

from rocketlib import warning

from ai.common.store import StoreGlobalBase

# How long one request to Qdrant may take, in seconds
REQUEST_TIMEOUT = 60

# The version check's words, as qdrant_client's own check says them
NO_SERVER_VERSION = 'Failed to obtain server version. Unable to check client-server compatibility.'
INCOMPATIBLE = (
    'Qdrant client version {client} is incompatible with server version {server}. '
    'Major versions should match and minor version difference must not exceed 1.'
)


def warn_if_incompatible(client: Any) -> None:
    """
    Warn when the Qdrant server's version is one this client does not support, as qdrant_client's own check does.

    The server's version comes from ``GET /`` on the control's client, so
    the request carries the proxy's hooks like every other. The SDK's own
    check (``check_compatibility``) sends it with a bare ``httpx.get``,
    which takes none of the client's TLS or proxy settings, so it stays
    off. Like the SDK's, the check only warns and never raises: a server
    that does not answer, or answers with no version, is reported as such.

    Args:
        client: The control's Qdrant client.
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
    The control's Qdrant client and its stores.

    The node holds no address and no key: its service declares a ``qdrant``
    credential, so the server resolves the connection its caller's levels
    chose and the node reaches Qdrant through the egress proxy, which sends
    each request to the connection's URL with its API key written in. One
    client per control, built in ``beginGlobal`` and shared by every store
    this control opens.
    """

    serverName: str = 'qdrant'

    # The control's client, aimed at the egress proxy; None outside beginGlobal..endGlobal
    client: Any = None

    def beginGlobal(self) -> None:
        """Start the store cache, build the control's Qdrant client, and check the server's version beside the start."""
        super().beginGlobal()
        self.client = self._connect()
        # In the background, as the SDK's own check ran: the start never waits on it
        self.process.thread(warn_if_incompatible, self.client, name='qdrant-version-check', daemon=True)

    def _connect(self) -> Any:
        """
        Build the Qdrant client for this control's connection, aimed at the egress proxy.

        REST only (``prefer_grpc=False``): the proxy allows a request by its
        path (``/collections/<a collection the connection lists>/...``), and
        gRPC carries the collection inside its message, where no path rule
        can read it. ``qdrant_client`` builds its own ``httpx.Client`` from
        the keyword arguments it does not know, so the proxy's hooks ride
        there: ``auth`` adds the node's label and the engine's token to each
        request, the request hook strips them from any request that leaves
        the proxy's origin, ``verify`` is the hop's TLS setting and
        ``trust_env`` is off so the request is not tunnelled through the
        engine's ``HTTPS_PROXY``.

        No ``api_key`` is given: the proxy drops any ``api-key`` header a
        client sends and writes the connection's own (none for a keyless
        connection), and the client warns about a key on the plain-HTTP hop
        to the proxy. ``port=None`` keeps the client from adding Qdrant's
        6333 to a proxy URL that names no port. The SDK's version check is
        off: it sends ``GET /`` with a bare ``httpx.get`` that takes none of
        these settings; :func:`warn_if_incompatible` makes the same check on
        this client instead (the type allows exactly ``GET /``).

        Returns:
            The client.

        Raises:
            GatewayError: This engine has no egress proxy, or the control has no connection.
        """
        # Imported here: the driver loads its requirements, and the validator
        # path must not; the egress hooks are part of the engine's own process
        from ai.egress.client import EgressAuth

        from .qdrant import QdrantClient

        credential = self.server.credential()
        auth = EgressAuth(credential)
        return QdrantClient(
            url=credential.url,
            port=None,
            prefer_grpc=False,
            timeout=REQUEST_TIMEOUT,
            check_compatibility=False,
            auth=auth,
            event_hooks={'request': [auth.on_request]},
            verify=credential.verify,
            trust_env=False,
        )

    def _open_store(self, logical_type: str, config: Mapping, bag: Dict[str, Any]):
        """Return the driver's Store on the control's client, imported lazily so the validator path never loads the driver."""
        from .qdrant import Store

        return Store(logical_type, config, bag, self.client)

    def endGlobal(self) -> None:
        """Drop every cached store, then close the control's client."""
        super().endGlobal()
        client, self.client = self.client, None
        if client is not None:
            try:
                client.close()
            except Exception:
                # A client that will not close cleanly is still let go
                pass
