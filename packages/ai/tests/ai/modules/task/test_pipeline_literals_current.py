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
Every pipeline component written in Python code carries a config in the current format.

Nothing converts a saved pipeline: a start, validate and publish refuse a config key the node does not
declare. The shipped ``.pipe`` files and the documents' JSON blocks are checked from files
(``test_bundled_pipe_scopes``); a pipeline a test, an example or a document builds in Python code is not a file,
so it is checked here. Each dict literal holding a ``provider`` string and a literal ``config`` is resolved
against that node's own schema, as a start resolves it, and a key the schema does not declare fails this test:
the old node-config format (a ``profile`` with its branch blocks, ``parameters`` on a source, a key the node no
longer takes) is the shape it catches.

Only keys the schema does not take are reported (an unknown key, or a dotted key written flat where the setting is nested): a test may leave a required value out on purpose, and a value the code computes
is read as a ``${ROCKETRIDE_...}`` placeholder, which the resolver does not check. A provider may be written as a
module-level string constant. A literal written in an old shape on purpose (a test of the refusal itself, or a
config a unit test only carries and never starts) says so, with its reason, in a comment holding ``old shape on purpose`` on
the line above it or on one of its own lines. The marked literals are pinned by file (:data:`MARKED`): a new one
fails this test until the pin is changed with it.

What it cannot see, by construction:

- a config whose keys the code computes (a variable or an expression as a key);
- a config built by ``dict(...)``, by ``{**base, ...}`` or by a comprehension rather than written out;
- a component or config changed after its literal (an assignment, ``update`` or ``pop`` on it later);
- a component a helper function builds from its arguments, where no literal holds the provider and the config;
- a provider named by anything but a string literal or a module-level string constant.
"""

import ast
import re
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

import pytest
from rocketlib import ConfigError, resolveConfig

from ai.common.node_config import node_schema

#: The repository root (this file is packages/ai/tests/ai/modules/task/...)
ROOT = Path(__file__).resolve().parents[6]

#: The Python a pipeline can be built in: tests, the Python client and its examples
PYTHON_GLOBS = (
    'nodes/test/**/*.py',
    'packages/ai/tests/**/*.py',
    'packages/client-python/**/*.py',
    'examples/**/*.py',
)

#: Documents whose ```python blocks can build a pipeline
DOC_GLOBS = ('docs/**/*.md', 'nodes/src/nodes/**/*.md', 'packages/client-python/**/*.md')

#: What a value the code computes reads as: a placeholder the resolver does not check
COMPUTED = '${ROCKETRIDE_COMPUTED}'

#: The comment that marks a literal written in an old shape on purpose
ON_PURPOSE = 'old shape on purpose'

#: The literals marked on purpose, by file: each a refusal test or a config a unit test never starts
MARKED = {
    'packages/ai/tests/ai/account/test_deployment_backend.py': 1,
    'packages/ai/tests/ai/modules/task/test_bundled_pipe_scopes.py': 1,
    'packages/ai/tests/ai/modules/task/commands/test_cmd_misc.py': 3,
    'packages/ai/tests/ai/modules/task/test_component_checks.py': 1,
    'packages/ai/tests/ai/modules/task/test_launch_line.py': 1,
    'packages/ai/tests/ai/modules/task/test_node_store.py': 1,
    'packages/ai/tests/ai/modules/task/test_stack_index.py': 2,
    'packages/ai/tests/ai/modules/task/test_task_engine.py': 2,
    'packages/client-python/tests/RocketRideClient_test.py': 1,
    'packages/client-python/tests/test_diff_cli.py': 1,
}

_PYTHON_BLOCK = re.compile(r'^```(?:python|py)\s*\n(.*?)^```', re.S | re.M)
_UNKNOWN_KEY = re.compile(r'unknown config key "[^"]+"|config key "[^"]+" must be written nested')


class _Computed(Exception):
    """A dict key the code computes: the component cannot be read."""


def _value(node: ast.AST) -> Any:
    """A literal's value; anything the code computes reads as :data:`COMPUTED`."""
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Dict):
        out = {}
        for key, item in zip(node.keys, node.values):
            if key is None or not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                raise _Computed()
            out[key.value] = _value(item)
        return out
    if isinstance(node, (ast.List, ast.Tuple)):
        return [_value(item) for item in node.elts]
    return COMPUTED


def _constants(tree: ast.Module) -> Dict[str, str]:
    """The module-level names bound once to a string (``NODE = 'media_inspect'``)."""
    out: Dict[str, str] = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and len(statement.targets) == 1:
            target, value = statement.targets[0], statement.value
        elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
            target, value = statement.target, statement.value
        else:
            continue
        if isinstance(target, ast.Name) and isinstance(value, ast.Constant) and isinstance(value.value, str):
            out[target.id] = value.value
    return out


