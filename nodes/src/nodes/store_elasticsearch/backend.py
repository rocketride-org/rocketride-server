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

"""Backend selection, host normalisation and the egress proxy's hop, shared by both clients (import-light)."""

from typing import Any, NamedTuple, Optional
from urllib.parse import urlsplit

from .constants import BACKEND_ELASTICSEARCH, BACKEND_OPENSEARCH


class ProxyHop(NamedTuple):
    """
    Where a client on a connection sends its requests: the egress proxy's URL for the connection, split.

    Attributes:
        scheme: ``http`` or ``https``.
        host: The proxy's host name.
        port: Its port; the scheme's (443 or 80) when the URL names none.
        path: The URL's path (``/h/<type>``), every request's prefix.
    """

    scheme: str
    host: Optional[str]
    port: int
    path: str

    @property
    def https(self) -> bool:
        """Whether the hop is TLS: only then does a client take the credential's TLS context."""
        return self.scheme == 'https'


def proxy_hop(url: str) -> ProxyHop:
    """
    Split the proxy's URL for a connection (``credential.url``) as both clients take it.

    elasticsearch-py and opensearch-py are each given the proxy as a host
    mapping, never as a URL string: opensearch-py's Connection takes port
    9200 for a host with none, so the scheme's own port is filled in here.
    The values are exactly the ones the Elasticsearch client on its
    connection was built with before it was shared (``urlsplit``'s hostname,
    port or the scheme's, and path).

    Args:
        url: The proxy's URL for the connection.

    Returns:
        The hop.
    """
    parts = urlsplit(url)
    https = parts.scheme == 'https'
    return ProxyHop(parts.scheme, parts.hostname, parts.port or (443 if https else 80), parts.path)


def resolve_backend(logical_type: Any) -> str:
    """The backend of a registration: the opensearch service, else Elasticsearch."""
    return BACKEND_OPENSEARCH if 'opensearch' in str(logical_type).lower() else BACKEND_ELASTICSEARCH


def normalize_opensearch_host(host: str, use_auth: bool) -> str:
    """Ensure the host has a scheme; upgrade to https when auth is enabled."""
    host = (host or '').strip()
    if '://' not in host:
        host = f'http://{host}'
    if use_auth and host.startswith('http://'):
        host = 'https://' + host[len('http://') :]
    return host
