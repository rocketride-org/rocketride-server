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
from typing import Any, Dict, Optional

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
        raise ValueError(f"{title}: no API key: set the node's API key.")
    return api_key


def first_use_sentence(title: str, error: BaseException) -> Optional[str]:
    """Classify a failed ADE call into the one sentence the person is shown, or None.

    Save time no longer calls ADE, so the first parse or extract is where a key
    ADE refuses or a host it cannot reach shows. The classification is fixed and
    names the node's field to fix; the SDK's own text stays in the job log and on
    the raised error's cause. The SDK's error classes are looked up by name, so a
    release that lacks one classifies nothing under it rather than failing.

    Args:
        title: The node's title, which starts the sentence.
        error: What the ADE call raised.

    Returns:
        Optional[str]: The sentence, or None when the error is none of these cases.
    """
    try:
        import landingai_ade
    except ImportError:
        return None

    def sdk_class(name: str) -> Optional[type]:
        found = getattr(landingai_ade, name, None)
        return found if isinstance(found, type) and issubclass(found, BaseException) else None

    # 401 (unknown key) and 403 (a key without the right to call) both mean the key
    refused = tuple(c for c in (sdk_class('AuthenticationError'), sdk_class('PermissionDeniedError')) if c)
    timeout = sdk_class('APITimeoutError')
    connection = sdk_class('APIConnectionError')

    if refused and isinstance(error, refused):
        return f"{title}: Landing.ai refused the key: check the node's API key"
    # The timeout class is a connection error too, so it is tested first
    if timeout is not None and isinstance(error, timeout):
        return f"{title}: could not reach Landing.ai (timed out): check the node's Region"
    if connection is not None and isinstance(error, connection):
        return f"{title}: could not reach Landing.ai (unreachable): check the node's Region"
    return None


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
