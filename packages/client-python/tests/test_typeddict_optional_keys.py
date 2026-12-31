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
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""
The client's TypedDicts work with Pydantic v2 on Python 3.10 and 3.11, which refuses ``typing.TypedDict`` there.
"""

import ast
from pathlib import Path

from pydantic import TypeAdapter

from rocketride.deploy_helpers import DeployTeamRef
from rocketride.types.dashboard import DASHBOARD_RESPONSE
from rocketride.types.data import PIPELINE_RESULT
from rocketride.types.deploy import DeployArtifact
from rocketride.types.pipeline import PipelineConfig
from rocketride.types.service import SERVICE_SECTION


def _is_py312_or_type_checking_guard(test: ast.expr) -> bool:
    """Return True for ``sys.version_info >= (3, 12)`` or ``TYPE_CHECKING`` guards."""
    if isinstance(test, ast.Name) and test.id == 'TYPE_CHECKING':
        return True
    if (
        isinstance(test, ast.Compare)
        and isinstance(test.left, ast.Attribute)
        and isinstance(test.left.value, ast.Name)
        and test.left.value.id == 'sys'
        and test.left.attr == 'version_info'
        and len(test.ops) == 1
        and isinstance(test.ops[0], ast.GtE)
        and len(test.comparators) == 1
        and isinstance(test.comparators[0], ast.Tuple)
    ):
        elts = test.comparators[0].elts
        if len(elts) >= 2 and all(isinstance(e, ast.Constant) and isinstance(e.value, int) for e in elts[:2]):
            return (elts[0].value, elts[1].value) >= (3, 12)
    return False


def test_no_rocketride_module_imports_typing_typeddict_unconditionally():
    """Pydantic v2 refuses typing.TypedDict on Python < 3.12; modules must use typing_extensions."""
    src_root = Path(__file__).resolve().parent.parent / 'src' / 'rocketride'
    py_files = sorted(src_root.rglob('*.py'))
    assert py_files, f'Expected rocketride source files under {src_root}'

    offenders = []
    for py_file in py_files:
        tree = ast.parse(py_file.read_text(encoding='utf-8'), filename=str(py_file))
        rel = py_file.relative_to(src_root)
        # Walk the full AST; only the body of a `sys.version_info >= (3, 12)` or `TYPE_CHECKING`
        # branch may reference `typing.TypedDict` (as types/client.py does).
        stack: list[ast.AST] = [tree]
        while stack:
            node = stack.pop()
            if isinstance(node, ast.If) and _is_py312_or_type_checking_guard(node.test):
                stack.extend(node.orelse)
                continue
            if isinstance(node, ast.ImportFrom) and node.module == 'typing':
                if any(alias.name == 'TypedDict' for alias in node.names):
                    offenders.append(f'{rel}:{node.lineno}')
            elif (
                isinstance(node, ast.Attribute)
                and node.attr == 'TypedDict'
                and isinstance(node.value, ast.Name)
                and node.value.id == 'typing'
            ):
                offenders.append(f'{rel}:{node.lineno}')
            stack.extend(ast.iter_child_nodes(node))
    assert offenders == [], f'Use typing_extensions.TypedDict for Python 3.10/3.11 Pydantic compat: {offenders}'


def test_affected_typeddicts_work_with_pydantic_type_adapter():
    """Representative TypedDict exports from each fixed module validate under Pydantic v2."""
    for td in (
        DeployTeamRef,
        DASHBOARD_RESPONSE,
        PIPELINE_RESULT,
        DeployArtifact,
        PipelineConfig,
        SERVICE_SECTION,
    ):
        assert TypeAdapter(td) is not None
