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
The sys.modules guard for nodes/test (F82): a test leaves the modules it found (the rules of packages/ai/tests/_sys_modules_guard.py)

A test (or a test module, while it is imported) that replaces a watched
module in ``sys.modules`` with a stand-in, drops one, or leaves a stand-in
under a watched name it added, hands that stand-in to every later test in the
same process: under xdist, which tests a worker runs before which is not
fixed, so the result is a failure that comes and goes with the scheduling.

What is watched: every module under ``WATCHED`` (the engine's own packages and
the vendor SDKs these tests stand in for). A change is a leak when, after a
scope ends, a watched name that was there before is gone or holds a different
object, or a watched name added since holds a stand-in (not a module loaded
from disk). A real module imported for the first time is not a change.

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
  instance when the next test needs another). When such a fixture is finalized, each
  name it changed must hold again what it found there, or, for a name it
  added with its own first real import, what it put there; one that does
  neither is a leak, blamed on the test during which the fixture ended (its
  setup or its teardown). A name the fixture added that the test which ended
  it dropped cannot be told from the fixture's own removal, and passes. A
  leak is put back (to what the test, or the fixture, found), and that test
  fails.

``EXPECTED`` lists the leaks still left for their owners, each with its
reason: they are reported, never failed, until removed from the list.

Cost: one pass over ``sys.modules`` before each setup and one after each
teardown, plus a pass over the names the live wider fixtures own: about
0.5 ms per test at 1,552 modules with 100 owned names, linear in both.

