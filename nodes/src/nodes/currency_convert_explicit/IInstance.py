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

from rocketlib import warning, Entry, IInstanceBase
from ai.common.schema import Answer
from ai.common.utils.answer_json import replace_answer_json

from .convert import convert_payload


class IInstance(IInstanceBase):
    # Answers collected since the last flush, emitted by flush.
    # Each entry is (answer, converted): the node's copy of the answer, and its
    # converted JSON, or None for an answer that passes through — see writeAnswers/flush.
    pending: list = None

    def open(self, object: Entry):
        self.pending = []

    def _conversion(self) -> dict:
        """
        The normalised conversion settings this binding converts with, built once from its settings view.

        The resolver has applied the defaults and typed every value; the codes
        are stripped because the fact comparison is textual. Read through
        ``settings`` (never ``IGlobal.config``) so a caller's own values apply
        on a shared engine.
        """
        cached = getattr(self, '_conversion_cache', None)
        if cached is not None:
            return cached
        cfg = self.settings
        conversion = {
            'source_currency': str(cfg.source_currency or '').strip(),
            'target_currency': str(cfg.target_currency or '').strip(),
            'rate': cfg.rate,
            'rate_date': str(cfg.rate_date or '').strip(),
            'amount_field': str(cfg.amount_field or '').strip() or 'amount',
            'currency_field': str(cfg.currency_field or '').strip() or 'currency',
            'decimals': cfg.decimals,
        }
        # Conversion is opt-in: a blank code is loud but never fatal; the
        # answers pass through unchanged (convert_fact handles the blank)
        if not conversion['source_currency'] or not conversion['target_currency']:
            warning(
                'currency_convert_explicit: both source_currency and target_currency '
                'must be set; answers will pass through unchanged.'
            )
        self._conversion_cache = conversion
        return conversion

    def writeAnswers(self, answer: Answer):
        """Collect and convert an incoming answer; emit happens in ``flush``.

        We take ownership of the ``answers`` lane by calling ``preventDefault``
        (mirrors the ``anonymize`` node): the engine's default pass-through is
        suppressed and this node re-emits every record itself in ``flush``, so
        each answer appears exactly once. Source-currency fact records are
        enriched with a ``converted`` value plus provenance; everything else
        (plain text, non-fact JSON, non-matching currencies) is forwarded
        unchanged. Records are never dropped.

        Only JSON-lane answers (``isJson()`` — ``expectJson``, or a JSON item)
        are treated as facts. A plain-text answer whose text merely looks like
        JSON is left verbatim, preserving its ``expectJson=False`` flag.

        Every answer is re-emitted whole: a converted one has its JSON replaced
        (``replace_answer_json``), every other item (images, audio, video, tool calls)
        left in place and in order, and its ``stopReason``, ``error`` and
        ``tokens`` kept; any other passes through unchanged.

        A copy of the answer is kept here, so nothing depends on the engine
        reusing the object after this call returns.
        """
        # The node's own copy: the payload is read from it, so nothing is changed under the sender
        answer = answer.model_copy(deep=True)
        payload = None
        if answer.isJson():
            try:
                payload = answer.getJson()
            except ValueError:
                payload = None

        converted = convert_payload(payload, self._conversion()) if isinstance(payload, (dict, list)) else None
        # Plain text / scalar JSON carries no currency — it passes through as it came
        self.pending.append((answer, converted))

        # Suppress the engine's default forward; we emit in flush().
        self.preventDefault()

    def flush(self):
        """Emit the answers converted since the last flush, each once, and start a new batch.

        A flush may run more than once per object: a second one in a row has
        nothing collected and emits nothing.
        """
        # Take the batch and start the next one empty before writing, so each
        # answer goes out exactly once whatever a later flush does
        pending, self.pending = self.pending, []

        # Re-emit each answer whole: a converted one with its new JSON, every other as it came
        for answer, converted in pending:
            self.instance.writeAnswers(answer if converted is None else replace_answer_json(answer, converted))

    def close(self):
        self.pending = None
