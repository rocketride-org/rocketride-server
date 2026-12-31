# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""The MCP session is the caller's, on ONE IGlobal shared by several callers.

A stdio server is a child process of one engine: it cannot be reached again
from another request or engine, so each request starts its own, on the first
call that needs it, and terminates it when the request ends, also after a
failed call. A remote (streamable-http) session is kept for the caller's later
requests: its ``Mcp-Session-Id`` is saved in the caller's node state for the
configured keep time and rejoined; one the server ended (404) is replaced.
The IGlobal keeps only the catalog. The stdio tests run ``stub_mcp_server.py``;
the remote ones a fake server.
"""

import contextlib
import importlib.util
import itertools
import json
import os
import subprocess
import sys
import threading
import types
from pathlib import Path

import pytest

_NODE_SRC = os.path.join(os.path.dirname(__file__), '..', '..', 'src', 'nodes', 'tool_mcp_client')
sys.path.insert(0, _NODE_SRC)
_LINT_SCRIPT = Path(__file__).resolve().parents[3] / 'scripts' / 'lint-node-code.py'


def _ensure_iglobal_import_stubs():
    """Provide the minimal engine imports required by the real IGlobal module; return the names added to rocketlib.

    A rocketlib already loaded is extended in place, never replaced, so its own
    exports stay; the names added to it are returned, for the import window to
    take off it again. The node's modules load under a private package name,
    never under the node's own.
    """
    # Step 1: the loaded rocketlib or a stand-in, given each engine name it lacks; the names added are remembered
    rocketlib = sys.modules.get('rocketlib') or types.ModuleType('rocketlib')
    stubs = {
        'IGlobalBase': type('IGlobalBase', (), {}),
        'IInstanceBase': type('IInstanceBase', (), {}),
        'OPEN_MODE': type('OPEN_MODE', (), {'CONFIG': 'config'}),
        'warning': lambda *_args, **_kwargs: None,
    }
    added = [name for name in stubs if not hasattr(rocketlib, name)]
    for name in added:
        setattr(rocketlib, name, stubs[name])
    sys.modules['rocketlib'] = rocketlib

    # Step 2: empty stand-ins for the ai packages the import passes through
    for name in ('ai', 'ai.common'):
        if name not in sys.modules:
            sys.modules[name] = types.ModuleType(name)

    # Step 3: the node's package under a private name, so its modules import by their package-relative names and
    # nothing is cached under 'tool_mcp_client', where a later import of the real package would find modules bound
    # to these stand-ins; the test modules of this folder share it
    if '_tool_mcp_client_under_test' not in sys.modules:
        package = types.ModuleType('_tool_mcp_client_under_test')
        package.__path__ = [str(Path(_NODE_SRC).resolve())]
        sys.modules['_tool_mcp_client_under_test'] = package
    return added


_CORE_STUBS = ('rocketlib', 'ai', 'ai.common')
_saved_core = {_name: sys.modules.get(_name) for _name in _CORE_STUBS}
_added_to_rocketlib = _ensure_iglobal_import_stubs()
try:
    from _tool_mcp_client_under_test import IGlobal as iglobal_module  # noqa: E402
    from _tool_mcp_client_under_test.IGlobal import IGlobal, ToolUnavailableError  # noqa: E402
    from _tool_mcp_client_under_test.IInstance import IInstance  # noqa: E402
    from _tool_mcp_client_under_test.mcp_stdio_client import McpStdioClient, McpToolDef  # noqa: E402
    from _tool_mcp_client_under_test.mcp_streamable_http_client import (  # noqa: E402
        McpHttpStatusError,
        McpStreamableHttpClient,
    )
finally:
    # The names added to a rocketlib loaded before come off it again (the node's modules keep what they imported),
    # then the three core entries are put back, so no stub outlives the import; the node's modules stay cached only
    # under their private package name
    if _saved_core['rocketlib'] is not None:
        for _attr in _added_to_rocketlib:
            delattr(_saved_core['rocketlib'], _attr)
    for _name, _mod in _saved_core.items():
        if _mod is None:
            sys.modules.pop(_name, None)
        else:
            sys.modules[_name] = _mod

STUB_SERVER = os.path.join(os.path.dirname(__file__), 'stub_mcp_server.py')

#: The node's ``self.process`` as these tests need it: the stub server started as a plain child process
_PROCESS = types.SimpleNamespace(
    popen=subprocess.Popen, thread=lambda fn, *args, **kw: threading.Thread(target=fn, args=args, **kw).start()
)


# ---------------------------------------------------------------------------
# Fakes: the caller's node state and a remote MCP server
# ---------------------------------------------------------------------------


class _FakeState:
    """One caller's node state (``self.state``): JSON values with their ttl, and a lock per key."""

    def __init__(self):
        """Start empty."""
        self.values = {}
        self.ttls = {}
        self._locks = {}
        self._guard = threading.Lock()

    def get(self, key, default=None):
        """The stored value, a fresh copy, or ``default``."""
        raw = self.values.get(key)
        return default if raw is None else json.loads(raw)

    def put(self, key, value, ttl=None):
        """Store a value and the ttl it was written with."""
        self.values[key] = json.dumps(value)
        self.ttls[key] = ttl

    def delete(self, key):
        """Remove a value."""
        return self.values.pop(key, None) is not None

    @contextlib.contextmanager
    def lock(self, key, timeout=10.0):
        """Serialize a read-modify-write of one key, as the state door's lock does."""
        with self._guard:
            held = self._locks.setdefault(key, threading.RLock())
        with held:
            yield


class _FailingState(_FakeState):
    """A caller's state whose save of a session id fails, after storing it or before."""

    def __init__(self, *, stores):
        """Fail every put; ``stores`` says whether the value lands first (an answer lost after the write)."""
        super().__init__()
        self.stores = stores

    def put(self, key, value, ttl=None):
        """Store the value only when the failure comes after the write, then fail."""
        if self.stores:
            super().put(key, value, ttl)
        raise RuntimeError('state.put: the server did not answer')


class _SavedAfterRead(_FakeState):
    """A caller's state in which another request of the caller saves its session just after the first read."""

    def __init__(self, *, then):
        """Empty; ``then`` is the session id the other request saves once the first read has answered."""
        super().__init__()
        self._then = then

    def get(self, key, default=None):
        """Answer the read; the first one is followed at once by the other request's save."""
        # The value as read, then (once) the other request's save, as if it ran between this read and the next
        value = super().get(key, default)
        then, self._then = self._then, None
        if then is not None:
            self.put(key, then, ttl=60)
        return value


