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

import ast
import io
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

#: The constructors that make a bare stand-in
_BARE = ('SimpleNamespace', 'ModuleType')


def _called_name(call: ast.Call) -> str:
    """The callee's last name part, for ``types.SimpleNamespace()`` or a bare call."""
    if isinstance(call.func, ast.Attribute):
        return call.func.attr
    if isinstance(call.func, ast.Name):
        return call.func.id
    return ''


def _bare_constructors(tree: ast.Module) -> set:
    """
    The names that build a bare stand-in in this module, aliases included.

    ``from types import SimpleNamespace as NS`` makes ``NS()`` a bare constructor, and
    matching on the callee's name alone would let it past as something built elsewhere.

    Args:
        tree (ast.Module): The parsed test file.

    Returns:
        set: Every local name that constructs a bare namespace or module object.
    """
    names = set(_BARE)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or '') == 'types':
            for alias in node.names:
                if alias.name in _BARE:
                    names.add(alias.asname or alias.name)
    return names


def _builds_the_module(tree: ast.Module) -> bool:
    """
    Whether this module builds a bare object NAMED after the stood-in module.

    ``types.ModuleType('ai.common.avi.descriptor')`` is a hand-built stand-in however it
    is installed afterwards - by a literal key, or by ``sys.modules[desc.__name__]``, where
    the key is an attribute and no value reaches :func:`_verdict` at all. Not gated on an
    installation being FOUND, because that spelling is the one that hides it: constructing a
    module object named after this module has exactly one purpose in a test file.

    Args:
        tree (ast.Module): The parsed test file.

    Returns:
        bool: True when such a construction is present.
    """
    constructors = _bare_constructors(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _called_name(node) in constructors and node.args:
            if _is_module_name(node.args[0]):
                return True
    return False


def _is_module_name(node: ast.AST) -> bool:
    """Whether a node is the string literal naming the module being stood in for."""
    return isinstance(node, ast.Constant) and node.value == _MODULE


def _installed_values(tree: ast.Module) -> List[ast.AST]:
    """
    Every value a module installs under the stood-in module's name.

    Three spellings, all of them in use in this tree: a subscript assignment into
    ``sys.modules``, a ``setitem(sys.modules, name, value)`` call, and an entry in a dict of
    stubs that a helper installs afterwards.

    Args:
        tree (ast.Module): The parsed test file.

    Returns:
        List[ast.AST]: The value expressions, in source order.
    """
    values: List[ast.AST] = []
    for node in ast.walk(tree):
        # sys.modules['...'] = value
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Subscript) and _is_module_name(target.slice):
                    values.append(node.value)
        # monkeypatch.setitem(sys.modules, '...', value)
        elif isinstance(node, ast.Call) and _called_name(node) == 'setitem' and len(node.args) == 3:
            if _is_module_name(node.args[1]):
                values.append(node.args[2])
        # {'...': value}
        elif isinstance(node, ast.Dict):
            for key, value in zip(node.keys, node.values):
                if key is not None and _is_module_name(key):
                    values.append(value)
    return values


