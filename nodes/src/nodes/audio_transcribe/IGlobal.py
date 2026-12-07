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

from types import SimpleNamespace
from typing import Any, List

import numpy as np
from rocketlib import IGlobalBase, debug
from ai.common.models import Whisper


class IGlobal(IGlobalBase):
    """
    Global configuration and setup for transcription using the model server.

    Uses ai.common.models.Whisper, which routes to the model server when
    --modelserver is set, otherwise runs locally with faster-whisper.
    """

    def transcribe(self, audio: Any, settings: Any) -> List[SimpleNamespace]:
        """
        Transcribe the given audio using the Whisper model, decoding by one call's settings.

        Args:
            audio: PCM int16 bytes (16 kHz mono), or numpy float32 array in [-1, 1].
            settings: The call's settings: language, beam_size, vad_filter and the four VAD values.

        Returns:
            List of segment-like objects with .text, .start, .end for downstream use.
        """
        audio_bytes = self._audio_to_pcm_bytes(audio)
        if not audio_bytes:
            return []

        vad_parameters = {
            'threshold': settings.vad_threshold,
            'min_silence_duration_ms': settings.vad_min_silence_duration_ms,
            'speech_pad_ms': settings.vad_speech_pad_ms,
        }
        # 0 = no limit: upstream's default is inf, which JSON cannot express, so omit the
        # key. This key only — threshold=0 and speech_pad_ms=0 are real values.
        if settings.vad_max_speech_duration_s:
            vad_parameters['max_speech_duration_s'] = settings.vad_max_speech_duration_s

        # The language and the decode values travel with the request; they are not part of
        # the loaded model's identity (one model serves every call)
        with self.transcribe_lock:
            result = self._whisper.transcribe(
                audio_bytes,
                beam_size=settings.beam_size,
                vad_filter=settings.vad_filter,
                vad_parameters=vad_parameters,
                language=settings.language,
            )

        segments = result.get('$segments') or []
        return [
            SimpleNamespace(text=s.get('text', ''), start=s.get('start', 0.0), end=s.get('end', 0.0)) for s in segments
        ]

    def _audio_to_pcm_bytes(self, audio: Any) -> bytes:
        """Convert audio (bytes or float32 numpy) to PCM int16 bytes (16 kHz mono)."""
        if isinstance(audio, bytes):
            return audio
        if isinstance(audio, (list, tuple)):
            return bytes(audio)
        try:
            if hasattr(audio, 'tobytes'):
                # numpy array
                arr = np.asarray(audio, dtype=np.float32)
                arr = np.clip(arr, -1.0, 1.0)
                int16_arr = (arr * 32767).astype(np.int16)
                return int16_arr.tobytes()
        except Exception:
            pass
        return b''

    def beginGlobal(self):
        """
        Initialize the global state.

        - Loading the Whisper model via ai.common.models (model server or local) for the
          control's model and precision; the language and the decode values are each call's
        - Preparing the transcription guard: the model's own lock in-process, a no-op with --modelserver
        """
        # The resolved config: defaults applied and every value validated
        # against its declared type, so nothing is cast or defaulted here
        config = self.config

        self.model_name = config.model
        compute_type = config.compute_type

        # ai.common.models.Whisper: uses model server if --modelserver set, else local
        self._whisper = Whisper(
            self.model_name,
            output_fields=['$text', '$segments'],
            compute_type=compute_type,
        )

        # Local inference serializes on the model's own lock: one in-process copy with one
        # CTranslate2 worker serves every control naming it (ai.common.models.shared;
        # WhisperLoader holds a per-model lock as well). With --modelserver the transcription
        # runs in the model server, so the facade's lock is a no-op: a node-side lock held across
        # the round trip would only hold the task to one request in flight.
        self.transcribe_lock = self._whisper.lock

        debug(f'    Audio transcribe: model={self.model_name}, compute_type={compute_type}')

    def endGlobal(self):
        """Clean up global state."""
        if getattr(self, '_whisper', None) and hasattr(self._whisper, 'disconnect'):
            try:
                self._whisper.disconnect()
            except Exception:
                pass
        self._whisper = None
