# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
Review 327i M3 and L1: prequote's NULL-literal pass and the depth of a bound list.

M3: the pass that finds which lists psycopg2 writes as ``'{NULL,...}'`` visits
each element once, bottom-up, with no recursion, yielding and looking at the
deadline every chunk as the writing does; a list nested past
``MAX_LIST_DEPTH`` (PostgreSQL's 6 array dimensions) is refused in words at
any size, never a RecursionError. L1: nested lists of only NULLs are written
byte for byte as psycopg2 2.9's own ``adapt()`` writes them, offline.
"""

from __future__ import annotations

import pytest

psycopg2 = pytest.importorskip('psycopg2')
from psycopg2.extensions import adapt  # noqa: E402

from ai.egress.doors import prequote as prequote_module  # noqa: E402
from ai.egress.doors.prequote import (  # noqa: E402
    MAX_LIST_DEPTH,
    PREQUOTE_CHUNK,
    PREQUOTE_ELEMENTS,
    TOO_DEEP,
    prequote,
    prequote_values,
)


def _nested(depth, leaf):
    """``leaf`` inside ``depth`` lists in all (depth 1 is ``[leaf]``)."""
    value = [leaf]
    for _ in range(depth - 1):
        value = [value]
    return value


# ==== L1: lists of only NULLs at any depth, as psycopg2 writes them ===============


@pytest.mark.parametrize(
    'value',
    [
        [None],
        [None, None],
        [[None], [None]],
        [[[None]], [[None, None]]],
        [None, [None]],
        [[None, None], [None]],
        [[None], []],
        [[None], [1]],
        [[], []],
        [[[None], [None]], [[None], [2]]],
        [None, [None, [None]], 3],
        _nested(MAX_LIST_DEPTH, None),
    ],
)
def test_lists_of_nulls_at_every_depth_are_written_as_psycopg2_writes_them(value):
    assert prequote(value, None, lambda: None).quoted == adapt(value).getquoted()


def test_a_frame_sized_list_of_nested_nulls_is_psycopg2s_bytes():
    # Past the threshold, so the door writes it; psycopg2 writes the same list in one call
    value = [[None] * 100 for _ in range(PREQUOTE_ELEMENTS // 100 + 1)]
    assert prequote(value, None, lambda: None).quoted == adapt(value).getquoted()
    mixed = value + [[None, 1]]
    assert prequote(mixed, None, lambda: None).quoted == adapt(mixed).getquoted()


# ==== M3: one pass, yielding, under the deadline ===================================


def test_the_null_pass_looks_at_the_deadline_every_chunk(monkeypatch):
    # Only NULLs, nested: the earlier scan ran with no deadline at all (and once again at every level)
    value = [[[None] * 50 for _ in range(10)] for _ in range(100)]  # 50,000 NULLs, 3 levels
    checks = []
    prequote(value, None, lambda: checks.append(1))
    # The NULL pass and the writing each tick per element: a check at least every chunk of either
    elements = 50_000 + 1_000 + 100
    assert len(checks) >= (2 * elements) // PREQUOTE_CHUNK - 1


def test_a_deadline_past_stops_the_null_pass_before_anything_is_written(monkeypatch):
    value = [[None] * 1_000 for _ in range(100)] + [[1]]
    written = []
    real = prequote_module._null_lists

    def watched(items, tick):
        try:
            return real(items, tick)
        finally:
            written.append('null pass ended')

    monkeypatch.setattr(prequote_module, '_null_lists', watched)

    def over():
        raise TimeoutError('past the deadline')

    with pytest.raises(TimeoutError):
        prequote(value, None, over)
    assert written == ['null pass ended']


def test_the_null_pass_visits_each_element_once_whatever_the_nesting():
    # A list nested to the limit, NULLs at every level, one value at the bottom: the earlier scan was depth x size
    ticks = []
    value = _nested(MAX_LIST_DEPTH - 1, [None] * 2_000 + [1])
    value[0].extend([None] * 2_000)
    prequote_module._null_lists(value, lambda: ticks.append(1))
    assert len(ticks) == 2_000 + 1 + 2_000 + (MAX_LIST_DEPTH - 1)


# ==== M3: the depth, refused in words =============================================


@pytest.mark.parametrize('size', [1, PREQUOTE_ELEMENTS])
def test_a_list_nested_past_the_limit_is_refused_in_words_at_any_size(size):
    deep = _nested(MAX_LIST_DEPTH + 1, None)
    deep_leaf = deep
    for _ in range(MAX_LIST_DEPTH):
        deep_leaf = deep_leaf[0]
    deep_leaf.extend([1] * (size - 1))
    with pytest.raises(ValueError) as refused:
        prequote_values([deep], None, lambda: None)
    assert str(refused.value) == TOO_DEEP and str(MAX_LIST_DEPTH) in TOO_DEEP and 'MAX_LIST_DEPTH' in TOO_DEEP
    # At the limit it is taken, as psycopg2 writes it
    at_limit = _nested(MAX_LIST_DEPTH, 1)
    assert prequote_values([at_limit], None, lambda: None) == [at_limit]


def test_a_very_deep_list_is_a_refusal_never_a_recursion_error():
    deep = _nested(50_000, None)
    with pytest.raises(ValueError, match='nests more than'):
        prequote_values({'p1': deep}, None, lambda: None)
    big = [deep] + [0] * PREQUOTE_ELEMENTS
    with pytest.raises(ValueError, match='nests more than'):
        prequote_values([big], None, lambda: None)
