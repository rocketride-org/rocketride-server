# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
store_milvus reaches Milvus through the egress proxy's gRPC lane, on a connection, holding no key (E4).

The store's real pymilvus client, built the way the node builds it (``uri`` at
the proxy's gRPC listener, the slot value ``<label>:<engine token>`` where its
token goes, the channel options that keep the environment's proxy off),
calls a stand-in Milvus (a grpcio server answering ``MilvusService`` with
pymilvus's own protobufs) through the real ``GrpcRelay`` with a fake
identity. The stand-in records each call's method, metadata and deadline: it
sees the connection's key as pymilvus sends a token (base64, in
``authorization``) and never the label, the engine's token or any hook
header. The milvus type is the engine's own answer, read from this tree's
``services.credentials.json``.

The last test drives every store operation through the same relay against a
real Milvus when ``RR_TEST_MILVUS_URI`` names one: the type's allow list lets
through all the node does and refuses the key's admin calls.
"""

import base64
import json
import os
import re
import sys
from concurrent import futures
from pathlib import Path
from types import ModuleType, SimpleNamespace
from urllib.parse import urlsplit
from uuid import uuid4

import grpc
import pytest

pytest.importorskip('pymilvus')

import rocketlib  # noqa: E402
from rocketlib import IJson, getCredentialTypes  # noqa: E402
from rocketlib.config import ConfigError, resolveConfig  # noqa: E402

from pymilvus import settings as milvus_settings  # noqa: E402
from pymilvus.client.connection_manager import ConnectionManager  # noqa: E402
from pymilvus.client.grpc_handler import GrpcHandler as _RealGrpcHandler  # noqa: E402
from pymilvus.grpc_gen import common_pb2, milvus_pb2, milvus_pb2_grpc  # noqa: E402

from ai.egress.core import ProxyCore  # noqa: E402
from ai.egress.credential_types import CredentialTypes  # noqa: E402
from ai.egress.grpc_relay import GrpcRelay  # noqa: E402
from ai.egress.grpc_sdk import grpc_slot_value  # noqa: E402
from ai.egress.identity import EngineRef, Grant, IdentityError  # noqa: E402
from ai.egress.label import parse_label  # noqa: E402

from test._egress import CONTROL, ENGINE_TOKEN, LABEL, egress_credential  # noqa: E402
from test.framework.discovery import _parse_service_json  # noqa: E402

import nodes.store_milvus.IValidator as validator  # noqa: E402
from nodes.store_milvus.milvus import DEFAULT_TIMEOUT, Store  # noqa: E402

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'store_milvus'

#: The node's logical type.
_LOGICAL_TYPE = 'milvus'

#: The gRPC service every Milvus call names.
_SERVICE = 'milvus.proto.milvus.MilvusService'

#: The connection's key, which only the stand-in may see (base64, as pymilvus sends a token).
APIKEY = 'REAL-zilliz-key-for-tests'  # gitleaks:allow (a fixture: the key the relay writes into the slot)

#: The methods the type lets through, as recorded from a real Milvus (services.credentials.json).
ALLOWED = {
    'Connect',
    'DescribeCollection',
    'CreateCollection',
    'CreateIndex',
    'AllocTimestamp',
    'DescribeIndex',
    'LoadCollection',
    'GetLoadingProgress',
    'Query',
    'Search',
    'Upsert',
    'Delete',
}


# =============================================================================
# The stand-in Milvus, the relay and the store
# =============================================================================


class _Milvus:
    """
    A grpcio server answering MilvusService: Connect, DescribeCollection (no such collection) and ListCredUsers.

    Each call is recorded as ``{method, metadata, deadline}``; ``deadline`` is
    the seconds the call had left when it arrived, None when it had none.
    """

    def __init__(self) -> None:
        self.calls = []
        self.server = grpc.server(futures.ThreadPoolExecutor(max_workers=8))

        def record(method, context):
            remaining = context.time_remaining()
            self.calls.append(
                {
                    'method': method,
                    'metadata': dict(context.invocation_metadata()),
                    'deadline': remaining if remaining is not None and remaining < 1e6 else None,
                }
            )

        def connect(request, context):
            record('Connect', context)
            return milvus_pb2.ConnectResponse(status=common_pb2.Status(code=0), identifier=7)

        def describe(request, context):
            record('DescribeCollection', context)
            missing = common_pb2.Status(error_code=common_pb2.CollectionNotExists, code=100, reason='not found')
            return milvus_pb2.DescribeCollectionResponse(status=missing)

        def users(request, context):
            record('ListCredUsers', context)
            return milvus_pb2.ListCredUsersResponse(status=common_pb2.Status(code=0), usernames=['root'])

        raw = lambda b: b  # noqa: E731 - requests are read as raw bytes
        out = lambda m: m.SerializeToString()  # noqa: E731
        handlers = {
            'Connect': grpc.unary_unary_rpc_method_handler(connect, raw, out),
            'DescribeCollection': grpc.unary_unary_rpc_method_handler(describe, raw, out),
            'ListCredUsers': grpc.unary_unary_rpc_method_handler(users, raw, out),
        }
        self.server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler(_SERVICE, handlers),))
        self.port = self.server.add_insecure_port('127.0.0.1:0')
        self.server.start()

    def methods(self):
        """The methods that reached the stand-in, in order."""
        return [call['method'] for call in self.calls]


class _Identity:
    """The engine holding ENGINE_TOKEN, and every label of CONTROL granted the connection's fields at the origin."""

    def __init__(self, origin: str, fields: dict) -> None:
        self.origin = origin
        self.fields = fields

    async def engine_for(self, token, peer):
        if token != ENGINE_TOKEN:
            raise IdentityError(401, 'unknown_engine', 'no')
        return EngineRef('e1')

    async def grant(self, engine, label, provider):
        # The binding each call named (R396), in order, and whether it named a binding part at all
        BINDINGS.append(engine.binding)
        HOOKED.append(engine.hooked)
        if label.control != CONTROL:
            raise IdentityError(403, 'not_held', 'no')
        return Grant(label.control_id, label.account, provider, self.origin, dict(self.fields), targets=())

    async def admits(self, engine, label):
        return None


