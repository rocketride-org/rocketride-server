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
One caller's Chroma client, on the caller's own connection.

The node holds no address and no key: its service declares a ``chroma``
credential, so the caller's control is served the connection its levels
chose, and the client sends every request straight to that connection's URL
with its token (``x-chroma-token``, or ``Authorization: Bearer``, as the type
says, and neither where the connection has none), under the node's tenant and
database. A connection's CA certificate is what the client checks the server's
certificate against.

The client's ``Settings`` come from the node alone: the fields that could
send a request elsewhere or add a credential are pinned, and no environment
variable or ``.env`` is read, not even to name the variables that did so
before. chromadb builds the session its client sends on itself, with no
setting for it, so that session is held to the node too: it follows no proxy
the environment names and takes no trust root from it.
"""

import os
from depends import depends

requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
depends(requirements)

from typing import Any, Optional
from urllib.parse import urlsplit

import httpx
from ai.common.database.tls import pem_file
from ai.common.utils import CleartextCredentialError, clients_ignore_the_environment, refuse_key_in_clear
from chromadb.api import fastapi as chroma_fastapi
from chromadb.api.client import Client
from chromadb.config import APIVersion, Settings
from chromadb.errors import ChromaError

# Minimum Chroma server version, as the store checks it, for the open-failure message
from .chroma import _MIN_CHROMA_VERSION

#: The settings the environment or a .env must not change: where requests go, what TLS they
#: use, the credential added to them, and the tenant and database they name. A connection with
#: a CA certificate sets ``chroma_server_ssl_verify`` to it (see settings_for).
PINNED_SETTINGS = {
    'chroma_api_impl': 'chromadb.api.fastapi.FastAPI',
    'chroma_server_ssl_enabled': False,
    'chroma_server_ssl_verify': None,
    'chroma_server_api_default_path': APIVersion.V2,
    'chroma_client_auth_provider': None,
    'chroma_client_auth_credentials': None,
    'chroma_auth_token_transport_header': None,
    'chroma_overwrite_singleton_tenant_database_access_from_auth': False,
}


def _failure(error: BaseException) -> str:
    """
    Why a client did not open, in words a person reads: never a request's text, which names the address.

    Args:
        error: What opening raised.

    Returns:
        Chroma's own message, or the failure's kind.
    """
    if isinstance(error, (ChromaError, ValueError)):
        return str(error)
    if isinstance(error, httpx.TimeoutException):
        return 'Chroma did not answer in time'
    if isinstance(error, httpx.TransportError):
        return 'the Chroma server could not be reached'
    return type(error).__name__


class _NodeSettings(Settings):
    """
    chromadb's settings taken from the arguments alone, never from the environment (R427).

    chromadb's ``Settings`` is a pydantic ``BaseSettings``: left to itself it
    reads every field from the environment and from a ``.env`` file in the
    working directory. Keeping only the init source is pydantic-settings' own
    way to turn the others off, so a field the node does not set is chromadb's
    default, never the engine's.
    """

    @classmethod
    def settings_customise_sources(
        cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings
    ) -> tuple:
        """Return the init source only: no environment variable, ``.env`` file or secrets directory."""
        return (init_settings,)


def settings_for(server_url: str, headers: Optional[dict] = None, ca_file: Optional[str] = None) -> Settings:
    """
    The chromadb settings for a client of the connection's URL, taken from nothing but the node.

    The URL is the host: chromadb then takes its scheme, host, port and path
    as they are and appends ``/api/v2``, and the headers carry the
    connection's token. ``PINNED_SETTINGS`` are set explicitly, every other
    field is chromadb's default (the connection limits
    ``CHROMA_HTTP_KEEPALIVE_SECS``, ``CHROMA_HTTP_MAX_CONNECTIONS`` ... are
    not read from the environment), and Chroma's anonymous product telemetry
    is off, since only the environment could turn it off before.

    Args:
        server_url: The connection's URL.
        headers: The headers every request carries, or None for none.
        ca_file: A file holding the roots the server's certificate is checked
            against (the connection's own CA and the server's outbound CA,
            or the usual roots and the server's CA for a connection naming
            none), or None for chromadb's own roots.

    Returns:
        The settings.
    """
    url = httpx.URL(server_url)
    port = url.port or (443 if url.scheme == 'https' else 80)
    pinned = dict(PINNED_SETTINGS)
    if ca_file:
        # chromadb takes a CA as a file path, which httpx reads when the client is built
        pinned['chroma_server_ssl_verify'] = ca_file
    return _NodeSettings(
        chroma_server_host=server_url,
        chroma_server_http_port=port,
        chroma_server_headers=headers or None,
        anonymized_telemetry=False,
        **pinned,
    )


def connect(creds: Any, tenant: str, database: str) -> Client:
    """
    Open the caller's Chroma client on its own connection: its URL, its token in the header Chroma takes, and its CA.

    The CA certificate is written to a file for chromadb, which loads it while
    the client is built; the file is removed as soon as the client is built
    or fails to be, so none is left behind.

    Args:
        creds: The caller's ``chroma`` credential.
        tenant: The node's tenant.
        database: The node's database.

    Returns:
        The client, shared by every store the caller opens.

    Raises:
        CleartextCredentialError: The connection holds a token and its URL is http:// to a server that is not
            this machine, or names no http:// or https:// scheme at all; nothing was sent.
        Exception: It did not open, naming the tenant, the database and why.
    """
    fields = creds.fields
    headers = {}
    if fields.get('apikey'):
        headers['x-chroma-token'] = str(fields['apikey'])
    if fields.get('bearerToken'):
        headers['authorization'] = f'Bearer {fields["bearerToken"]}'
    if headers:
        # Every request carries the token: one crossing a network unencrypted is refused before anything is
        # written or built, a Chroma on this machine excepted. Not wrapped below: it is not a failure to connect.
        # A URL with no http:// or https:// is sent over plain http by chromadb (SSL is pinned off), and the
        # clear-text check cannot judge a scheme it does not see: such a URL is refused first
        url = str(fields['url']).strip()
        if urlsplit(url).scheme.lower() not in ('http', 'https'):
            raise CleartextCredentialError(
                'This Chroma connection would send its token in clear text: its URL does not start with https:// '
                'or http://, and Chroma sends such a URL over plain http. Start the URL with https://, or with '
                'http:// for a server on this machine (localhost, 127.0.0.1 or ::1).'
            )
        refuse_key_in_clear(url, sender='This Chroma connection', secret='its token')
    # deferred: an engine-path import
    from ai.common.utils.outbound import connection_roots_pem, current

    # chromadb's httpx reads its roots from this file INSTEAD of its own. A connection that names a CA stays
    # pinned to it, with the server's outbound CA beside it and no public root; one that names none gets the
    # usual roots (certifi's) and the server's CA
    ca = str(fields.get('caCertificate') or '').strip()
    operator = current()
    trusted = ca or (operator is not None and operator.ca_pem)
    ca_file = (
        pem_file(connection_roots_pem(ca, base='certifi', pinned=True), prefix='rr-chroma-ca-') if trusted else None
    )

    try:
        # chromadb builds the session its client sends on and takes none from the node: no proxy from
        # the engine's environment, and none of its trust roots either
        clients_ignore_the_environment(chroma_fastapi)
        return Client(tenant=tenant, database=database, settings=settings_for(str(fields['url']), headers, ca_file))
    except Exception as e:
        floor = f'{_MIN_CHROMA_VERSION[0]}.{_MIN_CHROMA_VERSION[1]}'
        # Not chained: an httpx error's text can quote the request, the connection's address in it
        raise Exception(
            f"Failed to connect to Chroma (tenant {tenant}, database {database}) on the node's Chroma connection "
            f"(Settings > Agent Connections). This may be due to the connection's URL or token, a tenant or "
            f'database its Chroma does not hold, or an incompatible/too-old Chroma server (RocketRide '
            f'requires Chroma server >= {floor}). Reason: {_failure(e)}'
        ) from None
    finally:
        if ca_file:
            try:
                os.remove(ca_file)
            except OSError:
                # A file already gone is gone; nothing else can be done with it
                pass
