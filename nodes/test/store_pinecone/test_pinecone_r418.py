# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
# =============================================================================

"""
Saving a Pinecone node checks its shape and the collection name, and calls nothing.

``IValidator.validateConfig`` runs on the server's event loop, so it keeps the
schema check (a config that does not fit is a hard ``ConfigError``) and the
local collection-name check with its words, and no longer lists the account's
indexes. A refused key, an unreachable service or an existing index of the
other type is named by the store's first call instead
(``pinecone.Store._doesCollectionExist``), in one fixed sentence that carries
neither the key nor the SDK's text; a data-plane call that fails the same way
later (``pinecone.Store._index``) is named in the same sentence. Every other
failure of a call to Pinecone, a 403 included, is a sentence too: an answer
with its status and Pinecone's own words, anything else with its kind and its
words, both sanitized (no URL, host or key), the SDK's error as the cause.
"""

import importlib
import socket
import sys
import threading
import types
from pathlib import Path
from unittest.mock import MagicMock, create_autospec

import httpx
import pytest
import rocketlib
from ai.common.schema import Doc, DocMetadata
from rocketlib.config import ConfigError, resolveConfig

import nodes.store_pinecone.IValidator as pinecone_validator
from nodes.store_pinecone.IGlobal import IGlobal

from ..render_memory import render_with_peak
from .test_record_updates import _store_module

_LOGICAL_TYPE = 'rocketride.pinecone'
_KEY = 'pcsk-REAL-secret-key'

#: The sentence a key Pinecone refuses is named in: the key is the connection's.
_KEY_REFUSED = 'Pinecone: Pinecone refused the key: check the connection chosen for this node in Agent Connections'


def _forbid(*_args, **_kwargs):
    """Anything that would leave the process fails the test."""
    raise AssertionError('validateConfig left the process')


@pytest.fixture
def no_network(monkeypatch):
    """Every way out of the process raises: the Pinecone client, httpx, a socket and depends."""
    monkeypatch.setitem(sys.modules, 'pinecone', types.SimpleNamespace(Pinecone=_forbid))
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=_forbid))
    monkeypatch.setattr(httpx.Client, 'send', _forbid)
    monkeypatch.setattr(socket, 'create_connection', _forbid)
    monkeypatch.setattr(socket.socket, 'connect', _forbid)


@pytest.fixture
def warnings(monkeypatch):
    """The validator's warnings."""
    captured = []
    monkeypatch.setattr(pinecone_validator, 'warning', captured.append)
    return captured


def _validator(**config):
    """The validator over a stored config, as the engine builds it in CONFIG mode: the key is the connection's, not here."""
    instance = pinecone_validator.IValidator()
    instance.glb = types.SimpleNamespace(
        logicalType=_LOGICAL_TYPE, connConfig=dict(config), id='store_1', name='store_1'
    )
    return instance


class _Global(IGlobal):
    """The node's IGlobal with ``server`` settable: the engine's base makes it a read-only property."""

    server = None


#: The type of index a connection states and its fields, as the store is handed them: serverless, on AWS.
_SERVERLESS = {'credentialMode': 'serverlessAws', 'region': 'us-east-1'}


def _global(apikey, scopes=('docs',)):
    """The node's IGlobal on a default stored config, its server serving a serverless ``pinecone`` connection with ``apikey``."""
    from rocketlib.testing.credentials import StandInServer

    glb = _Global()
    glb.glb = types.SimpleNamespace(logicalType=_LOGICAL_TYPE, connConfig={}, id='store_1', name='store_1')
    glb.server = StandInServer(
        {'pinecone': {'apikey': apikey, **_SERVERLESS}}, scopes={'pinecone': {'collection': list(scopes)}}
    )
    return glb


# =============================================================================
# The validator
# =============================================================================


@pytest.mark.parametrize('syntax_only', [False, True])
def test_validate_calls_nothing_outside_the_process(no_network, warnings, syntax_only):
    _validator().validateConfig(syntaxOnly=syntax_only)

    assert warnings == []


# The type of index is the connection's now: a stored one is an unknown key like any other
@pytest.mark.parametrize('config, name', [({'bogus': 1}, 'bogus'), ({'profile': 'serverless-dense'}, 'profile')])
def test_a_config_that_does_not_fit_the_schema_is_a_hard_error(no_network, config, name):
    with pytest.raises(ConfigError, match=name):
        _validator(**config).validateConfig()


