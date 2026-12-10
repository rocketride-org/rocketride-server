"""Catalog-staleness tests for tool_mcp_client (issue #1402).

Before this change the MCP tool catalog was fetched once in ``beginGlobal()``
and never re-read, so a tool added or renamed on a running server was invisible
until the engine restarted — and a lookup miss surfaced as the server's own
"not found", which a weak planner narrates around.

These tests pin the new contract:

- a lookup miss refreshes the catalog once (rate-limited) and retries;
- a tool that is still unknown after the refresh raises ``ToolUnavailableError``
  and is never sent to the server;
- discovery queries re-read the server, rate-limited by ``REFRESH_MIN_INTERVAL_S``;
- a failed refresh keeps the previous catalog and warns; a changed catalog
  warns with the added/removed names;
- the cache swap is atomic for concurrent readers.

The first part is server-free (a scripted client); the last part drives the
real stdio transport against ``stub_mcp_server.py`` with a tool added while
the server keeps running.
"""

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


# Stub engine-only deps just long enough to import the node, then restore
# sys.modules so the stubs never leak to sibling tests (see _sys_modules_watch).
_CORE_STUBS = ('rocketlib', 'ai', 'ai.common')
_saved_core = {_name: sys.modules.get(_name) for _name in _CORE_STUBS}
_added_to_rocketlib = _ensure_iglobal_import_stubs()
try:
    from _tool_mcp_client_under_test import IGlobal as iglobal_module  # noqa: E402
    from _tool_mcp_client_under_test.IGlobal import (  # noqa: E402
        REFRESH_MIN_INTERVAL_S,
        IGlobal,
        ToolUnavailableError,
    )
    from _tool_mcp_client_under_test.IInstance import IInstance  # noqa: E402
    from _tool_mcp_client_under_test.mcp_stdio_client import McpStdioClient, McpToolDef  # noqa: E402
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
def _daemon_thread(fn, *args, name=None, daemon=True, **kwargs):
    """The node's ``process.thread``: start ``fn`` on a thread and return it."""
    started = threading.Thread(target=fn, args=args, kwargs=kwargs, name=name, daemon=daemon)
    started.start()
    return started


_PROCESS = types.SimpleNamespace(popen=subprocess.Popen, thread=_daemon_thread)


def _tool(name):
    return McpToolDef(name=name, description=f'{name} description', inputSchema={'type': 'object', 'properties': {}})


class _ScriptedClient:
    """A connected MCP client whose successive ``list_tools()`` answers are scripted."""

    def __init__(self, *catalogs):
        self._catalogs = [list(c) for c in catalogs]
        self.list_calls = 0
        self.calls = []

    def list_tools(self):
        self.list_calls += 1
        if self.list_calls <= len(self._catalogs):
            return self._catalogs[self.list_calls - 1]
        return self._catalogs[-1]

    def call_tool(self, *, name, arguments):
        self.calls.append((name, arguments))
        return {'content': [{'type': 'text', 'text': f'called {name}'}]}


class _FailingClient(_ScriptedClient):
    def list_tools(self):
        self.list_calls += 1
        raise RuntimeError('server went away')


def _iglobal(client, *initial):
    """An IGlobal as ``beginGlobal`` leaves it: the cached catalog; ``client`` is the asking request's session."""
    g = IGlobal.__new__(IGlobal)
    g._cache_tools(list(initial))
    return g


def _request(g, client):
    """One request's instance on ``g`` whose session is already ``client``, on the call namespace 'srv'."""
    instance = IInstance.__new__(IInstance)
    instance.IGlobal = g
    instance._settings = types.SimpleNamespace(serverName='srv')
    instance._client, instance._session_lock = client, threading.Lock()
    return instance


@pytest.fixture
def clock(monkeypatch):
    """Controllable refresh clock for the IGlobal module.

    Patches the module's own ``_monotonic`` shim, not ``time.monotonic`` on the
    stdlib module — the latter is process-wide and would reach every other
    consumer for the duration of the test.
    """
    now = [1000.0]
    monkeypatch.setattr(iglobal_module, '_monotonic', lambda: now[0])
    return now


@pytest.fixture
def warnings(monkeypatch):
    seen = []
    monkeypatch.setattr(iglobal_module, 'warning', lambda msg: seen.append(str(msg)))
    return seen


# ---------------------------------------------------------------------------
# Lookup miss -> refresh once -> retry
# ---------------------------------------------------------------------------


