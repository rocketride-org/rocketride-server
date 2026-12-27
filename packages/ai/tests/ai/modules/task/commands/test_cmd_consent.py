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
``rrext_consent``: answering a run's question, asking an admin, listing, revoking and refusing.

The mixin runs beside the credentials commands (whose caller and reach it reads), over the in-memory keyring and
consent store of ``test_consent``, and each answer is followed by the server's own start, which then runs or asks
again:

- ``answer`` for the caller's own connection, and the next start runs; a team's connection answered by a member is
  refused, naming it, and nothing is written; a trust of the publisher is refused for a node that is not a platform
  node.
- ``request`` stores a waiting request the team's admin sees in ``list`` and answers (the member's start then runs)
  or refuses; a member cannot refuse or revoke it. A start asked again says the request waits; asked again, the
  request is refreshed, not doubled. A refusal ends no run.
- ``revoke`` ends the live runs that rested on the grant, in every server process (two task servers on one bus),
  and makes the next start ask again; a run another grant still covers goes on, and a team's revoke leaves a
  member's run on their own connection. Each revoke is a request of its own, with the nodes as a hosted server has
  them (``test_consent.rail``: the rail served them to each start's request alone).
- A server with no consent store refuses the command; an unknown subcommand is refused naming the others; a key
  whose endpoints scope is fixed cannot send it.
"""

from __future__ import annotations

import asyncio
import contextvars
import copy
from types import SimpleNamespace
from typing import Any, Dict, List, Tuple

import pytest

from ai.account.server_bus import MemoryServerBus, install_server_bus
from ai.credentials.consent import set_consent_backend
from ai.modules.task.commands.cmd_consent import NOT_YOURS_TO_ANSWER, SUBCOMMANDS, ConsentCommands
from ai.modules.task.commands.cmd_credentials import CredentialsCommands
from ai.modules.task.task_conn import SCOPED_KEY_COMMANDS, TaskConn
from ai.modules.task.types import TaskError

from .. import test_consent as harness
from ..test_consent import (
    ADMIN,
    CUSTOM,
    HOME,
    MEMBER,
    ORG,
    PUB,
    USER,
    _asked,
    _node,
    _person,
    _published,
    _ran,
    _stored,
    consents,
    nodes,
    rail,
    ring,
    roles,
)
from ..test_task_engine_sharing import _server

catalog = harness.catalog
engines = harness.engines
deployments = harness.deployments
serving = harness.serving

# The fixtures this module takes from the start's harness, named so pytest finds them here
__all__ = ['consents', 'nodes', 'rail', 'ring', 'roles']


class _Conn(ConsentCommands, CredentialsCommands):
    """The consent mixin beside the credentials one, as TaskConn holds both."""


def _conn(user: str) -> _Conn:
    """The mixins alone, the person's session set, answering as the DAP base does."""
    conn = _Conn.__new__(_Conn)
    CredentialsCommands.__init__(conn, 1, None, None)
    ConsentCommands.__init__(conn, 1, None, None)
    conn._account_info = _person(user)
    conn._server = None
    conn.build_response = lambda request, body=None: {'success': True, 'body': body}
    return conn


async def _call(conn: _Conn, subcommand: str, **arguments: Any) -> Dict[str, Any]:
    """One ``rrext_consent`` subcommand; its answer's body."""
    arguments['subcommand'] = subcommand
    response = await conn.on_rrext_consent({'type': 'request', 'command': 'rrext_consent', 'arguments': arguments})
    return response['body']


async def _outcome(call) -> Any:
    """What ``call`` answered, or what it raised."""
    try:
        return await call
    except Exception as raised:
        return raised


def _back(asked: Dict[str, Any], *only: str) -> Dict[str, Any]:
    """An answer's arguments from a question: its subject, and its uses (only those of the nodes named)."""
    uses = [copy.deepcopy(use) for use in asked['uses'] if not only or use['node'] in only]
    return {'subject': dict(asked['subject']), 'uses': uses}


def _names(records: List[Dict[str, Any]]) -> List[Any]:
    """Each record's ``(state, owner kind, subject kind, connection names)``."""
    return [
        (record['state'], record['owner']['kind'], record['subject']['kind'], [use['name'] for use in record['uses']])
        for record in records
    ]


# =============================================================================
# ANSWER
# =============================================================================


@pytest.mark.asyncio
async def test_an_answer_for_my_own_connection_lets_the_next_start_run(catalog, engines, nodes, ring, consents, roles):
    ring.add('row-1', 'user', USER)
    asked = _asked(await _published(_server(), _stored()))

    answered = await _call(_conn(USER), 'answer', scope='subject', **_back(asked))

    assert answered['refused'] == []
    assert _names(answered['grants']) == [('granted', 'user', 'pipeline', ['Docs'])]
    grant = answered['grants'][0]
    assert grant['subject'] == {
        'kind': 'pipeline',
        'publisherOrgId': PUB,
        'publisher': 'pubdev',
        'publisherName': 'Pub Analytics',
        'name': 'pubdev.docBrain',
        'title': 'Doc brain agent',
        'version': 3,
    }
    assert (grant['owner']['id'], grant['answeredBy'], grant['requestedBy']) == (USER, USER, None)
    assert _ran(await _published(_server(), _stored()))


@pytest.mark.asyncio
async def test_the_list_shows_each_grant_and_request_by_its_publishers_name_and_its_agents(
    catalog, engines, nodes, ring, consents, roles
):
    """The allowed list names the organization that published the agent and the agent itself, beside their ids."""
    ring.add('row-1', 'user', USER)
    ring.add('row-team', 'team', HOME, 'Notes')
    asked = _asked(await _published(_server(), _stored(_node(), _node('store_2', connection='Notes'))))
    await _call(_conn(USER), 'answer', scope='subject', **_back(asked, 'store_1'))
    await _call(_conn(USER), 'request', **_back(asked, 'store_2'))

    mine = await _call(_conn(USER), 'list')
    theirs = await _call(_conn(ADMIN), 'list')

    shown = [
        (record['subject']['publisherName'], record['subject']['title'], record['subject']['name'])
        for record in [*mine['grants'], *theirs['requests']]
    ]
    assert shown == [('Pub Analytics', 'Doc brain agent', 'pubdev.docBrain')] * 2


@pytest.mark.asyncio
async def test_a_member_cannot_answer_for_the_teams_connection(catalog, engines, nodes, ring, consents, roles):
    ring.add('row-team', 'team', HOME)
    asked = _asked(await _published(_server(), _stored(), user=MEMBER))

    answered = await _call(_conn(MEMBER), 'answer', scope='subject', **_back(asked))

    assert answered['grants'] == []
    assert answered['refused'] == [
        {'type': 'qdrant', 'name': 'Docs', 'connectionId': 'row-team', 'text': 'is not a connection you may allow'}
    ]
    assert consents.records == []


@pytest.mark.asyncio
async def test_a_trust_of_the_publisher_is_refused_for_a_node_that_is_not_a_platform_node(
    catalog, engines, nodes, ring, consents, roles
):
    ring.add('row-2', 'user', USER, 'Notes')
    asked = _asked(await _published(_server(), _stored(_node('store_2', CUSTOM, 'Notes'))))

    answered = await _call(_conn(USER), 'answer', scope='publisher', **_back(asked))

    assert answered['grants'] == [] and [use['connectionId'] for use in answered['refused']] == ['row-2']
    assert 'not a platform node' in answered['refused'][0]['text']


@pytest.mark.asyncio
async def test_an_answer_for_a_node_that_is_not_a_platform_node_keeps_the_level_that_owns_it(
    catalog, engines, nodes, ring, consents, roles, monkeypatch
):
    """The answer sends the use back as the question gave it, the node's level included: the next start runs."""
    ring.add('row-2', 'user', USER, 'Notes')
    harness._serve_custom(monkeypatch, 1, 'a' * 64, f'=team/{HOME}')
    pipeline = _stored(_node('store_2', CUSTOM, 'Notes'))
    asked = _asked(await harness._sent(_server(), pipeline))

    answered = await _call(_conn(USER), 'answer', scope='subject', **_back(asked))

    assert [use.get('nodeLevel') for use in answered['grants'][0]['uses']] == [f'=team/{HOME}']
    assert _ran(await harness._sent(_server(), pipeline))


@pytest.mark.asyncio
async def test_an_answer_never_names_another_organizations_version_that_is_not_in_the_store(
    catalog, engines, nodes, ring, consents, roles
):
    """A subject is the client's to name: the reply shows a version's own name only for one the store lists."""
    ring.add('row-1', 'user', USER)
    asked = _asked(await _published(_server(), _stored()))
    back = _back(asked)
    back['subject'] = {**back['subject'], 'name': 'pubdev.payroll', 'version': 1}

    answered = await _call(_conn(USER), 'answer', scope='subject', **back)

    assert answered['grants'][0]['subject']['title'] is None
    # The store's own agent is named as before
    listed = await _call(_conn(USER), 'answer', scope='subject', **_back(asked))
    assert listed['grants'][0]['subject']['title'] == 'Doc brain agent'


@pytest.mark.asyncio
async def test_a_subject_whose_developer_id_no_publisher_can_hold_is_refused(
    catalog, engines, nodes, ring, consents, roles
):
    """A developer id is at most 64 characters: a longer one names no publisher, and nothing is written for it."""
    ring.add('row-1', 'user', USER)
    back = _back(_asked(await _published(_server(), _stored())))
    back['subject'] = {**back['subject'], 'name': f'{"x" * 65}.docBrain'}

    refused = await _outcome(_call(_conn(USER), 'answer', scope='subject', **back))

    assert isinstance(refused, TaskError) and refused.field == 'subject', refused
    assert consents.records == []


# =============================================================================
# REQUEST, LIST, REFUSE
# =============================================================================


@pytest.mark.asyncio
async def test_a_members_request_waits_for_the_admin_who_answers_it(catalog, engines, nodes, ring, consents, roles):
    ring.add('row-team', 'team', HOME)
    asked = _asked(await _published(_server(), _stored(), user=MEMBER))

    requested = await _call(_conn(MEMBER), 'request', **_back(asked))
    assert requested['refused'] == []
    assert _names(requested['requests']) == [('waiting', 'team', 'pipeline', ['Docs'])]

    # The member sees none of it: it is the team's; the admin sees the request
    assert await _call(_conn(MEMBER), 'list') == {'grants': [], 'requests': []}
    listed = await _call(_conn(ADMIN), 'list')
    assert listed['grants'] == []
    assert _names(listed['requests']) == [('waiting', 'team', 'pipeline', ['Docs'])]
    assert (listed['requests'][0]['owner'], listed['requests'][0]['requestedBy']) == (
        {'kind': 'team', 'id': HOME, 'name': 'Team-1'},
        MEMBER,
    )

    # The admin answers it from the request: the request goes, the grant keeps who asked, the member's start runs
    request = listed['requests'][0]
    answered = await _call(
        _conn(ADMIN), 'answer', scope='subject', subject={**request['subject']}, uses=request['uses']
    )
    assert answered['refused'] == []
    after = await _call(_conn(ADMIN), 'list')
    assert after['requests'] == []
    assert _names(after['grants']) == [('granted', 'team', 'pipeline', ['Docs'])]
    assert (after['grants'][0]['requestedBy'], after['grants'][0]['answeredBy']) == (MEMBER, ADMIN)
    assert _ran(await _published(_server(), _stored(), user=MEMBER))


@pytest.mark.asyncio
async def test_a_waiting_request_names_who_asked_by_their_display_name(
    catalog, engines, nodes, ring, consents, roles, monkeypatch
):
    """The store says how the member who asked is shown; the listing carries it beside their id."""
    ring.add('row-team', 'team', HOME)
    asked = _asked(await _published(_server(), _stored(), user=MEMBER))
    await _call(_conn(MEMBER), 'request', **_back(asked))
    listing = consents.listing

    def named(**arguments):
        return [SimpleNamespace(**{**r.__dict__, 'requested_by_name': 'Member Mo'}) for r in listing(**arguments)]

    monkeypatch.setattr(consents, 'listing', named)

    listed = await _call(_conn(ADMIN), 'list')

    request = listed['requests'][0]
    assert (request['requestedBy'], request.get('requestedByName')) == (MEMBER, 'Member Mo')


@pytest.mark.asyncio
async def test_a_request_keeps_the_servers_description_of_each_use_never_the_members(
    catalog, engines, nodes, ring, consents, roles, monkeypatch
):
    """The admin reads and answers the stored request: its node's title, its type's label and the level that owns a
    node that is not a platform node are the server's, whatever the member sent.
    """
    from ai.modules.task import task_credentials

    ring.add('row-team', 'team', HOME, 'Notes')
    harness._serve_custom(monkeypatch, 1, 'a' * 64, f'=team/{HOME}')
    asked = _asked(await harness._sent(_server(), _stored(_node('store_2', CUSTOM, 'Notes')), user=MEMBER))
    back = _back(asked)
    back['uses'][0].update(title='OpenAI Chat', label='OpenAI', nodeLevel=f'=user/{MEMBER}')

    requested = await _call(_conn(MEMBER), 'request', **back)

    [use] = requested['requests'][0]['uses']
    assert (use.get('title'), use.get('label'), use.get('nodeLevel')) == (
        task_credentials.node_title({}, CUSTOM),
        'Qdrant',
        f'=team/{HOME}',
    )


@pytest.mark.asyncio
async def test_an_admin_refuses_a_request_and_a_member_cannot(catalog, engines, nodes, ring, consents, roles):
    ring.add('row-team', 'team', HOME)
    asked = _asked(await _published(_server(), _stored(), user=MEMBER))
    record = (await _call(_conn(MEMBER), 'request', **_back(asked)))['requests'][0]

    refused = await _outcome(_call(_conn(MEMBER), 'refuse', id=record['id']))
    assert isinstance(refused, PermissionError) and str(refused) == NOT_YOURS_TO_ANSWER
    # A request is not a grant: revoke does not reach it
    assert isinstance(await _outcome(_call(_conn(ADMIN), 'revoke', id=record['id'])), PermissionError)

    assert await _call(_conn(ADMIN), 'refuse', id=record['id']) == {'id': record['id'], 'refused': True}
    assert (await _call(_conn(ADMIN), 'list'))['requests'] == []
    # Nothing was allowed: the member is asked again
    _asked(await _published(_server(), _stored(), user=MEMBER))


@pytest.mark.asyncio
async def test_a_request_for_my_own_connection_is_refused_as_mine_to_answer(
    catalog, engines, nodes, ring, consents, roles
):
    ring.add('row-1', 'user', USER)
    asked = _asked(await _published(_server(), _stored()))

    requested = await _call(_conn(USER), 'request', **_back(asked))

    assert requested['requests'] == [] and [use['connectionId'] for use in requested['refused']] == ['row-1']


@pytest.mark.asyncio
async def test_a_use_with_a_waiting_request_says_when_it_was_asked_and_of_which_levels_admins(
    catalog, engines, nodes, ring, consents, roles
):
    """Asked again after "Ask an admin", the question says a request waits, so it is not offered as a first one; a
    second request refreshes the one waiting, and a use wider than the request is asked as new.
    """
    ring.add('row-team', 'team', HOME)
    ts = _server()
    first = _asked(await _published(ts, _stored(), user=MEMBER))
    assert 'requested' not in first['uses'][0]
    await _call(_conn(MEMBER), 'request', **_back(first))

    again = _asked(await _published(ts, _stored(), user=MEMBER))

    assert again['uses'][0].get('requested') == {'at': '2026-12-20T09:30:00Z', 'of': 'team'}
    await _call(_conn(MEMBER), 'request', **_back(again))
    assert [record.state for record in consents.records] == ['waiting']
    wider = _asked(await _published(ts, _stored(_node(collection='payroll')), user=MEMBER))
    assert 'requested' not in wider['uses'][0]


# =============================================================================
# REVOKE
# =============================================================================


@pytest.mark.asyncio
async def test_revoking_a_grant_makes_the_next_start_ask(catalog, engines, nodes, ring, consents, roles):
    ring.add('row-1', 'user', USER)
    asked = _asked(await _published(_server(), _stored()))
    grant = (await _call(_conn(USER), 'answer', scope='publisher', **_back(asked)))['grants'][0]
    assert grant['subject']['kind'] == 'publisher' and grant['subject']['name'] == ''
    assert _ran(await _published(_server(), _stored(), name='pubdev.leads'))

    # Another person cannot revoke it
    assert isinstance(await _outcome(_call(_conn(MEMBER), 'revoke', id=grant['id'])), PermissionError)

    assert await _call(_conn(USER), 'revoke', id=grant['id']) == {'id': grant['id'], 'revoked': True}
    assert (await _call(_conn(USER), 'list'))['grants'] == []
    _asked(await _published(_server(), _stored(), name='pubdev.leads'))


# =============================================================================
# A REVOKE ENDS THE RUNS IT ALLOWED
# =============================================================================


def _stops(ts) -> List[Tuple[str, str]]:
    """Every stop the server starts, as ``(control key, reason)``; each stop still runs."""
    stopped: List[Tuple[str, str]] = []
    original = ts.stop_task

    async def stop(key, reason='user'):
        stopped.append((key, reason))
        return await original(key, reason=reason)

    ts.stop_task = stop
    return stopped


async def _drain(*servers) -> None:
    """Let the bus hops, and every stop the servers started in the background, run to their end."""
    for _ in range(10):
        await asyncio.sleep(0)
        pending = [task for ts in servers for task in list(ts._release_tasks)]
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)