``--sys-modules-guard=report`` records every leak (to ``--sys-modules-guard-log``,
one JSON line each) and fails nothing: the survey mode.
"""

import json
import sys
import types
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest

#: The engine's own packages and the vendor SDKs the packages/ai tests stand in for
_ENGINE_AND_SDKS = frozenset(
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

#: The third-party packages the node tests stand in for
_NODE_SDKS = frozenset(
    {
        'PIL',
        'aiohttp',
        'arango',
        'chromadb',
        'cohere',
        'discord',
        'elasticsearch',
        'filetype',
        'google',
        'google_auth_httplib2',
        'grpc',
        'httplib2',
        'img2table',
        'json5',
        'landingai_ade',
        'langchain',
        'langchain_anthropic',
        'langchain_aws',
        'langchain_openai',
        'langchain_text_splitters',
        'llama_cloud_services',
        'llama_parse',
        'mistralai',
        'msal',
        'neo4j',
        'openai',
        'opensearchpy',
        'pinecone',
        'psycopg2',
        'pygit2',
        'pymilvus',
        'qdrant_client',
        'rank_bm25',
        'redis',
        'sounddevice',
        'tenacity',
        'tiktoken',
        'weaviate',
    }
)

#: The node packages, by the top-level names the node tests import them under
_NODE_PACKAGES = frozenset(
    entry.name
    for entry in (Path(__file__).resolve().parents[1] / 'src' / 'nodes').iterdir()
    if entry.is_dir() and not entry.name.startswith(('_', '.'))
)

#: The top-level names whose modules are watched
WATCHED = _ENGINE_AND_SDKS | _NODE_SDKS | _NODE_PACKAGES


#: Leaks left for their owners: (test node id prefix, module name) -> why it is still expected
EXPECTED: Dict[Tuple[str, str], str] = {
    ('test/test_graph_neo4j.py', 'ai.common'): (
        'its import window keeps the ai.common modules it loads against its stubs (graph, config_utils, '
        'tool_args); the fix restores the whole map, coming in a database-node change'
    ),
    ('test/test_rocketride_db.py::TestAccountStub', 'ai.account'): (
        'account_cls records ai.account.base and ai.account.oss after loading them, so monkeypatch puts back '
        'the copies; the fix records them first, coming in the node-pattern change'
    ),
}

_MISSING = object()

#: test node id -> the watched modules before its setup
_test_snapshots: Dict[str, Dict[str, Any]] = {}
#: test module node id -> the leak its import left (failed on its first test)
_import_leaks: Dict[str, str] = {}
#: test module node id -> the watched modules just before its import
_import_snapshots: Dict[str, Dict[str, Any]] = {}
#: id(fixturedef) of a live fixture of a wider scope than a test -> each watched name it changed when it was
#: set up: (what it found there, what it put there), _MISSING for none
_owned: Dict[int, Dict[str, Tuple[Any, Any]]] = {}
#: Each name a fixture finalized during the current test (its setup or its teardown) had changed: (what it found
#: there, what it put there), _MISSING for none
_finalized: Dict[str, Tuple[Any, Any]] = {}


def watched_modules() -> Dict[str, Any]:
    """
    The watched entries of ``sys.modules``: name -> object.

    Returns:
        The watched names and the objects they hold now.
    """
    return {name: mod for name, mod in list(sys.modules.items()) if name.partition('.')[0] in WATCHED}


def is_stand_in(mod: Any) -> bool:
    """
    Whether a ``sys.modules`` entry is a stand-in rather than a module loaded by the import system.

    A real module is of a module type and carries a ``__file__``, a non-empty
    ``__path__``, or an import spec with a loader (built-in and frozen
    modules). A ``types.ModuleType`` built by hand, a ``Mock`` (a mock specced
    on a module included: it passes ``isinstance`` and carries the module's
    ``__file__``, but its own type is no module type), ``None`` (an import
    blocker) or any other object is a stand-in.

    Args:
        mod: The entry.

    Returns:
        True for a stand-in.
    """
    if not issubclass(type(mod), types.ModuleType):
        return True
    if getattr(mod, '__file__', None) or getattr(mod, '__path__', None):
        return False
    spec = getattr(mod, '__spec__', None)
    return spec is None or getattr(spec, 'loader', None) is None


def changes(before: Dict[str, Any], after: Dict[str, Any]) -> List[Tuple[str, str]]:
    """
    The leaks between two snapshots of the watched modules.

    Args:
        before: The snapshot when the scope began.
        after: The snapshot now.

    Returns:
        (module name, what happened) for each leak, sorted by name.
    """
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
    not a module) the same way (``pygit2._libgit2.lib``): it is one when it
    carries its own name and is its parent's attribute.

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
        if name in before:
            sys.modules[name] = before[name]
        else:
            sys.modules.pop(name, None)


def expected_reason(nodeid: str, name: str) -> Optional[str]:
    """
    The reason a leak is still expected, if ``EXPECTED`` lists it.

    Args:
        nodeid: The test (or test module) the leak is blamed on.
        name: The module name.

    Returns:
        The reason, or None when the leak is not expected.
    """
    for (prefix, module), reason in EXPECTED.items():
        if nodeid.startswith(prefix) and (name == module or name.startswith(module + '.')):
            return reason
    return None


def _mode(config) -> str:
    return config.getoption('nodes_sys_modules_guard', 'fail') or 'fail'


def _log(config, record: Dict[str, Any]) -> None:
    path = config.getoption('nodes_sys_modules_guard_log', None)
    if path:
        with open(path, 'a', encoding='utf-8') as f:
            f.write(json.dumps(record) + '\n')


def _report(config, phase: str, nodeid: str, scope: str, leaks: List[Tuple[str, str]]) -> List[Tuple[str, str]]:
    """Log every leak; return the ones that are not expected."""
    unexpected = []
    for name, what in leaks:
        reason = expected_reason(nodeid, name)
        _log(
            config, {'phase': phase, 'nodeid': nodeid, 'scope': scope, 'module': name, 'what': what, 'expected': reason}
        )
        if reason is None:
            unexpected.append((name, what))
    return unexpected


def _message(nodeid: str, leaks: List[Tuple[str, str]]) -> str:
    listed = '; '.join(f'{name}: {what}' for name, what in leaks)
    return (
        f'sys.modules leak left by {nodeid}: {listed}. Each was put back. Stand a module in with '
        'monkeypatch.setitem(sys.modules, ...) or patch.dict(sys.modules, ...), or save and restore it around the import '
        '(nodes/test/_sys_modules_watch.py).'
    )


# ---------------------------------------------------------------------------
# pytest hooks (registered by conftest.py)
# ---------------------------------------------------------------------------


def add_options(parser):
    """The guard's mode, and where the report mode writes its log (called by conftest's pytest_addoption)."""
    group = parser.getgroup('nodes-sys-modules-guard')
    group.addoption(
        '--nodes-sys-modules-guard',
        dest='nodes_sys_modules_guard',
        choices=('fail', 'report', 'off'),
        default='fail',
        help='fail (default): a test that leaves a watched module changed fails; report: log every leak, fail nothing; off',
    )
    group.addoption(
        '--nodes-sys-modules-guard-log',
        dest='nodes_sys_modules_guard_log',
        default=None,
        help='report mode: one JSON line per leak',
    )


def pytest_collectstart(collector):
    """Snapshot the watched modules just before a test module is imported."""
    if type(collector).__name__ == 'Module' and _mode(collector.config) != 'off':
        _import_snapshots[collector.nodeid] = watched_modules()


def pytest_collectreport(report):
    """Right after a test module is imported: put back what it left, and hold the leak for its first test."""
    before = _import_snapshots.pop(report.nodeid, None)
    if before is None:
        return
    leaks = changes(before, watched_modules())
    if not leaks:
        return
    config = _CONFIG[0]
    unexpected = _report(config, 'import', report.nodeid, report.nodeid, leaks) if config is not None else leaks
    put_back(before, [leak for leak in leaks if expected_reason(report.nodeid, leak[0]) is None])
    if unexpected and (config is None or _mode(config) == 'fail'):
        _import_leaks[report.nodeid] = (
            _message(report.nodeid, unexpected) + ' (left while the test module was imported)'
        )


#: The session's config (the collect-report hook is not handed one)
_CONFIG: List[Any] = [None]


def pytest_configure(config):
    """Keep the config for the collection hooks."""
    _CONFIG[0] = config


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup(item):
    """Snapshot the watched modules before a test's setup; fail a module's first test for its import's leak."""
    if _mode(item.config) != 'off':
        _test_snapshots[item.nodeid] = watched_modules()
        message = _import_leaks.pop(item.nodeid.split('::')[0], None)
        if message is not None:
            pytest.fail(message, pytrace=False)
    return (yield)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item, nextitem):  # noqa: ARG001
    """After a test's teardown: what it left changed, and what a wider fixture finalized with it did not put back.

    A wider fixture can also be finalized during this test's SETUP (pytest
    ends a parametrised instance when the next test needs another one): that
    record is kept for this comparison, so it is cleared only after it.
    """
    try:
        result = yield
    finally:
        before = _test_snapshots.pop(item.nodeid, None)
        try:
            if before is not None and _mode(item.config) != 'off':
                leaks, restore = _after_teardown(before)
                if leaks:
                    unexpected = _report(item.config, 'test', item.nodeid, item.nodeid, leaks)
                    for name, _what in leaks:
                        if expected_reason(item.nodeid, name) is None:
                            _put(name, restore[name])
                    if unexpected and _mode(item.config) == 'fail':
                        pytest.fail(_message(item.nodeid, unexpected), pytrace=False)
        finally:
            # Also when this test failed: a record left over would judge the next test's names
            _finalized.clear()
    return result


