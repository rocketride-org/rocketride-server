"""Tests for zero-argument MCP tool handling (issue #1404).

Reasoning-model agents silently drop a tool whose input schema has no
``properties``. The MCP client now normalizes such schemas to carry a single
synthesized optional no-op field (``rr_no_args``) so strict models keep the
tool, and strips that field again before the real ``tools/call``.

Covers:
- ``normalize_tool_input_schema`` (pure) — every degenerate schema shape.
- The production invoke path — synthesized placeholders are removed, while a
  real MCP argument named ``rr_no_args`` is preserved.
- End-to-end against a stub stdio MCP server: discovery shapes + transport
  normalization.
"""

import os
import subprocess
import sys
import threading
import types
from pathlib import Path

import pytest

# Import the node modules the same way the sibling test_sse_redirect.py does:
# add the node source dir to sys.path and import the transport standalone.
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
    from _tool_mcp_client_under_test.IGlobal import IGlobal  # noqa: E402
    from _tool_mcp_client_under_test.IInstance import IInstance  # noqa: E402
    from _tool_mcp_client_under_test.mcp_schema import (  # noqa: E402
        NOOP_ARG_NAME,
        normalize_tool_input_schema,
        strip_synthesized_args,
    )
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


# ---------------------------------------------------------------------------
# normalize_tool_input_schema — pure unit tests
# ---------------------------------------------------------------------------


class TestNormalizeSchema:
    def _assert_synthesized(self, schema):
        props = schema.get('properties')
        assert isinstance(props, dict)
        assert list(props.keys()) == [NOOP_ARG_NAME]
        assert props[NOOP_ARG_NAME]['type'] == 'string'
        assert schema['type'] == 'object'
        assert schema.get('required') == []

    def test_none_is_synthesized(self):
        self._assert_synthesized(normalize_tool_input_schema(None))

    def test_non_dict_is_synthesized(self):
        self._assert_synthesized(normalize_tool_input_schema('not-a-schema'))
        self._assert_synthesized(normalize_tool_input_schema(123))

    def test_bare_object_is_synthesized(self):
        # The exact shape the transports used to default to.
        self._assert_synthesized(normalize_tool_input_schema({'type': 'object'}))

    def test_explicit_empty_properties_is_synthesized(self):
        self._assert_synthesized(normalize_tool_input_schema({'type': 'object', 'properties': {}, 'required': []}))

    def test_non_empty_properties_passes_through_unchanged(self):
        original = {
            'type': 'object',
            'properties': {'msg': {'type': 'string'}},
            'required': ['msg'],
        }
        result = normalize_tool_input_schema(original)
        assert result is original  # untouched, same object
        assert NOOP_ARG_NAME not in result['properties']

    def test_preserves_extra_schema_keys(self):
        result = normalize_tool_input_schema({'type': 'object', 'title': 'Foo', 'description': 'bar'})
        assert result['title'] == 'Foo'
        assert result['description'] == 'bar'
        self._assert_synthesized(result)


# ---------------------------------------------------------------------------
# strip_synthesized_args — pure unit tests
# ---------------------------------------------------------------------------


class TestStripSynthesizedArgs:
    def test_strips_noop_key(self):
        assert strip_synthesized_args({NOOP_ARG_NAME: 'whatever', 'a': 1}) == {'a': 1}

    def test_strips_when_only_noop(self):
        assert strip_synthesized_args({NOOP_ARG_NAME: ''}) == {}

    def test_leaves_real_args_untouched(self):
        args = {'a': 1, 'b': 2}
        assert strip_synthesized_args(args) == {'a': 1, 'b': 2}

    def test_empty_dict_unchanged(self):
        assert strip_synthesized_args({}) == {}

    def test_non_dict_unchanged(self):
        assert strip_synthesized_args(None) is None
        assert strip_synthesized_args('x') == 'x'


# ---------------------------------------------------------------------------
# IGlobal cached-descriptor contract — server-free production path
# ---------------------------------------------------------------------------


def test_list_namespaced_tools_emits_cached_schema_under_camel_case_key():
    """The production cache accessor exposes the MCP schema as ``inputSchema``."""
    schema = {
        'type': 'object',
        'properties': {'query': {'type': 'string'}},
        'required': ['query'],
    }
    tool = McpToolDef(name='search', description='Search documents', inputSchema=schema)
    iglobal = IGlobal.__new__(IGlobal)
    iglobal._cache_tools([tool])

    # The request's session answers a refresh with the same catalog, should one fall due
    session = types.SimpleNamespace(list_tools=lambda: [tool])
    [descriptor] = iglobal.list_namespaced_tools(lambda: session, 'cached')

    assert descriptor['name'] == 'cached.search'
    assert descriptor['description'] == 'Search documents'
    assert descriptor['inputSchema'] is schema
    assert descriptor['inputSchema'] == schema
    assert 'input_schema' not in descriptor


