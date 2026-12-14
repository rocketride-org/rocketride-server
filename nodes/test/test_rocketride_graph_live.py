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

"""Integration tests for rocketride_graph on the graph door, against a real Postgres + Apache AGE.

Runs the node end to end on PG16 + Apache AGE (1.5.0 or 1.6.0, the versions
with their own Cypher rules) through the graph door: the
node's instance hands its hooks a door, and the door's operations run in the
gateway's AGE backend (``ai.egress.doors.graph.GraphBackend``) on a target
whose URL is the test database. The door here is an in-process adapter that
sends the interface's arguments (the doors interface §2) to the
backend and maps its errors to rocketlib's classes, as the doors listener and
the rocketlib client do; the listener, the transport and the client have
tests of their own. Expectations that differ by engine version follow the
version the test database reports. Container:

    docker run -d --name rr-pg-phase2 -p 55433:5432 \
        -e POSTGRES_PASSWORD=rrpass -e POSTGRES_USER=rruser -e POSTGRES_DB=rrtenant \
        rr-age-pin:pg16-age1.5.0-pgvector0.8.0
    # image: apache/age:release_PG16_1.5.0 + pgvector v0.8.0 (see the layer README)

Configuration via environment variables:
    RR_TEST_AGE_DSN     — libpq URL of the AGE test database, for example
                          postgresql://rruser:rrpass@localhost:55433/rrtenant
    RR_REQUIRE_DB_TESTS — when set, a missing or unreachable database, or a
                          missing graph backend, fails instead of skipping

Runs in ``nodes:test``. Skips when RR_TEST_AGE_DSN is not set or the database
is unreachable.

What moved out with the AGE execution: the READ ONLY transaction and the
prepared-statement cleanup after a failed EXECUTE are the backend's own
statements on its own connection, so ``ai/egress/doors/test_graph.py`` proves
them; here the node proves what a user sees of them (a write refused on the
read path, a door that stays usable after failed statements).
"""

from __future__ import annotations

import importlib.util
import os
import sys
import types
import uuid

from pathlib import Path

import pytest
import rocketlib as _real_rocketlib

_REPO = Path(__file__).resolve().parents[2]
_AI_SRC = _REPO / 'packages' / 'ai' / 'src'
_GRAPH_PKG = _AI_SRC / 'ai' / 'common' / 'graph'
_UTILS_DIR = _AI_SRC / 'ai' / 'common' / 'utils'
_NODE_DIR = _REPO / 'nodes' / 'src' / 'nodes' / 'rocketride_graph'

# No default address: a plain nodes:test run must not reach a database the
# developer did not point it at.
TEST_DSN = os.environ.get('RR_TEST_AGE_DSN', '')
GRAPH = 'rr_graph_e2e'

# RR_REQUIRE_DB_TESTS (set by CI once its DB containers are healthy) turns
# every skip in this module into a hard failure: a broken container or missing
# dependency must never let the safety-control tests silently go green.
_DB_TESTS_REQUIRED = bool(os.environ.get('RR_REQUIRE_DB_TESTS'))

if _DB_TESTS_REQUIRED:
    import antlr4  # noqa: F401
    import psycopg2

    from ai.egress.doors import FRAME_PREFIX, decode_message, encode_message
    from ai.egress.doors.backend import DoorMemoryFailure, DoorQueryFailure, DoorRefusal, Target
    from ai.egress.doors.graph import GraphBackend
else:
    psycopg2 = pytest.importorskip('psycopg2')
    pytest.importorskip('antlr4')
    # The gateway's AGE backend, imported before the node's stubs go in
    _graph_backend = pytest.importorskip('ai.egress.doors.graph')
    GraphBackend = _graph_backend.GraphBackend
    from ai.egress.doors import FRAME_PREFIX, decode_message, encode_message
    from ai.egress.doors.backend import DoorMemoryFailure, DoorQueryFailure, DoorRefusal, Target


def _db_reachable() -> bool:
    if not TEST_DSN:
        return False
    try:
        conn = psycopg2.connect(TEST_DSN, connect_timeout=3)
        conn.close()
        return True
    except Exception:
        return False


# Names the variable, never its value: the DSN may carry a password.
_DB_MISSING = (
    'RocketRide AGE test database in RR_TEST_AGE_DSN is not reachable' if TEST_DSN else 'RR_TEST_AGE_DSN is not set'
)

if _DB_TESTS_REQUIRED and not _db_reachable():
    pytest.fail(f'RR_REQUIRE_DB_TESTS is set but: {_DB_MISSING}', pytrace=False)

# Every test drops and recreates the same graph, so one xdist worker runs the
# whole module (nodes:test passes --dist loadgroup).
pytestmark = [
    pytest.mark.skipif(not _db_reachable(), reason=_DB_MISSING),
    pytest.mark.xdist_group('rocketride_graph_live'),
]


def _server_age_version() -> str | None:
    """The AGE version the test database reports, or None when it has no AGE."""
    if not TEST_DSN:
        return None
    try:
        conn = psycopg2.connect(TEST_DSN, connect_timeout=3)
    except Exception:
        return None
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT extversion FROM pg_extension WHERE extname = 'age'")
            row = cur.fetchone()
            return row[0] if row else None
    finally:
        conn.close()


SERVER_AGE_VERSION = _server_age_version()

# The gateway picks its Cypher rules by AGE version; any version without its
# own rules gets the strict 1.5.0 ones.
RULES_VERSION = SERVER_AGE_VERSION if SERVER_AGE_VERSION in ('1.5.0', '1.6.0') else '1.5.0'


def _by_version(expected: dict):
    """The recorded result for the AGE version under test; skip when none is recorded."""
    if SERVER_AGE_VERSION not in expected:
        pytest.skip(f'no recorded AGE behaviour for version {SERVER_AGE_VERSION}')
    return expected[SERVER_AGE_VERSION]


# ---------------------------------------------------------------------------
# rocketlib's door errors, as the node imports them (interface §1.1)
# ---------------------------------------------------------------------------


