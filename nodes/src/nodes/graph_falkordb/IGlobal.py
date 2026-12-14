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

"""FalkorDB graph node — global (shared) connection state.

Thin driver over ``GraphGlobalBase``: it owns the FalkorDB client and the
Redis-protocol specifics (multi-graph selection, ``GRAPH.RO_QUERY``), and
inherits the lifecycle, config parsing, schema caching and LLM query loop
from the base class. A node on the "connection" profile connects with its
FalkorDB connection's values instead, held on the instance.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Mapping, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from depends import depends

# redis and falkordb are imported at module scope, so the requirements are
# installed before that happens. This module is only imported on the run path
# (config mode imports the validator alone), so the install never runs while a
# user is merely opening the node's settings panel.
depends(os.path.dirname(os.path.realpath(__file__)) + '/requirements.txt')

from redis.exceptions import RedisError

from rocketlib import debug, warning

from ai.common.graph import GraphGlobalBase, GraphNode, GraphPath, GraphRelationship, allow_execute, max_execute_rows
from ai.common.utils import config_int, parse_bool
from ai.common.utils.outbound import roots_pem

from falkordb import FalkorDB

#: The credential type the connection profile asks the server for (services.json "credentials")
CONNECTION_TYPE = 'falkordb'

#: The profile whose address and login are the node's FalkorDB connection (services.json "when")
CONNECTION_PROFILE = 'connection'

DEFAULT_PORT = 6379
DEFAULT_GRAPH = 'agent'
# Schemes falkordb-py accepts: falkor(s):// are its own aliases for redis(s)://.
URL_SCHEMES = ('falkor://', 'falkors://', 'redis://', 'rediss://', 'unix://')
#: What a caller is told when the URL cannot be parsed: the parser's own words could quote part of the password (one
#: holding an unescaped /, ? or # ends the host inside it, and the rest is read as a port), and the server masks
#: only whole values
URL_UNREADABLE = (
    'FalkorDB: the connection URL could not be read; check that a password holding /, ?, #, @ or : is percent-encoded'
)
DEFAULT_TIMEOUT_MS = 30000
DEFAULT_ROW_CAP = 250
# Statistics lines that describe how a statement ran, not what it changed.
# FalkorDB 6 adds "Graph version" to every reply, reads included.
RUN_STATS = ('cached execution', 'internal execution time', 'graph version')

# FalkorDB has no db.schema.nodeTypeProperties(), so property names are read
# off one live node per label.
SCHEMA_SAMPLE_SIZE = 1
# Cap on distinct relationship patterns pulled during reflection.
SCHEMA_REL_LIMIT = 100
# Cap on labels sampled during reflection — one query per label, so bound the fan-out.
SCHEMA_LABEL_LIMIT = 200


# =============================================================================
# The per-call values of this node, read from a call's settings
# =============================================================================


def allow_writes(settings: Mapping) -> bool:
    """Return whether this call's query tool may write (GRAPH.QUERY instead of GRAPH.RO_QUERY)."""
    return parse_bool(settings.get('allow_writes'))


def max_rows(settings: Mapping) -> int:
    """Return this call's row ceiling for reads, never above its EXECUTE ceiling."""
    return config_int(settings, 'max_rows', DEFAULT_ROW_CAP, min_value=1, max_value=max_execute_rows(settings))


def query_timeout_ms(settings: Mapping) -> int:
    """Return this call's server-side timeout for one query, in milliseconds."""
    return config_int(settings, 'query_timeout_ms', DEFAULT_TIMEOUT_MS, min_value=100, max_value=600000)


def write_capable(settings: Mapping) -> bool:
    """Return whether either write path (the query tool's writes, or EXECUTE) is on for this call."""
    return allow_writes(settings) or allow_execute(settings)