def test_a_bad_collection_name_still_warns_with_its_words(no_network, warnings):
    _validator(collection='Bad--name-').validateConfig()

    assert warnings == [
        "Collection name 'Bad--name-' is invalid: must use only lowercase letters, numbers, and hyphens; "
        "cannot start or end with a hyphen; cannot contain consecutive hyphens ('--')"
    ]


@pytest.mark.parametrize('apikey', [_KEY, '   '], ids=['key', 'spaces'])
@pytest.mark.parametrize('syntax_only', [False, True])
def test_a_stored_key_is_refused_at_save_as_an_unknown_key(no_network, warnings, syntax_only, apikey):
    """The key is the connection's: a saved config that still stores one, blank or not, does not fit the schema."""
    with pytest.raises(ConfigError, match='unknown config key "apikey"'):
        _validator(apikey=apikey).validateConfig(syntaxOnly=syntax_only)

    assert warnings == []


def test_a_collection_that_is_not_text_is_a_warning_not_an_exception(warnings):
    """The schema types the name as text; a value past it of another type is reported, never raised."""
    pinecone_validator.check_collection({'collection': 7})

    assert warnings == ['Collection name must be text']


def test_the_validator_imports_no_sdk_or_probe_helper():
    """The probe's imports and helpers are gone with it."""
    source = Path(pinecone_validator.__file__).read_text(encoding='utf-8')
    for gone in ('from pinecone', 'import depends', 'list_indexes(', 'probe_connection', '_format_error'):
        assert gone not in source, gone


# =============================================================================
# The first use
# =============================================================================


class _UnauthorizedException(Exception):
    """Stands in for pinecone's 401 error."""

    status = 401


class _NewConnectionError(Exception):
    """Stands in for urllib3's refused connection."""


class _MaxRetryError(Exception):
    """Stands in for urllib3's retry error, whose ``reason`` is the real cause."""

    def __init__(self, reason):
        super().__init__(f'Max retries exceeded with url https://api.pinecone.io/indexes (Caused by {reason!r})')
        self.reason = reason


def _store(index=None):
    """A store with its client stood in, built without the constructor, on the connection's type of index ``index``."""
    store = _store_module.Store.__new__(_store_module.Store)
    store.client = MagicMock()
    store.collection = 'docs'
    store.index = dict(_SERVERLESS if index is None else index)
    store._index_lock = threading.Lock()
    return store


def test_a_refused_key_is_named_at_the_first_call_without_the_key():
    store = _store()
    refusal = _UnauthorizedException(f'(401) Unauthorized: Invalid API Key {_KEY}')
    store.client.has_index.side_effect = refusal

    with pytest.raises(RuntimeError) as raised:
        store._doesCollectionExist()

    assert str(raised.value) == _KEY_REFUSED
    assert raised.value.__cause__ is refusal


def test_an_unreachable_service_is_named_without_the_sdk_text():
    store = _store()
    store.client.has_index.side_effect = _MaxRetryError(_NewConnectionError('Connection refused'))

    with pytest.raises(RuntimeError) as raised:
        store._doesCollectionExist()

    assert str(raised.value) == (
        "Pinecone: could not reach Pinecone (unreachable): check this server's network access to Pinecone"
    )
    assert 'api.pinecone.io' not in str(raised.value)


def test_a_refused_connection_under_urllib3_is_unreachable_not_timed_out():
    """urllib3 2's NewConnectionError subclasses ConnectTimeoutError; a refused connection is not a timeout."""
    from urllib3.exceptions import NameResolutionError, NewConnectionError

    causes = (NewConnectionError(None, 'Connection refused'), NameResolutionError('api.pinecone.io', None, OSError()))
    for cause in causes:
        store = _store()
        store.client.has_index.side_effect = _MaxRetryError(cause)

        with pytest.raises(RuntimeError) as raised:
            store._doesCollectionExist()

        assert str(raised.value) == (
            "Pinecone: could not reach Pinecone (unreachable): check this server's network access to Pinecone"
        )


# =============================================================================
# The data plane, after the first call
# =============================================================================


class _UnauthorizedError(Exception):
    """Stands in for pinecone 10's UnauthorizedError, which the gRPC data plane raises too."""

    status_code = 401


