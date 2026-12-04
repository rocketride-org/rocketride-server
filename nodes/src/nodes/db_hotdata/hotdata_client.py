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

"""REST client for the Hotdata API, through the node's connection at the egress proxy.

Deliberately plain HTTP rather than the vendor SDK: the node needs no new
dependency pins, and the shared ``post_with_retry`` helper cannot express the
one rule that matters here — retry a POST only when the request provably
never reached the server.

Two httpx clients, both built by the IGlobal and handed in:

* **The API client** (``ai.egress.client.http_client`` on
  ``self.server.credential()``): its base URL is the Hotdata API at the
  proxy, and its hook adds the label and the engine's token to each request.
  No key and no workspace are sent from here: the proxy writes the
  connection's key (``Authorization: Bearer``) and workspace
  (``X-Workspace-Id``) into each request, and goes to the connection's origin
  (``https://api.hotdata.dev``, or its Custom endpoint).
* **The upload client** (open egress, labelled with the node's control): a
  presigned PUT goes to the storage host Hotdata names, through the proxy's
  CONNECT listener, TLS end to end and with no key, under the org's
  open-egress policy.

The node's hop is to the proxy, so a connection failure the client sees is
one to the proxy, where nothing was sent. A failure to reach Hotdata itself
comes back as the proxy's own 502 or 504, and its code says which: of
``upstream_unreachable`` and ``upstream_timeout`` nothing reached Hotdata, so
any method is replayed, as a connection failure always was; after
``upstream_broken`` or ``upstream_slow`` the request may have, so only GET and
DELETE are, as for any 5xx.

Retry policy mirrors the vendor SDK (``hotdata/_retry.py``, ``hotdata/query.py``)
at Hotdata's explicit request. Two tiers:

* **429 (admission shedding).** The server sheds load aggressively and tags the
  body ``OVERLOADED``. A shed request did no work, so it is safe to replay on
  any method. ``Retry-After`` is honored when present (capped), otherwise capped
  exponential backoff with jitter, all under an overall deadline budget.
* **Everything else stays idempotent-only.** A read timeout or 5xx on a POST may
  mean the server already did the work, so it propagates rather than being
  replayed. Only a pre-response connection failure — where the request never
  left — is retried on every method.
"""

from __future__ import annotations

import random
import re
import time
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

import httpx

from ai.egress.client import REFUSAL_REASON_HEADER, REFUSED_HEADER, proxy_refusal

#: Per-request socket timeout, seconds.
DEFAULT_TIMEOUT_S = 60.0

#: Overall budget for a single logical call including all retries, seconds.
DEFAULT_RETRY_BUDGET_S = 120.0

#: Base delay for exponential backoff between 429 retries, seconds.
BASE_BACKOFF_S = 0.5

#: Cap on any single computed backoff delay, seconds.
MAX_BACKOFF_S = 30.0

#: Cap on a server-sent ``Retry-After``. Hotdata's limits are dynamic and
#: unpublished; an unbounded value would stall a pipeline indefinitely.
MAX_RETRY_AFTER_S = 120.0

#: Methods safe to replay after a response may already have been produced.
_IDEMPOTENT_METHODS = ('GET', 'DELETE')

_HTTP_TOO_MANY_REQUESTS = 429
_HTTP_CONFLICT = 409

#: Body error code for "another operation is already running for this table".
#: Distinct from a plain CONFLICT (table already exists, upload already consumed),
#: which must NOT be retried.
_RESOURCE_LOCKED = 'RESOURCE_LOCKED'

#: States in which GET /v1/results/{id} answers 202 with {status, result_id} and
#: no data, per the endpoint's status table in https://www.hotdata.dev/openapi.yaml.
_RESULT_NOT_READY = frozenset({'pending', 'processing'})

