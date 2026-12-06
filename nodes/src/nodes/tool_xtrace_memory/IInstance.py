# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
xTrace Memory node instance.

Exposes two agent tools backed by the xTrace Memory Manager HTTP API:

  remember — POST /v1/memories : ingest conversation turns. xTrace extracts
             facts (and optionally artifacts) and episodes server-side and
             stores them in the org's memory pool.
  recall   — POST /v1/memories/search : agentic search over the pool. In
             'compose' mode the server returns a ready-to-inject markdown
             ``context`` block; in 'retrieve' mode it returns ranked rows.

Unlike the run-scoped ``memory_internal`` node, this store is persistent and
shared: every agent/run pointing at the same org (and groups) reads and writes
the same memory. The store is therefore never cleared on open.

Every request goes through the control's client on its xTrace connection at
the egress proxy (``IGlobal.client``), which writes the connection's key and
org id into it: the node sends neither.
"""

from __future__ import annotations

import ssl
import time
import uuid
from types import SimpleNamespace
from typing import Any, Dict, List, Optional

import httpx
from tenacity import Retrying, retry_if_exception, stop_after_attempt, wait_exponential

from rocketlib import IInstanceBase, tool_function, debug

from ai.common.egress_chat import CONNECTION_FIX, sanitize_provider_message
from ai.common.utils import normalize_tool_input
from ai.egress.client import proxy_refusal

from .IGlobal import IGlobal

# Per-request socket timeout, in seconds.
_REQUEST_TIMEOUT = 35

# The node's title, which starts each first-use sentence.
NODE_TITLE = 'xTrace Memory'

# A key (or the org id it belongs to) xTrace refused: the connection's, never a field of the node's.
KEY_REFUSED = f'{NODE_TITLE}: xTrace refused the key: {CONNECTION_FIX}'

# Every request's headers: no key and no org id (the proxy writes the connection's).
_HEADERS: Dict[str, str] = {'accept': 'application/json', 'content-type': 'application/json'}


def split_group_ids(raw: object) -> List[str]:
    """Accept a comma-separated string or a list and return a clean id list."""
    if isinstance(raw, list):
        return [str(g).strip() for g in raw if str(g).strip()]
    if isinstance(raw, str):
        return [g.strip() for g in raw.split(',') if g.strip()]
    return []


class IInstance(IInstanceBase):
    """Node instance exposing xTrace Memory as agent tools."""

    IGlobal: IGlobal
    _conv_id: str = ''

    # This call's default scope and ingest/recall options, read from its settings on first use
    _call: SimpleNamespace | None = None

    def _call_options(self) -> SimpleNamespace:
        """
        This call's default memory scope (user, agent, app, group ids) and its ingest
        and recall options (wait, ingest timeout, artifact extraction, search mode and limit).

        Returns:
            The options, read once per call from its settings.
        """
        if self._call is None:
            settings = self.settings
            self._call = SimpleNamespace(
                user_id=str(settings.user_id or '').strip(),
                agent_id=str(settings.agent_id or '').strip(),
                app_id=str(settings.app_id or '').strip(),
                group_ids=split_group_ids(settings.group_ids),
                wait=settings.wait,
                ingest_timeout=settings.ingest_timeout,
                extract_artifacts=settings.extract_artifacts,
                search_mode=settings.search_mode,
                search_limit=settings.search_limit,
            )
        return self._call

    def beginInstance(self) -> None:
        self._conv_id = ''

    def open(self, _obj: Any) -> None:
        """Anchor a fresh conversation id per client session (no store wipe)."""
        self._conv_id = f'conv_{uuid.uuid4().hex}'

    # ------------------------------------------------------------------
    # Tools
    # ------------------------------------------------------------------

    @tool_function(
        input_schema={
            'type': 'object',
            'properties': {
                'content': {
                    'type': 'string',
                    'description': 'A single statement to remember. Convenience for one user turn; ignored if "messages" is provided.',
                },
                'role': {
                    'type': 'string',
                    'description': 'Role for the "content" convenience field (default "user").',
                },
                'messages': {
                    'type': 'array',
                    'description': 'Conversation turns to ingest. Each item is {role, content}. Preferred over "content".',
                    'items': {
                        'type': 'object',
                        'required': ['role', 'content'],
                        'properties': {
                            'role': {'type': 'string', 'description': 'e.g. "user" or "assistant"'},
                            'content': {'type': 'string'},
                        },
                    },
                },
                'user_id': {
                    'type': 'string',
                    'description': 'User whose memory this belongs to. Defaults to the node config value.',
                },
                'conv_id': {
                    'type': 'string',
                    'description': 'Conversation anchor. Defaults to a per-session id.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'status': {'type': 'string', 'description': 'succeeded | failed | pending'},
                'job_id': {'type': 'string'},
                'memories_created': {'type': 'array', 'items': {'type': 'object'}},
                'error': {'type': 'string'},
            },
        },
        description='Store conversation turns in shared, persistent memory. xTrace extracts facts and episodes server-side so they can be recalled later by this or other agents in the same org/group.',
    )
    def remember(self, args):
        """Ingest conversation turns into xTrace memory."""
        args = normalize_tool_input(args, tool_name='remember')
        cfg = self.IGlobal
        call = self._call_options()

        messages = _coerce_messages(args.get('messages'), args.get('content'), args.get('role'))
        if not messages:
            return {
                'success': False,
                'status': 'failed',
                'error': 'provide "messages" (array of {role, content}) or "content"',
            }

        user_id = str(args.get('user_id') or call.user_id or '').strip()
        if not user_id:
            return {
                'success': False,
                'status': 'failed',
                'error': 'user_id is required — set it on the call or in node config',
            }

        conv_id = str(args.get('conv_id') or self._conv_id or '').strip()
        if not conv_id:
            conv_id = f'conv_{uuid.uuid4().hex}'
            self._conv_id = conv_id

        payload: Dict[str, Any] = {
            'messages': messages,
            'user_id': user_id,
            'conv_id': conv_id,
            'extract_artifacts': call.extract_artifacts,
        }
        if call.agent_id:
            payload['agent_id'] = call.agent_id
        if call.app_id:
            payload['app_id'] = call.app_id
        if call.group_ids:
            payload['group_ids'] = call.group_ids

        params = {'wait': 'true'} if call.wait else None

        try:
            # Ingest is a non-idempotent write (no idempotency key in the API),
            # so don't retry on ambiguous 5xx/timeout — only on 429.
            job = _request_with_retry(
                'POST', '/v1/memories', cfg.client, payload=payload, params=params, idempotent=False
            )
        except RuntimeError as exc:
            return {'success': False, 'status': 'failed', 'error': str(exc)}

        job = self._await_terminal(job, cfg)
        status = str(job.get('status') or 'pending')
        result = job.get('result') or {}
        # A failed job's reason is xTrace's own text: shown sanitized (no URL, host or key), never whole
        reason = (job.get('error') or {}).get('message') if status == 'failed' else None
        return {
            'success': status != 'failed',
            'status': status,
            'job_id': job.get('id', ''),
            'memories_created': result.get('memories_created', []),
            'error': sanitize_provider_message(str(reason)) if reason else '',
        }

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['query'],
            'properties': {
                'query': {
                    'type': 'string',
                    'description': 'Natural-language query describing what context you need.',
                },
                'user_id': {
                    'type': 'string',
                    'description': 'Scope to one user. Defaults to the node config value.',
                },
                'group_ids': {
                    'type': 'array',
                    'items': {'type': 'string'},
                    'description': 'Scope to shared groups (any-of). Defaults to the node config value.',
                },
                'mode': {
                    'type': 'string',
                    'enum': ['compose', 'retrieve'],
                    'description': '"compose" returns a ready-to-inject context block; "retrieve" returns ranked rows only. Defaults to node config.',
                },
                'limit': {
                    'type': 'integer',
                    'description': 'Max rows to retrieve. Defaults to the node config value.',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'success': {'type': 'boolean'},
                'context': {'type': 'string', 'description': 'Ready-to-inject markdown (compose mode), or empty.'},
                'results': {'type': 'array', 'items': {'type': 'object'}},
                'count': {'type': 'integer'},
                'error': {'type': 'string'},
            },
        },
        description='Search shared memory for context relevant to a query. In compose mode returns a ready-to-inject context block plus the ranked memories behind it.',
    )
    def recall(self, args):
        """Search xTrace memory and return relevant context."""
        args = normalize_tool_input(args, tool_name='recall')
        cfg = self.IGlobal
        call = self._call_options()

        query = (args.get('query') or '').strip()
        if not query:
            return {
                'success': False,
                'context': '',
                'results': [],
                'count': 0,
                'error': 'query is required and must be a non-empty string',
            }

        user_id = str(args.get('user_id') or call.user_id or '').strip()
        group_ids = args.get('group_ids')
        if not isinstance(group_ids, list) or not group_ids:
            group_ids = call.group_ids

        # At least one scope axis is required by the API.
        if not user_id and not group_ids and not call.agent_id and not call.app_id:
            return {
                'success': False,
                'context': '',
                'results': [],
                'count': 0,
                'error': 'a scope is required — set user_id or group_ids on the call or in node config',
            }

        mode = str(args.get('mode') or call.search_mode).strip().lower()
        if mode not in ('compose', 'retrieve'):
            mode = call.search_mode

        raw_limit = args.get('limit', call.search_limit)
        if isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
            raw_limit = call.search_limit
        limit = max(1, min(100, raw_limit))

        payload: Dict[str, Any] = {'query': query, 'mode': mode, 'limit': limit}
        if user_id:
            payload['user_id'] = user_id
        if group_ids:
            payload['group_ids'] = group_ids
        if call.agent_id:
            payload['agent_id'] = call.agent_id
        if call.app_id:
            payload['app_id'] = call.app_id

        try:
            resp = _request_with_retry('POST', '/v1/memories/search', cfg.client, payload=payload)
        except RuntimeError as exc:
            return {'success': False, 'context': '', 'results': [], 'count': 0, 'error': str(exc)}

        data = resp.get('data') or []
        results = [
            {
                'id': row.get('id', ''),
                'type': row.get('type', ''),
                'text': row.get('text', ''),
                'score': row.get('score'),
            }
            for row in data
            if isinstance(row, dict)
        ]
        return {
            'success': True,
            'context': resp.get('context') or '',
            'results': results,
            'count': len(results),
        }

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _await_terminal(self, job: Dict[str, Any], cfg: IGlobal) -> Dict[str, Any]:
        """Poll the ingest job until it reaches a terminal state or times out."""
        status = str(job.get('status') or '')
        if status in ('succeeded', 'failed') or not self._call_options().wait:
            return job

        job_id = job.get('id')
        if not job_id:
            return job

        deadline = time.monotonic() + self._call_options().ingest_timeout
        delay = 0.5
        path = f'/v1/memories/jobs/{job_id}'
        while time.monotonic() < deadline:
            time.sleep(delay)
            try:
                job = _request_with_retry('GET', path, cfg.client)
            except RuntimeError as exc:
                debug(f'xtrace_memory: poll failed: {exc}')
                break
            if str(job.get('status') or '') in ('succeeded', 'failed'):
                break
            delay = min(delay * 2, 5.0)
        return job


# ---------------------------------------------------------------------------
# Module helpers
# ---------------------------------------------------------------------------


def _coerce_messages(messages: Any, content: Any, role: Any) -> List[Dict[str, str]]:
    """Normalize tool input into a list of {role, content} message dicts."""
    out: List[Dict[str, str]] = []
    if isinstance(messages, list):
        for m in messages:
            if isinstance(m, dict) and str(m.get('content') or '').strip():
                out.append({'role': str(m.get('role') or 'user'), 'content': str(m['content'])})
    if not out and content is not None and str(content).strip():
        out.append({'role': str(role or 'user'), 'content': str(content)})
    return out


def _request_with_retry(
    method: str,
    path: str,
    client: Optional[httpx.Client],
    *,
    payload: Optional[Dict[str, Any]] = None,
    params: Optional[Dict[str, Any]] = None,
    max_retries: int = 3,
    idempotent: bool = True,
) -> Dict[str, Any]:
    """Execute an HTTP request to the xTrace API with bounded retries (via tenacity).

    Args:
        method: HTTP verb, e.g. ``'GET'`` or ``'POST'``.
        path: The endpoint's path under the connection's URL (``/v1/...``).
        client: The control's client on its connection at the egress proxy
            (``IGlobal.client``); None when the control has none.
        payload: JSON body to send, or ``None``.
        params: Query-string parameters, or ``None``.
        max_retries: Retries after the first try (total attempts = ``max_retries + 1``).
        idempotent: When ``True``, retry on 5xx and timeouts. When ``False`` (writes such
            as ingest), retry only on 429 — which means the request was not processed —
            and never on 5xx/timeout, to avoid duplicate side effects.

    Returns:
        The parsed JSON response body as a dict (``{}`` when the body is empty).

    Raises:
        RuntimeError: If the request ultimately fails (retries exhausted or a
            non-retryable error), or the control has no client. The message
            names no host, URL, key, org id or xTrace text (:func:`_error_message`).
    """
    if client is None:
        raise RuntimeError('xtrace_memory: the xTrace client is not initialized')

    def _is_retryable(exc: BaseException) -> bool:
        if isinstance(exc, httpx.TimeoutException):
            return idempotent
        if isinstance(exc, httpx.HTTPStatusError):
            status = exc.response.status_code
            return status == 429 or (idempotent and 500 <= status < 600)
        return False

    def _attempt() -> Dict[str, Any]:
        # A redirect is never followed: its 3xx raises, as any status that is not a success
        resp = client.request(
            method,
            path,
            headers=_HEADERS,
            json=payload,
            params=params,
            timeout=_REQUEST_TIMEOUT,
            follow_redirects=False,
        )
        resp.raise_for_status()
        return resp.json() if resp.content else {}

    try:
        return Retrying(
            stop=stop_after_attempt(max_retries + 1),
            wait=wait_exponential(multiplier=2, min=2, max=16),
            retry=retry_if_exception(_is_retryable),
            reraise=True,
        )(_attempt)
    except httpx.HTTPError as exc:
        # The failure's own text (xTrace's body, the proxy's address) is logged sanitized, never shown whole
        debug(f'xtrace_memory: {method} {path} failed: {type(exc).__name__}: {sanitize_provider_message(str(exc))}')
        raise RuntimeError(_error_message(exc)) from exc
    except ValueError as exc:
        # A body that is not JSON fails as it did with requests (whose JSONDecodeError was a RequestException)
        raise RuntimeError(f'xtrace_memory: request failed: {type(exc).__name__}') from exc


def _error_message(exc: httpx.HTTPError) -> str:
    """
    Name a failed xTrace request in one sentence, and where to fix it.

    The egress proxy's own refusal is shown as the proxy words it (the
    connection's type and what was refused, never a value). A refused key and
    a service out of reach are a fixed classification naming the connection,
    never a host, URL, key or org id. Any other status keeps the node's
    message, naming the status only.

    Args:
        exc: The failure: an ``httpx.HTTPStatusError`` or a transport error.

    Returns:
        The message for the tool's ``error`` field.
    """
    # Step 1: a transport failure between the node and the proxy: the timeout first (a timeout is one too)
    if isinstance(exc, httpx.TimeoutException):
        return f'{NODE_TITLE}: could not reach xTrace (timed out): {CONNECTION_FIX}'
    if not isinstance(exc, httpx.HTTPStatusError):
        reason = 'TLS refused' if _caused_by_tls(exc) else 'unreachable'
        return f'{NODE_TITLE}: could not reach xTrace ({reason}): {CONNECTION_FIX}'

    # Step 2: the egress proxy's own refusal (no connection chosen, a rule), not xTrace's
    refused = proxy_refusal(exc.response)
    if refused:
        return f'xTrace request refused by the egress proxy: {refused}'

    # Step 3: xTrace's answer, by status: the key and the org id it belongs to are both the connection's
    status = exc.response.status_code
    if status in (401, 403):
        return KEY_REFUSED
    # A refused status reads HTTPError, as it did with requests
    return f'xtrace_memory: request failed (HTTP {status}): HTTPError'


def _caused_by_tls(error: BaseException) -> bool:
    """
    Whether a TLS handshake or certificate failure lies anywhere in an error's chain.

    Follows ``__cause__``, else ``__context__``, and stops at an error it has
    already seen, so a chain that loops back on itself ends.

    Args:
        error: The transport error.

    Returns:
        True when an ``ssl.SSLError`` caused it.
    """
    seen = set()
    current: Optional[BaseException] = error
    while current is not None and id(current) not in seen:
        if isinstance(current, ssl.SSLError):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False
