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

"""The engine's own ``ai.common.utils`` modules, for node tests that stand in for ``ai``.

A node test that replaces ``ai.common.utils`` with a stand-in still wants some of the real
functions on it: a session that keeps no cookie, the retry helper. It cannot import them by name
(``ai`` is the stand-in), and loading one file alone, with no package, breaks as soon as that file
imports a sibling: ``no_env_http`` imports ``.outbound`` and ``http_retry`` imports
``.no_env_http``, so a lone load fails with "attempted relative import with no known parent
package".

``real_utils`` loads the module as a member of a private package whose path is the real utils
folder, so its relative imports find the real sibling files, exactly as they do in the engine.
Nothing named ``ai`` is read or replaced, so the test's stand-ins stay as it made them. A change to
a utils module that these tests load (``no_env_http``, ``http_retry``, ``connection_origin`` and what they
import) runs
every user of this file: nodes/test/tool_github, tool_crustdata, store_astra, test_db_hydradb.py,
tool_mem0/test_tool_mem0_redirect.py and tool_pipedrive.
"""

from __future__ import annotations

import importlib
import sys
import types
from pathlib import Path

#: The engine's shared utilities folder in this tree.
UTILS = Path(__file__).resolve().parents[2] / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'utils'

#: The private package the real modules load under: not ``ai``, so no stand-in is touched.
_PACKAGE = '_nodes_test_real_utils'


def real_utils(name: str) -> types.ModuleType:
    """One real ``ai.common.utils`` module, loaded from its file with its relative imports resolved.

    Args:
        name: The module's name in the utils folder, without ``.py`` (``no_env_http``).

    Returns:
        The module, loaded once per process like any import; a sibling it imports is loaded beside it.
    """
    package = sys.modules.get(_PACKAGE)
    if package is None:
        package = types.ModuleType(_PACKAGE)
        package.__path__ = [str(UTILS)]
        sys.modules[_PACKAGE] = package
    return importlib.import_module(f'{_PACKAGE}.{name}')