def _on(ts, user: str) -> _Conn:
    """The person's connection to the server process ``ts``, as TaskConn sets its server."""
    conn = _conn(user)
    conn._server = ts
    return conn


async def _allowed(ts, user: str, scope: str = 'subject', **published: Any) -> Dict[str, Any]:
    """The person's answer to the question a start of the agent asks, for ``scope``; the grant written."""
    asked = _asked(await _published(ts, _stored(), user=user, **published))
    return (await _call(_on(ts, user), 'answer', scope=scope, **_back(asked)))['grants'][0]


async def _revoke(ts, user: str, record_id: str) -> Dict[str, Any]:
    """
    ``revoke`` as the server serves it: a request of its own, in a context of its own.

    The nodes a run's start resolved from the rail were served to that start's request alone (``rail``), so the
    revoke sees none of them.
    """
    return await asyncio.create_task(_call(_on(ts, user), 'revoke', id=record_id), context=contextvars.Context())


@pytest.mark.asyncio
async def test_revoking_a_grant_ends_the_live_run_it_allowed_and_the_next_start_asks(
    catalog, engines, nodes, rail, ring, consents, roles
):
    """Failing first: a revoke stopped only the next start; the run already going kept running."""
    ring.add('row-1', 'user', USER)
    ts = _server()
    grant = await _allowed(ts, USER)
    control = await _published(ts, _stored())
    stopped = _stops(ts)

    revoked = await _revoke(ts, USER, grant['id'])
    await _drain(ts)

    assert stopped == [(control.key, 'consent revoked')]
    assert revoked == {'id': grant['id'], 'revoked': True, 'ended': 1}
    assert not control.live
    _asked(await _published(ts, _stored()))


