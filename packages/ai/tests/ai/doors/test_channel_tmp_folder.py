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
The files door's second folder: ``.tmp``, for a request that names ``folder: ".tmp"`` (``self.files.tmp``).

Driven through the real channel dispatch with the engine double of
``test_channel_state_files``: a node writes and reads under ``.tmp`` for a
caller, a team deployment and an org deployment; a request naming any other
folder, and every path that would leave ``.tmp``, is refused with nothing
written; a file a client wrote with its own ``.tmp/...`` path is what the node
of the same owner reads; a link to a ``.tmp`` file is signed for that file and
lives an hour at most. A request naming no folder still lands in
``.node-storage``.
"""

import asyncio
import shutil
import tempfile
import time
from pathlib import Path

import pytest

from ai.account.models import AccountInfo, RequestContext
from ai.account.store import Store
from ai.account.store_providers.filesystem import FilesystemStore
from ai.doors import channel as node_doors
from rocketlib.doors import NodeFiles, setNodeChannel

# ALICE: org-1, in Development and Ops; TEAM_PUB: org-1's Development publication, which she calls;
# TEAM_RUN and ORG_RUN: a team deployment's and an org deployment's runs with no caller
from .test_channel_state_files import ALICE, ESCAPES, ORG_RUN, TEAM_PUB, TEAM_RUN, _ask, _Engine, _write

#: The folder argument of every request below.
TMP = {'folder': '.tmp'}


@pytest.fixture
def files(monkeypatch):
    """The server's file store over a throwaway directory; ``files.disk`` is that directory."""
    root = tempfile.mkdtemp()
    store = Store(FilesystemStore(f'filesystem://{root}'))
    store.disk = Path(root)
    monkeypatch.setattr(Store, 'instance', classmethod(lambda cls: store))
    yield store
    shutil.rmtree(root, ignore_errors=True)


def _on_disk(files):
    """Every file under the store's directory, as store paths."""
    return sorted(p.relative_to(files.disk).as_posix() for p in files.disk.rglob('*') if p.is_file())


def _client(user='alice', team_perms=('task.store',), org_perms=()):
    """A client's own session store (what ``fs_open`` / ``fs_write`` over the client's connection reach)."""
    info = AccountInfo(
        userId=user,
        organization={
            'id': 'org-1',
            'name': 'org-1',
            'permissions': list(org_perms),
            'teams': [{'id': 'team-dev', 'name': 'Development', 'permissions': list(team_perms)}],
        },
    )
    return Store.file_store(RequestContext(account_info=info, conn_id='client-1', source='local'))


async def _read(engine, cid, path, **extra):
    """Read a whole file through the handle protocol."""
    opened = (await _ask(engine, 'fs_open', correlationId=cid, path=path, mode='r', **extra))[0]
    try:
        return (await _ask(engine, 'fs_read', correlationId=cid, handle=opened['handle'], **extra))[1]
    finally:
        await _ask(engine, 'fs_close', correlationId=cid, handle=opened['handle'], mode='r', **extra)


# ==== Each scope's .tmp ==========================================================


async def test_a_callers_node_writes_and_reads_the_callers_tmp(files):
    # Alice's call of a team publication: her own .tmp at the top of her file space, no org folder in it
    engine = _Engine({'c1': (TEAM_PUB, ALICE)})
    await _write(engine, 'c1', '2026-12/img.png', b'png', **TMP)
    assert await _read(engine, 'c1', '2026-12/img.png', **TMP) == b'png'
    await _ask(engine, 'fs_put_json', correlationId='c1', path='run.json', value={'n': 1}, **TMP)
    assert (await _ask(engine, 'fs_get_json', correlationId='c1', path='run.json', **TMP))[0] == {'value': {'n': 1}}
    listed = (await _ask(engine, 'fs_list_dir', correlationId='c1', **TMP))[0]
    assert sorted(entry['name'] for entry in listed['entries']) == ['2026-12', 'run.json']
    assert _on_disk(files) == ['users/alice/files/.tmp/2026-12/img.png', 'users/alice/files/.tmp/run.json']
    await node_doors.release_engine(engine)


async def test_a_team_deployments_node_writes_and_reads_the_teams_tmp(files):
    engine = _Engine({'': (TEAM_RUN, None)})
    await _write(engine, '', 'out.png', b'team', **TMP)
    assert await _read(engine, '', 'out.png', **TMP) == b'team'
    # A word the rung has reaches that scope's .tmp: the org's
    await _write(engine, '', '@org/out.png', b'org', **TMP)
    assert _on_disk(files) == ['orgs/org-1/files/.tmp/out.png', 'teams/team-dev/files/.tmp/out.png']
    await node_doors.release_engine(engine)


