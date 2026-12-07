# =============================================================================
# MIT License
#
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""``self.server`` from the node's side (egress proxy plan §5): a thin door onto the gateway the hosting process installs."""

from __future__ import annotations

import ast
import inspect
from types import SimpleNamespace

import pytest
import rocketlib
from rocketlib import gateway as gateway_module
from rocketlib.config import CREDENTIAL_KEY
from rocketlib.filters import IEndpointBase, IGlobalBase, IInstanceBase
from rocketlib.gateway import GatewayError, NodeServer, node_server, setNodeGateway

ACCOUNT = {'node': 'work', 'control': '=control/' + '0' * 32, 'url': 'http://127.0.0.1:7480/h/openai/v1'}


class _Gateway:
    """Records every call and answers with what it was asked."""

    def __init__(self):
        self.calls = []

    def credential(self, account, scopes=()):
        self.calls.append(('credential', account, tuple(scopes), {}))
        return 'cred'

    def db_url(self, account, database, scopes=(), **kwargs):
        self.calls.append(('db_url', account, (database, *scopes), kwargs))
        return 'url'

    def db_engine(self, account, database, **kwargs):
        self.calls.append(('db_engine', account, (database,), kwargs))
        return 'engine'

    def db_connect(self, account, connect, database, **kwargs):
        self.calls.append(('db_connect', account, (connect, database), kwargs))
        return 'connection'

    def http(self, account=None, scopes=(), **kwargs):
        self.calls.append(('http', account, tuple(scopes), kwargs))
        return 'client'

    def async_http(self, account=None, scopes=(), **kwargs):
        self.calls.append(('async_http', account, tuple(scopes), kwargs))
        return 'async client'


@pytest.fixture
def gateway():
    """Install a recording gateway; removed after."""
    recorder = _Gateway()
    setNodeGateway(recorder)  # the engine's one call, at its start
    yield recorder
    gateway_module._test_gateway(None, unset=True)


def _instance():
    """An instance as a node author writes one; ``server`` needs nothing the engine sets."""

    class _Node(IInstanceBase):
        pass

    return _Node()


def test_it_is_exported_beside_the_doors():
    for name in ('setNodeGateway', 'GatewayError', 'NodeServer'):
        assert name in rocketlib.__all__
        assert getattr(rocketlib, name) is getattr(gateway_module, name)


def test_every_base_has_the_one_server():
    assert isinstance(node_server, NodeServer)
    # Each base now hands back its own BindingServer, because that is where
    # credentials(type) lives, and each one DELEGATES to the one NodeServer:
    # what matters is that no base gets a server of its own, not that the
    # three are the same object
    for served in (_instance().server, IGlobalBase().server, IEndpointBase().server):
        assert served._global_server is node_server


def test_a_node_cannot_replace_it():
    with pytest.raises(AttributeError):
        _instance().server = object()


@pytest.mark.parametrize(
    'call',
    [
        lambda server: server.credential(ACCOUNT),
        lambda server: server.db_url(ACCOUNT, 'sales'),
        lambda server: server.http(),
        lambda server: server.async_http(ACCOUNT),
    ],
)
def test_without_a_gateway_every_call_says_this_engine_has_no_egress_proxy(call):
    setNodeGateway(None)
    with pytest.raises(GatewayError, match='no egress proxy'):
        call(_instance().server)


def test_each_call_reaches_the_installed_gateway_unchanged(gateway):
    server = _instance().server
    assert server.credential(ACCOUNT, ['read']) == 'cred'
    assert server.db_url(ACCOUNT, 'sales', ['read'], driver='mysql+pymysql') == 'url'
    assert server.http(ACCOUNT, timeout=5) == 'client'
    assert server.async_http() == 'async client'
    assert gateway.calls == [
        ('credential', ACCOUNT, ('read',), {}),
        ('db_url', ACCOUNT, ('sales', 'read'), {'driver': 'mysql+pymysql'}),
        ('http', ACCOUNT, (), {'timeout': 5}),
        ('async_http', None, (), {}),
    ]


def test_a_gateway_installed_after_the_node_was_built_is_the_one_used():
    # The data server installs it at start-up, but a node keeps nothing of it
    server = _instance().server
    installed = _Gateway()
    setNodeGateway(installed)
    server.http()
    assert installed.calls


# ==== The gateway is the engine's (R389) =======================================


def test_a_nodes_gateway_after_start_is_refused_and_every_node_keeps_the_real_one(gateway):
    """A node installs a gateway of its own after the engine's: refused, and other nodes' self.server still reach the real one."""
    fake = _Gateway()
    with pytest.raises(RuntimeError, match='installed once'):
        setNodeGateway(fake)
    with pytest.raises(RuntimeError, match='installed once'):
        rocketlib.setNodeGateway(fake)  # the same setter, by its exported name
    assert _instance().server.http() == 'client'
    assert gateway.calls == [('http', None, (), {})] and fake.calls == []


def test_none_after_a_gateway_is_refused(gateway):
    """None after the engine's gateway would cut every node off: refused, and the real one stays."""
    with pytest.raises(RuntimeError, match='installed once'):
        setNodeGateway(None)
    assert _instance().server.credential(ACCOUNT) == 'cred'