@pytest.mark.asyncio
async def test_stopping_trusting_a_publisher_ends_the_runs_of_each_of_its_agents_and_no_other(
    catalog, engines, nodes, rail, ring, consents, roles
):
    """Failing first: "Stop trusting" left every agent of the publisher running."""
    ring.add('row-1', 'user', USER)
    ts = _server()
    trust = await _allowed(ts, USER, 'publisher')
    brain = await _published(ts, _stored())
    leads = await _published(ts, {**_stored(), 'project_id': 'leads'}, name='pubdev.leads')
    # The person's own organization's agent never asked: nothing it runs on rests on the trust
    own = await _published(ts, _stored(), publisher=ORG, name='acme.docBrain')
    stopped = _stops(ts)

    await _revoke(ts, USER, trust['id'])
    await _drain(ts)

    assert sorted(stopped) == sorted([(brain.key, 'consent revoked'), (leads.key, 'consent revoked')])
    assert own.live


@pytest.mark.asyncio
@pytest.mark.parametrize('revoked', ['publisher', 'subject'], ids=['trust revoked', 'agent grant revoked'])
async def test_a_run_another_grant_still_covers_is_not_ended(
    catalog, engines, nodes, rail, ring, consents, roles, revoked
):
    """A grant for the agent beside a trust of its publisher: revoking either one leaves the run the other covers."""
    ring.add('row-1', 'user', USER)
    ts = _server()
    asked = _asked(await _published(ts, _stored()))
    grants = {
        scope: (await _call(_on(ts, USER), 'answer', scope=scope, **_back(asked)))['grants'][0]
        for scope in ('publisher', 'subject')
    }
    control = await _published(ts, _stored())
    stopped = _stops(ts)

    await _revoke(ts, USER, grants[revoked]['id'])
    await _drain(ts)

    assert stopped == [] and control.live


