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

"""Tests for the Neo4J graph node.

The node derives from ``ai.common.graph``, so the real base classes are loaded
from disk with ``rocketlib`` and the ``neo4j`` driver stubbed, mirroring
``test_graph_falkordb.py``.
"""

from __future__ import annotations

import importlib.util
import ssl
import sys
import threading
import types

from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Iterator

import pytest
import rocketlib as _real_rocketlib
from rocketlib.testing.credentials import StandInServer

from ._operator_ca import common_names, private_ca

_REPO = Path(__file__).resolve().parents[2]
_GRAPH_PKG = _REPO / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'graph'
_UTILS_DIR = _REPO / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'utils'
_CONFIG_UTILS = _UTILS_DIR / 'config_utils.py'
_TOOL_ARGS = _UTILS_DIR / 'tool_args.py'
_EGRESS_CHAT = _REPO / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'egress_chat.py'
_NODE_DIR = _REPO / 'nodes' / 'src' / 'nodes' / 'graph_neo4j'


class _StubNeo4jError(Exception):
    def __init__(self, message=''):
        super().__init__(message)
        self.message = message


class _StubServiceUnavailable(_StubNeo4jError):
    pass


class _StubAuthError(_StubNeo4jError):
    pass


class _StubBase:
    """Stand-in for IInstanceBase / IGlobalBase — the engine supplies the real one."""

    def __init__(self, *args, **kwargs):
        pass

    @property
    def settings(self):
        """The call's settings, as the real IInstanceBase serves them; a test sets ``_settings``."""
        return self._settings


class _StubTable:
    @staticmethod
    def generate_markdown_table(data, headers=None):
        return '\n'.join([' | '.join(map(str, row)) for row in data])


def _install_stubs() -> None:
    rocketlib = types.ModuleType('rocketlib')
    rocketlib.IInstanceBase = _StubBase
    # The real base and service lookups: IGlobal.config resolves glb.connConfig
    # through the engine's schema, and the graph base's converted/unconverted
    # split reads the real definition.
    rocketlib.IGlobalBase = _real_rocketlib.IGlobalBase
    rocketlib.getServiceDefinition = _real_rocketlib.getServiceDefinition
    rocketlib.getServiceSchema = _real_rocketlib.getServiceSchema
    rocketlib.tool_function = lambda **kwargs: lambda f: f
    rocketlib.debug = lambda *a, **kw: None
    rocketlib.error = lambda *a, **kw: None
    rocketlib.monitorUser = lambda *a, **kw: None
    rocketlib.warning = lambda *a, **kw: None
    rocketlib_types = types.ModuleType('rocketlib.types')
    rocketlib_types.IInvokeLLM = types.SimpleNamespace(Ask=lambda **kw: kw)
    rocketlib.types = rocketlib_types

    ai_pkg = types.ModuleType('ai')
    ai_pkg.__path__ = []
    common_pkg = types.ModuleType('ai.common')
    common_pkg.__path__ = []

    schema = types.ModuleType('ai.common.schema')
    schema.Answer = type('Answer', (), {'setAnswer': lambda self, v: setattr(self, 'value', v)})
    schema.Question = type('Question', (), {})
    schema.QuestionType = types.SimpleNamespace(QUESTION=1, DIALECT=2, EXECUTE=3)

    table = types.ModuleType('ai.common.table')
    table.Table = _StubTable

    # The graph base still imports Config for UNCONVERTED drivers (Step 2 item 5
    # deletes it); this node is converted, so nothing here ever calls it.
    config = types.ModuleType('ai.common.config')
    config.Config = None

    config_utils = _load_from_path('ai.common.config_utils', _CONFIG_UTILS)
    utils = types.ModuleType('ai.common.utils')
    utils.parse_bool = config_utils.parse_bool
    utils.config_int = config_utils.config_int
    utils.json_number = _load_from_path('ai.common.json_numbers', _UTILS_DIR / 'json_numbers.py').json_number
    _load_from_path('ai.common.utils.open_tool', _UTILS_DIR / 'open_tool.py')
    utils.refuse_login = _load_from_path('ai.common.address_login', _UTILS_DIR / 'address_login.py').refuse_login

    neo4j = types.ModuleType('neo4j')
    neo4j.READ_ACCESS = 'READ'
    neo4j.Record = object
    neo4j.Query = lambda q, timeout=None: q
    neo4j.bearer_auth = lambda token: ('bearer', token)
    neo4j.GraphDatabase = types.SimpleNamespace(driver=lambda *a, **kw: None)
    neo4j.graph = types.SimpleNamespace(Node=object, Relationship=object)
    neo4j_exceptions = types.ModuleType('neo4j.exceptions')
    neo4j_exceptions.Neo4jError = _StubNeo4jError
    neo4j_exceptions.ServiceUnavailable = _StubServiceUnavailable
    neo4j_exceptions.AuthError = _StubAuthError
    neo4j.exceptions = neo4j_exceptions

    sys.modules.update(
        {
            'rocketlib': rocketlib,
            'rocketlib.types': rocketlib_types,
            'ai': ai_pkg,
            'ai.common': common_pkg,
            'ai.common.schema': schema,
            'ai.common.table': table,
            'ai.common.config': config,
            'ai.common.utils': utils,
            'neo4j': neo4j,
            'neo4j.exceptions': neo4j_exceptions,
        }
    )

    tool_args = _load_from_path('ai.common.tool_args', _TOOL_ARGS)
    for _fn in ('normalize_tool_input', 'require_str', 'require_dict', 'require_int', 'optional_int', 'optional_str'):
        setattr(utils, _fn, getattr(tool_args, _fn))

    # The real provider-message sanitizer: the node passes driver error text through it, and
    # it needs nothing beyond the standard library, so it loads from disk under the stub package.
    _load_from_path('ai.common.egress_chat', _EGRESS_CHAT)


