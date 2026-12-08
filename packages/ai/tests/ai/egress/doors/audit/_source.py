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
The scanner module under audit: the usual import, or (``RR_AUDIT_SOURCE=1``) this tree's own source file.

``statements.py`` is standard-library only, so the audit can run it from the
source of the tree under audit with any embedded engine interpreter, before
an engine of that tree is built: the module is loaded by file path from
``packages/ai/src`` next to these tests, never from whatever ``ai`` the
interpreter's dist carries.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from types import ModuleType


def statements() -> ModuleType:
    """``ai.common.database.statements``: from this tree's source with ``RR_AUDIT_SOURCE=1``, else imported."""
    if os.environ.get('RR_AUDIT_SOURCE') != '1':
        from ai.common.database import statements as module

        return module
    name = 'rr_audit_statements_source'
    if name in sys.modules:
        return sys.modules[name]
    path = Path(__file__).resolve().parents[5] / 'src' / 'ai' / 'common' / 'database' / 'statements.py'
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module
