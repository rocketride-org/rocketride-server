import sys
from pathlib import Path

import pytest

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

    Store.reset()
    yield
    Store.reset()


@pytest.fixture(autouse=True)
def _reset_keyring_backend():
    """Clear the process's keyring registry around every test (R250).

    ``ai.egress.keyring`` holds one registered backend for the whole process,
    and ``TaskServer.start_egress`` keeps a registered one rather than its
    own (an extension's keyring wins). So a test that left a backend
    registered handed it to every later test in the same process: under
    xdist, ``test_egress_wiring``'s check that the server registers its own
    file keyring then saw the leaked one (a real ``FileKeyringBackend`` on
    ``dirname(sys.executable)``) whenever the worker had not run a test that
    clears it in between. Cleared, not saved and restored: restoring would
    hand a leaked backend back. A test registers what it needs itself.
    """
    try:
        from ai.egress.keyring import set_keyring_backend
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
def _reset_egress_gateway():
    """Start every test with no egress gateway installed (R389).

    ``setNodeGateway`` is the engine's one call: the first in a process is
    the only one, and every later call is refused. Each test is a fresh
    start, so its own first call (a data server starting, a fixture
    installing a gateway) is the one taken. Through the tests' way in,
    which the node engine closes at its start (``ai.node``).
    """
    try:
        from rocketlib.gateway import _test_gateway
    except ImportError as exc:
        # As for the Store: outside the engine environment there is no gateway
        if (exc.name or '').split('.')[0] != 'rocketlib':
            raise
        yield
        return

    _test_gateway(None, unset=True)
    yield
    _test_gateway(None, unset=True)
