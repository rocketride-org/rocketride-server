# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
No node imports the credentials proxy (``ai.credentials``).

A node reaches its provider through the connection the server hands it. One check over
every node's source replaces the per-node copies of this rule that 47 connection tests
used to carry.
"""

import ast
from pathlib import Path

NODES = Path(__file__).resolve().parents[1] / 'src' / 'nodes'


def _egress_imports(path):
    """Every ``ai.credentials`` module the file imports, by name."""
    for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module == 'ai':
            names = [f'ai.{alias.name}' for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            names = [node.module or '']
        else:
            continue
        yield from (name for name in names if name == 'ai.credentials' or name.startswith('ai.credentials.'))


def test_no_node_imports_the_egress_proxy():
    found = []
    for path in sorted(NODES.rglob('*.py')):
        for name in _egress_imports(path):
            found.append(f'{path.relative_to(NODES)}: {name}')
    assert found == []
