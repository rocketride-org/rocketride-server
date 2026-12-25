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
Versioned JSON reads and conditional writes through the real ``rrext_store`` handler.

Each test drives ``StoreCommands.on_rrext_store`` with a REAL FileStore over a
real memory or filesystem backend, bound to an ordinary session the way a
connection binds it: ``fs_get_json`` with ``withVersion`` answers the version
of what it read; ``fs_put_json`` and ``fs_delete`` with ``ifVersion`` are
refused with ``STORE_VERSION_MISMATCH`` when the file moved on; a request
without the new keys (an older client) is served exactly as before; and the
path is authorized before any version is read or checked, so a refusal for a
path the caller may not use carries no version and says nothing of whether
the file exists.
"""

from __future__ import annotations

import shutil
import tempfile
from types import SimpleNamespace

import pytest

from ai.account.models import RequestContext
from ai.account.store import Store
from ai.account.store_providers.filesystem import FilesystemStore
from ai.account.store_providers.memory import MemoryStore
from ai.modules.task.commands.cmd_store import StoreCommands
from ai.modules.task.types import TaskError
from rocketride.core import DAPBase

MANIFEST = '.staging/test.app/manifest.json'
FOREIGN = '=team/team-elsewhere/notes.json'


def _account(user_id: str = 'user-1') -> SimpleNamespace:
    """An ordinary member of team-1 in org-1 (no platform permissions)."""
    return SimpleNamespace(
        userId=user_id,
        auth='ak_x',
        userToken='tk',
        devTeam='team-1',
        organization={
            'id': 'org-1',
            'name': 'Acme',
            'permissions': [],
            'teams': [{'id': 'team-1', 'name': 'Development', 'permissions': ['task.store']}],
        },
        sysPermissions=[],
    )


@pytest.fixture(params=['memory', 'filesystem'])
def store(request):
    """The shared Store over a memory or a filesystem backend: every connection of a test sees one storage."""
    if request.param == 'memory':
        yield Store(MemoryStore())
        return
    root = tempfile.mkdtemp()
    try:
        yield Store(FilesystemStore(f'filesystem://{root}'))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _conn(store: Store, account=None) -> StoreCommands:
    """A connection (one browser tab) signed in as ``account``, whose store calls reach the real FileStore."""
    account = account or _account()
    conn = StoreCommands.__new__(StoreCommands)
    StoreCommands.__init__(conn, 1, None, None)
    conn._account_info = account
    conn._authenticated = True
    conn._session_epoch = 0
    conn.debug_message = lambda message: None
    conn.build_response = lambda request, body=None: {'success': True, 'body': body}
    conn.build_error = lambda request, message: {'success': False, 'message': message}
    context = RequestContext(account_info=account, conn_id='conn-1', source='local')
    conn._get_file_store = lambda: store._file_store(context)
    return conn


async def _store(conn: StoreCommands, subcommand: str, **args) -> dict:
    """One rrext_store request, as the client sends it."""
    return await conn.on_rrext_store({'command': 'rrext_store', 'arguments': {'subcommand': subcommand, **args}})


async def _refusal(conn: StoreCommands, subcommand: str, **args) -> BaseException:
    """The exception one rrext_store request raises (what its error packet is built from)."""
    with pytest.raises(Exception) as raised:
        await _store(conn, subcommand, **args)
    return raised.value


# ============================================================================
# The answers
# ============================================================================


@pytest.mark.asyncio
async def test_a_get_with_version_answers_the_version_and_a_plain_get_answers_as_before(store):
    tab = _conn(store)
    await _store(tab, 'fs_put_json', path=MANIFEST, value={'rev': 'r1'})

    versioned = await _store(tab, 'fs_get_json', path=MANIFEST, withVersion=True)
    plain = await _store(tab, 'fs_get_json', path=MANIFEST)

    assert versioned['body']['value'] == {'rev': 'r1'}
    assert isinstance(versioned['body']['version'], str) and versioned['body']['version']
    assert plain['body'] == {'value': {'rev': 'r1'}}, 'no version key unless asked for'


@pytest.mark.asyncio
async def test_a_put_at_the_version_read_answers_the_new_version(store):
    tab = _conn(store)
    await _store(tab, 'fs_put_json', path=MANIFEST, value={'rev': 'r1'})
    read = (await _store(tab, 'fs_get_json', path=MANIFEST, withVersion=True))['body']['version']

    put = await _store(tab, 'fs_put_json', path=MANIFEST, value={'rev': 'r2'}, ifVersion=read)

    after = (await _store(tab, 'fs_get_json', path=MANIFEST, withVersion=True))['body']
    assert after['value'] == {'rev': 'r2'}
    assert put['body']['version'] == after['version'] != read
    assert put['body']['bytesWritten'] > 0


@pytest.mark.asyncio
async def test_a_put_whose_version_moved_on_answers_store_version_mismatch_naming_the_path_only(store):
    tab = _conn(store)
    await _store(tab, 'fs_put_json', path=MANIFEST, value={'rev': 'r1'})
    stale = (await _store(tab, 'fs_get_json', path=MANIFEST, withVersion=True))['body']['version']
    await _store(tab, 'fs_put_json', path=MANIFEST, value={'rev': 'r2'}, ifVersion=stale)
    current = (await _store(tab, 'fs_get_json', path=MANIFEST, withVersion=True))['body']['version']

    error = await _refusal(tab, 'fs_put_json', path=MANIFEST, value={'rev': 'r3'}, ifVersion=stale)

    assert isinstance(error, TaskError)
    assert error.code == TaskError.STORE_VERSION_MISMATCH == 'STORE_VERSION_MISMATCH'
    assert MANIFEST in str(error)
    assert stale not in str(error) and current not in str(error), 'never a version'
    assert 'users/' not in str(error), 'never the physical path'
    # The error packet a client gets carries the code beside the message
    packet = DAPBase.build_exception(SimpleNamespace(_next_seq=lambda: 1), {'seq': 7, 'command': 'rrext_store'}, error)
    assert packet['code'] == 'STORE_VERSION_MISMATCH' and packet['success'] is False
    assert (await _store(tab, 'fs_get_json', path=MANIFEST))['body']['value'] == {'rev': 'r2'}, 'nothing written'


@pytest.mark.asyncio
async def test_a_put_that_must_find_no_file_creates_one_and_is_refused_over_one(store):
    tab = _conn(store)

    created = await _store(tab, 'fs_put_json', path=MANIFEST, value={'rev': 'r1'}, ifVersion=None)
    read = (await _store(tab, 'fs_get_json', path=MANIFEST, withVersion=True))['body']
    assert read['value'] == {'rev': 'r1'}
    assert created['body']['version'] == read['version']

    error = await _refusal(tab, 'fs_put_json', path=MANIFEST, value={'rev': 'r2'}, ifVersion=None)
    assert getattr(error, 'code', None) == 'STORE_VERSION_MISMATCH'
    assert (await _store(tab, 'fs_get_json', path=MANIFEST))['body']['value'] == {'rev': 'r1'}


@pytest.mark.asyncio
async def test_a_create_whose_read_back_fails_still_answers_the_version_key_as_null(store, monkeypatch):
    """The KEY says the server has versions: a client must never read a null version as a server without them."""
    from ai.account.store import StorageError

    async def unreadable(filename):
        raise StorageError('read failed')

    monkeypatch.setattr(store._store, 'read_file_with_metadata', unreadable)
    put = await _store(_conn(store), 'fs_put_json', path=MANIFEST, value={'rev': 'r1'}, ifVersion=None)

    assert 'version' in put['body'] and put['body']['version'] is None


@pytest.mark.asyncio
async def test_an_older_clients_put_without_if_version_is_unconditional_as_before(store):
    """Old client, new server: no ifVersion key, so the write replaces whatever is there and answers as before."""
    tab, other = _conn(store), _conn(store)
    await _store(other, 'fs_put_json', path=MANIFEST, value={'rev': 'theirs'})

    put = await _store(tab, 'fs_put_json', path=MANIFEST, value={'rev': 'mine'})

    assert put['body']['bytesWritten'] > 0
    assert put['body']['version'] is None
    assert (await _store(other, 'fs_get_json', path=MANIFEST))['body'] == {'value': {'rev': 'mine'}}


@pytest.mark.parametrize('bad', [5, '', True, {'v': 1}])
@pytest.mark.asyncio
async def test_an_if_version_that_is_no_version_is_refused_and_writes_nothing(store, bad):
    tab = _conn(store)
    await _store(tab, 'fs_put_json', path=MANIFEST, value={'rev': 'r1'})

    answer = await _store(tab, 'fs_put_json', path=MANIFEST, value={'rev': 'r2'}, ifVersion=bad)
    assert answer['success'] is False and 'ifVersion' in answer['message']
    answer = await _store(tab, 'fs_delete', path=MANIFEST, ifVersion=None)
    assert answer['success'] is False and 'ifVersion' in answer['message']
    assert (await _store(tab, 'fs_get_json', path=MANIFEST))['body']['value'] == {'rev': 'r1'}


@pytest.mark.asyncio
async def test_a_delete_at_another_version_is_refused_and_at_the_version_read_deletes(store):
    tab = _conn(store)
    await _store(tab, 'fs_put_json', path=MANIFEST, value={'rev': 'r1'})
    stale = (await _store(tab, 'fs_get_json', path=MANIFEST, withVersion=True))['body']['version']
    current = (await _store(tab, 'fs_put_json', path=MANIFEST, value={'rev': 'r2'}, ifVersion=stale))['body']['version']

    error = await _refusal(tab, 'fs_delete', path=MANIFEST, ifVersion=stale)
    assert getattr(error, 'code', None) == 'STORE_VERSION_MISMATCH'
    assert stale not in str(error)
    assert (await _store(tab, 'fs_get_json', path=MANIFEST))['body']['value'] == {'rev': 'r2'}

    await _store(tab, 'fs_delete', path=MANIFEST, ifVersion=current)
    error = await _refusal(tab, 'fs_get_json', path=MANIFEST)
    assert 'File not found' in str(error)


@pytest.mark.asyncio
async def test_a_conditional_delete_of_a_file_another_connection_deleted_answers_the_mismatch_code(store):
    """Absent is not the version read: the caller gets STORE_VERSION_MISMATCH, as types.py says, not an uncoded failure."""
    tab, other = _conn(store), _conn(store)
    await _store(tab, 'fs_put_json', path=MANIFEST, value={'rev': 'r1'})
    read = (await _store(tab, 'fs_get_json', path=MANIFEST, withVersion=True))['body']['version']
    await _store(other, 'fs_delete', path=MANIFEST)

    error = await _refusal(tab, 'fs_delete', path=MANIFEST, ifVersion=read)
    assert getattr(error, 'code', None) == 'STORE_VERSION_MISMATCH'
    # Unconditional: unchanged, a plain not-found
    error = await _refusal(tab, 'fs_delete', path=MANIFEST)
    assert getattr(error, 'code', None) is None and 'File not found' in str(error)


# ============================================================================
# The staging race: a writer that lands BETWEEN a tab's read and its write
# ============================================================================


@pytest.mark.asyncio
async def test_a_writer_landing_between_a_tabs_read_and_its_write_refuses_that_write(store):
    mine, other = _conn(store), _conn(store)
    await _store(mine, 'fs_put_json', path=MANIFEST, value={'rev': 'r0', 'layers': []}, ifVersion=None)

    # This tab reads the manifest it will write over
    seen = (await _store(mine, 'fs_get_json', path=MANIFEST, withVersion=True))['body']
    # Another tab writes in between, at the version it read
    theirs = (await _store(other, 'fs_get_json', path=MANIFEST, withVersion=True))['body']['version']
    await _store(other, 'fs_put_json', path=MANIFEST, value={'rev': 'r-other', 'layers': ['other']}, ifVersion=theirs)

    # This tab's write, at the version it read, is refused by the backend
    error = await _refusal(
        mine, 'fs_put_json', path=MANIFEST, value={'rev': 'r-mine', 'layers': ['mine']}, ifVersion=seen['version']
    )

    assert getattr(error, 'code', None) == 'STORE_VERSION_MISMATCH'
    assert (await _store(mine, 'fs_get_json', path=MANIFEST))['body']['value'] == {
        'rev': 'r-other',
        'layers': ['other'],
    }, "the other tab's changes stand"


@pytest.mark.asyncio
async def test_a_tab_that_saw_no_manifest_is_refused_when_another_creates_one_before_its_write(store):
    mine, other = _conn(store), _conn(store)
    assert 'File not found' in str(await _refusal(mine, 'fs_get_json', path=MANIFEST, withVersion=True))

    await _store(other, 'fs_put_json', path=MANIFEST, value={'rev': 'r-other'}, ifVersion=None)

    error = await _refusal(mine, 'fs_put_json', path=MANIFEST, value={'rev': 'r-mine'}, ifVersion=None)
    assert getattr(error, 'code', None) == 'STORE_VERSION_MISMATCH'
    assert (await _store(other, 'fs_get_json', path=MANIFEST))['body']['value'] == {'rev': 'r-other'}


# ============================================================================
# Authorization: unchanged, and before any version is read or checked
# ============================================================================


@pytest.mark.asyncio
async def test_a_path_the_caller_may_not_read_is_refused_as_before_with_no_version_and_no_existence_leak(store):
    # A file in a team the caller is not a member of, written by a trusted subsystem
    trusted = store._file_store(RequestContext.internal('test'), client_id='system')
    await trusted.put_json(FOREIGN, {'secret': True})
    tab = _conn(store)

    refusals = [
        await _refusal(tab, 'fs_get_json', path=FOREIGN),
        await _refusal(tab, 'fs_get_json', path=FOREIGN, withVersion=True),
        await _refusal(tab, 'fs_get_json', path='=team/team-elsewhere/missing.json', withVersion=True),
        await _refusal(tab, 'fs_put_json', path=FOREIGN, value={'x': 1}),
        await _refusal(tab, 'fs_put_json', path=FOREIGN, value={'x': 1}, ifVersion='anything'),
        await _refusal(tab, 'fs_put_json', path=FOREIGN, value={'x': 1}, ifVersion=None),
        await _refusal(tab, 'fs_put_json', path='=team/team-elsewhere/missing.json', value={'x': 1}, ifVersion=None),
        await _refusal(tab, 'fs_delete', path=FOREIGN, ifVersion='anything'),
    ]

    # The same refusal as a plain read, whether the file exists or not: no code, no version
    assert all(type(e) is PermissionError for e in refusals), refusals
    assert {str(e) for e in refusals} == {'Access denied for scoped path'}
    assert all(not hasattr(e, 'code') for e in refusals)
    _, version = await trusted.get_json_with_version(FOREIGN)
    assert all(version not in str(e) for e in refusals)
    assert await trusted.get_json(FOREIGN) == {'secret': True}, 'nothing written or deleted'


@pytest.mark.asyncio
@pytest.mark.parametrize('bad_expires', [0, -1, 3601, 86400, 10**15, True, False, '60', 60.5])
async def test_fs_geturl_rejects_invalid_or_overlong_expires_in(store, monkeypatch, bad_expires):
    """rrext_store fs_geturl rejects expires_in outside 1..3600 instead of silently capping."""
    monkeypatch.setenv('RR_BASE_URL', 'https://rr.example')
    monkeypatch.setenv('RR_SIGNING_KEY', 'test-signing-key-of-thirty-two-bytes')
    tab = _conn(store)

    res = await _store(tab, 'fs_geturl', path='reports/q1.csv', expires_in=bad_expires)
    assert res['success'] is False
    assert 'between 1 and 3600' in res['message']


@pytest.mark.asyncio
@pytest.mark.parametrize('expires_in', [None, 1, 60, 3600])
async def test_fs_geturl_accepts_valid_and_default_expires_in(store, monkeypatch, expires_in):
    """rrext_store fs_geturl accepts 1..3600 and defaults None to 3600."""
    monkeypatch.setenv('RR_BASE_URL', 'https://rr.example')
    monkeypatch.setenv('RR_SIGNING_KEY', 'test-signing-key-of-thirty-two-bytes')
    tab = _conn(store)

    res = await _store(tab, 'fs_geturl', path='reports/q1.csv', expires_in=expires_in)
    assert res['success'] is True
    assert res['body']['url'].startswith('https://rr.example/task/fetch?token=')