class IGlobal(GraphGlobalBase):
    """FalkorDB-specific global connection state: the client and what is known about the default graph."""

    supports_execute_params = True

    client: Optional[FalkorDB] = None

    graph_name: str = DEFAULT_GRAPH
    # Cache: True once the default graph was seen on the server. A graph that
    # exists is never looked up again; a missing one is looked up on every
    # read-only call, since a write-capable call may have created it meanwhile.
    graph_known: bool = False
    # The FalkorDB connection's values, as the settings _connect reads, for a
    # node that runs on one; None for a node on its own settings
    connection: Optional[Dict[str, Any]] = None

    # ------------------------------------------------------------------
    # Lifecycle: the connection, fetched before the base opens the driver
    # ------------------------------------------------------------------

    def beginGlobal(self) -> None:
        """Fetch the FalkorDB connection when the node needs one, then open the driver as the base does.

        Raises:
            ValueError: On the connection profile, a password of the node's own is set beside the connection, or
                no usable connection could be had. Never quotes a password.
        """
        # The same rule as the services.json "when": the connection profile
        if _wants_connection(self.config):
            # Refused before anything is fetched: the node's own password would be silently dropped for the
            # connection's, so neither one wins unseen; an empty one (the field is listed in every branch) is fine
            if self.config.get('password') not in (None, ''):
                raise ValueError(
                    'graph_falkordb connects with a FalkorDB connection, so its own Password must be empty; clear '
                    'it, or choose another connection profile'
                )
            self.connection = self._fetch_connection()
        try:
            super().beginGlobal()
        except BaseException:
            # The engine calls no endGlobal for a start that fails: a client opened before a later step (the graph
            # list) failed is closed here, and the connection's login let go
            self.endGlobal()
            raise

    def endGlobal(self) -> None:
        """Close the driver as the base does, and let the connection go."""
        try:
            super().endGlobal()
        finally:
            self.connection = None

    def _fetch_connection(self) -> Dict[str, Any]:
        """
        The FalkorDB connection, fetched from the server for this control, as the settings ``_connect`` reads.

        The login goes only to the connection's server: its host and port, or
        its URL. The node's own host, port, username and TLS are not read
        beside it; the graph stays the node's.

        Returns:
            ``{'mode': 'url', 'url', 'password'}`` for a connection that holds
            a URL, else ``{'mode': 'manual', 'host', 'port', 'username',
            'password', 'tls'}``.

        Raises:
            ValueError: No connection could be had (the server's words, and
                what to do), or one holding neither or both of a host and a
                URL. Never quotes a secret.
        """
        try:
            fields = self.server.credentials(CONNECTION_TYPE).fields
        except Exception as e:
            raise ValueError(
                f'graph_falkordb connects with a FalkorDB connection, but none could be had ({e}); choose a '
                'connection for this node in its settings, or add one under Settings > Agent Connections'
            ) from None
        url = str(fields.get('url') or '').strip()
        host = str(fields.get('host') or '').strip()
        if bool(url) == bool(host):
            held = 'both a host and a URL' if url else 'neither a host nor a URL'
            raise ValueError(f'graph_falkordb: the FalkorDB connection holds {held}; it holds exactly one of them')
        # Do NOT strip the password: whitespace is valid in passwords
        password = str(fields.get('password') or '')
        if url:
            return {'mode': 'url', 'url': url, 'password': password}
        return {
            'mode': 'manual',
            'host': host,
            'port': fields.get('port'),
            'username': fields.get('username'),
            'password': password,
            'tls': fields.get('tls'),
        }

    # ------------------------------------------------------------------
    # Driver hooks
    # ------------------------------------------------------------------

    def _open_driver(self, config: Dict[str, Any]) -> None:
        """Create the FalkorDB client and fail fast on a bad host or credentials."""
        self.graph_name = _resolve_graph_name(config)

        # A node on a connection connects with the connection's values only
        self.client = self._connect(self.connection or config)

        # Round-trip now so a wrong host or password fails at pipeline start
        # rather than on the first tool call, and note whether the default
        # graph is there. Whether a MISSING graph is an error depends on the
        # call (see require_graph): the write gates are per-call parameters.
        self.graph_known = self.graph_name in self.list_graphs()

    def require_graph(self, settings: Mapping) -> None:
        """Refuse a read-only call on a default graph that does not exist.

        FalkorDB has no per-database session open to piggyback a "does this
        graph exist" check on (unlike Neo4j's session(database=...)):
        select_graph() on a missing name always succeeds and only fails later,
        on the first real query, with a cryptic "ERR Invalid graph operation on
        empty key" (#2155).

        Only when neither write path is on for the call: FalkorDB creates a
        graph lazily on its first write, so a write-capable call may
        legitimately address a graph that does not exist yet. A read-only call
        can never create one, so a missing graph there can only ever be a
        misconfiguration -- exactly that issue's silent fallback to the
        unrelated default graph "agent".

        Args:
            settings: The calling instance's ``self.settings``.

        Raises:
            Exception: The default graph is not on the server and the call cannot create it.
        """
        if self.graph_known or write_capable(settings):
            return
        graphs = self.list_graphs()
        if self.graph_name in graphs:
            self.graph_known = True
            return
        available = ', '.join(graphs) or 'none'
        raise Exception(
            f'FalkorDB graph "{self.graph_name}" does not exist on this server '
            f'(available: {available}). Set "Default Graph" to an existing graph name.'
        )

    def _close_driver(self) -> None:
        if self.client is not None:
            try:
                self.client.close()
            finally:
                self.client = None

    def _probe_connection(self, config: Dict[str, Any]) -> None:
        """Save-time probe: connect, and warn if a read-only node's graph does not exist.

        Only warns for a node with neither write path enabled: FalkorDB
        creates a graph lazily on its first write, so a write-capable node
        may legitimately be pointed at a graph that does not exist yet, and
        a warning there would just be noise. A read-only node can never
        create one, so this is the save-time half of the same check
        require_graph raises on -- catching the silent fallback to the
        unrelated default graph "agent" (#2155) before the pipeline runs.

        The connection profile is not probed: its address and login are the
        connection's, which only a start fetches, and a start checks it.
        """
        if _wants_connection(config):
            return
        try:
            target = _connection_url(config)
        except ValueError as e:
            warning(str(e))
            return

        if not target:
            target = str(config.get('host') or '').strip()
            if not target:
                warning('host is required')
                return

        write_capable = parse_bool(config.get('allow_writes')) or parse_bool(config.get('allow_execute'))

        client = None
        try:
            client = self._connect(config)
            graphs = [str(g) for g in (client.list_graphs() or [])]
            graph_name = _resolve_graph_name(config)
            if not write_capable and graph_name not in graphs:
                available = ', '.join(graphs) or 'none'
                warning(
                    f'FalkorDB graph "{graph_name}" was not found on {_redact(target)} '
                    f'(available: {available}). Queries will fail until this graph exists.'
                )
        except RedisError as e:
            warning(f'Could not connect to FalkorDB at {_redact(target)}: {e}')
        except Exception as e:
            warning(str(e))
        finally:
            if client is not None:
                try:
                    client.close()
                except Exception:
                    pass

    def read_row_cap(self, settings: Mapping) -> int:
        """Ceiling on rows a natural-language read query of this call returns (its ``max_rows``)."""
        return max_rows(settings)

    def _read_rows(
        self, query: str, params: Optional[Dict], cap: int, *, settings: Mapping, graph: bool = False
    ) -> List[Dict]:
        """Run a read-only Cypher query on the default graph through GRAPH.RO_QUERY.

        Read-only is enforced by the server, not by a regex: ro_query rejects
        write clauses even when a caller skips the client-side check. It is
        ro_query whatever ``allow_writes`` says: only the ``query`` tool writes.
        """
        self.require_graph(settings)
        result = self.select_graph().ro_query(query, params=params or None, timeout=query_timeout_ms(settings))
        return self._rows_as_dicts(result, cap=cap, convert=_graph_value if graph else _serialize_value)

    def _run_query_raw(
        self, query: str, params: Optional[Dict[str, Any]] = None, *, settings: Mapping
    ) -> Dict[str, Any]:
        """Execute a raw statement with writes allowed (the EXECUTE path).

        FalkorDB saves a statement before it returns and has no rollback, so a
        write is already stored when the row cap is checked. A result is over
        the cap when it passes ``max_execute_rows``, or when it reaches the
        server's ``RESULTSET_SIZE``: the server cuts a reply there without
        saying so. A read over the cap raises. A write over it returns the
        rows it has, at most ``max_execute_rows``, with ``'truncated': True``:
        an error there would make the caller retry a saved write and store it
        twice.

        Args:
            query (str): The raw Cypher statement.
            params (Optional[Dict[str, Any]]): Values for ``$name`` placeholders,
                bound through the client's ``CYPHER`` header.
            settings (Mapping): The calling instance's ``self.settings``.

        Returns:
            Dict[str, Any]: ``{'rows': [...], 'affected_rows': int}``, plus
            ``'truncated': True`` for a write over the cap.

        Raises:
            ValueError: A read result is over the cap.
        """
        row_cap = max_execute_rows(settings)
        server_cap = self._server_reply_cap()
        result = self.select_graph().query(query, params=params or None, timeout=query_timeout_ms(settings))

        rows = self._rows_as_dicts(result, cap=row_cap + 1)
        # Count writes unconditionally: unlike SQL, a Cypher write commonly also
        # returns rows (CREATE (n) RETURN n), so `rows` being non-empty does not
        # mean nothing was written. _affected_rows is 0 for a pure read anyway.
        affected = _affected_rows(result)
        if len(rows) > row_cap:
            read_error = f'EXECUTE query exceeded max_execute_rows={row_cap}'
            write_note = f'EXECUTE result cut to max_execute_rows={row_cap}; the statement is saved'
        elif server_cap is not None and len(result.result_set or []) >= server_cap:
            # A reply of exactly RESULTSET_SIZE rows reads the same whether it is complete or cut.
            read_error = (
                f'EXECUTE query reached the server RESULTSET_SIZE={server_cap}, so its result may be cut; '
                'add LIMIT or raise RESULTSET_SIZE'
            )
            write_note = f'EXECUTE result reached the server RESULTSET_SIZE={server_cap}; the statement is saved'
        else:
            return {'rows': rows, 'affected_rows': affected}

        if not _wrote(result):
            raise ValueError(read_error)

        warning(write_note)
        return {'rows': rows[:row_cap], 'affected_rows': affected, 'truncated': True}

    def _validate_query(self, query: str, *, settings: Mapping) -> Tuple[bool, str]:
        """Check syntax with EXPLAIN without running the query."""
        try:
            self.require_graph(settings)
            self.select_graph().explain(query)
            return True, ''
        except RedisError as e:
            return False, str(e)
        except Exception as e:
            return False, str(e)

    def refresh_schema(self, settings: Mapping) -> Dict[str, Any]:
        """Refuse a read-only refresh of a missing default graph, then re-reflect it (see the base)."""
        self.require_graph(settings)
        return super().refresh_schema(settings)

    def _reflect_schema(self, graph: Optional[str] = None, *, strict: bool = False) -> Dict[str, Any]:
        """Reflect the default graph: labels with their properties, plus the relationship patterns in use.

        Runs once per control, before any call, so it uses the default query
        timeout: ``query_timeout_ms`` is a per-call parameter.
        """
        schema: Dict[str, Any] = {'nodes': {}, 'relationships': []}

        try:
            graph = self.select_graph()

            # One sampling query per label, so bound the fan-out on a wide schema.
            for label in self._column(graph, 'CALL db.labels()')[:SCHEMA_LABEL_LIMIT]:
                schema['nodes'][label] = self._sample_properties(graph, label, strict)

            result = graph.ro_query(
                'MATCH (a)-[r]->(b) '
                'RETURN DISTINCT labels(a)[0] AS start, type(r) AS type, labels(b)[0] AS end '
                f'LIMIT {SCHEMA_REL_LIMIT}',
                timeout=DEFAULT_TIMEOUT_MS,
            )
            schema['relationships'] = [
                {'type': str(row[1] or ''), 'start': str(row[0] or ''), 'end': str(row[2] or '')}
                for row in (result.result_set or [])
                if row and len(row) >= 3 and row[1]
            ]

        except Exception as e:
            if strict:
                raise
            warning(f'FalkorDB schema reflection failed: {e}')

        return schema

    # ------------------------------------------------------------------
    # FalkorDB helpers
    # ------------------------------------------------------------------

    def select_graph(self, name: Optional[str] = None):
        """Return a graph handle by name, defaulting to the configured graph.

        FalkorDB hosts many graphs per server, so tools may target one by name.
        """
        if name is not None and (not isinstance(name, str) or not name.strip()):
            raise ValueError('"graph" must be a non-empty string when provided')
        return self.client.select_graph((name or self.graph_name).strip())

    def list_graphs(self) -> List[str]:
        """List the graph names that exist on this server."""
        return [str(g) for g in (self.client.list_graphs() or [])]

    def read_reply_cap(self) -> Optional[int]:
        """The server's ``RESULTSET_SIZE``, so ``read_query`` can flag a reply it cut."""
        return self._server_reply_cap()

    def _server_reply_cap(self) -> Optional[int]:
        """Return the server's ``RESULTSET_SIZE``, the row count it cuts every reply to.

        Read on every call rather than once at connect, because
        ``GRAPH.CONFIG SET`` changes it while the server runs.

        Returns:
            Optional[int]: The limit, or None when the server sets none (``-1``)
            or the value cannot be read (for example, an ACL that denies
            ``GRAPH.CONFIG``).
        """
        try:
            size = int(self.client.config_get('RESULTSET_SIZE'))
        except (RedisError, TypeError, ValueError) as e:
            debug(f'FalkorDB RESULTSET_SIZE is unreadable, so a reply the server cuts is not detected: {e}')
            return None
        return size if size > 0 else None

    def _sample_properties(self, graph, label: str, strict: bool = False) -> List[Tuple[str, str]]:
        """Read property names off one node of ``label``; FalkorDB has no schema catalog."""
        try:
            # The label is interpolated because Cypher has no parameter slot for
            # labels — it comes from db.labels(), never from user input.
            result = graph.ro_query(
                f'MATCH (n:`{label}`) RETURN properties(n) LIMIT {SCHEMA_SAMPLE_SIZE}',
                timeout=DEFAULT_TIMEOUT_MS,
            )
            rows = result.result_set or []
            if not rows or not rows[0]:
                return []
            props = rows[0][0] or {}
            return [(str(key), _type_name(value)) for key, value in props.items()]
        except RedisError:
            # A failed read; strict raises so refresh_schema publishes nothing partial
            if strict:
                raise
            return []
        except (ValueError, TypeError):
            return []

    def _column(self, graph, cypher: str) -> List[str]:
        """Run a single-column procedure call and return its values as strings."""
        result = graph.ro_query(cypher, timeout=DEFAULT_TIMEOUT_MS)
        return [str(row[0]) for row in (result.result_set or []) if row]

    @classmethod
    def _connect(cls, config: Dict[str, Any]) -> FalkorDB:
        """Open a client from whichever profile is configured: URL or host/port."""
        url = _connection_url(config)
        if not url:
            return FalkorDB(**cls._client_kwargs(config))
        # A rediss:// or falkors:// URL is TLS: the operator's CA beside the system's roots
        trust = _operator_ca() if urlsplit(url).scheme in ('rediss', 'falkors') else {}

        # Do NOT strip the password — whitespace is valid in passwords.
        password = str(config.get('password') or '')
        # A URL the parser cannot read is refused in fixed words: its own could quote part of the password
        try:
            if not password:
                return FalkorDB.from_url(url, **trust)

            # A filled-in password field is the one that counts, so drop whatever the
            # URL embeds: redis-py would otherwise prefer the URL and ignore the field.
            return FalkorDB.from_url(_url_without_password(url), password=password, **trust)
        except ValueError:
            raise ValueError(URL_UNREADABLE) from None

    @staticmethod
    def _client_kwargs(config: Dict[str, Any]) -> Dict[str, Any]:
        """Build the FalkorDB() kwargs from node config."""
        kwargs: Dict[str, Any] = {
            'host': str(config.get('host') or 'localhost').strip() or 'localhost',
            'port': config_int(config, 'port', DEFAULT_PORT, min_value=1, max_value=65535),
        }
        username = str(config.get('username') or '').strip()
        if username:
            kwargs['username'] = username
        # Do NOT strip the password — whitespace is valid in passwords.
        password = str(config.get('password') or '')
        if password:
            kwargs['password'] = password
        if parse_bool(config.get('tls')):
            kwargs['ssl'] = True
            kwargs.update(_operator_ca())
        return kwargs

    @staticmethod
    def _rows_as_dicts(result, *, cap: int, convert=None) -> List[Dict]:
        """Convert a FalkorDB QueryResult into a capped list of column->value dicts."""
        convert = convert or _serialize_value
        columns = _header_names(getattr(result, 'header', None))
        rows = (result.result_set or [])[:cap]
        return [
            {(columns[i] if i < len(columns) else f'col{i}'): convert(cell) for i, cell in enumerate(row)}
            for row in rows
        ]


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------


