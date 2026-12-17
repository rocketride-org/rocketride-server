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
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
# FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER
# DEALINGS IN THE SOFTWARE.
# =============================================================================

"""
What a workspace's vendored catalog carries (plan package 6a), and how it is kept.

Everything that writes a ``.pipe`` without a server — a generator, a builder,
an agent in a workspace — reads `.rocketride/`: the catalog index to choose a
component, and `.rocketride/schema/<provider>.json` to know what it takes.
The index is built from the list, and the schema file is the definition
``get_service(name)`` answers, VERBATIM, so a workspace can answer "what does
this component take" at all.

The workspace is a cache of what the server serves: a node's definition is
fetched one node at a time and only where the node is missing or its digest
(``sha256`` on the list entry) differs from what ``.rocketride/services-sync.json``
records. The TypeScript twin's tests
(``packages/client-typescript/tests/service-catalog-sync.test.ts``) hold the
same cases.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest

from rocketride_common.provision import sync_service_catalog

# ==== Fixtures =================================================================

#: Two components as ``get_service(name)`` serves each: the display fields,
#: and the configuration schema the list's summary form leaves out.
DEFINITIONS = {
    'agent_source': {
        'title': 'Agent',
        'classType': ['source'],
        'description': 'The entry point of an agent. It takes a prompt from whoever starts it. More text.',
        'lanes': {'_source': ['questions', 'text']},
        'sourceKind': 'dispatched',
        'capabilities': 5,
        'invoke': {'onComplete': {'min': 0, 'max': 1}},
        'properties': [{'name': 'type', 'path': 'type', 'type': 'constant', 'default': 'agent_source'}],
        'params': [],
    },
    'depth_estimate': {
        'title': 'Depth Estimation',
        'classType': ['filter'],
        'description': 'Estimates depth.',
        'lanes': {'image': ['image']},
        'properties': [{'name': 'max_edge', 'path': 'max_edge', 'type': 'integer', 'default': 640}],
        'params': [{'field': 'max_edge', 'type': 'integer', 'default': 640, 'minimum': 1}],
    },
}


def _summary(name: str) -> dict:
    """The list's entry for one of DEFINITIONS: its display fields and digest, without its settings."""
    summary = {key: value for key, value in DEFINITIONS[name].items() if key not in ('properties', 'params')}
    summary['sha256'] = f'digest-{name}'
    return summary


async def _synced(tmp_path: Path, names=None) -> tuple[list, dict]:
    """Sync the list of ``names`` into a workspace, each definition served one at a time; read back the files."""
    listing = {name: _summary(name) for name in (names if names is not None else DEFINITIONS)}

    async def get_service(name):
        return DEFINITIONS[name]

    await sync_service_catalog(str(tmp_path), listing, get_service, engine_version=1)
    catalog = json.loads((tmp_path / '.rocketride' / 'services-catalog.json').read_text(encoding='utf-8'))
    schemas = {
        path.stem: json.loads(path.read_text(encoding='utf-8'))
        for path in (tmp_path / '.rocketride' / 'schema').glob('*.json')
    }
    return catalog, schemas


class FakeServer:
    """Serves full definitions one node at a time, and records what it was asked."""

    def __init__(self, definitions):
        """Serve ``definitions`` (name -> full definition, or an Exception to raise)."""
        self.definitions = definitions
        self.asked = []
        self.in_flight = 0
        self.most_in_flight = 0

    async def get_service(self, name):
        """One node's full definition, after a short wait so concurrent fetches overlap."""
        self.asked.append(name)
        self.in_flight += 1
        self.most_in_flight = max(self.most_in_flight, self.in_flight)
        try:
            await asyncio.sleep(0.01)
            answer = self.definitions.get(name)
            if isinstance(answer, Exception):
                raise answer
            return answer
        finally:
            self.in_flight -= 1


def _listing(**digests):
    """A service list: name -> summary carrying the given digest (None for a node the list gives no digest)."""
    services = {}
    for name, digest in digests.items():
        entry = {'title': name, 'classType': ['filter'], 'description': f'The {name} node. More.', 'lanes': {}}
        if digest is not None:
            entry['sha256'] = digest
        services[name] = entry
    return services


def _definition(name, marker='v1'):
    """A full definition, settings included."""
    return {'title': name, 'properties': [{'name': 'setting', 'path': 'setting', 'marker': marker}]}


