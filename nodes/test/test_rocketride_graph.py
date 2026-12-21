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

"""Tests for rocketride_graph on the graph door.

The node runs over a fake ``NodeGraph`` whose methods copy the interface's
signatures (the doors interface §1.6), so a call the interface
does not allow fails here with a TypeError. ``rocketlib`` and ``ai`` are
stubbed and the real graph base and node are loaded from disk, as in
``test_graph_neo4j.py``; the scope schema is read from the node's own
``services.json``.

Before the graph door every test here failed: the node's IGlobal opened psycopg2 to a DSN
read from the environment (``ai.common.rocketride_db``) and ran the AGE
translation itself, so loading it needs both, the hooks took no session, the
instance had no ``_graph_session``/``_refusal``, and the scope was an
``org``/``team``/``user`` enum beside a ``target``.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
import types

from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

import pytest

_REPO = Path(__file__).resolve().parents[2]
_GRAPH_PKG = _REPO / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'graph'
_UTILS_DIR = _REPO / 'packages' / 'ai' / 'src' / 'ai' / 'common' / 'utils'
_NODE_DIR = _REPO / 'nodes' / 'src' / 'nodes' / 'rocketride_graph'

#: The gateway's sentence on a server without a database broker (interface §1.6, C26).
NO_BROKER = 'the graph door needs Postgres with Apache AGE; set RR_DB_BROKER_URL and RR_DB_BROKER_TOKEN'


# ---------------------------------------------------------------------------
# Stubs: the engine surface the node and the graph base import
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


class _StubInstanceBase:
    """Stand-in for IInstanceBase: ``settings`` is the call's view, which a test sets as ``_settings``."""

    @property
    def settings(self):
        return self._settings


class _StubGlobalBase:
    """Stand-in for IGlobalBase: a test sets ``config`` to the control's resolved config."""


class _StubValidatorBase:
    """Stand-in for IValidatorBase: a test sets ``config`` to the stored config."""


class _StubConfigError(Exception):
    """Stand-in for rocketlib.ConfigError."""


class _StubQuestion:
    """Stand-in for ai.common.schema.Question, enough for the base's prompt building."""

    def __init__(self, **kwargs):
        self.texts: List[str] = []
        self.context: List[str] = []
        self.expectJson = False

    def addQuestion(self, text):
        self.texts.append(text)

    def addContext(self, text):
        self.context.append(text)

    def addInstruction(self, *args):
        pass

    def addExample(self, *args):
        pass


_WARNINGS: List[str] = []

_STUB_NAMES = (
    'rocketlib',
    'rocketlib.types',
    'ai',
    'ai.common',
    'ai.common.schema',
    'ai.common.table',
    'ai.common.utils',
)

# Modules loaded from the source tree against the stubs. Another test file in
# the same worker may already have imported the real ones; the graph package's
# relative imports would reuse that copy, bound to the real rocketlib and schema.
# They are hidden while the node loads and put back after it.
_OWN_MODULE_PREFIXES = (
    'ai.common.graph',
    'ai.common.door_scope_words',
    'nodes.rocketride_graph',
    # Loaded by _install_stubs against the stubs: put back like the rest, never left over a real copy
    'ai.common.config_utils',
    'ai.common.tool_args',
    'ai.common.utils.open_tool',
)


def _own_module(name: str) -> bool:
    return any(name == p or name.startswith(p + '.') for p in _OWN_MODULE_PREFIXES)


def _install_stubs() -> None:
    rocketlib = types.ModuleType('rocketlib')
    rocketlib.IInstanceBase = _StubInstanceBase
    rocketlib.IGlobalBase = _StubGlobalBase
    rocketlib.IValidatorBase = _StubValidatorBase
    rocketlib.ConfigError = _StubConfigError
    rocketlib.tool_function = lambda **kwargs: lambda f: f
    rocketlib.debug = lambda *a, **kw: None
    rocketlib.monitorUser = lambda *a, **kw: None
    rocketlib.error = lambda *a, **kw: None
    rocketlib.warning = _WARNINGS.append
    rocketlib.DoorError = _DoorError
    rocketlib.DoorRefused = _DoorRefused
    rocketlib.DoorQueryError = _DoorQueryError
    rocketlib.DoorMemoryError = _DoorMemoryError
    rocketlib_types = types.ModuleType('rocketlib.types')
    rocketlib_types.IInvokeLLM = types.SimpleNamespace(Ask=lambda **kw: kw)
    rocketlib.types = rocketlib_types

    ai_pkg = types.ModuleType('ai')
    ai_pkg.__path__ = []
    common_pkg = types.ModuleType('ai.common')
    common_pkg.__path__ = []

    schema = types.ModuleType('ai.common.schema')
    schema.Answer = type('Answer', (), {'setAnswer': lambda self, v: setattr(self, 'value', v)})
    schema.Question = _StubQuestion
    schema.QuestionType = types.SimpleNamespace(QUESTION=1)

    table = types.ModuleType('ai.common.table')
    table.Table = types.SimpleNamespace(
        generate_markdown_table=lambda data, headers=None: '\n'.join(' | '.join(map(str, r)) for r in data)
    )

    config_utils = _load_from_path('ai.common.config_utils', _UTILS_DIR / 'config_utils.py')
    utils = types.ModuleType('ai.common.utils')
    utils.parse_bool = config_utils.parse_bool
    utils.config_int = config_utils.config_int
    utils.json_number = _load_from_path('ai.common.json_numbers', _UTILS_DIR / 'json_numbers.py').json_number
    _load_from_path('ai.common.utils.open_tool', _UTILS_DIR / 'open_tool.py')

    sys.modules.update(
        {
            'rocketlib': rocketlib,
            'rocketlib.types': rocketlib_types,
            'ai': ai_pkg,
            'ai.common': common_pkg,
            'ai.common.schema': schema,
            'ai.common.table': table,
            'ai.common.utils': utils,
        }
    )

    tool_args = _load_from_path('ai.common.tool_args', _UTILS_DIR / 'tool_args.py')
    for fn in ('normalize_tool_input', 'require_str', 'require_dict', 'require_int', 'optional_int', 'optional_str'):
        setattr(utils, fn, getattr(tool_args, fn))


