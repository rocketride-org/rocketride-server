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

"""
Resolver-level gate tests for the OneDrive service's two destructive/public
flags (``allowHardDelete``, ``allowPublicSharing``). Both flags, and the
``ONEDRIVE`` AccessSpec that declares them, already exist from Task 1 —
these tests exercise them directly through ``resolve_microsoft_access``
rather than mocking Graph, since the IInstance methods that call
``require_flag`` are thin pass-throughs (see task-6-brief.md).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# core/ is a flat dir of engine-loaded modules (no __init__.py) and nodes/src is
# not on pytest's pythonpath, so import the module by adding its dir to sys.path.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'core'))
from microsoft_access import (  # noqa: E402
    ONEDRIVE,
    MicrosoftAccessError,
    resolve_microsoft_access,
)


def test_public_sharing_gate_on_allows():
    acc = resolve_microsoft_access({'access': 'write', 'allowPublicSharing': True}, ONEDRIVE)
    acc.require_flag('allowPublicSharing', 'onedrive_create_sharing_link (scope=anonymous)')  # must not raise


def test_both_gates_independent():
    # Enabling one flag must not implicitly enable the other.
    acc = resolve_microsoft_access({'access': 'write', 'allowHardDelete': True}, ONEDRIVE)
    acc.require_flag('allowHardDelete', 'x')  # must not raise
    with pytest.raises(MicrosoftAccessError, match='allowPublicSharing'):
        acc.require_flag('allowPublicSharing', 'y')
