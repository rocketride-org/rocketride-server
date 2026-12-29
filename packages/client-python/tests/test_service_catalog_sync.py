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
The workspace node catalog as a cache of what the server serves (``rocketride_common.provision``).

Everything that writes a ``.pipe`` without a server reads ``.rocketride/``: the index
(``services-catalog.json``) to choose a component, and ``.rocketride/schema/<name>.json`` to know what it
takes. The schema file is the definition ``get_service(name)`` answers, fetched one node at a time and only
where the node has no file, no record, a different digest or list version, or no digest at all;
``.rocketride/services-sync.json`` records what each file holds. The sync never works through a link, writes
every file whole, and runs one at a time per workspace.

The TypeScript twin (``packages/client-typescript/tests/service-catalog-sync.test.ts``) holds the same cases.
Cases that need a file symlink are skipped where the platform refuses one (Windows without the privilege);
Linux and macOS CI run them.
"""

from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import os
import threading
import time

import pytest

from rocketride_common.provision import sync_service_catalog

# ==== Helpers ==================================================================


class FakeServer:
    """Serves full definitions one node at a time, and records what it was asked."""

    def __init__(self, definitions):
        """Serve ``definitions`` (name -> full definition, None, or an Exception to raise)."""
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


async def _sync(root, services, fetch, lines=None, version=7):
    """
    Run the sync as its callers do: the list, a fetcher, a progress sink and the list's version.

    A sync with no fetcher parameter (the form that wrote the list's summaries) is run in that form, so each
    case fails there on its own assertion and not on the call.
    """
    progress = lines.append if lines is not None else None
    if 'fetch_service' not in inspect.signature(sync_service_catalog).parameters:
        return sync_service_catalog(root, services, progress)
    return await sync_service_catalog(root, services, fetch, progress, engine_version=version)


async def _sync_error(root, services, fetch, lines=None, version=7):
    """The sync's error, or None when it finished."""
    try:
        await _sync(root, services, fetch, lines, version)
    except Exception as err:  # noqa: BLE001 - the error is what a case asserts on
        return err
    return None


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


def _path(root, *parts):
    return os.path.join(root, '.rocketride', *parts)


def _schema(root, name):
    with open(_path(root, 'schema', f'{name}.json'), 'r', encoding='utf-8') as f:
        return json.load(f)


def _sidecar(root):
    """The sync record, or an empty one when the sync wrote none."""
    if not os.path.exists(_path(root, 'services-sync.json')):
        return {'version': None, 'nodes': {}}
    with open(_path(root, 'services-sync.json'), 'r', encoding='utf-8') as f:
        return json.load(f)


def _records(root):
    """Each node's record as name -> ``{sha256, version}``, the hash of its file left out."""
    return {
        name: {key: value for key, value in record.items() if key != 'fileSha256'}
        for name, record in _sidecar(root)['nodes'].items()
    }


def _seed_records(root, records, version=7):
    """A sidecar of the current format whose records match the schema files on disk, each with its bytes' hash."""
    nodes = {}
    for name, record in records.items():
        with open(_path(root, 'schema', f'{name}.json'), 'rb') as f:
            nodes[name] = {**record, 'fileSha256': hashlib.sha256(f.read()).hexdigest()}
    _seed(root, '.rocketride/services-sync.json', json.dumps({'format': 2, 'version': version, 'nodes': nodes}))


def _catalog(root):
    with open(_path(root, 'services-catalog.json'), 'r', encoding='utf-8') as f:
        return {entry['name']: entry for entry in json.load(f)}


def _seed(root, rel, content='old'):
    """Write a workspace-relative file, creating its folders."""
    target = os.path.join(root, *rel.split('/'))
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, 'w', encoding='utf-8') as f:
        f.write(content)


def _read(root, rel):
    with open(os.path.join(root, *rel.split('/')), 'r', encoding='utf-8') as f:
        return f.read()


def _schema_listing(root):
    return sorted(os.listdir(_path(root, 'schema')))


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


def _extended(target):
    """The extended-length form of an absolute path on Windows, so a name ending in a dot or a space is kept."""
    return '\\\\?\\' + target if os.name == 'nt' else target


def _refuse(monkeypatch, file_name, *calls):
    """The platform's refusal stood in for: each named ``os`` call on a path ending in ``file_name`` fails."""
    for call in calls:
        real = getattr(os, call)

        def refuse(target, *args, _real=real, **kwargs):
            if str(target).endswith(file_name):
                raise PermissionError('EPERM: operation not permitted')
            return _real(target, *args, **kwargs)

        monkeypatch.setattr(os, call, refuse)


FULL_NAMES = {'rocketride.webhook': 'hw', 'rocketride.chat': 'hc'}


def _full_server():
    return FakeServer({name: _definition(name) for name in FULL_NAMES})


# ==== The index ================================================================


@pytest.mark.asyncio
async def test_the_index_holds_what_a_chooser_reads_and_the_digest_and_nothing_else(tmp_path):
    root = str(tmp_path)
    services = _listing(a='ha', bare=None)
    services['a'].update(
        {
            'description': '<b>Reads</b> a store. Then more.',
            'invoke': {'llm': {'min': 1, 'max': 1}},
            'capabilities': 5,
            'sourceKind': 'scan',
            'icon': '3',
        }
    )

    await _sync(root, services, FakeServer({'a': _definition('a'), 'bare': _definition('bare')}).get_service)

    catalog = _catalog(root)
    assert catalog['a'] == {
        'name': 'a',
        'classType': ['filter'],
        'description': 'Reads a store.',
        'lanes': {},
        'invoke': {'llm': {'min': 1, 'max': 1}},
        'sha256': 'ha',
    }
    assert catalog['bare'] == {'name': 'bare', 'classType': ['filter'], 'description': 'The bare node.', 'lanes': {}}


# ==== The cache ================================================================


