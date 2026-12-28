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
Which node a node test belongs to, for ``--only-nodes`` (``builder nodes:test --nodes=a,b``).

A test belongs to a node when it is that node's dynamic test, when it is in the node's folder under
``nodes/test``, or when its file is ``test_<node>.py`` or ``test_<node>_*.py`` (the longest node name wins:
``test_llm_openai_api_x.py`` is ``llm_openai_api``'s). Every other test belongs to no node and runs on every
selection. CI's selection (``scripts/ci/select-tests.mjs``) reads the tree by the same rules.
"""

import re
from pathlib import Path
from typing import Iterable, Optional, Sequence, Set

#: What a node folder's name may be (as scripts/ci/select-tests.mjs reads it).
_NODE_NAME = re.compile(r'^[a-z0-9][a-z0-9_]*$')
#: Folders of nodes/src/nodes that are no node: the shared code, and the words --only-nodes takes for no list.
NOT_NODES = frozenset({'core', 'all', 'none'})
_TEST_FILE = re.compile(r'^test_(.+)\.py$')


def node_names(src_dir: Path) -> Set[str]:
    """The node folders of ``src_dir`` (nodes/src/nodes)."""
    return {
        entry.name
        for entry in Path(src_dir).iterdir()
        if entry.is_dir() and _NODE_NAME.match(entry.name) and entry.name not in NOT_NODES
    }


def parse_only_nodes(value: Optional[str], known: Iterable[str]) -> Optional[Set[str]]:
    """The nodes ``--only-nodes`` names: None for every node (no value, or ``all``), empty for ``none``.

    Raises ValueError on a name that is no node folder, or on ``all`` or ``none`` in a list.
    """
    if value is None:
        return None
    names = {name.strip() for name in value.split(',') if name.strip()}
    if names == {'all'}:
        return None
    if names == {'none'}:
        return set()
    usage = 'give node folder names, all, or none'
    if not names:
        raise ValueError(f'--only-nodes={value}: no node named ({usage})')
    unknown = sorted(names - set(known))
    if unknown:
        raise ValueError(f'--only-nodes={value}: no node folder {", ".join(unknown)} in nodes/src/nodes ({usage})')
    return names


def node_of(parts: Sequence[str], known: Iterable[str]) -> Optional[str]:
    """The node a test file belongs to by its path under nodes/test (``parts``), or None."""
    known = set(known)
    if not parts:
        return None
    if len(parts) > 1:
        return parts[0] if parts[0] in known else None
    match = _TEST_FILE.match(parts[0])
    if not match:
        return None
    stem = match.group(1)
    owners = [node for node in known if stem == node or stem.startswith(f'{node}_')]
    return max(owners, key=len) if owners else None
