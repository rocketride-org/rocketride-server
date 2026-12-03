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

from typing import List
from rocketlib import IInstanceBase, Entry
from ai.common.schema import Doc, Question
from .IGlobal import IGlobal


class IInstance(IInstanceBase):
    """
    Represent an instance that processes documents and questions using embeddings.

    It interacts with the global embedding system to encode data.
    """

    IGlobal: IGlobal  # Reference to a global context providing embedding functionality

    documents: List[Doc]
    maxDocuments: int = 64

    # This call's encoding knobs, read from its settings in beginInstance
    _truncate_dim: int = 0
    _document_prefix: str = ''
    _query_prefix: str = ''

    def beginInstance(self):
        """Start this binding with its own empty accumulator and its encoding knobs.

        The truncation and the prefixes exist on the custom profile only, so a
        preset's call reads them as unset (no truncation, no prefix).
        """
        self.documents = []
        settings = self.settings
        self._truncate_dim = settings.get('truncate_dim') or 0
        self._document_prefix = settings.get('document_prefix') or ''
        self._query_prefix = settings.get('query_prefix') or ''

    def open(self, obj: Entry):
        """
        Initialize the instance with a given entry.

        Args:
            obj (Entry): The entry to initialize the instance with.
        """
        self.documents = []

    def _flushDocuments(self):
        """
        Flush the documents to the instance.

        Callers suppress the engine's default forward, not this helper: flush()
        flushes through here too, and preventing the default there would skip
        the engine's own flush of the nodes after this one.
        """
        # If we have no documents, stop here
        if len(self.documents) == 0:
            return

        # Encode the documents
        self.IGlobal.embedding.encodeChunks(self.documents, self._document_prefix, self._truncate_dim)

        # Write the documents to the instance
        self.instance.writeDocuments(self.documents)

        # Clear the documents
        self.documents = []

    def writeDocuments(self, documents: List[Doc]):
        """
        Encode and processes a list of documents.

        Args:
            documents (List[Doc]): A list of documents to encode.
        """
        # Add this set of documents to the list
        self.documents.extend(documents)

        # Flush once we have a full batch, otherwise keep buffering
        if len(self.documents) >= self.maxDocuments:
            self._flushDocuments()

        # These documents are either still buffered or already went downstream with
        # the flush above, so suppress the engine's default forward of them either
        # way. preventDefault() raises, so it must stay last.
        return self.preventDefault()

    def writeQuestions(self, question: Question):
        """
        Encode a single question.

        Args:
            question (Question): The question to encode.
        """
        # Encode the question with the call's prefix and truncation
        self.IGlobal.embedding.encodeQuestion(question, self._query_prefix, self._truncate_dim)

    def flush(self):
        """
        Encode and forward the documents buffered since the previous flush (the stragglers below a full batch).

        May run more than once per object: each run takes what the buffer
        holds and empties it, so a flush with nothing new writes nothing. It
        never calls preventDefault(), so the engine's flush of the nodes after
        this one still runs.
        """
        # The buffer's documents, encoded and forwarded once; _flushDocuments empties it
        self._flushDocuments()

    def close(self):
        """
        Release the buffer: documents no flush took (a cancelled request skips the flush pass) are dropped.

        Releases only; the output went in flush().
        """
        # A cancelled object's unflushed documents go nowhere: the buffer is simply let go
        self.documents = []
