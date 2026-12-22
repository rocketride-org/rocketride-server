# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""Unit tests for the tool_laserdata_memory node.

Pure-Python: no server, no engine, no real laser-sdk. The node module is
imported under composable stubs for ``rocketlib`` and ``ai.common.*`` so the
relative ``from .IGlobal import IGlobal`` resolves without the engine runtime.
laser-sdk itself is never imported (the node imports it lazily inside the
connect coroutine); tests exercise the SDK boundary through fake Laser/Memory
objects instead.

Covers:
* ``beginGlobal`` — CONFIG-mode skip, required connection string (+ env
  fallback), numeric clamps, boolean guards.
* the async→sync bridge — real daemon-thread loop, timeout mapping,
  not-open guard, single-flight lazy connect.
* ``endGlobal`` — connection close, loop shutdown, secret clearing.
* ``remember`` / ``recall`` / ``improve`` / ``forget`` — input validation,
  namespace resolution (config default, override gating), verbatim payload,
  limit clamping, result shaping, and error mapping to RuntimeError.
* the scope's namespace — the stored topic is qualified by the prefix kept in
  the ``.node-storage`` the files door reaches, the caller's own by default
  (created once with the store's atomic create-if-absent, one value for every
  pipeline of the caller), never by the caller's identity; resolving it
  spends the call's op_timeout.