def _resolve_graph_name(config: Dict[str, Any]) -> str:
    """Read 'graph' from config, falling back to DEFAULT_GRAPH when absent or blank.

    Single source for the fallback both _open_driver and _probe_connection
    apply, so the graph they check for existence is always the one that will
    actually be selected at query time.
    """
    return str(config.get('graph') or DEFAULT_GRAPH).strip() or DEFAULT_GRAPH


def _operator_ca() -> Dict[str, Any]:
    """
    What a TLS client takes so the operator's CA (RR_OUTBOUND_CA_FILE) is trusted beside the system's roots.

    redis-py loads the system's roots, then ``ssl_ca_data`` beside them.

    Returns:
        ``{'ssl_ca_data': ...}``, or nothing when the operator names no CA.
    """
    operator_ca = roots_pem(public=False).strip()
    return {'ssl_ca_data': operator_ca} if operator_ca else {}


def _wants_connection(config: Mapping) -> bool:
    """Tell whether a node runs on its FalkorDB connection: the "connection" profile, and nothing else.

    The services.json "when" says the same, so the server holds a connection
    for exactly the nodes that ask for one. The host and port and the URL
    profiles never ask, an empty password included (a server with no auth).

    Args:
        config: The control's resolved config.

    Returns:
        bool: True on the connection profile.
    """
    return config.get('profile') == CONNECTION_PROFILE