@contextmanager
def _scoped_stubs() -> Iterator[None]:
    # The whole module map, not only the stubbed names: what loads inside the window (ai.common.tool_args,
    # ai.common.graph, ai.common.config_utils, nodes.graph_neo4j.*) is built against the stubs, so it leaves with them
    # and every later test of the worker sees the real modules
    saved = dict(sys.modules)
    _install_stubs()
    try:
        yield
    finally:
        for name in [name for name in sys.modules if name not in saved]:
            del sys.modules[name]
        for name, module in saved.items():
            if sys.modules.get(name) is not module:
                sys.modules[name] = module


def _load_from_path(name: str, path: Path, *, is_package: bool = False):
    search = [str(path.parent)] if is_package else None
    spec = importlib.util.spec_from_file_location(name, path, submodule_search_locations=search)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _load_node():
    with _scoped_stubs():
        _load_from_path('ai.common.graph', _GRAPH_PKG / '__init__.py', is_package=True)
        iglobal = _load_from_path('nodes.graph_neo4j.IGlobal', _NODE_DIR / 'IGlobal.py')
        pkg = types.ModuleType('nodes.graph_neo4j')
        pkg.__path__ = [str(_NODE_DIR)]
        pkg.IGlobal = iglobal
        sys.modules['nodes.graph_neo4j'] = pkg
        iinstance = _load_from_path('nodes.graph_neo4j.IInstance', _NODE_DIR / 'IInstance.py')
        # Taken inside the window: after it, the name holds the real module again
        return iglobal, iinstance, sys.modules['ai.common.graph']


# The test's own copies, kept alive by these names once the window has put the real modules back
_glb_mod, mod, graph_base = _load_node()


# ---------------------------------------------------------------------------
# Fakes: Bolt driver / session / result
# ---------------------------------------------------------------------------


class _FakeCounters:
    _ATTRS = (
        'nodes_created',
        'nodes_deleted',
        'relationships_created',
        'relationships_deleted',
        'properties_set',
        'labels_added',
        'labels_removed',
    )

    def __init__(self, **kw):
        for a in self._ATTRS:
            setattr(self, a, kw.get(a, 0))


class _FakeRecord:
    def __init__(self, data):
        self._data = data

    def keys(self):
        return list(self._data.keys())

    def __getitem__(self, key):
        return self._data[key]


class _FakeResult:
    def __init__(self, records=None, counters=None, raise_error=None):
        self._records = [_FakeRecord(r) for r in (records or [])]
        self._counters = counters or _FakeCounters()
        self._raise = raise_error

    def __iter__(self):
        if self._raise:
            raise self._raise
        return iter(self._records)

    def consume(self):
        if self._raise:
            raise self._raise
        return types.SimpleNamespace(counters=self._counters)


class _FakeSession:
    def __init__(self, driver):
        self._driver = driver

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def run(self, query, params=None):
        self._driver.calls.append((str(query), params))
        if self._driver.raise_error:
            raise self._driver.raise_error
        return self._driver.result

    def begin_transaction(self, timeout=None):
        self._driver.tx_events.append('begin')
        self._driver.tx_timeouts.append(timeout)
        return _FakeTransaction(self._driver)


class _FakeTransaction:
    """Like neo4j.Transaction: leaving the block commits, an exception rolls back."""

    def __init__(self, driver):
        self._driver = driver

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *a):
        self._driver.tx_events.append('rollback' if exc_type else 'commit')
        return False

    def run(self, query, params=None):
        self._driver.calls.append((str(query), params))
        if self._driver.raise_error:
            raise self._driver.raise_error
        return self._driver.result


class _FakeDriver:
    def __init__(self, result=None, raise_error=None):
        self.result = result or _FakeResult()
        self.raise_error = raise_error
        self.calls = []
        self.session_kwargs = []
        self.tx_events = []
        self.tx_timeouts = []

    def session(self, **kwargs):
        self.session_kwargs.append(kwargs)
        return _FakeSession(self)

    def verify_connectivity(self):
        pass

    def close(self):
        pass


class _FakeGlobal(_glb_mod.IGlobal):
    """The real Neo4J IGlobal with a fake Bolt driver: the driver, the schema and the execute gate, nothing a call decides.

    The raw-path tests run with execute allowed; the gate tests turn it off.
    """

    def __init__(self, driver, *, database='neo4j', allow_execute=True):
        self.driver = driver
        self.database = database
        self.allow_execute = allow_execute
        self.graph_schema = {'nodes': {}, 'relationships': []}


def _settings(**overrides):
    """One call's settings: the node's params at their schema defaults, overridden per test."""
    settings = {'db_description': '', 'max_attempts': 5}
    settings.update(overrides)
    return settings


def _instance(global_state, **settings):
    inst = mod.IInstance()
    inst.IGlobal = global_state
    # A call's settings carry the control's config too: allow_execute is the control's value
    inst._settings = _settings(allow_execute=global_state.allow_execute, **settings)
    return inst


# ---------------------------------------------------------------------------
# _run_query: read-only gate, READ access, limit/truncation
# ---------------------------------------------------------------------------