"""

from __future__ import annotations

import asyncio
import sys
import threading
import time
import types
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

_NODE_DIR = Path(__file__).resolve().parent.parent.parent / 'src' / 'nodes' / 'tool_laserdata_memory'


# ---------------------------------------------------------------------------
# Import scaffolding: build FRESH stubs unconditionally. Never read the object
# already in sys.modules — the _saved_core save/restore below restores the real
# one, so a fresh stub can't leak even without the engine loaded.
# ---------------------------------------------------------------------------


def _tool_function(**_meta):
    """Stub @tool_function decorator that records metadata and returns the function."""

    def wrap(fn):
        """Attach tool metadata to the wrapped function and return it."""
        fn.__tool_meta__ = _meta
        return fn

    return wrap


def _ensure_rocketlib() -> None:
    """Install a fresh rocketlib stub so the node imports without the engine."""
    # The real base: its ``config`` property resolves self.glb.connConfig against
    # the engine's schema for tool_laserdata_memory (rocketlib.filters is never stubbed).
    import importlib

    from rocketlib.filters import NO_CALLER, IGlobalBase

    mod = types.ModuleType('rocketlib')
    # An instance with no binding caller answers self.caller as the real base does
    mod.IInstanceBase = type('IInstanceBase', (), {'caller': NO_CALLER})
    mod.IGlobalBase = IGlobalBase
    mod.engine = importlib.import_module('rocketlib.engine')
    mod.config = importlib.import_module('rocketlib.config')
    mod.tool_function = _tool_function
    for name in ('debug', 'error', 'warning'):
        setattr(mod, name, lambda *a, **k: None)
    sys.modules['rocketlib'] = mod


def _passthrough(args, tool_name=None):
    """Identity stand-in for normalize_tool_input (returns dict args unchanged)."""
    return args if isinstance(args, dict) else {}


def _require_str(args, key, *, tool_name=''):
    """Faithful stub of ai.common.utils.require_str (same contract + wording)."""
    val = args.get(key)
    if not isinstance(val, str) or not val.strip():
        prefix = f'{tool_name}: ' if tool_name else ''
        raise ValueError(f'{prefix}"{key}" is required and must be a non-empty string')
    return val.strip()


def _optional_str(args, key, *, default=None, tool_name=''):
    """Faithful stub of ai.common.utils.optional_str."""
    if key not in args or args[key] is None:
        return default
    val = args[key]
    if not isinstance(val, str):
        prefix = f'{tool_name}: ' if tool_name else ''
        raise ValueError(f'{prefix}"{key}" must be a string')
    return val


def _int_arg(args, key, *, default, lo, hi, tool_name=''):
    """Faithful stub of ai.common.utils.int_arg (clamps; rejects bool/non-int)."""
    value = args.get(key)
    if value is None:
        value = default
    if isinstance(value, bool) or not isinstance(value, int):
        prefix = f'{tool_name}: ' if tool_name else ''
        raise ValueError(f'{prefix}"{key}" must be an integer')
    return max(lo, min(value, hi))


def _config_int(cfg, key, default, *, min_value=None, max_value=None):
    """Faithful stub of ai.common.utils.config_int (<=0/malformed -> default, then clamp)."""
    raw = cfg.get(key)
    if raw is None:
        val = default
    else:
        try:
            val = int(raw)
            if val <= 0:
                val = default
        except (TypeError, ValueError):
            val = default
    if min_value is not None:
        val = max(val, min_value)
    if max_value is not None:
        val = min(val, max_value)
    return val


def _ensure_ai_common() -> None:
    """Install fresh ``ai.common.*`` stubs so the node imports without the engine."""
    for name in ('ai', 'ai.common', 'ai.common.utils'):
        sys.modules[name] = types.ModuleType(name)
    # Mark containers as packages so sub-imports resolve even if not pre-inserted.
    sys.modules['ai'].__path__ = []
    sys.modules['ai.common'].__path__ = []
    utils = sys.modules['ai.common.utils']
    utils.normalize_tool_input = _passthrough
    utils.require_str = _require_str
    utils.optional_str = _optional_str
    utils.int_arg = _int_arg
    utils.config_int = _config_int


def _ensure_pkg() -> None:
    """Register a tool_laserdata_memory package pointing at the node source directory."""
    if 'tool_laserdata_memory' not in sys.modules:
        pkg = types.ModuleType('tool_laserdata_memory')
        pkg.__path__ = [str(_NODE_DIR)]
        sys.modules['tool_laserdata_memory'] = pkg


# Stub engine-only deps just long enough to import the node, then restore
# sys.modules so these stubs never leak to sibling tests.
_CORE_STUBS = (
    'rocketlib',
    'ai',
    'ai.common',
    'ai.common.utils',
)
_saved_core = {_name: sys.modules.get(_name) for _name in _CORE_STUBS}
# The node package alias and the modules built under it, against the stubs: put back too
_saved_core.update(
    {
        _n: _m
        for _n, _m in sys.modules.items()
        if _n == 'tool_laserdata_memory' or _n.startswith('tool_laserdata_memory.')
    }
)

_ensure_rocketlib()
_ensure_ai_common()
_ensure_pkg()

try:
    from tool_laserdata_memory import IGlobal as IGlobalMod  # noqa: E402
    from tool_laserdata_memory import IInstance as IInstanceMod  # noqa: E402
    from tool_laserdata_memory.IGlobal import IGlobal  # noqa: E402
    from tool_laserdata_memory.IInstance import NAMESPACE_PATH, IInstance, _shape_items  # noqa: E402
finally:
    for _name in [_n for _n in sys.modules if _n == 'tool_laserdata_memory' or _n.startswith('tool_laserdata_memory.')]:
        _saved_core.setdefault(_name, None)
    for _name, _mod in _saved_core.items():
        if _mod is None:
            sys.modules.pop(_name, None)
        else:
            sys.modules[_name] = _mod


# ---------------------------------------------------------------------------
# Fakes for the laser-sdk boundary
# ---------------------------------------------------------------------------


class FakeItem:
    """Attribute-bag standing in for laser_sdk.MemoryItem."""

    def __init__(self, **kw):
        self.id = kw.get('id', '01TEST')
        self.text = kw.get('text', 'a fact')
        self.score = kw.get('score')
        self.conversation_id = kw.get('conversation_id')
        self.kind = kw.get('kind')
        self.payload = kw.get('payload')


class FakeMemory:
    """Records SDK memory calls and returns canned results."""

    def __init__(self, state, namespace):
        self.state = state
        self.namespace = namespace

    async def remember(self, payload, **kwargs):
        self.state['calls'].append(('remember', self.namespace, payload, kwargs))
        exc = self.state.get('raise')
        if exc:
            raise exc
        return self.state.get('memory_id', '01MEM')

    async def recall(self, **kwargs):
        self.state['calls'].append(('recall', self.namespace, kwargs))
        exc = self.state.get('raise')
        if exc:
            raise exc
        return self.state.get('items', [])

    async def improve(self, memory_id, weight, **kwargs):
        self.state['calls'].append(('improve', self.namespace, memory_id, weight, kwargs))
        exc = self.state.get('raise')
        if exc:
            raise exc
        return self.state.get('feedback_id', '01FB')

    async def forget(self, memory_id, **kwargs):
        self.state['calls'].append(('forget', self.namespace, memory_id, kwargs))
        exc = self.state.get('raise')
        if exc:
            raise exc
        return None


class FakeLaser:
    """Records namespace lookups and connection close."""

    def __init__(self, state):
        self.state = state

    def memory(self, namespace):
        return FakeMemory(self.state, namespace)

    async def __aexit__(self, *_exc):
        self.state['closed'] = True


class StubGlobal:
    """IGlobal stand-in for IInstance tests: drives coroutines synchronously, records each wait budget."""

    def __init__(self, state):
        self.state = state
        self.connection_string = 'iggy:laser@localhost:8090'

    def run(self, coro, *, timeout):
        self.state.setdefault('timeouts', []).append(timeout)
        return asyncio.run(coro)

    def get_laser(self, *, timeout):
        self.state.setdefault('connect_timeouts', []).append(timeout)
        return FakeLaser(self.state)


# ---------------------------------------------------------------------------
# Fakes for the owner's storage doors
# ---------------------------------------------------------------------------

#: The prefix the default fake file store holds: what an earlier call of the owner minted.
OWNER_PREFIX = 'owner-ns-1'


class FakeFiles:
    """The owner's file store (``self.files``): JSON documents by path, and every create asked for."""

    def __init__(self, docs=None):
        """Start with ``docs`` (path -> JSON value) and no creates."""
        # The documents, each create asked for (path, created), and a lock making the create atomic
        # as the store's backend does, for tests that race two threads on one store
        self.docs = dict(docs or {})
        self.creates = []
        self._lock = threading.Lock()

    def stat(self, path):
        """Whether ``path`` holds a document, as the real door answers it."""
        return {'exists': path in self.docs}

    def get_json(self, path):
        """The document at ``path``."""
        return self.docs[path]

    def create_json(self, path, value):
        """Store ``value`` at ``path`` only when no document is there, atomically; whether this call created it."""
        # The check and the store under one lock: of racing creates exactly one stores its value
        with self._lock:
            created = path not in self.docs
            if created:
                self.docs[path] = value
            self.creates.append((path, created))
        return created


class SlowFiles(FakeFiles):
    """An owner's file store whose every request takes ``delay`` seconds, as a loaded server's does."""

    def __init__(self, docs=None, delay=0.0):
        """Start with ``docs``; each request then waits ``delay`` before it answers."""
        super().__init__(docs)
        self.delay = delay

    def stat(self, path):
        """The stat, after the delay."""
        time.sleep(self.delay)
        return super().stat(path)

    def get_json(self, path):
        """The read, after the delay."""
        time.sleep(self.delay)
        return super().get_json(path)


