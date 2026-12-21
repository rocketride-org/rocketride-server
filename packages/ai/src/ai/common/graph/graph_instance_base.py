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

"""Abstract IInstance layer shared by every graph database node.

Everything a graph node does beyond talking to its own engine lives here: the
agent tool calls, the natural-language-to-Cypher translation with EXPLAIN
validation and repair-on-error, and the pipeline lane handlers.

A concrete node implements ``_db_display_name()`` and ``_db_dialect()`` and
inherits the rest. See ``nodes/src/nodes/graph_falkordb/IInstance.py``.

On a node that supplies a session, every IGlobal hook that reaches the
database is handed this instance's session (``_graph_session``): the IGlobal's
own driver (``driver_session``), or the instance's door on a node served by
one (``rocketride_graph``). A node that supplies none (``graph_neo4j``,
``graph_falkordb``) has hooks that take no ``session``, and the base calls
them without one (``_session_args``). A door node also names its refusals
(``_refusal``), so a refusal reaches the user as its sentence: an ``error`` in
a tool's result, an error on the wired lanes.
"""

from __future__ import annotations

import json

from abc import ABC, abstractmethod
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Set

from rocketlib import IInstanceBase, debug, error, monitorUser, tool_function, warning
from rocketlib.types import IInvokeLLM

from ai.common.schema import Answer, Question, QuestionType
from ai.common.table import Table
from ai.common.utils import json_number, normalize_tool_input, parse_bool, require_str
from ai.common.utils.open_tool import announce_open_tool

from .cypher_safety import CYPHER_SYNTAX_REFUSALS, check_read_cypher
from .graph_global_base import (
    DEFAULT_MAX_EXECUTE_ROWS,
    GraphGlobalBase,
    allow_execute,
    extra_read_procedures,
    graph_description,
    max_validation_attempts,
)
from .graph_result import collect_graph

DEFAULT_ROW_LIMIT = 250

# What a QuestionType member the schema does not have compares as: equal to no question's type.
_NO_MEMBER = object()

# What the caller gets for a question failure whose text the node did not write; the cause goes to
# the log only, since an exception's text can carry the LLM's reply or a driver's internals
_QUESTION_FAILED = 'Failed to answer the question'


class _QuestionFailed(RuntimeError):
    """A question failure with a message this module wrote for the caller, raised when no lane can carry it."""


