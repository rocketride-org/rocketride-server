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
The ``deploy`` listings read every page, against a fake client: no server
(the TS twin is ``cli-deploy-paging.test.ts``).

The server serves a list a page at a time (50 rows unless asked, at most
100 per page), so a listing that reads one page shows only the first rows
of a long trail. ``history``, ``list``, ``versions`` and ``failures`` each
print and return every row.
"""

import importlib
import json
from typing import Any, Dict, List

cli_main = importlib.import_module('rocketride.cli.main')
cli_common = importlib.import_module('rocketride.cli.utils.common')
cli_deploy = importlib.import_module('rocketride.cli.commands.deploy')

#: Rows in every fake listing: more than two of the server's largest pages
ROW_COUNT = 230


def _serve(rows: List[Dict[str, Any]], page=None, page_size=None) -> Dict[str, Any]:
    """One page of ``rows`` as the server's list API answers it: page 1 and 50 rows unless asked, at most 100."""
    size = min(100, max(1, page_size or 50))
    number = max(1, page or 1)
    return {'rows': rows[(number - 1) * size : number * size], 'total': len(rows), 'page': number, 'pageSize': size}


class _FakeDeploy:
    """The ``client.deploy`` namespace: four listings of ROW_COUNT rows, served a page at a time."""

    def __init__(self):
        self.history_calls: List[Dict[str, Any]] = []
        self._history = [
            {'seq': ROW_COUNT - i, 'at': 1700000000 + i, 'action': f'action-{i}'} for i in range(ROW_COUNT)
        ]
        self._deployments = [{'projectId': f'project-{i}', 'version': 1, 'state': 'enabled'} for i in range(ROW_COUNT)]
        self._versions = [{'version': ROW_COUNT - i, 'publishedAt': 1700000000 + i} for i in range(ROW_COUNT)]
        self._failures = [
            {'at': 1700000000 + i, 'version': 1, 'data': {'kind': 'exit', 'sentence': f'failure-{i}'}}
            for i in range(ROW_COUNT)
        ]

    async def history(self, project_id, *, team_id=None, page=None, page_size=None, **_):
        self.history_calls.append({'team_id': team_id, 'page': page, 'page_size': page_size})
        return _serve(self._history, page, page_size)

    async def list(self, *, team_id=None, page=None, page_size=None, **_):
        return _serve(self._deployments, page, page_size)

    async def versions(self, project_id, *, page=None, page_size=None, **_):
        return _serve(self._versions, page, page_size)

    async def failures(self, project_id, version=None, *, page=None, page_size=None, **_):
        return _serve(self._failures, page, page_size)


class _FakeClient:
    """Minimal stand-in for RocketRideClient used by the CLI under test."""

    def __init__(self, deploy: _FakeDeploy):
        self.deploy = deploy
        self.connected = False

    def is_connected(self) -> bool:
        return self.connected

    async def connect(self) -> None:
        self.connected = True

    async def disconnect(self) -> None:
        self.connected = False


async def _run_cli(monkeypatch, fake_client: _FakeClient, argv: List[str]) -> int:
    """Run ``rocketride deploy <argv>`` through the CLI's parse + dispatch path with a fake client."""

    async def fake_connect_client(uri, apikey='', on_event=None):
        cli_common._active_clients.append(fake_client)
        await fake_client.connect()
        return fake_client

    monkeypatch.setattr(cli_deploy, 'connect_client', fake_connect_client)
    parser = cli_main.setup_parser()
    args = parser.parse_args(['deploy', *argv, '--uri', 'https://deploy.test', '--apikey', 'k'])
    return await cli_main._dispatch(args)


async def test_history_returns_every_row_of_a_trail_longer_than_one_page(monkeypatch, capsys):
    code = await _run_cli(monkeypatch, _FakeClient(_FakeDeploy()), ['history', 'acme.docBrain', '--json'])
    result = json.loads(capsys.readouterr().out)
    assert code == 0
    assert (len(result['history']), result['total']) == (ROW_COUNT, ROW_COUNT)


async def test_history_prints_every_row_of_a_trail_longer_than_one_page(monkeypatch, capsys):
    code = await _run_cli(monkeypatch, _FakeClient(_FakeDeploy()), ['history', 'acme.docBrain'])
    lines = capsys.readouterr().out.splitlines()
    assert code == 0
    assert len([line for line in lines if ' action-' in line]) == ROW_COUNT


async def test_list_versions_and_failures_return_every_row(monkeypatch, capsys):
    for argv, key in (
        (['list'], 'deployments'),
        (['versions', 'acme.docBrain'], 'versions'),
        (['failures', 'acme.docBrain'], 'failures'),
    ):
        await _run_cli(monkeypatch, _FakeClient(_FakeDeploy()), [*argv, '--json'])
        assert len(json.loads(capsys.readouterr().out)[key]) == ROW_COUNT, key


async def test_history_passes_the_team_scope_on_every_page(monkeypatch, capsys):
    deploy = _FakeDeploy()
    await _run_cli(monkeypatch, _FakeClient(deploy), ['history', 'acme.docBrain', '--team', '@QA', '--json'])
    assert len(deploy.history_calls) > 1
    assert {call['team_id'] for call in deploy.history_calls} == {'@QA'}
