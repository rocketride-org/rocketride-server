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

"""Backend selection and host normalisation shared by the global and the validator (import-light)."""

from typing import Any

from .constants import BACKEND_ELASTICSEARCH, BACKEND_OPENSEARCH


def resolve_backend(logical_type: Any) -> str:
    """The backend of a registration: the opensearch service, else Elasticsearch."""
    return BACKEND_OPENSEARCH if 'opensearch' in str(logical_type).lower() else BACKEND_ELASTICSEARCH


def normalize_opensearch_host(host: str, use_auth: bool, setting: str = "OpenSearch connection's URL") -> str:
    """
    The host with its scheme: http when it names none, https whenever basic authentication is on.

    The scheme is read in any case, so ``HTTP://`` is upgraded exactly as ``http://`` is: a password sent with
    authentication on must never travel over plain HTTP, and certificate verification alone does not turn TLS on.
    The scheme comes back lowercase.

    Args:
        host: The OpenSearch connection's URL, with or without a scheme.
        use_auth: Whether the client signs in (the connection's basic credential mode).
        setting: The setting the host came from, named when it is refused.

    Returns:
        The host with an ``http://`` or ``https://`` scheme.

    Raises:
        ValueError: The host names a scheme other than http or https. Names the setting, never the host.
    """
    host = (host or '').strip()
    scheme, separator, rest = host.partition('://')
    if not separator:
        scheme, rest = 'http', host
    scheme = scheme.lower()
    if scheme not in ('http', 'https'):
        raise ValueError(f'OpenSearch: the {setting} must start with http:// or https://')
    if use_auth and scheme == 'http':
        scheme = 'https'
    return f'{scheme}://{rest}'
