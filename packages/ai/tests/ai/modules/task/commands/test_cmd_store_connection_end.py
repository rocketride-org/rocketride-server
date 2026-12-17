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
A client's store write that is still open when its connection or its session ends is not saved.

Each test runs a REAL FileStore over a real memory store or a real filesystem
store in a temporary folder, bound to an ordinary session the way a client
connection binds it, opens a write handle and writes part of a file, and then
ends the connection the way the server does:

- the socket closes (``TaskServer._dapbase_on_disconnected``);
- the session ends on the socket: a log-out, or another principal signing in
  (``TaskConn._end_session``);
- the session ends while the ``fs_open`` itself is awaiting the backend
  (``StoreCommands._store_fs_open``).

Each time the file keeps the bytes it had before the open, and a file that did
not exist is not created. A read handle open at the same moment is simply
closed, and a write the client closed itself is saved.
"""

from __future__ import annotations

import shutil
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ai.account.models import RequestContext
from ai.account.store import Store
from ai.account.store_providers.filesystem import FilesystemStore
from ai.account.store_providers.memory import MemoryStore
from ai.modules.task.commands.cmd_store import StoreCommands
from ai.modules.task.task_server import TaskServer

from ..test_task_conn import _make_conn
from ..test_task_server import _make_server

#: The connection id every test's connection carries (``TaskConn.request_context`` makes it the handles' conn_id)
CONN_ID = 1

#: The bytes a file holds before the interrupted write
OLD = b'the old content, byte for byte'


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
    """The shared Store over a memory store or a filesystem store in a temporary folder."""
    if request.param == 'memory':
        yield Store(MemoryStore())
        return
    root = tempfile.mkdtemp()
    try:
        yield Store(FilesystemStore(f'filesystem://{root}'))
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _session_fs(store: Store, account=None):
    """The FileStore a client connection's store commands use: bound to its session, its handles owned by its id."""
    context = RequestContext(account_info=account or _account(), conn_id=str(CONN_ID), source='local')
    return store._file_store(context)


async def _half_written(fs, path: str) -> str:
    """Open ``path`` for writing and send part of the new content, as an upload cut off midway leaves it."""
    handle_id = await fs.open_write(path)
    await fs.write_chunk(handle_id, b'the first half of the new')
    return handle_id


async def _stored_names(store: Store) -> list:
    """Every object the backend holds, temporaries included: an interrupted write must leave none behind."""
    # The filesystem store leaves its own temporaries out of list_files; list_stored_files names them too
    listing = getattr(store._store, 'list_stored_files', store._store.list_files)
    return sorted(await listing(''))


async def _disconnect(store: Store, monkeypatch) -> None:
    """Close the socket of connection ``CONN_ID`` the way the server does, over this test's store."""
    server = _make_server()
    server.broadcast_server_event = AsyncMock()
    monkeypatch.setattr(TaskServer, 'store', property(lambda self: store))
    conn = SimpleNamespace(
        get_connection_id=lambda: CONN_ID,
        _authenticated=True,
        _account_info=_account(),
        _client_info={},
        _client_ip='127.0.0.1',
    )
    await server._dapbase_on_disconnected(conn)


async def _sign_out(store: Store) -> None:
    """End the session on connection ``CONN_ID`` (a log-out) the way the connection does, over this test's store."""
    conn = _make_conn(connection_id=CONN_ID, account_info=_account(), server=SimpleNamespace(store=store))
    assert await conn._end_session() is True


async def _another_person_signs_in(store: Store) -> None:
    """Replace the session on connection ``CONN_ID`` by another person's, over this test's store."""
    conn = _make_conn(connection_id=CONN_ID, account_info=_account(), server=SimpleNamespace(store=store))
    assert await conn._end_session(replacing=True, successor=_account('user-2')) is True


_ENDINGS = {
    'disconnect': lambda store, monkeypatch: _disconnect(store, monkeypatch),
    'sign-out': lambda store, monkeypatch: _sign_out(store),
    'another person signs in': lambda store, monkeypatch: _another_person_signs_in(store),
}


# ============================================================================
# The connection or its session ends with a write open
# ============================================================================


@pytest.mark.asyncio
@pytest.mark.parametrize('ending', list(_ENDINGS))
async def test_an_open_write_over_an_existing_file_leaves_it_byte_for_byte(store, monkeypatch, ending):
    fs = _session_fs(store)
    await fs.write('doc.bin', OLD)
    before = await _stored_names(store)
    await _half_written(fs, 'doc.bin')

    await _ENDINGS[ending](store, monkeypatch)

    assert await fs.read('doc.bin') == OLD
    assert await _stored_names(store) == before, 'no temporary or partial object is left behind'
    assert not store._shared_handles and not store._shared_write_locks


