import os
import sys
from pathlib import Path

import pytest


# A store of the run's own. Without RR_STORE_URL the server code keeps its store under the
# user's home (~/.rocketlib/store), the developer's own. The same lines sit in the conftest.py
# of every pytest root, since no module is importable from all of them: packages/ai/tests,
# nodes/test, packages/client-python/tests, packages/client-mcp/tests,
# packages/rocketlib/tests, tools/contract_checks/test,
# tools/sync_models/test and tests/.
def _own_store() -> str:
    """Name a fresh, empty store for the run when the runner named none; return it, or '' when the runner did.

    Set in os.environ as this conftest loads, before xdist starts its workers, so the
    workers and every process a test starts inherit it. A value the runner set is kept.
    """
    import os
    import tempfile

    if os.environ.get('RR_STORE_URL'):
        return ''
    os.environ['RR_STORE_URL'] = 'filesystem://' + Path(tempfile.mkdtemp(prefix='rr-test-store-')).as_posix()
    return os.environ['RR_STORE_URL']


_OWN_STORE = _own_store()
_SESSION_STORE_URL = os.environ.get('RR_STORE_URL', '')


@pytest.hookimpl(trylast=True, specname='pytest_configure')
def pytest_configure_own_store(config: pytest.Config) -> None:
    """Say once, at the top of the run, which store it uses when this conftest named it."""
    reporter = config.pluginmanager.get_plugin('terminalreporter')
    if _OWN_STORE and reporter is not None:
        reporter.write_line(f'RR_STORE_URL={_OWN_STORE} (a fresh store of this run; set RR_STORE_URL to name another)')


# Reactively strip the debugger / pytest rootdir entries that point at
# stale dist content. Triggers only under the VS Code debug attach.
# sys.path[0] = packages/ai  (pytest rootdir from pyproject.toml)
# sys.path[1] = ''           (cwd = dist/server, injected by debugpy)
if len(sys.path) >= 2 and Path(sys.path[0]) == Path(__file__).parent.parent and sys.path[1] == '':
    del sys.path[0:2]

# The sys.modules guard: a test, or a test module's import, that leaves a watched module changed fails
from ._sys_modules_guard import WATCHED, SysModulesGuard  # noqa: E402

#: Leaks left for their owners: (test node id prefix, exact module name) -> why it is still expected
SYS_MODULES_EXPECTED = {}

_SYS_MODULES_GUARD = SysModulesGuard(
    watched=WATCHED,
    expected=SYS_MODULES_EXPECTED,
    option='sys-modules-guard',
    source='packages/ai/tests/_sys_modules_guard.py',
    root=Path(__file__).parent,
)


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    """Mask every credential in a test's report before it is shown or sent on (a live test's DSN, its password)."""
    outcome = yield
    from tests.credential_mask import mask_report

    mask_report(outcome.get_result())


def pytest_addoption(parser):
    """The sys.modules guard's options."""
    _SYS_MODULES_GUARD.add_options(parser)


def pytest_configure(config):
    """Register the sys.modules guard, once its options exist."""
    _SYS_MODULES_GUARD.register(config)


# The long-running test files, relative to this folder: every case in one is marked ``full``. ``ai:test`` leaves
# them out and ``ai:test-full`` runs them first (packages/ai/scripts/tasks.js). No CI job in this
# repository runs them, for now (docs/development/ci-gates.md, "The long tests"): they are run by hand, so run
# ``./builder ai:test-full`` yourself when you change what one of them covers. Each took the hosted Linux
# runner's main pass from 0.8 to 5.6 minutes (measured 2026-12-13), at 2 seconds a case or more
FULL_TEST_FILES = (
    'ai/common/utils/test_outbound.py',
    'ai/account/test_oss_default_grant.py',
    'ai/modules/task/test_task_crash.py',
    'ai/modules/shell/test_engine_statuses.py',
    'rocketlib/test_frame_injection.py',
)


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    """Mark every case of a long-running file ``full``, before the marker expression selects."""
    full = {(Path(__file__).parent / name).resolve() for name in FULL_TEST_FILES}
    for item in items:
        if Path(str(item.path)).resolve() in full:
            item.add_marker(pytest.mark.full)