#: The egress proxy's codes for a request of which nothing reached the upstream
#: (a refused connection, DNS, TLS, a refused tunnel, a connect or pool
#: timeout): safe to replay on any method. Its ``upstream_broken`` and
#: ``upstream_slow`` mean the request began going out, and are not here.
_NEVER_SENT_CODES = frozenset({'upstream_unreachable', 'upstream_timeout'})


def _creates_a_database(method: str, path: str) -> bool:
    """Is this the one request whose replay could orphan a billable resource?"""
    return method == 'POST' and path.rstrip('/') == '/v1/databases'


#: Identifiers that get interpolated into request paths. Agent-supplied table and
#: schema names reach these, so anything outside this set is refused rather than
#: escaped: `../../other` would otherwise resolve to a different endpoint once
#: requests normalises the path, and `orders?x=1` would inject a query string.
_IDENTIFIER_RE = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_$-]{0,127}$')


def _require_identifier(value: Any, what: str) -> str:
    """Return `value` if it is a safe path segment, else raise ValueError."""
    text = str(value or '').strip()
    if not _IDENTIFIER_RE.match(text):
        raise ValueError(
            f'db_hotdata: invalid {what} {text!r} - use letters, digits, underscore, '
            'dollar or hyphen only (no dots, slashes or query characters)'
        )
    return text


class HotdataError(RuntimeError):
    """Any non-retryable failure talking to the Hotdata API.

    Carries ``status_code`` when the failure came from an HTTP response, so
    callers can branch on the status instead of pattern-matching the message,
    and ``error_code`` (the API's own ``error.code``) because one status covers
    several conditions: 409 is both "this table already exists", which callers
    treat as success, and "this table is busy", which they must not.
    """

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        error_code: str = '',
        query_run_id: str = '',
        error_message: str = '',
    ) -> None:
        """Keep the HTTP status, API error code, query run id and API error message beside the message."""
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        #: Set when the server answered the error with a query run id, which it
        #: does only once it has created a run and executed the statement. That
        #: makes it the marker for "the SQL failed" as opposed to "the request
        #: was wrong" - both of which are plain 400s otherwise.
        self.query_run_id = query_run_id
        #: The API's own ``error.message`` ("Database not found"), apart from the
        #: request's path, which names "databases" on most calls: what a caller
        #: reads to tell a missing database from a missing result or run
        self.error_message = error_message


class HotdataOverloadedError(HotdataError):
    """429 retries exhausted the deadline budget."""


def _parse_retry_after(headers: Any) -> Optional[float]:
    """Seconds from a ``Retry-After`` header, capped, or None if absent/unparseable."""
    if not headers:
        return None
    raw = None
    for key in ('Retry-After', 'retry-after'):
        try:
            raw = headers.get(key)
        except AttributeError:
            return None
        if raw is not None:
            break
    if raw is None:
        return None
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        # HTTP-date form is legal but Hotdata sends deltas; ignore rather than guess.
        return None
    if seconds < 0:
        return None
    return min(seconds, MAX_RETRY_AFTER_S)


