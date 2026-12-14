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
Every node shipped with the engine declares its ``permission``: ``read``, ``write`` or ``destructive``.

A pipeline takes the most permissive of its nodes' permissions, and a node that declares none counts as
destructive, so an undeclared shipped node would make every pipeline that uses it ask first. A shared
property file (one that names no protocol) is not a node: the engine refuses any member in it but
``propertyDefinitions``.
"""

from pathlib import Path
from typing import List, Tuple

from test.test_contracts import NODES_SRC, parse_service_json

#: The values the engine accepts (services.cpp checkShape)
PERMISSIONS = ('read', 'write', 'destructive')


def _definitions() -> List[Tuple[str, dict]]:
    """Every node definition under nodes/src/nodes, by its path; a file that does not parse fails here."""
    found = []
    for path in sorted(Path(NODES_SRC).glob('*/services*.json')):
        data = parse_service_json(path)
        relative = str(path.relative_to(NODES_SRC)).replace('\\', '/')
        assert isinstance(data, dict), f'{relative} does not parse, so its permission cannot be read'
        if 'protocol' in data:
            found.append((relative, data))
    return found


def test_every_shipped_node_declares_a_permission() -> None:
    definitions = _definitions()
    assert definitions, f'no node definitions found under {NODES_SRC}'
    wrong = {path: data.get('permission') for path, data in definitions if data.get('permission') not in PERMISSIONS}
    assert not wrong, f'these definitions declare no permission, or one outside {PERMISSIONS}: {wrong}'