class _PineconeTimeoutError(TimeoutError):
    """Stands in for pinecone 10's PineconeTimeoutError, a built-in TimeoutError."""


def test_a_key_revoked_after_the_first_call_is_named_at_the_data_plane_call():
    store = _store()
    refusal = _UnauthorizedError(f'UNAUTHENTICATED: Invalid API Key {_KEY}')
    store.client.Index.return_value.upsert.side_effect = refusal

    with pytest.raises(RuntimeError) as raised:
        store._index().upsert(vectors=[])

    assert str(raised.value) == _KEY_REFUSED
    assert raised.value.__cause__ is refusal
    store.client.Index.assert_called_once_with('docs')


def test_a_data_plane_timeout_in_a_store_operation_is_named_without_the_sdk_text():
    store = _store()
    store.doesCollectionExist = lambda *_args: True
    store.client.Index.return_value.describe_index_stats.side_effect = _PineconeTimeoutError(
        'deadline exceeded; request to https://docs-abc.svc.pinecone.io'
    )

    with pytest.raises(RuntimeError) as raised:
        store.count_documents()

    assert str(raised.value) == (
        "Pinecone: could not reach Pinecone (timed out): check this server's network access to Pinecone"
    )


def test_opening_the_index_is_named_too():
    """Opening an index can ask Pinecone for its host: that call is the data plane's first."""
    store = _store()
    store.client.Index.side_effect = _MaxRetryError(_NewConnectionError('Connection refused'))

    with pytest.raises(RuntimeError, match=r'^Pinecone: could not reach Pinecone \(unreachable\)'):
        store._index()


class _ForbiddenError(Exception):
    """Stands in for pinecone 10's ForbiddenError: a valid key that roles, a quota or a protection refuse."""

    status_code = 403


class _ApiError(Exception):
    """Stands in for pinecone 10's ApiError: ``message`` is the server's words, ``body`` the parsed answer."""

    def __init__(self, status_code, message, body=None):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.body = body


class _PineconeValueError(ValueError):
    """Stands in for pinecone 10's PineconeValueError, raised by the SDK's own checks before any request."""

    def __init__(self, message):
        super().__init__(message)
        self.message = message


def _shows_nothing_secret(sentence):
    """The sentence carries no key, host or URL."""
    for secret in (_KEY, 'https://', 'pinecone.io', 'svc.pinecone'):
        assert secret not in sentence, secret


def test_a_403_is_named_with_pinecone_s_words_not_as_a_refused_key():
    store = _store()
    quota = _ForbiddenError('Request failed. You have reached the storage limit of your plan.')
    store.client.Index.return_value.upsert.side_effect = quota

    with pytest.raises(RuntimeError) as raised:
        store._index().upsert(vectors=[])

    assert str(raised.value) == (
        'Pinecone: Pinecone answered with an error (HTTP 403): '
        'Request failed. You have reached the storage limit of your plan.'
    )
    assert raised.value.__cause__ is quota


def test_a_403_s_words_lose_the_url_and_the_key():
    store = _store()
    protected = _ApiError(
        403,
        'Deletion protection is enabled for index docs; disable it at https://app.pinecone.io/org/x/indexes '
        f'(api key {_KEY})',
    )
    store.client.Index.return_value.delete.side_effect = protected

    with pytest.raises(RuntimeError) as raised:
        store._index().delete(filter={})

    sentence = str(raised.value)
    assert sentence.startswith(
        'Pinecone: Pinecone answered with an error (HTTP 403): Deletion protection is enabled for index docs'
    )
    _shows_nothing_secret(sentence)
    assert raised.value.__cause__ is protected


def test_an_answer_with_no_message_reads_the_body_then_points_to_the_log():
    store = _store()
    store.client.has_index.side_effect = _ApiError(500, '', body={'error': {'message': 'Internal error'}})

    with pytest.raises(RuntimeError) as raised:
        store._doesCollectionExist()

    assert str(raised.value) == 'Pinecone: Pinecone answered with an error (HTTP 500): Internal error'

    store.client.has_index.side_effect = _ApiError(502, '')
    with pytest.raises(RuntimeError) as raised:
        store._doesCollectionExist()

    assert str(raised.value) == 'Pinecone: Pinecone answered with an error (HTTP 502): the run log holds its message'


