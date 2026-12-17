"""The agent gets a tool's answer from tools/call, never the protocol's metadata.

MCP reserves ``_meta`` (on the result and on each content block) for the client
and the server: a server's name, its timing, its tracing. The node returned the
whole ``tools/call`` result, so every agent showed that to its model. The node
now returns the result without its ``_meta``, and each content block (with any
resource embedded in it) without its own; ``structuredContent`` is the tool's
data and is kept whole.
"""

import os
import subprocess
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
_PROCESS = types.SimpleNamespace(popen=subprocess.Popen)


def _tool(name):
    return McpToolDef(name=name, description='', inputSchema={'type': 'object', 'properties': {}})


class _AnsweringClient:
    """A started MCP session whose every tools/call answers ``answer``."""

    def __init__(self, answer):
        self.answer = answer

    def call_tool(self, *, name, arguments):
        return self.answer


def _request(client, tool):
    """One request on ``client``, on a control whose catalog holds ``tool``, as an agent calls it."""
    iglobal = IGlobal.__new__(IGlobal)
    iglobal._cache_tools([tool])
    instance = IInstance.__new__(IInstance)
    instance.IGlobal = iglobal
    instance._settings = types.SimpleNamespace(serverName='srv')
    instance._client, instance._session_lock = client, threading.Lock()
    return instance


def test_agent_gets_the_answer_and_the_error_flag_without_meta():
    answer = {
        'content': [
            {'type': 'text', 'text': 'no such repo', '_meta': {'trace/span': 'abc'}},
            {
                'type': 'resource',
                'resource': {'uri': 'file:///r.txt', 'text': 'body', '_meta': {'cache/hit': True}},
            },
        ],
        'structuredContent': {'repo': None, '_meta': 'the tool owns this field'},
        'isError': True,
        '_meta': {'server/name': 'backend-7', 'server/elapsedMs': 41},
    }

    result = _request(_AnsweringClient(answer), _tool('lookup'))._tool_invoke_dynamic(
        tool_name='srv.lookup', input_obj={}
    )

    assert result == {
        'content': [
            {'type': 'text', 'text': 'no such repo'},
            {'type': 'resource', 'resource': {'uri': 'file:///r.txt', 'text': 'body'}},
        ],
        'structuredContent': {'repo': None, '_meta': 'the tool owns this field'},
        'isError': True,
    }


def test_answer_from_a_stdio_server_reaches_the_agent_without_meta():
    """The stub server over stdio stamps ``_meta`` on its result and on its content block."""
    client = McpStdioClient(command=sys.executable, args=[STUB_SERVER], timeout_s=10.0, process=_PROCESS)
    client.start()
    try:
        request = _request(client, _tool('echo_tool'))
        result = request._tool_invoke_dynamic(tool_name='srv.echo_tool', input_obj={'msg': 'hi'})
    finally:
        client.stop()

    assert result == {
        'content': [{'type': 'text', 'text': 'called echo_tool'}],
        'received_arguments': {'msg': 'hi'},
    }
