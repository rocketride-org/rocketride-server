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

"""Abstract IGlobal layer shared by every graph database node.

Graph engines differ in transport (Bolt, Redis protocol, HTTP, a door) and in
whether they can refuse writes server-side, but they share a small query
surface: run a read, run a raw statement, EXPLAIN a statement, reflect the
schema. The query hooks below are that surface; the transport lives in the
driver.

A node that supplies a session takes it on every hook that reaches the
database: what the statement runs on, supplied per call by the instance
(``GraphInstanceBase._graph_session``). A node whose IGlobal holds a
connection hands its driver as the session (``driver_session``). A node served
by a door (``rocketride_graph``, plan R7 §7.6) holds no connection on its
IGlobal: its instance hands ``self.graph`` for the configured scope, which
belongs to that binding and is never shared. A node that supplies no session
(it overrides neither ``driver_session`` nor ``_graph_session``, as
``graph_neo4j`` and ``graph_falkordb`` do not) keeps its driver on its IGlobal
and its hooks take no ``session``: the base calls them without one
(``uses_driver_session``, ``GraphInstanceBase._session_args``).

The IGlobal keeps only what is the same for every call of the control: a
driver's connection and its reflected schema (a cache), or, for a door node,
its configuration alone. Everything a caller may set per call (the
description, the gates, the row caps, the retry budget) is a parameter: the
instance reads it from ``self.settings`` and hands that view to the query
hooks below, so one control serves calls with different values without
rebuilding anything (plan 4.1 rule 4).

A driver node implements the driver lifecycle hooks and the query hooks. See
``nodes/src/nodes/graph_falkordb/IGlobal.py`` for a worked example, and
``nodes/src/nodes/rocketride_graph/IGlobal.py`` for a door node.
"""

from __future__ import annotations

import threading

from abc import ABC, abstractmethod
from typing import Any, Dict, FrozenSet, List, Mapping, Optional, Tuple

from rocketlib import IGlobalBase, debug, warning

from ai.common.utils import config_int, parse_bool

DEFAULT_MAX_EXECUTE_ROWS = 25000

#: ``_run_query``'s ``session`` when the calling instance supplies none (a node
#: whose hooks take no ``session``): nothing is passed on to ``_read_rows``.
_NO_SESSION: Any = object()
DEFAULT_MAX_VALIDATION_ATTEMPTS = 5
# The highest schema maximum of a graph node's max_attempts (rocketride_graph and graph_neo4j: 20, as on develop;
# graph_falkordb: 10). The resolver holds each node to its own maximum; this clamp never lowers a value it accepted.
MAX_VALIDATION_ATTEMPTS = 20


# =============================================================================
# The per-call values every graph node shares, read from a call's settings
# =============================================================================


def graph_description(settings: Mapping) -> str:
    """Return the user-written description of what this graph holds, for the LLM prompt.

    Args:
        settings: The call's settings (``IInstance.settings``).

    Returns:
        str: The description, or an empty string.
    """
    return str(settings.get('db_description') or '')


def max_validation_attempts(settings: Mapping) -> int:
    """Return how many times this call may re-ask the LLM after a rejected query.

    Args:
        settings: The call's settings (``IInstance.settings``).

    Returns:
        int: Between 1 and ``MAX_VALIDATION_ATTEMPTS``.
    """
    return config_int(
        settings, 'max_attempts', DEFAULT_MAX_VALIDATION_ATTEMPTS, min_value=1, max_value=MAX_VALIDATION_ATTEMPTS
    )


def allow_execute(settings: Mapping) -> bool:
    """Return whether this call may run raw statements.

    EXECUTE bypasses LLM translation and the read-only gate, so it is opt-in.

    Args:
        settings: The call's settings (``IInstance.settings``).

    Returns:
        bool: True when the EXECUTE path is on.
    """
    return parse_bool(settings.get('allow_execute'))


def extra_read_procedures(settings: Mapping) -> FrozenSet[str]:
    """Return the procedure names the operator adds to this engine's read list.

    The key is configuration only (no ``param``), so neither a caller nor an
    agent can set it. Names are exact: an entry holding ``*`` is dropped.

    Args:
        settings: The call's settings (``IInstance.settings``).

    Returns:
        FrozenSet[str]: The names, possibly empty.
    """
    raw = settings.get('extra_read_procedures')
    if not isinstance(raw, (list, tuple)):
        return frozenset()
    names = (item.strip() for item in raw if isinstance(item, str))
    return frozenset(name for name in names if name and '*' not in name)


