# Copyright 2026 Aparavi Software AG. MIT License.
import asyncio

import pytest


def test_make_engine_client_requires_uri(monkeypatch):
    from ai.modules.mcp.engine import make_engine_client

    monkeypatch.delenv('RR_MCP_ENGINE_URI', raising=False)
    monkeypatch.setenv('RR_APIKEY', 'k')
    with pytest.raises(ValueError):
        make_engine_client({})


def test_make_engine_client_requires_auth(monkeypatch):
    from ai.modules.mcp.engine import make_engine_client

    monkeypatch.setenv('RR_MCP_ENGINE_URI', 'ws://localhost:5565')
    monkeypatch.delenv('RR_MCP_ENGINE_AUTH', raising=False)
    monkeypatch.delenv('RR_APIKEY', raising=False)
    with pytest.raises(ValueError):
        make_engine_client({})


def test_make_engine_client_never_reads_the_clients_names(monkeypatch):
    """ROCKETRIDE_URI / ROCKETRIDE_AUTH / ROCKETRIDE_APIKEY are what a CLIENT reads, not this server module."""
    from ai.modules.mcp.engine import make_engine_client

    for name in ('RR_MCP_ENGINE_URI', 'RR_MCP_ENGINE_AUTH', 'RR_APIKEY'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv('ROCKETRIDE_URI', 'ws://localhost:5565')
    monkeypatch.setenv('ROCKETRIDE_AUTH', 'client-auth')
    monkeypatch.setenv('ROCKETRIDE_APIKEY', 'client-key')
    with pytest.raises(ValueError, match='RR_MCP_ENGINE_URI'):
        make_engine_client({})
    with pytest.raises(ValueError, match='RR_MCP_ENGINE_AUTH/RR_APIKEY'):
        make_engine_client({'rocketride_uri': 'ws://localhost:5565'})


def test_make_engine_client_falls_back_to_the_servers_own_key(monkeypatch):
    from ai.modules.mcp import engine

    monkeypatch.delenv('RR_MCP_ENGINE_AUTH', raising=False)
    monkeypatch.setenv('RR_APIKEY', 'server-key')
    built = {}
    monkeypatch.setattr(engine, 'WsEngineClient', lambda **kwargs: built.update(kwargs) or kwargs)
    engine.make_engine_client({'rocketride_uri': 'ws://localhost:5565'})
    assert built['auth'] == 'server-key'

    monkeypatch.setenv('RR_MCP_ENGINE_AUTH', 'mcp-key')
    engine.make_engine_client({'rocketride_uri': 'ws://localhost:5565'})
    assert built['auth'] == 'mcp-key'


class _FakeUnderlyingClient:
    """Stand-in for RocketRideClient that records lifecycle calls without any I/O."""

    def __init__(self) -> None:
        self.connect_calls = 0
        self.connect_gate = None  # optional asyncio.Event: connect() suspends until set
        self.disconnect_calls = 0
        self.get_tasks_calls = 0

    async def connect(self) -> None:
        self.connect_calls += 1
        if self.connect_gate is not None:
            await self.connect_gate.wait()

    async def disconnect(self) -> None:
        self.disconnect_calls += 1

    async def get_tasks(self) -> list:
        self.get_tasks_calls += 1
        return []


def _make_client_with_fake():
    """Build a real WsEngineClient (no network) and swap in the fake underlying client."""
    from ai.modules.mcp.engine import WsEngineClient

    client = WsEngineClient(uri='ws://localhost:5565', auth='test-auth')
    fake = _FakeUnderlyingClient()
    client._client = fake
    return client, fake


async def _get_tasks(client):
    return await client.with_sdk(lambda sdk: sdk.get_tasks())


async def test_with_sdk_runs_the_call_on_the_callers_own_sdk_client():
    client, fake = _make_client_with_fake()

    seen = await client.with_sdk(lambda sdk: _async_value(sdk))

    assert seen is fake and fake.connect_calls == 1


async def test_ensure_connected_memoizes_across_sequential_calls():
    client, fake = _make_client_with_fake()

    await _get_tasks(client)
    await _get_tasks(client)

    assert fake.connect_calls == 1
    assert fake.get_tasks_calls == 2
    assert client._connected is True


async def test_ensure_connected_memoizes_under_concurrent_calls():
    """Both calls start while the first connect is genuinely suspended, so
    this pins the lock — an ungated fake could pass with no synchronization
    at all (first coroutine finishes connect before the second checks).
    """
    client, fake = _make_client_with_fake()
    fake.connect_gate = asyncio.Event()

    first = asyncio.create_task(_get_tasks(client))
    await asyncio.sleep(0)
    second = asyncio.create_task(_get_tasks(client))
    await asyncio.sleep(0)

    assert fake.connect_calls == 1  # second call waits on the lock, no second connect
    fake.connect_gate.set()
    await asyncio.gather(first, second)

    assert fake.connect_calls == 1
    assert client._connected is True


async def test_close_disconnects_when_connected():
    client, fake = _make_client_with_fake()

    await _get_tasks(client)
    assert client._connected is True

    await client.close()

    assert fake.disconnect_calls == 1
    assert client._connected is False


async def test_close_is_noop_when_never_connected():
    client, fake = _make_client_with_fake()

    await client.close()

    assert fake.disconnect_calls == 0
    assert client._connected is False


async def test_close_is_idempotent_when_called_twice():
    client, fake = _make_client_with_fake()

    await _get_tasks(client)
    await client.close()
    await client.close()

    assert fake.disconnect_calls == 1
    assert client._connected is False


async def test_transport_drop_unlatches_connected_so_next_call_reconnects():
    """A 'Server is not connected' RuntimeError from the SDK clears the
    cached flag: the singleton must reconnect on the next call instead of
    failing for the life of the process. An unrelated RuntimeError must NOT
    clear it (a spurious re-connect() on a live SDK client is unsafe).
    """
    client, fake = _make_client_with_fake()
    await _get_tasks(client)
    assert client._connected is True

    async def _raise(message):
        raise RuntimeError(message)

    with pytest.raises(RuntimeError):
        await client.with_sdk(lambda sdk: _raise('Server is not connected'))
    assert client._connected is False  # unlatched -> next call reconnects

    await _get_tasks(client)
    assert client._connected is True and fake.connect_calls == 2

    with pytest.raises(RuntimeError):
        await client.with_sdk(lambda sdk: _raise('bad argument'))
    assert client._connected is True


def _async_value(value):
    async def _coro():
        return value

    return _coro()


@pytest.mark.parametrize('configured', ['server-key\n', 'server-key\r\n', '  server-key\t'])
def test_make_engine_client_sends_the_servers_key_as_the_server_reads_it(monkeypatch, configured):
    from ai.modules.mcp import engine

    monkeypatch.delenv('RR_MCP_ENGINE_AUTH', raising=False)
    monkeypatch.setenv('RR_APIKEY', configured)
    built = {}
    monkeypatch.setattr(engine, 'WsEngineClient', lambda **kwargs: built.update(kwargs) or kwargs)
    engine.make_engine_client({'rocketride_uri': 'ws://localhost:5565'})
    assert built['auth'] == 'server-key'


def test_make_engine_client_treats_a_blank_server_key_as_none(monkeypatch):
    from ai.modules.mcp.engine import make_engine_client

    monkeypatch.delenv('RR_MCP_ENGINE_AUTH', raising=False)
    monkeypatch.setenv('RR_APIKEY', ' \n')
    with pytest.raises(ValueError, match='RR_MCP_ENGINE_AUTH/RR_APIKEY'):
        make_engine_client({'rocketride_uri': 'ws://localhost:5565'})


@pytest.mark.parametrize(
    ('uri', 'base_url'),
    [
        ('WSS://host/', 'https://host'),
        ('Ws://localhost:5565', 'http://localhost:5565'),
        ('HTTPS://host:8443', 'https://host:8443'),
        ('localhost:5565', 'http://localhost:5565'),
        ('tcp://localhost:5565', 'http://localhost:5565'),
        ('5590', 'http://localhost:5590'),
        ('wss://operator:s3cret@host:8443/', 'https://host:8443'),
        ('operator:s3cret@localhost:5565', 'http://localhost:5565'),
    ],
)
def test_base_url_reads_the_scheme_as_the_client_does(uri, base_url):
    from ai.modules.mcp.engine import WsEngineClient

    assert WsEngineClient(uri=uri, auth='k').base_url == base_url


class _UnauthedGuard:
    def __init__(self) -> None:
        self.unauthed = 0
        self.peak = 0

    async def connect(self) -> None:
        from ai.constants import CONST_MAX_UNAUTHED_CONNS_PER_IP

        if self.unauthed >= CONST_MAX_UNAUTHED_CONNS_PER_IP:
            raise ConnectionError('closed by the engine: 1008 policy violation (too many unauthenticated)')
        self.unauthed += 1
        self.peak = max(self.peak, self.unauthed)
        try:
            for _ in range(5):
                await asyncio.sleep(0)
        finally:
            self.unauthed -= 1


async def test_a_burst_of_per_caller_clients_never_trips_the_engines_unauthenticated_guard():
    from ai.constants import CONST_MAX_UNAUTHED_CONNS_PER_IP

    guard = _UnauthedGuard()
    clients = []
    for _ in range(CONST_MAX_UNAUTHED_CONNS_PER_IP + 1):
        client, fake = _make_client_with_fake()
        fake.connect = guard.connect
        clients.append(client)

    results = await asyncio.gather(
        *(client.with_sdk(lambda sdk: sdk.get_tasks()) for client in clients), return_exceptions=True
    )

    assert [r for r in results if isinstance(r, BaseException)] == []
    assert guard.peak < CONST_MAX_UNAUTHED_CONNS_PER_IP
