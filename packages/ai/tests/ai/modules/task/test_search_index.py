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
The search index follows what is served (MCP plan 4.2).

The registry, the stored READMEs and the index pipeline are stand-ins. The
pipeline keeps the contract of SaaS ``apps/mcp-search/README.md``: ``send``
adds or replaces a row by ``objectId`` under the audience in ``name``, and the
vector node's ``delete`` and ``list_documents`` tools remove and page rows.
"""

import asyncio
from typing import Any, Dict, List, Optional

import pytest

import rocketride
from ai.modules.task import deploy_events, search_index, served_requirements

ORG = 'org-1'
PIPE = 'acme.ledger'
INDEX = 'rocketride.index'
TEAM = {'type': 'team', 'id': 'team-1'}
OTHER_TEAM = {'type': 'team', 'id': 'team-2'}
ORG_WIDE = {'type': 'org', 'id': ORG}
PUBLIC = {'type': 'public', 'id': ''}


def _row(version: int, audience: Dict[str, str], state: str = 'enabled', review: str = 'private') -> Dict[str, Any]:
    return {'version': version, 'state': state, 'artifactState': review, 'audience': audience}


class _Registry:
    """The account's registry: kinds, publish rows, and each version's README bytes."""

    def __init__(self) -> None:
        self.kinds = {PIPE: 'pipe', 'acme.node': 'node', 'acme.app': 'app'}
        self.publishes: Dict[str, List[Dict[str, Any]]] = {}
        self.readmes: Dict[str, Dict[int, Optional[bytes]]] = {}

    async def deployments_kinds(self, org_id, names):
        return {name: self.kinds[name] for name in names if name in self.kinds}

    async def publish_of_app(self, org_id, kind, address):
        return list(self.publishes.get(address, []))

    async def deployments_versions(self, org_id, address):
        return [{'version': v, 'readme': data} for v, data in self.readmes.get(address, {}).items()]

    async def deployments_iter_enabled(self):
        for address, rows in self.publishes.items():
            for row in rows:
                if row['state'] == 'enabled':
                    yield {'orgId': ORG, 'projectId': address, 'version': row['version'], 'state': 'enabled'}

    async def get_org_of_developer_id(self, developer_id):
        return ORG if developer_id == 'acme' else None


class _Pipeline:
    """The index pipeline: rows by id, how many connections to it fail first, and how many rows its store refuses."""

    def __init__(self) -> None:
        self.rows: Dict[str, tuple] = {}
        self.down = 0
        self.refused = 0
        self.connections = 0
        self.looked_up = 0

    def client(self, **_: Any) -> '_Client':
        return _Client(self)


class _Client:
    def __init__(self, pipeline: _Pipeline) -> None:
        self.pipeline = pipeline

    async def connect(self) -> None:
        self.pipeline.connections += 1
        if self.pipeline.down:
            self.pipeline.down -= 1
            raise ConnectionError('the index pipeline is not serving')

    async def disconnect(self) -> None:
        pass

    async def send(self, address, text, objinfo=None):
        assert address == INDEX
        if self.pipeline.refused:
            # As the engine answers a row a node failed: no raise, an error in the body
            self.pipeline.refused -= 1
            return {'objectId': objinfo['objectId'], 'error': {'message': 'could not write to the vector database'}}
        if text.strip():
            self.pipeline.rows[objinfo['objectId']] = (objinfo['name'], text.strip())
        return {}

    async def interfaces(self, address):
        # As the engine answers for the index pipeline: its one store node, beside its source and embedder
        assert address == INDEX
        self.pipeline.looked_up += 1
        return {
            'interfaces': {
                INDEX: {
                    'store': [{'nodeId': 'vectors', 'name': 'vectors'}],
                    'tool': [{'nodeId': 'vectors', 'name': 'vectors'}],
                    'embedding': [{'nodeId': 'embed', 'name': 'embed'}],
                },
                f'{INDEX}.webhook_1': {'source': [{'nodeId': 'webhook_1', 'name': 'webhook_1'}]},
            }
        }

    async def tool(self, *, tool, address, node_id, input):
        assert (address, node_id) == (INDEX, 'vectors')
        if tool == 'delete':
            for object_id in input['object_ids']:
                self.pipeline.rows.pop(object_id, None)
            return {'success': True, 'deleted_count': len(input['object_ids']), 'object_ids': input['object_ids']}
        assert tool == 'list_documents'
        docs = [
            {'object_id': object_id, 'parent': parent, 'chunk_count': 1}
            for object_id, (parent, _) in sorted(self.pipeline.rows.items())
            if input.get('parent') in (None, parent)
        ]
        page = docs[input['offset'] : input['offset'] + input['limit']]
        return {
            'success': True,
            'documents': page,
            'total': len(docs),
            'has_more': input['offset'] + len(page) < len(docs),
        }


class _Web:
    def get_port(self) -> int:
        return 5565


@pytest.fixture
def world(monkeypatch):
    """An engine with an index: the registry, its READMEs, the pipeline, and the log lines."""
    import ai.account
    import ai.account.pipe_bundle

    registry, pipeline = _Registry(), _Pipeline()
    logged: Dict[str, List[str]] = {'warning': [], 'error': []}
    monkeypatch.setattr(ai.account, 'account', registry)

    async def stored_readme(org_id, entry):
        return ('README.md', entry['readme']) if entry['readme'] is not None else ('', None)

    monkeypatch.setattr(ai.account.pipe_bundle, 'stored_readme', stored_readme)
    monkeypatch.setattr(rocketride, 'RocketRideClient', pipeline.client)
    monkeypatch.setenv('RR_MCP_INDEX_PIPE', INDEX)
    monkeypatch.setenv('RR_MCP_SEARCH_KEY', 'rr_rocketride')
    monkeypatch.setattr(search_index, '_web', _Web())
    monkeypatch.setattr(search_index, '_locks', {})
    monkeypatch.setattr(search_index, '_queued', {})
    monkeypatch.setattr(search_index, 'BACKOFF', 0)
    monkeypatch.setattr(search_index, 'START_DELAY', 0)
    monkeypatch.setattr(search_index, 'warning', logged['warning'].append)
    monkeypatch.setattr(search_index, 'error', logged['error'].append)
    return registry, pipeline, logged


async def _started() -> None:
    search_index.start(_Web())
    await asyncio.sleep(0.05)
    await asyncio.gather(*search_index._tasks)


async def _changed(address: str, audience: str = '', action: str = 'deploy') -> None:
    search_index.schedule_pipe_update(ORG, address, audience, action)
    await asyncio.gather(*search_index._tasks)


@pytest.mark.asyncio
async def test_a_pipe_has_one_row_per_serving_audience_holding_the_readme_live_there(world):
    registry, pipeline, _ = world
    registry.readmes[PIPE] = {
        1: b'# Ledger sorter\r\n\r\nSorts ledgers.\n',
        2: b'# Ledger sorter\n\nSorts ledgers faster.',
    }
    registry.publishes[PIPE] = [
        _row(1, TEAM),
        _row(2, ORG_WIDE),
        _row(2, PUBLIC, review='submit'),
        _row(1, OTHER_TEAM, state='disabled'),
    ]
    stale = ['pipe:acme.ledger|=team/team-2', 'pipe:acme.ledger|=user/u-1', 'pipe:acme.ledger|@public']
    pipeline.rows.update({row_id: ('?', 'old text') for row_id in stale})

    # The change removed alice's own publication: its audience comes only from the event
    await _changed(PIPE, '=user/u-1', 'removed')
    assert pipeline.rows == {
        'pipe:acme.ledger|=team/team-1': ('=team/team-1', '# Ledger sorter\n\nSorts ledgers.'),
        'pipe:acme.ledger|=org/org-1': ('=org/org-1', '# Ledger sorter\n\nSorts ledgers faster.'),
    }

    # A version whose README is the scaffold's starter text leaves where it is live; the other stays
    from rocketride._pipe_bundle import pipe_readme_stub

    registry.readmes[PIPE][2] = pipe_readme_stub('Ledger sorter').encode()
    await _changed(PIPE, '=org/org-1')
    assert list(pipeline.rows) == ['pipe:acme.ledger|=team/team-1']


@pytest.mark.asyncio
async def test_only_a_pipes_serve_change_on_an_engine_with_an_index_reaches_it(world, monkeypatch):
    registry, pipeline, _ = world
    registry.readmes[PIPE] = {1: b'# Ledger sorter\n\nSorts ledgers.'}
    registry.publishes[PIPE] = [_row(1, TEAM)]

    await _changed(PIPE, action='run')
    await _changed('acme.node')
    await _changed('acme.app', action='build')
    assert pipeline.connections == 0

    monkeypatch.delenv('RR_MCP_INDEX_PIPE')
    await _changed(PIPE)
    assert pipeline.connections == 0 and pipeline.rows == {}


@pytest.mark.asyncio
async def test_a_failed_update_is_tried_again_and_one_that_keeps_failing_is_logged_never_failing_the_deploy(world):
    registry, pipeline, logged = world
    registry.readmes[PIPE] = {1: b'# Ledger sorter\n\nSorts ledgers.'}
    registry.publishes[PIPE] = [_row(1, TEAM)]

    pipeline.down, pipeline.refused = 2, search_index.ATTEMPTS - 3
    await _changed(PIPE, '=team/team-1')
    assert list(pipeline.rows) == ['pipe:acme.ledger|=team/team-1']
    assert len(logged['warning']) == search_index.ATTEMPTS - 1 and logged['error'] == []

    # A publish's two deploy events while the index is down: both broadcast as always, and one failure is logged
    class _Server:
        sent: List[Any] = []

        async def broadcast_server_event(self, *args, **kwargs):
            self.sent.append(args)

    pipeline.rows.clear()
    pipeline.down = 100
    await deploy_events.broadcast_deploy_changed(_Server(), ORG, '', PIPE, 'add')
    await deploy_events.broadcast_deploy_changed(_Server(), ORG, '=team/team-1', PIPE, 'deploy')
    await asyncio.gather(*search_index._tasks, *served_requirements._tasks)
    assert len(_Server.sent) == 2 and pipeline.rows == {}
    assert len(logged['error']) == 1 and f'pipe {PIPE} failed {search_index.ATTEMPTS} times' in logged['error'][0]


@pytest.mark.asyncio
async def test_the_function_rows_are_replaced_only_when_the_function_table_changed(world, monkeypatch, tmp_path):
    _, pipeline, _ = world
    from ai.common import function_table

    table = tmp_path / 'operations.yaml'
    monkeypatch.setattr(function_table, 'table_path', lambda: table)
    # A self-hosted-only function gets no row (none is self-hosted-only today)
    monkeypatch.setattr(function_table, 'LOCAL_ENGINE_ONLY', frozenset({'engine_disk'}))
    table.write_text(
        'fs_read:\n  description: Read a file.\n'
        'fs_list_dir:\n  description: List a folder.\n'
        "engine_disk:\n  description: Read the engine machine's disk.\n"
    )
    await _started()
    functions_rows = {k: v for k, v in pipeline.rows.items() if v[0] == '@functions'}
    assert functions_rows == {
        'function:fs_read': ('@functions', 'fs_read: Read a file.'),
        'function:fs_list_dir': ('@functions', 'fs_list_dir: List a folder.'),
    }
    (marker,) = [k for k, v in pipeline.rows.items() if v[0] == '@index']

    # A restart with the same table writes nothing
    pipeline.rows['function:fs_read'] = ('@functions', 'kept as it is')
    await _started()
    assert pipeline.rows['function:fs_read'] == ('@functions', 'kept as it is')

    # A changed table: its rows replace the old ones, and the digest row moves on
    table.write_text('fs_read:\n  description: Read a text file.\n')
    await _started()
    assert {k: v for k, v in pipeline.rows.items() if v[0] == '@functions'} == {
        'function:fs_read': ('@functions', 'fs_read: Read a text file.')
    }
    (moved,) = [k for k, v in pipeline.rows.items() if v[0] == '@index']
    assert moved != marker and moved.startswith(search_index.DIGEST_PREFIX)


@pytest.mark.asyncio
async def test_a_function_row_holds_its_phrasings_and_a_changed_phrasing_rewrites_the_rows(
    world, monkeypatch, tmp_path
):
    _, pipeline, _ = world
    from ai.common import function_table

    table = tmp_path / 'operations.yaml'
    monkeypatch.setattr(function_table, 'table_path', lambda: table)
    table.write_text(
        'fs_read:\n  description: Read a file.\n  phrasings: [view a file, " cat a file ", ""]\n'
        'fs_list_dir:\n  description: List a folder.\n'
    )
    await _started()
    # The name and description first, then each phrasing on its own line, trimmed, blanks dropped
    assert pipeline.rows['function:fs_read'] == ('@functions', 'fs_read: Read a file.\nview a file\ncat a file')
    assert pipeline.rows['function:fs_list_dir'] == ('@functions', 'fs_list_dir: List a folder.')
    (marker,) = [k for k, v in pipeline.rows.items() if v[0] == '@index']

    # A phrasing alone changed, the description the same: the digest moves and the row is rewritten
    table.write_text(
        'fs_read:\n  description: Read a file.\n  phrasings: [view a file, open a text file]\n'
        'fs_list_dir:\n  description: List a folder.\n'
    )
    await _started()
    assert pipeline.rows['function:fs_read'] == ('@functions', 'fs_read: Read a file.\nview a file\nopen a text file')
    (moved,) = [k for k, v in pipeline.rows.items() if v[0] == '@index']
    assert moved != marker


def test_every_function_in_the_table_has_phrasings_its_row_holds():
    """All functions are covered, not only those a question missed; each row holds its description and phrasings."""
    import yaml

    from ai.common.function_table import table_path

    table = yaml.safe_load(table_path().read_text(encoding='utf-8'))
    rows = search_index.function_rows()
    assert len(rows) == len(table)
    for name, entry in table.items():
        phrasings = entry.get('phrasings')
        assert isinstance(phrasings, list) and len(phrasings) >= 1, name
        assert all(isinstance(text, str) and text.strip() for text in phrasings), name
        lines = rows[f'function:{name}'].text.split('\n')
        assert lines == [f'{name}: {entry["description"]}', *phrasings], name


@pytest.mark.asyncio
async def test_reindex_rebuilds_every_pipe_and_drops_rows_nothing_serves(world, monkeypatch, tmp_path):
    registry, pipeline, _ = world
    from ai.common import function_table

    table = tmp_path / 'operations.yaml'
    table.write_text('fs_read:\n  description: Read a file.\n')
    monkeypatch.setattr(function_table, 'table_path', lambda: table)
    registry.readmes[PIPE] = {1: b'# Ledger sorter\n\nSorts ledgers.'}
    registry.publishes[PIPE] = [_row(1, TEAM)]
    # Rows whose updates never landed: a pipe removed since, and one whose publisher no longer exists
    pipeline.rows['pipe:acme.gone|=org/org-1'] = ('=org/org-1', 'removed while the index was down')
    pipeline.rows['pipe:nobody.thing|@public'] = ('@public', 'its org is gone')

    summary = await search_index.reindex()
    assert summary == {'functions': 1, 'pipes': 3, 'rows': 1, 'removed': 2, 'failed': []}
    assert sorted(k for k, v in pipeline.rows.items() if v[0] != '@index') == [
        'function:fs_read',
        'pipe:acme.ledger|=team/team-1',
    ]
