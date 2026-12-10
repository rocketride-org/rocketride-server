# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

import os
from typing import Optional

from rocketlib import IInstanceBase, AVI_ACTION, warning
from ai.common.avi.descriptor import audio_begin_payload, next_stream_index
from .IGlobal import IGlobal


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
            # WHAT THIS CLIP IS, said by the node that made it: its real byte
            # length, the format its mime names, and which clip of this object
            # it is - one text pass can speak several. The object's own name,
            # id and permissions are NOT here: a receiver reads those off its
            # current object. Until the engine stops injecting its own
            # descriptor this payload is merged into one, and the engine's
            # stream number wins over ours; after that, this is the whole of it
            self.instance.writeAudio(
                AVI_ACTION.BEGIN,
                mime,
                audio_begin_payload(
                    None,
                    size=len(raw),
                    source_mime=mime,
                    format=(mime.rsplit('/', 1)[-1] or None),
                    origin='generated',
                    stream_index=next_stream_index(self, 'audio'),
                ),
            )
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
