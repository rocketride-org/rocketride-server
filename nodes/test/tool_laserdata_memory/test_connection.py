# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
LaserData memory on a LaserData connection: a node on the "connection" profile runs on the string the server holds.

Such a node asks the server for its ``laserdata`` connection when the control starts, holds the connection's
connection string on the IGlobal instance, and opens its Laser connection with it only; the namespace, stream and
recall settings stay the node's. The local and cloud profiles, and a configuration stored before profiles existed,
ask for no connection and run exactly as before. The node is loaded as test_tools loads it, its config resolved
through the engine's schema; the Laser connect is a recording stand-in, so nothing reaches a network.
"""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest
from rocketlib.testing.credentials import StandInServer

from .test_tools import _NODE_DIR, FakeLaser, IGlobal, IGlobalMod, _conn_config, _depends_stub, _instance

SERVICES = _NODE_DIR / 'services.json'

#: The password every connection string in these tests carries: no error may name it
SECRET = 'conn-secret-placeholder'

#: The connection the server hands the node in these tests
CONNECTION = f'iggy:{SECRET}@acme.laserdata.cloud:8090'


def _services() -> dict:
    """The node's services.json: JSON with ``//`` comment lines."""
    lines = [line for line in SERVICES.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


@pytest.fixture
def node(monkeypatch):
    """Make a real IGlobal on a stored config, served by a stand-in server; every started one is torn down."""
    made = []

    def make(cfg: dict, served: StandInServer) -> IGlobal:
        # The class answers self.server (a read-only property on the base), restored after the test
        monkeypatch.setattr(IGlobal, 'server', served)
        monkeypatch.setitem(sys.modules, 'depends', _depends_stub())
        glb = IGlobal()
        glb.glb = SimpleNamespace(logicalType='tool_laserdata_memory', connConfig=_conn_config(cfg))
        made.append(glb)
        return glb

    yield make
    for glb in made:
        if glb._loop is not None:
            glb.endGlobal()


@pytest.fixture
def connects(monkeypatch):
    """Record every Laser connect as ``(connection string, stream)``, answering with a stand-in connection."""
    seen = []

    async def connect(connection_string, stream):
        seen.append((connection_string, stream))
        return FakeLaser({'calls': []})

    monkeypatch.setattr(IGlobalMod, '_connect', connect)
    return seen


# ==== The service file ================================================================


def test_the_service_declares_a_laserdata_connection_on_the_connection_profile_only():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'laserdata' and block['label'] == 'LaserData memory' and block['description']
    assert block['when'] == {'profile': ['connection']}
    assert block['properties'] == ['laserdata_connection.connection_string']
    field = services['propertyDefinitions']['laserdata_connection.connection_string']
    assert field['secret'] is True and field['required'] is True
    # The profile selector gains the choice; its branch lists no connection string of its own
    profile = services['properties'][1]
    assert profile['name'] == 'profile' and profile['default'] == 'local'
    assert list(profile['enum']) == ['local', 'cloud', 'connection']
    on_connection = profile['enum']['connection']['properties']
    assert not [name for name in on_connection if 'connection_string' in name]
    # The shared settings are listed in every branch, so they keep their stored place beside the selector
    shared = set(profile['enum']['local']['properties']) - {'laserdata.local.connection_string'}
    assert shared == set(on_connection)
    # The node's own connection strings stay as they were
    for name in ('laserdata.local.connection_string', 'laserdata.cloud.connection_string'):
        own = services['propertyDefinitions'][name]
        assert own['secret'] is True and own['required'] is True


# ==== The connection mode ===============================================================


def test_on_the_connection_profile_the_node_fetches_once_and_connects_with_the_connections_string(node, connects):
    served = StandInServer({'laserdata': {'connection_string': f'  {CONNECTION}  '}})
    glb = node({'profile': 'connection', 'stream': 'shared-memory'}, served)
    glb.beginGlobal()
    assert served.fetches == [('laserdata', ())]
    # Held on the instance, not the class
    assert glb.__dict__['connection_string'] == CONNECTION
    assert IGlobal.connection_string == ''
    # The Laser connection opens with the connection's string and the node's own stream, once
    glb.get_laser(timeout=30)
    glb.get_laser(timeout=30)
    assert connects == [(CONNECTION, 'shared-memory')]
    assert served.fetches == [('laserdata', ())]
    # The control's end lets it go
    glb.endGlobal()
    assert glb.connection_string == ''


# ==== Every stored configuration with its own string runs as before ======================


@pytest.mark.parametrize(
    'stored',
    [
        {'profile': 'local', 'connection_string': 'iggy:iggy@localhost:8090'},
        {'profile': 'cloud', 'connection_string': 'u:p@own.laserdata.cloud:8090'},
        # A configuration stored before the deployment had a choice: the default branch
        {'connection_string': 'iggy:iggy@localhost:8090'},
    ],
)
def test_a_node_on_its_own_connection_string_asks_for_no_connection(node, connects, stored):
    # A server holding a connection the node must not take
    served = StandInServer({'laserdata': {'connection_string': CONNECTION}})
    glb = node(stored, served)
    glb.beginGlobal()
    assert served.fetches == []
    assert glb.connection_string == stored['connection_string']
    glb.get_laser(timeout=30)
    assert connects == [(stored['connection_string'], 'rocketride-memory')]


def test_an_empty_own_connection_string_is_refused_as_before_and_asks_for_no_connection(node):
    from rocketlib.config import ConfigError

    served = StandInServer({'laserdata': {'connection_string': CONNECTION}})
    glb = node({'profile': 'local', 'connection_string': ''}, served)
    with pytest.raises(ConfigError, match='"local.connection_string" is required'):
        glb.beginGlobal()
    assert served.fetches == []


# ==== Refusals: in words, before any connection, naming no secret ==========================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_builds_no_client(node, connects):
    served = StandInServer({'laserdata': {'connection_string': CONNECTION}})
    served.refuse('laserdata', 'unavailable', 'no LaserData connection is chosen for this node')
    glb = node({'profile': 'connection'}, served)
    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()
    message = str(refused.value)
    assert 'no LaserData connection is chosen for this node' in message
    assert 'Settings > Agent Connections' in message
    assert SECRET not in message
    # No bridge, no connection, nothing held
    assert glb._loop is None and glb._laser is None and glb.connection_string == ''
    assert connects == []


@pytest.mark.parametrize('held', ['', '   ', None])
def test_a_connection_with_no_connection_string_is_refused(node, held):
    served = StandInServer({'laserdata': {'connection_string': held}})
    glb = node({'profile': 'connection'}, served)
    with pytest.raises(ValueError, match="connection's connection string is empty"):
        glb.beginGlobal()
    assert glb._loop is None and glb.connection_string == ''


@pytest.mark.parametrize(
    'address',
    [f'http://iggy:{SECRET}@memory.example.com:3000', f'HTTP://iggy:{SECRET}@10.0.0.7:3000'],
)
def test_the_connections_string_over_plain_http_to_another_machine_is_refused_in_words(node, connects, address):
    served = StandInServer({'laserdata': {'connection_string': address}})
    glb = node({'profile': 'connection'}, served)
    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()
    message = str(refused.value)
    assert 'This LaserData connection would send its password in clear text' in message
    assert 'connection string' in message
    assert SECRET not in message and 'example.com' not in message
    assert glb._loop is None and glb.connection_string == ''
    assert connects == []


@pytest.mark.parametrize(
    'address',
    [f'http://iggy:{SECRET}@localhost:3000', f'http://iggy:{SECRET}@127.0.0.1:3000', CONNECTION],
)
def test_the_connections_string_to_this_machine_or_not_over_plain_http_is_allowed(node, connects, address):
    served = StandInServer({'laserdata': {'connection_string': address}})
    glb = node({'profile': 'connection'}, served)
    glb.beginGlobal()
    assert glb.connection_string == address


@pytest.mark.parametrize('user', ['http', 'ws', 'HTTP'])
@pytest.mark.parametrize('on_connection', [True, False], ids=['connection', 'own-string'])
def test_a_native_string_whose_user_reads_like_a_scheme_is_not_judged_as_a_url(node, connects, user, on_connection):
    """Red on the code that judged every string as a URL: ``http:pw@localhost`` read as scheme http with no host."""
    address = f'{user}:{SECRET}@localhost:8090'
    served = StandInServer({'laserdata': {'connection_string': address}})
    stored = {'profile': 'connection'} if on_connection else {'profile': 'local', 'connection_string': address}
    glb = node(stored, served)
    try:
        glb.beginGlobal()
    except ValueError as refused:
        pytest.fail(f'a native connection string to this machine was refused: {refused}')
    assert glb.connection_string == address


def test_the_nodes_own_string_over_plain_http_to_another_machine_is_refused_too(node):
    served = StandInServer()
    glb = node({'profile': 'local', 'connection_string': f'http://iggy:{SECRET}@memory.example.com:3000'}, served)
    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()
    message = str(refused.value)
    assert 'The LaserData memory node would send its password in clear text' in message
    assert SECRET not in message
    assert served.fetches == [] and glb._loop is None


def test_an_sdk_error_quoting_the_connections_string_reaches_the_caller_without_it(node, monkeypatch):
    served = StandInServer({'laserdata': {'connection_string': CONNECTION}})
    glb = node({'profile': 'connection'}, served)
    glb.beginGlobal()

    async def refused(connection_string, _stream):
        raise RuntimeError(f'could not reach {connection_string} (password {SECRET} rejected)')

    monkeypatch.setattr(IGlobalMod, '_connect', refused)
    inst, _ = _instance()
    inst.IGlobal = glb
    with pytest.raises(RuntimeError) as failed:
        inst.remember({'content': 'a fact'})
    message = str(failed.value)
    assert 'connect failed' in message
    assert SECRET not in message and CONNECTION not in message


def test_a_close_error_quoting_the_connections_string_is_logged_without_it(node, connects, monkeypatch):
    """Red on the code that logged the close error's raw text: the warning quoted the string and its password."""
    glb = node({'profile': 'connection'}, StandInServer({'laserdata': {'connection_string': CONNECTION}}))
    glb.beginGlobal()
    glb.get_laser(timeout=30)

    async def refused(_laser):
        raise RuntimeError(f'close of {CONNECTION} failed (password {SECRET} rejected)')

    logged = []
    monkeypatch.setattr(IGlobalMod, '_close', refused)
    monkeypatch.setattr(IGlobalMod, 'warning', logged.append)
    glb.endGlobal()

    assert len(logged) == 1 and 'connection close failed' in logged[0], logged
    assert SECRET not in logged[0] and CONNECTION not in logged[0]