#: The binding every call through the relay named, as the stand-in identity was asked (R396)
BINDINGS = []

#: Whether each call through the relay named a binding part at all (False: unhooked)
HOOKED = []


def _milvus_type() -> CredentialTypes:
    """The engine's milvus type, alone: what the proxy serves it with."""
    engine = IJson.toDict(getCredentialTypes([]))
    assert 'milvus' in engine, 'the engine reads another services.credentials.json'
    return CredentialTypes.from_mapping({'milvus': engine['milvus']}, strict=True)


def _relay(origin: str, fields: dict):
    """
    The real gRPC relay on a loopback listener, private origins allowed (a Milvus on the LAN).

    Returns:
        ``(core, port)``; stop the core when done.
    """
    core = ProxyCore(workers=2, name='egress-milvus-test')
    core.start()
    relay = GrpcRelay(identity=_Identity(origin, fields), types=_milvus_type(), allow_private=True)
    listener = core.add_tcp_listener('grpc', relay.handle, '127.0.0.1')
    return core, listener.port


@pytest.fixture
def milvus():
    """A stand-in Milvus, stopped after the test."""
    standin = _Milvus()
    try:
        yield standin
    finally:
        standin.server.stop(0)


@pytest.fixture
def through_relay(milvus):
    """
    Open stores on a connection at a fresh relay to the stand-in.

    Yields:
        ``open(fields)``: a Store on a connection holding ``fields``, its
        client built by the node's own code. Each relay listens on its own
        port, so pymilvus (which shares a channel per address and token) opens
        a new channel for each test.
    """
    cores = []
    stores = []

    def open_store(fields):
        core, port = _relay(f'http://127.0.0.1:{milvus.port}', fields)
        cores.append(core)
        store = Store(
            _LOGICAL_TYPE, {'collection': 'docs', 'score': 0.5}, {}, egress_credential(f'http://127.0.0.1:{port}')
        )
        stores.append(store)
        return store

    try:
        yield open_store
    finally:
        for store in stores:
            if store.client is not None:
                store.client.close()
        # pymilvus keeps every channel in its manager: close them all, so none outlives its relay
        ConnectionManager._reset_instance()
        for core in cores:
            core.stop()


