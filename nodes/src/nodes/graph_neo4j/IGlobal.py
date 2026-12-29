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
class. The node signs in with its Neo4j connection's URI and login, held on
the instance; the database is its own, narrowed by the connection: it must be
one the connection allows, and a node that names none takes the one database
the connection allows.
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
from rocketlib.credentials import Credential

from ai.common.graph import (
    GraphGlobalBase,
    check_read_cypher,
    extra_read_procedures,
    max_execute_rows,
    strip_cypher_literals,
)
from ai.common.scopes import ALL
from ai.common.utils import parse_bool, refuse_login
from ai.common.utils.outbound import connection_context, roots_pem

DEFAULT_USER = 'neo4j'

#: A bare word ``use``, in any case: no letter, digit or ``_`` touches it on either side (``_names_a_database``)
_BARE_USE = re.compile(r'(?<!\w)USE(?!\w)', re.IGNORECASE)

#: Before a bare ``use``, what makes it a name: rule 1 of ``_names_a_database``
_NAME_BEFORE = re.compile(
    r"""
    (?:
        [.$:(]
      | (?: [)\]}] | (?<!\w) (?!(?:WITH|AS)(?!\w)) \w+ ) \s* (?<!\w) AS
    )
    \s* \Z
    """,
    re.IGNORECASE | re.VERBOSE,
)

#: How far before a bare ``use`` rule 1 looks, in characters: what makes it a name stands right before it, so the
#: check reads a bounded window, never the whole statement again for each ``use`` (a statement of thousands of
#: ``n.use`` would cost the square of its length). A name set further off than this (hundreds of spaces between
#: ``(`` and ``use``) is read as a clause and refused, the safe direction.
_NAME_BEFORE_WINDOW = 256

#: After a bare ``use``, what makes it a name: rule 2 of ``_names_a_database``
_NAME_AFTER = re.compile(r'\s* (?: [:.,)\]};=<>+\-*/%^|\[] | \Z )', re.VERBOSE)

