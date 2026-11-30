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
import json
import os
import sys
import threading
import types
from pathlib import Path

import pytest

_NODE_SRC = os.path.join(os.path.dirname(__file__), '..', '..', 'src', 'nodes', 'tool_mcp_client')
sys.path.insert(0, _NODE_SRC)
_LINT_SCRIPT = Path(__file__).resolve().parents[3] / 'scripts' / 'lint-node-code.py'


def _ensure_iglobal_import_stubs():
    """Provide the minimal engine imports required by the real IGlobal module."""
    rocketlib = sys.modules.get('rocketlib') or types.ModuleType('rocketlib')
    if not hasattr(rocketlib, 'IGlobalBase'):
        rocketlib.IGlobalBase = type('IGlobalBase', (), {})
    if not hasattr(rocketlib, 'IInstanceBase'):
        rocketlib.IInstanceBase = type('IInstanceBase', (), {})
    if not hasattr(rocketlib, 'OPEN_MODE'):
        rocketlib.OPEN_MODE = type('OPEN_MODE', (), {'CONFIG': 'config'})
    if not hasattr(rocketlib, 'warning'):
        rocketlib.warning = lambda *_args, **_kwargs: None
    sys.modules['rocketlib'] = rocketlib

    for name in ('ai', 'ai.common'):
        if name not in sys.modules:
            sys.modules[name] = types.ModuleType(name)

    if 'tool_mcp_client' not in sys.modules:
        package = types.ModuleType('tool_mcp_client')
        package.__path__ = [str(Path(_NODE_SRC).resolve())]
        sys.modules['tool_mcp_client'] = package


_CORE_STUBS = ('rocketlib', 'ai', 'ai.common')
_saved_core = {_name: sys.modules.get(_name) for _name in _CORE_STUBS}
_ensure_iglobal_import_stubs()
try:
    from tool_mcp_client import IGlobal as iglobal_module  # noqa: E402
    from tool_mcp_client.IGlobal import IGlobal, ToolUnavailableError  # noqa: E402
    from tool_mcp_client.IInstance import IInstance  # noqa: E402
    from tool_mcp_client.mcp_stdio_client import McpToolDef  # noqa: E402
    from tool_mcp_client.mcp_streamable_http_client import McpHttpStatusError, McpStreamableHttpClient  # noqa: E402
finally:
    for _name, _mod in _saved_core.items():
        if _mod is None:
            sys.modules.pop(_name, None)
        else:
            sys.modules[_name] = _mod

STUB_SERVER = os.path.join(os.path.dirname(__file__), 'stub_mcp_server.py')


# ---------------------------------------------------------------------------
# Fakes: the caller's node state and a remote MCP server
# ---------------------------------------------------------------------------


class _FakeState:
    """One caller's node state (``self.state``): JSON values with their ttl."""

    def __init__(self):
        """Start empty."""
        self.values = {}
        self.ttls = {}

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
        """Hold ``key``; the MCP node never needs to."""
        yield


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

    def __init__(self, server, *, endpoint, headers=None):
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
            raise McpHttpStatusError(status=404, url=self.endpoint)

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


def _begin(cfg):
    """An IGlobal after beginGlobal with ``cfg`` as the control's resolved config."""
    g = type('IGlobalUnderTest', (IGlobal,), {'config': None})()
    g.config = _ResolvedConfig(cfg)
    g.beginGlobal()
    return g


def _remote(monkeypatch, server, **cfg):
    """An IGlobal over a remote (streamable-http) server, its clients talking to the fake ``server``."""
    monkeypatch.setattr(iglobal_module, 'McpStreamableHttpClient', lambda **kw: _FakeHttpClient(server, **kw))
    return _begin({'transport': 'streamable-http', 'endpoint': 'https://mcp.example.com/mcp', 'headers': {}, **cfg})