def test_creating_the_index_at_its_quota_is_named_with_pinecone_s_words():
    store = _store()
    store.client.has_index.return_value = False
    quota = _ForbiddenError('Request failed. You have reached the max serverless indexes allowed in project docs.')
    store.client.create_index.side_effect = quota

    with pytest.raises(RuntimeError) as raised:
        store._createCollection(1536)

    assert str(raised.value) == (
        'Pinecone: Pinecone answered with an error (HTTP 403): '
        'Request failed. You have reached the max serverless indexes allowed in project docs.'
    )
    assert raised.value.__cause__ is quota


@pytest.mark.parametrize(
    'index, spec',
    [
        (_SERVERLESS, _store_module.ServerlessSpec(cloud='aws', region='us-east-1')),
        (
            {'credentialMode': 'serverlessAws', 'region': 'eu-central-1'},
            _store_module.ServerlessSpec(cloud='aws', region='eu-central-1'),
        ),
        (
            {'credentialMode': 'serverlessGcp', 'region': 'europe-west4'},
            _store_module.ServerlessSpec(cloud='gcp', region='europe-west4'),
        ),
        (
            {'credentialMode': 'serverlessAzure', 'region': 'eastus2'},
            _store_module.ServerlessSpec(cloud='azure', region='eastus2'),
        ),
        (
            {'credentialMode': 'pod', 'environment': 'eu-west1-gcp', 'podType': 's1.x2'},
            _store_module.PodSpec(environment='eu-west1-gcp', pods=1, pod_type='s1.x2'),
        ),
    ],
    ids=['aws-default', 'aws', 'gcp', 'azure', 'pod'],
)
def test_a_new_index_is_created_as_the_connection_s_type_of_index(index, spec):
    """The cloud and region, or the pod environment and type, come from the connection; nothing is hardcoded."""
    store = _store(index)
    store.similarity = 'cosine'
    store.client.has_index.return_value = False

    store._createCollection(1536)

    assert store.client.create_index.call_args.kwargs['spec'] == spec


@pytest.mark.parametrize(
    'index, missing',
    [
        ({'credentialMode': 'serverlessGcp'}, 'no region for a new serverless index'),
        ({'credentialMode': 'serverlessAws', 'region': '  '}, 'no region for a new serverless index'),
        ({'credentialMode': 'pod', 'podType': 'p1.x1'}, 'no environment or pod type for a new pod-based index'),
        (
            {'credentialMode': 'pod', 'environment': 'us-east1-gcp'},
            'no environment or pod type for a new pod-based index',
        ),
        ({}, None),
    ],
    ids=['gcp-no-region', 'aws-blank-region', 'pod-no-environment', 'pod-no-type', 'no-type'],
)
def test_a_connection_lacking_what_its_type_needs_is_refused_before_the_index_is_created(index, missing):
    store = _store(index)
    store.client.has_index.return_value = False

    with pytest.raises(ValueError) as refused:
        store._createCollection(1536)

    if missing is None:
        assert str(refused.value) == _store_module.NO_INDEX_TYPE
    else:
        assert str(refused.value) == (
            f'Pinecone: the connection names {missing}: check the connection chosen for this node in Agent Connections'
        )
    store.client.create_index.assert_not_called()


def test_reading_the_index_metric_is_named_too():
    store = _store()
    store.metric = None
    store.client.describe_index.side_effect = _ApiError(404, 'Resource docs not found')

    with pytest.raises(RuntimeError) as raised:
        store._indexMetric()

    assert str(raised.value) == 'Pinecone: Pinecone answered with an error (HTTP 404): Resource docs not found'


def test_a_data_plane_failure_with_no_answer_is_named_with_its_kind_and_words():
    store = _store()
    mismatch = ValueError('vector dimension 3 does not match the index')
    store.client.Index.return_value.query.side_effect = mismatch
    store.client.Index.return_value.dimension = 1536

    with pytest.raises(RuntimeError) as raised:
        store._index().query(vector=[1, 2, 3], top_k=1)

    assert str(raised.value) == (
        'Pinecone: the call to Pinecone failed (ValueError): vector dimension 3 does not match the index'
    )
    assert raised.value.__cause__ is mismatch
    assert store._index().dimension == 1536


