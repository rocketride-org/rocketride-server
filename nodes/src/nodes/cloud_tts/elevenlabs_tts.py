# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""ElevenLabs TTS call through the node's connection. Returns MP3 bytes; raises on a non-2xx response."""

from typing import Any

#: The speech endpoint under the connection's URL (the elevenlabs type has no clientBase).
_ELEVENLABS_TTS_PATH = '/v1/text-to-speech/{voice}'
_HTTP_TIMEOUT_SEC = 120


def synthesize(client: Any, text: str, model: str, voice: str) -> bytes:
    """POST text to the ElevenLabs endpoint (voice in the path) and return MP3 bytes.

    ``client`` is the node's httpx client on its connection at the egress
    proxy, which writes the connection's key into the request: none is sent here.
    """
    path = _ELEVENLABS_TTS_PATH.format(voice=voice)
    payload = {'text': text, 'model_id': model}
    headers = {'Accept': 'audio/mpeg'}
    response = client.post(path, json=payload, headers=headers, timeout=_HTTP_TIMEOUT_SEC)
    response.raise_for_status()
    return response.content