def _connection_url(config: Dict[str, Any]) -> str:
    """Return the validated connection URL, or '' when the node uses host/port.

    The URL profile sets ``mode`` to ``url``; an empty URL there is a
    misconfiguration rather than a fallback to localhost.
    """
    url = str(config.get('url') or '').strip()
    if not url:
        if str(config.get('mode') or '').strip().lower() == 'url':
            raise ValueError('FalkorDB URL is required, e.g. falkor://user:password@host:6379')
        return ''
    if not url.startswith(URL_SCHEMES):
        raise ValueError(
            f'Unsupported FalkorDB URL scheme in "{_redact(url)}": expected one of {", ".join(URL_SCHEMES)}'
        )
    return url


def _url_without_password(url: str) -> str:
    """Return the URL with any embedded password removed, username kept.

    Covers both places a URL can carry one: the authority (``user:pass@host``)
    and the ``password=`` query parameter that ``unix://`` URLs use.
    """
    parts = urlsplit(url)

    # Split the authority by hand rather than through parts.username, which
    # unquotes percent-escapes that must survive into the rebuilt URL.
    netloc = parts.netloc
    if '@' in netloc:
        credentials, _, host = netloc.rpartition('@')
        user = credentials.split(':', 1)[0]
        netloc = f'{user}@{host}' if user else host

    query = parts.query
    if query:
        query = urlencode([(k, v) for k, v in parse_qsl(query, keep_blank_values=True) if k != 'password'])

    rebuilt = urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))
    # urlunsplit drops the '//' when the authority is empty, turning a unix:///path
    # socket URL into unix:/path. Put it back so the scheme still parses.
    if not netloc and url.startswith(f'{parts.scheme}://'):
        rebuilt = f'{parts.scheme}://{rebuilt[len(parts.scheme) + 1 :]}'
    return rebuilt