@contextmanager
def _scoped_stubs() -> Iterator[None]:
    saved = {name: sys.modules.get(name) for name in _STUB_NAMES}
    own = {name: module for name, module in sys.modules.items() if _own_module(name)}
    for name in own:
        del sys.modules[name]
    _install_stubs()
    try:
        yield
    finally:
        for name, module in saved.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
        for name in [name for name in sys.modules if _own_module(name)]:
            del sys.modules[name]
        sys.modules.update(own)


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
        _load_from_path('ai.common.door_scope_words', _GRAPH_PKG.parent / 'door_scope_words.py')
        iglobal = _load_from_path('nodes.rocketride_graph.IGlobal', _NODE_DIR / 'IGlobal.py')
        pkg = types.ModuleType('nodes.rocketride_graph')
        pkg.__path__ = [str(_NODE_DIR)]
        pkg.IGlobal = iglobal
        sys.modules['nodes.rocketride_graph'] = pkg
        iinstance = _load_from_path('nodes.rocketride_graph.IInstance', _NODE_DIR / 'IInstance.py')
        global _validator_mod
        _validator_mod = _load_from_path('nodes.rocketride_graph.IValidator', _NODE_DIR / 'IValidator.py')
        return iglobal, iinstance


_validator_mod: Any = None


_glb_mod, mod = _load_node()


# ---------------------------------------------------------------------------
# The fake door: NodeGraph's surface, interface §1.6, signatures copied
# ---------------------------------------------------------------------------


class _FakeGraphDoor:
    """A ``NodeGraph`` that records every call. ``refuse`` makes every call raise ``DoorRefused`` with it."""

    def __init__(
        self,
        *,
        graphs=('rocketride', 'other'),
        columns=('n',),
        rows=({'n': 1},),
        schema=None,
        verdict=None,
        refuse: Optional[str] = None,
        schema_error: Optional[BaseException] = None,
    ):
        self._graphs = list(graphs)
        self._columns = list(columns)
        self._rows = [dict(r) if isinstance(r, dict) else list(r) for r in rows]
        self._schema = schema if schema is not None else {'nodes': {}, 'edges': []}
        self._verdict = verdict if verdict is not None else {'valid': True, 'error': None}
        self._refuse = refuse
        self._schema_error = schema_error
        self.calls: List[tuple] = []
        self.scopes: List[Any] = []

    def scope(self, word):
        """This binding's door for ``word`` (the same fake: one database in these tests)."""
        self.scopes.append(word)
        return self

    def _record(self, name: str, *args, **kwargs) -> None:
        self.calls.append((name, args, kwargs))
        if self._refuse is not None:
            raise _DoorRefused(self._refuse)

    def graphs(self):
        self._record('graphs')
        return list(self._graphs)

    def ensure(self, graph):
        self._record('ensure', graph)
        return {'created': graph not in self._graphs}

    def query(self, cypher, params=None, *, graph='rocketride', read_only=True, max_rows=1000, timeout=30):
        self._record('query', cypher, params, graph=graph, read_only=read_only, max_rows=max_rows, timeout=timeout)
        # As the gateway: a read is cut at max_rows, and `more` says it was cut
        rows = [r if isinstance(r, dict) else list(r) for r in self._rows]
        return {'columns': list(self._columns), 'rows': rows[:max_rows], 'more': len(rows) > max_rows}

    def explain(self, cypher, *, graph='rocketride'):
        self._record('explain', cypher, graph=graph)
        return dict(self._verdict)

    def schema(self, graph='rocketride', *, refresh=False):
        self._record('schema', graph, refresh=refresh)
        # As the gateway's backend: a missing graph is a query failure, never an empty schema
        if graph not in self._graphs:
            raise _DoorQueryError(f'the graph {graph!r} does not exist; create it with ensure({graph!r})')
        if self._schema_error is not None:
            raise self._schema_error
        return self._schema

    def info(self):
        self._record('info')
        return {'engine': 'age', 'version': '1.6.0'}

    def close(self):
        pass

    def named(self, name: str) -> List[tuple]:
        """The calls of one method."""
        return [call for call in self.calls if call[0] == name]