class TestLookupMiss:
    def test_get_tool_miss_refreshes_and_finds_a_tool_added_after_start(self, clock):
        client = _ScriptedClient([_tool('a'), _tool('late')])
        g = _iglobal(client, _tool('a'))
        clock[0] += REFRESH_MIN_INTERVAL_S

        assert g.get_tool(lambda: client, server_name='srv', tool_name='late').name == 'late'
        assert client.list_calls == 1
        assert {d['name'] for d in g.list_namespaced_tools(lambda: client, 'srv')} == {'srv.a', 'srv.late'}

    def test_call_tool_calls_a_tool_added_after_start(self, clock):
        client = _ScriptedClient([_tool('a'), _tool('late')])
        g = _iglobal(client, _tool('a'))
        clock[0] += REFRESH_MIN_INTERVAL_S

        result = g.call_tool(lambda: client, server_name='srv', tool_name='late', arguments={'x': 1})

        assert result['content'][0]['text'] == 'called late'
        assert client.calls == [('late', {'x': 1})]

    def test_unknown_tool_after_refresh_raises_and_never_reaches_the_server(self, clock):
        client = _ScriptedClient([_tool('a')])
        g = _iglobal(client, _tool('a'))
        clock[0] += REFRESH_MIN_INTERVAL_S

        with pytest.raises(ToolUnavailableError) as exc:
            g.call_tool(lambda: client, server_name='srv', tool_name='ghost', arguments={})

        assert "'ghost'" in str(exc.value) and "'srv'" in str(exc.value) and "'a'" in str(exc.value)
        assert client.calls == []
        assert client.list_calls == 1

    def test_instance_invoke_of_unknown_tool_is_refused_loudly(self, clock):
        client = _ScriptedClient([_tool('a')])
        g = _iglobal(client, _tool('a'))
        instance = _request(g, client)
        clock[0] += REFRESH_MIN_INTERVAL_S

        with pytest.raises(ToolUnavailableError):
            instance._tool_invoke_dynamic(tool_name='srv.ghost', input_obj={'q': 1})

        assert client.calls == []

    def test_known_tool_does_not_refresh(self):
        client = _ScriptedClient([_tool('a')])
        g = _iglobal(client, _tool('a'))

        g.call_tool(lambda: client, server_name='srv', tool_name='a', arguments={})

        assert client.list_calls == 0
        assert client.calls == [('a', {})]

    def test_repeated_misses_within_the_interval_refresh_once(self, clock):
        client = _ScriptedClient([_tool('a')])
        g = _iglobal(client, _tool('a'))
        clock[0] += REFRESH_MIN_INTERVAL_S

        assert g.get_tool(lambda: client, server_name='srv', tool_name='ghost') is None
        clock[0] += REFRESH_MIN_INTERVAL_S / 2
        assert g.get_tool(lambda: client, server_name='srv', tool_name='ghost') is None
        assert client.list_calls == 1

        clock[0] += REFRESH_MIN_INTERVAL_S
        assert g.get_tool(lambda: client, server_name='srv', tool_name='ghost') is None
        assert client.list_calls == 2

    def test_miss_re_reads_the_cache_even_when_its_own_refresh_is_skipped(self):
        # Another caller refreshed the catalog inside the rate-limit window, so
        # our own attempt is skipped and returns False — but the tool it
        # fetched is in the cache, and the miss path must still find it.
        client = _ScriptedClient([_tool('a')])
        g = _iglobal(client, _tool('a'))

        def _refresh_by_someone_else(*_args, **_kwargs):
            g._cache_tools([_tool('a'), _tool('late')])
            return False

        g.refresh_tools = _refresh_by_someone_else

        assert g.get_tool(lambda: client, server_name='srv', tool_name='late').name == 'late'

    def test_other_server_name_is_not_this_node(self):
        client = _ScriptedClient([_tool('a')])
        g = _iglobal(client, _tool('a'))

        # The call's namespace is checked by the instance, before the control is asked
        instance = _request(g, client)
        with pytest.raises(Exception, match="Unknown MCP serverName 'other'"):
            instance._tool_invoke_dynamic(tool_name='other.a', input_obj={})
        assert client.list_calls == 0

    def test_a_session_that_cannot_start_means_no_refresh_and_no_crash(self, warnings):
        g = IGlobal.__new__(IGlobal)

        def no_session():
            """A request whose session fails to start."""
            raise RuntimeError('server did not start')

        assert g.get_tool(no_session, server_name='srv', tool_name='a') is None
        assert g.list_namespaced_tools(no_session, 'srv') == []
        assert any('server did not start' in w for w in warnings)


# ---------------------------------------------------------------------------
# Catalog query -> refresh after TTL only
# ---------------------------------------------------------------------------


