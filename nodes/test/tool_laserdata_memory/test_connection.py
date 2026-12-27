# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
LaserData memory on its LaserData connection: the node always runs on the connection string the server holds.

The node asks the server for its ``laserdata`` connection when the control starts, holds the connection's
connection string on the IGlobal instance, and opens its Laser connection with it only; the namespace, stream and
recall settings stay the node's. The node has no code path for a connection string of its own. The node is loaded as test_tools loads it, its config resolved through the engine's schema except where
a test stands a removed setting beside it; the Laser connect is a recording stand-in, so nothing reaches a network.
"""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest
from rocketlib.testing.credentials import StandInServer

from .test_tools import _NODE_DIR, FakeLaser, IGlobal, IGlobalMod, _depends_stub, _instance

SERVICES = _NODE_DIR / 'services.json'

#: The password every connection string in these tests carries: no error may name it
SECRET = 'conn-secret-placeholder'

#: The connection the server hands the node in these tests
CONNECTION = f'iggy:{SECRET}@acme.laserdata.cloud:8090'

#: The node's stored config: it names its connection under the type's standard name
ON_CONNECTION = {'connection': 'LaserData memory'}


def _services() -> dict:
    """The node's services.json: JSON with ``//`` comment lines."""
    lines = [line for line in SERVICES.read_text(encoding='utf-8').splitlines() if not line.strip().startswith('//')]
    return json.loads('\n'.join(lines))


class _Config(dict):
    """
    A control's resolved config as the node reads it (``config.stream``, ``config.get``), built by hand.

    It stands a setting the services file no longer declares beside the node's own, which the engine's resolution
    cannot hold.
    """

    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError:
            raise AttributeError(name) from None


@pytest.fixture
def node(monkeypatch):
    """Make a real IGlobal on a stored config, served by a stand-in server; every started one is torn down."""
    made = []

    def make(cfg: dict, served: StandInServer, *, resolved: bool = True) -> IGlobal:
        # The class answers self.server (a read-only property on the base), restored after the test
        monkeypatch.setattr(IGlobal, 'server', served)
        monkeypatch.setitem(sys.modules, 'depends', _depends_stub())
        glb = IGlobal()
        if resolved:
            glb.glb = SimpleNamespace(logicalType='rocketride.tool_laserdata_memory', connConfig=dict(cfg))
        else:
            # A resolved config written by hand
            glb._config_restricted = _Config(cfg)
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


def test_the_service_always_takes_a_laserdata_connection():
    services = _services()
    block = services['credentials']
    assert block['type'] == 'laserdata' and block['label'] == 'LaserData memory' and block['description']
    assert 'when' not in block
    assert block['properties'] == ['laserdata_connection.connection_string']
    definitions = services['propertyDefinitions']
    field = definitions['laserdata_connection.connection_string']
    assert field['secret'] is True and field['required'] is True
    # The connection string is the connection's only: the node declares none of its own, and no secret
    for name in ('laserdata.local.connection_string', 'laserdata.cloud.connection_string'):
        assert name not in definitions, name
    own_secrets = [
        name for name, field in definitions.items() if field.get('secret') and name not in block['properties']
    ]
    assert own_secrets == []


def test_the_settings_are_the_shared_ones_at_the_root():
    """No deployment selector is left: the namespace, stream and recall settings sit at the root, as they were stored."""
    assert _services()['properties'] == [
        'type',
        'laserdata.namespace',
        'laserdata.stream',
        'laserdata.allow_namespace_override',
        'laserdata.folded',
        'laserdata.recall_limit',
        'laserdata.op_timeout',
    ]


# ==== The connection ======================================================================


def test_the_node_fetches_once_and_connects_with_the_connections_string(node, connects):
    served = StandInServer({'laserdata': {'connection_string': f'  {CONNECTION}  '}})
    glb = node({'connection': 'LaserData memory', 'stream': 'shared-memory'}, served)
    glb.beginGlobal()
    assert served.fetches == ['laserdata']
    # Held on the instance, not the class
    assert glb.__dict__['connection_string'] == CONNECTION
    assert IGlobal.connection_string == ''
    # The Laser connection opens with the connection's string and the node's own stream, once
    glb.get_laser(timeout=30)
    glb.get_laser(timeout=30)
    assert connects == [(CONNECTION, 'shared-memory')]
    assert served.fetches == ['laserdata']
    # The control's end lets it go
    glb.endGlobal()
    assert glb.connection_string == ''


# ==== No code path for a setting the node does not declare ===============================


@pytest.mark.parametrize(
    'stored',
    [
        {'profile': 'local', 'connection_string': 'iggy:own-password@own.example.com:8090'},
        {'profile': 'cloud', 'connection_string': 'u:own-password@own.laserdata.cloud:8090'},
        # A configuration stored before the deployment had a choice
        {'connection_string': 'iggy:own-password@own.example.com:8090'},
    ],
    ids=['local', 'cloud', 'no-profile'],
)
def test_the_node_has_no_code_path_for_a_connection_string_of_its_own(node, connects, stored):
    """Red on the code that connected with the node's own connection string and asked for no connection."""
    served = StandInServer({'laserdata': {'connection_string': CONNECTION}})
    glb = node({**stored, 'stream': 'rocketride-memory'}, served, resolved=False)
    glb.beginGlobal()
    assert served.fetches == ['laserdata']
    assert glb.connection_string == CONNECTION
    glb.get_laser(timeout=30)
    assert connects == [(CONNECTION, 'rocketride-memory')]


# ==== Refusals: in words, before any connection, naming no secret ==========================


def test_a_refused_fetch_reaches_the_person_in_the_servers_words_and_builds_no_client(node, connects):
    served = StandInServer({'laserdata': {'connection_string': CONNECTION}})
    served.refuse('laserdata', 'unavailable', 'no LaserData connection is chosen for this node')
    glb = node(ON_CONNECTION, served)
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
    glb = node(ON_CONNECTION, served)
    with pytest.raises(ValueError, match="connection's connection string is empty"):
        glb.beginGlobal()
    assert glb._loop is None and glb.connection_string == ''


@pytest.mark.parametrize(
    'address',
    [CONNECTION, f'http://iggy:{SECRET}@memory.example.com:3000', f'http://iggy:{SECRET}@localhost:3000'],
)
def test_the_connections_string_is_held_as_the_server_holds_it(node, connects, address):
    served = StandInServer({'laserdata': {'connection_string': address}})
    glb = node(ON_CONNECTION, served)
    glb.beginGlobal()
    assert glb.connection_string == address


def test_an_sdk_error_quoting_the_connections_string_reaches_the_caller_without_it(node, monkeypatch):
    served = StandInServer({'laserdata': {'connection_string': CONNECTION}})
    glb = node(ON_CONNECTION, served)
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
    glb = node(ON_CONNECTION, StandInServer({'laserdata': {'connection_string': CONNECTION}}))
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