class _CountingLock:
    """A lock that counts the threads that asked for it, so a test can wait until they all queue on it."""

    def __init__(self):
        """Free, and asked for by nobody yet."""
        # The lock itself, and a condition the test waits on until enough threads have asked for it
        self._lock = threading.Lock()
        self._asked = threading.Condition()
        self.asked = 0

    def __enter__(self):
        """Note the request, then wait for the lock."""
        # Counted before the wait, so a thread queued behind the holder is already counted
        with self._asked:
            self.asked += 1
            self._asked.notify_all()
        self._lock.acquire()
        return self

    def __exit__(self, *exc):
        """Let the next waiter in."""
        self._lock.release()

    def wait_for(self, count, timeout=10):
        """Whether ``count`` threads have asked for the lock within ``timeout`` seconds."""
        with self._asked:
            return self._asked.wait_for(lambda: self.asked >= count, timeout=timeout)


class _FakeServer:
    """A remote MCP server keeping a session per Mcp-Session-Id, with what each session was asked."""

    def __init__(self):
        """No session yet, and the one tool every session offers."""
        self.sessions = {}
        self.started = 0
        self.attached = []
        self.deleted = []
        self.tools = ['note']

    def end(self, session_id):
        """End a session on the server's side, as an idle timeout does."""
        self.sessions.pop(session_id, None)


class _FakeHttpClient:
    """McpStreamableHttpClient against a ``_FakeServer``: a 404 for a session the server no longer has."""

    def __init__(self, server, *, endpoint, http_client, headers=None):
        """A client of ``endpoint``, not started."""
        self._server, self.endpoint, self.headers, self._sid = server, endpoint, headers, None

    @property
    def session_id(self):
        """The session this client speaks for."""
        return self._sid

    def start(self):
        """Initialize: the server opens a new session."""
        self._server.started += 1
        self._sid = f's-{self._server.started}'
        self._server.sessions[self._sid] = []

    def attach(self, session_id):
        """Rejoin a session by its id, without initializing."""
        self._sid = session_id
        self._server.attached.append(session_id)

    def stop(self):
        """Delete the session."""
        self._server.deleted.append(self._sid)
        self._server.sessions.pop(self._sid, None)

    def _live(self):
        """Refuse a session the server no longer has, as the spec says: HTTP 404."""
        if self._sid not in self._server.sessions:
            raise McpHttpStatusError(status=404)

    def list_tools(self):
        """The tools the server offers now."""
        self._live()
        schema = {'type': 'object', 'properties': {}}
        return [McpToolDef(name=name, description='keep a note', inputSchema=schema) for name in self._server.tools]

    def call_tool(self, *, name, arguments):
        """Record the call in its session and say which session took it."""
        self._live()
        self._server.sessions[self._sid].append((name, arguments))
        return {'session': self._sid}


class _ResolvedConfig(dict):
    """A control's resolved config as the node reads it: the active branch flattened, item and attribute access."""

    def __getattr__(self, name):
        """The value under ``name``."""
        try:
            return self[name]
        except KeyError as e:
            raise AttributeError(name) from e


#: An MCP server connection over Streamable HTTP that asks for no secret, its fields as the node reads them
_STREAMABLE = {'credentialMode': 'streamableHttp', 'url': 'https://mcp.example.com/mcp'}


def _begin(connection, **cfg):
    """An IGlobal after beginGlobal on an MCP server connection holding ``connection``, ``cfg`` its resolved config."""
    server = types.SimpleNamespace(
        credentials=lambda kind, scopes=(): types.SimpleNamespace(type=kind, fields=dict(connection))
    )
    g = type('IGlobalUnderTest', (IGlobal,), {'config': None, 'process': _PROCESS, 'server': server})()
    g.config = _ResolvedConfig(cfg)
    g.beginGlobal()
    return g


def _remote(monkeypatch, server, **cfg):
    """An IGlobal over a remote (Streamable HTTP) server, its clients talking to the fake ``server``."""
    monkeypatch.setattr(iglobal_module, 'McpStreamableHttpClient', lambda **kw: _FakeHttpClient(server, **kw))
    return _begin(_STREAMABLE, **cfg)


def _stdio(monkeypatch):
    """An IGlobal over the stub stdio server, its catalog clock stopped so the startup catalog stays fresh."""
    monkeypatch.delenv('STUB_MCP_TOOLS_FILE', raising=False)
    monkeypatch.setattr(iglobal_module, '_monotonic', lambda: 1000.0)
    return _begin({'credentialMode': 'stdio', 'commandLine': f'"{sys.executable}" "{STUB_SERVER}"'})


def _count_stdio_starts(monkeypatch):
    """Count every stdio server start from now on; return the list of the clients started, in order."""
    # The real start runs after the count, so a counted process is a real one, ended as any other
    starts, start = [], McpStdioClient.start

    def counted(client):
        """Note the client, then start its server process."""
        starts.append(client)
        start(client)

    monkeypatch.setattr(McpStdioClient, 'start', counted)
    return starts


def _request(g, state=None):
    """One request's instance on ``g`` with the caller's ``state``, begun as the engine begins it."""
    inst = type('IInstanceUnderTest', (IInstance,), {'settings': None, 'state': None})()
    inst.IGlobal = g
    inst.settings = types.SimpleNamespace(serverName='srv', allowedTools=None)
    inst.state = state if state is not None else _FakeState()
    inst.beginInstance()
    return inst


def _key(g):
    """The caller's state key for ``g``'s remote session."""
    return f'mcp_client.session.{g.session_area}'


# ---------------------------------------------------------------------------
# stdio: one request's server process
# ---------------------------------------------------------------------------


def test_two_callers_on_one_global_get_two_stdio_processes_ended_with_their_requests(monkeypatch):
    """Each caller's request spawns its own server process on first use; its end terminates that process only."""
    # Step 1: one IGlobal, its startup read of the catalog done; the two requests begin without starting a process,
    # neither one they hold nor one they end at once
    g = _stdio(monkeypatch)
    starts = _count_stdio_starts(monkeypatch)
    alice, bob = _request(g), _request(g)
    assert starts == [] and alice._client is None and bob._client is None

    # Step 2: each caller's call runs on a process of its own request, started by that call and no other
    try:
        alice._tool_invoke_dynamic(tool_name='srv.echo_tool', input_obj={'who': 'alice'})
        bob._tool_invoke_dynamic(tool_name='srv.echo_tool', input_obj={'who': 'bob'})
        mine, theirs = alice._client._proc, bob._client._proc
        assert starts == [alice._client, bob._client]
        assert mine.pid != theirs.pid and mine.poll() is None and theirs.poll() is None

        # Step 3: Alice's request ends first: her process exits, while Bob's keeps running, still held by his request
        alice.endInstance()
        mine.wait(timeout=10)
        assert theirs.poll() is None and bob._client is not None and bob._client._proc is theirs
    finally:
        # Step 4: both requests end whatever failed above, so no assertion leaves a process running; a request
        # already ended has no client left, so its second end does nothing
        alice.endInstance()
        bob.endInstance()

    # Step 5: Bob's end terminated his process, and neither request holds a client
    theirs.wait(timeout=10)
    assert alice._client is None and bob._client is None


