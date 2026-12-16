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
Who reaches whose database through ``self.database``: four people, real databases, every layer between.

Each person runs a pipeline of their own; a node in it opens the database door with a scope word. The chain is
the real one (rocketlib's door, the engine's gateway, the data channel's dispatch, the doors service, the real
scope resolution, the real owner-to-database map and the real backend); the databases are the server's own for a
server with no provisioner: one SQLite file an owner. What is stood in: the task engine's binding records and
the account layer's yes to a target it is asked about (``FakeAccount``).

The people:

- alice and bob: org-1, both members of team-dev;
- dana: org-1, a member of team-ops only;
- carol: org-2, a member of a team of its own.
"""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, Iterator

import pytest

from ai.account.models import AccountInfo
from ai.egress.doors.targets import TargetResolver

from .test_door_end_to_end import _Client
from .test_service import FakeAccount, FakeEngine, _control


def _person(user: str, org: str, team: str, team_name: str) -> AccountInfo:
    return AccountInfo(
        userId=user,
        organization={
            'id': org,
            'name': org,
            'permissions': [],
            'teams': [{'id': team, 'name': team_name, 'permissions': ['task.data']}],
        },
        teamOrder=[team],
    )


#: binding id -> (person, their org, their default team)
PEOPLE = {
    'alice': _person('alice', 'org-1', 'team-dev', 'Development'),
    'bob': _person('bob', 'org-1', 'team-dev', 'Development'),
    'dana': _person('dana', 'org-1', 'team-ops', 'Operations'),
    'carol': _person('carol', 'org-2', 'team-x', 'Development'),
}


class _World:
    """The doors service on a loop of its own, one binding a person, and each person's ``self.database``."""

    def __init__(self, root: Path) -> None:
        from ai.egress.client import NodeGateway
        from ai.egress.doors import service as service_module
        from ai.egress.doors.database import DatabaseBackend
        from ai.egress.doors.service import DoorsService
        from ai.modules.data import channel as data_channel
        from ai.modules.task import node_doors_channel  # noqa: F401 (registers gw)
        from ai.modules.task.task_channel import ChannelStreams
        from rocketlib.doors import NodeDatabase
        from rocketlib.gateway import _test_gateway

        # Each person's run: a control of their own Play, and the person as its caller
        engine = FakeEngine()
        for name, info in PEOPLE.items():
            org = info.organization['id']
            team = info.organization['teams'][0]['id']
            control = _control(
                control_id=f'=control/{name}',
                key=f'=control/{name}',
                userId=name,
                caller_id=name,
                orgId=org,
                teamId=team,
                env_team=team,
            )
            engine.admit(name, control, info)

        self.root = root
        self.loop = asyncio.new_event_loop()
        ready = threading.Event()

        def run() -> None:
            asyncio.set_event_loop(self.loop)
            self.service = DoorsService(
                engine_of={'e1': engine}.get,
                account=FakeAccount(limits={}),
                # The real map from an owner to its database: a file an owner under the store's root
                resolver=TargetResolver(environ={}, root=lambda: root),
                backends={'database': DatabaseBackend},
            )
            service_module.install(self.service, self.loop)
            ready.set()
            self.loop.run_forever()

        self.thread = threading.Thread(target=run, name='doors-isolation', daemon=True)
        self.thread.start()
        assert ready.wait(30), 'the doors service did not start'
        self._service_module, self._channel = service_module, data_channel
        self._engine = SimpleNamespace(id='task-isolation', engine_id='e1', streams=ChannelStreams())
        self._request_sync = data_channel.task_channel.request_sync
        self._test_gateway = _test_gateway
        data_channel.task_channel.request_sync = self.request_sync
        _test_gateway(NodeGateway())
        self.doors: Dict[str, Any] = {name: NodeDatabase(name) for name in PEOPLE}

    def request_sync(self, command, arguments=None, *, data=None, sink=None, timeout=30.0):
        """What the engine's ``task_channel.request_sync`` does, the request handed to the server's dispatch."""
        from ai.modules.task.task_channel import handle

        message = {'command': command, 'arguments': {**(arguments or {}), 'data': data}}
        answering = handle(self._engine, _Client(), self._engine.streams, message, startup_open=False)
        response = asyncio.run_coroutine_threadsafe(answering, self.loop).result(timeout)
        if not response['success']:
            raise self._channel.ChannelError(command, response['message'])
        payload = (response.get('arguments') or {}).get('data')
        return self._channel.ChannelReply(body=dict(response['body']), data=payload)

    def files(self) -> set:
        """Every database file made, by its path under the store's folder."""
        folder = self.root / '.node-db'
        return {path.relative_to(folder).as_posix() for path in folder.rglob('*.sqlite')}

    def close(self) -> None:
        for door in self.doors.values():
            door.close()
        self._test_gateway(None, unset=True)
        self._channel.task_channel.request_sync = self._request_sync
        asyncio.run_coroutine_threadsafe(self.service.aclose(), self.loop).result(60)
        self._service_module.install(None)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(30)