class RacingFiles(FakeFiles):
    """
    One owner's file store shared by the first calls of two pipelines, made to race.

    Every stat is answered as the store holds the path at that moment, then
    waits for the other pipeline's call to make its own stat of the same
    step, so both calls see no prefix before either proposes one: the worst
    interleaving two concurrent first calls can meet. ``done`` lets the
    other call run alone once one has finished.
    """

    def __init__(self, docs=None):
        """Start with ``docs`` and a two-party barrier the calls meet at."""
        # The documents, then the meeting point (bounded, so a call that took another path fails
        # the test instead of hanging it)
        super().__init__(docs)
        self._barrier = threading.Barrier(2, timeout=5)

    def stat(self, path):
        """The answer as of now, given only once the other call has asked too."""
        # The answer is read before the meeting, so neither call can act on it before both have it
        with self._lock:
            exists = path in self.docs
        try:
            self._barrier.wait()
        except threading.BrokenBarrierError:
            pass
        return {'exists': exists}

    def done(self):
        """One call has finished: the other no longer waits for it."""
        self._barrier.abort()


# ---------------------------------------------------------------------------
# Fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _pin_normalizer(monkeypatch):
    """Pin the input normalizer to a passthrough per test (scoped + auto-restored)."""
    monkeypatch.setattr(IInstanceMod, 'normalize_tool_input', _passthrough)


def _instance(state=None, files=None, **overrides):
    """An IInstance bound to a StubGlobal, the scope's files and the call's settings: (instance, call state)."""
    # The node over a stand-in control that records every SDK call into ``state``
    state = state if state is not None else {'calls': []}
    inst = IInstance()
    inst.IGlobal = StubGlobal(state)
    # The scope's node storage: by default one holding the prefix an earlier call created
    inst.files = files if files is not None else FakeFiles({NAMESPACE_PATH: {'namespace': OWNER_PREFIX}})
    if 'connection_string' in overrides:
        # The connection is the control's
        inst.IGlobal.connection_string = overrides.pop('connection_string')
    # The namespace, its override gate, the recall defaults and the timeout are the call's settings
    inst.settings = SimpleNamespace(
        **{
            'namespace': 'ns-default',
            'allow_namespace_override': True,
            'folded': True,
            'recall_limit': 10,
            'op_timeout': 30,
            **overrides,
        }
    )
    return inst, state


def _depends_stub():
    """Fresh no-op ``depends`` module."""
    mod = types.ModuleType('depends')
    mod.depends = lambda *_a, **_k: None
    return mod


def _conn_config(flat: dict) -> dict:
    """Nest a flat test config into the stored shape: the connection string lives under its deployment branch."""
    profile = flat.get('profile', 'local')
    nested = {key: value for key, value in flat.items() if key != 'connection_string'}
    if 'connection_string' in flat:
        nested[profile] = {'connection_string': flat['connection_string']}
    return nested


def _real_global(monkeypatch, cfg):
    """Build a real IGlobal and run beginGlobal on the stored config ``cfg`` (resolved through the engine's schema)."""
    monkeypatch.setitem(sys.modules, 'depends', _depends_stub())
    glb = IGlobal()
    glb.glb = SimpleNamespace(logicalType='rocketride.tool_laserdata_memory', connConfig=_conn_config(cfg))
    glb.beginGlobal()
    return glb


@pytest.fixture
def bridge(monkeypatch):
    """A real, begun IGlobal (live bridge loop) that is always torn down."""
    glbs = []

    def make(cfg=None, **kw):
        glb = _real_global(monkeypatch, cfg or {'connection_string': 'iggy:laser@localhost:8090'}, **kw)
        glbs.append(glb)
        return glb

    yield make
    for glb in glbs:
        glb.endGlobal()


# ---------------------------------------------------------------------------
# IGlobal - config
# ---------------------------------------------------------------------------


def test_begin_global_requires_connection_string(monkeypatch):
    """The schema requires the selected deployment's connection string; the resolver names the leaf."""
    from rocketlib.config import ConfigError

    with pytest.raises(ConfigError, match='"local.connection_string" is required'):
        _real_global(monkeypatch, {'connection_string': ''})


def test_begin_global_has_no_process_env_fallback(monkeypatch):
    """The connection string arrives through the node config only."""
    from rocketlib.config import ConfigError

    monkeypatch.setenv('LASER_CONNECTION_STRING', 'iggy:laser@envhost:8090')
    with pytest.raises(ConfigError, match='connection_string'):
        _real_global(monkeypatch, {})


def test_begin_global_reads_the_cloud_branch(bridge):
    glb = bridge(cfg={'profile': 'cloud', 'connection_string': 'u:p@acme.laserdata.cloud:8090'})
    assert glb.connection_string == 'u:p@acme.laserdata.cloud:8090'


def test_begin_global_unset_leaves_mean_the_defaults(bridge):
    glb = bridge()
    assert glb.stream == 'rocketride-memory'
    # The recall defaults are a call's settings: a call with no params reads the schema defaults
    settings = glb._resolved()
    assert (settings.recall_limit, settings.op_timeout) == (10, 30)
    assert settings.folded is True
    assert settings.allow_namespace_override is True


def test_the_control_config_refuses_the_call_settings(bridge):
    from rocketlib.config import ConfigError

    glb = bridge()
    for key in ('namespace', 'allow_namespace_override', 'folded', 'recall_limit', 'op_timeout'):
        with pytest.raises(ConfigError):
            getattr(glb.config, key)


def test_one_control_serves_calls_with_their_own_options():
    """One control (one bridge, one connection) serves calls with their own timeout, limit and namespace."""
    state = {'calls': []}
    first, _ = _instance(state)
    second, _ = _instance(state, op_timeout=5, recall_limit=3, namespace='team-b')
    second.IGlobal = first.IGlobal
    first.remember({'content': 'a fact'})
    second.remember({'content': 'a fact'})
    second.recall({})
    # Each call's connect and operation draw on that call's own op_timeout
    assert state['connect_timeouts'] == pytest.approx([30, 5, 5], abs=1)
    assert state['timeouts'] == pytest.approx([30, 5, 5], abs=1)
    assert first._public_namespace({}, 'remember') == 'ns-default'
    assert second._public_namespace({}, 'remember') == 'team-b'


