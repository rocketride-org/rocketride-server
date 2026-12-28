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
import logging
import shutil
import tempfile
import time
from pathlib import Path

import pytest
from azure.core.exceptions import HttpResponseError, ServiceResponseError
from botocore.exceptions import BotoCoreError, ClientError, EndpointConnectionError

import ai.account
from ai.account.models import AccountInfo, RequestContext
from ai.account.store import StorageError, Store
from ai.account.store_providers.azure import AzureBlobStore
from ai.account.store_providers.filesystem import FilesystemStore
from ai.account.store_providers.s3 import S3Store
from ai.common.chat import ChatBase
from ai.common.llm_base import LLMBase
from ai.common.schema import ImageItem, MediaValue, Question, TextItem
from ai.doors import channel as node_doors
from ai.modules.task.task_control import DeploymentRef
from rocketlib.doors import NodeFiles, setNodeChannel

# ALICE: org-1, in Development and Ops; TEAM_PUB: org-1's Development publication, which she calls;
# TEAM_RUN and ORG_RUN: a team deployment's and an org deployment's runs with no caller; ALICE_RUN: her own
# deployment's run with no caller; _SaasRule: the SaaS account's door decision, which never reads the folder
from .test_channel_state_files import (
    ALICE,
    ALICE_RUN,
    ESCAPES,
    ORG_RUN,
    TEAM_PUB,
    TEAM_RUN,
    _ask,
    _control,
    _Engine,
    _SaasRule,
    _write,
)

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


# ==== A team's or the org's .tmp: only as the caller's file API reaches it =======


def _caller(user, team_perms=(), org_perms=()):
    """A caller of org-1 in Development (their one team, so their default), with these permissions there and in the org."""
    return AccountInfo(
        userId=user,
        organization={
            'id': 'org-1',
            'name': 'org-1',
            'permissions': list(org_perms),
            'teams': [{'id': 'team-dev', 'name': 'Development', 'permissions': list(team_perms)}],
        },
    )


#: Carol: a member of Development and of org-1, with neither task.store in the team nor org.admin in the org.
MEMBER = _caller('carol', team_perms=('task.data',))

#: Erin: an org admin of org-1.
ORG_ADMIN = _caller('erin', org_perms=('org.admin',))

#: Alice: a member of Development who holds task.store there.
STORER = _caller('alice', team_perms=('task.data', 'task.store'))

#: Org-1's org publication, as a caller reaches it.
ORG_PUB = _control(
    rung='org', owner_kind='org', teamId='', deployment=DeploymentRef('org-1', '=org/org-1', 'acme.monitor')
)

#: The words that reach the org's .tmp, and the words that reach Development's.
ORG_WORDS = ['@org']
TEAM_WORDS = ['@Development', '@team', '=team/team-dev']

#: The sentence a caller the file API refuses is refused with, by the scope's kind.
ORG_REFUSED = "the org's .tmp is reached only as this caller's file API reaches it (with org.admin in the org)"
TEAM_REFUSED = "the team's .tmp is reached only as this caller's file API reaches it (with task.store in the team)"


@pytest.fixture
def saas_rule(monkeypatch):
    """The server's account is the SaaS door decision: Carol and Alice live members of Development, Erin an org admin."""
    rule = _SaasRule({'carol': {'team-dev'}, 'alice': {'team-dev'}}, admins=['erin'])
    monkeypatch.setattr(ai.account, 'account', rule)
    return rule


@pytest.fixture
def uploads(files):
    """What the file API's own callers stored: the org admin under @org/.tmp, a task.store member under @Development/.tmp."""

    async def store():
        await _client(user='erin', org_perms=('org.admin',)).write('@org/.tmp/in.png', b'org upload')
        await _client(user='erin', org_perms=('org.admin',)).write('@org/.tmp/in.json', b'1')
        await _client().write('@Development/.tmp/in.png', b'team upload')
        await _client().write('@Development/.tmp/in.json', b'2')

    return store


def _reaching(word):
    """Every operation of the door that reaches a file or a listing under `word`'s .tmp, as the node names it."""
    return (
        ('fs_list_dir', {'path': word}),
        ('fs_stat', {'path': f'{word}/in.png'}),
        ('fs_open', {'path': f'{word}/in.png', 'mode': 'r'}),
        ('fs_get_json', {'path': f'{word}/in.json'}),
        ('fs_geturl', {'path': f'{word}/in.png', 'expires_in': 60}),
        ('fs_open', {'path': f'{word}/new.png', 'mode': 'w'}),
        ('fs_put_json', {'path': f'{word}/new.json', 'value': 1}),
        ('fs_create_json', {'path': f'{word}/new.json', 'value': 1}),
        ('fs_mkdir', {'path': f'{word}/sub'}),
        ('fs_rename', {'old_path': f'{word}/in.png', 'new_path': f'{word}/moved.png'}),
        ('fs_delete', {'path': f'{word}/in.png'}),
    )


@pytest.mark.parametrize(
    ('word', 'refused'), [(w, ORG_REFUSED) for w in ORG_WORDS] + [(w, TEAM_REFUSED) for w in TEAM_WORDS]
)
@pytest.mark.parametrize('pub', [TEAM_PUB, ORG_PUB], ids=['team-publication', 'org-publication'])
async def test_a_caller_the_file_api_refuses_reaches_nothing_of_that_tmp_through_a_node(
    files, saas_rule, uploads, word, refused, pub
):
    # Failing first: the door let Carol list, read, link, write and delete what the file API refuses her
    await uploads()
    before = _on_disk(files)
    engine = _Engine({'c1': (pub, MEMBER)})
    for command, arguments in _reaching(word):
        with pytest.raises(RuntimeError) as denied:
            await _ask(engine, command, correlationId='c1', **arguments, **TMP)
        assert str(denied.value) == f'{command}: {word}: {refused}'
    # The same through a door bound to the word (self.files.tmp.at(word))
    with pytest.raises(RuntimeError) as denied:
        await _ask(engine, 'fs_stat', correlationId='c1', scope=word, path='in.png', **TMP)
    assert str(denied.value) == f'fs_stat: {word}: {refused}'
    assert _on_disk(files) == before
    await node_doors.release_engine(engine)


async def test_the_file_api_refuses_the_same_caller_the_same_folders(files, uploads):
    # The rule the door now applies, as the file API itself answers it for Carol
    await uploads()
    carol = _client(user='carol', team_perms=('task.data',))
    for path in ('@org/.tmp/in.png', '@Development/.tmp/in.png', '=team/team-dev/.tmp/in.png'):
        with pytest.raises(PermissionError):
            await carol.read(path)