def test_run_query_refuses_write_cypher():
    glb = _FakeGlobal(_FakeDriver())
    with pytest.raises(ValueError):
        glb._run_query('MATCH (n) DELETE n', settings=_settings())
    # The unsafe query must never reach the driver.
    assert glb.driver.calls == []


def test_run_query_refuses_an_apoc_write():
    glb = _FakeGlobal(_FakeDriver())
    with pytest.raises(ValueError, match='unsafe'):
        glb._run_query("CALL apoc.cypher.runWrite('MATCH (n) DETACH DELETE n', {})", settings=_settings())
    assert glb.driver.calls == []


def test_run_query_runs_a_procedure_the_operator_listed():
    """extra_read_procedures comes from the node's config, so a listed procedure reaches the driver."""
    glb = _FakeGlobal(_FakeDriver())
    query = "CALL gds.pageRank.stream('g')"
    glb._run_query(query, settings=_settings(extra_read_procedures=['gds.pageRank.stream']))
    assert glb.driver.calls == [(query, {})]


def test_run_query_uses_read_access_mode():
    driver = _FakeDriver(_FakeResult(records=[{'name': 'Alice'}]))
    glb = _FakeGlobal(driver)
    rows = glb._run_query('MATCH (n) RETURN n.name AS name', settings=_settings())
    assert rows == [{'name': 'Alice'}]
    assert driver.session_kwargs[0].get('default_access_mode') == 'READ'


def test_run_query_returns_one_past_limit_for_truncation():
    records = [{'n': i} for i in range(10)]
    glb = _FakeGlobal(_FakeDriver(_FakeResult(records=records)))
    rows = glb._run_query('MATCH (n) RETURN n', limit=3, settings=_settings())
    # limit+1 rows so the caller can detect truncation.
    assert len(rows) == 4


def test_run_query_without_limit_falls_back_to_read_row_cap():
    records = [{'n': i} for i in range(10)]
    glb = _FakeGlobal(_FakeDriver(_FakeResult(records=records)))
    settings = _settings(max_execute_rows=4)
    # The pipeline `questions` lane calls with no limit; it must not stream
    # the whole result set into worker memory.
    assert len(glb._run_query('MATCH (n) RETURN n', settings=settings)) == 4


def test_run_query_clamps_limit_to_read_row_cap():
    records = [{'n': i} for i in range(10)]
    glb = _FakeGlobal(_FakeDriver(_FakeResult(records=records)))
    settings = _settings(max_execute_rows=2)
    # A caller limit above the cap cannot lift it: cap+1 rows at most.
    assert len(glb._run_query('MATCH (n) RETURN n', limit=9, settings=settings)) == 3


# ---------------------------------------------------------------------------
# _run_query_raw: EXECUTE path, affected_rows counted unconditionally
# ---------------------------------------------------------------------------


def test_affected_rows_counted_even_when_write_returns_rows():
    # CREATE (n) RETURN n writes AND returns a row — affected_rows must not be 0.
    result = _FakeResult(records=[{'n': 'Alice'}], counters=_FakeCounters(nodes_created=1, properties_set=1))
    glb = _FakeGlobal(_FakeDriver(result))
    out = glb._run_query_raw('CREATE (n:Person {name: "Alice"}) RETURN n', settings=_settings())
    assert out['rows']
    assert out['affected_rows'] == 2  # would have been 0 before the fix


def test_execute_raw_commits_in_an_explicit_transaction():
    driver = _FakeDriver(_FakeResult(records=[{'n': 1}]))
    out = _FakeGlobal(driver)._run_query_raw('CREATE (n:Item) RETURN 1 AS n', settings=_settings())
    assert out['rows'] == [{'n': 1}]
    assert driver.tx_events == ['begin', 'commit']
    assert driver.tx_timeouts == [_glb_mod.IGlobal.QUERY_TIMEOUT]


def test_execute_raw_rolls_back_over_max_execute_rows():
    driver = _FakeDriver(_FakeResult(records=[{'n': i} for i in range(10)]))
    glb = _FakeGlobal(driver)
    settings = _settings(max_execute_rows=3)
    with pytest.raises(ValueError, match='max_execute_rows'):
        glb._run_query_raw('UNWIND range(1, 10) AS i CREATE (n:Item {id: i}) RETURN n.id', settings=settings)
    # Nothing is saved, so a caller that retries after the error cannot duplicate the write.
    assert driver.tx_events == ['begin', 'rollback']


def test_a_lowered_execute_row_cap_is_read_from_the_stored_config():
    """The node declares max_execute_rows: a stored cap resolves, and the execute and read paths obey it."""
    from rocketlib.config import resolveConfig

    # Resolve a stored cap below the default through the node's real schema; an undeclared key is refused here
    schema = _real_rocketlib.getServiceSchema('rocketride.graph_neo4j')
    lowered = resolveConfig(schema, {'max_execute_rows': 3})

    # The execute path reads that cap: the fourth row fails the call, and the write is rolled back
    driver = _FakeDriver(_FakeResult(records=[{'n': i} for i in range(10)]))
    glb = _FakeGlobal(driver)
    with pytest.raises(ValueError, match='max_execute_rows=3'):
        glb._run_query_raw('UNWIND range(1, 10) AS i CREATE (n:Item {id: i}) RETURN n.id', settings=lowered)
    assert driver.tx_events == ['begin', 'rollback']

    # The node has no read cap of its own, so generated reads stop at the same number
    assert glb.read_row_cap(lowered) == 3

    # Left unset, the cap is the default every graph node shares
    assert glb.read_row_cap(resolveConfig(schema, {})) == graph_base.DEFAULT_MAX_EXECUTE_ROWS


