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
The control's Chroma client, aimed at the egress proxy.

The node holds no address and no key: its service declares a ``chroma``
credential, so the server resolves the connection its caller's levels chose,
and the client sends every request to the proxy's URL for that connection
(``self.server.credential().url``). The proxy sends it on to the connection's
URL with its token written in (``x-chroma-token``, or ``Authorization:
Bearer``), and lets through only the calls the type allows, under a tenant and
a database the connection lists.

chromadb-client takes no HTTP client of its own: each ``FastAPI`` server it
builds makes an ``httpx.Client`` that trusts the environment (``HTTP_PROXY``,
``SSL_CERT_FILE``), and a ``Client`` opens two of them (its own and its admin
client's) and calls the server from its constructor. :class:`EgressClient`
puts the node's own client (:func:`ai.egress.client.http_client`: the proxy's
hooks, the hop's TLS, ``trust_env`` off) in place of each before its first
request, and refuses to open if it could not. Its ``Settings`` are pinned
where the environment or a ``.env`` could send a request elsewhere or add a
credential; the variables that did so before are named in a warning and
otherwise ignored.
"""

import os
from depends import depends

requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
depends(requirements)

from typing import Any, Callable, List, Optional

import httpx
from chromadb.api.client import Client
from chromadb.config import APIVersion, Settings
from chromadb.errors import ChromaError
from rocketlib import warning

from ai.egress.client import REFUSED_HEADER, Credential, http_client, proxy_refusal

# Minimum Chroma server version, as the store checks it, for the open-failure message
from .chroma import _MIN_CHROMA_VERSION

#: How long each request may take: no limit, as chromadb's own client set none.
REQUEST_TIMEOUT = None

#: The settings the environment or a .env must not change: where requests go, what TLS they
#: use, the credential added to them, and the tenant and database they name.
PINNED_SETTINGS = {
    'chroma_api_impl': 'chromadb.api.fastapi.FastAPI',
    'chroma_server_ssl_enabled': False,
    'chroma_server_ssl_verify': None,
    'chroma_server_headers': None,
    'chroma_server_api_default_path': APIVersion.V2,
    'chroma_client_auth_provider': None,
    'chroma_client_auth_credentials': None,
    'chroma_auth_token_transport_header': None,
    'chroma_overwrite_singleton_tenant_database_access_from_auth': False,
}

#: What a variable that changed chromadb's TLS or credential before now means, by setting.
_IGNORED = {
    'chroma_server_ssl_verify': "the proxy verifies the server, against the Chroma connection's CA certificate if it has one",
    'chroma_client_auth_provider': "the token is the Chroma connection's (API key or token, or Bearer token)",
    'chroma_client_auth_credentials': "the token is the Chroma connection's (API key or token, or Bearer token)",
    'chroma_auth_token_transport_header': "the token is the Chroma connection's (API key or token, or Bearer token)",
    'chroma_overwrite_singleton_tenant_database_access_from_auth': "the node's tenant and database are used as configured",
    'chroma_server_api_default_path': f"the node calls Chroma's {APIVersion.V2.value} API",
}


class ChromaRefused(PermissionError):
    """The egress proxy refused a request: its own reason, which names the connection's type and what was refused."""


def _raise_refusal(response: httpx.Response) -> None:
    """
    Raise the egress proxy's refusal in its own words, before chromadb reads its answer as a server error.

    Args:
        response: An answer, its body not yet read.

    Raises:
        ChromaRefused: The proxy, not the server, refused the request.
    """
    if response.headers.get(REFUSED_HEADER) != 'refused':
        return
    response.read()
    raise ChromaRefused(f'the egress proxy refused the request: {proxy_refusal(response)}')


def _refusal_behind(error: BaseException) -> Optional[ChromaRefused]:
    """
    The proxy's refusal that chromadb turned into its own error, if one did.

    chromadb's constructor catches every exception from its tenant check and
    raises ``ValueError('Could not connect to tenant ...')`` in its place (and
    ``ValueError(str(e))`` from its identity call), so the refusal survives
    only as the context of the error it raised.

    Args:
        error: What one of chromadb's calls raised.

    Returns:
        The refusal behind it, or None.
    """
    seen = set()
    while error is not None and id(error) not in seen:
        if isinstance(error, ChromaRefused):
            return error
        seen.add(id(error))
        error = error.__cause__ or error.__context__
    return None


def ignored_variables(ambient: Settings) -> List[str]:
    """
    The warnings for the variables the environment (or a .env) sets that no longer change the node's client.

    Each names its variable and never its value: a credential may be one.

    Args:
        ambient: chromadb's settings as the environment and a .env make them.

    Returns:
        One warning per variable set, in a fixed order.
    """
    found = []
    for name, meaning in _IGNORED.items():
        value = getattr(ambient, name, None)
        if value is None or value == PINNED_SETTINGS[name]:
            continue
        found.append(f'{name.upper()} is set for this engine and no longer changes store_chroma: {meaning}')
    return found


def _failure(error: BaseException) -> str:
    """
    Why a client did not open, in words a person reads: never a request's text, which names the proxy.

    Args:
        error: What opening raised.

    Returns:
        The proxy's refusal, Chroma's own message, or the failure's kind.
    """
    if isinstance(error, (ChromaRefused, ChromaError, ValueError)):
        return str(error)
    if isinstance(error, httpx.TimeoutException):
        return 'Chroma did not answer in time'
    if isinstance(error, httpx.TransportError):
        return 'the egress proxy could not be reached'
    return type(error).__name__


class EgressClient(Client):
    """
    chromadb's ``Client`` whose every request goes through the node's own httpx client.

    Each server the client calls (its own and its admin client's) gets the
    node's client in place of the one chromadb built, before that server's
    first request: :meth:`get_user_identity` is the first call the
    constructor makes on its own server, :meth:`_validate_tenant_database`
    the first on its admin client's. One httpx client serves both.
    """

    def __init__(
        self, open_session: Callable[[httpx.Limits], httpx.Client], *, tenant: str, database: str, settings: Settings
    ):
        """
        Open the client: its identity, its tenant and its database are asked for at once, as chromadb does.

        Args:
            open_session: Builds the node's httpx client, given the connection
                limits chromadb's settings ask for.
            tenant: The tenant every call names.
            database: The database every call names.
            settings: chromadb's settings (:func:`settings_for`).
        """
        self._open_session = open_session
        self._session: Optional[httpx.Client] = None
        try:
            super().__init__(tenant=tenant, database=database, settings=settings)
        except BaseException:
            # chromadb released its systems; the node's httpx client is this class's to close
            session, self._session = self._session, None
            if session is not None:
                session.close()
            raise

        # Fail closed: a server still on chromadb's own client would bypass the hooks
        if not (self._uses_session(self._server) and self._uses_session(self._admin_client._server)):
            self.close()
            raise RuntimeError('store_chroma could not aim the Chroma client at the egress proxy')

    def _uses_session(self, server: Any) -> bool:
        """Whether a server sends through the node's httpx client."""
        return self._session is not None and getattr(server, '_session', None) is self._session

    def _adopt(self, server: Any) -> None:
        """
        Put the node's httpx client in place of the one chromadb built for ``server``, keeping its headers.

        Args:
            server: One of the client's ``FastAPI`` servers.

        Raises:
            RuntimeError: The server holds no httpx client where chromadb 1.5.9 keeps one.
        """
        own = getattr(server, '_session', None)
        if self._session is not None and own is self._session:
            return
        if not isinstance(own, httpx.Client):
            raise RuntimeError('store_chroma could not aim the Chroma client at the egress proxy')
        if self._session is None:
            self._session = self._open_session(server.http_limits)
        # Content-Type and chromadb's User-Agent; never a credential (none is set)
        self._session.headers.update(own.headers)
        server._session = self._session
        own.close()

    def get_user_identity(self) -> Any:
        """The constructor's first call on its own server: aim it at the proxy first."""
        self._adopt(self._server)
        try:
            return super().get_user_identity()
        except Exception as e:
            # chromadb rewraps every failure; the proxy's refusal is raised in its own words
            refusal = _refusal_behind(e)
            if refusal is None:
                raise
            raise refusal from None

    def _validate_tenant_database(self, tenant: str, database: str) -> None:
        """
        The first call on the admin client's server: aim it at the proxy first.

        chromadb answers any failure of its tenant check with "Could not
        connect to tenant ... Are you sure it exists?": a tenant the
        connection does not list is the proxy's refusal, raised in its own words.
        """
        self._adopt(self._admin_client._server)
        try:
            super()._validate_tenant_database(tenant=tenant, database=database)
        except Exception as e:
            refusal = _refusal_behind(e)
            if refusal is None:
                raise
            raise refusal from None

    def close(self) -> None:
        """Release chromadb's systems, then close the node's httpx client."""
        try:
            super().close()
        finally:
            session, self._session = self._session, None
            if session is not None:
                session.close()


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


def settings_for(proxy_url: str) -> Settings:
    """
    The chromadb settings for a client of the proxy's URL, taken from nothing but the node (R427).

    The URL is the host: chromadb then takes its scheme, host, port and path
    as they are and appends ``/api/v2``. ``PINNED_SETTINGS`` are set
    explicitly, every other field is chromadb's default (the connection
    limits ``CHROMA_HTTP_KEEPALIVE_SECS``, ``CHROMA_HTTP_MAX_CONNECTIONS`` ...
    are no longer read from the environment), and Chroma's anonymous product
    telemetry is off, since only the environment could turn it off before.

    Args:
        proxy_url: The proxy's URL for the connection.

    Returns:
        The settings.
    """
    url = httpx.URL(proxy_url)
    port = url.port or (443 if url.scheme == 'https' else 80)
    return _NodeSettings(
        chroma_server_host=proxy_url, chroma_server_http_port=port, anonymized_telemetry=False, **PINNED_SETTINGS
    )


def connect(credential: Credential, tenant: str, database: str) -> EgressClient:
    """
    Open the control's Chroma client on its connection at the egress proxy.

    Args:
        credential: The node's connection at the proxy (``self.server.credential()``).
        tenant: The node's tenant: one of its connection's scopes.
        database: The node's database: one of its connection's scopes.

    Returns:
        The client, shared by every store the control opens.

    Raises:
        Exception: It did not open, naming the tenant, the database and why.
    """
    for text in ignored_variables(Settings()):
        warning(text)

    def open_session(limits: httpx.Limits) -> httpx.Client:
        return http_client(
            credential, timeout=REQUEST_TIMEOUT, limits=limits, event_hooks={'response': [_raise_refusal]}
        )

    try:
        return EgressClient(open_session, tenant=tenant, database=database, settings=settings_for(credential.url))
    except Exception as e:
        floor = f'{_MIN_CHROMA_VERSION[0]}.{_MIN_CHROMA_VERSION[1]}'
        # Not chained: an httpx error's text can quote the request, the proxy's address in it
        raise Exception(
            f"Failed to connect to Chroma (tenant {tenant}, database {database}) on the node's Chroma connection "
            f"(Settings > Agent Connections). This may be due to the connection's URL or token, a tenant or "
            f'database the connection does not list, or an incompatible/too-old Chroma server (RocketRide '
            f'requires Chroma server >= {floor}). Reason: {_failure(e)}'
        ) from None
