# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
Doors audit, area A: a ``self.files`` handle is its CALLER's, never another caller's of the same control.

``node_doors._files`` keys file handles by ``engine:<engine id>:<control key>``
(the FileStore's ``conn_id``), and ``FileStore._get_handle`` checks only that
``conn_id``: the handle's own physical path is used as it is. Handles close
when the ENGINE ends (``release_engine``), not when the binding ends.

On the ``public`` rung (and ``spec`` and ``me``) one control serves every
caller (``task_control.control_key``: ``<rung>.<owner>.<address>``, no caller),
and a public pipeline is called from any org. So a handle a node opened on
caller A's ``@me`` file, during A's call, is named in a later call of caller B
of another org: ``fs_read`` reads A's bytes and ``fs_write`` + ``fs_close``
replaces A's file.

Claim 1 under attack: nothing crosses an organisation; a node reaches only
the target its scope names for the caller it works for.

Not live: the real channel dispatch and a filesystem store over a temp dir,
with the engine double of ``tests/ai/modules/task/test_node_doors.py``.
"""

from __future__ import annotations

import shutil
import tempfile
import uuid
from pathlib import Path

import pytest

from ai.account.models import AccountInfo
from ai.account.store import Store
from ai.account.store_providers.filesystem import FilesystemStore
from ai.modules.task import node_doors  # noqa: F401 - registers the channel commands
from ai.modules.task.task_channel import ChannelStreams, handle
from ai.modules.task.task_control import TaskControl


def _account(user, org, team):
    return AccountInfo(
        userId=user,
        organization={
            'id': org,
            'name': org,
            'permissions': [],
            'teams': [{'id': team, 'name': team, 'permissions': ['task.data']}],
        },
        teamOrder=[team],
    )


ALICE = _account('alice', 'org-1', 'team-a')
BOB = _account('bob', 'org-2', 'team-b')

#: A pipeline org-1 published to the public rung: one control for every caller, of any org.
PUBLIC = TaskControl(
    key='=control/' + uuid.uuid4().hex,
    address='acme.tool.webhook',
    project_id='tool',
    rung='public',
    owner_kind='org',
    userId='',
    teamId='',
    orgId='org-1',
    env_team='',
    caller_id='',
    ttl=0,
)


class _Engine:
    """One launch of the control; its bindings change as calls begin and end."""

    def __init__(self):
        self.engine_id = 41
        self.streams = ChannelStreams()
        self.bindings = {}
        self.self_driven = False

    def binding_control(self, correlation_id):
        return self.bindings.get(correlation_id or '', (None, None))[0]

    def binding_caller(self, correlation_id):
        return self.bindings.get(correlation_id or '', (None, None))[1]

    def binding_is_dispatch(self, correlation_id):
        return False


class _Client:
    @staticmethod
    def build_response(message, body=None):
        return {'success': True, 'body': body or {}}

    @staticmethod
    def build_error(message, text):
        return {'success': False, 'message': text}


async def _ask(engine, command, data=None, **arguments):
    if data is not None:
        arguments['data'] = data
    response = await handle(
        engine, _Client(), engine.streams, {'command': command, 'arguments': arguments}, startup_open=False
    )
    if not response['success']:
        raise RuntimeError(response['message'])
    return response['body'], (response.get('arguments') or {}).get('data')


@pytest.fixture
def files(monkeypatch):
    root = tempfile.mkdtemp()
    store = Store(FilesystemStore(f'filesystem://{root}'))
    store.disk = Path(root)
    monkeypatch.setattr(Store, 'instance', classmethod(lambda cls: store))
    yield store
    shutil.rmtree(root, ignore_errors=True)


def _alice_file(files):
    hits = [p for p in files.disk.rglob('secret.txt') if 'alice' in p.as_posix()]
    assert len(hits) == 1, f'expected one file of alice: {[p.as_posix() for p in files.disk.rglob("*")]}'
    return hits[0]


#: The refusal a handle another call opened gets, from each of fs_read, fs_write and fs_close
NOT_THIS_CALLS = 'this handle was not opened by this call'


async def test_another_callers_call_cannot_read_a_handle_opened_on_alices_file(files):
    """Alice's call writes and opens her @me file; her call ends; Bob's call (org-2) reads the handle: refused."""
    engine = _Engine()
    engine.bindings['a1'] = (PUBLIC, ALICE)
    await _ask(engine, 'fs_put_json', correlationId='a1', path='secret.txt', value='alice-org-1-secret')
    opened, _ = await _ask(engine, 'fs_open', correlationId='a1', path='secret.txt')
    del engine.bindings['a1']  # Alice's call ends; the engine (one launch of the control) lives on

    engine.bindings['b1'] = (PUBLIC, BOB)
    with pytest.raises(RuntimeError, match=f'fs_read: {NOT_THIS_CALLS}'):
        await _ask(engine, 'fs_read', correlationId='b1', handle=opened['handle'], offset=0)
    with pytest.raises(RuntimeError, match=f'fs_close: {NOT_THIS_CALLS}'):
        await _ask(engine, 'fs_close', correlationId='b1', handle=opened['handle'])


async def test_another_callers_call_cannot_write_through_a_handle_opened_on_alices_file(files):
    """Alice's call opens her @me file for writing; Bob's call (org-2) writes and commits through it: refused."""
    engine = _Engine()
    engine.bindings['a1'] = (PUBLIC, ALICE)
    await _ask(engine, 'fs_put_json', correlationId='a1', path='secret.txt', value='alice-original')
    opened, _ = await _ask(engine, 'fs_open', correlationId='a1', path='secret.txt', mode='w')
    del engine.bindings['a1']

    engine.bindings['b1'] = (PUBLIC, BOB)
    with pytest.raises(RuntimeError, match=f'fs_write: {NOT_THIS_CALLS}'):
        await _ask(engine, 'fs_write', correlationId='b1', handle=opened['handle'], data=b'"written by bob of org-2"')
    with pytest.raises(RuntimeError, match=f'fs_close: {NOT_THIS_CALLS}'):
        await _ask(engine, 'fs_close', correlationId='b1', handle=opened['handle'], mode='w')
    content = _alice_file(files).read_bytes()
    assert b'bob' not in content, f"Bob's call (org-2) replaced Alice's (org-1) @me file: {content!r}"


async def test_another_callers_concurrent_call_cannot_use_a_handle_alices_live_call_holds(files):
    """Both calls live at once on one control: Bob's call (org-2) presents Alice's open read and write handles: refused."""
    engine = _Engine()
    engine.bindings['a1'] = (PUBLIC, ALICE)
    await _ask(engine, 'fs_put_json', correlationId='a1', path='secret.txt', value='alice-live-secret')
    reader, _ = await _ask(engine, 'fs_open', correlationId='a1', path='secret.txt')
    engine.bindings['b1'] = (PUBLIC, BOB)
    with pytest.raises(RuntimeError, match=f'fs_read: {NOT_THIS_CALLS}'):
        await _ask(engine, 'fs_read', correlationId='b1', handle=reader['handle'], offset=0)
    with pytest.raises(RuntimeError, match=f'fs_close: {NOT_THIS_CALLS}'):
        await _ask(engine, 'fs_close', correlationId='b1', handle=reader['handle'])
    await _ask(engine, 'fs_close', correlationId='a1', handle=reader['handle'])

    writer, _ = await _ask(engine, 'fs_open', correlationId='a1', path='secret.txt', mode='w')
    with pytest.raises(RuntimeError, match=f'fs_write: {NOT_THIS_CALLS}'):
        await _ask(engine, 'fs_write', correlationId='b1', handle=writer['handle'], data=b'"bob concurrent"')
    with pytest.raises(RuntimeError, match=f'fs_close: {NOT_THIS_CALLS}'):
        await _ask(engine, 'fs_close', correlationId='b1', handle=writer['handle'], mode='w')
    await _ask(engine, 'fs_write', correlationId='a1', handle=writer['handle'], data=b'"alice final"')
    await _ask(engine, 'fs_close', correlationId='a1', handle=writer['handle'], mode='w')
    content = _alice_file(files).read_bytes()
    assert b'bob' not in content, f"Bob's concurrent call wrote into Alice's live handle: {content!r}"
    assert content == b'"alice final"'
