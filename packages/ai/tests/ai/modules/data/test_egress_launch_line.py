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
The data server's gateway comes from the launch line's egress section, held by the engine in memory (R294).

The task file of a launch with a line holds the proxy's addresses without the
token, so ``_node_gateway`` (private since R389: the engine alone builds its
one gateway, never handed to node code) asks the engine first (``engLib.launchEgress()``)
and reads the file only for a task without a line. ``engLib`` is stubbed on
the data server module; the real binding is driven by
``tests/rocketlib/test_launch_line.py``.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from rocketlib.gateway import setNodeGateway

from ai.egress.client import NodeGateway
from ai.modules.data import data_server
from ai.modules.data.data_server import _node_gateway

TOKEN = 'per-launch-token-held-in-memory'
ADDRESSES = {'runtime': 'spawn', 'host': '127.0.0.1', 'ports': {'http': 7480, 'connect': 7489}}
SECTION = {**ADDRESSES, 'token': TOKEN}


@pytest.fixture(autouse=True)
def _no_gateway_after():
    """Every test leaves the process without a gateway, as it found it."""
    yield
    setNodeGateway(None)


@pytest.fixture
def task_file(tmp_path):
    """Write a task file the way the server does; returns its path."""

    def write(**top):
        path = tmp_path / 'task-abc-123.json'
        path.write_text(json.dumps({'taskId': 'abc', 'type': 'pipeline', 'config': {}, **top}, indent=2) + '\n\n')
        return str(path)

    return write


def _engine_holding(section):
    """``engLib`` as the data server sees it, holding ``section`` from the launch line (None: no line)."""
    return SimpleNamespace(launchEgress=lambda: None if section is None else dict(section))


def test_the_launch_lines_section_gives_the_gateway_and_no_file_is_needed(monkeypatch, tmp_path):
    """The engine's in-memory section is used: the task file is not even there.

    Today: ``_node_gateway`` reads only the file; with none it returns None.
    """
    monkeypatch.setattr(data_server, 'engLib', _engine_holding(SECTION))

    gateway = _node_gateway(['node.py', str(tmp_path / 'gone.json'), '--data_port=5'])

    assert isinstance(gateway, NodeGateway)
    # The gateway holds the line's own token, the one the engine read from its stdin
    assert gateway._endpoints.token == TOKEN


def test_the_launch_lines_section_wins_over_the_files_addresses(monkeypatch, task_file):
    """The file of a launch with a line has no token; the gateway is the line's, token included.

    Today: the file's section has no token, so ``from_task`` refuses it
    (warned) and there is no gateway.
    """
    monkeypatch.setattr(data_server, 'engLib', _engine_holding(SECTION))
    warned = []
    monkeypatch.setattr(data_server, 'warning', lambda *args: warned.append(' '.join(map(str, args))))

    # The file alone gives no gateway (it expects a line and has no token), so a
    # gateway with nothing warned can only have been built from the line
    gateway = _node_gateway(['node.py', task_file(egress=ADDRESSES, launchLine=1)])

    assert isinstance(gateway, NodeGateway) and warned == []
    assert gateway._endpoints.token == TOKEN


def test_a_file_that_expects_a_line_the_engine_does_not_hold_gives_no_gateway_quietly(monkeypatch, task_file):
    """No line held and the file says one is due: no gateway (the engine refuses the task at load), no warning.

    Today: the file's token-less section is refused with a warning.
    """
    monkeypatch.setattr(data_server, 'engLib', _engine_holding(None))
    warned = []
    monkeypatch.setattr(data_server, 'warning', lambda *args: warned.append(' '.join(map(str, args))))

    assert _node_gateway(['node.py', task_file(egress=ADDRESSES, launchLine=1)]) is None
    assert warned == []


def test_a_task_without_a_line_still_reads_its_file(monkeypatch, task_file):
    """An engine started by hand with a task file of its own: the file's section, as before R294."""
    monkeypatch.setattr(data_server, 'engLib', _engine_holding(None))

    gateway = _node_gateway(['node.py', task_file(egress=SECTION)])

    assert isinstance(gateway, NodeGateway)


def test_a_line_section_that_cannot_be_used_is_warned_without_the_token(monkeypatch, tmp_path):
    """The line's section is checked as the file's was; the warning names a field, never the token."""
    monkeypatch.setattr(data_server, 'engLib', _engine_holding({**SECTION, 'runtime': 'vm'}))
    warned = []
    monkeypatch.setattr(data_server, 'warning', lambda *args: warned.append(' '.join(map(str, args))))

    assert _node_gateway(['node.py']) is None
    assert len(warned) == 1 and 'egress' in warned[0] and TOKEN not in warned[0]
