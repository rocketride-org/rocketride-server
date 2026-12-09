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
The graph door's decoding of one large agtype value.

``UNWIND range(1, N) AS i RETURN collect(i)`` was one agtype value decoded by
a pure-Python parser before any bound: 49 s and +1,275 MiB at N = 1M, and an
operation's deadline did not stop it. A plain value now decodes by
``json.loads``; an annotated one is refused over the byte bound, and its parse
is stopped by the operation's deadline inside it.
"""

from __future__ import annotations

import time

import pytest

from ai.common.graph.age import TranslateMode, translate
from ai.common.graph.age import decode as agedecode
from ai.common.graph.age.decode import AgtypeTooLarge
from ai.egress.doors import graph
from ai.egress.doors.backend import KIND_OVERFLOW, KIND_QUERY, KIND_TIMEOUT, DoorQueryFailure


def test_a_value_too_large_to_decode_is_an_overflow_in_its_own_words():
    """The decoder's refusal answers as the byte cap's does (``overflow``), its sentence kept."""
    failure = graph._failure(AgtypeTooLarge('a result value is too large to decode: it is over 1 MiB'))
    assert isinstance(failure, DoorQueryFailure)
    assert failure.kind == KIND_OVERFLOW
    assert 'too large to decode' in str(failure)
    # Any other translation error stays a query failure
    assert graph._failure(agedecode.AgeTranslationError('agtype syntax error')).kind == KIND_QUERY


def _vertices(count):
    return (
        '[' + ', '.join(f'{{"id": {i}, "label": "P", "properties": {{"k": {i}}}}}::vertex' for i in range(count)) + ']'
    )


def test_the_operations_deadline_stops_the_parse_of_one_value():
    """The check _collect_rows runs before each row also runs inside the row's one value, and its failure is raised."""
    plan = translate('MATCH (n) RETURN n', mode=TranslateMode.SAFE, graph_name='g')
    batches = [[(_vertices(2000), False)], []]
    calls = []
    over = DoorQueryFailure(KIND_TIMEOUT, 'the graph operation ran over its timeout of 1 s and was stopped')

    def check():
        calls.append(1)
        if len(calls) == 3:
            raise over

    with pytest.raises(DoorQueryFailure) as info:
        graph._collect_rows(lambda n: batches.pop(0), plan, 10, check=check)
    assert info.value is over
    # Once before the row, then twice inside its parse (every 1,024 tokens of its ~38,000)
    assert len(calls) == 3


def test_a_large_plain_value_decodes_without_the_parser(monkeypatch):
    """collect() of a million ints: one json call, the parser never asked."""

    def no_grammar(*args, **kwargs):
        raise AssertionError('a plain value reached the parser')

    monkeypatch.setattr(agedecode, '_parse_agtype_strict', no_grammar)
    plan = translate('UNWIND range(1, 1000000) AS i RETURN collect(i) AS c', mode=TranslateMode.SAFE, graph_name='g')
    text = '[' + ', '.join(str(i) for i in range(1, 1_000_001)) + ']'
    batches = [[(text, False)], []]
    started = time.perf_counter()
    rows, more = graph._collect_rows(lambda n: batches.pop(0), plan, 10, check=lambda: None)
    assert time.perf_counter() - started < 5.0
    assert not more
    assert rows[0]['c'][-1] == 1_000_000
    assert len(rows[0]['c']) == 1_000_000
