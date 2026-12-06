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

"""Query firewall for the Cypher -> AGE pipeline.

Three rule families, applied per the design:

- **Resource caps** — enforced on BOTH paths (safe and raw EXECUTE). Raw
  execute skips the read-only rule, never resource limits: a runaway traversal
  is just as expensive when a trusted app submits it. The database-side
  backstop is a ``statement_timeout`` the emitter sets per transaction.
- **Reach rules** — enforced on BOTH paths (:func:`check_reach`). Procedure
  CALLs and any function off :data:`READ_ONLY_FUNCTIONS` (a schema-qualified
  one above all: AGE runs it as the Postgres function it names) are rejected,
  and :data:`REFUSED_FUNCTIONS` / :data:`REFUSED_FUNCTION_PREFIXES` name the
  ones that run SQL text or reach outside the graph, refused even if the list
  ever grows to hold one. A write is a write of graph data (CREATE, MERGE,
  SET, DELETE, REMOVE clauses), never a licence to call Postgres: on develop
  the raw path ran ``pg_catalog.query_to_xml('<any SQL>', ...)`` as the
  connection's role and committed it (Status's review 327i H1).
- **Read-only rule** — safe path only. Write clauses are rejected here
  before translation; the true guard against writes is the read-only
  transaction the node runs safe queries in (server-side, like FalkorDB's
  RO_QUERY), with this check giving precise, pre-flight errors.

Caps are constructor arguments; the node currently wires only
``statement_timeout_ms`` through its config (``query_timeout_ms`` in
services.json) and leaves the rest at these defaults, which were
sanity-checked against the pinned AGE 1.5.0 container.
"""

from __future__ import annotations

from dataclasses import dataclass

from .analysis import CypherFacts
from .errors import AgeFirewallRejected

# Defaults tuned against the pinned container (see the layer README):
# unbounded/deep variable-length traversals are the main resource hazard —
# AGE expands them recursively; depth 10 on a connected graph is already huge.
DEFAULT_MAX_QUERY_LENGTH = 10_000
# Bound values travel as one JSON document beside the query: serialized and
# parsed by C code (json / agtype input), never by the ANTLR parser, so the
# cap only bounds memory, and is far above the query-text cap.
DEFAULT_MAX_PARAMS_BYTES = 8 * 1024 * 1024
DEFAULT_MAX_VAR_LENGTH_DEPTH = 10
DEFAULT_STATEMENT_TIMEOUT_MS = 30_000
# The ANTLR parser burns ~14 stack frames per expression nesting level, so
# Python's default recursion limit trips around 70 nested parens. 50 keeps a
# deterministic, well-messaged rejection comfortably below that cliff.
DEFAULT_MAX_NESTING_DEPTH = 50


@dataclass(frozen=True)
class FirewallConfig:
    max_query_length: int = DEFAULT_MAX_QUERY_LENGTH
    max_var_length_depth: int = DEFAULT_MAX_VAR_LENGTH_DEPTH
    max_nesting_depth: int = DEFAULT_MAX_NESTING_DEPTH
    max_params_bytes: int = DEFAULT_MAX_PARAMS_BYTES
    # Applied by the emitter as SET LOCAL statement_timeout in the query's
    # transaction — the database-side resource backstop for both paths.
    statement_timeout_ms: int = DEFAULT_STATEMENT_TIMEOUT_MS


def check_pre_parse(cypher: str, config: FirewallConfig) -> None:
    """Caps that must run BEFORE the parse — both paths.

    The ANTLR parse is the expensive step these caps exist to bound (linear
    CPU in query length; stack depth in expression nesting), so checking them
    after ``analyze()`` would defeat their purpose. Character scans only —
    no parser involvement. Raises AgeFirewallRejected on violation.

    The nesting scan counts brackets inside string literals too; a legitimate
    string containing 50+ consecutive open brackets is contrived enough that
    the deterministic pre-parse rejection is the better trade.
    """
    if len(cypher) > config.max_query_length:
        raise AgeFirewallRejected(
            'max_query_length',
            f'query is {len(cypher)} chars (limit {config.max_query_length})',
        )
    depth = 0
    for ch in cypher:
        if ch in '([{':
            depth += 1
            if depth > config.max_nesting_depth:
                raise AgeFirewallRejected(
                    'max_nesting_depth',
                    f'expression nesting exceeds {config.max_nesting_depth} levels '
                    '(reduce parenthesis/bracket nesting)',
                )
        elif ch in ')]}':
            depth = max(0, depth - 1)


def check_params_size(params_json: str, config: FirewallConfig) -> None:
    """Cap the serialized ``$parameter`` document — both paths.

    ``params_json`` is the exact text bound to the ``cypher()`` params
    argument (ASCII-only JSON, so its length is its byte size).
    """
    if len(params_json) > config.max_params_bytes:
        raise AgeFirewallRejected(
            'max_params_bytes',
            f'parameters are {len(params_json)} bytes of JSON (limit {config.max_params_bytes})',
        )


def check_resource_caps(facts: CypherFacts, config: FirewallConfig) -> None:
    """Resource caps — both paths. Raises AgeFirewallRejected on violation."""
    if len(facts.query) > config.max_query_length:
        raise AgeFirewallRejected(
            'max_query_length',
            f'query is {len(facts.query)} chars (limit {config.max_query_length})',
        )

    for lower, upper in facts.var_length_ranges:
        if upper is None:
            raise AgeFirewallRejected(
                'unbounded_var_length',
                f'variable-length pattern without an upper bound (use e.g. *1..{config.max_var_length_depth})',
            )
        if upper > config.max_var_length_depth:
            raise AgeFirewallRejected(
                'max_var_length_depth',
                f'variable-length upper bound {upper} exceeds limit {config.max_var_length_depth}',
            )
        if lower is not None and lower > upper:
            raise AgeFirewallRejected('invalid_var_length_range', f'lower bound {lower} exceeds upper bound {upper}')