def test_a_failed_request_still_terminates_its_stdio_process(monkeypatch):
    """A request whose call failed (a tool the server lacks) still ends its process."""
    # Step 1: one call starts the process, a second fails on a tool the server lacks; the
    # request ends whatever happens, so no assertion can leave the process running
    g = _stdio(monkeypatch)
    inst = _request(g)
    process = None
    try:
        inst._tool_invoke_dynamic(tool_name='srv.echo_tool', input_obj={})
        process = inst._client._proc
        with pytest.raises(ToolUnavailableError):
            inst._tool_invoke_dynamic(tool_name='srv.ghost_tool', input_obj={})
    finally:
        inst.endInstance()

    # Step 2: the end of the request terminated the process
    process.wait(timeout=10)
    assert process.poll() is not None


def test_a_stdio_request_that_never_calls_spawns_nothing(monkeypatch):
    """A request whose catalog is still fresh starts no process just to list the tools, not even one ended at once."""
    # Step 1: the startup catalog read done; from here on every stdio start is counted
    g = _stdio(monkeypatch)
    starts = _count_stdio_starts(monkeypatch)

    # Step 2: the tools are listed from the fresh catalog: no process was started, whether held or already ended;
    # the request ends whatever happens, so a failed assertion leaves no process running
    inst = _request(g)
    try:
        assert [t['name'] for t in inst._tool_query_dynamic()]
        assert starts == [] and inst._client is None
    finally:
        inst.endInstance()


def test_stdio_keeps_nothing_in_the_callers_state(monkeypatch):
    """A stdio session cannot be reached again, so no id is saved for the caller."""
    g = _stdio(monkeypatch)
    state = _FakeState()
    inst = _request(g, state)
    try:
        inst._tool_invoke_dynamic(tool_name='srv.echo_tool', input_obj={})
    finally:
        inst.endInstance()
    assert state.values == {} and g.keeps_sessions is False


# ---------------------------------------------------------------------------
# Remote: the caller's session, kept and rejoined
# ---------------------------------------------------------------------------


def test_two_callers_on_one_global_get_two_remote_sessions(monkeypatch):
    """Two callers of one IGlobal each get a session of their own, kept in their own state."""
    # Step 1: one IGlobal; the startup catalog read's session was deleted at once
    server = _FakeServer()
    g = _remote(monkeypatch, server)
    assert server.started == 1 and server.deleted == ['s-1'] and server.sessions == {}

    # Step 2: each caller's call goes to that caller's session
    alice_state, bob_state = _FakeState(), _FakeState()
    assert _request(g, alice_state)._tool_invoke_dynamic(tool_name='srv.note', input_obj={'n': 1}) == {'session': 's-2'}
    assert _request(g, bob_state)._tool_invoke_dynamic(tool_name='srv.note', input_obj={'n': 2}) == {'session': 's-3'}
    assert server.sessions == {'s-2': [('note', {'n': 1})], 's-3': [('note', {'n': 2})]}
    assert alice_state.get(_key(g)) == 's-2' and bob_state.get(_key(g)) == 's-3'


def test_a_callers_next_request_rejoins_the_same_session_and_starts_none(monkeypatch):
    """The caller's second request rejoins their session by the id in state; the session is not deleted between."""
    # Step 1: the first request starts the session; its end leaves it on the server. The saved id is then left
    # with a shortened keep time, so only the second request's renewal can bring back the full one
    server = _FakeServer()
    g = _remote(monkeypatch, server, sessionKeepMinutes=45)
    state = _FakeState()
    first = _request(g, state)
    first._tool_invoke_dynamic(tool_name='srv.note', input_obj={'n': 1})
    first.endInstance()
    assert 's-2' in server.sessions and server.deleted == ['s-1']
    state.ttls[_key(g)] = 1

    # Step 2: the second request rejoins it, starting nothing, and the keep time restarts in full
    second = _request(g, state)
    assert second._tool_invoke_dynamic(tool_name='srv.note', input_obj={'n': 2}) == {'session': 's-2'}
    assert server.started == 2 and server.attached == ['s-2']
    assert server.sessions['s-2'] == [('note', {'n': 1}), ('note', {'n': 2})]
    assert state.ttls[_key(g)] == 45 * 60


def test_a_session_the_server_ended_is_replaced_and_the_new_id_saved(monkeypatch):
    """A rejoined session the server answers 404 for is replaced by a new one, saved in its place."""
    server = _FakeServer()
    g = _remote(monkeypatch, server)
    state = _FakeState()
    _request(g, state)._tool_invoke_dynamic(tool_name='srv.note', input_obj={})
    server.end('s-2')

    again = _request(g, state)
    assert again._tool_invoke_dynamic(tool_name='srv.note', input_obj={}) == {'session': 's-3'}
    assert state.get(_key(g)) == 's-3'


def test_a_rejoin_takes_the_session_another_request_saved_after_the_read(monkeypatch):
    """A request that read one saved id rejoins the session another request of the caller saved before the renewal."""
    # Step 1: two live sessions; the caller's state names the old one when the request reads it, and the one
    # another request of the caller saved (the old id having expired in between) by the time it renews it
    server = _FakeServer()
    g = _remote(monkeypatch, server, sessionKeepMinutes=30)
    server.sessions.update({'s-old': [], 's-new': []})
    state = _SavedAfterRead(then='s-new')
    state.put(_key(g), 's-old', ttl=60)

    # Step 2: the call runs on the session the state names now, never on the one first read, and starts nothing
    inst = _request(g, state)
    assert inst._tool_invoke_dynamic(tool_name='srv.note', input_obj={}) == {'session': 's-new'}
    assert server.attached == ['s-new'] and server.sessions['s-old'] == [] and server.started == 1

    # Step 3: the other request's id stays saved, and this request's end keeps it for the full time
    inst.endInstance()
    assert state.get(_key(g)) == 's-new' and state.ttls[_key(g)] == 30 * 60