def test_execute_raw_rolls_back_when_the_driver_raises():
    driver = _FakeDriver(raise_error=_StubNeo4jError('boom'))
    with pytest.raises(_StubNeo4jError, match='boom'):
        _FakeGlobal(driver)._run_query_raw('CREATE (:Item)', settings=_settings())
    assert driver.tx_events == ['begin', 'rollback']


def test_execute_raw_binds_params():
    driver = _FakeDriver(_FakeResult())
    rows = [{'id': 1}, {'id': 2}]
    query = 'UNWIND $rows AS row MERGE (:Item {id: row.id})'
    _FakeGlobal(driver)._run_query_raw(query, params={'rows': rows}, settings=_settings())
    assert driver.calls == [(query, {'rows': rows})]


@pytest.mark.parametrize(
    'query',
    [
        'CALL { CREATE (:Item) } IN TRANSACTIONS',
        'UNWIND $rows AS row CALL (row) { MERGE (:Item {id: row.id}) } in transactions of 500 rows',
        'CALL { CREATE (:Item) }\n  IN 4 CONCURRENT TRANSACTIONS OF 100 ROWS',
        'CALL { CREATE (:Item) } IN CONCURRENT TRANSACTIONS',
        'CALL { CREATE (:Item) } /* batched */ IN TRANSACTIONS',
        'CALL { CREATE (:Item) } IN/*c*/TRANSACTIONS',
        'USING PERIODIC COMMIT 500 LOAD CSV FROM "file:///items.csv" AS row CREATE (:Item)',
    ],
)
def test_execute_raw_runs_batched_statements_in_auto_commit(query):
    # Neo4j refuses these inside an explicit transaction.
    driver = _FakeDriver(_FakeResult())
    _FakeGlobal(driver)._run_query_raw(query, settings=_settings())
    assert driver.tx_events == []
    assert driver.calls == [(query, {})]


@pytest.mark.parametrize(
    'query',
    [
        'CREATE (n:Note {text: "CALL { } IN TRANSACTIONS"})',
        '// CALL { CREATE (:Item) } IN TRANSACTIONS\nCREATE (:Item)',
        'WITH [1] AS transactions MATCH (n) WHERE n.id IN transactions RETURN n',
    ],
)
def test_execute_raw_keeps_other_statements_in_a_transaction(query):
    # The batching keywords only count as live Cypher, not in a string, a comment or a variable name.
    driver = _FakeDriver(_FakeResult())
    _FakeGlobal(driver)._run_query_raw(query, settings=_settings())
    assert driver.tx_events == ['begin', 'commit']


# ---------------------------------------------------------------------------
# _validate_query: EXPLAIN
# ---------------------------------------------------------------------------


def test_validate_query_runs_explain():
    driver = _FakeDriver(_FakeResult())
    ok, err = _FakeGlobal(driver)._validate_query('MATCH (n) RETURN n', settings=_settings())
    assert ok is True and err == ''
    assert driver.calls[0][0].startswith('EXPLAIN ')


def test_validate_query_reports_error():
    driver = _FakeDriver(raise_error=_StubNeo4jError('syntax error'))
    ok, err = _FakeGlobal(driver)._validate_query('MATCH (n RETURN n', settings=_settings())
    assert ok is False and 'syntax error' in err


# ---------------------------------------------------------------------------
# Tool surface: dialect, get_cypher alias, get_schema label filter
# ---------------------------------------------------------------------------


def test_dialect_reports_neo4j():
    inst = _instance(_FakeGlobal(_FakeDriver()))
    assert inst.dialect({}) == {'dialect': 'neo4j'}


def test_execute_tool_passes_params_to_the_driver():
    driver = _FakeDriver(_FakeResult())
    glb = _FakeGlobal(driver, allow_execute=True)
    _instance(glb).execute({'query': 'CREATE (n:Person {name: $name})', 'params': {'name': 'Ada'}})
    assert driver.calls == [('CREATE (n:Person {name: $name})', {'name': 'Ada'})]


def test_execute_tool_schema_offers_params():
    inst = _instance(_FakeGlobal(_FakeDriver()))
    assert 'params' in inst._execute_input_schema()['properties']


def test_get_cypher_is_alias_for_get_query():
    inst = _instance(_FakeGlobal(_FakeDriver()))
    seen = {}

    def _fake_get_query(args):
        seen['args'] = args
        return {'query': 'MATCH (n) RETURN n', 'valid': True}

    inst.get_query = _fake_get_query
    out = inst.get_cypher({'question': 'all nodes'})
    # The old tool returned the statement under `cypher`; keep that key working
    # for agents written against it, without dropping get_query's `query`.
    assert out == {'query': 'MATCH (n) RETURN n', 'cypher': 'MATCH (n) RETURN n', 'valid': True}
    assert seen['args'] == {'question': 'all nodes'}


def test_get_cypher_passes_through_non_query_replies():
    inst = _instance(_FakeGlobal(_FakeDriver()))
    # The not-a-graph-question path has no `query` key, so there is nothing to
    # mirror and no empty `cypher` should be invented.
    inst.get_query = lambda args: {'answer': 'I am a teapot', 'valid': False}
    assert inst.get_cypher({'question': 'hi'}) == {'answer': 'I am a teapot', 'valid': False}


