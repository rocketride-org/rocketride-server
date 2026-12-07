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
HTTP client for the HydraDB v2 REST API (https://api.hydradb.com).

A thin wrapper the node's IInstance calls. Uses the shared ``post_with_retry``
and ``get_with_retry`` helpers so retry/backoff behavior matches the rest of
the catalog. No vendor SDK: we target the v2 REST endpoints directly to avoid
the SDK's v1/v2 (tenant vs database) API drift. v2 scopes data by ``database``
+ ``collection`` (the older ``tenant_id`` / ``sub_tenant_id`` names remain
accepted as deprecated aliases).

Every request goes through the httpx client the node built on its connection
at the egress proxy (``ai.egress.client.http_client``): its base URL is the
connection's at the proxy, and the proxy writes the connection's key into
each request, so this client never holds one. Paths are sent relative to
that base URL.

This module is engine-free (only stdlib, httpx and the shared HTTP and
egress helpers) so it is unit-testable without the runtime.
"""

from __future__ import annotations

import json as _json
from typing import Any, Dict, List, Optional

import httpx

from ai.common.utils import get_with_retry, post_with_retry
from ai.egress.client import proxy_refusal

#: HydraDB's public endpoint: the ``hydradb`` connection's origin unless it names a Custom endpoint.
DEFAULT_BASE_URL = 'https://api.hydradb.com'


class HydraDBError(RuntimeError):
    """Raised when the HydraDB API call fails (transport error or non-2xx response)."""


def _failure(path: str, error: Exception) -> HydraDBError:
    """
    The error a failed request raises: the path and why, never a header, a body or the proxy's address.

    Args:
        path: The request's path (no query).
        error: What the shared helper raised once its attempts were spent.

    Returns:
        The error: the egress proxy's own reason when it refused the request,
        the status HydraDB answered with, or the transport failure's text.
    """
    response = getattr(error, 'response', None)
    reason = proxy_refusal(response) if response is not None else None
    if reason:
        return HydraDBError(f'HydraDB request to {path} failed: the egress proxy refused it: {reason}')
    if isinstance(error, httpx.HTTPStatusError):
        # httpx's own text names the URL, which is the proxy's address with the query's values
        return HydraDBError(f'HydraDB request to {path} failed: HydraDB answered HTTP {error.response.status_code}')
    return HydraDBError(f'HydraDB request to {path} failed: {error}')


class HydraDBClient:
    """Minimal HydraDB v2 REST client for the store/recall operations."""

    def __init__(
        self,
        database: str,
        http: httpx.Client,
        *,
        collection: str = 'default',
        timeout: float = 30.0,
    ) -> None:
        """
        Args:
            database: The database every request names.
            http: The httpx client on the node's connection at the egress proxy.
            collection: The collection a call that names none uses.
            timeout: Each attempt's timeout, in seconds.
        """
        self.database = database
        self.http = http
        self.collection = collection or 'default'
        self.timeout = timeout

    def _headers(self) -> Dict[str, str]:
        # No authorization: the egress proxy writes the connection's key into each request
        return {'Content-Type': 'application/json'}

    def _post(self, path: str, body: Dict[str, Any]) -> Dict[str, Any]:
        try:
            resp = post_with_retry(path, headers=self._headers(), json=body, timeout=self.timeout, client=self.http)
        except Exception as e:  # transport error or exhausted retries (HTTPStatusError on final 4xx/5xx)
            raise _failure(path, e) from e
        try:
            return resp.json()
        except ValueError:
            return {}

    def _post_multipart(self, path: str, form: Dict[str, str]) -> Dict[str, Any]:
        # (None, value) tuples make httpx send each field as a multipart form part
        # with no filename, as requests did (the ingest endpoint is
        # multipart/form-data, not JSON); httpx sets the Content-Type and boundary
        files = {k: (None, v) for k, v in form.items()}
        try:
            resp = post_with_retry(path, files=files, timeout=self.timeout, client=self.http)
        except Exception as e:  # transport error or exhausted retries (HTTPStatusError on final 4xx/5xx)
            raise _failure(path, e) from e
        try:
            return resp.json()
        except ValueError:
            return {}

    def store_memory(
        self,
        text: str,
        *,
        metadata: Optional[Dict[str, Any]] = None,
        collection: Optional[str] = None,
        infer: bool = True,
        upsert: bool = True,
    ) -> Dict[str, Any]:
        """Ingest ``text`` as a memory (POST /context/ingest, type=memory).

        HydraDB's ingest endpoint is multipart/form-data (the same endpoint also
        accepts file uploads for knowledge ingestion), so the fields are sent as
        form parts and ``memories`` is a JSON-encoded string. ``infer=True``
        triggers HydraDB's knowledge-graph extraction; ``upsert=True`` replaces an
        existing memory with the same content. Returns the queued-ingestion
        envelope (HTTP 202) with ``data.results[*].id``.
        """
        memory: Dict[str, Any] = {'text': text}
        if metadata:
            memory['metadata'] = metadata
        form: Dict[str, str] = {
            'type': 'memory',
            'database': self.database,
            'collection': collection or self.collection,
            'memories': _json.dumps([memory]),
            'infer': 'true' if infer else 'false',
            'upsert': 'true' if upsert else 'false',
        }
        return self._post_multipart('/context/ingest', form)

    def query(
        self,
        query: str,
        *,
        type: str = 'all',
        max_results: int = 10,
        collection: Optional[str] = None,
        query_by: str = 'hybrid',
        mode: str = 'fast',
        graph_context: bool = True,
    ) -> Dict[str, Any]:
        """Unified retrieval (POST /query). ``type`` is one of knowledge | memory | all."""
        body: Dict[str, Any] = {
            'database': self.database,
            'query': query,
            'type': type,
            'query_by': query_by,
            'mode': mode,
            'max_results': max_results,
            'graph_context': graph_context,
        }
        col = collection or self.collection
        if col:
            body['collection'] = col
        return self._post('/query', body)

    def _get(self, path: str, params: Dict[str, Any]) -> Dict[str, Any]:
        try:
            resp = get_with_retry(path, headers=self._headers(), params=params, timeout=self.timeout, client=self.http)
        except Exception as e:  # transport error or exhausted retries (non-2xx)
            raise _failure(path, e) from e
        try:
            return resp.json()
        except ValueError:
            return {}

    def relations(self, *, source_id: Optional[str] = None, collection: Optional[str] = None) -> Dict[str, Any]:
        """Inspect entity/relationship triplets (GET /context/relations).

        Pass ``source_id`` to scope to a single ingested item; omit it to return all
        relations in the collection.
        """
        params: Dict[str, Any] = {'database': self.database}
        if source_id:
            params['id'] = source_id
        col = collection or self.collection
        if col:
            params['collection'] = col
        return self._get('/context/relations', params)

    def collections(self) -> Dict[str, Any]:
        """List collection ids in the database (GET /databases/collections)."""
        return self._get('/databases/collections', {'database': self.database})

    def status(self) -> Dict[str, Any]:
        """Database infrastructure readiness (GET /databases/status)."""
        return self._get('/databases/status', {'database': self.database})

    @staticmethod
    def unwrap(response: Any) -> Dict[str, Any]:
        """Unwrap HydraDB's ``{"data": {...}}`` envelope; returns {} for non-dicts."""
        if not isinstance(response, dict):
            return {}
        data = response.get('data')
        return data if isinstance(data, dict) else response

    @staticmethod
    def extract_results(response: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Best-effort extraction of the ranked result list from a /query response."""
        if not isinstance(response, dict):
            return []
        for key in ('chunks', 'results', 'data'):
            value = response.get(key)
            if isinstance(value, list):
                return value
        return []
