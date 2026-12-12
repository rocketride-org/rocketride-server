# MIT License
# Copyright (c) 2026 Aparavi Software AG
# Pytest configuration and fixtures for rocketride-mcp tests.
#
# Follows the same patterns as client-python and nodes/test:
# - Load .env from repo root

import sys
from pathlib import Path

# Ensure rocketride_mcp is importable. engine.exe uses an embedded Python in isolated mode,
# which ignores PYTHONPATH at startup, so we add the package path to sys.path from here.
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
for _path in (_REPO_ROOT / 'build' / 'clients' / 'mcp' / 'src', _REPO_ROOT / 'packages' / 'client-mcp' / 'src'):
    if _path.exists() and str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import asyncio
from typing import Iterator
from unittest.mock import AsyncMock, MagicMock

import pytest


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


# Load .env from repo root before imports that use env
PROJECT_ROOT = _REPO_ROOT
try:
    from dotenv import load_dotenv

    load_dotenv(PROJECT_ROOT / '.env')
except ImportError:
    pass


@pytest.fixture(scope='session')
def event_loop() -> Iterator[asyncio.AbstractEventLoop]:
    """Create event loop for async tests (same as nodes/test)."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


# -----------------------------------------------------------------------------
# Unit-test fixtures (no server required)
# -----------------------------------------------------------------------------


@pytest.fixture
def env_rocketride(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set ROCKETRIDE_* env vars so load_settings() succeeds."""
    monkeypatch.setenv('ROCKETRIDE_AUTH', 'test-api-key')
    monkeypatch.setenv('ROCKETRIDE_URI', 'wss://test.example.com')


@pytest.fixture
def mock_rocketride_client() -> MagicMock:
    """Minimal mock RocketRideClient for unit tests (no server)."""
    client = MagicMock()
    client.build_request = MagicMock(return_value={'command': 'rrext_get_tasks'})
    client.request = AsyncMock(
        return_value={
            'body': {
                'tasks': [
                    {'name': 'Task1', 'description': 'First task'},
                    {'name': 'Task2', 'description': 'Second task'},
                ],
            },
        }
    )
    return client