class _DoorError(RuntimeError):
    """rocketlib ``DoorError``."""


class _DoorRefused(_DoorError):
    """rocketlib ``DoorRefused``: ``args[0]`` is the sentence."""


class _DoorQueryError(_DoorError):
    """rocketlib ``DoorQueryError``, with its ``kind``."""

    def __init__(self, message: str, kind: str = 'query'):
        super().__init__(message)
        self.kind = kind


class _DoorMemoryError(_DoorQueryError):
    """rocketlib ``DoorMemoryError``: the server's memory for door results held the call back."""


class _LiveGraphDoor:
    """``self.graph`` over the gateway's AGE backend, in process.

    Sends the interface's arguments (§2, camelCase) to ``GraphBackend.call``
    and maps its errors as the listener and the rocketlib client do: a
    ``DoorRefusal`` or an argument the backend refuses is ``DoorRefused``, a
    ``DoorMemoryFailure`` is ``DoorMemoryError`` and any other
    ``DoorQueryFailure`` is ``DoorQueryError``, each with its kind. Every scope word
    reaches the one test database; the words the node opened are recorded.
    A reply body is framed and read back as the listener and the client do, so its rows arrive decoded.
    """

    def __init__(self, backend: GraphBackend):
        self._backend = backend
        self.scopes: list = []

    def scope(self, word):
        self.scopes.append(word)
        return self

    def _call(self, op: str, args: dict) -> dict:
        try:
            body, _ = self._backend.call(op, args, None)
        except DoorRefusal as e:
            raise _DoorRefused(str(e)) from None
        except DoorMemoryFailure as e:
            # A DoorQueryFailure too, so it is mapped first: memory pressure is never read as a Cypher error
            raise _DoorMemoryError(str(e), e.kind) from None
        except DoorQueryFailure as e:
            raise _DoorQueryError(str(e), e.kind) from None
        except ValueError as e:
            raise _DoorRefused(str(e)) from None
        # The listener writes each row kept as its JSON (RawJSON) verbatim; the client parses the frame
        return decode_message(encode_message(body)[FRAME_PREFIX.size :])[0]

    def graphs(self):
        return self._call('graphs', {})['graphs']

    def ensure(self, graph):
        return self._call('ensure', {'graph': graph})

    def query(self, cypher, params=None, *, graph='rocketride', read_only=True, max_rows=1000, timeout=30):
        args = {'cypher': cypher, 'params': params, 'graph': graph, 'readOnly': read_only}
        args.update({'maxRows': max_rows, 'timeout': timeout})
        return self._call('query', args)

    def explain(self, cypher, *, graph='rocketride'):
        return self._call('explain', {'cypher': cypher, 'graph': graph})

    def schema(self, graph='rocketride', *, refresh=False):
        return self._call('schema', {'graph': graph, 'refresh': refresh})

    def info(self):
        return self._call('info', {})

    def close(self):
        self._backend.close()


# ---------------------------------------------------------------------------
# The node, loaded from disk against a stubbed engine surface
# ---------------------------------------------------------------------------


class _StubInstanceBase:
    """Stand-in for IInstanceBase: ``settings`` is the call's view, which a test sets as ``_settings``."""

    @property
    def settings(self):
        """The call's settings, as the real IInstanceBase serves them."""
        return self._settings


def _load_from_path(name: str, path: Path, *, is_package: bool = False):
    search = [str(path.parent)] if is_package else None
    spec = importlib.util.spec_from_file_location(name, path, submodule_search_locations=search)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# Modules rr_env loads from the source tree against its stubs. Another test file
# in the same process may already have imported the real ones, bound to the
# engine's Config; the graph package's relative imports would reuse that copy.
_OWN_MODULE_PREFIXES = ('ai.common.graph', 'nodes.rocketride_graph')
_OWN_MODULES = ('ai.common.config_utils', 'ai.common.json_numbers', 'ai.common.tool_args')


def _own_module(name: str) -> bool:
    return name in _OWN_MODULES or any(name == p or name.startswith(p + '.') for p in _OWN_MODULE_PREFIXES)


@pytest.fixture()
def _own_modules_isolated():
    """Hide cached copies of the modules rr_env loads; restore them after the test.

    The test's own copies are dropped at teardown, so later tests in the same
    process never get a module bound to these stubs. The gateway's backend was
    imported with the real modules before any of this, and keeps them.
    """
    saved = {name: module for name, module in sys.modules.items() if _own_module(name)}
    for name in saved:
        del sys.modules[name]
    yield
    for name in [name for name in sys.modules if _own_module(name)]:
        del sys.modules[name]
    sys.modules.update(saved)


