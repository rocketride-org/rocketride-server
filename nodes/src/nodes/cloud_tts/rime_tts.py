# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Rime TTS call through the node's connection. Returns MP3 bytes; raises on a non-2xx response."""

from typing import Any

#: The speech endpoint under the connection's URL (the rime type has no clientBase).
_RIME_TTS_PATH = '/v1/rime-tts'
_HTTP_TIMEOUT_SEC = 120


def synthesize(client: Any, text: str, model: str, voice: str) -> bytes:
    """POST text to the Rime endpoint and return MP3 bytes.

    ``voice`` is the Rime speaker and ``model`` the Rime ``modelId``; Rime
    speakers are model-specific, so the caller must pass a speaker valid for the
    model. Output format is selected by the ``Accept`` header (Rime has no body
    format field), so this always requests MP3. ``client`` is the node's httpx
    client on its connection at the egress proxy, which writes the
    connection's key into the request: none is sent here.
    """
    payload = {'text': text, 'speaker': voice, 'modelId': model}
    headers = {'Accept': 'audio/mpeg'}
    response = client.post(_RIME_TTS_PATH, json=payload, headers=headers, timeout=_HTTP_TIMEOUT_SEC)
    response.raise_for_status()
    return response.content
