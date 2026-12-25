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
The graph door's backend: one ``self.graph`` handle's connection to PostgreSQL with Apache AGE.

A small graph store for a pipeline. Every operation is one transaction (or,
for ``schema``, a few), committed or rolled back before it returns, so no
transaction outlives a call. A reply is at most :data:`MAX_REPLY_BYTES` of
rows, an operation runs at most :data:`OPERATION_SECONDS`: a larger result is
refused in words, never cut. The operations:

- ``graphs``: the database's graphs, by name;
- ``ensure``: create a graph unless it exists, ``{created}``;
- ``query``: one Cypher query, ``{columns, rows, more}``. A read is translated
  in the safe mode and runs READ ONLY, cut at ``maxRows`` (``more`` says so);
  a write runs in the raw mode and fails past ``maxRows`` before its commit;
- ``explain``: whether AGE can plan a query, ``{valid, error}``;
- ``schema``: a graph's labels, sampled property types and edge endpoints,
  cached per (target, graph) for :data:`SCHEMA_TTL` seconds;
- ``info``: ``{engine: 'age', version}``.

Cypher reaches AGE only through the translation layer
(:mod:`ai.common.graph.age`); ``$name`` values bind through the plan's
prepared statement, never into the text. A target that is not PostgreSQL is
refused at the handle's opening. Nothing here logs a DSN, a password, a
statement or a bound value; a database error is answered with its primary
sentence only (``format_db_error``).
"""

from __future__ import annotations

import json
import logging
import math
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from ai.common.database.db_global_base import format_db_error
from ai.common.database.statements import _op
from ai.common.graph.age import (
    CAPABILITY_TABLES,
    DEFAULT_AGE_VERSION,
    AgeTranslationError,
    FirewallConfig,
    TranslatedQuery,
    TranslateMode,
    decode_agtype,
    decode_row,
    translate,
)
from ai.common.graph.age.decode import AgtypeTooLarge
from ai.common.graph.age.emit import VALID_GRAPH_NAME

from .backend import (
    KIND_OVERFLOW,
    KIND_QUERY,
    KIND_TIMEOUT,
    MAX_REPLY_BYTES,
    MAX_ROWS,
    OPERATION_SECONDS,
    DoorConnectFailure,
    DoorQueryFailure,
    DoorRefusal,
    Target,
    pg_connect_args,
    reply_bytes,
)
from .values import decode_params, encode_value

_log = logging.getLogger(__name__)

#: The graph a call addresses when it names none; the provisioner creates it in every database.
DEFAULT_GRAPH = 'rocketride'

#: Rows a query may return when the call names no ``maxRows``.
DEFAULT_MAX_ROWS = 1000

#: An operation's timeout in seconds when the call names none, and the longest one may ask for.
DEFAULT_TIMEOUT = OPERATION_SECONDS
MAX_GRAPH_TIMEOUT = OPERATION_SECONDS

#: Seconds a connect may take, so an unreachable server fails fast (``rocketride_graph``'s value).
CONNECT_TIMEOUT = 3

#: Seconds a reflected schema is served from the cache, and the entries the cache holds at most.
SCHEMA_TTL = 60.0
SCHEMA_CACHE_LIMIT = 1024

#: Vertex labels and edge labels reflected at most per graph (``rocketride_graph``'s bounds).
SCHEMA_LABEL_LIMIT = 200
SCHEMA_REL_LIMIT = 100

#: ``[property, type]`` pairs listed at most for one vertex label and for one schema in all, and the longest
#: property name listed. A cut is told in the reply (``more``, ``propertyCounts``, ``labelCounts``).
SCHEMA_PROPERTY_LIMIT = 256
SCHEMA_PAIR_LIMIT = 4096
SCHEMA_KEY_CHARS = 256

# The sentences a node is told. Each is fixed text: none carries a statement, a value, a host or a password.
CONNECT_FAILED = 'cannot connect to the graph database'
GRAPH_NEEDS_AGE = 'the graph door needs Postgres with Apache AGE; set RR_DB_BROKER_URL and RR_DB_BROKER_TOKEN'
NO_AGE_EXTENSION = 'the graph database does not have the Apache AGE extension installed'
AGE_VERSION_WARNING = 'no Cypher rules for Apache AGE {version}; using the strict AGE {default} rules'
TIME_OVER = 'the graph operation ran over its timeout of {seconds:g} s and was stopped'
_TOO_LARGE = (
    f'The result is larger than {MAX_REPLY_BYTES} bytes (16 MiB), the most one graph door reply holds: nothing of '
    'it was returned and nothing of it was committed. Ask for fewer rows or smaller values (a LIMIT, or the '
    'properties needed instead of whole nodes, relationships or paths).'
)
_TOO_MANY_ROWS = 'the query returned more than {max_rows} rows; nothing was committed'

# SQLSTATEs read off a failure: a statement cancelled (its timeout, or cancel()), and a graph that already exists
_PG_QUERY_CANCELED = '57014'
_PG_DUPLICATE_SCHEMA = '42P06'


# ==== The schema cache =======================================================


class _SchemaCache:
    """Reflected schemas by (target key, graph), each served for ``ttl`` seconds; the least recently used goes first."""

    def __init__(self, ttl: float, limit: int, clock: Callable[[], float] = time.monotonic) -> None:
        """Build an empty cache of at most ``limit`` entries, aged on ``clock``."""
        self.ttl = ttl
        self.limit = limit
        self.clock = clock
        self._entries: 'OrderedDict[Tuple[str, str], Tuple[float, Dict[str, Any]]]' = OrderedDict()
        self._lock = threading.Lock()

    def __len__(self) -> int:
        """Entries held now."""
        return len(self._entries)

    def get(self, key: Tuple[str, str]) -> Optional[Dict[str, Any]]:
        """The live entry for ``key``, or None (an expired one is dropped)."""
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if self.clock() - entry[0] >= self.ttl:
                del self._entries[key]
                return None
            self._entries.move_to_end(key)
            return entry[1]

    def put(self, key: Tuple[str, str], schema: Dict[str, Any]) -> None:
        """Keep ``schema`` for ``key``; past ``limit`` entries the least recently used goes."""
        with self._lock:
            self._entries.pop(key, None)
            self._entries[key] = (self.clock(), schema)
            while len(self._entries) > self.limit:
                self._entries.popitem(last=False)

    def drop(self, key: Tuple[str, str]) -> None:
        """Forget ``key``; nothing happens when it is not held."""
        with self._lock:
            self._entries.pop(key, None)

    def clear(self) -> None:
        """Forget every entry."""
        with self._lock:
            self._entries.clear()


#: The one schema cache of the server process, shared by every handle.
SCHEMAS = _SchemaCache(SCHEMA_TTL, SCHEMA_CACHE_LIMIT)


# ==== Helpers ================================================================


def libpq_url(url: str) -> str:
    """The target's SQLAlchemy URL as libpq reads it: ``postgresql+psycopg2://`` becomes ``postgresql://``."""
    scheme, sep, rest = url.partition('://')
    if sep and scheme.split('+', 1)[0] in ('postgresql', 'postgres'):
        return 'postgresql://' + rest
    return url