def test_a_failure_with_no_answer_loses_the_url_and_the_key():
    store = _store()
    refused = _PineconeValueError(f'host https://docs-abc.svc.pinecone.io is not legal for api_key={_KEY}')
    store.client.has_index.side_effect = refused

    with pytest.raises(RuntimeError) as raised:
        store._doesCollectionExist()

    sentence = str(raised.value)
    assert sentence.startswith('Pinecone: the call to Pinecone failed (_PineconeValueError): host ')
    _shows_nothing_secret(sentence)
    assert raised.value.__cause__ is refused


def test_a_failure_with_no_words_points_to_the_run_log():
    store = _store()
    store.client.has_index.side_effect = KeyError()

    with pytest.raises(RuntimeError) as raised:
        store._doesCollectionExist()

    assert str(raised.value) == 'Pinecone: the call to Pinecone failed (KeyError): the run log holds its message'


def test_an_index_of_the_other_type_is_reported_once(monkeypatch):
    """The save used to warn about it; the store's first call does now, and keeps using the index."""
    captured = []
    monkeypatch.setattr(_store_module, 'warning', captured.append)
    store = _store(_SERVERLESS)
    store.client.has_index.return_value = True
    store.client.describe_index.return_value = {'name': 'docs', 'spec': {'serverless': None, 'pod': {'pods': 1}}}

    assert store._doesCollectionExist() is True
    assert store._doesCollectionExist() is True

    assert captured == [
        "Collection 'docs' exists and is pod-based but the connection's type of Pinecone index is serverless. "
        "Please choose a Pinecone connection of type 'Pod-based index' to use this collection"
    ]
    assert store.client.describe_index.call_count == 1


def test_a_serverless_index_on_a_pod_based_connection_is_reported(monkeypatch):
    captured = []
    monkeypatch.setattr(_store_module, 'warning', captured.append)
    store = _store({'credentialMode': 'pod', 'environment': 'us-east1-gcp', 'podType': 'p1.x1'})
    store.client.has_index.return_value = True
    store.client.describe_index.return_value = {'name': 'docs', 'spec': {'serverless': {'cloud': 'aws'}}}

    assert store._doesCollectionExist() is True

    assert captured == [
        "Collection 'docs' exists and is serverless but the connection's type of Pinecone index is pod-based. "
        'Please choose a Pinecone connection of a serverless type to use this collection'
    ]


def test_a_description_pinecone_does_not_give_never_fails_the_call(monkeypatch):
    """The type comparison is advisory: the call that asked whether the index exists still answers."""
    captured = []
    monkeypatch.setattr(_store_module, 'warning', captured.append)
    store = _store()
    store.client.has_index.return_value = True
    store.client.describe_index.side_effect = _UnauthorizedException('403 on describe')

    assert store._doesCollectionExist() is True
    assert captured == []


@pytest.mark.parametrize('apikey', ['', '   '], ids=['empty', 'spaces'])
def test_a_blank_key_is_refused_before_any_client_is_built(no_network, apikey):
    """A start fetches the connection before it builds anything, and a blank key in it is refused, naming the connection."""
    glb = _global(apikey)

    with pytest.raises(ValueError) as refused:
        glb.beginGlobal()

    assert str(refused.value) == 'Pinecone: no API key: check the connection chosen for this node in Agent Connections'
    assert glb.server.fetches == ['pinecone']
    assert glb.client is None


def test_a_start_whose_config_still_stores_the_key_is_refused_before_the_connection_is_fetched():
    """The resolver refuses the stored key at start as at save: nothing is fetched and no client is built."""
    glb = _global(_KEY)
    glb.glb.connConfig = {'apikey': _KEY}

    with pytest.raises(ConfigError, match='unknown config key "apikey"'):
        glb.beginGlobal()

    assert glb.server.fetches == []
    assert glb.client is None


def test_a_failed_open_is_tried_again_and_the_index_is_kept_once_open():
    """A failed open caches nothing; the next call opens the index, and every call after it reuses that one."""
    store = _store()
    store.client.Index.side_effect = [_MaxRetryError(_NewConnectionError('Connection refused')), MagicMock()]

    with pytest.raises(RuntimeError):
        store._index()
    opened = store._index()

    assert store._index() is opened
    assert store.client.Index.call_count == 2