@pytest.mark.asyncio
async def test_the_first_sync_fetches_every_node_writes_its_definition_and_records_each(tmp_path):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a'), 'b': _definition('b')})
    lines = []

    result = await _sync(root, _listing(a='ha', b='hb'), server.get_service, lines)

    assert sorted(server.asked) == ['a', 'b']
    # The definition as served, settings included: the list carries none
    assert _schema(root, 'a') == _definition('a')
    assert (_sidecar(root).get('format'), _sidecar(root)['version']) == (2, 7)
    assert _records(root) == {'a': {'sha256': 'ha', 'version': 7}, 'b': {'sha256': 'hb', 'version': 7}}
    # Each record carries the hash of the very bytes written to its file
    with open(_path(root, 'schema', 'a.json'), 'rb') as f:
        assert _sidecar(root)['nodes']['a']['fileSha256'] == hashlib.sha256(f.read()).hexdigest()
    assert lines[-1] == 'Service catalog synced (2 components): 2 fetched, 0 kept, 0 removed, 0 failed.'
    assert result == {'fetched': 2, 'kept': 0, 'removed': 0, 'failed': [], 'skipped': [], 'notRemoved': []}


@pytest.mark.asyncio
async def test_a_second_sync_with_unchanged_digests_fetches_nothing_and_rewrites_no_schema_file(tmp_path):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a'), 'b': _definition('b')})
    await _sync(root, _listing(a='ha', b='hb'), server.get_service)
    # A file the sync rewrote would be a new file
    before = os.stat(_path(root, 'schema', 'a.json'))
    server.asked.clear()
    lines = []

    result = await _sync(root, _listing(a='ha', b='hb'), server.get_service, lines)

    assert server.asked == []
    after = os.stat(_path(root, 'schema', 'a.json'))
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)
    assert lines[-1] == 'Service catalog synced (2 components): 0 fetched, 2 kept, 0 removed, 0 failed.'
    assert result == {'fetched': 0, 'kept': 2, 'removed': 0, 'failed': [], 'skipped': [], 'notRemoved': []}


@pytest.mark.asyncio
async def test_one_changed_digest_fetches_exactly_that_node(tmp_path):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a'), 'b': _definition('b')})
    await _sync(root, _listing(a='ha', b='hb'), server.get_service)
    server.asked.clear()
    server.definitions['b'] = _definition('b', 'v2')

    await _sync(root, _listing(a='ha', b='hb2'), server.get_service)

    assert server.asked == ['b']
    assert _schema(root, 'b') == _definition('b', 'v2')
    assert _records(root).get('b') == {'sha256': 'hb2', 'version': 7}


@pytest.mark.asyncio
async def test_a_node_dropped_from_the_list_loses_its_file_and_its_record(tmp_path):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a'), 'b': _definition('b')})
    await _sync(root, _listing(a='ha', b='hb'), server.get_service)
    lines = []

    await _sync(root, _listing(a='ha'), server.get_service, lines)

    assert _schema_listing(root) == ['a.json']
    assert _records(root) == {'a': {'sha256': 'ha', 'version': 7}}
    assert lines[-1] == 'Service catalog synced (1 components): 0 fetched, 1 kept, 1 removed, 0 failed.'


@pytest.mark.asyncio
async def test_a_failed_fetch_keeps_the_old_file_is_named_and_is_retried_next_time(tmp_path):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a'), 'b': _definition('b')})
    await _sync(root, _listing(a='ha', b='hb'), server.get_service)
    server.definitions['b'] = RuntimeError('connection lost')
    server.definitions['c'] = None
    server.asked.clear()
    lines = []

    result = await _sync(root, _listing(a='ha', b='hb2', c='hc'), server.get_service, lines)

    assert sorted(server.asked) == ['b', 'c']
    assert _schema(root, 'b') == _definition('b')
    assert not os.path.exists(_path(root, 'schema', 'c.json'))
    # b keeps the record of the file it still has; the top-level version stays until no node fails
    assert _records(root) == {'a': {'sha256': 'ha', 'version': 7}, 'b': {'sha256': 'hb', 'version': 7}}
    assert 'Could not fetch the definition of b (connection lost); kept its previous schema file.' in lines
    assert 'Could not fetch the definition of c (the server returned no definition); it has no schema file.' in lines
    assert lines[-1] == 'Service catalog synced (3 components): 0 fetched, 1 kept, 0 removed, 2 failed.'
    assert result == {'fetched': 0, 'kept': 1, 'removed': 0, 'failed': ['b', 'c'], 'skipped': [], 'notRemoved': []}

    server.definitions['b'] = _definition('b', 'v2')
    server.definitions['c'] = _definition('c')
    server.asked.clear()

    await _sync(root, _listing(a='ha', b='hb2', c='hc'), server.get_service)

    assert sorted(server.asked) == ['b', 'c']
    assert _schema(root, 'b') == _definition('b', 'v2')
    assert sorted(_sidecar(root)['nodes']) == ['a', 'b', 'c']


@pytest.mark.asyncio
async def test_a_node_the_list_gives_no_digest_is_fetched_every_time(tmp_path):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a'), 'bare': _definition('bare')})
    await _sync(root, _listing(a='ha', bare=None), server.get_service)
    server.asked.clear()

    await _sync(root, _listing(a='ha', bare=None), server.get_service)

    assert server.asked == ['bare']
    assert 'bare' not in _sidecar(root)['nodes']


@pytest.mark.asyncio
async def test_a_node_fetched_under_another_list_version_is_fetched_again_and_only_it(tmp_path):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a'), 'b': _definition('b')})
    await _sync(root, _listing(a='ha', b='hb'), server.get_service, version=8)
    # a was fetched under version 7, b under 8: the version is kept per node
    _seed_records(root, {'a': {'sha256': 'ha', 'version': 7}, 'b': {'sha256': 'hb', 'version': 8}})
    server.asked.clear()

    await _sync(root, _listing(a='ha', b='hb'), server.get_service, version=8)

    assert server.asked == ['a']
    assert _sidecar(root)['version'] == 8
    assert _records(root) == {'a': {'sha256': 'ha', 'version': 8}, 'b': {'sha256': 'hb', 'version': 8}}


