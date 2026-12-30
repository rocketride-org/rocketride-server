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

import os
import re
from concurrent.futures import as_completed
from typing import Any, Dict, Mapping

from rocketlib import debug, expand
from ai.common.models import GLiNER
from .Ruleparser import RuleParser
from .anonymize import (
    anonymize as _anonymize,
    anonymize_tokens,
    format_token,
)


# GLiNER's default (whitespace) word splitter: a word, or any other single non-space character.
_GLINER_WORD = re.compile(r'\w+(?:[-_]\w+)*|\S')


def _word_limit(metadata, words_splitter=None):
    """Return the most words the model reads and a function giving each word's end in text[start:end]."""
    # 384 is the lowest max_len among the shipped profiles
    max_words = metadata.get('max_len') or 384
    if words_splitter is not None:
        return max_words, lambda text, start, end: [start + e for _, _, e in words_splitter(text[start:end])]
    # A model server older than the field reports no splitter: it may be MeCab, so it is not taken as whitespace
    if metadata.get('words_splitter_type') == 'whitespace':
        return max_words, lambda text, start, end: [m.end() for m in _GLINER_WORD.finditer(text, start, end)]
    # Any other splitter on a model server: every character counts as a word,
    # since a splitter token (whitespace ones included) spans at least one character.
    return max_words, lambda text, start, end: list(range(start + 1, end + 1))


