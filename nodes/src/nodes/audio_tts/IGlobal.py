# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Global handler for the Kokoro text-to-speech node.

The voice is a per-call parameter. A Kokoro pipeline is built for one
language (the first letter of the voice) and takes the voice per synthesis,
so the control keeps one ``Kokoro`` facade (``ai.common.models``) per
language a call has asked for. The facade is the model server's client for
that language's loader, or, with no model server, the process's one copy of
that language's pipeline, shared with every other control
(``ai.common.models.shared``). The voice list names nine languages, which
bounds the map.
"""

import os
import tempfile
import threading
from typing import Any, Dict

from rocketlib import IGlobalBase
from ai.common.models import Kokoro
from ai.common.models.base import get_model_server_address


_KOKORO_REPO_ID = 'hexgrad/Kokoro-82M'
_WAV_MIME = 'audio/wav'


class IGlobal(IGlobalBase):
    """Kokoro-only TTS node global state: one ``Kokoro`` facade per language a call has asked for."""

    def beginGlobal(self):
        """Prepare the per-language facades, built on first use.

        Without a model server the local requirements are installed here, once;
        with one, the heavy local dependency install is skipped.
        """
        self._lock = threading.Lock()
        self._engines: Dict[str, Kokoro] = {}
        self._build_locks: Dict[str, threading.Lock] = {}

        if not get_model_server_address():
            from depends import depends  # type: ignore

            depends(os.path.join(os.path.dirname(os.path.realpath(__file__)), 'requirements.txt'))

    def _build_lock(self, lang: str) -> threading.Lock:
        """
        The lock one language's facade is built under.

        ``self._lock`` guards only the maps; a build runs under its own
        language's lock, so a call for a language already built never waits on
        another language's load (a remote load retries for minutes).
        """
        with self._lock:
            return self._build_locks.setdefault(lang, threading.Lock())

    def _engine_for(self, lang: str) -> Kokoro:
        """
        The ``Kokoro`` facade of one language, built on first use.

        A facade whose load fails closes its own connection and is never
        cached, so the next call tries again.

        Args:
            lang: The Kokoro language code (the first letter of the voice).

        Returns:
            The facade; the voice is passed per synthesis.
        """
        with self._lock:
            engine = self._engines.get(lang)
        if engine is not None:
            return engine
        with self._build_lock(lang):
            # Another call for this language may have built it while we waited
            with self._lock:
                engine = self._engines.get(lang)
            if engine is None:
                engine = Kokoro(lang_code=lang, repo_id=_KOKORO_REPO_ID)
                with self._lock:
                    self._engines[lang] = engine
            return engine

    def synthesize(self, text: str, voice: str) -> Dict[str, Any]:
        """Synthesise ``text`` in one call's voice to a temporary WAV file and return its path.

        Writes a freshly-allocated file under the system temp dir and returns
        ``{'path': <abs path>, 'mime_type': 'audio/wav'}``. The caller owns the
        file and is responsible for deleting it once the bytes have been
        streamed. On any synthesis error the temp file is removed before the
        exception propagates so there are no orphans on disk.

        Args:
            text: The text to speak.
            voice: The call's Kokoro voice (one of the schema's); its first letter is the language.

        Returns:
            The temp file's path and MIME type.
        """
        fd, out_path = tempfile.mkstemp(prefix='tts_', suffix='.wav')
        os.close(fd)
        try:
            wav_bytes = self._engine_for(voice[0]).synthesize(text, voice, speed=1)
            with open(out_path, 'wb') as f:
                f.write(wav_bytes)
            return {'path': out_path, 'mime_type': _WAV_MIME}
        except Exception:
            try:
                os.remove(out_path)
            except OSError:
                pass
            raise

    def endGlobal(self):
        """Disconnect every facade: a local one releases its shared pipeline, a remote one closes its connection."""
        engines, self._engines = getattr(self, '_engines', None) or {}, {}
        self._build_locks = {}
        for engine in engines.values():
            try:
                engine.disconnect()
            except Exception:
                pass
        self._lock = None
