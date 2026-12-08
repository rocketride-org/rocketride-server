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

"""Integration tests for the RocketRide cloud DB nodes (real PostgreSQL).

Runs the ``rocketride_sql`` and ``rocketride_vector`` nodes end-to-end against
a local PostgreSQL container standing in for the cloud data-core, connected
through the real seam (the DSN delivered in ``ROCKETRIDE_DB_DSNS``, as the
task engine does).

Requires a container on the live pin (PG16 + pgvector), e.g.::

    docker run -d --name rr-pg-phase1 -p 55432:5432 \
        -e POSTGRES_PASSWORD=rrpass -e POSTGRES_USER=rruser -e POSTGRES_DB=rrtenant \
        pgvector/pgvector:0.8.0-pg16
    docker exec rr-pg-phase1 psql -U rruser -d rrtenant -c 'CREATE EXTENSION IF NOT EXISTS vector;'

Configuration via environment variables:
    RR_TEST_PG_DSN      — libpq URL of the test database, for example
                          postgresql://rruser:rrpass@localhost:55432/rrtenant
    RR_REQUIRE_DB_TESTS — when set, a missing or unreachable database, or a
                          database without pgvector, fails instead of skipping

Runs in ``nodes:test``. Skips when RR_TEST_PG_DSN is not set or the database
is unreachable; the rocketride_vector tests also skip when the database has
no ``vector`` extension created in it.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys
import urllib.parse
import types

from ._store_base_stubs import store_base_stubs

from pathlib import Path

import pytest
import rocketlib as _real_rocketlib
from rocketlib.config import ConfigError, resolveConfig

_REPO = Path(__file__).resolve().parents[2]
_AI_SRC = _REPO / 'packages' / 'ai' / 'src'
_RRDB_PATH = _AI_SRC / 'ai' / 'common' / 'rocketride_db.py'
_DB_BASE_DIR = _AI_SRC / 'ai' / 'common' / 'database'
_STORE_DIR = _AI_SRC / 'ai' / 'common' / 'store'
_UTILS_DIR = _AI_SRC / 'ai' / 'common' / 'utils'
_SQL_NODE_DIR = _REPO / 'nodes' / 'src' / 'nodes' / 'rocketride_sql'
_VEC_NODE_DIR = _REPO / 'nodes' / 'src' / 'nodes' / 'rocketride_vector'

# No default address: a plain nodes:test run must not reach a database the
# developer did not point it at.
TEST_DSN = os.environ.get('RR_TEST_PG_DSN', '')
# Derived, not hardcoded: the suite must also run against a provisioned tenant
# DSN (e.g. t_<slug>_<hash> through a pooler), not just the default container.
TEST_DB_NAME = urllib.parse.urlparse(TEST_DSN).path.lstrip('/')

# RR_REQUIRE_DB_TESTS (set by CI once its DB containers are healthy) turns
# every skip in this module into a hard failure: a broken container or missing
# dependency must never let the safety-control tests silently go green.
_DB_TESTS_REQUIRED = bool(os.environ.get('RR_REQUIRE_DB_TESTS'))

if _DB_TESTS_REQUIRED:
    import numpy as np
    import pgvector  # noqa: F401
    import psycopg2
    import sqlalchemy  # noqa: F401
else:
    psycopg2 = pytest.importorskip('psycopg2')
    pytest.importorskip('pgvector')
    pytest.importorskip('sqlalchemy')
    np = pytest.importorskip('numpy')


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
_DB_MISSING = 'RocketRide test database in RR_TEST_PG_DSN is not reachable' if TEST_DSN else 'RR_TEST_PG_DSN is not set'

if _DB_TESTS_REQUIRED and not _db_reachable():
    pytest.fail(f'RR_REQUIRE_DB_TESTS is set but: {_DB_MISSING}', pytrace=False)

# Every module that creates tables in the RR_TEST_PG_DSN database shares this
# group, so one xdist worker runs them one after another (nodes:test passes
# --dist loadgroup). The SQL node reads every table in the database when it
# starts, and a table another worker drops during that read fails it; the
# tests here also share fixed table names (rr_sql_e2e, rr_vec_e2e).
pytestmark = [
    pytest.mark.skipif(not _db_reachable(), reason=_DB_MISSING),
    pytest.mark.xdist_group('rocketride_pg_live'),
]


def _load_from_path(name: str, path: Path, *, is_package: bool = False, register: bool = True):
    """Load a module from ``path``, optionally exposing it through ``sys.modules``."""
    search = [str(path.parent)] if is_package else None
    spec = importlib.util.spec_from_file_location(name, path, submodule_search_locations=search)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    if register:
        sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# Environment: stubs + the fake resolver (the injectable test seam)
# ---------------------------------------------------------------------------


class _StubInstanceBase:
    """Stand-in for rocketlib's IInstanceBase: the lifecycle hook a database instance chains up to, and nothing else."""

    def endInstance(self) -> None:
        """End nothing: the real base's default does nothing either, and DatabaseInstanceBase.endInstance calls it."""


