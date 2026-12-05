# =============================================================================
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
The data server installs ``self.server``'s gateway at start-up from the task file's ``egress`` section (egress proxy plan §2).

The task file is the first argument after the script, as the engine itself
finds it; the section may be absent (the proxy is off, or the runtime is not
wired to it yet), and then every ``self.server`` call fails closed.
"""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest
from rocketlib import gateway as rocketlib_gateway
from rocketlib.filters import IInstanceBase
from rocketlib.gateway import GatewayError, setNodeGateway

from ai.egress.client import NodeGateway
from ai.modules.data import data_server
from ai.modules.data.data_server import DataServer, _node_gateway, task_file_path

HEX = '0123456789abcdef0123456789abcdef'
TOKEN = 'per-launch-token'
SECTION = {'runtime': 'spawn', 'host': '127.0.0.1', 'ports': {'http': 7480, 'connect': 7489}, 'token': TOKEN}
ACCOUNT = {'node': 'work', 'control': f'=control/{HEX}', 'url': 'http://127.0.0.1:7480/h/openai/v1'}


@pytest.fixture(autouse=True)
def _no_gateway_after():
    """Every test leaves the process without a gateway, as it found it (through the tests' way in, R389)."""
    yield
    rocketlib_gateway._test_gateway(None, unset=True)


@pytest.fixture
def task_file(tmp_path):
    """Write a task file the way the server does; returns its path."""

    def write(**top):
        path = tmp_path / 'task-abc-123.json'
        path.write_text(json.dumps({'taskId': 'abc', 'type': 'pipeline', 'config': {}, **top}, indent=2) + '\n\n')
        return str(path)

    return write


@pytest.mark.parametrize(
    'argv, expected',
    [
        (['node.py', 'task.json', '--data_port=5'], 'task.json'),
        (['node.py', '--data_port=5', 'task.json', 'pipeline-arg'], 'task.json'),
        (['node.py', '--data_port=5'], None),
        (['node.py'], None),
    ],
)
def test_the_task_file_is_the_first_argument_after_the_script_that_is_not_an_option(argv, expected):
    assert task_file_path(argv) == expected


def test_a_task_file_with_an_egress_section_gives_a_gateway(task_file):
    gateway = _node_gateway(['node.py', task_file(egress=SECTION), '--data_port=5'])
    assert isinstance(gateway, NodeGateway)
    assert gateway.credential(ACCOUNT).url == 'http://127.0.0.1:7480/h/openai/v1'


def test_no_section_no_file_or_no_json_gives_none(task_file, tmp_path):
    not_json = tmp_path / 'not.json'
    not_json.write_text('{ nope')
    assert _node_gateway(['node.py', task_file()]) is None
    assert _node_gateway(['node.py', task_file(egress=None)]) is None
    assert _node_gateway(['node.py', str(tmp_path / 'gone.json')]) is None
    assert _node_gateway(['node.py', str(not_json)]) is None
    assert _node_gateway(['node.py']) is None


def test_a_section_that_cannot_be_used_is_warned_without_the_token_and_gives_none(task_file, monkeypatch):
    warned = []
    monkeypatch.setattr(data_server, 'warning', lambda *args: warned.append(' '.join(map(str, args))))
    assert _node_gateway(['node.py', task_file(egress={**SECTION, 'runtime': 'vm'})]) is None
    assert len(warned) == 1 and 'egress' in warned[0]
    assert TOKEN not in warned[0]


def test_start_up_installs_it_and_a_node_reaches_it_through_self_server(task_file, monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['node.py', task_file(egress=SECTION), '--data_port=5'])
    DataServer(server=SimpleNamespace())
    assert isinstance(rocketlib_gateway._installed(), NodeGateway)

    class _Node(IInstanceBase):
        pass

    cred = _Node().server.credential(ACCOUNT, ['read'])
    assert cred.key == f'{HEX}~work~read'
    assert TOKEN not in repr(cred)


def test_start_up_without_a_section_leaves_self_server_failing_closed(task_file, monkeypatch):
    """No section: the data server's start makes the engine's one call with none, so a node's own gateway after is refused (R389)."""
    monkeypatch.setattr(sys, 'argv', ['node.py', task_file(), '--data_port=5'])
    DataServer(server=SimpleNamespace())
    with pytest.raises(RuntimeError, match='installed once'):
        setNodeGateway(object())

    class _Node(IInstanceBase):
        pass

    with pytest.raises(GatewayError, match='no egress proxy'):
        _Node().server.http()


def test_a_nodes_gateway_after_start_up_is_refused_and_nodes_reach_the_real_one(task_file, monkeypatch):
    """R389: the data server installs the real gateway; a node's setNodeGateway(fake) and setNodeGateway(None) after are refused."""
    monkeypatch.setattr(sys, 'argv', ['node.py', task_file(egress=SECTION), '--data_port=5'])
    DataServer(server=SimpleNamespace())
    for forged in (SimpleNamespace(credential=lambda account, scopes=(): 'forged'), None):
        with pytest.raises(RuntimeError, match='installed once'):
            setNodeGateway(forged)

    class _Node(IInstanceBase):
        pass

    cred = _Node().server.credential(ACCOUNT, ['read'])
    assert cred != 'forged' and cred.key == f'{HEX}~work~read'