@pytest.mark.asyncio
async def test_revoking_a_teams_grant_ends_its_members_runs_on_the_teams_connection_alone(
    catalog, engines, nodes, rail, ring, consents, roles
):
    """Failing first: the team's admin revoked, and the member's run on the team's connection kept going.

    A member who overrides the name with their own connection runs on their own grant, which the team's revoke
    leaves.
    """
    ring.add('row-team', 'team', HOME)
    ring.add('row-1', 'user', USER)
    ts = _server()
    asked = _asked(await _published(ts, _stored(), user=MEMBER))
    team = (await _call(_on(ts, ADMIN), 'answer', scope='subject', **_back(asked)))['grants'][0]
    await _allowed(ts, USER)
    member = await _published(ts, _stored(), user=MEMBER)
    own = await _published(ts, _stored(), user=USER)
    stopped = _stops(ts)

    revoked = await _revoke(ts, ADMIN, team['id'])
    await _drain(ts)

    assert stopped == [(member.key, 'consent revoked')]
    assert revoked['ended'] == 1 and own.live


def _pushes(ts) -> List[str]:
    """Every person whose sessions the server is told to refresh (``push_account_update``), in order."""
    pushed: List[str] = []

    async def push(user_id: str) -> None:
        pushed.append(user_id)

    ts.push_account_update = push
    return pushed