@pytest.mark.parametrize(
    ('caller', 'word', 'held'),
    [(ORG_ADMIN, '@org', b'org upload')] + [(STORER, word, b'team upload') for word in TEAM_WORDS],
    ids=['org-admin', 'task-store-by-name', 'task-store-default-team', 'task-store-by-id'],
)
async def test_a_caller_the_file_api_lets_reaches_that_tmp_through_a_node(
    files, saas_rule, uploads, monkeypatch, caller, word, held
):
    import jwt

    monkeypatch.setenv('RR_BASE_URL', 'https://rr.example')
    monkeypatch.setenv('RR_SIGNING_KEY', 'test-signing-key-of-thirty-two-bytes')
    await uploads()
    engine = _Engine({'c1': (TEAM_PUB, caller)})
    listed = (await _ask(engine, 'fs_list_dir', correlationId='c1', path=word, **TMP))[0]
    assert sorted(entry['name'] for entry in listed['entries']) == ['in.json', 'in.png']
    assert await _read(engine, 'c1', f'{word}/in.png', **TMP) == held
    url = (await _ask(engine, 'fs_geturl', correlationId='c1', path=f'{word}/in.png', expires_in=60, **TMP))[0]['url']
    claim = jwt.decode(url.split('token=', 1)[1], 'test-signing-key-of-thirty-two-bytes', algorithms=['HS256'])
    space = 'orgs/org-1' if word == '@org' else 'teams/team-dev'
    assert claim['path'].replace('\\', '/') == f'{space}/files/.tmp/in.png'
    await node_doors.release_engine(engine)


@pytest.mark.parametrize('pub', [TEAM_PUB, ORG_PUB], ids=['team-publication', 'org-publication'])
async def test_a_published_pipelines_media_goes_back_to_its_caller_whatever_the_callers_permissions(
    files, saas_rule, monkeypatch, pub
):
    # The media router (node.files.tmp) and the Return node (self.files.tmp) store through the unscoped .tmp door:
    # for a call of a team's or the org's publication that is the caller's own .tmp, which asks for no permission
    monkeypatch.setenv('RR_BASE_URL', 'https://rr.example')
    monkeypatch.setenv('RR_SIGNING_KEY', 'test-signing-key-of-thirty-two-bytes')
    engine = _Engine({'c1': (pub, MEMBER)})
    loop = asyncio.get_running_loop()

    def send(command, arguments, payload):
        return asyncio.run_coroutine_threadsafe(_ask(engine, command, payload, **arguments), loop).result()

    def node_work():
        door = NodeFiles('c1').tmp
        handle = door.open_write('2026-12/answer.png')
        door.write_chunk(handle, b'generated')
        door.close_write(handle)
        return door.stat('2026-12/answer.png')['size'], door.get_url('2026-12/answer.png', expires_in=3600)

    setNodeChannel(send)
    try:
        size, url = await asyncio.to_thread(node_work)
    finally:
        setNodeChannel(None)
    assert size == len(b'generated') and url.startswith('https://rr.example/task/fetch?token=')
    assert _on_disk(files) == ['users/carol/files/.tmp/2026-12/answer.png']
    assert await _client(user='carol', team_perms=('task.data',)).read('.tmp/2026-12/answer.png') == b'generated'
    # @me is the same folder
    assert (await _ask(engine, 'fs_stat', correlationId='c1', path='@me/2026-12/answer.png', **TMP))[0]['size'] == 9
    await node_doors.release_engine(engine)


@pytest.mark.parametrize(
    ('run', 'reached'),
    [
        (TEAM_RUN, ['orgs/org-1/files/.tmp/out.png', 'teams/team-dev/files/.tmp/out.png']),
        (ORG_RUN, ['orgs/org-1/files/.tmp/out.png']),
        (ALICE_RUN, ['orgs/org-1/files/.tmp/out.png', 'users/alice/files/.tmp/out.png']),
    ],
    ids=['team-deployment', 'org-deployment', 'persons-deployment'],
)
async def test_a_run_with_no_caller_keeps_its_rungs_reach(files, saas_rule, run, reached):
    # No caller, no file API session to judge by: the rung's own .tmp and @org, as the account decides them
    engine = _Engine({'': (run, None)})
    await _write(engine, '', 'out.png', b'own', **TMP)
    await _write(engine, '', '@org/out.png', b'org', **TMP)
    assert await _read(engine, '', '@org/out.png', **TMP) == b'org'
    assert _on_disk(files) == reached
    await node_doors.release_engine(engine)


# ==== A model node's media input, from a question ================================


class _Chat(ChatBase):
    """A driver whose model takes images; it answers 'Seen.' and keeps every request it was asked to send."""

    def __init__(self):
        """A driver of the test model, nothing sent yet."""
        super().__init__('test', {'model': 'test-model'}, {})
        self.sent = []

    def reply_items(self, question, system, messages, on_chunk, on_reasoning_chunk):
        """Keep the request and answer it."""
        self.sent.append(messages)
        return [TextItem(value='Seen.')], 'end_turn'


class _Inner:
    """The instance a node writes its answers to."""

    def __init__(self):
        """Nothing written yet."""
        self.written = []

    def writeAnswers(self, answer):
        """Keep the answer."""
        self.written.append(answer)

    def sendSSE(self, *args, **kwargs):
        """No status is kept."""


async def _ask_model(engine, path):
    """Ask a model node in binding c1 about the image at `path`; its .tmp is the real door. Returns the answer and chat."""
    chat = _Chat()
    attributes = {
        'IGlobal': type('G', (), {'_chat': chat})(),
        'settings': {'model': 'test-model', 'mediaInput': ['image']},
        'files': NodeFiles('c1'),
    }
    cls = type('Node', (LLMBase,), attributes)
    node = cls.__new__(cls)
    node.instance = _Inner()
    question = Question()
    question.addQuestion('What is it?')
    question.addItem(ImageItem(value=MediaValue(mimeType='image/png', path=path)))
    loop = asyncio.get_running_loop()

    def send(command, arguments, payload):
        return asyncio.run_coroutine_threadsafe(_ask(engine, command, payload, **arguments), loop).result()

    setNodeChannel(send)
    try:
        await asyncio.to_thread(node.writeQuestions, question)
    finally:
        setNodeChannel(None)
    (answer,) = node.instance.written
    return answer, chat


@pytest.mark.parametrize(
    ('path', 'refused'),
    [
        ('@org/.tmp/in.png', ORG_REFUSED),
        ('@Development/.tmp/in.png', TEAM_REFUSED),
        ('@team/.tmp/in.png', TEAM_REFUSED),
        ('=team/team-dev/.tmp/in.png', TEAM_REFUSED),
    ],
)
async def test_a_question_naming_a_tmp_the_file_api_refuses_its_caller_is_answered_with_the_refusal(
    files, saas_rule, uploads, path, refused
):
    # Failing first: the model node read the org's or the team's upload into Carol's question
    await uploads()
    engine = _Engine({'c1': (TEAM_PUB, MEMBER)})
    answer, chat = await _ask_model(engine, path)
    assert chat.sent == [] and answer.error is not None
    assert answer.error.code == 'invalid_request'
    assert f"the image item '{path}' cannot be read" in answer.error.message and refused in answer.error.message
    await node_doors.release_engine(engine)


async def test_a_question_naming_the_orgs_tmp_inside_the_callers_own_is_not_read(files, saas_rule, uploads):
    # .tmp/@org/<name> names @org on the door: refused, never read into the question
    await uploads()
    engine = _Engine({'c1': (TEAM_PUB, MEMBER)})
    answer, chat = await _ask_model(engine, '.tmp/@org/in.png')
    assert chat.sent == [] and answer.error is not None
    assert answer.error.code == 'invalid_request' and 'cannot be read' in answer.error.message
    await node_doors.release_engine(engine)


