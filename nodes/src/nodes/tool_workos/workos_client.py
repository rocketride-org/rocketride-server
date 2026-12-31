# =============================================================================
# RocketRide Engine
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
WorkOS REST API client wrapper for the RocketRide pipeline.

Speaks directly to ``https://api.workos.com`` through the control's shared
``httpx.Client`` (built in ``IGlobal.beginGlobal`` from the node's ``workos``
Agent Connection), avoiding the heavy/conflicting dependency footprint of the
official ``workos`` SDK while matching the ``tool_slack`` and ``tool_notion``
pattern used on ``develop``.

Every response is trimmed to minimal fields (no ``metadata``, no
``profile_picture_url``, no ``custom_attributes``, no raw IdP payloads, and no
domain verification tokens). When the ``workos.organizations`` allowlist is
configured, every read query is scoped to those organizations.

Verified REST surface (https://workos.com/docs/reference):
  - ``GET /organizations`` (``search``, ``domains``, ``limit``, ``after``)
  - ``GET /user_management/users`` (``email``, ``organization_id``, ``limit``, ``after``)
  - ``GET /user_management/users/{id}``
  - ``GET /user_management/organization_memberships`` (``user_id``, ``organization_id``, ``statuses``, ``limit``, ``after``)
  - ``GET /directories/{id}``
  - ``GET /directory_users`` (``directory``, ``email``, ``limit``, ``after``; deprecated in favor of ``GET /directories/{id}/users``)
  - ``GET /connections`` (``organization_id``, ``domain``, ``limit``, ``after``)
"""

from __future__ import annotations

import random
import ssl
import time
from collections.abc import Callable, Mapping
from typing import Any, Dict, FrozenSet, List, Optional, Tuple
from urllib.parse import quote

import httpx

from ai.common.egress_chat import sanitize_provider_message

WORKOS_API_BASE = 'https://api.workos.com'
DEFAULT_TIMEOUT = 30
DEFAULT_MAX_RESULTS = 25
MAX_LIMIT = 100
MAX_RETRY_AFTER_SECONDS = 60.0

VALID_MEMBERSHIP_STATUSES: FrozenSet[str] = frozenset({'active', 'inactive', 'pending'})

CONNECTION_FIX = 'check the WorkOS connection chosen for this node in Agent Connections'

_REDACTED_MARKER = '<REDACTED>'


class WorkOSAPIError(ValueError):
    """Raised when a WorkOS request fails or a node guardrail refuses a call."""

    def __init__(self, status_code: int, code: str, message: str, *, plain: bool = False):
        """
        Args:
            status_code: HTTP status code, or 0 for local validation/transport failures.
            code: Structured error code from WorkOS or this wrapper.
            message: Human-readable description (already sanitized).
            plain: When True, display ``message`` as-is instead of prefixing status/code.
        """
        super().__init__(message if plain else f'WorkOS API {status_code} ({code}): {message}')
        self.status_code = status_code
        self.code = code


def detect_environment(api_key: str) -> str:
    """Infer WorkOS environment from the API key prefix without exposing the key."""
    key = (api_key or '').strip()
    if key.startswith('sk_test_'):
        return 'staging'
    if key.startswith('sk_live_'):
        return 'production'
    return 'unknown'


def parse_organizations(raw: Any) -> FrozenSet[str]:
    """Parse the comma-separated ``workos.organizations`` setting into a frozenset.

    An empty or whitespace-only string means unrestricted access (all
    organizations reachable by the API key). A non-empty value containing only
    separators (for example ``', ,'``) is rejected so a malformed allowlist
    cannot silently widen access.
    """
    if raw is None:
        return frozenset()
    if not isinstance(raw, str):
        raise ValueError('tool_workos: workos.organizations must be a comma-separated string of organization IDs')
    if not raw.strip():
        return frozenset()
    items = frozenset(part.strip() for part in raw.split(',') if part.strip())
    if not items:
        raise ValueError(
            'tool_workos: workos.organizations contains no valid organization IDs; '
            'leave it empty to allow all organizations or provide comma-separated org_... IDs'
        )
    return items


def clamp_max_results(value: Any) -> int:
    """Clamp ``workos.maxResults`` to ``1..100``, defaulting to 25 when absent."""
    if value is None:
        return DEFAULT_MAX_RESULTS
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError('tool_workos: workos.maxResults must be an integer between 1 and 100')
    return max(1, min(MAX_LIMIT, value))


def resolve_limit(requested: Any, max_results: int) -> int:
    """Resolve a tool call's ``limit`` against the configured ``maxResults`` cap."""
    cap = max(1, min(MAX_LIMIT, max_results))
    if requested is None:
        return cap
    if isinstance(requested, bool) or not isinstance(requested, int):
        raise WorkOSAPIError(0, 'invalid_limit', '"limit" must be an integer between 1 and 100', plain=True)
    return max(1, min(cap, requested))


def validate_credential_value(label: str, value: str) -> str:
    """Ensure a connection field is non-empty and not redacted, never echoing its value."""
    text = (value or '').strip()
    if not text:
        raise ValueError(f'tool_workos: the WorkOS connection is missing its {label}; {CONNECTION_FIX}')
    if _REDACTED_MARKER in text:
        raise ValueError(f'tool_workos: the WorkOS connection {label} is redacted; {CONNECTION_FIX}')
    return text


def require_writable(read_only: bool, operation: str) -> None:
    """Refuse write operations when ``workos.readOnly`` is enabled."""
    if read_only:
        raise WorkOSAPIError(
            403,
            'read_only',
            f'WorkOS: {operation} is refused because workos.readOnly is enabled (set readOnly to false to allow writes)',
            plain=True,
        )


def _encode_path_segment(value: str, field_name: str) -> str:
    """Validate and percent-encode an identifier placed in a URL path segment."""
    cleaned = (value or '').strip()
    if not cleaned:
        raise WorkOSAPIError(0, 'invalid_argument', f'WorkOS: "{field_name}" is required', plain=True)
    if cleaned in ('.', '..') or any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
        raise WorkOSAPIError(
            0,
            'invalid_argument',
            f'WorkOS: "{field_name}" contains invalid characters',
            plain=True,
        )
    return quote(cleaned, safe='')


def _extract_after(body: Mapping[str, Any]) -> Optional[str]:
    """Extract the forward pagination cursor from a WorkOS list payload."""
    meta = body.get('list_metadata')
    if isinstance(meta, Mapping):
        after = meta.get('after')
        if isinstance(after, str) and after:
            return after
    return None


def _retry_after_delay(
    header_value: Optional[str], base_delay: float, jitter_fn: Callable[[float, float], float]
) -> float:
    """Compute retry sleep seconds, honoring numeric ``Retry-After`` when present."""
    if header_value:
        try:
            parsed = float(header_value.strip())
            if parsed >= 0:
                return min(parsed, MAX_RETRY_AFTER_SECONDS)
        except ValueError:
            pass
    # Exponential jittered fallback (~1.0s to 1.5s when base_delay=1.0).
    return max(0.0, base_delay + jitter_fn(0.0, base_delay * 0.5))


def _caused_by_tls(error: BaseException) -> bool:
    """Return True when an ``ssl.SSLError`` appears anywhere in ``error``'s chain."""
    seen = set()
    current: Optional[BaseException] = error
    while current is not None and id(current) not in seen:
        if isinstance(current, ssl.SSLError):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


def _unreachable(exc: httpx.RequestError) -> str:
    """Map a transport failure to a fixed sentence without leaking hosts or URLs."""
    if isinstance(exc, httpx.TimeoutException):
        reason = 'timed out'
    elif _caused_by_tls(exc):
        reason = 'TLS refused'
    else:
        reason = 'unreachable'
    return f'WorkOS: could not reach WorkOS ({reason}): {CONNECTION_FIX}'


def _raise_for_error(resp: httpx.Response, *, environment: str) -> None:
    """Map a non-2xx WorkOS HTTP response into a sanitized ``WorkOSAPIError``."""
    status = resp.status_code
    if status == 401:
        raise WorkOSAPIError(
            401,
            'unauthorized',
            f'WorkOS API 401 (unauthorized): invalid API key for the {environment} environment — '
            f'verify the key prefix (sk_test_ for staging, sk_live_ for production) and {CONNECTION_FIX}',
            plain=True,
        )
    if status == 404:
        raise WorkOSAPIError(
            404,
            'not_found',
            f'WorkOS API 404 (not_found): resource was not found in the {environment} environment',
            plain=True,
        )
    if status == 429:
        raise WorkOSAPIError(
            429,
            'rate_limited',
            'WorkOS API 429 (rate_limited): rate limit exceeded after retrying; wait briefly before trying again',
            plain=True,
        )

    try:
        body = resp.json()
    except ValueError:
        body = None

    if isinstance(body, Mapping):
        raw_code = body.get('code') or 'unknown'
        raw_message = body.get('message') or body.get('error_description') or body.get('error') or resp.text
    else:
        raw_code = 'unknown'
        raw_message = resp.text

    code = sanitize_provider_message(str(raw_code)) or 'unknown'
    message = (
        sanitize_provider_message(str(raw_message or ''), keep_uuids=True) or resp.reason_phrase or 'unknown error'
    )
    raise WorkOSAPIError(status, code, message)


def request(
    method: str,
    path: str,
    *,
    client: httpx.Client,
    environment: str = 'unknown',
    params: Optional[List[Tuple[str, Any]] | Mapping[str, Any]] = None,
    json_body: Optional[Mapping[str, Any]] = None,
    max_retries: int = 1,
    base_delay: float = 1.0,
    sleep_fn: Callable[[float], None] = time.sleep,
    jitter_fn: Callable[[float, float], float] = random.uniform,
) -> Dict[str, Any]:
    """Execute one WorkOS REST call with single-retry 429 backoff for reads.

    Reads retry at most once on HTTP 429 (honoring numeric ``Retry-After`` when
    present, otherwise sleeping ``base_delay`` plus jitter). Writes should pass
    ``max_retries=0`` so they never retry.
    """
    headers = {'Accept': 'application/json'}
    if json_body is not None:
        headers['Content-Type'] = 'application/json'

    for attempt in range(max_retries + 1):
        try:
            resp = client.request(
                method,
                path,
                headers=headers,
                params=params,
                json=json_body,
                timeout=DEFAULT_TIMEOUT,
            )
        except httpx.InvalidURL as exc:
            raise WorkOSAPIError(
                0,
                'invalid_url',
                'WorkOS: the request was not sent because an argument is not valid in a URL',
                plain=True,
            ) from exc
        except httpx.RequestError as exc:
            raise WorkOSAPIError(0, 'connection_error', _unreachable(exc), plain=True) from exc

        if resp.status_code == 429 and attempt < max_retries:
            delay = _retry_after_delay(resp.headers.get('Retry-After'), base_delay, jitter_fn)
            sleep_fn(delay)
            continue

        if resp.is_success:
            if not resp.content:
                return {}
            try:
                parsed = resp.json()
            except ValueError as exc:
                raise WorkOSAPIError(
                    resp.status_code,
                    'invalid_json_response',
                    'Expected JSON in successful WorkOS response',
                ) from exc
            return parsed if isinstance(parsed, dict) else {'data': parsed}

        _raise_for_error(resp, environment=environment)

    raise WorkOSAPIError(429, 'rate_limited', 'WorkOS API 429 (rate_limited): max retries exceeded', plain=True)


# ---------------------------------------------------------------------------
# Field trimmers (minimal personal data)
# ---------------------------------------------------------------------------


_COMPLETE_USER_KEYS = ('id', 'email', 'first_name', 'last_name', 'email_verified', 'created_at', 'updated_at')


def _extract_complete_embedded_user(membership: Mapping[str, Any], user_id: str) -> Optional[Mapping[str, Any]]:
    """Return the membership's embedded ``user`` mapping when complete and matching ``user_id``."""
    embedded = membership.get('user')
    if not isinstance(embedded, Mapping):
        return None
    if embedded.get('id') != user_id:
        return None
    if not all(key in embedded for key in _COMPLETE_USER_KEYS):
        return None
    return embedded


def _trim_user(raw: Mapping[str, Any], *, include_updated_at: bool = False) -> Dict[str, Any]:
    """Keep only non-sensitive identity fields for a WorkOS user."""
    out: Dict[str, Any] = {
        'id': raw.get('id'),
        'email': raw.get('email'),
        'first_name': raw.get('first_name'),
        'last_name': raw.get('last_name'),
        'email_verified': bool(raw.get('email_verified')),
        'created_at': raw.get('created_at'),
    }
    if include_updated_at:
        out['updated_at'] = raw.get('updated_at')
    return out


def _trim_organization(raw: Mapping[str, Any]) -> Dict[str, Any]:
    """Keep only id, name, and domain names (no verification tokens or metadata)."""
    domains: List[str] = []
    for entry in raw.get('domains') or []:
        if isinstance(entry, Mapping):
            domain = entry.get('domain')
            if isinstance(domain, str) and domain:
                domains.append(domain)
        elif isinstance(entry, str) and entry:
            domains.append(entry)
    return {
        'id': raw.get('id'),
        'name': raw.get('name'),
        'domains': domains,
    }


def _extract_role_slug(raw: Mapping[str, Any]) -> Optional[str]:
    """Normalize a membership role field to its slug string."""
    role = raw.get('role')
    if isinstance(role, Mapping):
        slug = role.get('slug')
        return str(slug) if slug is not None else None
    if isinstance(role, str):
        return role
    return None


def _trim_membership(raw: Mapping[str, Any]) -> Dict[str, Any]:
    """Keep minimal fields for a user's organization membership."""
    return {
        'organization_id': raw.get('organization_id'),
        'organization_name': raw.get('organization_name'),
        'role': _extract_role_slug(raw),
        'status': raw.get('status'),
    }


def _trim_member(raw: Mapping[str, Any]) -> Dict[str, Any]:
    """Keep minimal fields for an organization member entry."""
    email = raw.get('email')
    if not email and isinstance(raw.get('user'), Mapping):
        email = raw['user'].get('email')
    return {
        'user_id': raw.get('user_id'),
        'email': email,
        'role': _extract_role_slug(raw),
        'status': raw.get('status'),
    }


def _trim_directory_user(raw: Mapping[str, Any]) -> Dict[str, Any]:
    """Keep minimal fields for a Directory Sync user (no custom attributes or raw IdP payload)."""
    email = raw.get('email')
    if not email and isinstance(raw.get('emails'), list):
        for entry in raw['emails']:
            if isinstance(entry, Mapping) and entry.get('primary') and entry.get('value'):
                email = entry['value']
                break
        if not email:
            for entry in raw['emails']:
                if isinstance(entry, Mapping) and entry.get('value'):
                    email = entry['value']
                    break

    raw_groups = raw.get('groups')
    groups: Optional[List[str]]
    if raw_groups is None:
        groups = None
    else:
        groups = []
        for grp in raw_groups:
            if isinstance(grp, Mapping):
                label = grp.get('name') or grp.get('id')
                if isinstance(label, str) and label:
                    groups.append(label)
            elif isinstance(grp, str) and grp:
                groups.append(grp)

    return {
        'id': raw.get('id'),
        'email': email,
        'state': raw.get('state'),
        'groups': groups,
    }


def _trim_connection(raw: Mapping[str, Any]) -> Dict[str, Any]:
    """Keep minimal fields for an SSO connection."""
    return {
        'id': raw.get('id'),
        'name': raw.get('name'),
        'type': raw.get('connection_type') or raw.get('type'),
        'state': raw.get('state'),
    }


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


class WorkOSClient:
    """High-level read-only WorkOS client enforcing allowlist and field trimming."""

    def __init__(
        self,
        *,
        client: httpx.Client,
        environment: str,
        client_id: str,
        allowed_orgs: FrozenSet[str] = frozenset(),
        max_results: int = DEFAULT_MAX_RESULTS,
        read_only: bool = True,
        sleep_fn: Callable[[float], None] = time.sleep,
        jitter_fn: Callable[[float, float], float] = random.uniform,
    ):
        self._client = client
        self.environment = environment
        self.client_id = client_id
        self.allowed_orgs = frozenset(allowed_orgs)
        self.max_results = clamp_max_results(max_results)
        self.read_only = bool(read_only)
        self._sleep_fn = sleep_fn
        self._jitter_fn = jitter_fn

    def _get(
        self,
        path: str,
        *,
        params: Optional[List[Tuple[str, Any]] | Mapping[str, Any]] = None,
    ) -> Dict[str, Any]:
        return request(
            'GET',
            path,
            client=self._client,
            environment=self.environment,
            params=params,
            max_retries=1,
            base_delay=1.0,
            sleep_fn=self._sleep_fn,
            jitter_fn=self._jitter_fn,
        )

    def _limit(self, requested: Any) -> int:
        return resolve_limit(requested, self.max_results)

    def _is_org_allowed(self, org_id: Optional[str]) -> bool:
        if not self.allowed_orgs:
            return True
        return bool(org_id) and org_id in self.allowed_orgs

    def check_connection(self) -> Dict[str, Any]:
        """List a single organization to verify credentials; returns ``{ok, environment}``."""
        self._get('/organizations', params={'limit': 1})
        return {'ok': True, 'environment': self.environment}

    def users_search(
        self,
        *,
        email: Optional[str] = None,
        organization_id: Optional[str] = None,
        limit: Any = None,
        after: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Search AuthKit users; requires ``organization_id`` when allowlist is set."""
        org = (organization_id or '').strip() or None
        if self.allowed_orgs:
            if not org:
                raise WorkOSAPIError(
                    403,
                    'organization_required',
                    'WorkOS: "organization_id" is required for workos_users_search when workos.organizations is configured',
                    plain=True,
                )
            if org not in self.allowed_orgs:
                raise WorkOSAPIError(
                    403,
                    'organization_forbidden',
                    'WorkOS: the requested organization is not in the configured workos.organizations allowlist',
                    plain=True,
                )

        params: Dict[str, Any] = {'limit': self._limit(limit)}
        if email and email.strip():
            params['email'] = email.strip()
        if org:
            params['organization_id'] = org
        if after and after.strip():
            params['after'] = after.strip()

        body = self._get('/user_management/users', params=params)
        users = [_trim_user(item) for item in body.get('data') or [] if isinstance(item, Mapping)]
        return {'users': users, 'after': _extract_after(body)}

    def user_get(self, user_id: str) -> Dict[str, Any]:
        """Fetch a single AuthKit user by ID, scoping to ``workos.organizations`` when set.

        When an allowlist is configured and the matching membership payload
        already embeds the complete ``user`` object (matching ``user_id``),
        that embedded object is trimmed and returned directly in the same
        response so profile disclosure is bound to the membership evidence.

        WorkOS exposes no atomic org-scoped ``GET /user_management/users/{id}``
        endpoint. When the membership payload does not embed the full user
        object, this method falls back to a **point-in-time** two-request
        check (membership read followed by profile read): if the user's last
        qualifying membership is removed between those requests (including
        during a 429 retry on the profile request), that in-flight call can
        still return the user's email and profile fields.
        """
        encoded_id = _encode_path_segment(user_id, 'user_id')
        cleaned_id = user_id.strip()

        if self.allowed_orgs:
            membership = self._find_allowed_membership(cleaned_id)
            if membership is None:
                raise WorkOSAPIError(
                    404,
                    'not_found',
                    f'WorkOS API 404 (not_found): user was not found in the allowed organizations for the {self.environment} environment',
                    plain=True,
                )
            embedded_user = _extract_complete_embedded_user(membership, cleaned_id)
            if embedded_user is not None:
                return _trim_user(embedded_user, include_updated_at=True)

        body = self._get(f'/user_management/users/{encoded_id}')
        return _trim_user(body, include_updated_at=True)

    def _find_allowed_membership(self, user_id: str) -> Optional[Mapping[str, Any]]:
        """Return a matching membership in an allowed org for ``user_id``, or ``None``.

        For small allowlists (<= 5 orgs), queries each allowed organization
        directly so unrelated memberships never cause pagination truncation.
        For larger allowlists, performs a bounded scan and raises
        ``incomplete_membership_check`` instead of falsely reporting absence if
        a cursor remains at the page limit.
        """
        all_statuses = 'active,inactive,pending'
        if len(self.allowed_orgs) <= 5:
            for org_id in sorted(self.allowed_orgs):
                body = self._get(
                    '/user_management/organization_memberships',
                    params={
                        'user_id': user_id,
                        'organization_id': org_id,
                        'statuses': all_statuses,
                        'limit': 1,
                    },
                )
                for item in body.get('data') or []:
                    if isinstance(item, Mapping):
                        return item
            return None

        after: Optional[str] = None
        for _ in range(10):
            params: Dict[str, Any] = {
                'user_id': user_id,
                'limit': MAX_LIMIT,
                'statuses': all_statuses,
            }
            if after:
                params['after'] = after
            body = self._get('/user_management/organization_memberships', params=params)
            for item in body.get('data') or []:
                if isinstance(item, Mapping) and item.get('organization_id') in self.allowed_orgs:
                    return item
            after = _extract_after(body)
            if not after:
                return None

        raise WorkOSAPIError(
            503,
            'incomplete_membership_check',
            'could not complete organization allowlist check within the page limit; '
            'narrow workos.organizations or retry with a scoped search',
        )

    def _scoped_list_page(
        self,
        path: str,
        *,
        params: Mapping[str, Any],
        target_limit: int,
        is_allowed: Callable[[Mapping[str, Any]], bool],
        trim_item: Callable[[Mapping[str, Any]], Dict[str, Any]],
        max_pages: int = 10,
    ) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        """Collect a page of allowlist-scoped items without leaking unfiltered cursors.

        Scans up to ``max_pages`` upstream pages looking for up to
        ``target_limit + 1`` allowed records so ``after`` is returned only when
        another allowed record actually exists (and prefers the last returned
        record's own ID, matching WorkOS's object-ID cursor contract). If the
        page bound is hit while upstream still has a cursor and fewer than
        ``target_limit + 1`` allowed records were found, raises
        ``incomplete_scoped_search`` rather than leaking an unfiltered cursor
        or falsely claiming the stream ended.
        """
        collected: List[Tuple[Dict[str, Any], Optional[str], Optional[str]]] = []
        cursor: Optional[str] = params.get('after')
        base_params = {k: v for k, v in params.items() if k != 'after'}
        # Scan upstream with MAX_LIMIT so small caller limits (e.g. limit=1) do
        # not exhaust the 10-page budget after only 10 upstream records.
        base_params['limit'] = MAX_LIMIT

        for _ in range(max_pages):
            page_params = dict(base_params)
            if cursor:
                page_params['after'] = cursor
            body = self._get(path, params=page_params)
            page_after = _extract_after(body)
            for item in body.get('data') or []:
                if not isinstance(item, Mapping):
                    continue
                if is_allowed(item):
                    raw_id = item.get('id')
                    item_id = raw_id if isinstance(raw_id, str) and raw_id else None
                    collected.append((trim_item(item), item_id, page_after))
                    if len(collected) > target_limit:
                        page_items = [entry[0] for entry in collected[:target_limit]]
                        last_id, last_page_after = collected[target_limit - 1][1], collected[target_limit - 1][2]
                        return page_items, last_id or last_page_after
            if not page_after:
                return [entry[0] for entry in collected], None
            cursor = page_after

        raise WorkOSAPIError(
            503,
            'incomplete_scoped_search',
            'could not complete allowlist-scoped pagination within the page limit; '
            'narrow the query filters or workos.organizations',
        )

    def organizations_list(
        self,
        *,
        search: Optional[str] = None,
        domain: Optional[str] = None,
        limit: Any = None,
        after: Optional[str] = None,
    ) -> Dict[str, Any]:
        """List organizations filtered by optional search term, domain, and allowlist."""
        target_limit = self._limit(limit)
        params: Dict[str, Any] = {'limit': target_limit}
        if search and search.strip():
            params['search'] = search.strip()
        if domain and domain.strip():
            params['domains'] = domain.strip()
        if after and after.strip():
            params['after'] = after.strip()

        if self.allowed_orgs:
            orgs, next_after = self._scoped_list_page(
                '/organizations',
                params=params,
                target_limit=target_limit,
                is_allowed=lambda item: self._is_org_allowed(item.get('id')),
                trim_item=_trim_organization,
            )
            return {'organizations': orgs, 'after': next_after}

        body = self._get('/organizations', params=params)
        orgs = [_trim_organization(item) for item in body.get('data') or [] if isinstance(item, Mapping)]
        return {'organizations': orgs, 'after': _extract_after(body)}

    def user_memberships(
        self,
        user_id: str,
        *,
        after: Optional[str] = None,
    ) -> Dict[str, Any]:
        """List organization memberships for a user, filtered by the allowlist."""
        cleaned_id = (user_id or '').strip()
        if not cleaned_id:
            raise WorkOSAPIError(0, 'invalid_argument', 'WorkOS: "user_id" is required', plain=True)

        target_limit = self._limit(None)
        params: Dict[str, Any] = {
            'user_id': cleaned_id,
            'limit': target_limit,
        }
        if after and after.strip():
            params['after'] = after.strip()

        if self.allowed_orgs:
            memberships, next_after = self._scoped_list_page(
                '/user_management/organization_memberships',
                params=params,
                target_limit=target_limit,
                is_allowed=lambda item: self._is_org_allowed(item.get('organization_id')),
                trim_item=_trim_membership,
            )
            return {'memberships': memberships, 'after': next_after}

        body = self._get('/user_management/organization_memberships', params=params)
        memberships = [_trim_membership(item) for item in body.get('data') or [] if isinstance(item, Mapping)]
        return {'memberships': memberships, 'after': _extract_after(body)}

    def organization_members(
        self,
        organization_id: str,
        *,
        status: Optional[str] = None,
        limit: Any = None,
        after: Optional[str] = None,
    ) -> Dict[str, Any]:
        """List members of an organization; returns empty list when outside allowlist."""
        cleaned_org = (organization_id or '').strip()
        if not cleaned_org:
            raise WorkOSAPIError(0, 'invalid_argument', 'WorkOS: "organization_id" is required', plain=True)

        cleaned_status = (status or '').strip().lower() or None
        if cleaned_status is not None and cleaned_status not in VALID_MEMBERSHIP_STATUSES:
            raise WorkOSAPIError(
                0,
                'invalid_status',
                'WorkOS: "status" must be one of "active", "inactive", or "pending"',
                plain=True,
            )

        resolved_limit = self._limit(limit)
        if not self._is_org_allowed(cleaned_org):
            return {'members': [], 'after': None}

        params: Dict[str, Any] = {
            'organization_id': cleaned_org,
            'limit': resolved_limit,
        }
        if cleaned_status is not None:
            params['statuses'] = cleaned_status
        if after and after.strip():
            params['after'] = after.strip()

        body = self._get('/user_management/organization_memberships', params=params)
        members = [_trim_member(item) for item in body.get('data') or [] if isinstance(item, Mapping)]
        return {'members': members, 'after': _extract_after(body)}

    def directory_users(
        self,
        directory_id: str,
        *,
        email: Optional[str] = None,
        limit: Any = None,
        after: Optional[str] = None,
    ) -> Dict[str, Any]:
        """List Directory Sync users for ``directory_id``, scoped to the allowlist."""
        encoded_dir = _encode_path_segment(directory_id, 'directory_id')
        cleaned_dir = directory_id.strip()
        resolved_limit = self._limit(limit)

        if self.allowed_orgs:
            try:
                directory = self._get(f'/directories/{encoded_dir}')
            except WorkOSAPIError as exc:
                # Match disallowed directories so callers cannot probe whether a directory ID exists.
                if exc.status_code == 404:
                    return {'users': [], 'after': None}
                raise
            if not self._is_org_allowed(directory.get('organization_id')):
                return {'users': [], 'after': None}

        params: Dict[str, Any] = {
            'directory': cleaned_dir,
            'limit': resolved_limit,
        }
        if email and email.strip():
            params['email'] = email.strip()
        if after and after.strip():
            params['after'] = after.strip()

        body = self._get('/directory_users', params=params)
        users: List[Dict[str, Any]] = []
        for item in body.get('data') or []:
            if not isinstance(item, Mapping):
                continue
            item_org = item.get('organization_id')
            if self.allowed_orgs and item_org is not None and item_org not in self.allowed_orgs:
                continue
            users.append(_trim_directory_user(item))
        return {'users': users, 'after': _extract_after(body)}

    def sso_connections(
        self,
        *,
        organization_id: Optional[str] = None,
        domain: Optional[str] = None,
        limit: Any = None,
        after: Optional[str] = None,
    ) -> Dict[str, Any]:
        """List SSO connections filtered by organization, domain, and allowlist."""
        cleaned_org = (organization_id or '').strip() or None
        resolved_limit = self._limit(limit)
        if cleaned_org is not None and not self._is_org_allowed(cleaned_org):
            return {'connections': [], 'after': None}

        params: Dict[str, Any] = {'limit': resolved_limit}
        if cleaned_org:
            params['organization_id'] = cleaned_org
        if domain and domain.strip():
            params['domain'] = domain.strip()
        if after and after.strip():
            params['after'] = after.strip()

        if self.allowed_orgs and cleaned_org is None:
            connections, next_after = self._scoped_list_page(
                '/connections',
                params=params,
                target_limit=resolved_limit,
                is_allowed=lambda item: self._is_org_allowed(item.get('organization_id')),
                trim_item=_trim_connection,
            )
            return {'connections': connections, 'after': next_after}

        body = self._get('/connections', params=params)
        connections = [
            _trim_connection(item)
            for item in body.get('data') or []
            if isinstance(item, Mapping) and self._is_org_allowed(item.get('organization_id'))
        ]
        return {'connections': connections, 'after': _extract_after(body)}