def _redact(target: str) -> str:
    """Strip credentials from a URL before it reaches a log line.

    Masks both places a URL carries a password: the ``user:password@host``
    authority and the ``password=`` query that ``unix://`` URLs use.
    """
    scheme, sep, rest = target.partition('://')
    if not sep:
        return target

    authority, question, query = rest.partition('?')
    credentials, at, host = authority.rpartition('@')
    if at and credentials:
        authority = f'***@{host}'

    if query:
        params = parse_qsl(query, keep_blank_values=True)
        if any(k == 'password' for k, _ in params):
            # safe='*' keeps the mask readable instead of percent-escaping it.
            query = urlencode([(k, '***' if k == 'password' else v) for k, v in params], safe='*')

    return f'{scheme}://{authority}{question}{query}'


def _type_name(value: Any) -> str:
    """Map a sampled property value to a schema type name for the LLM prompt."""
    if isinstance(value, bool):
        return 'BOOLEAN'
    if isinstance(value, int):
        return 'INTEGER'
    if isinstance(value, float):
        return 'FLOAT'
    if isinstance(value, str):
        return 'STRING'
    if isinstance(value, (list, tuple)):
        return 'LIST'
    return 'ANY'


def _header_names(header) -> List[str]:
    """Extract column names from a QueryResult header ([type, name] pairs or strings)."""
    names = []
    for entry in header or []:
        if isinstance(entry, (list, tuple)) and len(entry) >= 2:
            names.append(str(entry[1]))
        else:
            names.append(str(entry))
    return names


