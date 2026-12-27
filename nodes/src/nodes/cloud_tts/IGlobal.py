# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Global state for the cloud TTS node: one shared engine, vendor resolved from logicalType."""

import os
from typing import Any, Tuple

from rocketlib import IGlobalBase

from . import elevenlabs_tts, openai_tts, rime_tts

_MP3_MIME = 'audio/mpeg'

# One entry per cloud TTS vendor. The key is matched (substring) against the node
# logicalType to pick the vendor, and is the vendor's credential type in its
# services.*.json. Add a vendor by adding an entry here plus its
# <vendor>_tts module (client(api_key) and synthesize(client, text, model, voice) -> bytes).
# The model and voice defaults are the vendor's services.*.json schema.
_ENGINES = {
    'openai': {
        'client': openai_tts.client,
        'synthesize': openai_tts.synthesize,
        'label': 'OpenAI TTS',
    },
    'elevenlabs': {
        'client': elevenlabs_tts.client,
        'synthesize': elevenlabs_tts.synthesize,
        'label': 'ElevenLabs',
    },
    # Rime speakers are model-specific; services.tts_rime.json carries one
    # speaker enum per model branch, every one resolving to the `voice` key.
    'rime': {
        'client': rime_tts.client,
        'synthesize': rime_tts.synthesize,
        'label': 'Rime',
    },
}


#: Vendor cap on the text of ONE request, in characters. The vendor answers a
#: 400 when it is exceeded, and the body does not survive raise_for_status, so
#: the caller would otherwise get a bare "400 Client Error" with nothing to act
#: on. None means the vendor documents no cap.
#:
#: A model id keys a cap of its own; None keys the vendor's cap for every other
#: model. Rime's is four to five times lower than the others, which is how a
#: pipeline that worked on OpenAI breaks by switching vendor.
_INPUT_LIMITS = {
    'openai': {None: 4096},
    'elevenlabs': {None: 5000},
    'rime': {None: 1000},
}


def _input_limit(engine: str, model: str) -> Any:
    """The character cap for this vendor/model pair, or None when uncapped."""
    limits = _INPUT_LIMITS.get(engine) or {}
    return limits[model] if model in limits else limits.get(None)


def _resolve_engine(logical_type: Any) -> str:
    """Pick the vendor whose id appears in the node logicalType.

    Longest id first so a vendor id that is a substring of another still resolves
    to the most specific match.
    """
    lt = str(logical_type).lower()
    for engine in sorted(_ENGINES, key=len, reverse=True):
        if engine in lt:
            return engine
    raise Exception(f'Unknown cloud TTS engine for logicalType: {logical_type}')


class IGlobal(IGlobalBase):
    """Cloud TTS node global state.

    Holds the resolved vendor, the node's connection and the control's HTTP
    client, nothing else: the model and the voice are per-call parameters the
    instance reads from its settings and hands to ``synthesize``, which speaks
    only a model the connection allows. ``synthesize`` is safe to call
    repeatedly.

    The node fetches its key when the pipeline starts.
    """

    _engine: str
    _client: Any = None
    _connection: Any = None

    def beginGlobal(self):
        """Resolve the vendor from the logicalType, fetch its connection and build the client from its key."""
        self._engine = _resolve_engine(self.config.node.provider)

        from depends import depends  # type: ignore

        depends(os.path.join(os.path.dirname(os.path.realpath(__file__)), 'requirements.txt'))

        # Each vendor's credential type is its engine id (openai, elevenlabs, rime). The connection is kept:
        # every call's model is checked against the models it allows
        creds = self.server.credentials(self._engine)
        self._connection = creds
        self._client = _ENGINES[self._engine]['client'](creds.fields['apikey'])

    def synthesize(self, text: str, model: str, voice: str) -> Tuple[bytes, str]:
        """Synthesise ``text`` and return ``(mp3_bytes, mime_type)``.

        The cloud vendors return the whole clip in one response, so the bytes are
        handed straight to the caller — no temp file round-trip.

        Args:
            text: The text of one request.
            model: This call's vendor model (``settings.model``).
            voice: This call's voice or speaker (``settings.voice``).

        Returns:
            The MP3 bytes and their MIME type.

        Raises:
            CredentialRefused: The node's connection does not allow the model (code ``not_allowed``).
        """
        # The model is one the node's connection allows, or nothing is sent
        self._connection.require('model', model)

        label = _ENGINES[self._engine]['label']
        limit = _input_limit(self._engine, model)
        if limit is not None and len(text) > limit:
            # Caught here rather than at the vendor: the 400 that comes back
            # says nothing about length, so name the way out too.
            raise Exception(
                f'{label} accepts {limit} characters per request and this record has {len(text)}. '
                'Split the text upstream (a chunker node) before this one.'
            )

        synth = _ENGINES[self._engine]['synthesize']
        audio = synth(self._client, text, model, voice)
        if not audio:
            # A 200 with an empty body would otherwise become a zero-byte clip.
            raise Exception(f'{label} returned no audio for the request')
        return audio, _MP3_MIME

    def endGlobal(self):
        """Close the control's HTTP client and let it go."""
        client, self._client, self._connection = self._client, None, None
        if client is not None:
            client.close()
