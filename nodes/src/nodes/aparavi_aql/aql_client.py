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
HTTP client for the Aparavi REST API.

Executes AQL queries via:
  POST /server/api/v3/database/query
    Body: {"select": "<aql>", "options": {"objectOffset": 0, "objectLimit": n}}
    Auth: HTTP Basic Auth (username + password)

Validates AQL via:
  GET /server/api/v3/database/query?select=<aql>&options={"validate":true}
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

import requests
from requests.adapters import HTTPAdapter

from ai.common.utils import no_cookie_session
from ai.common.utils.outbound import ssl_context


class _SystemTrustAdapter(HTTPAdapter):
    """An HTTPS adapter that checks the server against the system's trust store.

    The Aparavi server is the customer's own, often behind a CA its machines
    trust; requests would check it against its bundled roots alone. Every pool
    gets the system's store (with the operator's outbound CA beside it when the
    install names one, ai.common.utils.outbound) and no CA file is loaded into
    it, so those roots decide. Checking stays on.
    """

    def init_poolmanager(self, connections: int, maxsize: int, block: bool = False, **pool_kwargs: Any) -> None:
        """Build the pool manager on a context of the system's trust store."""
        pool_kwargs['ssl_context'] = ssl_context(system_store=True)
        super().init_poolmanager(connections, maxsize, block, **pool_kwargs)

    def cert_verify(self, conn: Any, url: str, verify: Any, cert: Any) -> None:
        """Keep requests' checks, but load no CA bundle into the system context."""
        super().cert_verify(conn, url, verify, cert)
        if url.lower().startswith('https'):
            conn.ca_certs = None
            conn.ca_cert_dir = None


class AqlClient:
    """HTTP client for the Aparavi REST API.

    Executes and validates AQL queries via the Aparavi database endpoint.
    Handles Basic Auth, timestamp normalization, and error wrapping.
    """

    BASE_PATH = '/server/api/v3/database/query'
    DEFAULT_LIMIT = 250
    TIMEOUT = 30

    def __init__(self, *, url: str, user: str, password: str) -> None:
        """Initialize the client with server URL and credentials.

        Opens the one HTTP session every query of this client goes through,
        with the credentials on it; it keeps no cookie. The engine's
        environment (proxies, netrc) never decides where the credentials go,
        and the server's certificate is checked against the system's trust
        store, which holds a customer's own CA where its machines trust one.
        """
        self._base = url.rstrip('/')
        self._session = no_cookie_session()
        self._session.mount('https://', _SystemTrustAdapter())
        self._session.auth = (user, password)

    def close(self) -> None:
        """Close the HTTP session."""
        self._session.close()

    def execute(self, aql: str, limit: int = DEFAULT_LIMIT) -> Dict[str, Any]:
        """Execute an AQL query and return parsed results.

        Returns:
            {"rows": [...], "count": int, "columns": [...]}

        Raises:
            RuntimeError on HTTP error or non-JSON response. The text reaches the LLM and the tool's caller: an HTTP
            or connection failure names the node's Aparavi connection and the kind of failure, never the server's
            address, which requests quotes in its own text.
        """
        try:
            resp = self._session.post(
                self._base + self.BASE_PATH,
                json={
                    'select': aql,
                    'options': {'objectOffset': 0, 'objectLimit': limit},
                },
                timeout=self.TIMEOUT,
            )
            resp.raise_for_status()
            envelope = resp.json()
        except requests.HTTPError as exc:
            status = exc.response.status_code if exc.response is not None else 'error'
            raise RuntimeError(
                f"Aparavi API answered HTTP {status}: check the login and server of the node's Aparavi connection"
            ) from exc
        except requests.JSONDecodeError as exc:
            # Before RequestException, which it also is: the server answered, with a body that is not JSON
            raise RuntimeError(f'Aparavi API returned unexpected response: {exc}') from exc
        except requests.RequestException as exc:
            raise RuntimeError(
                f"Aparavi API could not be reached ({type(exc).__name__}): check the server of the node's Aparavi "
                'connection'
            ) from exc
        except (ValueError, KeyError) as exc:
            raise RuntimeError(f'Aparavi API returned unexpected response: {exc}') from exc

        if not isinstance(envelope, dict):
            raise RuntimeError(f'Aparavi API returned non-object response: {type(envelope).__name__}')

        if envelope.get('status') != 'OK':
            msg = envelope.get('message') or envelope.get('error') or envelope.get('status') or 'unknown error'
            raise RuntimeError(f'Aparavi API error: {msg}')

        data = envelope.get('data') or {}
        rows: List[Any] = data.get('objects') or []
        count: int = data.get('objectCount') or len(rows)
        columns: List[Any] = data.get('columns') or []

        rows = [self._normalize_row(row) for row in rows]
        return {'rows': rows, 'count': count, 'columns': columns}

    # Epoch values above this threshold are in milliseconds, not seconds.
    # 1e10 == year 2286 in seconds -- nothing Aparavi stores will legitimately
    # be that far in the future, so anything larger must be milliseconds.
    _MS_THRESHOLD = 10_000_000_000

    # frozenset — immutable constant; a mutable set could be accidentally modified at class level
    _DATE_FIELDS: frozenset = frozenset(
        {
            'createTime',
            'modifyTime',
            'accessTime',
            'docCreateTime',
            'docModifyTime',
            'instanceMessageTime',
            'objectMessageTime',
        }
    )

    def _normalize_row(self, row: Any) -> Any:
        """Normalize timestamp fields from milliseconds to seconds where needed."""
        if not isinstance(row, dict):
            return row
        for field in self._DATE_FIELDS:
            val = row.get(field)
            if isinstance(val, (int, float)) and val > self._MS_THRESHOLD:
                row[field] = val / 1000
        return row

    def validate(self, aql: str) -> bool:
        """Validate an AQL query without executing it."""
        try:
            resp = self._session.get(
                self._base + self.BASE_PATH,
                params={
                    'select': aql,
                    'options': json.dumps({'validate': True}),
                },
                timeout=self.TIMEOUT,
            )
            resp.raise_for_status()
            envelope = resp.json()
            if envelope.get('status') != 'OK':
                return False
            return bool((envelope.get('data') or {}).get('valid', False))
        except Exception:
            return False
