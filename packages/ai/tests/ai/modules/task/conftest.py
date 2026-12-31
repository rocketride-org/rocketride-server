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
Standalone-run shims for task-module unit tests.

The ``ai`` package's import chain reaches modules that only exist in the
assembled dist/server environment (``depends``, ``rocketlib``). Under the
builder-managed test run those are real; when running
``python -m pytest packages/ai/tests/...`` directly against the source tree
they are absent, so this conftest installs inert stand-ins BEFORE the test
modules import ``ai``. Real modules always win: stubs are only registered
when the import is unavailable.
"""

import sys
import types
from pathlib import Path

import pytest


def _stub_module(name: str, **attrs) -> None:
    """Register an inert module stub for ``name`` if it cannot be imported."""
    if name in sys.modules:
        return
    try:
        __import__(name)
        return
    except ImportError:
        pass
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    sys.modules[name] = module


# dist/server dependency-bootstrap: a no-op satisfies the source tree.
_stub_module('depends', depends=lambda *_args, **_kwargs: None)

# dist/server shared logging/args helpers used by task_engine and friends.
_stub_module(
    'rocketlib',
    debug=lambda *_args, **_kwargs: None,
    args=types.SimpleNamespace(),
)


@pytest.fixture(autouse=True)
def launch_folders_in_the_tests_own_directory(monkeypatch, tmp_path):
    """
    Keep every launch folder a test makes or removes out of the engine's own ``envs/`` folder.

    The subprocess runtime makes ``<engine dir>/envs/<engine id>/`` for a launch and removes it at the
    launch's end; a test that starts one through the real runtime would do both beside the engine the
    tests run under, where a server started from the same folder keeps its runs' folders.
    """
    from ai.modules.task.launcher import subprocess as spawn

    monkeypatch.setattr(spawn, 'envs_root', lambda: str(tmp_path / 'envs'))


@pytest.fixture(autouse=True)
def no_default_source_remembered_across_tests():
    """
    Start and end every test with no publication's default source remembered.

    The server remembers each published version's default source for the life of the process, because a
    version's artifact never changes; tests publish different artifacts under the same org, pipe and version.
    """
    from ai.modules.task import task_server

    # Cleared on both sides, so a test outside this folder never meets an entry a test here left
    task_server._default_sources.clear()
    yield
    task_server._default_sources.clear()


@pytest.fixture(autouse=True)
def no_stored_node_versions_from_other_suites(request, monkeypatch):
    """
    Resolve no stored node version for a start, whatever the run's one store holds.

    An engine's key carries the digest of every node version its run resolves, and the store is one per
    test run: suites that seed platform nodes into it would change the key a test here computes, by the
    order the files ran in. A test of node versions supplies its own ``resolve_kinds``; the node store's
    own tests read the real one.

    For the tests of this folder alone: pytest offers a conftest's fixtures to every test collected when
    its rootdir is not above the conftest, and the tests of node versions elsewhere read the real one too.
    """
    if request.module.__name__.rsplit('.', 1)[-1] == 'test_node_store':
        return
    if Path(__file__).parent not in request.path.parents:
        return
    from ai.modules.task import node_store

    async def resolve_kinds(account_info, pipeline, *, strict=True, engine_rows=True):
        return {}, {}

    monkeypatch.setattr(node_store, 'resolve_kinds', resolve_kinds)
