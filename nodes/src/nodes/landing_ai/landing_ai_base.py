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
Shared helpers for the Landing.ai ADE sub-nodes (parse, extract).

Both nodes declare the one ``landing_ai`` credential and hold no key: the
connection a level chose for the node holds the key and the region (US
production or EU eu-west-1), and the ADE client is aimed at that connection's
URL at the egress proxy with a placeholder key, sending through the httpx
client the node's ``beginGlobal`` built (``ai.egress.sdk.sdk_http_client``).
The proxy writes the connection's key into each request.
"""

import json
import re
import ssl
from typing import Any, Dict, Optional, Tuple

import httpx

from ai.common.utils import decode_data_url
from ai.egress.client import PLACEHOLDER_KEY, Credential, proxy_refusal

_MAX_SCHEMA_BYTES = 2 * 1024 * 1024

#: Each request's timeout: landingai-ade 1.18.1's own default (_constants.py DEFAULT_TIMEOUT), eight minutes
#: with five seconds to connect. Passed explicitly: with an injected httpx client the SDK would otherwise take
#: that client's timeout only when it differs from httpx's own default (_base_client.py SyncAPIClient.__init__).
REQUEST_TIMEOUT = httpx.Timeout(timeout=480, connect=5.0)

#: Retries on a connection error, 408, 409, 429 or 5xx: the SDK's own default (_constants.py DEFAULT_MAX_RETRIES).
MAX_RETRIES = 2

#: Where a refused key or an unreachable Landing.ai is fixed: the key and the region are the connection's.
CONNECTION_FIX = 'check the connection chosen for this node in Agent Connections'

#: What a sentence ends with when Landing.ai gave no words of its own, or its words are not shown (a 5xx).
_SEE_THE_LOG = 'the run log holds its message'


#: The prefix the SDK puts on a status error's message (landingai_ade/_base_client.py:518, "Error code: 422 - {...}").
_SDK_PREFIX = re.compile(r'^Error code: \d{3}(?: - )?')


def ensure_dependencies() -> None:
    """Install the shared landing_ai dependencies (requirements.txt sits next to this module)."""
    from depends import load_depends

    load_depends(__file__)


def build_client(credential: Credential, http_client: httpx.Client) -> Any:
    """
    Build a fresh ``LandingAIADE`` client on the node's connection (one per call, for concurrency safety).

    Every argument the client would otherwise take from the engine's
    environment is passed (landingai-ade 1.18.1, _client.py
    ``LandingAIADE.__init__``): the placeholder key beats
    ``VISION_AGENT_API_KEY``; the connection's URL as ``base_url`` beats
    ``LANDINGAI_ADE_BASE_URL`` and the ``environment`` map; the same URL as
    ``v2_base_url`` beats ``LANDINGAI_ADE_V2_BASE_URL`` (the node makes no v2
    call); and ``environment=None`` skips ``LANDINGAI_ADE_ENVIRONMENT``, which
    with a ``base_url`` given chooses nothing anyway. The region is the
    connection's: the proxy sends to its host. (The package's import reads
    ``LANDINGAI_ADE_LOG`` and ``DEFER_PYDANTIC_BUILD``, which set its logging
    and model building, never where a request goes or what it carries.)

    Args:
        credential: The node's connection at the proxy (``self.server.credential()``).
        http_client: The control's httpx client carrying the proxy's hooks, shared by every call's client.

    Returns:
        The ``landingai_ade.LandingAIADE`` client.
    """
    from landingai_ade import LandingAIADE

    return LandingAIADE(
        apikey=PLACEHOLDER_KEY,
        environment=None,
        base_url=credential.url,
        v2_base_url=credential.url,
        timeout=REQUEST_TIMEOUT,
        max_retries=MAX_RETRIES,
        http_client=http_client,
    )


def _provider_words(error: BaseException) -> str:
    """
    Landing.ai's own message on a status error: one line, at most 300 characters, no URL, host or key.

    The SDK keeps the answer's parsed JSON as ``body`` (landingai_ade/_exceptions.py:27,
    _base_client.py:517); its ``message``, ``detail`` (a string, or a list of
    ``{'msg': ...}`` items as a 422 gives) or ``error`` is read, else the error's
    message without the SDK's ``Error code: NNN - `` prefix. The text goes through
    the egress sanitizer (``ai.common.egress_chat.sanitize_provider_message``), the
    one every converted chat node's sentence uses.

    Args:
        error: The SDK's ``APIStatusError``.

    Returns:
        The sanitized message; empty when there is none.
    """
    # Imported here: the egress chat module also loads ai.egress.sdk, which the validators (they import this
    # module) never need
    from ai.common.egress_chat import sanitize_provider_message

    body = getattr(error, 'body', None)
    text = ''
    if isinstance(body, dict):
        for key in ('message', 'detail', 'error'):
            value = body.get(key)
            if isinstance(value, dict):
                value = value.get('message') or value.get('msg')
            elif isinstance(value, list):
                value = '; '.join(str(item.get('msg', '')) for item in value if isinstance(item, dict))
            if isinstance(value, str) and value.strip():
                text = value
                break
    elif isinstance(body, str):
        text = body
    if not text.strip():
        text = _SDK_PREFIX.sub('', str(getattr(error, 'message', '') or ''), count=1)
    # The sanitizer bounds its own input (a key split by its cut is dropped whole)
    return sanitize_provider_message(text)


def _caused_by_tls(error: BaseException) -> bool:
    """
    Whether a TLS handshake or certificate failure lies anywhere in an error's chain.

    Follows ``__cause__``, else ``__context__``, and stops at an error it has
    already seen, so a chain that loops back on itself ends.

    Args:
        error: The connection error.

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


