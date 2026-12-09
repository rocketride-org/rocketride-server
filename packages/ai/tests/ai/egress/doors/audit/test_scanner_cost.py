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
below is timed at two sizes; the larger one, four times the text, must cost at
most about four times as much (a factor of 8 allowed for noise). The full size
must also stay quick: within a fixed multiple of a plain Python pass over the
same text, timed in the same test, so the bound scales with the machine. A wall
time bound failed on a slow runner whose growth was linear. Each check is also
shown failing on a stand-in that breaks its rule: a quadratic scan fails the
growth ratio, and a linear scan with too many passes fails the quick bound.

Not live: the scanner only (``RR_AUDIT_SOURCE=1`` runs it from this tree's source).
"""

from __future__ import annotations

import time
from typing import Callable

import pytest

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


def _time(parse: Callable[[str], object], text: str, runs: int = 5) -> float:
    """The best of ``runs`` timings: a shape refused early takes well under a millisecond, where one slice lost to
    another process would double the ratio (a load flake).
    """
    best = float('inf')
    for _ in range(runs):
        start = time.perf_counter()
        try:
            parse(text)
        except _st.StatementError:
            pass
        best = min(best, time.perf_counter() - start)
    return best


def _parse(text: str) -> object:
    return _st.parse_statement(text, 'postgresql')


def _walk(text: str) -> None:
    """The baseline: one plain Python pass over the text, the cheapest per-character work the interpreter does."""
    for _ in text:
        pass


#: The full-size scan's bound, in passes of :func:`_walk` over the same text. The costliest shape (many tiny tokens)
#: scans in about 170 passes; 600 keeps the old bound's headroom (5 s against about 1.3 s) on any machine.
_QUICK_PASSES = 600


def _assert_linear(fn: Callable[[str], object], small: str, large: str, label: str, runs: int = 5) -> float:
    """
    Four times the text costs at most ~4x (8x allowed for noise): a growth ratio measured here, never a wall time.

    Args:
        fn: What is timed (the scanner, the wire check, or a stand-in).
        small: The text at the smaller size.
        large: The text at four times the smaller size.
        label: What the failure names.
        runs: The best of how many timings for each size.

    Returns:
        The large text's time, for the caller's own bound.
    """
    _time(fn, small[:1000])  # warm
    t_small = max(_time(fn, small, runs), 1e-4)
    t_large = _time(fn, large, runs)
    print(f'\n{label}: {len(small)} chars {t_small:.4f}s; {len(large)} chars {t_large:.4f}s; x{t_large / t_small:.1f}')
    assert t_large / t_small < 8.0, f'{label}: x{t_large / t_small:.1f} for 4x the text (not linear)'
    return t_large


def _assert_linear_and_quick(fn: Callable[[str], object], make: Callable[[int], str], label: str, size: int) -> None:
    """
    Linear (:func:`_assert_linear`) from a quarter of ``size`` to ``size``, and quick at ``size``: within
    :data:`_QUICK_PASSES` plain passes over the same text (:func:`_walk`), timed here, so the bound is the machine's own.
    """
    small, large = make(size // 4), make(size)
    t_large = _assert_linear(fn, small, large, label)
    t_walk = _time(_walk, large)
    print(f'{label}: {t_large / t_walk:.0f} plain passes over the text')
    assert t_large < _QUICK_PASSES * t_walk, (
        f'{label}: {t_large:.2f}s for {len(large)} characters, {t_large / t_walk:.0f} plain passes over the text'
    )


def _wire(text: str) -> object:
    return _st.one_wire_statement(text, 'postgresql', 'select', rules=True)


def _wire_sizes(base: int) -> tuple[int, int]:
    """The wire check's two sizes: 1.25x and 5x ``base`` (the statement limit in the real case), four times apart."""
    return base * 5 // 4, base * 5


@pytest.mark.parametrize('shape', sorted(_SHAPES))
def test_the_scanner_is_linear_and_quick_on_every_shape(shape):
    """Four times the text costs at most ~4x (8x allowed); the largest statement within _QUICK_PASSES plain passes."""
    assert len(_SHAPES[shape](_LIMIT - 64)) <= _LIMIT
    _assert_linear_and_quick(_parse, _SHAPES[shape], shape, _LIMIT - 64)


@pytest.mark.parametrize('shape', ['many tiny tokens', 'many placeholders', 'string continuations by newline'])
def test_the_wire_check_is_linear_past_the_statement_limit(shape):
    """``one_wire_statement`` has no size limit (bound values lengthen the text): 5x the limit stays linear.

    Both sizes are past the statement limit, the case the test is about (1.25x and 5x it), each timed best of 3,
    where a slow runner spent minutes on 2x and 8x, best of 5.
    """
    make = _SHAPES[shape]
    small_size, large_size = _wire_sizes(_LIMIT)
    small, large = make(small_size), make(large_size)
    assert len(small) > _LIMIT
    _assert_linear(_wire, small, large, f'wire {shape}', runs=3)


# -- the checks above, each shown failing on a stand-in that breaks its rule ------------------------------------------


def _quadratic(stride: int) -> Callable[[str], object]:
    """
    A deliberately quadratic stand-in: a copy of the text's tail at every ``stride``-th character.

    Its cost grows with the square of the length (n / stride copies of up to n characters), with a constant small
    enough that it ends in well under a second at the sizes used here.
    """

    def scan(text: str) -> object:
        tails = 0
        for start in range(1, len(text), stride):
            tails += len(text[start:])
        return tails

    return scan


#: The stand-ins' size: big enough that the smaller text takes milliseconds, small enough that all four end in seconds
_STAND_IN_SIZE = 250_000


def test_a_quadratic_scanner_fails_the_linearity_check():
    with pytest.raises(AssertionError, match='not linear'):
        _assert_linear_and_quick(_quadratic(100), _SHAPES['many tiny tokens'], 'quadratic', _STAND_IN_SIZE)


def test_a_linear_but_slow_scanner_fails_the_quick_bound():
    # Linear (each pass is), but more plain passes than the bound allows
    passes = 2 * _QUICK_PASSES

    def slow(text: str) -> None:
        for _ in range(passes):
            _walk(text)

    with pytest.raises(AssertionError, match='plain passes over the text'):
        _assert_linear_and_quick(slow, _SHAPES['many tiny tokens'], 'slow', _STAND_IN_SIZE // 10)


def test_a_quadratic_wire_check_fails_the_linearity_check():
    # The wire case's own sizes and runs, scaled down from the statement limit
    small_size, large_size = _wire_sizes(_STAND_IN_SIZE // 4)
    make = _SHAPES['many tiny tokens']
    with pytest.raises(AssertionError, match='not linear'):
        _assert_linear(_quadratic(100), make(small_size), make(large_size), 'quadratic wire', runs=3)
