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

import json
from typing import List
from rocketlib import IInstanceBase, Entry, debug
from ai.common.schema import Doc, DocMetadata, Answer
from .IGlobal import IGlobal


class IInstance(IInstanceBase):
    """Landing.ai Extract processor.

    Accumulates parsed Markdown arriving on the ``text`` lane, runs ADE Extract
    over it when the node is flushed, and writes the extracted data to the
    ``answers`` / ``documents`` lanes.
    """

    IGlobal: IGlobal

    chunkId: int = 0
    markdown_parts: List[str]

    # True while the object holds input no flush has answered. open() sets it, so
    # an object's first flush emits its (possibly empty) extraction, as the node
    # always did
    _unflushed: bool = True

    def beginInstance(self):
        """Start this binding with its own empty accumulator."""
        self.markdown_parts = []

    def open(self, obj: Entry):
        """Reset accumulation state for a new object."""
        # Chunk ids count from zero for each object, and run on across its flushes
        self.chunkId = 0
        self.markdown_parts = []

        # The object's first flush emits its extraction, even an empty one
        self._unflushed = True

    def writeText(self, text: str):
        """Accumulate parsed Markdown arriving on the text lane."""
        # Only non-empty text is worth extracting, and only it owes a flush
        if text:
            self.markdown_parts.append(text)
            self._unflushed = True

    def flush(self):
        """Run extraction over the Markdown accumulated since the last flush and write the results.

        A flush may run more than once per object: each one extracts only what
        arrived after the previous one, and one with nothing new emits nothing
        (no second paid call, no second empty result).
        """
        # Nothing arrived since the last flush: its extraction was already emitted
        if not self._unflushed:
            return

        # Take the Markdown and start the next batch empty, so the same text is
        # never extracted (and billed) twice
        markdown = '\n\n'.join(self.markdown_parts).strip()
        self.markdown_parts = []
        self._unflushed = False

        # Extract over the batch; an object that sent no Markdown still gets its
        # (empty) result from its first flush
        extraction = {}
        if markdown:
            extraction = self.IGlobal.extractor().extract(markdown, strict=self.settings.strict)
        else:
            debug('Landing.ai Extract: no markdown received, emitting empty result')

        # Write the result to each lane that listens
        if self.instance.hasListener('answers'):
            answer = Answer(expectJson=True)
            answer.setAnswer(extraction)
            self.instance.writeAnswers(answer)

        if self.instance.hasListener('documents'):
            self.instance.writeDocuments(self._to_documents(extraction))

    def _to_documents(self, extraction) -> List[Doc]:
        """Wrap the extracted data as documents (one per item if it's a list)."""
        items = extraction if isinstance(extraction, list) else [extraction]

        documents: List[Doc] = []
        for item in items:
            metadata = DocMetadata(
                self,
                chunkId=self.chunkId,
                isTable=False,
                tableId=0,
                isDeleted=False,
            )
            documents.append(Doc(page_content=json.dumps(item), metadata=metadata))
            self.chunkId += 1

        return documents
