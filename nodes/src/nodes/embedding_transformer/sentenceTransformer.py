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

"""
This is the common embedding module.
"""

# We now have real requirements, so load them before we start
# loading our driver
import os
from depends import depends

requirements = os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt'
depends(requirements)

# Load what we need
from rocketlib import debug, monitorStatus
from typing import List, Dict, Any

# Output monitor status to show what we are doing
monitorStatus('Loading transformers')

# Load all the heavy weight stuff
from numpy import ndarray
from ai.common.models import SentenceTransformer
from ai.common.schema import Doc, Question

# Output monitor status to show loading finished
monitorStatus('Loading transformers complete')


class Embedding:
    """The embedding class controls the conversion of a piece of text into a vector.

    This can be a query or a set of document chunks.
    """

    _model: str = ''
    _modelFolder: str = ''
    _vectorSize: int = 0
    _tokenSize: int = 0
    _embedding: SentenceTransformer | None = None

    def __init__(self, provider: str, config: Dict[str, Any], bag: Dict[str, Any]):
        """Initialize the Embedding instance from the control's resolved config.

        Args:
            provider: The node's logical type.
            config: The control's resolved config (``IGlobal.config``). The model
                is always set (pinned by the preset, or typed on the custom
                profile). The truncation and the prefixes are each call's: the
                encode methods take them, so one loaded model serves them all.
            bag: The endpoint bag.
        """
        # Init the base

        # Get the model from our section
        self._model = config['model']

        # Create one
        monitorStatus('Loading model', self._model)
        self._embedding = SentenceTransformer(model_name_or_path=self._model)

        # Check it
        if self._embedding is None:
            raise Exception(f'Could not instantiate embedding model {self._model}')

        # Get the vector size and max tokens. The engine calls no endGlobal
        # after a failed beginGlobal, so a failure here closes what was built.
        try:
            self._vectorSize = self._embedding.get_sentence_embedding_dimension()
            self._tokenSize = self._embedding.max_seq_length
        except Exception:
            self.close()
            raise

        # Output some debug info
        debug(f'    Embedding model   : {self._model}')
        debug(f'    Embedding size    : {self._vectorSize}')
        debug(f'    Embedding tokens  : {self._tokenSize}')

        # Clear the output, we are done loading
        monitorStatus('')

    def close(self) -> None:
        """Close the model: release the shared local weights, or the model-server connection.

        Safe to call more than once: the model is dropped the first time.
        """
        embedding, self._embedding = self._embedding, None
        if embedding is not None:
            embedding.disconnect()

    def getVectorSize(self) -> int:
        """Return the vector size of the embedding module."""
        # Return it
        return self._vectorSize

    def getMaximumTokens(self) -> int:
        """Return the maximum number of tokens in a request."""
        # Return it
        return self._tokenSize

    @staticmethod
    def _truncate(vectors: ndarray, truncate_dim: int) -> ndarray:
        """Keep the first ``truncate_dim`` dimensions (0 keeps the model's own size).

        The same cut sentence-transformers makes for ``truncate_dim``: the leading
        dimensions of the model's output, taken after encoding.
        """
        return vectors[:, :truncate_dim] if truncate_dim else vectors

    # Encode the given string return a list of vectors
    def encodeQuestion(self, question: Question, query_prefix: str = '', truncate_dim: int = 0) -> List:
        """Given a string (document), encode the document into a vector.

        Return the vector as an array of floats.

        Args:
            question: The question whose entries are embedded in place.
            query_prefix: The call's prefix prepended to each question text.
            truncate_dim: The call's output dimensionality (0 = the model's).
        """
        # Encode all questions in one batch; encode(list) returns (N, dim), assign vectors[i] per question
        if not question.questions:
            return
        texts = (
            [f'{query_prefix}{q.text}' for q in question.questions]
            if query_prefix
            else [q.text for q in question.questions]
        )
        # Get the vectors
        vectors = self._embedding.encode(texts, show_progress_bar=False)
        # Check the return type
        if not isinstance(vectors, ndarray):
            raise Exception('Embedding is not an ndarray')
        vectors = self._truncate(vectors, truncate_dim)
        # Save it
        for i, q in enumerate(question.questions):
            q.embedding = vectors[i].tolist()
            q.embedding_model = self._model

    def encodeChunks(self, chunks: List[Doc], document_prefix: str = '', truncate_dim: int = 0) -> None:
        """Given a list of documents, encode the document into a vector.

        Place it in the embedding field of the document.

        Args:
            chunks: The documents to embed in place.
            document_prefix: The call's prefix prepended to each document text.
            truncate_dim: The call's output dimensionality (0 = the model's).
        """
        # This happens if the document is empty
        if not len(chunks):
            return

        # For each document, if specified
        embeddings: List[str] = []
        for chunk in chunks:
            embeddings.append(f'{document_prefix}{chunk.page_content}' if document_prefix else chunk.page_content)

        # Get the vectors
        array_vectors = self._truncate(self._embedding.encode(embeddings, show_progress_bar=False), truncate_dim)

        # Save the embeddings
        for index in range(0, len(chunks)):
            # Save the embedding model and vectors as a list
            chunks[index].embedding_model = self._model
            chunks[index].embedding = array_vectors[index].tolist()
