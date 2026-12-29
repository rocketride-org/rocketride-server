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
The JSON of an answer, replaced in place: what a node that rewrites an answer's JSON writes back.

The fact nodes (``currency_convert_explicit``, ``schema_validate``, ``normalize_facts``) read an
answer's JSON with ``getJson()``, change it, and send the answer on. The answer is a list of items,
so the change must land where the JSON was, with every other item (images, audio, video, tool
calls) and every field (``expectJson``, ``stopReason``, ``error``, ``tokens``) kept.
"""

from __future__ import annotations

from typing import Any, Optional, Union

from ai.common.schema import Answer, JsonItem, is_json_item, is_text_item

__all__ = ['replace_answer_json']


def replace_answer_json(answer: Answer, value: Optional[Union[dict, list]]) -> Answer:
    """
    Make ``value`` the JSON of ``answer`` (None: remove it), keeping every other item in its place.

    The JSON is what ``getJson()`` reads: the first JSON item, or, in an answer with none,
    its text items read as one JSON text. Those text items become one JSON item where the
    first of them stood. Media, tool calls, any other item and a second JSON item stay where
    they were, in order; ``expectJson``, ``stopReason``, ``error`` and ``tokens`` are kept.

    Args:
        answer: The caller's own copy of the answer; it is changed.
        value: The answer's new JSON, or None to leave only its other items.

    Returns:
        The same answer.
    """
    items = answer.items()
    at = next((i for i, item in enumerate(items) if is_json_item(item)), None)
    replaced = {at} if at is not None else {i for i, item in enumerate(items) if is_text_item(item)}
    first = min(replaced) if replaced else len(items)

    rebuilt: list[Any] = []
    for i, item in enumerate(items):
        if i == first and value is not None:
            rebuilt.append(JsonItem(value=value))
        if i not in replaced:
            rebuilt.append(item)
    if first == len(items) and value is not None:
        rebuilt.append(JsonItem(value=value))

    answer.setItems(rebuilt)
    return answer
