"""The stdio MCP client refuses to start on the engine's host.

A hosted engine starts a task that shares its host with ``--shared-host`` (see
the ``hosting`` module). The transport is the MCP server connection's, which the
server does not read before launch, so this is the refusal: a connection in the
``stdio`` mode is refused before any process is launched, and one in an HTTP mode
starts. ``--hosted`` alone does not refuse: that task runs on a host of its own.
"""

import os
import sys
import types

import pytest

_NODE_SRC = os.path.join(os.path.dirname(__file__), '..', '..', 'src', 'nodes', 'tool_mcp_client')
sys.path.insert(0, _NODE_SRC)

from mcp_stdio_client import McpStdioClient  # noqa: E402

_FLAGS = ('--hosted', '--shared-host')


class _Launched(Exception):
    pass


def _argv_with(monkeypatch, *flags):
    monkeypatch.setattr(sys, 'argv', [*(a for a in sys.argv if a not in _FLAGS), *flags])


def _popen_raises():
    """The node's ``self.process``, whose ``popen`` raises instead of launching."""

    def _popen(*_a, **_k):
        raise _Launched()

    return types.SimpleNamespace(popen=_popen)


@pytest.mark.parametrize('flags', [('--hosted', '--shared-host'), ('--shared-host',)])
def test_shared_host_refuses_stdio_before_launching(monkeypatch, flags):
    launched = []
    process = types.SimpleNamespace(popen=lambda *a, **k: launched.append(a))
    _argv_with(monkeypatch, *flags)

    with pytest.raises(RuntimeError, match='not available on RocketRide Cloud'):
        McpStdioClient(command='true', args=[], process=process).start()
    assert launched == []


@pytest.mark.parametrize('flags', [(), ('--hosted',)])
def test_without_shared_host_start_reaches_popen(monkeypatch, flags):
    process = _popen_raises()
    _argv_with(monkeypatch, *flags)

    with pytest.raises(_Launched):
        McpStdioClient(command='true', args=[], process=process).start()


def _started_on(monkeypatch, fields, process):
    """The node's control started on an MCP server connection holding ``fields``, its HTTP client a stand-in."""
    import importlib

    from test_one_http_client_per_caller import _Client, _Config, _connection_server

    iglobal = importlib.import_module('nodes.tool_mcp_client.IGlobal')
    _Client.built = []
    monkeypatch.setattr(iglobal, 'httpx', types.SimpleNamespace(Client=_Client, Limits=lambda **kw: kw))
    server = _connection_server(fields)
    glb = type('IGlobalUnderTest', (iglobal.IGlobal,), {'config': None, 'process': process, 'server': server})()
    glb.config = _Config(sessionKeepMinutes=0)
    glb.beginGlobal()
    return glb


def test_a_stdio_connection_is_refused_on_a_shared_host_before_launching(monkeypatch):
    """The transport is the connection's mode: the server's pre-check is gone, the node's start refuses it."""
    launched = []
    process = types.SimpleNamespace(popen=lambda *a, **k: launched.append(a))
    _argv_with(monkeypatch, '--hosted', '--shared-host')

    with pytest.raises(RuntimeError, match='not available on RocketRide Cloud'):
        _started_on(monkeypatch, {'credentialMode': 'stdio', 'commandLine': 'python -m some_server'}, process)
    assert launched == []


@pytest.mark.parametrize('mode', ['streamableHttp', 'sse'])
def test_an_http_connection_starts_on_a_shared_host(monkeypatch, mode):
    """The pair: a connection in an HTTP mode is not refused on a shared host and launches no process."""
    _argv_with(monkeypatch, '--hosted', '--shared-host')
    process = types.SimpleNamespace(popen=_popen_raises().popen)
    if mode == 'sse':
        import importlib

        iglobal = importlib.import_module('nodes.tool_mcp_client.IGlobal')
        monkeypatch.setattr(
            iglobal,
            'McpSseClient',
            lambda **kw: types.SimpleNamespace(start=lambda: None, list_tools=lambda: [], stop=lambda: None),
        )
    glb = _started_on(monkeypatch, {'credentialMode': mode, 'url': 'https://mcp.example.com/mcp'}, process)
    assert glb.transport == mode and glb._tools_by_original is not None