class _Refusing(_Identity):
    """The engine is held, and the label's grant refused with the proxy's own words."""

    async def grant(self, engine, label, provider):
        raise IdentityError(403, 'not_held', 'The milvus connection is not held by this run')


def test_a_refused_connect_names_its_status_and_the_proxys_words_and_never_the_slot(milvus):
    """R121 A2 item 12: the connect error says why again, with the label and the engine's token scrubbed."""
    core = ProxyCore(workers=2, name='egress-milvus-refused')
    core.start()
    try:
        relay = GrpcRelay(
            identity=_Refusing(f'http://127.0.0.1:{milvus.port}', {}), types=_milvus_type(), allow_private=True
        )
        listener = core.add_tcp_listener('grpc', relay.handle, '127.0.0.1')
        with pytest.raises(Exception) as failed:
            Store(
                _LOGICAL_TYPE,
                {'collection': 'docs', 'score': 0.5},
                {},
                egress_credential(f'http://127.0.0.1:{listener.port}'),
            )
    finally:
        ConnectionManager._reset_instance()
        core.stop()

    message = str(failed.value)
    assert message.startswith('Failed to connect to Milvus through the egress proxy (')
    # The cause is back: the proxy's own words, which name the type and never a value
    assert 'The milvus connection is not held by this run' in message
    # Never chained, and nothing of the slot in the text
    assert failed.value.__cause__ is None and failed.value.__suppress_context__
    for secret in _slot_parts():
        assert secret not in message
    assert milvus.calls == []


def test_a_connect_error_that_quotes_the_slot_is_scrubbed_of_every_form_of_it():
    from nodes.store_milvus.milvus import SCRUBBED, connect_failure

    credential = egress_credential('http://127.0.0.1:1')
    slot = grpc_slot_value(credential)
    quoted = f'bad token {slot} / {base64.b64encode(slot.encode()).decode()} / {LABEL} / {ENGINE_TOKEN}'

    class _Status:
        name = 'UNAUTHENTICATED'

    class _RpcError(Exception):
        def code(self):
            return _Status()

        def details(self):
            return quoted

    message = connect_failure(_RpcError(), credential)

    assert message.startswith(
        'Failed to connect to Milvus through the egress proxy (_RpcError UNAUTHENTICATED): bad token '
    )
    for secret in _slot_parts():
        assert secret not in message
    assert message.count(SCRUBBED) == 4


def _slot_parts():
    """Everything of the slot that must never reach the provider: the label, the engine's token and the slot."""
    slot = grpc_slot_value(egress_credential('http://127.0.0.1:1'))
    return (LABEL, ENGINE_TOKEN, slot, base64.b64encode(slot.encode()).decode())


def _assert_only_the_key(call, key):
    """One call reached the provider with the connection's key (or none) and nothing of the engine's."""
    metadata = call['metadata']
    if key:
        assert metadata['authorization'] == base64.b64encode(key.encode()).decode()
    else:
        assert 'authorization' not in metadata
    assert not [name for name in metadata if name.startswith('x-rr-')]
    for secret in _slot_parts():
        assert not any(secret in str(value) for value in metadata.values())


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_milvus_credential_and_no_server_or_key():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'milvus'}
    form = json.dumps([service['properties'], service['propertyDefinitions']])
    for name in ('apikey', 'token', 'password', 'host', 'port', 'profile', 'ROCKETRIDE_MILVUS_APIKEY'):
        assert not re.search(rf'\b{name}\b', form), name
    # A pipe written with a server and a key converts: the key goes silently, the server is named, nothing is refused
    legacy = service['legacy']
    assert {'host', 'port', 'apikey'} <= set(legacy['dropped'])
    assert [rule['key'] for rule in legacy['warn']] == ['profile', 'host', 'port']
    assert 'refuse' not in legacy