def test_a_session_this_request_started_is_replaced_when_the_server_ends_it(monkeypatch):
    """A session the request started and the server ended between two of its calls is replaced, as a rejoined one is."""
    # Step 1: the request's first call starts its session; the server then ends it
    server = _FakeServer()
    g = _remote(monkeypatch, server)
    state = _FakeState()
    inst = _request(g, state)
    assert inst._tool_invoke_dynamic(tool_name='srv.note', input_obj={'n': 1}) == {'session': 's-2'}
    server.end('s-2')

    # Step 2: the next call gets a 404, starts a new session, saves it in place of the ended one and runs on it;
    # the call after it runs on the new session too
    assert inst._tool_invoke_dynamic(tool_name='srv.note', input_obj={'n': 2}) == {'session': 's-3'}
    assert inst._tool_invoke_dynamic(tool_name='srv.note', input_obj={'n': 3}) == {'session': 's-3'}
    assert state.get(_key(g)) == 's-3' and server.started == 3


def test_a_404_to_a_request_that_named_no_session_is_the_calls_error(monkeypatch):
    """A server that gives no session id has no session to replace: its 404 is the call's error; nothing restarts."""
    # Step 1: after the startup catalog read, the server's initialize gives no session id, and every request
    # without one is answered 404
    server = _FakeServer()
    g = _remote(monkeypatch, server)

    def start_without_id(client):
        """Initialize as a server that keeps no session: counted, and no id given."""
        server.started += 1

    monkeypatch.setattr(_FakeHttpClient, 'start', start_without_id)
    state = _FakeState()
    inst = _request(g, state)

    # Step 2: the call fails with the 404, after one start and no second, and nothing is saved for the caller
    with pytest.raises(McpHttpStatusError):
        inst._tool_invoke_dynamic(tool_name='srv.note', input_obj={})
    assert server.started == 2 and state.values == {}


def test_keep_zero_ends_the_remote_session_with_each_request(monkeypatch):
    """With a keep time of 0 nothing is saved, and the request's end deletes its session."""
    server = _FakeServer()
    g = _remote(monkeypatch, server, sessionKeepMinutes=0)
    state = _FakeState()
    inst = _request(g, state)
    inst._tool_invoke_dynamic(tool_name='srv.note', input_obj={})
    inst.endInstance()
    assert state.values == {} and server.deleted == ['s-1', 's-2'] and server.sessions == {}


def test_a_legacy_sse_session_is_one_requests(monkeypatch):
    """An SSE session lives on its open stream: a request's stream is closed when the request ends, and never kept."""
    # Step 1: SSE clients numbered in the order made, each start, call and stop recorded under the client's number;
    # each names a session id, so a node that kept a client by its id would be seen saving one
    events, numbers = [], itertools.count(1)

    def sse_client(**_kwargs):
        """A fake McpSseClient whose every request is recorded under its number."""
        # The number tells the startup probe's stream from the request's
        number = next(numbers)

        def call_tool(*, name, arguments):
            """Record the call on this client's stream and say which stream took it."""
            events.append((number, name))
            return {'stream': number}

        # The client itself: its start, its calls and its stop are recorded in the order they come
        return types.SimpleNamespace(
            session_id=f'sse-{number}',
            start=lambda: events.append((number, 'start')),
            stop=lambda: events.append((number, 'stop')),
            list_tools=lambda: [McpToolDef(name='note', description='', inputSchema={'type': 'object'})],
            call_tool=call_tool,
        )

    monkeypatch.setattr(iglobal_module, 'McpSseClient', sse_client)

    # Step 2: the startup catalog read's stream is closed at once, and the transport keeps no session
    g = _begin({'credentialMode': 'sse', 'url': 'https://mcp.example.com/sse'})
    assert g.keeps_sessions is False and events == [(1, 'start'), (1, 'stop')]

    # Step 3: a request's call opens a stream of its own; the request ends whatever happens, so no assertion
    # leaves the stream open
    state = _FakeState()
    inst = _request(g, state)
    try:
        assert inst._tool_invoke_dynamic(tool_name='srv.note', input_obj={}) == {'stream': 2}
        assert events[2:] == [(2, 'start'), (2, 'note')]
    finally:
        inst.endInstance()

    # Step 4: the end of the request closed that stream, and nothing was saved for the caller
    assert events[2:] == [(2, 'start'), (2, 'note'), (2, 'stop')]
    assert inst._client is None and state.values == {}


def test_nothing_of_a_caller_is_left_on_the_global(monkeypatch):
    """After two callers' requests, the IGlobal holds only how to reach the server and its catalog."""
    server = _FakeServer()
    g = _remote(monkeypatch, server)
    before = {
        name: value for name, value in vars(g).items() if name not in ('_catalog_fetched_at', '_tools_by_original')
    }
    for state in (_FakeState(), _FakeState()):
        inst = _request(g, state)
        inst._tool_invoke_dynamic(tool_name='srv.note', input_obj={})
        inst.endInstance()
    after = {
        name: value for name, value in vars(g).items() if name not in ('_catalog_fetched_at', '_tools_by_original')
    }
    assert after == before
    assert set(before) == {
        'config',
        'transport',
        '_client_args',
        'connection',
        '_http',
        'session_keep_minutes',
        'session_area',
    }
    assert not any(isinstance(value, _FakeHttpClient) for value in vars(g).values())


def test_parallel_first_calls_of_one_request_start_one_session(monkeypatch):
    """Tool calls of one request racing for the session start one, the others waiting for it."""
    # Step 1: a request whose session lock counts who asks for it, and a start that holds until the test lets it go
    server = _FakeServer()
    inst = _request(_remote(monkeypatch, server), _FakeState())
    inst._session_lock = lock = _CountingLock()
    starting, release = threading.Event(), threading.Event()
    start = _FakeHttpClient.start

    def held_start(client):
        """Hold the start until released: the other calls arrive while it runs; a release that never comes fails."""
        # Say the start is under way, then start only on the test's word: a wait that runs out fails the start,
        # and with it the call, so the test sees a start that did not wait for all six calls
        starting.set()
        if not release.wait(timeout=10):
            raise AssertionError('the start was never released')
        start(client)

    monkeypatch.setattr(_FakeHttpClient, 'start', held_start)

    # Step 2: six calls enter together; once one is starting the session and all six have asked for the lock,
    # the start is let go. Each call's result or failure is kept, so a call that failed after it reached the
    # server is seen
    entry = threading.Barrier(6)
    results, errors = [], []

    def call():
        """One tool call of the request, entering with the others; its result or its failure is recorded."""
        try:
            entry.wait(timeout=10)
            results.append(inst._tool_invoke_dynamic(tool_name='srv.note', input_obj={}))
        except Exception as e:  # noqa: BLE001 - every failure is asserted below
            errors.append(e)

    threads = [threading.Thread(target=call) for _ in range(6)]
    met = False
    try:
        for thread in threads:
            thread.start()
        met = starting.wait(timeout=10) and lock.wait_for(6)
    finally:
        # The start is let go and every worker joined even when the rendezvous failed, so no call outlives the
        # test and its patched client
        release.set()
        for thread in threads:
            if thread.is_alive():
                thread.join(timeout=10)

    # Step 3: the rendezvous was met, one session was started for the request, and all six calls succeeded on it
    assert met and not any(thread.is_alive() for thread in threads)
    assert errors == [] and results == [{'session': 's-2'}] * 6
    assert server.started == 2 and len(server.sessions['s-2']) == 6


