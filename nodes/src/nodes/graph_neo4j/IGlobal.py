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

"""Neo4J graph node — global (shared) connection state.

Thin driver over ``GraphGlobalBase``: it owns the Bolt driver, the Neo4J
schema procedures and the execute gate (the node's setting), and inherits the
lifecycle, config parsing, schema caching and LLM query loop from the base
class. A node on the "connection" authentication method signs in with its
Neo4j connection's URI and login instead, held on the instance.
"""

from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Mapping, Optional, Tuple

from depends import depends

# neo4j is imported at module scope, so the requirements are installed before
# that happens. This module is only imported on the run path (config mode
# imports the validator alone), so the install never runs while a user is merely
# opening the node's settings panel.
depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

import neo4j
from neo4j.exceptions import Neo4jError, ServiceUnavailable

from rocketlib import error, warning
from ai.common.egress_chat import sanitize_provider_message

from ai.common.graph import (
    GraphGlobalBase,
    GraphNode,
    GraphPath,
    GraphRelationship,
    check_read_cypher,
    extra_read_procedures,
    max_execute_rows,
    strip_cypher_literals,
)
from ai.common.utils.outbound import connection_context, roots_pem

DEFAULT_URI = 'neo4j://localhost:7687'
DEFAULT_DATABASE = 'neo4j'
DEFAULT_USER = 'neo4j'

#: The credential type the connection mode asks the server for (services.json "credentials")
CONNECTION_TYPE = 'neo4j'

#: The authentication method whose login is the node's Neo4j connection (services.json "when")
CONNECTION_MODE = 'connection'

#: The verifying schemes (system trust, host name checked) and the plain scheme each is with encryption on
_SECURE_SCHEMES = {'neo4j+s': 'neo4j', 'bolt+s': 'bolt'}


def _with_operator_ca(uri: str) -> Tuple[str, Dict[str, Any]]:
    """
    The URI and driver settings that trust the operator's CA (RR_OUTBOUND_CA_FILE) beside the system's roots.

    The driver takes no context on a ``+s`` scheme, so with an operator CA such a URI goes as its plain scheme
    with encryption on and a context that verifies the certificate and its host name against the system's
    store and the operator's CA: what ``+s`` does, with that CA beside the roots. Without one, or on any other
    scheme (``+ssc`` verifies nothing), the URI is used as given.

    Args:
        uri: The node's URI.

    Returns:
        ``(uri, settings)`` for ``neo4j.GraphDatabase.driver``.
    """
    scheme, sep, rest = uri.partition('://')
    plain = _SECURE_SCHEMES.get(scheme.lower())
    if not sep or plain is None or not roots_pem(public=False).strip():
        return uri, {}
    return f'{plain}://{rest}', {'encrypted': True, 'ssl_context': connection_context('', base='system')}


# Statements Neo4j runs only in an auto-commit transaction: batched subqueries
# (``CALL { ... } IN [n] [CONCURRENT] TRANSACTIONS``) and Neo4j 4's
# ``USING PERIODIC COMMIT``.
_AUTO_COMMIT_ONLY = re.compile(
    r'\}\s*IN\s+(?:(?:\S+\s+)?CONCURRENT\s+)?TRANSACTIONS\b|\bUSING\s+PERIODIC\s+COMMIT\b',
    re.IGNORECASE,
)


# Errors that mean a schema procedure is unavailable to this server or user, so
# a refresh falls back to bare names as start does; any other error fails it.
_SCHEMA_FALLBACK_CODES = frozenset(
    {'Neo.ClientError.Procedure.ProcedureNotFound', 'Neo.ClientError.Security.Forbidden'}
)


def _failure_kind(e: BaseException) -> str:
    """Name a driver failure by its type and Neo4j's status code (``Neo.ClientError...``), never by its text."""
    code = getattr(e, 'code', None) if isinstance(e, Neo4jError) else None
    return f'{type(e).__name__} ({code})' if code else type(e).__name__