class _Lanes:
    """The engine side of an instance: the wired lanes, and the LLM the base asks."""

    def __init__(self, query='MATCH (n) RETURN n', lanes=('text', 'answers')):
        self._query = query
        self._lanes = list(lanes)
        self.text: List[str] = []
        self.answers: List[str] = []
        self.asks: List[Any] = []

    def getListeners(self):
        return self._lanes

    def writeText(self, value):
        self.text.append(value)

    def writeTable(self, value):
        pass

    def writeAnswers(self, answer):
        self.answers.append(str(getattr(answer, 'value', answer)))

    def invoke(self, request):
        self.asks.append(request)
        return types.SimpleNamespace(answer={'isValid': 'true', 'query': self._query})


def _settings(**overrides) -> Dict[str, Any]:
    """One call's settings: the node's values at their schema defaults, overridden per test."""
    settings = {
        'db_description': '',
        'graph': 'rocketride',
        'max_attempts': 2,
        'max_rows': 1000,
        'query_timeout_ms': 30000,
        'allow_execute': False,
        'max_execute_rows': 25000,
        'scope': '@org',
    }
    settings.update(overrides)
    return settings


def _global(scope: str = '@org', **config):
    """The IGlobal started on a control config holding ``scope`` and any other ``config`` keys."""
    glb = _glb_mod.IGlobal()
    glb.config = {'scope': scope, **config}
    glb.beginGlobal()
    return glb


def _instance(
    door: _FakeGraphDoor,
    *,
    scope: str = '@org',
    query: str = 'MATCH (n) RETURN n',
    allow_execute: bool = False,
    **settings,
):
    """One call on a control whose config holds ``scope`` and ``allow_execute``, with the call's ``settings``."""
    inst = mod.IInstance()
    inst.IGlobal = _global(scope, allow_execute=allow_execute)
    # A call's settings carry the control's config too: allow_execute is the control's value
    inst._settings = _settings(allow_execute=allow_execute, **settings)
    inst.graph = door
    inst.instance = _Lanes(query)
    return inst


def _question(text: str):
    return types.SimpleNamespace(type=1, questions=[types.SimpleNamespace(text=text)])


# ---------------------------------------------------------------------------
# The IGlobal holds configuration only
# ---------------------------------------------------------------------------


def test_the_iglobal_holds_only_its_scope_word_and_execute_gate():
    """Before: beginGlobal connected with psycopg2 and kept the client, the AGE version and a schema cache."""
    glb = _global('@Development')
    assert glb.scope == '@Development'
    assert glb.allow_execute is False
    assert set(vars(glb)) - {'config'} == {'scope', 'allow_execute'}


@pytest.mark.parametrize('word', ['@me', '@team', '@org', '@Development'])
def test_every_scope_word_is_kept_as_written(word):
    """The IGlobal keeps the word as configured."""
    assert _global(word).scope == word


def test_an_empty_scope_is_kept_as_org_never_the_callers_own():
    """An empty scope is read as @org, as the setting says: the instances' doors get '@org', not the empty word."""
    assert _global('').scope == '@org'


def test_the_node_reads_no_dsn_no_environment_and_runs_no_age_itself():
    """Before: IGlobal imported psycopg2, ai.common.rocketride_db and ai.common.graph.age, and read the environment."""
    # The import statements, not the prose: the docstrings say where these went
    banned_import = re.compile(
        r'^\s*(?:from|import)\s+(?:psycopg2|ai\.common\.rocketride_db|ai\.common\.graph\.age|depends|os)\b'
    )
    for name in ('IGlobal.py', 'IInstance.py', 'IValidator.py'):
        source = (_NODE_DIR / name).read_text(encoding='utf-8')
        assert [line for line in source.splitlines() if banned_import.match(line)] == [], name
        for banned in ('os.environ', 'resolve_rocketride_dsn', 'psycopg2.connect', 'depends('):
            assert banned not in source, (name, banned)
    # psycopg2 was the node's one dependency; the validator checks the configuration alone (below)
    assert not (_NODE_DIR / 'requirements.txt').exists()


@pytest.mark.parametrize('word', ['', '@me', '@team', '@org', '@Development', '=team/t-1', '=TEAM/t-1'])
def test_a_scope_word_the_door_takes_is_valid_at_save(word):
    validator = _validator_mod.IValidator()
    validator.config = {'scope': word}
    validator.validateConfig()