def test_get_schema_filters_by_label():
    glb = _FakeGlobal(_FakeDriver())
    glb.graph_schema = {
        'nodes': {'Person': [('name', 'STRING')], 'City': [('name', 'STRING')]},
        'relationships': [{'type': 'LIVES_IN', 'start': 'Person', 'end': 'City'}],
    }
    out = _instance(glb).get_schema({'label': 'Person'})
    assert out['labels'] == ['Person']
    assert 'City' not in out['nodes']
    assert out['database'] == 'neo4j'


def test_a_strict_reflection_raises_on_a_timeout_instead_of_falling_back_to_bare_names():
    err = _StubNeo4jError('The transaction has been terminated (timeout)')
    err.code = 'Neo.ClientError.Transaction.TransactionTimedOut'
    failing = ['nodeTypeProperties']

    def run(query):
        if any(name in query for name in failing):
            raise err
        return [{'label': 'Person', 'relationshipType': 'WORKS_AT'}]

    session = types.SimpleNamespace(run=run)
    glb = _FakeGlobal(types.SimpleNamespace(session=lambda **kw: nullcontext(session)))
    glb._refresh_lock = threading.Lock()
    assert glb._reflect_schema()['nodes'] == {'Person': []}
    for failing[0] in ('nodeTypeProperties', 'visualization'):
        with pytest.raises(_StubNeo4jError, match='timeout'):
            glb.refresh_schema({})
        assert glb.graph_schema == {'nodes': {}, 'relationships': []}
    err.code = 'Neo.ClientError.Procedure.ProcedureNotFound'
    assert glb.refresh_schema({})['relationships'] == [{'type': 'WORKS_AT', 'start': '', 'end': ''}]


def test_get_schema_unknown_label_returns_error():
    glb = _FakeGlobal(_FakeDriver())
    glb.graph_schema = {'nodes': {'Person': []}, 'relationships': []}
    out = _instance(glb).get_schema({'label': 'Ghost'})
    assert 'error' in out


def test_get_schema_unwraps_input_envelope():
    glb = _FakeGlobal(_FakeDriver())
    glb.graph_schema = {'nodes': {'Person': [('name', 'STRING')]}, 'relationships': []}
    out = _instance(glb).get_schema({'input': {'label': 'Person'}})
    assert out['labels'] == ['Person']


# ---------------------------------------------------------------------------
# get_data: limit clamped, truncation honest
# ---------------------------------------------------------------------------


def test_get_data_enforces_limit_and_flags_truncation():
    glb = _FakeGlobal(_FakeDriver(_FakeResult(records=[{'n': i} for i in range(10)])))
    inst = _instance(glb)
    inst.get_query = lambda args: {'query': 'MATCH (n) RETURN n', 'valid': True}
    out = inst.get_data({'question': 'all nodes', 'limit': 3})
    assert out['valid'] is True
    assert len(out['rows']) == 3
    assert out['truncated'] is True


# ---------------------------------------------------------------------------
# The execute gate is the control's: every call gets it, no call can change it
# ---------------------------------------------------------------------------


def test_the_execute_gate_is_the_controls_for_every_call():
    """A control that allows execute serves every call; one that does not refuses every call."""
    driver = _FakeDriver(_FakeResult())
    allowed = _FakeGlobal(driver, allow_execute=True)
    closed = _FakeGlobal(driver, allow_execute=False)

    _instance(allowed).execute({'query': 'CREATE (n:Item)'})
    _instance(allowed).execute({'query': 'CREATE (n:Item)'})
    with pytest.raises(ValueError, match='allow_execute'):
        _instance(closed).execute({'query': 'CREATE (n:Item)'})

    assert driver.calls == [('CREATE (n:Item)', {}), ('CREATE (n:Item)', {})]


def test_a_call_cannot_turn_execute_on():
    """The control's config says no: a call's settings that say allow_execute=true reach no database."""
    driver = _FakeDriver(_FakeResult())
    inst = _instance(_FakeGlobal(driver, allow_execute=False))
    # A call's settings that say otherwise
    inst._settings['allow_execute'] = True

    with pytest.raises(ValueError, match='allow_execute'):
        inst.execute({'query': 'CREATE (n:Item)'})

    # The QuestionType.EXECUTE lane path is refused the same way: the failure is logged, nothing is written
    written = []
    inst.instance = types.SimpleNamespace(writeText=written.append, writeTable=written.append)
    inst._answerExecute('MATCH (n) DETACH DELETE n', ['text', 'table'])

    assert driver.calls == [] and driver.tx_events == [] and written == []


