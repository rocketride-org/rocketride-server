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
that could make it rescan is timed at two sizes, in thread CPU time
(``linear_time.py``); the larger one, four times the text, must cost at most
about four times as much (a factor of 8 allowed for noise). The full-size statement must also stay quick: within a
fixed multiple of a plain Python pass over the same text, in the same thread CPU
time, so the bound scales with the machine. The wire check, which has no size
limit, is timed past the statement limit, the case it is about. Each check is
also shown failing on a stand-in that breaks its rule: a quadratic scan fails the
growth ratio, and a linear scan with too many passes fails the quick bound.

Not live: the scanner only (``RR_AUDIT_SOURCE=1`` runs it from this tree's source).
"""

from __future__ import annotations

from statistics import median
from time import thread_time
from typing import Callable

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


#: The shapes timed for growth, those whose scan could rescan: an unterminated comment or dollar quote, continuations
#: with comments between, and the per-token path. The shapes that were once quadratic in the count-only scan are
#: database/test_statements.py's.
_RESCAN_SHAPES = (
    'continuation with comments between',
    'many tiny tokens',
    'unterminated block comment',
    'unterminated dollar quote',
)


#: The two sizes, four times apart: a sixteenth and a quarter of the limit, so the heaviest shape takes seconds
#: under coverage, not minutes.
_SMALL, _LARGE = _LIMIT // 16, _LIMIT // 4


def _parse(text: str) -> None:
    try:
        _st.parse_statement(text, 'postgresql')
    except _st.StatementError:
        pass  # a shape refused is timed too


@pytest.mark.parametrize('shape', _RESCAN_SHAPES)
def test_the_scanner_is_linear_on_every_shape(shape):
    """Four times the text costs at most ~4x (8x allowed)."""
    make = _SHAPES[shape]
    assert_linear_time(_parse, make(_SMALL), make(_LARGE))


def _walk(text: str) -> None:
    """The baseline: one plain Python pass over the text, the cheapest per-character work the interpreter does."""
    for _ in text:
        pass


def _cpu(call: Callable[[str], object], text: str) -> float:
    """
    The thread CPU time of one ``call(text)`` (a busy machine's waits left out).

    Each of three samples is a batch of calls long enough to span several CPU-clock ticks (Windows steps thread time
    15.6 ms at a time, so one short call reads as zero), as ``linear_time.py`` batches; the median sample is divided
    by the batch's size.
    """
    repetitions = 1
    while True:
        started = thread_time()
        for _ in range(repetitions):
            call(text)
        elapsed = thread_time() - started
        if elapsed >= 0.125:
            break
        repetitions *= 2
    samples = [elapsed]
    for _ in range(2):
        started = thread_time()
        for _ in range(repetitions):
            call(text)
        samples.append(thread_time() - started)
    return median(samples) / repetitions


#: The full-size scan's bound, in passes of :func:`_walk` over the same text. The costliest shape (many tiny tokens)
#: scans in about 170 passes; 600 keeps the old bound's headroom on any machine.
_QUICK_PASSES = 600


def _assert_quick(call: Callable[[str], object], text: str, label: str) -> None:
    """
    ``call(text)`` costs at most :data:`_QUICK_PASSES` plain passes over the same text (:func:`_walk`), both timed
    here in thread CPU time, so the bound is the machine's own.
    """
    call(text[:1000])  # warm
    t_call = _cpu(call, text)
    t_walk = max(_cpu(_walk, text), 1e-6)
    assert t_call < _QUICK_PASSES * t_walk, (
        f'{label}: {t_call:.2f}s CPU for {len(text)} characters, {t_call / t_walk:.0f} plain passes over the text'
    )


def _wire(text: str) -> None:
    _st.one_wire_statement(text, 'postgresql', 'select', rules=True)


def _wire_sizes(base: int) -> tuple[int, int]:
    """The wire check's two sizes: 1.25x and 5x ``base`` (the statement limit in the real case), four times apart."""
    return base * 5 // 4, base * 5


@pytest.mark.parametrize('shape', sorted(_SHAPES))
def test_the_full_statement_scans_within_a_multiple_of_a_plain_pass(shape):
    """The largest statement a node may send scans within _QUICK_PASSES plain passes over the same text."""
    large = _SHAPES[shape](_LIMIT - 64)
    assert len(large) <= _LIMIT
    _assert_quick(_parse, large, shape)


def test_the_wire_check_is_linear_past_the_statement_limit():
    """``one_wire_statement`` has no size limit (bound values lengthen the text): past the limit it stays linear.

    Both sizes are past the statement limit, the case the test is about (1.25x and 5x it).
    """
    make = _SHAPES['many tiny tokens']
    small_size, large_size = _wire_sizes(_LIMIT)
    small, large = make(small_size), make(large_size)
    assert len(small) > _LIMIT
    assert_linear_time(_wire, small, large)


# -- the checks above, each shown failing on a stand-in that breaks its rule ------------------------------------------


def _quadratic(stride: int) -> Callable[[str], object]:
    """
    A deliberately quadratic stand-in: a copy of the text's tail at every ``stride``-th character.

    Its cost grows with the square of the length (n / stride copies of up to n characters), with a constant small
    enough that it ends in seconds at the sizes used here.
    """

    def scan(text: str) -> object:
        tails = 0
        for start in range(1, len(text), stride):
            tails += len(text[start:])
        return tails

    return scan


#: The stand-ins' size: big enough that the smaller text takes milliseconds, small enough that all three end in seconds
_STAND_IN_SIZE = 250_000


def test_a_quadratic_scanner_fails_the_linearity_check():
    make = _SHAPES['many tiny tokens']
    with pytest.raises(AssertionError):
        assert_linear_time(_quadratic(100), make(_STAND_IN_SIZE // 4), make(_STAND_IN_SIZE))


def test_a_linear_but_slow_scanner_fails_the_quick_bound():
    # Linear (each pass is), but more plain passes than the bound allows
    passes = 2 * _QUICK_PASSES

    def slow(text: str) -> None:
        for _ in range(passes):
            _walk(text)

    with pytest.raises(AssertionError, match='plain passes over the text'):
        _assert_quick(slow, _SHAPES['many tiny tokens'](_STAND_IN_SIZE // 10), 'slow')


def test_a_quadratic_wire_check_fails_the_linearity_check():
    # The wire case's own sizes, scaled down from the statement limit
    small_size, large_size = _wire_sizes(_STAND_IN_SIZE // 4)
    make = _SHAPES['many tiny tokens']
    with pytest.raises(AssertionError):
        assert_linear_time(_quadratic(100), make(small_size), make(large_size))