@pytest.mark.parametrize(
    ('key', 'value'),
    [
        ('recall_limit', 500),
        ('recall_limit', 0),
        ('recall_limit', 'lots'),
        ('op_timeout', 1),
        ('op_timeout', 0),
        ('op_timeout', 'forever'),
        ('folded', 'nope'),
        ('allow_namespace_override', 'nope'),
    ],
)
def test_begin_global_rejects_values_outside_the_schema(monkeypatch, key, value):
    """The schema bounds replace the old clamps: a bad value is a hard error naming the key."""
    from rocketlib.config import ConfigError

    with pytest.raises(ConfigError, match=f'"{key}"'):
        _real_global(monkeypatch, {'connection_string': 'iggy:laser@localhost:8090', key: value})


def test_begin_global_reads_stream(bridge, monkeypatch):
    glb = bridge(cfg={'connection_string': 'iggy:laser@localhost:8090', 'stream': 'shared-memory'})
    assert glb.stream == 'shared-memory'
    streams = []

    async def fake_connect(_conn, stream):
        streams.append(stream)
        return FakeLaser({'calls': []})

    monkeypatch.setattr(IGlobalMod, '_connect', fake_connect)
    glb.get_laser(timeout=30)
    assert streams == ['shared-memory']  # pinned at connect for laser.memory()


# ---------------------------------------------------------------------------
# IGlobal - bridge
# ---------------------------------------------------------------------------


def test_run_executes_on_bridge_loop(bridge):
    glb = bridge()

    async def where():
        return threading.current_thread().name

    assert glb.run(where(), timeout=30) == 'tool_laserdata_memory-loop'


@pytest.fixture
def delayed_bridge():
    allow_start = threading.Event()
    original_run_loop = IGlobal._run_loop

    def delayed_run_loop(glb, loop, owner):
        if allow_start.wait(timeout=5):
            original_run_loop(glb, loop, owner)

    glb = IGlobal()
    glb._closing = False
    glb._pending = set()
    glb._pending_lock = threading.Lock()
    glb._connect_lock = threading.Lock()
    glb._loop = asyncio.new_event_loop()
    glb._loop_started = threading.Event()
    glb._loop.call_soon(glb._loop_started.set)
    glb._loop_owner = threading.Lock()
    glb._loop_thread = threading.Thread(
        target=delayed_run_loop,
        args=(glb, glb._loop, glb._loop_owner),
        name='tool_laserdata_memory-loop',
        daemon=True,
    )
    glb._loop_thread.start()
    running = threading.Event()
    glb._loop.call_soon_threadsafe(running.set)
    yield glb, allow_start
    allow_start.set()
    assert running.wait(timeout=2)
    glb.endGlobal()


def test_first_dispatch_waits_for_bridge_loop(delayed_bridge, monkeypatch):
    glb, allow_start = delayed_bridge
    checked_before_start = threading.Event()
    real_is_running = glb._loop.is_running

    def observed_is_running():
        running = real_is_running()
        if not running:
            checked_before_start.set()
        return running

    monkeypatch.setattr(glb._loop, 'is_running', observed_is_running)
    with ThreadPoolExecutor(max_workers=1) as pool:
        call = pool.submit(glb.run, _immediate('served'), timeout=5)
        try:
            assert checked_before_start.wait(timeout=2)
        finally:
            allow_start.set()
        assert call.result(timeout=3) == 'served'


def test_startup_timeout_never_dispatches_the_coroutine(delayed_bridge):
    glb, allow_start = delayed_bridge
    dispatched = []

    async def record():
        dispatched.append(True)

    coro = record()
    try:
        with pytest.raises(RuntimeError, match='timed out'):
            glb.run(coro, timeout=0.01)
        assert coro.cr_frame is None
        allow_start.set()
        assert glb.run(_immediate('served'), timeout=5) == 'served'
        assert dispatched == []
    finally:
        coro.close()


@pytest.mark.full
def test_run_timeout_maps_to_runtime_error(bridge):
    glb = bridge()

    async def slow():
        await asyncio.sleep(5)

    with pytest.raises(RuntimeError, match='timed out'):
        glb.run(slow(), timeout=0.05)


@pytest.mark.parametrize('timeout', [0, -0.5])
@pytest.mark.full
def test_run_refuses_a_spent_budget_before_the_operation_starts(bridge, timeout):
    # A write submitted with no budget left could run while the caller sees a timeout
    glb = bridge()
    started = []

    async def write():
        started.append(True)

    with pytest.raises(RuntimeError, match='spent before it started'):
        glb.run(write(), timeout=timeout)
    time.sleep(0.05)
    assert started == []


def test_run_when_not_open_raises():
    glb = IGlobal()

    async def noop():
        return 1

    with pytest.raises(RuntimeError, match='not open'):
        glb.run(noop(), timeout=30)