@pytest.mark.parametrize(
    ('caller', 'path'),
    [(ORG_ADMIN, '@org/.tmp/in.png'), (STORER, '@Development/.tmp/in.png'), (MEMBER, '.tmp/mine.png')],
    ids=['org-admin', 'task-store', 'own'],
)
async def test_a_question_naming_a_tmp_the_file_api_lets_its_caller_is_read(files, saas_rule, uploads, caller, path):
    await uploads()
    await _client(user='carol', team_perms=('task.data',)).write('.tmp/mine.png', b'mine')
    engine = _Engine({'c1': (TEAM_PUB, caller)})
    answer, chat = await _ask_model(engine, path)
    assert answer.error is None and answer.getText() == 'Seen.'
    assert len(chat.sent) == 1
    await node_doors.release_engine(engine)


# ==== A key limited to endpoints: only the media of its own request ==============

#: Alice's key limited to one endpoint, as the server records its holder: Alice, with the key's endpoints.
KEYED = AccountInfo(
    userId='alice',
    organization={
        'id': 'org-1',
        'name': 'org-1',
        'permissions': [],
        'teams': [{'id': 'team-dev', 'name': 'Development', 'permissions': ['task.data']}],
    },
    endpoints=['acme.monitor.webhook'],
)

#: The sentence such a caller is refused with, after the command.
SAME_REQUEST_ONLY = (
    'a key limited to endpoints can name in .tmp only the media sent or made in the same request: '
    'send the file with the question'
)


@pytest.fixture
def opened(monkeypatch):
    """Every .tmp store the door built, by its owner: a refusal made before the store is reached builds none."""
    built = []
    real = Store.node_tmp_file_store

    def spy(owner, conn_id):
        built.append(owner)
        return real(owner, conn_id)

    monkeypatch.setattr(Store, 'node_tmp_file_store', staticmethod(spy))
    return built


def _naming(path):
    """Every operation of the door that names an existing file or a folder of .tmp by `path`."""
    return (
        ('fs_stat', {'path': path}),
        ('fs_open', {'path': path, 'mode': 'r'}),
        ('fs_get_json', {'path': path}),
        ('fs_geturl', {'path': path, 'expires_in': 60}),
        ('fs_delete', {'path': path}),
        ('fs_rename', {'old_path': path, 'new_path': 'taken.png'}),
        ('fs_list_dir', {'path': ''}),
    )


@pytest.mark.parametrize('path', ['owner.png', '@me/owner.png', 'nothing-here.png'], ids=['owner', 'me', 'absent'])
async def test_a_keyed_caller_names_none_of_the_owners_tmp_and_the_store_is_never_reached(files, opened, path):
    # Failing first: Alice's endpoint key read, linked and deleted what Alice herself stored in her .tmp
    await _client().write('.tmp/owner.png', b'private')
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    for command, arguments in _naming(path):
        with pytest.raises(RuntimeError) as denied:
            await _ask(engine, command, correlationId='c1', **arguments, **TMP)
        # The same sentence whether the file is there or not: no answer tells what the owner holds
        assert str(denied.value) == f'{command}: {SAME_REQUEST_ONLY}'
    assert opened == [] and _on_disk(files) == ['users/alice/files/.tmp/owner.png']
    await node_doors.release_engine(engine)


async def test_a_keyed_caller_names_none_of_what_another_request_of_the_same_key_stored(files):
    # Failing first: the key's second request read the file its first request stored
    engine = _Engine({'c1': (TEAM_PUB, KEYED), 'c2': (TEAM_PUB, KEYED)})
    await _write(engine, 'c1', 'first.png', b'first', **TMP)
    with pytest.raises(RuntimeError) as denied:
        await _ask(engine, 'fs_stat', correlationId='c2', path='first.png', **TMP)
    assert str(denied.value) == f'fs_stat: {SAME_REQUEST_ONLY}'
    await node_doors.release_engine(engine)


async def test_a_keyed_callers_request_names_the_media_it_made(files, monkeypatch):
    # What a media node or a Return node stores (a fresh name, committed) is read, stat'd, linked and renamed onto
    # another file of its own in the same request
    monkeypatch.setenv('RR_BASE_URL', 'https://rr.example')
    monkeypatch.setenv('RR_SIGNING_KEY', 'test-signing-key-of-thirty-two-bytes')
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    await _write(engine, 'c1', '2026-12/made.png', b'made', **TMP)
    assert await _read(engine, 'c1', '2026-12/made.png', **TMP) == b'made'
    assert (await _ask(engine, 'fs_stat', correlationId='c1', path='@me/2026-12/made.png', **TMP))[0]['size'] == 4
    url = (await _ask(engine, 'fs_geturl', correlationId='c1', path='2026-12/made.png', expires_in=60, **TMP))[0]
    assert url['url'].startswith('https://rr.example/task/fetch?token=')
    await _write(engine, 'c1', 'kept.png', b'first', **TMP)
    await _ask(
        engine, 'fs_rename', correlationId='c1', old_path='2026-12/made.png', new_path='kept.png', overwrite=True, **TMP
    )
    assert await _read(engine, 'c1', 'kept.png', **TMP) == b'made'
    await _ask(engine, 'fs_put_json', correlationId='c1', path='run.json', value={'n': 1}, **TMP)
    assert (await _ask(engine, 'fs_get_json', correlationId='c1', path='run.json', **TMP))[0] == {'value': {'n': 1}}
    assert (await _ask(engine, 'fs_create_json', correlationId='c1', path='once.json', value=1, **TMP))[0] == {
        'created': True
    }
    # Its own file again: created answers as for any caller
    assert (await _ask(engine, 'fs_create_json', correlationId='c1', path='once.json', value=2, **TMP))[0] == {
        'created': False
    }
    # Stored where every file of the owner's is: nothing moves, and the owner reads it
    assert _stored(files) == [
        'users/alice/files/.tmp/kept.png',
        'users/alice/files/.tmp/once.json',
        'users/alice/files/.tmp/run.json',
    ]
    assert await _client().read('.tmp/kept.png') == b'made'
    await node_doors.release_engine(engine)


@pytest.mark.parametrize('end', ['binding', 'engine'])
async def test_a_keyed_requests_record_is_dropped_when_it_ends(files, end):
    # The stand-in engine keeps c1 live after the release (production drops the binding first, end_binding, and the
    # door then refuses as ended): what this shows is only that the record of what c1 wrote is dropped
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    await _write(engine, 'c1', 'kept.png', b'made', **TMP)
    if end == 'binding':
        await node_doors.release_binding(engine, 'c1')
    else:
        await node_doors.release_engine(engine)
    with pytest.raises(RuntimeError) as denied:
        await _ask(engine, 'fs_stat', correlationId='c1', path='kept.png', **TMP)
    assert str(denied.value) == f'fs_stat: {SAME_REQUEST_ONLY}'
    await node_doors.release_engine(engine)


# ---- A write gives a keyed request nothing of the owner's ------------------------


