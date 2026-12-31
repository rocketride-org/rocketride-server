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
import sys
import threading
import types
from pathlib import Path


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
    from _tool_mcp_client_under_test.mcp_stdio_client import McpToolDef  # noqa: E402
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
    def test_non_dict_unchanged(self):
        assert strip_synthesized_args(None) is None
        assert strip_synthesized_args('x') == 'x'


# ---------------------------------------------------------------------------
# IGlobal cached-descriptor contract — server-free production path
# ---------------------------------------------------------------------------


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
