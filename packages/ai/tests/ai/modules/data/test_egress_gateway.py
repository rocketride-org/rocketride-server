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
The data server builds the engine's doors gateway at start-up: a node's database, vector and graph doors.

The gateway holds nothing of the engine's and reads no task file: a door request travels the data channel the
server already holds to this engine. Building it installs what names the binding of the request current where
a call is made.
"""

from __future__ import annotations

import pytest

from ai.egress import client as egress_client
from ai.egress.client import NodeGateway, current_binding, set_binding_source
from ai.modules.data import data_conn
from ai.modules.data.data_server import _node_gateway
from ai.task_file import task_file_path


@pytest.fixture(autouse=True)
def _restore_binding_source(monkeypatch):
    """
    Put the process-wide binding source back after each test, passed or failed.

    ``_node_gateway`` installs ``trace_binding`` as the egress client's binding
    source for the whole process, and a test may install none; either would
    otherwise outlive the test and name bindings in every test after it.
    """
    monkeypatch.setattr(egress_client, '_binding_source', egress_client._binding_source)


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


def test_the_gateway_is_built_whatever_the_task_file_holds_and_shows_nothing_of_the_engine():
    gateway = _node_gateway()

    assert isinstance(gateway, NodeGateway) and repr(gateway) == 'NodeGateway()'


def test_the_gateway_names_the_binding_of_the_request_current_where_a_request_is_made():
    """
    R396: every request names its binding: the request tree current where it is made, as billing sees it.

    The tree's binding is its caller's correlationId; engine work (no tree
    current) names none, and work run in a copy of the request's context (what
    self.process's threads, pools and loops run in) carries its binding.
    """
    import contextvars
    import threading

    from ai.web.metrics import metrics

    set_binding_source(None)
    assert _node_gateway() is not None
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
