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
Mock ChromaDB client (``chromadb.api.client.Client``).

The surface store_chroma's client (``nodes/store_chroma/client.py``) builds
on and its store calls, nothing more:

- The constructor, in chromadb's order: the client's own server asked for
  the caller's identity (``get_user_identity``), then an admin client made
  and the tenant and database checked through its server
  (``_validate_tenant_database``). Each server holds a real ``httpx.Client``
  in its ``_session`` and its connection limits as ``http_limits``, as
  chromadb's own does. No request is ever sent: every answer is the mock's.
- The collection calls the store makes (``list_collections``,
  ``get_collection``, ``get_or_create_collection``, ``get_version``,
  ``get_max_batch_size``), backed by the same in-memory collections as the
  mock ``HttpClient``, so ``HttpClient.reset()`` clears them between tests.
- ``close``, idempotent.
"""

from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import httpx

from .. import HttpClient, MockCollection, Settings
from . import fastapi
from ..config import DEFAULT_DATABASE, DEFAULT_TENANT

#: The server version every mock client reports: above store_chroma's floor (0.6).
MOCK_SERVER_VERSION = '1.0.0'


class _MockServer:
    """One of the client's servers: an httpx client where chromadb's FastAPI keeps one, and canned answers."""

    def __init__(self) -> None:
        self.http_limits = httpx.Limits()
        # Built from the API module's httpx, as chromadb builds it, so the node's hold on that module reaches it
        self._session = fastapi.httpx.Client(limits=self.http_limits)

    def get_user_identity(self, tenant: str, database: str) -> Any:
        """The identity a server answers a client with no auth provider: no user, the tenant and database named."""
        return SimpleNamespace(user_id='', tenant=tenant, databases=[database], attributes=None)

    def get_tenant(self, name: str) -> Dict[str, str]:
        return {'name': name}

    def get_database(self, name: str, tenant: str) -> Dict[str, str]:
        return {'id': '00000000-0000-4000-8000-000000000000', 'name': name, 'tenant': tenant}

    def close(self) -> None:
        self._session.close()


class _MockAdminClient:
    """The admin client chromadb's Client makes for the tenant and database check: a server of its own."""

    def __init__(self) -> None:
        self._server = _MockServer()


class Client:
    """Mock ChromaDB client, on the mock's in-memory collections."""

    def __init__(
        self, tenant: str = DEFAULT_TENANT, database: str = DEFAULT_DATABASE, settings: Optional[Settings] = None
    ) -> None:
        self.tenant = tenant
        self.database = database
        self._settings = settings if settings is not None else Settings()
        self._closed = False
        self._server = _MockServer()
        self._collections = HttpClient(settings=self._settings)
        try:
            # chromadb's order: the identity on the client's own server, then the
            # admin client's server checks the tenant and the database
            self.get_user_identity()
            self._admin_client = _MockAdminClient()
            self._validate_tenant_database(tenant=self.tenant, database=self.database)
        except BaseException:
            self._close_servers()
            raise

    def get_user_identity(self) -> Any:
        return self._server.get_user_identity(self.tenant, self.database)

    def _validate_tenant_database(self, tenant: str, database: str) -> None:
        self._admin_client._server.get_tenant(name=tenant)
        self._admin_client._server.get_database(name=database, tenant=tenant)

    # The collection calls store_chroma makes

    def list_collections(self, limit: Optional[int] = None, offset: Optional[int] = None) -> List[str]:
        return self._collections.list_collections()

    def get_collection(self, name: str, **kwargs: Any) -> MockCollection:
        return self._collections.get_collection(name)

    def get_or_create_collection(self, name: str, metadata: Dict = None, **kwargs: Any) -> MockCollection:
        return self._collections.get_or_create_collection(name, metadata)

    def get_version(self) -> str:
        return MOCK_SERVER_VERSION

    def get_max_batch_size(self) -> int:
        # What a server that reports no limit answers: the store falls back to its own
        return -1

    def _close_servers(self) -> None:
        for server in (self._server, getattr(getattr(self, '_admin_client', None), '_server', None)):
            if server is not None:
                server.close()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._close_servers()


__all__ = ['Client']
