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

from rocketlib import IInstanceBase, debug, warning
from ai.common.schema import Doc, Question, Answer

from .IGlobal import IGlobal


class IInstance(IInstanceBase):
    """Instance that performs hybrid search (vector + BM25) over question documents."""

    IGlobal: IGlobal

    # Set once the missing-vector-score warning has been emitted, so a pipeline
    # pushing thousands of questions through an unscored upstream logs one line
    # rather than one per question. Class-level default so instances built via
    # __new__ (the framework does not call __init__) still read False.
    _warned_missing_vector_scores: bool = False

    def _warn_about_missing_vector_scores(self, vector_scores: list):
        """Warn once if some or all documents arrived without a vector score.

        A document with no score contributes nothing to the vector half of the
        fusion, so the ranking silently leans on BM25 alone. That is a defensible
        result but it is not what the node's configuration implies, so surface it
        instead of letting it pass unnoticed.
        """
        if self._warned_missing_vector_scores:
            return

        missing = sum(1 for score in vector_scores if score is None)
        if not missing:
            return

        total = len(vector_scores)
        if missing == total:
            warning(
                f'search_hybrid: none of the {total} incoming documents carry a score, so there is no '
                'vector signal to fuse; ranking by BM25 alone. Place this node downstream of a vector '
                'store search that sets Doc.score to use the hybrid ranking.'
            )
        else:
            warning(
                f'search_hybrid: {missing} of {total} incoming documents carry no score; those documents '
                'are ranked by BM25 alone and take no part in the vector half of the fusion.'
            )
        self._warned_missing_vector_scores = True

    def writeQuestions(self, question: Question):
        """
        Perform hybrid search over the question's documents.

        1. Extract query text and documents (with vector scores) from the question.
        2. Run BM25 keyword search on document texts.
        3. Merge vector + BM25 results via Reciprocal Rank Fusion.
        4. Emit reranked documents to the output.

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
            RuntimeError: The hybrid search engine was not initialized.
        """
        if self.IGlobal.search_engine() is None:
            raise RuntimeError('Hybrid search engine not initialized')

        # Deep copy to prevent mutation corruption in fan-out branches
        question = copy.deepcopy(question)

        # Extract query text from the first question
        query_text = ''
        if question.questions:
            query_text = question.questions[0].text or ''
        if not query_text:
            debug('No query text found in question; skipping hybrid search')
            return

        # Every document the question holds, with its vector score, whoever
        # attached it: the author wired this node to rank what the question carries
        docs = question.documents or []
        if not docs:
            debug('No documents found in question; skipping hybrid search')
            return

        # Build document dicts for the search engine
        doc_dicts: list[dict] = []
        vector_scores: list[float | None] = []
        for i, doc in enumerate(docs):
            doc_dict = {
                'id': str(i),
                'text': doc.page_content or '',
                'original_index': i,
            }
            doc_dicts.append(doc_dict)
            # This node is a post-retrieval re-ranker, not a fresh vector search:
            # the upstream document score (from the vector store that already
            # retrieved these candidates) is reused as the vector signal. No new
            # embedding/vector lookup happens here, so a keyword-relevant document
            # the vector store did not return cannot be surfaced. See README.md.
            #
            # `Doc.score` defaults to None, so an upstream node that emits
            # documents without scoring them yields None here. Pass that through
            # as None rather than coercing it to 0.0: the engine treats None as
            # "no vector evidence" and leaves the document out of the vector
            # ranking, whereas 0.0 would be read as a real score and rank the
            # document by arrival order. See HybridSearchEngine.search().
            vector_scores.append(float(doc.score) if doc.score is not None else None)

        self._warn_about_missing_vector_scores(vector_scores)

        # Run hybrid search
        results = self.IGlobal.search_engine().search(
            query=query_text,
            documents=doc_dicts,
            vector_scores=vector_scores,
            top_k=int(self.settings.top_k),
            rrf_k=int(self.settings.rrf_k),
            alpha=float(self.settings.alpha),
        )

        # Map results back to Doc objects, preserving original metadata
        reranked_docs: list[Doc] = []
        for result in results:
            orig_idx = result.get('original_index')
            if orig_idx is not None and 0 <= orig_idx < len(docs):
                reranked_doc = copy.deepcopy(docs[orig_idx])
                # Update score with whichever ranking signal was used
                ranking_score = result.get('rrf_score')
                if ranking_score is None:
                    ranking_score = result.get('bm25_score', result.get('vector_score'))
                if ranking_score is not None:
                    reranked_doc.score = ranking_score
                reranked_docs.append(reranked_doc)

        # Update the question with reranked documents
        question.documents = reranked_docs

        # Emit reranked documents
        if reranked_docs and self.instance.hasListener('documents'):
            debug(f'Hybrid search emitting {len(reranked_docs)} reranked documents')
            self.instance.writeDocuments(reranked_docs)

        # Emit structured answer if listener exists
        if reranked_docs and self.instance.hasListener('answers'):
            context_parts = []
            for i, doc in enumerate(reranked_docs):
                score = f'{doc.score:.4f}' if doc.score is not None else 'N/A'
                snippet = (doc.page_content or '')[:500]
                context_parts.append(f'[Document {i + 1}] (score: {score})\n{snippet}')
            # "Hybrid rerank", not "Hybrid search": this string is user-visible
            # answer text and the node is titled "Hybrid Rerank" precisely
            # because it re-orders an existing candidate set rather than
            # searching for one. See services.json and README.md.
            answer_text = f'Hybrid rerank returned {len(reranked_docs)} results:\n\n' + '\n\n'.join(context_parts)
            ans = Answer()
            ans.setAnswer(answer_text)
            # Repo convention (see index_search, response, guardrails, etc.):
            # writeAnswers takes a single Answer, not a list.
            self.instance.writeAnswers(ans)