def test_two_first_requests_of_one_caller_keep_one_remote_session(monkeypatch):
    """Two first requests of one caller that each start a session end with one: the first saved; the other is ended."""
    # Step 1: both requests' initializes finish together, so each has started a session before either saves one
    server = _FakeServer()
    g = _remote(monkeypatch, server)
    state = _FakeState()
    both_started, numbering = threading.Barrier(2), threading.Lock()
    start = _FakeHttpClient.start

    def start_together(client):
        """Start the session (the fake numbers sessions one at a time), then wait for the other request's start."""
        with numbering:
            start(client)
        both_started.wait(timeout=10)

    monkeypatch.setattr(_FakeHttpClient, 'start', start_together)
    first, second = _request(g, state), _request(g, state)

    # Step 2: each request makes its first call at once
    results = []

    def call(inst):
        """One request's first tool call."""
        results.append(inst._tool_invoke_dynamic(tool_name='srv.note', input_obj={}))

    threads = [threading.Thread(target=call, args=(inst,)) for inst in (first, second)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    # Step 3: the saved session took both calls; the other was ended on the server instead of left behind
    kept = state.get(_key(g))
    assert results == [{'session': kept}, {'session': kept}]
    assert server.started == 3 and len(server.deleted) == 2 and set(server.sessions) == {kept}
    assert first._client.session_id == second._client.session_id == kept


@pytest.mark.parametrize('stores', [False, True])
def test_a_session_whose_save_failed_is_ended_unless_its_id_was_saved(monkeypatch, stores):
    """A started session no saved id names is ended when its save fails; one the failed save stored stays."""
    # Step 1: a first request whose save of the new session's id raises
    server = _FakeServer()
    g = _remote(monkeypatch, server)
    state = _FailingState(stores=stores)
    inst = _request(g, state)

    # Step 2: the call fails with the save's error, and the request holds no session
    with pytest.raises(RuntimeError, match='did not answer'):
        inst._session()
    assert inst._client is None

    # Step 3: unsaved, the session is ended at once and the caller's state names none; saved, it is the caller's:
    # it stays on the server and its id stays in the state, for the caller's later requests to rejoin
    assert ('s-2' in server.sessions) is stores and ('s-2' in server.deleted) is not stores
    assert state.get(_key(g)) == ('s-2' if stores else None)


def test_a_catalog_read_on_a_session_the_server_ended_replaces_it_and_reads_the_new_catalog(monkeypatch):
    """A refresh whose rejoined session answers 404 replaces the session first, rather than keep the old catalog."""
    # Step 1: the caller's session, saved and then ended by the server, which now offers one tool more
    clock = [1000.0]
    monkeypatch.setattr(iglobal_module, '_monotonic', lambda: clock[0])
    server = _FakeServer()
    g = _remote(monkeypatch, server)
    state = _FakeState()
    _request(g, state)._tool_invoke_dynamic(tool_name='srv.note', input_obj={})
    server.end('s-2')
    server.tools.append('pad')

    # Step 2: a later request lists the tools once the catalog is due: a new session, the new catalog
    clock[0] += iglobal_module.REFRESH_MIN_INTERVAL_S
    again = _request(g, state)
    assert sorted(tool['name'] for tool in again._tool_query_dynamic()) == ['srv.note', 'srv.pad']
    assert state.get(_key(g)) == 's-3'

    # Step 3: the newly offered tool is callable on that session
    assert again._tool_invoke_dynamic(tool_name='srv.pad', input_obj={}) == {'session': 's-3'}


def test_parallel_calls_on_one_ended_session_both_recover(monkeypatch):
    """Two calls that both get a 404 from one ended rejoined session both run again, on one new session."""
    # Step 1: a request that rejoined the caller's session, which the server has ended
    server = _FakeServer()
    g = _remote(monkeypatch, server)
    state = _FakeState()
    _request(g, state)._tool_invoke_dynamic(tool_name='srv.note', input_obj={})
    server.end('s-2')
    inst = _request(g, state)
    ended = inst._session()
    barrier = threading.Barrier(2)

    def call(client):
        """Fail on the ended session only once both calls have reached it; run on any other."""
        if client is ended:
            barrier.wait(timeout=10)
            client._live()
        return client.call_tool(name='note', arguments={})

    # Step 2: both calls fail on the ended client; the first replaces it, the second finds it
    # replaced and runs again on the replacement instead of failing with the old session's 404
    results, errors = [], []

    def worker():
        """One tool call of the request."""
        try:
            results.append(inst._with_session(call))
        except Exception as e:  # noqa: BLE001 - every failure is asserted below
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)

    # Step 3: both succeeded, on the one new session, saved in place of the ended one
    assert errors == [] and results == [{'session': 's-3'}, {'session': 's-3'}]
    assert server.started == 3 and state.get(_key(g)) == 's-3'


def test_a_kept_session_is_kept_for_its_full_time_from_the_end_of_its_request(monkeypatch):
    """The end of a request writes the session's id again with the full keep time, while it is still the caller's."""
    # Step 1: a request on the caller's session; its saved id is then left with a shortened ttl
    server = _FakeServer()
    g = _remote(monkeypatch, server, sessionKeepMinutes=30)
    state = _FakeState()
    inst = _request(g, state)
    inst._tool_invoke_dynamic(tool_name='srv.note', input_obj={})
    state.ttls[_key(g)] = 1

    # Step 2: the request's end keeps it for the full keep time again
    inst.endInstance()
    assert state.get(_key(g)) == 's-2' and state.ttls[_key(g)] == 30 * 60

    # Step 3: a session another request of the caller saved since is never replaced or renewed by an ending one:
    # it is saved with a keep time no renewal writes, and both its id and that keep time survive the end
    other = _request(g, state)
    other._tool_invoke_dynamic(tool_name='srv.note', input_obj={})
    state.put(_key(g), 's-other', ttl=7)
    other.endInstance()
    assert state.get(_key(g)) == 's-other' and state.ttls[_key(g)] == 7