def test_the_base_execute_path_refuses_when_the_control_says_off_whatever_the_call_sends(monkeypatch):
    """The shared graph base's own check (``allow_execute(self.settings)``) refuses, before any hook runs.

    The control's config says off and the call's params say on. The engine's overlay refuses the
    call's value (the gate is no param), so the call's settings are the control's and the base
    refuses through its own path: ``_run_query_raw`` (which holds the node's second check) is a
    recorder here and is never reached.
    """
    from rocketlib.config import ConfigError

    from .framework.controls import resolved_config

    control = resolved_config('rocketride.graph_neo4j', {'allow_execute': False})
    with pytest.raises(ConfigError):
        control.overlay({'allow_execute': True})

    raw = []
    glb = _FakeGlobal(_FakeDriver(_FakeResult()), allow_execute=False)
    glb._run_query_raw = lambda query, **kw: raw.append(query) or {'rows': [], 'affected_rows': 0}
    inst = mod.IInstance()
    inst.IGlobal = glb
    # The call's settings as the engine serves them: the control's config with no param of the call
    inst._settings = control.overlay({})

    # The execute tool: the base's check at the top of execute()
    with pytest.raises(ValueError, match='execute tool is disabled'):
        inst.execute({'query': 'CREATE (n:Item)'})

    # The QuestionType.EXECUTE lane: the base's check at the top of _answerExecute()
    warnings = []
    monkeypatch.setitem(mod.IInstance._answerExecute.__globals__, 'warning', warnings.append)
    inst.instance = types.SimpleNamespace(writeText=raw.append, writeTable=raw.append)
    inst._answerExecute('MATCH (n) DETACH DELETE n', ['text', 'table'])

    assert raw == []
    assert len(warnings) == 1 and 'QuestionType.EXECUTE is disabled' in warnings[0]


def test_allow_execute_is_the_controls_config(monkeypatch):
    """The control's config holds allow_execute (it is no longer a param), a call cannot send it, and beginGlobal reads it."""
    from rocketlib.config import ConfigError

    from .framework.controls import control_config, resolved_config

    assert control_config('rocketride.graph_neo4j', {'allow_execute': True}).allow_execute is True
    with pytest.raises(ConfigError):
        resolved_config('rocketride.graph_neo4j').overlay({'allow_execute': True})

    started = []
    monkeypatch.setattr(graph_base.GraphGlobalBase, 'beginGlobal', lambda self: started.append(self))
    glb = _begin({'allow_execute': True})
    assert glb.allow_execute is True
    # The gate is read, then the base opens the driver and reflects the schema as before
    assert started == [glb]


def test_execute_is_off_unless_the_config_turns_it_on(monkeypatch):
    """Only an explicit true turns raw Cypher on; a config without the key, or one that gives None, keeps it off."""
    monkeypatch.setattr(graph_base.GraphGlobalBase, 'beginGlobal', lambda self: None)
    assert _begin({}).allow_execute is False
    assert _begin({'allow_execute': None}).allow_execute is False
    assert _begin({'allow_execute': False}).allow_execute is False

    # A config view that hands back None, as one the schema's default never filled would
    class _NoneGate:
        def __init__(self, view):
            self._view = view

        def __getattr__(self, name):
            return None if name == 'allow_execute' else getattr(self._view, name)

        def __getitem__(self, key):
            return None if key == 'allow_execute' else self._view[key]

        def get(self, key, default=None):
            return None if key == 'allow_execute' else self._view.get(key, default)

    real = _glb_mod.IGlobal.config
    monkeypatch.setattr(_glb_mod.IGlobal, 'config', property(lambda self: _NoneGate(real.fget(self))))
    assert _begin({}).allow_execute is False


#: The Neo4j connection a start is served when a test names none: this machine, a user's password
_CONNECTION = {'uri': 'bolt://127.0.0.1:7687', 'password': 'neo4j-test-password'}


def _unstarted(stored, served=None):
    """
    The Neo4J IGlobal on ``stored`` (the pipe's config), resolved by the engine's schema, not yet started.

    Args:
        stored: The node's config as the pipeline stores it.
        served: The server the node fetches its connection from; by default one that serves ``_CONNECTION``.

    Returns:
        The IGlobal, on a subclass whose ``server`` is ``served``.
    """
    served = served if served is not None else StandInServer({'neo4j': _CONNECTION})
    node_class = type('_Node', (_glb_mod.IGlobal,), {'server': served})
    glb = node_class()
    glb.glb = types.SimpleNamespace(logicalType='rocketride.graph_neo4j', connConfig=stored)
    return glb


def _begin(stored):
    """The Neo4J IGlobal started on ``stored`` (the pipe's config), resolved by the engine's schema."""
    glb = _unstarted(stored)
    glb.beginGlobal()
    return glb


# ---------------------------------------------------------------------------
# A failed start closes the driver it opened: the engine calls no endGlobal
# ---------------------------------------------------------------------------


class _Cancelled(BaseException):
    """A cancellation, which ``except Exception`` does not catch (as asyncio's CancelledError is not)."""


class _StartSession(_FakeSession):
    """A session whose probe (``RETURN 1``) and schema reflection each fail as the driver says."""

    def run(self, query, params=None):
        failure = self._driver.probe_error if str(query) == 'RETURN 1' else self._driver.reflect_error
        if failure is not None:
            raise failure
        return _FakeResult()


class _StartDriver:
    """A Bolt driver for beginGlobal: any step of the start can be made to fail, and its close is recorded."""

    def __init__(self, *, verify_error=None, probe_error=None, reflect_error=None, close_error=None):
        self.verify_error = verify_error
        self.probe_error = probe_error
        self.reflect_error = reflect_error
        self.close_error = close_error
        self.closed = False

    def verify_connectivity(self):
        if self.verify_error is not None:
            raise self.verify_error

    def session(self, **kwargs):
        return _StartSession(self)

    def close(self):
        self.closed = True
        if self.close_error is not None:
            raise self.close_error


def _failed_start(monkeypatch, driver, raised):
    """Start the real Neo4J IGlobal with ``neo4j`` handing out ``driver``; the start must raise ``raised``."""
    monkeypatch.setattr(_glb_mod.neo4j, 'GraphDatabase', types.SimpleNamespace(driver=lambda *a, **kw: driver))
    glb = _unstarted({})
    with pytest.raises(raised):
        glb.beginGlobal()
    return glb


