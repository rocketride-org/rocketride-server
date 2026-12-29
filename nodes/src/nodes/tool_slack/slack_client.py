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
Slack client wrapper for the RocketRide pipeline.

Two auth modes, chosen by the node's Slack connection's credential mode
(``bot`` or ``webhook``); exactly one is in use:

* **bot mode** — the connection's bot token unlocks every operation
  (``check_connection``, ``message_post``, ``channels_list``,
  ``channel_history``). Each Web API call goes through the control's httpx
  client, built from the connection's bot token, whose base URL is Slack's
  Web API (``https://slack.com/api``, so a path here is ``/auth.test``). A
  redirect is never followed (httpx's default; the Web API does not
  redirect): it comes back as an error.
* **webhook mode** — the connection's incoming-webhook URL supports
  ``message_post`` only; the message always goes to the channel the webhook
  was created for. The message is POSTed as JSON (``{"text": ...}``) to the
  URL through the node's own httpx client, which ``IGlobal`` builds as it
  builds bot mode's: it reads no proxy or certificate setting from the
  environment and keeps no cookie, because the URL itself is the secret. A
  redirect is never followed: it comes back as an error.

Error messages are built exclusively from Slack's structured response fields
(error code, ``needed`` scope, ``Retry-After`` header) — never from raw
exception or body text — so no token or
webhook URL can leak into an error or log.
"""

from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Mapping, Optional

import httpx

# Hard caps enforced regardless of what the caller requests.
MAX_CHANNELS = 1000
MAX_HISTORY_MESSAGES = 200
# Slack chat.postMessage / incoming-webhook `text` hard maximum (characters).
# Refuse above this so a single call stays one atomic message and the returned
# `ts` identifies what the caller sent (see #1831).
MAX_MESSAGE_TEXT_CHARS = 40_000

# Per-request page size for cursor pagination (Slack recommends <= 200).
_PAGE_SIZE = 200

# Each request's timeout in seconds (the default of slack_sdk's WebClient and
# WebhookClient alike).
_TIMEOUT = 30

# A request that got no answer is sent once more after this wait, as slack_sdk's
# default retry handler (connection errors only, one retry) did; an answer is
# never retried, a rate limit or a server error included.
_CONNECT_RETRIES = 1
_CONNECT_RETRY_DELAY = 0.5

# The transport failures raised before any of the request was sent (no connection
# was made or taken from the pool), so a resend cannot repeat what Slack received.
_UNSENT_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)

# The calls that change nothing at Slack: any transport failure may resend them.
# chat.postMessage is not one, and neither is a webhook post: a read timeout can
# come after Slack posted the message, and a resend would post it twice, so a
# post is resent only on an unsent error.
_READ_ONLY_CALLS = frozenset({'/auth.test', '/conversations.list', '/conversations.history'})

# Where a token or a webhook URL is fixed: the node's connection, never a field of its own.
_CONNECTION_CHOSEN = 'Slack connection chosen for this node in Agent Connections'
_CONNECTION_FIX = f'check the {_CONNECTION_CHOSEN}'

# The shape of Slack's error codes and scope lists (``channel_not_found``,
# ``channels:read,groups:read``). Anything else in those fields is not Slack's
# structured answer and is never shown.
_SLACK_CODE = re.compile(r'[A-Za-z0-9_.:,-]{1,100}')

# The error codes Slack's incoming webhooks answer with, the only answer bodies an error shows.
# Any other body (an HTML page, a "moved to" notice that can echo the webhook's secret path,
# or any other text that merely looks like a code) is never shown; the status names the failure.
_WEBHOOK_CODES = frozenset(
    {
        'action_prohibited',
        'channel_is_archived',
        'channel_not_found',
        'forbidden',
        'invalid_payload',
        'invalid_token',
        'no_service',
        'no_service_id',
        'no_team',
        'no_text',
        'posting_to_general_channel_denied',
        'team_disabled',
        'too_many_attachments',
        'user_not_found',
    }
)


# ---------------------------------------------------------------------------
# Custom exception hierarchy for circuit breaker compatibility.
# The class names contain 'RateLimit', 'Authentication', etc. so that
# retry/circuit-breaker heuristics that inspect type(exc).__name__ can
# correctly classify them.
# ---------------------------------------------------------------------------


class SlackError(Exception):
    """Base error for Slack operations."""


class SlackAuthenticationError(SlackError):
    """Non-retryable: invalid, revoked, or expired token."""


class SlackMissingScopeError(SlackError):
    """Non-retryable: the token lacks an OAuth scope; the message names it."""


class SlackRateLimitError(SlackError):
    """Retryable: rate limit exceeded. ``retry_after`` holds the wait in seconds."""

    def __init__(self, message: str, retry_after: Optional[int] = None):
        """Store the parsed ``Retry-After`` value alongside the message."""
        super().__init__(message)
        self.retry_after = retry_after


class SlackBadRequestError(SlackError):
    """Non-retryable: invalid request (e.g. channel_not_found)."""


class SlackServerError(SlackError):
    """Retryable: server-side or unexpected error."""


_AUTH_ERROR_CODES = frozenset({'invalid_auth', 'not_authed', 'account_inactive', 'token_revoked', 'token_expired'})
_SERVER_ERROR_CODES = frozenset({'internal_error', 'service_unavailable', 'fatal_error'})
_BAD_REQUEST_HINTS = {
    'channel_not_found': ' — check the channel ID or name',
    'not_in_channel': ' — invite the bot to the channel first',
    'is_archived': ' — the channel is archived',
}


def _slack_code(value: Any) -> str:
    """Return ``value`` when it has the shape of a Slack error code or scope list, else ``''``."""
    text = str(value or '').strip()
    return text if _SLACK_CODE.fullmatch(text) else ''


def _webhook_code(body: str) -> str:
    """Return an incoming webhook's answer when it is one of Slack's webhook error codes, else ``''``."""
    text = (body or '').strip()
    return text if text in _WEBHOOK_CODES else ''


def _parse_retry_after(headers: Any) -> Optional[int]:
    """Extract the ``Retry-After`` header as whole seconds, if present.

    The lookup is case-insensitive: proxies and HTTP/2-normalizing layers
    deliver the header as ``retry-after``, and ``slack_sdk``'s own retry
    handler scans headers the same way.
    """
    try:
        items = list(headers.items())
    except AttributeError:
        return None
    for key, raw in items:
        if str(key).lower() == 'retry-after':
            value = str(raw or '').strip()
            return int(value) if value.isdigit() else None
    return None


def _map_api_error(data: Mapping[str, Any], status: int, headers: Any) -> SlackError:
    """Translate a failed Web API answer into the node's typed hierarchy.

    A failure is what slack_sdk's ``SlackResponse.validate`` called one: any
    status but 200, or a body without ``ok: true``. The message is assembled
    from structured response fields only (error code, ``needed`` scope,
    ``Retry-After``), each kept only in the shape Slack gives it — never from
    the body's other text — so no token can appear in any error message.

    Args:
        data: The answer's JSON object (``{}`` when it was not one).
        status: The HTTP status.
        headers: The answer's headers.

    Returns:
        The typed error to raise.
    """
    code = _slack_code(data.get('error'))

    if code == 'ratelimited' or status == 429:
        retry_after = _parse_retry_after(headers)
        suffix = f' (retry after {retry_after}s)' if retry_after is not None else ''
        return SlackRateLimitError(f'Slack rate limit exceeded{suffix}', retry_after=retry_after)
    if code == 'missing_scope':
        needed = _slack_code(data.get('needed')) or 'unknown'
        return SlackMissingScopeError(
            f'Slack token is missing the "{needed}" OAuth scope — add it to the app and reinstall'
        )
    if code in _AUTH_ERROR_CODES or (not code and status == 401):
        return SlackAuthenticationError(f'Slack authentication failed ({code or "HTTP 401"}) — {_CONNECTION_FIX}')
    if code in _SERVER_ERROR_CODES or status >= 500:
        return SlackServerError(f'Slack server error ({code or f"HTTP {status}"})')
    hint = _BAD_REQUEST_HINTS.get(code, '')
    # A status other than 200 with no code of Slack's (a redirect, which is never followed) is named by its status
    fallback = f'HTTP {status}' if status != 200 else 'unknown_error'
    return SlackBadRequestError(f'Slack API error: {code or fallback}{hint}')


def _coerce_limit(value: Any, *, name: str, cap: int, default: int) -> int:
    """Validate a limit argument and clamp it to ``[1, cap]``.

    This is the single place where limit defaulting, validation, and the
    hard caps live — tool wrappers pass the raw agent-supplied value through
    so the rules cannot drift between layers.

    Accepts int, whole-number float, or numeric string (mirroring the strict
    ``ai.common.utils.require_int`` contract; bool is rejected despite being
    an int subclass). ``None`` yields ``default``. Values above ``cap`` are
    clamped to the hard cap rather than rejected; anything below 1 or
    non-numeric raises a clean ValueError the agent can self-correct from.
    """
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError(f'{name} must be an integer >= 1, got {value!r}')
    if isinstance(value, str):
        try:
            value = int(value.strip())
        except ValueError:
            raise ValueError(f'{name} must be an integer >= 1, got {value!r}') from None
    elif isinstance(value, float):
        if not value.is_integer():
            raise ValueError(f'{name} must be an integer >= 1, got {value!r}')
        value = int(value)
    if value < 1:
        raise ValueError(f'{name} must be an integer >= 1, got {value!r}')
    return min(value, cap)


def _clean_channel(ch: Dict[str, Any]) -> Dict[str, Any]:
    """Strip a conversations.list entry down to agent-useful fields."""
    return {k: ch[k] for k in ('id', 'name', 'is_private', 'is_archived', 'num_members') if k in ch}


def _clean_message(msg: Dict[str, Any]) -> Dict[str, Any]:
    """Strip a conversations.history entry down to its content and classifiers.

    The allowlist keeps the fields that carry the message (``ts``/``user``/
    ``text``, plus ``thread_ts``) and the two that CLASSIFY it:

    - ``subtype`` classifies the entry. A ``channel_join`` carries a ts, a user,
      and a text of "<@U0123ABCD> has joined the channel", so without the
      subtype it is byte-for-byte the shape of a real message and cannot be
      filtered out downstream. It is a classifier, not a noise flag -- see
      ``SlackClient.channel_history`` for the consumer contract, which is
      stated there once rather than repeated at each layer.
    - ``bot_id`` marks a post made by a bot. ``check_connection`` already
      returns the caller's own bot_id, so without this there is a value to
      compare against and nothing to compare it to -- and an agent reading a
      channel it also posts to sees its own output as new input. It is also the
      only reliable bot discriminator: an app posting under its own bot identity
      gets a ``bot_id`` and no ``bot_message`` subtype.

    Both fields are set only when Slack sets them, so the shape is unchanged for
    existing callers.
    """
    cleaned = {'ts': msg.get('ts'), 'user': msg.get('user'), 'text': msg.get('text')}
    if msg.get('thread_ts'):
        cleaned['thread_ts'] = msg['thread_ts']
    if msg.get('subtype'):
        cleaned['subtype'] = msg['subtype']
    if msg.get('bot_id'):
        cleaned['bot_id'] = msg['bot_id']
    return cleaned


class SlackClient:
    """Wraps the Slack Web/Webhook APIs for use in RocketRide pipelines."""

    def __init__(
        self,
        logicalType: str,
        config: Dict[str, Any],
        bag: Dict[str, Any],
        web: Optional[httpx.Client] = None,
        hook: Optional[httpx.Client] = None,
    ):
        """Initialize the Slack client in exactly one auth mode.

        Args:
            logicalType: The logical type of the node (``tool_slack``).
            config: Configuration dict; ``webhookUrl`` selects webhook mode.
            bag: Shared bag for cross-node communication.
            web: Bot mode: the control's httpx client on its ``slack``
                connection's bot token (``IGlobal`` builds it). The client is
                the caller's to close.
            hook: Webhook mode: the node's httpx client the webhook URL is
                posted through (``IGlobal`` builds it, with no base URL and no
                credential of its own). The client is the caller's to close.

        Raises:
            ValueError: If both or neither of the connection's client and a
                webhook URL are given, the URL has the wrong type/format, or a
                webhook URL comes without the client to post it through.
        """
        self._logicalType = logicalType

        webhook_url = config.get('webhookUrl', '')
        if webhook_url is not None and not isinstance(webhook_url, str):
            raise ValueError('Slack webhook URL must be a string')
        webhook_url = (webhook_url or '').strip()

        if web is not None and webhook_url:
            raise ValueError('Configure either a Slack connection or a webhook URL, not both')
        if web is None and not webhook_url:
            raise ValueError('A Slack connection or webhook URL is required')
        if webhook_url and not webhook_url.startswith('https://'):
            raise ValueError('Slack webhook URL must start with https://')
        if webhook_url and hook is None:
            raise ValueError("A Slack webhook URL needs the node's HTTP client to post through")

        self._web: Optional[httpx.Client] = web
        self._webhook: Optional[httpx.Client] = hook if webhook_url else None
        self._webhook_url = webhook_url

    # -----------------------------------------------------------------------
    # Helpers
    # -----------------------------------------------------------------------

    def _require_web(self, operation: str) -> httpx.Client:
        """Return the connection's client or raise when running in webhook mode."""
        if self._web is None:
            raise SlackBadRequestError(f'{operation} requires a bot token — webhook mode only supports message_post')
        return self._web

    @staticmethod
    def _send(
        client: httpx.Client,
        http_method: str,
        url: str,
        *,
        resend_after_sent: bool,
        failure: str,
        params: Optional[Dict[str, Any]] = None,
        body: Optional[Dict[str, Any]] = None,
    ) -> httpx.Response:
        """Send one request and return Slack's answer, whatever its status.

        A request that got no answer is sent once more after
        ``_CONNECT_RETRY_DELAY``: always when nothing of it was sent
        (``_UNSENT_ERRORS``), and after any other transport failure only when
        ``resend_after_sent`` says a resend cannot act twice. An answer is
        never resent.

        Args:
            client: The node's httpx client for this mode.
            http_method: ``GET`` or ``POST``.
            url: The path under the client's base URL, or a whole URL.
            resend_after_sent: True for a call that changes nothing at Slack.
            failure: The words the error names a failure with; the exception's
                type name follows them, never its text.
            params: The query parameters (GET).
            body: The JSON body (POST).

        Returns:
            The answer.

        Raises:
            SlackServerError: Slack could not be reached, or the request failed
                before it got an answer.
        """
        resp = None
        for attempt in range(_CONNECT_RETRIES + 1):
            try:
                resp = client.request(http_method, url, params=params, json=body, timeout=_TIMEOUT)
                break
            except httpx.TransportError as e:
                resendable = resend_after_sent or isinstance(e, _UNSENT_ERRORS)
                if resendable and attempt < _CONNECT_RETRIES:
                    time.sleep(_CONNECT_RETRY_DELAY)
                    continue
                # Type name only — the transport's text names the address.
                raise SlackServerError(f'{failure} ({type(e).__name__})') from e
            except Exception as e:
                # Type name only — raw exception text could echo request details.
                raise SlackServerError(f'{failure} ({type(e).__name__})') from e
        return resp

    @staticmethod
    def _call(
        web: httpx.Client,
        http_method: str,
        api_method: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        body: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Call one Web API method through the connection and map failures to typed errors.

        The four calls are the ones slack_sdk's WebClient made, with its verbs:
        ``auth.test`` and ``chat.postMessage`` (a JSON body) as POST,
        ``conversations.list`` and ``conversations.history`` as GET with a
        query. A transport failure sends the call once
        more only when that cannot post twice: a read-only call on any
        transport failure, ``chat.postMessage`` only when nothing was sent.

        Args:
            web: The connection's client.
            http_method: ``GET`` or ``POST``.
            api_method: The Web API method's path under the connection, such as ``/auth.test``.
            params: The query parameters (GET).
            body: The JSON body (POST).

        Returns:
            The answer's JSON object (``ok`` is true).

        Raises:
            SlackError: Slack refused the call, or could not be reached.
        """
        resp = SlackClient._send(
            web,
            http_method,
            api_method,
            resend_after_sent=api_method in _READ_ONLY_CALLS,
            failure='Unexpected Slack error',
            params=params,
            body=body,
        )

        status = resp.status_code
        try:
            data = resp.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            data = {}
        if status == 200 and data.get('ok'):
            return data
        raise _map_api_error(data, status, resp.headers)

    # -----------------------------------------------------------------------
    # Operations
    # -----------------------------------------------------------------------

    def check_connection(self) -> Dict[str, Any]:
        """Verify credentials via ``auth.test``.

        Returns:
            Dict with workspace (``team``/``team_id``/``url``) and bot
            identity (``user``/``user_id``/``bot_id``).

        Raises:
            SlackError: Typed error on failure (auth, rate limit, server).
        """
        web = self._require_web('check_connection')
        data = self._call(web, 'POST', '/auth.test')
        return {
            'ok': True,
            'team': data.get('team'),
            'team_id': data.get('team_id'),
            'url': data.get('url'),
            'user': data.get('user'),
            'user_id': data.get('user_id'),
            'bot_id': data.get('bot_id'),
        }

    def message_post(
        self,
        channel: Optional[str] = None,
        text: str = '',
        thread_ts: Optional[str] = None,
        unfurl_links: bool = True,
    ) -> Dict[str, Any]:
        """Post a message via ``chat.postMessage`` (or the webhook).

        Args:
            channel: Channel ID or name. Required in bot mode; ignored in
                webhook mode (the webhook's channel is fixed at creation).
            text: Message text (required, non-empty).
            thread_ts: Parent message ``ts`` to reply in a thread. Ignored in
                webhook mode.
            unfurl_links: Whether Slack should unfurl links (bot mode only).

        Returns:
            Bot mode: dict with ``channel``/``ts`` (and ``thread_ts`` when
            replying in a thread). Webhook mode: dict with a ``note`` stating
            that channel/thread arguments were ignored.

        Raises:
            ValueError: On missing/empty ``text``, ``text`` longer than
                ``MAX_MESSAGE_TEXT_CHARS``, or missing ``channel`` in bot mode.
            SlackError: Typed error on API failure.
        """
        if not isinstance(text, str) or not text.strip():
            raise ValueError('text must not be empty')
        if len(text) > MAX_MESSAGE_TEXT_CHARS:
            raise ValueError(
                f'text exceeds Slack limit of {MAX_MESSAGE_TEXT_CHARS} characters '
                f'({len(text)} given); shorten the message so it posts atomically'
            )

        if self._webhook is not None:
            return self._post_via_webhook(text)

        if not isinstance(channel, str) or not channel.strip():
            raise ValueError('channel is required when using a bot token')
        kwargs: Dict[str, Any] = {'channel': channel.strip(), 'text': text, 'unfurl_links': bool(unfurl_links)}
        if thread_ts is not None and str(thread_ts).strip():
            kwargs['thread_ts'] = str(thread_ts).strip()
        data = self._call(self._web, 'POST', '/chat.postMessage', body=kwargs)
        result = {'ok': True, 'channel': data.get('channel'), 'ts': data.get('ts')}
        message_thread_ts = (data.get('message') or {}).get('thread_ts') or kwargs.get('thread_ts')
        if message_thread_ts:
            result['thread_ts'] = message_thread_ts
        return result

    def _post_via_webhook(self, text: str) -> Dict[str, Any]:
        """Send ``text`` through the configured incoming webhook.

        The request is the one slack_sdk's ``WebhookClient.send(text=...)``
        made: a POST of ``{"text": text}`` as JSON to the webhook URL. Slack
        answers a success with 200 and the body ``ok``; anything else is
        mapped from the status and Slack's one-word body. A redirect is named
        by its status alone, and any other body that is not one of Slack's
        codes is never shown: either can carry the webhook's secret path.
        """
        resp = self._send(
            self._webhook,
            'POST',
            self._webhook_url,
            resend_after_sent=False,
            failure='Slack webhook request failed',
            body={'text': text},
        )

        status = resp.status_code
        body = resp.text
        if status == 429:
            retry_after = _parse_retry_after(resp.headers)
            suffix = f' (retry after {retry_after}s)' if retry_after is not None else ''
            raise SlackRateLimitError(f'Slack rate limit exceeded{suffix}', retry_after=retry_after)
        if status >= 500:
            raise SlackServerError(f'Slack webhook server error (HTTP {status})')
        if 300 <= status < 400:
            # Never followed, and never quoted: a "moved" page can echo the URL it was asked for
            raise SlackBadRequestError(f'Slack webhook error: HTTP {status}')
        if status != 200 or body != 'ok':
            code = _webhook_code(body)
            if code in ('invalid_token', 'forbidden'):
                raise SlackAuthenticationError(
                    f'Slack webhook rejected the request ({code}) — check the webhook URL of the {_CONNECTION_CHOSEN}'
                )
            raise SlackBadRequestError(f'Slack webhook error: {code or f"HTTP {status}"}')
        return {
            'ok': True,
            'note': (
                'webhook mode: channel and thread_ts are ignored — the message '
                'was posted to the channel the webhook was created for'
            ),
        }

    def channels_list(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        """List public channels via ``conversations.list``.

        Cursor pagination is handled internally; at most ``MAX_CHANNELS``
        (1000) channels are returned regardless of ``limit``.

        Args:
            limit: Maximum number of channels to return (1-1000; 200 when
                omitted). Accepts int, whole-number float, or numeric string;
                anything else raises ValueError.

        Returns:
            List of dicts with ``id``/``name``/``is_private``/``is_archived``/
            ``num_members``.

        Raises:
            ValueError: On a non-numeric or below-1 ``limit``.
            SlackError: Typed error on API failure or in webhook mode.
        """
        web = self._require_web('channels_list')
        limit = _coerce_limit(limit, name='limit', cap=MAX_CHANNELS, default=200)

        channels: List[Dict[str, Any]] = []
        cursor = ''
        while len(channels) < limit:
            kwargs: Dict[str, Any] = {'types': 'public_channel', 'limit': min(_PAGE_SIZE, limit - len(channels))}
            if cursor:
                kwargs['cursor'] = cursor
            data = self._call(web, 'GET', '/conversations.list', params=kwargs)
            batch = data.get('channels') or []
            for ch in batch:
                channels.append(_clean_channel(ch))
                if len(channels) >= limit:
                    break
            cursor = str((data.get('response_metadata') or {}).get('next_cursor') or '').strip()
            # An empty page cannot make progress; stop even if a cursor is set.
            if not cursor or not batch:
                break
        return channels

    def channel_history(
        self,
        channel: str,
        limit: Optional[int] = None,
        oldest: Optional[str] = None,
        latest: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """Read recent messages via ``conversations.history``.

        Cursor pagination is handled internally; at most
        ``MAX_HISTORY_MESSAGES`` (200) messages are returned regardless of
        ``limit``. Messages are returned newest first, as Slack delivers them.

        Args:
            channel: Channel ID to read (the bot must be a member).
            limit: Maximum number of messages to return (1-200; 50 when
                omitted). Accepts int, whole-number float, or numeric string;
                anything else raises ValueError.
            oldest: Only include messages after this Slack timestamp.
            latest: Only include messages before this Slack timestamp.

        Returns:
            List of dicts with ``ts``/``user``/``text``, plus ``thread_ts`` for
            threaded messages, ``subtype`` whenever Slack classifies the entry
            and ``bot_id`` whenever a bot posted it.

            ``subtype`` is a classifier, not a noise flag: ``file_share``,
            ``thread_broadcast`` and ``me_message`` are ordinary user messages,
            while ``channel_join``/``channel_leave``/``channel_topic``,
            ``tombstone``, ``pinned_item`` and ``reminder_add`` are system
            entries. That system list is open-ended, so drop entries by naming
            the subtypes you do not want rather than by presence. Match
            ``bot_id`` against the one ``check_connection`` reports to skip
            your own posts -- not the ``bot_message`` subtype, which is absent
            when an app posts under its own bot identity.

        Raises:
            ValueError: On a missing/empty ``channel`` or a non-numeric or
                below-1 ``limit``.
            SlackError: Typed error on API failure or in webhook mode.
        """
        web = self._require_web('channel_history')
        if not isinstance(channel, str) or not channel.strip():
            raise ValueError('channel must not be empty')
        limit = _coerce_limit(limit, name='limit', cap=MAX_HISTORY_MESSAGES, default=50)

        messages: List[Dict[str, Any]] = []
        cursor = ''
        while len(messages) < limit:
            kwargs: Dict[str, Any] = {'channel': channel.strip(), 'limit': limit - len(messages)}
            if oldest is not None:
                kwargs['oldest'] = str(oldest)
            if latest is not None:
                kwargs['latest'] = str(latest)
            if cursor:
                kwargs['cursor'] = cursor
            data = self._call(web, 'GET', '/conversations.history', params=kwargs)
            batch = data.get('messages') or []
            for msg in batch:
                messages.append(_clean_message(msg))
                if len(messages) >= limit:
                    break
            cursor = str((data.get('response_metadata') or {}).get('next_cursor') or '').strip()
            if not data.get('has_more') or not cursor or not batch:
                break
        return messages