def test_request_ids_never_repeat_in_a_session_its_clients_share():
    """Each client of one session sends ids of its own: none repeats the initialize's or another client's."""
    # Step 1: the streamable client, its requests recorded instead of sent, the server naming session s-1
    sent = []

    def recorded(client):
        """Record every request id ``client`` sends, answering each with an empty result; notifications are dropped."""
        client._post_request_and_wait = lambda *, req_id, payload: (
            sent.append((req_id, payload['id'])),
            ({}, {'Mcp-Session-Id': 's-1'}),
        )[1]
        client._post_notification = lambda payload: None
        return client

    # Step 2: one client initializes the session; two more attach to it, as two later requests of the caller
    # rejoin it, each sending twice
    starter = recorded(McpStreamableHttpClient(endpoint='https://mcp.example.com/mcp', http_client=None))
    starter.start()
    assert starter.session_id == 's-1'
    for _ in range(2):
        client = recorded(McpStreamableHttpClient(endpoint='https://mcp.example.com/mcp', http_client=None))
        client.attach(starter.session_id)
        client._request('tools/list', None)
        client._request('tools/list', None)

    # Step 3: five requests, the initialize among them, five distinct ids, each answered under the id it was sent with
    ids = [req_id for req_id, _ in sent]
    assert len(ids) == 5 and len(set(ids)) == 5 and all(req_id == sent_id for req_id, sent_id in sent)