def first_use_failure(title: str, error: BaseException) -> Optional[Tuple[str, str]]:
    """
    Classify a failed ADE call: the fixed classification a log line names, and the sentence the person is shown.

    Save time never calls ADE, so the first parse or extract is where the
    egress proxy's refusal, a key ADE refuses, a Landing.ai it cannot reach, or
    any other answer of ADE's shows. The SDK's classes (landingai-ade 1.18.1,
    _exceptions.py: APIStatusError :55, APIConnectionError :67,
    APITimeoutError :72, AuthenticationError :81, PermissionDeniedError :85,
    RateLimitError :101, which is always a 429; the status of every other
    answer is the error's ``status_code``, _client.py:874-904) give, in order:

    - the egress proxy's own refusal (``ai.egress.client.proxy_refusal``), in
      the proxy's words: the connection's type and what was refused, never a
      value;
    - 401: Landing.ai refused the key (its words are never shown: a body can
      echo the key); 403: the same, with Landing.ai's words, sanitized (a plan,
      a region or a suspended account is the reason a person needs);
    - a timeout, or a connection that failed (TLS refused, or unreachable);
    - 429: a rate limit, with Landing.ai's words when it gave any;
    - any other answer, a 5xx included: its status and Landing.ai's words,
      sanitized, or the run log for them when it gave none.

    A refused key and an unreachable Landing.ai name the connection as the
    place to fix it, since the key and the region are the connection's. No
    host, URL or key is in a sentence: the SDK's own text stays in the debug
    log and on the raised error's cause.

    Args:
        title: The node's title, which starts the sentence.
        error: What the ADE call raised.

    Returns:
        The classification and the sentence, or None when the error is not an
        ADE answer or connection failure.
    """
    try:
        from landingai_ade import (
            APIConnectionError,
            APIStatusError,
            APITimeoutError,
            AuthenticationError,
            PermissionDeniedError,
        )
    except ImportError:
        # A landingai_ade without these five classifies nothing; the pinned 1.18.1
        # and the project's test mock (nodes/test/mocks/landingai_ade) have them all
        return None

    answered = isinstance(error, APIStatusError)
    status = getattr(error, 'status_code', None) if answered else None

    # The proxy's own refusal (no connection grant, a rule) is not Landing.ai's: its sentence is safe to show
    refused = proxy_refusal(getattr(error, 'response', None)) if answered else None
    if refused:
        return 'proxy refused', f'{title}: {refused}'
    # 401 (unknown key) and 403 (a key without the right to call) both mean the key. A 403 says why (a plan, a
    # region, a suspended account), so its words are shown, sanitized (masked keys included); a 401's never are
    if isinstance(error, AuthenticationError) or status == 401:
        return 'key refused', f'{title}: Landing.ai refused the key: {CONNECTION_FIX}'
    if isinstance(error, PermissionDeniedError) or status == 403:
        said = _provider_words(error)
        return 'key refused', f'{title}: Landing.ai refused the key: {CONNECTION_FIX}' + (f' ({said})' if said else '')
    # The timeout class is a connection error too, so it is tested first
    if isinstance(error, APITimeoutError):
        return 'timed out', f'{title}: could not reach Landing.ai (timed out): {CONNECTION_FIX}'
    if isinstance(error, APIConnectionError):
        reason = 'TLS refused' if _caused_by_tls(error) else 'unreachable'
        return reason, f'{title}: could not reach Landing.ai ({reason}): {CONNECTION_FIX}'
    if not isinstance(status, int):
        return None
    # The SDK's RateLimitError is its 429, so the status alone tells it
    if status == 429:
        said = _provider_words(error)
        return 'rate limit', f'{title}: Landing.ai is limiting requests (rate limit): {said or "try again later"}'
    # Every other answer, a 5xx included, shows its status and Landing.ai's words, sanitized (a 503 can say when
    # maintenance ends); the run log is named only when it gave none
    said = _provider_words(error)
    return f'HTTP {status}', f'{title}: Landing.ai answered with an error (HTTP {status}): {said or _SEE_THE_LOG}'


def load_schema_from_data_url(value: str) -> Dict[str, Any]:
    """Decode an uploaded JSON Schema data-url into a dict.

    Normalizes every unusable upload (missing, undecodable, oversized, malformed,
    or not a JSON object) into a single ``ValueError`` so callers guard one type.
    The schema content is treated as opaque — it is only re-serialized and sent to
    ADE, never read for field values or written to disk.
    """
    if not value:
        raise ValueError('Landing.ai Extract: no extraction schema uploaded')

    try:
        raw, _mime = decode_data_url(value)
    except Exception as e:  # noqa: BLE001 — bad base64/data-url -> uniform ValueError
        raise ValueError(f'Landing.ai Extract: could not decode the uploaded schema: {e}')

    if len(raw) > _MAX_SCHEMA_BYTES:
        raise ValueError(f'Landing.ai Extract: uploaded schema is too large ({len(raw)} bytes > {_MAX_SCHEMA_BYTES})')

    try:
        # RecursionError guards against pathologically nested JSON that slips under the size cap.
        schema = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as e:
        raise ValueError(f'Landing.ai Extract: uploaded schema is not valid JSON: {e}')

    if not isinstance(schema, dict):
        raise ValueError('Landing.ai Extract: extraction schema must be a JSON object')
    return schema
