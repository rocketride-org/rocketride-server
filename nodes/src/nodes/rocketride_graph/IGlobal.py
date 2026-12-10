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

"""RocketRide cloud graph global state: configuration only.

The node is served by the graph door (plan R7 §7.6). The server's gateway runs
every query: it holds the tenant database's connection, its Apache AGE
version and the Cypher-to-AGE translation (``ai.common.graph.age``), and it
caches the reflected schema. So this IGlobal holds no connection, no DSN, no
AGE version and no schema cache. It holds what its configuration says: the
scope word its instances open the door with, and whether raw Cypher may run.

The query hooks of ``GraphGlobalBase`` run on the session the calling
instance hands them: that instance's ``self.graph`` for the configured scope
(``IInstance._graph_session``), which belongs to that binding alone. Each
hook maps onto one door call:

====================  ==================================================
hook                  door call
====================  ==================================================
``_run_query``        ``query(..., read_only=True)``: the gateway's safe
                      translation, in a READ ONLY transaction
``_read_rows``        the same call, for the ``read_query`` tool
``_run_query_raw``    ``query(..., read_only=False)``: the EXECUTE path
``_validate_query``   ``explain``
``schema_for``        ``schema`` (``edges`` read as ``relationships``);
                      ``graphs`` only when it fails, to name a missing
                      graph
====================  ==================================================

Every door call is one transaction of its own in the gateway (C9): the graph
door has no begin, commit or rollback, as the node had none before. The graph
name, the row caps and the timeout are per-call parameters read from the
calling instance's ``settings``. The scope is configuration only (C3): a
caller cannot switch the database a call reaches. The execute gate is
configuration too: a caller cannot turn raw Cypher on.

A refusal (the scope, an authorization, a limit, or the graph door on a
server without a database broker) is raised by the door as ``DoorRefused``
and passes through every hook unchanged, so the instance can show it as a
refusal (``IInstance._refusal``). A ``DoorMemoryError`` (the server's memory
for door results held the call back) is temporary and never a verdict on a
query: ``_validate_query`` raises it rather than hand it to the repair loop.
"""

from typing import Any, Dict, List, Mapping, Optional, Tuple

from rocketlib import DoorMemoryError, DoorQueryError, warning

from ai.common.door_scope_words import door_scope_word, scope_problem
from ai.common.graph import GraphGlobalBase, GraphNode, GraphPath, GraphRelationship, max_execute_rows

#: The graph the provisioner creates in every RocketRide database.
DEFAULT_GRAPH_NAME = 'rocketride'


# =============================================================================
# The per-call values of this node, read from a call's settings
# =============================================================================


def graph_name(settings: Mapping) -> str:
    """Return the AGE graph this call addresses.

    Args:
        settings: The call's settings (``IInstance.settings``).

    Returns:
        str: The graph name, trimmed.
    """
    return str(settings['graph']).strip()


def max_rows(settings: Mapping) -> int:
    """Return this call's row ceiling for the safe read path (the schema bounds it).

    Args:
        settings: The call's settings (``IInstance.settings``).

    Returns:
        int: Between 1 and 25,000.
    """
    return int(settings['max_rows'])


def query_timeout(settings: Mapping) -> float:
    """Return this call's statement timeout in seconds, as the door takes it.

    The setting is in milliseconds, as it was when the node ran the statement
    itself; the door's ``timeout`` is in seconds.

    Args:
        settings: The call's settings (``IInstance.settings``).

    Returns:
        float: The timeout in seconds.
    """
    return int(settings['query_timeout_ms']) / 1000.0


# =============================================================================
# The door's replies, in the shapes the graph base works with
# =============================================================================


def rows_of(result: Mapping) -> List[Dict[str, Any]]:
    """Return a door ``query`` reply's rows as column -> value dicts.

    Args:
        result: The reply, ``{columns, rows}``; a row is an object keyed by
            column, or a list in column order.

    Returns:
        List[Dict[str, Any]]: One dict per row.

    Raises:
        ValueError: A row is neither an object nor a list.
    """
    columns = list(result.get('columns') or [])
    rows: List[Dict[str, Any]] = []
    for row in result.get('rows') or []:
        if isinstance(row, Mapping):
            rows.append(dict(row))
        elif isinstance(row, (list, tuple)):
            rows.append(dict(zip(columns, row)))
        else:
            raise ValueError(f'the graph door returned a row of type {type(row).__name__}, not an object or a list')
    return rows