def _resolved(logical_type: str, conn_config: dict):
    """Resolve a stored node config as the node's IGlobal does: schema defaults applied, short names, unknown keys refused."""
    # The engine's own schema for the node and the real resolver, so the view the node reads is the one it gets in a task
    return resolveConfig(_real_rocketlib.getServiceSchema(logical_type), conn_config)


def _build_rr_env(monkeypatch):
    """Stub the engine surface and install the fake DSN resolver."""
    # Step 1: what the nodes write through warning(), for the tests that assert on it
    warnings: list[str] = []

    # Step 2: depends() installs a node's requirements in the engine; the test environment has them already
    depends_mod = types.ModuleType('depends')
    depends_mod.depends = lambda *a, **kw: None
    monkeypatch.setitem(sys.modules, 'depends', depends_mod)

    # Step 3: rocketlib. The real IGlobalBase, so a node's `config` resolves glb.connConfig through the engine's
    # schema (defaults applied, a key the schema lacks refused) and endGlobal is the engine's own default. The rest
    # is stubbed, with every name the loaded modules import: the database instance base imports monitorUser to
    # announce its Explore button
    rocketlib = types.ModuleType('rocketlib')
    rocketlib.IGlobalBase = _real_rocketlib.IGlobalBase
    rocketlib.IInstanceBase = _StubInstanceBase
    rocketlib.tool_function = lambda **kwargs: lambda f: f
    rocketlib.debug = lambda *a, **kw: None
    rocketlib.error = lambda *a, **kw: None
    rocketlib.warning = warnings.append
    rocketlib.monitorUser = lambda *a, **kw: None
    rocketlib.OPEN_MODE = types.SimpleNamespace(CONFIG=object())
    rocketlib.Entry = type('Entry', (), {})
    rocketlib_types = types.ModuleType('rocketlib.types')
    rocketlib_types.IInvokeLLM = types.SimpleNamespace(Ask=lambda **kw: kw)
    rocketlib.types = rocketlib_types
    monkeypatch.setitem(sys.modules, 'rocketlib', rocketlib)
    monkeypatch.setitem(sys.modules, 'rocketlib.types', rocketlib_types)

    # Step 4: the ai packages as empty shells, so only the modules registered below load from the source tree
    ai_pkg = types.ModuleType('ai')
    ai_pkg.__path__ = []
    common_pkg = types.ModuleType('ai.common')
    common_pkg.__path__ = []

    # Step 5: the schema types the vector driver builds and reads, with only the fields it touches
    schema = types.ModuleType('ai.common.schema')

    class _Metadata:
        """Document metadata: keyword fields readable as attributes and dumped back as a dict."""

        def __init__(self, **kw):
            """Keep the fields as given, each also as an attribute."""
            self._data = kw
            for k, v in kw.items():
                setattr(self, k, v)

        def model_dump(self):
            """Return the fields as a dict, as the pydantic model does."""
            return dict(self._data)

    class _Doc:
        """A document chunk: content, metadata, embedding and search score."""

        def __init__(self, score=0.0, page_content='', metadata=None, embedding=None, embedding_model=''):
            """Keep the fields; a metadata dict becomes a _Metadata, as pydantic would coerce it."""
            self.score = score
            self.page_content = page_content
            self.metadata = _Metadata(**metadata) if isinstance(metadata, dict) else metadata
            self.embedding = embedding
            self.embedding_model = embedding_model

    class _DocFilter:
        """A search filter carrying every field the driver reads, None unless given."""

        def __init__(self, **kw):
            """Set the filter fields from the keywords; paging defaults to the first ten rows."""
            for name in (
                'nodeId',
                'isTable',
                'tableIds',
                'parent',
                'permissions',
                'objectIds',
                'isDeleted',
                'chunkIds',
                'minChunkId',
                'maxChunkId',
            ):
                setattr(self, name, kw.get(name))
            # The drivers page with these, so the stand-in must carry them too
            self.offset = kw.get('offset', 0)
            self.limit = kw.get('limit', 10)

    class _QuestionText(str):
        """Question text that carries its embedding, as the real type does."""

        embedding = None
        embedding_model = ''

    schema.Doc = _Doc
    schema.DocFilter = _DocFilter
    schema.DocMetadata = _Metadata
    schema.QuestionText = _QuestionText
    schema.Answer = type('Answer', (), {})
    schema.Question = type('Question', (), {})
    schema.QuestionType = types.SimpleNamespace(QUESTION=1, DIALECT=2, EXECUTE=3)

    # Step 6: the markdown table and node-config helpers the database instance base imports
    table = types.ModuleType('ai.common.table')
    table.Table = types.SimpleNamespace(
        generate_markdown_table=lambda data, headers=None: '\n'.join(' | '.join(map(str, r)) for r in data)
    )
    config = types.ModuleType('ai.common.config')
    config.Config = types.SimpleNamespace(getNodeConfig=lambda provider, connConfig: dict(connConfig))

    # Step 7: the store base the vector driver extends, reduced to its first-write flow
    store_mod = types.ModuleType('ai.common.store')

    class _StubDocumentStoreBase:
        """Minimal stand-in for DocumentStoreBase's first-write flow."""

        def __init__(self, provider, connConfig, bag):
            """Start with no vector size or model, and the default search threshold."""
            self.vectorSize = 0
            self.modelName = ''
            self.threshold_search = 0.5

        def createCollection(self, documents) -> bool:
            """Create the collection on the first write, sized by the first document's embedding."""
            if not self._doesCollectionExist():
                self._createCollection(len(documents[0].embedding))
            return True

    # rocketride_vector's IGlobal and IInstance sit on the store base; these tests
    # drive the driver Store directly, so only the names matter
    bases = store_base_stubs()
    store_mod.DocumentStoreBase = _StubDocumentStoreBase
    store_mod.StoreGlobalBase = bases.StoreGlobalBase
    store_mod.StoreInstanceBase = bases.StoreInstanceBase
    store_mod.CONTROL_OBJECT_ID = bases.CONTROL_OBJECT_ID

    # Step 8: register the stand-ins; monkeypatch gives every name back what it held before the test
    monkeypatch.setitem(sys.modules, 'ai', ai_pkg)
    monkeypatch.setitem(sys.modules, 'ai.common', common_pkg)
    monkeypatch.setitem(sys.modules, 'ai.common.schema', schema)
    monkeypatch.setitem(sys.modules, 'ai.common.table', table)
    monkeypatch.setitem(sys.modules, 'ai.common.config', config)
    monkeypatch.setitem(sys.modules, 'ai.common.store', store_mod)

    # Step 9: the driver asks its base which objects a batch replaces: give the stub the real rule, not a copy of it
    document_store = _load_from_path('ai.common.store.document_store', _STORE_DIR / 'document_store.py', register=False)
    _StubDocumentStoreBase.objectIdsToReplace = staticmethod(document_store.DocumentStoreBase.objectIdsToReplace)

    # Step 10: the real config helper, behind a utils module that exposes only what the nodes import
    config_utils = _load_from_path(
        'ai.common.utils.config_utils',
        _UTILS_DIR / 'config_utils.py',
        register=False,
    )
    utils = types.ModuleType('ai.common.utils')
    utils.parse_bool = config_utils.parse_bool
    monkeypatch.setitem(sys.modules, 'ai.common.utils', utils)

    # Step 11: the real DSN lookup the nodes read their connection from
    rrdb_mod = _load_from_path('ai.common.rocketride_db', _RRDB_PATH, register=False)
    monkeypatch.setitem(sys.modules, 'ai.common.rocketride_db', rrdb_mod)

    # Step 12: deliver the DSN the way the task engine does: nodes never resolve one
    monkeypatch.setenv('ROCKETRIDE_DB_DSNS', json.dumps({'org': TEST_DSN}))

    return types.SimpleNamespace(schema=schema, warnings=warnings)