@pytest.mark.parametrize('word', ['org', 'team', 'user', '@public', '@spec', '@user', '=user/u1', '=org/o1', 'x/y'])
def test_a_scope_the_door_would_refuse_fails_at_save_and_at_start(word):
    # Before: the graph node had no save-time check, so such a scope validated clean and failed at its first call
    validator = _validator_mod.IValidator()
    validator.config = {'scope': word}
    with pytest.raises(_StubConfigError, match='is not a scope word'):
        validator.validateConfig()
    glb = _glb_mod.IGlobal()
    glb.config = {'scope': word}
    with pytest.raises(ValueError, match='is not a scope word'):
        glb.beginGlobal()


def test_the_scope_pattern_is_the_shared_one():
    # The setting's pattern (ECMA) is the text the validator checks (Python): the one in ai.common.door_scope_words
    source = (_NODE_DIR / 'services.json').read_text(encoding='utf-8')
    found = re.search(r'"rocketridegraph\.scope"\s*:\s*\{[^}]*?"pattern"\s*:\s*("(?:[^"\\]|\\.)*")', source)
    assert found is not None
    spec = importlib.util.spec_from_file_location('_door_scope_words', _GRAPH_PKG.parent / 'door_scope_words.py')
    shared = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(shared)
    assert json.loads(found.group(1)) == shared.SCOPE_PATTERN


def test_the_iglobal_opens_nothing_and_has_no_driver_session():
    """The door belongs to the instance (C7): the IGlobal has no session to hand out."""
    glb = _global()
    glb._open_driver({})
    glb._close_driver()
    with pytest.raises(NotImplementedError):
        glb.driver_session()


# ---------------------------------------------------------------------------
# The session: this binding's door for the configured scope
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ('word', 'door_word'),
    [('', '@org'), ('@me', '@me'), ('@team', '@team'), ('@org', '@org'), ('@Development', '@Development')],
)
def test_the_session_is_the_instances_door_for_the_configured_scope(word, door_word):
    """Before: AttributeError, the instance had no _graph_session and the IGlobal held the connection.

    An empty scope reaches the door as @org, as the setting says, never as the empty word (the caller's own).
    """
    door = _FakeGraphDoor()
    inst = _instance(door, scope=word)
    assert inst._graph_session() is door
    assert door.scopes == [door_word]


def test_a_call_cannot_switch_the_scope():
    """The scope is configuration (C3): a caller's settings carrying another word change nothing."""
    door = _FakeGraphDoor()
    inst = _instance(door, scope='@org')
    inst._settings['scope'] = '@team'
    inst.get_schema({})
    assert set(door.scopes) == {'@org'}


# ---------------------------------------------------------------------------
# Each tool's door calls, and its read_only flag
# ---------------------------------------------------------------------------


def test_get_data_reads_the_schema_validates_then_queries_read_only():
    """get_data: schema (before the LLM), explain, then a READ ONLY query asking for the limit, no probe row."""
    door = _FakeGraphDoor()
    inst = _instance(door)

    out = inst.get_data({'question': 'everything', 'limit': 3})

    assert out['valid'] is True and out['rows'] == [{'n': 1}] and out['truncated'] is False
    # The catalog of graphs is read only when a reflection fails
    assert [call[0] for call in door.calls] == ['schema', 'explain', 'query']
    assert door.named('schema')[0][1] == ('rocketride',)
    assert door.named('explain')[0] == ('explain', ('MATCH (n) RETURN n',), {'graph': 'rocketride'})
    name, args, kwargs = door.named('query')[0]
    assert args == ('MATCH (n) RETURN n', None)
    assert kwargs == {'graph': 'rocketride', 'read_only': True, 'max_rows': 3, 'timeout': 30.0}


@pytest.mark.parametrize(
    'matched, limit, max_rows, kept, truncated',
    [
        # The door serves at most 25,000 rows, so no probe row fits past a
        # limit of 25,000. Before the door's `more`, a cut result read as complete
        (30000, 25000, 25000, 25000, True),
        (11, 10, 1000, 10, True),
        (5, 5, 1000, 5, False),
        (5, 10, 1000, 5, False),
        # get_data clamps the limit to max_rows: the cut is at max_rows, and reported
        (30, 50, 20, 20, True),
    ],
)
def test_get_data_takes_truncation_from_the_doors_more_flag(matched, limit, max_rows, kept, truncated):
    """The door is asked for the row limit, never one past it, and its `more` flag is the truncation.

    Before (one probe row asked past the limit, held to 25,000): the door was
    asked for 11, 6, 11 and 21 rows, and at 25,000 the cut result read
    ``truncated: false``.
    """
    door = _FakeGraphDoor(rows=[{'n': i} for i in range(matched)])
    out = _instance(door, max_rows=max_rows).get_data({'question': 'everything', 'limit': limit})

    # Asked for the row limit (the limit clamped to max_rows); fewer may match
    assert door.named('query')[0][2]['max_rows'] == min(limit, max_rows)
    assert out['valid'] is True and out['truncated'] is truncated and out['row_limit'] == min(limit, max_rows)
    # The rows are the door's own, in order: the cut marker never reaches the caller
    assert out['rows'] == [{'n': i} for i in range(kept)]


