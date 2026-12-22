# =============================================================================
# RocketRide Engine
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
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE OF ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
tool_pipe node instance.

Exposes a configurable tool to agents. When invoked, opens the sub-pipeline on
a new object of its own (getObject()), routes the input to all connected output
lanes, then flushes (closing) and closes the sub-pipeline in dependency order so
buffer-and-flush nodes (e.g. a join) emit their accumulated output into that
object's response before it is read. The node reads the whole response of that
object and returns the value of the configured return type; it removes nothing
from it. The sub-pipeline's responses stay out of the parent pipeline because
they are written to that separate object, never to the parent's.
"""

from __future__ import annotations

import json

from rocketlib import IInstanceBase, getObject, tool_function, debug
from rocketlib import IJson

from pydantic import ValidationError

from ai.common.schema import AnswerError
from ai.common.utils import normalize_tool_input


# Result type descriptions keyed by return_type config value.
_RETURN_TYPE_DESCRIPTIONS = {
    'text': 'Plain text result from the pipeline.',
    'answers': 'LLM-generated answer string from the pipeline.',
    'documents': 'JSON-serialised array of document objects from the pipeline.',
    'table': 'JSON-serialised table data from the pipeline.',
}


class IInstance(IInstanceBase):
    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['data'],
            'properties': {
                'data': {
                    'type': 'string',
                    'description': 'The input to send to the pipeline.',
                },
            },
        },
        description=lambda self: (
            str(self.settings.tool_description or '').strip() or 'Accepts a text input and returns the pipeline result.'
        ),
        output_schema=lambda self: {
            'type': 'object',
            'properties': {
                'result': {
                    'type': 'string',
                    'description': _RETURN_TYPE_DESCRIPTIONS.get(
                        self.settings.return_type,
                        'Result from the pipeline.',
                    ),
                },
            },
        },
    )
    def run_pipe(self, input_obj) -> dict:
        """Run the connected pipeline with the given input and return its result."""
        args = normalize_tool_input(input_obj)
        data = args.get('data')
        if not data:
            raise ValueError('tool_pipe: tool requires a non-empty `data` parameter')

        debug(f'tool_pipe: run_pipe invoked data_len={len(data)}')

        entry = getObject()
        opened = False
        try:
            self.instance.open(entry)
            opened = True
            self._send_to_connected_lane(data)
        except Exception as exc:
            debug(f'tool_pipe: sub-pipeline failed: {exc}')
            raise
        finally:
            if opened:
                try:
                    self.instance.closing()
                finally:
                    self.instance.close()

        response = _to_python_dict(entry.response)

        if not response:
            debug(
                'tool_pipe: sub-pipeline returned no data — ensure a response node is connected at the end of the sub-pipeline'
            )

        result = _extract_return_value(response, self.settings.return_type)

        debug(f'tool_pipe: returning result return_type={self.settings.return_type!r} result_len={len(result)}')
        return {'result': result}

    # ------------------------------------------------------------------
    # Lane routing
    # ------------------------------------------------------------------

    def _send_to_connected_lane(self, data: str) -> None:
        """Write data to all connected output lanes."""
        if self.instance.hasListener('questions'):
            from ai.common.schema import Question

            q = Question()
            q.addQuestion(data)
            self.instance.writeQuestions(q)

        if self.instance.hasListener('documents'):
            from ai.common.schema import Doc

            self.instance.writeDocuments([Doc(page_content=data)])

        if self.instance.hasListener('table'):
            self.instance.writeTable(data)

        if self.instance.hasListener('text'):
            self.instance.writeText(data)

        if self.instance.hasListener('answers'):
            from ai.common.schema import Answer

            answer = Answer()
            answer.setAnswer(data)
            self.instance.writeAnswers(answer)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _to_python_dict(response) -> dict:
    """Convert a C++ IJson/IDict response object to a plain Python dict."""
    if response is None:
        return {}
    try:
        return IJson.toDict(response)
    except Exception:
        return {}


def _extract_return_value(result: dict, return_type: str) -> str:
    """Extract the configured return lane value from the sub-pipeline result."""
    if not isinstance(result, dict):
        return str(result) if result is not None else ''

    value = result.get(return_type)

    # answers is a list — return the first item; a failed model call or agent run fails the tool call
    if return_type == 'answers' and isinstance(value, list):
        first = value[0] if value else ''
        failure = None
        if isinstance(first, dict) and isinstance(first.get('error'), dict):
            try:
                failure = AnswerError.model_validate(first['error'])
            except ValidationError:
                pass
        if failure is not None:
            raise RuntimeError(
                f'tool_pipe: the sub-pipeline answer is a failed model call or agent run: {failure.message}'
            )
        return str(first)

    # documents / table — serialise to JSON string for the agent
    if isinstance(value, (list, dict)):
        return json.dumps(value, ensure_ascii=False)

    return str(value) if value is not None else ''