@pytest.fixture()
def rr_env(monkeypatch):
    """Provide isolated engine stubs and a fake DSN resolver for one test."""
    return _build_rr_env(monkeypatch)


@pytest.fixture()
def raw_conn():
    """Yield a raw connection to the configured PostgreSQL test database."""
    conn = psycopg2.connect(TEST_DSN)
    yield conn
    conn.close()


def test_rr_env_does_not_leak_module_aliases(monkeypatch):
    """Remove temporary module aliases when fixture setup has no prior state."""
    aliases = ('ai.common.rocketride_db', 'ai.common.utils')
    for alias in aliases:
        monkeypatch.delitem(sys.modules, alias, raising=False)

    with monkeypatch.context() as fixture_patch:
        _build_rr_env(fixture_patch)
        assert 'ai.common.rocketride_db' in sys.modules
        assert 'ai.common.utils' in sys.modules

    assert all(alias not in sys.modules for alias in aliases)


def test_rr_env_restores_existing_module_aliases(monkeypatch):
    """Restore aliases registered by previously collected suites."""
    existing_rocketride_db = types.ModuleType('ai.common.rocketride_db')
    existing_utils = types.ModuleType('ai.common.utils')
    monkeypatch.setitem(sys.modules, 'ai.common.rocketride_db', existing_rocketride_db)
    monkeypatch.setitem(sys.modules, 'ai.common.utils', existing_utils)

    with monkeypatch.context() as fixture_patch:
        _build_rr_env(fixture_patch)
        assert sys.modules['ai.common.rocketride_db'] is not existing_rocketride_db
        assert sys.modules['ai.common.utils'] is not existing_utils

    assert sys.modules['ai.common.rocketride_db'] is existing_rocketride_db
    assert sys.modules['ai.common.utils'] is existing_utils