def _wrote(result) -> bool:
    """Tell whether a QueryResult reports any change to the graph.

    Reads every statistics line of the reply, so a write counter missing from
    _affected_rows (for example, one a newer server adds) still counts as a
    write. Only the RUN_STATS lines are skipped. A line it cannot read counts as
    a change: taking a write for a read would raise, and the caller's retry
    would store the write twice.

    Args:
        result: A falkordb QueryResult.

    Returns:
        bool: True when some line reports a non-zero change. Falls back to
        _affected_rows when the client exposes no raw statistics lines.
    """
    lines = getattr(result, '_raw_stats', None)
    if not isinstance(lines, (list, tuple)):
        return _affected_rows(result) > 0
    for line in lines:
        text = line.decode('utf-8', 'replace') if isinstance(line, bytes) else str(line)
        name, _, value = text.partition(':')
        if any(stat in name.lower() for stat in RUN_STATS):
            continue
        try:
            if float(value.split()[0]) != 0:
                return True
        except (IndexError, ValueError):
            return True
    return False


def _affected_rows(result) -> int:
    """Sum the write counters of a QueryResult (CREATE/DELETE/SET return no rows).

    This is the ``affected_rows`` number the caller sees. Whether the statement
    wrote at all is decided by _wrote, which also counts lines this list lacks.
    """
    total = 0
    for attr in (
        'nodes_created',
        'nodes_deleted',
        'relationships_created',
        'relationships_deleted',
        'properties_set',
        'properties_removed',
        'labels_added',
        'labels_removed',
        'indices_created',
        'indices_deleted',
    ):
        try:
            total += int(getattr(result, attr, 0) or 0)
        except (RedisError, ValueError, TypeError):
            continue
    return total


