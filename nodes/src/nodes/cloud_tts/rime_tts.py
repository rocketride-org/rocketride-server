# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Rime TTS call on the node's client. Returns MP3 bytes; raises on a non-2xx response."""

from typing import Any

import httpx

#: Rime's API base.
_RIME_API_BASE = 'https://users.rime.ai'
#: The speech endpoint under the API base.
_RIME_TTS_PATH = '/v1/rime-tts'
_HTTP_TIMEOUT_SEC = 120


def client(api_key: str) -> httpx.Client:
    """The node's httpx client on Rime's API, sending the connection's key."""
    # deferred: an engine-path import; a client one caller shares keeps no cookies
    from ai.common.utils import no_cookies
    from ai.common.utils.outbound import httpx_kwargs

    return httpx.Client(
        **httpx_kwargs(), cookies=no_cookies(), base_url=_RIME_API_BASE, headers={'Authorization': f'Bearer {api_key}'}
    )


def synthesize(client: Any, text: str, model: str, voice: str) -> bytes:
    """POST text to the Rime endpoint and return MP3 bytes.

    ``voice`` is the Rime speaker and ``model`` the Rime ``modelId``; Rime
    speakers are model-specific, so the caller must pass a speaker valid for the
    model. Output format is selected by the ``Accept`` header (Rime has no body
    format field), so this always requests MP3. ``client`` is the node's httpx
    client from :func:`client`.
    """
    payload = {'text': text, 'speaker': voice, 'modelId': model}
    headers = {'Accept': 'audio/mpeg'}
    response = client.post(_RIME_TTS_PATH, json=payload, headers=headers, timeout=_HTTP_TIMEOUT_SEC)
    response.raise_for_status()
    return response.content
