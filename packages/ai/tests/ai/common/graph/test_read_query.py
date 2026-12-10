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

"""The graph base's read_query tool: read-only, capped, string ids, direction kept."""

import pytest

from ai.common.graph import GraphNode, GraphPath, GraphRelationship
from ai.common.graph.graph_instance_base import GraphInstanceBase
from ai.common.graph.graph_result import collect_graph


class _Global:
    """A driver that records each read and answers with canned rows."""

    supports_execute_params = True

    def __init__(self, rows=(), row_cap=250):
        self.rows = list(rows)
        self.row_cap = row_cap
        self.reads = []

    def read_row_cap(self, settings):
        return self.row_cap

    def uses_driver_session(self):
        # Like graph_neo4j and graph_falkordb: no session, so _read_rows takes none
        return False

    def _read_rows(self, query, params, cap, *, settings, graph=False):
        self.reads.append((query, params, cap, graph))
        return self.rows[:cap]


def _instance(glb):
    graph_cls = type(
        '_Graph', (GraphInstanceBase,), {'_db_display_name': lambda s: 'G', '_db_dialect': lambda s: 'neo4j'}
    )
    inst = graph_cls.__new__(graph_cls)
    inst.IGlobal = glb
    inst._settings = {}
    return inst


@pytest.mark.parametrize(
    'query',
    ['MATCH (n) DETACH DELETE n', "CALL apoc.cypher.runWrite('CREATE (n)', {})", 'SHOW TRANSACTIONS'],
)
def test_a_write_is_refused_before_the_driver_is_touched(query):
    glb = _Global()
    out = _instance(glb).read_query({'query': query})
    assert out['valid'] is False and 'reads only' in out['error']
    assert glb.reads == []


def test_reads_one_row_past_the_capped_limit_and_flags_the_cut():
    glb = _Global([{'n': i} for i in range(10)], row_cap=3)
    out = _instance(glb).read_query({'query': 'MATCH (n) RETURN n', 'params': {'x': 1}, 'limit': 50})
    assert glb.reads == [('MATCH (n) RETURN n', {'x': 1}, 4, True)]
    assert out['row_limit'] == 3 and len(out['rows']) == 3
    assert out['truncated'] is True and out['truncated_by'] == 'rows'


@pytest.mark.parametrize('cap', ['nodes', 'relationships'])
def test_an_entity_cap_drops_the_row_that_passes_it_so_every_reference_resolves(cap):
    make = (lambda i: GraphNode(i, ['P'])) if cap == 'nodes' else (lambda i: GraphRelationship(i, 'K', 0, 1))
    # The repeat of 1 lands with the cap already full: only distinct entities count.
    # The last 1 would fit too, but it comes after the row that passed the cap.
    out = collect_graph([{'n': make(i)} for i in (0, 1, 1, 2, 1)], row_limit=5, sanitize=str, **{f'max_{cap}': 2})
    assert [r['n']['id'] for r in out['rows']] == ['0', '1', '1']
    assert [e['id'] for e in out[cap]] == ['0', '1']
    assert out['truncated'] is True and out['truncated_by'] == cap


def test_ids_are_strings_and_a_path_keeps_each_relationship_direction():
    big = 2**53 + 1
    a, b, c = GraphNode(big, ['P']), GraphNode(2, ['P']), GraphNode('4:x:3', ['P'])
    # a -> b, then c -> b: the second step runs against the relationship.
    path = GraphPath([a, b, c], [GraphRelationship(7, 'K', big, 2), GraphRelationship(8, 'K', '4:x:3', 2)])
    out = collect_graph([{'p': path, 'again': a}], row_limit=5, sanitize=str)
    assert out['rows'] == [
        {
            'p': {'kind': 'path', 'nodes': [str(big), '2', '4:x:3'], 'relationships': ['7', '8']},
            'again': {'kind': 'node', 'id': str(big)},
        }
    ]
    assert [n['id'] for n in out['nodes']] == [str(big), '2', '4:x:3']
    assert [(r['start'], r['end']) for r in out['relationships']] == [(str(big), '2'), ('4:x:3', '2')]
    assert out['truncated'] is False


def test_a_returned_map_with_a_kind_key_is_wrapped_so_it_is_never_taken_for_a_reference():
    node = GraphNode(1, ['P'], {'kind': 'node', 'id': '9'})
    rows = [{'n': node}, {'n': {'kind': 'node', 'id': '999', 'm': node}}, {'n': {'a': 1}}]
    out = collect_graph(rows, row_limit=5, sanitize=lambda v: v)
    assert [r['n'] for r in out['rows']] == [
        {'kind': 'node', 'id': '1'},
        {'kind': 'map', 'value': {'kind': 'node', 'id': '999', 'm': {'kind': 'node', 'id': '1'}}},
        {'a': 1},
    ]
    assert out['nodes'] == [{'id': '1', 'labels': ['P'], 'properties': {'kind': 'node', 'id': '9'}}]


def test_read_query_is_console_only_and_takes_no_graph_argument():
    meta = GraphInstanceBase.read_query.__tool_meta__
    assert meta['console_only'] is True
    schema = meta['input_schema'](_instance(_Global()))
    assert schema['required'] == ['query']
    assert set(schema['properties']) == {'query', 'params', 'limit'}