@pytest.fixture()
def rr_env(_own_modules_isolated, monkeypatch):
    """Stub the engine surface, load the real graph base and the node."""
    warnings: list[str] = []

    rocketlib = types.ModuleType('rocketlib')
    # A package, as the real one is: the real base's hooks import their own
    # siblings by relative name (rocketlib.filters: ``from .process import``),
    # which resolves through whatever sys.modules holds under 'rocketlib'.
    rocketlib.__path__ = _real_rocketlib.__path__
    # The real base and service lookups: IGlobal.config and _resolved() resolve
    # glb.connConfig through the engine's schema.
    rocketlib.IGlobalBase = _real_rocketlib.IGlobalBase
    rocketlib.getServiceDefinition = _real_rocketlib.getServiceDefinition
    rocketlib.getServiceSchema = _real_rocketlib.getServiceSchema
    rocketlib.IInstanceBase = _StubInstanceBase
    rocketlib.tool_function = lambda **kwargs: lambda f: f
    rocketlib.debug = lambda *a, **kw: None
    rocketlib.error = lambda *a, **kw: None
    rocketlib.monitorUser = lambda *a, **kw: None
    rocketlib.warning = warnings.append
    rocketlib.DoorError = _DoorError
    rocketlib.DoorRefused = _DoorRefused
    rocketlib.DoorQueryError = _DoorQueryError
    rocketlib.DoorMemoryError = _DoorMemoryError
    rocketlib.OPEN_MODE = types.SimpleNamespace(CONFIG=object())
    rocketlib_types = types.ModuleType('rocketlib.types')
    rocketlib_types.IInvokeLLM = types.SimpleNamespace(Ask=lambda **kw: kw)
    rocketlib.types = rocketlib_types
    monkeypatch.setitem(sys.modules, 'rocketlib', rocketlib)
    monkeypatch.setitem(sys.modules, 'rocketlib.types', rocketlib_types)

    ai_pkg = types.ModuleType('ai')
    ai_pkg.__path__ = []
    common_pkg = types.ModuleType('ai.common')
    common_pkg.__path__ = [str(_AI_SRC / 'ai' / 'common')]

    schema = types.ModuleType('ai.common.schema')
    schema.Answer = type('Answer', (), {'setAnswer': lambda self, v: setattr(self, 'value', v)})
    schema.Question = type('Question', (), {})
    schema.QuestionType = types.SimpleNamespace(QUESTION=1)

    table = types.ModuleType('ai.common.table')
    table.Table = types.SimpleNamespace(
        generate_markdown_table=lambda data, headers=None: '\n'.join(' | '.join(map(str, r)) for r in data)
    )

    monkeypatch.setitem(sys.modules, 'ai', ai_pkg)
    monkeypatch.setitem(sys.modules, 'ai.common', common_pkg)
    monkeypatch.setitem(sys.modules, 'ai.common.schema', schema)
    monkeypatch.setitem(sys.modules, 'ai.common.table', table)

    config_utils = _load_from_path('ai.common.config_utils', _UTILS_DIR / 'config_utils.py')
    tool_args = _load_from_path('ai.common.tool_args', _UTILS_DIR / 'tool_args.py')
    utils = types.ModuleType('ai.common.utils')
    utils.parse_bool = config_utils.parse_bool
    utils.config_int = config_utils.config_int
    utils.json_number = _load_from_path('ai.common.json_numbers', _UTILS_DIR / 'json_numbers.py').json_number
    for fn in ('normalize_tool_input', 'require_str', 'require_dict', 'require_int', 'optional_int', 'optional_str'):
        setattr(utils, fn, getattr(tool_args, fn))
    monkeypatch.setitem(sys.modules, 'ai.common.utils', utils)

    # The real graph base package; the node no longer imports the AGE layer
    _load_from_path('ai.common.graph', _GRAPH_PKG / '__init__.py', is_package=True)

    iglobal = _load_from_path('nodes.rocketride_graph.IGlobal', _NODE_DIR / 'IGlobal.py')
    pkg = types.ModuleType('nodes.rocketride_graph')
    pkg.__path__ = [str(_NODE_DIR)]
    pkg.IGlobal = iglobal
    sys.modules['nodes.rocketride_graph'] = pkg
    iinstance = _load_from_path('nodes.rocketride_graph.IInstance', _NODE_DIR / 'IInstance.py')

    return types.SimpleNamespace(iglobal_cls=iglobal.IGlobal, iinstance_cls=iinstance.IInstance, warnings=warnings)


@pytest.fixture()
def age_graph(rr_env):
    """Provision + seed the test graph out-of-band (the node never creates a graph)."""
    conn = psycopg2.connect(TEST_DSN)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute('SET search_path = ag_catalog, "$user", public')
        cur.execute('SELECT 1 FROM ag_graph WHERE name = %s', (GRAPH,))
        if cur.fetchone():
            cur.execute('SELECT drop_graph(%s, true)', (GRAPH,))
        cur.execute('SELECT create_graph(%s)', (GRAPH,))
        cur.execute(
            f"SELECT * FROM cypher('{GRAPH}', $$ "
            "CREATE (a:Person {name:'alice', age: 30})-[:KNOWS {since: 2019}]->(b:Person {name:'bob', age: 25}), "
            "(b)-[:KNOWS {since: 2021}]->(c:Person {name:'carol', age: 41}), "
            "(a)-[:WORKS_AT]->(x:Company {name:'RocketRide'}) "
            '$$) AS (v agtype)'
        )
    yield conn
    with conn.cursor() as cur:
        cur.execute('SET search_path = ag_catalog, "$user", public')
        cur.execute('SELECT drop_graph(%s, true)', (GRAPH,))
    conn.close()


def _node(rr_env, config=None):
    """The node's control and one instance on a door to the test database.

    Each call is a target of its own (a fresh key), so the gateway's schema
    cache never carries one test's graph into the next, which drops and
    recreates it.

    Returns:
        SimpleNamespace: ``glb``, ``inst``, ``door`` and ``settings`` (the call's view).
    """
    glb = rr_env.iglobal_cls()
    merged = {'graph': GRAPH, **(config or {})}
    glb.glb = types.SimpleNamespace(logicalType='rocketride_graph', connConfig=merged)
    glb.beginGlobal()

    target = Target(
        key=f'live-{uuid.uuid4().hex}', kind='org', owner_id='live', org_id='live', dialect='postgresql', url=TEST_DSN
    )
    door = _LiveGraphDoor(GraphBackend(target))

    inst = rr_env.iinstance_cls()
    inst.IGlobal = glb
    inst._settings = glb._resolved()
    inst.graph = door
    return types.SimpleNamespace(glb=glb, inst=inst, door=door, settings=inst._settings)


def _read(node, query: str, **kwargs):
    """The node's read path, on its instance's door."""
    return node.glb._run_query(query, session=node.inst._graph_session(), settings=node.settings, **kwargs)


def _validate(node, query: str):
    """The node's EXPLAIN path, on its instance's door."""
    return node.glb._validate_query(query, session=node.inst._graph_session(), settings=node.settings)


@pytest.fixture()
def node(rr_env, age_graph):
    """A node with the default config on the seeded graph; its door closed after the test."""
    made = _node(rr_env)
    yield made
    made.door.close()


@pytest.fixture()
def writer(rr_env, age_graph):
    """A node with allow_execute on; its door closed after the test."""
    made = _node(rr_env, {'allow_execute': True})
    yield made
    made.door.close()