def test_one_client_serves_every_store_and_each_store_s_index_closes_at_the_end(monkeypatch):
    """The node's own IGlobal and Store on the SDK's surface: one client, one index per store, all closed at the end."""
    grpc = pytest.importorskip('pinecone.grpc')

    # The driver's requirements are installed in the engine; the check that installs them is not run here
    monkeypatch.setitem(sys.modules, 'depends', types.SimpleNamespace(depends=lambda *_args: None))
    driver = importlib.import_module('nodes.store_pinecone.pinecone')

    # Spec'd on the installed SDK, so a close() the SDK does not have fails the test
    client = create_autospec(grpc.PineconeGRPC, instance=True)
    opened = []

    def open_index(name):
        index = create_autospec(grpc.GRPCIndex, instance=True)
        opened.append((name, index))
        return index

    client.Index.side_effect = open_index
    pinecone = MagicMock(name='Pinecone', return_value=client)
    monkeypatch.setattr(driver, 'Pinecone', pinecone)
    # The connection's key, untrimmed as a person may paste it, and the two collections the stores name
    glb = _global(f' {_KEY} ', scopes=('one', 'two'))
    glb.IEndpoint = types.SimpleNamespace(endpoint=types.SimpleNamespace(bag={}))
    schema = rocketlib.getServiceSchema('rocketride.pinecone')

    glb.beginGlobal()
    one = glb.store_for(resolveConfig(schema, {'collection': 'one'}))
    two = glb.store_for(resolveConfig(schema, {'collection': 'two'}))
    for store in (one, two, one, two):
        store._index().describe_index_stats()
    glb.endGlobal()

    pinecone.assert_called_once_with(api_key=_KEY)
    assert isinstance(one, driver.Store) and isinstance(two, driver.Store)
    assert one.client is client and two.client is client
    assert not any(hasattr(store, 'apikey') for store in (one, two))
    assert [name for name, _ in opened] == ['one', 'two']
    for _, index in opened:
        index.close.assert_called_once_with()
    client.close.assert_called_once_with()
    assert glb.client is None


def test_render_holds_only_the_chunks_it_read():
    """A three-chunk render at the real renderChunkSize holds memory for three chunks, not 32M slots."""
    store = _store()
    store.doesCollectionExist = lambda *_args, **_kwargs: True
    store.renderChunkSize = type(store).renderChunkSize
    chunks = [
        Doc(page_content=content, metadata=DocMetadata(objectId='a', chunkId=chunk_id))
        for chunk_id, content in ((2, 'three'), (0, 'one '), (1, 'two '))
    ]
    store.get = lambda _docFilter, **_kwargs: chunks

    out, peak = render_with_peak(store, 'a')

    assert out == ['one two three']
    assert peak < 1024 * 1024


class _QueryLimitedIndex:
    """An index holding one document's chunks that answers a query as Pinecone does: top_k at most 10,000, result at most 4 MB."""

    def __init__(self, contents):
        self.records = [
            {'score': 1.0, 'metadata': {'objectId': 'a', 'chunkId': chunk_id, 'isDeleted': False, 'content': content}}
            for chunk_id, content in reversed(list(enumerate(contents)))
        ]
        self.queries = 0

    def describe_index_stats(self):
        return {'dimension': 2}

    def query(self, vector, top_k, filter, include_metadata, include_values):
        assert top_k <= 10000
        self.queries += 1
        assert self.queries <= 1000, 'the render does not end'
        bounds = {op: value for clause in filter['$and'] for op, value in clause.get('chunkId', {}).items()}
        # Pinecone filters numbers as 64-bit floats
        low, high = float(bounds.get('$gte', 0)), float(bounds.get('$lte', float('inf')))
        wanted = [clause['objectId']['$in'] for clause in filter['$and'] if 'objectId' in clause]
        stored = [r for r in self.records if all(r['metadata']['objectId'] in ids for ids in wanted)]
        matches = [r for r in stored if low <= r['metadata']['chunkId'] <= high][:top_k]
        if sum(len(r['metadata']['content']) for r in matches) > 4 * 1024 * 1024:
            raise RuntimeError('Response size exceeds the 4 MB limit')
        return {'matches': matches}


@pytest.mark.parametrize(
    'contents',
    [[f'{i},' for i in range(10001)], [str(i % 10) * 40000 for i in range(128)]],
    ids=['more-than-10000-chunks', 'more-than-4-MB'],
)
def test_a_render_reads_every_chunk_within_pinecone_s_query_limits(contents):
    """Each render query stays under top_k 10,000 and a 4 MB result, so no chunk is dropped and no query fails."""
    store = _store()
    store.doesCollectionExist = lambda *_args, **_kwargs: True
    store.renderChunkSize = type(store).renderChunkSize
    index = _QueryLimitedIndex(contents)
    store._index = lambda: index

    out, _peak = render_with_peak(store, 'a')

    assert ''.join(out) == ''.join(contents)


