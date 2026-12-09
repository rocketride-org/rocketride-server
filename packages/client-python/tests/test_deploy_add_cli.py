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
``rocketride deploy add`` against a fake client — no server.

The publish reply may carry ``conversion`` notices (a pipeline saved in an
older format was converted). The CLI prints them for a person and returns them
in the machine result, because ``--json`` prints no lines.
"""

import importlib
import json
from typing import Any, Dict, List

import pytest

cli_main = importlib.import_module('rocketride.cli.main')
cli_common = importlib.import_module('rocketride.cli.utils.common')
cli_deploy = importlib.import_module('rocketride.cli.commands.deploy')

ARTIFACT = {'projectId': 'acme.docBrain', 'version': 4, 'name': 'Doc Brain'}
NOTICES = [{'id': 'n1', 'message': 'N1 had sealed settings the published version is frozen without'}]


class _FakeDeploy:
    """The ``client.deploy`` namespace: records add_pipe calls, answers with the reply."""

    def __init__(self, reply: Dict[str, Any]):
        self.reply = reply
        self.calls: List[str] = []

    async def add_pipe(self, path: str, comment=None, deploy_to=None) -> Dict[str, Any]:
        self.calls.append(path)
        return self.reply


class _FakeClient:
    """Minimal stand-in for RocketRideClient used by the CLI under test."""

    def __init__(self, deploy: _FakeDeploy):
        self.deploy = deploy

    def is_connected(self) -> bool:
        return True

    async def disconnect(self) -> None:
        return None


async def run_add(monkeypatch, tmp_path, reply: Dict[str, Any], extra: List[str]) -> int:
    """Run ``deploy add`` through the real parse + dispatch path with a fake client."""
    client = _FakeClient(_FakeDeploy(reply))

    async def fake_connect_client(uri, apikey='', on_event=None):
        cli_common._active_clients.append(client)
        return client

    monkeypatch.setattr(cli_deploy, 'connect_client', fake_connect_client)
    pipe = tmp_path / 'docBrain.pipe'
    pipe.write_text('{}')
    parser = cli_main.setup_parser()
    args = parser.parse_args(['deploy', 'add', str(pipe), '--uri', 'https://deploy.test', '--apikey', 'k', *extra])
    return await cli_main._dispatch(args)


@pytest.mark.asyncio
async def test_add_prints_the_conversion_notices(monkeypatch, tmp_path, capsys):
    reply = {'artifact': ARTIFACT, 'conversion': NOTICES}
    assert await run_add(monkeypatch, tmp_path, reply, []) == 0
    out = capsys.readouterr().out
    assert 'Conversion notices:' in out
    assert NOTICES[0]['message'] in out


@pytest.mark.asyncio
async def test_add_json_result_carries_the_conversion_notices(monkeypatch, tmp_path, capsys):
    reply = {'artifact': ARTIFACT, 'conversion': NOTICES}
    assert await run_add(monkeypatch, tmp_path, reply, ['--json']) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['conversion'] == NOTICES
    assert result['version'] == 4


@pytest.mark.asyncio
async def test_add_json_result_omits_conversion_when_nothing_was_converted(monkeypatch, tmp_path, capsys):
    assert await run_add(monkeypatch, tmp_path, {'artifact': ARTIFACT}, ['--json']) == 0
    assert 'conversion' not in json.loads(capsys.readouterr().out)
