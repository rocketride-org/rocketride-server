# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""ElevenLabs TTS call on the node's client. Returns MP3 bytes; raises on a non-2xx response."""

from typing import Any

import httpx

#: ElevenLabs' API base.
_ELEVENLABS_API_BASE = 'https://api.elevenlabs.io'
#: The speech endpoint under the API base.
_ELEVENLABS_TTS_PATH = '/v1/text-to-speech/{voice}'
_HTTP_TIMEOUT_SEC = 120


def client(api_key: str) -> httpx.Client:
    """The node's httpx client on ElevenLabs' API, sending the connection's key."""
    # deferred: an engine-path import; a client one caller shares keeps no cookies
    from ai.common.utils import no_cookies
    from ai.common.utils.outbound import httpx_kwargs

    return httpx.Client(
        **httpx_kwargs(), cookies=no_cookies(), base_url=_ELEVENLABS_API_BASE, headers={'xi-api-key': api_key}
    )


def synthesize(client: Any, text: str, model: str, voice: str) -> bytes:
    """POST text to the ElevenLabs endpoint (voice in the path) and return MP3 bytes.

    ``client`` is the node's httpx client from :func:`client`.
    """
    path = _ELEVENLABS_TTS_PATH.format(voice=voice)
    payload = {'text': text, 'model_id': model}
    headers = {'Accept': 'audio/mpeg'}
    response = client.post(path, json=payload, headers=headers, timeout=_HTTP_TIMEOUT_SEC)
    response.raise_for_status()
    return response.content
