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

"""Shared helpers for the Landing.ai ADE sub-nodes (parse, extract)."""

import json
import re
import ssl
from typing import Any, Dict, Optional, Tuple

from ai.common.utils import decode_data_url

_MAX_SCHEMA_BYTES = 2 * 1024 * 1024


def ensure_dependencies() -> None:
    """Install the shared landing_ai dependencies (requirements.txt sits next to this module)."""
    from depends import load_depends

    load_depends(__file__)


def resolve_api_key(config: Dict[str, Any]) -> Optional[str]:
    """Return the config api_key, stripped, or None when it is blank.

    The key arrives through the node config (a ${ROCKETRIDE_*} reference resolved
    per call); there is no process-environment fallback.
    """
    return (config.get('api_key') or '').strip() or None


def build_client(api_key: Optional[str], environment: Optional[str] = None):
    """Build a fresh ``LandingAIADE`` client (one per call for concurrency safety)."""
    if not api_key:
        raise ValueError('Landing.ai: no API key configured')

    from landingai_ade import LandingAIADE

    kwargs: Dict[str, Any] = {'apikey': api_key}
    if environment:
        kwargs['environment'] = environment
    return LandingAIADE(**kwargs)


def require_api_key(config: Dict[str, Any], title: str) -> str:
    """Return the config api_key, or refuse a node that has none before any client is built.

    The schema refuses an empty key; this catches the one it lets through (only
    whitespace), so the SDK constructor is never handed a blank key.

    Args:
        config: The node's resolved config.
        title: The node's title, which starts the message.

    Returns:
        str: The key, stripped.

    Raises:
        ValueError: The key is blank.
    """
    api_key = resolve_api_key(config)
    if not api_key:
        raise ValueError(no_api_key_sentence(title))
    return api_key


def no_api_key_sentence(title: str) -> str:
    """The sentence for a node with no API key, at save (a warning) and at start (refused).

    Args:
        title: The node's title, which starts the sentence.

    Returns:
        str: The sentence; it names the node's field and never an environment variable.
    """
    return f"{title}: no API key: set the node's API key."


#: What a sentence ends with when Landing.ai gave no words of its own, or its words are not shown (a 5xx).
_SEE_THE_LOG = 'the run log holds its message'

#: The most of Landing.ai's raw text the sanitizer is given, so a huge error page costs little to scan.
_RAW_SCAN_LIMIT = 4000

#: The prefix the SDK puts on a status error's message (landingai_ade/_base_client.py:518, "Error code: 422 - {...}").
_SDK_PREFIX = re.compile(r'^Error code: \d{3}(?: - )?')


def _provider_words(error: BaseException) -> str:
    """Landing.ai's own message on a status error: one line, at most 300 characters, no URL, host or key.

    The SDK keeps the answer's parsed JSON as ``body`` (landingai_ade/_exceptions.py:27,
    _base_client.py:517); its ``message``, ``detail`` (a string, or a list of
    ``{'msg': ...}`` items as a 422 gives) or ``error`` is read, else the error's
    message without the SDK's ``Error code: NNN - `` prefix. The text goes through
    the egress sanitizer (``ai.common.egress_chat.sanitize_provider_message``), the
    one every converted chat node's sentence uses.

    Args:
        error: The SDK's ``APIStatusError``.

    Returns:
        str: The sanitized message; empty when there is none.
    """
    # Imported here: the egress module pulls in the egress client, which the validators never need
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
    if len(text) > _RAW_SCAN_LIMIT:
        # A key the cut splits would fall under the sanitizer's 24-character rule and show its head
        text = re.sub(r'[A-Za-z0-9_\-*]+$', '', text[:_RAW_SCAN_LIMIT])
    return sanitize_provider_message(text)


def _caused_by_tls(error: BaseException) -> bool:
    """Whether a TLS handshake or certificate failure lies anywhere in an error's chain.

    Args:
        error: The connection error.

    Returns:
        bool: True when an ``ssl.SSLError`` caused it.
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
    """Classify a failed ADE call: the fixed classification a log line names, and the sentence the person is shown.

    Save time no longer calls ADE, so the first parse or extract is where a key
    ADE refuses, a host it cannot reach, or any other answer of its shows. The
    SDK's classes (landingai_ade/_exceptions.py: APIStatusError :55,
    APIConnectionError :67, APITimeoutError :72, AuthenticationError :81,
    PermissionDeniedError :85, RateLimitError :101; the status of every other
    answer is the error's ``status_code``, _client.py:874-904) give:

    - 401: Landing.ai refused the key (its words are never shown: a body can
      echo the key); 403: the same, with Landing.ai's words, sanitized (a plan,
      a region or a suspended account is the reason a person needs);
    - a timeout, or a connection that failed (TLS refused, or unreachable);
    - 429: a rate limit, with Landing.ai's words when it gave any;
    - any other 4xx: its status and Landing.ai's words, sanitized;
    - a 5xx: its status, and the run log for the words.

    The SDK's own text stays in the debug log and on the raised error's cause.
    The classes are looked up by name, so a release that lacks one classifies
    nothing under it rather than failing.

    Args:
        title: The node's title, which starts the sentence.
        error: What the ADE call raised.

    Returns:
        Optional[Tuple[str, str]]: The classification and the sentence, or None
        when the error is not an ADE answer or connection failure.
    """
    try:
        import landingai_ade
    except ImportError:
        return None

    def sdk_class(name: str) -> Optional[type]:
        found = getattr(landingai_ade, name, None)
        return found if isinstance(found, type) and issubclass(found, BaseException) else None

    def isa(*names: str) -> bool:
        classes = tuple(c for c in (sdk_class(name) for name in names) if c)
        return bool(classes) and isinstance(error, classes)

    status = getattr(error, 'status_code', None) if isa('APIStatusError') else None

    # 401 (unknown key) and 403 (a key without the right to call) both mean the key. A 403 says why (a plan, a
    # region, a suspended account), so its words are shown, sanitized (masked keys included); a 401's never are
    if isa('AuthenticationError') or status == 401:
        return 'key refused', f"{title}: Landing.ai refused the key: check the node's API key"
    if isa('PermissionDeniedError') or status == 403:
        said = _provider_words(error)
        return 'key refused', f"{title}: Landing.ai refused the key: check the node's API key" + (
            f' ({said})' if said else ''
        )
    # The timeout class is a connection error too, so it is tested first
    if isa('APITimeoutError'):
        return 'timed out', f"{title}: could not reach Landing.ai (timed out): check the node's Region"
    if isa('APIConnectionError'):
        reason = 'TLS refused' if _caused_by_tls(error) else 'unreachable'
        return reason, f"{title}: could not reach Landing.ai ({reason}): check the node's Region"
    if not isinstance(status, int):
        return None
    if isa('RateLimitError') or status == 429:
        said = _provider_words(error)
        return 'rate limit', f'{title}: Landing.ai is limiting requests (rate limit): {said or "try again later"}'
    # A 5xx body is the provider's internals, not a reason the person can act on
    said = _provider_words(error) if status < 500 else ''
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