@pytest.mark.asyncio
@pytest.mark.parametrize('settled', ['answer', 'refuse'], ids=['allowed', 'refused'])
async def test_an_admins_answer_to_a_request_refreshes_the_sessions_of_the_member_who_asked(
    catalog, engines, nodes, ring, consents, roles, settled
):
    """The member's waiting screen hears the answer: their sessions are refreshed, the admin's and nobody else's not."""
    ring.add('row-team', 'team', HOME)
    ts = _server()
    pushed = _pushes(ts)
    asked = _asked(await _published(ts, _stored(), user=MEMBER))
    record = (await _call(_on(ts, MEMBER), 'request', **_back(asked)))['requests'][0]
    assert pushed == []

    if settled == 'answer':
        await _call(_on(ts, ADMIN), 'answer', scope='subject', subject={**record['subject']}, uses=record['uses'])
    else:
        await _call(_on(ts, ADMIN), 'refuse', id=record['id'])

    assert pushed == [MEMBER]


@pytest.mark.asyncio
@pytest.mark.parametrize('settled', ['answer', 'refuse'], ids=['allowed', 'refused'])
async def test_an_admins_answer_reaches_the_member_who_asked_on_another_server_process(
    catalog, engines, nodes, ring, consents, roles, bus, settled
):
    """The member waits on another process than the admin's: that process refreshes their sessions too, once."""
    ring.add('row-team', 'team', HOME)
    writer, other = _server(), _server()
    writer.subscribe_server_bus()
    other.subscribe_server_bus()
    try:
        here, there = _pushes(writer), _pushes(other)
        asked = _asked(await _published(other, _stored(), user=MEMBER))
        record = (await _call(_on(other, MEMBER), 'request', **_back(asked)))['requests'][0]

        if settled == 'answer':
            await _call(
                _on(writer, ADMIN), 'answer', scope='subject', subject={**record['subject']}, uses=record['uses']
            )
        else:
            await _call(_on(writer, ADMIN), 'refuse', id=record['id'])
        await _drain(writer, other)

        assert (here, there) == ([MEMBER], [MEMBER])
    finally:
        writer.unsubscribe_server_bus()
        other.unsubscribe_server_bus()


