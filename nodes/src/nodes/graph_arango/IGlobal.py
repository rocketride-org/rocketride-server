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

"""
Global (connection-level) state for the ArangoDB database node.

Manages the python-arango client lifecycle, multi-model schema reflection, query
execution, and query validation. All ArangoDB-specific knowledge lives here —
IInstance calls these methods without knowing the underlying driver.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional, Tuple

from depends import depends

# python-arango is imported at module scope, so the requirements are installed
# before that happens. This module is only imported on the run path (config
# mode imports the validator alone), so the install never runs while a user is
# merely opening the node's settings panel.
depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

import requests
from arango import ArangoClient
from arango.exceptions import ArangoError, JWTExpiredError, JWTRefreshError
from arango.http import DefaultHTTPClient

from ai.common.utils import no_cookie_session, parse_bool, refuse_login
from rocketlib import IGlobalBase, debug, error, warning

from .IValidator import open_database
from .utils import _is_aql_safe, _plan_is_modification


def _chain(e: BaseException) -> List[BaseException]:
    """``e`` and the errors it was raised from or during, outermost first.

    ``ArangoClient.db(verify=True)`` re-raises a ServerConnectionError as it is but wraps any other error its
    ping raised (a refused token's JWTRefreshError, a refused connection) in ``ArangoClientError("bad
    connection: ...")``, so what went wrong is on the wrapper's context.
    """
    chain: List[BaseException] = []
    while e is not None and e not in chain:
        chain.append(e)
        e = e.__cause__ or e.__context__
    return chain


def _one_kind(e: BaseException) -> str:
    """One error by its type, HTTP status and ArangoDB's numeric error code, never by its text."""
    status = getattr(e, 'http_code', None)
    code = getattr(e, 'error_code', None)
    detail = ', '.join(part for part in (f'HTTP {status}' if status else '', f'error {code}' if code else '') if part)
    return f'{type(e).__name__} ({detail})' if detail else type(e).__name__


def _failure_kind(e: BaseException) -> str:
    """Name a driver failure and what it was raised from, by type, status and error code, never by text."""
    return ' from '.join(_one_kind(one) for one in _chain(e))


def _start_error(e: BaseException, database: str) -> ValueError:
    """
    The one sentence a failed start raises: what went wrong, and which setting fixes it.

    Args:
        e: The driver's error: a connection failure, or an ArangoDB answer.
        database: The node's database name (the node's own setting).

    Returns:
        The error to raise, naming no host, key or server text.
    """
    chain = _chain(e)
    # An expired token is refused by the driver before any request: it has no HTTP status
    if any(isinstance(one, JWTExpiredError) for one in chain):
        return ValueError("ArangoDB: the token has expired: renew the token of the node's ArangoDB connection")
    # A token the server refuses (401, ArangoDB error 11) makes the driver try to refresh it, which a token
    # login has no user and password for: that refusal has no HTTP status either, and arrives wrapped
    if any(isinstance(one, JWTRefreshError) for one in chain):
        return ValueError(
            "ArangoDB refused the login: check the user and password, or the token, of the node's ArangoDB connection"
        )
    # The status first: python-arango raises ServerConnectionError WITH a status for a refused login (its
    # ping's 401 or 403) and for a database the login cannot open (404); only a failure with no status at all
    # (no answer: a refused or timed-out connection) means the server was not reached
    status = next((one.http_code for one in chain if getattr(one, 'http_code', None)), None)
    if not status:
        return ValueError(
            "ArangoDB: the server could not be reached: check the ArangoDB connection's endpoint and that the server "
            'is running'
        )
    if status in (401, 403):
        return ValueError(
            "ArangoDB refused the login: check the user and password, or the token, of the node's ArangoDB connection"
        )
    if status == 404:
        return ValueError(
            f"ArangoDB: the database {database!r} does not exist or this login cannot use it: check the node's Database"
        )
    return ValueError(
        f"ArangoDB: the start failed with HTTP {status}: check the ArangoDB connection's endpoint and the node's "
        'Database'
    )


DEFAULT_MAX_EXECUTE_ROWS = 25000

#: The credential type the node asks the server for (services.json "credentials")
CONNECTION_TYPE = 'arangodb'

# Map ArangoDB's numeric collection type codes to readable names.
_COLLECTION_TYPE_EDGE = 3


class _NoEnvironmentHTTPClient(DefaultHTTPClient):
    """python-arango's default HTTP client, on a session that reads nothing from the engine's environment.

    python-arango builds one ``requests`` session per host and sends every call
    of the node on it. Left to itself, that session takes from the engine's
    environment a proxy (``HTTP_PROXY``, ``HTTPS_PROXY``), a certificate bundle
    (``REQUESTS_CA_BUNDLE``, ``CURL_CA_BUNDLE``) and, for a request that carries
    no login of its own, the engine user's ``.netrc`` login. A token login is such
    a request: the token goes in a header, so the ``.netrc`` login's Basic header
    would replace it and be sent to the endpoint the connection names.

    This session takes none of them and keeps no cookie. Everything else
    python-arango sets is kept: its retries, its connection pool and its timeout.
    TLS is still verified, against the roots ``requests`` ships with.
    """

    def create_session(self, host: str) -> Any:
        """Build python-arango's session for ``host``, then move its adapter onto a session of the node's own.

        Args:
            host: The ArangoDB host URL.

        Returns:
            The ``requests`` session python-arango sends to ``host`` on.
        """
        built = super().create_session(host)
        # no_cookie_session reads nothing from the environment and carries the operator's outbound proxy and CA
        session = no_cookie_session()
        # python-arango's adapter carries its retries, its connection pool and its timeout
        for prefix, adapter in built.adapters.items():
            session.mount(prefix, adapter)
        return session


class IGlobal(IGlobalBase):
    """ArangoDB-specific global connection state."""

    QUERY_MAX_RUNTIME: float = 30.0  # Maximum seconds an AQL query may run before being aborted.
    QUERY_MEMORY_LIMIT: int = 1024 * 1024 * 1024  # Per-query memory ceiling in bytes (0 = unlimited).
    SCHEMA_SAMPLE_LIMIT: int = 25  # Documents sampled per collection to infer fields.

    # python-arango client + database handle — opened in beginGlobal, closed in endGlobal.
    client: Optional[ArangoClient] = None
    db: Optional[Any] = None

    # Cached multi-model schema:
    #   {'collections': {name: {'type': 'document'|'edge', 'fields': [(field, type), ...]}},
    #    'graphs': [...], 'views': [...]}
    graph_schema: Dict[str, Any]

    # Unprefixed config values set during beginGlobal. The description, the
    # retry budget and the row cap are per-call parameters: the instance reads
    # them from its settings.
    endpoint: str = ''

    #: The database the node opens: its own, or the one its connection allows when it names none
    database: str = ''

    #: Whether the execute tool may run raw AQL: the node's setting, which a call cannot turn on
    allow_execute: bool = False

    #: The connection's login (database, method, and the user and password or the token), held on the
    #: instance from the start to endGlobal; None before and after
    connection: Optional[Dict[str, str]] = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def beginGlobal(self) -> None:
        """Open the ArangoDB client, verify connectivity, and cache the schema.

        The resolver applied the defaults. The database and the execute gate
        are the node's settings, read here: everything else a call decides is
        a parameter. The endpoint and the login are the node's ArangoDB
        connection's, fetched once here and held on this instance. The
        database has no default: the connection must allow it, and a node
        that names none takes the one database the connection allows
        (``_fetch_connection``).

        Raises:
            ValueError: The server could not be reached, refused the login, or
                has no such database (one sentence naming the setting to fix);
                or no connection could be had (the server's words) or it holds
                no usable login.
            CredentialRefused: The connection does not allow the node's
                database, or allows no one database for a node that names none.
        """
        self.graph_schema = {'collections': {}, 'graphs': [], 'views': []}
        config = self.config

        # The execute gate is the node's setting, not a param: a call cannot turn it on. Fail safe:
        # only an explicit true turns it on; an absent or None value (a config the schema's default
        # did not fill) keeps raw AQL off
        self.allow_execute = config.get('allow_execute') is True

        # Held from here; endGlobal (and a failed start, below) lets it go
        self.endpoint, self.connection = self._fetch_connection()

        try:
            hosts = ','.join(host.strip() for host in self.endpoint.split(','))
            self.client = ArangoClient(hosts=hosts, http_client=_NoEnvironmentHTTPClient())
            try:
                # verify=True pings the server and authenticates, raising on failure.
                self.db = open_database(self.client, self.connection, verify=True)
                # Probe the configured database explicitly so a wrong name or missing
                # permissions fail fast rather than mid-pipeline.
                self.db.aql.execute('RETURN 1')
            except (ArangoError, requests.exceptions.RequestException, ConnectionError) as e:
                # The driver's text can carry the endpoint and the server's own words, and a requests error
                # (a refused or timed-out connection, which python-arango does not wrap) names the host and
                # port: the log names the kind, status and error code, the start fails with one sentence
                # saying where to fix it
                error(f'ArangoDB connection failed: {_failure_kind(e)}')
                raise _start_error(e, self.database) from None

            self.graph_schema = self._reflect_schema()
        except BaseException:
            # The engine calls no endGlobal after a failed start: close the logged-in sessions here
            self.endGlobal()
            raise

        debug(f'ArangoDB connected: database={self.database}')

    def _fetch_connection(self) -> Tuple[str, Dict[str, str]]:
        """
        The node's ArangoDB connection, fetched from the server for this control: its endpoint and its login.

        The connection holds one of a password and a token, or neither with its No password switch on: then the
        node sends the user with an empty password, which a server with authentication off does not check
        (python-arango always sends a login). The login is returned the way ``open_database`` reads it, with the
        database it opens: the node's Database, or the one database the connection allows when the node names none,
        which the connection must allow (set as ``database``).

        Returns:
            ``(endpoint, login)``: the endpoint stripped, and the login as ``open_database`` takes it
            (``database``, ``auth_method`` and ``token``, or ``user`` and ``password``).

        Raises:
            ValueError: No connection could be had (the server's words, and what to do), or it holds no endpoint,
                or a login in its endpoint, or both a password and a token, or neither without No password, or one
                of them with No password on. Never quotes a password, a token or the endpoint.
            CredentialRefused: The connection does not allow the node's database, or allows no one database for a
                node that names none (code ``not_allowed``, naming the connection).
        """
        try:
            credential = self.server.credentials(CONNECTION_TYPE)
        except Exception as e:
            raise ValueError(
                f'ArangoDB signs in with an ArangoDB connection, but none could be had ({e}); choose a connection '
                'for this node in its settings, or add one under Settings > Agent Connections'
            ) from None
        fields = credential.fields
        endpoint = str(fields.get('endpoint') or '').strip()
        if not endpoint:
            raise ValueError("ArangoDB: the ArangoDB connection's endpoint is empty")
        # requests makes a login in a URL a Basic header, in place of the token; and the endpoint is a plain field
        for host in endpoint.split(','):
            refuse_login(host, "ArangoDB: the ArangoDB connection's endpoint")
        # A password is kept exactly as given: its whitespace is its own
        password = str(fields.get('password') or '')
        token = str(fields.get('token') or '').strip()
        no_login = parse_bool(fields.get('noLogin'))
        if password and token:
            raise ValueError(
                'ArangoDB: the ArangoDB connection holds both a password and a token: it holds one of them'
            )
        if no_login and (password or token):
            raise ValueError(
                'ArangoDB: the ArangoDB connection holds a password or a token, but No password is on: clear '
                'them, or turn No password off'
            )
        if not (password or token or no_login):
            raise ValueError(
                'ArangoDB: the ArangoDB connection holds neither a password nor a token: set one, or turn on No '
                'password for a server with authentication off'
            )
        # The database: the node's, or the connection's one when the node names none; the connection must allow it
        database = str(self.config.get('database') or '').strip() or credential.only('database')
        credential.require('database', database)
        self.database = str(database)
        if token:
            return endpoint, {'database': self.database, 'auth_method': 'token', 'token': token}
        user = str(fields.get('user') or '').strip() or 'root'
        return endpoint, {'database': self.database, 'auth_method': 'userpass', 'user': user, 'password': password}

    def endGlobal(self) -> None:
        """Close the ArangoDB client and release the connection."""
        # The connection's login is let go even when no client was built
        self.connection = None
        if self.client is not None:
            try:
                self.client.close()
            except Exception as e:
                warning(f'Error closing ArangoDB client: {_failure_kind(e)}')
            finally:
                self.client = None
                self.db = None

    # ------------------------------------------------------------------
    # Public helpers used by IInstance
    # ------------------------------------------------------------------

    def _run_query(
        self,
        aql: str,
        bind_vars: Optional[Dict] = None,
        *,
        max_rows: int,
        max_runtime: float = QUERY_MAX_RUNTIME,
    ) -> List[Dict]:
        """Execute a read-only AQL query and return rows as a list of plain dicts.

        Args:
            aql (str): The AQL query to execute.
            bind_vars (Optional[Dict]): Bind parameters for the query.
            max_rows (int): The calling call's row cap (its ``max_execute_rows``).
            max_runtime (float): Maximum seconds the query may run before being aborted.

        Returns:
            List[Dict]: Result rows (already plain JSON values from python-arango).

        Raises:
            arango.exceptions.ArangoError: If the driver reports a query error.
        """
        # Defence-in-depth backstop. The cheap keyword scan can't tell a write
        # CLAUSE from a collection/attribute NAMED like a write keyword, so on a
        # hit defer to the precise EXPLAIN-plan gate before refusing — a read is
        # never blocked just because it references such a name. (The authoritative
        # gate is _validate_query, also applied during generation in IInstance.)
        if not _is_aql_safe(aql):
            ok, reason = self._validate_query(aql)
            if not ok:
                raise ValueError(f'Refusing to execute unsafe (write) AQL statement: {reason}')

        cursor = self.db.aql.execute(
            aql,
            bind_vars=bind_vars or None,
            max_runtime=max_runtime,
            memory_limit=self.QUERY_MEMORY_LIMIT,
        )
        # Result cap: stop at the call's max_execute_rows so a missing or
        # oversized LIMIT can never stream an unbounded result back through the pipeline.
        rows: List[Dict] = []
        for doc in cursor:
            if len(rows) >= max_rows:
                warning(f'Result truncated to max_execute_rows={max_rows}')
                break
            rows.append(doc)
        return rows

    def _run_query_raw(self, aql: str, *, max_rows: int, max_runtime: float = QUERY_MAX_RUNTIME) -> Dict[str, Any]:
        """Execute a raw AQL statement without the ``_is_aql_safe`` gate.

        Used by the ``execute`` tool, where the caller has accepted the risk of
        running write AQL directly. Returns ``{'rows': [...], 'affected_rows': N}`` to mirror
        the SQL ``_executeRawQuery`` shape — ``affected_rows`` is derived from the
        cursor statistics when no rows are returned (e.g. INSERT without RETURN).
        ``max_rows`` is the calling call's ``max_execute_rows``. One statement is
        one server-side transaction that ends with the call; nothing is held for
        a later one.

        Raises:
            arango.exceptions.ArangoError: Caught at the IInstance handler per precedent.
        """
        cursor = self.db.aql.execute(aql, count=False, max_runtime=max_runtime, memory_limit=self.QUERY_MEMORY_LIMIT)
        rows: List[Dict] = []
        for doc in cursor:
            # Check before appending (mirrors _run_query) so we never hold an extra row.
            if len(rows) >= max_rows:
                raise ValueError(f'EXECUTE query exceeded max_execute_rows={max_rows}')
            rows.append(doc)
        affected = _affected_rows(cursor)
        return {'rows': rows, 'affected_rows': 0 if rows else affected}

    def _validate_query(self, aql: str) -> Tuple[bool, str]:
        """Validate an AQL statement with EXPLAIN — syntax *and* read-only enforcement.

        EXPLAIN both checks syntax (raises on a malformed query) and returns the
        execution plan. Inspecting the plan for data-modification nodes is the
        primary read-only gate. Returns (True, '') for a valid read-only query, or
        (False, error_message) on a syntax error or a write query.
        """
        try:
            plan = self.db.aql.explain(aql)
        except ArangoError as e:
            return False, str(e)
        except Exception as e:
            return False, str(e)
        if _plan_is_modification(plan):
            return False, 'Query performs data modification; this node is read-only.'
        return True, ''

    # ------------------------------------------------------------------
    # Schema reflection
    # ------------------------------------------------------------------

    def _reflect_schema(self) -> Dict[str, Any]:
        """Reflect collections (document/edge), sampled fields, indexes, graphs, and views."""
        schema: Dict[str, Any] = {'collections': {}, 'graphs': [], 'views': []}

        try:
            collections = self.db.collections()
        except ArangoError as e:
            warning(f'ArangoDB schema reflection failed: {_failure_kind(e)}')
            return schema

        for coll in collections:
            name = coll.get('name', '')
            # Skip ArangoDB's internal/system collections (names start with '_').
            if not name or coll.get('system') or name.startswith('_'):
                continue
            ctype = 'edge' if _is_edge_collection(coll) else 'document'
            schema['collections'][name] = {
                'type': ctype,
                'fields': self._sample_fields(name),
                'indexed_fields': self._reflect_indexes(name),
            }

        schema['graphs'] = self._reflect_graphs()
        schema['views'] = self._reflect_views()
        return schema

    def _sample_fields(self, name: str) -> List[Tuple[str, str]]:
        """Sample documents from a collection to infer its top-level fields and types."""
        fields: Dict[str, str] = {}
        try:
            cursor = self.db.collection(name).find({}, limit=self.SCHEMA_SAMPLE_LIMIT)
            for doc in cursor:
                if not isinstance(doc, dict):
                    continue
                for key, value in doc.items():
                    if key not in fields:
                        fields[key] = _json_type(value)
        except ArangoError as e:
            warning(f'Field sampling failed for collection {name}: {_failure_kind(e)}')
        return [(key, fields[key]) for key in fields]

    def _reflect_indexes(self, name: str) -> List[str]:
        """Return the indexed field names for a collection (the primary index is skipped)."""
        indexed: List[str] = []
        try:
            for idx in self.db.collection(name).indexes():
                if not isinstance(idx, dict) or idx.get('type') == 'primary':
                    continue
                for field in idx.get('fields') or []:
                    if isinstance(field, str) and field not in indexed:
                        indexed.append(field)
        except ArangoError as e:
            warning(f'Index reflection failed for collection {name}: {_failure_kind(e)}')
        return indexed

    def _reflect_graphs(self) -> List[Dict[str, Any]]:
        """Reflect named graphs and their edge definitions (from -> edge -> to)."""
        graphs: List[Dict[str, Any]] = []
        try:
            for graph in self.db.graphs():
                edge_defs = []
                raw_defs = graph.get('edge_definitions') or graph.get('edgeDefinitions') or []
                for ed in raw_defs:
                    edge_defs.append(
                        {
                            'edge': ed.get('edge_collection') or ed.get('collection') or '',
                            'from': list(ed.get('from_vertex_collections') or ed.get('from') or []),
                            'to': list(ed.get('to_vertex_collections') or ed.get('to') or []),
                        }
                    )
                graphs.append({'name': graph.get('name', ''), 'edge_definitions': edge_defs})
        except ArangoError as e:
            warning(f'Graph reflection failed: {_failure_kind(e)}')
        return graphs

    def _reflect_views(self) -> List[Dict[str, str]]:
        """Reflect ArangoSearch views (name + type)."""
        views: List[Dict[str, str]] = []
        try:
            for view in self.db.views():
                views.append({'name': view.get('name', ''), 'type': view.get('type', '')})
        except ArangoError as e:
            warning(f'View reflection failed: {_failure_kind(e)}')
        return views


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------


def _is_edge_collection(coll: Dict[str, Any]) -> bool:
    """Return True when a collection-info dict describes an edge collection.

    python-arango may report ``type`` as the string ``'edge'`` or the numeric
    ArangoDB code ``3`` depending on version — handle both.
    """
    ctype = coll.get('type')
    if isinstance(ctype, str):
        return ctype.lower() == 'edge'
    return ctype == _COLLECTION_TYPE_EDGE


def _json_type(value: Any) -> str:
    """Map a Python/JSON value to a short type label for the schema description."""
    if value is None:
        return 'null'
    if isinstance(value, bool):
        return 'bool'
    if isinstance(value, int):
        return 'int'
    if isinstance(value, float):
        return 'double'
    if isinstance(value, str):
        return 'string'
    if isinstance(value, (list, tuple)):
        return 'array'
    if isinstance(value, dict):
        return 'object'
    return 'any'


def _affected_rows(cursor: Any) -> int:
    """Best-effort count of documents written by a query, from cursor statistics.

    python-arango exposes the write count as ``modified`` in ``Cursor.statistics()``
    (the ArangoDB ``writesExecuted`` figure, renamed by the driver); older or raw
    response shapes are accepted as fallbacks.
    """
    try:
        stats = cursor.statistics() or {}
    except Exception:
        return 0
    return int(stats.get('modified') or stats.get('writes_executed') or stats.get('writesExecuted') or 0)
