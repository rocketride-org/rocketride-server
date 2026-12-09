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
Pytest configuration and shared fixtures for client-python tests.

Provides TEST_CONFIG, ensure_clean_pipeline, and a connected client fixture
following the same patterns as client-mcp/tests/conftest.py.
"""

# Configure Python path for tests to import rocketride from source
import sys
from pathlib import Path

src_path = Path(__file__).parent.parent / 'src'
if str(src_path) not in sys.path:
    sys.path.insert(0, str(src_path))

# rocketride_common ships INSIDE the rocketride wheel — client-python:wheel-source
# stages it under src/ beside this package, and client-python:sync-source drops a
# copy next to it in dist/server — so at runtime the two always sit together. The
# source tree is the ONE layout where they are apart, and that is the layout these
# tests import from, so the sibling package has to be put on the path explicitly.
#
# Without this the suite resolved its two halves from different places: rocketride
# from source via the line above, rocketride_common from whatever sync-source had
# left in dist/server, which is on the engine's sys.path. That passes on a machine
# that has run a build and fails on a clean CI runner — as it did, collecting
# test_formatters_truncate.py:
#
#   src/rocketride/cli/__init__.py:44   from .main import main
#   src/rocketride/cli/main.py:52       from .utils.env import (...)
#   src/rocketride/cli/utils/env.py:29  from rocketride_common.env import (...)
#   E   ModuleNotFoundError: No module named 'rocketride_common'
#
# Note the test that failed only wanted a string formatter: cli/__init__ eagerly
# imports main, so touching ANY rocketride.cli submodule pulls the whole chain.
common_path = Path(__file__).parents[2] / 'client-common' / 'python' / 'src'
if str(common_path) not in sys.path:
    sys.path.insert(0, str(common_path))

import os
from typing import Any, AsyncGenerator, Dict

import pytest
import pytest_asyncio

from rocketride import RocketRideClient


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


# =========================================================================
# TEST CONFIGURATION
# =========================================================================

TEST_CONFIG: Dict[str, Any] = {
    # An IP, not 'localhost': on Windows the name tries ::1 first, ~2 s per connect.
    'uri': os.getenv('ROCKETRIDE_URI', 'http://127.0.0.1:5565'),
    'auth': os.getenv('ROCKETRIDE_APIKEY', 'MYAPIKEY'),
    'timeout': 30.0,
}


async def ensure_clean_pipeline(client: RocketRideClient, token: str) -> None:
    """Clean up pipeline if it exists, ignoring errors."""
    try:
        await client.terminate(token)
    except Exception:
        pass


# =========================================================================
# FIXTURES
# =========================================================================


@pytest_asyncio.fixture
async def client() -> AsyncGenerator[RocketRideClient, None]:
    """Provide a connected RocketRideClient, disconnecting on teardown."""
    _client = RocketRideClient(uri=TEST_CONFIG['uri'], auth=TEST_CONFIG['auth'])
    await _client.connect()
    try:
        yield _client
    finally:
        if _client.is_connected():
            await _client.disconnect()


_GRPC_EXPORTER = 'opentelemetry.exporter.otlp.proto.grpc'


@pytest.fixture
def no_grpc_exporter(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make the OTLP gRPC exporter unimportable for one test, installed or not.

    Whether the package is on disk depends on which nodes have run on this
    engine interpreter, and that can change while the suite is running.

    Args:
        monkeypatch: Restores sys.modules when the test ends.
    """
    prefix = _GRPC_EXPORTER + '.'
    for name in [n for n in sys.modules if n.startswith(prefix)]:
        monkeypatch.delitem(sys.modules, name)
    # A None entry makes the import fail without looking on disk.
    monkeypatch.setitem(sys.modules, _GRPC_EXPORTER, None)