def _assignments(tree: ast.Module, name: str) -> List[ast.AST]:
    """Every value assigned to a plain name anywhere in a module."""
    found: List[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == name:
                    found.append(node.value)
    return found


def _verdict(tree: ast.Module, value: ast.AST, depth: int = 0) -> str:
    """
    Whether one installed value is built by the factory, built by hand, or built elsewhere.

    Args:
        tree (ast.Module): The file it was found in, for resolving a local name.
        value (ast.AST): The expression installed under the module's name.
        depth (int): Recursion guard for a name assigned from another name.

    Returns:
        str: ``'factory'``, ``'hand'``, or ``'elsewhere'`` — the last being an object this
        file did not build, which is not this rule's business.
    """
    if isinstance(value, ast.Call):
        called = _called_name(value)
        if called == _FACTORY:
            return 'factory'
        if called in _bare_constructors(tree):
            return 'hand'
        return 'elsewhere'
    if isinstance(value, ast.Name) and depth < 3:
        # Built into a local and installed afterwards: resolve it through the assignments
        # to that name. THE FACTORY WINS over a bare one, which is a deliberate choice
        # between two errors: this walk sees every assignment in the file, not only the one
        # visible at the installation, so an unrelated function assigning the same NAME to
        # a bare object would otherwise reject a file whose stand-in is built correctly.
        # Rejecting a correct file is the worse error - a rule that cries wolf gets worked
        # around - and the cost is that a file assigning the same name both ways reads as
        # the factory. Nothing in the tree does either.
        verdicts = {_verdict(tree, assigned, depth + 1) for assigned in _assignments(tree, value.id)}
        if 'factory' in verdicts:
            return 'factory'
        if 'hand' in verdicts:
            return 'hand'
    return 'elsewhere'


def _hand_built() -> List[str]:
    """
    Every test file that builds a stand-in for the module by hand.

    Read from the AST, not from the file's text: a file that mentions the factory elsewhere,
    in an import or even in a comment, is not thereby excused, and a stand-in built into a
    local variable and installed afterwards is still built here.

    Returns:
        List[str]: Repository-relative paths, sorted.
    """
    found = []
    for path in _test_files():
        text = io.open(path, encoding='utf-8', errors='replace').read()
        if _MODULE not in text:
            continue
        try:
            tree = ast.parse(text, filename=str(path))
        except SyntaxError:  # pragma: no cover - a broken test file fails elsewhere
            continue
        installs = _installed_values(tree)
        if _builds_the_module(tree) or any(_verdict(tree, value) == 'hand' for value in installs):
            found.append(str(path.relative_to(_REPO_ROOT)).replace('\\', '/'))
    return sorted(found)


def _installers() -> List[str]:
    """Every test file that installs a stand-in at all, however the value was obtained."""
    found = []
    for path in _test_files():
        text = io.open(path, encoding='utf-8', errors='replace').read()
        if _MODULE not in text:
            continue
        try:
            tree = ast.parse(text, filename=str(path))
        except SyntaxError:  # pragma: no cover
            continue
        if _installed_values(tree):
            found.append(str(path.relative_to(_REPO_ROOT)).replace('\\', '/'))
    return sorted(found)


def _test_files() -> List[Path]:
    """Every test file that could hold a stand-in, excluding the factory and this test."""
    mine = Path(__file__).resolve()
    return [path for tree in _TEST_TREES for path in sorted(tree.rglob('*.py')) if path not in (_FACTORY_FILE, mine)]


#: Sample sources for this rule's own self-check. The detector has to answer these, because
#: the rule is only as good as what it can see - and the two it could not see were found by
#: review rather than by itself.
_SAMPLES = (
    ("sys.modules['" + _MODULE + "'] = types.SimpleNamespace(a=1)", 'hand'),
    ("desc = types.SimpleNamespace()\nsys.modules['" + _MODULE + "'] = desc", 'hand'),
    ("desc = types.ModuleType('x')\nmonkeypatch.setitem(sys.modules, '" + _MODULE + "', desc)", 'hand'),
    ("stubs = {'" + _MODULE + "': types.SimpleNamespace(a=1)}", 'hand'),
    ("stubs = {'" + _MODULE + "': " + _FACTORY + '(a=1)}', 'factory'),
    ('desc = ' + _FACTORY + "(a=1)\nsys.modules['" + _MODULE + "'] = desc", 'factory'),
    ("sys.modules['" + _MODULE + "'] = _env_stubs.descriptor", 'elsewhere'),
    ("stubs = {'" + _MODULE + "': _DESC}", 'elsewhere'),
    # An alias for the constructor: matching the callee's name alone let this past
    ("from types import SimpleNamespace as NS\nsys.modules['" + _MODULE + "'] = NS()", 'hand'),
    # The factory through an alias of its own is still the factory
    ('desc = ' + _FACTORY + "()\nsys.modules['" + _MODULE + "'] = desc", 'factory'),
)

#: Whole-file samples, for the two rules a single installed value cannot answer: a bare
#: object NAMED after the module and installed through its own ``__name__``, and a correct
#: file that an unrelated same-named assignment elsewhere must not condemn.
_FILE_SAMPLES = (
    (
        "import types\ndesc = types.ModuleType('" + _MODULE + "')\nsys.modules[desc.__name__] = desc",
        True,
    ),
    (
        'desc = '
        + _FACTORY
        + "()\nsys.modules['"
        + _MODULE
        + "'] = desc\ndef other():\n    desc = types.SimpleNamespace()\n",
        False,
    ),
)


def test_this_rule_can_see_what_it_claims_to_see():
    """The detector answers each spelling a stand-in can take, including the two review found.

    A guard is worth what its detection is worth. Two spellings got past the first version of
    this rule - a stand-in built into a local and installed afterwards, and a file excused
    because the factory's name appeared somewhere else in it - so the detector is held to
    samples of each rather than trusted.
    """
    for source, expected in _SAMPLES:
        tree = ast.parse(source)
        values = _installed_values(tree)
        assert values, f'no installation seen in: {source!r}'
        verdicts = {_verdict(tree, value) for value in values}
        assert verdicts == {expected}, f'{source!r} read as {verdicts}, not {expected!r}'

    for source, hand_built in _FILE_SAMPLES:
        tree = ast.parse(source)
        installs = _installed_values(tree)
        verdict = _builds_the_module(tree) or any(_verdict(tree, value) == 'hand' for value in installs)
        assert verdict is hand_built, f'{source!r} read as hand_built={verdict}, not {hand_built}'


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
    # The scan still sees the tree. Without this a renamed module or a moved tree would make
    # the rule below vacuous and pass in silence
    installers = _installers()
    assert installers, 'no file installs a stand-in for this module any more, so this scan has stopped looking'

    hand_built = _hand_built()
    assert not hand_built, (
        'these files build a stand-in for '
        + _MODULE
        + ' by hand, which will die at import the next time a node asks for a name it lacks; '
        + f'build it with {_FACTORY}() instead:\n  '
        + '\n  '.join(hand_built)
    )