def test_a_failed_connectivity_check_closes_the_driver(monkeypatch):
    """The DBMS is unreachable: the driver built for it is closed and the error still reaches the engine."""
    driver = _StartDriver(verify_error=_StubServiceUnavailable('connection refused'))
    glb = _failed_start(monkeypatch, driver, _StubServiceUnavailable)

    assert driver.closed is True
    assert glb.driver is None


def test_a_failed_probe_of_the_database_closes_the_driver(monkeypatch):
    """The DBMS answers but the configured database does not: the driver is closed and the error goes up."""
    driver = _StartDriver(probe_error=_StubNeo4jError('Database does not exist'))
    glb = _failed_start(monkeypatch, driver, _StubNeo4jError)

    assert driver.closed is True
    assert glb.driver is None


def test_a_failure_in_the_schema_reflection_closes_the_driver(monkeypatch):
    """The driver opened and verified, then the start is cancelled while reflecting the schema: the driver is closed.

    The reflection swallows an ordinary exception (the schema is a convenience), so what reaches
    beginGlobal from it is what ``except Exception`` lets through, a cancellation.
    """
    driver = _StartDriver(reflect_error=_Cancelled())
    glb = _failed_start(monkeypatch, driver, _Cancelled)

    assert driver.closed is True
    assert glb.driver is None


def test_a_failure_that_is_no_neo4j_error_closes_the_driver(monkeypatch):
    """An exception the driver raises that is not one of neo4j's own: the driver is closed all the same."""
    driver = _StartDriver(verify_error=RuntimeError('event loop is closed'))
    glb = _failed_start(monkeypatch, driver, RuntimeError)

    assert driver.closed is True
    assert glb.driver is None


def test_a_close_that_fails_after_a_failed_start_keeps_the_starts_error(monkeypatch):
    """Closing the driver raises too: the global still lets go of it, and the engine sees why the start failed."""
    driver = _StartDriver(
        verify_error=_StubServiceUnavailable('connection refused'), close_error=RuntimeError('pool already closed')
    )
    glb = _failed_start(monkeypatch, driver, _StubServiceUnavailable)

    assert driver.closed is True
    assert glb.driver is None


# ---------------------------------------------------------------------------
# Driver error text: the engine log gets the type, a warning the sanitized text
# ---------------------------------------------------------------------------

# A driver error that repeats the server's address, a token from its query string
# and a password. None of these may reach the engine log.
_NEO_HOST = 'graph.example.com'
_NEO_TOKEN = 'Tq7ZsecretVal'  # gitleaks:allow
_NEO_PASSWORD = 'Hunter2Secret'  # gitleaks:allow
_NEO_TEXT = (
    f'Unable to retrieve routing information from https://{_NEO_HOST}:7473/db/neo4j?token={_NEO_TOKEN}; '
    f'password={_NEO_PASSWORD}'
)
_NEO_SECRETS = (_NEO_HOST, _NEO_TOKEN, _NEO_PASSWORD)


def _leaks(line):
    """The secrets of ``_NEO_TEXT`` that appear in ``line``."""
    return [secret for secret in _NEO_SECRETS if secret in line]


def _logged(monkeypatch, name):
    """Record every line the node's IGlobal sends to ``rocketlib.<name>``."""
    lines = []
    monkeypatch.setattr(_glb_mod, name, lambda msg, *a, **kw: lines.append(str(msg)))
    return lines


class _UnreachableDriver(_FakeDriver):
    """A Bolt driver whose connectivity check raises ``failure``."""

    def __init__(self, failure):
        super().__init__()
        self.failure = failure

    def verify_connectivity(self):
        raise self.failure


def _on_connection(uri):
    """The Neo4J IGlobal with a fake driver, holding a connection to ``uri`` as beginGlobal fetches it."""
    glb = _FakeGlobal(None)
    glb.connection = {'uri': uri, 'auth_method': 'userpass', 'user': 'neo4j', 'password': _NEO_PASSWORD}
    return glb


def test_a_failed_connection_logs_the_error_type_only(monkeypatch):
    """The connection error line used to carry the driver's text whole: the server's URL, a token and a password."""
    errors = _logged(monkeypatch, 'error')
    failure = _StubServiceUnavailable(_NEO_TEXT)
    monkeypatch.setattr(_glb_mod.neo4j.GraphDatabase, 'driver', lambda uri, **kw: _UnreachableDriver(failure))

    with pytest.raises(_StubServiceUnavailable):
        _on_connection('bolt://localhost:7687')._open_driver({})

    assert errors == [f'Neo4J connection failed: {_StubServiceUnavailable.__name__}']


def test_a_failed_schema_reflection_logs_the_error_type_only(monkeypatch):
    """The reflection warning used to carry the driver's text whole; the schema still comes back empty."""
    warnings = _logged(monkeypatch, 'warning')

    class _NoSessionDriver(_FakeDriver):
        def session(self, **kwargs):
            raise _StubServiceUnavailable(_NEO_TEXT)

    schema = _FakeGlobal(_NoSessionDriver())._reflect_schema()

    assert schema == {'nodes': {}, 'relationships': []}
    assert warnings == [f'Neo4J schema reflection failed: {_StubServiceUnavailable.__name__}']