@pytest.mark.parametrize(
    'stored',
    [
        {'apikey': 'k'},
        {'token': 'k'},
        {'host': 'in03-x.zillizcloud.com'},
        {'port': 19530},
        {'uri': 'http://milvus.lan:19530'},
        {'user': 'root', 'password': 'Milvus'},
    ],
)
def test_the_config_holds_no_server_and_no_key(stored):
    with pytest.raises(ConfigError):
        resolveConfig(rocketlib.getServiceSchema(_LOGICAL_TYPE), stored)


def test_the_node_source_reads_no_key_and_no_server():
    """No config, environment or file read of a key or a server anywhere in the node's code."""
    source = '\n'.join(path.read_text(encoding='utf-8') for path in sorted(NODE.glob('*.py')))

    for read in (
        r"""\[\s*['"](apikey|token|password|user|host|port|uri)['"]\s*\]""",
        r"""\.get\(\s*['"](apikey|token|password|user|host|port|uri)['"]""",
        r'os\.environ|getenv|ROCKETRIDE_MILVUS|MILVUS_URI',
        r'\bopen\(',
    ):
        assert not re.search(read, source), read
    assert not (NODE / 'mode.py').exists()


def test_the_engines_milvus_type_is_a_grpc_type_with_an_optional_base64_key():
    kind = IJson.toDict(getCredentialTypes([]))['milvus']

    assert (kind['transport'], kind['grpcServices'], kind['origin']) == ('grpc', [_SERVICE], '$url')
    assert kind['auth'] == [
        {'type': 'header', 'name': 'authorization', 'value': '$apikey', 'encoding': 'base64', 'optional': True}
    ]
    fields = {field['name']: field for field in kind['properties']}
    assert set(fields) == {'url', 'apikey', 'caCertificate'}
    assert fields['url'].get('required') is True
    # A keyless local Milvus is a connection too
    assert fields['apikey'].get('required') is not True and fields['apikey']['secret'] is True
    # A private CA, trusted beside the usual roots (R121): plain and optional
    ca = fields['caCertificate']
    assert ca.get('secret') is not True and ca.get('required') is not True
    assert kind['tls'] == {'ca': '$caCertificate'}
    (rule,) = kind['allow']
    allowed = re.fullmatch(r'\^/milvus\\\.proto\\\.milvus\\\.MilvusService/\((.*)\)\$', rule['url'])
    assert allowed and set(allowed.group(1).split('|')) == ALLOWED
    assert set(rule) == {'url'}
    # Its Test (R121 item 9): Connect, its answer's common.Status read for a refused key
    assert kind['test'] == {'grpc': f'/{_SERVICE}/Connect', 'statusField': True}


def test_pymilvus_is_pinned_to_the_version_the_allow_list_names_the_calls_of():
    """R121 item 10: a pymilvus that sends another method would be refused, so the pin moves with the list."""
    from importlib.metadata import version

    lines = (Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'store_milvus' / 'requirements.txt').read_text()
    (pin,) = [line for line in lines.splitlines() if line.startswith('pymilvus')]
    assert pin == f'pymilvus=={version("pymilvus")}'


# =============================================================================
# The store, through the real relay
# =============================================================================


def test_the_store_reaches_milvus_through_the_relay_with_the_key_in_its_metadata(milvus, through_relay):
    store = through_relay({'url': 'http://unused', 'apikey': APIKEY})

    assert store._doesCollectionExist() is False

    assert milvus.methods() == ['Connect', 'DescribeCollection']
    for call in milvus.calls:
        _assert_only_the_key(call, APIKEY)
    # The node's own attributes hold neither the label, the engine's token nor
    # the slot: they went straight into the client. The pymilvus client itself
    # keeps what it was handed (its config's token, its connection registry),
    # as any SDK holds its credential; it is the one place they live
    kept = json.dumps({name: repr(value) for name, value in vars(store).items() if name != 'client'})
    assert store.client is not None
    for secret in _slot_parts():
        assert secret not in kept