class IGlobal(GraphGlobalBase):
    """Neo4J-specific global connection state."""

    QUERY_TIMEOUT: float = 30.0  # Maximum seconds a Cypher query may run before being aborted.

    supports_execute_params = True

    driver: Optional[neo4j.Driver] = None

    uri: str = ''
    database: str = DEFAULT_DATABASE

    #: Whether raw Cypher may run (the execute tool and QuestionType.EXECUTE): the node's setting,
    #: which a call cannot turn on
    allow_execute: bool = False

    #: The connection mode's URI and login (``uri``, ``auth_method``, and the user and password or the token),
    #: held on the instance from the start to endGlobal; None on the node's own login
    connection: Optional[Dict[str, str]] = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def beginGlobal(self) -> None:
        """Read the execute gate from the control's config, then open the driver and cache the schema.

        The gate is the node's setting, not a param: a call cannot turn it on.
        Fail safe: only an explicit true turns it on; an absent or None value
        (a config the schema's default did not fill) keeps raw Cypher off.

        A start that fails at any step closes the driver it opened before the
        error goes up: the driver's connection pool holds the credentials, and
        the engine calls no endGlobal after a failed beginGlobal.

        On the connection method (``auth_method`` "connection") the URI and the
        login are the node's Neo4j connection's, fetched once here, before the
        base opens the driver, and held on this instance; the node's own URI is
        not used, and its database still is.

        Raises:
            ValueError: On the connection method, no connection could be had
                (the server's words), or it holds no URI, or neither or both of
                a password and a token.
        """
        self.allow_execute = self.config.get('allow_execute') is True
        try:
            # The same rule as the services.json "when": the connection method, and nothing else
            if self.config.get('auth_method') == CONNECTION_MODE:
                self.connection = self._fetch_connection()
            super().beginGlobal()
        except BaseException:
            # The engine calls no endGlobal after a failed start: close the driver and its pool here
            self.endGlobal()
            raise

    def endGlobal(self) -> None:
        """Close the driver as the base does, and let the connection's login go."""
        try:
            super().endGlobal()
        finally:
            self.connection = None

    def _fetch_connection(self) -> Dict[str, str]:
        """
        The node's Neo4j connection, fetched from the server for this control: its URI and its login.

        The connection holds exactly one of a password and a token (its type's "oneOf"); the login is returned the
        way ``_build_auth`` reads the node's own.

        Returns:
            ``{'uri', 'auth_method': 'token', 'token'}`` or ``{'uri', 'auth_method': 'userpass', 'user',
            'password'}``.

        Raises:
            ValueError: No connection could be had (the server's words, and what to do), or it holds no URI, or
                neither or both of a password and a token. Never quotes a password or a token.
        """
        try:
            fields = self.server.credentials(CONNECTION_TYPE).fields
        except Exception as e:
            raise ValueError(
                f'Neo4j signs in with a Neo4j connection, but none could be had ({e}); choose a connection '
                'for this node in its settings, or add one under Settings > Agent Connections'
            ) from None
        uri = str(fields.get('uri') or '').strip()
        if not uri:
            raise ValueError("Neo4j: the Neo4j connection's URI is empty")
        # A password is kept exactly as given (its whitespace is its own), as the node's own is
        password = str(fields.get('password') or '')
        token = str(fields.get('token') or '').strip()
        if bool(password) == bool(token):
            raise ValueError(
                'Neo4j: the Neo4j connection holds '
                + ('both a password and a token' if token else 'neither a password nor a token')
                + ': it holds exactly one of them'
            )
        if token:
            return {'uri': uri, 'auth_method': 'token', 'token': token}
        user = str(fields.get('user') or '').strip() or DEFAULT_USER
        return {'uri': uri, 'auth_method': 'userpass', 'user': user, 'password': password}

    # ------------------------------------------------------------------
    # Driver hooks
    # ------------------------------------------------------------------

    def _open_driver(self, config: Dict[str, Any]) -> None:
        """Open the Bolt driver and verify both the DBMS and the target database.

        The URI and the login are the node's own, or on the connection method its connection's (fetched in
        beginGlobal); the database is always the node's.
        """
        login = self.connection or config
        self.uri = str(login.get('uri') or DEFAULT_URI).strip() or DEFAULT_URI
        self.database = str(config.get('database') or DEFAULT_DATABASE).strip() or DEFAULT_DATABASE

        try:
            uri, trust = _with_operator_ca(self.uri)
            self.driver = neo4j.GraphDatabase.driver(uri, auth=self._build_auth(login), **trust)
            self.driver.verify_connectivity()
            # verify_connectivity() only checks the home database — probe the
            # configured one so a wrong name or missing permission fails fast.
            with self.driver.session(database=self.database) as session:
                session.run('RETURN 1').consume()
        except (ServiceUnavailable, Neo4jError) as e:
            error(f'Neo4J connection failed: {type(e).__name__}')
            raise

    def _close_driver(self) -> None:
        """Close the driver if one is open; ``driver`` is None afterwards even when the close raises."""
        if self.driver is not None:
            try:
                self.driver.close()
            finally:
                self.driver = None

    def _probe_connection(self, config: Dict[str, Any]) -> None:
        """Save-time probe: connect and run RETURN 1, reporting failures as warnings.

        The connection method is not probed: its URI and login are the connection's, which only a start fetches,
        and a start checks it.
        """
        if config.get('auth_method') == CONNECTION_MODE:
            return
        uri = str(config.get('uri') or DEFAULT_URI).strip() or DEFAULT_URI
        database = str(config.get('database') or DEFAULT_DATABASE).strip() or DEFAULT_DATABASE

        tmp_driver = None
        try:
            uri, trust = _with_operator_ca(uri)
            tmp_driver = neo4j.GraphDatabase.driver(uri, auth=self._build_auth(config), connection_timeout=5, **trust)
            tmp_driver.verify_connectivity()
            with tmp_driver.session(database=database) as session:
                session.run('RETURN 1').consume()
        except neo4j.exceptions.AuthError as e:
            warning(f'Authentication failed: {sanitize_provider_message(str(e))}')
        except ServiceUnavailable as e:
            warning(f"Could not connect to Neo4J at the node's URI: {sanitize_provider_message(str(e))}")
        except Neo4jError as e:
            warning(sanitize_provider_message(str(e.message or e)))
        except Exception as e:
            warning(sanitize_provider_message(str(e)))
        finally:
            if tmp_driver is not None:
                try:
                    tmp_driver.close()
                except Exception:
                    pass

    def _read_rows(
        self, query: str, params: Optional[Dict], cap: int, *, settings: Mapping, graph: bool = False
    ) -> List[Dict]:
        """Run a read-only Cypher query in a READ session; return at most ``cap`` rows.

        Unlike FalkorDB's GRAPH.RO_QUERY, Bolt has no server-side read-only
        execution mode for a standalone instance: READ access guarantees routing
        to a replica in a cluster, and it is not proven that it refuses an APOC
        write. The check_read_cypher check is therefore the defence here, not
        just defence-in-depth.
        """
        refused = check_read_cypher(query, 'neo4j', extra_read_procedures(settings))
        if refused:
            raise ValueError(f'Refusing to execute unsafe (write/admin) Cypher statement: {refused}')

        convert = _graph_value if graph else _serialize_value
        with self.driver.session(
            database=self.database,
            default_access_mode=neo4j.READ_ACCESS,
        ) as session:
            result = session.run(neo4j.Query(query, timeout=self.QUERY_TIMEOUT), params or {})
            return [{key: convert(record[key]) for key in record.keys()} for _, record in zip(range(cap), result)]

    def _run_query_raw(
        self, query: str, params: Optional[Dict[str, Any]] = None, *, settings: Mapping
    ) -> Dict[str, Any]:
        """Execute a raw statement with no safety gate (the EXECUTE path).

        The statement runs in an explicit transaction that commits only after
        the row cap is checked, so a result over ``max_execute_rows`` is rolled
        back and a retry cannot duplicate the write. The session and its
        transaction end before this returns: one transaction per call, nothing
        left open for a later call. Batched statements run in
        auto-commit, the only mode Neo4j allows for them; each batch commits on
        its own, so the cap cannot undo them.

        ``params`` binds ``$name`` values as Bolt parameters. ``settings`` is the
        calling instance's ``self.settings``, which carries the call's row cap.

        Raises:
            ValueError: The node's config does not allow execute; nothing reaches the database.
        """
        # The gate is the control's (beginGlobal), never the call's: whatever a call's settings say
        if not self.allow_execute:
            raise ValueError('execute tool is disabled for this node (set allow_execute=true)')

        max_rows = max_execute_rows(settings)
        with self.driver.session(database=self.database) as session:
            if _needs_auto_commit(query):
                return self._read_execute_result(
                    session.run(neo4j.Query(query, timeout=self.QUERY_TIMEOUT), params or {}), max_rows
                )
            # Leaving the block commits; an exception inside it, the row cap's included, rolls back.
            with session.begin_transaction(timeout=self.QUERY_TIMEOUT) as tx:
                return self._read_execute_result(tx.run(query, params or {}), max_rows)

    @staticmethod
    def _read_execute_result(result: neo4j.Result, max_rows: int) -> Dict[str, Any]:
        """Collect an EXECUTE result as ``{'rows', 'affected_rows'}``; raise past ``max_rows``."""
        rows = [_record_to_dict(record) for _, record in zip(range(max_rows + 1), result)]
        if len(rows) > max_rows:
            raise ValueError(f'EXECUTE query exceeded max_execute_rows={max_rows}')

        counters = result.consume().counters
        # Count writes unconditionally: a Cypher write commonly also returns rows
        # (CREATE (n) RETURN n), so a non-empty result set does not mean nothing
        # changed. The counters are 0 for a pure read anyway.
        affected = (
            counters.nodes_created
            + counters.nodes_deleted
            + counters.relationships_created
            + counters.relationships_deleted
            + counters.properties_set
            + counters.labels_added
            + counters.labels_removed
        )
        return {'rows': rows, 'affected_rows': affected}

    def _validate_query(self, query: str, *, settings: Mapping) -> Tuple[bool, str]:
        """Run EXPLAIN to check syntax without executing the query."""
        try:
            with self.driver.session(database=self.database) as session:
                session.run(f'EXPLAIN {query}').consume()
            return True, ''
        except Neo4jError as e:
            return False, str(e.message or e)
        except Exception as e:
            return False, str(e)

    def _reflect_schema(self, graph: Optional[str] = None, *, strict: bool = False) -> Dict[str, Any]:
        """Reflect node labels, their properties, and relationship types of the control's database."""
        schema: Dict[str, Any] = {'nodes': {}, 'relationships': []}

        try:
            with self.driver.session(database=self.database) as session:
                schema['nodes'] = self._reflect_nodes(session, strict)
                schema['relationships'] = self._reflect_relationships(session, strict)
        except Exception as e:
            if strict:
                raise
            warning(f'Neo4J schema reflection failed: {_failure_kind(e)}')

        return schema

    # ------------------------------------------------------------------
    # Neo4J helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _reflect_nodes(session, strict: bool) -> Dict[str, List[Tuple[str, str]]]:
        """Read labels and their property types, falling back to bare labels.

        ``strict`` falls back only when the procedure is unavailable and raises when neither works.
        """
        node_props: Dict[str, List[Tuple[str, str]]] = {}
        try:
            for record in session.run('CALL db.schema.nodeTypeProperties()'):
                raw_label = record.get('nodeType', '')
                label = raw_label.lstrip(':') if raw_label else ''
                if not label:
                    continue
                node_props.setdefault(label, [])
                prop = record.get('propertyName') or ''
                if prop:
                    types = record.get('propertyTypes') or []
                    node_props[label].append((prop, types[0] if types else 'ANY'))
        except Neo4jError as e:
            if strict and getattr(e, 'code', None) not in _SCHEMA_FALLBACK_CODES:
                raise
            try:
                for record in session.run('CALL db.labels()'):
                    label = record.get('label') or ''
                    if label:
                        node_props[label] = []
            except Neo4jError:
                if strict:
                    raise
        return node_props

    @staticmethod
    def _reflect_relationships(session, strict: bool) -> List[Dict[str, str]]:
        """Read relationship types with endpoints, falling back to bare types.

        ``strict`` falls back only when the procedure is unavailable and raises when neither works.
        """
        try:
            rels = []
            for record in session.run('CALL db.schema.visualization()'):
                for rel in record.get('relationships') or []:
                    # neo4j.graph.Relationship exposes metadata as attributes,
                    # not dict keys — rel.get('type') returns None.
                    rel_type = getattr(rel, 'type', None) or ''
                    if rel_type:
                        rels.append(
                            {
                                'type': rel_type,
                                'start': _first_label(getattr(rel, 'start_node', None)),
                                'end': _first_label(getattr(rel, 'end_node', None)),
                            }
                        )
            return rels
        except Neo4jError as e:
            if strict and getattr(e, 'code', None) not in _SCHEMA_FALLBACK_CODES:
                raise
            try:
                return [
                    {'type': r.get('relationshipType', ''), 'start': '', 'end': ''}
                    for r in session.run('CALL db.relationshipTypes()')
                    if r.get('relationshipType')
                ]
            except Neo4jError:
                if strict:
                    raise
                return []

    @staticmethod
    def _build_auth(config: Dict[str, Any]) -> Any:
        """Build a bearer token or (user, password) tuple from the auth_method field."""
        auth_method = str(config.get('auth_method') or 'userpass').strip()
        if auth_method == 'token':
            return neo4j.bearer_auth(config.get('token', ''))
        user = str(config.get('user') or DEFAULT_USER).strip() or DEFAULT_USER
        return (user, config.get('password', ''))


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------