class TestDoorAndScope:
    def test_the_instance_opens_the_door_with_the_configured_scope(self, rr_env, age_graph):
        made = _node(rr_env)
        try:
            made.inst.get_schema({})
            # The default scope (C4): the word every call carries
            assert made.door.scopes and set(made.door.scopes) == {'@org'}
        finally:
            made.door.close()

    def test_the_door_reports_the_databases_age(self, node):
        assert node.door.info() == {'engine': 'age', 'version': SERVER_AGE_VERSION}

    def test_the_iglobal_holds_no_connection(self, node):
        assert node.glb.scope == '@org'
        for gone in ('client', 'age_version', '_schemas', '_schema_lock', '_conn_lock'):
            assert gone not in vars(node.glb), gone


class TestSchema:
    def test_schema_reflects_through_the_door(self, node):
        schema = node.glb.schema_for(node.settings, session=node.inst._graph_session())
        assert set(schema['nodes']) == {'Person', 'Company'}
        props = dict(schema['nodes']['Person'])
        assert props.get('name') == 'str'
        assert props.get('age') == 'int'
        rel_types = {r['type'] for r in schema['relationships']}
        assert rel_types == {'KNOWS', 'WORKS_AT'}
        knows = next(r for r in schema['relationships'] if r['type'] == 'KNOWS')
        assert knows['start'] == 'Person' and knows['end'] == 'Person'

    def test_missing_graph_fails_the_call_that_names_it(self, rr_env, age_graph):
        made = _node(rr_env, {'graph': 'rr_graph_missing'})
        try:
            with pytest.raises(RuntimeError, match='does not exist'):
                made.glb.schema_for(made.settings, session=made.inst._graph_session())
            # The node never creates a graph
            assert 'rr_graph_missing' not in made.door.graphs()
        finally:
            made.door.close()


class TestNoSessionIdleInTransaction:
    """A transaction-mode pooler pins a server connection to a client inside a
    transaction: between door calls no connection of the database may sit
    'idle in transaction' (C9: one transaction per call).
    """

    @staticmethod
    def _idle_in_transaction(age_graph) -> int:
        with age_graph.cursor() as cur:  # autocommit: a fresh stats snapshot each call
            cur.execute(
                'SELECT count(*) FROM pg_stat_activity '
                "WHERE datname = current_database() AND state LIKE 'idle in transaction%%' AND pid <> pg_backend_pid()"
            )
            return cur.fetchone()[0]

    def test_no_transaction_outlives_any_query_path(self, writer, age_graph):
        _read(writer, 'MATCH (p:Person) RETURN p.name AS name')
        assert self._idle_in_transaction(age_graph) == 0, 'after a read'
        _validate(writer, 'MATCH (p:Person) RETURN p.name AS name')
        assert self._idle_in_transaction(age_graph) == 0, 'after validate'
        writer.inst.execute({'query': "CREATE (d:Person {name: 'erin'}) RETURN d.name AS name"})
        assert self._idle_in_transaction(age_graph) == 0, 'after a write'
        with pytest.raises(_DoorQueryError, match='division by zero'):
            writer.inst.execute({'query': 'RETURN 10 / $z AS q', 'params': {'z': 0}})
        assert self._idle_in_transaction(age_graph) == 0, 'after a failed query'


class TestSafePath:
    def test_read_query_decodes_rows(self, node):
        rows = _read(
            node, 'MATCH (a:Person)-[r:KNOWS]->(b:Person) RETURN a.name AS who, r.since AS since, b ORDER BY r.since'
        )
        assert [r['who'] for r in rows] == ['alice', 'bob']
        assert rows[0]['since'] == 2019
        assert rows[0]['b']['label'] == 'Person'
        assert rows[0]['b']['properties']['name'] == 'bob'

    def test_params_round_trip(self, node):
        rows = _read(node, 'MATCH (p:Person) WHERE p.name = $who RETURN p.age AS age', params={'who': 'carol'})
        assert rows == [{'age': 41}]

    def test_limit_contract_returns_at_most_limit_plus_one(self, node):
        """Three people under a limit of 1: one row, then the empty row the door's ``more`` puts past the limit."""
        rows = _read(node, 'MATCH (p:Person) RETURN p.name AS name ORDER BY p.name', limit=1)
        assert rows == [{'name': 'alice'}, {}]  # limit + 1 => the base detects truncation

    def test_a_full_page_is_not_read_as_cut(self, node):
        """Three people under a limit of 3: the door asked for 3 says it cut nothing."""
        rows = _read(node, 'MATCH (p:Person) RETURN p.name AS name', limit=3)
        assert len(rows) == 3 and {} not in rows

    def test_get_data_flags_a_cut_result(self, node):
        node.inst._buildQueryOnce = lambda *a, **k: {'isValid': True, 'query': 'MATCH (p:Person) RETURN p.name AS name'}
        out = node.inst.get_data({'question': 'everyone', 'limit': 2})
        assert out['valid'] is True and len(out['rows']) == 2 and out['truncated'] is True
        assert {} not in out['rows']

    def test_get_data_reads_a_full_page_as_complete(self, node):
        node.inst._buildQueryOnce = lambda *a, **k: {'isValid': True, 'query': 'MATCH (p:Person) RETURN p.name AS name'}
        out = node.inst.get_data({'question': 'everyone', 'limit': 3})
        assert out['valid'] is True and len(out['rows']) == 3 and out['truncated'] is False

    def test_write_rejected_before_reaching_db(self, node, age_graph):
        with pytest.raises(_DoorQueryError, match='write_clause'):
            _read(node, "CREATE (n:Person {name: 'evil'})")
        assert _raw_cypher(age_graph, "MATCH (p:Person {name: 'evil'}) RETURN count(p)", 'n agtype') == [('0',)]

    def test_unsupported_datetime_rejected(self, node):
        with pytest.raises(_DoorQueryError, match='datetime'):
            _read(node, 'MATCH (n) RETURN datetime()')