class GraphInstanceBase(IInstanceBase, ABC):
    """Abstract base for the IInstance layer of any graph database node."""

    IGlobal: GraphGlobalBase

    # ------------------------------------------------------------------
    # Abstract interface
    # ------------------------------------------------------------------

    @abstractmethod
    def _db_display_name(self) -> str:
        """Human-readable engine name used in tool descriptions (e.g. 'FalkorDB')."""

    @abstractmethod
    def _db_dialect(self) -> str:
        """Machine-readable engine identifier (e.g. 'falkordb', 'neo4j').

        Surfaced to SDK callers via the ``dialect`` tool so an application can
        tell it is talking to a graph database rather than a relational one.
        """

    def _query_language(self) -> str:
        """Query language name for the LLM prompt. Override for non-Cypher engines."""
        return 'Cypher'

    def _read_violation(self, query: str) -> Optional[str]:
        """Return why ``query`` is not a read on this engine, or None (``check_read_cypher``)."""
        return check_read_cypher(query, self._db_dialect(), extra_read_procedures(self.settings))

    @staticmethod
    def _read_refusal(refused: str) -> str:
        """Word a ``_read_violation`` reason for a generated query."""
        if refused in CYPHER_SYNTAX_REFUSALS:
            return f'Generated query is not valid Cypher: {refused}'
        return f'Generated query contains write or admin clauses: {refused}'

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def beginInstance(self) -> None:
        """Announce this node's front end once per control, as the database base does."""
        self._announceOpenTool()

    def _announceOpenTool(self) -> None:
        """Publish the Graph Explorer ``open-tool`` note (``announce_open_tool``)."""
        announce_open_tool(self.IGlobal, 'rocketride.graph', monitorUser, debug)

    # ------------------------------------------------------------------
    # The session the IGlobal's hooks run on, and the refusals of a door
    # ------------------------------------------------------------------

    def _graph_session(self) -> Any:
        """Return the session this instance's database calls run on.

        The default is the IGlobal's own driver (``driver_session``), which
        every binding of the control shares. A node served by a door overrides
        this with the instance's door, which belongs to this binding alone.

        Returns:
            Any: What the IGlobal's query hooks receive as ``session``.
        """
        return self.IGlobal.driver_session()

    def _session_args(self) -> Dict[str, Any]:
        """Return the ``session`` keyword this instance's hook calls carry, or none.

        A node that supplies a session (its IGlobal overrides
        ``driver_session``, or its instance overrides ``_graph_session``) is
        handed it on every hook. A node that supplies none has hooks that take
        no ``session``, so they are called without one, as they always were.

        Returns:
            Dict[str, Any]: ``{'session': ...}``, or empty for a node that supplies no session.
        """
        if type(self)._graph_session is not GraphInstanceBase._graph_session or self.IGlobal.uses_driver_session():
            return {'session': self._graph_session()}
        return {}

    def _refusal(self, exc: BaseException) -> Optional[str]:
        """Return the sentence of a refusal the user must see, or None for any other failure.

        A refusal (a scope, an authorization, a limit, a door the server does
        not serve) is an answer, not a fault: the tools return it as their
        ``error`` and the lanes emit it, where any other failure keeps its
        path (raised, or logged by the lane handler). A driver node has no
        refusals, so the default names none.

        Args:
            exc: The exception a database call raised.

        Returns:
            Optional[str]: The sentence, or None when ``exc`` is no refusal.
        """
        return None

    # ------------------------------------------------------------------
    # Tool methods — dispatched by IInstanceBase.invoke() via @tool_function
    # ------------------------------------------------------------------

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['question'],
            'properties': {
                'question': {
                    'type': 'string',
                    'description': 'Natural-language description of the data you want to retrieve',
                },
                'limit': {
                    'type': 'integer',
                    'description': f'Maximum number of rows to return (default {DEFAULT_ROW_LIMIT}, max {DEFAULT_MAX_EXECUTE_ROWS}).',
                },
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'rows': {'type': 'array', 'items': {'type': 'object'}},
                'query': {'type': 'string', 'description': 'The generated read-only query that was executed.'},
                'row_limit': {'type': 'integer'},
                'truncated': {'type': 'boolean', 'description': 'True if rows were cut at the row limit.'},
                'valid': {'type': 'boolean'},
                'error': {'type': 'string'},
                'answer': {
                    'type': 'string',
                    'description': 'LLM text response when the question is not a graph query.',
                },
            },
        },
        description=lambda self: (
            f'Accepts a natural-language description of the data you want, converts it to a safe read-only '
            f'{self._query_language()} query, runs it against the {self._db_display_name()} graph database, and returns the '
            f'result rows. No schema lookup or {self._query_language()} knowledge required -- just describe what you need. '
            f'Describe the end result you want, not intermediate steps -- this tool can handle traversals, '
            f'aggregations and multi-hop paths in a single request.'
        ),
    )
    def get_data(self, args):
        """Translate natural language into a graph query and execute it."""
        args = normalize_tool_input(args, tool_name='get_data')
        question = require_str(args, 'question', tool_name='get_data')

        # Clamp to the driver's own row ceiling so truncation is computed against
        # the limit actually enforced, not a larger number the caller asked for.
        limit = min(self._clamp_limit(args.get('limit')), self.IGlobal.read_row_cap(self.settings))

        generated = self.get_query({'question': question, 'limit': limit})
        if not generated.get('valid'):
            return generated

        query = generated['query']
        try:
            # Ask for one row past the limit so a full page reads as truncated.
            rows = self.IGlobal._run_query(query, limit=limit, **self._session_args(), settings=self.settings)
        except Exception as e:
            # A refusal's message is its sentence, so it reads as one here too
            return {'valid': False, 'error': str(e), 'query': query, 'rows': []}

        # Enforce the limit here too: the LLM is told to add a LIMIT clause, but a
        # dropped or ignored clause must not stream an unbounded result to the caller.
        capped = rows[:limit]
        return {
            'valid': True,
            'rows': [self._sanitize_row(row) for row in capped],
            'query': query,
            'row_limit': limit,
            'truncated': len(rows) > limit,
        }

    @tool_function(
        input_schema={'type': 'object', 'properties': {}},
        output_schema={
            'type': 'object',
            'properties': {
                'labels': {'type': 'array', 'items': {'type': 'string'}},
                'nodes': {'type': 'object', 'description': 'Map of node label to its properties and types.'},
                'relationships': {
                    'type': 'array',
                    'items': {'type': 'object'},
                    'description': 'Relationship types with their start and end labels.',
                },
                'error': {'type': 'string'},
            },
        },
        description=lambda self: (
            f'Returns the {self._db_display_name()} graph schema: node labels with their properties, and the '
            f'relationship types connecting them. Do NOT call this preemptively -- only when get_data fails '
            f'or returns unexpected results.'
        ),
    )
    def get_schema(self, args):
        """Return the reflected graph schema, or a refusal's sentence as ``error``."""
        try:
            schema = self.IGlobal.schema_for(self.settings, **self._session_args()) or {}
        except Exception as e:
            refusal = self._refusal(e)
            if refusal is None:
                raise
            return {'error': refusal, 'labels': [], 'nodes': {}, 'relationships': []}
        return self._render_schema(schema)

    def _render_schema(self, schema: Dict[str, Any]) -> Dict[str, Any]:
        """Render a reflected schema in the shape ``get_schema`` and ``refresh_schema`` return."""
        nodes = schema.get('nodes', {})
        return {
            'labels': list(nodes.keys()),
            'nodes': {label: [{'property': p, 'type': t} for p, t in props] for label, props in nodes.items()},
            'relationships': schema.get('relationships', []),
        }

    @tool_function(
        input_schema={'type': 'object', 'properties': {}},
        output_schema={
            'type': 'object',
            'properties': {
                'labels': {'type': 'array', 'items': {'type': 'string'}},
                'nodes': {'type': 'object', 'description': 'Map of node label to its properties and types.'},
                'relationships': {
                    'type': 'array',
                    'items': {'type': 'object'},
                    'description': 'Relationship types with their start and end labels.',
                },
                'refreshed_at': {'type': 'string', 'description': 'UTC ISO-8601 time the reflection completed.'},
                'error': {'type': 'string'},
            },
        },
        description=lambda self: (
            f'Re-reads the {self._db_display_name()} graph schema from the database and returns it, in the same '
            f'shape as get_schema plus a refreshed_at timestamp. get_schema, get_data and get_query may use a '
            f'cached snapshot, so labels and relationship types created since it was taken can be missing from '
            f'it. Call this after writes that add labels or relationship types, or when get_schema lacks one '
            f'you expect.'
        ),
    )
    def refresh_schema(self, args):
        """Re-reflect the graph schema, replace the cache, and return it.

        The refreshed schema is also what ``get_data`` and ``get_query``
        describe to the LLM. Declares no input; anything passed is ignored.
        A failure the global raises is raised as ``Schema refresh failed``,
        and a refusal is returned as ``error``, as ``get_schema`` returns one.
        What the global raises and keeps is its own (``IGlobal.refresh_schema``).
        """
        try:
            refreshed = self.IGlobal.refresh_schema(self.settings, **self._session_args())
        except Exception as e:
            refusal = self._refusal(e)
            if refusal is not None:
                return {'error': refusal, 'labels': [], 'nodes': {}, 'relationships': []}
            error(f'{self._db_display_name()}: schema refresh failed: {e}')
            # `from None` keeps the driver traceback out of the tool response.
            raise RuntimeError(f'Schema refresh failed: {e}') from None
        return {**self._render_schema(refreshed), 'refreshed_at': datetime.now(timezone.utc).isoformat()}

    @tool_function(
        input_schema={
            'type': 'object',
            'required': ['question'],
            'properties': {
                'question': {'type': 'string', 'description': 'Natural-language question to convert into a query'},
                'limit': {'type': 'integer'},
            },
        },
        output_schema={
            'type': 'object',
            'properties': {
                'query': {'type': 'string'},
                'valid': {'type': 'boolean'},
                'error': {'type': 'string'},
                'answer': {'type': 'string'},
            },
        },
        description=lambda self: (
            f'Accepts a natural-language description and returns the equivalent read-only {self._query_language()} query '
            f'without executing it. Only use when the user explicitly asks to see the query -- for actual data '
            f'retrieval, use get_data instead.'
        ),
    )
    def get_query(self, args):
        """Translate natural language into a graph query without executing it."""
        args = normalize_tool_input(args, tool_name='get_query')
        question = require_str(args, 'question', tool_name='get_query')

        limit = self._clamp_limit(args.get('limit'))
        try:
            result = self._buildQuery(question, limit=limit)
        except Exception as e:
            # A refusal (the schema lookup comes first, so no LLM call was made) is
            # this call's answer; any other failure keeps its path
            refusal = self._refusal(e)
            if refusal is None:
                raise
            return {'error': refusal, 'valid': False}

        query = result.get('query', '')
        if not parse_bool(result.get('isValid', False)) or not query:
            # An error means the query was built but kept failing EXPLAIN — surface
            # it as an error, not as a prose answer holding broken Cypher.
            if result.get('error'):
                return {'error': result['error'], 'query': query, 'valid': False}
            # Otherwise the LLM decided this wasn't a graph question — pass its prose through.
            return {'answer': query, 'valid': False}
        refused = self._read_violation(query)
        if refused:
            return {'error': self._read_refusal(refused), 'query': query, 'valid': False}
        return {'query': query, 'valid': True}

    @tool_function(
        # Left out of agents' tool lists by the in-engine agent host; DAP clients
        # still call it. False makes it an agent tool like the others.
        console_only=True,
        input_schema=lambda self: self._execute_input_schema(
            limit={
                'type': 'integer',
                'description': f'Maximum number of rows to return (default {DEFAULT_ROW_LIMIT}, capped by the node).',
            }
        ),
        output_schema={
            'type': 'object',
            'properties': {
                'valid': {'type': 'boolean'},
                'error': {'type': 'string'},
                'query': {'type': 'string'},
                'rows': {
                    'type': 'array',
                    'items': {'type': 'object'},
                    'description': (
                        'Result rows. A node, relationship or path cell is a reference: '
                        '{kind: "node"|"relationship", id} or {kind: "path", nodes: [ids], relationships: [ids]}, '
                        'with path nodes in traversal order. A returned map with its own kind key '
                        'comes as {kind: "map", value}.'
                    ),
                },
                'nodes': {
                    'type': 'array',
                    'items': {'type': 'object'},
                    'description': 'Distinct nodes in the rows: {id, labels, properties}. Ids are strings.',
                },
                'relationships': {
                    'type': 'array',
                    'items': {'type': 'object'},
                    'description': 'Distinct relationships in the rows: {id, type, start, end, properties}.',
                },
                'row_limit': {'type': 'integer'},
                'truncated': {'type': 'boolean', 'description': 'True if the result was cut at a cap.'},
                'truncated_by': {
                    'type': ['string', 'null'],
                    'description': 'The cap that cut it: "rows", "nodes" or "relationships".',
                },
            },
        },
        description=lambda self: (
            f'Run a read-only {self._query_language()} query you have already written against this '
            f'{self._db_display_name()} graph, and return its rows with the nodes, relationships and paths '
            f'they hold. Writes, admin commands and unlisted procedures are refused, whatever the node allows '
            f'elsewhere.'
        ),
    )
    def read_query(self, args):
        """Run caller-written Cypher read-only and return a graph-shaped result.

        The read check runs before the driver is touched, and the driver reads
        through its read-only path (``_read_rows``): GRAPH.RO_QUERY on
        FalkorDB whatever ``allow_writes`` says, a READ session on Neo4j, a
        READ ONLY transaction on AGE. It takes no ``graph``: it reads the graph
        the node is configured for.
        """
        args = normalize_tool_input(args, tool_name='read_query')
        query = require_str(args, 'query', tool_name='read_query')
        params = self._execute_params(args.get('params'), tool_name='read_query')

        refused = self._read_violation(query)
        if refused:
            if refused in CYPHER_SYNTAX_REFUSALS:
                message = f'Query is not valid {self._query_language()}: {refused}'
            else:
                message = f'read_query runs reads only; the query contains write or admin clauses: {refused}'
            return {'valid': False, 'error': message, 'query': query, 'rows': [], 'nodes': [], 'relationships': []}

        limit = min(self._clamp_limit(args.get('limit')), self.IGlobal.read_row_cap(self.settings))
        try:
            rows = self.IGlobal._read_rows(
                query, params, limit + 1, **self._session_args(), settings=self.settings, graph=True
            )
        except Exception as e:
            return {'valid': False, 'error': str(e), 'query': query, 'rows': [], 'nodes': [], 'relationships': []}

        result = collect_graph(rows, row_limit=limit, sanitize=self._sanitize_value)
        # A server that cuts replies silently (FalkorDB RESULTSET_SIZE) may have
        # stopped below the limit; a reply that reached its cap may be cut.
        reply_cap = getattr(self.IGlobal, 'read_reply_cap', None)
        server_cap = reply_cap() if reply_cap else None
        if not result['truncated'] and server_cap is not None and server_cap <= limit and len(rows) >= server_cap:
            result['truncated'], result['truncated_by'] = True, 'rows'
        return {'valid': True, 'query': query, 'row_limit': limit, **result}

    @tool_function(
        input_schema=lambda self: self._execute_input_schema(),
        output_schema={
            'type': 'object',
            'properties': {
                'rows': {'type': 'array', 'items': {'type': 'object'}},
                'affected_rows': {'type': 'integer'},
                'truncated': {
                    'type': 'boolean',
                    'description': (
                        'Present and true when a write returned more rows than the row cap on an engine '
                        'that cannot roll back: the write is saved and only the first rows are returned.'
                    ),
                },
            },
        },
        description=lambda self: (
            f'Execute a raw {self._query_language()} statement against this {self._db_display_name()} graph. '
            f'Bypasses LLM translation and the read-only gate, so writes are possible. '
            f'Disabled unless the node owner enables allow_execute.'
        ),
    )
    def execute(self, args):
        """Execute a raw statement, bypassing translation and the read-only gate.

        Args:
            args (dict): ``query`` (str) — the raw statement; ``sql`` is accepted
                in its place, which is the key ``client.database.query`` sends.
                ``params`` (dict, optional) — values for ``$name`` placeholders.

        Returns:
            dict: ``{'rows': [...], 'affected_rows': int}``, plus
            ``'truncated': True`` when the driver reports a saved write whose
            result passed the row cap.

        Raises:
            ValueError: execute is disabled, the statement is missing,
                ``params`` is not an object / not supported by this driver, or
                the call carries a ``session_id`` / ``row_mode`` other than
                ``'object'`` (graph nodes have neither).
        """
        args = normalize_tool_input(args, tool_name='execute')
        # A disabled node reports that first, whatever the arguments are.
        if not allow_execute(self.settings):
            raise ValueError('execute tool is disabled for this node (set allow_execute=true)')

        key = 'sql' if 'query' not in args and 'sql' in args else 'query'
        query = require_str(args, key, tool_name='execute')
        params = self._execute_params(args.get('params'))
        # client.database.query also forwards these SQL-node options; refuse
        # them rather than run outside the transaction or in another row shape.
        if args.get('session_id'):
            raise ValueError('execute: graph nodes have no transactions, so "session_id" is not supported')
        if (args.get('row_mode') or 'object') != 'object':
            raise ValueError('execute: graph nodes return row objects, so "row_mode" must be \'object\'')

        # Every failure raises here, a refusal included: execute reports its
        # errors by raising, and a refusal's message is its sentence
        if params:
            result = self.IGlobal._run_query_raw(query, params=params, **self._session_args(), settings=self.settings)
        else:
            result = self.IGlobal._run_query_raw(query, **self._session_args(), settings=self.settings)
        out = {
            'rows': [self._sanitize_row(row) for row in result.get('rows', [])],
            'affected_rows': result.get('affected_rows', 0),
        }
        if result.get('truncated'):
            out['truncated'] = True
        return out

    @tool_function(
        input_schema={'type': 'object', 'properties': {}},
        output_schema={
            'type': 'object',
            'properties': {'dialect': {'type': 'string', 'description': 'Graph engine identifier.'}},
        },
        description='Return the graph engine dialect (e.g. neo4j, falkordb).',
    )
    def dialect(self, args):
        """Return the graph engine dialect."""
        return {'dialect': self._db_dialect()}

    # ------------------------------------------------------------------
    # Sanitization helpers
    # ------------------------------------------------------------------

    def _execute_input_schema(self, **extra: Dict[str, Any]) -> Dict[str, Any]:
        """Input schema of the execute tool for this driver; ``extra`` adds properties (read_query's ``limit``).

        Returns:
            Dict[str, Any]: JSON schema; ``params`` is listed only when the
            driver sets ``supports_execute_params``, so agents are not offered
            an argument the node would refuse.
        """
        properties: Dict[str, Any] = {'query': {'type': 'string', 'description': 'Raw query to execute.'}}
        if getattr(getattr(self, 'IGlobal', None), 'supports_execute_params', False):
            properties['params'] = {
                'type': 'object',
                'description': (
                    'Values for $name placeholders in the query, keyed by name '
                    '(e.g. {"rows": [...]} for UNWIND $rows). Values are bound, not '
                    'pasted into the query text, so they need no escaping and do not '
                    'count toward the query length limit.'
                ),
            }
        return {'type': 'object', 'required': ['query'], 'properties': {**properties, **extra}}

    def _execute_params(self, raw: Any, tool_name: str = 'execute') -> Optional[Dict[str, Any]]:
        """Validate the ``params`` of execute or read_query; None when there are none.

        Args:
            raw (Any): The ``params`` value from the tool input.
            tool_name (str): The tool the errors name.

        Returns:
            Optional[Dict[str, Any]]: The bound values, or None for a missing
            or empty value (an empty list included — the SQL-shaped SDK call
            may send one).

        Raises:
            ValueError: ``params`` is not an object, or the driver cannot bind them.
        """
        if raw is None or (isinstance(raw, (dict, list)) and not raw):
            return None
        if not isinstance(raw, dict):
            raise ValueError(
                f'{tool_name}: "params" must be an object keyed by placeholder name, e.g. '
                '{"rows": [...]} for $rows; positional lists are not supported for graph queries'
            )
        if not self.IGlobal.supports_execute_params:
            raise ValueError(f'{tool_name}: "params" is not supported by the {self._db_display_name()} node')
        return raw

    @staticmethod
    def _clamp_limit(raw: Any) -> int:
        """Clamp a caller-supplied row limit into the allowed range."""
        if raw is None:
            return DEFAULT_ROW_LIMIT
        try:
            return max(1, min(int(raw), DEFAULT_MAX_EXECUTE_ROWS))
        except (TypeError, ValueError):
            return DEFAULT_ROW_LIMIT

    @classmethod
    def _sanitize_value(cls, val):
        """Convert a graph value (node, edge, temporal, primitive) to JSON-safe data."""
        if val is None or isinstance(val, (str, int, float, bool)):
            return val
        # Numeric-but-not-native (Decimal, numpy scalars): exact, the database tools' own rule (json_number), so the
        # same value serialises the same across node types; never rounded through a float, never inf
        if hasattr(val, '__float__') or hasattr(val, '__index__'):
            return json_number(val)
        if isinstance(val, dict):
            return {str(k): cls._sanitize_value(v) for k, v in val.items()}
        if isinstance(val, (list, tuple)):
            return [cls._sanitize_value(v) for v in val]
        if isinstance(val, bytes):
            return val.decode('utf-8', errors='replace')
        if hasattr(val, 'isoformat'):
            return val.isoformat()
        return str(val)

    @classmethod
    def _sanitize_row(cls, row):
        """Ensure every value in a result row is JSON-serializable."""
        if isinstance(row, dict):
            return {k: cls._sanitize_value(v) for k, v in row.items()}
        return cls._sanitize_value(row)

    # ------------------------------------------------------------------
    # Query generation
    # ------------------------------------------------------------------

    def _buildQuery(self, question_text: str, *, limit: int = DEFAULT_ROW_LIMIT) -> Dict:
        """Generate a query, validate it with EXPLAIN, and retry with the error on failure.

        Each rejected query is fed back to the LLM together with the engine's own
        error message, so it can repair the statement rather than guess again.
        """
        previous_query: Optional[str] = None
        last_error: Optional[str] = None
        result: Dict = {}

        # The retry budget is this call's: each attempt is an LLM round trip
        attempts = max_validation_attempts(self.settings)

        for attempt in range(attempts):
            result = self._buildQueryOnce(
                question_text,
                limit=limit,
                previous_query=previous_query,
                error_message=last_error,
            )

            query = result.get('query', '')

            # Not a graph question, or the safety gate rejects it — no point in EXPLAIN.
            # A syntax error goes on to EXPLAIN, whose error the LLM repairs.
            if not parse_bool(result.get('isValid', False)) or not query:
                return result
            refused = self._read_violation(query)
            if refused and refused not in CYPHER_SYNTAX_REFUSALS:
                return result

            ok, explain_error = self.IGlobal._validate_query(query, **self._session_args(), settings=self.settings)
            if ok:
                return result

            warning(f'Query validation attempt {attempt + 1}/{attempts} failed: {explain_error}')
            previous_query = query
            last_error = explain_error

        warning(f'Query validation failed after {attempts} attempt(s); rejecting the query.')
        # Every EXPLAIN attempt failed. Force isValid false so callers do not run
        # a query the database already rejected; keep the last query for context
        # and the error so callers can tell this apart from a non-graph question.
        result['isValid'] = False
        result['error'] = last_error or 'Query validation failed'
        return result

    def _buildQueryOnce(
        self,
        question_text: str,
        *,
        limit: int = DEFAULT_ROW_LIMIT,
        previous_query: Optional[str] = None,
        error_message: Optional[str] = None,
    ) -> Dict:
        """Single LLM call: translate a natural-language question into a graph query."""
        language = self._query_language()

        question: Question = Question(type=QuestionType.QUESTION, role='You are a technical assistant.')
        question.addQuestion(question_text)

        description = graph_description(self.settings)
        if description:
            question.addContext(f'Graph description: {description}')

        # The schema is read before the LLM is asked, so a refused door costs no LLM call
        question.addContext(self._describe_schema(self.IGlobal.schema_for(self.settings, **self._session_args())))
        question.expectJson = True

        question.addInstruction(
            f'{language} Query Generation Guidelines',
            'Generate a query using only the node labels, properties and relationship types provided in context.',
        )
        question.addInstruction(
            'LIMIT',
            f'Limit the results to {limit} rows.',
        )
        question.addInstruction(
            'Formatting',
            'Do not wrap the query in markdown (no triple backticks or language identifiers).',
        )
        question.addInstruction(
            'Commands',
            'You are only permitted to read. Use MATCH/RETURN and read-only procedures. Never emit CREATE, '
            'MERGE, SET, DELETE, REMOVE or DROP.',
        )
        question.addInstruction(
            'Ambiguity',
            "If the user's question is ambiguous, make reasonable assumptions and attempt to craft a query. If "
            'the question is entirely unrelated to querying the graph, answer it directly as in the example.',
        )

        question.addExample(
            'Which people know Alice?',
            {
                'isValid': 'true',
                'query': 'MATCH (p:Person)-[:KNOWS]->(a:Person)\nWHERE a.name = "Alice"\nRETURN p.name\nLIMIT 250',
            },
        )
        question.addExample(
            'When did the Visigoths sack Rome?',
            {
                'isValid': 'false',
                'query': 'The Visigoths sacked Rome in 410 AD, under the leadership of their king, Alaric I.',
            },
        )

        if previous_query and error_message:
            question.addContext(
                f'Your previous attempt produced the following query:\n\n{previous_query}\n\n'
                f'The database rejected it with this error:\n\n{error_message}\n\nPlease fix the query and try again.'
            )

        result = self.instance.invoke(IInvokeLLM.Ask(question=question))

        if not result or not result.answer:
            raise ValueError(f'LLM failed to return a {language} query.')

        return result.answer

    @staticmethod
    def _describe_schema(schema: Dict[str, Any]) -> str:
        """Format the reflected schema into a compact text block for the LLM prompt."""
        lines: List[str] = []

        for label, props in (schema.get('nodes') or {}).items():
            lines.append(f'Node :{label}')
            for prop_name, prop_type in props:
                lines.append(f'  {prop_name}: {prop_type}')
            lines.append('')

        relationships = schema.get('relationships') or []
        if relationships:
            lines.append('Relationships:')
            for rel in relationships:
                start = rel.get('start') or '?'
                end = rel.get('end') or '?'
                lines.append(f'  (:{start})-[:{rel.get("type", "")}]->(:{end})')

        return '\n'.join(lines).strip()

    def _formatResultAsMarkdown(self, result: Any) -> str:
        """Convert query result rows to a markdown table."""
        headers = None
        data: List[List[str]] = []

        if isinstance(result, list) and result:
            first = result[0]
            if isinstance(first, dict):
                headers = list(first.keys())
                data = [[str(row.get(key, '')) for key in headers] for row in result]
            elif isinstance(first, (list, tuple)):
                data = [[str(cell) for cell in row] for row in result]
            else:
                data = [[str(row)] for row in result]
        elif isinstance(result, tuple) and len(result) == 2:
            # (headers, rows) shape, kept in step with db_instance_base so the two
            # copies do not silently diverge.
            headers, rows = result
            data = [[str(cell) for cell in row] for row in rows]
        else:
            data = [[str(result)]]

        return Table.generate_markdown_table(data, headers)

    # ------------------------------------------------------------------
    # Pipeline lane handlers
    # ------------------------------------------------------------------

    def writeQuestions(self, question: Question) -> None:
        """Answer a question off the questions lane: translate, execute, emit.

        A ``DIALECT`` question emits the engine's dialect and an ``EXECUTE``
        question runs its text as a raw statement, when the schema's
        ``QuestionType`` has those members; every other question takes the
        natural-language path.
        """
        question_text = question.questions[0].text if question.questions else None

        if not question_text:
            warning('No question text provided.')
            return

        lanes = self.instance.getListeners()

        # DIALECT and EXECUTE are also exposed as tool functions. They stay on the
        # lane for SDK callers that already send these QuestionTypes to db_neo4j.
        # A QuestionType without the member matches nothing here, so its questions
        # take the natural-language path rather than failing on the lookup.
        if question.type == getattr(QuestionType, 'DIALECT', _NO_MEMBER):
            if 'answers' in lanes:
                answer = Answer()
                answer.setAnswer(json.dumps({'dialect': self._db_dialect()}))
                self.instance.writeAnswers(answer)
            return

        if question.type == getattr(QuestionType, 'EXECUTE', _NO_MEMBER):
            self._answerExecute(question_text, lanes)
            return

        # The lanes this question's answer has already reached: a failure after
        # them goes only to the others, never after a real answer on the same lane
        written: Set[str] = set()

        try:
            generated = self._buildQuery(question_text)
            query = generated.get('query', '')
            is_valid = parse_bool(generated.get('isValid', False))

            # The EXPLAIN repair loop gave up: `query` still holds the broken Cypher,
            # not an answer. Emit the error instead of printing it as a prose answer.
            if generated.get('error'):
                self._emitError(generated['error'], lanes, written)
                return
            # The LLM claimed a valid query but it carries a write/admin clause: same
            # rule — surface the rejection, never emit the unsafe query as prose.
            refused = self._read_violation(query) if is_valid and query else None
            if refused:
                self._emitError(self._read_refusal(refused), lanes, written)
                return

            executed = is_valid and bool(query)
            # When the LLM decides it isn't a graph question, `query` holds its prose answer.
            result = (
                self.IGlobal._run_query(query, **self._session_args(), settings=self.settings) if executed else query
            )

            self._emit(result, lanes, executed=executed, written=written)

        except Exception as e:
            # A rejection above already failed the question with its own message
            if isinstance(e, _QuestionFailed):
                raise

            # The failure goes to the wired lanes the answer has not reached yet
            unwritten = [lane for lane in lanes if lane not in written]

            # A refusal is the answer the wired lanes get, in its own sentence
            refusal = self._refusal(e)
            if refusal is not None:
                self._emitError(refusal, unwritten)
                return

            # Any other failure: the cause goes to the log, and the caller learns the
            # question failed, on the lanes or (with none left to carry it) by the raise
            error(f'Error handling question: {e}')
            self._emitError(_QUESTION_FAILED, unwritten)

    def _emitError(self, message: str, lanes, written: Optional[Set[str]] = None) -> None:
        """
        Emit a validation/safety error to the wired lanes, never a broken query as prose.

        Args:
            message: The sentence the caller reads.
            lanes: The wired output lanes.
            written: When given, each lane is added to it once its write returned, so a
                failure of a later write is not reported again on a lane this message reached.

        Raises:
            _QuestionFailed: Neither the text nor the answers lane is wired, so no
                lane carries the error; the question fails with ``message`` instead
                of completing with no output.
        """
        # A table carries no error: with no text or answers lane the object itself fails
        if 'text' not in lanes and 'answers' not in lanes:
            raise _QuestionFailed(message)
        # Each lane is recorded once its write has gone out, as an answer's lanes are (_emit)
        written = written if written is not None else set()
        if 'text' in lanes:
            self.instance.writeText(message)
            written.add('text')
        if 'answers' in lanes:
            answer = Answer()
            answer.setAnswer(json.dumps({'error': message}))
            self.instance.writeAnswers(answer)
            written.add('answers')

    def _answerExecute(self, statement: str, lanes) -> None:
        """Run a raw statement from the EXECUTE lane path and emit the result."""
        if not allow_execute(self.settings):
            warning('QuestionType.EXECUTE is disabled for this node (set allow_execute=true to enable).')
            return
        try:
            result = self.IGlobal._run_query_raw(statement, **self._session_args(), settings=self.settings)
            rows = result.get('rows', [])
            affected = result.get('affected_rows', 0)
            markdown = self._formatResultAsMarkdown(rows) if rows else None
            notice = ''
            if result.get('truncated'):
                # No '|' in it, so Table.parse_markdown_table skips it as a non-table line.
                notice = f'\n\nThe statement is saved, but its result was cut to the first {len(rows)} rows.'

            if 'text' in lanes:
                self.instance.writeText((markdown if markdown else f'{affected} rows affected') + notice)

            if 'table' in lanes and rows:
                self.instance.writeTable(markdown + notice)

            if 'answers' in lanes:
                answer = Answer()
                answer.setAnswer(json.dumps(result, default=str))
                self.instance.writeAnswers(answer)

        except Exception as e:
            error(f'Error handling execute question: {e}')

    def _emit(self, result: Any, lanes, *, executed: bool, written: Optional[Set[str]] = None) -> None:
        """Write a query result to whichever of the text/table/answers lanes are wired.

        Args:
            result: The query's rows, or the LLM's prose answer.
            lanes: The wired output lanes.
            executed: Whether ``result`` is rows of an executed query.
            written: When given, each lane is added to it once its write returned,
                so a caller that sees a later write fail knows which lanes already
                carry the answer.
        """
        # Each lane is recorded once its write has gone out
        written = written if written is not None else set()
        if 'text' in lanes:
            self.instance.writeText(str(result))
            written.add('text')

        if 'table' in lanes and executed and result:
            self.instance.writeTable(self._formatResultAsMarkdown(result))
            written.add('table')

        if 'answers' in lanes:
            answer = Answer()
            answer.setAnswer(self._formatResultAsMarkdown(result) if executed and result else str(result))
            self.instance.writeAnswers(answer)
            written.add('answers')