def test_get_query_validates_without_running_anything():
    door = _FakeGraphDoor()
    assert _instance(door).get_query({'question': 'everything'}) == {'query': 'MATCH (n) RETURN n', 'valid': True}
    assert door.named('query') == []


def test_get_schema_is_the_doors_reflection_in_the_prompts_shape():
    door = _FakeGraphDoor(
        schema={
            'nodes': {'Person': [['name', 'str'], ['age', 'int']]},
            'edges': [{'type': 'KNOWS', 'start': 'Person', 'end': 'Person'}],
        }
    )
    out = _instance(door).get_schema({})
    assert out['labels'] == ['Person']
    assert out['nodes'] == {'Person': [{'property': 'name', 'type': 'str'}, {'property': 'age', 'type': 'int'}]}
    # The gateway's edges are the base's relationships, so the tool's output is unchanged
    assert out['relationships'] == [{'type': 'KNOWS', 'start': 'Person', 'end': 'Person'}]
    assert [call[0] for call in door.calls] == ['schema']


def test_refresh_schema_reflects_again_past_the_gateways_cache():
    door = _FakeGraphDoor(schema={'nodes': {'Person': [['name', 'str']]}, 'edges': []})
    out = _instance(door, graph='other').refresh_schema({})
    assert out['labels'] == ['Person'] and 'refreshed_at' in out
    assert door.calls == [('schema', ('other',), {'refresh': True})]


def test_refresh_schema_of_a_missing_graph_raises_naming_it():
    door = _FakeGraphDoor(graphs=['rocketride'])
    with pytest.raises(RuntimeError, match="'nope' does not exist"):
        _instance(door, graph='nope').refresh_schema({})
    assert [call[0] for call in door.calls] == ['schema', 'graphs']


def test_a_refused_refresh_schema_returns_the_sentence_as_error():
    out = _instance(_FakeGraphDoor(refuse=NO_BROKER)).refresh_schema({})
    assert out == {'error': NO_BROKER, 'labels': [], 'nodes': {}, 'relationships': []}


def test_execute_is_a_write_capable_query_under_the_execute_row_cap():
    """execute: read_only False, max_execute_rows as the cap, params bound, affected_rows the row count."""
    door = _FakeGraphDoor(columns=['id'], rows=[{'id': 1}, {'id': 2}])
    inst = _instance(door, allow_execute=True, max_execute_rows=3, query_timeout_ms=1500)

    out = inst.execute(
        {'query': 'UNWIND $rows AS r CREATE (i:Item {id: r.id}) RETURN i.id AS id', 'params': {'rows': [1, 2]}}
    )

    assert out == {'rows': [{'id': 1}, {'id': 2}], 'affected_rows': 2}
    name, args, kwargs = door.named('query')[0]
    assert args[1] == {'rows': [1, 2]}
    assert kwargs == {'graph': 'rocketride', 'read_only': False, 'max_rows': 3, 'timeout': 1.5}


def test_execute_stays_gated_by_allow_execute():
    door = _FakeGraphDoor()
    with pytest.raises(ValueError, match='allow_execute'):
        _instance(door).execute({'query': 'CREATE (n:Item)'})
    assert door.calls == []


def test_a_call_cannot_turn_execute_on():
    """The gate is the control's config, as the scope is: a call's settings saying allow_execute=true reach no door."""
    door = _FakeGraphDoor()
    inst = _instance(door)
    # A call's settings that say otherwise
    inst._settings['allow_execute'] = True
    with pytest.raises(ValueError, match='allow_execute'):
        inst.execute({'query': 'MATCH (n) DETACH DELETE n'})
    assert door.calls == []


def test_the_base_execute_path_refuses_when_the_control_says_off_whatever_the_call_sends():
    """The shared graph base's own check (``allow_execute(self.settings)``) refuses, before any hook runs.

    The control's config says off and the call's params say on. The engine's overlay refuses the
    call's value (the gate is no param), so the call's settings are the control's and the base
    refuses through its own path: ``_run_query_raw`` (which holds the node's second check) is a
    recorder here and is never reached, and the door is never opened.
    """
    from rocketlib.config import ConfigError

    from .framework.controls import resolved_config

    control = resolved_config('rocketride.rocketride_graph', {'allow_execute': False})
    with pytest.raises(ConfigError):
        control.overlay({'allow_execute': True})

    door = _FakeGraphDoor()
    inst = _instance(door)
    raw = []
    inst.IGlobal._run_query_raw = lambda query, **kw: raw.append(query) or {'rows': [], 'affected_rows': 0}
    # The call's settings as the engine serves them: the control's config with no param of the call
    inst._settings = control.overlay({})

    # The execute tool: the base's check at the top of execute()
    with pytest.raises(ValueError, match='execute tool is disabled'):
        inst.execute({'query': 'CREATE (n:Item)'})

    # The QuestionType.EXECUTE lane: the base's check at the top of _answerExecute()
    _WARNINGS.clear()
    inst._answerExecute('MATCH (n) DETACH DELETE n', ['text', 'answers'])

    assert raw == [] and door.calls == [] and door.scopes == []
    assert inst.instance.text == [] and inst.instance.answers == []
    assert any('QuestionType.EXECUTE is disabled' in w for w in _WARNINGS)


