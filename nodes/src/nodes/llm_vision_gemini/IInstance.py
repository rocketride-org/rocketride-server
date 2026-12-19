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

import hashlib

from .IGlobal import IGlobal
from ai.common.egress_chat import sanitize_provider_message
from ai.common.llm_base import LLMBase
from rocketlib import AVI_ACTION, warning
from ai.common.schema import Doc
from ai.common.avi.descriptor import rename_ext


class IInstance(LLMBase):
    """Instance handler for the Gemini Vision node."""

    IGlobal: IGlobal

    # Raw image data accumulated across AVI_WRITE chunks
    image_data: bytearray = None

    # Cached answer text shared between the two lanes to avoid a second Gemini
    # call when both lanes are active for the same frame, keyed on the sha256 of the frame's base64.
    # _cache_from_image distinguishes who set it: True = writeImage, False = writeDocuments.
    # writeDocuments must only consume the cache when writeImage set it, otherwise a
    # cached answer from doc[N] would bleed into doc[N+1] in a multi-doc batch.
    _cached_answer: str = None
    _cache_from_image: bool = False
    _cached_frame: bytes | None = None

    def open(self, object):
        """Reset the per-object buffers so nothing from a previous caller's object carries over.

        Args:
            object: The entry being opened (unused; the reset is the point).
        """
        self.image_data = None
        self._cached_answer = None
        self._cache_from_image = False
        self._cached_frame = None

    def writeImage(self, action: int, mimeType: str, buffer: bytes):
        """Handle AVI image protocol for streaming image frames."""
        if action == AVI_ACTION.BEGIN:
            self.image_data = bytearray()
            return self.preventDefault()
        elif action == AVI_ACTION.WRITE:
            if self.image_data is None:
                raise RuntimeError('AVI protocol error: WRITE received before BEGIN')
            self.image_data += buffer
            return self.preventDefault()
        elif action == AVI_ACTION.END:
            import base64

            # The frame as the documents lane carries it (base64): the cache answers only that frame
            frame = base64.b64encode(bytes(self.image_data or b'')).decode('utf-8')
            key = hashlib.sha256(frame.encode()).digest()
            if self._cached_answer is not None and not self._cache_from_image and self._cached_frame == key:
                # writeDocuments already called Gemini for this frame — reuse the result.
                self.instance.writeText(self._cached_answer)
                self._cached_answer = None
                self._cache_from_image = False
            elif not self.image_data:
                warning('Gemini Vision: skipping empty image frame')
            else:
                # Only the image lane is connected; call Gemini directly.
                from ai.common.schema import Question

                question = Question()
                image_data_url = f'data:{mimeType};base64,{frame}'
                question.addContext(image_data_url)
                question.addQuestion(self.settings.prompt)

                try:
                    answer = self._question(question)
                    answer_text = answer.getText()
                    self._cached_answer = answer_text
                    self._cache_from_image = True
                    self._cached_frame = key
                except Exception as e:
                    # The error's text may be the SDK's own: sanitized, as every line a caller sees is
                    warning(f'Gemini Vision: inference failed for image frame: {sanitize_provider_message(str(e))}')
                else:
                    # Outside the try: a failure of the next node reaches the engine as it was raised
                    self.instance.writeText(answer_text)

            self.image_data = None
            return self.preventDefault()
        else:
            raise RuntimeError(f'AVI protocol error: unknown action {action}')

    def writeDocuments(self, documents: list[Doc]):
        """Process incoming image documents inline and emit vision model responses as text documents."""
        from ai.common.schema import Question

        for doc in documents:
            if doc.type != 'Image':
                warning(f'Gemini Vision: skipping document with unexpected type "{doc.type}"')
                continue
            if not doc.page_content:
                warning('Gemini Vision: skipping Image document with empty content')
                continue

            question = Question()
            question.addContext(f'data:image/png;base64,{doc.page_content}')
            question.addQuestion(self.settings.prompt)

            key = hashlib.sha256(doc.page_content.encode()).digest()
            if self._cached_answer is not None and self._cache_from_image and self._cached_frame == key:
                # writeImage already called Gemini for this frame — reuse the result.
                answer_text = self._cached_answer
                self._cached_answer = None
                self._cache_from_image = False
            else:
                # Discard any stale doc-sourced cache (multi-doc batch safety).
                self._cached_answer = None
                self._cache_from_image = False
                try:
                    answer = self._question(question)
                    answer_text = answer.getText()
                except Exception as e:
                    chunk_id = doc.metadata.chunkId if doc.metadata else 'unknown'
                    warning(
                        f'Gemini Vision: inference failed for chunk {chunk_id}: {sanitize_provider_message(str(e))}'
                    )
                    continue
                # Cache so writeImage can reuse it if it fires after us.
                self._cached_answer = answer_text
                self._cached_frame = key
                # _cache_from_image stays False — writeImage checks for this.

            self.instance.writeDocuments(
                [Doc(type='Text', page_content=answer_text, metadata=rename_ext(doc.metadata, 'txt'))]
            )

        # Prevent the original Image docs from flowing downstream.
        self.preventDefault()