class TestExecutePath:
    def test_execute_gated_by_allow_execute(self, node):
        with pytest.raises(ValueError, match='execute tool is disabled'):
            node.inst.execute({'query': 'MATCH (n) RETURN n.name'})

    def test_execute_write_and_read_back(self, writer):
        written = writer.inst.execute({'query': "CREATE (d:Person {name: 'dave', age: 8}) RETURN d.name AS name"})
        assert written['rows'] == [{'name': 'dave'}]
        back = _read(writer, 'MATCH (p:Person) WHERE p.name = $n RETURN p.age AS age', params={'n': 'dave'})
        assert back == [{'age': 8}]

    def test_execute_still_enforces_resource_caps(self, writer):
        with pytest.raises(_DoorQueryError, match='unbounded_var_length'):
            writer.inst.execute({'query': 'MATCH (a)-[*]->(b) RETURN a'})


class TestExecuteParams:
    """Bound $parameters on the execute path: values skip the query text."""

    def test_the_door_stays_usable_after_failed_executes(self, writer):
        # The backend frees a failed EXECUTE's prepared statement (its own tests
        # read pg_prepared_statements); here the door keeps working after three
        for _ in range(3):
            with pytest.raises(_DoorQueryError, match='division by zero'):
                writer.inst.execute({'query': 'RETURN 10 / $z AS q', 'params': {'z': 0}})
        assert writer.inst.execute({'query': 'RETURN 10 / $z AS q', 'params': {'z': 2}})['rows'] == [{'q': 5}]

    def test_row_cap_rolls_back_the_write(self, rr_env, age_graph):
        # The cap is checked before commit: an over-limit write saves nothing,
        # so a retry cannot duplicate it.
        made = _node(rr_env, {'allow_execute': True, 'max_execute_rows': 3})
        try:
            with pytest.raises(_DoorQueryError, match='more than 3 rows') as raised:
                made.inst.execute(
                    {
                        'query': 'UNWIND $rows AS r CREATE (i:Item {id: r.id}) RETURN i.id AS id',
                        'params': {'rows': [{'id': i} for i in range(5)]},
                    }
                )
            assert raised.value.kind == 'overflow'
            assert _read(made, 'MATCH (i:Item) RETURN count(i) AS n') == [{'n': 0}]
        finally:
            made.door.close()

    def test_canary_unwind_merge_with_repeated_keys(self, writer):
        # AGE 1.5.0: MERGE does not see nodes created earlier in the same
        # UNWIND, so a repeated key makes a duplicate. AGE 1.6.0 fixed it.
        writer.inst.execute(
            {'query': 'UNWIND $rows AS r MERGE (:U {id: r.id})', 'params': {'rows': [{'id': 1}, {'id': 1}, {'id': 2}]}}
        )
        nodes = _by_version({'1.5.0': 3, '1.6.0': 2})
        assert _read(writer, 'MATCH (u:U) RETURN count(u) AS n') == [{'n': nodes}]

    def test_bulk_write_with_unwind_params(self, writer):
        # ~1 MB of values: over 50x the query-length cap if pasted inline.
        rows = [{'id': i, 'name': f'item {i}'} for i in range(20_000)]
        writer.inst.execute(
            {'query': 'UNWIND $rows AS r CREATE (:Item {id: r.id, name: r.name})', 'params': {'rows': rows}}
        )
        assert _read(writer, 'MATCH (i:Item) RETURN count(i) AS n') == [{'n': 20_000}]

    def test_value_round_trips_without_escaping(self, writer):
        text = 'quote " apostrophe \' backslash \\ newline \n dollar $rr_cypher$ end'
        written = writer.inst.execute(
            {'query': 'CREATE (n:Note {text: $t}) RETURN n.text AS text', 'params': {'t': text}}
        )
        assert written['rows'] == [{'text': text}]
        assert _read(writer, 'MATCH (n:Note) RETURN n.text AS text') == [{'text': text}]

    def test_sql_key_and_params_from_database_query(self, writer):
        # client.database.query sends {sql, params}.
        out = writer.inst.execute(
            {'sql': 'MATCH (p:Person) WHERE p.name = $who RETURN p.age AS age', 'params': {'who': 'carol'}}
        )
        assert out['rows'] == [{'age': 41}]

    def test_params_size_cap_enforced(self, writer):
        with pytest.raises(_DoorError, match='max_params_bytes'):
            writer.inst.execute({'query': 'CREATE (n:Note {text: $t})', 'params': {'t': 'x' * (9 * 1024 * 1024)}})


def _raw_cypher(conn, body: str, columns: str = 'v agtype') -> list:
    """Run Cypher on the test graph directly, bypassing the door and its translation."""
    with conn.cursor() as cur:
        cur.execute('SET search_path = ag_catalog, "$user", public')
        cur.execute(f"SELECT * FROM cypher('{GRAPH}', $$ {body} $$) AS ({columns})")
        return cur.fetchall() if cur.description else []