def schema_of(result: Mapping) -> Dict[str, Any]:
    """Return a door ``schema`` reply in the shape the LLM prompt reads.

    Args:
        result: The reply, ``{nodes: {label: [[property, type], ...]},
            edges: [{type, start, end}, ...]}``.

    Returns:
        Dict[str, Any]: ``{'nodes': {label: [(property, type), ...]},
        'relationships': [{'type', 'start', 'end'}, ...]}``.

    Raises:
        ValueError: A property is not a ``[property, type]`` pair.
    """
    nodes: Dict[str, List[Tuple[str, str]]] = {}
    for label, properties in (result.get('nodes') or {}).items():
        pairs: List[Tuple[str, str]] = []
        for entry in properties or []:
            if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                raise ValueError(f'the graph door described a property of {label!r} as {entry!r}, not [name, type]')
            pairs.append((str(entry[0]), str(entry[1])))
        nodes[str(label)] = pairs
    relationships = [
        {'type': str(edge.get('type') or ''), 'start': str(edge.get('start') or ''), 'end': str(edge.get('end') or '')}
        for edge in result.get('edges') or []
        if isinstance(edge, Mapping) and edge.get('type')
    ]
    return {'nodes': nodes, 'relationships': relationships}


_VERTEX_KEYS = frozenset({'id', 'label', 'properties'})
_EDGE_KEYS = frozenset({'id', 'label', 'start_id', 'end_id', 'properties'})


def _is_entity(value: Any, keys: frozenset) -> bool:
    """Return True when ``value`` has the door's shape of a vertex or an edge (``keys``): AGE's integer id."""
    return (
        isinstance(value, Mapping)
        and set(value) == keys
        and isinstance(value['id'], int)
        and not isinstance(value['id'], bool)
        and isinstance(value['label'], str)
        and isinstance(value['properties'], Mapping)
    )


def _is_vertex(value: Any) -> bool:
    return _is_entity(value, _VERTEX_KEYS)


def _is_edge(value: Any) -> bool:
    return _is_entity(value, _EDGE_KEYS)


def _door_graph_value(value: Any) -> Any:
    """Read a door value's vertex, edge and path shapes back as the ``graph_result`` types.

    The door decodes AGE's ``::vertex``, ``::edge`` and ``::path`` to plain
    values (``ai.common.graph.age.decode``): a vertex is a map of exactly
    ``id``, ``label`` and ``properties``, an edge one of exactly ``id``,
    ``label``, ``start_id``, ``end_id`` and ``properties``, and a path the
    list of them, vertex and edge in turn, in traversal order. Those shapes
    are what is read back; a map the query builds with exactly those keys
    reads as an entity too, since the door's reply does not tell them apart.

    Args:
        value: One cell of a door ``query`` reply, or a value inside one.

    Returns:
        Any: ``value`` with each entity shape as ``GraphNode``,
        ``GraphRelationship`` or ``GraphPath``.
    """
    if _is_vertex(value):
        return GraphNode(value['id'], [value['label']] if value['label'] else [], value['properties'])
    if _is_edge(value):
        return GraphRelationship(value['id'], value['label'], value['start_id'], value['end_id'], value['properties'])
    if isinstance(value, (list, tuple)):
        if (
            len(value) >= 3
            and len(value) % 2 == 1
            and all(_is_vertex(v) for v in value[0::2])
            and all(_is_edge(e) for e in value[1::2])
        ):
            # A path alternates vertex, edge, vertex, ... in traversal order
            entities = [_door_graph_value(v) for v in value]
            return GraphPath(entities[0::2], entities[1::2])
        return [_door_graph_value(v) for v in value]
    if isinstance(value, Mapping):
        return {key: _door_graph_value(item) for key, item in value.items()}
    return value


