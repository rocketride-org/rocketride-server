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

from rocketlib import IInstanceBase, Entry
from typing import List
from ai.common.schema import Doc, DocMetadata
from . import IGlobal


class IInstance(IInstanceBase):
    IGlobal: IGlobal

    chunkId: int = 0
    tableId: int = 0

    # Text accumulated since the last flush.
    text: str = ''

    def _writeTableOrText(self, text: str, isTable: bool = False):
        # Fill in the metadata using new API
        metadata = DocMetadata(self, isTable=isTable)

        # Chunk the document
        textChunks = self.IGlobal.preprocessor_for(self.settings).process(text)

        # Create the documents
        documents: List[Doc] = []
        for chunk in textChunks:
            # Create the document from it
            document = Doc(page_content=chunk, metadata=metadata.model_copy())

            # Assign the chunk id
            document.metadata.chunkId = self.chunkId
            self.chunkId = self.chunkId + 1

            # If this is a table or not
            if isTable:
                self.tableId = self.tableId
            else:
                self.tableId = 0

            # Append it to the list
            documents.append(document)

        # If there are no documents, done
        if not len(documents):
            return

        # If this is a table
        if isTable:
            metadata.tableId = self.tableId
            self.tableId += 1

        # Write the documents
        self.instance.writeDocuments(documents)

    def open(self, object: Entry):
        self.chunkId = 0
        self.tableId = 0
        self.text = ''

    def writeTable(self, table: str):
        self._writeTableOrText(table, True)

    def writeText(self, text: str):
        self.text += text + '\n'

    def flush(self):
        """Split the text accumulated since the last flush into documents and emit them.

        A flush may run more than once per object: each one splits only what
        arrived after the previous one (chunk ids run on), and one with nothing
        new emits nothing.
        """
        # Take the text and start the next batch empty, so it is split exactly once
        # whatever the write below does
        text, self.text = self.text, ''

        # Nothing arrived since the last flush: nothing to split or emit
        if not text:
            return
        self._writeTableOrText(text, False)