def _stdio(monkeypatch):
    """An IGlobal over the stub stdio server, its catalog clock stopped so the startup catalog stays fresh."""
    monkeypatch.delenv('STUB_MCP_TOOLS_FILE', raising=False)
    monkeypatch.setattr(iglobal_module, '_monotonic', lambda: 1000.0)
    return _begin({'transport': 'stdio', 'commandLine': f'"{sys.executable}" "{STUB_SERVER}"', 'env': {}})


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
    """Each caller's request spawns its own server process on first use; its end terminates that process."""
    # Step 1: one IGlobal; its startup read of the catalog left no process behind
    g = _stdio(monkeypatch)
    alice, bob = _request(g), _request(g)
    assert alice._client is None and bob._client is None

    # Step 2: each caller's call runs on a process of its own request
    try:
        alice._tool_invoke_dynamic(tool_name='srv.echo_tool', input_obj={'who': 'alice'})
        bob._tool_invoke_dynamic(tool_name='srv.echo_tool', input_obj={'who': 'bob'})
        mine, theirs = alice._client._proc, bob._client._proc
        assert mine.pid != theirs.pid and mine.poll() is None and theirs.poll() is None
    finally:
        # Step 3: each request's end terminates its own process
        alice.endInstance()
        bob.endInstance()
    mine.wait(timeout=10)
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
    """A request whose catalog is still fresh starts no process just to list the tools."""
    g = _stdio(monkeypatch)
    inst = _request(g)
    assert [t['name'] for t in inst._tool_query_dynamic()]
    assert inst._client is None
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
    # Step 1: the first request starts the session; its end leaves it on the server
    server = _FakeServer()
    g = _remote(monkeypatch, server, sessionKeepMinutes=45)
    state = _FakeState()
    first = _request(g, state)
    first._tool_invoke_dynamic(tool_name='srv.note', input_obj={'n': 1})
    first.endInstance()
    assert 's-2' in server.sessions and server.deleted == ['s-1']

    # Step 2: the second request rejoins it, starting nothing, and the keep time restarts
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
    """An SSE session lives on its open stream, so it is never kept for the caller."""
    started = []
    monkeypatch.setattr(
        iglobal_module,
        'McpSseClient',
        lambda **kw: types.SimpleNamespace(
            start=lambda: started.append('start'),
            stop=lambda: started.append('stop'),
            list_tools=lambda: [McpToolDef(name='note', description='', inputSchema={'type': 'object'})],
        ),
    )
    g = _begin({'transport': 'sse', 'sse_endpoint': 'https://mcp.example.com/sse', 'headers': {}})
    assert g.keeps_sessions is False and started == ['start', 'stop']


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
    assert set(before) == {'config', 'transport', '_client_args', 'session_keep_minutes', 'session_area'}
    assert not any(isinstance(value, _FakeHttpClient) for value in vars(g).values())


def test_parallel_first_calls_of_one_request_start_one_session(monkeypatch):
    """Tool calls of one request racing for the session start one."""
    server = _FakeServer()
    inst = _request(_remote(monkeypatch, server), _FakeState())
    threads = [
        threading.Thread(target=inst._tool_invoke_dynamic, kwargs={'tool_name': 'srv.note', 'input_obj': {}})
        for _ in range(6)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert server.started == 2 and len(server.sessions['s-2']) == 6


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

    # Step 3: a session another request of the caller saved since is never replaced by an ending one
    other = _request(g, state)
    other._tool_invoke_dynamic(tool_name='srv.note', input_obj={})
    state.put(_key(g), 's-other', ttl=30 * 60)
    other.endInstance()
    assert state.get(_key(g)) == 's-other'


def test_request_ids_never_repeat_in_a_session_its_clients_share():
    """Each client that attaches to one session sends ids of its own: never the 1 its initialize used."""
    # Step 1: the streamable client, its requests recorded instead of sent
    sent = []

    def recorded(client):
        """Record every request id ``client`` sends, answering each with an empty result."""
        client._post_request_and_wait = lambda *, req_id, payload: (sent.append((req_id, payload['id'])), ({}, {}))[1]
        return client

    # Step 2: two clients on one session, as two requests of the caller rejoin it, each sending twice
    for _ in range(2):
        client = recorded(McpStreamableHttpClient(endpoint='https://mcp.example.com/mcp'))
        client.attach('s-1')
        client._request('tools/list', None)
        client._request('tools/list', None)

    # Step 3: four requests, four distinct ids, each answered under the id it was sent with
    ids = [req_id for req_id, _ in sent]
    assert len(set(ids)) == 4 and all(req_id == sent_id for req_id, sent_id in sent)


def test_the_node_passes_its_lints():
    """The node lint finds nothing: state keys carry the provider, and nothing is released in flush or close."""
    spec = importlib.util.spec_from_file_location('_lint_node_code_for_mcp', _LINT_SCRIPT)
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    assert [str(finding) for finding in lint.lint_node(Path(_NODE_SRC).resolve())] == []