def test_streamable_http_sends_negotiated_mcp_protocol_version_after_initialize(monkeypatch):
    """Post-initialize requests, notifications, DELETE, and rejoined sessions send negotiated MCP-Protocol-Version."""
    import httpx

    seen = []
    server_version = '2025-06-18'

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else {}
        method = body.get('method')
        pv = req.headers.get('MCP-Protocol-Version')
        seen.append((req.method, method, pv))
        if method == 'initialize':
            result = {'protocolVersion': server_version} if server_version is not None else {}
            return httpx.Response(
                200, json={'jsonrpc': '2.0', 'id': body['id'], 'result': result}, headers={'Mcp-Session-Id': 's-1'}
            )
        if server_version == '2025-06-18' and pv != '2025-06-18':
            return httpx.Response(400, json={'error': f'unexpected MCP-Protocol-Version: {pv!r}'})
        if req.method == 'DELETE':
            return httpx.Response(200)
        if method == 'notifications/initialized':
            return httpx.Response(202)
        if method == 'tools/call':
            return httpx.Response(200, json={'jsonrpc': '2.0', 'id': body['id'], 'result': {'content': []}})
        return httpx.Response(
            200,
            json={
                'jsonrpc': '2.0',
                'id': body['id'],
                'result': {'tools': [{'name': 'echo', 'inputSchema': {'type': 'object'}}]},
            },
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        # Negotiated 2025-06-18 on start, notifications/initialized, tools/list, tools/call, DELETE
        client = McpStreamableHttpClient(endpoint='https://mcp.example.com/mcp', http_client=http_client)
        client.start()
        assert client.protocol_version == '2025-06-18'
        client.list_tools()
        client.call_tool(name='echo', arguments={})
        client.stop()
        assert seen == [
            ('POST', 'initialize', None),
            ('POST', 'notifications/initialized', '2025-06-18'),
            ('POST', 'tools/list', '2025-06-18'),
            ('POST', 'tools/call', '2025-06-18'),
            ('DELETE', None, '2025-06-18'),
        ]

        # Explicit protocol_version on attach(), configured header fallback, and blank-value fallback
        seen.clear()
        rejoined = McpStreamableHttpClient(endpoint='https://mcp.example.com/mcp', http_client=http_client)
        rejoined.attach('s-1', '2025-06-18')
        rejoined.list_tools()
        rejoined.stop()
        assert seen == [('POST', 'tools/list', '2025-06-18'), ('DELETE', None, '2025-06-18')]

        seen.clear()
        configured = McpStreamableHttpClient(
            endpoint='https://mcp.example.com/mcp',
            http_client=http_client,
            headers={'mcp-protocol-version': '2025-06-18'},
        )
        configured.attach('s-1')
        assert configured.protocol_version == '2025-06-18'
        configured.list_tools()
        configured.stop()
        assert seen == [('POST', 'tools/list', '2025-06-18'), ('DELETE', None, '2025-06-18')]

        server_version = None
        seen.clear()
        blank_hdr = McpStreamableHttpClient(
            endpoint='https://mcp.example.com/mcp',
            http_client=http_client,
            headers={'MCP-Protocol-Version': '   '},
        )
        blank_hdr.attach('s-1')
        assert blank_hdr.protocol_version == '2025-11-25'
        blank_hdr.list_tools()
        blank_hdr.stop()
        assert seen == [('POST', 'tools/list', '2025-11-25'), ('DELETE', None, '2025-11-25')]

        for blank in (None, '   '):
            server_version = blank
            seen.clear()
            fallback = McpStreamableHttpClient(endpoint='https://mcp.example.com/mcp', http_client=http_client)
            fallback.start()
            assert fallback.protocol_version == '2025-11-25'
            fallback.list_tools()
            fallback.stop()
            assert [pv for _, m, pv in seen if m != 'initialize'] == ['2025-11-25', '2025-11-25', '2025-11-25']
    finally:
        http_client.close()

    # IInstance kept-session rejoin binds 2025-06-18 to the session in caller state and preserves it
    # even after a fresh IGlobal probes a server upgraded to 2025-11-25 or another caller starts one.
    server_version = '2025-06-18'
    seen.clear()
    monkeypatch.setattr(
        iglobal_module, '_open_http', lambda *_a, **_kw: httpx.Client(transport=httpx.MockTransport(handler))
    )
    g = _begin(_STREAMABLE)
    try:
        state = _FakeState()
        r1 = _request(g, state=state)
        r1._tool_invoke_dynamic(tool_name='srv.echo', input_obj={})
        r1.endInstance()
        assert state.get(_key(g)) == 's-1'
        assert state.get(f'{_key(g)}.protocol') == {'session_id': 's-1', 'protocol_version': '2025-06-18'}

        seen.clear()
        r2 = _request(g, state=state)
        r2._tool_invoke_dynamic(tool_name='srv.echo', input_obj={})
        r2.endInstance()
        assert seen == [('POST', 'tools/call', '2025-06-18')]
    finally:
        g.endGlobal()

    # After server rollout to 2025-11-25 + new IGlobal catalog probe, the still-live s-1 session
    # keeps sending its own bound 2025-06-18 version (never overwritten by the newer probe).
    versions_by_sid = {'s-1': '2025-06-18'}
    next_sid = itertools.count(2)

    def rollout_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else {}
        method = body.get('method')
        pv = req.headers.get('MCP-Protocol-Version')
        sid = req.headers.get('Mcp-Session-Id')
        seen.append((req.method, method, sid, pv))
        if method == 'initialize':
            new_sid = f's-{next(next_sid)}'
            versions_by_sid[new_sid] = '2025-11-25'
            return httpx.Response(
                200,
                json={'jsonrpc': '2.0', 'id': body['id'], 'result': {'protocolVersion': '2025-11-25'}},
                headers={'Mcp-Session-Id': new_sid},
            )
        expected = versions_by_sid.get(sid)
        if expected and pv != expected:
            return httpx.Response(400, json={'error': f'session {sid} expects {expected}, got {pv!r}'})
        if req.method == 'DELETE':
            return httpx.Response(200)
        if method == 'notifications/initialized':
            return httpx.Response(202)
        if method == 'tools/call':
            return httpx.Response(200, json={'jsonrpc': '2.0', 'id': body['id'], 'result': {'content': []}})
        return httpx.Response(
            200,
            json={
                'jsonrpc': '2.0',
                'id': body['id'],
                'result': {'tools': [{'name': 'echo', 'inputSchema': {'type': 'object'}}]},
            },
        )

    monkeypatch.setattr(
        iglobal_module, '_open_http', lambda *_a, **_kw: httpx.Client(transport=httpx.MockTransport(rollout_handler))
    )
    g2 = _begin(_STREAMABLE)
    try:
        seen.clear()
        r3 = _request(g2, state=state)
        r3._tool_invoke_dynamic(tool_name='srv.echo', input_obj={})
        r3.endInstance()
        assert seen == [('POST', 'tools/call', 's-1', '2025-06-18')]

        # A losing concurrent start that negotiated 2025-11-25 rejoins the winning s-1 with 2025-06-18.
        seen.clear()
        r4 = _request(g2, state=state)
        rejoined = r4._start(seen=None)
        assert rejoined.session_id == 's-1'
        assert rejoined.protocol_version == '2025-06-18'
        rejoined.call_tool(name='echo', arguments={})
        assert ('POST', 'tools/call', 's-1', '2025-06-18') in seen
    finally:
        g2.endGlobal()


def test_keep_failure_preserves_resolved_protocol_version_and_incomplete_claim_is_not_retained(monkeypatch):
    """A failed TTL refresh keeps the stored protocol version; a quota-limited claim never retains an unbound id."""
    import itertools

    import httpx

    seen: list[tuple[str, str | None, str | None, str | None]] = []
    deleted_sids: list[str] = []
    next_sid = itertools.count(1)

    def strict_2025_06_handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content) if req.content else {}
        method = body.get('method')
        pv = req.headers.get('MCP-Protocol-Version')
        sid = req.headers.get('Mcp-Session-Id')
        seen.append((req.method, method, sid, pv))
        if method == 'initialize':
            new_sid = f's-{next(next_sid)}'
            return httpx.Response(
                200,
                json={'jsonrpc': '2.0', 'id': body['id'], 'result': {'protocolVersion': '2025-06-18'}},
                headers={'Mcp-Session-Id': new_sid},
            )
        if pv != '2025-06-18':
            return httpx.Response(400, json={'error': f'expected 2025-06-18, got {pv!r}'})
        if req.method == 'DELETE':
            if sid:
                deleted_sids.append(sid)
            return httpx.Response(200)
        if method == 'notifications/initialized':
            return httpx.Response(202)
        if method == 'tools/call':
            return httpx.Response(200, json={'jsonrpc': '2.0', 'id': body['id'], 'result': {'content': []}})
        return httpx.Response(
            200,
            json={
                'jsonrpc': '2.0',
                'id': body['id'],
                'result': {'tools': [{'name': 'echo', 'inputSchema': {'type': 'object'}}]},
            },
        )

    monkeypatch.setattr(
        iglobal_module,
        '_open_http',
        lambda *_a, **_kw: httpx.Client(transport=httpx.MockTransport(strict_2025_06_handler)),
    )
    g = _begin(_STREAMABLE)
    try:
        # 1. TTL refresh failure during _keep(seen) preserves the stored 2025-06-18 version for _rejoin
        class _PutFailsOnRefresh(_FakeState):
            def __init__(self):
                super().__init__()
                self.fail_put = False

            def put(self, key, value, ttl=None):
                if self.fail_put:
                    raise RuntimeError('transient state.put failure')
                super().put(key, value, ttl)

        state = _PutFailsOnRefresh()
        r1 = _request(g, state=state)
        r1._tool_invoke_dynamic(tool_name='srv.echo', input_obj={})
        r1.endInstance()
        assert state.get(_key(g)) == 's-2'
        assert state.get(f'{_key(g)}.protocol') == {'session_id': 's-2', 'protocol_version': '2025-06-18'}

        state.fail_put = True
        seen.clear()
        r2 = _request(g, state=state)
        r2._tool_invoke_dynamic(tool_name='srv.echo', input_obj={})
        assert r2._client.protocol_version == '2025-06-18'
        assert seen == [('POST', 'tools/call', 's-2', '2025-06-18')]
        # Even after storage recovers before endInstance, the bound version stays 2025-06-18
        state.fail_put = False
        r2.endInstance()
        assert state.get(f'{_key(g)}.protocol') == {'session_id': 's-2', 'protocol_version': '2025-06-18'}

        # 2. A state store with only 1 key slot left cannot retain a reusable session id without its protocol version
        class _OneSlotState(_FakeState):
            def put(self, key, value, ttl=None):
                if key not in self.values and len(self.values) >= 1:
                    raise RuntimeError('state key limit reached')
                super().put(key, value, ttl)

        quota_state = _OneSlotState()
        deleted_sids.clear()
        r3 = _request(g, state=quota_state)
        with pytest.raises(RuntimeError, match='state key limit reached'):
            r3._tool_invoke_dynamic(tool_name='srv.echo', input_obj={})
        assert quota_state.get(_key(g)) is None
        assert quota_state.values == {}
        assert deleted_sids == ['s-3']

        # 3. A failed replacement claim restores the previous session's protocol binding instead of deleting it
        class _FailSessionKeyPut(_FakeState):
            def __init__(self, fail_key):
                super().__init__()
                self.fail_key = fail_key
                self.armed = False

            def put(self, key, value, ttl=None):
                if self.armed and key == self.fail_key:
                    raise RuntimeError('transient session key write error')
                super().put(key, value, ttl)

        rep_state = _FailSessionKeyPut(_key(g))
        rep_state.put(_key(g), 's-prev')
        rep_state.put(f'{_key(g)}.protocol', {'session_id': 's-prev', 'protocol_version': '2025-06-18'})
        rep_state.armed = True
        r4 = _request(g, state=rep_state)
        with pytest.raises(RuntimeError, match='transient session key write error'):
            r4._claim('s-next', 's-prev', '2025-11-25')
        assert rep_state.get(_key(g)) == 's-prev'
        assert rep_state.get(f'{_key(g)}.protocol') == {'session_id': 's-prev', 'protocol_version': '2025-06-18'}
    finally:
        g.endGlobal()