def test_a_failed_schema_reflection_logs_neo4js_status_code(monkeypatch):
    """A Neo4j error carries its status code: the warning names it beside the type, never the driver's text."""
    warnings = _logged(monkeypatch, 'warning')
    failure = _StubNeo4jError(_NEO_TEXT)
    failure.code = 'Neo.ClientError.Security.Forbidden'

    class _ForbiddenDriver(_FakeDriver):
        def session(self, **kwargs):
            raise failure

    _FakeGlobal(_ForbiddenDriver())._reflect_schema()

    assert warnings == [
        f'Neo4J schema reflection failed: {_StubNeo4jError.__name__} (Neo.ClientError.Security.Forbidden)'
    ]
    assert _leaks(warnings[0]) == []


def test_a_verifying_uri_trusts_the_operator_ca_through_a_context_of_its_own(monkeypatch):
    # Proves the driver the node opens on a +s URI gets the plain scheme with a host-checking context holding the
    # operator's CA, and only then: the URI and settings neo4j's driver() is handed are recorded
    from ai.common.utils import outbound

    opened = []

    def driver(uri, **settings):
        opened.append((uri, settings))
        return _StartDriver()

    monkeypatch.setattr(_glb_mod.neo4j.GraphDatabase, 'driver', driver)

    def open_on(uri):
        opened.clear()
        _on_connection(uri)._open_driver({})
        ((given_uri, settings),) = opened
        return given_uri, {name: value for name, value in settings.items() if name != 'auth'}

    # The node bound roots_pem and connection_context from this module when it loaded, so the CA is set there
    monkeypatch.setattr(outbound, '_current', None)
    assert open_on('neo4j+s://h:7687') == ('neo4j+s://h:7687', {})

    monkeypatch.setattr(outbound, '_current', outbound.Outbound(ca_pem=private_ca('Neo4J test operator CA')))
    uri, trust = open_on('neo4j+s://h:7687')
    assert uri == 'neo4j://h:7687'
    assert trust['encrypted'] is True
    assert isinstance(trust['ssl_context'], ssl.SSLContext)
    assert trust['ssl_context'].check_hostname is True
    assert 'Neo4J test operator CA' in common_names(trust['ssl_context'])
    # +ssc verifies nothing, so the operator's CA has nothing to add to it
    assert open_on('neo4j+ssc://h:7687') == ('neo4j+ssc://h:7687', {})


# ---------------------------------------------------------------------------
# read_query: a READ session, element ids, path direction
# ---------------------------------------------------------------------------


class _Entity:
    """A Bolt Node or Relationship: properties through items(), the rest as attributes."""

    def __init__(self, element_id, props=None, **attrs):
        self.element_id = element_id
        self._props = props or {}
        self.__dict__.update(attrs)

    def items(self):
        return self._props.items()


def test_read_query_reads_in_a_read_session_with_element_ids_and_direction():
    a = _Entity('4:db:1', {'name': 'Ann'}, labels=frozenset({'P'}))
    b = _Entity('4:db:2', labels=frozenset({'P'}))
    # b -> a, walked from a: the step runs against the relationship.
    rel = _Entity('5:db:9', {'w': 1}, type='KNOWS', start_node=b, end_node=a)
    path = types.SimpleNamespace(nodes=(a, b), relationships=(rel,))
    driver = _FakeDriver(_FakeResult(records=[{'p': path}]))

    out = _instance(_FakeGlobal(driver)).read_query({'query': 'MATCH p=(a)<-[:KNOWS]-(b) RETURN p'})

    assert driver.session_kwargs[0].get('default_access_mode') == 'READ'
    assert out['rows'] == [{'p': {'kind': 'path', 'nodes': ['4:db:1', '4:db:2'], 'relationships': ['5:db:9']}}]
    assert out['relationships'] == [
        {'id': '5:db:9', 'type': 'KNOWS', 'start': '4:db:2', 'end': '4:db:1', 'properties': {'w': 1}}
    ]
    assert out['nodes'][0] == {'id': '4:db:1', 'labels': ['P'], 'properties': {'name': 'Ann'}}


class _Duration(tuple):
    """neo4j.time.Duration: a tuple of months, days, seconds and nanoseconds, with iso_format() and no isoformat()."""

    def iso_format(self):
        return 'P1Y2M3DT4S'


class _Point(tuple):
    """neo4j.spatial.Point: a tuple of coordinates, with the srid that says what they mean."""

    srid = 4326


def test_a_duration_and_a_point_keep_their_meaning_in_every_tool():
    took, at = _Duration((14, 3, 4, 0)), _Point((12.5, 55.5))
    node = _Entity('4:db:1', {'took': took, 'at': at}, labels=frozenset({'P'}))
    plain = {'took': 'P1Y2M3DT4S', 'at': {'srid': 4326, 'x': 12.5, 'y': 55.5}}
    driver = _FakeDriver(_FakeResult(records=[{'n': node, 'took': took, 'at': at, 'list': [at]}]))
    inst = _instance(_FakeGlobal(driver))

    out = inst.read_query({'query': 'MATCH (n) RETURN n, n.took AS took, n.at AS at, [n.at] AS list'})
    assert out['rows'] == [{'n': {'kind': 'node', 'id': '4:db:1'}, **plain, 'list': [plain['at']]}]
    assert out['nodes'][0]['properties'] == plain
    # execute and get_data read through _serialize_value alone
    assert _glb_mod._serialize_value({'took': took, 'at': at}) == plain