@pytest.fixture(autouse=True)
def _reset_store_singleton():
    """Drop the Store process singleton around every test.

    The singleton is built lazily from RR_STORE_URL on first Store.instance()
    call and carries the process-wide _shared_handles / _shared_write_locks
    registries. Without this reset, the first test to touch the singleton
    would pin whatever env was live at that moment for the REST of the
    session, making any singleton-reaching test order-dependent and stateful.
    """
    try:
        from ai.account import account
        from ai.account.store import Store
    except ImportError as exc:
        # ai.account needs engine-env modules (rocketlib). In a plain venv
        # (e.g. running the mcp module tests directly) the import fails —
        # and nothing could have built the singleton there, so there is
        # nothing to reset. Any OTHER import failure is a real breakage and
        # must not be silenced into order-dependent tests.
        if (exc.name or '').split('.')[0] != 'rocketlib':
            raise
        yield
        return

    def _reset() -> None:
        if _SESSION_STORE_URL:
            os.environ['RR_STORE_URL'] = _SESSION_STORE_URL
        Store.reset()
        account._deployments_backend = None
        account._desktop_backend_instance = None

    _reset()
    yield
    _reset()


@pytest.fixture(autouse=True)
def _reset_keyring_backend():
    """Clear the process's keyring registry around every test.

    ``ai.credentials.keyring`` holds one registered backend for the whole process,
    and ``TaskServer.read_outbound_setting`` keeps a registered one rather than its
    own (an extension's keyring wins). So a test that left a backend
    registered handed it to every later test in the same process: under
    xdist, ``test_doors_wiring``'s check that the server registers its own
    file keyring then saw the leaked one (a real ``FileKeyringBackend`` in
    ``~/.rocketlib``) whenever the worker had not run a test that
    clears it in between. Cleared, not saved and restored: restoring would
    hand a leaked backend back. A test registers what it needs itself.
    """
    try:
        from ai.credentials.keyring import set_keyring_backend
    except ImportError as exc:
        # As for the Store: outside the engine environment nothing could have
        # registered a keyring; any other import failure is a real breakage
        if (exc.name or '').split('.')[0] != 'rocketlib':
            raise
        yield
        return

    set_keyring_backend(None)
    yield
    set_keyring_backend(None)


@pytest.fixture(autouse=True)
def _reset_node_channel():
    """Start and end every test with no node channel installed.

    A node's doors (``self.state``, ``self.files``, ``self.database``, ``self.vector`` and ``self.graph``) send
    over the one channel the engine's data server installs (``rocketlib.setNodeChannel``). A test that stands in
    a channel of its own installs it the same way; none is left for the next test.
    """
    try:
        from rocketlib import setNodeChannel
    except ImportError:
        # Outside the engine environment there is no rocketlib to reset
        yield
        return

    setNodeChannel(None)
    yield
    setNodeChannel(None)


@pytest.fixture(autouse=True)
def _reset_builtin_schema_cache():
    """Start and end every test with no engine schema cached by ``node_config.node_schema``.

    The cache holds the engine's built-in schemas for the life of the process. A test that stands in its own
    ``getServiceSchema`` would otherwise read a schema an earlier test cached, or leave its own for a later one.
    Only cleared when the module is loaded: outside the engine environment nothing could have filled it.
    """
    node_config = sys.modules.get('ai.common.node_config')
    if node_config is not None:
        node_config._BUILTIN_SCHEMA_CACHE.clear()
    yield
    node_config = sys.modules.get('ai.common.node_config')
    if node_config is not None:
        node_config._BUILTIN_SCHEMA_CACHE.clear()


@pytest.fixture(autouse=True)
def _reset_credit_watch():
    """Start and end every test with a credit watch that knows no org and tells nobody.

    The watch is one per process and remembers what the account said about each paying org; tests give
    different answers for the same org ids. A test that builds a server gets the watch that server resets.
    Only reset when the module is loaded: nothing could have filled it otherwise.
    """
    module = sys.modules.get('ai.modules.task.credit_watch')
    if module is not None:
        module.credit_watch.reset()
    yield
    module = sys.modules.get('ai.modules.task.credit_watch')
    if module is not None:
        module.credit_watch.reset()