def _schema(root, name):
    with open(os.path.join(root, '.rocketride', 'schema', f'{name}.json'), 'r', encoding='utf-8') as f:
        return json.load(f)


def _sidecar(root):
    with open(os.path.join(root, '.rocketride', 'services-sync.json'), 'r', encoding='utf-8') as f:
        return json.load(f)


def _overwrite_schema(root, name, text):
    with open(os.path.join(root, '.rocketride', 'schema', f'{name}.json'), 'w', encoding='utf-8') as f:
        f.write(text)


def _read_schema_text(root, name):
    with open(os.path.join(root, '.rocketride', 'schema', f'{name}.json'), 'r', encoding='utf-8') as f:
        return f.read()


# ==== The index ================================================================


@pytest.mark.asyncio
async def test_the_index_names_each_component_with_what_a_chooser_reads(tmp_path):
    """The index is how a component is CHOSEN: its name, what it is, what it takes and produces."""
    catalog, _ = await _synced(tmp_path)

    agent = next(entry for entry in catalog if entry['name'] == 'agent_source')
    assert agent['classType'] == ['source']
    assert agent['lanes'] == {'_source': ['questions', 'text']}
    # The first sentence only: the index is read whole, by a person or a model
    assert agent['description'] == 'The entry point of an agent.'
    assert agent['invoke'] == {'onComplete': {'min': 0, 'max': 1}}


@pytest.mark.asyncio
async def test_the_index_says_how_work_reaches_a_source_and_what_flags_it_declares(tmp_path):
    """Neither can be derived from the fields beside them, and a builder choosing a source needs both."""
    catalog, _ = await _synced(tmp_path)
    by_name = {entry['name']: entry for entry in catalog}

    assert by_name['agent_source']['sourceKind'] == 'dispatched'
    assert by_name['agent_source']['capabilities'] == 5
    # A component that declares neither carries neither: an absent field is
    # not the same claim as a zero or a default kind
    assert 'sourceKind' not in by_name['depth_estimate']
    assert 'capabilities' not in by_name['depth_estimate']


@pytest.mark.asyncio
async def test_the_index_carries_the_digest_of_each_node_that_has_one(tmp_path):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a'), 'bare': _definition('bare')})

    await sync_service_catalog(root, _listing(a='ha', bare=None), server.get_service, engine_version=7)

    with open(os.path.join(root, '.rocketride', 'services-catalog.json'), 'r', encoding='utf-8') as f:
        catalog = {entry['name']: entry for entry in json.load(f)}
    assert catalog['a'].get('sha256') == 'ha'
    assert 'sha256' not in catalog['bare']


# ==== The schema files =========================================================


@pytest.mark.asyncio
async def test_the_schema_file_is_the_definition_verbatim_so_the_settings_ride_along(tmp_path):
    """The sync fetches the FULL definitions: without them a workspace knows no component's settings."""
    _, schemas = await _synced(tmp_path)

    depth = schemas['depth_estimate']
    # Every leaf with its path, and the per-call parameters with their bounds:
    # what a builder sets, and what it refuses. The list carries neither
    assert depth['properties'] == DEFINITIONS['depth_estimate']['properties']
    assert depth['params'] == DEFINITIONS['depth_estimate']['params']
    assert depth == DEFINITIONS['depth_estimate'], 'the file is the definition as served, not a projection of it'


@pytest.mark.asyncio
async def test_a_component_the_server_no_longer_has_leaves_the_workspace(tmp_path):
    """A stale schema file would offer a component no server can run, and its record would outlive it."""
    await _synced(tmp_path)
    assert (tmp_path / '.rocketride' / 'schema' / 'depth_estimate.json').exists()
    lines = []

    listing = {'agent_source': _summary('agent_source')}

    async def get_service(name):
        return DEFINITIONS[name]

    await sync_service_catalog(str(tmp_path), listing, get_service, lines.append, engine_version=1)

    assert sorted(path.stem for path in (tmp_path / '.rocketride' / 'schema').glob('*.json')) == ['agent_source']
    assert _sidecar(str(tmp_path))['nodes'] == {'agent_source': {'sha256': 'digest-agent_source'}}
    assert lines[-1] == 'Service catalog synced (1 components): 0 fetched, 1 kept, 1 removed, 0 failed.'


# ==== The cache ================================================================