def max_execute_rows(settings: Mapping) -> int:
    """Return the row ceiling of this call's EXECUTE path.

    Args:
        settings: The call's settings (``IInstance.settings``).

    Returns:
        int: Between 1 and ``DEFAULT_MAX_EXECUTE_ROWS``.
    """
    return config_int(
        settings, 'max_execute_rows', DEFAULT_MAX_EXECUTE_ROWS, min_value=1, max_value=DEFAULT_MAX_EXECUTE_ROWS
    )


class GraphGlobalBase(IGlobalBase, ABC):
    """Abstract base for the IGlobal layer of any graph database node."""

    # Cached graph schema, in the shape the LLM prompt expects:
    #   {'nodes': {label: [(property, type), ...]},
    #    'relationships': [{'type': ..., 'start': ..., 'end': ...}, ...]}
    graph_schema: Dict[str, Any]

    # True when the control has ONE graph, fixed by its config, so beginGlobal
    # reflects it once. A node whose graph is a per-call parameter sets False
    # and serves ``schema_for`` itself, per call.
    reflect_at_start: bool = True
    # True when _run_query_raw accepts a ``params`` keyword: the execute tool
    # then binds ``$name`` values instead of refusing them.
    supports_execute_params: bool = False
    # Serialises refresh_schema's reflect and publish, so a refresh that began
    # before a write cannot publish over a later one. One per node, created in
    # beginGlobal; None here so a global that never ran it fails loudly.
    _refresh_lock: Optional[threading.Lock] = None

    # ------------------------------------------------------------------
    # Driver lifecycle: a node whose IGlobal holds a connection implements
    # these. A node served by a door holds none, so the defaults do nothing
    # ------------------------------------------------------------------

    def _open_driver(self, config: Dict[str, Any]) -> None:
        """Open the client/driver and fail fast if the server is unreachable.

        A driver node must raise on bad host, credentials or database name, so
        a broken connection surfaces at pipeline start rather than on the
        first query. The default opens nothing: a node served by a door holds
        no connection on its IGlobal.

        Args:
            config: The control's resolved config.
        """

    def _close_driver(self) -> None:
        """Close the client/driver. Called once at pipeline teardown; the default has none to close."""

    def _probe_connection(self, config: Dict[str, Any]) -> None:
        """Save-time connectivity probe. Report problems with ``warning()``.

        Must not raise: this runs while the user is still editing the node, so
        a wrong password should produce a readable warning, not a stack trace.
        The default probes nothing: a node served by a door has no connection
        before a binding opens one.

        Args:
            config: The stored values, parameters included.
        """

    def driver_session(self) -> Any:
        """Return the session the query hooks run on when this IGlobal holds the connection.

        A driver node returns its own driver or client: the instance hands it
        to every hook (``GraphInstanceBase._graph_session``), and
        ``beginGlobal`` hands it to the reflection it runs at start.

        Returns:
            Any: The driver or client the hooks use.

        Raises:
            NotImplementedError: This node holds no connection on its IGlobal;
                its instance supplies the session (a door).
        """
        raise NotImplementedError(
            f'{type(self).__name__} holds no connection on its IGlobal: its instance supplies the session'
        )

    def uses_driver_session(self) -> bool:
        """Return True when this node overrides ``driver_session``, so its hooks take its driver as ``session``.

        A node that does not override it supplies no session from its IGlobal:
        ``beginGlobal`` then reflects with no ``session`` argument, as the
        hooks of such a node take none.

        Returns:
            bool: True when ``driver_session`` is the node's own.
        """
        return type(self).driver_session is not GraphGlobalBase.driver_session

    # ------------------------------------------------------------------
    # Abstract interface: the query hooks every graph node implements. Each
    # takes the session it runs on, supplied per call by the instance
    # ------------------------------------------------------------------

    @abstractmethod
    def _reflect_schema(self, graph: Optional[str] = None, *, session: Any, strict: bool = False) -> Dict[str, Any]:
        """Return the graph schema: node labels with properties, and relationships.

        ``graph`` names the graph to reflect on a node whose graph is a
        per-call parameter; it is None on a driver with one graph per control.
        ``session`` is what the reflection runs on: ``driver_session()`` for a
        driver node, the instance's door for a door node.

        Shape:
            {'nodes': {'Person': [('name', 'STRING'), ...]},
             'relationships': [{'type': 'KNOWS', 'start': 'Person', 'end': 'Person'}]}

        Reflection is best-effort: return whatever the engine exposes and warn on
        failure rather than raising — a missing schema degrades the generated
        query, it does not break the node. With ``strict`` (``refresh_schema``),
        a failed listing or sample raises instead, so nothing partial is published,
        where the driver reflects itself; rocketride_graph only passes it to the
        gateway, whose reflection stays best-effort.
        """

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
        """Run a read-only query and return at most ``cap`` rows: the node's one read path.

        ``_run_query`` and the ``read_query`` tool both read through it, unless
        a node overrides ``_run_query`` (``rocketride_graph``, whose door
        reports a cut itself). ``session`` is what the query runs on, supplied
        by the calling instance; a node that supplies none takes no
        ``session``. ``settings`` is the calling instance's ``self.settings``:
        the driver reads its per-call values (timeout, graph) from it.

        Implementations MUST refuse writes. The base runs ``check_read_cypher``
        on every query it generates and on every ``read_query``; also use the
        engine's own read-only execution path where it has one (FalkorDB's
        ``GRAPH.RO_QUERY``). On Neo4j the check is the defence: it is not
        proven that a READ access-mode session refuses an APOC write.

        ``params`` carries bound values for ``$name`` placeholders — user data
        must never be interpolated into the query string.

        Without ``graph``, cells are plain JSON-safe values. With it, nodes,
        relationships and paths come back as ``GraphNode``,
        ``GraphRelationship`` and ``GraphPath`` (``graph_result``).

        Not abstract: a node that implements ``_run_query`` itself and not
        this has no ``read_query``, and the tool answers ``valid: false``.

        Raises:
            NotImplementedError: This node has no read path of its own here.
        """
        raise NotImplementedError(f'{type(self).__name__} does not implement _read_rows: it has no read_query')

    def _run_query(
        self,
        query: str,
        params: Optional[Dict] = None,
        limit: Optional[int] = None,
        *,
        session: Any = _NO_SESSION,
        settings: Mapping,
    ) -> List[Dict]:
        """Execute a read-only query and return rows as plain JSON-safe dicts.

        ``session`` is what the query runs on, supplied by the calling
        instance and passed on to ``_read_rows``; a node that supplies none
        calls this without one, and its ``_read_rows`` gets none.
        ``settings`` is the calling instance's ``self.settings``.
        ``_read_rows`` holds the read-only contract.

        ``limit`` is the effective row limit the caller will slice against.
        When it is set, at most ``limit + 1`` rows come back, so the caller can
        tell a full page apart from a truncated one (``len(rows) > limit``).
        When it is None (the pipeline-lane path), ``read_row_cap(settings)``
        bounds the rows.
        """
        row_cap = self.read_row_cap(settings)
        cap = row_cap if limit is None else min(int(limit), row_cap) + 1
        session_args = {} if session is _NO_SESSION else {'session': session}
        return self._read_rows(query, params, cap, settings=settings, **session_args)

    @abstractmethod
    def _run_query_raw(self, query: str, *, session: Any, settings: Mapping) -> Dict[str, Any]:
        """Execute a raw statement with no safety gate (the EXECUTE path).

        ``session`` is what the statement runs on, supplied by the calling
        instance; ``settings`` is the calling instance's ``self.settings``.

        Returns ``{'rows': [...], 'affected_rows': N}``, mirroring the SQL side.
        Only reachable when the call's settings carry ``allow_execute``. The
        statement runs in ONE transaction that ends before this returns
        (commit on success, rollback on error): nothing stays open between
        calls, since the next call may land on another replica (plan 4.1
        rule 3). Must return
        at most ``max_execute_rows(settings)`` rows. A driver whose client streams the
        reply stops reading past the cap, which also bounds worker memory; a
        client that parses the whole reply first can only cut it afterwards,
        so there the cap bounds the result, not memory. On an
        engine with transactions, check the cap before commit, so a statement
        over it saves nothing and a retry cannot duplicate its writes. A
        statement the engine commits in batches on its own is outside that
        guarantee. On an engine with no rollback, a write over the cap is
        already saved: return the capped rows with ``'truncated': True`` rather
        than raise, so the caller does not retry it.

        A driver that sets ``supports_execute_params`` also accepts
        ``params: Optional[Dict]`` — bound values for ``$name`` placeholders.
        """

    @abstractmethod
    def _validate_query(self, query: str, *, session: Any, settings: Mapping) -> Tuple[bool, str]:
        """Check a generated query without executing it (EXPLAIN).

        ``session`` is what the EXPLAIN runs on, supplied by the calling
        instance; ``settings`` is the calling instance's ``self.settings``.

        Returns ``(True, '')`` when the engine accepts it, or ``(False, error)``.
        The error string is fed back to the LLM so it can repair its own query.
        """

    # ------------------------------------------------------------------
    # Driver-tunable defaults
    # ------------------------------------------------------------------

    def read_reply_cap(self) -> Optional[int]:
        """Row count the server cuts every read reply to without saying so, or None.

        FalkorDB overrides this with its ``RESULTSET_SIZE``, so ``read_query``
        can flag a reply the server cut below the caller's limit.
        """
        return None

    def read_row_cap(self, settings: Mapping) -> int:
        """Hard ceiling on rows a read query of this call (``get_data``, ``read_query``) may return.

        Drivers with their own row-cap key (FalkorDB's ``max_rows``) override
        this to expose that cap, so the tools can clamp the caller's ``limit``
        to it and report ``truncated`` honestly. The default lets any limit the
        base already clamped through unchanged.

        Args:
            settings: The calling instance's ``self.settings``.

        Returns:
            int: The row ceiling.
        """
        return max_execute_rows(settings)

    def schema_for(self, settings: Mapping, *, session: Any = None) -> Dict[str, Any]:
        """Return the schema of the graph this call addresses.

        The default serves the one graph the control's config names, reflected
        in ``beginGlobal``, so it never reaches the database. A node whose
        graph is a parameter overrides this and reads the graph the call names
        through ``session``.

        Args:
            settings: The calling instance's ``self.settings``.
            session: What a reflection runs on, supplied by the calling
                instance; none is passed for a node that supplies no session.

        Returns:
            Dict[str, Any]: ``{'nodes': {...}, 'relationships': [...]}``.
        """
        return self.graph_schema

    def refresh_schema(self, settings: Mapping, *, session: Any = None) -> Dict[str, Any]:
        """Re-reflect the schema of the graph this call addresses, publish it, and return it.

        A failure raises and leaves the cache as it was. The default replaces
        the one schema ``beginGlobal`` reflected, in a single assignment under
        ``_refresh_lock``; a driver whose graph is a parameter replaces that
        graph's entry only.

        Args:
            settings: The calling instance's ``self.settings``.
            session: What the reflection runs on, supplied by the calling
                instance as for ``schema_for``; none for a node that supplies
                no session.

        Returns:
            Dict[str, Any]: ``{'nodes': {...}, 'relationships': [...]}``.
        """
        if self._refresh_lock is None:
            raise RuntimeError('_refresh_lock is created in beginGlobal; this global never ran it')
        session_args = {} if session is None else {'session': session}
        with self._refresh_lock:
            refreshed = self._reflect_schema(strict=True, **session_args)
            self.graph_schema = refreshed
        return refreshed

    # ------------------------------------------------------------------
    # Lifecycle — identical across graph engines
    # ------------------------------------------------------------------

    def beginGlobal(self) -> None:
        """Open the driver and cache the graph schema.

        Only the control's config is read here: every parameter (description,
        gates, caps, budgets) is per call and reaches the hooks as ``settings``.
        The reflection at start runs on the driver's own session
        (``driver_session``) when the node supplies one, and with no
        ``session`` argument when it does not: a node with no connection on
        its IGlobal sets ``reflect_at_start`` False or overrides this method.
        """
        self.graph_schema = {'nodes': {}, 'relationships': []}
        self._refresh_lock = threading.Lock()

        # Step 1: open the driver on the control's config
        self._open_driver(self.config)

        # Step 2: a driver whose graph is per call reflects on first use instead
        if not self.reflect_at_start:
            debug(f'{self.config.node.provider}: connected; the schema is reflected per graph on first use')
            return

        # Reflection is a convenience for the LLM prompt, not a prerequisite for a
        # working connection — a driver bug here must not take down a live node.
        try:
            if self.uses_driver_session():
                self.graph_schema = self._reflect_schema(session=self.driver_session())
            else:
                self.graph_schema = self._reflect_schema()
        except Exception as e:
            warning(f'{self.config.node.provider}: schema reflection failed, continuing without it: {e}')
            self.graph_schema = {'nodes': {}, 'relationships': []}
        labels = len(self.graph_schema.get('nodes', {}))
        rels = len(self.graph_schema.get('relationships', []))
        debug(f'{self.config.node.provider}: connected; schema has {labels} label(s), {rels} relationship type(s)')

    def endGlobal(self) -> None:
        """Close the driver, swallowing teardown errors."""
        try:
            self._close_driver()
        except Exception as e:
            warning(f'{self.config.node.provider}: error closing driver: {e}')

    def validateConfig(self) -> None:
        """Save-time validation: probe the server so the user sees errors immediately."""
        try:
            # The stored values, parameters included: a save-time probe checks
            # what the form holds, which no call has overridden yet.
            self._probe_connection(self._resolved())
        except Exception as e:
            warning(str(e))
