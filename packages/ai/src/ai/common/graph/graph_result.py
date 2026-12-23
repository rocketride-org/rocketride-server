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

"""The graph-shaped result of ``read_query``: rows, plus the nodes and relationships they hold.

Each driver turns its engine's entities into ``GraphNode``, ``GraphRelationship``
and ``GraphPath``; ``collect_graph`` then lifts them out of the rows into two
lists keyed by id, leaving a small reference in each cell. A map the query
returns that has its own ``kind`` key is wrapped as ``{kind: 'map', value}``, so
a cell is a reference only where the driver read an entity. Entity ids are
strings, whatever the engine uses (AGE ids can pass 2**53, which a JavaScript
number cannot hold); an id the query returns as a plain value is left as the
engine gives it. A relationship keeps its own start and end, and a path keeps
its nodes in traversal order, so direction is never guessed from the order.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Mapping, Optional, Sequence

# Caps per read_query call, beside its row limit: a few long paths can hold
# far more entities than rows.
MAX_READ_NODES = 5000
MAX_READ_RELATIONSHIPS = 5000


@dataclass
class GraphNode:
    """A node as a driver read it."""

    id: Any
    labels: Sequence[str] = ()
    properties: Mapping[str, Any] = field(default_factory=dict)


@dataclass
class GraphRelationship:
    """A relationship, with the ids of the node it starts at and the node it ends at."""

    id: Any
    type: str
    start: Any
    end: Any
    properties: Mapping[str, Any] = field(default_factory=dict)


@dataclass
class GraphPath:
    """A path: its nodes in traversal order, and the relationship between each pair."""

    nodes: Sequence[GraphNode]
    relationships: Sequence[GraphRelationship]


class _Collector:
    """Gathers the entities of one row, so a row that passes a cap is left out whole."""

    def __init__(self, sanitize: Callable[[Any], Any]):
        self.sanitize = sanitize
        self.nodes: Dict[str, Dict[str, Any]] = {}
        self.relationships: Dict[str, Dict[str, Any]] = {}

    def node(self, node: GraphNode) -> str:
        node_id = str(node.id)
        if node_id not in self.nodes:
            self.nodes[node_id] = {
                'id': node_id,
                'labels': [str(label) for label in node.labels],
                'properties': self.plain(node.properties),
            }
        return node_id

    def relationship(self, rel: GraphRelationship) -> str:
        rel_id = str(rel.id)
        if rel_id not in self.relationships:
            self.relationships[rel_id] = {
                'id': rel_id,
                'type': str(rel.type),
                'start': str(rel.start),
                'end': str(rel.end),
                'properties': self.plain(rel.properties),
            }
        return rel_id

    def cell(self, value: Any) -> Any:
        """Return ``value`` with each entity replaced by its reference, recording the entity."""
        if isinstance(value, GraphNode):
            return {'kind': 'node', 'id': self.node(value)}
        if isinstance(value, GraphRelationship):
            return {'kind': 'relationship', 'id': self.relationship(value)}
        if isinstance(value, GraphPath):
            return {
                'kind': 'path',
                'nodes': [self.node(n) for n in value.nodes],
                'relationships': [self.relationship(r) for r in value.relationships],
            }
        if isinstance(value, Mapping):
            out = {str(k): self.cell(v) for k, v in value.items()}
            # A returned map with its own kind key could pass for a reference.
            return {'kind': 'map', 'value': out} if 'kind' in out else out
        if isinstance(value, (list, tuple)):
            return [self.cell(v) for v in value]
        return self.sanitize(value)

    def plain(self, value: Any) -> Any:
        """Return a property value JSON-safe; properties hold no entities or references."""
        if isinstance(value, Mapping):
            return {str(k): self.plain(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.plain(v) for v in value]
        return self.sanitize(value)


def collect_graph(
    rows: Sequence[Mapping[str, Any]],
    *,
    row_limit: int,
    sanitize: Callable[[Any], Any],
    max_nodes: int = MAX_READ_NODES,
    max_relationships: int = MAX_READ_RELATIONSHIPS,
) -> Dict[str, Any]:
    """Split driver rows into rows of references plus de-duplicated nodes and relationships.

    Rows are taken in order until one would pass a cap; that row and the rest
    are left out, so every reference in the result resolves.

    Args:
        rows: Driver rows, at most ``row_limit + 1`` of them.
        row_limit: The rows the caller asked for; one more means the result is cut.
        sanitize: Makes a leaf value that is not an entity JSON-safe.
        max_nodes: Most distinct nodes in the result.
        max_relationships: Most distinct relationships in the result.

    Returns:
        Dict[str, Any]: ``rows``, ``nodes``, ``relationships``, ``truncated``
        and ``truncated_by`` (``'rows'``, ``'nodes'``, ``'relationships'`` or None).
    """
    nodes: Dict[str, Dict[str, Any]] = {}
    relationships: Dict[str, Dict[str, Any]] = {}
    kept: List[Dict[str, Any]] = []
    truncated_by: Optional[str] = 'rows' if len(rows) > row_limit else None

    for row in rows[:row_limit]:
        found = _Collector(sanitize)
        cells = {str(key): found.cell(value) for key, value in row.items()}
        new_nodes = {k: v for k, v in found.nodes.items() if k not in nodes}
        new_relationships = {k: v for k, v in found.relationships.items() if k not in relationships}
        if len(nodes) + len(new_nodes) > max_nodes:
            truncated_by = 'nodes'
            break
        if len(relationships) + len(new_relationships) > max_relationships:
            truncated_by = 'relationships'
            break
        nodes.update(new_nodes)
        relationships.update(new_relationships)
        kept.append(cells)

    return {
        'rows': kept,
        'nodes': list(nodes.values()),
        'relationships': list(relationships.values()),
        'truncated': truncated_by is not None,
        'truncated_by': truncated_by,
    }
