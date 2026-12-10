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
The statement scanner's cost stays linear in the text, on the shapes a node can send that could make it rescan.

The module states: "The scanner is linear in the text". A node sends up to
``MAX_STATEMENT_CHARS`` characters per call, and every call is scanned on a
doors worker (and the wire text again, with no size limit). The doors workers
serve every tenant, so the scan must stay linear for every shape. Each shape
below is timed at two sizes, in thread CPU time (``linear_time.py``); the larger
one, four times the text, must cost at most about four times as much (a factor
of 8 allowed for noise).

Not live: the scanner only (``RR_AUDIT_SOURCE=1`` runs it from this tree's source).
"""

from __future__ import annotations

import pytest

from ....linear_time import assert_linear_time
from ._source import statements

_st = statements()
_LIMIT = _st.MAX_STATEMENT_CHARS


def _fill(unit: str, total: int, head: str = 'SELECT ', tail: str = '') -> str:
    """``head`` + ``unit`` repeated to about ``total`` characters + ``tail``."""
    room = max(total - len(head) - len(tail), 0)
    return head + unit * (room // len(unit)) + tail


#: Shapes a node can send whose scan could rescan: an unterminated comment or dollar quote, continuations with
#: comments between, and the per-token path. The shapes that were once quadratic in the count-only scan are
#: database/test_statements.py's.
_SHAPES = {
    'continuation with comments between': lambda n: "SELECT 'a'" + "\n-- c\n'b'" * ((n - 20) // 9),
    'many tiny tokens': lambda n: _fill('1+', n, tail='1'),
    'unterminated block comment': lambda n: 'SELECT 1 ' + '/*' + 'x' * (n - 20),
    'unterminated dollar quote': lambda n: 'SELECT $a$' + '$a' * ((n - 20) // 2),
}


#: The two sizes, four times apart: a sixteenth and a quarter of the limit, so the heaviest shape takes seconds
#: under coverage, not minutes.
_SMALL, _LARGE = _LIMIT // 16, _LIMIT // 4


def _parse(text: str) -> None:
    try:
        _st.parse_statement(text, 'postgresql')
    except _st.StatementError:
        pass  # a shape refused is timed too


@pytest.mark.parametrize('shape', sorted(_SHAPES))
def test_the_scanner_is_linear_on_every_shape(shape):
    """Four times the text costs at most ~4x (8x allowed)."""
    make = _SHAPES[shape]
    assert_linear_time(_parse, make(_SMALL), make(_LARGE))


def test_the_wire_check_is_linear():
    """``one_wire_statement`` has no size limit (bound values lengthen the text): its cost stays linear too."""
    make = _SHAPES['many tiny tokens']

    def wire(text):
        _st.one_wire_statement(text, 'postgresql', 'select', rules=True)

    assert_linear_time(wire, make(_SMALL), make(_LARGE))