def test_every_call_names_the_binding_current_as_it_is_made_and_the_provider_never_sees_it(milvus, through_relay):
    """
    R396 step 2 (i): pymilvus's token slot is fixed when its client is built, so the binding rides beside it per call.

    The client is built inside one request (its Connect names that one), and
    a later call made inside another request names that other one; a call
    made with no request current names none. The stand-in Milvus never sees
    any x-rr- metadata.
    """
    from ai.egress.client import set_binding_source

    current = {'binding': 'a' * 32}
    set_binding_source(lambda: current['binding'])
    try:
        BINDINGS.clear()
        HOOKED.clear()
        store = through_relay({'url': 'http://unused', 'apikey': APIKEY})
        current['binding'] = 'b' * 32
        assert store._doesCollectionExist() is False
        current['binding'] = ''
        assert store._doesCollectionExist() is False
    finally:
        set_binding_source(None)

    assert milvus.methods() == ['Connect', 'DescribeCollection', 'DescribeCollection']
    assert BINDINGS == ['a' * 32, 'b' * 32, '']
    # the last one the explicit none: hooked, no request current
    assert HOOKED == [True, True, True]
    for call in milvus.calls:
        _assert_only_the_key(call, APIKEY)


def test_only_a_channel_aimed_at_the_proxy_gets_the_binding_interceptor(monkeypatch):
    """A Milvus the node would dial directly never receives a correlationId."""
    from pymilvus.client.grpc_handler import GrpcHandler

    import nodes.store_milvus.milvus as milvus_module

    made = []
    real = milvus_module.binding_interceptor
    monkeypatch.setattr(milvus_module, 'binding_interceptor', lambda: made.append(1) or real())
    milvus_module.bind_pymilvus_calls('127.0.0.1:65001')

    elsewhere = GrpcHandler(uri='http://127.0.0.1:65002')
    assert made == []
    proxied = GrpcHandler(uri='http://127.0.0.1:65001')
    assert made == [1]
    for handler in (elsewhere, proxied):
        handler.close()


class _Pymilvus2Handler:
    """GrpcHandler's channel setup in the older shape (pymilvus 2): no argument, the channel stored on the handler."""

    def __init__(self, address):
        self._address = address
        self._channel = None
        self._setup_grpc_channel()

    def _setup_grpc_channel(self):
        if self._channel is None:
            self._channel = grpc.insecure_channel(self._address)
        self._final_channel = self._channel
        self._stub = milvus_pb2_grpc.MilvusServiceStub(self._final_channel)

    def close(self):
        self._channel.close()


class _Pymilvus3Handler:
    """
    GrpcHandler's channel setup as pymilvus 3.0.4 has it.

    ``_setup_grpc_channel(channel=None)`` returns ``(final_channel, stub)`` and
    stores them only for the handler's own channel; ``reconnect`` builds its
    channel apart, for the same address or a new one, and stores what it is
    handed back.
    """

    def __init__(self, address):
        self._address = address
        self._channel = None
        self._setup_grpc_channel()

    def _create_grpc_channel(self, address=None):
        return grpc.insecure_channel(address or self._address)

    def _setup_grpc_channel(self, channel=None):
        update_self = channel is None
        if update_self and self._channel is None:
            self._channel = self._create_grpc_channel()
        final_channel = channel if channel is not None else self._channel
        stub = milvus_pb2_grpc.MilvusServiceStub(final_channel)
        if update_self:
            self._final_channel, self._stub = final_channel, stub
        return final_channel, stub

    def reconnect(self, address=None):
        target = address or self._address
        new_channel = self._create_grpc_channel(target)
        final_channel, stub = self._setup_grpc_channel(channel=new_channel)
        self._channel.close()
        self._channel, self._final_channel, self._stub, self._address = new_channel, final_channel, stub, target
        return new_channel

    def close(self):
        self._channel.close()


class _UnknownHandler(_RealGrpcHandler):
    """
    A pymilvus whose GrpcHandler builds its channel some other way: the hook finds no ``_setup_grpc_channel`` to wrap.

    The hook reads the method from the CLASS and finds a property, not a
    callable, so it logs and installs nothing; pymilvus itself, which builds
    this class with its own arguments when the stand-in module stands in for
    the real one, still sets up its channel as the real handler does (the
    property hands an instance the real method), so the node starts and its
    calls go out unhooked.
    """

    # Never the real class's mark, should an earlier test have hooked it: this one is not hooked
    _rr_binding_hook = False

    @property
    def _setup_grpc_channel(self):
        """The real handler's channel setup, as an instance reaches it; on the class a property, never callable."""
        return super()._setup_grpc_channel


