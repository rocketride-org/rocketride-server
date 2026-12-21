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
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""Count the work a function does, not the time it takes: the lines of it that run for one call."""

from __future__ import annotations

import sys
from typing import Any, Callable, Tuple


def lines_run(function: Callable[..., Any], call: Callable[[], Any]) -> Tuple[Any, int]:
    """
    Run ``call``, and count the lines of ``function`` that run meanwhile, in every call of it.

    The count is the same on any machine and under any load, which a time is not. Work done in C (a search in a
    string, a regular expression) counts as the one line that asked for it.

    Args:
        function: The function whose lines are counted.
        call: What runs it.

    Returns:
        What ``call`` returned, and the count.
    """
    code, count = function.__code__, 0

    def line(frame, event, arg):
        nonlocal count
        if event == 'line':
            count += 1
        return line

    def enter(frame, event, arg):
        return line if frame.f_code is code else None

    before = sys.gettrace()
    sys.settrace(enter)
    try:
        result = call()
    finally:
        sys.settrace(before)
    return result, count
