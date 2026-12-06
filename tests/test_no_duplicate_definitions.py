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
No function, method or class is defined twice in one scope: the second silently replaces the first.

A merge left ``TaskEngine._release_binding`` defined twice, and the copy that
won dropped the door handles' close at a binding's end (review 327j). ruff's
F811 never sees it: names matching its dummy-variable pattern, every name that
starts with an underscore, are exempt. So this scan reads every Python source
of the server, the nodes, rocketlib and the tests, and refuses any name bound
twice by a ``def``, ``async def`` or ``class`` directly in one module or class
body, private names included.

A deliberate second definition is not a redefinition and is left alone: a
property's ``@x.setter`` / ``@x.deleter``, a ``typing.overload`` stub, and a
``@...register`` of a dispatch function. Definitions inside ``if`` / ``try``
blocks are alternatives, not bodies, and are not compared.
"""

import ast
import subprocess
from pathlib import Path
from typing import Iterator, List, Tuple

import pytest

ROOT = Path(__file__).parents[1]

#: The Python sources scanned, by their repository paths' prefixes.
ROOTS = (
    'packages/ai/src/',
    'packages/ai/tests/',
    'packages/server/engine-lib/rocketlib-python/lib/',
    'nodes/src/',
    'nodes/test/',
    'tests/',
)


def _sources() -> List[Path]:
    """Every tracked .py file under :data:`ROOTS` (git ls-files, so build output and caches are never read)."""
    out = subprocess.run(
        ['git', 'ls-files', '--', *[f'{root}*.py' for root in ROOTS]],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return [ROOT / line for line in out.splitlines() if line.strip()]


def _deliberate(node: ast.AST) -> bool:
    """A second definition that is meant: a property's setter or deleter, an overload stub, a dispatch registration."""
    for decorator in getattr(node, 'decorator_list', []):
        target = decorator.func if isinstance(decorator, ast.Call) else decorator
        if isinstance(target, ast.Attribute) and target.attr in ('setter', 'deleter', 'getter', 'register'):
            return True
        if isinstance(target, ast.Name) and target.id == 'overload':
            return True
        if isinstance(target, ast.Attribute) and target.attr == 'overload':
            return True
    return False


def duplicates(source: str) -> Iterator[Tuple[str, str, int, int]]:
    """
    Every name a module or class body binds twice by def / async def / class.

    Args:
        source: Python source.

    Yields:
        ``(scope, name, first line, second line)``.
    """

    def scan(body: List[ast.stmt], scope: str) -> Iterator[Tuple[str, str, int, int]]:
        seen = {}
        for node in body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if not _deliberate(node):
                    if node.name in seen:
                        yield scope, node.name, seen[node.name], node.lineno
                    seen[node.name] = node.lineno
                if isinstance(node, ast.ClassDef):
                    yield from scan(node.body, f'{scope}.{node.name}' if scope else node.name)

    yield from scan(ast.parse(source).body, '')


@pytest.mark.parametrize(
    ('source', 'found'),
    [
        ('class A:\n    def _f(self): pass\n    def _f(self): pass\n', [('A', '_f', 2, 3)]),
        ('async def _g(): pass\nasync def _g(): pass\n', [('', '_g', 1, 2)]),
        ('class A:\n    class B:\n        def f(self): pass\n        def f(self): pass\n', [('A.B', 'f', 3, 4)]),
        ('class A:\n    @property\n    def x(self): pass\n    @x.setter\n    def x(self, v): pass\n', []),
        ('from typing import overload\n@overload\ndef f(a: int): ...\ndef f(a): pass\n', []),
        ('try:\n    def f(): pass\nexcept ImportError:\n    def f(): pass\n', []),
    ],
)
def test_the_scan_finds_a_name_defined_twice_and_leaves_deliberate_ones(source, found):
    assert list(duplicates(source)) == found


def test_no_source_defines_a_name_twice_in_one_scope():
    found = []
    for path in _sources():
        try:
            source = path.read_text(encoding='utf-8')
        except (OSError, UnicodeDecodeError):
            continue
        try:
            for scope, name, first, second in duplicates(source):
                where = f'{scope}.{name}' if scope else name
                found.append(f'{path.relative_to(ROOT).as_posix()}:{second}: {where} redefined (first at line {first})')
        except SyntaxError:
            continue
    assert not found, 'a name defined twice in one scope, the second silently replacing the first:\n' + '\n'.join(found)
