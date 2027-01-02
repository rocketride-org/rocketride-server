"""
Pytest bootstrap for the framework's own unit tests.

This conftest exists for one purpose: make the ``contract_checks`` package
importable from the test files when pytest is invoked on this directory.
The engine binary's default ``sys.path`` doesn't include
``tools/contract_checks/src``, so we insert it here before any test file
runs ``from contract_checks.X import ...``.

Note: the contract-verification path (``builder check-externals:run``) does
NOT go through pytest. It invokes ``tools/contract_checks/cli.py`` directly.
This conftest only matters for ``builder check-externals:test``, which runs
the framework's own unit tests (``test_extractor.py``, ``test_runner.py``,
``test_own_folder.py``, ``test_matplotlib_guard.py``, ``test_rows_file.py``).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest


_SRC_DIR = Path(__file__).resolve().parents[1] / 'src'
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))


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


@pytest.hookimpl(trylast=True, specname='pytest_configure')
def pytest_configure_own_store(config: pytest.Config) -> None:
    """Say once, at the top of the run, which store it uses when this conftest named it."""
    reporter = config.pluginmanager.get_plugin('terminalreporter')
    if _OWN_STORE and reporter is not None:
        reporter.write_line(f'RR_STORE_URL={_OWN_STORE} (a fresh store of this run; set RR_STORE_URL to name another)')