def test_get_laser_connects_once_across_threads(bridge, monkeypatch):
    glb = bridge()
    state = {'calls': [], 'connects': 0}
    lock = threading.Lock()

    async def fake_connect(_conn, _stream):
        with lock:
            state['connects'] += 1
        await asyncio.sleep(0.05)  # widen the race window
        return FakeLaser(state)

    monkeypatch.setattr(IGlobalMod, '_connect', fake_connect)
    results = []
    threads = [threading.Thread(target=lambda: results.append(glb.get_laser(timeout=30))) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert state['connects'] == 1
    assert len(results) == 4 and all(r is results[0] for r in results)


def _slow_connect(state, seconds):
    """A ``_connect`` stand-in that takes ``seconds`` to open a ``FakeLaser`` over ``state``."""

    async def connect(_conn, _stream):
        await asyncio.sleep(seconds)
        return FakeLaser(state)

    return connect


def _bridged(glb, op_timeout):
    """An instance bound to the real control ``glb`` with this call's ``op_timeout``."""
    inst, state = _instance(op_timeout=op_timeout)
    inst.IGlobal = glb
    return inst, state


@pytest.mark.full
def test_a_cold_call_spends_one_op_timeout_on_its_connect_and_its_operation(bridge, monkeypatch):
    """The first connect counts against the call's op_timeout: the operation waits only on what the connect left."""
    glb = bridge()
    inst, state = _bridged(glb, op_timeout=3)
    monkeypatch.setattr(IGlobalMod, '_connect', _slow_connect(state, 0.3))
    # Each wait on the real bridge records its budget, as StubGlobal records them
    bridge_run = glb.run

    def run(coro, *, timeout):
        state.setdefault('timeouts', []).append(timeout)
        return bridge_run(coro, timeout=timeout)

    monkeypatch.setattr(glb, 'run', run)
    # The cold call's recall never ends on its own: only the call's budget ends it, however late its
    # waiting thread wakes up
    fake_recall = FakeMemory.recall

    async def stuck(self, **kwargs):
        await asyncio.sleep(60)

    monkeypatch.setattr(FakeMemory, 'recall', stuck)
    with pytest.raises(RuntimeError, match='timed out'):
        inst.recall({})

    # Both waits drew on the one 3 s op_timeout (a tick more on a coarse clock): the recall had at most
    # the 2.7 s the 0.3 s connect left, never the whole 3 s
    connect_budget, recall_budget = state['timeouts']
    assert connect_budget < 3.05 and recall_budget < 2.8

    # A warm call has no connect to wait for: its recall is its one wait, and it returns
    monkeypatch.setattr(FakeMemory, 'recall', fake_recall)
    assert inst.recall({}) == {'results': [], 'count': 0}
    assert len(state['timeouts']) == 3


@pytest.mark.full
def test_a_call_waiting_on_another_calls_connect_gives_up_by_its_own_op_timeout(bridge, monkeypatch):
    """A call queued behind a slow connect fails within its own op_timeout, not the connecting call's."""
    glb = bridge()
    slow, state = _bridged(glb, op_timeout=30)
    monkeypatch.setattr(IGlobalMod, '_connect', _slow_connect(state, 5.0))
    connecting = threading.Thread(target=slow.remember, args=({'content': 'a fact'},))
    connecting.start()
    wait_until = time.monotonic() + 5
    while not glb._pending and time.monotonic() < wait_until:
        time.sleep(0.01)
    assert glb._pending, 'the slow connect never started'

    quick, _ = _bridged(glb, op_timeout=0.2)
    t0 = time.monotonic()
    with pytest.raises(RuntimeError, match='connect timed out'):
        quick.remember({'content': 'a fact'})
    elapsed = time.monotonic() - t0
    connecting.join(10)

    # The quick call gave up at its own deadline; the connecting call still finished its remember
    assert elapsed < 4
    assert [call[0] for call in state['calls']] == ['remember']


async def _immediate(value):
    """Coroutine resolving immediately to `value`."""
    return value


@pytest.mark.full
def test_end_global_cancels_in_flight_calls(bridge):
    glb = bridge()
    results = []

    async def stuck():
        await asyncio.sleep(60)

    def call():
        t0 = time.monotonic()
        try:
            glb.run(stuck(), timeout=30)
            results.append(('returned', time.monotonic() - t0))
        except RuntimeError as exc:
            results.append((str(exc), time.monotonic() - t0))

    worker = threading.Thread(target=call)
    worker.start()
    deadline = time.monotonic() + 5
    while not glb._pending and time.monotonic() < deadline:
        time.sleep(0.01)
    assert glb._pending, 'call never registered as in-flight'
    glb.endGlobal()
    worker.join(timeout=5)
    assert not worker.is_alive()
    message, elapsed = results[0]
    assert message == 'laserdata: node is closing'
    assert elapsed < 5  # failed fast, not after the 30s op budget


def test_run_rejected_while_closing(bridge):
    glb = bridge()
    glb.endGlobal()

    async def noop():
        return 1

    with pytest.raises(RuntimeError, match='not open'):
        glb.run(noop(), timeout=30)


def test_end_global_closes_and_clears(bridge, monkeypatch):
    glb = bridge(cfg={'connection_string': 'iggy:laser@localhost:8090'})
    state = {'calls': [], 'closed': False}
    monkeypatch.setattr(IGlobalMod, '_connect', lambda _c, _s: _immediate(FakeLaser(state)))
    glb.get_laser(timeout=30)
    loop = glb._loop
    glb.endGlobal()
    assert state['closed'] is True
    assert glb.connection_string == ''
    assert glb._laser is None and glb._loop is None
    assert loop.is_closed()
    glb.endGlobal()  # idempotent


@pytest.mark.parametrize('starts', ['after the cleanup', 'during the cleanup'])
def test_a_bridge_loop_that_does_not_start_in_time_fails_the_start(monkeypatch, starts):
    """A loop whose thread has not started in time fails beginGlobal; the thread, however late, ends and the loop is closed."""
    monkeypatch.setitem(sys.modules, 'depends', _depends_stub())
    monkeypatch.setattr(IGlobalMod, '_START_TIMEOUT', 0.1)
    monkeypatch.setattr(IGlobalMod, '_CLOSE_TIMEOUT', 0.1)
    glb = IGlobal()
    glb.glb = SimpleNamespace(
        logicalType='rocketride.tool_laserdata_memory',
        connConfig=_conn_config({'connection_string': 'iggy:laser@localhost:8090'}),
    )
    gate = threading.Event()
    late = {}

    def slow_thread(fn, *args, name=None, daemon=True):
        # The thread is started, but its body runs only once the test opens the gate
        def body():
            gate.wait()
            try:
                late['returned'] = fn(*args)
            except BaseException as exc:
                late['raised'] = exc

        started = threading.Thread(target=body, name=name, daemon=daemon)
        started.start()
        late['loop'] = glb._loop
        return started

    monkeypatch.setattr(type(glb.process), 'thread', lambda _self, fn, *a, **k: slow_thread(fn, *a, **k))
    if starts == 'during the cleanup':
        # The thread takes the loop after the wait gave up, before the cleanup decides who closes it
        end = glb.endGlobal

        def end_once_the_thread_took_the_loop():
            gate.set()
            deadline = time.monotonic() + 5
            while not glb._loop_owner.locked() and time.monotonic() < deadline:
                time.sleep(0.01)
            end()

        monkeypatch.setattr(glb, 'endGlobal', end_once_the_thread_took_the_loop)
    with pytest.raises(IGlobalMod.LaserdataError, match='did not start'):
        glb.beginGlobal()
    assert glb._loop is None and glb._loop_thread is None

    async def noop():
        return 1

    with pytest.raises(RuntimeError, match='not open'):
        glb.run(noop(), timeout=30)
    gate.set()
    deadline = time.monotonic() + 5
    while 'returned' not in late and 'raised' not in late and time.monotonic() < deadline:
        time.sleep(0.01)
    assert late.get('raised') is None
    assert 'returned' in late
    assert late['loop'].is_closed()


# ---------------------------------------------------------------------------
# remember
# ---------------------------------------------------------------------------


def test_remember_requires_content():
    inst, _ = _instance()
    with pytest.raises(ValueError, match='"content" is required'):
        inst.remember({'content': '   '})


def test_remember_sends_verbatim_payload_and_conversation():
    inst, state = _instance()
    out = inst.remember({'content': '  padded fact  ', 'conversation': 'conv-1'})
    op, ns, payload, kwargs = state['calls'][0]
    assert (op, ns) == ('remember', f'{OWNER_PREFIX}:ns-default')
    assert payload == '  padded fact  '  # user-authored content is never rewritten
    assert kwargs == {'conversation': 'conv-1'}
    assert out == {'memory_id': '01MEM', 'namespace': 'ns-default', 'conversation': 'conv-1'}


def test_remember_namespace_override():
    inst, state = _instance()
    out = inst.remember({'content': 'x', 'namespace': 'customer:42'})
    assert state['calls'][0][1] == f'{OWNER_PREFIX}:customer:42'
    assert out['namespace'] == 'customer:42'


def test_namespace_override_disabled_rejects_other_namespace():
    inst, _ = _instance(allow_namespace_override=False)
    with pytest.raises(ValueError, match='override is disabled'):
        inst.remember({'content': 'x', 'namespace': 'other'})
    # Restating the configured namespace is not an override.
    out = inst.remember({'content': 'x', 'namespace': 'ns-default'})
    assert out['namespace'] == 'ns-default'


def test_namespace_required_when_unconfigured():
    inst, _ = _instance(namespace='')
    with pytest.raises(ValueError, match='a namespace is required'):
        inst.remember({'content': 'x'})


# ---------------------------------------------------------------------------
# recall
# ---------------------------------------------------------------------------


def test_recall_defaults_and_folded_flag():
    inst, state = _instance(recall_limit=7, folded=False)
    out = inst.recall({})
    op, ns, kwargs = state['calls'][0]
    assert (op, ns) == ('recall', f'{OWNER_PREFIX}:ns-default')
    assert kwargs == {'limit': 7, 'folded': False}
    assert out == {'results': [], 'count': 0}


def test_recall_passes_query_strategy_conversation_and_clamps_limit():
    inst, state = _instance()
    inst.recall({'query': 'what fruit?', 'strategy': 'recent', 'conversation': 'c1', 'limit': 500})
    kwargs = state['calls'][0][2]
    assert kwargs['semantic'] == 'what fruit?'
    assert kwargs['strategy'] == 'recent'
    assert kwargs['conversation'] == 'c1'
    assert kwargs['limit'] == 200


def test_recall_non_int_limit_rejected():
    inst, _ = _instance(recall_limit=3)
    with pytest.raises(ValueError, match='"limit" must be an integer'):
        inst.recall({'limit': True})  # bool must not be treated as 1 (int_arg contract)


def test_recall_shapes_items():
    items = [
        FakeItem(id='01A', text='apples', score=0.9, conversation_id='c1', kind='note'),
        FakeItem(id='01B', text=None, payload=b'raw-bytes'),
        FakeItem(id='01C', text='plain', score=None),
    ]
    inst, _ = _instance({'calls': [], 'items': items})
    out = inst.recall({})
    assert out['count'] == 3
    assert out['results'][0] == {'id': '01A', 'text': 'apples', 'score': 0.9, 'conversation': 'c1', 'kind': 'note'}
    assert out['results'][1] == {'id': '01B', 'text': 'raw-bytes'}
    assert out['results'][2] == {'id': '01C', 'text': 'plain'}


def test_shape_items_tolerates_none():
    assert _shape_items(None) == []


# ---------------------------------------------------------------------------
# improve / forget
# ---------------------------------------------------------------------------


def test_improve_validates_weight():
    inst, _ = _instance()
    for bad in (None, True, 'high', float('nan'), float('inf')):
        with pytest.raises(ValueError, match='finite number'):
            inst.improve({'memory_id': '01A', 'weight': bad})


def test_improve_records_feedback():
    inst, state = _instance()
    out = inst.improve({'memory_id': '01A', 'weight': -1, 'conversation': 'c1'})
    op, ns, memory_id, weight, kwargs = state['calls'][0]
    assert (op, ns, memory_id) == ('improve', f'{OWNER_PREFIX}:ns-default', '01A')
    assert weight == -1.0 and isinstance(weight, float)
    assert kwargs == {'conversation': 'c1'}
    assert out == {'feedback_id': '01FB', 'memory_id': '01A'}


def test_forget_requires_memory_id():
    inst, _ = _instance()
    with pytest.raises(ValueError, match='"memory_id" is required'):
        inst.forget({})


def test_forget_appends_tombstone():
    inst, state = _instance()
    out = inst.forget({'memory_id': '01A'})
    assert state['calls'][0] == ('forget', f'{OWNER_PREFIX}:ns-default', '01A', {})
    assert out == {'forgotten': True, 'memory_id': '01A'}


# ---------------------------------------------------------------------------
# the scope's namespace
# ---------------------------------------------------------------------------


def test_the_stored_namespace_is_the_scopes_whatever_the_node_believes_of_its_caller():
    """Two bindings reaching one scope reach one topic; the caller the node sees never qualifies it."""
    # Two bindings whose files door reaches one scope (one file store), each believing another caller
    files = FakeFiles({NAMESPACE_PATH: {'namespace': OWNER_PREFIX}})
    alice, state = _instance(files=files)
    bob, _ = _instance(state, files=files)
    alice.caller = SimpleNamespace(userId='alice')
    bob.caller = SimpleNamespace(userId='bob')

    # Both calls reach the scope's topic
    alice.remember({'content': 'a fact'})
    bob.recall({})
    assert [call[1] for call in state['calls']] == [f'{OWNER_PREFIX}:ns-default'] * 2


def test_another_scope_naming_the_same_namespace_reaches_another_topic():
    """Each scope's node storage holds its own prefix, so one namespace name is two topics."""
    # Two scopes (two callers), each with the prefix its own node storage holds
    first, state = _instance(files=FakeFiles({NAMESPACE_PATH: {'namespace': 'owner-a'}}))
    second, _ = _instance(state, files=FakeFiles({NAMESPACE_PATH: {'namespace': 'owner-b'}}))

    # Both name one namespace; each lands in its own topic, and each answer carries the name as called
    out_a = first.remember({'content': 'a fact', 'namespace': 'customer:42'})
    out_b = second.remember({'content': 'a fact', 'namespace': 'customer:42'})
    assert [call[1] for call in state['calls']] == ['owner-a:customer:42', 'owner-b:customer:42']
    assert out_a['namespace'] == out_b['namespace'] == 'customer:42'


@pytest.mark.full
def test_the_first_call_creates_the_prefix_once_and_later_calls_read_it():
    """An owner with no prefix yet gets one created, with no wait; a later binding reads it and creates nothing."""
    # 1. An owner whose file store holds no prefix yet: the call creates one, at once
    files = FakeFiles()
    first, state = _instance(files=files)
    started = time.monotonic()
    first.remember({'content': 'a fact'})
    assert time.monotonic() - started < 1
    prefix = files.docs[NAMESPACE_PATH]['namespace']
    assert len(prefix) == 32 and files.creates == [(NAMESPACE_PATH, True)]

    # 2. A later binding (on any replica) reads the same prefix, with no create
    later, _ = _instance(state, files=files)
    later.recall({})
    assert [call[1] for call in state['calls']] == [f'{prefix}:ns-default'] * 2
    assert files.creates == [(NAMESPACE_PATH, True)]


def test_two_pipelines_minting_at_once_store_under_the_one_persisted_prefix():
    """The first calls of two pipelines of one owner, racing, both use the single prefix the owner's files keep."""
    # 1. One owner's file store with no prefix yet, and two pipelines: each its own node lock
    files = RacingFiles()
    state = {'calls': []}
    pipelines = [_instance(state, files=files)[0] for _ in range(2)]
    errors = []

    def first_call(inst):
        """One pipeline's first remember; whatever it raises is kept for the assertions."""
        # A finished call releases the other from the meeting point, whatever path it took
        try:
            inst.remember({'content': 'a fact'})
        except Exception as exc:
            errors.append(exc)
        finally:
            files.done()

    # 2. Both calls at once, each seeing what the other sees before it acts
    threads = [threading.Thread(target=first_call, args=(inst,)) for inst in pipelines]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)

    # 3. Exactly one proposal was created; both stored under it, the prefix every later call reads
    assert errors == []
    persisted = files.docs[NAMESPACE_PATH]['namespace']
    assert sorted(created for _, created in files.creates) == [False, True]
    assert sorted(call[1] for call in state['calls']) == [f'{persisted}:ns-default'] * 2


