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

# ------------------------------------------------------------------------------
# This class controls the data for each thread of the task
# ------------------------------------------------------------------------------
import copy
from collections.abc import Mapping

from rocketlib import IInstanceBase, Entry, debug
from ai.common.schema import Doc, DocMetadata

from .IGlobal import IGlobal
from .IValidator import overlap_problem
from .chunker_strategies import ChunkingStrategy, SentenceChunker, TokenChunker


class IInstance(IInstanceBase):
    """Instance that chunks incoming documents and emits one document per chunk."""

    IGlobal: IGlobal

    chunkId: int = 0
    strategy: ChunkingStrategy | None = None

    def beginInstance(self):
        """Build this call's chunking strategy from its settings.

        The resolver has applied the selected strategy's defaults and bounded
        the sizes; the one cross-field rule (overlap below size) is checked here.
        The token strategy borrows the control's tokenizer for its encoding.

        Raises:
            ValueError: The overlap is not smaller than the chunk size.
        """
        settings = self.settings
        chunk_size = settings.chunk_size
        chunk_overlap = settings.chunk_overlap

        # The node's own sizes were checked at start; a call can set its own
        if problem := overlap_problem(settings):
            raise ValueError(problem)

        if settings.strategy == 'token':
            self.strategy = TokenChunker(
                chunk_size=chunk_size,
                chunk_overlap=chunk_overlap,
                encoding_name=settings.encoding_name,
                encoder=self.IGlobal.encoder_for(settings.encoding_name),
            )
        else:
            self.strategy = SentenceChunker(chunk_size=chunk_size, chunk_overlap=chunk_overlap)

    def endInstance(self):
        """Release this call's chunking strategy."""
        self.strategy = None

    def open(self, obj: Entry):
        """Reset the chunk counter so each new object starts at chunkId=0."""
        self.chunkId = 0

    @staticmethod
    def _coerce_document(document) -> Doc:
        """Normalize runtime-decoded JSON documents to the schema object."""
        if isinstance(document, Mapping):
            if hasattr(Doc, 'model_validate'):
                return Doc.model_validate(document)
            return Doc(**dict(document))

        if not hasattr(document, 'page_content') and hasattr(document, 'items'):
            document_data = dict(document.items())
            if hasattr(Doc, 'model_validate'):
                return Doc.model_validate(document_data)
            return Doc(**document_data)

        return document

    @staticmethod
    def _copy_document(document: Doc) -> Doc:
        """Copy a document without sharing metadata between emitted chunks."""
        if hasattr(document, 'model_copy'):
            return document.model_copy()
        return copy.copy(document)

    @staticmethod
    def _build_metadata(metadata_data: dict) -> DocMetadata:
        """Construct a DocMetadata, preferring model_validate when available.

        DocMetadata uses ``ConfigDict(extra='allow')`` in production, so unknown
        keys are tolerated; ``model_validate`` is used when available because it
        performs schema-aware coercion (vs the positional ``pInstance`` arg in
        ``__init__`` which can collide with user-supplied data).
        """
        if hasattr(DocMetadata, 'model_validate'):
            return DocMetadata.model_validate(metadata_data)
        return DocMetadata(**metadata_data)

    @classmethod
    def _copy_metadata(cls, metadata) -> tuple[DocMetadata, str]:
        """Return mutable document metadata and the original object id."""
        if metadata is None:
            return cls._build_metadata({'objectId': '', 'chunkId': 0}), ''

        if isinstance(metadata, Mapping):
            metadata_data = dict(metadata)
            metadata_data.setdefault('objectId', '')
            metadata_data.setdefault('chunkId', 0)
            return cls._build_metadata(metadata_data), metadata_data.get('objectId', '') or ''

        if hasattr(metadata, 'model_copy'):
            return metadata.model_copy(), getattr(metadata, 'objectId', '') or ''

        return copy.copy(metadata), getattr(metadata, 'objectId', '') or ''

    def writeDocuments(self, documents: list[Doc]):
        """
        Chunk each incoming document and emit multiple documents (one per chunk).

        Each emitted document gets metadata with chunkId, parentId, chunk_index,
        start_char, end_char, and total_chunks so downstream nodes can
        reconstruct the original document if needed.
        """
        if self.strategy is None:
            raise RuntimeError('Chunker strategy not initialized')

        chunked_docs: list[Doc] = []
        for raw_document in documents:
            document = self._coerce_document(raw_document)

            # Extract text content
            text = getattr(document, 'page_content', None) or ''
            if not text.strip():
                continue

            # Get the original object ID for parent tracking
            source_metadata, parent_id = self._copy_metadata(getattr(document, 'metadata', None))

            # Chunk the text
            chunks = self.strategy.chunk(text)
            total_chunks = len(chunks)

            if total_chunks == 0:
                continue

            # Build output documents
            output_docs: list[Doc] = []
            for chunk_data in chunks:
                # Copy the document and metadata separately so each chunk is independent.
                chunk_doc = self._copy_document(document)
                chunk_doc.metadata = copy.copy(source_metadata)
                chunk_doc.page_content = chunk_data['text']

                # Update metadata (always non-None after the copy/create above)
                chunk_doc.metadata.chunkId = self.chunkId
                chunk_doc.metadata.parentId = parent_id

                # Propagate strategy metadata (chunk_index, start_char, end_char)
                strategy_meta = chunk_data.get('metadata', {})
                chunk_doc.metadata.chunk_index = strategy_meta.get('chunk_index', 0)
                chunk_doc.metadata.start_char = strategy_meta.get('start_char', 0)
                chunk_doc.metadata.end_char = strategy_meta.get('end_char', 0)
                chunk_doc.metadata.total_chunks = total_chunks

                self.chunkId += 1
                output_docs.append(chunk_doc)

            if output_docs:
                debug(f'Chunker built {len(output_docs)} chunks for document (parent_id={parent_id})')
                chunked_docs.extend(output_docs)

        if chunked_docs:
            debug(f'Chunker emitting {len(chunked_docs)} chunks')
            self.instance.writeDocuments(chunked_docs)

        # Always prevent the default forward: we have consumed this batch even
        # when every document produced zero chunks (empty/whitespace input).
        # Otherwise the originals leak downstream.
        return self.preventDefault()
