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
A test's missing prerequisite: a skip in a bare checkout, a failure where every prerequisite must be there (R357).

A test that needs something a bare source checkout lacks (the built
nodetest beside the engine, the engine's source beside the tests) skips
there, saying why. A gate must not pass by skipping it, so where
:data:`STRICT_ENV` is ``1`` (the builder's test tasks set it, and so do the
gates' own pytest runs), the same reason is a failure.
"""

from __future__ import annotations

import os

import pytest

#: The variable that turns a missing prerequisite into a failure.
STRICT_ENV = 'RR_TEST_STRICT'


def missing(reason: str) -> None:
    """
    Stop the test for a missing prerequisite: skip it, or, where :data:`STRICT_ENV` is ``1``, fail it.

    Args:
        reason: What is missing and what puts it there.

    Raises:
        pytest.skip.Exception: In a bare checkout.
        pytest.fail.Exception: Where every prerequisite must be there.
    """
    if os.environ.get(STRICT_ENV) == '1':
        pytest.fail(f'{reason} ({STRICT_ENV}=1: a missing prerequisite is a failure here)')
    pytest.skip(reason)