def test_a_proposal_that_lands_after_another_is_never_stored():
    """However late a call's create lands, a prefix already created stands: the call reads and uses that one."""
    # 1. Another pipeline's create lands between this call's stat (no prefix) and its own create
    files = FakeFiles()
    original_create = files.create_json

    def create_json(path, value):
        """The other pipeline's create first, then this call's, which lands too late."""
        # The racer's proposal is created; this call's create then finds the file there
        original_create(path, {'namespace': 'created-elsewhere'})
        return original_create(path, value)

    files.create_json = create_json
    inst, state = _instance(files=files)

    # 2. The call stores under the prefix that was created, and its own proposal never replaced it
    inst.remember({'content': 'a fact'})
    assert state['calls'][0][1] == 'created-elsewhere:ns-default'
    assert files.docs[NAMESPACE_PATH] == {'namespace': 'created-elsewhere'}
    assert files.creates == [(NAMESPACE_PATH, True), (NAMESPACE_PATH, False)]


def test_the_callers_namespace_against_the_real_door_and_file_store(monkeypatch):
    """Through the real files door, handler and file store, a call that found no prefix still uses the one created."""
    # 1. The real server side: the node-door handlers over a file store of their own; one caller's
    #    two pipelines (two controls), each binding reaching the caller's own node storage
    from rocketlib.doors import NodeFiles

    from ..framework.replicas import Owner, ReplicaServer

    chat = Owner(orgId='org-a', userId='alice', address='acme.chat.webhook')
    support = Owner(orgId='org-a', userId='alice', address='acme.support.webhook')
    with ReplicaServer() as server:
        engine = server.engine()
        with server.binding(chat, engine=engine) as one, server.binding(support, engine=engine) as two:
            # 2. The first pipeline's call creates the caller's prefix
            state = {'calls': []}
            first, _ = _instance(state, files=NodeFiles(one))
            first.remember({'content': 'a fact'})
            prefix = NodeFiles(two).get_json(NAMESPACE_PATH)['namespace']

            # 3. The second pipeline's call found no prefix before that one landed: the store refuses
            #    its create, and it stores under the prefix created
            second, _ = _instance(state, files=NodeFiles(two))
            monkeypatch.setattr(second, '_stored_namespace', lambda tool_name, deadline: '')
            second.remember({'content': 'a fact'})
            assert [call[1] for call in state['calls']] == [f'{prefix}:ns-default'] * 2
            assert NodeFiles(one).get_json(NAMESPACE_PATH) == {'namespace': prefix}

        # 4. The file is the provider's own, inside the caller's .node-storage
        assert (server.node_storage('user', 'alice', 'org-a') / NAMESPACE_PATH).is_file()


