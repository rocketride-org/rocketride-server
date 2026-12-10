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
A number a database returned, as a tool's JSON answer carries it: exactly, never rounded through a float.

The database tools (``ai.common.database.db_connection.sanitize_value``) and the graph tools
(``ai.common.graph.GraphInstanceBase._sanitize_value``) both answer with it, so one value reads the same from either.

No engine imports: safe to load standalone in node unit tests.
"""

from __future__ import annotations

import decimal
import math
import operator
from typing import Any

__all__ = ['json_number']


def json_number(val: Any) -> Any:
    """
    A number a database returned, as JSON carries it exactly: never rounded through a float, never ``inf``.

    - An integral number of a type of its own (a numpy integer, anything with ``__index__``) is the ``int`` it equals:
      JSON carries an integer of any size exactly, where a float keeps 53 bits.
    - A ``Decimal`` (NUMERIC, DECIMAL, MONEY on every driver) is the float it equals when that float is finite and reads
      back as the same decimal value (``Decimal(repr(f)) == value``): an ordinary value (12.50, 0.1, 1e300) stays a
      JSON number, as before. Any other is its exact decimal text, a string: one beyond float range (1E+400, which a
      float makes ``inf``), one with more digits than a float holds (12345678901234567890.5, whose float drops the
      last digits), and NaN or Infinity (no JSON number).
    - Any other value with ``__float__`` follows the same rule: its float when the float equals it, else its text.

    A Python ``int`` or ``float`` is returned by the callers as it is and never reaches here, and a numeric string a
    driver returns stays the string it is: both are already exact.

    Args:
        val: A numeric value of a result row that is not a Python ``int``, ``float`` or ``bool``.

    Returns:
        An ``int``, a finite ``float`` equal to the value, or the value's exact text.
    """
    if hasattr(val, '__index__') and not isinstance(val, decimal.Decimal):
        try:
            return operator.index(val)
        except TypeError:
            pass
    try:
        number = float(val)
    except (TypeError, ValueError, OverflowError):
        return str(val)
    if not math.isfinite(number):
        return str(val)
    if isinstance(val, decimal.Decimal):
        return number if decimal.Decimal(repr(number)) == val else str(val)
    try:
        return number if number == val else str(val)
    except Exception:
        return str(val)