class TestCatalogQuery:
    def test_query_within_the_interval_serves_the_cache(self, clock):
        client = _ScriptedClient([_tool('a'), _tool('late')])
        g = _iglobal(client, _tool('a'))
        clock[0] += REFRESH_MIN_INTERVAL_S / 2

        assert {d['name'] for d in g.list_namespaced_tools(lambda: client, 'srv')} == {'srv.a'}
        assert client.list_calls == 0

    def test_query_after_the_interval_re_reads_the_server(self, clock):
        client = _ScriptedClient([_tool('a'), _tool('late')])
        g = _iglobal(client, _tool('a'))
        clock[0] += REFRESH_MIN_INTERVAL_S

        assert {d['name'] for d in g.list_namespaced_tools(lambda: client, 'srv')} == {'srv.a', 'srv.late'}
        assert client.list_calls == 1
        # The refresh restarts the interval: an immediate second query is served from cache.
        assert {d['name'] for d in g.list_namespaced_tools(lambda: client, 'srv')} == {'srv.a', 'srv.late'}
        assert client.list_calls == 1

    def test_query_descriptor_shape_is_unchanged(self):
        client = _ScriptedClient([_tool('a')])
        g = _iglobal(client, _tool('a'))

        [descriptor] = g.list_namespaced_tools(lambda: client, 'srv')

        assert descriptor == {
            'name': 'srv.a',
            'description': 'a description',
            'inputSchema': {'type': 'object', 'properties': {}},
        }


# ---------------------------------------------------------------------------
# Refresh outcomes: failure keeps the cache; change is reported
# ---------------------------------------------------------------------------


class TestRefreshOutcomes:
    def test_failed_refresh_keeps_previous_catalog_and_warns(self, clock, warnings):
        client = _FailingClient()
        g = _iglobal(client, _tool('a'))
        clock[0] += REFRESH_MIN_INTERVAL_S

        assert g.refresh_tools(lambda: client, reason='test') is False
        assert {d['name'] for d in g.list_namespaced_tools(lambda: client, 'srv')} == {'srv.a'}
        assert (
            g.call_tool(lambda: client, server_name='srv', tool_name='a', arguments={})['content'][0]['text']
            == 'called a'
        )
        assert any('refresh (test) failed' in w and 'server went away' in w for w in warnings)

    def test_failed_later_page_keeps_previous_catalog(self, clock, warnings, monkeypatch):
        """A transport failure on page two propagates with its own message; the old catalog stays."""
        client = McpStdioClient(command='unused', args=[], process=None)  # never started; _request is scripted
        calls = []

        def _request(method, params):
            calls.append(dict(params))
            if 'cursor' in params:
                raise RuntimeError('synthetic transport failure')
            return {'tools': [{'name': 'a'}, {'name': 'b'}], 'nextCursor': 'c1'}

        monkeypatch.setattr(client, '_request', _request)
        g = _iglobal(client, _tool('a'))
        clock[0] += REFRESH_MIN_INTERVAL_S

        assert g.refresh_tools(lambda: client, reason='test') is False
        assert set(g._tools_by_original) == {'a'}  # page one's 'b' did not leak into the cache
        assert calls == [{}, {'cursor': 'c1'}]
        assert any('refresh (test) failed' in w and 'synthetic transport failure' in w for w in warnings)

    def test_helper_validation_error_on_a_later_page_names_the_page(self, clock, warnings, monkeypatch):
        """A malformed page two is refused by the helper; the warning names the page and the old catalog stays."""
        client = McpStdioClient(command='unused', args=[], process=None)

        def _request(method, params):
            if 'cursor' in params:
                return 'not an object'
            return {'tools': [{'name': 'a'}, {'name': 'b'}], 'nextCursor': 'c1'}

        monkeypatch.setattr(client, '_request', _request)
        g = _iglobal(client, _tool('a'))
        clock[0] += REFRESH_MIN_INTERVAL_S

        assert g.refresh_tools(lambda: client, reason='test') is False
        assert set(g._tools_by_original) == {'a'}
        assert any('refresh (test) failed' in w and 'page 2' in w for w in warnings)

    def test_changed_catalog_warns_with_added_and_removed_names(self, warnings):
        client = _ScriptedClient([_tool('a'), _tool('c')])
        g = _iglobal(client, _tool('a'), _tool('b'))

        assert g.refresh_tools(lambda: client, reason='test') is True

        [msg] = warnings
        assert "added=['c']" in msg and "removed=['b']" in msg

    def test_unchanged_catalog_does_not_warn(self, warnings):
        client = _ScriptedClient([_tool('a')])
        g = _iglobal(client, _tool('a'))

        assert g.refresh_tools(lambda: client, reason='test') is True
        assert warnings == []

    def test_cache_swap_is_atomic_for_a_concurrent_reader(self):
        client = _ScriptedClient([_tool('a'), _tool('b')])
        g = _iglobal(client, _tool('a'))
        old_by_name = g._tools_by_original

        g.refresh_tools(lambda: client, reason='test')

        # A reader still holding the previous maps sees them unchanged; the
        # new catalog is a fresh object, not an in-place mutation.
        assert set(old_by_name) == {'a'}
        assert set(g._tools_by_original) == {'a', 'b'}
        assert g._tools_by_original is not old_by_name


