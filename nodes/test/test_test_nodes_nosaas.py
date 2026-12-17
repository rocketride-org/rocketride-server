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
The test nodes are refused on a hosted server: every service they declare carries ``nosaas``.

``internal`` only keeps a node out of the catalog; a hand-written pipeline that
names it still loads and runs it. The test nodes do what no shipped node may do
for a stranger: ``test_crash`` ends its task process on request, and the doors
probe ``test_doors`` runs any operation a script names on any door and scope
word (``db.execute`` included) with none of the guards ``rocketride_sql`` puts
in front of its door; its sources ``test_doors_scan`` and ``test_doors_listen``
feed it a script of the pipeline's choosing. What stops them on RocketRide
Cloud is the hosted gate (``ai.modules.task.task_engine.hosted_refusal``),
which refuses a pipeline naming any service whose capabilities hold
``nosaas``. That gate only runs on a hosted engine, so the doors suite (a
standalone server and the in-process replica harness) is not stopped by it.
"""

from pathlib import Path
from typing import List

import pytest

from test.test_contracts import NODES_SRC, parse_service_json

#: The capability the hosted gate refuses (task_engine.CONST_SAAS_BLOCKED_CAPABILITY)
NOSAAS = 'nosaas'

#: The service files that must carry it, named so a file that stops parsing (and so drops out of discovery)
#: still fails here
REQUIRED = (
    'test_crash/services.json',
    'test_delivery/services.json',
    'test_doors/services.json',
    'test_doors_source/services.listen.json',
    'test_doors_source/services.scan.json',
)


def _test_node_service_files() -> List[Path]:
    """Every service file of every ``test_*`` node, so a test node added later is held to the same rule."""
    return sorted(
        service_file
        for node_dir in Path(NODES_SRC).iterdir()
        if node_dir.is_dir() and node_dir.name.startswith('test_')
        for service_file in node_dir.glob('service*.json')
    )


def _capabilities(path: Path) -> List[str]:
    """The capabilities a service file declares, lower-cased; the file must parse."""
    data = parse_service_json(path)
    assert data is not None, f'{path.relative_to(NODES_SRC)} does not parse, so its capabilities cannot be read'
    caps = data.get('capabilities') or []
    if isinstance(caps, str):
        caps = [caps]
    return [str(cap).lower() for cap in caps]


@pytest.mark.parametrize('relative', REQUIRED)
def test_named_test_node_service_declares_nosaas(relative: str) -> None:
    """test_crash, the doors probe and both of its sources are refused on a hosted server."""
    path = Path(NODES_SRC) / relative
    assert path.is_file(), f'{relative} is missing'
    assert NOSAAS in _capabilities(path), (
        f'{relative} does not declare "{NOSAAS}": "internal" only hides it from the catalog, so a pipeline '
        'that names it would run it on a hosted server'
    )


def test_every_test_node_service_declares_nosaas() -> None:
    """No service of a ``test_*`` node reaches a hosted server, one added after this test included."""
    files = _test_node_service_files()
    assert {str(f.relative_to(NODES_SRC)).replace('\\', '/') for f in files} >= set(REQUIRED)
    missing = [str(f.relative_to(NODES_SRC)) for f in files if NOSAAS not in _capabilities(f)]
    assert not missing, f'these test node services do not declare "{NOSAAS}": {missing}'


#: Every service that carries the test-node pair (task_engine.CONST_TEST_NODE_CAPABILITIES), by name: an engine
#: outside a development layout refuses each of them, so a node that gains the pair must be added here on purpose
TEST_NODE_PAIR = {'internal', 'experimental'}
MARKED_AS_TEST_NODES = {
    'test_crash/services.json',
    'test_delivery/services.json',
    'test_doors/services.json',
    'test_doors_source/services.listen.json',
    'test_doors_source/services.scan.json',
}


def test_exactly_the_named_services_carry_the_test_node_pair() -> None:
    """A shipped node that gains both marks would run only in a development layout: it fails here, never silently."""
    marked = set()
    for service_file in Path(NODES_SRC).glob('*/service*.json'):
        if TEST_NODE_PAIR <= set(_capabilities(service_file)):
            marked.add(str(service_file.relative_to(NODES_SRC)).replace('\\', '/'))
    assert marked == MARKED_AS_TEST_NODES


# ---------------------------------------------------------------------------
# test_credentials: a test-tree node, never a shipped one
# ---------------------------------------------------------------------------

#: The credential masking test's node: it writes its connection's secret out on purpose, so it lives in the test
#: tree and the live test copies it into its own server's node root for the run (test_credential_masking_live)
TEST_TREE_NODE = Path(__file__).resolve().parent / 'test_nodes' / 'test_credentials'


def test_the_secret_writing_test_node_lives_in_the_test_tree_and_declares_nosaas() -> None:
    service = TEST_TREE_NODE / 'services.json'
    assert service.is_file(), f'{service} is missing'
    data = parse_service_json(service)
    assert data is not None and NOSAAS in [str(cap).lower() for cap in data.get('capabilities') or []]


def test_the_secret_writing_test_node_is_never_tracked_among_the_shipped_nodes() -> None:
    """A copy the live test left behind (a crashed run) is git-ignored; it must never be committed under nodes/src."""
    import subprocess

    root = Path(__file__).resolve().parents[2]
    try:
        tracked = subprocess.run(
            ['git', 'ls-files', '--', 'nodes/src/nodes/test_credentials'],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=60,
            check=True,
        ).stdout
    except (OSError, subprocess.SubprocessError) as e:
        pytest.skip(f'git is not available here: {e}')
    assert tracked == '', f'test_credentials is tracked under nodes/src: {tracked}'
