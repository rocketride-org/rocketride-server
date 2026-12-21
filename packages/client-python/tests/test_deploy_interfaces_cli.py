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
``deploy interfaces`` says which team answered by its handle, against a fake
client: no server (the TS twin is ``cli-deploy-interfaces.test.ts``).

It printed ``@team`` and the team's id, two words that are no place anyone
can write.
"""

import importlib
import json
from typing import Any, Dict

import pytest

cli_main = importlib.import_module('rocketride.cli.main')
cli_common = importlib.import_module('rocketride.cli.utils.common')
cli_deploy = importlib.import_module('rocketride.cli.commands.deploy')


class _FakeClient:
    """A client whose one answer is the interfaces answer under test."""

    def __init__(self, answer: Dict[str, Any]):
        self.answer = answer

    def is_connected(self) -> bool:
        return True

    async def disconnect(self) -> None:
        pass

    async def interfaces(self, address: str) -> Dict[str, Any]:
        return self.answer


async def _run(monkeypatch, answer: Dict[str, Any], *flags: str) -> int:
    """Run ``rocketride deploy interfaces`` through the CLI's parse + dispatch path."""

    async def fake_connect_client(uri, apikey='', on_event=None):
        client = _FakeClient(answer)
        cli_common._active_clients.append(client)
        return client

    monkeypatch.setattr(cli_deploy, 'connect_client', fake_connect_client)
    argv = ['deploy', 'interfaces', 'acme.docBrain', '--uri', 'https://deploy.test', '--apikey', 'k', *flags]
    return await cli_main._dispatch(cli_main.setup_parser().parse_args(argv))


def _answer(**fields: Any) -> Dict[str, Any]:
    """An interfaces answer of version 1 with no callable node."""
    return {'address': 'acme.docBrain', 'version': 1, 'interfaces': {}, **fields}


@pytest.mark.parametrize(
    'fields, line',
    [
        ({'rung': 'team', 'teamId': '=team/4f1c', 'handle': '@Development'}, 'acme.docBrain  v1  @Development'),
        # A team the reader cannot name
        ({'rung': 'team', 'teamId': '=team/4f1c', 'handle': '=team/4f1c'}, 'acme.docBrain  v1  =team/4f1c'),
        # A server that sends no handle: its teamId as it came
        ({'rung': 'team', 'teamId': '4f1c'}, 'acme.docBrain  v1  4f1c'),
        ({'rung': 'me'}, 'acme.docBrain  v1  @me'),
        ({'rung': 'spec', 'version': None}, 'acme.docBrain  (your run)  @spec'),
    ],
)
async def test_the_line_names_who_answered(monkeypatch, capsys, fields, line):
    assert await _run(monkeypatch, _answer(**fields)) == 0
    assert capsys.readouterr().out.splitlines()[0].rstrip() == line


async def test_json_is_the_servers_answer(monkeypatch, capsys):
    answer = _answer(rung='team', teamId='=team/4f1c', handle='@Development')
    assert await _run(monkeypatch, answer, '--json') == 0
    printed = json.loads(capsys.readouterr().out)
    assert {key: printed[key] for key in answer} == answer
