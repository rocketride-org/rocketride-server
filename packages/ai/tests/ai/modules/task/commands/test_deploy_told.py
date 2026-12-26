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

"""Everyone who watches learns of a stored version and of a moved rung, whatever happens after it."""

import json
from unittest.mock import AsyncMock

import pytest

from ai.modules.task.commands import cmd_deploy
from ai.modules.task.commands.cmd_deploy import _DEPLOY_DONE_SESSION_CHANGED
from ai.modules.task.types import SessionChanged

from .test_cmd_deploy import PIPE, _account_info, _make_conn, account_stub, any_readme  # noqa: F401 - fixtures

# Its pipes carry no README, which is not what this file is about
pytestmark = pytest.mark.usefixtures('any_readme')


def _told(conn):
    """The ``(action, audience)`` of every deploy event sent, in order."""
    events = [call.args[1]['body'] for call in conn._server.broadcast_server_event.await_args_list]
    assert {(event['orgId'], event['projectId']) for event in events} <= {('org-1', 'acme.proj-1')}
    return [(event['action'], event['teamId']) for event in events]


# ==== a stored version =====================================================


def _files_fail(stub, monkeypatch):
    monkeypatch.setattr(cmd_deploy, 'write_pipe_content', AsyncMock(side_effect=OSError('disk full')))
    return 'deploy failed while storing the bundle content .version 3 marked failed.: disk full'


def _the_mark_fails_too(stub, monkeypatch):
    _files_fail(stub, monkeypatch)
    stub.set_artifact_state.side_effect = RuntimeError('registry down')
    return 'could not be marked failed: registry down'


def _ready_fails(stub, monkeypatch):
    monkeypatch.setattr(cmd_deploy, 'write_pipe_content', AsyncMock(return_value=[]))
    stub.review_ladder = False
    stub.set_artifact_state.side_effect = RuntimeError('registry down')
    return 'registry down'


def _audit_fails(stub, monkeypatch):
    monkeypatch.setattr(cmd_deploy, 'write_pipe_content', AsyncMock(return_value=[]))
    stub.audit.side_effect = RuntimeError('no audit')
    return 'no audit'


def _bundle_request(monkeypatch):
    """One add that carries a bundle, so its files are stored."""
    from .test_cmd_deploy import LISTED, _bundle

    return {'pipeline': LISTED, 'data': _bundle(LISTED, {'docs/README.md': '# hi'})}


@pytest.mark.asyncio
@pytest.mark.parametrize('breaks', [_files_fail, _the_mark_fails_too, _ready_fails, _audit_fails])
@pytest.mark.parametrize('broadcast_fails', [False, True], ids=['', 'the event fails too'])
async def test_a_version_that_was_stored_is_told_whatever_fails_after_it(
    breaks,
    broadcast_fails,
    account_stub,  # noqa: F811
    monkeypatch,
):
    """And the caller reads the error of what failed, also when the event cannot be sent."""
    said = breaks(account_stub, monkeypatch)
    conn = _make_conn(_account_info())
    if broadcast_fails:
        conn._server.broadcast_server_event.side_effect = ConnectionError('no bus')

    with pytest.raises(Exception, match=said):
        await conn._deploy_add_pipe({}, _bundle_request(monkeypatch))

    assert _told(conn) == [('add', '')]


@pytest.mark.asyncio
async def test_the_event_goes_out_after_the_version_was_marked_failed(account_stub, monkeypatch):  # noqa: F811
    """Whoever reads the version on the event sees the state it will keep."""
    _files_fail(account_stub, monkeypatch)
    conn = _make_conn(_account_info())
    order = []
    account_stub.set_artifact_state.side_effect = lambda *args: order.append(args[3])
    conn._server.broadcast_server_event.side_effect = lambda *_args, **_kwargs: order.append('told')

    with pytest.raises(ValueError, match='disk full'):
        await conn._deploy_add_pipe({}, _bundle_request(monkeypatch))

    assert order == ['failed', 'told']


@pytest.mark.asyncio
async def test_a_good_add_is_told_once_and_one_refused_before_a_version_exists_never(account_stub):  # noqa: F811
    conn = _make_conn(_account_info())
    await conn._deploy_add_pipe({}, {'pipeline': PIPE})
    assert _told(conn) == [('add', '')]

    conn = _make_conn(_account_info())
    account_stub.deployments_publish.side_effect = ValueError('refused')
    with pytest.raises(ValueError, match='refused'):
        await conn._deploy_add_pipe({}, {'pipeline': PIPE})
    assert _told(conn) == []


# ==== a one-step add and deploy ============================================


@pytest.mark.asyncio
@pytest.mark.parametrize('then', [None, 'someone else'])
async def test_a_session_that_ends_while_the_rung_moves_still_tells_everyone(then, account_stub):  # noqa: F811
    """The order is forced: the session goes while the pointer is being written."""
    conn = _make_conn(_account_info())
    dep = account_stub.deployments_deploy.return_value

    async def moved_then_ended(*_args):
        conn._account_info = _account_info(user_id='user-2') if then else None
        return dep

    account_stub.deployments_deploy.side_effect = moved_then_ended

    with pytest.raises(SessionChanged) as refused:
        await conn._deploy_add_pipe({}, {'pipeline': PIPE, 'deployTo': '=team/team-1'})

    assert str(refused.value) == _DEPLOY_DONE_SESSION_CHANGED
    assert _told(conn) == [('add', ''), ('deploy', '=team/team-1')]
    conn._test_scheduler.sync.assert_called_once()
    # Nothing of the one before reaches the session that took over
    conn.build_response.assert_not_called()


@pytest.mark.asyncio
async def test_a_session_that_ended_before_the_rung_moves_deploys_nothing(account_stub):  # noqa: F811
    conn = _make_conn(_account_info())

    async def audited(*_args, **_kwargs):
        conn._account_info = None

    account_stub.audit.side_effect = audited
    with pytest.raises(SessionChanged, match='it was not deployed'):
        await conn._deploy_add_pipe({}, {'pipeline': PIPE, 'deployTo': '=team/team-1'})

    account_stub.deployments_deploy.assert_not_awaited()
    assert _told(conn) == [('add', '')]


@pytest.mark.asyncio
async def test_a_session_that_ended_at_the_gate_of_the_store_deploys_nothing(account_stub):  # noqa: F811
    """The gate reads the artifact, which can take long."""
    conn = _make_conn(_account_info())
    account_stub.review_ladder = False
    account_stub.deployments_versions.return_value = [{'version': 3, 'state': 'ready'}]

    async def read_then_ended(*_args):
        conn._account_info = _account_info(user_id='user-2')
        return {**PIPE}

    account_stub.deployments_artifact.side_effect = read_then_ended
    with pytest.raises(SessionChanged, match='it was not deployed'):
        await conn._deploy_add_pipe({}, {'pipeline': PIPE, 'deployTo': '@public'})

    account_stub.deployments_artifact.assert_awaited_once()
    account_stub.deployments_deploy.assert_not_awaited()


@pytest.mark.asyncio
async def test_a_good_one_step_add_answers_the_deployment(account_stub):  # noqa: F811
    conn = _make_conn(_account_info())

    reply = await conn._deploy_add_pipe({}, {'pipeline': PIPE, 'deployTo': '=team/team-1'})

    assert reply['body']['deployment']['version'] == 1 and reply['body']['artifact']['version'] == 3
    assert _told(conn) == [('add', ''), ('deploy', '=team/team-1')]
    json.dumps(reply['body'])