@pytest.fixture
def hook(monkeypatch):
    """
    Install the node's hook on a stand-in ``pymilvus.client.grpc_handler``, counting interceptors and warnings.

    Yields:
        ``install(cls, target)`` (the stand-in's ``GrpcHandler`` is ``cls``, or
        None for a pymilvus with no such module), ``made`` (one entry per
        binding interceptor built) and ``logged`` (each warning's text).
    """
    import nodes.store_milvus.milvus as milvus_module

    made, logged = [], []
    real = milvus_module.binding_interceptor
    monkeypatch.setattr(milvus_module, 'binding_interceptor', lambda: made.append(1) or real())
    monkeypatch.setattr(milvus_module, 'warning', logged.append)
    monkeypatch.setattr(milvus_module, '_unhookable_logged', False)

    def install(cls, target):
        if cls is None:
            monkeypatch.setitem(sys.modules, 'pymilvus.client.grpc_handler', None)
        else:
            module = ModuleType('pymilvus.client.grpc_handler')
            module.GrpcHandler = cls
            monkeypatch.setitem(sys.modules, 'pymilvus.client.grpc_handler', module)
        milvus_module.bind_pymilvus_calls(target)

    yield SimpleNamespace(install=install, made=made, logged=logged)


def test_the_pymilvus_3_channel_setup_is_hooked_at_connect_and_at_a_reconnect(hook):
    hook.install(_Pymilvus3Handler, '127.0.0.1:65011')

    handler = _Pymilvus3Handler('127.0.0.1:65011')
    assert hook.made == [1]
    assert handler._final_channel is not handler._channel

    # A reconnect to the proxy: the channel it hands in is wrapped, and what it stores is the wrapped one
    raw = handler.reconnect()
    assert hook.made == [1, 1]
    assert handler._final_channel is not raw

    # A reconnect to another address gets no binding interceptor
    raw = handler.reconnect('127.0.0.1:65012')
    assert hook.made == [1, 1]
    assert handler._final_channel is raw
    handler.close()
    assert hook.logged == []


def test_the_older_channel_setup_is_hooked(hook):
    hook.install(_Pymilvus2Handler, '127.0.0.1:65013')

    proxied = _Pymilvus2Handler('127.0.0.1:65013')
    assert hook.made == [1]
    assert proxied._final_channel is not proxied._channel
    elsewhere = _Pymilvus2Handler('127.0.0.1:65014')
    assert hook.made == [1]
    assert elsewhere._final_channel is elsewhere._channel
    for handler in (proxied, elsewhere):
        handler.close()
    assert hook.logged == []


@pytest.mark.parametrize('cls', [_UnknownHandler, None], ids=['no channel setup', 'no grpc_handler module'])
def test_a_pymilvus_the_hook_does_not_know_is_logged_once_and_never_raises(hook, cls):
    from nodes.store_milvus.milvus import UNHOOKABLE

    hook.install(cls, '127.0.0.1:65015')
    hook.install(cls, '127.0.0.1:65015')

    assert len(hook.logged) == 1 and UNHOOKABLE in hook.logged[0]
    assert hook.made == []


def test_with_a_pymilvus_the_hook_does_not_know_the_node_starts_and_its_calls_go_out_unhooked(
    milvus, through_relay, hook, monkeypatch
):
    """Never fail closed on a shipped node: the calls name no binding part, which the proxy serves by default."""
    from pymilvus.client.grpc_handler import GrpcHandler

    from ai.egress.client import set_binding_source

    # The real handler as pymilvus ships it, whatever an earlier test hooked; the node sees one it does not know
    setup = GrpcHandler.__dict__['_setup_grpc_channel']
    monkeypatch.setattr(GrpcHandler, '_setup_grpc_channel', getattr(setup, '__wrapped__', setup))

    set_binding_source(lambda: 'a' * 32)
    try:
        BINDINGS.clear()
        HOOKED.clear()
        with monkeypatch.context() as patched:
            unknown = ModuleType('pymilvus.client.grpc_handler')
            unknown.GrpcHandler = _UnknownHandler
            patched.setitem(sys.modules, 'pymilvus.client.grpc_handler', unknown)
            store = through_relay({'url': 'http://unused', 'apikey': APIKEY})
        assert store.client is not None
        assert store._doesCollectionExist() is False
    finally:
        set_binding_source(None)

    assert milvus.methods() == ['Connect', 'DescribeCollection']
    # Even inside a request, no call names a binding part: unhooked
    assert HOOKED == [False, False] and BINDINGS == ['', '']
    for call in milvus.calls:
        _assert_only_the_key(call, APIKEY)
    # One warning, with nothing of the connection in it
    assert len(hook.logged) == 1
    for secret in (APIKEY, ENGINE_TOKEN, LABEL):
        assert secret not in hook.logged[0]