# ---------------------------------------------------------------------------
# rocketride_sql end-to-end
# ---------------------------------------------------------------------------


def _load_sql_node(monkeypatch):
    """Load the rocketride_sql node and the database base it stands on from the source tree, against the stubs.

    Every module goes into ``sys.modules`` through ``monkeypatch``, so each name gets back what it held before.
    """
    # Step 1: the global base and the SQL safety check, which the instance base imports from its package
    db_global = _load_from_path(
        'ai.common.database.db_global_base',
        _DB_BASE_DIR / 'db_global_base.py',
        register=False,
    )
    sql_safety = _load_from_path(
        'ai.common.database.sql_safety',
        _DB_BASE_DIR / 'sql_safety.py',
        register=False,
    )

    # Step 2: the package shell the instance base's relative imports resolve against
    database_pkg = types.ModuleType('ai.common.database')
    database_pkg.__path__ = [str(_DB_BASE_DIR)]
    database_pkg.DatabaseGlobalBase = db_global.DatabaseGlobalBase
    monkeypatch.setitem(sys.modules, 'ai.common.database', database_pkg)
    monkeypatch.setitem(sys.modules, 'ai.common.database.db_global_base', db_global)
    monkeypatch.setitem(sys.modules, 'ai.common.database.sql_safety', sql_safety)

    # Step 3: the pipe's connection, loaded here rather than by the instance base's relative import, which would
    # leave it in sys.modules after the test, bound to this test's stubbed rocketlib
    db_connection = _load_from_path(
        'ai.common.database.db_connection',
        _DB_BASE_DIR / 'db_connection.py',
        register=False,
    )
    monkeypatch.setitem(sys.modules, 'ai.common.database.db_connection', db_connection)

    # Step 4: the instance base, whose relative imports now find the modules above
    db_instance = _load_from_path(
        'ai.common.database.db_instance_base',
        _DB_BASE_DIR / 'db_instance_base.py',
        register=False,
    )
    database_pkg.DatabaseInstanceBase = db_instance.DatabaseInstanceBase
    monkeypatch.setitem(sys.modules, 'ai.common.database.db_instance_base', db_instance)

    # Step 5: the node; IInstance imports its IGlobal relatively, so the package and IGlobal are registered first
    iglobal = _load_from_path('nodes.rocketride_sql.IGlobal', _SQL_NODE_DIR / 'IGlobal.py', register=False)
    pkg = types.ModuleType('nodes.rocketride_sql')
    pkg.__path__ = [str(_SQL_NODE_DIR)]
    pkg.IGlobal = iglobal
    monkeypatch.setitem(sys.modules, 'nodes.rocketride_sql', pkg)
    monkeypatch.setitem(sys.modules, 'nodes.rocketride_sql.IGlobal', iglobal)
    iinstance = _load_from_path('nodes.rocketride_sql.IInstance', _SQL_NODE_DIR / 'IInstance.py', register=False)
    monkeypatch.setitem(sys.modules, 'nodes.rocketride_sql.IInstance', iinstance)
    return iglobal.IGlobal, iinstance.IInstance