def test_a_render_reads_past_a_gap_of_a_whole_group_of_chunk_ids():
    """A chunk stored after a run of missing chunk IDs longer than one query's group is still rendered."""
    store = _store()
    store.doesCollectionExist = lambda *_args, **_kwargs: True
    store.renderChunkSize = type(store).renderChunkSize
    index = _QueryLimitedIndex(['first '])
    index.records.insert(
        0, {'score': 1.0, 'metadata': {'objectId': 'a', 'chunkId': 128, 'isDeleted': False, 'content': 'last'}}
    )
    store._index = lambda: index

    out, _peak = render_with_peak(store, 'a')

    assert ''.join(out) == 'first last'


def test_a_render_s_queries_follow_the_chunks_stored_not_the_gap_between_them():
    """Chunks 0 and 1,048,576 render with a few dozen queries and one collection check, not one query per empty group."""
    store = _store()
    checks = []
    store.doesCollectionExist = lambda *_args, **_kwargs: checks.append(1) or True
    store.renderChunkSize = type(store).renderChunkSize
    index = _QueryLimitedIndex(['first '])
    index.records.insert(
        0, {'score': 1.0, 'metadata': {'objectId': 'a', 'chunkId': 1048576, 'isDeleted': False, 'content': 'last'}}
    )
    store._index = lambda: index

    out, _peak = render_with_peak(store, 'a')

    assert ''.join(out) == 'first last'
    assert index.queries <= 25
    assert len(checks) == 1


def test_a_render_stops_at_every_chunk_stored_inside_a_gap():
    """A probe may find any later chunk: the chunks before it are rendered too, and other objects cost no queries."""
    store = _store()
    store.doesCollectionExist = lambda *_args, **_kwargs: True
    store.renderChunkSize = type(store).renderChunkSize
    index = _QueryLimitedIndex(['first '])
    stored = [('a', 200, 'second '), ('a', 5000, 'third '), ('a', 1048576, 'last')]
    stored += [('b', chunk_id, 'other') for chunk_id in range(300, 1000000, 10000)]
    for object_id, chunk_id, content in stored:
        metadata = {'objectId': object_id, 'chunkId': chunk_id, 'isDeleted': False, 'content': content}
        index.records.insert(0, {'score': 1.0, 'metadata': metadata})
    store._index = lambda: index

    out, _peak = render_with_peak(store, 'a')

    assert ''.join(out) == 'first second third last'
    assert index.queries <= 60


@pytest.mark.parametrize('chunk_id', [2**53 + 2, 10**17, 1e18, 2**60], ids=['2^53+2', '1e17', '1e18', '2^60'])
def test_a_render_refuses_a_chunk_id_pinecone_does_not_keep_exactly(chunk_id):
    """Above 2**53 Pinecone rounds the bounds: the render stops with an error, not queries without end."""
    store = _store()
    store.doesCollectionExist = lambda *_args, **_kwargs: True
    store.renderChunkSize = type(store).renderChunkSize
    index = _QueryLimitedIndex(['first '])
    metadata = {'objectId': 'a', 'chunkId': chunk_id, 'isDeleted': False, 'content': 'last'}
    index.records.insert(0, {'score': 1.0, 'metadata': metadata})
    store._index = lambda: index

    with pytest.raises(ValueError, match='not kept exactly'):
        store.render('a', [].append)

    assert index.queries <= 5


def test_a_render_reads_a_chunk_id_of_2_to_the_53():
    """Up to 2**53 every bound is exact, so the bisect ends and the chunk is rendered."""
    store = _store()
    store.doesCollectionExist = lambda *_args, **_kwargs: True
    store.renderChunkSize = type(store).renderChunkSize
    index = _QueryLimitedIndex(['first '])
    metadata = {'objectId': 'a', 'chunkId': 2**53, 'isDeleted': False, 'content': 'last'}
    index.records.insert(0, {'score': 1.0, 'metadata': metadata})
    store._index = lambda: index

    out, _peak = render_with_peak(store, 'a')

    assert ''.join(out) == 'first last'
    assert index.queries <= 60
