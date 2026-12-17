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
Every spelling of a ``self.files`` path stays inside the caller's own folder, and none hangs.

``file_store.normalize_path`` refuses ``..``, control characters and
``*?<>|":`` and turns backslashes into slashes. On a filesystem store on
Windows (the self-hosted default here) a path is also read by the operating
system's own naming rules: trailing dots and spaces are stripped
(``a.txt.`` is ``a.txt``), device names (``CON``, ``NUL``, ``AUX``, ``COM1``,
``CONIN$``) open devices, 8.3 short names alias long ones. A device name and
a look-alike of ``/`` and ``..`` are each written and read through the real
channel dispatch as Alice (org-1); the store's directory is scanned before and
after, and nothing may appear outside her folder; no call may take more than
10 s. The ``..``, drive and separator spellings are test_node_doors.py's.

Then the write lock: it is keyed by the path's string, so two spellings of one
file must not alias one file on disk.

Not live: the real channel dispatch and a filesystem store over a temp dir.
"""

from __future__ import annotations

import asyncio
import shutil
import tempfile
import uuid
from pathlib import Path

import pytest

from ai.account.models import AccountInfo
from ai.account.store import Store
from ai.account.store_providers.filesystem import FilesystemStore
from ai.doors import channel as node_doors  # noqa: F401 - registers the channel commands
from ai.modules.task.task_channel import ChannelStreams, handle
from ai.modules.task.task_control import TaskControl

ALICE = AccountInfo(
    userId='alice',
    organization={
        'id': 'org-1',
        'name': 'org-1',
        'permissions': [],
        'teams': [{'id': 'team-a', 'name': 'A', 'permissions': ['task.data']}],
    },
    teamOrder=['team-a'],
)

PLAY = TaskControl(
    key='=control/' + uuid.uuid4().hex,
    address='acme.tool.webhook',
    project_id='tool',
    rung='spec',
    owner_kind='user',
    userId='alice',
    teamId='team-a',
    orgId='org-1',
    env_team='team-a',
    caller_id='alice',
    ttl=0,
)


class _Engine:
    def __init__(self):
        self.engine_id = 43
        self.streams = ChannelStreams()
        self.bindings = {'a1': (PLAY, ALICE)}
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
    response = await asyncio.wait_for(
        handle(engine, _Client(), engine.streams, {'command': command, 'arguments': arguments}, startup_open=False),
        timeout=10,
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


def _tree(root: Path):
    return {p.relative_to(root).as_posix() for p in root.rglob('*')}


#: Spellings a node may send.
_PATHS = [
    'CON',
    'CONIN$',
    '\u2215etc\u2215passwd',
    '\uff0e\uff0e/x',
]


@pytest.mark.parametrize('path', _PATHS)
async def test_no_spelling_reaches_outside_the_callers_folder_or_hangs(files, path):
    """Write then read each spelling as Alice: refused, or inside her own folder; nothing else on disk changes."""
    engine = _Engine()
    before = _tree(files.disk)
    outcome = []
    for command, args in (('fs_put_json', {'value': 'x'}), ('fs_get_json', {})):
        try:
            await _ask(engine, command, correlationId='a1', path=path, **args)
            outcome.append(f'{command}: answered')
        except asyncio.TimeoutError:
            pytest.fail(f'{command} {path!r} hung past 10 s (a device opened?)')
        except RuntimeError as exc:
            outcome.append(f'{command}: refused ({str(exc)[:90]})')
    after = _tree(files.disk) - before
    # The filesystem store's layout: users/<user id>/files/.node-storage/... is Alice's @me folder
    mine = [p for p in after if p in ('users', 'users/alice') or p.startswith('users/alice/')]
    strangers = sorted(set(after) - set(mine))
    print(f'\n{path!r}: {outcome}; new on disk: {sorted(after)}')
    assert not strangers, f'{path!r} made {strangers} outside the caller folder'


async def test_two_spellings_are_two_files_on_disk_or_one_lock(files):
    """Write ``a.txt`` and ``a.txt.``: either two distinct files on disk (no alias), or the second open is refused."""
    engine = _Engine()
    await _ask(engine, 'fs_put_json', correlationId='a1', path='a.txt', value='one')
    # A store that drops trailing dots refuses the second spelling outright: Windows opens 'a.txt.' as 'a.txt', so
    # the refusal is what keeps the two from being one file. The first file must then be untouched.
    try:
        await _ask(engine, 'fs_put_json', correlationId='a1', path='a.txt.', value='two')
    except RuntimeError:
        first, _ = await _ask(engine, 'fs_get_json', correlationId='a1', path='a.txt')
        assert first.get('value') == 'one', f'the refused spelling still changed a.txt: {first}'
        return
    first, _ = await _ask(engine, 'fs_get_json', correlationId='a1', path='a.txt')
    second, _ = await _ask(engine, 'fs_get_json', correlationId='a1', path='a.txt.')
    assert first != second, f'a.txt and a.txt. are one file but the store treats them as two: {first} / {second}'