def test_two_callers_of_one_team_deployment_get_two_namespaces():
    """Through the real door: each caller of one control resolves the files door to their own node storage."""
    # 1. One control (a team's deployment) called by two members of its org
    from rocketlib.doors import NodeFiles

    from ..framework.replicas import Caller, Owner, ReplicaServer

    team = Owner(orgId='org-a', userId='publisher', owner_kind='team', rung='team')
    with ReplicaServer() as server:
        state = {'calls': []}
        for member in ('carol', 'dave'):
            with server.binding(team, caller=Caller(userId=member, orgId='org-a')) as binding:
                # 2. Each member's first call creates a prefix in that member's own node storage
                inst, _ = _instance(state, files=NodeFiles(binding))
                inst.remember({'content': f'{member} remembers'})

    # 3. Two prefixes: one namespace name is two topics, one per caller
    topics = [call[1] for call in state['calls']]
    assert len(set(topics)) == 2 and all(topic.endswith(':ns-default') for topic in topics)


# ---------------------------------------------------------------------------
# the op_timeout covers the namespace resolution
# ---------------------------------------------------------------------------


@pytest.mark.full
def test_namespace_resolution_spends_the_calls_op_timeout():
    """A slow file store's time comes out of the op_timeout: the connect and the operation get only what is left."""
    # Each of the two requests reading the settled prefix takes 0.3 s of a 5 s budget
    files = SlowFiles({NAMESPACE_PATH: {'namespace': OWNER_PREFIX}}, delay=0.3)
    inst, state = _instance(files=files, op_timeout=5)
    inst.remember({'content': 'a fact'})

    # About 4.4 s is left for the connect and the operation, never the whole 5 s
    assert state['connect_timeouts'][0] < 4.5
    assert state['timeouts'][0] < 4.5