class TestRocketrideSqlE2E:
    @pytest.fixture()
    def sql_table(self, raw_conn):
        with raw_conn.cursor() as cur:
            cur.execute('DROP TABLE IF EXISTS rr_sql_e2e')
            cur.execute('CREATE TABLE rr_sql_e2e (id serial PRIMARY KEY, name text, qty int)')
            cur.execute("INSERT INTO rr_sql_e2e (name, qty) VALUES ('bolt', 7), ('nut', 3)")
            raw_conn.commit()
        yield 'rr_sql_e2e'
        with raw_conn.cursor() as cur:
            cur.execute('DROP TABLE IF EXISTS rr_sql_e2e')
            raw_conn.commit()

    def _begin(self, monkeypatch, config):
        iglobal_cls, iinstance_cls = _load_sql_node(monkeypatch)
        glb = iglobal_cls()
        glb.glb = types.SimpleNamespace(logicalType='rocketride_sql', connConfig=config)
        glb.beginGlobal()
        inst = iinstance_cls()
        inst.IGlobal = glb
        return glb, inst

    def test_begin_global_connects_and_reflects(self, rr_env, monkeypatch, sql_table):
        glb, _ = self._begin(monkeypatch, {'table': sql_table})
        try:
            assert glb.database == TEST_DB_NAME
            assert glb.table == sql_table
            assert sql_table in glb.db_schema
            assert 'name' in glb.schema
            with glb.engine.connect() as conn:
                ok, err = glb._validateQuery(conn, f'SELECT * FROM {sql_table}')
            assert ok, err
        finally:
            glb.endGlobal()

    def test_execute_gated_by_allow_execute(self, rr_env, monkeypatch, sql_table):
        glb, inst = self._begin(monkeypatch, {'table': sql_table, 'allow_execute': False})
        try:
            with pytest.raises(ValueError, match='execute tool is disabled'):
                inst.execute({'sql': f'SELECT * FROM {sql_table}'})
        finally:
            inst.endInstance()
            glb.endGlobal()

    def test_execute_runs_real_query(self, rr_env, monkeypatch, sql_table):
        glb, inst = self._begin(monkeypatch, {'table': sql_table, 'allow_execute': True})
        try:
            result = inst.execute({'sql': f'SELECT name, qty FROM {sql_table} ORDER BY qty DESC'})
            assert [r['name'] for r in result['rows']] == ['bolt', 'nut']
            written = inst.execute({'sql': f"INSERT INTO {sql_table} (name, qty) VALUES ('washer', 11)"})
            assert written['affected_rows'] == 1
            back = inst.execute({'sql': f'SELECT count(*) AS n FROM {sql_table}'})
            assert back['rows'][0]['n'] == 3
        finally:
            # The pipe's end closes its connection, as the engine's putPipe would
            inst.endInstance()
            glb.endGlobal()

    def test_config_connection_fields_refused(self, rr_env, monkeypatch, sql_table):
        """The defining property: config cannot redirect the connection.

        host, user and password are not settings of this node, so resolving a config that carries them fails
        before the node builds an engine: nothing connects anywhere, and the delivered DSN stays the only target.
        """
        # Step 1: a node whose stored config names another server
        iglobal_cls, _ = _load_sql_node(monkeypatch)
        glb = iglobal_cls()
        glb.glb = types.SimpleNamespace(
            logicalType='rocketride_sql',
            connConfig={'table': sql_table, 'host': 'evil.example.com', 'user': 'evil', 'password': 'evil'},
        )

        # Step 2: starting it is refused while the config is resolved, naming the first field the schema lacks
        with pytest.raises(ConfigError, match='host'):
            glb.beginGlobal()

        # Step 3: the refusal came before any engine existed, so there was nothing to connect with
        assert glb.engine is None


# ---------------------------------------------------------------------------
# rocketride_vector end-to-end (incl. HNSW index verification)
# ---------------------------------------------------------------------------


def _load_vector_store(monkeypatch):
    search_module = _load_from_path(
        'ai.common.store.pgvector_store', _AI_SRC / 'ai/common/store/pgvector_store.py', register=False
    )
    monkeypatch.setitem(sys.modules, 'ai.common.store.pgvector_store', search_module)

    iglobal = _load_from_path('nodes.rocketride_vector.IGlobal', _VEC_NODE_DIR / 'IGlobal.py', register=False)
    pkg = types.ModuleType('nodes.rocketride_vector')
    pkg.__path__ = [str(_VEC_NODE_DIR)]
    pkg.IGlobal = iglobal
    monkeypatch.setitem(sys.modules, 'nodes.rocketride_vector', pkg)
    monkeypatch.setitem(sys.modules, 'nodes.rocketride_vector.IGlobal', iglobal)
    store = _load_from_path(
        'nodes.rocketride_vector.rocketride_vector',
        _VEC_NODE_DIR / 'rocketride_vector.py',
        register=False,
    )
    monkeypatch.setitem(sys.modules, 'nodes.rocketride_vector.rocketride_vector', store)
    return store.Store


_NODE_LOADER_ALIASES = (
    (
        _load_sql_node,
        (
            'ai.common.database',
            'ai.common.database.db_global_base',
            'ai.common.database.sql_safety',
            'ai.common.database.db_connection',
            'ai.common.database.db_instance_base',
            'nodes.rocketride_sql',
            'nodes.rocketride_sql.IGlobal',
            'nodes.rocketride_sql.IInstance',
        ),
    ),
    (
        _load_vector_store,
        (
            'ai.common.store.pgvector_store',
            'nodes.rocketride_vector',
            'nodes.rocketride_vector.IGlobal',
            'nodes.rocketride_vector.rocketride_vector',
        ),
    ),
)


@pytest.mark.parametrize(('loader', 'aliases'), _NODE_LOADER_ALIASES)
def test_node_loader_does_not_leak_module_aliases(rr_env, monkeypatch, loader, aliases):
    """Remove every temporary node alias when no prior module was loaded."""
    for alias in aliases:
        monkeypatch.delitem(sys.modules, alias, raising=False)

    with monkeypatch.context() as loader_patch:
        loader(loader_patch)
        assert all(alias in sys.modules for alias in aliases)

    assert all(alias not in sys.modules for alias in aliases)