#: The functions a query may call, read or write (both paths): openCypher's and Apache AGE's own aggregates and
#: scalar, list, string and math functions, by their lower-case names (the analysis lower-cases what it collects).
#: Nothing else, so a Postgres function is never reachable from either path: AGE runs a schema-qualified
#: name (``pg_catalog.query_to_xml``, ``pg_catalog.set_config``, ``pg_catalog.pg_advisory_lock``) as the
#: Postgres function it names, and a READ ONLY transaction refuses none of those (review A11).
#: ``datetime`` and ``shortestpath`` are listed so the capability table refuses them with its own guidance.
READ_ONLY_FUNCTIONS = frozenset(
    {
        # a predicate the openCypher grammar parses as a function invocation (EXISTS is an oC_FunctionName):
        # WHERE exists(n.prop) runs on the node today
        'exists',
        # aggregates
        'avg',
        'collect',
        'count',
        'max',
        'min',
        'percentilecont',
        'percentiledisc',
        'stdev',
        'stdevp',
        'sum',
        # scalars
        'coalesce',
        'end_id',
        'endnode',
        'head',
        'id',
        'label',
        'last',
        'length',
        'properties',
        'size',
        'start_id',
        'startnode',
        'timestamp',
        'toboolean',
        'tofloat',
        'tointeger',
        'type',
        # lists
        'keys',
        'labels',
        'nodes',
        'range',
        'relationships',
        'reverse',
        'tail',
        'tobooleanlist',
        'tofloatlist',
        'tointegerlist',
        'tostringlist',
        # strings
        'left',
        'ltrim',
        'replace',
        'right',
        'rtrim',
        'split',
        'substring',
        'tolower',
        'tostring',
        'toupper',
        'trim',
        # numbers
        'abs',
        'ceil',
        'floor',
        'rand',
        'round',
        'sign',
        'e',
        'exp',
        'log',
        'log10',
        'sqrt',
        'pi',
        'acos',
        'asin',
        'atan',
        'atan2',
        'cos',
        'cot',
        'degrees',
        'haversin',
        'radians',
        'sin',
        'tan',
        # refused by the capability table, with its guidance
        'datetime',
        'shortestpath',
    }
)


#: Postgres functions that run SQL text, touch files, sessions, settings, locks or sequences, or reach another
#: database: refused on BOTH paths by name, whatever :data:`READ_ONLY_FUNCTIONS` holds. A Cypher write needs
#: none of them (its clauses are CREATE, MERGE, SET, DELETE, REMOVE; AGE's own sequences are advanced by the SQL
#: AGE generates, never by a Cypher function call), so ``nextval`` and its kin are refused outright.
REFUSED_FUNCTIONS = frozenset(
    {
        'set_config',
        'pg_notify',
        'pg_terminate_backend',
        'pg_cancel_backend',
        'nextval',
        'setval',
        'currval',
        'lastval',
    }
)

#: Name prefixes of the same kind: the query-text and table XML helpers (``query_to_xml``,
#: ``query_to_xmlschema``, ``query_to_xml_and_xmlschema``, ``cursor_to_xml``, ``table_to_xml``, ...),
#: ``dblink*``, large objects (``lo_import``, ``lo_export``, ...), file reads and listings, advisory locks
#: and ``pg_sleep*``.
REFUSED_FUNCTION_PREFIXES = (
    'query_to_xml',
    'cursor_to_xml',
    'table_to_xml',
    'schema_to_xml',
    'database_to_xml',
    'dblink',
    'lo_',
    'pg_read_',
    'pg_ls_',
    'pg_advisory',
    'pg_sleep',
)


def check_reach(facts: CypherFacts) -> None:
    """
    Reach rules — BOTH paths. Rejects procedure CALLs and any function that is not a listed Cypher function.

    A schema-qualified name is refused first (AGE runs it as the Postgres function it names), then a name on
    :data:`REFUSED_FUNCTIONS` or starting with one of :data:`REFUSED_FUNCTION_PREFIXES`, then any name off
    :data:`READ_ONLY_FUNCTIONS`.
    """
    if facts.has_call:
        raise AgeFirewallRejected('procedure_call', 'CALL is not allowed; a query calls only the Cypher functions')
    for name in sorted(facts.function_names):
        # Back-quotes name the same function (`pg_catalog`.`set_config`); a dot left after them is a schema
        bare = name.replace('`', '')
        if '.' in bare:
            raise AgeFirewallRejected(
                'schema_qualified_function',
                f'{bare}() names a schema; a query calls only the Cypher functions',
            )
        if bare in REFUSED_FUNCTIONS or bare.startswith(REFUSED_FUNCTION_PREFIXES):
            raise AgeFirewallRejected(
                'function_refused',
                f'{bare}() runs SQL text or reaches outside the graph; a query calls only the Cypher functions',
            )
        if bare not in READ_ONLY_FUNCTIONS:
            raise AgeFirewallRejected(
                'function_not_allowed',
                f'{bare}() is not one of the Cypher functions a query may call',
            )


def check_semantics_readonly(facts: CypherFacts) -> None:
    """Read-only rule — safe path only. Rejects write clauses; :func:`check_reach` runs on both paths."""
    if facts.write_clauses:
        clauses = ', '.join(sorted(facts.write_clauses))
        raise AgeFirewallRejected(
            'write_clause',
            f'{clauses} not allowed on the read-only path (use the execute path for writes)',
        )