def _stored(files):
    """Every file stored under a person's, a team's or an org's tree; the filesystem store's own locks are not."""
    return [path for path in _on_disk(files) if path.startswith(('users/', 'teams/', 'orgs/'))]


async def _refused(engine, command, **arguments):
    """Ask in binding c1 and return the refusal's text, failing when the door answers instead."""
    with pytest.raises(RuntimeError) as denied:
        await _ask(engine, command, correlationId='c1', **arguments, **TMP)
    return str(denied.value)


async def _owners_file_is_unread_and_unchanged(engine, files):
    """The owner's file cannot be read by the request, and still holds its bytes."""
    for command, arguments in (('fs_open', {'path': 'owner.png', 'mode': 'r'}), ('fs_stat', {'path': 'owner.png'})):
        assert await _refused(engine, command, **arguments) == f'{command}: {SAME_REQUEST_ONLY}'
    assert await _client().read('.tmp/owner.png') == b'private'


@pytest.fixture
def owner_file(files):
    """The owner's own file, stored with the file API: ``.tmp/owner.png``."""

    async def store():
        await _client().write('.tmp/owner.png', b'private')

    return store


async def test_create_json_onto_the_owners_file_is_refused_and_grants_no_read(files, owner_file):
    # Failing first: created:false, and then fs_open read the owner's bytes
    await owner_file()
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    said = await _refused(engine, 'fs_create_json', path='owner.png', value=1)
    assert said == f'fs_create_json: {SAME_REQUEST_ONLY}'
    await _owners_file_is_unread_and_unchanged(engine, files)
    await node_doors.release_engine(engine)


async def test_a_write_onto_the_owners_file_is_refused_and_the_file_is_unchanged(files, owner_file):
    # Failing first: open w then close replaced the owner's file, and the request then read it
    await owner_file()
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    assert await _refused(engine, 'fs_open', path='owner.png', mode='w') == f'fs_open: {SAME_REQUEST_ONLY}'
    assert await _refused(engine, 'fs_put_json', path='owner.png', value=1) == f'fs_put_json: {SAME_REQUEST_ONLY}'
    await _owners_file_is_unread_and_unchanged(engine, files)
    await node_doors.release_engine(engine)


async def test_a_discarded_write_grants_no_read_and_leaves_nothing(files):
    # Failing first: the path was the request's own from the open, so after the discard it could be named
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    handle = (await _ask(engine, 'fs_open', correlationId='c1', path='new.png', mode='w', **TMP))[0]['handle']
    await _ask(engine, 'fs_write', b'half', correlationId='c1', handle=handle, **TMP)
    # Not the request's own while its write is open: only a committed write makes it so
    assert await _refused(engine, 'fs_stat', path='new.png') == f'fs_stat: {SAME_REQUEST_ONLY}'
    await _ask(engine, 'fs_discard', correlationId='c1', handle=handle, **TMP)
    assert await _refused(engine, 'fs_stat', path='new.png') == f'fs_stat: {SAME_REQUEST_ONLY}'
    assert _stored(files) == []
    await node_doors.release_engine(engine)


@pytest.mark.parametrize('end', ['binding', 'engine'])
async def test_a_write_left_open_at_the_requests_end_leaves_nothing(files, end):
    # The binding (or the engine) ends with the write still open: it is discarded and its name was never the
    # request's, so the claim's placeholder goes too
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    handle = (await _ask(engine, 'fs_open', correlationId='c1', path='new.png', mode='w', **TMP))[0]['handle']
    await _ask(engine, 'fs_write', b'half', correlationId='c1', handle=handle, **TMP)
    if end == 'binding':
        await node_doors.release_binding(engine, 'c1')
    else:
        await node_doors.release_engine(engine)
    assert _stored(files) == []
    await node_doors.release_engine(engine)


#: How a store's delete fails: the store's own error, or S3's transport error as its delete re-raises it once its
#: retries run out (botocore's, raw: no StorageError around it)
_DELETE_FAILURES = ('store', 's3-transport')


def _delete_failure(kind):
    """The error a refused delete raises, of ``kind`` (``_DELETE_FAILURES``)."""
    if kind == 'store':
        return StorageError('the disk refused')
    return EndpointConnectionError(endpoint_url=f'https://{BUCKET}.s3.amazonaws.com/p/users/alice/files/.tmp/x.png')


async def _end(engine, end):
    """End binding c1, or the engine; what escaped the end, as text ('' when nothing did)."""
    try:
        if end == 'binding':
            await node_doors.release_binding(engine, 'c1')
        else:
            await node_doors.release_engine(engine)
    except (StorageError, BotoCoreError) as escaped:
        return f'{type(escaped).__name__}: {escaped}'
    return ''


@pytest.mark.parametrize('failure', _DELETE_FAILURES)
@pytest.mark.parametrize('end', ['binding', 'engine'])
async def test_a_claim_that_cannot_be_removed_leaves_the_others_removed(files, monkeypatch, end, failure):
    # Failing first: the first claim whose removal failed stopped the end, and every later claim stayed
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    for name in ('stuck.png', 'second.png', 'third.png'):
        await _ask(engine, 'fs_open', correlationId='c1', path=name, mode='w', **TMP)
    backend = files._store
    real = backend.delete_file

    async def refusing(filename, expected_version=None):
        if filename.endswith('/stuck.png'):
            raise _delete_failure(failure)
        return await real(filename, expected_version=expected_version)

    monkeypatch.setattr(backend, 'delete_file', refusing)
    escaped = await _end(engine, end)
    # The one that failed stays (nothing in the server holds it any more); every other goes, the binding's handle
    # owner is forgotten as at any end, and nothing escapes the end
    assert _stored(files) == ['users/alice/files/.tmp/stuck.png']
    assert engine.engine_id not in node_doors._engine_conns
    assert escaped == ''
    await node_doors.release_engine(engine)


@pytest.mark.parametrize('failure', _DELETE_FAILURES)
async def test_a_claim_a_discard_could_not_remove_goes_at_the_requests_end(files, monkeypatch, failure):
    # Failing first: the discard answered the store's error and dropped the claim, so nothing removed it later
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    handle = (await _ask(engine, 'fs_open', correlationId='c1', path='new.png', mode='w', **TMP))[0]['handle']
    backend = files._store
    real = backend.delete_file
    refused = []

    async def refusing_once(filename, expected_version=None):
        if not refused:
            refused.append(filename)
            raise _delete_failure(failure)
        return await real(filename, expected_version=expected_version)

    monkeypatch.setattr(backend, 'delete_file', refusing_once)
    # The discard itself is done, and says so: the placeholder is the door's to remove, at the binding's end
    try:
        answered = (await _ask(engine, 'fs_discard', correlationId='c1', handle=handle, **TMP))[0]
    except RuntimeError as refusal:
        answered = str(refusal)
    assert answered == {}
    assert _stored(files) == ['users/alice/files/.tmp/new.png']
    assert await _end(engine, 'binding') == ''
    assert _stored(files) == []
    await node_doors.release_engine(engine)