@pytest.mark.asyncio
async def test_the_first_sync_fetches_every_node_and_records_each_digest(tmp_path):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a'), 'b': _definition('b')})
    lines = []

    await sync_service_catalog(root, _listing(a='ha', b='hb'), server.get_service, lines.append, engine_version=7)

    assert sorted(server.asked) == ['a', 'b']
    assert _schema(root, 'a') == _definition('a')
    assert _sidecar(root) == {'version': 7, 'nodes': {'a': {'sha256': 'ha'}, 'b': {'sha256': 'hb'}}}
    assert lines[-1] == 'Service catalog synced (2 components): 2 fetched, 0 kept, 0 removed, 0 failed.'


@pytest.mark.asyncio
async def test_a_second_sync_with_unchanged_digests_fetches_nothing_and_rewrites_no_schema_file(tmp_path):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a'), 'b': _definition('b')})
    await sync_service_catalog(root, _listing(a='ha', b='hb'), server.get_service, engine_version=7)
    # A file the sync rewrote would lose this content
    _overwrite_schema(root, 'a', 'untouched')
    server.asked.clear()
    lines = []

    await sync_service_catalog(root, _listing(a='ha', b='hb'), server.get_service, lines.append, engine_version=7)

    assert server.asked == []
    assert _read_schema_text(root, 'a') == 'untouched'
    assert lines[-1] == 'Service catalog synced (2 components): 0 fetched, 2 kept, 0 removed, 0 failed.'


@pytest.mark.asyncio
async def test_one_changed_digest_fetches_exactly_that_node(tmp_path):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a'), 'b': _definition('b')})
    await sync_service_catalog(root, _listing(a='ha', b='hb'), server.get_service, engine_version=7)
    server.asked.clear()
    server.definitions['b'] = _definition('b', 'v2')

    await sync_service_catalog(root, _listing(a='ha', b='hb2'), server.get_service, engine_version=7)

    assert server.asked == ['b']
    assert _schema(root, 'b') == _definition('b', 'v2')
    assert _sidecar(root)['nodes']['b'] == {'sha256': 'hb2'}


@pytest.mark.asyncio
async def test_a_failed_fetch_keeps_the_old_file_is_named_and_is_retried_next_time(tmp_path):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a'), 'b': _definition('b')})
    await sync_service_catalog(root, _listing(a='ha', b='hb'), server.get_service, engine_version=7)
    server.definitions['b'] = RuntimeError('connection lost')
    server.definitions['c'] = None
    server.asked.clear()
    lines = []

    await sync_service_catalog(
        root, _listing(a='ha', b='hb2', c='hc'), server.get_service, lines.append, engine_version=7
    )

    assert sorted(server.asked) == ['b', 'c']
    assert _schema(root, 'b') == _definition('b')
    assert not os.path.exists(os.path.join(root, '.rocketride', 'schema', 'c.json'))
    assert _sidecar(root)['nodes'] == {'a': {'sha256': 'ha'}, 'b': {'sha256': 'hb'}}
    assert 'Could not fetch the definition of b (connection lost); kept its previous schema file.' in lines
    assert 'Could not fetch the definition of c (the server returned no definition); it has no schema file.' in lines
    assert lines[-1] == 'Service catalog synced (3 components): 0 fetched, 1 kept, 0 removed, 2 failed.'

    server.definitions['b'] = _definition('b', 'v2')
    server.definitions['c'] = _definition('c')
    server.asked.clear()

    await sync_service_catalog(root, _listing(a='ha', b='hb2', c='hc'), server.get_service, engine_version=7)

    assert sorted(server.asked) == ['b', 'c']
    assert _schema(root, 'b') == _definition('b', 'v2')
    assert _sidecar(root)['nodes'] == {'a': {'sha256': 'ha'}, 'b': {'sha256': 'hb2'}, 'c': {'sha256': 'hc'}}


@pytest.mark.asyncio
async def test_a_node_the_list_gives_no_digest_is_fetched_every_time(tmp_path):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a'), 'bare': _definition('bare')})
    await sync_service_catalog(root, _listing(a='ha', bare=None), server.get_service, engine_version=7)
    server.asked.clear()

    await sync_service_catalog(root, _listing(a='ha', bare=None), server.get_service, engine_version=7)

    assert server.asked == ['bare']
    assert 'bare' not in _sidecar(root)['nodes']


