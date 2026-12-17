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
``rocketride deploy source-config`` against a fake client — no server (the TS twin is in ``cli-agent.test.ts``).

The verb runs through the real parse and dispatch path. A setting not
passed is carried over from the deployment; the stored dispatch
(``--payload``, ``--param``, ``--param-json``, ``--clear-params``) is sent
only when given.
"""

import importlib
import json
from typing import Any, Dict, List

import pytest

cli_main = importlib.import_module('rocketride.cli.main')
cli_common = importlib.import_module('rocketride.cli.utils.common')
cli_deploy = importlib.import_module('rocketride.cli.commands.deploy')


class _FakeDeploy:
    """The ``client.deploy`` namespace: records ``get`` and ``set_source_config``."""

    def __init__(self, stored: Dict[str, Any], answer: Dict[str, Any]):
        self.stored = stored
        self.answer = answer
        self.gets: List[Any] = []
        self.sets: List[Dict[str, Any]] = []

    async def get(self, project_id: str, team_id: str = '') -> Dict[str, Any]:
        self.gets.append((project_id, team_id))
        return self.stored

    async def set_source_config(self, project_id: str, source_id: str, team_id: str, **kwargs: Any) -> Dict[str, Any]:
        self.sets.append({'project': project_id, 'source': source_id, 'team': team_id, **kwargs})
        return self.answer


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


STORED = {'projectId': 'p', 'schedules': {'s': {'traceLevel': 'summary', 'debugOut': True}}}


async def run_cli(monkeypatch, deploy: _FakeDeploy, argv: List[str]) -> int:
    """Run ``deploy source-config p s`` through the real parse and dispatch path with a fake client."""
    client = _FakeClient(deploy)

    async def fake_connect_client(uri, apikey='', on_event=None):
        cli_common._active_clients.append(client)
        await client.connect()
        return client

    monkeypatch.setattr(cli_deploy, 'connect_client', fake_connect_client)
    parser = cli_main.setup_parser()
    args = parser.parse_args(
        ['deploy', 'source-config', 'p', 's', '--uri', 'https://deploy.test', '--apikey', 'k', *argv]
    )
    return await cli_main._dispatch(args)


# =============================================================================
# stored_params
# =============================================================================


def test_stored_params_keeps_replaces_or_clears():
    assert cli_deploy.stored_params(None, None, False) == {'params': None}
    assert cli_deploy.stored_params(None, None, True) == {'params': {}}
    assert cli_deploy.stored_params(['a=1'], ['b=2'], False) == {'params': {'a': '1', 'b': 2}}
    refused = {'problem': '--clear-params cannot be combined with --param or --param-json'}
    assert cli_deploy.stored_params(['a=1'], None, True) == refused
    assert cli_deploy.stored_params(None, ['b=2'], True) == refused


def test_stored_params_passes_the_parameter_problems_through():
    assert cli_deploy.stored_params(None, ['n=x'], False)['problem'].startswith("--param-json n: 'x' is not JSON")
    assert cli_deploy.stored_params(['n=1'], ['n=1'], False) == {
        'problem': "'n' is given by both --param and --param-json"
    }


# =============================================================================
# The verb
# =============================================================================


@pytest.mark.asyncio
async def test_clear_params_sends_an_empty_map_and_nothing_else_of_the_dispatch(monkeypatch, capsys):
    answer = {'projectId': 'p', 'schedules': {'s': {'traceLevel': 'full', 'debugOut': False, 'params': {}}}}
    deploy = _FakeDeploy(STORED, answer)
    code = await run_cli(monkeypatch, deploy, ['--trace-level', 'full', '--no-debug-out', '--clear-params'])
    assert code == 0
    assert deploy.gets == []
    assert deploy.sets == [
        {'project': 'p', 'source': 's', 'team': '', 'trace_level': 'full', 'debug_out': False, 'params': {}}
    ]
    out = capsys.readouterr().out
    assert out == 'Source p/s: trace full, debug output off.\nEach firing asks: (nothing stored).\n'


@pytest.mark.asyncio
async def test_a_setting_not_passed_is_carried_over_and_the_dispatch_is_left_alone(monkeypatch, capsys):
    deploy = _FakeDeploy(STORED, STORED)
    assert await run_cli(monkeypatch, deploy, ['--team', ' @me ']) == 0
    assert deploy.gets == [('p', '@me')]
    assert deploy.sets == [{'project': 'p', 'source': 's', 'team': '@me', 'trace_level': 'summary', 'debug_out': True}]
    assert capsys.readouterr().out == 'Source p/s: trace summary, debug output on.\n'


@pytest.mark.asyncio
async def test_payload_and_typed_params_are_stored_and_printed(monkeypatch, capsys):
    answer = {
        'projectId': 'p',
        'teamId': 't1',
        'handle': '@QA',
        'schedules': {'s': {'traceLevel': 'full', 'payload': 'Brief me', 'params': {'email': 'a@b.c', 'max': 5}}},
    }
    deploy = _FakeDeploy(STORED, answer)
    argv = ['--trace-level', 'full', '--debug-out', '--payload', 'Brief me', '--param', 'email=a@b.c']
    assert await run_cli(monkeypatch, deploy, [*argv, '--param-json', 'max=5', '--json']) == 0
    assert deploy.sets[0]['payload'] == 'Brief me'
    assert deploy.sets[0]['params'] == {'email': 'a@b.c', 'max': 5}
    assert json.loads(capsys.readouterr().out) == {'deployment': {**answer, 'teamName': '@QA'}}


@pytest.mark.asyncio
async def test_refusals_come_before_the_connection(monkeypatch, capsys):
    deploy = _FakeDeploy(STORED, STORED)
    assert await run_cli(monkeypatch, deploy, ['--trace-level', 'loud']) == 1
    assert await run_cli(monkeypatch, deploy, ['--clear-params', '--param', 'a=1']) == 1
    assert deploy.gets == [] and deploy.sets == []
    err = capsys.readouterr().err
    assert "Error: Unknown trace level 'loud' — use one of: none, metadata, summary, full" in err
    assert 'Error: --clear-params cannot be combined with --param or --param-json' in err


def test_a_missing_positional_is_a_usage_error():
    with pytest.raises(SystemExit) as raised:
        cli_main.setup_parser().parse_args(['deploy', 'source-config', 'p'])
    assert raised.value.code == 2
