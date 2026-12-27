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
The sys.modules guard: a test leaves the modules it found.

One file holds the rules; each test tree runs its own ``SysModulesGuard``
(packages/ai/tests from its conftest, nodes/test by loading this file by
path), with its own watched names, expected leaks, option names and state.
An instance judges only the tests and test modules under its own root, so a
session spanning both trees runs one guard over each test.

A test (or a test module, while it is imported) that replaces a watched
module in ``sys.modules`` with a stand-in, drops one, or leaves a stand-in
under a watched name it added, hands that stand-in to every later test in the
same process: under xdist, which tests a worker runs before which is not
fixed, so the result is a failure that comes and goes with the scheduling.

What is watched: every module under the guard's watched top-level names (for
packages/ai, ``WATCHED``: the engine's own packages and the vendor SDKs these
tests stand in for). A change is a leak when, after a scope ends, a watched
name that was there before is gone or holds a different object, or a watched
name added since holds a stand-in (not a module loaded from disk). A real
module imported for the first time is not a change.

When it is checked:

- **A test module's import** (collection): from just before the import to
  just after. A leak is put back at once, so it reaches no later module, and
  the first test of that module to run fails with the leak named.
- **A test**: the watched modules before its setup are compared with those
  after its teardown, so whatever the test, or a fixture torn down with it,
  left changed is that test's leak. A fixture of a wider scope (module,
  class, session) is set up during the first test that asks for it and torn
  down with a later one, so each name it changes is its own while it lives,
  for as long as that name still holds the object it put there (a first real
  import of its own included): a test that replaces or drops it is still
  blamed, whether or not the name was there before that test. A fixture may
  also be finalized during a test's setup (pytest ends a parametrised
  instance when the next test needs another). When such a fixture is
  finalized, each name it changed must hold again what it found there, or,
  for a name it added with its own first real import, what it put there; one
  that does neither is a leak, blamed on the test during which the fixture
  ended (its setup or its teardown). A name the fixture added that the test
  which ended it dropped cannot be told from the fixture's own removal, and
  passes. A leak is put back (to what the test, or the fixture, found), and
  that test fails.