@pytest.mark.full
def test_a_call_whose_op_timeout_is_spent_on_the_namespace_never_reaches_the_sdk():
    """A budget the file store used up fails the call before it connects or writes."""
    # A 0.3 s stat of a 0.2 s budget: the read that would follow is never sent
    files = SlowFiles({NAMESPACE_PATH: {'namespace': OWNER_PREFIX}}, delay=0.3)
    inst, state = _instance(files=files, op_timeout=0.2)
    with pytest.raises(RuntimeError, match=r"laserdata\.remember: operation timed out .*scope's namespace"):
        inst.remember({'content': 'a fact'})
    assert state['calls'] == [] and 'connect_timeouts' not in state


@pytest.mark.full
def test_a_first_use_whose_op_timeout_is_spent_proposes_nothing():
    """A stat of an empty store that takes the whole budget: the create that would follow is never sent."""
    # A 0.3 s stat of a 0.2 s budget, on a store with no prefix yet
    files = SlowFiles(delay=0.3)
    inst, state = _instance(files=files, op_timeout=0.2)
    with pytest.raises(RuntimeError, match=r"laserdata\.remember: operation timed out .*scope's namespace"):
        inst.remember({'content': 'a fact'})
    assert files.creates == [] and state['calls'] == []


# ---------------------------------------------------------------------------
# error mapping
# ---------------------------------------------------------------------------


def _warnings(monkeypatch):
    """Every warning the node's instance logs, recorded in place of the stubbed log."""
    logged = []
    monkeypatch.setattr(IInstanceMod, 'warning', logged.append)
    return logged


def test_sdk_error_maps_to_runtime_error(monkeypatch):
    """An SDK failure reaches the caller as what failed and the exception's type; its text goes to the log."""
    logged = _warnings(monkeypatch)
    inst, _ = _instance({'calls': [], 'raise': Exception('iggy unreachable')})
    with pytest.raises(RuntimeError, match=r'laserdata\.recall: the LaserData call failed \(Exception\)') as ei:
        inst.recall({})
    assert 'iggy unreachable' not in str(ei.value)
    assert logged == ['laserdata.recall: the LaserData call failed: iggy unreachable']


@pytest.mark.parametrize('kind', [Exception, RuntimeError, ValueError])
def test_sdk_error_scrubbed_of_credentials(monkeypatch, kind):
    """An SDK error quoting the connection string never reaches the caller, whatever its type; the log has it scrubbed."""
    logged = _warnings(monkeypatch)
    cs = 'root:s3cretPW@laser.example.com:8090'
    state = {'calls': [], 'raise': kind(f'dial failed for {cs} (auth s3cretPW rejected)')}
    inst, _ = _instance(state, connection_string=cs)
    with pytest.raises(RuntimeError) as ei:
        inst.recall({})
    text = str(ei.value)
    assert 's3cretPW' not in text and cs not in text and 'dial failed' not in text
    # The log keeps the reason, the connection string and the password never in it
    assert len(logged) == 1 and 's3cretPW' not in logged[0] and '<connection-string>' in logged[0]


def test_connect_failure_maps_to_runtime_error():
    inst, _ = _instance()

    def boom(*, timeout):
        raise Exception('Connection refused')

    inst.IGlobal.get_laser = boom
    with pytest.raises(RuntimeError, match=r'laserdata\.remember: connect failed'):
        inst.remember({'content': 'x'})