async def test_a_claimed_write_whose_commit_fails_leaves_nothing_and_is_not_the_requests(files, monkeypatch):
    # Failing first: the failed close left the claim's placeholder in the owner's .tmp for good
    backend = files._store

    async def failing(filename, context):
        await backend.discard_write(filename, context)
        raise StorageError('the commit failed')

    monkeypatch.setattr(backend, 'close_write', failing)
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    handle = (await _ask(engine, 'fs_open', correlationId='c1', path='new.png', mode='w', **TMP))[0]['handle']
    await _ask(engine, 'fs_write', b'half', correlationId='c1', handle=handle, **TMP)
    said = await _refused(engine, 'fs_close', handle=handle, mode='w')
    assert said == 'fs_close: Close failed after 4 bytes; file state indeterminate: the commit failed'
    assert _stored(files) == []
    assert await _refused(engine, 'fs_stat', path='new.png') == f'fs_stat: {SAME_REQUEST_ONLY}'
    await node_doors.release_engine(engine)


async def test_a_claim_is_removed_when_the_binding_ends_during_the_open(files, monkeypatch):
    # The binding ends while the backend opens the write: the open is refused, and the claimed name goes
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    backend = files._store
    real = backend.open_write

    async def ending(filename):
        await node_doors.release_binding(engine, 'c1')
        return await real(filename)

    monkeypatch.setattr(backend, 'open_write', ending)
    said = await _refused(engine, 'fs_open', path='new.png', mode='w')
    assert said == 'fs_open: the call this open belongs to has ended, and its file is not kept open'
    assert _stored(files) == []
    await node_doors.release_engine(engine)


async def test_an_open_cancelled_while_it_closes_for_an_ended_call_leaves_nothing(files, monkeypatch):
    # Failing first: the binding ended during the open, and the cancel (the channel's deadline) came while the
    # open closed the handle it had made: the claim's placeholder stayed, in no record. The handles are closed
    # before the cancel comes, as close_all_handles finishes its teardown whatever happens
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    backend = files._store
    real_open, real_close = backend.open_write, files.close_all_handles
    ended, closed, go_on = [], asyncio.Event(), asyncio.Event()

    async def ending(filename):
        await node_doors.release_binding(engine, 'c1')
        ended.append(filename)
        return await real_open(filename)

    async def closing(connection_id, *, discard=False):
        await real_close(connection_id, discard=discard)
        if ended:
            closed.set()
            await go_on.wait()

    monkeypatch.setattr(backend, 'open_write', ending)
    monkeypatch.setattr(files, 'close_all_handles', closing)
    opening = asyncio.ensure_future(_ask(engine, 'fs_open', correlationId='c1', path='new.png', mode='w', **TMP))
    await closed.wait()
    opening.cancel()
    go_on.set()
    with pytest.raises(asyncio.CancelledError):
        await opening
    assert _stored(files) == []
    await node_doors.release_engine(engine)


async def test_an_open_cancelled_while_its_claim_lands_leaves_nothing(files, monkeypatch):
    # Failing first: the create landed and the cancel (the channel's deadline) left its placeholder in the owner's
    # .tmp, a name no one could read or claim again. The backend's create here has landed and not yet answered when
    # the cancel comes, as the filesystem store's worker thread does
    backend = files._store
    real = backend.write_bytes_if_absent
    landed, answer = asyncio.Event(), asyncio.Event()

    async def slow(filename, data):
        created = await real(filename, data)
        landed.set()
        await answer.wait()
        return created

    monkeypatch.setattr(backend, 'write_bytes_if_absent', slow)
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    opening = asyncio.ensure_future(_ask(engine, 'fs_open', correlationId='c1', path='new.png', mode='w', **TMP))
    await landed.wait()
    assert _stored(files) == ['users/alice/files/.tmp/new.png']
    opening.cancel()
    answer.set()
    with pytest.raises(asyncio.CancelledError):
        await opening
    assert _stored(files) == []
    await node_doors.release_engine(engine)


async def test_two_requests_claiming_one_name_at_once_get_one_write_and_the_sentence(files, monkeypatch):
    # Both creates reach the backend before either answers: the backend's exclusive create decides, one request
    # writes the file, and the other is told the one sentence and reads nothing of it
    backend = files._store
    real = backend.write_bytes_if_absent
    entered, both = [], asyncio.Event()

    async def together(filename, data):
        entered.append(filename)
        if len(entered) == 2:
            both.set()
        await both.wait()
        return await real(filename, data)

    monkeypatch.setattr(backend, 'write_bytes_if_absent', together)
    engine = _Engine({'c1': (TEAM_PUB, KEYED), 'c2': (TEAM_PUB, KEYED)})
    answers = await asyncio.gather(
        *(_ask(engine, 'fs_open', correlationId=cid, path='same.png', mode='w', **TMP) for cid in ('c1', 'c2')),
        return_exceptions=True,
    )
    won = [cid for cid, answer in zip(('c1', 'c2'), answers) if not isinstance(answer, BaseException)]
    lost = [str(answer) for answer in answers if isinstance(answer, BaseException)]
    assert len(entered) == 2 and len(won) == 1 and lost == [f'fs_open: {SAME_REQUEST_ONLY}']
    (winner,) = won
    loser = 'c2' if winner == 'c1' else 'c1'
    handle = answers[('c1', 'c2').index(winner)][0]['handle']
    await _ask(engine, 'fs_write', b'won', correlationId=winner, handle=handle, **TMP)
    await _ask(engine, 'fs_close', correlationId=winner, handle=handle, mode='w', **TMP)
    assert await _read(engine, winner, 'same.png', **TMP) == b'won'
    with pytest.raises(RuntimeError) as denied:
        await _ask(engine, 'fs_open', correlationId=loser, path='same.png', mode='r', **TMP)
    assert str(denied.value) == f'fs_open: {SAME_REQUEST_ONLY}'
    await node_doors.release_engine(engine)


@pytest.mark.parametrize('command', ['fs_open', 'fs_put_json', 'fs_create_json'])
@pytest.mark.parametrize('name', ['owner.png/x', 'busy.png'], ids=['child-of-a-file', 'being-written'])
async def test_a_keyed_write_at_a_name_it_cannot_take_answers_the_one_sentence(files, owner_file, command, name):
    # Failing first: a name inside the owner's file answered the store's own error, naming the server's disk; a name
    # someone was writing answered "File already open for writing": each told what the owner holds
    await owner_file()
    writing = _client()
    open_handle = await writing.open_write('.tmp/busy.png')
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    arguments = {'mode': 'w'} if command == 'fs_open' else {'value': 1}
    try:
        assert await _refused(engine, command, path=name, **arguments) == f'{command}: {SAME_REQUEST_ONLY}'
    finally:
        await writing.discard_write(open_handle)
    assert _stored(files) == ['users/alice/files/.tmp/owner.png']
    await _owners_file_is_unread_and_unchanged(engine, files)
    await node_doors.release_engine(engine)