def test_allow_execute_is_the_controls_config():
    """The control's config holds allow_execute (it is no longer a param it refuses), and the IGlobal reads it."""
    from .framework.controls import control_config

    assert control_config('rocketride.rocketride_graph', {'allow_execute': True}).allow_execute is True
    assert 'param' not in _services()['propertyDefinitions']['rocketridegraph.allow_execute']
    assert _global(allow_execute=True).allow_execute is True


@pytest.mark.parametrize('config', [{}, {'allow_execute': None}, {'allow_execute': False}, {'allow_execute': 'true'}])
def test_execute_is_off_unless_the_config_turns_it_on(config):
    """Only an explicit true turns raw Cypher on: a missing key, None or anything else keeps it off."""
    assert _global(**config).allow_execute is False


def test_the_questions_lane_reads_read_only_even_with_execute_allowed():
    """The lane has no raw path: allow_execute opens the execute tool only, never a write off the lane."""
    door = _FakeGraphDoor()
    inst = _instance(door, allow_execute=True)

    inst.writeQuestions(_question('CREATE (n:Item) RETURN 1 AS n'))

    flags = [call[2]['read_only'] for call in door.named('query')]
    assert flags == [True]
    # The lane path reads under the call's max_rows: no limit, no probe row
    assert door.named('query')[0][2]['max_rows'] == 1000


def test_the_questions_lane_writes_a_cut_result_as_its_rows_alone():
    """The lane path has no limit: a result the door cut at max_rows is its rows, with no cut marker among them."""
    door = _FakeGraphDoor(rows=[{'n': i} for i in range(3)])
    inst = _instance(door, max_rows=2)

    inst.writeQuestions(_question('everything'))

    assert door.named('query')[0][2]['max_rows'] == 2
    assert inst.instance.text == [str([{'n': 0}, {'n': 1}])]


def test_dialect_needs_no_door():
    door = _FakeGraphDoor()
    assert _instance(door).dialect({}) == {'dialect': 'age'}
    assert door.calls == [] and door.scopes == []


def test_rows_in_column_order_become_objects():
    door = _FakeGraphDoor(columns=['who', 'since'], rows=[['alice', 2019]])
    inst = _instance(door, allow_execute=True)
    assert inst.execute({'query': 'MATCH (a)-[r]->() RETURN a.name AS who, r.since AS since'})['rows'] == [
        {'who': 'alice', 'since': 2019}
    ]


# ---------------------------------------------------------------------------
# The graph name: a per-call parameter with a config default
# ---------------------------------------------------------------------------


def test_every_door_call_names_the_calls_graph():
    door = _FakeGraphDoor()
    inst = _instance(door, graph='other', allow_execute=True)

    inst.get_data({'question': 'everything'})
    inst.execute({'query': 'CREATE (n:Item)'})

    assert door.named('schema')[0][1] == ('other',)
    assert {call[2]['graph'] for call in door.named('explain') + door.named('query')} == {'other'}


def test_a_missing_graph_fails_the_call_naming_it_and_creates_nothing():
    door = _FakeGraphDoor(graphs=['rocketride'])
    inst = _instance(door, graph='nope')
    with pytest.raises(RuntimeError, match="'nope' does not exist"):
        inst.get_query({'question': 'everything'})
    # The failed reflection sent the node to the catalog; nothing was created, no LLM was asked
    assert [call[0] for call in door.calls] == ['schema', 'graphs']
    assert door.named('ensure') == [] and inst.instance.asks == []


# ---------------------------------------------------------------------------
# Validation and reflection failures
# ---------------------------------------------------------------------------


def test_validation_returns_the_doors_verdict():
    door = _FakeGraphDoor(verdict={'valid': False, 'error': 'syntax error at MATCHX'})
    glb = _global()
    assert glb._validate_query('MATCHX (n)', session=door, settings=_settings()) == (False, 'syntax error at MATCHX')


def test_validation_reads_a_refused_statement_as_a_verdict():
    """A statement the database refuses is a repairable verdict for the LLM loop, not a failure."""

    class _Failing(_FakeGraphDoor):
        def explain(self, cypher, *, graph='rocketride'):
            raise _DoorQueryError('unbounded_var_length: add an upper bound', kind='query')

    ok, error = _global()._validate_query('MATCH (a)-[*]->(b) RETURN a', session=_Failing(), settings=_settings())
    assert ok is False and 'unbounded_var_length' in error