@pytest.mark.asyncio
async def test_a_failed_fetch_after_a_version_change_is_retried_next_time(tmp_path):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a'), 'b': _definition('b')})
    await _sync(root, _listing(a='ha', b='hb'), server.get_service, version=7)
    server.definitions['b'] = RuntimeError('connection lost')

    await _sync(root, _listing(a='ha', b='hb'), server.get_service, version=8)

    # The digest did not change: b's record still names the version its file was fetched under
    assert _records(root).get('b') == {'sha256': 'hb', 'version': 7}
    assert _sidecar(root)['version'] == 7
    server.definitions['b'] = _definition('b', 'v2')
    server.asked.clear()

    await _sync(root, _listing(a='ha', b='hb'), server.get_service, version=8)

    assert server.asked == ['b']
    assert _schema(root, 'b') == _definition('b', 'v2')
    assert _sidecar(root)['version'] == 8


@pytest.mark.asyncio
async def test_the_digest_the_server_served_is_recorded_and_not_written_into_the_file(tmp_path):
    root = str(tmp_path)
    # The list was read before a publish; the single-node answer is the newer version, and says so
    server = FakeServer({'a': {**_definition('a', 'v2'), 'sha256': 'ha2'}})

    await _sync(root, _listing(a='ha'), server.get_service)

    assert _schema(root, 'a') == _definition('a', 'v2')
    assert _records(root).get('a') == {'sha256': 'ha2', 'version': 7}


@pytest.mark.asyncio
async def test_no_more_than_four_fetches_are_in_flight(tmp_path):
    root = str(tmp_path)
    names = {f'n{i}': f'h{i}' for i in range(10)}
    server = FakeServer({name: _definition(name) for name in names})

    await _sync(root, _listing(**names), server.get_service)

    assert len(server.asked) == 10
    assert server.most_in_flight == 4


# ==== The schema folder holds exactly what the server serves ===================


@pytest.mark.asyncio
async def test_older_files_and_folders_are_removed_after_a_rename_to_full_names(tmp_path):
    root = str(tmp_path)
    _seed(root, '.rocketride/schema/webhook.json', json.dumps(_definition('webhook')))
    _seed(root, '.rocketride/services-sync.json', json.dumps({'version': 7, 'nodes': {'webhook': {'sha256': 'h'}}}))
    _seed(root, '.rocketride/schema/webhook/services.json')
    _seed(root, '.rocketride/schema/deep/one/two/x.json')
    _seed(root, '.rocketride/schema/notes.txt')
    lines = []

    error = await _sync_error(root, _listing(**FULL_NAMES), _full_server().get_service, lines)

    assert error is None
    assert _schema_listing(root) == ['rocketride.chat.json', 'rocketride.webhook.json']
    assert sorted(_sidecar(root)['nodes']) == ['rocketride.chat', 'rocketride.webhook']
    assert sorted(_catalog(root)) == ['rocketride.chat', 'rocketride.webhook']
    # Each top-level entry removed counts once: webhook.json, webhook/, deep/ and notes.txt
    assert lines[-1] == 'Service catalog synced (2 components): 2 fetched, 0 kept, 4 removed, 0 failed.'


@pytest.mark.asyncio
async def test_nothing_outside_the_schema_folder_is_touched(tmp_path):
    root = str(tmp_path)
    _seed(root, '.rocketride/schema/webhook/services.json')
    _seed(root, '.rocketride/docs/x.md', 'docs')
    _seed(root, '.rocketride/client/rocketride.tgz', 'tgz')
    _seed(root, '.rocketride/keep.txt', 'keep')
    _seed(root, 'beside.txt', 'beside')

    error = await _sync_error(root, _listing(**FULL_NAMES), _full_server().get_service)

    assert error is None
    assert _read(root, '.rocketride/docs/x.md') == 'docs'
    assert _read(root, '.rocketride/client/rocketride.tgz') == 'tgz'
    assert _read(root, '.rocketride/keep.txt') == 'keep'
    assert _read(root, 'beside.txt') == 'beside'
    assert sorted(os.listdir(_path(root))) == [
        'client',
        'docs',
        'keep.txt',
        'schema',
        'services-catalog.json',
        'services-sync.json',
    ]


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

    error = await _sync_error(root, _listing(**FULL_NAMES), _full_server().get_service)

    assert error is None
    assert os.path.isfile(_path(root, 'schema', 'rocketride.chat.json'))
    assert _schema(root, 'rocketride.chat') == _definition('rocketride.chat')


@pytest.mark.asyncio
async def test_a_symlink_to_a_file_outside_is_unlinked_and_its_target_stays(tmp_path):
    root = str(tmp_path)
    _seed(root, 'outside.json', 'target')
    os.makedirs(_path(root, 'schema'))
    try:
        os.symlink(os.path.join(root, 'outside.json'), _path(root, 'schema', 'link.json'))
    except OSError as err:
        pytest.skip(f'this platform refuses a file symlink here (a privilege on Windows): {err}')

    error = await _sync_error(root, _listing(**FULL_NAMES), _full_server().get_service)

    assert error is None
    assert _schema_listing(root) == ['rocketride.chat.json', 'rocketride.webhook.json']
    assert _read(root, 'outside.json') == 'target'


@pytest.mark.asyncio
async def test_a_link_to_a_folder_outside_is_unlinked_without_deleting_what_it_points_at(tmp_path):
    root = str(tmp_path)
    _seed(root, 'outside/kept.txt', 'kept')
    os.makedirs(_path(root, 'schema'))
    if not _make_dir_link(os.path.join(root, 'outside'), _path(root, 'schema', 'linked')):
        pytest.skip('this platform refuses both a directory symlink and a junction here')

    error = await _sync_error(root, _listing(**FULL_NAMES), _full_server().get_service)

    assert error is None
    assert _schema_listing(root) == ['rocketride.chat.json', 'rocketride.webhook.json']
    assert _read(root, 'outside/kept.txt') == 'kept'