@pytest.mark.parametrize('away', ['fs_delete', 'fs_rename'])
async def test_a_name_the_request_deleted_or_renamed_away_is_not_its_own_any_more(files, away):
    # Failing first: the request read what the owner later wrote at a name it had deleted, or renamed away
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    await _write(engine, 'c1', 'a.png', b'mine', **TMP)
    if away == 'fs_delete':
        await _ask(engine, 'fs_delete', correlationId='c1', path='a.png', **TMP)
    else:
        await _write(engine, 'c1', 'b.png', b'old', **TMP)
        await _ask(engine, 'fs_rename', correlationId='c1', old_path='a.png', new_path='b.png', overwrite=True, **TMP)
        assert await _read(engine, 'c1', 'b.png', **TMP) == b'mine'
    await _client().write('.tmp/a.png', b'private')
    for command, arguments in (('fs_stat', {'path': 'a.png'}), ('fs_open', {'path': 'a.png', 'mode': 'r'})):
        assert await _refused(engine, command, **arguments) == f'{command}: {SAME_REQUEST_ONLY}'
    assert await _client().read('.tmp/a.png') == b'private'
    await node_doors.release_engine(engine)


async def test_put_json_with_no_value_onto_the_owners_file_grants_no_read(files, owner_file):
    # Failing first: the refused write had already made the path the request's own
    await owner_file()
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    assert await _refused(engine, 'fs_put_json', path='owner.png') == 'fs_put_json: requires a "value"'
    await _owners_file_is_unread_and_unchanged(engine, files)
    await node_doors.release_engine(engine)


async def test_mkdir_is_refused_and_grants_no_read(files, owner_file):
    # Failing first: mkdir wrote owner.png/.dirmarker and made owner.png the request's own
    await owner_file()
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    for path in ('owner.png', 'sub'):
        assert await _refused(engine, 'fs_mkdir', path=path) == f'fs_mkdir: {SAME_REQUEST_ONLY}'
    await _owners_file_is_unread_and_unchanged(engine, files)
    assert _on_disk(files) == ['users/alice/files/.tmp/owner.png']
    await node_doors.release_engine(engine)


@pytest.mark.parametrize('overwrite', [False, True], ids=['refused-by-the-store', 'overwrite'])
async def test_a_rename_onto_a_name_not_its_own_is_refused_and_grants_no_read(files, owner_file, overwrite):
    # Failing first: the store refused the rename (or replaced the owner's file), and owner.png was the request's own
    await owner_file()
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    await _write(engine, 'c1', 'mine.png', b'mine', **TMP)
    for new_path in ('owner.png', 'elsewhere.png'):
        said = await _refused(engine, 'fs_rename', old_path='mine.png', new_path=new_path, overwrite=overwrite)
        assert said == f'fs_rename: {SAME_REQUEST_ONLY}'
    await _owners_file_is_unread_and_unchanged(engine, files)
    assert await _read(engine, 'c1', 'mine.png', **TMP) == b'mine'
    await node_doors.release_engine(engine)


@pytest.mark.parametrize('command', ['fs_create_json', 'fs_put_json', 'fs_open'])
async def test_a_write_onto_a_name_not_its_own_answers_as_a_read_of_it(files, owner_file, command):
    # Failing first: create_json answered created:false for the owner's file, an answer no read gives
    await owner_file()
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    arguments = {'mode': 'w'} if command == 'fs_open' else {'value': 1}
    written = await _refused(engine, command, path='owner.png', **arguments)
    read = await _refused(engine, 'fs_stat', path='owner.png')
    assert written.split(': ', 1)[1] == read.split(': ', 1)[1] == SAME_REQUEST_ONLY
    await node_doors.release_engine(engine)


async def test_an_owner_with_no_endpoint_limit_names_any_file_of_their_tmp(files):
    await _client().write('.tmp/owner.png', b'private')
    engine = _Engine({'c1': (TEAM_PUB, ALICE)})
    assert await _read(engine, 'c1', 'owner.png', **TMP) == b'private'
    listed = (await _ask(engine, 'fs_list_dir', correlationId='c1', **TMP))[0]
    assert [entry['name'] for entry in listed['entries']] == ['owner.png']
    await node_doors.release_engine(engine)


async def test_a_keyed_caller_is_held_to_the_org_and_team_rule_too(files, saas_rule, uploads):
    await uploads()
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    with pytest.raises(RuntimeError) as denied:
        await _ask(engine, 'fs_stat', correlationId='c1', path='@org/in.png', **TMP)
    assert str(denied.value) == f'fs_stat: @org: {ORG_REFUSED}'
    await node_doors.release_engine(engine)


async def _store_inline(engine, cid, question):
    """Store a question's inline media as the questions lane does (``question_of``), through the real dispatch."""
    from ai.modules.data.question_media import question_of

    loop = asyncio.get_running_loop()

    def send(command, arguments, payload):
        return asyncio.run_coroutine_threadsafe(_ask(engine, command, payload, **arguments), loop).result()

    setNodeChannel(send)
    try:
        return await asyncio.to_thread(
            question_of, question.model_dump_json().encode(), {'correlationId': cid, 'userId': 'alice'}
        )
    finally:
        setNodeChannel(None)


async def test_a_keyed_callers_inline_image_is_stored_and_read_by_the_model_in_its_request(files):
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    sent = Question()
    sent.addQuestion('What is it?')
    sent.addItem(ImageItem(value=MediaValue(mimeType='image/png', data='iVBORw0KGgo=')))

    stored = await _store_inline(engine, 'c1', sent)

    (item,) = stored.items
    assert item.value.data is None and item.value.path.startswith('.tmp/')
    answer, chat = await _ask_model(engine, item.value.path)
    assert answer.error is None and answer.getText() == 'Seen.' and len(chat.sent) == 1
    await node_doors.release_engine(engine)


async def test_media_a_keyed_callers_run_made_is_read_by_a_later_node_of_that_run(files):
    # A media node stores its output through the unscoped .tmp door (the media router), and the model node after it
    # in the same run reads it by the path it was given
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    await _write(engine, 'c1', '2026-12/made.png', b'\x89PNG', **TMP)
    answer, chat = await _ask_model(engine, '.tmp/2026-12/made.png')
    assert answer.error is None and answer.getText() == 'Seen.' and len(chat.sent) == 1
    await node_doors.release_engine(engine)


@pytest.mark.parametrize('path', ['.tmp/owner.png', '@me/.tmp/owner.png', '.tmp/nothing-here.png'])
async def test_a_keyed_callers_question_naming_the_owners_tmp_is_answered_with_the_refusal(files, opened, path):
    # Failing first: the model node read Alice's own file into the key holder's question
    await _client().write('.tmp/owner.png', b'private')
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    answer, chat = await _ask_model(engine, path)
    assert chat.sent == [] and answer.error is not None and opened == []
    assert answer.error.code == 'invalid_request'
    assert f"the image item '{path}' cannot be read" in answer.error.message
    assert SAME_REQUEST_ONLY in answer.error.message
    await node_doors.release_engine(engine)


# ==== A store's failure names the node's path, never the server's ================

