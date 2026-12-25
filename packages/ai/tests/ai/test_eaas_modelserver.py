"""ai.eaas — a bare --modelserver port names the model server on this host.

Tasks receive the address as given; a bare port carries no host for a launcher
to remap, and the client SDK would read the digits as a hostname.
"""

import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from ai import eaas
from ai.eaas import _normalize_modelserver
from ai.modules.task.launcher.docker import rewrite_loopback


@pytest.mark.parametrize(
    ('address', 'expected'),
    [
        ('5590', 'localhost:5590'),
        ('localhost:5590', 'localhost:5590'),
        ('192.168.1.100:5590', '192.168.1.100:5590'),
        ('wss://model.rocketride.dev:443', 'wss://model.rocketride.dev:443'),
    ],
)
def test_modelserver_address(address, expected):
    assert _normalize_modelserver(address) == expected


def test_a_bare_port_reaches_a_task_container_through_the_host_gateway():
    """What a bare port becomes is an address the docker runtime moves to the host gateway."""
    assert rewrite_loopback(_normalize_modelserver('5590')) == 'host.docker.internal:5590'


def _boot(monkeypatch, unreadable=None):
    """
    Stand run() on a server that serves nothing, with the credential declarations read as ``unreadable`` says.

    Args:
        monkeypatch: The test's monkeypatch.
        unreadable: What ``node_store.unavailable`` answers after the read: None for a read that succeeded.

    Returns:
        ``(seen, refreshed)``: the configuration run() gave the server, with ``served`` set once it serves,
        and the stand-in for the read of the declarations.
    """
    import rocketlib

    from ai.account import account
    from ai.modules import shell
    from ai.modules.task import node_store

    seen = {}

    class FakeServer:
        """A WebServer that keeps the configuration it is given and serves nothing."""

        def __init__(self, config, standardEndpoints):
            """Keep the configuration run() built."""
            seen.update(config)
            self.app = SimpleNamespace(state=SimpleNamespace())

        def use(self, name):
            """Take a module; the task module leaves its server on app.state, as the real one does."""
            if name == 'task':
                self.app.state.task = SimpleNamespace(subscribe_server_bus=lambda: None)
                self.app.state.app_build = SimpleNamespace(start=lambda: None)

        async def serve(self):
            """Return at once, having been asked to serve."""
            seen['served'] = True

    monkeypatch.setattr(sys, 'argv', ['eaas.py', '--modelserver=5590'])
    monkeypatch.setattr(eaas, 'WebServer', FakeServer)
    monkeypatch.setattr(eaas, '_require_writable_task_data', lambda: None)
    monkeypatch.setattr(eaas, '_make_engine_private', lambda: None)
    monkeypatch.setattr(account, 'init_account', AsyncMock())
    monkeypatch.setattr(shell, 'register_public_pages', AsyncMock())
    # The credential declarations are not read from a rail here; run() reads them once the account is up
    refreshed = AsyncMock()
    monkeypatch.setattr(node_store, 'refresh_declarations', refreshed)
    monkeypatch.setattr(node_store, 'unavailable', lambda: unreadable)
    # The engine loads no node folder in this test process
    monkeypatch.setattr(rocketlib, 'loadInstalledNodes', lambda folders=None: None, raising=False)
    return seen, refreshed


async def test_run_gives_the_server_the_full_address(monkeypatch):
    """run() normalizes --modelserver: the server, and so every task, gets host:port."""
    seen, refreshed = _boot(monkeypatch)

    await eaas.run()

    assert seen['modelserver'] == 'localhost:5590'
    assert seen['served'] is True
    refreshed.assert_awaited_once_with()


async def test_run_refuses_to_start_when_the_credential_declarations_cannot_be_read(monkeypatch):
    """Nothing reads the declarations again by itself: a server started without them is not started."""
    from ai.modules.task import node_store

    seen, refreshed = _boot(monkeypatch, unreadable=node_store.DECLARATIONS_UNREADABLE)

    with pytest.raises(SystemExit) as refused:
        await eaas.run()

    refreshed.assert_awaited_once_with()
    assert 'NODE_REGISTRY_UNAVAILABLE' in str(refused.value)
    assert 'served' not in seen