def test_a_keyless_connection_sends_no_authorization(milvus, through_relay):
    for fields in ({'url': 'http://unused', 'apikey': ''}, {'url': 'http://unused'}):
        milvus.calls.clear()
        store = through_relay(fields)
        assert store._doesCollectionExist() is False

        assert milvus.methods() == ['Connect', 'DescribeCollection']
        for call in milvus.calls:
            _assert_only_the_key(call, None)


def test_the_environments_proxies_and_milvus_variables_change_nothing(milvus, through_relay, monkeypatch):
    """By default grpcio follows GRPC_PROXY / HTTPS_PROXY (the control); the store's channel never does."""
    dead = 'http://127.0.0.1:9'
    for name in ('GRPC_PROXY', 'grpc_proxy', 'HTTPS_PROXY', 'https_proxy', 'HTTP_PROXY', 'http_proxy'):
        monkeypatch.setenv(name, dead)
    for name in ('no_grpc_proxy', 'NO_PROXY', 'no_proxy'):
        monkeypatch.delenv(name, raising=False)
    # What pymilvus read from MILVUS_URI / MILVUS_DEFAULT_CONNECTION at import (its orm's default only)
    monkeypatch.setattr(milvus_settings.Config, 'MILVUS_URI', 'http://127.0.0.1:9')
    monkeypatch.setenv('MILVUS_URI', 'http://127.0.0.1:9')

    # The control: a channel without the option goes to the dead proxy
    with grpc.insecure_channel(f'127.0.0.1:{milvus.port}') as plain:
        with pytest.raises(grpc.RpcError) as failed:
            plain.unary_unary(f'/{_SERVICE}/Connect')(b'', timeout=5)
    assert failed.value.code() == grpc.StatusCode.UNAVAILABLE
    assert milvus.calls == []

    store = through_relay({'url': 'http://unused', 'apikey': APIKEY})
    assert store._doesCollectionExist() is False
    assert milvus.methods() == ['Connect', 'DescribeCollection']
    _assert_only_the_key(milvus.calls[-1], APIKEY)


def test_a_call_off_the_allow_list_is_refused_before_the_provider(milvus, through_relay):
    """The key may be an admin's: its admin calls (users here) never leave the proxy."""
    store = through_relay({'url': 'http://unused', 'apikey': APIKEY})

    with pytest.raises(Exception, match='does not allow this request'):
        store.client.list_users(timeout=5)
    assert 'ListCredUsers' not in milvus.methods()


def test_the_nodes_timeout_bounds_the_connect_and_a_plain_call_has_no_deadline(milvus, through_relay):
    """The client's timeout bounds its Connect only (pymilvus); a call that names none goes without a deadline."""
    store = through_relay({'url': 'http://unused', 'apikey': APIKEY})
    store._doesCollectionExist()

    connect, describe = milvus.calls
    # bounded by the node's timeout: grpc-timeout travels with limited
    # precision, rounded up, and the stand-in reads what remains on its own
    # clock, so it can see a few milliseconds over (measured: 60.008 of 60)
    assert connect['deadline'] is not None and 0 < connect['deadline'] <= DEFAULT_TIMEOUT + 1
    assert describe['deadline'] is None


# =============================================================================
# Save-time validation: no probe
# =============================================================================


@pytest.fixture
def warnings(monkeypatch):
    """The validator's warnings."""
    seen = []
    monkeypatch.setattr(validator, 'warning', seen.append)
    return seen