class GliNERRecognizer:
    def __init__(self, config: Mapping[str, Any], bag: Dict[str, Any], process: Any):
        """
        Initialize the GLiNER Recognizer.

        Uses ai.common.models.GLiNER which automatically routes to model server
        if --modelserver flag is present, otherwise runs locally.

        The entity types and the redaction (style and character) are each
        call's: ``process`` and ``handleClassifications`` take them.

        Args:
            config: The control's resolved config (the selected profile's model flat).
            bag: The endpoint's shared runtime state.
            process: The IGlobal's ``self.process``: ``predict`` runs its chunk workers on a pool from it.
        """
        # The IGlobal's process API; the recognizer's own process() is the anonymizer
        self._process = process

        self.model_name = config['model']

        enginePath = expand('%execPath%')
        rule_file_path = os.path.join(enginePath, 'nucleuz', 'rulePack.dat')
        self.ruleParser = RuleParser(rule_file_path)

        # Use ai.common.models.GLiNER - auto-detects local vs model server mode
        self.model = GLiNER(self.model_name)
        self._max_words, self._word_ends = _word_limit(self.model.metadata or {}, self.model.words_splitter)

        # In-process GLiNER wraps a single torch module, which cannot run concurrent
        # forward passes: doing so corrupts the CUDA heap and aborts the worker. With
        # --modelserver the forward pass runs in the model server, which has its own
        # workers, so a node-side lock would only hold the chunk workers
        # below to one request in flight: the facade's lock is the shared copy's own lock
        # in-process (one copy serves every control naming the model: ai.common.models.shared)
        # and a no-op in proxy mode. predict() holds it around the predict_entities
        # call only, so chunking, offset arithmetic and the overlap filter still run
        # concurrently.
        self._predict_lock = self.model.lock

    def extract_keywords_from_xml(self, data):
        """
        Safely extracts keyword terms from the given JSON string.

        :param data: A dict containing XML/JSON data.
        :return: A list of extracted keyword terms, or an empty list if not found.
        """
        if data is None or not data:
            return []
        keyword_pattern = re.compile(r'<Term>(.*?)</Term>')  # Regex to extract <Term> content
        all_keywords = []

        for key, value in data.items():
            keywords = keyword_pattern.findall(value)
            all_keywords.extend(keywords)

        return all_keywords

    def convert_ner_results_to_matches(self, ner_results):
        # Extract (offset, length) from ner_results
        matches = list(
            (
                (result['start'], result['end'] - result['start'])  # offset is 'start', length is 'end' - 'start'
                for result in ner_results
            )
        )
        return matches

    def convert_ner_results_to_token_matches(self, ner_results):
        """Build (offset, length, token) tuples, deriving the token from the label.

        Reuses convert_ner_results_to_matches for the span math so the offset/
        length derivation lives in exactly one place; only the appended token
        label differs between the mask and token styles.
        """
        matches = self.convert_ner_results_to_matches(ner_results)
        return [
            (offset, length, format_token(result['label'])) for (offset, length), result in zip(matches, ner_results)
        ]

    def normalize_label(self, label):
        """Clean label names to a consistent format."""
        label = re.sub(r"[“”\"']", '', label)  # Remove quotes
        label = re.sub(r'\s*-\s*', '_', label)  # Replace ' - ' with '_'
        label = re.sub(r'\s*\(\s*', '_', label)  # Replace ' (' with '_'
        label = re.sub(r'\s*\)\s*', '', label)  # Remove trailing ')'
        label = re.sub(r'\s+', '_', label)  # Replace spaces with underscores
        return label.lower()

    def batch_labels(self, labels, batch_size=32):
        """Split labels into smaller batches."""
        for i in range(0, len(labels), batch_size):
            yield labels[i : i + batch_size]

    def predict(self, text, labels, batch_size=32):
        cleaned_labels = [self.normalize_label(label) for label in labels]
        if not cleaned_labels:
            # Nothing to ask the model, so its word limit cannot fail the call (classifier matches only)
            return []

        # Use larger chunks with overlap to avoid missing entities at boundaries
        CHUNK_SIZE = 1024
        OVERLAP = 128
        # GLiNER drops every word past the model's max_len, so a chunk also ends at
        # its max_len-th word, counted with the model's own splitter.
        MAX_WORDS = self._max_words
        if MAX_WORDS < 2 * OVERLAP:
            # Each chunk then moves at least OVERLAP characters, even when every word is one character.
            raise RuntimeError(
                f'GLiNER model {self.model_name} reads {MAX_WORDS} words; anonymize needs at least {2 * OVERLAP}'
            )

        # Create overlapping chunks; each starts OVERLAP before the previous one's end
        chunks = []
        chunk_offsets = []
        start = 0
        while start < len(text):
            end = min(start + CHUNK_SIZE, len(text))
            # Count in the chunk itself: a word cut at its start splits differently than in the full text.
            word_ends = self._word_ends(text, start, end)
            if len(word_ends) > MAX_WORDS:
                end = word_ends[MAX_WORDS - 1]
            chunks.append(text[start:end])
            chunk_offsets.append(start)
            if end == len(text):
                break
            start = end - OVERLAP

        label_batches = list(self.batch_labels(cleaned_labels, batch_size))
        total_chunks = len(chunks)

        def process_chunk(chunk_idx):
            """Predict one chunk, offset-corrected and overlap-filtered."""
            chunk = chunks[chunk_idx]
            offset = chunk_offsets[chunk_idx]
            chunk_results = []

            for label_batch in label_batches:
                try:
                    # Only the forward pass is unsafe to interleave. Everything
                    # after it works on this thread's own result dicts.
                    with self._predict_lock:
                        results = self.model.predict_entities(chunk, label_batch)

                    for res in results:
                        res['start'] += offset
                        res['end'] += offset

                        # Skip entities in the overlap region that might be duplicates
                        if chunk_idx > 0 and res['start'] < offset + OVERLAP:
                            continue

                        chunk_results.append(res)

                except Exception as e:
                    # A failed prediction is not evidence that the chunk contains
                    # no sensitive entities. Never return partially redacted text.
                    # The cause goes in the message: the engine reports only the
                    # raised exception's text, never its __cause__.
                    raise RuntimeError(
                        f'GLiNER inference failed for chunk {chunk_idx}: {str(e) or type(e).__name__}'
                    ) from e

            return chunk_results

        all_results = []
        with self._process.new_executor(max_workers=4) as executor:
            futures = [executor.submit(process_chunk, index) for index in range(total_chunks)]

            completed = 0
            for future in as_completed(futures):
                try:
                    all_results.extend(future.result())
                except Exception as e:
                    for pending in futures:
                        pending.cancel()
                    # e is process_chunk's error, which already names the chunk and
                    # the root cause, so its text is appended once here.
                    raise RuntimeError(f'Anonymization failed; no redacted result is available: {e}') from e

                completed += 1
                if completed % 5 == 0 or completed == total_chunks:
                    debug(f'Anonymize: Processing text chunks: {completed}/{total_chunks} complete')

        # Remove duplicates from overlapping regions
        seen = set()
        unique_results = []
        for res in sorted(all_results, key=lambda x: (x['start'], x['end'])):
            key = (res['start'], res['end'], res['label'])
            if key not in seen:
                seen.add(key)
                unique_results.append(res)

        return unique_results

    def process(
        self,
        text: str,
        labels: list,
        existing_matches: list = None,
        *,
        redaction_style: str = 'mask',
        anonymize_char: str = '\u2588',
    ) -> str:
        """
        Core anonymization method - detects entities using GLiNER and masks them.

        Args:
            text: The text to anonymize
            labels: Entity labels to detect
            existing_matches: Optional list of (offset, length) tuples from classifications
            redaction_style: The call's style: 'mask' overwrites entities with
                ``anonymize_char``, 'token' replaces each with a labelled placeholder like [PERSON].
            anonymize_char: The call's mask character.

        Returns:
            Anonymized text. In 'mask' style detected spans are overwritten with
            anonymize_char; in 'token' style they are replaced with labelled
            placeholder tokens (e.g. [PERSON]).
        """
        if not text:
            return text

        # Run NER prediction
        ner_results = self.predict(text, labels)

        debug(f'Anonymize: Detected {len(ner_results)} entities')

        if redaction_style == 'token':
            token_matches = self.convert_ner_results_to_token_matches(ner_results)
            # Classification matches carry no per-match label -> generic token.
            fallback = [(offset, length, '[REDACTED]') for offset, length in (existing_matches or [])]
            # Specific NER tokens first: on an equal-offset overlap the merge in
            # anonymize_tokens keeps the earliest-listed token, so a real label
            # like [EMAIL] wins over the generic [REDACTED] fallback.
            all_matches = token_matches + fallback
            if not all_matches:
                debug('Anonymize: No entities to mask')
                return text
            return anonymize_tokens(text, all_matches)

        # Default 'mask' style (unchanged behavior)
        ner_matches = self.convert_ner_results_to_matches(ner_results)
        all_matches = list(existing_matches or []) + ner_matches

        if not all_matches:
            debug('Anonymize: No entities to mask')
            return text

        # Sort by offset and apply masking
        all_matches_sorted = sorted(all_matches, key=lambda x: x[0])

        return _anonymize(text, all_matches_sorted, anonymize_char)

    def handleClassifications(
        self,
        classifications: dict,
        target_object_text: str,
        classificationPolicy: any,
        classificationRules: any,
        *,
        redaction_style: str = 'mask',
        anonymize_char: str = '\u2588',
    ):
        """
        Handle classifications from upstream classifier - extracts labels and matches,
        then delegates to core anonymize method with the call's redaction.
        """
        text_matches = classifications.get('textMatches', '')

        # Get Nucleuz Rules/Policies
        unique_id_refs = set()
        rules = self.extract_keywords_from_xml(classificationRules)

        # Regex to match idRef attributes
        idref_pattern = r'<ClassificationRule idRef="([^"]+)"'

        # Extract idRefs from each key's value
        for key, value in classificationPolicy.items():
            matches = re.findall(idref_pattern, value)
            unique_id_refs.update(matches)

        labels = self.ruleParser.get_rules_names(unique_id_refs) + rules

        # Extract existing matches from classifications (offset, length tuples)
        existing_matches = list(
            (m['offset'], m['length']) for m in ((m.get('location', {}).get('inChars') or m) for m in text_matches)
        )

        return self.process(
            target_object_text,
            labels,
            existing_matches,
            redaction_style=redaction_style,
            anonymize_char=anonymize_char,
        )
