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
Instance handler for the Anomaly Detector node.

Every key the detector reads is this call's (``self.settings``): the method,
its sensitivity, window size and thresholds, the metric field and the series
may differ from one call to the next on one control. Each history keeps one
detector, its window, in ``self.state`` (plan 5.7, section 12): a call takes
the history's lock, rebuilds the detector from the stored window, scores its
values in order and writes the window back. The IGlobal holds nothing, so any
replica that serves the series scores it from the same history.

The state is the caller's scope, ONE pool of 64 keys shared by every node of
every pipeline that reaches it, and a key carries no node id and no pipeline
address. So a history is named by what it watches: the configured **Series**
(``default`` unless named), and, with a series field, the field's value inside
it (``cpu`` and host ``web-1`` is the history ``cpu/web-1``). Detectors given
one Series name share its history, in one pipeline or several; a pipeline
keeps its own by naming its own Series. The node keeps at most
``MAX_HISTORIES`` histories per scope, listed in one index key, so with the
index it takes a quarter of the pool at most and a high-cardinality series
field cannot starve the other nodes of the caller.
"""

import time
from typing import Any, Dict, List, Mapping, Tuple
from urllib.parse import quote

from rocketlib import Entry, IInstanceBase

from ai.common.schema import Doc
from ai.constants import CONST_STATE_MAX_TTL_SECONDS

from .detector import AnomalyDetector

# ==== Constants ==================================================================

#: The most histories the node keeps in one scope: with its index, a quarter
#: of the scope's 64-key pool, which every node of every pipeline shares.
MAX_HISTORIES = 15

#: The state key listing the scope's histories: ``{history key: last listed (epoch seconds)}``.
INDEX_KEY = 'anomaly_detector.histories'

#: The index lives the state store's longest ttl from its last write. It is
#: written again after every history write, so it outlives every history it
#: lists (a history's ttl is at most the longest one, counted from its write).
_INDEX_TTL = float(CONST_STATE_MAX_TTL_SECONDS)


def history_key(series: str, member: str = '') -> str:
    """
    The state key of one history: named by the series it watches, never by a node.

    Args:
        series: The configured Series name.
        member: The series field's value for a document that carries it, else ''.

    Returns:
        ``anomaly_detector.history:<series>``, or ``.../<series>/<member>``;
        each part percent-escaped, so no Series name or field value can spell
        another history's key.
    """
    # Each part escaped whole ('/' included), so the one separator below is unambiguous
    key = f'anomaly_detector.history:{quote(series, safe="")}'
    return f'{key}/{quote(member, safe="")}' if member else key


class IInstance(IInstanceBase):
    """
    Instance handler for Anomaly Detector node.

    Processes individual documents and text, checking numeric values
    for anomalies and annotating results with severity classifications.
    """

    def open(self, obj: Entry):
        """Initialize instance for a new object."""
        pass

    def _series_of(self, metadata: Mapping[str, Any]) -> Tuple[str, str]:
        """
        The history a document's value belongs to.

        Args:
            metadata: The document's metadata.

        Returns:
            ``(series, member)``: the call's ``series``, and the metadata value
            named by ``seriesField`` ('' when no field is set or the document
            does not carry it).
        """
        # The field's value, when the call names a field and the document carries a non-empty one
        field = self.settings.seriesField
        if field:
            named = metadata.get(field)
            if named is not None and str(named) != '':
                return self.settings.series, str(named)
        return self.settings.series, ''

    def _with_detector(self, history: Tuple[str, str], score) -> Any:
        """
        Run ``score(detector)`` on a history's detector under its lock, writing the window back.

        Args:
            history: ``(series, member)``, as ``_series_of`` names it.
            score: ``(AnomalyDetector) -> result``; scores the call's values in order.

        Returns:
            What ``score`` returned.

        Raises:
            RuntimeError: The value starts a history the scope has no room
                for (``MAX_HISTORIES`` others are listed and alive).
        """
        # Step 1: the history's window, read and written back under its lock
        key = history_key(*history)
        with self.state.lock(key):
            stored = self.state.get(key)
            detector = AnomalyDetector(self.settings, stored)
            result = score(detector)

            # Step 2: only a call that added a value writes, and only once the
            # history is listed (a new one is refused here, before its first write)
            if detector.changed:
                self._list_and_write(key, history, detector.to_state())
        return result

    def _list_and_write(self, key: str, history: Tuple[str, str], window: Any) -> None:
        """
        List a history in the scope's index and write its window, both under the index's lock.

        The index bounds how many histories the node keeps in the caller's
        shared pool. A history not listed yet takes a place, and when the
        index is full, the entries whose history has expired give theirs up
        first, oldest first. The history's own write happens before the
        index's lock is released: another call that finds the index full
        reads a history as expired only when it is not stored, so an
        admission whose window is not written yet cannot be taken for an
        expired one and lose its place. A new history is listed before its
        window is written, so a write that fails between the two leaves an
        entry that reads as expired, never a window no entry lists. The
        index is written again after every history write, with the longest
        ttl: a value's deadline counts from its write, so the index's is the
        later one, and it outlives every history it lists.

        Args:
            key: The history's state key.
            history: ``(series, member)``, named in a refusal.
            window: The detector's state to store under ``key``.

        Raises:
            RuntimeError: ``MAX_HISTORIES`` other histories are listed and alive.
        """
        # Step 1: the index, read and written under its own lock (always taken
        # inside a history's lock, never around one, so two calls never deadlock)
        now = time.time()
        with self.state.lock(INDEX_KEY):
            index = dict(self.state.get(INDEX_KEY) or {})
            listed = index.get(key)

            # Step 2: a new history on a full index: the expired ones leave first, oldest first
            if listed is None and len(index) >= MAX_HISTORIES:
                for other in sorted(index, key=lambda name: index[name]):
                    if len(index) < MAX_HISTORIES:
                        break
                    if self.state.get(other) is None:
                        del index[other]
                if len(index) >= MAX_HISTORIES:
                    name = '/'.join(part for part in history if part)
                    raise RuntimeError(
                        f'anomaly_detector: series {name!r} is refused: this scope already keeps '
                        f'{MAX_HISTORIES} anomaly histories, the most the node keeps in the 64 state keys '
                        'every node shares; one frees its place when it expires (the pipeline idle '
                        'timeout, 7 days at most, after its last value)'
                    )

            # Step 3: a new history takes its place in the index before its
            # window exists, so a failed window write leaves an entry that reads
            # as expired rather than a window the index does not count
            index[key] = now
            if listed is None:
                self.state.put(INDEX_KEY, index, ttl=_INDEX_TTL)

            # Step 4: the window, written before the index's lock is released,
            # so no other admission can read this history as expired meanwhile
            self.state.put(key, window)

            # Step 5: the index written after the window, with the longest ttl:
            # its deadline counts from this write, so it is later than the
            # window's and the index outlives every history it lists
            self.state.put(INDEX_KEY, index, ttl=_INDEX_TTL)

    def writeText(self, text: str):
        """
        Process text and check for anomalous numeric values.

        Attempts to parse numeric values from text, runs anomaly detection
        on the call's series, and annotates the output with detection results.
        Text with no number passes through without touching the series.
        """
        # Step 1: a number is scored against the call's Series history; other text passes untouched
        if AnomalyDetector.text_value(text) is None:
            result = text
        else:
            result = self._with_detector((self.settings.series, ''), lambda detector: detector.evaluate_text(text))

        # Step 2: preventDefault() raises, so it goes after the forward it guards
        self.instance.writeText(result)
        return self.preventDefault()

    def writeDocuments(self, documents: List[Doc]):
        """
        Process documents and check metric fields for anomalies.

        Reads the call's metric field from each document's metadata, scores
        each history's values in document order under that history's lock,
        and adds the results to the copies it forwards.
        """
        # Step 1: copies, and each document's metadata and history
        enriched: List[Doc] = [doc.model_copy(deep=True) for doc in documents]
        metadata: Dict[int, Dict[str, Any]] = {}
        by_history: Dict[Tuple[str, str], List[int]] = {}
        for index, doc in enumerate(enriched):
            if doc.metadata is None:
                continue
            metadata[index] = doc.metadata.model_dump()
            by_history.setdefault(self._series_of(metadata[index]), []).append(index)

        # Step 2: one read-modify-write per history
        results: Dict[int, Dict[str, Any]] = {}
        for history, indexes in by_history.items():

            def score(detector: AnomalyDetector, indexes=indexes) -> None:
                for index in indexes:
                    results[index] = detector.evaluate_document(metadata[index])

            self._with_detector(history, score)

        # Step 3: annotate and forward; preventDefault() suppresses the engine's
        # own forward of the un-enriched originals
        for index, result in results.items():
            target = enriched[index].metadata
            target.anomaly_score = result['score']
            target.anomaly_severity = result['severity']
            target.anomaly_is_anomalous = result['is_anomalous']
            if result.get('details'):
                target.anomaly_details = result['details']
        self.instance.writeDocuments(enriched)
        return self.preventDefault()

    def flush(self):
        """Nothing to finish: each write is scored and forwarded as it arrives, so a flush emits nothing."""
        # No output is held back between writes, so there is nothing to emit here
        pass

    def close(self):
        """Clean up instance state."""
        pass