async def test_an_org_deployments_node_writes_and_reads_the_orgs_tmp(files):
    engine = _Engine({'': (ORG_RUN, None)})
    await _write(engine, '', 'out.png', b'org', **TMP)
    assert await _read(engine, '', 'out.png', **TMP) == b'org'
    assert _on_disk(files) == ['orgs/org-1/files/.tmp/out.png']
    with pytest.raises(RuntimeError, match='fs_put_json: @team: an org deployment run with no caller has no team'):
        await _ask(engine, 'fs_put_json', path='@team/x.json', value=1, **TMP)
    await node_doors.release_engine(engine)


async def test_a_request_naming_no_folder_still_lands_in_node_storage(files):
    # The default is unchanged: the same path, with and without the folder, names two files
    engine = _Engine({'c1': (TEAM_PUB, ALICE)})
    await _write(engine, 'c1', 'same.txt', b'node storage')
    await _write(engine, 'c1', 'same.txt', b'tmp', **TMP)
    await _ask(engine, 'fs_put_json', correlationId='c1', path='same.json', value=1, folder=None)
    assert _on_disk(files) == [
        'users/alice/files/.node-storage/org-1/same.json',
        'users/alice/files/.node-storage/org-1/same.txt',
        'users/alice/files/.tmp/same.txt',
    ]
    assert await _read(engine, 'c1', 'same.txt') == b'node storage'
    assert await _read(engine, 'c1', 'same.txt', **TMP) == b'tmp'
    await node_doors.release_engine(engine)


# ==== Nothing outside the two folders ============================================


@pytest.mark.parametrize(
    'folder', ['.logs', '.deployments', '.projects', '', 'tmp', '.tmp/', '../.tmp', '.tmp/..', '/', '.TMP', 7, ['.tmp']]
)
async def test_a_folder_other_than_the_two_is_refused_with_nothing_written(files, folder):
    engine = _Engine({'c1': (TEAM_PUB, ALICE)})
    for command, arguments in (
        ('fs_open', {'path': 'x.txt', 'mode': 'w'}),
        ('fs_put_json', {'path': 'x.json', 'value': 1}),
        ('fs_list_dir', {}),
        ('fs_geturl', {'path': 'x.txt', 'expires_in': 60}),
        ('fs_close', {'handle': 'h', 'mode': 'w'}),
    ):
        with pytest.raises(RuntimeError, match=f'{command}: folder is .node-storage or .tmp'):
            await _ask(engine, command, correlationId='c1', folder=folder, **arguments)
    assert _on_disk(files) == []


@pytest.mark.parametrize('path', ESCAPES)
async def test_no_path_leaves_the_tmp_folder(files, path):
    engine = _Engine({'c1': (TEAM_PUB, ALICE)})
    await _write(engine, 'c1', 'inside.txt', **TMP)
    for command, arguments in (
        ('fs_open', {'path': path, 'mode': 'w'}),
        ('fs_open', {'path': path, 'mode': 'r'}),
        ('fs_put_json', {'path': path, 'value': 1}),
        ('fs_get_json', {'path': path}),
        ('fs_delete', {'path': path}),
        ('fs_mkdir', {'path': path}),
        ('fs_stat', {'path': path}),
        ('fs_list_dir', {'path': path}),
        ('fs_geturl', {'path': path, 'expires_in': 60}),
        ('fs_rename', {'old_path': 'inside.txt', 'new_path': path}),
        ('fs_rename', {'old_path': path, 'new_path': 'inside.txt'}),
    ):
        with pytest.raises(RuntimeError, match=f'{command}: '):
            await _ask(engine, command, correlationId='c1', **arguments, **TMP)
    assert _on_disk(files) == ['users/alice/files/.tmp/inside.txt']
    await node_doors.release_engine(engine)


async def test_a_traversal_out_of_tmp_is_refused_in_the_tmp_folders_words(files):
    engine = _Engine({'c1': (TEAM_PUB, ALICE)})
    for path in ('../.node-storage/org-1/x.txt', '../.logs/x.txt', '../../bob/files/.tmp/x.txt'):
        with pytest.raises(RuntimeError, match="fs_put_json: '.*' is not a path inside .tmp: Path traversal"):
            await _ask(engine, 'fs_put_json', correlationId='c1', path=path, value=1, **TMP)
    with pytest.raises(RuntimeError, match='fs_put_json: "path" names a file or folder inside .tmp'):
        await _ask(engine, 'fs_put_json', correlationId='c1', path='', value=1, **TMP)
    # A name that reads as a system tree or a root folder is a folder inside .tmp
    await _write(engine, 'c1', '.logs/mine.txt', **TMP)
    await _write(engine, 'c1', '/etc/passwd', **TMP)
    assert _on_disk(files) == ['users/alice/files/.tmp/.logs/mine.txt', 'users/alice/files/.tmp/etc/passwd']
    await node_doors.release_engine(engine)


# ==== What a client uploads, a node reads ========================================