@pytest.mark.asyncio
async def test_an_entry_that_cannot_be_removed_is_named_and_the_sync_goes_on(tmp_path, monkeypatch):
    root = str(tmp_path)
    _seed(root, '.rocketride/schema/notes.txt')
    lines = []
    _refuse(monkeypatch, 'notes.txt', 'unlink', 'remove')

    error = await _sync_error(root, _listing(**FULL_NAMES), _full_server().get_service, lines)

    assert error is None
    assert 'Could not remove notes.txt from .rocketride/schema (EPERM: operation not permitted).' in lines
    assert lines[-1] == 'Service catalog synced (2 components): 2 fetched, 0 kept, 0 removed, 0 failed.'


# ==== The cache boundary: the sync never works through a link ==================
#
# Each case puts a sentinel tree OUTSIDE the workspace and asserts it is byte-identical after the sync.


@pytest.fixture
def boundary(tmp_path):
    """A workspace and, beside it, a sentinel tree with a file named like a schema file and one like the catalog."""
    ws = tmp_path / 'ws'
    ws.mkdir()
    outside = tmp_path / 'outside'
    for rel, text in (
        ('sentinel.txt', 'S1'),
        ('Documents/doc1.txt', 'D1'),
        ('Documents/deep/doc2.txt', 'D2'),
        ('rocketride.chat.json', 'OUTSIDE-CHAT'),
        ('services-catalog.json', 'OUTSIDE-CATALOG'),
        ('services-sync.json', 'OUTSIDE-SIDECAR'),
        ('schema/precious/doc.txt', 'P'),
    ):
        target = outside / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding='utf-8')
    return ws, outside


def _tree(folder):
    """Every path under ``folder`` with its bytes (None for a folder), links not followed."""
    found = {}
    for dirpath, dirnames, filenames in os.walk(folder):
        for name in dirnames:
            found[os.path.relpath(os.path.join(dirpath, name), folder)] = None
        for name in filenames:
            with open(os.path.join(dirpath, name), 'rb') as f:
                found[os.path.relpath(os.path.join(dirpath, name), folder)] = f.read()
    return found


@pytest.mark.asyncio
@pytest.mark.parametrize('linked', ['.rocketride', '.rocketride/schema'])
async def test_a_linked_catalog_folder_is_refused_before_anything_is_touched(boundary, linked):
    ws, outside = boundary
    if linked == '.rocketride/schema':
        (ws / '.rocketride').mkdir()
    folder = os.path.join(str(ws), *linked.split('/'))
    if not _make_dir_link(str(outside), folder):
        pytest.skip('this platform refuses both a directory symlink and a junction here')
    before = _tree(str(outside))
    server = _full_server()
    lines = []

    error = await _sync_error(str(ws), _listing(**FULL_NAMES), server.get_service, lines)

    assert _tree(str(outside)) == before, 'nothing outside the workspace is written or removed'
    assert server.asked == []
    message = f'{folder} is a link; the service catalog is not synced through a link.'
    assert lines == [message]
    # By its name: the case runs on a sync that has no such error too
    assert type(error).__name__ == 'ServiceCatalogSyncRefused' and str(error) == message


@pytest.mark.asyncio
async def test_a_schema_folder_that_is_a_file_is_refused_and_kept(boundary):
    ws, _ = boundary
    _seed(str(ws), '.rocketride/schema', 'a file')
    lines = []

    error = await _sync_error(str(ws), _listing(**FULL_NAMES), _full_server().get_service, lines)

    message = f'{_path(str(ws), "schema")} is not a folder; the service catalog is not synced.'
    assert lines == [message]
    assert type(error).__name__ == 'ServiceCatalogSyncRefused' and str(error) == message
    assert _read(str(ws), '.rocketride/schema') == 'a file'
    assert sorted(os.listdir(_path(str(ws)))) == ['schema']


@pytest.mark.asyncio
@pytest.mark.parametrize('name', ['...', '. ', 'd '])
async def test_a_link_whose_name_ends_in_a_dot_or_a_space_is_named_and_left_alone(boundary, name):
    # On Windows an ordinary path trims a name's last dots and spaces: '...' and '. ' then stand for the schema
    # folder itself and 'd ' for 'd', while a listing through the untrimmed name goes into the link's target
    ws, outside = boundary
    schema_dir = ws / '.rocketride' / 'schema'
    schema_dir.mkdir(parents=True)
    held = None
    if name == 'd ':
        # A folder 'd' the sync cannot finish removing: on Windows a file Python holds open cannot be deleted
        (schema_dir / 'd' / 'Documents').mkdir(parents=True)
        (schema_dir / 'd' / 'Documents' / 'held.txt').write_text('H', encoding='utf-8')
        held = open(schema_dir / 'd' / 'Documents' / 'held.txt', 'rb')  # noqa: SIM115 - held across the sync
    try:
        if not _make_dir_link(str(outside), _extended(str(schema_dir) + os.sep + name)):
            pytest.skip('this platform refuses both a directory symlink and a junction here')
        before = _tree(str(outside))
        lines = []

        error = await _sync_error(str(ws), _listing(**FULL_NAMES), _full_server().get_service, lines)
    finally:
        if held:
            held.close()

    assert _tree(str(outside)) == before, 'nothing outside the workspace is written or removed'
    assert error is None
    assert name in os.listdir(str(schema_dir))
    assert (
        f"Skipped '{name}' in .rocketride/schema: a name that ends in a dot or a space cannot be removed safely on "
        'Windows; remove it by hand.'
    ) in lines


@pytest.mark.asyncio
async def test_an_expected_name_held_by_a_link_that_cannot_be_removed_fails_and_is_not_written(boundary, monkeypatch):
    ws, outside = boundary
    schema_dir = ws / '.rocketride' / 'schema'
    schema_dir.mkdir(parents=True)
    if not _make_dir_link(str(outside), str(schema_dir / 'rocketride.chat.json')):
        pytest.skip('this platform refuses both a directory symlink and a junction here')
    before = _tree(str(outside))
    _refuse(monkeypatch, 'rocketride.chat.json', 'unlink', 'remove', 'rmdir')
    server = _full_server()
    lines = []

    error = await _sync_error(str(ws), _listing(**FULL_NAMES), server.get_service, lines)

    assert error is None
    # The definition was fetched before the removals, and nothing is written through what holds its name
    assert sorted(server.asked) == ['rocketride.chat', 'rocketride.webhook']
    assert 'Could not write the schema file of rocketride.chat: what holds its name could not be removed.' in lines
    assert lines[-1] == 'Service catalog synced (2 components): 1 fetched, 0 kept, 0 removed, 1 failed.'
    assert _tree(str(outside)) == before


