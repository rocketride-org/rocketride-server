# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""No node binds the name ``process`` on its node classes.

``self.process`` is the base classes' ``ProcessApi`` (rocketlib), a property
with no setter on ``IGlobalBase``, ``IInstanceBase`` and ``IEndpointBase``. A
node that assigns ``self.process = ...`` fails when that line runs, and one
that defines ``process`` on its class hides the property, so the node starts
its processes and threads unmetered. Node tests often use a fake node global,
so neither shows up there: this test reads the sources instead.
"""

import ast
import re
from pathlib import Path

import pytest

NODES_SRC = Path(__file__).resolve().parents[1] / 'src' / 'nodes'

#: Files that hold a node's engine classes
NODE_CLASS_FILES = {'IGlobal.py', 'IInstance.py', 'IEndpoint.py'}

#: Base names of the engine classes and of the node-side bases built on them
NODE_BASE = re.compile(r'^I(Global|Instance|Endpoint)\w*$|(Global|Instance|Endpoint)Base$|Instance$')


def _base_names(node: ast.ClassDef) -> list:
    """The plain names of a class's bases (``a.B`` gives ``B``)."""
    names = []
    for base in node.bases:
        if isinstance(base, ast.Name):
            names.append(base.id)
        elif isinstance(base, ast.Attribute):
            names.append(base.attr)
    return names


def _binds_process(statement: ast.stmt) -> bool:
    """Whether a class-body statement defines or assigns ``process``."""
    if isinstance(statement, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return statement.name == 'process'
    if isinstance(statement, ast.AnnAssign):
        return isinstance(statement.target, ast.Name) and statement.target.id == 'process'
    if isinstance(statement, ast.Assign):
        return any(isinstance(target, ast.Name) and target.id == 'process' for target in statement.targets)
    return False


def _self_process_assignments(tree: ast.AST) -> list:
    """Lines that assign ``self.process``."""
    lines = []
    for node in ast.walk(tree):
        targets = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, (ast.AnnAssign, ast.AugAssign)):
            targets = [node.target]
        for target in targets:
            if (
                isinstance(target, ast.Attribute)
                and target.attr == 'process'
                and isinstance(target.value, ast.Name)
                and target.value.id == 'self'
            ):
                lines.append(node.lineno)
    return lines


def _violations(path: Path) -> list:
    """Every place in one source file that binds ``process`` on a node class."""
    tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
    found = [f'{path}:{line}: assigns self.process' for line in _self_process_assignments(tree)]
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        is_node_class = path.name in NODE_CLASS_FILES or any(NODE_BASE.search(name) for name in _base_names(node))
        if not is_node_class:
            continue
        for statement in node.body:
            if _binds_process(statement):
                found.append(f'{path}:{statement.lineno}: class {node.name} defines process')
    return found


def test_no_node_binds_the_name_process():
    sources = sorted(NODES_SRC.rglob('*.py'))
    assert sources, f'no node sources under {NODES_SRC}'
    found = [violation for path in sources for violation in _violations(path)]
    assert found == [], "self.process is the base classes' ProcessApi; rename these:\n" + '\n'.join(found)


@pytest.mark.parametrize(
    'source',
    [
        'class IGlobal(IGlobalBase):\n    def beginGlobal(self):\n        self.process = 1\n',
        'class IGlobal(IGlobalBase):\n    process = None\n',
        'class IInstance(MediaInstance):\n    def process(self):\n        pass\n',
    ],
)
def test_each_way_of_binding_it_is_found(tmp_path, source):
    path = tmp_path / 'IGlobal.py'
    path.write_text(source, encoding='utf-8')
    assert _violations(path)