def _driver_connect(dsn: str, **kwargs: Any) -> Any:
    """Open a psycopg2 connection (imported here: only a Postgres target needs the driver)."""
    import psycopg2

    return psycopg2.connect(dsn, **kwargs)


def _quietly(fn: Callable[[], Any]) -> None:
    """Call ``fn``, swallowing whatever it raises (a rollback or a close on a connection that may be gone)."""
    try:
        fn()
    except Exception as exc:  # noqa: BLE001 - nothing is left to do with a connection that will not close
        _log.debug('graph door: %s', type(exc).__name__)


def _failure(exc: BaseException, seconds: float = OPERATION_SECONDS) -> Optional[Exception]:
    """A failure as the node is told it, by kind (``seconds``: the operation's timeout); None if not the database's."""
    # Step 1: the door's own failures go as they are; the translation layer's keep their words
    if isinstance(exc, (DoorRefusal, DoorQueryFailure)):
        return exc
    if isinstance(exc, AgtypeTooLarge):
        # One result value over what the decoder takes (1 MiB): an overflow, as a reply over its cap is
        return DoorQueryFailure(KIND_OVERFLOW, str(exc))
    if isinstance(exc, AgeTranslationError):
        return DoorQueryFailure(KIND_QUERY, str(exc))
    # Step 2: anything without a SQLSTATE is not the database's: the caller raises it as it is
    if not hasattr(exc, 'pgcode'):
        return None
    # Step 3: the database's own failure, in its primary sentence; a cancelled statement is the timeout
    if getattr(exc, 'pgcode', None) == _PG_QUERY_CANCELED:
        return DoorQueryFailure(KIND_TIMEOUT, TIME_OVER.format(seconds=seconds))
    return DoorQueryFailure(KIND_QUERY, format_db_error(exc))