#: Requests the store refuses or fails on, each with the words its refusal begins with: the node's own path, then
#: (for a failure of the server's file system) the system's reason, or the missing file
_FAILING = (
    ('fs_open', {'path': 'file.png/x', 'mode': 'w'}, 'fs_open: file.png/x: '),
    ('fs_put_json', {'path': 'file.png/x', 'value': 1}, 'fs_put_json: file.png/x: '),
    ('fs_create_json', {'path': 'file.png/x', 'value': 1}, 'fs_create_json: file.png/x: '),
    ('fs_mkdir', {'path': 'file.png/sub'}, 'fs_mkdir: file.png/sub: '),
    ('fs_rename', {'old_path': 'mine.png', 'new_path': 'file.png/x'}, 'fs_rename: mine.png to file.png/x: '),
    ('fs_delete', {'path': 'dir'}, 'fs_delete: dir: '),
    ('fs_delete', {'path': 'absent.png'}, 'fs_delete: File not found: absent.png'),
    ('fs_open', {'path': 'absent.png', 'mode': 'r'}, 'fs_open: File not found: absent.png'),
    ('fs_get_json', {'path': 'absent.json'}, 'fs_get_json: File not found: absent.json'),
    ('fs_rename', {'old_path': 'absent.png', 'new_path': 'b.png'}, 'fs_rename: File not found: absent.png'),
)


@pytest.mark.parametrize('folder', ['.node-storage', '.tmp'])
async def test_a_store_failure_names_the_nodes_path_and_never_the_servers(files, folder):
    # Failing first: the store's own error came back whole, naming the file's key in the store (users/alice/...)
    # and, for a failure of the file system, its path on the server's disk
    extra = TMP if folder == '.tmp' else {}
    engine = _Engine({'c1': (TEAM_PUB, ALICE)})
    for path in ('file.png', 'mine.png', 'dir/inner.png'):
        await _write(engine, 'c1', path, b'x', **extra)
    for command, arguments, begins in _FAILING:
        with pytest.raises(RuntimeError) as failed:
            await _ask(engine, command, correlationId='c1', **arguments, **extra)
        said = str(failed.value)
        assert said.startswith(begins), said
        assert 'users/' not in said and 'users\\' not in said and files.disk.name not in said, said
        if 'File not found' in begins:
            assert said == begins
        else:
            # The system's reason follows, in its own words and with no path
            assert len(said) > len(begins), said
    await node_doors.release_engine(engine)


# ---- The cloud stores: the provider's code, never its text -------------------------

#: The bucket, the storage account and the container of the cloud stores below: none may reach a node
BUCKET, ACCOUNT, CONTAINER = 'secret-bucket', 'secretacct', 'secret-container'


class _S3Refusing:
    """An S3 client every call of which S3 refuses, as botocore raises it: AccessDenied, its message naming the ARN."""

    def __getattr__(self, operation):
        def refuse(*args, **kwargs):
            key = kwargs.get('Key', '')
            raise ClientError(
                {
                    'Error': {'Code': 'AccessDenied', 'Message': f'not authorized on arn:aws:s3:::{BUCKET}/{key}'},
                    'ResponseMetadata': {'HTTPStatusCode': 403},
                },
                operation,
            )

        return refuse


class _AzureRefusing:
    """An Azure blob service whose every blob request fails with ``error`` (made per request from the blob's URL)."""

    def __init__(self, error):
        self._error = error

    def get_blob_client(self, container, blob):
        error = self._error

        class _Blob:
            def __getattr__(self, operation):
                def refuse(*args, **kwargs):
                    raise error(f'https://{ACCOUNT}.blob.core.windows.net/{container}/{blob}')

                return refuse

        return _Blob()


def _azure_denied(url):
    """An authorization failure as azure-storage-blob raises it: the SDK's error, its code set after it is made."""
    error = HttpResponseError(message=f'This request is not authorized to perform this operation. {url}')
    error.error_code = 'AuthorizationPermissionMismatch'
    return error


def _azure_lost(url):
    """A transport failure as azure-core raises it: no answer came back, the host in its text."""
    return ServiceResponseError(f"HTTPSConnectionPool(host='{ACCOUNT}.blob.core.windows.net', port=443): {url}")


def _cloud(kind):
    """The cloud store ``kind`` names, with a client that fails every request; and the reason a node is told."""
    if kind == 's3-denied':
        s3 = S3Store(f's3://{BUCKET}/p')
        s3._s3_client = _S3Refusing()
        return Store(s3), 'AccessDenied'
    azure = AzureBlobStore(
        f'azureblob://{CONTAINER}/p', f'{{"connection_string":"DefaultEndpointsProtocol=https;AccountName={ACCOUNT}"}}'
    )
    if kind == 'azure-denied':
        azure._blob_service_client = _AzureRefusing(_azure_denied)
        return Store(azure), 'AuthorizationPermissionMismatch'
    azure._blob_service_client = _AzureRefusing(_azure_lost)
    return Store(azure), 'ServiceResponseError'


#: Requests each cloud store fails on: (command, arguments). A transport failure is asked only of a create, which
#: the stores never replay (an idempotent request would be retried with its backoff first)
_CLOUD_REQUESTS = {
    's3-denied': (
        ('fs_put_json', {'path': 'run.json', 'value': 1}),
        ('fs_get_json', {'path': 'run.json'}),
        ('fs_create_json', {'path': 'once.json', 'value': 1}),
    ),
    'azure-denied': (
        ('fs_put_json', {'path': 'run.json', 'value': 1}),
        ('fs_get_json', {'path': 'run.json'}),
        ('fs_create_json', {'path': 'once.json', 'value': 1}),
    ),
    'azure-lost': (('fs_create_json', {'path': 'once.json', 'value': 1}),),
}


def _names_nothing_of_the_cloud(said):
    """Whether a refusal names none of the bucket, account, container, host, key or provider text."""
    return not any(word in said for word in (BUCKET, ACCOUNT, CONTAINER, 'users/', 'arn:', 'blob.core', 'S3', 'Azure'))


@pytest.mark.parametrize('kind', ['s3-denied', 'azure-denied', 'azure-lost'])
async def test_a_cloud_store_failure_names_the_nodes_path_and_the_providers_code_only(monkeypatch, kind):
    # Failing first: the provider's error came back whole: S3's message with the bucket's ARN and the key, Azure's
    # with the account's host
    store, reason = _cloud(kind)
    monkeypatch.setattr(Store, 'instance', classmethod(lambda cls: store))
    engine = _Engine({'c1': (TEAM_PUB, ALICE)})
    for command, arguments in _CLOUD_REQUESTS[kind]:
        with pytest.raises(RuntimeError) as failed:
            await _ask(engine, command, correlationId='c1', **arguments, **TMP)
        said = str(failed.value)
        assert said == f'{command}: {arguments["path"]}: {reason}'
        assert _names_nothing_of_the_cloud(said), said
    await node_doors.release_engine(engine)


@pytest.mark.parametrize('kind', ['s3-denied', 'azure-denied', 'azure-lost'])
@pytest.mark.parametrize('command', ['fs_open', 'fs_put_json', 'fs_create_json'])
async def test_a_keyed_create_a_cloud_store_fails_answers_the_one_sentence(monkeypatch, kind, command):
    # Failing first: a keyed create the provider failed answered the provider's text, not the sentence the
    # filesystem store's failure gives
    store, _ = _cloud(kind)
    monkeypatch.setattr(Store, 'instance', classmethod(lambda cls: store))
    engine = _Engine({'c1': (TEAM_PUB, KEYED)})
    arguments = {'mode': 'w'} if command == 'fs_open' else {'value': 1}
    assert await _refused(engine, command, path='new.json', **arguments) == f'{command}: {SAME_REQUEST_ONLY}'
    await node_doors.release_engine(engine)