class TestAgeDataGaps:
    """AGE shapes that report success while storing or returning wrong data.

    Each gap has a canary that runs the shape on AGE directly and pins what the
    engine stores, per AGE version (when one starts failing, the engine changed
    and its capability cell needs a look), plus tests that the node path,
    through the door, is correct for the version the database reports.
    """

    def test_canary_set_on_merged_relationship(self, rr_env, age_graph):
        returned = _raw_cypher(
            age_graph,
            "MATCH (a:Person {name:'alice'}), (c:Person {name:'carol'}) "
            'MERGE (a)-[r:MENTORS]->(c) SET r.since = 2024 RETURN r.since',
            'since agtype',
        )
        assert returned == [('2024',)]
        stored = _raw_cypher(age_graph, 'MATCH ()-[r:MENTORS]->() RETURN r.since', 'since agtype')
        assert stored == _by_version({'1.5.0': [(None,)], '1.6.0': [('2024',)]})

    def test_canary_set_on_new_end_node_of_path_merge(self, rr_env, age_graph):
        _raw_cypher(age_graph, "MERGE (a:Person {name:'erin'})-[:KNOWS]->(b:Person {name:'fay'}) SET b.age = 7")
        stored = _raw_cypher(age_graph, "MATCH (b:Person {name:'fay'}) RETURN b.age", 'age agtype')
        assert stored == _by_version({'1.5.0': [(None,)], '1.6.0': [('7',)]})

    def test_canary_remove_on_merged_relationship(self, rr_env, age_graph):
        _raw_cypher(
            age_graph,
            "MATCH (a:Person {name:'alice'}), (c:Person {name:'carol'}) "
            'MERGE (a)-[r:MENTORS {since: 2024}]->(c) REMOVE r.since',
        )
        stored = _raw_cypher(age_graph, 'MATCH ()-[r:MENTORS]->() RETURN r.since', 'since agtype')
        assert stored == _by_version({'1.5.0': [('2024',)], '1.6.0': [(None,)]})

    def test_canary_several_writes_to_one_entity_keep_one(self, rr_env, age_graph):
        # Both versions: when one entity receives a write from every row, AGE
        # keeps one of them — for a MERGE-created node and, without any MERGE,
        # for a matched one (standard Cypher keeps the last: 3).
        _raw_cypher(age_graph, 'MERGE (n:U {id: 1}) WITH n UNWIND [1, 2, 3] AS i SET n.c = i')
        assert _raw_cypher(age_graph, 'MATCH (n:U {id: 1}) RETURN n.c', 'c agtype') == [('1',)]
        _raw_cypher(age_graph, "MATCH (p:Person {name:'alice'}) UNWIND [1, 2, 3] AS i SET p.c = i")
        assert _raw_cypher(age_graph, "MATCH (p:Person {name:'alice'}) RETURN p.c", 'c agtype') == [('1',)]

    def test_canary_merge_path_to_a_shared_fixed_key_node_keeps_one_write(self, rr_env, age_graph):
        # Both versions: when the rows' paths already lead to one fixed-key node,
        # MERGE matches that node on every row and AGE keeps one of the writes
        # (standard Cypher keeps both: 2).
        _raw_cypher(
            age_graph,
            "MATCH (a:Person {name:'alice'}), (b:Person {name:'bob'}) "
            "CREATE (a)-[:WORKS_AT]->(c:Company {name:'acme'}), (b)-[:WORKS_AT]->(c)",
        )
        _raw_cypher(
            age_graph,
            "MATCH (p:Person) WHERE p.name IN ['alice', 'bob'] "
            "MERGE (p)-[:WORKS_AT]->(c:Company {name:'acme'}) SET c.n = coalesce(c.n, 0) + 1",
        )
        assert _raw_cypher(age_graph, "MATCH (c:Company {name:'acme'}) RETURN c.n", 'n agtype') == [('1',)]

    def test_canary_merge_with_other_pattern_properties_adds_an_edge(self, rr_env, age_graph):
        # Why the rejection message leads with a separate SET call: MERGE
        # matches on pattern properties, so new values mean a second edge.
        _raw_cypher(
            age_graph, "MATCH (a:Person {name:'alice'}), (b:Person {name:'bob'}) MERGE (a)-[:KNOWS {since: 2020}]->(b)"
        )
        count = _raw_cypher(
            age_graph, "MATCH (:Person {name:'alice'})-[r:KNOWS]->(:Person {name:'bob'}) RETURN count(r)", 'n agtype'
        )
        assert count == [('2',)]

    def test_canary_empty_list_in_filter(self, rr_env, age_graph):
        """An empty-list ``IN`` filter: AGE 1.5.0 and 1.6.0 match every row, AGE 1.8.0 matches none.

        The gateway rewrites ``x IN []`` to ``false``, its openCypher value, on every version, so the
        rewrite stays correct on an AGE that evaluates the filter correctly itself.
        """
        # Run the filter on AGE directly, past the rewrite, so the rows are AGE's own answer
        rows = _raw_cypher(age_graph, 'MATCH (p:Person) WHERE p.name IN [] RETURN p.name', 'name agtype')
        # The fixture holds three people: an affected version returns all of them, a fixed one none
        assert len(rows) == _by_version({'1.5.0': 3, '1.6.0': 3, '1.8.0': 0})

    @pytest.mark.parametrize(
        ('query', 'read_back', 'stored_on_1_6_0'),
        [
            (
                "MATCH (a:Person {name:'alice'}), (c:Person {name:'carol'}) MERGE (a)-[r:MENTORS]->(c) SET r.since = 2024",
                'MATCH ()-[r:MENTORS]->() RETURN r.since',
                [('2024',)],
            ),
            (
                "MERGE (a:Person {name:'erin'})-[:MENTORS]->(b:Person {name:'fay'}) SET b.age = 7",
                "MATCH (:Person {name:'erin'})-[:MENTORS]->(b:Person {name:'fay'}) RETURN b.age",
                [('7',)],
            ),
            (
                "MATCH (a:Person {name:'alice'}), (c:Person {name:'carol'}) "
                'MERGE (a)-[r:MENTORS]->(c) WITH r AS e SET e.since = 2024',
                'MATCH ()-[r:MENTORS]->() RETURN r.since',
                [('2024',)],
            ),
            (
                "MATCH (a:Person {name:'alice'}), (c:Person {name:'carol'}) MERGE (a)-[r:MENTORS]->(c) SET (r).since = 2024",
                'MATCH ()-[r:MENTORS]->() RETURN r.since',
                [('2024',)],
            ),
            (
                "MATCH (a:Person {name:'alice'}), (c:Person {name:'carol'}) "
                'MERGE (a)-[r:MENTORS {since: 2024}]->(c) REMOVE r.since',
                'MATCH ()-[r:MENTORS]->() RETURN r.since',
                [(None,)],
            ),
        ],
    )
    def test_write_after_relationship_merge(self, writer, age_graph, query, read_back, stored_on_1_6_0):
        """1.5.0 rules: rejected before the database. 1.6.0 rules: run and stored."""
        if RULES_VERSION == '1.6.0':
            writer.inst.execute({'query': query})
            assert _raw_cypher(age_graph, read_back, 'v agtype') == stored_on_1_6_0
        else:
            with pytest.raises(_DoorQueryError, match='separate execute call'):
                writer.inst.execute({'query': query})
            assert _raw_cypher(age_graph, 'MATCH ()-[r:MENTORS]->() RETURN count(r)', 'n agtype') == [('0',)]

    def test_set_on_variable_bound_before_merge_is_stored(self, writer):
        writer.inst.execute(
            {
                'query': "MATCH (a:Person {name:'alice'}), (c:Person {name:'carol'}) "
                'MERGE (a)-[r:MENTORS]->(c) SET a.mentor = true'
            }
        )
        assert _read(writer, "MATCH (a:Person {name:'alice'}) RETURN a.mentor AS m") == [{'m': True}]

    def test_canary_set_on_every_node_merge_creates(self, rr_env, age_graph):
        _raw_cypher(
            age_graph,
            "UNWIND [{id: 1, x: 'a'}, {id: 2, x: 'b'}, {id: 3, x: 'c'}] AS row "
            'MERGE (n:U {id: row.id}) SET n.x = row.x',
        )
        stored = _raw_cypher(age_graph, 'MATCH (n:U) RETURN n.id, n.x ORDER BY n.id', 'id agtype, x agtype')
        assert stored == _by_version(
            {
                '1.5.0': [('1', '"a"'), ('2', None), ('3', None)],
                '1.6.0': [('1', '"a"'), ('2', '"b"'), ('3', '"c"')],
            }
        )

    def test_canary_set_on_second_merge(self, rr_env, age_graph):
        _raw_cypher(age_graph, 'MERGE (a:X {id: 1}) MERGE (b:Y {id: 2}) SET a.v = 1, b.v = 1')
        stored = _raw_cypher(age_graph, 'MATCH (a:X), (b:Y) RETURN a.v, b.v', 'a agtype, b agtype')
        assert stored == _by_version({'1.5.0': [('1', None)], '1.6.0': [('1', '1')]})

    def test_canary_delete_on_merged_relationship(self, rr_env, age_graph):
        _raw_cypher(
            age_graph, "MATCH (a:Person {name:'alice'}), (b:Person {name:'carol'}) MERGE (a)-[r:MENTORS]->(b) DELETE r"
        )
        left = _raw_cypher(age_graph, 'MATCH ()-[r:MENTORS]->() RETURN count(r)', 'n agtype')
        assert left == _by_version({'1.5.0': [('1',)], '1.6.0': [('0',)]})

    @pytest.mark.parametrize(
        ('query', 'read_back', 'stored_on_1_6_0'),
        [
            (
                "UNWIND [{id: 1, x: 'a'}, {id: 2, x: 'b'}] AS row MERGE (n:U {id: row.id}) SET n.x = row.x",
                'MATCH (n:U) WITH n ORDER BY n.id RETURN collect(n.x)',
                [('["a", "b"]',)],
            ),
            (
                'MERGE (a:X {id: 1}) MERGE (b:Y {id: 2}) SET b.v = 1',
                'MATCH (b:Y) RETURN b.v',
                [('1',)],
            ),
            (
                "MATCH (a:Person {name:'alice'}), (b:Person {name:'carol'}) MERGE (a)-[r:MENTORS]->(b) DELETE r",
                'MATCH ()-[r:MENTORS]->() RETURN count(r)',
                [('0',)],
            ),
        ],
    )
    def test_write_after_node_merge(self, writer, age_graph, query, read_back, stored_on_1_6_0):
        """1.5.0 rules: rejected before the database. 1.6.0 rules: run and stored."""
        if RULES_VERSION == '1.6.0':
            writer.inst.execute({'query': query})
            assert _raw_cypher(age_graph, read_back, 'v agtype') == stored_on_1_6_0
        else:
            with pytest.raises(_DoorQueryError, match='separate execute call'):
                writer.inst.execute({'query': query})
            # Nothing reached the database. (AGE has no 'WHERE n:Label',
            # so each label is counted on its own.)
            for pattern in ('(n:U)', '(n:X)', '(n:Y)', '()-[n:MENTORS]->()'):
                assert _raw_cypher(age_graph, f'MATCH {pattern} RETURN count(n)', 'n agtype') == [('0',)]

    @pytest.mark.parametrize(
        'query',
        [
            'MERGE (n:U {id: 1}) WITH n UNWIND [1, 2, 3] AS i SET n.x = i',
            'MERGE (n:U {id: 1}) WITH n MATCH (p:Person) SET n.x = p.name',
            'UNWIND [1, 2, 3] AS i MERGE (n:U {id: 1}) SET n.x = coalesce(n.x, 0) + 1',
            "MATCH (p:Person) MERGE (p)-[:WORKS_AT]->(n:U {name: 'acme'}) SET n.x = p.name",
            'UNWIND [1, 2] AS x UNWIND [3, 4] AS y MERGE (n:U {id: x}) SET n.v = y',
            'MATCH (a:Person)-[k:KNOWS]-(b:Person) MERGE (n:U {id: k.id}) SET n.x = coalesce(n.x, 0) + 1',
        ],
    )
    def test_same_merge_entity_written_from_several_rows_rejected_before_db(self, writer, age_graph, query):
        """Rejected on every AGE version: the engine keeps one of the writes."""
        with pytest.raises(_DoorQueryError, match='separate execute call'):
            writer.inst.execute({'query': query})
        assert _raw_cypher(age_graph, 'MATCH (n:U) RETURN count(n)', 'n agtype') == [('0',)]

    def test_bulk_upsert_in_one_call_with_params(self, writer):
        """1.6.0 rules: UNWIND + MERGE + SET stores every row in one call."""
        if RULES_VERSION != '1.6.0':
            pytest.skip('one-call bulk upsert is rejected on the AGE 1.5.0 rules')
        rows = [{'id': i, 'x': f'v{i}'} for i in range(1, 6)]
        writer.inst.execute(
            {'query': 'UNWIND $rows AS row MERGE (n:U {id: row.id}) SET n.x = row.x', 'params': {'rows': rows}}
        )
        assert _read(writer, 'MATCH (n:U) RETURN n.id AS id, n.x AS x ORDER BY n.id') == rows

    def test_bulk_upsert_as_merge_then_separate_set_stores_every_row(self, writer):
        # The form the rejection message recommends: MERGE, then MATCH ... SET.
        rows = [{'id': 1, 'x': 'a'}, {'id': 2, 'x': 'b'}, {'id': 3, 'x': 'c'}]
        writer.inst.execute({'query': 'UNWIND [{id: 1}, {id: 2}, {id: 3}] AS row MERGE (:U {id: row.id})'})
        writer.inst.execute(
            {
                'query': "UNWIND [{id: 1, x: 'a'}, {id: 2, x: 'b'}, {id: 3, x: 'c'}] AS row "
                'MATCH (n:U {id: row.id}) SET n.x = row.x'
            }
        )
        assert _read(writer, 'MATCH (n:U) RETURN n.id AS id, n.x AS x ORDER BY n.id') == rows

    def test_single_node_merge_opening_the_query_keeps_its_set(self, writer):
        writer.inst.execute({'query': 'MERGE (n:U {id: 7}) SET n.x = 1'})
        assert _read(writer, 'MATCH (n:U {id: 7}) RETURN n.x AS x') == [{'x': 1}]

    def test_merge_relationship_properties_in_pattern_are_stored(self, writer):
        writer.inst.execute(
            {
                'query': "MATCH (a:Person {name:'alice'}), (c:Person {name:'carol'}) MERGE (a)-[r:MENTORS {since: 2024}]->(c)"
            }
        )
        assert _read(writer, 'MATCH ()-[r:MENTORS]->() RETURN r.since AS since') == [{'since': 2024}]

    @pytest.mark.parametrize(
        ('where', 'expected'),
        [
            ('p.name IN []', []),
            ('NOT p.name IN []', ['alice', 'bob', 'carol']),
            ("p.name IN [] OR p.name = 'bob'", ['bob']),
            ("p.name IN [] AND p.name = 'bob'", []),
            ('p.name IN [/*none*/]', []),
            ('NOT p.name IN ([])', ['alice', 'bob', 'carol']),
        ],
    )
    def test_empty_list_in_returns_correct_rows(self, node, where, expected):
        rows = _read(node, f'MATCH (p:Person) WHERE {where} RETURN p.name AS name ORDER BY p.name')
        assert [r['name'] for r in rows] == expected

    def test_rewritten_parameter_query_runs(self, node):
        # '$who IN []' is rewritten to 'false'; the supplied $who is still bound.
        assert _read(node, 'MATCH (p:Person) WHERE $who IN [] RETURN p.name AS name', params={'who': 'bob'}) == []

    def test_empty_list_in_projection(self, node):
        assert _read(node, 'RETURN 1 IN [] AS hit') == [{'hit': False}]