@pytest.mark.asyncio
async def test_an_answer_for_my_own_connection_refreshes_no_session(catalog, engines, nodes, ring, consents, roles):
    """Nobody waits on an answer the person gave themself."""
    ring.add('row-1', 'user', USER)
    ts = _server()
    pushed = _pushes(ts)

    await _allowed(ts, USER)

    assert pushed == []


@pytest.mark.asyncio
async def test_refusing_a_request_ends_nothing(catalog, engines, nodes, ring, consents, roles):
    """Nothing ran on a waiting request: the admin's refusal ends no run, and says no count."""
    ring.add('row-team', 'team', HOME)
    ts = _server()
    record = (await _call(_conn(MEMBER), 'request', **_back(_asked(await _published(ts, _stored(), user=MEMBER)))))[
        'requests'
    ][0]
    stopped = _stops(ts)

    assert await _call(_on(ts, ADMIN), 'refuse', id=record['id']) == {'id': record['id'], 'refused': True}
    await _drain(ts)
    assert stopped == []


@pytest.fixture
def bus():
    """A fresh in-process server bus, so no subscription outlives its test."""
    fresh = MemoryServerBus()
    install_server_bus(fresh)
    yield fresh
    install_server_bus(None)


@pytest.mark.asyncio
async def test_a_revoke_on_one_server_process_ends_the_run_another_process_holds(
    catalog, engines, nodes, rail, ring, consents, roles, bus
):
    """Failing first: only the process that took the revoke could have ended a run; another process's run went on.

    Two task servers on one in-process bus stand for two processes of one server, each skipping its own message.
    """
    ring.add('row-1', 'user', USER)
    writer, other = _server(), _server()
    writer.subscribe_server_bus()
    other.subscribe_server_bus()
    try:
        grant = await _allowed(other, USER)
        control = await _published(other, _stored())
        stopped = _stops(other)

        revoked = await _revoke(writer, USER, grant['id'])
        await _drain(writer, other)

        assert stopped == [(control.key, 'consent revoked')]
        # The reply counts the writing process's own runs; the other process ends its own
        assert revoked.get('ended') == 0
    finally:
        writer.unsubscribe_server_bus()
        other.unsubscribe_server_bus()


