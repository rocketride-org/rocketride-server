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
Who reaches whose values and files through ``self.state`` and ``self.files``: four people, every layer between.

Each person runs a pipeline of their own; a node in it uses ``self.state`` and ``self.files`` with a scope word.
The chain is the real one: rocketlib's doors, the data channel's dispatch, the server's state and files commands
(``node_doors``), the real scope resolution, the server's account layer as the suite runs it, the state store
and the file store over a folder on disk. What is stood in: the task engine's binding records.

The people (as ``test_scope_isolation_end_to_end`` has them for ``self.database``):

- alice and bob: org-1, both members of team-dev;
- dana: org-1, a member of team-ops only;
- carol: org-2, a member of a team of its own, of the same name as team-dev.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from typing import Any, Dict, Iterator

import pytest
from rocketlib.doors import DoorError, NodeFiles, NodeState, setNodeChannel

from ai.account.state_store import MemoryStateStore, install_state_store
from ai.account.store import Store
from ai.account.store_providers.filesystem import FilesystemStore
from ai.doors import channel as node_doors  # noqa: F401 (registers the state and files commands)
from ai.modules.task.task_channel import handle

from .test_channel_state_files import _account, _Client, _control, _Engine

#: binding id -> the person
PEOPLE = {
    'alice': _account('alice', 'org-1', [('team-dev', 'Development')]),
    'bob': _account('bob', 'org-1', [('team-dev', 'Development')]),
    'dana': _account('dana', 'org-1', [('team-ops', 'Operations')]),
    'carol': _account('carol', 'org-2', [('team-x', 'Development')]),
    # alice again, as a member of org-2: the same person, in another org
    'alice@org-2': _account('alice', 'org-2', [('team-x', 'Development')]),
}


class _World:
    """The server's dispatch on a loop of its own, one binding a person, and each person's two doors."""

    def __init__(self, root: Path, monkeypatch: Any) -> None:
        # Each person's run: a control of their own Play, and the person as its caller
        bindings = {}
        for name, info in PEOPLE.items():
            team = info.organization['teams'][0]['id']
            org = info.organization['id']
            control = _control(userId=info.userId, caller_id=info.userId, orgId=org, teamId=team, env_team=team)
            bindings[name] = (control, info)
        self._engine = _Engine(bindings)

        # The stores: values in the server's state store, files in its file store over a folder on disk
        self.disk = root
        install_state_store(MemoryStateStore())
        store = Store(FilesystemStore(f'filesystem://{root.as_posix()}'))
        monkeypatch.setattr(Store, 'instance', classmethod(lambda cls: store))

        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, name='doors-state-files', daemon=True)
        self.thread.start()
        setNodeChannel(self.request)
        self.state: Dict[str, Any] = {name: NodeState(name) for name in PEOPLE}
        self.files: Dict[str, Any] = {name: NodeFiles(name) for name in PEOPLE}

    def request(self, command, arguments, data=None):
        """What the engine's data channel does: the request handed to the server's dispatch, its refusal raised."""
        message = {'command': command, 'arguments': dict(arguments)}
        if data is not None:
            message['arguments']['data'] = data
        answering = handle(self._engine, _Client(), self._engine.streams, message, startup_open=False)
        response = asyncio.run_coroutine_threadsafe(answering, self.loop).result(30)
        if not response['success']:
            raise RuntimeError(response['message'])
        return response['body'], (response.get('arguments') or {}).get('data')

    def on_disk(self) -> list:
        """Every file under the store's folder, as store paths."""
        return sorted(p.relative_to(self.disk).as_posix() for p in self.disk.rglob('*') if p.is_file())

    def close(self) -> None:
        setNodeChannel(None)
        install_state_store(None)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(30)


@pytest.fixture
def world(tmp_path, monkeypatch) -> Iterator[_World]:
    made = _World(tmp_path, monkeypatch)
    try:
        yield made
    finally:
        made.close()


def _missing(files: Any, path: str) -> bool:
    """Whether a file is not there for this door."""
    try:
        files.read(path)
    except DoorError:
        return True
    return False


# ==== self.state =================================================================


def test_state_two_people_of_one_org_share_its_values_and_another_orgs_person_does_not(world):
    alice, bob, carol = (world.state[name].at('@org') for name in ('alice', 'bob', 'carol'))
    alice.put('k', {'from': 'alice'})
    assert bob.get('k') == {'from': 'alice'}
    bob.put('k', {'from': 'bob'})
    assert alice.get('k') == {'from': 'bob'}

    # carol's org has values of its own
    assert carol.get('k') is None
    carol.put('k', {'from': 'carol'})
    assert alice.get('k') == {'from': 'bob'} and carol.get('k') == {'from': 'carol'}