class _RecordingClient:
    def __init__(self):
        self.calls = []

    def call_tool(self, *, name, arguments):
        self.calls.append((name, arguments))
        return {'received_arguments': arguments}


def _instance_with_cached_tool(tool):
    """A request whose session is a recording client, on a control whose catalog holds ``tool``."""
    client = _RecordingClient()
    iglobal = IGlobal.__new__(IGlobal)
    iglobal._cache_tools([tool])
    instance = IInstance.__new__(IInstance)
    instance.IGlobal = iglobal
    instance._settings = types.SimpleNamespace(serverName='cached')
    instance._client, instance._session_lock = client, threading.Lock()
    return instance, client


def test_invoke_strips_synthesized_noop_argument_before_tools_call():
    instance, client = _instance_with_cached_tool(
        McpToolDef(
            name='zero_arg',
            description='',
            inputSchema=normalize_tool_input_schema(None),
            has_synthesized_noop_arg=True,
        )
    )

    result = instance._tool_invoke_dynamic(tool_name='cached.zero_arg', input_obj={NOOP_ARG_NAME: 'ignored'})

    assert result['received_arguments'] == {}
    assert client.calls == [('zero_arg', {})]


def test_invoke_preserves_real_rr_no_args_argument_before_tools_call():
    schema = {
        'type': 'object',
        'properties': {NOOP_ARG_NAME: {'type': 'string'}},
        'required': [NOOP_ARG_NAME],
    }
    instance, client = _instance_with_cached_tool(
        McpToolDef(name='real_rr_no_args', description='', inputSchema=schema)
    )

    result = instance._tool_invoke_dynamic(
        tool_name='cached.real_rr_no_args', input_obj={NOOP_ARG_NAME: 'forward this'}
    )

    assert result['received_arguments'] == {NOOP_ARG_NAME: 'forward this'}
    assert client.calls == [('real_rr_no_args', {NOOP_ARG_NAME: 'forward this'})]


# ---------------------------------------------------------------------------
# End-to-end against the stub stdio MCP server
# ---------------------------------------------------------------------------


@pytest.fixture
def client():
    c = McpStdioClient(command=sys.executable, args=[STUB_SERVER], timeout_s=10.0, process=_PROCESS)
    c.start()
    try:
        yield c
    finally:
        c.stop()


class TestStubIntegration:
    def test_zero_arg_tools_get_nonempty_properties(self, client):
        tools = {t.name: t for t in client.list_tools()}
        assert set(tools) == {'no_schema_tool', 'empty_props_tool', 'echo_tool'}

        # Both zero-argument shapes are normalized to a non-empty properties map
        # carrying the synthesized no-op field.
        for name in ('no_schema_tool', 'empty_props_tool'):
            props = tools[name].inputSchema.get('properties')
            assert isinstance(props, dict) and props, f'{name} still has empty properties'
            assert NOOP_ARG_NAME in props, f'{name} missing synthesized arg'
            assert tools[name].has_synthesized_noop_arg

    def test_real_arg_tool_schema_untouched(self, client):
        tools = {t.name: t for t in client.list_tools()}
        echo = tools['echo_tool'].inputSchema
        assert set(echo['properties']) == {'msg'}
        assert NOOP_ARG_NAME not in echo['properties']
        assert not tools['echo_tool'].has_synthesized_noop_arg

    def test_synthesized_arg_never_reaches_server(self, client):
        # Exercise the transport with the exact arguments the production invoke
        # path sends after it removes the presentation-only no-op field.
        model_args = strip_synthesized_args({NOOP_ARG_NAME: 'ignored'})
        result = client.call_tool(name='no_schema_tool', arguments=model_args)
        assert result['received_arguments'] == {}

    def test_empty_call_succeeds(self, client):
        result = client.call_tool(name='empty_props_tool', arguments={})
        assert result['received_arguments'] == {}

    def test_real_args_pass_through(self, client):
        result = client.call_tool(name='echo_tool', arguments={'msg': 'hi'})
        assert result['received_arguments'] == {'msg': 'hi'}
