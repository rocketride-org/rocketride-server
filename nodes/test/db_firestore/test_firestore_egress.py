# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
db_firestore reaches Firestore through the egress proxy's gRPC lane, on a ``firestore`` connection (E4, R73).

The node's real client (google-cloud-firestore, built by the node's own
``proxied_client``: anonymous, its API on a channel to the proxy's gRPC
listener that adds the label and the engine's token to every call) calls a
stand-in Firestore (a grpcio server answering ``google.firestore.v1.Firestore``
with the SDK's own protobufs) through the real ``GrpcRelay`` with a fake
identity. The service account token trade is stood in (the Google flow's
``fields``), so nothing reaches Google: the stand-in sees the minted token as
``Bearer`` in ``authorization``, the project's and database's routing
metadata, and never the label, the engine's token or a hook header. The
firestore type is the engine's own answer, read from this tree's
``services.credentials.json``.
"""

import datetime
import importlib
import json
import re
import sys
from concurrent import futures
from pathlib import Path
from types import ModuleType, SimpleNamespace

import grpc
import pytest

import rocketlib
from rocketlib import IJson, getCredentialTypes
from rocketlib.config import ConfigError, resolveConfig

from ai.egress.core import ProxyCore
from ai.egress.credential_types import CredentialTypes
from ai.egress.flows import FlowError
from ai.egress.flows.google import GoogleServiceAccount
from ai.egress.grpc_relay import GrpcRelay
from ai.egress.http_relay import CREDENTIAL_HEADER, ENGINE_HEADER
from ai.egress.identity import EngineRef, Grant, IdentityError

from test._egress import CONTROL, ENGINE_TOKEN, LABEL, egress_credential
from test.framework.discovery import _parse_service_json

NODE = Path(__file__).resolve().parents[2] / 'src' / 'nodes' / 'db_firestore'

#: The node's logical type.
_LOGICAL_TYPE = 'db_firestore'

#: The gRPC service every Firestore call names.
_SERVICE = 'google.firestore.v1.Firestore'

#: The methods the type lets through: the start's listing, a write or an add, a read.
ALLOWED = {'ListCollectionIds', 'Commit', 'BatchGetDocuments'}

#: The token the stand-in flow mints, which only the stand-in Firestore may see.
MINTED = 'ya29.stand-in-token-for-tests'  # gitleaks:allow (a fixture: what the relay writes into the slot)

#: The connection's key file, as the keyring would hand it to the flow (never to the node).
KEY_FILE = '{"type": "service_account", "client_email": "a@b.iam.gserviceaccount.com"}'

#: The project and the named database the node's config names.
PROJECT, DATABASE = 'acme-prod', 'orders-db'

#: The database's resource name, as the SDK writes it into every request and its routing metadata.
DATABASE_PATH = f'projects/{PROJECT}/databases/{DATABASE}'

#: The release whose private attributes IGlobal.proxied_client was read against (requirements.txt pins it).
_PINNED = '2.34.1'

#: The time every stand-in answer carries.
_TIME = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)


class _View(dict):
    """A resolved config stand-in: keys read as attributes too, like ConfigView."""

    def __getattr__(self, name):
        return self[name]


# =============================================================================
# The stand-in Firestore, the relay and the node
# =============================================================================


class _Firestore:
    """
    A grpcio server answering the Firestore methods the node calls, and ListDocuments, which it never may.

    Each call is recorded as ``{method, metadata, request}``, the request
    decoded with the SDK's own message types.
    """

    def __init__(self) -> None:
        from google.cloud.firestore_v1.types import document, firestore, write

        self.calls = []
        self.server = grpc.server(futures.ThreadPoolExecutor(max_workers=8))

        def record(method, request, context):
            self.calls.append({'method': method, 'metadata': dict(context.invocation_metadata()), 'request': request})

        def list_collection_ids(raw, context):
            record('ListCollectionIds', firestore.ListCollectionIdsRequest.deserialize(raw), context)
            return firestore.ListCollectionIdsResponse(collection_ids=['orders'])

        def commit(raw, context):
            request = firestore.CommitRequest.deserialize(raw)
            record('Commit', request, context)
            results = [write.WriteResult(update_time=_TIME) for _ in request.writes]
            return firestore.CommitResponse(write_results=results, commit_time=_TIME)

        def batch_get_documents(raw, context):
            request = firestore.BatchGetDocumentsRequest.deserialize(raw)
            record('BatchGetDocuments', request, context)
            for name in request.documents:
                found = document.Document(
                    name=name, fields={'x': document.Value(integer_value=1)}, create_time=_TIME, update_time=_TIME
                )
                yield firestore.BatchGetDocumentsResponse(found=found, read_time=_TIME)

        def list_documents(raw, context):
            record('ListDocuments', firestore.ListDocumentsRequest.deserialize(raw), context)
            return firestore.ListDocumentsResponse()

        raw = lambda b: b  # noqa: E731 - requests are read as raw bytes and decoded in the handler
        out = lambda m: type(m).serialize(m)  # noqa: E731
        handlers = {
            'ListCollectionIds': grpc.unary_unary_rpc_method_handler(list_collection_ids, raw, out),
            'Commit': grpc.unary_unary_rpc_method_handler(commit, raw, out),
            'BatchGetDocuments': grpc.unary_stream_rpc_method_handler(batch_get_documents, raw, out),
            'ListDocuments': grpc.unary_unary_rpc_method_handler(list_documents, raw, out),
        }
        self.server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler(_SERVICE, handlers),))
        self.port = self.server.add_insecure_port('127.0.0.1:0')
        self.server.start()

    def methods(self):
        """The methods that reached the stand-in, in order."""
        return [call['method'] for call in self.calls]


class _Identity:
    """The engine holding ENGINE_TOKEN, and every label of CONTROL granted the connection's key file at the origin."""

    def __init__(self, origin: str) -> None:
        self.origin = origin

    async def engine_for(self, token, peer):
        if token != ENGINE_TOKEN:
            raise IdentityError(401, 'unknown_engine', 'no')
        return EngineRef('e1')

    async def grant(self, engine, label, provider):
        if label.control != CONTROL:
            raise IdentityError(403, 'not_held', 'no')
        return Grant(label.control_id, label.account, provider, self.origin, {'serviceAccountKey': KEY_FILE})

    async def admits(self, engine, label):
        return None


def _firestore_types() -> CredentialTypes:
    """The engine's firestore type, alone: what the proxy serves it with."""
    engine = IJson.toDict(getCredentialTypes([]))
    assert 'firestore' in engine, 'the engine reads another services.credentials.json'
    return CredentialTypes.from_mapping({'firestore': engine['firestore']}, strict=True)


@pytest.fixture
def minted(monkeypatch):
    """The Google flow's token trade stood in: it mints MINTED, and records each key file it was handed."""
    seen = []

    async def fields(self, grant, client):
        seen.append(grant.secrets.get('serviceAccountKey'))
        return {'accessToken': MINTED}

    monkeypatch.setattr(GoogleServiceAccount, 'fields', fields)
    return seen


@pytest.fixture
def standin():
    """A stand-in Firestore, stopped after the test."""
    server = _Firestore()
    try:
        yield server
    finally:
        server.server.stop(0)


@pytest.fixture
def relay_port(standin):
    """The real gRPC relay on a loopback listener, sending the firestore type's calls to the stand-in."""
    core = ProxyCore(workers=2, name='egress-firestore-test')
    core.start()
    try:
        relay = GrpcRelay(
            identity=_Identity(f'http://127.0.0.1:{standin.port}'),
            types=_firestore_types(),
            # the flow's client: the stand-in flow never uses it
            flow_client=object(),
            allow_private=True,
        )
        yield core.add_tcp_listener('grpc', relay.handle, '127.0.0.1').port
    finally:
        core.stop()


@pytest.fixture
def node(monkeypatch):
    """
    The node's modules on the installed google-cloud-firestore; ``depends`` a no-op; the emulator variable unset.

    The pinned release is installed by this folder's conftest (the node's
    requirements.txt). A release missing or other than the pinned one FAILS
    every test that takes this fixture, never skips it: these are the tests
    that prove no call leaves the node except through the proxy.
    """
    from importlib.metadata import PackageNotFoundError, version

    try:
        installed = version('google-cloud-firestore')
    except PackageNotFoundError:
        pytest.fail(f'google-cloud-firestore {_PINNED} is not installed in this engine (the node requires it)')
    assert installed == _PINNED, (
        f'google-cloud-firestore {installed} is installed; IGlobal.proxied_client was read against {_PINNED}'
    )
    import google.cloud.firestore  # noqa: F401 (an import that fails is the test's failure)

    depends = ModuleType('depends')
    depends.depends = lambda *args, **kwargs: None
    monkeypatch.setitem(sys.modules, 'depends', depends)
    monkeypatch.delenv('FIRESTORE_EMULATOR_HOST', raising=False)
    for name in [name for name in sys.modules if name.startswith('nodes.db_firestore')]:
        monkeypatch.delitem(sys.modules, name)
    return SimpleNamespace(
        IGlobal=importlib.import_module('nodes.db_firestore.IGlobal'),
        IInstance=importlib.import_module('nodes.db_firestore.IInstance'),
    )


def _begun(node, monkeypatch, port, project=PROJECT, database=DATABASE):
    """An IGlobal past ``beginGlobal`` on a connection at the relay, its warnings recorded."""
    warned = []
    monkeypatch.setattr(node.IGlobal, 'warning', warned.append)
    url = f'http://127.0.0.1:{port}'
    # ``server`` and ``config`` are properties of the engine's base class: the node's own class shadows them
    monkeypatch.setattr(node.IGlobal.IGlobal, 'server', SimpleNamespace(credential=lambda: egress_credential(url)))
    config = _View({'projectId': project, 'database': database, 'collection': 'orders'})
    monkeypatch.setattr(node.IGlobal.IGlobal, 'config', config, raising=False)
    iglobal = node.IGlobal.IGlobal()
    iglobal.warned = warned
    iglobal.beginGlobal()
    return iglobal


def _assert_only_the_token(call):
    """One call reached Firestore with the minted token and the database's routing, and nothing of the engine's."""
    metadata = call['metadata']
    assert metadata['authorization'] == f'Bearer {MINTED}'
    assert not [name for name in metadata if name.startswith('x-rr-')]
    for secret in (LABEL, ENGINE_TOKEN, KEY_FILE):
        assert not any(secret in str(value) for value in metadata.values())
    # The named database reaches Firestore's routing, as the SDK sends it (grpcMetadata)
    assert metadata['google-cloud-resource-prefix'] == DATABASE_PATH
    assert DATABASE in metadata['x-goog-request-params']


# =============================================================================
# The declaration
# =============================================================================


def test_the_service_declares_a_firestore_connection_and_no_key():
    service = _parse_service_json(str(NODE / 'services.json'))

    assert service['credentials'] == {'type': 'firestore'}
    form = json.dumps([service['properties'], service['propertyDefinitions']])
    for name in ('gcp.authType', 'serviceAccountKey', 'ROCKETRIDE_DB_FIRESTORE_'):
        assert name not in form, name
    # The project, the database and the collection stay the node's
    assert 'gcp.projectId' in form and 'firestore.database' in form and 'firestore.collection' in form
    legacy = service['legacy']
    assert set(legacy['dropped']) == {'authType', 'serviceAccountKey'}
    assert [(rule['key'], rule['in']) for rule in legacy['refuse']] == [('authType', ['adc'])]
    assert [rule['key'] for rule in legacy['warn']] == ['authType']


@pytest.mark.parametrize(
    'stored',
    [
        {'authType': 'adc'},
        {'authType': 'service_account'},
        {'serviceAccountKey': '{"type": "service_account"}'},
    ],
)
def test_the_config_holds_no_key_and_no_auth_mode(stored):
    with pytest.raises(ConfigError):
        resolveConfig(rocketlib.getServiceSchema(_LOGICAL_TYPE), {'projectId': PROJECT, **stored})


def test_the_node_source_reads_no_key_and_no_environment():
    """No config, environment or file read of a key anywhere in the node's code, and no credential build."""
    source = '\n'.join(path.read_text(encoding='utf-8') for path in sorted(NODE.glob('*.py')))

    for read in (
        r"""['"](serviceAccountKey|authType)['"]""",
        r'os\.environ|getenv|ROCKETRIDE_DB_FIRESTORE',
        r'gcp_auth|get_gcp_credentials|google\.oauth2|service_account\.Credentials|google\.auth\.default',
        r'\bopen\(',
    ):
        assert not re.search(read, source), read


def test_the_engines_firestore_type_is_a_grpc_type_minting_a_datastore_token():
    kind = IJson.toDict(getCredentialTypes([]))['firestore']

    assert (kind['transport'], kind['grpcServices'], kind['origin']) == (
        'grpc',
        [_SERVICE],
        'https://firestore.googleapis.com',
    )
    assert kind['token'] == 'google-service-account-datastore'
    assert kind['auth'] == [{'type': 'header', 'name': 'authorization', 'value': 'Bearer $accessToken'}]
    assert sorted(kind['grpcMetadata']) == ['google-cloud-resource-prefix', 'x-goog-request-params']
    fields = {field['name']: field for field in kind['properties']}
    assert set(fields) == {'serviceAccountKey', 'accessToken'}
    assert fields['serviceAccountKey']['secret'] is True and fields['serviceAccountKey'].get('required') is True
    assert fields['accessToken'].get('hidden') is True
    (rule,) = kind['allow']
    allowed = re.fullmatch(r'\^/google\\\.firestore\\\.v1\\\.Firestore/\((.*)\)\$', rule['url'])
    assert allowed and set(allowed.group(1).split('|')) == ALLOWED
    assert set(rule) == {'url'}


# =============================================================================
# The client: anonymous, its API on the proxy's listener
# =============================================================================


def test_the_client_is_built_on_the_proxys_listener_with_no_credentials_of_its_own(node, monkeypatch):
    warned = []
    monkeypatch.setattr(node.IGlobal, 'warning', warned.append)

    client, channel = node.IGlobal.proxied_client(egress_credential('http://127.0.0.1:7490'), PROJECT, DATABASE)
    try:
        assert type(client._credentials).__name__ == 'AnonymousCredentials'
        assert (client.project, client._database) == (PROJECT, DATABASE)
        # The SDK's own channel is never built: its API runs on the node's channel to the listener
        transport = client._firestore_api._transport
        assert transport._grpc_channel is channel
        assert transport.host.startswith('127.0.0.1:7490')
        assert client._emulator_host is None
        assert warned == []
    finally:
        channel.close()


def _never(what: str):
    """A stand-in for a channel factory the client must never reach: it fails the test."""

    def refuse(*args, **kwargs):
        raise AssertionError(f'the Firestore client opened a channel of its own ({what})')

    return refuse


@pytest.mark.parametrize('emulator', [None, '127.0.0.1:9'], ids=['plain', 'emulator-variable-set'])
def test_the_pinned_sdks_private_attributes_still_mean_what_the_node_relies_on(node, monkeypatch, standin, emulator):
    """
    Fails loudly on a google-cloud-firestore whose private attributes moved or changed meaning.

    The node gives the client its API through ``_firestore_api_internal`` and
    ``_transport``, and takes it off the emulator through ``_emulator_host``
    (which the SDK reads from the environment itself). Were any of them renamed
    or no longer read, the SDK would build a channel of its own: to
    firestore.googleapis.com with no token, or to the emulator, either way
    around the proxy. Here every channel factory but the node's one call to
    ``grpc.insecure_channel`` fails the test, the API the client hands out must
    run on the node's channel (the same object), and a call must reach the
    proxy's listener (the stand-in) with the hook headers and no token of the
    SDK's (the emulator's "Bearer owner" included).
    """
    from importlib.metadata import version

    import google.api_core.grpc_helpers as grpc_helpers
    from google.cloud.firestore_v1 import base_client
    from google.cloud.firestore_v1.services.firestore.transports.grpc import FirestoreGrpcTransport

    # Step 1: the release, and the attributes as it defines them
    assert version('google-cloud-firestore') == _PINNED, (
        f'IGlobal.proxied_client was read against google-cloud-firestore {_PINNED}: re-read it before a bump'
    )
    assert base_client.BaseClient._firestore_api_internal is None
    assert base_client._FIRESTORE_EMULATOR_HOST == 'FIRESTORE_EMULATOR_HOST'

    # Step 2: no channel but the node's own
    opened = []
    real_insecure = grpc.insecure_channel

    def insecure(target, *args, **kwargs):
        opened.append(target)
        return real_insecure(target, *args, **kwargs)

    monkeypatch.setattr(grpc, 'insecure_channel', insecure)
    monkeypatch.setattr(grpc, 'secure_channel', _never('grpc.secure_channel'))
    monkeypatch.setattr(grpc_helpers, 'create_channel', _never('grpc_helpers.create_channel'))
    monkeypatch.setattr(FirestoreGrpcTransport, 'create_channel', _never('FirestoreGrpcTransport.create_channel'))
    if emulator:
        monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', emulator)
    warned = []
    monkeypatch.setattr(node.IGlobal, 'warning', warned.append)

    # Step 3: the client, its API, and one call, on the stand-in as the proxy's listener
    listener = f'127.0.0.1:{standin.port}'
    client, channel = node.IGlobal.proxied_client(egress_credential(f'http://{listener}'), PROJECT, DATABASE)
    try:
        api = client._firestore_api
        assert api is client._firestore_api_internal
        assert api._transport is client._transport
        assert client._transport._grpc_channel is channel
        assert client._emulator_host is None
        assert [collection.id for collection in client.collections()] == ['orders']
    finally:
        channel.close()

    assert opened == [listener]
    # The SDK read the variable itself (the node reads no environment); the node named it
    assert warned == ([node.IGlobal.EMULATOR_IGNORED] if emulator else [])
    [call] = standin.calls
    assert call['method'] == 'ListCollectionIds'
    metadata = call['metadata']
    assert (metadata[CREDENTIAL_HEADER], metadata[ENGINE_HEADER]) == (LABEL, ENGINE_TOKEN)
    assert 'authorization' not in metadata
    assert metadata['google-cloud-resource-prefix'] == DATABASE_PATH


def test_a_node_with_no_project_is_refused_before_any_client(node, monkeypatch):
    def no_connection():
        raise AssertionError('the connection is not asked for without a project')

    monkeypatch.setattr(node.IGlobal.IGlobal, 'server', SimpleNamespace(credential=no_connection))
    blank = _View({'projectId': ' ', 'database': '(default)'})
    monkeypatch.setattr(node.IGlobal.IGlobal, 'config', blank, raising=False)

    with pytest.raises(RuntimeError) as refused:
        node.IGlobal.IGlobal().beginGlobal()
    assert str(refused.value) == "Firestore: no Google Cloud project: set the node's Project ID"


# =============================================================================
# The node, through the real relay
# =============================================================================


def test_every_operation_reaches_firestore_through_the_relay_with_the_minted_token(
    node, monkeypatch, minted, standin, relay_port
):
    iglobal = _begun(node, monkeypatch, relay_port)
    try:
        instance = node.IInstance.IInstance()
        instance.IGlobal = iglobal
        written = instance.set_document({'collection': 'orders', 'document_id': 'a', 'data': {'x': 1}})
        added = instance.set_document({'collection': 'orders', 'data': {'x': 2}})
        read = instance.get_document({'collection': 'orders', 'document_id': 'a'})
    finally:
        iglobal.endGlobal()

    assert written == 'Successfully set document a in orders.'
    assert added.startswith('Successfully added document with ID ') and added.endswith(' to orders.')
    assert read == {'x': 1}
    assert iglobal.warned == []
    assert standin.methods() == ['ListCollectionIds', 'Commit', 'Commit', 'BatchGetDocuments']
    for call in standin.calls:
        _assert_only_the_token(call)
    # Each request names the node's project and named database, as before
    listing, merged, created, got = (call['request'] for call in standin.calls)
    assert listing.parent == f'{DATABASE_PATH}/documents'
    assert merged.database == created.database == got.database == DATABASE_PATH
    assert list(got.documents) == [f'{DATABASE_PATH}/documents/orders/a']
    # The key file went to the flow alone; the node's attributes hold no label, token or key
    assert minted and set(minted) == {KEY_FILE}
    kept = json.dumps({name: repr(value) for name, value in vars(iglobal).items() if name not in ('client', 'channel')})
    for secret in (LABEL, ENGINE_TOKEN, KEY_FILE, MINTED):
        assert secret not in kept


def test_a_call_off_the_allow_list_is_refused_before_firestore(node, monkeypatch, minted, standin, relay_port):
    """The key may reach every document: a call the node never makes (a listing of documents) never leaves the proxy."""
    iglobal = _begun(node, monkeypatch, relay_port)
    try:
        with pytest.raises(Exception, match='does not allow this request'):
            list(iglobal.client.collection('orders').list_documents())
    finally:
        iglobal.endGlobal()
    assert 'ListDocuments' not in standin.methods()


def test_a_key_google_refuses_fails_the_start_naming_the_connection(node, monkeypatch, standin, relay_port):
    async def refused(self, grant, client):
        raise FlowError(401, 'auth_required', "Google refused the firestore connection's service account key")

    monkeypatch.setattr(GoogleServiceAccount, 'fields', refused)

    with pytest.raises(RuntimeError) as raised:
        _begun(node, monkeypatch, relay_port)
    assert str(raised.value) == (
        'Firestore: Google refused the service account key: check the connection chosen for this node in Agent '
        'Connections'
    )
    # The proxy's own refusal stays on the cause, for the log
    assert raised.value.__cause__ is not None
    assert standin.calls == []


@pytest.mark.parametrize(
    ('status', 'answer', 'said'),
    [
        # invalid_grant is a bad key, or an assertion the proxy dated by a clock that is off (iat, exp)
        (
            400,
            {'error': 'invalid_grant', 'error_description': 'Invalid JWT: Token must be a short-lived token'},
            "Firestore: Google refused the service account's sign-in (invalid_grant): check the key of the connection "
            "chosen for this node in Agent Connections, and that the RocketRide server's clock is right",
        ),
        # invalid_client is the key itself refused: no clock is named
        (
            401,
            {'error': 'invalid_client', 'error_description': 'The OAuth client was not found.'},
            'Firestore: Google refused the service account key: check the connection chosen for this node in Agent '
            'Connections',
        ),
    ],
    ids=['invalid_grant', 'invalid_client'],
)
def test_a_token_trade_google_refuses_reaches_the_node_with_its_code(
    node, monkeypatch, standin, relay_port, status, answer, said
):
    # The token endpoint's answer goes through the flow's real mint and the relay's real refusal (gRPC
    # UNAUTHENTICATED, Google's code in its text): only the exchange (signing, sending) is stood in
    async def exchange(self, provider, material, client):
        return status, json.dumps(answer).encode()

    async def fields(self, grant, client):
        token, _lifetime = await self._mint(grant.provider, None, client)
        return {'accessToken': token}

    monkeypatch.setattr(GoogleServiceAccount, '_exchange', exchange)
    monkeypatch.setattr(GoogleServiceAccount, 'fields', fields)

    with pytest.raises(RuntimeError) as raised:
        _begun(node, monkeypatch, relay_port)
    assert str(raised.value) == said
    # The SDK's Unauthenticated, the relay's text on it, is the cause
    assert type(raised.value.__cause__).__name__ == 'Unauthenticated'
    assert answer['error'] in str(raised.value.__cause__)
    assert standin.calls == []


def test_the_emulator_variable_and_the_environments_proxies_change_nothing(
    node, monkeypatch, minted, standin, relay_port
):
    """FIRESTORE_EMULATOR_HOST rerouted the SDK before; now it is named at start, and every call goes to the proxy."""
    dead = '127.0.0.1:9'
    monkeypatch.setenv('FIRESTORE_EMULATOR_HOST', dead)
    for name in ('GRPC_PROXY', 'grpc_proxy', 'HTTPS_PROXY', 'https_proxy', 'HTTP_PROXY', 'http_proxy'):
        monkeypatch.setenv(name, f'http://{dead}')
    for name in ('no_grpc_proxy', 'NO_PROXY', 'no_proxy'):
        monkeypatch.delenv(name, raising=False)

    iglobal = _begun(node, monkeypatch, relay_port)
    try:
        read = node.IInstance.IInstance()
        read.IGlobal = iglobal
        assert read.get_document({'collection': 'orders', 'document_id': 'a'}) == {'x': 1}
    finally:
        iglobal.endGlobal()

    assert iglobal.warned == [node.IGlobal.EMULATOR_IGNORED]
    assert 'FIRESTORE_EMULATOR_HOST' in iglobal.warned[0] and dead not in iglobal.warned[0]
    assert standin.methods() == ['ListCollectionIds', 'BatchGetDocuments']
    # The emulator's "Bearer owner" never replaces the connection's token
    for call in standin.calls:
        _assert_only_the_token(call)