def test_a_second_none_is_refused_too():
    """An engine with no proxy made its one call (None): a node's later call, None or not, is refused."""
    setNodeGateway(None)
    for later in (None, _Gateway()):
        with pytest.raises(RuntimeError, match='installed once'):
            setNodeGateway(later)
    with pytest.raises(GatewayError, match='no egress proxy'):
        _instance().server.http()


def test_rebinding_a_name_in_the_module_swaps_and_wraps_nothing(gateway, monkeypatch):
    """The gateway is held in a closure, and NodeServer captured its reader: no module attribute reaches either."""
    fake = _Gateway()
    monkeypatch.setattr(gateway_module, '_gateway', fake, raising=False)
    monkeypatch.setattr(gateway_module, '_installed', lambda: fake)
    assert _instance().server.http() == 'client'
    assert len(gateway.calls) == 1 and fake.calls == []


def _credentialed(conn_config):
    """An IGlobal whose control's config is ``conn_config``, and an instance of its binding."""

    class _Global(IGlobalBase):
        pass

    node = _Global()
    node.glb = SimpleNamespace(controlId='', logicalType='store_qdrant', connConfig=conn_config)
    instance = _instance()
    instance.IGlobal = node
    return node, instance


def test_a_node_with_a_credential_gets_a_server_bound_to_it(gateway):
    # The server writes the value at the config root; the IGlobal and its
    # instances get a server bound to it, so credential() needs no argument
    node, instance = _credentialed({'score': 0.25, CREDENTIAL_KEY: ACCOUNT})
    server = node.server
    assert server is not node_server and server.account == ACCOUNT
    assert instance.server.account == ACCOUNT

    assert server.credential() == 'cred'
    assert instance.server.credential(scopes=['read']) == 'cred'
    assert server.http(server.account) == 'client'
    assert gateway.calls == [
        ('credential', ACCOUNT, (), {}),
        ('credential', ACCOUNT, ('read',), {}),
        ('http', ACCOUNT, (), {}),
    ]


def test_an_explicit_value_still_wins_and_http_with_none_is_still_open_egress(gateway):
    other = dict(ACCOUNT, node='other')
    node, _ = _credentialed({CREDENTIAL_KEY: ACCOUNT})
    node.server.credential(other)
    node.server.http()
    assert gateway.calls == [('credential', other, (), {}), ('http', None, (), {})]


@pytest.mark.parametrize('conn_config', [{}, {'score': 0.25}, {CREDENTIAL_KEY: 'not a value'}, None])
def test_a_node_without_a_credential_keeps_the_shared_server(gateway, conn_config):
    node, instance = _credentialed(conn_config)
    # The shared, UNBOUND server - reached through each base's own
    # BindingServer wrapper, which is where credentials(type) lives
    assert node.server._global_server is node_server
    assert instance.server._global_server is node_server
    assert node_server.account is None
    # In words that cover both reasons: no declaration, or a mode its "when" leaves out
    with pytest.raises(GatewayError) as refused:
        node.server.credential()
    assert str(refused.value) == (
        'this node has no connection: its service declares none, or its configuration selects '
        'a mode that uses none; name the one to use'
    )
    assert gateway.calls == []


#: A database login's resolved value (E6a): the protocol's listener, and the login ``<type>/<label>``.
LOGIN = {
    'node': 'db_1',
    'control': '=control/' + '0' * 32,
    'url': '',
    'host': '127.0.0.1',
    'port': 7481,
    'user': 'postgres/' + '0' * 32 + '~db_1~write',
    'verify': None,
    'scopes': ['write'],
    'protocol': 'postgres',
    'type': 'postgres',
}


def test_a_database_node_gets_its_engine_and_raw_connection_on_its_own_login(gateway):
    # The node names only its database: the login is the credential its server is bound to
    node, instance = _credentialed({CREDENTIAL_KEY: LOGIN})

    assert node.server.db_engine('sales', poolclass='NullPool') == 'engine'
    assert instance.server.db_connect(print, 'sales', connect_timeout=3) == 'connection'
    assert gateway.calls == [
        ('db_engine', LOGIN, ('sales',), {'poolclass': 'NullPool'}),
        ('db_connect', LOGIN, (print, 'sales'), {'connect_timeout': 3}),
    ]


@pytest.mark.parametrize(
    'call', [lambda server: server.db_engine('sales'), lambda server: server.db_connect(print, 'sales')]
)
def test_a_node_without_a_credential_has_no_database_login(gateway, call):
    node, _ = _credentialed({})
    with pytest.raises(GatewayError, match='has no connection'):
        call(node.server)
    assert gateway.calls == []


@pytest.mark.parametrize(
    'call', [lambda server: server.db_engine('sales'), lambda server: server.db_connect(print, 'sales')]
)
def test_without_a_gateway_a_database_login_says_this_engine_has_no_egress_proxy(call):
    setNodeGateway(None)
    node, _ = _credentialed({CREDENTIAL_KEY: LOGIN})
    with pytest.raises(GatewayError, match='no egress proxy'):
        call(node.server)


def test_rocketlib_never_imports_ai():
    # ai passes the gateway in; the reverse would tie the engine library to the server's package
    tree = ast.parse(inspect.getsource(gateway_module))
    imported = [
        node.module if isinstance(node, ast.ImportFrom) else alias.name
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    ]
    assert not [name for name in imported if name and name.split('.')[0] == 'ai']