# ==== Arguments ==============================================================


def _graph_arg(args: Dict[str, Any], *, required: bool = False) -> str:
    """``graph``: the call's graph name, stripped and held to the identifier rule the translation layer applies."""
    value = args.get('graph')
    if value is None:
        if required:
            raise ValueError('graph is required')
        return DEFAULT_GRAPH
    if not isinstance(value, str):
        raise ValueError('graph must be a string')
    name = value.strip()
    if not VALID_GRAPH_NAME.fullmatch(name):
        raise ValueError(
            'graph must be an identifier: letters, digits and underscores, '
            'not starting with a digit, at most 63 characters'
        )
    return name


def _bool_arg(args: Dict[str, Any], key: str, default: bool) -> bool:
    """A true-or-false argument, or ``default`` when it is not named."""
    value = args.get(key)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ValueError(f'{key} must be true or false')
    return value


def _max_rows_arg(args: Dict[str, Any]) -> int:
    """``maxRows``: the row cap; past :data:`MAX_ROWS` an ``overflow`` before anything runs."""
    value = args.get('maxRows')
    if value is None:
        return DEFAULT_MAX_ROWS
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError('maxRows must be a whole number of at least 1')
    if value > MAX_ROWS:
        raise DoorQueryFailure(KIND_OVERFLOW, f'maxRows is over the cap of {MAX_ROWS} rows')
    return value


def _seconds_arg(args: Dict[str, Any]) -> float:
    """``timeout``: the operation's seconds, held to :data:`MAX_GRAPH_TIMEOUT`; :data:`DEFAULT_TIMEOUT` when unnamed."""
    value = args.get('timeout')
    if value is None:
        return DEFAULT_TIMEOUT
    # NaN fails "> 0"; 10**400 is valid JSON that no float holds
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not value > 0:
        raise ValueError('timeout must be a number of seconds above 0')
    try:
        return min(float(value), MAX_GRAPH_TIMEOUT)
    except OverflowError:
        raise ValueError('timeout must be a number of seconds above 0 that a float can hold') from None


def _cypher_arg(args: Dict[str, Any]) -> str:
    """``cypher``: the call's Cypher text."""
    value = args.get('cypher')
    if not isinstance(value, str) or not value.strip():
        raise ValueError('cypher must be a non-empty string')
    return value


