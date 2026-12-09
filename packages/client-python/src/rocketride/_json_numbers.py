# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
One numeric policy for reading JSON that other tools will read too.

Python's ``json`` accepts ``NaN``, ``Infinity`` and ``-Infinity`` as literals and turns an
overflowing exponent such as ``1e400`` into ``inf``. None of the four is JSON, and the difference
is not theoretical: ``JSON.parse`` in the TypeScript client raises on the ``Infinity`` literal, so
a file that one client reads is a syntax error to the other.

Both halves are needed, and one without the other reads as a fix while leaving the hole open:

* ``reject_json_constant`` covers the named literals, which ``parse_constant`` sees;
* ``parse_finite_float`` covers the ones arithmetic produces -- ``1e400`` arrives through
  ``parse_float`` as a finite-looking literal and becomes ``inf`` without it.

Used by ``pipediff`` for a ``.pipe`` read and by the ``validate`` command. What does NOT take this
policy is named in the module that skips it, rather than left for a reader to discover.

Functions:
    parse_finite_float: Python's float rounding, refusing overflow and underflow-to-zero.
    reject_json_constant: Refuse NaN, Infinity and -Infinity.
"""

from __future__ import annotations

import math

__all__ = ['parse_finite_float', 'reject_json_constant']


def parse_finite_float(literal: str) -> float:
    """
    Parse a JSON float, refusing one that cannot be held as a finite binary64.

    Args:
        literal: The number exactly as the file spells it.

    Returns:
        The value, with Python's ordinary rounding.

    Raises:
        ValueError: When the literal overflows to infinity, or when a nonzero coefficient
            underflows to zero -- either would make two different inputs the same value.
    """
    number = float(literal)
    if not math.isfinite(number):
        raise ValueError(f'numeric literal {literal!r} is outside the supported finite float range')
    # The coefficient decides, not the exponent: 0e-9999 and -0e9999 are legitimate zeros, while a
    # nonzero coefficient that lands on 0.0 has underflowed.
    coefficient = literal.lower().split('e', 1)[0]
    if number == 0.0 and any(digit in '123456789' for digit in coefficient):
        raise ValueError(f'numeric literal {literal!r} underflows the supported finite float range')
    return number


def reject_json_constant(literal: str) -> None:
    """
    Refuse Python's permissive NaN/Infinity extensions to JSON syntax.

    Args:
        literal: The constant the parser met.

    Raises:
        ValueError: Always; the caller turns it into that file's refusal.
    """
    raise ValueError(f'non-JSON numeric constant {literal!r}')