@pytest.hookimpl(wrapper=True)
def pytest_fixture_setup(fixturedef, request):  # noqa: ARG001
    """A fixture of a wider scope than a test owns each watched name it changes, while the name holds what it put there.

    Such a fixture is set up during the first test that asks for it and torn
    down with a later one, so what it stands in is not that test's leak;
    whether it puts each name back is checked when it is finalized.
    """
    if fixturedef.scope == 'function' or _CONFIG[0] is None or _mode(_CONFIG[0]) == 'off':
        return (yield)
    before = watched_modules()
    try:
        return (yield)
    finally:
        after = watched_modules()
        # Every name whose object it changed, a first real import included: whether that is a leak is decided
        # when it is finalized, not here
        changed = {
            name: (before.get(name, _MISSING), after.get(name, _MISSING))
            for name in {*before, *after}
            if before.get(name, _MISSING) is not after.get(name, _MISSING)
        }
        if changed:
            # A new live owner of a name finalized earlier in this setup takes over that record. When the ended
            # fixture had not put the name right (as this one found it), what that fixture found is what must be
            # there once this one ends too, so the stand-in it left is still caught; when it had (put back, or its
            # own first real import left in place), this one's own find stands
            for name in changed:
                record = _finalized.pop(name, None)
                if record is not None and not _record_satisfied(name, record, before):
                    changed[name] = (record[0], changed[name][1])
            _owned[id(fixturedef)] = changed


def pytest_fixture_post_finalizer(fixturedef, request):  # noqa: ARG001
    """A finalized fixture owns nothing any more: what it found, and what it put there, judge the name now."""
    for name, record in _owned.pop(id(fixturedef), {}).items():
        _finalized[name] = record


def _put(name: str, value: Any) -> None:
    """Put ``value`` under ``name`` in ``sys.modules`` (``_MISSING``: remove the name)."""
    if value is _MISSING:
        sys.modules.pop(name, None)
    else:
        sys.modules[name] = value


def _after_teardown(before: Dict[str, Any]) -> Tuple[List[Tuple[str, str]], Dict[str, Any]]:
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
    now = watched_modules()
    live: Dict[str, Any] = {}
    for owned in _owned.values():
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
        if name in _finalized or name in live:
            continue
        restore[name] = before.get(name, _MISSING)
        leaks.append((name, what))
    for name, (found, put_there) in _finalized.items():
        # A name a live wider fixture owns as well was judged with the live owners above
        if name in live:
            continue
        if _record_satisfied(name, (found, put_there), now):
            continue
        held = now.get(name, _MISSING)
        state = 'dropped' if held is _MISSING else f'holds {type(held).__name__}'
        leaks.append((name, f'not put back by the wider fixture that stood it in ({state})'))
        restore[name] = found
    return sorted(leaks), restore


def _record_satisfied(name: str, record: Tuple[Any, Any], modules: Dict[str, Any]) -> bool:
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
    return held is put_there and found is _MISSING and _first_import_of_its_own(name, held, modules)


def _first_import_of_its_own(name: str, mod: Any, now: Dict[str, Any]) -> bool:
    """
    Whether what a finalized fixture left under a name it added is its own first real import.

    A module loaded from disk is; so is a submodule its package built (in C),
    when the fixture added that package too.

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
    if top == name or top not in _finalized or _finalized[top][0] is not _MISSING:
        return False
    package = now.get(top, _MISSING)
    return package is not _MISSING and not is_stand_in(package) and _built_by_its_package(name, mod, now)


def pytest_sessionfinish(session, exitstatus):  # noqa: ARG001
    """A test module whose import leaked but none of whose tests ran here still fails the run."""
    if _import_leaks and _mode(session.config) == 'fail':
        for message in _import_leaks.values():
            sys.stderr.write(message + '\n')
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