def _params_arg(args: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """``params``: the ``$name`` values, decoded from their tagged form (values.py); None when there are none."""
    value = args.get('params')
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError('params must be an object of $name values')
    return decode_params(value) if value else None


# ==== The backend ============================================================


class GraphBackend:
    """One handle's connection to one Postgres + AGE target; it connects on the first operation and after a loss."""

    def __init__(self, target: Target) -> None:
        """Bind the handle to its target; a target that is not PostgreSQL is refused (``DoorRefusal``)."""
        if target.dialect != 'postgresql':
            raise DoorRefusal(GRAPH_NEEDS_AGE)
        self.dialect = target.dialect
        self._target = target
        self._conn: Any = None
        self._lock = threading.Lock()
        # The database's AGE version picks the Cypher rules; a version without rules of its own is warned about on
        # info and on the handle's first query
        self._age_version = ''
        self._version_warning = ''
        self._query_warned = False
        # The running operation: its seconds, its deadline, and whether cancel() stopped it
        self._seconds = DEFAULT_TIMEOUT
        self._deadline: Optional[float] = None
        self._cancelled = False

    def __repr__(self) -> str:
        """Name the target by its key, never by its URL."""
        return f'GraphBackend(target={self._target.key!r})'

    @property
    def in_transaction(self) -> bool:
        """Always False: the graph door has no transaction across calls."""
        return False

    def call(self, op: str, args: Dict[str, Any], data: Optional[bytes]) -> Tuple[Dict[str, Any], Optional[bytes]]:
        """
        Run one operation (``graphs``, ``ensure``, ``query``, ``explain``, ``schema``, ``info``).

        Returns the reply body and no payload. Raises ``DoorRefusal`` for an unknown operation or a database
        without AGE, ``DoorQueryFailure`` for the database's failure or the operation's own bound, ``ValueError``
        for arguments not of the operation's shape.
        """
        # Step 1: the request has the shape of one, and the operation is one of ours
        handler = self._OPS.get(op)
        if handler is None:
            raise DoorRefusal(f'the graph door has no operation {op!r}')
        args = args or {}
        if not isinstance(args, dict):
            raise ValueError('The arguments must be an object')
        seconds = _seconds_arg(args)
        with self._lock:
            # Step 2: one deadline for the whole operation, every statement held to the time left (_send)
            self._seconds = seconds
            self._deadline = time.monotonic() + seconds
            self._cancelled = False
            try:
                return handler(self, args), None
            # Step 3: a cancelled operation is its timeout; a database error is named (_failure); anything else is
            # a refusal or a bug, the caller's to report
            except Exception as exc:
                if self._cancelled and not isinstance(exc, ValueError):
                    raise DoorQueryFailure(KIND_TIMEOUT, TIME_OVER.format(seconds=seconds)) from None
                failure = _failure(exc, seconds)
                if failure is None or failure is exc:
                    raise
                raise failure from None
            finally:
                self._deadline = None

    def cancel(self) -> None:
        """Interrupt the running operation's statement from another thread (``Backend.cancel``); never raises."""
        conn = self._conn
        if self._deadline is None or conn is None:
            return
        self._cancelled = True
        # psycopg2's cancel is thread-safe: the running statement fails 57014, and its transaction is rolled back
        _quietly(conn.cancel)

    def close(self) -> None:
        """Close the connection; idempotent, never raises. The next operation, if any, connects again."""
        with self._lock:
            conn, self._conn = self._conn, None
            if conn is not None:
                _quietly(conn.rollback)
                _quietly(conn.close)

    # ---- The operations -------------------------------------------------------

    def _op_graphs(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """``graphs {}`` -> ``{graphs: [name]}``, in name order."""
        rows = self._catalog('SELECT name FROM ag_catalog.ag_graph ORDER BY name')
        return {'graphs': [str(row[0]) for row in rows]}

    def _op_ensure(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """``ensure {graph}`` -> ``{created}``: create the graph unless it exists; losing a race answers False."""
        graph = _graph_arg(args, required=True)
        created = False
        try:
            with self._transaction(read_only=False) as cur:
                # AGE's create_graph builds its label tables with an operator class only ag_catalog names
                # (graphid_ops), so ag_catalog goes first on the path, for this transaction only
                self._send(cur, 'SET LOCAL search_path = ag_catalog,"$user",public')
                self._send(cur, f'SELECT 1 FROM ag_catalog.ag_graph WHERE name {_op("=")} %s', (graph,))
                if cur.fetchone() is None:
                    self._send(cur, 'SELECT ag_catalog.create_graph(%s)', (graph,))
                    created = True
        except Exception as exc:
            # Two handles ensuring one graph at once both see it missing; the second create fails as a duplicate
            if getattr(exc, 'pgcode', None) == _PG_DUPLICATE_SCHEMA and self._graph_exists(graph):
                return {'created': False}
            raise
        if created:
            SCHEMAS.drop((self._target.key, graph))
        return {'created': created}

    def _op_query(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``query {cypher, params, graph, readOnly, maxRows, timeout}`` -> ``{columns, rows, more}``.

        Both paths ask for ``maxRows`` + 1 rows: a read answers ``maxRows`` of them and ``more: true``; a write
        past ``maxRows`` fails before its commit (``more`` is then always false).
        """
        cypher = _cypher_arg(args)
        graph = _graph_arg(args)
        read_only = _bool_arg(args, 'readOnly', True)
        max_rows = _max_rows_arg(args)
        params = _params_arg(args)
        # The AGE version picks the Cypher rules, so connect before translating
        self._connection()
        plan = self._translate(
            cypher, graph, TranslateMode.SAFE if read_only else TranslateMode.RAW, params=params, limit=max_rows + 1
        )
        rows, more = self._run_plan(plan, max_rows, write=not read_only)
        # A write may have changed the labels or their properties
        if not read_only:
            SCHEMAS.drop((self._target.key, graph))
        body: Dict[str, Any] = {'columns': list(plan.columns), 'rows': rows, 'more': more}
        if self._version_warning and not self._query_warned:
            body['warnings'] = [self._version_warning]
            self._query_warned = True
        return body

    def _op_explain(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """``explain {cypher, graph}`` -> ``{valid, error}``: EXPLAIN the translated query; a refusal is the answer."""
        cypher = _cypher_arg(args)
        graph = _graph_arg(args)
        self._connection()
        try:
            plan = self._translate(cypher, graph, TranslateMode.SAFE)
        except DoorQueryFailure as exc:
            return {'valid': False, 'error': str(exc)}
        try:
            # READ ONLY and always rolled back: the statements before the result, then the result's EXPLAIN
            with self._transaction(read_only=True, commit=False) as cur:
                for index, (statement, binds) in enumerate(zip(plan.statements, plan.binds)):
                    if index == plan.result_index:
                        self._send(cur, 'EXPLAIN ' + statement, binds)
                        break
                    self._send(cur, statement, binds)
        except DoorQueryFailure:
            # The operation's time ran out: a failure, never an answer about the Cypher
            raise
        except Exception as exc:
            self._check()
            return {'valid': False, 'error': format_db_error(exc)}
        return {'valid': True, 'error': None}

    def _op_schema(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``schema {graph, refresh}`` -> ``{nodes, edges}``, from the cache when it is fresh.

        ``nodes`` maps a vertex label to its sampled ``[property, type]`` pairs; ``edges`` lists ``{type, start,
        end}``, one sampled edge per edge label. A cut schema says so: ``more`` is true, with ``propertyCounts``
        (a cut label's full number of properties) and ``labelCounts`` (the full number of vertex labels as
        ``nodes``, of edge labels as ``edges``). A missing graph is a failure, never cached.
        """
        graph = _graph_arg(args)
        key = (self._target.key, graph)
        if _bool_arg(args, 'refresh', False):
            SCHEMAS.drop(key)
        else:
            cached = SCHEMAS.get(key)
            if cached is not None:
                return cached
        if not self._graph_exists(graph):
            raise DoorQueryFailure(KIND_QUERY, f'the graph {graph!r} does not exist; create it with ensure({graph!r})')
        schema, whole = self._reflect_schema(graph)
        if len(json.dumps(schema)) > MAX_REPLY_BYTES:
            raise DoorQueryFailure(KIND_OVERFLOW, _TOO_LARGE)
        # A label listing that failed is answered empty, and tried again next time
        if whole:
            SCHEMAS.put(key, schema)
        return schema

    def _op_info(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """``info {}`` -> ``{engine: 'age', version}``, and ``warnings`` when the version has no rules of its own."""
        self._connection()
        body: Dict[str, Any] = {'engine': 'age', 'version': self._age_version}
        if self._version_warning:
            body['warnings'] = [self._version_warning]
        return body

    # The operations by name, as call() looks them up
    _OPS: Dict[str, Callable[['GraphBackend', Dict[str, Any]], Dict[str, Any]]] = {
        'graphs': _op_graphs,
        'ensure': _op_ensure,
        'query': _op_query,
        'explain': _op_explain,
        'schema': _op_schema,
        'info': _op_info,
    }

    # ---- Schema reflection ----------------------------------------------------

    def _graph_exists(self, graph: str) -> bool:
        """Whether the database has an AGE graph called ``graph``."""
        return bool(self._catalog(f'SELECT 1 FROM ag_catalog.ag_graph WHERE name {_op("=")} %s', (graph,)))

    def _reflect_schema(self, graph: str) -> Tuple[Dict[str, Any], bool]:
        """
        The labels of ``graph`` from ``ag_catalog.ag_label``; property types and edge endpoints by sampling.

        Best effort, as ``rocketride_graph`` reflected: a label listing that fails gives an empty schema and
        False (not to be cached); a sample that fails leaves its entry empty. Once the operation's time is over
        a failure is its timeout, never an empty entry.
        """
        # Step 1: the labels. NOT LIKE is the !~~ operator, written schema-qualified as every operator here is
        try:
            labels = self._catalog(
                'SELECT l.name, l.kind FROM ag_catalog.ag_label l '
                'JOIN ag_catalog.ag_graph g ON l.graph = g.graphid '
                f"WHERE (g.name {_op('=')} %s) AND (l.name {_op('!~~')} '\\_ag\\_%%')",
                (graph,),
            )
        except Exception as exc:  # noqa: BLE001 - best effort, as the node's reflection was
            self._check()
            _log.warning('graph door: cannot list the labels of graph %r: %s', graph, _failure(exc) or exc)
            return {'nodes': {}, 'edges': []}, False
        vertex_labels = [str(name) for name, kind in labels if kind == 'v']
        edge_labels = [str(name) for name, kind in labels if kind == 'e']
        schema: Dict[str, Any] = {'nodes': {}, 'edges': []}
        # Step 2: labels past the caps are told by their full count
        label_counts: Dict[str, int] = {}
        if len(vertex_labels) > SCHEMA_LABEL_LIMIT:
            label_counts['nodes'] = len(vertex_labels)
        if len(edge_labels) > SCHEMA_REL_LIMIT:
            label_counts['edges'] = len(edge_labels)
        # Step 3: one sampled vertex per label; a label whose pairs were cut keeps its full count
        counts: Dict[str, int] = {}
        room = SCHEMA_PAIR_LIMIT
        for label in vertex_labels[:SCHEMA_LABEL_LIMIT]:
            pairs, total = self._sample_properties(graph, label, room)
            schema['nodes'][label] = pairs
            room -= len(pairs)
            if total > len(pairs):
                counts[label] = total
        # Step 4: one sampled edge per edge label
        for etype in edge_labels[:SCHEMA_REL_LIMIT]:
            start, end = self._sample_edge_endpoints(graph, etype)
            schema['edges'].append({'type': etype, 'start': start, 'end': end})
        if counts or label_counts:
            schema['more'] = True
        if counts:
            schema['propertyCounts'] = counts
        if label_counts:
            schema['labelCounts'] = label_counts
        return schema, True

    def _sample_properties(self, graph: str, label: str, room: int) -> Tuple[List[List[str]], int]:
        """One vertex's properties as ``[property, type]`` pairs (within the caps and ``room``), and their count."""
        from psycopg2 import sql

        try:
            rows = self._catalog(sql.SQL('SELECT properties FROM {} LIMIT 1').format(sql.Identifier(graph, label)))
            properties = decode_agtype(rows[0][0] if rows else None, check=self._check)
        except Exception as exc:  # noqa: BLE001 - best effort, as the node's reflection was
            self._check()
            _log.warning('graph door: cannot sample label %r of graph %r: %s', label, graph, _failure(exc) or exc)
            return [], 0
        if not isinstance(properties, dict):
            return [], 0
        limit = max(0, min(SCHEMA_PROPERTY_LIMIT, room))
        listed = [[key, type(value).__name__] for key, value in properties.items() if len(key) <= SCHEMA_KEY_CHARS]
        return listed[:limit], len(properties)

    def _sample_edge_endpoints(self, graph: str, etype: str) -> Tuple[str, str]:
        """The start and end labels of one sampled edge of type ``etype``; ``('', '')`` when there is none."""
        # The one Cypher the door writes itself, so the label is held to the identifier rule: AGE allows
        # backtick-quoted labels of any characters, and those are never spliced into a query
        if not VALID_GRAPH_NAME.fullmatch(etype or ''):
            _log.warning('graph door: skipping the edge sample of a non-identifier label in graph %r', graph)
            return '', ''
        try:
            cypher = f'MATCH (a)-[r:{etype}]->(b) RETURN label(a) AS s, label(b) AS e'
            rows, _ = self._run_plan(self._translate(cypher, graph, TranslateMode.SAFE, limit=1), 1, write=False)
        except Exception as exc:  # noqa: BLE001 - best effort, as the node's reflection was
            self._check()
            _log.warning('graph door: cannot sample edge %r of graph %r: %s', etype, graph, _failure(exc) or exc)
            return '', ''
        if not rows:
            return '', ''
        return str(rows[0].get('s') or ''), str(rows[0].get('e') or '')

    # ---- Running statements ---------------------------------------------------

    def _check(self) -> None:
        """Go on only while the operation has time left and was not cancelled (``timeout`` otherwise)."""
        if self._cancelled or (self._deadline is not None and time.monotonic() >= self._deadline):
            raise DoorQueryFailure(KIND_TIMEOUT, TIME_OVER.format(seconds=self._seconds))

    def _send(self, cur: Any, statement: Any, binds: Any = None) -> None:
        """Send one statement after ``SET LOCAL statement_timeout`` of the operation's time left, in one round trip."""
        # Step 1: the time left, in whole milliseconds (at least 1: 0 would be no bound at all)
        self._check()
        left = (self._deadline - time.monotonic()) if self._deadline is not None else self._seconds
        prefix = f'SET LOCAL statement_timeout = {max(1, math.ceil(left * 1000))}; '
        # Step 2: the statement after it. With no values psycopg2 sends the text as it is, so a % in it stays
        if isinstance(statement, str):
            cur.execute(prefix + statement, binds or None)
        else:
            from psycopg2 import sql

            cur.execute(sql.SQL(prefix) + statement, binds or None)

    @contextmanager
    def _transaction(self, *, read_only: bool, commit: bool = True) -> Iterator[Any]:
        """A cursor in a transaction of its own: READ ONLY if asked, committed (or rolled back) at the end."""
        conn = self._connection()
        try:
            with conn.cursor() as cur:
                if read_only:
                    # The transaction's first statement: psycopg2 has just opened it
                    cur.execute('SET TRANSACTION READ ONLY')
                yield cur
            if commit:
                conn.commit()
            else:
                conn.rollback()
        except BaseException:
            # Rolled back; a connection that closed under the statement is forgotten, so the next call reconnects
            _quietly(conn.rollback)
            if conn.closed:
                self._conn = None
            raise

    def _catalog(self, statement: Any, binds: Tuple[Any, ...] = ()) -> List[Tuple[Any, ...]]:
        """Every row of one of the door's own catalog statements, in a READ ONLY transaction of its own."""
        with self._transaction(read_only=True) as cur:
            self._send(cur, statement, binds)
            return cur.fetchall()

    def _translate(
        self,
        cypher: str,
        graph: str,
        mode: TranslateMode,
        *,
        params: Optional[Dict[str, Any]] = None,
        limit: Optional[int] = None,
    ) -> TranslatedQuery:
        """Translate Cypher for ``graph`` by the database's AGE rules; the layer's refusal is a ``query`` failure."""
        try:
            return translate(
                cypher,
                params=params,
                limit=limit,
                mode=mode,
                graph_name=graph,
                age_version=self._age_version or DEFAULT_AGE_VERSION,
                firewall=FirewallConfig(statement_timeout_ms=max(1, int(self._seconds * 1000))),
            )
        except AgeTranslationError as exc:
            raise DoorQueryFailure(KIND_QUERY, str(exc)) from None

    def _run_plan(self, plan: TranslatedQuery, max_rows: int, *, write: bool) -> Tuple[List[Dict[str, Any]], bool]:
        """
        Run one translated plan in its own transaction: its rows as the node reads them, and whether it was cut.

        The plan's statements run in order (READ ONLY on the safe path); the one at ``result_index`` gives the rows.
        A result over :data:`MAX_REPLY_BYTES`, or a write over ``max_rows``, is refused before the commit, so it
        saves nothing. A failed plan with ``$params`` frees its prepared statement, which survives a rollback.
        """
        rows: List[Dict[str, Any]] = []
        more = False
        try:
            with self._transaction(read_only=plan.read_only) as cur:
                for index, (statement, binds) in enumerate(zip(plan.statements, plan.binds)):
                    self._send(cur, statement, binds)
                    if index == plan.result_index and cur.description is not None:
                        # The plan asks for max_rows + 1 rows (its LIMIT), so one more tells a cut result
                        rows, more = self._rows(plan, cur.fetchmany(max_rows + 1), max_rows)
                if write and more:
                    raise DoorQueryFailure(KIND_OVERFLOW, _TOO_MANY_ROWS.format(max_rows=max_rows))
        except BaseException:
            if plan.prepared_name:
                self._deallocate(plan.prepared_name)
            raise
        return rows, more

    def _rows(self, plan: TranslatedQuery, fetched: List[Any], max_rows: int) -> Tuple[List[Dict[str, Any]], bool]:
        """Each row's agtype values decoded and written as the node reads them; past MAX_REPLY_BYTES an ``overflow``."""
        rows: List[Dict[str, Any]] = []
        # Measured as the service measures the reply, before the plan's transaction commits: the body with no
        # rows (its columns, and the version warning when this reply will carry it, as _op_query decides), then
        # each row and the comma after it
        envelope: Dict[str, Any] = {'columns': list(plan.columns), 'rows': [], 'more': False}
        if self._version_warning and not self._query_warned:
            envelope['warnings'] = [self._version_warning]
        size = reply_bytes(envelope)
        for values in fetched[:max_rows]:
            # Each value decoded (agtype to Python), then written for the wire (values.py's tags); the decode is
            # held to the operation's time
            row = encode_value(decode_row(plan, values, check=self._check))
            size += reply_bytes(row) + 1
            if size > MAX_REPLY_BYTES:
                raise DoorQueryFailure(KIND_OVERFLOW, _TOO_LARGE)
            rows.append(row)
        return rows, len(fetched) > max_rows

    def _deallocate(self, name: str) -> None:
        """Free a failed plan's prepared statement (none if its PREPARE never ran); never raises."""
        conn = self._conn
        if conn is None or conn.closed:
            return

        def free() -> None:
            with conn.cursor() as cur:
                cur.execute(f'DEALLOCATE {name}')

        _quietly(free)
        _quietly(conn.rollback)

    # ---- Connecting -----------------------------------------------------------

    def _connection(self) -> Any:
        """The open connection; connecting, and reading AGE's version, when there is none."""
        if self._conn is not None and not self._conn.closed:
            return self._conn
        self._conn = None
        # Step 1: connect, bounded, with the TLS rule for the hosted server (backend.pg_connect_args). A failure is
        # a fixed sentence: the driver's text names the host, the port, the role and the database
        dsn = libpq_url(self._target.url)
        try:
            from psycopg2.extensions import parse_dsn

            host = parse_dsn(dsn).get('host') or ''
            conn = _driver_connect(dsn, connect_timeout=CONNECT_TIMEOUT, **pg_connect_args(host))
        except Exception as exc:
            _log.warning('graph door: cannot connect to target %s (%s)', self._target.key, type(exc).__name__)
            raise DoorConnectFailure(CONNECT_FAILED) from None
        # Every operation is one explicit transaction: READ ONLY and SET LOCAL hold only inside one
        conn.autocommit = False
        # Step 2: AGE present, and the version its Cypher rules are chosen by
        try:
            with conn.cursor() as cur:
                self._send(cur, f"SELECT extversion FROM pg_catalog.pg_extension WHERE extname {_op('=')} 'age'")
                row = cur.fetchone()
            conn.commit()
        except BaseException:
            _quietly(conn.close)
            raise
        if row is None:
            _quietly(conn.close)
            raise DoorRefusal(NO_AGE_EXTENSION)
        self._age_version = str(row[0])
        self._version_warning = ''
        if self._age_version not in CAPABILITY_TABLES:
            self._version_warning = AGE_VERSION_WARNING.format(version=self._age_version, default=DEFAULT_AGE_VERSION)
            _log.warning('graph door: %s', self._version_warning)
        self._conn = conn
        return conn


__all__ = [
    'AGE_VERSION_WARNING',
    'CONNECT_FAILED',
    'CONNECT_TIMEOUT',
    'DEFAULT_GRAPH',
    'DEFAULT_MAX_ROWS',
    'DEFAULT_TIMEOUT',
    'GRAPH_NEEDS_AGE',
    'MAX_GRAPH_TIMEOUT',
    'NO_AGE_EXTENSION',
    'SCHEMAS',
    'SCHEMA_CACHE_LIMIT',
    'SCHEMA_KEY_CHARS',
    'SCHEMA_LABEL_LIMIT',
    'SCHEMA_PAIR_LIMIT',
    'SCHEMA_PROPERTY_LIMIT',
    'SCHEMA_REL_LIMIT',
    'SCHEMA_TTL',
    'TIME_OVER',
    'GraphBackend',
    'libpq_url',
]
