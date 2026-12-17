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

from rocketlib import IInstanceBase
from ai.common.schema import Answer, Doc, Question
from .IGlobal import IGlobal


class IInstance(IInstanceBase):
    IGlobal: IGlobal

    def writeQuestions(self, question: Question):
        """
        Receive a question with retrieved documents and rerank them by relevance.

        The question's documents are reranked using the Cohere Rerank API,
        then filtered by the configured min_score threshold. The reranked
        documents are written to the documents output lane, and an answer
        with the reranked documents is written to the answers output lane.

        Every document the question holds is reranked, those the caller put on
        the question they sent included: ranking the documents it is given is
        what this node is for, and the pipeline's author wired it to receive
        them. The reranked documents are new objects that leave on the
        documents lane (and as answer text on the answers lane), never on a
        question, so a prompt node behind this one takes them as it takes any
        document on its documents lane.

        Args:
            question: The incoming question.

        Raises:
            RuntimeError: The reranker was not initialized.
            ValueError: The question has no text, no documents, or none with
                content.
        """
        # Deep copy to avoid mutating the shared question object in fan-out pipelines
        question = copy.deepcopy(question)

        reranker = self.IGlobal._reranker
        if reranker is None:
            raise RuntimeError('Reranker not initialized')

        # Extract the query text from the question
        query_text = ''
        if question.questions:
            first_question = question.questions[0]
            if hasattr(first_question, 'text'):
                query_text = first_question.text
            elif isinstance(first_question, dict):
                query_text = first_question.get('text', '')

        # Reject whitespace-only payloads, not just empty strings
        if not isinstance(query_text, str) or not query_text.strip():
            raise ValueError('No query text found in question')

        # Every document the question holds, whoever attached it: the author
        # wired this node to rank what the question carries
        documents = question.documents or []
        if not documents:
            raise ValueError('No documents found in question to rerank')

        # Extract document texts from those documents
        doc_texts = []
        original_indices = []
        for idx, doc in enumerate(documents):
            if hasattr(doc, 'page_content'):
                content = doc.page_content
            elif isinstance(doc, dict):
                content = doc.get('page_content')
            else:
                content = None

            # Skip documents whose content is missing, non-string, or
            # whitespace-only. Cohere rejects whitespace-only documents.
            if isinstance(content, str) and content.strip():
                doc_texts.append(content)
                original_indices.append(idx)

        if not doc_texts:
            raise ValueError('No document content found to rerank')

        # Rerank the documents with threshold filtering, by this call's model,
        # result count and score threshold
        settings = self.settings
        reranked = reranker.rerank_with_threshold(
            query=query_text,
            documents=doc_texts,
            top_n=settings.top_n,
            min_score=settings.min_score,
            model=settings.model,
        )

        # Build reranked Doc objects preserving original metadata
        reranked_docs = []
        for result in reranked:
            # Map the rerank result index (into doc_texts) back to the
            # index into the documents that were reranked.
            original_idx = original_indices[result['index']]
            original_doc = documents[original_idx]

            # Build a new Doc with the updated score
            if hasattr(original_doc, 'metadata'):
                metadata = original_doc.metadata
            elif isinstance(original_doc, dict):
                metadata = original_doc.get('metadata')
            else:
                metadata = None

            reranked_doc = Doc(
                page_content=result['document'],
                score=result['relevance_score'],
                metadata=metadata,
            )
            reranked_docs.append(reranked_doc)

        # Update the question's documents with the reranked results so
        # downstream nodes always see the reranked set (even if empty).
        question.documents = reranked_docs

        # Write reranked documents to the documents output lane
        if reranked_docs:
            self.instance.writeDocuments(reranked_docs)

        # Always forward an answer to the answers lane so downstream nodes
        # receive a result regardless of whether documents survived filtering.
        answer = Answer()
        answer_text = '\n\n'.join(doc.page_content for doc in reranked_docs if doc.page_content)
        answer.setAnswer(answer_text)
        self.instance.writeAnswers(answer)
