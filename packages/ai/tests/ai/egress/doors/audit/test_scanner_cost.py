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
The statement scanner's cost stays linear in the text, on every shape a node can send.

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


#: Shapes a node can send. Each takes a size and returns the text.
_SHAPES = {
    'nested comment openers': lambda n: _fill('/*', n - 20, tail='') + '*/' * 0,
    'nested comments closed': lambda n: 'SELECT ' + '/*' * (n // 8) + '*/' * (n // 8) + ' 1',
    'string continuations by newline': lambda n: _fill("'a'\n", n),
    'E-string continuations': lambda n: "SELECT E'a'" + "\n'\\''" * ((n - 20) // 6),
    'continuation with comments between': lambda n: "SELECT 'a'" + "\n-- c\n'b'" * ((n - 20) // 9),
    'many dollar quotes': lambda n: _fill('$a$x$a$,', n, tail='1'),
    'dollar opener lookalikes': lambda n: _fill('$a', n),
    'long dollar tag': lambda n: 'SELECT $' + 'a' * (n // 2 - 10) + '$x$' + 'a' * (n // 2 - 10) + '$',
    'unicode escapes U&': lambda n: _fill("U&'\\0041' UESCAPE '\\',", n, tail="''"),
    'quoted identifiers with UESCAPE': lambda n: _fill('U&"a" UESCAPE \'!\',', n, tail='1'),
    'many placeholders': lambda n: _fill('$1,', n, tail='1'),
    'many tiny tokens': lambda n: _fill('1+', n, tail='1'),
    'one long string': lambda n: "SELECT '" + 'x' * (n - 20) + "'",
    'backslashes in E string': lambda n: "SELECT E'" + '\\\\' * ((n - 20) // 2) + "'",
    'semicolons in comments': lambda n: _fill('/*;*/', n, tail='1'),
    'dash comments': lambda n: _fill('--x\n', n, tail='1'),
    'unterminated block comment': lambda n: 'SELECT 1 ' + '/*' + 'x' * (n - 20),
    'unterminated dollar quote': lambda n: 'SELECT $a$' + '$a' * ((n - 20) // 2),
    'non-ASCII identifiers': lambda n: _fill('é$é ', n),
    'numbers with underscores': lambda n: _fill('1_0_0_0+', n, tail='1'),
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


@pytest.mark.parametrize('shape', ['many tiny tokens', 'many placeholders', 'string continuations by newline'])
def test_the_wire_check_is_linear(shape):
    """``one_wire_statement`` has no size limit (bound values lengthen the text): its cost stays linear too."""
    make = _SHAPES[shape]

    def wire(text):
        _st.one_wire_statement(text, 'postgresql', 'select', rules=True)

    assert_linear_time(wire, make(_SMALL), make(_LARGE))
