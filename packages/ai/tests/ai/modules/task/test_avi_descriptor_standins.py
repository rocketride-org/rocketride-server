# =============================================================================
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
A stand-in for ``ai.common.avi.descriptor`` is built from the real module, never by hand.

WHY THIS RULE HAS A TEST. A node loaded against stubbed platform modules cannot import that
module for real, so several test files install a stand-in for it. A hand-written stand-in
drifts the moment the real module grows a function a node starts importing, and when it
drifts, every case in that file dies at IMPORT time on ``cannot import name X`` — a failure
that names the function and says nothing about the node, in a file whose name may not even
mention the nodes it exercises.

It happened TWICE in one change, hours apart: ``tool_masky``'s stub lacked
``next_stream_index`` (19 cases), and ``test_vision_frame_failures.py`` lacked
``index_after_forwarded`` (36 cases). The second reached a MERGED tip, because the file is
named for "vision" rather than for a node and so was outside the selection that had been
run. Adding the missing name to each by hand would have fixed the day and left the next
one exactly as likely.

So ``nodes/test/_avi_descriptor_stub.py`` builds the stand-in from the real module's own
public names, read out of its source (parsed, not imported — the environments that need a
stand-in are the ones where importing it fails). A test says only what it cares about and
gets the rest. This test holds every stand-in to that, by reading the test tree.
"""

from __future__ import annotations

import io
import re
from pathlib import Path
from typing import List

#: packages/ai/tests/ai/modules/task -> the tree's root
_REPO_ROOT = Path(__file__).resolve().parents[6]

#: The trees that may hold a stand-in
_TEST_TREES = (_REPO_ROOT / 'nodes' / 'test', _REPO_ROOT / 'packages' / 'ai' / 'tests')

#: The module in question
_MODULE = 'ai.common.avi.descriptor'

#: The factory every stand-in must be built with
_FACTORY = 'avi_descriptor_stub'

#: Where the factory lives, named here so this test fails if it moves rather than passing
#: because nothing matched
_FACTORY_FILE = _REPO_ROOT / 'nodes' / 'test' / '_avi_descriptor_stub.py'

#: A file BUILDS a stand-in when it constructs one inline for that module name: a
#: ``SimpleNamespace(...)`` or ``ModuleType(...)`` as the value under the module's name, or
#: a ``ModuleType`` named after it. Installing an object built ELSEWHERE is not building one
#: — ``test_tool_masky_lanes.py`` installs the one its package's ``_stubs`` already made, and
#: holding that file to the rule would be asking it to repeat the factory call it inherits.
_BUILDS = (
    # 'ai.common.avi.descriptor': types.SimpleNamespace(... )  /  ModuleType(...)
    re.compile(
        r"['\"]" + re.escape(_MODULE) + r"['\"]\s*:\s*(?:types\.)?(?:SimpleNamespace|ModuleType)\s*\(",
        re.S,
    ),
    # sys.modules['ai.common.avi.descriptor'] = types.SimpleNamespace(...)
    re.compile(
        r"sys\.modules\[\s*['\"]"
        + re.escape(_MODULE)
        + r"['\"]\s*\]\s*=\s*(?:types\.)?(?:SimpleNamespace|ModuleType)\s*\(",
        re.S,
    ),
    # monkeypatch.setitem(sys.modules, 'ai.common.avi.descriptor', types.SimpleNamespace(...))
    re.compile(
        r"setitem\(\s*sys\.modules\s*,\s*['\"]"
        + re.escape(_MODULE)
        + r"['\"]\s*,\s*(?:types\.)?(?:SimpleNamespace|ModuleType)\s*\(",
        re.S,
    ),
    # desc = types.ModuleType('ai.common.avi.descriptor')
    re.compile(r"(?:SimpleNamespace|ModuleType)\(\s*['\"]" + re.escape(_MODULE) + r"['\"]"),
)


#: A file INSTALLS a stand-in when it puts anything under the module's name, however that
#: value was obtained. Used only to prove this scan still sees the test tree.
_INSTALLS = (
    re.compile(r"sys\.modules\[\s*['\"]" + re.escape(_MODULE) + r"['\"]\s*\]\s*="),
    re.compile(r"setitem\(\s*sys\.modules\s*,\s*['\"]" + re.escape(_MODULE) + r"['\"]"),
    re.compile(r"['\"]" + re.escape(_MODULE) + r"['\"]\s*:"),
)


def _matching(patterns) -> List[Path]:
    """
    Every test file matching any of ``patterns``, excluding the factory and this test.

    Args:
        patterns: Compiled expressions to try against each file's text.

    Returns:
        List[Path]: The files, sorted.
    """
    found = []
    for tree in _TEST_TREES:
        for path in sorted(tree.rglob('*.py')):
            if path in (_FACTORY_FILE, Path(__file__).resolve()):
                continue
            text = io.open(path, encoding='utf-8', errors='replace').read()
            if _MODULE in text and any(pattern.search(text) for pattern in patterns):
                found.append(path)
    return found


def test_the_factory_is_where_this_rule_expects_it():
    """The factory exists and reads the real module: a scan that finds neither passes for nothing."""
    assert _FACTORY_FILE.is_file(), f'the stand-in factory is not at {_FACTORY_FILE}'
    for tree in _TEST_TREES:
        assert tree.is_dir(), f'{tree} is not where this scan expects it'
    text = io.open(_FACTORY_FILE, encoding='utf-8').read()
    assert 'descriptor.py' in text, 'the factory no longer reads the real module to enumerate its names'


def test_every_stand_in_for_the_descriptor_module_is_built_by_the_factory():
    """A hand-built stand-in drifts, and when it drifts a whole file dies on a name.

    The fix for a failure here is NOT to add the missing name: it is to build the stand-in
    with ``avi_descriptor_stub(...)``, passing only the functions the test cares about.
    """
    # The scan still sees the tree: files that install a stand-in at all, by any means.
    # Without this a renamed module or a moved tree would make every rule below vacuous
    installers = _matching(_INSTALLS)
    assert installers, 'no file installs a stand-in for this module any more, so this scan has stopped looking'

    hand_built = [
        str(path.relative_to(_REPO_ROOT)).replace('\\', '/')
        for path in _matching(_BUILDS)
        if _FACTORY not in io.open(path, encoding='utf-8', errors='replace').read()
    ]

    assert not hand_built, (
        'these files build a stand-in for '
        + _MODULE
        + ' by hand'
        + ', which will die at import the next time a node asks for a name it lacks; build it '
        + f'with {_FACTORY}() instead:\n  '
        + '\n  '.join(hand_built)
    )
