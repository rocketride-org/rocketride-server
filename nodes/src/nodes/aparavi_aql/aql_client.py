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

Two ways in. On the node's own fields (a URL is set), the client sends to that
URL with the user and password as HTTP Basic, as it always has. On the node's
connection (no URL, no password), it holds neither: each request goes to the
connection's URL at the egress proxy on the egress session
(``ai.egress.sdk.sdk_requests_session``), and the proxy writes the connection's
user and password into it as HTTP Basic.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

import requests

from ai.egress.client import SENT_ERROR_CODES
from ai.egress.sdk import OffProxyRequest, ProxyRefused


class ProxyRefusal(Exception):
    """The egress proxy refused a request on the node's connection, or it would have left the proxy.

    Never sent to Aparavi, so asking again (another query) is refused the same way: the
    tool reports it at once and does not retry. Not a ``RuntimeError``, which the tool
    retries. The message is fixed text and the proxy's own sentence, which names the
    connection's type and what was refused, never a key, a label or a value.
    """


_REFUSED = 'Aparavi request refused by the egress proxy'
_OFF_PROXY = (
    'Aparavi request not sent: it was redirected away from the egress proxy, and this node reaches '
    'Aparavi only through its connection.'
)


class AqlClient:
    """HTTP client for the Aparavi REST API.

    Executes and validates AQL queries via the Aparavi database endpoint.
    Handles Basic Auth (or, on the node's connection, the egress session),
    timestamp normalization, and error wrapping.
    """

    BASE_PATH = '/server/api/v3/database/query'
    DEFAULT_LIMIT = 250
    TIMEOUT = 30

    def __init__(
        self,
        *,
        url: str,
        user: str = '',
        password: str = '',
        session: Optional[requests.Session] = None,
    ) -> None:
        """Initialize the client with server URL and credentials, or on the node's connection.

        Args:
            url: The Aparavi server's URL; on the connection, the connection's URL at
                the egress proxy (``credential.url``). The query path is appended to it.
            user: The Basic user, on the node's own fields.
            password: The Basic password, on the node's own fields.
            session: On the connection, the egress session
                (``sdk_requests_session(credential)``): it sends to the proxy only, adds
                the connection's label and the engine's token, and raises the proxy's
                refusal in its own words. The client then holds no user or password.
        """
        self._base = url.rstrip('/')
        self._session = session
        self._auth = None if session is not None else (user, password)

    def _send(self, method: str, **kwargs: Any) -> requests.Response:
        """One request to the query endpoint: directly with Basic auth, or on the connection's session."""
        if self._session is None:
            # The node's own fields: requests.post / requests.get, exactly as before the connection
            send = requests.post if method == 'POST' else requests.get
            return send(self._base + self.BASE_PATH, auth=self._auth, **kwargs)
        return self._session.request(method, self._base + self.BASE_PATH, **kwargs)

    def _said(self, exc: requests.RequestException) -> str:
        """What an HTTP or connection error says: requests' text on the node's own fields, as before.

        On the connection requests' text would name the proxy's address, so it says
        Aparavi's status and reason for an HTTP error, and the kind of failure for any other.
        """
        if self._session is None:
            return str(exc)
        answer = getattr(exc, 'response', None)
        if isinstance(exc, requests.HTTPError) and answer is not None:
            return f'HTTP {answer.status_code} {answer.reason or ""}'.strip()
        return f'{type(exc).__name__} on the way through the egress proxy'

    def execute(self, aql: str, limit: int = DEFAULT_LIMIT) -> Dict[str, Any]:
        """Execute an AQL query and return parsed results.

        Returns:
            {"rows": [...], "count": int, "columns": [...]}

        Raises:
            ProxyRefusal: On the connection, the egress proxy refused the request (or
                it was redirected off the proxy): never sent to Aparavi.
            RuntimeError on HTTP error or non-JSON response.
        """
        refusal = None
        try:
            resp = self._send(
                'POST',
                json={
                    'select': aql,
                    'options': {'objectOffset': 0, 'objectLimit': limit},
                },
                timeout=self.TIMEOUT,
            )
            resp.raise_for_status()
            envelope = resp.json()
        except ProxyRefused as exc:
            # The proxy's code for a request it had sent on and Aparavi broke off is no
            # refusal: a connection error, retried as one
            if getattr(exc, 'code', None) in SENT_ERROR_CODES:
                raise RuntimeError(f'Aparavi API connection error: {exc}') from None
            refusal = f'{_REFUSED}: {exc}'
        except OffProxyRequest:
            # Where the redirect pointed is not repeated
            refusal = _OFF_PROXY
        except requests.HTTPError as exc:
            raise RuntimeError(f'Aparavi API HTTP error: {self._said(exc)}') from exc
        except requests.RequestException as exc:
            raise RuntimeError(f'Aparavi API connection error: {self._said(exc)}') from exc
        except (ValueError, KeyError) as exc:
            raise RuntimeError(f'Aparavi API returned unexpected response: {exc}') from exc
        if refusal is not None:
            # Raised outside the handler, so nothing is chained
            raise ProxyRefusal(refusal)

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
        """Validate an AQL query without executing it; False for any failure (a proxy refusal included)."""
        try:
            resp = self._send(
                'GET',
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