@pytest.mark.parametrize('kind', ['busy', 'timeout'])
def test_a_memory_refusal_during_explain_is_raised_never_read_as_an_invalid_query(kind):
    """
    Failing first: the graph door's memory refusal was returned as (False, words), "the Cypher is
    invalid", into the model's repair loop, which then rewrote a valid query.
    """
    words = "The server's memory for door results is held by other work; ask again shortly."

    class _Held(_FakeGraphDoor):
        def explain(self, cypher, *, graph='rocketride'):
            raise _DoorMemoryError(words, kind=kind)

    with pytest.raises(_DoorMemoryError) as raised:
        _global()._validate_query('MATCH (n) RETURN n', session=_Held(), settings=_settings())
    assert raised.value.kind == kind and str(raised.value) == words


def test_a_reflection_the_database_refuses_degrades_to_an_empty_schema():
    door = _FakeGraphDoor(schema_error=_DoorQueryError('permission denied for ag_label'))
    _WARNINGS.clear()
    assert _global().schema_for(_settings(), session=door) == {'nodes': {}, 'relationships': []}
    assert any('schema reflection failed' in w for w in _WARNINGS)


def test_a_malformed_schema_reply_is_refused_not_guessed():
    door = _FakeGraphDoor(schema={'nodes': {'Person': [{'name': 'x'}]}, 'edges': []})
    with pytest.raises(ValueError, match='not \\[name, type\\]'):
        _global().schema_for(_settings(), session=door)


# ---------------------------------------------------------------------------
# OSS without a broker: every call is refused, and the user gets the sentence
# ---------------------------------------------------------------------------


def test_a_refused_door_answers_every_tool_with_the_sentence_and_asks_no_llm():
    """Before: the refusal escaped every tool as an exception."""
    door = _FakeGraphDoor(refuse=NO_BROKER)
    inst = _instance(door)

    assert inst.get_query({'question': 'everything'}) == {'error': NO_BROKER, 'valid': False}
    assert inst.get_data({'question': 'everything'}) == {'error': NO_BROKER, 'valid': False}
    assert inst.get_schema({}) == {'error': NO_BROKER, 'labels': [], 'nodes': {}, 'relationships': []}
    assert inst.instance.asks == []


def test_a_refused_execute_raises_the_refusal_with_its_sentence():
    inst = _instance(_FakeGraphDoor(refuse=NO_BROKER), allow_execute=True)
    with pytest.raises(_DoorRefused) as raised:
        inst.execute({'query': 'CREATE (n:Item)'})
    assert raised.value.args[0] == NO_BROKER


def test_a_refused_lane_question_writes_the_sentence_to_the_lanes():
    """Before: the lane handler only logged it, so the user saw nothing."""
    inst = _instance(_FakeGraphDoor(refuse=NO_BROKER), allow_execute=True)
    inst.writeQuestions(_question('everything'))
    assert inst.instance.text == [NO_BROKER]
    assert len(inst.instance.answers) == 1 and NO_BROKER in inst.instance.answers[0]


def test_a_refusal_is_never_read_as_a_validation_verdict():
    """A refused EXPLAIN must not send the LLM round its repair loop: it passes through."""

    class _Refusing(_FakeGraphDoor):
        def explain(self, cypher, *, graph='rocketride'):
            raise _DoorRefused(NO_BROKER)

    with pytest.raises(_DoorRefused):
        _global()._validate_query('MATCH (n) RETURN n', session=_Refusing(), settings=_settings())


def test_only_a_refusal_is_read_as_one():
    inst = _instance(_FakeGraphDoor())
    assert inst._refusal(_DoorRefused(NO_BROKER)) == NO_BROKER
    assert inst._refusal(_DoorQueryError('syntax error')) is None
    assert inst._refusal(_DoorError('this process has no data channel')) is None


# ---------------------------------------------------------------------------
# The scope schema (services.json)
# ---------------------------------------------------------------------------


def _services() -> Dict[str, Any]:
    """The node's services.json, its // comments and trailing commas removed."""
    text = (_NODE_DIR / 'services.json').read_text(encoding='utf-8')
    out: List[str] = []
    i, in_string = 0, False
    while i < len(text):
        c = text[i]
        if in_string:
            out.append(c)
            if c == '\\':
                out.append(text[i + 1])
                i += 2
                continue
            in_string = c != '"'
            i += 1
            continue
        if c == '"':
            in_string = True
        elif text.startswith('//', i):
            while i < len(text) and text[i] != '\n':
                i += 1
            continue
        out.append(c)
        i += 1
    return json.loads(re.sub(r',(\s*[}\]])', r'\1', ''.join(out)))


def test_the_scope_is_one_word_defaulting_to_org_and_target_is_gone():
    """Before: an org/team/user enum defaulting to 'org', with a hidden target beside it."""
    services = _services()
    scope = services['propertyDefinitions']['rocketridegraph.scope']
    assert scope['type'] == 'string' and scope['default'] == '@org'
    assert 'enum' not in scope and not scope.get('param')
    assert 'rocketridegraph.target' not in services['propertyDefinitions']
    assert 'rocketridegraph.target' not in services['properties']


