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

from ai.egress import aws_sdk
from ai.egress.client import NodeGateway, current_binding, set_binding_source
from ai.modules.data import data_conn, data_server
from ai.modules.data.data_server import DataServer, _node_gateway, task_file_path

HEX = '0123456789abcdef0123456789abcdef'
TOKEN = 'per-launch-token'
SECTION = {'runtime': 'spawn', 'host': '127.0.0.1', 'ports': {'http': 7480, 'connect': 7489}, 'token': TOKEN}
ACCOUNT = {'node': 'work', 'control': f'=control/{HEX}', 'url': 'http://127.0.0.1:7480/h/openai/v1'}


@pytest.fixture(autouse=True)
def _no_gateway_after(monkeypatch):
    """Every test leaves the process without a gateway (through the tests' way in, R389) or a binding source, and botocore unhooked, as it found it."""
    # _node_gateway installs the engine-wide botocore hook (R401): monkeypatch puts Session.__init__ and the
    # hook's origins back as they were
    try:
        import botocore.session

        monkeypatch.setattr(botocore.session.Session, '__init__', botocore.session.Session.__init__)
    except ImportError:
        pass
    monkeypatch.setattr(aws_sdk, '_proxy_origins', aws_sdk._proxy_origins)
    yield
    rocketlib_gateway._test_gateway(None, unset=True)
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

    assert _node_gateway(['node.py', task_file(egress=SECTION), '--data_port=5']) is not None
    binding = 'c' * 32
    data_conn._bind_trace(9001, {'correlationId': binding, 'userId': 'u'})
    previous = metrics._set_current_trace(9001)
    try:
        assert current_binding() == binding
        seen = []
        context = contextvars.copy_context()
        worker = threading.Thread(target=lambda: seen.append(context.run(current_binding)))
        worker.start()
        worker.join(5)
        assert seen == [binding]
    finally:
        metrics._set_current_trace(previous)
        data_conn._TRACE_BINDINGS.pop(9001, None)
    # engine work: no request current
    assert current_binding() == ''

    # a caller with no correlationId, or none at all, records nothing
    data_conn._bind_trace(9002, {'userId': 'u'})
    data_conn._bind_trace(9003, None)
    assert 9002 not in data_conn._TRACE_BINDINGS and 9003 not in data_conn._TRACE_BINDINGS


def test_the_gateway_installs_the_botocore_binding_hook_with_its_proxy_origins(task_file, monkeypatch):
    # R401: installed where the gateway is, once per process, with the proxy's listeners as where it names the binding
    installed = []
    monkeypatch.setattr(aws_sdk, 'install_botocore_binding_hook', lambda origins: installed.append(set(origins)))
    assert _node_gateway(['node.py', task_file(egress=SECTION), '--data_port=5']) is not None
    assert installed == [{('http', '127.0.0.1', 7480), ('http', '127.0.0.1', 7489)}]


def test_without_a_gateway_no_botocore_hook_is_installed(task_file, monkeypatch):
    # the pair: no proxy, no hook (and no request is changed)
    installed = []
    monkeypatch.setattr(aws_sdk, 'install_botocore_binding_hook', lambda origins: installed.append(set(origins)))
    assert _node_gateway(['node.py', task_file()]) is None
    assert installed == []


@pytest.fixture
def inside_a_request(task_file):
    """The gateway installed, and a request tree current on this thread whose binding is ``'e' * 32``."""
    from ai.web.metrics import metrics

    assert _node_gateway(['node.py', task_file(egress=SECTION), '--data_port=5']) is not None
    binding = 'e' * 32
    data_conn._bind_trace(9101, {'correlationId': binding, 'userId': 'u'})
    previous = metrics._set_current_trace(9101)
    try:
        yield binding
    finally:
        metrics._set_current_trace(previous)
        data_conn._TRACE_BINDINGS.pop(9101, None)


def _binding_sent():
    """The x-rr-binding a hooked request to the proxy names, made where this is called."""
    import requests

    from ai.egress.client import EgressRequestsAuth, ProxyEndpoints, credential

    auth = EgressRequestsAuth(credential(ProxyEndpoints.from_task_file(SECTION), ACCOUNT))
    return (
        requests.Request('GET', 'http://127.0.0.1:7480/h/openai/v1/models', auth=auth).prepare().headers['x-rr-binding']
    )


def test_a_metered_pool_thread_names_the_submitting_requests_binding(inside_a_request):
    from rocketlib.process import METERED_EXECUTOR

    assert METERED_EXECUTOR.submit(_binding_sent).result(5) == inside_a_request


def test_a_process_thread_names_the_starting_requests_binding(inside_a_request):
    from rocketlib.process import ProcessApi

    seen = []
    ProcessApi().thread(lambda: seen.append(_binding_sent())).join(5)
    assert seen == [inside_a_request]


def test_a_new_event_loop_on_its_own_thread_names_the_submitters_binding(inside_a_request):
    import asyncio
    import threading

    from rocketlib.process import ProcessApi

    loop = ProcessApi().new_event_loop()
    runner = threading.Thread(target=loop.run_forever, daemon=True)
    runner.start()
    try:

        async def make():
            return _binding_sent()

        # run_coroutine_threadsafe makes the task in a copy of the submitter's context
        assert asyncio.run_coroutine_threadsafe(make(), loop).result(5) == inside_a_request
    finally:
        loop.call_soon_threadsafe(loop.stop)
        runner.join(5)
        loop.close()


def test_a_thread_started_with_no_context_names_the_explicit_none_and_one_given_the_context_the_binding(
    inside_a_request,
):
    # The shape of a library's own thread (apify-client's log watcher): a raw threading.Thread starts in an
    # empty context, so the request is not current there and the hook names the explicit none, never no part
    import contextvars
    import threading

    from ai.egress.label import NO_BINDING

    seen = []
    raw = threading.Thread(target=lambda: seen.append(_binding_sent()))
    raw.start()
    raw.join(5)
    # the pair: the same thread given the starter's context names the request's binding
    context = contextvars.copy_context()
    carried = threading.Thread(target=lambda: seen.append(context.run(_binding_sent)))
    carried.start()
    carried.join(5)
    assert seen == [NO_BINDING, inside_a_request]


def test_a_late_request_after_the_trees_hold_names_the_explicit_none(inside_a_request):
    # work outliving its request's hold (a stream read on, a callback fired late) names no ended binding
    from ai.egress.label import NO_BINDING

    assert _binding_sent() == inside_a_request
    data_conn._TRACE_BINDINGS.pop(9101, None)  # what _record_hold does as the tree closes
    assert _binding_sent() == NO_BINDING


def test_without_a_gateway_no_binding_source_is_installed(task_file):
    set_binding_source(None)
    assert _node_gateway(['node.py', task_file()]) is None
    data_conn._bind_trace(9004, {'correlationId': 'd' * 32})
    from ai.web.metrics import metrics

    previous = metrics._set_current_trace(9004)
    try:
        assert current_binding() == ''
    finally:
        metrics._set_current_trace(previous)
        data_conn._TRACE_BINDINGS.pop(9004, None)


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