@pytest.fixture
def world(tmp_path) -> Iterator[_World]:
    made = _World(tmp_path)
    try:
        yield made
    finally:
        made.close()


def _tables(door: Any) -> set:
    return set(door.schema()['tables'])


def _notes(door: Any) -> list:
    return [row['body'] for row in door.read('SELECT body FROM notes ORDER BY body')['rows']]


def _write(door: Any, body: str) -> None:
    door.execute('CREATE TABLE IF NOT EXISTS notes (body TEXT)')
    door.execute('INSERT INTO notes (body) VALUES ($1)', [body])


def test_two_people_of_one_org_share_its_database_and_another_orgs_person_does_not(world):
    alice, bob, carol = (world.doors[name].scope('@org') for name in ('alice', 'bob', 'carol'))
    _write(alice, 'from alice')

    # bob, of the same org, reads what alice wrote and writes beside it
    assert _notes(bob) == ['from alice']
    _write(bob, 'from bob')
    assert _notes(alice) == ['from alice', 'from bob']

    # carol, of another org, has an org database of her own: nothing of org-1 is in it
    assert 'notes' not in _tables(carol)
    _write(carol, 'from carol')
    assert _notes(carol) == ['from carol']
    assert _notes(alice) == ['from alice', 'from bob']
    assert world.files() == {'org-1/org.sqlite', 'org-2/org.sqlite'}


def test_two_members_of_a_team_share_its_database_and_a_non_member_cannot_reach_it(world):
    from rocketlib.doors import DoorRefused

    alice, bob = world.doors['alice'].scope('@team'), world.doors['bob'].scope('@team')
    _write(alice, 'dev: from alice')
    assert _notes(bob) == ['dev: from alice']
    # By the team's name and by its id, the same database
    assert _notes(world.doors['bob'].scope('@Development')) == ['dev: from alice']
    assert _notes(world.doors['bob'].scope('=team/team-dev')) == ['dev: from alice']

    # dana is in the org but not in the team: her own team's database is another one
    dana = world.doors['dana'].scope('@team')
    assert 'notes' not in _tables(dana)
    # and the team she is no member of is refused by name and by id, with nothing opened
    for word in ('@Development', '=team/team-dev'):
        with pytest.raises(DoorRefused) as refused:
            _tables(world.doors['dana'].scope(word))
        assert 'not a member' in str(refused.value), word

    # carol's org has a team of the same NAME: it is her org's team, never org-1's
    carol = world.doors['carol'].scope('@Development')
    assert 'notes' not in _tables(carol)
    with pytest.raises(DoorRefused):
        _tables(world.doors['carol'].scope('=team/team-dev'))
    assert 'org-1/team-team-dev.sqlite' in world.files()
    assert 'org-2/team-team-dev.sqlite' not in world.files()


def test_a_persons_own_database_is_reached_by_no_one_else(world):
    from rocketlib.doors import DoorError

    alice = world.doors['alice'].scope('@me')
    _write(alice, 'private to alice')
    assert _notes(alice) == ['private to alice']

    # Every other person's @me is a database of their own: a teammate's, an org-mate's and a stranger's alike
    for name in ('bob', 'dana', 'carol'):
        assert 'notes' not in _tables(world.doors[name].scope('@me')), name

    # No word reaches another person's database by id: the node's door refuses the word before it is sent (the
    # server refuses it too: test_service's open refusals)
    for name in ('bob', 'dana', 'carol'):
        with pytest.raises(DoorError, match='names an identity no door reaches by id'):
            world.doors[name].scope('=user/alice')

    # The team's and the org's databases hold nothing of it
    assert 'notes' not in _tables(world.doors['bob'].scope('@team'))
    assert 'notes' not in _tables(world.doors['bob'].scope('@org'))
    assert _notes(alice) == ['private to alice']
    assert 'org-1/user-alice.sqlite' in world.files()
