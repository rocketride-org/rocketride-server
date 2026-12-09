"""Put ``lib/`` ahead of ``dist`` on ``sys.path`` so ``import depends`` reads the source tree."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'lib'))

# No test process moves the packages of the engine running it. Importing rocketlib (rocketlib/types.py
# calls load_depends at import, which test_flush_hook and test_media_normalization reach while they are
# collected) runs the first depends() of the process, and that first call moves every installed package
# the lock pins otherwise, for real, into the interpreter's own site-packages. Marked as already done
# here, before any test file is collected; a case that tests the move resets it on a fake site-packages.
import depends  # noqa: E402

depends._converged = True


# A store of the run's own. Without RR_STORE_URL the server code keeps its store under the
# user's home (~/.rocketlib/store), the developer's own. The same lines sit in the conftest.py
# of every pytest root, since no module is importable from all of them: packages/ai/tests,
# nodes/test, packages/client-python/tests, packages/client-mcp/tests,
# packages/server/engine-lib/rocketlib-python/tests, tools/contract_checks/test,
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


@pytest.hookimpl(trylast=True, specname='pytest_configure')
def pytest_configure_own_store(config: pytest.Config) -> None:
    """Say once, at the top of the run, which store it uses when this conftest named it."""
    reporter = config.pluginmanager.get_plugin('terminalreporter')
    if _OWN_STORE and reporter is not None:
        reporter.write_line(f'RR_STORE_URL={_OWN_STORE} (a fresh store of this run; set RR_STORE_URL to name another)')