@pytest.mark.asyncio
async def test_a_changed_list_version_refetches_every_node(tmp_path):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a'), 'b': _definition('b')})
    await sync_service_catalog(root, _listing(a='ha', b='hb'), server.get_service, engine_version=7)
    server.asked.clear()

    await sync_service_catalog(root, _listing(a='ha', b='hb'), server.get_service, engine_version=8)

    assert sorted(server.asked) == ['a', 'b']
    assert _sidecar(root)['version'] == 8


@pytest.mark.asyncio
async def test_a_failed_fetch_after_a_version_change_is_retried_next_time(tmp_path):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a'), 'b': _definition('b')})
    await sync_service_catalog(root, _listing(a='ha', b='hb'), server.get_service, engine_version=7)
    server.definitions['b'] = RuntimeError('connection lost')

    await sync_service_catalog(root, _listing(a='ha', b='hb'), server.get_service, engine_version=8)

    # The digest did not change, so only the recorded version can bring b back
    assert _sidecar(root)['version'] == 7
    server.definitions['b'] = _definition('b', 'v2')
    server.asked.clear()

    await sync_service_catalog(root, _listing(a='ha', b='hb'), server.get_service, engine_version=8)

    assert 'b' in server.asked
    assert _schema(root, 'b') == _definition('b', 'v2')
    assert _sidecar(root)['version'] == 8


@pytest.mark.asyncio
async def test_no_more_than_four_fetches_are_in_flight(tmp_path):
    root = str(tmp_path)
    names = {f'n{i}': f'h{i}' for i in range(10)}
    server = FakeServer({name: _definition(name) for name in names})

    await sync_service_catalog(root, _listing(**names), server.get_service, engine_version=7)

    assert len(server.asked) == 10
    assert server.most_in_flight == 4


# ==== The schema folder holds exactly what the server serves ===================

FULL_NAMES = {'rocketride.webhook': 'hw', 'rocketride.chat': 'hc'}


def _full_server():
    return FakeServer({name: _definition(name) for name in FULL_NAMES})


def _seed(root, rel, content='old'):
    """Write a workspace-relative file, creating its folders."""
    target = os.path.join(root, *rel.split('/'))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, 'w', encoding='utf-8') as f:
        f.write(content)


def _read(root, rel):
    with open(os.path.join(root, *rel.split('/')), 'r', encoding='utf-8') as f:
        return f.read()


async def _sync_error(root, server, lines=None):
    """The sync's error, or None when it finished: the old code raised on a folder, which these cases assert against."""
    try:
        await sync_service_catalog(
            root,
            _listing(**FULL_NAMES),
            server.get_service,
            (lines if lines is not None else []).append,
            engine_version=7,
        )
    except Exception as err:  # noqa: BLE001 - the error is what the case asserts on
        return err
    return None


def _schema_listing(root):
    return sorted(os.listdir(os.path.join(root, '.rocketride', 'schema')))


def _make_dir_link(target, link):
    """A link to a folder: a directory symlink, else (Windows, no symlink privilege) a junction; False if neither."""
    try:
        os.symlink(target, link, target_is_directory=True)
        return True
    except OSError:
        pass
    if os.name == 'nt':
        try:
            import _winapi

            _winapi.CreateJunction(target, link)
            return True
        except (ImportError, AttributeError, OSError):
            pass
    return False


@pytest.mark.asyncio
async def test_older_files_and_folders_nested_ones_included_are_removed_after_a_rename_to_full_names(tmp_path):
    root = str(tmp_path)
    _seed(root, '.rocketride/schema/webhook.json', json.dumps(_definition('webhook')))
    _seed(
        root, '.rocketride/services-sync.json', json.dumps({'version': 7, 'nodes': {'webhook': {'sha256': 'hw-old'}}})
    )
    _seed(root, '.rocketride/schema/webhook/services.json')
    _seed(root, '.rocketride/schema/deep/one/two/x.json')
    _seed(root, '.rocketride/schema/notes.txt')
    lines = []

    error = await _sync_error(root, _full_server(), lines)

    assert error is None
    assert _schema_listing(root) == ['rocketride.chat.json', 'rocketride.webhook.json']
    assert sorted(_sidecar(root)['nodes']) == ['rocketride.chat', 'rocketride.webhook']
    with open(os.path.join(root, '.rocketride', 'services-catalog.json'), 'r', encoding='utf-8') as f:
        assert sorted(entry['name'] for entry in json.load(f)) == ['rocketride.chat', 'rocketride.webhook']
    # Each top-level entry removed counts once, a folder with everything in it included:
    # webhook.json, webhook/, deep/ and notes.txt
    assert lines[-1] == 'Service catalog synced (2 components): 2 fetched, 0 kept, 4 removed, 0 failed.'


