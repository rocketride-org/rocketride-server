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
Against the real engine: an Agent source's close invokes the call named after the slot on the node wired to it.

Every other test of delivery drives a fake pipe. Here the pipeline is loaded
in this process by the engine itself (``engLib.ILoader``, as the database
pipe tests load theirs), so the open, the write and the close are the data
connection's own (``DataConn._process_sync``) on a real pipe: the engine's
validation of the control links, its flush and close passes, and its
``control`` reaching the node on the slot's lane. The node on the slots is
``test_delivery`` (``nodes/src/nodes/test_delivery``): it declares both slots
among its classes, implements a call of each name, and records what it is
handed in this process instead of sending it anywhere, so no outside
credential is needed. No server is started.
"""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace
from typing import Any, Dict, List
from unittest.mock import MagicMock

import pytest

engLib = pytest.importorskip('engLib')

from ai.modules.data import data_conn  # noqa: E402
from ai.modules.data.data_conn import DataConn  # noqa: E402

PIPELINE = {
    'pipeline': {
        'schema': 2,
        'source': 'agent_1',
        'components': [
            {
                'id': 'agent_1',
                'provider': 'agent_source',
                'config': {'hideForm': True, 'mode': 'Source', 'type': 'agent_source'},
            },
            {'id': 'response_1', 'provider': 'response', 'config': {}, 'input': [{'lane': 'text', 'from': 'agent_1'}]},
            {
                'id': 'deliver_1',
                'provider': 'test_delivery',
                'config': {},
                'control': [
                    {'classType': 'onComplete', 'from': 'agent_1'},
                    {'classType': 'onError', 'from': 'agent_1'},
                ],
            },
        ],
    }
}


@pytest.fixture
def target():
    """A live target endpoint of the Agent source pipeline, loaded by the engine in this process."""
    loader = engLib.ILoader()
    loader.beginLoad(PIPELINE)
    try:
        yield loader.target
    finally:
        loader.endLoad()


def _node_lists() -> List[List[Dict[str, Any]]]:
    """The ``DELIVERED`` list of each test_delivery module the engine imported in this process (on a pipe's first use)."""
    return [
        module.DELIVERED
        for name, module in list(sys.modules.items())
        if name.endswith('test_delivery.IInstance') and hasattr(module, 'DELIVERED')
    ]


def _delivered() -> List[Dict[str, Any]]:
    """What the test node recorded: the list in the one module the engine imported."""
    found = _node_lists()
    assert len(found) == 1, f'the engine has not imported the test_delivery node once: {len(found)}'
    return found[0]


@pytest.fixture(autouse=True)
def _nothing_delivered_yet():
    """Each test starts with nothing recorded, whatever an earlier test left in the node's list."""
    for records in _node_lists():
        records.clear()


@pytest.fixture
def conn(target, monkeypatch):
    """A data connection over the live target, its request tables this test's own."""
    monkeypatch.setattr(data_conn, '_REQUEST_PIPES', MagicMock())
    monkeypatch.setattr(data_conn, '_TRACE_BINDINGS', {})
    monkeypatch.setattr(data_conn, '_STEP_BINDINGS', {})
    connection = DataConn.__new__(DataConn)
    connection._server = SimpleNamespace(_target=target)
    connection._require_target = lambda: target
    connection.debug_message = lambda *args, **kwargs: None
    connection._pipe_map = {}
    connection._open_by_correlation = {}
    connection._closing = {}
    connection._processing = set()
    connection._pipe_timeout = 60
    return connection


def _run(conn, mime_type: str, data: bytes, param_names: Dict[str, Any]) -> Dict[str, Any]:
    """One whole request (open, write, close) on its own pipe, as a one-frame process request runs it."""
    caller = {'paramNames': dict(param_names)}
    return conn._process_sync({'name': 'question.txt'}, mime_type, caller, None, None, data)


def test_a_finished_run_is_delivered_to_the_on_complete_call(conn, target):
    """The engine validates the links to test_delivery, and its close reaches onComplete with the results."""
    # Load-time validation accepted the control links: both slots name a class the node declares
    pipe = target.getPipe('none')
    try:
        assert list(pipe.getControllerNodeIds('onComplete')) == ['deliver_1']
        assert list(pipe.getControllerNodeIds('onError')) == ['deliver_1']
    finally:
        target.putPipe(pipe)

    results = _run(conn, 'text/plain', b'AI trends this week', {'prompt': 'AI trends'})

    assert 'error' not in results, results
    delivered = _delivered()
    assert [one['slot'] for one in delivered] == ['onComplete']
    envelope = delivered[0]['envelope']
    assert envelope['params'] == {'prompt': 'AI trends'}
    assert 'results' in envelope and 'error' not in envelope
    # What the run produced is complete when the slot is invoked: the response node already holds the text
    assert 'AI trends this week' in json.dumps(envelope['results']), envelope['results']
    assert envelope['results'] == {key: value for key, value in results.items() if key not in ('objectId', 'traceId')}


def test_a_refused_write_is_delivered_to_the_on_error_call(conn):
    """Text the server cannot decode fails the object before the close; onError still hears of it."""
    with pytest.raises(UnicodeDecodeError):
        _run(conn, 'text/plain', b'AI trends \xff', {'prompt': 'AI trends'})

    delivered = _delivered()
    assert [one['slot'] for one in delivered] == ['onError']
    envelope = delivered[0]['envelope']
    assert envelope['params'] == {'prompt': 'AI trends'}
    assert 'The write was refused' in envelope['error']['message']


def test_a_delivery_that_raises_fails_the_close(conn):
    """The slot's call raised: the run's answer was never delivered, so the close answers with the failure."""
    results = _run(conn, 'text/plain', b'AI trends this week', {'prompt': 'AI trends', 'failDelivery': True})

    assert _delivered() == []
    assert 'The onComplete delivery to deliver_1.onComplete failed' in results['error']['message']