def _encode_params(params: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Normalize query params for the API.

    ``requests`` renders a Python ``True`` as the string ``"True"``, which the
    server rejects with "provided string was not `true` or `false`". Booleans
    must go over the wire lowercase.
    """
    if not params:
        return params
    encoded: Dict[str, Any] = {}
    for key, value in params.items():
        if value is None:
            continue
        encoded[key] = 'true' if value is True else 'false' if value is False else value
    return encoded


def _backoff_delay(attempt: int) -> float:
    """Capped exponential backoff with equal jitter for retry number ``attempt`` (1-based)."""
    ceiling = min(BASE_BACKOFF_S * (2 ** max(0, attempt - 1)), MAX_BACKOFF_S)
    return (ceiling / 2.0) + random.uniform(0.0, ceiling / 2.0)


class HotdataClient:
    """Thin REST client on one Hotdata connection at the egress proxy (one workspace)."""

    def __init__(
        self,
        http: Any,
        uploads: Any,
        timeout: float = DEFAULT_TIMEOUT_S,
        retry_budget_s: float = DEFAULT_RETRY_BUDGET_S,
    ) -> None:
        """Keep the two clients the IGlobal built and this client's timeouts.

        Args:
            http: The API client: an ``httpx.Client`` whose base URL is the
                Hotdata API at the proxy (``ai.egress.client.http_client``).
            uploads: The upload client: an ``httpx.Client`` through the
                proxy's open-egress listener, labelled with the node's control.
            timeout: Each request's own timeout, seconds.
            retry_budget_s: One logical call's budget, all retries included, seconds.
        """
        self.http = http
        self.uploads = uploads
        self.timeout = timeout
        self.retry_budget_s = retry_budget_s

    def with_retry_budget(self, retry_budget_s: float) -> 'HotdataClient':
        """Return a view of this client whose retries stop after ``retry_budget_s`` seconds.

        One call's own budget: the view shares the control's two clients (an
        httpx client is safe across threads), so it is a copy of four
        attributes and the shared client is never changed.

        Args:
            retry_budget_s: The call's retry budget in seconds.

        Returns:
            HotdataClient: A client on the same connection with that budget.
        """
        return HotdataClient(
            http=self.http,
            uploads=self.uploads,
            timeout=self.timeout,
            retry_budget_s=retry_budget_s,
        )

    # ------------------------------------------------------------------
    # Transport
    # ------------------------------------------------------------------

    def _headers(self) -> Dict[str, str]:
        """The headers of every API call: no key and no workspace, which the proxy writes in."""
        return {'Accept': 'application/json'}

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Optional[Dict[str, Any]] = None,
        params: Optional[Dict[str, Any]] = None,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """Issue one API call, applying the retry policy described in the module docstring.

        ``path`` is relative to the connection's URL at the proxy. An error
        names the method and the path, never the proxy's address, and a
        refusal by the proxy is said in the proxy's own words.
        """
        method = method.upper()
        idempotent = method in _IDEMPOTENT_METHODS
        deadline = time.monotonic() + self.retry_budget_s
        attempt = 0
        headers = self._headers()
        if extra_headers:
            headers.update(extra_headers)
        params = _encode_params(params)

        while True:
            attempt += 1
            try:
                response = self.http.request(
                    method,
                    path,
                    headers=headers,
                    json=json_body,
                    params=params,
                    timeout=self.timeout,
                )
            except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
                # Pre-response: the request never reached the proxy, so any method may be replayed.
                if not self._sleep_before_retry(None, attempt, deadline):
                    raise HotdataError(
                        f'hotdata: {method} {path}: the egress proxy could not be reached ({type(exc).__name__})'
                    ) from exc
                continue
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                # Sent, at least in part: a server may have the request, and replaying a POST could double-execute.
                timed_out = isinstance(exc, httpx.TimeoutException)
                failed = (
                    f'hotdata: {method} {path} timed out awaiting response ({type(exc).__name__})'
                    if timed_out
                    else f'hotdata: {method} {path} failed ({type(exc).__name__})'
                )
                if not idempotent or not self._sleep_before_retry(None, attempt, deadline):
                    raise HotdataError(failed) from exc
                continue
            except httpx.HTTPError as exc:
                raise HotdataError(f'hotdata: {method} {path} failed ({type(exc).__name__})') from exc

            status = getattr(response, 'status_code', 0)

            if status == _HTTP_TOO_MANY_REQUESTS:
                retry_after = _parse_retry_after(getattr(response, 'headers', None))
                if not self._sleep_before_retry(retry_after, attempt, deadline):
                    raise HotdataOverloadedError(
                        f'hotdata: {method} {path} still shedding load after {self.retry_budget_s:g}s (HTTP 429)'
                    )
                continue

            if status >= 500:
                # The proxy's own answer that nothing reached Hotdata (its 502
                # upstream_unreachable, 504 upstream_timeout) is the old pre-response
                # connection failure: replayed on any method, under the same budget
                # and backoff. Its upstream_broken / upstream_slow, and Hotdata's
                # own 5xx, may have reached the server: GET and DELETE only
                never_sent = _proxy_code(response) in _NEVER_SENT_CODES
                if (idempotent or never_sent) and self._sleep_before_retry(None, attempt, deadline):
                    continue
                raise HotdataError(
                    f'hotdata: {method} {path} failed with HTTP {status}: {_failure_text(response)}',
                    status_code=status,
                    error_code=_error_code(response),
                )

            error_code = _error_code(response) if status >= 400 else ''

            # Writes to one table are serialized server-side. A second writer is
            # refused outright with RESOURCE_LOCKED and "retry shortly" - the
            # operation is rejected before it runs, so replaying it cannot
            # double-execute and this is safe on POST. Without it, every parallel
            # agent publishing into one shared table loses a coin flip: measured
            # 7 of 8 concurrent appends rejected against the live API.
            #
            # Excluding database creation, which is the one request whose replay
            # is not provably harmless: it mints a new billable resource and
            # returns the only copy of its id. A replay after the server had in
            # fact created one would orphan that database until its TTL fired,
            # and nothing on our side would know it existed.
            if status == _HTTP_CONFLICT and error_code == _RESOURCE_LOCKED and not _creates_a_database(method, path):
                retry_after = _parse_retry_after(getattr(response, 'headers', None))
                if self._sleep_before_retry(retry_after, attempt, deadline):
                    continue
                raise HotdataError(
                    f'hotdata: {method} {path} still locked by another writer after '
                    f'{self.retry_budget_s:g}s (HTTP 409 RESOURCE_LOCKED)',
                    status_code=status,
                    error_code=_RESOURCE_LOCKED,
                )

            if status >= 400:
                raise HotdataError(
                    f'hotdata: {method} {path} failed with HTTP {status}: {_failure_text(response)}',
                    status_code=status,
                    error_code=error_code,
                    query_run_id=_query_run_id(response),
                    error_message=_error_message(response),
                )

            # A redirect is not followed (the API client follows none, and one to
            # another origin would go there with no key): no known call redirects,
            # so one is an error, never an empty answer
            if 300 <= status < 400:
                raise HotdataError(
                    f'hotdata: {method} {path} answered with a redirect (HTTP {status}), which the node does not follow',
                    status_code=status,
                )

            return _parse_json(response)

    def _sleep_before_retry(self, retry_after: Optional[float], attempt: int, deadline: float) -> bool:
        """Sleep before the next attempt. Returns False when the budget is spent."""
        delay = retry_after if retry_after is not None else _backoff_delay(attempt)
        # A server-sent `Retry-After: 0` is a valid header value and would
        # otherwise spin this loop with no pause, flooding a server that is
        # already shedding load, until the whole budget is spent.
        delay = max(delay, BASE_BACKOFF_S)
        if time.monotonic() + delay > deadline:
            return False
        time.sleep(delay)
        return True

    # ------------------------------------------------------------------
    # Databases
    # ------------------------------------------------------------------

    def create_database(
        self,
        name: str,
        expires_at: str,
        schemas: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """Create a managed database.

        ``expires_at`` is required by this client even though the API treats it as
        optional: a database created without a TTL outlives the pipeline run and
        bills until someone notices.
        """
        if not expires_at:
            raise ValueError('hotdata: expires_at is required — refusing to create a database with no TTL')
        body: Dict[str, Any] = {'name': name, 'expires_at': expires_at}
        if schemas:
            body['schemas'] = schemas
        return self._request('POST', '/v1/databases', json_body=body)

    def delete_database(self, database_id: str) -> None:
        self._request('DELETE', f'/v1/databases/{database_id}')

    # ------------------------------------------------------------------
    # Query
    # ------------------------------------------------------------------

    def query(
        self,
        sql: str,
        database_id: str,
        async_after_ms: int = 5000,
        default_catalog: str = '',
        default_schema: str = '',
    ) -> Dict[str, Any]:
        """Run one SQL statement. May return rows inline or a ``query_run_id`` to poll."""
        body: Dict[str, Any] = {
            'sql': sql,
            'database_id': database_id,
            'async': True,
            'async_after_ms': async_after_ms,
        }
        if default_catalog:
            body['default_catalog'] = default_catalog
        if default_schema:
            body['default_schema'] = default_schema
        return self._request('POST', '/v1/query', json_body=body)

    def get_query_run(self, query_run_id: str, database_id: str = '') -> Dict[str, Any]:
        """Read one query run.

        Scoped to a database: without ``X-Database-Id`` the server answers 400
        ``"this endpoint is scoped to a database"``, so every poll of a deferred
        query failed. The id is threaded through from the caller rather than read
        off the global, because the run belongs to the database it was issued
        against, not to whichever database the node happens to hold now.
        """
        return self._request(
            'GET',
            f'/v1/query-runs/{query_run_id}',
            extra_headers={'X-Database-Id': database_id} if database_id else None,
        )

    def get_result(
        self, result_id: str, offset: int = 0, limit: Optional[int] = None, *, database_id: str = ''
    ) -> Dict[str, Any]:
        """Read a window of a stored result. Database-scoped, as ``get_query_run`` is.

        ``database_id`` is keyword-only and sits after the original parameters, so
        a positional ``get_result(result_id, offset, limit)`` call written against
        the old signature still means what it meant.
        """
        params: Dict[str, Any] = {'offset': offset}
        if limit is not None:
            params['limit'] = limit
        body = self._request(
            'GET',
            f'/v1/results/{result_id}',
            params=params,
            extra_headers={'X-Database-Id': database_id} if database_id else None,
        )
        # A result still being saved answers 202 with {status, result_id} and no
        # rows. _request only raises from 400 up, so without this the caller reads
        # "no rows" and reports that the query matched nothing. Not ready is not
        # the same as empty.
        state = str(body.get('status') or '').lower()
        if state in _RESULT_NOT_READY and body.get('rows') is None:
            raise HotdataError(
                f'hotdata: result {result_id} is not ready yet (status {state!r}); '
                'wait for its query run to succeed before reading it',
                status_code=202,
            )
        return body

    def information_schema(
        self,
        connection_id: str,
        schema: str = '',
        table: str = '',
        include_columns: bool = True,
        limit: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Introspect via the REST endpoint.

        Preferred over the ``SHOW`` forms for reliability, not because they
        fail: ``SHOW TABLES`` works (verified 2026-08-13, contrary to Hotdata's
        written brief), but ``DESCRIBE`` / ``SHOW COLUMNS`` return nothing for a
        table that has never been loaded. REST returns structured columns in a
        single call regardless.

        Scoped by **connection_id**, not database_id - a database's connection is
        its ``default_connection_id``. Passing database_id here is silently
        ignored by the server and yields an empty table list.
        """
        params: Dict[str, Any] = {'connection_id': connection_id, 'include_columns': include_columns}
        if schema:
            params['schema'] = schema
        if table:
            params['table'] = table
        if limit is not None:
            params['limit'] = limit
        return self._request('GET', '/v1/information_schema', params=params)

    # ------------------------------------------------------------------
    # Uploads
    # ------------------------------------------------------------------

    def create_upload(
        self,
        filename: str,
        content_type: str = 'application/json',
        declared_size_bytes: int = 0,
        part_size: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Reserve an upload slot.

        The response's ``mode`` decides the path: ``single`` gives one presigned
        ``url``, otherwise ``part_urls`` plus ``part_size`` for a multipart PUT.
        """
        body: Dict[str, Any] = {
            'filename': filename,
            'content_type': content_type,
            'declared_size_bytes': declared_size_bytes,
        }
        if part_size is not None:
            body['part_size'] = part_size
        return self._request('POST', '/v1/uploads', json_body=body)

    def _put_presigned(self, url: str, headers: Optional[Dict[str, str]], data: bytes) -> None:
        """PUT bytes straight to object storage, through the proxy's open-egress listener.

        Presigned PUTs carry their own auth in the URL, so no key is attached:
        the upload client is not the API client, and the tunnel carries TLS
        end to end to the storage host Hotdata named. The org's open-egress
        policy decides whether the tunnel opens (``off`` refuses every one,
        ``allowlist`` needs the storage host listed). Re-PUTting the same
        object key is idempotent, so unlike an API POST this is safe to retry.
        Errors name the storage host only: the URL's query is its signature.
        """
        host = _host_of(url)
        deadline = time.monotonic() + self.retry_budget_s
        attempt = 0
        while True:
            attempt += 1
            try:
                response = self.uploads.request(
                    'PUT',
                    url,
                    headers=dict(headers or {}),
                    content=data,
                    timeout=self.timeout,
                )
            except httpx.ProxyError as exc:
                # The proxy would not open the tunnel: the org's policy, which a replay does not change
                raise HotdataError(
                    f'hotdata: upload PUT to {host} refused by the egress proxy ({exc}): '
                    "the organization's open-egress policy must allow that storage host for load_data to send rows"
                ) from exc
            except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
                if not self._sleep_before_retry(None, attempt, deadline):
                    raise HotdataError(f'hotdata: upload PUT to {host} failed ({type(exc).__name__})') from exc
                continue
            except httpx.HTTPError as exc:
                raise HotdataError(f'hotdata: upload PUT to {host} failed ({type(exc).__name__})') from exc

            status = getattr(response, 'status_code', 0)
            if status == _HTTP_TOO_MANY_REQUESTS or status >= 500:
                retry_after = _parse_retry_after(getattr(response, 'headers', None))
                if self._sleep_before_retry(retry_after, attempt, deadline):
                    continue
            if status >= 400:
                raise HotdataError(
                    f'hotdata: upload PUT to {host} failed with HTTP {status}: {_failure_text(response)}'
                )
            # Not followed: a redirect is no stored object, and the upload would finalize with nothing in it
            if 300 <= status < 400:
                raise HotdataError(f'hotdata: upload PUT to {host} answered with a redirect (HTTP {status})')
            return

    def get_part_urls(self, upload_id: str, finalize_token: str, part_numbers: List[int]) -> Dict[str, Any]:
        return self._request(
            'POST',
            f'/v1/uploads/{upload_id}/parts',
            json_body={'part_numbers': part_numbers},
            extra_headers={'X-Upload-Finalize-Token': finalize_token},
        )

    def finalize_upload(self, upload_id: str, finalize_token: str) -> Dict[str, Any]:
        return self._request(
            'POST',
            f'/v1/uploads/{upload_id}/finalize',
            json_body={},
            extra_headers={'X-Upload-Finalize-Token': finalize_token},
        )

    def upload_bytes(self, payload: bytes, filename: str, content_type: str = 'application/json') -> str:
        """Run the whole upload dance and return the finalized ``upload_id``."""
        slot = self.create_upload(
            filename=filename,
            content_type=content_type,
            declared_size_bytes=len(payload),
        )
        upload_id = slot.get('upload_id')
        token = slot.get('finalize_token')
        if not upload_id or not token:
            raise HotdataError('hotdata: upload slot response missing upload_id or finalize_token')

        mode = str(slot.get('mode') or 'single').lower()
        headers = slot.get('headers') or {}

        if mode == 'single' or slot.get('url'):
            self._put_presigned(slot.get('url'), headers, payload)
        else:
            part_size = int(slot.get('part_size') or 0) or len(payload) or 1
            chunks = [payload[i : i + part_size] for i in range(0, len(payload), part_size)] or [b'']
            urls = slot.get('part_urls') or []
            if len(urls) < len(chunks):
                fetched = self.get_part_urls(upload_id, token, list(range(1, len(chunks) + 1)))
                urls = [p.get('url') if isinstance(p, dict) else p for p in (fetched.get('parts') or [])]
            if len(urls) < len(chunks):
                raise HotdataError('hotdata: server returned fewer part URLs than parts to upload')
            for url, chunk in zip(urls, chunks):
                self._put_presigned(url, headers, chunk)

        self.finalize_upload(upload_id, token)
        return upload_id

    # ------------------------------------------------------------------
    # Schemas, tables, loads
    # ------------------------------------------------------------------

    def create_schema(
        self,
        database_id: str,
        name: str,
        tables: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {'name': name}
        if tables:
            body['tables'] = tables
        return self._request('POST', f'/v1/databases/{database_id}/schemas', json_body=body)

    def create_table(
        self,
        database_id: str,
        schema: str,
        name: str,
        key: Optional[List[str]] = None,
        partition_by: Optional[List[str]] = None,
        sorted_by: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Declare a table over REST.

        ``CREATE TABLE`` is rejected by the SQL surface, so this is the only way
        a table comes into existence.
        """
        body: Dict[str, Any] = {'name': name}
        if key:
            body['key'] = key
        if partition_by:
            body['partition_by'] = partition_by
        if sorted_by:
            body['sorted_by'] = sorted_by
        database_id = _require_identifier(database_id, 'database id')
        schema = _require_identifier(schema, 'schema name')
        return self._request('POST', f'/v1/databases/{database_id}/schemas/{schema}/tables', json_body=body)

    def load_table(
        self,
        database_id: str,
        schema: str,
        table: str,
        mode: str = 'append',
        upload_id: str = '',
        result_id: str = '',
        data_format: str = '',
        key: Optional[List[str]] = None,
        async_after_ms: int = 5000,
    ) -> Dict[str, Any]:
        """Load an upload or a previous query result into a table.

        Exactly one of ``upload_id`` / ``result_id``. Loading straight from a
        prior ``result_id`` skips the upload round trips entirely.
        """
        if bool(upload_id) == bool(result_id):
            raise ValueError('hotdata: load_table needs exactly one of upload_id or result_id')
        body: Dict[str, Any] = {'mode': mode, 'async': True, 'async_after_ms': async_after_ms}
        if upload_id:
            body['upload_id'] = upload_id
        if result_id:
            body['result_id'] = result_id
        if data_format:
            body['format'] = data_format
        if key:
            body['key'] = key
        return self._request(
            'POST',
            f'/v1/databases/{_require_identifier(database_id, "database id")}'
            f'/schemas/{_require_identifier(schema, "schema name")}'
            f'/tables/{_require_identifier(table, "table name")}/loads',
            json_body=body,
        )

    # ------------------------------------------------------------------
    # Indexes and jobs
    # ------------------------------------------------------------------

    def create_index(
        self,
        connection_id: str,
        schema: str,
        table: str,
        index_name: str,
        columns: List[str],
        index_type: str = 'bm25',
        embedding_provider_id: str = '',
        metric: str = '',
        dimensions: Optional[int] = None,
        output_column: str = '',
        async_after_ms: int = 5000,
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {
            'index_name': index_name,
            'columns': columns,
            'index_type': index_type,
            'async': True,
            'async_after_ms': async_after_ms,
        }
        if embedding_provider_id:
            body['embedding_provider_id'] = embedding_provider_id
        if metric:
            body['metric'] = metric
        if dimensions is not None:
            body['dimensions'] = dimensions
        if output_column:
            body['output_column'] = output_column
        return self._request(
            'POST',
            f'/v1/connections/{_require_identifier(connection_id, "connection id")}'
            f'/tables/{_require_identifier(schema, "schema name")}'
            f'/{_require_identifier(table, "table name")}/indexes',
            json_body=body,
        )

    def get_job(self, job_id: str) -> Dict[str, Any]:
        return self._request('GET', f'/v1/jobs/{job_id}')


def _parse_json(response: Any) -> Dict[str, Any]:
    """Parse a JSON body, tolerating an empty 204-style response."""
    try:
        body = response.json()
    except Exception:
        return {}
    if body is None:
        return {}
    if not isinstance(body, dict):
        return {'data': body}
    return body


def _error_code(response: Any) -> str:
    """The ``error.code`` string from an API error body, or '' if there isn't one.

    Branching on the code rather than the message: 409 covers both "this table is
    busy, retry" and "this upload was already consumed", and only the first may be
    replayed.
    """
    try:
        body = response.json()
    except Exception:
        return ''
    if not isinstance(body, dict):
        return ''
    error = body.get('error')
    if isinstance(error, dict):
        return str(error.get('code') or '')
    return str(body.get('code') or '')


def _error_message(response: Any) -> str:
    """The API's ``error.message`` on an error body (or ``message`` beside it), or '' if there isn't one.

    Never the egress proxy's: a refusal it marks (``x-rr-proxy: refused``) is
    not Hotdata's answer, whatever its body says.
    """
    if proxy_refusal(response):
        return ''
    try:
        body = response.json()
    except Exception:
        return ''
    if not isinstance(body, dict):
        return ''
    error = body.get('error')
    if isinstance(error, dict):
        return str(error.get('message') or '')
    return str(body.get('message') or '')


def _query_run_id(response: Any) -> str:
    """The ``query_run_id`` on an error body, or '' if there isn't one.

    Only the query endpoint sets it, and only after it has run the statement, so
    its presence separates "your SQL is wrong" - which a regenerated statement
    could fix - from "your request is wrong" (a bad ttl, a missing header, an
    out-of-range limit), which is identical on every attempt.
    """
    try:
        body = response.json()
    except Exception:
        return ''
    if not isinstance(body, dict):
        return ''
    # Both levels, the way _error_code reads the code: the documented error body
    # is {"error": {code, message}}, so the run id is looked for inside `error`
    # as well as beside it, where the live API puts it today.
    error = body.get('error')
    if isinstance(error, dict) and error.get('query_run_id'):
        return str(error['query_run_id'])
    return str(body.get('query_run_id') or '')


def _body_snippet(response: Any, limit: int = 500) -> str:
    """A short, safe excerpt of an error body for log and exception text."""
    try:
        text = response.text
    except Exception:
        return '<unreadable body>'
    if not isinstance(text, str):
        return '<unreadable body>'
    text = text.strip()
    return text[:limit] if text else '<empty body>'


def _proxy_code(response: Any) -> str:
    """The egress proxy's own error code on a refusal it marks (``x-rr-proxy: refused``); '' on any other answer.

    Read from the JSON body's ``error`` (the proxy's ``{"error": code,
    "message": sentence}``), else from ``x-rr-proxy-error: <code>: <sentence>``.
    Hotdata's own answer never carries the mark, so its 5xx never yields a code.
    """
    headers = getattr(response, 'headers', None)
    if headers is None or headers.get(REFUSED_HEADER) != 'refused':
        return ''
    try:
        body = response.json()
    except Exception:
        body = None
    if isinstance(body, dict) and isinstance(body.get('error'), str) and body['error'].strip():
        return body['error'].strip()
    reason = headers.get(REFUSAL_REASON_HEADER)
    if isinstance(reason, str):
        return reason.partition(':')[0].strip()
    return ''


def _failure_text(response: Any) -> str:
    """What a failed answer says: the egress proxy's own reason when it refused, else an excerpt of the body.

    A refusal by the proxy (its ``x-rr-proxy: refused``: a call the
    connection does not allow, no connection, Hotdata not reached) is said in
    the proxy's words, never quoted as if Hotdata had answered it.
    """
    refused = proxy_refusal(response)
    if refused:
        return f'the egress proxy refused it: {refused}'
    return _body_snippet(response)


def _host_of(url: Any) -> str:
    """The host of a presigned URL, for an error: never its path or query, which carry the signature."""
    try:
        return urlsplit(str(url or '')).hostname or '<no host>'
    except ValueError:
        return '<unparsable URL>'
