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
``rrext_doors_probe``, the doors' on-demand probe (``cmd_doors``; R7 B17).

The command checks its arguments, probes as the connection's own user (the
session's, never the request's) and answers the probe's dict unchanged. Tests
drive the mixin alone, as ``test_cmd_credentials`` does; the probe itself is
``tests/ai/egress/doors/test_probe.py``'s.
"""

from __future__ import annotations

import asyncio
from typing import Any, Dict, List, Optional

import pytest

from ai.account.models import AccountInfo
from ai.egress.doors.probe import NO_SERVICE, NOT_CREATED
from ai.egress.doors.service import DoorsService, install
from ai.egress.doors.targets import TargetResolver
from ai.modules.task.commands import cmd_doors
from ai.modules.task.commands.cmd_doors import DoorsCommands
from ai.modules.task.types import TaskError

ALICE = AccountInfo(
    userId='alice',
    organization={'id': 'org-1', 'name': 'org-1', 'permissions': [], 'teams': []},
    teamOrder=[],
)


def _conn(info: Optional[AccountInfo] = ALICE) -> DoorsCommands:
    """The mixin alone, its session set, answering as the DAP base does."""
    conn = DoorsCommands.__new__(DoorsCommands)
    DoorsCommands.__init__(conn, 1, None, None)
    conn._account_info = info
    conn.build_response = lambda request, body=None: {
        'type': 'response',
        'command': request.get('command'),
        'success': True,
        'body': body,
    }
    return conn


def _ask(conn: DoorsCommands, arguments: Any) -> Dict[str, Any]:
    """Send one ``rrext_doors_probe`` and return the response."""
    request = {'type': 'request', 'command': 'rrext_doors_probe', 'arguments': arguments}
    return asyncio.run(conn.on_rrext_doors_probe(request))


@pytest.fixture(autouse=True)
def _fresh_gate(monkeypatch):
    """Every test its own per-person probe gate, so no other test's probes count against this one's."""
    from ai.egress.doors import probe as probe_module

    monkeypatch.setattr(probe_module, '_gate', probe_module._ProbeGate())


@pytest.fixture
def probed(monkeypatch) -> List[tuple]:
    """The probe replaced: every call recorded, a fixed answer returned."""
    calls: List[tuple] = []

    async def fake(info, door, scope='@org', *, graph=None):
        calls.append((info, door, scope, graph))
        return {
            'ok': True,
            'available': True,
            'message': 'fine',
            'results': [{'scope': scope, 'ok': True, 'message': 'reached'}],
        }

    monkeypatch.setattr(cmd_doors.doors_probe, 'probe', fake)
    return calls


# ==== The arguments ==============================================================


@pytest.mark.parametrize('door', [None, '', 'files', 'Database', 3, ['database']])
def test_a_door_not_one_of_the_three_is_refused_naming_door(probed, door):
    arguments = {'scope': '@org'} if door is None else {'door': door, 'scope': '@org'}
    with pytest.raises(TaskError) as refused:
        _ask(_conn(), arguments)
    assert refused.value.code == TaskError.INVALID_ARGUMENT
    assert refused.value.field == 'door'
    assert str(refused.value) == 'door is one of database, vector, graph'
    assert probed == []


@pytest.mark.parametrize('scope', [None, 3, ['@org'], {'word': '@org'}])
def test_a_scope_that_is_not_a_string_is_refused_naming_scope(probed, scope):
    with pytest.raises(TaskError) as refused:
        _ask(_conn(), {'door': 'database', 'scope': scope})
    assert refused.value.field == 'scope'
    assert probed == []


@pytest.mark.parametrize('graph', [3, ['kg'], {'name': 'kg'}, True])
def test_a_graph_that_is_neither_a_string_nor_absent_is_refused_naming_graph(probed, graph):
    with pytest.raises(TaskError) as refused:
        _ask(_conn(), {'door': 'graph', 'scope': '@org', 'graph': graph})
    assert refused.value.field == 'graph'
    assert probed == []


def test_arguments_that_are_not_an_object_are_refused(probed):
    with pytest.raises(TaskError) as refused:
        _ask(_conn(), ['database'])
    assert refused.value.field == 'arguments'
    assert probed == []


def test_an_unauthenticated_connection_is_refused(probed):
    with pytest.raises(PermissionError):
        _ask(_conn(None), {'door': 'database', 'scope': '@org'})
    assert probed == []


# ==== The probe and its answer ===================================================


def test_the_probe_runs_as_the_sessions_user_and_its_answer_is_the_body(probed):
    response = _ask(_conn(), {'door': 'graph', 'scope': '@team', 'graph': 'kg', 'userId': 'mallory'})
    # The person is the session's; an argument naming another is not read
    assert probed == [(ALICE, 'graph', '@team', 'kg')]
    assert response['success'] is True
    assert response['body'] == {
        'ok': True,
        'available': True,
        'message': 'fine',
        'results': [{'scope': '@team', 'ok': True, 'message': 'reached'}],
    }


def test_an_absent_scope_is_org_and_an_absent_graph_is_none(probed):
    _ask(_conn(), {'door': 'vector'})
    assert probed == [(ALICE, 'vector', '@org', None)]


def test_with_no_doors_service_the_answer_is_not_available():
    install(None)
    response = _ask(_conn(), {'door': 'database', 'scope': '@org'})
    assert response['body'] == {'ok': False, 'available': False, 'message': NO_SERVICE, 'results': []}


def test_the_answer_has_the_credential_tests_shape(tmp_path):
    service = DoorsService(
        identity=None,
        engine_of=lambda engine_id: None,
        resolver=TargetResolver(environ={}, root=lambda: tmp_path),
        account=_AllowAll(),
        workers=1,
        close_workers=1,
    )

    async def run() -> Dict[str, Any]:
        install(service, asyncio.get_running_loop())
        try:
            return await _conn().on_rrext_doors_probe(
                {'type': 'request', 'command': 'rrext_doors_probe', 'arguments': {'door': 'database', 'scope': '@org'}}
            )
        finally:
            install(None)

    try:
        body = asyncio.run(run())['body']
    finally:
        service._workers.shutdown(wait=True)
        service._closers.shutdown(wait=True)
    assert set(body) == {'ok', 'available', 'message', 'results'}
    assert body['ok'] is True and body['available'] is True
    assert [set(row) for row in body['results']] == [{'scope', 'ok', 'message'}]
    assert body['results'][0]['scope'] == '@org'
    # A connection's user with no task.control, on their own @spec rung, and nothing created
    assert ALICE.organization['permissions'] == []
    assert body['results'][0]['message'] == NOT_CREATED
    assert not (tmp_path / '.node-db').exists()


class _AllowAll:
    """The OSS account's answers: no limits, every target allowed."""

    async def credential_limits(self, info, *, deploy):
        return {}

    async def authorize_door_target(self, target):
        from ai.account.base import DbDecision

        return DbDecision(True, 'single_tenant')

    async def audit(self, *args, **kwargs):
        return None


# ==== The wiring =================================================================


def test_task_conn_serves_the_command_and_a_scoped_key_does_not_reach_it():
    from ai.modules.task.task_conn import SCOPED_KEY_COMMANDS, TaskConn

    assert issubclass(TaskConn, DoorsCommands)
    assert TaskConn.on_rrext_doors_probe is DoorsCommands.on_rrext_doors_probe
    assert 'rrext_doors_probe' not in SCOPED_KEY_COMMANDS