@pytest.mark.asyncio
async def test_a_file_symlink_at_an_expected_name_that_cannot_be_removed_is_never_written_through(
    boundary, monkeypatch
):
    ws, outside = boundary
    schema_dir = ws / '.rocketride' / 'schema'
    schema_dir.mkdir(parents=True)
    try:
        os.symlink(str(outside / 'rocketride.chat.json'), str(schema_dir / 'rocketride.chat.json'))
    except OSError as err:
        pytest.skip(f'this platform refuses a file symlink here (a privilege on Windows): {err}')
    before = _tree(str(outside))
    _refuse(monkeypatch, 'rocketride.chat.json', 'unlink', 'remove')

    error = await _sync_error(str(ws), _listing(**FULL_NAMES), _full_server().get_service)

    assert error is None
    assert _tree(str(outside)) == before, 'the link target outside keeps its content'


@pytest.mark.asyncio
async def test_a_link_deep_inside_a_stray_folder_is_unlinked_and_never_followed(boundary):
    ws, outside = boundary
    deep = ws / '.rocketride' / 'schema' / 'old' / 'deep'
    deep.mkdir(parents=True)
    (deep / 'f.txt').write_text('x', encoding='utf-8')
    if not _make_dir_link(str(outside), str(deep / 'link')):
        pytest.skip('this platform refuses both a directory symlink and a junction here')
    before = _tree(str(outside))

    error = await _sync_error(str(ws), _listing(**FULL_NAMES), _full_server().get_service)

    assert error is None
    assert _schema_listing(str(ws)) == ['rocketride.chat.json', 'rocketride.webhook.json']
    assert _tree(str(outside)) == before


@pytest.mark.asyncio
async def test_a_hard_link_at_an_expected_name_is_replaced_and_never_written_through(boundary):
    ws, outside = boundary
    root = str(ws)
    os.makedirs(_path(root, 'schema'))
    os.link(str(outside / 'rocketride.chat.json'), _path(root, 'schema', 'rocketride.chat.json'))
    # A record that matches in every other way: the list's digest and version, and the hash of the very bytes the
    # file holds. Only that the file shares its bytes with a name outside makes the sync fetch it
    _seed_records(root, {'rocketride.chat': {'sha256': 'hc', 'version': 7}})
    before = _tree(str(outside))
    server = _full_server()

    error = await _sync_error(root, _listing(**FULL_NAMES), server.get_service)

    assert error is None
    assert _tree(str(outside)) == before
    assert sorted(server.asked) == ['rocketride.chat', 'rocketride.webhook']
    assert _schema(root, 'rocketride.chat') == _definition('rocketride.chat')
    assert os.lstat(_path(root, 'schema', 'rocketride.chat.json')).st_nlink == 1


@pytest.mark.asyncio
async def test_a_hard_linked_catalog_and_sidecar_are_replaced_and_never_written_through(boundary):
    ws, outside = boundary
    root = str(ws)
    os.makedirs(_path(root))
    os.link(str(outside / 'services-catalog.json'), _path(root, 'services-catalog.json'))
    os.link(str(outside / 'services-sync.json'), _path(root, 'services-sync.json'))
    before = _tree(str(outside))

    error = await _sync_error(root, _listing(**FULL_NAMES), _full_server().get_service)

    assert error is None
    assert _tree(str(outside)) == before
    assert sorted(_catalog(root)) == ['rocketride.chat', 'rocketride.webhook']
    assert sorted(_sidecar(root)['nodes']) == ['rocketride.chat', 'rocketride.webhook']
    assert os.lstat(_path(root, 'services-catalog.json')).st_nlink == 1
    assert os.lstat(_path(root, 'services-sync.json')).st_nlink == 1


# ==== Every file is written whole ==============================================


@pytest.mark.asyncio
async def test_a_failed_write_leaves_the_old_file_whole_and_no_temporary_file(tmp_path, monkeypatch):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a'), 'b': _definition('b')})
    await _sync(root, _listing(a='ha', b='hb'), server.get_service)
    old = _read(root, '.rocketride/schema/b.json')
    server.definitions['b'] = _definition('b', 'v2')
    real_replace, real_open = os.replace, open

    def refuse_replace(source, target, *args, **kwargs):
        # The disk refuses the file's last step (full, a lock): the target is never reached
        if str(target).endswith('b.json'):
            raise OSError('No space left on device')
        return real_replace(source, target, *args, **kwargs)

    def refuse_open(file, mode='r', *args, **kwargs):
        # A sync that writes in place truncates the file first and then fails mid-write
        if str(file).endswith('b.json') and 'w' in str(mode):
            handle = real_open(file, mode, *args, **kwargs)
            handle.close()
            raise OSError('No space left on device')
        return real_open(file, mode, *args, **kwargs)

    monkeypatch.setattr(os, 'replace', refuse_replace)
    monkeypatch.setattr('builtins.open', refuse_open)
    lines = []

    error = await _sync_error(root, _listing(a='ha', b='hb2'), server.get_service, lines)

    monkeypatch.undo()
    assert error is None
    assert _read(root, '.rocketride/schema/b.json') == old
    assert _schema_listing(root) == ['a.json', 'b.json']
    assert 'Could not fetch the definition of b (No space left on device); kept its previous schema file.' in lines
    # b keeps its old record, so the next sync fetches it again
    assert _records(root).get('b') == {'sha256': 'hb', 'version': 7}