def _claimant(state):
    """An instance whose ``_claim`` runs on ``state`` alone, with no global begun: the claim reads only its keys."""
    inst = type('IInstanceUnderTest', (IInstance,), {'settings': None, 'state': None})()
    inst.IGlobal = types.SimpleNamespace(session_area='area-1', session_keep_minutes=1)
    inst.state = state
    return inst


class _IdWriteFails(_FakeState):
    """A state whose write of the session id fails, and whose reads can be made to fail once that write has."""

    def __init__(self, id_key, *, reads_fail=False, landed=False):
        """Fail ``id_key`` writes; ``landed`` stores the id before failing, ``reads_fail`` fails every later read."""
        super().__init__()
        self.id_key, self.reads_fail, self.landed, self.failed = id_key, reads_fail, landed, False

    def put(self, key, value, ttl=None):
        """Store, but fail the id write (after storing it when ``landed``)."""
        if key == self.id_key:
            if self.landed:
                super().put(key, value, ttl)
            self.failed = True
            raise RuntimeError('id write failed')
        super().put(key, value, ttl)

    def get(self, key, default=None):
        """Read, but fail once the id write has when ``reads_fail``."""
        if self.failed and self.reads_fail:
            raise RuntimeError('state unreadable')
        return super().get(key, default)


_ID_KEY = 'mcp_client.session.area-1'
_PROTOCOL_KEY = f'{_ID_KEY}.protocol'


def test_a_failed_id_write_with_no_id_saved_drops_this_requests_protocol_binding():
    """Nothing names the session: the binding this request wrote goes, so no version outlives its id."""
    state = _IdWriteFails(_ID_KEY)
    with pytest.raises(RuntimeError, match='id write failed'):
        _claimant(state)._claim('s-new', None, '2025-06-18')
    assert state.get(_PROTOCOL_KEY) is None


def test_a_failed_id_write_that_landed_keeps_the_new_protocol_binding():
    """The write went through and only its answer was lost: the binding matches the saved id and stays."""
    state = _IdWriteFails(_ID_KEY, landed=True)
    with pytest.raises(RuntimeError, match='id write failed'):
        _claimant(state)._claim('s-new', None, '2025-06-18')
    assert state.get(_ID_KEY) == 's-new'
    assert state.get(_PROTOCOL_KEY) == {'session_id': 's-new', 'protocol_version': '2025-06-18'}


def test_a_failed_undo_of_the_protocol_binding_is_logged_and_the_id_write_error_raised(monkeypatch):
    """The undo's own failure no longer vanishes: it is logged, and the caller still gets the id write's error."""
    warned = []
    monkeypatch.setattr(sys.modules[IInstance.__module__], 'warning', warned.append)
    state = _IdWriteFails(_ID_KEY, reads_fail=True)
    with pytest.raises(RuntimeError, match='id write failed'):
        _claimant(state)._claim('s-new', None, '2025-06-18')
    assert warned == ['mcp_client: could not undo the protocol binding: state unreadable']


class _LeasedState(_FakeState):
    """A state that fences writes as the state door does: a locked key takes writes only under its live lease.

    Each ``lock`` grants a new lease and so ends the one before it, as a lease that ran out and was taken by
    another claimant does. A write of a key someone locked carries the innermost lease this side holds on it,
    and is refused unless that lease is the live one; a key never locked takes any write.
    """

    def __init__(self):
        """Empty, no key leased."""
        super().__init__()
        self._live = {}
        self._held = {}
        self._leases = itertools.count(1)

    @contextlib.contextmanager
    def lock(self, key, timeout=10.0):
        """Grant a new lease on ``key``, ending the one before it, and hold it for the block."""
        lease = next(self._leases)
        self._live[key] = lease
        self._held.setdefault(key, []).append(lease)
        try:
            yield
        finally:
            self._held[key].pop()

    def _fence(self, key):
        """Refuse a write of a leased key without its live lease."""
        if key in self._live and (self._held.get(key) or [None])[-1] != self._live[key]:
            raise RuntimeError(f'state: the lease on {key} ran out')

    def put(self, key, value, ttl=None):
        """Store, if fenced through."""
        self._fence(key)
        super().put(key, value, ttl)

    def delete(self, key):
        """Remove, if fenced through."""
        self._fence(key)
        return super().delete(key)


class _ClaimedWhileStalled(_LeasedState):
    """A state in which another claimant takes the session keys between this claimant's read and its writes."""

    def __init__(self, id_key, other):
        """``other`` claims (once) right after the first read of ``id_key``, as if this claimant had stalled."""
        super().__init__()
        self._id_key, self._other = id_key, other

    def get(self, key, default=None):
        """Answer the read; the first read of the id key is followed by the other claimant's whole claim."""
        value = super().get(key, default)
        other, self._other = (self._other, None) if key == self._id_key else (None, self._other)
        if other is not None:
            other()
        return value


def test_a_claimant_whose_lease_ran_out_cannot_replace_a_newer_claimants_protocol_binding():
    """B claims while A is stalled past its lease: A's protocol write is fenced, so B keeps its id and version."""
    state = _ClaimedWhileStalled(_ID_KEY, lambda: _claimant(state)._claim('s-b', None, '2025-11-25'))

    with pytest.raises(RuntimeError, match='lease on .* ran out'):
        _claimant(state)._claim('s-a', None, '2025-06-18')

    assert state.get(_ID_KEY) == 's-b'
    assert state.get(_PROTOCOL_KEY) == {'session_id': 's-b', 'protocol_version': '2025-11-25'}


def test_keep_writes_the_protocol_binding_under_its_own_lease():
    """``_keep`` rewrites both keys with their own leases held, so the fenced state takes both writes."""
    state = _LeasedState()
    with state.lock(_PROTOCOL_KEY):
        pass  # the key has been leased before: an unfenced write of it would now be refused
    inst = _claimant(state)
    assert inst._keep('s-a', '2025-06-18') == ('s-a', '2025-06-18')
    assert state.get(_PROTOCOL_KEY) == {'session_id': 's-a', 'protocol_version': '2025-06-18'}


def test_the_node_passes_its_lints():
    """The node lint finds nothing: state keys carry the provider, and nothing is released in flush or close."""
    spec = importlib.util.spec_from_file_location('_lint_node_code_for_mcp', _LINT_SCRIPT)
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    assert [str(finding) for finding in lint.lint_node(Path(_NODE_SRC).resolve())] == []