#: The credential type the node asks the server for (services.json "credentials")
CONNECTION_TYPE = 'neo4j'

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
        uri: The connection's URI.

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

    #: The database the session runs on: the node's, or the one its connection allows when it names none
    database: str = ''

    #: Whether raw Cypher may run (the execute tool and QuestionType.EXECUTE): the node's setting,
    #: which a call cannot turn on
    allow_execute: bool = False

    #: The connection's URI and login (``uri``, ``auth_method``, and the user and password, the token, or none),
    #: held on the instance from the start to endGlobal; None before and after
    connection: Optional[Dict[str, str]] = None

    #: The connection itself, for what it allows for the database (``check_databases``); None before and after
    credential: Optional[Credential] = None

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

        The URI and the login are the node's Neo4j connection's, fetched once
        here, before the base opens the driver, and held on this instance; the
        database is the node's, or the one the connection allows when it names
        none (``_open_driver``).

        Raises:
            ValueError: No connection could be had (the server's words), or it
                holds no URI or a login in its URI, or a login that does not
                fit its No authentication switch (``_fetch_connection``).
            CredentialRefused: The connection does not allow the node's
                database, or allows no one database for a node that names none.
        """
        self.allow_execute = self.config.get('allow_execute') is True
        try:
            self.connection = self._fetch_connection()
            super().beginGlobal()
        except BaseException:
            # The engine calls no endGlobal after a failed start: close the driver and its pool here
            self.endGlobal()
            raise

    def endGlobal(self) -> None:
        """Close the driver as the base does, and let the connection and its login go."""
        try:
            super().endGlobal()
        finally:
            self.connection = None
            self.credential = None

    def _fetch_connection(self) -> Dict[str, str]:
        """
        The node's Neo4j connection, fetched from the server for this control: its URI and its login.

        The connection holds one of a password and a token, or neither with its No authentication switch on, for a
        server with authentication off. The login is returned the way ``_build_auth`` reads it; the connection
        itself is kept as ``credential``, for what it allows for the database.

        Returns:
            ``{'uri', 'auth_method': 'token', 'token'}``, ``{'uri', 'auth_method': 'userpass', 'user',
            'password'}`` or ``{'uri', 'auth_method': 'none'}``.

        Raises:
            ValueError: No connection could be had (the server's words, and what to do), or it holds no URI, or a
                login in its URI, or both a password and a token, or neither without No authentication, or one of
                them with No authentication on. Never quotes a password, a token or the URI.
        """
        try:
            credential = self.server.credentials(CONNECTION_TYPE)
        except Exception as e:
            raise ValueError(
                f'Neo4j signs in with a Neo4j connection, but none could be had ({e}); choose a connection '
                'for this node in its settings, or add one under Settings > Agent Connections'
            ) from None
        fields = credential.fields
        uri = str(fields.get('uri') or '').strip()
        if not uri:
            raise ValueError("Neo4j: the Neo4j connection's URI is empty")
        # The driver refuses a login in a URI in words that quote the whole URI; and the URI is a plain field
        refuse_login(uri, "Neo4j: the Neo4j connection's URI")
        # A password is kept exactly as given: its whitespace is its own
        password = str(fields.get('password') or '')
        token = str(fields.get('token') or '').strip()
        no_login = parse_bool(fields.get('noLogin'))
        if password and token:
            raise ValueError('Neo4j: the Neo4j connection holds both a password and a token: it holds one of them')
        if no_login and (password or token):
            raise ValueError(
                'Neo4j: the Neo4j connection holds a password or a token, but No authentication is on: clear them, '
                'or turn No authentication off'
            )
        if not (password or token or no_login):
            raise ValueError(
                'Neo4j: the Neo4j connection holds neither a password nor a token: set one, or turn on No '
                'authentication for a server with authentication off'
            )
        self.credential = credential
        if no_login:
            return {'uri': uri, 'auth_method': 'none'}
        if token:
            return {'uri': uri, 'auth_method': 'token', 'token': token}
        user = str(fields.get('user') or '').strip() or DEFAULT_USER
        return {'uri': uri, 'auth_method': 'userpass', 'user': user, 'password': password}

    # ------------------------------------------------------------------
    # Driver hooks
    # ------------------------------------------------------------------

    def _open_driver(self, config: Dict[str, Any]) -> None:
        """Open the Bolt driver and verify both the DBMS and the target database.

        The URI and the login are the connection's (fetched in beginGlobal). The database is the node's, or the one
        the connection allows when the node names none, and the connection must allow it: checked before any
        driver is built.

        Raises:
            CredentialRefused: The connection does not allow the node's database, or allows no one database for a
                node that names none (code ``not_allowed``, naming the connection).
        """
        self.uri = self.connection['uri']
        database = str(config.get('database') or '').strip() or self.credential.only('database')
        self.credential.require('database', database)
        self.database = str(database)

        try:
            uri, trust = _with_operator_ca(self.uri)
            self.driver = neo4j.GraphDatabase.driver(uri, auth=self._build_auth(self.connection), **trust)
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

    def _run_query(
        self, query: str, params: Optional[Dict] = None, limit: Optional[int] = None, *, settings: Mapping
    ) -> List[Dict]:
        """Execute a read-only Cypher query and return rows as plain dicts.

        Unlike FalkorDB's GRAPH.RO_QUERY, Bolt has no server-side read-only
        execution mode for a standalone instance. READ access refuses writes, but
        not reads of server settings, files or URLs, so the check_read_cypher
        check is the defence here, not just defence-in-depth.

        With ``limit`` set the caller wants truncation detection, so return one
        row past it (still bounded by ``read_row_cap``); with no limit (the lane
        path) fall back to the ``read_row_cap`` ceiling. The ceiling is the
        call's: ``settings`` is the calling instance's ``self.settings``.
        """
        refused = check_read_cypher(query, 'neo4j', extra_read_procedures(settings))
        if refused:
            raise ValueError(f'Refusing to execute unsafe (write/admin) Cypher statement: {refused}')
        self.check_databases(query)

        row_cap = self.read_row_cap(settings)
        cap = row_cap if limit is None else min(int(limit), row_cap) + 1
        with self.driver.session(
            database=self.database,
            default_access_mode=neo4j.READ_ACCESS,
        ) as session:
            result = session.run(neo4j.Query(query, timeout=self.QUERY_TIMEOUT), params or {})
            return [_record_to_dict(record) for _, record in zip(range(cap), result)]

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
        self.check_databases(query)

        max_rows = max_execute_rows(settings)
        with self.driver.session(database=self.database) as session:
            if _needs_auto_commit(query):
                return self._read_execute_result(
                    session.run(neo4j.Query(query, timeout=self.QUERY_TIMEOUT), params or {}), max_rows
                )
            # Leaving the block commits; an exception inside it, the row cap's included, rolls back.
            with session.begin_transaction(timeout=self.QUERY_TIMEOUT) as tx:
                return self._read_execute_result(tx.run(query, params or {}), max_rows)

    def check_databases(self, query: str) -> None:
        """Refuse a statement that names its own database (``USE``) while the connection allows only some.

        The session runs on the node's database, but a ``USE`` clause runs the statement, or a part of it, on
        another one the login may read. A connection that allows every database is not checked; while its list is
        limited, a statement holding a bare word ``use`` that is not clearly a name (``_names_a_database``) is
        refused before it is sent, whatever database it names: a missed ``USE`` would say nothing, a false refusal
        says this. The database user's own grants remain the wall; this keeps the node to what its connection says.

        Args:
            query: The statement about to be sent.

        Raises:
            CredentialRefused: Code ``not_allowed``: ``<connection> (<whose>) does not allow a statement that names
                its database (USE); write a variable named use as `use```.
        """
        credential = self.credential
        held = credential.scopes.get('database') if credential is not None else ALL
        if held == ALL or (isinstance(held, (list, tuple)) and ALL in held):
            return
        if _names_a_database(query):
            raise credential.refusal('a statement that names its database (USE); write a variable named use as `use`')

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
        """Run EXPLAIN to check syntax without executing the query; one naming its database is refused unplanned."""
        try:
            self.check_databases(query)
            with self.driver.session(database=self.database) as session:
                session.run(f'EXPLAIN {query}').consume()
            return True, ''
        except Neo4jError as e:
            return False, str(e.message or e)
        except Exception as e:
            return False, str(e)

    def _reflect_schema(self, graph: Optional[str] = None) -> Dict[str, Any]:
        """Reflect node labels, their properties, and relationship types of the control's database."""
        schema: Dict[str, Any] = {'nodes': {}, 'relationships': []}

        try:
            with self.driver.session(database=self.database) as session:
                schema['nodes'] = self._reflect_nodes(session)
                schema['relationships'] = self._reflect_relationships(session)
        except Exception as e:
            warning(f'Neo4J schema reflection failed: {_failure_kind(e)}')

        return schema

    # ------------------------------------------------------------------
    # Neo4J helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _reflect_nodes(session) -> Dict[str, List[Tuple[str, str]]]:
        """Read labels and their property types, falling back to bare labels."""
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
        except Neo4jError:
            try:
                for record in session.run('CALL db.labels()'):
                    label = record.get('label') or ''
                    if label:
                        node_props[label] = []
            except Neo4jError:
                pass
        return node_props

    @staticmethod
    def _reflect_relationships(session) -> List[Dict[str, str]]:
        """Read relationship types with endpoints, falling back to bare types."""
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
        except Neo4jError:
            try:
                return [
                    {'type': r.get('relationshipType', ''), 'start': '', 'end': ''}
                    for r in session.run('CALL db.relationshipTypes()')
                    if r.get('relationshipType')
                ]
            except Neo4jError:
                return []

    @staticmethod
    def _build_auth(login: Dict[str, str]) -> Any:
        """Build a bearer token, a (user, password) tuple, or None (no login), from what ``_fetch_connection`` returns."""
        if login['auth_method'] == 'none':
            return None
        if login['auth_method'] == 'token':
            return neo4j.bearer_auth(login['token'])
        return (login['user'], login['password'])


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------


def _cypher_words(query: str) -> str:
    """
    The statement as the ``USE`` check reads it: a comment is a space (Cypher reads it as one), a string or a
    back-quoted name is the word ``_``.

    A string or a back-quoted name stays a word, so it still stands between the words around it:
    ``WITH `n` USE other`` reads ``WITH _ USE other``, never ``WITH USE other``, and ``USE `a`.`b` MATCH`` reads
    ``USE _ . _ MATCH``, never ``USE . MATCH`` (a ``use`` before a ``.``, which rule 2 reads as a name). The spans
    are the ones ``strip_cypher_literals`` removes, in its one left-to-right pass.

    Args:
        query: The statement.

    Returns:
        The statement, its literals so replaced.
    """
    return strip_cypher_literals(query, ' _ ')


def _names_a_database(query: str) -> bool:
    """
    Whether a statement may hold a ``USE`` clause: refuse when in doubt.

    The statement is read as ``_cypher_words`` gives it (a comment is a space; a string or a back-quoted name is
    the word ``_``). Every bare word ``use`` in it, in any case, with no letter, digit or ``_`` touching it, is a
    ``USE`` clause unless one of these says it is a name:

    1. Before it, past whitespace, stands a ``.`` (a property key: ``n.use``), a ``$`` (a parameter: ``$use``), a
       ``:`` (a label or relationship type: ``(n:use)``, ``[:use]``; a map value: ``{k: use}``), a ``(`` (a
       variable or an argument: ``(use:Person)``, ``count(use)``, ``CALL (use) {``), or the keyword ``AS`` (an
       alias: ``RETURN 1 AS use``). ``AS`` counts only where it ends an expression: when what stands before it,
       past whitespace, is a ``)``, ``]``, ``}`` or a word other than ``WITH`` and ``AS``. In
       ``CALL { WITH as USE other ...}`` and ``WITH a, as USE other`` the word ``as`` is an imported variable, and
       the ``USE`` after it a clause.
    2. After it, past whitespace, comes the end of the statement or a sign no graph starts with: one of
       ``: . , ) ] } ; = < > + - * / % ^ | [`` (``use:Person``, ``{use: 1}``, ``use.age``, ``n {use}``,
       ``RETURN use``). A ``USE`` clause is followed by its graph: a name, a back-quoted name, a ``(`` or a
       ``$`` parameter.

    Rule 1 reads at most ``_NAME_BEFORE_WINDOW`` characters before the word, so the check stays linear in the
    statement's length.

    Nothing else is read: not where a query part starts, nor the options, ``EXPLAIN``, ``PROFILE``, ``UNION``,
    ``NEXT`` or ``THEN`` before it. So ``USE other``, ``USE(other)``, ``CALL () { USE(other) ...}``,
    ``PROFILE CYPHER 5 USE other``, ``... NEXT USE other`` and ``WITH `n` USE other`` each hold one; and so does a
    variable named ``use`` between two words (``RETURN use ORDER BY use``), a rare false refusal, which back-quoting
    the name (`` `use` ``) avoids.

    Args:
        query: The statement about to be sent.

    Returns:
        True when some bare ``use`` is not a name by rule 1 or rule 2.
    """
    words = _cypher_words(query)
    return any(
        not (
            _NAME_BEFORE.search(words, max(0, use.start() - _NAME_BEFORE_WINDOW), use.start())
            or _NAME_AFTER.match(words, use.end())
        )
        for use in _BARE_USE.finditer(words)
    )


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
    # neo4j temporal types (DateTime, Date, Time, Duration)
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    return str(value)


def _first_label(node: Any) -> str:
    """Extract the first label from a neo4j Node object, or '' if unavailable."""
    if node is None or not hasattr(node, 'labels'):
        return ''
    labels = list(node.labels)
    return labels[0] if labels else ''
