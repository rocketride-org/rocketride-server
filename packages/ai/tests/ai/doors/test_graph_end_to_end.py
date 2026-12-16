# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
A node's ``self.graph`` on a real PostgreSQL with Apache AGE, through every layer between the two.

The same chain as ``test_door_end_to_end`` (rocketlib's door, the engine's gateway, the data channel's dispatch,
the doors service, the real backend), with the target a database that has the ``age`` extension:
``RR_TEST_AGE_DSN`` names it. Each test makes a graph of its own and drops it.
"""

from __future__ import annotations

import os
import uuid
from typing import Any, Iterator

import pytest

from .test_door_end_to_end import BINDING, _Door

AGE_DSN = os.environ.get('RR_TEST_AGE_DSN')

pytestmark = [
    pytest.mark.skipif(not AGE_DSN, reason='Set RR_TEST_AGE_DSN to run the graph door end to end on Apache AGE'),
    pytest.mark.live_pg,
]


@pytest.fixture(scope='module')
def rig() -> Iterator[_Door]:
    """The doors on the AGE database and a node's doors through the real gateway, for the module."""
    made = _Door(AGE_DSN or '')
    try:
        yield made
    finally:
        made.close()


@pytest.fixture
def graph(rig: _Door) -> Iterator[Any]:
    """The node's ``self.graph`` and a graph of this test's own, dropped after it."""
    from rocketlib.doors import NodeGraph

    rig.install()
    door = NodeGraph(BINDING)
    door.name = f'g_{uuid.uuid4().hex[:12]}'
    try:
        yield door
    finally:
        door.close()
        rig.install()
        # The graph door has no drop: the database door does it, on the same target
        rig.db.execute('SELECT ag_catalog.drop_graph($1, true)', [door.name])


def test_a_graph_is_made_written_and_read_back(graph):
    name = graph.name
    assert graph.ensure(name) == {'created': True}
    assert graph.ensure(name) == {'created': False}
    assert name in graph.graphs()
    assert graph.info()['engine'] == 'age'

    wrote = graph.query(
        "CREATE (a:Person {name: 'Ann', age: 31})-[:KNOWS {since: 2020}]->(b:Person {name: 'Bob', age: 28}) "
        'RETURN a.name AS a, b.name AS b',
        graph=name,
        read_only=False,
    )
    assert wrote['rows'] == [{'a': 'Ann', 'b': 'Bob'}]

    read = graph.query('MATCH (n:Person) RETURN n.name AS name, n.age AS age ORDER BY n.name', graph=name)
    assert read['columns'] == ['name', 'age']
    assert read['rows'] == [{'name': 'Ann', 'age': 31}, {'name': 'Bob', 'age': 28}]

    # A parameter, and an edge walked
    known = graph.query(
        'MATCH (a:Person {name: $who})-[k:KNOWS]->(b:Person) RETURN b.name AS name, k.since AS since',
        {'who': 'Ann'},
        graph=name,
    )
    assert known['rows'] == [{'name': 'Bob', 'since': 2020}]

    # A whole vertex comes back as its JSON: its label and its properties
    [row] = graph.query("MATCH (n:Person {name: 'Ann'}) RETURN n", graph=name)['rows']
    assert row['n']['label'] == 'Person' and row['n']['properties'] == {'name': 'Ann', 'age': 31}


def test_a_read_only_query_writes_nothing_and_a_cut_read_says_more(graph):
    from rocketlib.doors import DoorError

    name = graph.name
    graph.ensure(name)
    graph.query("CREATE (:Person {name: 'Ann'}), (:Person {name: 'Bob'})", graph=name, read_only=False)

    # A write sent as a read is refused or fails; either way nothing is written
    with pytest.raises(DoorError):
        graph.query("CREATE (:Person {name: 'Eve'})", graph=name)
    names = graph.query('MATCH (n:Person) RETURN n.name AS name ORDER BY n.name', graph=name)
    assert names['rows'] == [{'name': 'Ann'}, {'name': 'Bob'}] and names['more'] is False

    cut = graph.query('MATCH (n:Person) RETURN n.name AS name ORDER BY n.name', graph=name, max_rows=1)
    assert cut['rows'] == [{'name': 'Ann'}] and cut['more'] is True


def test_explain_and_schema_answer_for_the_graph(graph):
    name = graph.name
    graph.ensure(name)
    graph.query("CREATE (:Person {name: 'Ann'})-[:KNOWS]->(:Person {name: 'Bob'})", graph=name, read_only=False)

    assert graph.explain('MATCH (n:Person) RETURN n.name AS name', graph=name) == {'valid': True, 'error': None}
    assert graph.explain('MATCH (n:Person RETURN', graph=name)['valid'] is False

    schema = graph.schema(name, refresh=True)
    assert 'Person' in schema['nodes']
    assert any(edge.get('type') == 'KNOWS' or edge.get('label') == 'KNOWS' for edge in schema['edges'])


def test_a_query_past_its_timeout_is_ended_and_the_door_is_usable_after(graph):
    from rocketlib.doors import DoorQueryError

    name = graph.name
    graph.ensure(name)
    graph.query("CREATE (:Person {name: 'Ann'})", graph=name, read_only=False)
    # A cross product of unwinds: far longer than its second
    slow = 'UNWIND range(1, 100000) AS a UNWIND range(1, 100000) AS b RETURN count(*) AS n'
    with pytest.raises(DoorQueryError) as late:
        graph.query(slow, graph=name, timeout=1)
    assert late.value.kind == 'timeout'
    assert graph.query('MATCH (n:Person) RETURN n.name AS name', graph=name)['rows'] == [{'name': 'Ann'}]