def _components(source: str) -> Iterator[Tuple[int, int, str, Any]]:
    """Each literal component in ``source``: its first and last line, its provider and its config."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return
    constants = _constants(tree)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Dict):
            continue
        members = {k.value: v for k, v in zip(node.keys, node.values) if isinstance(k, ast.Constant)}
        provider, config = members.get('provider'), members.get('config')
        if isinstance(provider, ast.Constant) and isinstance(provider.value, str):
            name = provider.value
        elif isinstance(provider, ast.Name) and provider.id in constants:
            name = constants[provider.id]
        else:
            continue
        if not isinstance(config, ast.Dict):
            continue
        try:
            value = _value(config)
        except _Computed:
            continue
        yield node.lineno, getattr(node, 'end_lineno', node.lineno), name, value


def _sources() -> Iterator[Tuple[str, int, str]]:
    """Each Python source to read: its name, the line its text starts on, and the text."""
    for pattern in PYTHON_GLOBS:
        for path in sorted(ROOT.glob(pattern)):
            if 'node_modules' in path.parts or path.resolve() == Path(__file__).resolve():
                continue
            yield path.relative_to(ROOT).as_posix(), 0, path.read_text(encoding='utf-8', errors='replace')
    for pattern in DOC_GLOBS:
        for path in sorted(ROOT.glob(pattern)):
            text = path.read_text(encoding='utf-8', errors='replace')
            for block in _PYTHON_BLOCK.finditer(text):
                yield path.relative_to(ROOT).as_posix(), text[: block.start(1)].count('\n'), block.group(1)


def _unknown_keys(provider: str, config: Any) -> Optional[List[str]]:
    """The keys ``provider``'s schema does not declare in ``config``; None for a provider no node serves."""
    schema = node_schema(provider)
    if schema is None:
        return None
    try:
        resolveConfig(schema, config)
    except ConfigError as error:
        return _UNKNOWN_KEY.findall(str(error))
    except Exception:
        return []
    return []


#: The whole-pipeline literals written without the marker on purpose, by file: each a test of the refusal itself
UNMARKED_ON_PURPOSE = {
    'packages/ai/tests/ai/modules/task/commands/test_cmd_misc.py': 1,
    'packages/ai/tests/ai/modules/task/test_component_checks.py': 1,
    'packages/client-python/tests/RocketRideClient_test.py': 1,
}


def _is_component_list(node: ast.AST) -> bool:
    """A written-out list of components: each entry a dict holding a ``provider`` and no stack ``index``."""
    if not isinstance(node, ast.List) or not node.elts:
        return False
    for item in node.elts:
        if not isinstance(item, ast.Dict):
            return False
        keys = {key.value for key in item.keys if isinstance(key, ast.Constant)}
        # The engine's stack rows hold a provider too, and an index; they are its answer, not a pipeline
        if 'provider' not in keys or 'index' in keys:
            return False
    return True


def _unmarked_pipelines(source: str) -> Iterator[Tuple[int, int]]:
    """Each whole-pipeline literal in ``source`` with no ``schema`` member: its first and last line."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return
    for node in ast.walk(tree):
        # A ** spread may carry the marker in from a base pipeline: not judged
        if not isinstance(node, ast.Dict) or any(key is None for key in node.keys):
            continue
        members = {key.value: value for key, value in zip(node.keys, node.values) if isinstance(key, ast.Constant)}
        if 'schema' not in members and _is_component_list(members.get('components')):
            yield node.lineno, getattr(node, 'end_lineno', node.lineno)


def test_every_whole_pipeline_written_in_python_carries_its_format_marker():
    """
    A whole pipeline a test, an example or a document builds in Python carries ``"schema": 2``, or a start refuses it.

    A whole pipeline is a literal whose ``components`` is a written-out list of components; it carries the marker
    when it has a ``schema`` member. A literal with a ``**`` spread is not judged (the spread may carry it), and
    neither is one built by a helper or changed after it is written. A literal written without the marker on
    purpose (a test of the refusal) says so with the same comment as above, and is pinned by file.
    """
    found: List[str] = []
    marked: Dict[str, int] = {}
    for name, offset, source in _sources():
        lines = source.splitlines()
        for first, last in _unmarked_pipelines(source):
            if any(ON_PURPOSE in line for line in lines[max(first - 2, 0) : last]):
                marked[name] = marked.get(name, 0) + 1
                continue
            found.append(f'{name}:{offset + first}')
    assert not found, f'{len(found)} whole pipeline(s) without the format marker:\n' + '\n'.join(found)
    assert marked == UNMARKED_ON_PURPOSE, f'the pipelines left unmarked on purpose changed: {marked}'


def test_every_pipeline_written_in_python_carries_its_config_in_the_current_format():
    """No dict literal component, in a test, an example or a document's Python, holds a key its node does not declare."""
    found: List[str] = []
    marked: Dict[str, int] = {}
    read = 0
    for name, offset, source in _sources():
        lines = source.splitlines()
        for first, last, provider, config in _components(source):
            unknown = _unknown_keys(provider, config)
            if unknown is None:
                continue
            # The marker: on the line above the literal, or on one of its own lines. Counted only where it holds back
            # a finding of this check, so a mark written for the format-marker check below is not counted here
            if any(ON_PURPOSE in line for line in lines[max(first - 2, 0) : last]):
                if unknown:
                    marked[name] = marked.get(name, 0) + 1
                continue
            read += 1
            if unknown:
                found.append(f'{name}:{offset + first} {provider}: {"; ".join(sorted(set(unknown)))}')
    if read == 0:
        pytest.skip('no node schema is loaded: nothing could be resolved')
    assert not found, f'{len(found)} pipeline literal(s) in an old shape:\n' + '\n'.join(found)
    # Every mark is one the pin names: a new one is a decision, made by changing the pin with it
    assert marked == MARKED, f'the literals marked on purpose changed: {marked}'