@pytest.mark.asyncio
async def test_only_the_temporary_files_the_sync_makes_are_cleaned_up(tmp_path):
    root = str(tmp_path)
    _seed(root, '.rocketride/.services-catalog.json.123-abcd1234.rr-sync-tmp', 'half')
    _seed(root, '.rocketride/.services-sync.json.123-0badf00d.rr-sync-tmp', 'half')
    # Not a name the sync gives a temporary file: someone else's, and it stays
    _seed(root, '.rocketride/notes.rr-sync-tmp', 'mine')
    _seed(root, '.rocketride/schema/.a.json.123-abcd1234.rr-sync-tmp', 'half')

    error = await _sync_error(root, _listing(a='ha'), FakeServer({'a': _definition('a')}).get_service)

    assert error is None
    assert sorted(os.listdir(_path(root))) == [
        'notes.rr-sync-tmp',
        'schema',
        'services-catalog.json',
        'services-sync.json',
    ]
    assert _read(root, '.rocketride/notes.rr-sync-tmp') == 'mine'
    assert _schema_listing(root) == ['a.json']


# ==== A file is current only when it holds the bytes its record was written for ===


@pytest.mark.asyncio
async def test_a_schema_file_edited_by_hand_is_fetched_again(tmp_path):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a'), 'b': _definition('b')})
    await _sync(root, _listing(a='ha', b='hb'), server.get_service)
    _seed(root, '.rocketride/schema/a.json', 'edited')
    server.asked.clear()

    await _sync(root, _listing(a='ha', b='hb'), server.get_service)

    # The folder holds what the server serves
    assert server.asked == ['a']
    assert _schema(root, 'a') == _definition('a')


@pytest.mark.asyncio
@pytest.mark.parametrize(
    'sidecar',
    [
        {'version': 7, 'nodes': {'a': {'sha256': 'ha', 'version': 7}}},
        {'format': 2, 'version': 7, 'nodes': {'a': {'sha256': 'ha', 'version': 7}}},
        {'format': 3, 'version': 7, 'nodes': {'a': {'sha256': 'ha', 'version': 7, 'fileSha256': 'x'}}},
        ['not', 'a', 'record'],
        'not json at all',
    ],
    ids=['no-format', 'no-file-hash', 'other-format', 'a-list', 'not-json'],
)
async def test_a_sidecar_this_code_does_not_recognise_is_read_as_fetch_again_never_as_an_error(tmp_path, sidecar):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a')})
    await _sync(root, _listing(a='ha'), server.get_service)
    _seed(root, '.rocketride/services-sync.json', sidecar if isinstance(sidecar, str) else json.dumps(sidecar))
    server.asked.clear()

    error = await _sync_error(root, _listing(a='ha'), server.get_service)

    assert error is None
    assert server.asked == ['a']
    assert _sidecar(root).get('format') == 2


@pytest.mark.asyncio
async def test_two_syncs_at_once_leave_no_file_trusted_under_a_record_it_does_not_match(tmp_path, monkeypatch):
    root = str(tmp_path)
    older = json.dumps(_definition('a', 'v1'), indent=2).encode('utf-8')
    real_replace = os.replace

    def another_sync_renames_right_after(source, target, *args, **kwargs):
        real_replace(source, target, *args, **kwargs)
        if str(target).endswith('a.json'):
            # Another process's sync, which read the list before a publish, renames its own a.json over this one
            # after this sync wrote the file and before it writes the record: the writes of two syncs interleave
            with open(target, 'wb') as f:
                f.write(older)

    monkeypatch.setattr(os, 'replace', another_sync_renames_right_after)
    await _sync(root, _listing(a='h2'), FakeServer({'a': _definition('a', 'v2')}).get_service)
    monkeypatch.undo()
    later = FakeServer({'a': _definition('a', 'v2')})

    await _sync(root, _listing(a='h2'), later.get_service)

    # The file and the record came from different syncs: the file is fetched again, never kept under h2
    assert later.asked == ['a']
    assert _schema(root, 'a') == _definition('a', 'v2')


@pytest.mark.asyncio
async def test_a_sync_that_stops_after_replacing_a_file_leaves_that_file_to_be_fetched_again(tmp_path, monkeypatch):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a', 'v1')})
    await _sync(root, _listing(a='h1'), server.get_service)
    server.definitions['a'] = _definition('a', 'v2')
    real_replace = os.replace

    def stop_at_the_record(source, target, *args, **kwargs):
        # The sync stops after the schema file is replaced and before its record is written
        if str(target).endswith('services-sync.json'):
            raise OSError('the sync stopped here')
        return real_replace(source, target, *args, **kwargs)

    monkeypatch.setattr(os, 'replace', stop_at_the_record)
    await _sync_error(root, _listing(a='h2'), server.get_service)
    monkeypatch.undo()
    assert _schema(root, 'a') == _definition('a', 'v2')
    server.definitions['a'] = _definition('a', 'v1')
    server.asked.clear()

    # The list names h1 again (the version was withdrawn): the old record must not vouch for the new file
    await _sync(root, _listing(a='h1'), server.get_service)

    assert server.asked == ['a']
    assert _schema(root, 'a') == _definition('a', 'v1')


# ==== Nothing outlives the sync ================================================


@pytest.mark.asyncio
async def test_an_error_that_escapes_a_fetch_stops_the_sync_and_no_fetch_outlives_it(tmp_path):
    root = str(tmp_path)
    state = {'slow ended': False}

    async def fetch(name):
        if name == 'bad':
            raise RuntimeError('refused')
        try:
            await asyncio.sleep(0.2)
            return _definition(name)
        finally:
            state['slow ended'] = True

    def progress(line):
        # A progress sink that fails: the error is not one node's, it ends the sync
        if line.startswith('Could not fetch'):
            raise RuntimeError('the sink failed')

    with pytest.raises(RuntimeError, match='the sink failed'):
        await sync_service_catalog(root, _listing(bad='hx', slow='hs'), fetch, progress, engine_version=7)
    ended_when_the_sync_returned = state['slow ended']
    await asyncio.sleep(0.4)

    assert ended_when_the_sync_returned is True
    assert not os.path.exists(_path(root, 'schema', 'slow.json'))