@pytest.mark.parametrize('caller', ['keyed', 'unscoped'])
async def test_a_failure_of_the_store_is_logged_once_as_a_warning_with_its_cause(files, owner_file, caplog, caller):
    # Failing first: the cause (the store's own words) was logged at DEBUG only, which is off by default, so a full
    # disk answered "you cannot name this" with nothing in the log
    await owner_file()
    engine = _Engine({'c1': (TEAM_PUB, KEYED if caller == 'keyed' else ALICE)})
    with caplog.at_level(logging.WARNING, logger='ai.doors.channel'):
        with pytest.raises(RuntimeError):
            await _ask(engine, 'fs_put_json', correlationId='c1', path='owner.png/x', value=1, **TMP)
    warned = [record for record in caplog.records if record.name == 'ai.doors.channel']
    assert len(warned) == 1 and warned[0].levelno == logging.WARNING
    text = warned[0].getMessage()
    # The store's own words: the server's log may name the store key and the disk
    assert 'fs_put_json' in text and 'owner.png/x' in text and 'Failed to ' in text, text
    await node_doors.release_engine(engine)


def test_a_logged_store_error_keeps_its_url_and_drops_the_query_that_may_hold_a_signature(caplog):
    # Failing first: an Azure store set up with a SAS names the request's URL, signature included, in a transport
    # failure's text, and that text went whole into the warning
    url = f'https://{ACCOUNT}.blob.core.windows.net/{CONTAINER}/p/users/alice/files/.tmp/a.png'
    lost = _azure_lost(url + '?sv=2024-11-04&sig=SECRET%2Fsig&se=2027')
    with caplog.at_level(logging.WARNING, logger='ai.doors.channel'):
        try:
            raise StorageError(f'Failed to write: {lost}') from lost
        except StorageError as error:
            refusal = node_doors._store_refusal('fs_put_json', error, 'a.png')
    (warned,) = [record for record in caplog.records if record.name == 'ai.doors.channel']
    logged = warned.getMessage()
    assert 'SECRET' not in logged and 'sig=' not in logged
    assert f'{url}?...' in logged and 'HTTPSConnectionPool(host=' in logged
    assert str(refusal) == 'fs_put_json: a.png: ServiceResponseError'


def test_an_azure_code_the_sdk_gives_as_an_enum_reaches_a_node_as_the_services_own_word():
    # Failing first: azure-storage-blob sets a code it knows as a StorageErrorCode member, which is a str whose
    # text on Python 3.12 is 'StorageErrorCode.AUTHORIZATION_FAILURE'
    from azure.storage.blob import StorageErrorCode

    failure = HttpResponseError(message='This request is not authorized.')
    failure.error_code = StorageErrorCode.AUTHORIZATION_FAILURE
    try:
        raise StorageError('Failed to write users/alice/files/.tmp/a.png') from failure
    except StorageError as error:
        # As the refusal writes it into its sentence
        assert f'{node_doors._backend_failure(error)}' == 'AuthorizationFailure'


# ---- A transport error a cloud store lets through raw --------------------------------

#: A query that stands for a signature in a request's URL: no answer and no log line may hold it
_SIGNED = '?X-Amz-Signature=SECRET&sig=SECRET'


def _raw_transport(kind):
    """A transport error as a cloud store re-raises it once its retries run out (no StorageError around it)."""
    url = f'https://{BUCKET}.s3.amazonaws.com/p/users/alice/files/.tmp/x.json{_SIGNED}'
    if kind == 'botocore':
        return EndpointConnectionError(endpoint_url=url)
    if kind == 'azure-core':
        return ServiceResponseError(f"HTTPSConnectionPool(host='{ACCOUNT}.blob.core.windows.net'): {url}")
    return ConnectionError(f'connection reset by {ACCOUNT}.blob.core.windows.net: {url}')


#: Each raw transport error, and the reason a node is told for it
_RAW_TRANSPORT = {
    'botocore': 'EndpointConnectionError',
    'azure-core': 'ServiceResponseError',
    'builtin': 'ConnectionError',
}


@pytest.mark.parametrize('kind', list(_RAW_TRANSPORT))
async def test_a_raw_transport_error_is_answered_with_the_nodes_path_and_its_type(files, monkeypatch, caplog, kind):
    # Failing first: the handlers caught only the store's own errors, so a raw transport error reached the channel's
    # catch-all, which answered "internal error" and logged the error's text, signature included
    backend = files._store

    async def lost(*args, **kwargs):
        raise _raw_transport(kind)

    for method in ('write_object', 'open_read', 'write_bytes_if_absent'):
        monkeypatch.setattr(backend, method, lost)
    engine = _Engine({'c1': (TEAM_PUB, ALICE), 'k1': (TEAM_PUB, KEYED)})
    asked = (
        ('c1', 'fs_put_json', {'path': 'run.json', 'value': 1}, f'fs_put_json: run.json: {_RAW_TRANSPORT[kind]}'),
        ('c1', 'fs_open', {'path': 'run.json', 'mode': 'r'}, f'fs_open: run.json: {_RAW_TRANSPORT[kind]}'),
        ('k1', 'fs_put_json', {'path': 'new.json', 'value': 1}, f'fs_put_json: {SAME_REQUEST_ONLY}'),
        ('k1', 'fs_open', {'path': 'new.json', 'mode': 'w'}, f'fs_open: {SAME_REQUEST_ONLY}'),
    )
    with caplog.at_level(logging.DEBUG):
        for cid, command, arguments, answer in asked:
            with pytest.raises(RuntimeError) as failed:
                await _ask(engine, command, correlationId=cid, **arguments, **TMP)
            assert str(failed.value) == answer
    assert not [record for record in caplog.records if 'SECRET' in record.getMessage()]
    warned = [record for record in caplog.records if record.name == 'ai.doors.channel']
    assert len(warned) == len(asked) and all(record.levelno == logging.WARNING for record in warned)
    await node_doors.release_engine(engine)


async def test_the_handle_limit_is_told_without_the_servers_connection_id(files, monkeypatch, caplog):
    # Failing first: the store's text named the door's connection id (engine, control and binding)
    from ai.account import file_store

    monkeypatch.setattr(file_store, 'MAX_HANDLES_PER_CONNECTION', 1)
    engine = _Engine({'c1': (TEAM_PUB, ALICE)})
    await _write(engine, 'c1', 'a.png', b'a', **TMP)
    await _ask(engine, 'fs_open', correlationId='c1', path='a.png', mode='r', **TMP)
    with caplog.at_level(logging.WARNING, logger='ai.doors.channel'):
        for mode in ('r', 'w'):
            said = await _refused(engine, 'fs_open', path='a.png' if mode == 'r' else 'b.png', mode=mode)
            assert said == 'fs_open: too many files are open in this call; close one before opening another'
    # The store's own words, the connection id with them, are the server's log
    assert [record.getMessage() for record in caplog.records if 'engine:' in record.getMessage()]
    await node_doors.release_engine(engine)
