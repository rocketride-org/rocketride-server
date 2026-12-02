# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

import os
import wave
from typing import Optional

from rocketlib import IInstanceBase, AVI_ACTION, warning
from ai.web.metrics import metrics
from .IGlobal import IGlobal


def _wav_seconds(path: str) -> float:
    """
    The length of a WAV file in seconds, from its header; 0.0 when the header cannot be read.

    Both synthesis paths write a WAV (the local pipeline's, or the model
    server's bytes), so the header is the produced audio's own length.
    """
    try:
        with wave.open(path, 'rb') as wav:
            rate = wav.getframerate()
            return wav.getnframes() / rate if rate else 0.0
    except (wave.Error, EOFError, OSError):
        return 0.0


class IInstance(IInstanceBase):
    IGlobal: IGlobal

    def writeDocuments(self, documents):
        docs = documents if isinstance(documents, list) else [documents]
        text = '\n'.join(
            doc.page_content for doc in docs if doc.page_content and doc.type not in ('Image', 'Audio', 'Video')
        )
        self.writeText(text)

    def writeQuestions(self, question):
        text = ' '.join(q.text for q in question.questions) if question.questions else ''
        self.writeText(text)

    def writeAnswers(self, answer):
        text = answer.getText() if hasattr(answer, 'getText') else str(answer)
        self.writeText(text)

    def writeText(self, text: str):
        value = (text or '').strip()
        if not value:
            return

        temp_path: Optional[str] = None
        try:
            payload = self.IGlobal.synthesize(value, self.settings.kokoro_voice)
            temp_path = payload['path']
            with open(temp_path, 'rb') as fin:
                raw = fin.read()
            mime = payload['mime_type']
            # The audio this item produced, metered once in whole seconds (a
            # counter is an int): produced is spent, whatever happens downstream
            seconds = round(_wav_seconds(temp_path))
            if seconds > 0:
                metrics.counter('audio_seconds', seconds)
            self.instance.writeAudio(AVI_ACTION.BEGIN, mime)
            self.instance.writeAudio(AVI_ACTION.WRITE, mime, raw)
            self.instance.writeAudio(AVI_ACTION.END, mime)
        except Exception as e:
            warning(f'TTS synthesis failed: {e}')
            raise
        finally:
            if temp_path:
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