@pytest.mark.asyncio
@pytest.mark.parametrize('ending', list(_ENDINGS))
async def test_an_open_write_of_a_new_file_creates_nothing(store, monkeypatch, ending):
    fs = _session_fs(store)
    await _half_written(fs, 'new.bin')

    await _ENDINGS[ending](store, monkeypatch)

    assert (await fs.stat('new.bin'))['exists'] is False
    assert await _stored_names(store) == []
    assert not store._shared_handles and not store._shared_write_locks


@pytest.mark.asyncio
@pytest.mark.parametrize('ending', list(_ENDINGS))
async def test_an_open_read_is_simply_closed(store, monkeypatch, ending):
    fs = _session_fs(store)
    await fs.write('doc.bin', OLD)
    info = await fs.open_read('doc.bin')
    assert await fs.read_chunk(info['handle'], 0) == OLD

    await _ENDINGS[ending](store, monkeypatch)

    assert not store._shared_handles
    assert await fs.read('doc.bin') == OLD


@pytest.mark.asyncio
@pytest.mark.parametrize('ending', list(_ENDINGS))
async def test_a_write_the_client_closed_is_saved(store, monkeypatch, ending):
    fs = _session_fs(store)
    await fs.write('doc.bin', OLD)
    handle_id = await _half_written(fs, 'doc.bin')
    await fs.close_write(handle_id)

    await _ENDINGS[ending](store, monkeypatch)

    assert await fs.read('doc.bin') == b'the first half of the new'


@pytest.mark.asyncio
async def test_a_refresh_of_the_same_persons_session_keeps_the_write_open(store):
    """The same principal goes on: its open write is neither saved nor dropped, and its own close saves it."""
    fs = _session_fs(store)
    await fs.write('doc.bin', OLD)
    handle_id = await _half_written(fs, 'doc.bin')
    conn = _make_conn(connection_id=CONN_ID, account_info=_account(), server=SimpleNamespace(store=store))

    assert await conn._end_session(replacing=True, successor=_account()) is False

    assert await fs.read('doc.bin') == OLD
    await fs.close_write(handle_id)
    assert await fs.read('doc.bin') == b'the first half of the new'


# ============================================================================
# The session ends while the fs_open is awaiting the backend
# ============================================================================


def _store_conn(store: Store) -> StoreCommands:
    """A connection whose store commands reach the real FileStore, its session ending during the next write open."""
    conn = StoreCommands.__new__(StoreCommands)
    StoreCommands.__init__(conn, CONN_ID, None, None)
    conn._account_info = _account()
    conn._authenticated = True
    conn._session_epoch = 0
    conn.debug_message = lambda message: None
    conn.build_response = lambda request, body=None: {'success': True, 'body': body}
    conn.build_error = lambda request, message: {'success': False, 'message': message}
    fs = _session_fs(store)
    opening = fs.open_write

    async def open_then_the_session_ends(path):
        # The open lands at the backend, and the session ends before its answer comes back
        handle_id = await opening(path)
        conn._session_epoch += 1
        conn._account_info = _account('user-2')
        return handle_id

    fs.open_write = open_then_the_session_ends
    conn._get_file_store = lambda: fs
    return conn


@pytest.mark.asyncio
async def test_a_write_open_spanning_a_session_end_leaves_the_file_as_it_was(store):
    await _session_fs(store).write('doc.bin', OLD)
    before = await _stored_names(store)
    conn = _store_conn(store)

    with pytest.raises(Exception) as refused:
        await conn.on_rrext_store({'arguments': {'subcommand': 'fs_open', 'path': 'doc.bin', 'mode': 'w'}})

    assert await _session_fs(store).read('doc.bin') == OLD, 'an empty file must not replace the content'
    assert await _stored_names(store) == before
    assert not store._shared_handles and not store._shared_write_locks
    # Nothing was changed, so the refusal says to send the open again rather than to look at the file
    assert 'send it again' in str(refused.value)


@pytest.mark.asyncio
async def test_a_write_open_of_a_new_file_spanning_a_session_end_creates_nothing(store):
    conn = _store_conn(store)

    with pytest.raises(Exception) as refused:
        await conn.on_rrext_store({'arguments': {'subcommand': 'fs_open', 'path': 'new.bin', 'mode': 'w'}})

    assert (await _session_fs(store).stat('new.bin'))['exists'] is False
    assert await _stored_names(store) == []
    assert not store._shared_handles and not store._shared_write_locks
    assert 'send it again' in str(refused.value)
