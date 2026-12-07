# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""OpenAI TTS call through the node's connection. Returns MP3 bytes; raises on a non-2xx response."""

from typing import Any

#: The speech endpoint under the connection's URL (the openai type's clientBase is /v1).
_OPENAI_TTS_PATH = '/audio/speech'
_HTTP_TIMEOUT_SEC = 120


def synthesize(client: Any, text: str, model: str, voice: str) -> bytes:
    """POST text/speech to the OpenAI audio endpoint and return MP3 bytes.

    ``client`` is the node's httpx client on its connection at the egress
    proxy, which writes the connection's key into the request: none is sent here.
    """
    payload = {'model': model, 'voice': voice, 'input': text, 'response_format': 'mp3'}
    response = client.post(_OPENAI_TTS_PATH, json=payload, timeout=_HTTP_TIMEOUT_SEC)
    response.raise_for_status()
    return response.content
