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

from typing import Any, Dict

from rocketlib import Entry, IInstanceBase
from ai.common.schema import Answer
from ai.common.utils.answer_json import replace_answer_json

from .validate import validate_payload


class IInstance(IInstanceBase):
    """Validate fact answers by this call's rules; the control holds nothing (no IGlobal)."""

    # Answers collected since the last flush, emitted by flush.
    # Each entry is (answer, validated): the node's copy of the answer, and its
    # validated JSON, or None for an answer that passes through — see writeAnswers/flush.
    pending: list = None

    # This call's validation rules, built from its settings in beginInstance
    validation: Dict[str, Any] = None

    def beginInstance(self):
        """Read this call's settings and lower-case the metric keywords, which match against lower-cased labels.

        The schema supplies the defaults, the field-name lengths and the
        severity enums. What it cannot express is checked here and fails the
        call: a field name that is blank once stripped, and a keyword map
        whose values are not lists.

        Raises:
            ValueError: A field name is blank, or a category's keywords are not a list.
        """
        settings = self.settings
        fields = {}
        for key in ('amount_field', 'currency_field', 'metric_field', 'category_field'):
            fields[key] = settings[key].strip()
            if not fields[key]:
                raise ValueError(f'schema_validate: {key} must name a fact field; it is blank')
        for category, keywords in settings.category_metric_map.items():
            if not isinstance(keywords, list):
                raise ValueError(f'schema_validate: category_metric_map[{category!r}] must be a list of keywords')
        self.validation = {
            **fields,
            'category_metric_map': {
                str(category): [str(keyword).strip().lower() for keyword in keywords]
                for category, keywords in settings.category_metric_map.items()
            },
            'sign': settings.sign,
            'require_provenance': settings.require_provenance,
        }

    def endInstance(self):
        """Drop this call's rules."""
        self.validation = None

    def open(self, obj: Entry):
        self.pending = []

    def writeAnswers(self, answer: Answer):
        """Collect and validate an incoming answer; emit happens in ``flush``.

        We take ownership of the ``answers`` lane by calling ``preventDefault``
        (mirrors the ``anonymize`` node): the engine's default pass-through is
        suppressed and this node re-emits every record itself in ``flush``, so
        each answer appears exactly once. Fact records (dicts, or lists of them)
        are annotated with a ``validation`` block plus an appended provenance
        entry; everything else (plain text, non-fact JSON) is forwarded
        unchanged. Records are never dropped.

        Only JSON-lane answers (``isJson()`` — ``expectJson``, or a JSON item)
        are treated as facts. A plain-text answer whose text merely looks like
        JSON is left verbatim, preserving its ``expectJson=False`` flag. A
        JSON-lane answer whose value is a bare scalar (not a dict/list) carries
        no fact to validate and passes through as it came.

        Every answer is re-emitted whole: a validated one has its JSON replaced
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

        validated = validate_payload(payload, self.validation) if isinstance(payload, (dict, list)) else None
        # Plain text, empty, or non-fact JSON scalar — it passes through as it came
        self.pending.append((answer, validated))

        # Suppress the engine's default forward; we emit in flush().
        self.preventDefault()

    def flush(self):
        """Emit the answers validated since the last flush, each once, and start a new batch.

        A flush may run more than once per object: a second one in a row has
        nothing collected and emits nothing.
        """
        # Take the batch and start the next one empty before writing, so each
        # answer goes out exactly once whatever a later flush does
        pending, self.pending = self.pending, []

        # Re-emit each answer whole: a validated one with its new JSON, every other as it came
        for answer, validated in pending:
            self.instance.writeAnswers(answer if validated is None else replace_answer_json(answer, validated))

    def close(self):
        self.pending = None
