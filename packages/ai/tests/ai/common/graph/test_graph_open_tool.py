# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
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

"""The graph base's open-tool note: a graph node's Explore button."""

from types import SimpleNamespace

from ai.common.graph import graph_instance_base
from ai.common.graph.graph_instance_base import GraphInstanceBase


class _Graph(GraphInstanceBase):
    def _db_display_name(self):
        return 'Neo4j'

    def _db_dialect(self):
        return 'neo4j'


def _instance(glb):
    inst = _Graph.__new__(_Graph)
    inst.IGlobal = glb
    return inst


def _global(node_id):
    return SimpleNamespace(config=SimpleNamespace(node=SimpleNamespace(id=node_id)))


def test_begin_instance_publishes_rocketride_graph_once_per_control(monkeypatch):
    sent = []
    monkeypatch.setattr(graph_instance_base, 'monitorUser', lambda notes: sent.append(notes))
    glb = _global('neo4j_1')
    _instance(glb).beginInstance()
    _instance(glb).beginInstance()
    _instance(_global('falkordb_1')).beginInstance()
    assert sent == [
        [{'button-text': 'Explore', 'open-tool': 'rocketride.graph', 'nodeId': 'neo4j_1', 'address': '{address}'}],
        [{'button-text': 'Explore', 'open-tool': 'rocketride.graph', 'nodeId': 'falkordb_1', 'address': '{address}'}],
    ]


def test_no_identity_or_a_refusing_monitor_leaves_the_control_unannounced(monkeypatch):
    sent = []
    monkeypatch.setattr(graph_instance_base, 'monitorUser', lambda notes: sent.append(notes))
    bare, unnamed = SimpleNamespace(), _global('')
    _instance(bare).beginInstance()
    _instance(unnamed).beginInstance()
    assert sent == []
    assert not getattr(bare, 'open_tool_announced', False) and not getattr(unnamed, 'open_tool_announced', False)

    def refuse(notes):
        raise RuntimeError('no monitor')

    glb = _global('neo4j_1')
    monkeypatch.setattr(graph_instance_base, 'monitorUser', refuse)
    _instance(glb).beginInstance()
    assert not getattr(glb, 'open_tool_announced', False)

    monkeypatch.setattr(graph_instance_base, 'monitorUser', lambda notes: sent.append(notes))
    _instance(glb).beginInstance()
    _instance(glb).beginInstance()
    assert len(sent) == 1 and glb.open_tool_announced is True