async def test_a_file_the_client_wrote_under_tmp_is_what_the_callers_node_reads(files):
    # The client's own plain path .tmp/... and the node's .tmp door of the same person are one file, both ways
    await _client().write('.tmp/q/photo.png', b'uploaded')
    engine = _Engine({'c1': (TEAM_PUB, ALICE)})
    assert await _read(engine, 'c1', 'q/photo.png', **TMP) == b'uploaded'
    # Not in the node's own folder
    assert (await _ask(engine, 'fs_stat', correlationId='c1', path='q/photo.png'))[0] == {'exists': False}
    await _write(engine, 'c1', 'q/answer.png', b'generated', **TMP)
    assert await _client().read('.tmp/q/answer.png') == b'generated'
    assert _on_disk(files) == ['users/alice/files/.tmp/q/answer.png', 'users/alice/files/.tmp/q/photo.png']
    await node_doors.release_engine(engine)


async def test_a_file_a_member_wrote_under_the_teams_tmp_is_what_the_teams_node_reads(files):
    await _client().write('@Development/.tmp/in.png', b'team upload')
    engine = _Engine({'': (TEAM_RUN, None)})
    assert await _read(engine, '', 'in.png', **TMP) == b'team upload'
    await node_doors.release_engine(engine)


async def test_a_file_an_org_admin_wrote_under_the_orgs_tmp_is_what_the_orgs_node_reads(files):
    await _client(org_perms=('org.admin',)).write('@org/.tmp/in.png', b'org upload')
    engine = _Engine({'': (ORG_RUN, None)})
    assert await _read(engine, '', 'in.png', **TMP) == b'org upload'
    await node_doors.release_engine(engine)


async def test_another_persons_tmp_is_not_the_callers(files):
    # Bob's upload is in his own .tmp: Alice's call of the same publication reads her own and finds nothing
    await _client(user='bob').write('.tmp/q/photo.png', b'bob')
    engine = _Engine({'c1': (TEAM_PUB, ALICE)})
    assert (await _ask(engine, 'fs_stat', correlationId='c1', path='q/photo.png', **TMP))[0] == {'exists': False}
    await node_doors.release_engine(engine)


# ==== The link ===================================================================


async def test_a_link_to_a_tmp_file_names_that_file_and_lives_an_hour_at_most(files, monkeypatch):
    import jwt

    monkeypatch.setenv('RR_BASE_URL', 'https://rr.example')
    monkeypatch.setenv('RR_SIGNING_KEY', 'test-signing-key-of-thirty-two-bytes')
    engine = _Engine({'c1': (TEAM_PUB, ALICE)})
    await _write(engine, 'c1', '2026-12/img.png', b'png', **TMP)

    url = (await _ask(engine, 'fs_geturl', correlationId='c1', path='2026-12/img.png', expires_in=86400, **TMP))[0][
        'url'
    ]
    assert url.startswith('https://rr.example/task/fetch?token=')
    claim = jwt.decode(url.split('token=', 1)[1], 'test-signing-key-of-thirty-two-bytes', algorithms=['HS256'])
    assert claim['path'].replace('\\', '/') == 'users/alice/files/.tmp/2026-12/img.png'
    assert claim['exp'] <= int(time.time()) + 3600
    # The same link the client mints for its own path
    client_url = await _client().get_url('.tmp/2026-12/img.png', 60)
    client_claim = jwt.decode(
        client_url.split('token=', 1)[1], 'test-signing-key-of-thirty-two-bytes', algorithms=['HS256']
    )
    assert client_claim['path'] == claim['path']
    await node_doors.release_engine(engine)


# ==== End to end: rocketlib's self.files.tmp =====================================


async def test_a_nodes_tmp_door_writes_in_chunks_reads_and_links_through_the_real_dispatch(files, monkeypatch):
    # rocketlib's door on a worker thread, each request answered by the server's real dispatch, four bytes a chunk
    monkeypatch.setenv('RR_BASE_URL', 'https://rr.example')
    monkeypatch.setenv('RR_SIGNING_KEY', 'test-signing-key-of-thirty-two-bytes')
    engine = _Engine({'c1': (TEAM_PUB, ALICE)})
    loop = asyncio.get_running_loop()

    def send(command, arguments, payload):
        return asyncio.run_coroutine_threadsafe(_ask(engine, command, payload, **arguments), loop).result()

    def node_work():
        door = NodeFiles('c1').tmp
        handle = door.open_write('2026-12/clip.bin')
        door.write_chunk(handle, b'0123456789')
        door.write_chunk(handle, b'abcdef')
        door.close_write(handle)
        return door.read('2026-12/clip.bin'), door.get_url('2026-12/clip.bin', expires_in=3600)

    setNodeChannel(send, chunk=4)
    try:
        data, url = await asyncio.to_thread(node_work)
    finally:
        setNodeChannel(None)
    assert data == b'0123456789abcdef'
    assert url.startswith('https://rr.example/task/fetch?token=')
    assert _on_disk(files) == ['users/alice/files/.tmp/2026-12/clip.bin']
    assert await _client().read('.tmp/2026-12/clip.bin') == b'0123456789abcdef'
    await node_doors.release_engine(engine)