@pytest.mark.parametrize(('loader', 'aliases'), _NODE_LOADER_ALIASES)
def test_node_loader_restores_existing_module_aliases(rr_env, monkeypatch, loader, aliases):
    """Restore real modules that were present before a temporary node load."""
    existing = {alias: types.ModuleType(alias) for alias in aliases}
    for alias, module in existing.items():
        monkeypatch.setitem(sys.modules, alias, module)

    with monkeypatch.context() as loader_patch:
        loader(loader_patch)
        assert all(sys.modules[alias] is not existing[alias] for alias in aliases)

    assert all(sys.modules[alias] is existing[alias] for alias in aliases)


VEC_TABLE = 'rr_vec_e2e'
DIMS = 8


def _unit_vec(rng):
    v = rng.standard_normal(DIMS)
    return (v / np.linalg.norm(v)).tolist()


def _pgvector_missing() -> str:
    """Return why the test database cannot hold vectors, or '' when pgvector's ``vector`` extension is created in it.

    The two missing cases are told apart because their fixes differ: software to install on the server, or one
    ``CREATE EXTENSION`` in the database.
    """
    # Step 1: an unset or unreachable database is the module-level skip's to report, not this one's
    if not TEST_DSN:
        return ''
    try:
        conn = psycopg2.connect(TEST_DSN, connect_timeout=3)
    except Exception:
        return ''
    try:
        with conn.cursor() as cur:
            # Step 2: created in this database, the driver's vector(N) columns and register_vector work
            cur.execute("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
            if cur.fetchone() is not None:
                return ''
            # Step 3: not created; whether the server could create it decides what the reason asks for
            cur.execute("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'")
            available = cur.fetchone() is not None
    finally:
        conn.close()
    if available:
        return 'the test database has no pgvector: run CREATE EXTENSION vector in the RR_TEST_PG_DSN database'
    return 'the PostgreSQL server of RR_TEST_PG_DSN has no pgvector installed (no "vector" in pg_available_extensions)'


# Read once at collection: every vector test needs the extension, and none of them creates it
_PGVECTOR_MISSING = _pgvector_missing()


class TestRocketrideVectorE2E:
    @pytest.fixture(autouse=True)
    def _requires_pgvector(self):
        """Skip every test of the class on a database without pgvector, or fail it when RR_REQUIRE_DB_TESTS is set.

        Autouse, so it runs before vec_store and any test that connects the driver: without the extension the
        driver's first statement fails, which says nothing of the node.
        """
        # A required run treats a missing extension like a missing database: a broken container, never a skip
        if _PGVECTOR_MISSING and _DB_TESTS_REQUIRED:
            pytest.fail(f'RR_REQUIRE_DB_TESTS is set but {_PGVECTOR_MISSING}', pytrace=False)
        if _PGVECTOR_MISSING:
            pytest.skip(_PGVECTOR_MISSING)

    @pytest.fixture()
    def vec_store(self, rr_env, monkeypatch, raw_conn):
        """Yield the rocketride_vector driver on an empty test table, connected through the delivered DSN."""
        # Step 1: start from no table, so the first write takes the driver's create path
        with raw_conn.cursor() as cur:
            cur.execute(f'DROP TABLE IF EXISTS {VEC_TABLE}')
            raw_conn.commit()

        # Step 2: the driver gets the resolved view the engine hands it: schema defaults applied, short names
        store_cls = _load_vector_store(monkeypatch)
        store = store_cls(
            'rocketride_vector',
            _resolved('rocketride_vector', {'collection': VEC_TABLE, 'similarity': 'cosine'}),
            {},
            TEST_DSN,
        )
        yield store

        # Step 3: close the driver connection before dropping, so a test that leaves
        # it inside a transaction cannot block the DROP on its locks.
        if store.client is not None:
            store.client.close()
            store.client = None
        with raw_conn.cursor() as cur:
            cur.execute(f'DROP TABLE IF EXISTS {VEC_TABLE}')
            raw_conn.commit()

    def _chunks(self, schema, contents_and_embeddings):
        docs = []
        for i, (content, embedding) in enumerate(contents_and_embeddings):
            docs.append(
                schema.Doc(
                    page_content=content,
                    metadata={
                        'objectId': f'obj-{i}',
                        'nodeId': 'test-node',
                        'parent': '/test',
                        'permissionId': 0,
                        'isDeleted': False,
                        'chunkId': 0,
                        'isTable': False,
                        'tableId': 0,
                        'vectorSize': len(embedding),
                        'modelName': 'test-model',
                    },
                    embedding=embedding,
                    embedding_model='test-model',
                )
            )
        return docs

    def test_first_write_creates_table_and_hnsw_index(self, rr_env, vec_store, raw_conn):
        rng = np.random.default_rng(7)
        vec_store.addChunks(self._chunks(rr_env.schema, [(f'doc {i}', _unit_vec(rng)) for i in range(100)]))

        with raw_conn.cursor() as cur:
            cur.execute('SELECT indexname, indexdef FROM pg_indexes WHERE tablename = %s', (VEC_TABLE,))
            indexes = {name: ddl for name, ddl in cur.fetchall()}

        index_name = f'{VEC_TABLE}_embedding_hnsw'
        assert index_name in indexes
        assert 'USING hnsw (embedding vector_cosine_ops)' in indexes[index_name]
        assert "m='16'" in indexes[index_name]
        assert "ef_construction='64'" in indexes[index_name]

    def test_semantic_search_uses_hnsw_index_not_seq_scan(self, rr_env, vec_store, raw_conn):
        """The acceptance check: the node's own search SQL must use the index.

        The planner rightly prefers a seq scan on tiny tables, so load enough
        rows (and ANALYZE) that index cost wins; then EXPLAIN the exact
        ``semantic_search`` statement the driver executes.
        """
        rng = np.random.default_rng(11)
        # Insert in one bulk statement (the driver's row-at-a-time insert is
        # too slow for a 2000-row planner fixture); create the table + index
        # through the driver's first-write path first.
        vec_store.addChunks(self._chunks(rr_env.schema, [('seed doc', _unit_vec(rng))]))
        with raw_conn.cursor() as cur:
            cur.execute(
                f'INSERT INTO {VEC_TABLE} (content, objectId, chunkId, isDeleted, embedding) '
                f"SELECT 'doc '||i, 'obj-'||i, 0, false, "
                f"(SELECT ('['||string_agg((random()*2-1)::text, ',')||']')::vector "
                f' FROM generate_series(1,{DIMS}) WHERE i=i) '
                f'FROM generate_series(1, 2000) i'
            )
            cur.execute(f'ANALYZE {VEC_TABLE}')
            raw_conn.commit()

        # EXPLAIN the exact statement the driver runs for semantic search.
        search_module = sys.modules['ai.common.store.pgvector_store']
        search_sql = search_module.SEARCH_SQL['semantic_search'].format(
            collection=VEC_TABLE, similarity_operator='<=>', where_clause=''
        )
        probe = _unit_vec(rng)
        with raw_conn.cursor() as cur:
            cur.execute(f'EXPLAIN {search_sql}', (str(probe), 5))
            plan = '\n'.join(row[0] for row in cur.fetchall())

        assert f'Index Scan using {VEC_TABLE}_embedding_hnsw' in plan, plan
        assert 'Seq Scan' not in plan, plan

    def test_semantic_search_returns_nearest_document(self, rr_env, vec_store):
        rng = np.random.default_rng(23)
        vectors = [(f'doc {i}', _unit_vec(rng)) for i in range(50)]
        vec_store.addChunks(self._chunks(rr_env.schema, vectors))

        # Query with (nearly) the exact embedding of doc 17 — it must come back first.
        target = vectors[17][1]
        query = rr_env.schema.QuestionText('find doc 17')
        query.embedding = target
        results = vec_store.searchSemantic(query, rr_env.schema.DocFilter(limit=5))
        assert results, 'semantic search returned nothing'
        assert results[0].page_content == 'doc 17'
        assert results[0].score > 0.99

    def test_upsert_replaces_same_object_id(self, rr_env, vec_store):
        rng = np.random.default_rng(31)
        first = self._chunks(rr_env.schema, [('original', _unit_vec(rng))])
        vec_store.addChunks(first)
        replacement = self._chunks(rr_env.schema, [('replaced', _unit_vec(rng))])
        vec_store.addChunks(replacement)
        assert vec_store.count_documents() == 1

    # A transaction-mode pooler (PgBouncer) holds a server connection for as
    # long as a client sits inside a transaction. A long-lived node left
    # "idle in transaction" pins one of the database's few pooler slots for
    # its whole lifetime, so between calls the session must be plain "idle".
    @staticmethod
    def _session_state(raw_conn, store) -> str:
        """The node's backend state as the server sees it (pg_stat_activity)."""
        with raw_conn.cursor() as cur:
            cur.execute('SELECT state FROM pg_stat_activity WHERE pid = %s', (store.client.get_backend_pid(),))
            state = cur.fetchone()[0]
        # pg_stat_activity is snapshotted per transaction: end ours so the
        # next probe sees fresh state.
        raw_conn.rollback()
        return state

    def test_session_idle_after_connect(self, rr_env, vec_store, raw_conn):
        assert self._session_state(raw_conn, vec_store) == 'idle'

    def test_session_idle_after_each_read(self, rr_env, vec_store, raw_conn):
        rng = np.random.default_rng(41)
        vectors = [(f'doc {i}', _unit_vec(rng)) for i in range(5)]
        vec_store.addChunks(self._chunks(rr_env.schema, vectors))
        assert self._session_state(raw_conn, vec_store) == 'idle', 'after addChunks'

        query = rr_env.schema.QuestionText('doc')
        query.embedding = vectors[0][1]
        reads = {
            '_doesCollectionExist': lambda: vec_store._doesCollectionExist(),
            'count_documents': lambda: vec_store.count_documents(),
            'searchSemantic': lambda: vec_store.searchSemantic(query, rr_env.schema.DocFilter(limit=5)),
            'searchKeyword': lambda: vec_store.searchKeyword(query, rr_env.schema.DocFilter(limit=5)),
            'get': lambda: vec_store.get(rr_env.schema.DocFilter(limit=5)),
            'getPaths': lambda: vec_store.getPaths(),
            'render': lambda: vec_store.render('obj-0', lambda _text: None),
        }
        for name, read in reads.items():
            read()
            assert self._session_state(raw_conn, vec_store) == 'idle', f'after {name}'

    def test_session_idle_after_each_single_statement_write(self, rr_env, vec_store, raw_conn):
        rng = np.random.default_rng(43)
        vec_store.addChunks(self._chunks(rr_env.schema, [('doc', _unit_vec(rng))]))
        for name in ('markDeleted', 'markActive', 'remove'):
            getattr(vec_store, name)(['obj-0'])
            assert self._session_state(raw_conn, vec_store) == 'idle', f'after {name}'

    def test_session_idle_after_failed_read(self, rr_env, vec_store, raw_conn):
        rng = np.random.default_rng(47)
        vec_store.addChunks(self._chunks(rr_env.schema, [('doc', _unit_vec(rng))]))
        query = rr_env.schema.QuestionText('doc')
        query.embedding = [1.0, 0.0]  # wrong width: the server rejects the comparison
        with pytest.raises(Exception, match='dimensions'):
            vec_store.searchSemantic(query, rr_env.schema.DocFilter(limit=5))
        assert self._session_state(raw_conn, vec_store) == 'idle'
        # ...and the connection is still usable (no aborted transaction).
        assert vec_store.count_documents() == 1

    def test_session_idle_after_failed_write(self, rr_env, vec_store, raw_conn):
        rng = np.random.default_rng(53)
        vec_store.addChunks(self._chunks(rr_env.schema, [('original', _unit_vec(rng))]))
        bad = self._chunks(rr_env.schema, [('replacement', _unit_vec(rng))])
        bad[0].embedding = [1.0, 0.0]  # wrong width: the INSERT fails after the DELETE ran
        with pytest.raises(Exception):
            vec_store.addChunks(bad, checkCollection=False)
        assert self._session_state(raw_conn, vec_store) == 'idle'
        # The replacement is still atomic: the failed batch left the original in place.
        docs = vec_store.get(rr_env.schema.DocFilter(objectIds=['obj-0'], limit=5))
        assert [d.page_content for d in docs] == ['original']
        # ...and the connection is back in autocommit, so later reads open no transaction.
        assert vec_store.client.autocommit is True
        assert self._session_state(raw_conn, vec_store) == 'idle', 'after a read following the failed write'

    def test_wide_vectors_skip_index_with_warning(self, rr_env, monkeypatch, raw_conn):
        """A vector wider than HNSW can index gets its table without the index, and a warning saying so."""
        # Step 1: start from no table, so the create path runs
        wide_table = 'rr_vec_wide_e2e'
        with raw_conn.cursor() as cur:
            cur.execute(f'DROP TABLE IF EXISTS {wide_table}')
            raw_conn.commit()

        # Step 2: the driver on the resolved view the engine hands it
        store_cls = _load_vector_store(monkeypatch)
        store = store_cls(
            'rocketride_vector',
            _resolved('rocketride_vector', {'collection': wide_table, 'similarity': 'cosine'}),
            {},
            TEST_DSN,
        )
        try:
            # Step 3: one dimension past the HNSW limit: the table is made, the index is not, and the node says why
            store._createCollection(vectorSize=2001)
            with raw_conn.cursor() as cur:
                cur.execute('SELECT indexname FROM pg_indexes WHERE tablename = %s', (wide_table,))
                index_names = [row[0] for row in cur.fetchall()]
            assert not any('hnsw' in name for name in index_names)
            assert any('Skipping index' in w for w in rr_env.warnings)
        finally:
            # Step 4: the driver's connection closes before the drop, so none of its locks can hold the DROP up
            if store.client is not None:
                store.client.close()
                store.client = None
            with raw_conn.cursor() as cur:
                cur.execute(f'DROP TABLE IF EXISTS {wide_table}')
                raw_conn.commit()