# =============================================================================
# A SESSION THAT CHANGES WHILE A REQUEST RUNS
# =============================================================================


def _changes_after_first(conn: _Conn, consents: Any, call: str) -> None:
    """Make the session change (a right taken away) while the store's first ``call`` of the request runs."""
    first = getattr(consents, call)

    def changed(**arguments: Any) -> Any:
        answer = first(**arguments)
        conn._credentials_acts_for = lambda caller: False
        return answer

    setattr(consents, call, changed)


@pytest.mark.asyncio
async def test_an_answer_writes_no_owners_grant_after_the_session_changes(
    catalog, engines, nodes, ring, consents, roles
):
    ring.add('row-team', 'team', HOME)
    ring.add('row-org', 'org', ORG, 'Notes')
    asked = _asked(await _published(_server(), _stored(_node(), _node('store_2', connection='Notes')), user=ADMIN))
    conn = _conn(ADMIN)
    _changes_after_first(conn, consents, 'grant')

    refused = await _outcome(_call(conn, 'answer', scope='subject', **_back(asked)))

    assert isinstance(refused, PermissionError)
    assert len(consents.records) == 1
    # The grant written before the change stands, and the refusal says so
    assert 'nothing was changed' not in str(refused) and 'before' in str(refused)


@pytest.mark.asyncio
async def test_an_answer_cut_short_by_a_session_change_still_tells_the_member_whose_request_it_answered(
    catalog, engines, nodes, ring, consents, roles
):
    """The first owner's grant answered the member's request and stands: the member hears of it."""
    ring.add('row-team', 'team', HOME)
    ring.add('row-org', 'org', ORG, 'Notes')
    ts = _server()
    pushed = _pushes(ts)
    asked = _asked(await _published(ts, _stored(_node(), _node('store_2', connection='Notes')), user=MEMBER))
    requests = (await _call(_on(ts, MEMBER), 'request', **_back(asked)))['requests']
    assert len(requests) == 2
    conn = _on(ts, ADMIN)
    _changes_after_first(conn, consents, 'grant')

    uses = [use for record in requests for use in record['uses']]
    refused = await _outcome(_call(conn, 'answer', scope='subject', subject={**requests[0]['subject']}, uses=uses))

    assert isinstance(refused, PermissionError)
    assert pushed == [MEMBER]


