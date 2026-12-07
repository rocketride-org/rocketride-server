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
Shared fixtures for the ``ai.common.models`` tests.

The facades acquire their local weights from one process-wide registry
(``ai.common.models.shared``, R27). A test's stand-in loader would otherwise
leave its stand-in model there for the next test that names the same model,
so each test gets a registry of its own, and a model nobody uses is dropped
at once.
"""

import pytest


@pytest.fixture(autouse=True)
def _fresh_shared_models(monkeypatch):
    """Give the test its own registry of shared local weights, with no idle hold."""
    from ai.common.models import shared

    monkeypatch.setattr(shared, '_slots', {})
    monkeypatch.setattr(shared, 'CONST_MODEL_IDLE_SECONDS', 0.0)