def _needs_auto_commit(query: str) -> bool:
    """Return True for a statement Neo4j refuses to run inside an explicit transaction."""
    return bool(_AUTO_COMMIT_ONLY.search(strip_cypher_literals(query)))


def _record_to_dict(record: neo4j.Record) -> Dict[str, Any]:
    """Convert a neo4j Record to a plain dict, serialising graph objects."""
    return {key: _serialize_value(record[key]) for key in record.keys()}


def _serialize_value(value: Any) -> Any:
    """Recursively convert Neo4J-specific types to JSON-serializable values."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    # neo4j.time.Duration and neo4j.spatial.Point are tuples: read them before the list branch
    if _is_duration(value):
        return value.iso_format()
    if _is_point(value):
        return {'srid': value.srid, **dict(zip('xyz', value))}
    if isinstance(value, (list, tuple)):
        return [_serialize_value(v) for v in value]
    if isinstance(value, dict):
        return {k: _serialize_value(v) for k, v in value.items()}
    # neo4j.graph.Node
    if hasattr(value, 'labels') and hasattr(value, 'items'):
        return {'_labels': list(value.labels), **{k: _serialize_value(v) for k, v in value.items()}}
    # neo4j.graph.Relationship
    if hasattr(value, 'type') and hasattr(value, 'items') and hasattr(value, 'start_node'):
        return {'_type': value.type, **{k: _serialize_value(v) for k, v in value.items()}}
    # neo4j.graph.Path
    if hasattr(value, 'nodes') and hasattr(value, 'relationships'):
        return {
            'nodes': [_serialize_value(n) for n in value.nodes],
            'relationships': [_serialize_value(r) for r in value.relationships],
        }
    # neo4j temporal types (DateTime, Date, Time)
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    return str(value)


def _is_duration(value: Any) -> bool:
    """Return True for a neo4j.time.Duration: a tuple of months, days, seconds and nanoseconds."""
    return isinstance(value, tuple) and hasattr(value, 'iso_format')


def _is_point(value: Any) -> bool:
    """Return True for a neo4j.spatial.Point: a tuple of coordinates with the srid that says what they mean."""
    return isinstance(value, tuple) and hasattr(value, 'srid')


def _graph_value(value: Any) -> Any:
    """Convert a Bolt value for read_query: entities to the graph_result types, the rest as _serialize_value does."""
    if isinstance(value, (list, tuple)) and not _is_duration(value) and not _is_point(value):
        return [_graph_value(v) for v in value]
    if isinstance(value, dict):
        return {k: _graph_value(v) for k, v in value.items()}
    # neo4j.graph.Path (a Relationship has .nodes too, but no .relationships)
    if hasattr(value, 'nodes') and hasattr(value, 'relationships'):
        return GraphPath([_graph_value(n) for n in value.nodes], [_graph_value(r) for r in value.relationships])
    # neo4j.graph.Relationship
    if hasattr(value, 'type') and hasattr(value, 'start_node') and hasattr(value, 'items'):
        return GraphRelationship(
            _element_id(value),
            value.type,
            _element_id(value.start_node),
            _element_id(value.end_node),
            {k: _serialize_value(v) for k, v in value.items()},
        )
    # neo4j.graph.Node
    if hasattr(value, 'labels') and hasattr(value, 'items'):
        return GraphNode(_element_id(value), sorted(value.labels), {k: _serialize_value(v) for k, v in value.items()})
    return _serialize_value(value)


def _element_id(entity: Any) -> str:
    """Return a Bolt entity's id as a string: element_id on Neo4j 5, the integer id before it."""
    element_id = getattr(entity, 'element_id', None)
    return str(element_id if element_id is not None else entity.id)


def _first_label(node: Any) -> str:
    """Extract the first label from a neo4j Node object, or '' if unavailable."""
    if node is None or not hasattr(node, 'labels'):
        return ''
    labels = list(node.labels)
    return labels[0] if labels else ''
