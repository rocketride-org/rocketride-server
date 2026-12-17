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

"""Keep the Telegram tests from installing anything.

``telegram/IEndpoint.py`` installs the node's requirements as it loads (a
source's endpoint polls before any ``IGlobal.beginGlobal`` runs). Its tests
import that module, and a unit test must neither install packages nor reach a
package index, so ``depends()`` does nothing for the tests in this directory.
The real ``depends`` module stays in place: only its function is swapped, and
put back after each test.
"""

import sys

import pytest


@pytest.fixture(autouse=True)
def no_install(monkeypatch):
    """Make ``depends()`` a no-op for one test; monkeypatch restores the real function afterwards."""
    monkeypatch.setattr(sys.modules['depends'], 'depends', lambda *a, **kw: None)