@pytest.mark.parametrize(
    'word', ['', '@org', '@ORG', '@team', '@Team', '@me', '@Development', '@my team', '=team/t1', '=Team/t-1']
)
def test_the_scope_pattern_accepts_the_resolvers_words(word):
    pattern = _services()['propertyDefinitions']['rocketridegraph.scope']['pattern']
    assert re.search(pattern, word)


@pytest.mark.parametrize(
    'word',
    [
        'org',
        'team',
        'user',
        '@spec',
        '@PUBLIC',
        '@user',
        '=user/u1',
        '=org/o1',
        '=team/',
        '=team/a/b',
        '=team/a\\b',
        '@a/b',
        '@a\\b',
        '@',
        '@@x',
    ],
)
def test_the_scope_pattern_refuses_old_values_and_what_the_resolver_refuses(word):
    pattern = _services()['propertyDefinitions']['rocketridegraph.scope']['pattern']
    assert not re.search(pattern, word)


def test_the_graph_is_a_per_call_parameter_defaulting_to_rocketride():
    graph = _services()['propertyDefinitions']['rocketridegraph.graph']
    assert graph['param'] is True and graph['default'] == 'rocketride'


# ---------------------------------------------------------------------------
# read_query: the door's read, its vertex/edge/path shapes read back as entities
# ---------------------------------------------------------------------------


def _vertex(vid, name):
    return {'id': vid, 'label': 'Person', 'properties': {'name': name}}


def test_read_query_reads_the_doors_path_shape_as_a_path_with_its_direction():
    """The door decodes ::path to its vertex/edge list; read_query gives it back as a path, direction kept."""
    big = 2**53 + 1
    carol, bob = _vertex(big, 'carol'), _vertex(2, 'bob')
    knows = {'id': 7, 'label': 'KNOWS', 'start_id': 2, 'end_id': big, 'properties': {}}
    # m and s are maps, not entities (a key short, a string id); z is a zero-length path, one vertex;
    # vs and es do not alternate vertex and edge, so they stay lists (collect(n), relationships(p))
    row = {'p': [carol, knows, bob], 'm': {'id': 1, 'label': 'x'}, 's': {**bob, 'id': 'x'}, 'z': [bob]}
    row |= {'vs': [bob, carol, bob], 'es': [knows] * 3}
    door = _FakeGraphDoor(columns=tuple(row), rows=[row])
    out = _instance(door).read_query({'query': "MATCH p = (:Person {name: 'carol'})<-[:KNOWS]-() RETURN p"})

    (call,) = door.named('query')
    assert call[2]['read_only'] is True
    assert out['valid'] is True and out['truncated'] is False
    assert out['rows'] == [
        {
            'p': {'kind': 'path', 'nodes': [str(big), '2'], 'relationships': ['7']},
            'm': {'id': 1, 'label': 'x'},
            's': {**bob, 'id': 'x'},
            'z': [{'kind': 'node', 'id': '2'}],
            'vs': [{'kind': 'node', 'id': i} for i in ('2', str(big), '2')],
            'es': [{'kind': 'relationship', 'id': '7'}] * 3,
        }
    ]
    assert out['relationships'] == [{'id': '7', 'type': 'KNOWS', 'start': '2', 'end': str(big), 'properties': {}}]
    assert [n['properties']['name'] for n in out['nodes']] == ['carol', 'bob']


@pytest.mark.parametrize(
    'matched, limit, max_rows, kept, truncated',
    [(11, 10, 1000, 10, True), (10, 10, 1000, 10, False), (30, 50, 20, 20, True), (20, 50, 20, 20, False)],
)
def test_read_query_flags_a_cut_within_the_doors_ceiling(matched, limit, max_rows, kept, truncated):
    """One row past the limit is asked for, never past max_rows; the door's `more` flags a cut at max_rows."""
    door = _FakeGraphDoor(rows=[{'n': _vertex(i, str(i))} for i in range(matched)])
    out = _instance(door, max_rows=max_rows).read_query({'query': 'MATCH (n) RETURN n', 'limit': limit})

    assert door.named('query')[0][2]['max_rows'] == min(limit + 1, max_rows)
    assert out['valid'] is True and out['row_limit'] == min(limit, max_rows)
    assert out['truncated'] is truncated and len(out['rows']) == kept and len(out['nodes']) == kept
    assert {} not in out['rows']


def test_read_query_refuses_a_write_before_the_door_is_called():
    door = _FakeGraphDoor()
    out = _instance(door, allow_execute=True).read_query({'query': "CREATE (n:Person {name: 'x'}) RETURN n"})
    assert out['valid'] is False and 'reads only' in out['error'] and out['nodes'] == []
    assert door.named('query') == []
