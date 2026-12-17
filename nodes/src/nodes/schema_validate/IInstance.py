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

import copy
from typing import Any, Dict

from rocketlib import Entry, IInstanceBase
from ai.common.schema import Answer

from .validate import validate_payload


class IInstance(IInstanceBase):
    """Validate fact answers by this call's rules; the control holds nothing (no IGlobal)."""

    # Validated payloads collected since the last flush, emitted by flush.
    # Each entry is (expectJson: bool, payload), or (None, a failed call's copied Answer)
    # — see writeAnswers/flush.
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
        entry; everything else (plain text, a failed call's error, non-fact JSON) is forwarded
        unchanged. Records are never dropped.

        Only JSON-lane answers (``isJson()`` — i.e. ``expectJson``) are treated
        as facts. A plain-text answer whose text merely looks like JSON is left
        on the text lane verbatim, preserving its ``expectJson=False`` flag. A
        JSON-lane answer whose value is a bare scalar (not a dict/list) carries
        no fact to validate and is re-emitted as text (``expectJson=False``) —
        its content is unchanged but its lane flag flips.

        The payload (or a copy of a failed call's ``Answer``) is kept here, not the
        object itself, so nothing depends on the engine reusing the object after this call returns.
        """
        # A failed model call or agent run carries an error and no text: it goes on as it came
        if answer is not None and answer.error is not None:
            self.pending.append((None, copy.deepcopy(answer)))
            self.preventDefault()
            return

        payload = None
        if answer is not None and answer.isJson():
            try:
                payload = answer.getJson()
            except ValueError:
                payload = None

        if isinstance(payload, (dict, list)):
            self.pending.append((True, validate_payload(payload, self.validation)))
        else:
            # Plain text, empty, or non-fact JSON scalar — pass through verbatim.
            self.pending.append((False, answer.getText() if answer is not None else ''))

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

        # Re-emit each answer on the lane it arrived on: JSON stays JSON, text stays text
        for expect_json, data in pending:
            if expect_json is None:
                # A failed call's answer, unchanged
                self.instance.writeAnswers(data)
                continue
            out = Answer(expectJson=expect_json)
            out.setAnswer(data)
            self.instance.writeAnswers(out)

    def close(self):
        self.pending = None