def _graph_value(value):
    """Convert a FalkorDB cell for read_query: entities to the graph_result types, the rest as _serialize_value does."""
    if hasattr(value, 'labels') and hasattr(value, 'properties'):
        return GraphNode(value.id, list(value.labels or []), _serialize_value(value.properties or {}))
    if hasattr(value, 'relation') and hasattr(value, 'properties'):
        # src_node/dest_node hold node ids in a parsed reply, Node objects in a built one.
        return GraphRelationship(
            value.id,
            value.relation,
            getattr(value.src_node, 'id', value.src_node),
            getattr(value.dest_node, 'id', value.dest_node),
            _serialize_value(value.properties or {}),
        )
    if hasattr(value, 'edges') and callable(getattr(value, 'nodes', None)):
        return GraphPath([_graph_value(n) for n in value.nodes()], [_graph_value(e) for e in value.edges()])
    if isinstance(value, dict):
        return {str(k): _graph_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_graph_value(v) for v in value]
    return _serialize_value(value)


def _serialize_value(value):
    """Convert FalkorDB result cells (Node/Edge/Path/temporals) to plain JSON-safe data."""
    # Graph entities are duck-typed: falkordb.Node has labels+properties,
    # Edge has relation+src_node/dest_node, Path has nodes()/edges().
    if hasattr(value, 'labels') and hasattr(value, 'properties'):
        return {
            'id': getattr(value, 'id', None),
            'labels': list(value.labels or []),
            'properties': _serialize_value(value.properties),
        }
    if hasattr(value, 'relation') and hasattr(value, 'properties'):
        return {
            'id': getattr(value, 'id', None),
            'type': value.relation,
            'src': getattr(value, 'src_node', None),
            'dst': getattr(value, 'dest_node', None),
            'properties': _serialize_value(value.properties),
        }
    if hasattr(value, 'nodes') and hasattr(value, 'edges') and callable(getattr(value, 'nodes', None)):
        return {
            'nodes': [_serialize_value(n) for n in value.nodes()],
            'edges': [_serialize_value(e) for e in value.edges()],
        }
    if isinstance(value, dict):
        return {str(k): _serialize_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_serialize_value(v) for v in value]
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)