@pytest.mark.asyncio
async def test_nothing_outside_the_schema_folder_is_touched(tmp_path):
    root = str(tmp_path)
    _seed(root, '.rocketride/schema/webhook/services.json')
    _seed(root, '.rocketride/docs/x.md', 'docs')
    _seed(root, '.rocketride/client/rocketride.tgz', 'tgz')
    _seed(root, '.rocketride/keep.txt', 'keep')
    _seed(root, 'beside.txt', 'beside')

    error = await _sync_error(root, _full_server())

    assert error is None
    assert _read(root, '.rocketride/docs/x.md') == 'docs'
    assert _read(root, '.rocketride/client/rocketride.tgz') == 'tgz'
    assert _read(root, '.rocketride/keep.txt') == 'keep'
    assert _read(root, 'beside.txt') == 'beside'


@pytest.mark.asyncio
async def test_an_expected_name_present_as_a_folder_is_replaced_by_the_file(tmp_path):
    root = str(tmp_path)
    _seed(root, '.rocketride/schema/rocketride.chat.json/inside.json')
    # A record matching the list: a folder must not pass for a current schema file
    _seed(
        root,
        '.rocketride/services-sync.json',
        json.dumps({'version': 7, 'nodes': {'rocketride.chat': {'sha256': 'hc'}}}),
    )

    error = await _sync_error(root, _full_server())

    assert error is None
    assert os.path.isfile(os.path.join(root, '.rocketride', 'schema', 'rocketride.chat.json'))
    assert _schema(root, 'rocketride.chat') == _definition('rocketride.chat')


@pytest.mark.asyncio
async def test_a_symlink_to_a_file_outside_is_unlinked_and_its_target_stays(tmp_path):
    root = str(tmp_path)
    _seed(root, 'outside.json', 'target')
    os.makedirs(os.path.join(root, '.rocketride', 'schema'))
    try:
        os.symlink(os.path.join(root, 'outside.json'), os.path.join(root, '.rocketride', 'schema', 'link.json'))
    except OSError as err:
        pytest.skip(f'this platform refuses a file symlink here (a privilege on Windows): {err}')

    error = await _sync_error(root, _full_server())

    assert error is None
    assert _schema_listing(root) == ['rocketride.chat.json', 'rocketride.webhook.json']
    assert _read(root, 'outside.json') == 'target'


@pytest.mark.asyncio
async def test_a_link_to_a_folder_outside_is_unlinked_without_deleting_what_it_points_at(tmp_path):
    root = str(tmp_path)
    _seed(root, 'outside/kept.txt', 'kept')
    os.makedirs(os.path.join(root, '.rocketride', 'schema'))
    if not _make_dir_link(os.path.join(root, 'outside'), os.path.join(root, '.rocketride', 'schema', 'linked')):
        pytest.skip('this platform refuses both a directory symlink and a junction here')

    error = await _sync_error(root, _full_server())

    assert error is None
    assert _schema_listing(root) == ['rocketride.chat.json', 'rocketride.webhook.json']
    assert _read(root, 'outside/kept.txt') == 'kept'


@pytest.mark.asyncio
async def test_an_entry_that_cannot_be_removed_is_named_and_the_sync_goes_on(tmp_path, monkeypatch):
    root = str(tmp_path)
    _seed(root, '.rocketride/schema/notes.txt')
    lines = []
    real_unlink = os.unlink

    def refuse(target, *args, **kwargs):
        # The platform's refusal (a locked file, a permission) stood in for: removing notes.txt fails
        if str(target).endswith('notes.txt'):
            raise PermissionError('EPERM: operation not permitted')
        return real_unlink(target, *args, **kwargs)

    monkeypatch.setattr(os, 'unlink', refuse)
    monkeypatch.setattr(os, 'remove', refuse)

    error = await _sync_error(root, _full_server(), lines)

    assert error is None
    assert 'Could not remove notes.txt from .rocketride/schema (EPERM: operation not permitted).' in lines
    assert lines[-1] == 'Service catalog synced (2 components): 2 fetched, 0 kept, 0 removed, 0 failed.'