def _validator(conn_config):
    v = validator.IValidator()
    v.glb = SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig=conn_config)
    return v


def test_a_save_checks_the_collection_name_and_probes_nothing(warnings):
    _validator({'collection': 'docs'}).validateConfig()
    assert warnings == []

    _validator({'collection': 'bad-name'}).validateConfig()
    assert len(warnings) == 1 and 'Invalid collection name' in warnings[0]


def test_a_save_with_a_key_in_the_config_fails_the_schema_check(warnings):
    with pytest.raises(ConfigError, match='apikey'):
        _validator({'collection': 'docs', 'apikey': 'k'}).validateConfig()
    assert warnings == []


# =============================================================================
# A real Milvus: every operation through the relay
# =============================================================================


def test_every_store_operation_passes_the_allow_list_on_a_real_milvus():
    """
    Each operation the node and its tools use, through the relay with the engine's type, against a real Milvus.

    Runs when RR_TEST_MILVUS_URI names one (``http://<host>:<port>``, no auth),
    as ``test_store_milvus_live.py`` does; skipped otherwise.
    """
    uri = os.environ.get('RR_TEST_MILVUS_URI')
    if not uri:
        pytest.skip('Set RR_TEST_MILVUS_URI to a Milvus test server; CI starts none yet (#3094)')
    from ai.common.schema import Doc, DocFilter, DocMetadata, QuestionText

    url = urlsplit(uri)
    core, port = _relay(f'http://{url.hostname}:{url.port or 19530}', {'url': uri})
    store = None
    try:
        config = {'collection': 'rr_egress_' + uuid4().hex, 'score': 0.0}
        store = Store(_LOGICAL_TYPE, config, {}, egress_credential(f'http://127.0.0.1:{port}'))

        def doc(object_id, chunk_id, content, vector):
            metadata = DocMetadata(objectId=object_id, chunkId=chunk_id, parent=f'/{object_id}', isDeleted=False)
            return Doc(page_content=content, metadata=metadata, embedding=vector, embedding_model='m')

        assert store.count_documents() == 0
        store.addChunks([doc('a', 0, 'alpha one', [1.0, 0.0, 0.0]), doc('a', 1, 'alpha two', [0.9, 0.1, 0.0])])
        store.addChunks([doc('b', 0, 'beta one', [0.0, 1.0, 0.0])])
        assert store.count_documents() == 4  # three chunks and the control row
        question = QuestionText(text='alpha', embedding=[1.0, 0.0, 0.0], embedding_model='m')
        assert store.searchSemantic(question, DocFilter(limit=5))
        assert len(store.searchKeyword(QuestionText(text='beta'), DocFilter(limit=5))) == 1
        assert len(store.get(DocFilter(objectIds=['a']))) == 2
        assert store.getPaths() == {'/a': 'a', '/b': 'b'}
        store.markDeleted(['b'])
        assert store.getPaths() == {'/a': 'a'}
        store.markActive(['b'])
        rendered = []
        store.render('a', rendered.append)
        assert rendered == ['alpha onealpha two']
        store.remove(['b'])
        assert store.getPaths() == {'/a': 'a'}

        # Off the list: the key's admin calls, and dropping the collection
        with pytest.raises(Exception, match='does not allow this request'):
            store.client.list_users(timeout=5)
        with pytest.raises(Exception, match='does not allow this request'):
            store.client.drop_collection(config['collection'], timeout=5)
    finally:
        if store is not None and store.client is not None:
            store.client.close()
        ConnectionManager._reset_instance()
        core.stop()
        if store is not None:
            from pymilvus import MilvusClient

            admin = MilvusClient(uri=uri, timeout=10)
            admin.drop_collection(config['collection'])
            admin.close()
            ConnectionManager._reset_instance()


def test_the_label_the_store_sends_is_the_nodes():
    """The slot carries this node's label and the engine's token, in that order, as the relay reads it."""
    label_text, _, token = grpc_slot_value(egress_credential('http://127.0.0.1:1')).partition(':')
    assert (str(parse_label(label_text)), token) == (LABEL, ENGINE_TOKEN)
