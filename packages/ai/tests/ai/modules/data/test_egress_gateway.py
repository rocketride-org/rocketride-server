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

from ai.egress.client import NodeGateway, current_binding, set_binding_source
from ai.modules.data import data_conn, data_server
from ai.modules.data.data_server import DataServer, node_gateway, task_file_path

HEX = '0123456789abcdef0123456789abcdef'
TOKEN = 'per-launch-token'
SECTION = {'runtime': 'spawn', 'host': '127.0.0.1', 'ports': {'http': 7480, 'connect': 7489}, 'token': TOKEN}
ACCOUNT = {'node': 'work', 'control': f'=control/{HEX}', 'url': 'http://127.0.0.1:7480/h/openai/v1'}


@pytest.fixture(autouse=True)
def _no_gateway_after():
    """Every test leaves the process without a gateway or a binding source, as it found it."""
    yield
    setNodeGateway(None)
    set_binding_source(None)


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
    gateway = node_gateway(['node.py', task_file(egress=SECTION), '--data_port=5'])
    assert isinstance(gateway, NodeGateway)
    assert gateway.credential(ACCOUNT).url == 'http://127.0.0.1:7480/h/openai/v1'


def test_no_section_no_file_or_no_json_gives_none(task_file, tmp_path):
    not_json = tmp_path / 'not.json'
    not_json.write_text('{ nope')
    assert node_gateway(['node.py', task_file()]) is None
    assert node_gateway(['node.py', task_file(egress=None)]) is None
    assert node_gateway(['node.py', str(tmp_path / 'gone.json')]) is None
    assert node_gateway(['node.py', str(not_json)]) is None
    assert node_gateway(['node.py']) is None


def test_a_section_that_cannot_be_used_is_warned_without_the_token_and_gives_none(task_file, monkeypatch):
    warned = []
    monkeypatch.setattr(data_server, 'warning', lambda *args: warned.append(' '.join(map(str, args))))
    assert node_gateway(['node.py', task_file(egress={**SECTION, 'runtime': 'vm'})]) is None
    assert len(warned) == 1 and 'egress' in warned[0]
    assert TOKEN not in warned[0]


def test_start_up_installs_it_and_a_node_reaches_it_through_self_server(task_file, monkeypatch):
    monkeypatch.setattr(sys, 'argv', ['node.py', task_file(egress=SECTION), '--data_port=5'])
    DataServer(server=SimpleNamespace())
    assert isinstance(rocketlib_gateway._gateway, NodeGateway)

    class _Node(IInstanceBase):
        pass

    cred = _Node().server.credential(ACCOUNT, ['read'])
    assert cred.key == f'{HEX}~work~read'
    assert TOKEN not in repr(cred)


def test_the_gateway_names_the_binding_of_the_request_current_where_a_request_is_made(task_file):
    """
    R396: every request to the proxy names its binding: the request tree current where it is made, as billing sees it.

    The tree's binding is its caller's correlationId; engine work (no tree
    current) names none, and work run in a copy of the request's context (what
    self.process's threads, pools and loops run in) carries its binding.
    """
    import contextvars
    import threading

    from ai.web.metrics import metrics

    assert node_gateway(['node.py', task_file(egress=SECTION), '--data_port=5']) is not None
    binding = 'c' * 32
    data_conn._bind_trace(9001, {'correlationId': binding, 'userId': 'u'})
    previous = metrics.set_current_trace(9001)
    try:
        assert current_binding() == binding
        seen = []
        context = contextvars.copy_context()
        worker = threading.Thread(target=lambda: seen.append(context.run(current_binding)))
        worker.start()
        worker.join(5)
        assert seen == [binding]
    finally:
        metrics.set_current_trace(previous)
        data_conn._TRACE_BINDINGS.pop(9001, None)
    # engine work: no request current
    assert current_binding() == ''

    # a caller with no correlationId, or none at all, records nothing
    data_conn._bind_trace(9002, {'userId': 'u'})
    data_conn._bind_trace(9003, None)
    assert 9002 not in data_conn._TRACE_BINDINGS and 9003 not in data_conn._TRACE_BINDINGS


def test_without_a_gateway_no_binding_source_is_installed(task_file):
    set_binding_source(None)
    assert node_gateway(['node.py', task_file()]) is None
    data_conn._bind_trace(9004, {'correlationId': 'd' * 32})
    from ai.web.metrics import metrics

    previous = metrics.set_current_trace(9004)
    try:
        assert current_binding() == ''
    finally:
        metrics.set_current_trace(previous)
        data_conn._TRACE_BINDINGS.pop(9004, None)


def test_start_up_without_a_section_leaves_self_server_failing_closed(task_file, monkeypatch):
    setNodeGateway(object())  # a gateway left from before must not survive a start-up without one
    monkeypatch.setattr(sys, 'argv', ['node.py', task_file(), '--data_port=5'])
    DataServer(server=SimpleNamespace())

    class _Node(IInstanceBase):
        pass

    with pytest.raises(GatewayError, match='no egress proxy'):
        _Node().server.http()