class TestValidateQuery:
    def test_valid_query_passes(self, node):
        ok, err = _validate(node, 'MATCH (p:Person) RETURN p.name')
        assert ok, err

    def test_syntax_error_reported_for_repair_loop(self, node):
        ok, err = _validate(node, 'MATCHX (p RETURN p')
        assert not ok
        assert 'syntax error' in err

    def test_firewall_rejection_reported(self, node):
        ok, err = _validate(node, 'MATCH (a)-[*]->(b) RETURN a')
        assert not ok
        assert 'unbounded_var_length' in err

    def test_validate_does_not_execute(self, node):
        before = _read(node, 'MATCH (p:Person) RETURN count(p) AS n')[0]['n']
        # EXPLAIN of a read; graph must be unchanged afterwards.
        ok, _ = _validate(node, 'MATCH (p:Person) RETURN p.name')
        assert ok
        after = _read(node, 'MATCH (p:Person) RETURN count(p) AS n')[0]['n']
        assert before == after


class TestInstanceTools:
    def test_dialect_and_schema_tools(self, node):
        assert node.inst.dialect({}) == {'dialect': 'age'}
        schema = node.inst.get_schema({})
        assert 'Person' in schema['labels']
        assert {r['type'] for r in schema['relationships']} == {'KNOWS', 'WORKS_AT'}