@pytest.mark.asyncio
async def test_a_request_writes_no_owners_request_after_the_session_changes(
    catalog, engines, nodes, ring, consents, roles
):
    ring.add('row-team', 'team', HOME)
    ring.add('row-org', 'org', ORG, 'Notes')
    asked = _asked(await _published(_server(), _stored(_node(), _node('store_2', connection='Notes')), user=MEMBER))
    conn = _conn(MEMBER)
    _changes_after_first(conn, consents, 'request')

    refused = await _outcome(_call(conn, 'request', **_back(asked)))

    assert isinstance(refused, PermissionError)
    assert len(consents.records) == 1
    # The request written before the change stands, and the refusal says so
    assert 'nothing was changed' not in str(refused) and 'before' in str(refused)


@pytest.mark.asyncio
async def test_the_list_is_not_answered_after_the_session_changes(catalog, engines, nodes, ring, consents, roles):
    ring.add('row-team', 'team', HOME)
    asked = _asked(await _published(_server(), _stored(), user=MEMBER))
    await _call(_conn(MEMBER), 'request', **_back(asked))
    conn = _conn(ADMIN)
    _changes_after_first(conn, consents, 'listing')

    listed = await _outcome(_call(conn, 'list'))

    assert isinstance(listed, PermissionError)


# =============================================================================
# THE COMMAND
# =============================================================================


@pytest.mark.asyncio
async def test_a_server_with_no_consent_store_refuses_the_command(roles):
    set_consent_backend(None)
    refused = await _outcome(_call(_conn(USER), 'list'))
    assert isinstance(refused, TaskError) and refused.code == TaskError.INVALID_ARGUMENT
    assert 'asks for no consent' in str(refused)


@pytest.mark.asyncio
async def test_an_unknown_subcommand_is_refused_naming_the_others(consents, roles):
    refused = await _outcome(_call(_conn(USER), 'grant'))
    assert isinstance(refused, TaskError) and getattr(refused, 'field', None) == 'subcommand'
    assert str(refused) == f'rrext_consent takes a subcommand: {", ".join(SUBCOMMANDS)}'


def test_the_connection_serves_the_command_and_a_scoped_key_cannot_send_it():
    assert TaskConn.on_rrext_consent is ConsentCommands.on_rrext_consent
    assert 'rrext_consent' not in SCOPED_KEY_COMMANDS


# =============================================================================
# A KEYRING FAULT
# =============================================================================


@pytest.mark.asyncio
async def test_a_keyring_file_fault_during_a_consent_command_names_no_server_path(consents, monkeypatch):
    """The keyring's fault, which names its files by host path, goes to the server log; the caller gets no path."""
    from ai.credentials.keyring import CredentialsFileError
    from ai.modules.task.commands import cmd_consent
    from ai.modules.task.commands.cmd_credentials import KEYRING_FAULT_TEXT

    logged: List[str] = []
    monkeypatch.setattr(cmd_consent, 'warning', logged.append)

    async def unreadable(request, args):
        raise CredentialsFileError('The keyring key file /srv/rocketride/credentials.key is missing')

    conn = _conn(USER)
    conn._consent_list = unreadable

    refused = await _outcome(_call(conn, 'list'))

    assert isinstance(refused, RuntimeError) and not isinstance(refused, CredentialsFileError)
    assert str(refused) == KEYRING_FAULT_TEXT
    assert 'credentials.key' not in str(refused) and '/srv' not in str(refused)
    assert refused.__cause__ is None and refused.__suppress_context__
    assert any('consent.list' in msg and '/srv/rocketride/credentials.key' in msg for msg in logged)