def test_state_two_members_of_a_team_share_its_values_and_a_non_member_cannot_reach_them(world):
    world.state['alice'].at('@team').put('k', 'dev')
    assert world.state['bob'].at('@team').get('k') == 'dev'
    assert world.state['bob'].at('@Development').get('k') == 'dev'
    assert world.state['bob'].at('=team/team-dev').get('k') == 'dev'

    # dana is in the org but not in the team: her own team's values are others, and the team is refused to her
    assert world.state['dana'].at('@team').get('k') is None
    for word in ('@Development', '=team/team-dev'):
        with pytest.raises(DoorError, match='not a member'):
            world.state['dana'].at(word).get('k')

    # carol's org has a team of the same NAME: hers, never org-1's
    assert world.state['carol'].at('@Development').get('k') is None
    with pytest.raises(DoorError):
        world.state['carol'].at('=team/team-dev').get('k')


def test_state_a_persons_own_values_are_reached_by_no_one_else(world):
    world.state['alice'].at('@me').put('k', 'private')
    # The unscoped door of a person's own run is the person's too
    assert world.state['alice'].get('k') == 'private'
    for name in ('bob', 'dana', 'carol'):
        assert world.state[name].at('@me').get('k') is None, name
        assert world.state[name].get('k') is None, name
        with pytest.raises(DoorError, match='names an identity no door reaches by id'):
            world.state[name].at('=user/alice')
    assert world.state['bob'].at('@team').get('k') is None
    assert world.state['bob'].at('@org').get('k') is None


# ==== self.files =================================================================


def test_files_two_people_of_one_org_share_its_files_and_another_orgs_person_does_not(world):
    alice, bob, carol = (world.files[name].at('@org') for name in ('alice', 'bob', 'carol'))
    alice.write('note.txt', b'from alice')
    assert bob.read('note.txt') == b'from alice'
    bob.write('note.txt', b'from bob')
    assert alice.read('note.txt') == b'from bob'

    assert _missing(carol, 'note.txt')
    carol.write('note.txt', b'from carol')
    assert alice.read('note.txt') == b'from bob' and carol.read('note.txt') == b'from carol'
    assert world.on_disk() == ['orgs/org-1/files/.node-storage/note.txt', 'orgs/org-2/files/.node-storage/note.txt']


def test_files_two_members_of_a_team_share_its_files_and_a_non_member_cannot_reach_them(world):
    world.files['alice'].at('@team').write('note.txt', b'dev')
    assert world.files['bob'].at('@team').read('note.txt') == b'dev'
    assert world.files['bob'].at('@Development').read('note.txt') == b'dev'
    assert world.files['bob'].at('=team/team-dev').read('note.txt') == b'dev'

    assert _missing(world.files['dana'].at('@team'), 'note.txt')
    for word in ('@Development', '=team/team-dev'):
        with pytest.raises(DoorError, match='not a member'):
            world.files['dana'].at(word).read('note.txt')

    assert _missing(world.files['carol'].at('@Development'), 'note.txt')
    with pytest.raises(DoorError):
        world.files['carol'].at('=team/team-dev').read('note.txt')
    assert world.on_disk() == ['teams/team-dev/files/.node-storage/note.txt']


def test_files_a_persons_own_files_are_reached_by_no_one_else(world):
    world.files['alice'].at('@me').write('note.txt', b'private')
    assert world.files['alice'].read('note.txt') == b'private'
    for name in ('bob', 'dana', 'carol'):
        assert _missing(world.files[name].at('@me'), 'note.txt'), name
        assert _missing(world.files[name], 'note.txt'), name
        with pytest.raises(DoorError, match='names an identity no door reaches by id'):
            world.files[name].at('=user/alice')
    assert _missing(world.files['bob'].at('@team'), 'note.txt')
    assert _missing(world.files['bob'].at('@org'), 'note.txt')
    # A path cannot climb out of a person's own folder into another's
    for path in ('../../alice/files/.node-storage/note.txt', '/users/alice/files/.node-storage/org-1/note.txt'):
        with pytest.raises(DoorError):
            world.files['bob'].read(path)
    assert world.on_disk() == ['users/alice/files/.node-storage/org-1/note.txt']


# ==== One person, two orgs =======================================================


def test_a_person_in_two_orgs_has_private_values_and_files_of_their_own_in_each(world):
    # Failing first, for files: a person's folder named no org, so alice's node in org-2 read what her node in
    # org-1 wrote. Her state and her database were already one an org
    here, there = 'alice', 'alice@org-2'
    world.state[here].at('@me').put('k', 'org-1')
    world.files[here].at('@me').write('note.txt', b'org-1')

    assert world.state[there].at('@me').get('k') is None
    assert _missing(world.files[there].at('@me'), 'note.txt')
    assert _missing(world.files[there], 'note.txt')

    world.state[there].at('@me').put('k', 'org-2')
    world.files[there].at('@me').write('note.txt', b'org-2')
    assert world.state[here].at('@me').get('k') == 'org-1'
    assert world.files[here].at('@me').read('note.txt') == b'org-1'
    assert world.files[there].at('@me').read('note.txt') == b'org-2'
    assert world.on_disk() == [
        'users/alice/files/.node-storage/org-1/note.txt',
        'users/alice/files/.node-storage/org-2/note.txt',
    ]