# ==== An entry that vanished, a pipe in place of a file ========================


@pytest.mark.asyncio
async def test_an_entry_gone_before_its_removal_is_taken_as_removed_and_not_reported(tmp_path, monkeypatch):
    root = str(tmp_path)
    _seed(root, '.rocketride/schema/gone.txt')
    real_unlink = os.unlink

    def already_gone(target, *args, **kwargs):
        # Another process removed it between the listing and the removal
        if str(target).endswith('gone.txt'):
            real_unlink(target, *args, **kwargs)
            raise FileNotFoundError(2, 'No such file or directory')
        return real_unlink(target, *args, **kwargs)

    monkeypatch.setattr(os, 'unlink', already_gone)
    monkeypatch.setattr(os, 'remove', already_gone)
    lines = []

    error = await _sync_error(root, _listing(a='ha'), FakeServer({'a': _definition('a')}).get_service, lines)

    assert error is None
    assert not any('gone.txt' in line for line in lines)
    assert _schema_listing(root) == ['a.json']


class _VanishedEntry:
    """A listing entry whose file another process removed before it was looked at."""

    def __init__(self, entry):
        self.name, self.path = entry.name, entry.path

    def stat(self, follow_symlinks=True):
        raise FileNotFoundError(2, 'No such file or directory', self.path)


@pytest.mark.asyncio
async def test_an_entry_gone_before_it_is_looked_at_does_not_stop_the_sync(tmp_path, monkeypatch):
    root = str(tmp_path)
    _seed(root, '.rocketride/schema/gone.txt')
    real_scandir = os.scandir

    class Listing:
        def __init__(self, target):
            self._listing = real_scandir(target)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._listing.close()

        def __iter__(self):
            for entry in self._listing:
                yield _VanishedEntry(entry) if entry.name == 'gone.txt' else entry

    monkeypatch.setattr(os, 'scandir', Listing)
    lines = []

    error = await _sync_error(root, _listing(a='ha'), FakeServer({'a': _definition('a')}).get_service, lines)

    assert error is None
    assert lines[-1] == 'Service catalog synced (1 components): 1 fetched, 0 kept, 0 removed, 0 failed.'


@pytest.mark.asyncio
@pytest.mark.skipif(not hasattr(os, 'mkfifo'), reason='this platform has no named pipes (Windows)')
async def test_a_pipe_in_place_of_the_sync_record_is_not_read_and_does_not_hold_the_sync(tmp_path):
    root = str(tmp_path)
    os.makedirs(_path(root, 'schema'))
    os.mkfifo(_path(root, 'services-sync.json'))
    opened_for_reading = threading.Event()

    def writer():
        # Opens the pipe's other end only once the sync opened it for reading, and then waits 1.5 s
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            try:
                fd = os.open(_path(root, 'services-sync.json'), os.O_WRONLY | os.O_NONBLOCK)
            except OSError:
                time.sleep(0.05)
                continue
            opened_for_reading.set()
            time.sleep(1.5)
            os.write(fd, b'{}')
            os.close(fd)
            return

    thread = threading.Thread(target=writer, daemon=True)
    thread.start()

    error = await _sync_error(root, _listing(a='ha'), FakeServer({'a': _definition('a')}).get_service)

    # A sync that opened the pipe to read it would have let the writer in (and waited its 1.5 s): it never did
    assert not opened_for_reading.is_set()
    assert error is None


# ==== A folder swapped for a link while the definitions are fetched ============


@pytest.mark.asyncio
async def test_a_schema_folder_swapped_for_a_link_during_the_fetches_is_refused_and_nothing_lands_outside(boundary):
    ws, outside = boundary
    schema_dir = ws / '.rocketride' / 'schema'
    before = _tree(str(outside))
    swapped = []

    async def fetch(name):
        if not swapped:
            # Another local process swaps the checked folder for a link while the sync waits on the server
            os.rmdir(str(schema_dir))
            swapped.append(_make_dir_link(str(outside), str(schema_dir)))
        return _definition(name)

    lines = []

    error = await _sync_error(str(ws), _listing(**FULL_NAMES), fetch, lines)

    if not swapped[0]:
        pytest.skip('this platform refuses both a directory symlink and a junction here')
    assert _tree(str(outside)) == before, 'nothing lands outside the workspace'
    message = f'{schema_dir} is a link; the service catalog is not synced through a link.'
    assert type(error).__name__ == 'ServiceCatalogSyncRefused' and str(error) == message
    assert lines[-1] == message


# ==== Round two: what the record, the cleanup and the writes must not get wrong ==


@pytest.mark.asyncio
async def test_a_sync_record_nested_deeper_than_the_parser_goes_is_read_as_fetch_again(tmp_path):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a')})
    await _sync(root, _listing(a='ha'), server.get_service)
    _seed(root, '.rocketride/services-sync.json', '[' * 100_000 + ']' * 100_000)
    server.asked.clear()

    error = await _sync_error(root, _listing(a='ha'), server.get_service)

    assert error is None
    assert server.asked == ['a']
    assert _sidecar(root).get('format') == 2


@pytest.mark.asyncio
async def test_a_fetch_cancelled_under_the_sync_fails_that_node_and_is_never_counted_kept(tmp_path):
    root = str(tmp_path)
    lines = []

    async def fetch(name):
        if name == 'a':
            # The client cancels its own pending request (a connection dropped): the sync itself is not cancelled
            cancelled = asyncio.get_running_loop().create_future()
            cancelled.cancel()
            return await cancelled
        return _definition(name)

    result = await _sync(root, _listing(a='ha', b='hb'), fetch, lines)

    assert result == {'fetched': 1, 'kept': 0, 'removed': 0, 'failed': ['a'], 'skipped': [], 'notRemoved': []}
    assert 'Could not fetch the definition of a (the request was cancelled); it has no schema file.' in lines
    assert _schema_listing(root) == ['b.json']