Pinned names (the guard's ``pinned``, none for packages/ai) are imported
once, when the guard is built, before any test module of its tree, and are
watched like the rest. A module that initialises once per process (numpy's C
core) is then the real one for the whole session: a
``sys.modules.setdefault`` stand-in finds it there and changes nothing, and a
test that replaces or drops it fails and the real one is put back, so a later
importer never meets a stand-in or a second, broken import. The node tests pin
numpy, ``depends`` (a stand-in there turns every later ``depends()`` into a
no-op, so a package installed on first use never is) and ``engLib`` (the
engine's built-in binding).

Expected leaks (the guard's ``expected``: (test node id prefix, exact module
name) -> why it is still left for its owner) are put back like any other;
only the failure is suppressed. Each is listed in the terminal summary, and an
entry whose tests ran without the leak it names fails the session: the leak is
fixed, so the entry goes. Under xdist the workers hand each match to the
controller on the test reports, and the controller judges.

Cost: one pass over ``sys.modules`` before each setup and one after each
teardown (a copy, compared with the last one; the watched entries are picked
again only when something changed), plus a pass over the names the live wider
fixtures own; linear in both. Measured over a full packages/ai run on Linux
(17,676 tests, 8,616 modules loaded at its end): about 2 ms per test.

``--<option>=report`` records every leak (to ``--<option>-log``, one JSON line
each) and fails nothing: the survey mode. ``--<option>=off`` checks nothing.
"""

import importlib
import importlib.machinery
import json
import operator
import sys
import types
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Set, Tuple

import pytest

#: The top-level names the packages/ai guard watches: the engine's own packages and the vendor SDKs its tests
#: stand in for
WATCHED = frozenset(
    {
        'ai',
        'rocketlib',
        'depends',
        'engLib',
        'nodes',
        'azure',
        'boto3',
        'botocore',
        'requests',
        'httpx',
        'numpy',
        'torch',
        'transformers',
        'cv2',
        'cupy',
        'pynvml',
        'psutil',
        'pydevd',
        'debugpy',
        'doctr',
        'easyocr',
        'faster_whisper',
        'gliner',
        'langchain_core',
        'truststore',
        'certifi',
        'win32security',
    }
)

_MISSING = object()

#: (test node id prefix, exact module name): an expected leak
ExpectedKey = Tuple[str, str]


def is_stand_in(mod: Any) -> bool:
    """
    Whether a ``sys.modules`` entry is a stand-in rather than a module loaded by the import system.

    A real module is of a module type, carries the import spec the import
    system sets on every module it loads (a ``ModuleSpec``), and with it a
    ``__file__``, a non-empty ``__path__``, or a spec with a loader (built-in
    and frozen modules). A ``types.ModuleType`` built by hand is a stand-in
    even with a ``__file__`` or a ``__path__`` set (a node package's stand-in
    pointing ``__path__`` at the node's folder): its ``__spec__`` is None. So
    is a ``Mock`` (a mock specced on a module included: it passes
    ``isinstance`` and carries the module's ``__file__``, but its own type is
    no module type), ``None`` (an import blocker) or any other object.

    Args:
        mod: The entry.

    Returns:
        True for a stand-in.
    """
    if not issubclass(type(mod), types.ModuleType):
        return True
    spec = getattr(mod, '__spec__', None)
    if not isinstance(spec, importlib.machinery.ModuleSpec):
        return True
    if getattr(mod, '__file__', None) or getattr(mod, '__path__', None):
        return False
    return spec.loader is None


def changes(before: Dict[str, Any], after: Dict[str, Any]) -> List[Tuple[str, str]]:
    """
    The leaks between two snapshots of the watched modules.

    Args:
        before: The snapshot when the scope began.
        after: The snapshot now.

    Returns:
        (module name, what happened) for each leak, sorted by name.
    """
    if before is after:
        return []
    found = []
    for name, mod in before.items():
        now = after.get(name, _MISSING)
        if now is _MISSING:
            found.append((name, 'dropped'))
        elif now is not mod:
            found.append(
                (
                    name,
                    f'replaced by {"a stand-in" if is_stand_in(now) else "another module object"} ({type(now).__name__})',
                )
            )
    for name, now in after.items():
        if name not in before and is_stand_in(now) and not _came_with_a_real_import(name, now, before, after):
            found.append((name, f'a stand-in left under a name it added ({type(now).__name__})'))
    return sorted(found)


def _came_with_a_real_import(name: str, mod: Any, before: Dict[str, Any], after: Dict[str, Any]) -> bool:
    """
    Whether a module with no file of its own was added by the real first import of its package.

    An extension package builds some submodules in C, with no file and no spec
    (``torch._C._cudart``, ``cv2.gapi.core``): they come with the package's
    first import, so such a submodule of a package that was itself first
    imported in the same scope, from disk, is not a stand-in a test left (see
    ``_built_by_its_package`` for what such a submodule is). A stand-in under a
    package that was already loaded, or a Mock or ``None``, still is.

    Args:
        name: The added name.
        mod: What it holds.
        before: The snapshot when the scope began.
        after: The snapshot now.

    Returns:
        True when the entry came with a real first import of its package.
    """
    top = name.partition('.')[0]
    if top == name or top in before:
        return False
    package = after.get(top, _MISSING)
    return package is not _MISSING and not is_stand_in(package) and _built_by_its_package(name, mod, after)


def _built_by_its_package(name: str, mod: Any, modules: Dict[str, Any]) -> bool:
    """
    Whether a module with no file of its own is one its package built (in C), not one a test made.

    Such a module carries its own name, and is its parent's attribute under
    its last segment (every C-built submodule of cv2 and torch but one is). The
    one that is not (``torch._C._dynamo.autograd_compiler``: its parent has no
    such attribute) is filled by C: it holds builtin functions. So a stand-in a
    test puts under a name its real parent already holds (``cv2.dnn``) is
    caught, as is one that does not carry its own name. What still passes, in
    a test that first-imports the real package in the same scope: a stand-in
    named for its key that the test also sets as its parent's attribute
    (``pkg.sub = stub; sys.modules['pkg.sub'] = stub``), or one holding a
    builtin function under a parent without that attribute. Both read exactly
    like what a package builds.

    A cffi extension registers its ``lib`` object (a ``_cffi_backend.Lib``,
    not a module) the same way (``pygit2._libgit2.lib``): it is one only when
    it carries its own name and is its parent's attribute (a Lib holds builtin
    functions, so that alone says nothing).

    Args:
        name: The module's name in ``sys.modules``.
        mod: The module.
        modules: The modules now (the parent is looked up there).

    Returns:
        True for a module its package built.
    """
    cffi_lib = type(mod).__module__ == '_cffi_backend' and type(mod).__name__ == 'Lib'
    if not (issubclass(type(mod), types.ModuleType) or cffi_lib) or getattr(mod, '__name__', None) != name:
        return False
    parent_name, _, leaf = name.rpartition('.')
    parent = modules.get(parent_name)
    if parent is None:
        return False
    held = getattr(parent, leaf, _MISSING)
    if held is mod:
        return True
    return (
        held is _MISSING
        and not cffi_lib
        and any(isinstance(value, types.BuiltinFunctionType) for value in vars(mod).values())
    )


def put_back(before: Dict[str, Any], leaks: List[Tuple[str, str]]) -> None:
    """
    Undo the leaks: each name holds what it held when the scope began, or is gone if it was not there.

    Args:
        before: The snapshot when the scope began.
        leaks: The leaks to undo.
    """
    for name, _what in leaks:
        _put(name, before.get(name, _MISSING))


def _put(name: str, value: Any) -> None:
    """Put ``value`` under ``name`` in ``sys.modules`` (``_MISSING``: remove the name)."""
    if value is _MISSING:
        sys.modules.pop(name, None)
    else:
        sys.modules[name] = value


def _same_entries(one: Dict[str, Any], other: Dict[str, Any]) -> bool:
    """
    Whether two copies of ``sys.modules`` hold the same objects under the same names, in the same order.

    Objects are compared by identity: a stand-in may define ``__eq__`` and compare equal to what it replaced.
    A change of order alone answers False: that costs a new snapshot, never a verdict.
    """
    return len(one) == len(other) and all(map(operator.is_, one.values(), other.values())) and list(one) == list(other)


def import_pinned(names: Iterable[str]) -> Dict[str, Any]:
    """
    Import each pinned name once, and keep the real modules.

    Args:
        names: The top-level names to pin.

    Returns:
        name -> module, for each name that is installed and imports as a real
        module (a stand-in already under the name is not pinned).
    """
    pinned: Dict[str, Any] = {}
    for name in names:
        try:
            mod = importlib.import_module(name)
        except ImportError:
            continue
        if not is_stand_in(mod):
            pinned[name] = mod
    return pinned


def _is_worker(config) -> bool:
    """Whether this process is an xdist worker (the controller judges the expected leaks)."""
    return hasattr(config, 'workerinput')


class SysModulesGuard:
    """
    One test tree's sys.modules guard: its watched names, expected leaks, options and state.

    Registered as a pytest plugin (``register``); its hooks act only on test
    modules and tests under ``root``.
    """

    def __init__(
        self,
        *,
        watched: Iterable[str],
        expected: Mapping[ExpectedKey, str],
        option: str,
        source: str,
        root: Path,
        pinned: Iterable[str] = (),
    ) -> None:
        """
        A guard for one test tree.

        Args:
            watched: The top-level names whose modules are watched.
            expected: (test node id prefix, exact module name) -> why the leak is still left for its owner. Read
                when a leak is judged, so entries added later count.
            option: The command-line option's name, without dashes (``sys-modules-guard`` gives
                ``--sys-modules-guard`` and ``--sys-modules-guard-log``).
            source: The path a failure names, for the reader to find the rules.
            root: The directory whose tests this guard judges.
            pinned: Top-level names imported here, once, so every test of the tree finds the real module (watched as
                well; see the module docstring). None by default.
        """
        pinned = tuple(pinned)
        #: name -> the module imported for it here, for each pinned name that is installed
        self.pinned = import_pinned(pinned)
        self.watched = frozenset(watched) | frozenset(pinned)
        self.expected = expected
        self.option = option
        self.source = source
        self.root = Path(root).resolve()
        self._dest = option.replace('-', '_')
        self._property = f'{option}:expected'
        self._config = None
        #: ``sys.modules`` as ``watched_modules`` last saw it (its modules stay alive until the next snapshot), and
        #: the watched entries of it
        self._seen: Dict[str, Any] = {}
        self._seen_watched: Dict[str, Any] = {}
        #: path of a test or a test module -> whether it is under ``root`` (kept: resolving a path asks the disk)
        self._known_paths: Dict[Any, bool] = {}
        #: test node id -> the watched modules before its setup
        self._test_snapshots: Dict[str, Dict[str, Any]] = {}
        #: test module node id -> the leak its import left (failed on its first test)
        self._import_leaks: Dict[str, str] = {}
        #: test module node id -> the watched modules just before its import
        self._import_snapshots: Dict[str, Dict[str, Any]] = {}
        #: id(fixturedef) of a live fixture of a wider scope than a test -> each watched name it changed when it
        #: was set up: (what it found there, what it put there), _MISSING for none
        self._owned: Dict[int, Dict[str, Tuple[Any, Any]]] = {}
        #: Each name a fixture finalized during the current test (its setup or its teardown) had changed: (what
        #: it found there, what it put there), _MISSING for none
        self._finalized: Dict[str, Tuple[Any, Any]] = {}
        #: Each of those names -> id(fixturedef) of the finalized fixture the record is from
        self._finalized_by: Dict[str, int] = {}
        #: The test of this tree between its setup and the end of its teardown
        self._current: Optional[Any] = None
        #: Expected leaks matched at import time, not yet handed to a test report
        self._pending: List[ExpectedKey] = []
        #: The expected leaks matched in this session, and the prefixes whose tests ran (the controller's view)
        self._matched: Set[ExpectedKey] = set()
        self._ran: Set[str] = set()
        #: Expected entries whose tests ran without their leak (set at session finish)
        self._stale: List[ExpectedKey] = []

    # -----------------------------------------------------------------------
    # Wiring
    # -----------------------------------------------------------------------

    def add_options(self, parser) -> None:
        """The guard's mode, and where the report mode writes its log (called from a conftest's pytest_addoption)."""
        group = parser.getgroup(self.option)
        group.addoption(
            f'--{self.option}',
            dest=self._dest,
            choices=('fail', 'report', 'off'),
            default='fail',
            help='fail (default): a test that leaves a watched module changed fails; report: log every leak, fail nothing; off',
        )
        group.addoption(
            f'--{self.option}-log',
            dest=f'{self._dest}_log',
            default=None,
            help='report mode: one JSON line per leak',
        )

    def register(self, config) -> None:
        """Register this guard's hooks (called from a conftest's pytest_configure, once its options exist)."""
        self._config = config
        config.pluginmanager.register(self, f'rocketride-{self.option}')

    # -----------------------------------------------------------------------
    # Rules
    # -----------------------------------------------------------------------

    def watched_modules(self) -> Dict[str, Any]:
        """
        The watched entries of ``sys.modules``: name -> object.

        Most tests change nothing in ``sys.modules``. While it holds what it
        held at the last call, that call's snapshot is returned again, so two
        snapshots that are the same object have no change between them.

        Returns:
            The watched names and the objects they hold now (shared between calls: not to be modified).
        """
        now = dict(sys.modules)
        if not _same_entries(self._seen, now):
            watched = self.watched
            kept = {name: mod for name, mod in now.items() if name.partition('.')[0] in watched}
            # Only once the snapshot is whole: an exception above must not leave an older one passing for this one
            self._seen, self._seen_watched = now, kept
        return self._seen_watched

    def expected_key(self, nodeid: str, name: str) -> Optional[ExpectedKey]:
        """
        The expected entry a leak matches: its node id starts with the entry's prefix, its module is the entry's.

        Args:
            nodeid: The test (or test module) the leak is blamed on.
            name: The module name.

        Returns:
            The entry's key, or None when the leak is not expected.
        """
        for key in self.expected:
            prefix, module = key
            if name == module and nodeid.startswith(prefix):
                return key
        return None

    def in_tree(self, path: Any) -> bool:
        """Whether a test module or test at ``path`` belongs to this guard's tree."""
        if path is None:
            return False
        known = self._known_paths.get(path)
        if known is None:
            known = self._known_paths[path] = Path(path).resolve().is_relative_to(self.root)
        return known

    def mode(self) -> str:
        """fail, report or off (fail before the options are read)."""
        if self._config is None:
            return 'fail'
        return self._config.getoption(self._dest, 'fail') or 'fail'

    def _log(self, record: Dict[str, Any]) -> None:
        path = self._config.getoption(f'{self._dest}_log', None) if self._config is not None else None
        if path:
            with open(path, 'a', encoding='utf-8') as f:
                f.write(json.dumps(record) + '\n')

    def _judge(self, phase: str, nodeid: str, leaks: List[Tuple[str, str]]) -> Tuple[List[Tuple[str, str]], List]:
        """
        Log every leak; split them into the unexpected ones and the expected entries they match.

        Returns:
            (unexpected leaks, keys of the expected entries matched).
        """
        unexpected, matched = [], []
        for name, what in leaks:
            key = self.expected_key(nodeid, name)
            self._log(
                {
                    'phase': phase,
                    'nodeid': nodeid,
                    'module': name,
                    'what': what,
                    'expected': self.expected[key] if key is not None else None,
                }
            )
            if key is None:
                unexpected.append((name, what))
            else:
                matched.append(key)
        return unexpected, matched

    def _message(self, nodeid: str, leaks: List[Tuple[str, str]]) -> str:
        listed = '; '.join(f'{name}: {what}' for name, what in leaks)
        return (
            f'sys.modules leak left by {nodeid}: {listed}. Each was put back. Stand a module in with '
            'monkeypatch.setitem(sys.modules, ...) or patch.dict(sys.modules, ...), or save and restore it around the '
            f'import ({self.source}).'
        )

    # -----------------------------------------------------------------------
    # Hooks: a test module's import
    # -----------------------------------------------------------------------

    def pytest_collectstart(self, collector):
        """Snapshot the watched modules just before a test module of this tree is imported."""
        if (
            type(collector).__name__ == 'Module'
            and self.mode() != 'off'
            and self.in_tree(getattr(collector, 'path', None))
        ):
            self._import_snapshots[collector.nodeid] = self.watched_modules()

    def pytest_collectreport(self, report):
        """Right after a test module is imported: put back what it left, and hold the leak for its first test."""
        before = self._import_snapshots.pop(report.nodeid, None)
        if before is None:
            return
        leaks = changes(before, self.watched_modules())
        if not leaks:
            return
        put_back(before, leaks)
        unexpected, matched = self._judge('import', report.nodeid, leaks)
        self._pending.extend(matched)
        if unexpected and self.mode() == 'fail':
            self._import_leaks[report.nodeid] = (
                self._message(report.nodeid, unexpected) + ' (left while the test module was imported)'
            )

    # -----------------------------------------------------------------------
    # Hooks: a test, and the wider fixtures set up and finalized during it
    # -----------------------------------------------------------------------

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_setup(self, item):
        """Snapshot the watched modules before a test's setup; fail a module's first test for its import's leak."""
        if self.mode() != 'off' and self.in_tree(getattr(item, 'path', None)):
            self._current = item
            self._test_snapshots[item.nodeid] = self.watched_modules()
            message = self._import_leaks.pop(item.nodeid.split('::')[0], None)
            if message is not None:
                pytest.fail(message, pytrace=False)
        return (yield)

    @pytest.hookimpl(wrapper=True)
    def pytest_runtest_teardown(self, item, nextitem):  # noqa: ARG002
        """After a test's teardown: what it left changed, and what a wider fixture finalized with it did not put back.

        A wider fixture can also be finalized during this test's SETUP (pytest
        ends a parametrised instance when the next test needs another one): that
        record is kept for this comparison, so it is cleared only after it.
        """
        try:
            result = yield
        finally:
            before = self._test_snapshots.pop(item.nodeid, None)
            try:
                if before is not None:
                    leaks, restore = self._after_teardown(before)
                    for name, _what in leaks:
                        _put(name, restore[name])
                    unexpected, matched = self._judge('test', item.nodeid, leaks) if leaks else ([], [])
                    # The expected leaks matched here and at import time ride this test's report to the controller
                    for key in [*self._pending, *matched]:
                        item.user_properties.append((self._property, key))
                    self._pending.clear()
                    if unexpected and self.mode() == 'fail':
                        pytest.fail(self._message(item.nodeid, unexpected), pytrace=False)
            finally:
                if before is not None:
                    # Also when this test failed: a record left over would judge the next test's names
                    self._finalized.clear()
                    self._finalized_by.clear()
                    self._current = None
        return result

    @pytest.hookimpl(wrapper=True)
    def pytest_fixture_setup(self, fixturedef, request):  # noqa: ARG002
        """A fixture of a wider scope than a test owns each watched name it changes, while the name holds what it put there.

        Such a fixture is set up during the first test that asks for it and torn
        down with a later one, so what it stands in is not that test's leak;
        whether it puts each name back is checked when it is finalized.
        """
        if fixturedef.scope == 'function' or self._current is None:
            return (yield)
        before = self.watched_modules()
        try:
            return (yield)
        finally:
            after = self.watched_modules()
            # Every name whose object it changed, a first real import included: whether that is a leak is decided
            # when it is finalized, not here
            changed = {
                name: (before.get(name, _MISSING), after.get(name, _MISSING))
                for name in (() if before is after else {*before, *after})
                if before.get(name, _MISSING) is not after.get(name, _MISSING)
            }
            if changed:
                # A new live owner of a name finalized earlier in this setup takes over that record. When the ended
                # fixture had not put the name right (as this one found it), what that fixture found is what must
                # be there once this one ends too, so the stand-in it left is still caught; when it had (put back,
                # or its own first real import left in place), this one's own find stands. Every record is judged
                # before any is taken over: whether a submodule was its package's own first import reads the
                # package's record and which fixture each came from
                unsatisfied = {
                    name: self._finalized[name][0]
                    for name in changed
                    if name in self._finalized and not self._record_satisfied(name, self._finalized[name], before)
                }
                for name in changed:
                    self._finalized.pop(name, None)
                    self._finalized_by.pop(name, None)
                for name, found in unsatisfied.items():
                    changed[name] = (found, changed[name][1])
                self._owned[id(fixturedef)] = changed

    def pytest_fixture_post_finalizer(self, fixturedef, request):  # noqa: ARG002
        """A finalized fixture owns nothing any more: what it found, and what it put there, judge the name now."""
        owned = self._owned.pop(id(fixturedef), {})
        if self._current is None:
            # Ended outside this tree's tests (a session spanning another tree): no test of this tree to blame
            return
        for name, record in owned.items():
            self._finalized[name] = record
            self._finalized_by[name] = id(fixturedef)

    def _after_teardown(self, before: Dict[str, Any]) -> Tuple[List[Tuple[str, str]], Dict[str, Any]]:
        """
        The leaks a test's teardown leaves, and what to put back under each name.

        Compared with the test's own snapshot, except for two kinds of name. Every
        name a live wider fixture owns must still hold that fixture's object,
        whether or not the test's snapshot had it: a different object, or none, is
        the test's leak, put back to the fixture's object. A name a fixture
        finalized during this test (its setup or its teardown) had changed must
        hold again what that fixture found, whatever the test's snapshot holds.

        Args:
            before: The watched modules before the test's setup.

        Returns:
            (leaks, name -> the value to put back, ``_MISSING`` for none).
        """
        now = self.watched_modules()
        live: Dict[str, Any] = {}
        for owned in self._owned.values():
            for name, (_found, put_there) in owned.items():
                live[name] = put_there
        leaks: List[Tuple[str, str]] = []
        restore: Dict[str, Any] = {}
        for name, put_there in live.items():
            held = now.get(name, _MISSING)
            if held is put_there:
                continue
            state = 'dropped' if held is _MISSING else f'replaced by {type(held).__name__}'
            leaks.append((name, f"the wider fixture's module {state}"))
            restore[name] = put_there
        for name, what in changes(before, now):
            if name in self._finalized or name in live:
                continue
            restore[name] = before.get(name, _MISSING)
            leaks.append((name, what))
        for name, (found, put_there) in self._finalized.items():
            # A name a live wider fixture owns as well was judged with the live owners above
            if name in live:
                continue
            if self._record_satisfied(name, (found, put_there), now):
                continue
            held = now.get(name, _MISSING)
            state = 'dropped' if held is _MISSING else f'holds {type(held).__name__}'
            leaks.append((name, f'not put back by the wider fixture that stood it in ({state})'))
            restore[name] = found
        return sorted(leaks), restore

    def _record_satisfied(self, name: str, record: Tuple[Any, Any], modules: Dict[str, Any]) -> bool:
        """
        Whether a finalized fixture left a name as it must: what it found there, or its own first real import.

        Args:
            name: The name.
            record: (what the fixture found there, what it put there), ``_MISSING`` for none.
            modules: The modules to judge by.

        Returns:
            True when the name holds what the fixture found (put back; a name it
            added that the test which ended it dropped reads the same, and cannot
            be told from the fixture's own removal), or holds what it put there
            when that was its own first real import (or a submodule its package
            built with it), left in place.
        """
        found, put_there = record
        held = modules.get(name, _MISSING)
        if held is found:
            return True
        return held is put_there and found is _MISSING and self._first_import_of_its_own(name, held, modules)

    def _first_import_of_its_own(self, name: str, mod: Any, now: Dict[str, Any]) -> bool:
        """
        Whether what a finalized fixture left under a name it added is its own first real import.

        A module loaded from disk is; so is a submodule its package built (in C),
        when the same fixture added that package too (a package another fixture
        first imported does not vouch for a child this one added).

        Args:
            name: The name.
            mod: What the fixture put there and the name still holds.
            now: The modules now.

        Returns:
            True for the fixture's own first real import.
        """
        if not is_stand_in(mod):
            return True
        top = name.partition('.')[0]
        if top == name or top not in self._finalized or self._finalized[top][0] is not _MISSING:
            return False
        if self._finalized_by.get(top) != self._finalized_by.get(name):
            return False
        package = now.get(top, _MISSING)
        return package is not _MISSING and not is_stand_in(package) and _built_by_its_package(name, mod, now)

    # -----------------------------------------------------------------------
    # Hooks: the expected leaks, judged where the reports gather
    # -----------------------------------------------------------------------

    def pytest_runtest_logreport(self, report):
        """Gather each expected leak a test's report carries, and whether an expected entry's tests ran."""
        for key, value in getattr(report, 'user_properties', ()):
            if key == self._property:
                self._matched.add(tuple(value))
        for prefix, _module in self.expected:
            if report.nodeid.startswith(prefix):
                self._ran.add(prefix)

    def pytest_sessionfinish(self, session, exitstatus):  # noqa: ARG002
        """Fail the run for a test module whose import leaked but none of whose tests ran, and for a stale entry."""
        if self.mode() != 'fail':
            return
        if self._import_leaks:
            for message in self._import_leaks.values():
                sys.stderr.write(message + '\n')
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
        if _is_worker(session.config):
            return
        self._stale = sorted(key for key in self.expected if key[0] in self._ran and tuple(key) not in self._matched)
        if self._stale:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED

    def pytest_terminal_summary(self, terminalreporter):
        """List the expected leaks met in this run, and each entry whose tests ran without its leak."""
        if self.mode() == 'off' or _is_worker(terminalreporter.config):
            return
        met = sorted(key for key in self.expected if tuple(key) in self._matched)
        if met:
            terminalreporter.section(f'{self.option}: expected leaks (put back, not failed)')
            for prefix, module in met:
                terminalreporter.write_line(f'{prefix} {module}: {self.expected[(prefix, module)]}')
        if self._stale:
            terminalreporter.section(f'{self.option}: expected leaks no longer left', red=True)
            for prefix, module in self._stale:
                terminalreporter.write_line(
                    f'{prefix} {module}: its tests ran without this leak, so it is fixed. Remove the entry '
                    f'({self.source}); if only some of its tests were selected, run them all.',
                    red=True,
                )