# ---------------------------------------------------------------------------
# End-to-end against the stub stdio MCP server, tools changing under it
# ---------------------------------------------------------------------------


@pytest.fixture
def live_tools_file(tmp_path):
    path = tmp_path / 'tools.json'
    path.write_text(json.dumps([{'name': 'echo_tool', 'description': 'echo', 'inputSchema': {'type': 'object'}}]))
    return path


@pytest.fixture
def stub_client(live_tools_file):
    # The stub server inherits nothing from this process: its settings go in the node's env
    env = {'STUB_MCP_TOOLS_FILE': str(live_tools_file)}
    c = McpStdioClient(command=sys.executable, args=[STUB_SERVER], env=env, timeout_s=10.0, process=_PROCESS)
    c.start()
    try:
        yield c
    finally:
        c.stop()


@pytest.fixture
def paged_stub_client(tmp_path):
    tools = [{'name': f'tool_{i}', 'description': f'tool {i}', 'inputSchema': {'type': 'object'}} for i in range(3)]
    path = tmp_path / 'tools.json'
    path.write_text(json.dumps(tools))
    env = {'STUB_MCP_TOOLS_FILE': str(path), 'STUB_MCP_PAGE_SIZE': '1'}
    c = McpStdioClient(command=sys.executable, args=[STUB_SERVER], env=env, timeout_s=10.0, process=_PROCESS)
    c.start()
    try:
        yield c
    finally:
        c.stop()


class TestAgainstStubServer:
    def test_tool_on_a_later_page_is_discovered_and_callable_through_iglobal(self, paged_stub_client, clock):
        client = paged_stub_client
        g = IGlobal.__new__(IGlobal)
        g._cache_tools(client.list_tools())

        expected = {'stub.tool_0', 'stub.tool_1', 'stub.tool_2'}
        assert {t['name'] for t in g.list_namespaced_tools(lambda: client, 'stub')} == expected
        result = g.call_tool(lambda: client, server_name='stub', tool_name='tool_2', arguments={'k': 'v'})
        assert result['received_arguments'] == {'k': 'v'}

    def test_tool_added_after_start_becomes_callable_and_ghost_is_refused(self, stub_client, live_tools_file, clock):
        client = stub_client
        g = IGlobal.__new__(IGlobal)
        g._cache_tools(client.list_tools())
        assert {t['name'] for t in g.list_namespaced_tools(lambda: client, 'stub')} == {'stub.echo_tool'}

        # The server grows a tool while the engine keeps running.
        live_tools_file.write_text(
            json.dumps(
                [
                    {'name': 'echo_tool', 'description': 'echo', 'inputSchema': {'type': 'object'}},
                    {'name': 'late_tool', 'description': 'added later', 'inputSchema': {'type': 'object'}},
                ]
            )
        )
        clock[0] += REFRESH_MIN_INTERVAL_S

        result = g.call_tool(lambda: client, server_name='stub', tool_name='late_tool', arguments={'k': 'v'})
        assert result['content'][0]['text'] == 'called late_tool'
        assert result['received_arguments'] == {'k': 'v'}

        clock[0] += REFRESH_MIN_INTERVAL_S
        with pytest.raises(ToolUnavailableError):
            g.call_tool(lambda: client, server_name='stub', tool_name='ghost_tool', arguments={})

    def test_stdio_requests_from_several_threads_do_not_starve_each_other(self, stub_client):
        errors = []

        def worker():
            try:
                for _ in range(5):
                    names = {t.name for t in stub_client.list_tools()}
                    assert 'echo_tool' in names
                    stub_client.call_tool(name='echo_tool', arguments={'msg': 'hi'})
            except Exception as e:  # pragma: no cover - failure path
                errors.append(e)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        assert not errors
        assert not any(t.is_alive() for t in threads)