@pytest.mark.asyncio
async def test_a_cancelled_sync_still_ends_cancelled_and_writes_nothing(tmp_path):
    root = str(tmp_path)
    # A stray the cleanup would remove: a cancelled sync removes nothing either
    _seed(root, '.rocketride/schema/old.json')
    started = asyncio.Event()

    async def fetch(name):
        started.set()
        await asyncio.sleep(10)
        return _definition(name)

    task = asyncio.ensure_future(_sync(root, _listing(a='ha'), fetch))
    await started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task
    assert _schema_listing(root) == ['old.json']
    assert not os.path.exists(_path(root, 'services-sync.json'))
    assert not os.path.exists(_path(root, 'services-catalog.json'))


def _ignores_case(folder):
    """Whether the file system holding ``folder`` takes two names that differ only in case for one file."""
    probe = os.path.join(folder, 'case-probe')
    with open(probe, 'w', encoding='utf-8') as f:
        f.write('x')
    try:
        return os.path.exists(os.path.join(folder, 'CASE-PROBE'))
    finally:
        os.unlink(probe)


@pytest.mark.asyncio
async def test_a_kept_file_whose_name_differs_only_in_case_is_not_removed_where_case_is_ignored(tmp_path):
    root = str(tmp_path)
    if not _ignores_case(root):
        pytest.skip('this file system tells names apart by case: OCR.json and ocr.json are two files here')
    server = FakeServer({'ocr': _definition('ocr')})
    await _sync(root, _listing(ocr='h'), server.get_service)
    os.rename(_path(root, 'schema', 'ocr.json'), _path(root, 'schema', 'OCR.json'))
    server.asked.clear()

    result = await _sync(root, _listing(ocr='h'), server.get_service)

    # The file the decision read and kept is the one the cleanup leaves in place
    assert server.asked == []
    assert result['kept'] == 1 and result['removed'] == 0
    assert _schema_listing(root) == ['OCR.json']
    assert _schema(root, 'ocr') == _definition('ocr')


@pytest.mark.asyncio
async def test_a_file_whose_name_differs_from_a_node_file_only_in_case_is_removed_where_case_counts(tmp_path):
    root = str(tmp_path)
    if _ignores_case(root):
        pytest.skip('this file system ignores case: OCR.json and ocr.json are one file here')
    server = FakeServer({'ocr': _definition('ocr')})
    await _sync(root, _listing(ocr='h'), server.get_service)
    _seed(root, '.rocketride/schema/OCR.json', '{"stale": true}')
    server.asked.clear()

    result = await _sync(root, _listing(ocr='h'), server.get_service)

    # OCR.json is a file of its own beside ocr.json: a stray, not the node's file
    assert server.asked == []
    assert result['kept'] == 1 and result['removed'] == 1
    assert _schema_listing(root) == ['ocr.json']
    assert _schema(root, 'ocr') == _definition('ocr')


@pytest.mark.asyncio
async def test_an_entry_that_cannot_be_removed_is_in_the_result(tmp_path, monkeypatch):
    root = str(tmp_path)
    _seed(root, '.rocketride/schema/notes.txt')
    _refuse(monkeypatch, 'notes.txt', 'unlink', 'remove')

    result = await _sync(root, _listing(a='ha'), FakeServer({'a': _definition('a')}).get_service)

    assert result == {'fetched': 1, 'kept': 0, 'removed': 0, 'failed': [], 'skipped': [], 'notRemoved': ['notes.txt']}


@pytest.mark.asyncio
async def test_an_old_file_the_sync_cannot_read_is_still_replaced(tmp_path, monkeypatch):
    root = str(tmp_path)
    server = FakeServer({'a': _definition('a')})
    await _sync(root, _listing(a='ha'), server.get_service)
    server.definitions['a'] = _definition('a', 'v2')
    real_open, real_os_open = open, os.open
    target = _path(root, 'schema', 'a.json')

    def refuse_reading(file, mode='r', *args, **kwargs):
        # The old file cannot be read (a permission), while its folder still lets it be replaced
        if str(file) == target and 'r' in str(mode):
            raise PermissionError(13, 'Permission denied')
        return real_open(file, mode, *args, **kwargs)

    def refuse_os_reading(file, flags, *args, **kwargs):
        if str(file) == target and not flags & (os.O_WRONLY | os.O_RDWR):
            raise PermissionError(13, 'Permission denied')
        return real_os_open(file, flags, *args, **kwargs)

    monkeypatch.setattr('builtins.open', refuse_reading)
    monkeypatch.setattr(os, 'open', refuse_os_reading)
    lines = []

    error = await _sync_error(root, _listing(a='ha2'), server.get_service, lines)

    monkeypatch.undo()
    assert error is None
    assert _schema(root, 'a') == _definition('a', 'v2')
    assert lines[-1] == 'Service catalog synced (1 components): 1 fetched, 0 kept, 0 removed, 0 failed.'


@pytest.mark.asyncio
async def test_a_child_gone_during_the_cleanup_does_not_stop_its_siblings_going(tmp_path, monkeypatch):
    root = str(tmp_path)
    _seed(root, '.rocketride/schema/old/x.txt')
    _seed(root, '.rocketride/schema/old/y.txt')
    real_unlink = os.unlink

    def gone_meanwhile(target, *args, **kwargs):
        # Another sync clearing the same folder removed x.txt between the listing and this removal
        if str(target).endswith('x.txt'):
            real_unlink(target, *args, **kwargs)
            raise FileNotFoundError(2, 'No such file or directory')
        return real_unlink(target, *args, **kwargs)

    monkeypatch.setattr(os, 'unlink', gone_meanwhile)
    monkeypatch.setattr(os, 'remove', gone_meanwhile)
    lines = []

    error = await _sync_error(root, _listing(a='ha'), FakeServer({'a': _definition('a')}).get_service, lines)

    assert error is None
    assert _schema_listing(root) == ['a.json']
    assert lines[-1] == 'Service catalog synced (1 components): 1 fetched, 0 kept, 1 removed, 0 failed.'