class TestReadQueryTool:
    """The read_query tool end to end: refuses writes, keeps path direction, flags a cut."""

    @pytest.mark.parametrize(
        'query', ["CREATE (n:Person {name: 'mallory'}) RETURN n", "MERGE (n:Person {name: 'mallory'}) RETURN n"]
    )
    def test_a_write_is_refused_and_the_graph_is_unchanged(self, writer, query):
        # Even with direct execution allowed, read_query only reads.
        count = 'MATCH (p:Person) RETURN count(p) AS n'
        before = _read(writer, count)[0]['n']
        out = writer.inst.read_query({'query': query})
        assert out['valid'] is False and out['rows'] == [] and out['nodes'] == []
        assert _read(writer, count)[0]['n'] == before

    def test_a_path_keeps_traversal_order_and_relationship_direction(self, node):
        out = node.inst.read_query({'query': "MATCH p = (c:Person {name: 'carol'})<-[:KNOWS]-(b:Person) RETURN p"})
        assert out['valid'] is True, out
        path = out['rows'][0]['p']
        assert path['kind'] == 'path'
        names = {n['id']: n['properties']['name'] for n in out['nodes']}
        assert [names[i] for i in path['nodes']] == ['carol', 'bob']
        (rel,) = out['relationships']
        assert (rel['start'], rel['end']) == (path['nodes'][1], path['nodes'][0])
        assert all(isinstance(i, str) for i in [*names, rel['id'], rel['start'], rel['end']])

    def test_a_cut_at_the_row_limit_is_flagged(self, node):
        out = node.inst.read_query({'query': 'MATCH (p:Person) RETURN p', 'limit': 1})
        assert out['valid'] is True, out
        assert len(out['rows']) == 1 and len(out['nodes']) == 1
        assert out['truncated'] is True and out['truncated_by'] == 'rows'