class IGlobal(GraphGlobalBase):
    """The RocketRide cloud graph's control: its scope word and its execute gate, nothing else."""

    supports_execute_params = True
    # The graph is a per-call parameter and the IGlobal has no connection:
    # nothing is reflected before a call names a graph
    reflect_at_start = False

    #: The scope word every instance opens its door with: ``@me``, ``@team``,
    #: ``@org`` or ``@<team name>`` (an empty scope is read as ``@org``).
    #: Configuration, never a parameter, so a caller cannot switch it (C3).
    scope: str = ''

    #: Whether the execute tool may run raw Cypher. Configuration, never a
    #: parameter, so a caller cannot turn it on.
    allow_execute: bool = False

    # ------------------------------------------------------------------
    # Lifecycle: configuration only
    # ------------------------------------------------------------------

    def beginGlobal(self) -> None:
        """Read the scope word and the execute gate from the control's config, refusing a scope the door would not take.

        No database is reached here: the door opens on an instance's first
        call, for that instance's binding, and the gateway decides the scope
        then. A value that is no scope word (an old ``org``/``team``/``user``,
        ``@public``, ``=user/...``) is refused here, before any call, as the
        IValidator refuses it at save.

        Raises:
            ValueError: The configured scope is not a scope word.
        """
        problem = scope_problem(self.config['scope'])
        if problem is not None:
            raise ValueError(problem)
        # An empty scope is read as @org (door_scope_word), as the setting says: never the caller's own database
        self.scope = door_scope_word(self.config['scope'])

        # Fail safe: only an explicit true turns raw Cypher on; an absent or None value
        # (a config the schema's default did not fill) keeps it off
        self.allow_execute = self.config.get('allow_execute') is True

    # ------------------------------------------------------------------
    # The schema of the graph a call names
    # ------------------------------------------------------------------

    def schema_for(self, settings: Mapping, *, session: Any) -> Dict[str, Any]:
        """Return the schema of the graph this call addresses.

        The gateway caches the reflection (60 s), so nothing is cached here,
        and the catalog of graphs is read only when the reflection fails.

        Args:
            settings: The calling instance's ``self.settings``.
            session: The instance's graph door for the configured scope.

        Returns:
            Dict[str, Any]: ``{'nodes': {...}, 'relationships': [...]}``;
            empty when the database refused the reflection.

        Raises:
            RuntimeError: The graph does not exist in the scope's database.
            DoorRefused: The door refused the call.
        """
        name = graph_name(settings)

        # Step 1: the reflection, usually from the gateway's cache; a refusal or a
        # transport failure is no reflection failure, so it passes
        try:
            return self._reflect_schema(name, session=session)
        except DoorQueryError as e:
            failure = e

        # Step 2: the node never creates a graph, so a missing one is an error naming
        # it, never an empty schema; the catalog is read only when the reflection failed
        self._require_graph(name, session)

        # Step 3: reflection is a convenience for the LLM prompt, never a prerequisite
        warning(f'rocketride_graph: schema reflection failed, continuing without it: {failure}')
        return {'nodes': {}, 'relationships': []}

    def refresh_schema(self, settings: Mapping, *, session: Any) -> Dict[str, Any]:
        """Re-reflect the graph this call addresses, past the gateway's cache, and return it.

        The gateway holds the only cache, so the refresh asks it to reflect
        again; the next ``schema_for`` reads that reflection. The gateway drops
        its entry first and reflects best-effort: a failed label listing comes
        back as an empty schema (not cached), a failed label sample as a label
        with no properties and a failed edge sample as an edge with empty
        endpoints (both cached). A missing graph, a failed existence check, or a
        reflection past its time or cancelled raises, and the old entry is not
        kept.

        Args:
            settings: The calling instance's ``self.settings``.
            session: The instance's graph door for the configured scope.

        Returns:
            Dict[str, Any]: ``{'nodes': {...}, 'relationships': [...]}``.

        Raises:
            RuntimeError: The graph does not exist in the scope's database.
            DoorRefused: The door refused the call.
        """
        name = graph_name(settings)
        try:
            return self._reflect_schema(name, session=session, strict=True)
        except DoorQueryError:
            self._require_graph(name, session)
            raise

    def _require_graph(self, name: str, session: Any) -> None:
        """Raise when the scope's database has no AGE graph called ``name``."""
        if name not in session.graphs():
            raise RuntimeError(
                f'AGE graph {name!r} does not exist in this RocketRide database. '
                f'Every RocketRide database comes with the {DEFAULT_GRAPH_NAME!r} graph; use it, '
                f"or create this one first (SELECT create_graph('{name}'))."
            )

    def _reflect_schema(self, graph: Optional[str] = None, *, session: Any, strict: bool = False) -> Dict[str, Any]:
        """Reflect ``graph`` through the door: labels, sampled property types, relationship endpoints.

        Args:
            graph: The AGE graph; None reflects the default graph.
            session: The instance's graph door for the configured scope.
            strict: Reflect again past the gateway's cache (``refresh_schema``);
                the gateway's reflection stays best-effort either way.

        Returns:
            Dict[str, Any]: ``{'nodes': {...}, 'relationships': [...]}``.
        """
        return schema_of(session.schema(graph or DEFAULT_GRAPH_NAME, refresh=strict))

    # ------------------------------------------------------------------
    # Query paths: each is one door call, one transaction in the gateway
    # ------------------------------------------------------------------

    def read_row_cap(self, settings: Mapping) -> int:
        """Row ceiling of this call's safe read path (its ``max_rows``).

        Args:
            settings: The calling instance's ``self.settings``.

        Returns:
            int: The ceiling.
        """
        return max_rows(settings)

    def _run_query(
        self,
        query: str,
        params: Optional[Dict] = None,
        limit: Optional[int] = None,
        *,
        session: Any,
        settings: Mapping,
    ) -> List[Dict]:
        """Read-only path: the gateway's safe translation, in a READ ONLY transaction.

        The door is asked for exactly the rows the caller keeps: ``limit``
        (``get_data``, which clamps it to ``max_rows`` first) or, with no
        limit (the lane path), the call's ``max_rows``. No probe row is asked
        for: the door serves at most 25,000 rows, so a probe past a limit of
        25,000 could not be asked, and a full page of exactly 25,000 read as
        complete. The door's reply says whether it cut the
        result (``more``) instead.

        The graph base tells a cut page by ``len(rows) > limit`` (this hook's
        contract: at most ``limit + 1`` rows), so a cut page under a limit
        carries one empty row past it; ``get_data`` slices it off before any
        row is returned. The lane path has no limit and reports no cut, as
        before: its result is cut at ``max_rows`` by design.

        Args:
            query: The Cypher statement.
            params: Values for its ``$name`` placeholders.
            limit: The row limit the caller slices against.
            session: The instance's graph door for the configured scope.
            settings: The calling instance's ``self.settings``.

        Returns:
            List[Dict]: The rows, at most the cap, and with a limit one empty
            row past it when the door cut the result.

        Raises:
            DoorRefused: The door refused the call.
            DoorQueryError: The translation or the database refused the statement.
        """
        row_cap = max_rows(settings)
        # max_rows is at most 25,000 (the schema bounds it), so the ask never
        # passes the door's ceiling
        cap = row_cap if limit is None else min(int(limit), row_cap)
        result = session.query(
            query,
            params or None,
            graph=graph_name(settings),
            read_only=True,
            max_rows=cap,
            timeout=query_timeout(settings),
        )
        rows = rows_of(result)[:cap]
        if limit is not None and result.get('more'):
            # The base reads a cut page as one row past the limit; this empty row is
            # that signal, and get_data slices it off with rows[:limit]
            rows.append({})
        return rows

    def _read_rows(
        self,
        query: str,
        params: Optional[Dict],
        cap: int,
        *,
        session: Any,
        settings: Mapping,
        graph: bool = False,
    ) -> List[Dict]:
        """The ``read_query`` tool's read: the same door call as ``_run_query``, at most ``cap`` rows.

        ``_run_query`` keeps its own door call (it reports a cut by the door's
        ``more``), so only ``read_query`` reads through here, with ``cap`` one
        row past its limit. The door serves at most ``max_rows`` rows, so
        ``cap`` is asked for up to that; when the door cut the result below
        ``cap``, one empty row past the rows is the cut's signal, as in
        ``_run_query``, and ``read_query`` never returns it.

        The door returns rows decoded to plain values: a vertex as ``{id,
        label, properties}``, an edge as ``{id, label, start_id, end_id,
        properties}``, a path as the list of those in traversal order. With
        ``graph`` those shapes are read back as ``GraphNode``,
        ``GraphRelationship`` and ``GraphPath`` (:func:`_door_graph_value`).

        Args:
            query: The Cypher statement, already through ``check_read_cypher``.
            params: Values for its ``$name`` placeholders.
            cap: The most rows to return.
            session: The instance's graph door for the configured scope.
            settings: The calling instance's ``self.settings``.
            graph: Return graph entities as the ``graph_result`` types.

        Returns:
            List[Dict]: At most ``cap`` rows.

        Raises:
            DoorRefused: The door refused the call.
            DoorQueryError: The translation or the database refused the statement.
        """
        # max_rows is at most 25,000 (the schema bounds it), the door's ceiling
        ask = min(int(cap), max_rows(settings))
        result = session.query(
            query,
            params or None,
            graph=graph_name(settings),
            read_only=True,
            max_rows=ask,
            timeout=query_timeout(settings),
        )
        rows = rows_of(result)[:ask]
        if graph:
            rows = [{key: _door_graph_value(value) for key, value in row.items()} for row in rows]
        if result.get('more') and len(rows) < cap:
            rows.append({})
        return rows

    def _run_query_raw(
        self, query: str, params: Optional[Dict[str, Any]] = None, *, session: Any, settings: Mapping
    ) -> Dict[str, Any]:
        """EXECUTE path: no read-only gate or semantic firewall, the resource caps still apply.

        ``params`` binds ``$name`` values, so they skip the query text and its
        length cap. A result over ``max_execute_rows`` fails in the gateway
        before commit (``DoorQueryError`` kind ``overflow``), so nothing of an
        over-cap write is saved.

        Args:
            query: The raw Cypher statement.
            params: Values for its ``$name`` placeholders.
            session: The instance's graph door for the configured scope.
            settings: The calling instance's ``self.settings``.

        Returns:
            Dict[str, Any]: ``{'rows': [...], 'affected_rows': int}``.

        Raises:
            ValueError: The node's config does not allow execute; the door is not called.
            DoorRefused: The door refused the call.
            DoorQueryError: The translation or the database refused the statement, or its result is over the cap.
        """
        # The gate is the control's (beginGlobal), never the call's: whatever a call's settings say
        if not self.allow_execute:
            raise ValueError('execute tool is disabled for this node (set allow_execute=true)')

        result = session.query(
            query,
            params or None,
            graph=graph_name(settings),
            read_only=False,
            max_rows=max_execute_rows(settings),
            timeout=query_timeout(settings),
        )
        rows = rows_of(result)
        # AGE exposes no write counters (unlike Bolt); affected_rows reports
        # the result-row count, 0 for a write without a RETURN clause
        return {'rows': rows, 'affected_rows': len(rows)}

    def _validate_query(self, query: str, *, session: Any, settings: Mapping) -> Tuple[bool, str]:
        """EXPLAIN the translated statement without executing it.

        Translation errors (syntax, firewall, capability) come back as the
        verdict's error, so the LLM repair loop gets the layer's own messages.

        Args:
            query: The generated Cypher statement.
            session: The instance's graph door for the configured scope.
            settings: The calling instance's ``self.settings``.

        Returns:
            Tuple[bool, str]: ``(True, '')``, or ``(False, error)``.

        Raises:
            DoorRefused: The door refused the call: no repair can fix it.
            DoorMemoryError: The server's memory for door results held the explain back: temporary, and no verdict
                on the query, so it never feeds the repair loop.
        """
        try:
            verdict = session.explain(query, graph=graph_name(settings))
        except DoorMemoryError:
            # Not the Cypher's fault: a repair cannot fix it, and the model would be told a valid query is invalid
            raise
        except DoorQueryError as e:
            return False, str(e)
        if verdict.get('valid'):
            return True, ''
        return False, str(verdict.get('error') or 'the graph door rejected the query')
