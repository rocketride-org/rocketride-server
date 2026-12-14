# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""OpenAI TTS call on the node's client. Returns MP3 bytes; raises on a non-2xx response."""

from typing import Any

import httpx

#: OpenAI's API base.
_OPENAI_API_BASE = 'https://api.openai.com/v1'
#: The speech endpoint under the API base.
_OPENAI_TTS_PATH = '/audio/speech'
_HTTP_TIMEOUT_SEC = 120


def client(api_key: str) -> httpx.Client:
    """The node's httpx client on OpenAI's API, sending the connection's key."""
    # deferred: an engine-path import; a client one caller shares keeps no cookies
    from ai.common.utils import no_cookies
    from ai.common.utils.outbound import httpx_kwargs

    return httpx.Client(
        **httpx_kwargs(),
        cookies=no_cookies(),
        base_url=_OPENAI_API_BASE,
        headers={'Authorization': f'Bearer {api_key}'},
    )


def synthesize(client: Any, text: str, model: str, voice: str) -> bytes:
    """POST text/speech to the OpenAI audio endpoint and return MP3 bytes.

    ``client`` is the node's httpx client from :func:`client`.
    """
    payload = {'model': model, 'voice': voice, 'input': text, 'response_format': 'mp3'}
    response = client.post(_OPENAI_TTS_PATH, json=payload, timeout=_HTTP_TIMEOUT_SEC)
    response.raise_for_status()
    return response.content
