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
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

"""The server's start-up check of its store (``IStore.probe``, ``ai.eaas._require_store``).

Each backend first shows what happens without the check: the store opens
without a request, so the server starts, and a missing bucket or container is
met only at the first file operation. Then the probe: a missing store, an
unreachable one (with the provider's reason), one that does not answer in time
(the sentence names the limit), one this server may read but not write (the
reason names the step), and that the probe writes, reads back and deletes one
test file under the store's own prefix and asks nothing wider. Last, the
server's refusal sentences, with no credential in them.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
import time
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
from urllib.parse import quote, quote_plus

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError, NoCredentialsError

from ai.account import store as store_module
from ai.account.store import (
    PROBE_TIMEOUT_SECONDS,
    Store,
    StorageError,
    StorageNotFoundError,
    StoreUnavailable,
    VersionMismatchError,
)
from ai.account.store_providers.azure import AzureBlobStore
from ai.account.store_providers.filesystem import FilesystemStore
from ai.account.store_providers.memory import MemoryStore
from ai.account.store_providers.s3 import S3Store
from ai.account.store_providers.s3 import s3 as s3_module
from ai.account.store_providers.azure import azure as azure_module
from ai.account.store_providers.filesystem import filesystem as filesystem_module


def _probe(store):
    """Run one probe to its end."""
    return asyncio.run(store.probe())


def _refusal_with_a_call_still_blocked(probe_store, release):
    """
    Run a probe whose call blocks until ``release`` is set, and how long ``asyncio.run`` took to hand back its refusal.

    ``asyncio.run`` waits for its default executor at shutdown, so a probe whose blocked call sat there would hold the
    refusal until the call ended. Returns the refusal and the seconds taken; ``release`` is set afterwards.
    """
    started = time.monotonic()
    try:
        with pytest.raises(StoreUnavailable) as exc:
            asyncio.run(probe_store.probe())
        return exc.value, time.monotonic() - started
    finally:
        release.set()


# =============================================================================
# S3
# =============================================================================


@pytest.fixture
def boto(monkeypatch):
    """A stand-in ``boto3`` whose every client is ``boto.client_obj``; ``boto.calls`` records how clients were made."""
    client = Mock()
    boto3 = MagicMock()
    boto3.client.return_value = client
    monkeypatch.setitem(sys.modules, 'boto3', boto3)
    return SimpleNamespace(module=boto3, client_obj=client)


def _client_error(code, message, operation='ListObjectsV2'):
    return ClientError({'Error': {'Code': code, 'Message': message}}, operation)


def test_s3_without_the_check_a_missing_bucket_is_met_only_at_first_use(boto):
    """The old path, still there: the store opens with no request, and the first read fails."""
    store = S3Store('s3://gone-bucket/prefix', None)
    assert boto.module.client.call_count == 0
    boto.client_obj.get_object.side_effect = _client_error(
        'NoSuchBucket', 'The specified bucket does not exist', 'GetObject'
    )
    with pytest.raises(StorageError):
        asyncio.run(store.read_file('a.json'))


@pytest.mark.parametrize('code', ['404', 'NoSuchBucket', 'NotFound'])
def test_s3_probe_reads_a_404_as_a_missing_bucket(boto, code):
    boto.client_obj.put_object.side_effect = _client_error(code, 'Not Found', 'PutObject')
    with pytest.raises(StoreUnavailable) as exc:
        _probe(S3Store('s3://gone-bucket/prefix', None))
    assert exc.value.missing is True
    assert exc.value.what == 'The store bucket gone-bucket'


@pytest.mark.parametrize(
    ('error', 'reason'),
    [
        (_client_error('403', 'Forbidden'), '403: Forbidden'),
        (
            _client_error('InvalidAccessKeyId', 'The AWS Access Key Id you provided does not exist in our records.'),
            'InvalidAccessKeyId: The AWS Access Key Id',
        ),
        (
            _client_error('SignatureDoesNotMatch', 'The request signature we calculated does not match'),
            'SignatureDoesNotMatch: The request signature',
        ),
        (_client_error('ExpiredToken', 'The provided token has expired.'), 'ExpiredToken: The provided token'),
        (NoCredentialsError(), 'NoCredentialsError: Unable to locate credentials'),
        (EndpointConnectionError(endpoint_url='https://s3.example.invalid'), 'EndpointConnectionError'),
    ],
    ids=['forbidden', 'unknown-key', 'bad-signature', 'expired-token', 'no-credentials', 'transport'],
)
def test_s3_probe_reads_any_other_failure_as_unreachable_with_the_reason(boto, error, reason):
    """A wrong key, signature or token, no credentials, or no transport: never read as missing, never started."""
    boto.client_obj.put_object.side_effect = error
    with pytest.raises(StoreUnavailable) as exc:
        _probe(S3Store('s3://bucket-x', None))
    assert exc.value.missing is False
    assert exc.value.reason.startswith('could not write a test object (.store-probe-')
    assert f'): {reason}' in exc.value.reason


def test_s3_probe_runs_on_a_client_of_its_own_with_short_timeouts_and_one_attempt(boto):
    _s3_objects(boto.client_obj)
    _probe(S3Store('s3://bucket-x/tenant', None))
    config = boto.module.client.call_args.kwargs['config']
    assert (config.connect_timeout, config.read_timeout) == (PROBE_TIMEOUT_SECONDS + 1, PROBE_TIMEOUT_SECONDS + 1)
    assert config.retries == {'mode': 'standard', 'total_max_attempts': 1}


def test_s3_probe_of_a_store_with_no_prefix_writes_at_the_top_of_the_bucket(boto):
    _s3_objects(boto.client_obj)
    _probe(S3Store('s3://bucket-x', None))
    assert boto.client_obj.put_object.call_args.kwargs['Key'].startswith('.store-probe-')


@pytest.mark.full
def test_s3_probe_that_gets_no_answer_in_time_is_unreachable_and_names_the_limit(boto, monkeypatch):
    monkeypatch.setattr(s3_module, 'PROBE_TIMEOUT_SECONDS', 0.2)
    boto.client_obj.put_object.side_effect = lambda **_: time.sleep(1.0)
    with pytest.raises(StoreUnavailable) as exc:
        _probe(S3Store('s3://slow-bucket', None))
    assert exc.value.missing is False
    assert exc.value.reason == "no answer within 0.2 s, the start-up check's limit"


@pytest.mark.full
def test_s3_probe_refusal_does_not_wait_for_a_call_still_blocked(boto, monkeypatch):
    """The refusal is handed back at the limit, not when a stuck SDK call (a DNS lookup, a socket) gives up."""
    monkeypatch.setattr(s3_module, 'PROBE_TIMEOUT_SECONDS', 0.2)
    release = threading.Event()
    boto.client_obj.put_object.side_effect = lambda **_: release.wait(5)
    refusal, seconds = _refusal_with_a_call_still_blocked(S3Store('s3://stuck-bucket', None), release)
    assert refusal.reason == "no answer within 0.2 s, the start-up check's limit"
    assert seconds < 2, seconds


def test_s3_probe_passes_an_existing_bucket(boto):
    _s3_objects(boto.client_obj)
    assert _probe(S3Store('s3://bucket-x', None)) is None


@pytest.mark.full
def test_s3_probe_real_http_honors_probe_budget_without_sdk_timeout_race(monkeypatch):
    """Real botocore HTTP probe succeeds within PROBE_TIMEOUT_SECONDS and reports the limit (not ReadTimeoutError) past it."""
    import http.server
    import json

    objects: dict[str, bytes] = {}
    delay = [5.5]
    stop = threading.Event()

    class _SlowS3(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_PUT(self):
            n = int(self.headers.get('Content-Length', '0'))
            body = self.rfile.read(n)
            if stop.wait(delay[0]):
                return
            objects[self.path] = body
            self.send_response(200)
            self.send_header('ETag', '"ok"')
            self.send_header('Content-Length', '0')
            self.end_headers()

        def do_GET(self):
            data = objects.get(self.path, b'')
            self.send_response(200)
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_DELETE(self):
            objects.pop(self.path, None)
            self.send_response(204)
            self.end_headers()

    srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), _SlowS3)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        secret = json.dumps(
            {
                'access_key_id': 'test',
                'secret_access_key': 'test',
                'region': 'us-east-1',
                'endpoint': f'http://127.0.0.1:{port}',
            }
        )
        monkeypatch.setattr(s3_module, 'PROBE_TIMEOUT_SECONDS', 7.0)
        store = S3Store('s3://qa/allowed', secret)
        assert _probe(store) is None

        delay[0] = 9.0
        with pytest.raises(StoreUnavailable) as exc:
            _probe(store)
        assert exc.value.missing is False
        assert exc.value.reason == "no answer within 7.0 s, the start-up check's limit"
    finally:
        stop.set()
        srv.shutdown()
        srv.server_close()


def test_s3_probe_keeps_credentials_in_the_bucket_value_out_of_the_reason(boto):
    """
    A URL with credentials before the bucket name: the SDK refuses the name and quotes it whole.

    The refusal's reason names the bucket as the sentence does, with no credential in it.
    """
    from botocore.exceptions import ParamValidationError

    boto.client_obj.put_object.side_effect = ParamValidationError(
        report='Invalid bucket name "AKIAKEY:supersecret@bucket-x": Bucket name must match the regex'
    )
    with pytest.raises(StoreUnavailable) as exc:
        _probe(S3Store('s3://AKIAKEY:supersecret@bucket-x', None))
    assert exc.value.missing is False
    assert '): ParamValidationError: ' in exc.value.reason
    assert 'supersecret' not in exc.value.reason and 'AKIAKEY' not in exc.value.reason
    assert '***@bucket-x' in exc.value.reason


def _s3_objects(client):
    """Make the stand-in client keep objects: put, get and delete act on the dict returned, keyed by (bucket, key)."""
    objects = {}

    def put_object(Bucket, Key, Body, **_):
        objects[(Bucket, Key)] = bytes(Body)

    def get_object(Bucket, Key, **_):
        if (Bucket, Key) not in objects:
            raise _client_error('NoSuchKey', 'The specified key does not exist.', 'GetObject')
        return {'Body': SimpleNamespace(read=lambda: objects[(Bucket, Key)])}

    def delete_object(Bucket, Key, **_):
        objects.pop((Bucket, Key), None)

    client.put_object.side_effect = put_object
    client.get_object.side_effect = get_object
    client.delete_object.side_effect = delete_object
    return objects


def test_s3_probe_writes_reads_back_and_deletes_one_object_under_the_prefix(boto):
    """The store's own run-time requests, under its own prefix, on the probe's client; nothing is left behind."""
    objects = _s3_objects(boto.client_obj)
    _probe(S3Store('s3://bucket-x/tenant', None))
    assert boto.client_obj.put_object.call_count == 1
    key = boto.client_obj.put_object.call_args.kwargs['Key']
    assert key.startswith('tenant/')
    boto.client_obj.get_object.assert_called_once_with(Bucket='bucket-x', Key=key)
    boto.client_obj.delete_object.assert_called_once_with(Bucket='bucket-x', Key=key)
    assert objects == {}
    for name in ('create_bucket', 'list_buckets', 'head_bucket'):
        assert not getattr(boto.client_obj, name).called, name


def test_s3_probe_refuses_an_identity_that_may_list_but_not_write(boto):
    """Read-only credentials: the listing answers, the first write would fail, so the start is refused."""
    _s3_objects(boto.client_obj)
    boto.client_obj.list_objects_v2.return_value = {}
    boto.client_obj.put_object.side_effect = _client_error('AccessDenied', 'Access Denied', 'PutObject')
    with pytest.raises(StoreUnavailable) as exc:
        _probe(S3Store('s3://bucket-x/tenant', None))
    assert exc.value.missing is False
    assert exc.value.reason.startswith('could not write a test object (tenant/')
    assert exc.value.reason.endswith('AccessDenied: Access Denied')


def test_s3_probe_refuses_a_bucket_this_identity_may_not_use(boto):
    """AccessDenied on every request (a bucket of another account): refused, not started with a warning."""
    boto.client_obj.list_objects_v2.side_effect = _client_error('AccessDenied', 'Access Denied')
    boto.client_obj.put_object.side_effect = _client_error('AccessDenied', 'Access Denied', 'PutObject')
    with pytest.raises(StoreUnavailable) as exc:
        _probe(S3Store('s3://someone-elses-bucket', None))
    assert exc.value.missing is False
    assert 'AccessDenied' in exc.value.reason


def test_s3_probe_passes_an_identity_with_object_permissions_only(boto):
    """An identity that may write, read and delete objects but not list the bucket works, so it starts."""
    _s3_objects(boto.client_obj)
    boto.client_obj.list_objects_v2.side_effect = _client_error('AccessDenied', 'Access Denied')
    assert _probe(S3Store('s3://bucket-x/tenant', None)) is None


@pytest.mark.parametrize(
    ('broken', 'step'),
    [('get_object', 'could not read the test object back'), ('delete_object', 'could not delete the test object')],
)
def test_s3_probe_names_the_request_that_failed(boto, broken, step):
    _s3_objects(boto.client_obj)
    getattr(boto.client_obj, broken).side_effect = _client_error('AccessDenied', 'Access Denied', broken)
    with pytest.raises(StoreUnavailable) as exc:
        _probe(S3Store('s3://bucket-x', None))
    assert exc.value.missing is False
    assert exc.value.reason.startswith(step)


def test_s3_store_with_a_trailing_slash_on_its_prefix_writes_under_that_prefix(boto):
    """``s3://bucket/tenant/`` names the same store as ``s3://bucket/tenant``, not a path no write can reach."""
    objects = _s3_objects(boto.client_obj)
    store = S3Store('s3://bucket-x/tenant/', None)
    asyncio.run(store.write_file('a.json', '{}'))
    assert ('bucket-x', 'tenant/a.json') in objects


def test_s3_probe_masks_credentials_written_into_the_bucket_name(boto):
    boto.client_obj.put_object.side_effect = _client_error('404', 'Not Found', 'PutObject')
    with pytest.raises(StoreUnavailable) as exc:
        _probe(S3Store('s3://AKIAKEY:supersecret@bucket-x', None))
    assert exc.value.what == 'The store bucket ***@bucket-x'
    assert 'supersecret' not in exc.value.what


# =============================================================================
# Azure
# =============================================================================


class _AzureError(Exception):
    """An azure-core error's shape: an error code, a status code and a message."""

    def __init__(self, message, error_code=None, status_code=None):
        super().__init__(message)
        self.message = message
        self.error_code = error_code
        self.status_code = status_code


def _azure_store(behaviour):
    """
    An AzureBlobStore over a stand-in service that keeps blobs (``_azure_blobs``).

    ``behaviour`` (an error to raise, or a callable), when given, is what every upload does instead. Returns the
    store, the blob clients made (keyed by container and blob name) and the service stand-in.
    """
    store = AzureBlobStore('azureblob://box/prefix', '{"account_name": "acct", "account_key": "a2V5"}')
    service = Mock()
    _blobs, clients = _azure_blobs(service)
    if behaviour is not None:
        keeping = service.get_blob_client.side_effect

        def uploads_do_behaviour(container, blob):
            client = keeping(container, blob)
            client.upload_blob.side_effect = behaviour
            return client

        service.get_blob_client.side_effect = uploads_do_behaviour
    store._blob_service_client = service
    return store, clients, service


def test_azure_without_the_check_a_missing_container_is_met_only_at_first_use():
    """The old path, still there: the store opens with no request, and the first read fails."""
    store = AzureBlobStore('azureblob://gone/prefix', '{"account_name": "acct", "account_key": "a2V5"}')
    assert store._blob_service_client is None
    service = Mock()
    service.get_blob_client.return_value.download_blob.side_effect = _AzureError(
        'container gone', 'ContainerNotFound', 404
    )
    store._blob_service_client = service
    with pytest.raises(StorageError):
        asyncio.run(store.read_file('a.json'))


@pytest.mark.parametrize(
    'error',
    [_AzureError('The specified container does not exist.', 'ContainerNotFound', 404), _AzureError('x', None, 404)],
)
def test_azure_probe_reads_container_not_found_as_missing(error):
    store, _clients, _service = _azure_store(error)
    with pytest.raises(StoreUnavailable) as exc:
        _probe(store)
    assert exc.value.missing is True
    assert exc.value.what == 'The store container box'


@pytest.mark.parametrize(
    ('error', 'reason'),
    [
        (
            _AzureError('Server failed to authenticate the request.\nRequestId:1', 'AuthenticationFailed', 403),
            'AuthenticationFailed: Server failed to authenticate the request.',
        ),
        (ConnectionError('connection refused'), 'ConnectionError: connection refused'),
    ],
    ids=['authentication', 'transport'],
)
def test_azure_probe_reads_any_other_failure_as_unreachable_with_the_reason(error, reason):
    """A key or signature Azure refuses (AuthenticationFailed), or no transport: never missing, never started."""
    store, _clients, _service = _azure_store(error)
    with pytest.raises(StoreUnavailable) as exc:
        _probe(store)
    assert exc.value.missing is False
    assert exc.value.reason.startswith('could not write a test blob (prefix/.store-probe-')
    assert exc.value.reason.endswith(f'): {reason}')


@pytest.mark.parametrize('code', ['AuthorizationFailure', 'AuthorizationPermissionMismatch'])
def test_azure_probe_refuses_an_identity_that_may_not_write_the_container(code):
    """An authorization refusal of the upload: the store could not write at run time, so the start is refused."""
    store, _clients, _service = _azure_store(_AzureError('This request is not authorized.', code, 403))
    with pytest.raises(StoreUnavailable) as exc:
        _probe(store)
    assert exc.value.missing is False
    assert exc.value.reason.endswith(f'{code}: This request is not authorized.')


def test_azure_probe_unwraps_storage_error_code_enum():
    """Azure SDK hands known error_code values as ``(str, Enum)`` whose ``str()`` is ``Enum.MEMBER`` on Python 3.12."""

    class _Code(str, Enum):
        CONTAINER_NOT_FOUND = 'ContainerNotFound'
        AUTHORIZATION_FAILURE = 'AuthorizationFailure'

    store, _clients, _service = _azure_store(_AzureError('Container missing.', _Code.CONTAINER_NOT_FOUND, None))
    with pytest.raises(StoreUnavailable) as exc:
        _probe(store)
    assert exc.value.missing is True

    store, _clients, _service = _azure_store(_AzureError('Not authorized.', _Code.AUTHORIZATION_FAILURE, 403))
    with pytest.raises(StoreUnavailable) as exc:
        _probe(store)
    assert exc.value.missing is False
    assert exc.value.reason.endswith('AuthorizationFailure: Not authorized.')
    assert '_Code.' not in exc.value.reason


def test_azure_probe_sends_every_request_with_short_timeouts_and_no_retry():
    store, clients, service = _azure_store(None)
    assert _probe(store) is None
    (client,) = clients.values()
    limits = {
        'timeout': PROBE_TIMEOUT_SECONDS + 1,
        'connection_timeout': PROBE_TIMEOUT_SECONDS + 1,
        'read_timeout': PROBE_TIMEOUT_SECONDS + 1,
        'retry_total': 0,
    }
    assert client.upload_blob.call_args.kwargs == {'overwrite': True, **limits}
    assert client.download_blob.call_args.kwargs == limits
    assert client.delete_blob.call_args.kwargs == limits
    assert not service.get_container_client.called
    assert not service.create_container.called


def _azure_blobs(service):
    """Make the stand-in service keep blobs: upload, download and delete act on the dict returned, keyed by name."""
    blobs = {}
    clients = {}

    def blob_client(container, blob):
        if (container, blob) in clients:
            return clients[(container, blob)]
        client = Mock()

        def upload_blob(data, **_):
            blobs[(container, blob)] = bytes(data)

        def download_blob(**_):
            if (container, blob) not in blobs:
                raise _AzureError('The specified blob does not exist.', 'BlobNotFound', 404)
            return SimpleNamespace(readall=lambda: blobs[(container, blob)])

        def delete_blob(**_):
            blobs.pop((container, blob), None)

        client.upload_blob.side_effect = upload_blob
        client.download_blob.side_effect = download_blob
        client.delete_blob.side_effect = delete_blob
        clients[(container, blob)] = client
        return client

    service.get_blob_client.side_effect = blob_client
    return blobs, clients


def test_azure_probe_writes_reads_back_and_deletes_one_blob_under_the_prefix():
    store = AzureBlobStore('azureblob://box/prefix', '{"account_name": "acct", "account_key": "a2V5"}')
    service = Mock()
    store._blob_service_client = service
    blobs, clients = _azure_blobs(service)
    assert _probe(store) is None
    assert len(clients) == 1
    ((container, name),) = clients
    assert container == 'box' and name.startswith('prefix/')
    client = clients[(container, name)]
    assert client.upload_blob.call_count == 1
    assert client.download_blob.call_count == 1
    assert client.delete_blob.call_count == 1
    assert blobs == {}
    assert not service.create_container.called


def test_azure_probe_refuses_an_identity_that_may_read_but_not_write():
    """Read-only credentials (a read SAS, a reader role): the first write would fail, so the start is refused."""
    store = AzureBlobStore('azureblob://box/prefix', '{"account_name": "acct", "account_key": "a2V5"}')
    service = Mock()
    container = Mock()
    container.get_container_properties.return_value = {}
    service.get_container_client.return_value = container
    store._blob_service_client = service
    _blobs, _clients = _azure_blobs(service)
    refused = _AzureError(
        'This request is not authorized to perform this operation.', 'AuthorizationPermissionMismatch', 403
    )
    original = service.get_blob_client.side_effect

    def read_only(container, blob):
        client = original(container, blob)
        client.upload_blob.side_effect = refused
        return client

    service.get_blob_client.side_effect = read_only
    with pytest.raises(StoreUnavailable) as exc:
        _probe(store)
    assert exc.value.missing is False
    assert exc.value.reason.startswith('could not write a test blob (prefix/')
    assert exc.value.reason.endswith(
        'AuthorizationPermissionMismatch: This request is not authorized to perform this operation.'
    )


def test_azure_store_with_a_trailing_slash_on_its_prefix_writes_under_that_prefix():
    """``azureblob://box/prefix/`` names the same store as ``azureblob://box/prefix``."""
    store = AzureBlobStore('azureblob://box/prefix/', '{"account_name": "acct", "account_key": "a2V5"}')
    service = Mock()
    store._blob_service_client = service
    blobs, _clients = _azure_blobs(service)
    asyncio.run(store.write_file('a.json', '{}'))
    assert ('box', 'prefix/a.json') in blobs


@pytest.mark.full
def test_azure_probe_that_gets_no_answer_in_time_is_unreachable_and_names_the_limit(monkeypatch):
    monkeypatch.setattr(azure_module, 'PROBE_TIMEOUT_SECONDS', 0.2)
    store, _clients, _service = _azure_store(lambda *_, **__: time.sleep(1.0))
    with pytest.raises(StoreUnavailable) as exc:
        _probe(store)
    assert exc.value.reason == "no answer within 0.2 s, the start-up check's limit"


@pytest.mark.full
def test_azure_probe_refusal_does_not_wait_for_a_call_still_blocked(monkeypatch):
    """The refusal is handed back at the limit, not when a stuck SDK call gives up."""
    monkeypatch.setattr(azure_module, 'PROBE_TIMEOUT_SECONDS', 0.2)
    release = threading.Event()
    store, _clients, _service = _azure_store(lambda *_, **__: release.wait(5))
    refusal, seconds = _refusal_with_a_call_still_blocked(store, release)
    assert refusal.reason == "no answer within 0.2 s, the start-up check's limit"
    assert seconds < 2, seconds


# =============================================================================
# Filesystem and memory
# =============================================================================


def test_filesystem_without_the_check_a_missing_root_is_made_by_the_first_write(tmp_path):
    """What a self-hosted first start relies on, kept: the root is made on first write."""
    root = tmp_path / 'store'
    store = FilesystemStore(f'filesystem://{root.as_posix()}')
    asyncio.run(store.write_file('a.json', '{}'))
    assert (root / 'a.json').is_file()


def test_filesystem_probe_passes_an_existing_folder_and_leaves_nothing_in_it(tmp_path):
    assert _probe(FilesystemStore(f'filesystem://{tmp_path.as_posix()}')) is None
    assert list(tmp_path.iterdir()) == []


def test_filesystem_probe_refuses_a_root_that_is_a_file(tmp_path):
    root = tmp_path / 'store'
    root.write_text('not a folder')
    with pytest.raises(StoreUnavailable) as exc:
        _probe(FilesystemStore(f'filesystem://{root.as_posix()}'))
    assert exc.value.missing is False
    assert exc.value.reason == 'that path is a file, not a folder'
    assert root.read_text() == 'not a folder'


def test_filesystem_probe_refuses_a_root_below_a_file(tmp_path):
    """
    ``<file>/store``: no write could ever make that folder, so the start is refused.

    ``Path.exists`` reads such a path as merely missing, the same as a root the first write will make; the probe
    looks at the nearest path that exists instead, and here that is a file.
    """
    blocker = tmp_path / 'blocker'
    blocker.write_text('a file, not a folder')
    root = blocker / 'store'
    with pytest.raises(StoreUnavailable) as exc:
        _probe(FilesystemStore(f'filesystem://{root.as_posix()}'))
    assert exc.value.missing is False
    assert exc.value.reason == 'a path above it is a file, so the folder can never be made'
    assert blocker.read_text() == 'a file, not a folder'


def test_filesystem_probe_passes_a_root_several_missing_folders_deep(tmp_path):
    """Missing folders all the way up to an existing one: the probe makes them as the first write would."""
    root = tmp_path / 'a' / 'b' / 'store'
    assert _probe(FilesystemStore(f'filesystem://{root.as_posix()}')) is None
    assert root.is_dir()


def test_filesystem_probe_reads_a_refused_metadata_read_as_unreachable_with_the_reason(tmp_path, monkeypatch):
    """No permission to look at the root: the start is refused with the system's reason, not crashed."""
    target = tmp_path / 'locked' / 'store'
    resolved = filesystem_module._os_path(target.resolve())
    real_stat = Path.stat

    def refused_stat(self, *args, **kwargs):
        if self == resolved:
            raise PermissionError(13, 'Permission denied', str(self))
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'stat', refused_stat)
    store = FilesystemStore(f'filesystem://{target.as_posix()}')
    with pytest.raises(StoreUnavailable) as exc:
        _probe(store)
    assert exc.value.missing is False
    assert exc.value.reason == 'PermissionError: Permission denied'
    assert exc.value.what == f'The store folder {resolved}'


@pytest.mark.full
def test_filesystem_probe_that_gets_no_answer_in_time_is_unreachable_and_does_not_hold_the_start(tmp_path, monkeypatch):
    """A network filesystem that does not answer: refused at the limit, the event loop never blocked on its stat."""
    monkeypatch.setattr(filesystem_module, 'PROBE_TIMEOUT_SECONDS', 0.2)
    release = threading.Event()
    target = tmp_path / 'stuck' / 'store'
    resolved = filesystem_module._os_path(target.resolve())
    real_stat = Path.stat

    def stuck_stat(self, *args, **kwargs):
        if self == resolved:
            release.wait(5)
            raise FileNotFoundError(2, 'No such file or directory', str(self))
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'stat', stuck_stat)
    store = FilesystemStore(f'filesystem://{target.as_posix()}')
    refusal, seconds = _refusal_with_a_call_still_blocked(store, release)
    assert refusal.missing is False
    assert refusal.reason == "no answer within 0.2 s, the start-up check's limit"
    assert seconds < 2, seconds


def test_filesystem_relative_root_does_not_resolve_in_init_and_probes_cleanly(tmp_path, monkeypatch):
    """Relative roots are anchored to CWD in __init__ without touching the store path on disk."""
    monkeypatch.chdir(tmp_path)
    target = Path(os.path.abspath('rel/store'))
    real_resolve = Path.resolve
    resolve_calls = []

    def tracking_resolve(self, *args, **kwargs):
        if self == target:
            resolve_calls.append(self)
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'resolve', tracking_resolve)
    monkeypatch.setattr(FilesystemStore, 'start_sweep', lambda self: None)

    store = FilesystemStore('filesystem://rel/store')
    assert resolve_calls == []
    assert store._raw_root == target

    assert _probe(store) is None
    assert resolve_calls == [target]
    assert (tmp_path / 'rel' / 'store').is_dir()


def test_filesystem_sweeper_retries_after_root_resolution_recovers(tmp_path, monkeypatch):
    """If the startup sweep exits because root resolution failed, a later successful probe retries the sweep."""
    target = tmp_path / 'recovered' / 'store'
    real_resolve = Path.resolve
    broken = {'flag': True}
    swept = []
    swept_done = threading.Event()

    def flaky_resolve(self, *args, **kwargs):
        if self == target and broken['flag']:
            raise RuntimeError(f'Symlink loop from {self}')
        return real_resolve(self, *args, **kwargs)

    def record_sweep(root):
        swept.append(root)
        swept_done.set()
        return 0

    monkeypatch.setattr(Path, 'resolve', flaky_resolve)
    monkeypatch.setattr(filesystem_module, '_sweep_stale_temporaries', record_sweep)

    store = FilesystemStore(f'filesystem://{target.as_posix()}')
    store._sweeper.join(timeout=2)
    assert swept == []

    broken['flag'] = False
    assert _probe(store) is None
    assert swept_done.wait(timeout=2)
    assert swept == [filesystem_module._os_path(target.resolve())]


@pytest.mark.full
def test_filesystem_constructor_does_not_resolve_and_probe_bounds_a_hung_resolve(tmp_path, monkeypatch):
    """FilesystemStore.__init__ does no filesystem I/O; a hung Path.resolve() is bounded by probe()'s timeout."""
    monkeypatch.setattr(filesystem_module, 'PROBE_TIMEOUT_SECONDS', 0.2)
    release = threading.Event()
    target = tmp_path / 'hung' / 'store'
    real_resolve = Path.resolve

    def slow_resolve(self, *args, **kwargs):
        if self == target:
            release.wait(5)
            raise OSError('hung mount')
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'resolve', slow_resolve)
    try:
        started = time.monotonic()
        store = FilesystemStore(f'filesystem://{target.as_posix()}')
        assert time.monotonic() - started < 2

        refusal, seconds = _refusal_with_a_call_still_blocked(store, release)
        assert refusal.missing is False
        assert refusal.what == f'The store folder {target}'
        assert refusal.reason == "no answer within 0.2 s, the start-up check's limit"
        assert seconds < 2, seconds
    finally:
        release.set()


def test_filesystem_probe_and_sweeper_convert_symlink_loop_runtime_error(tmp_path, monkeypatch):
    """A symlink-loop RuntimeError from Path.resolve() becomes StoreUnavailable and never crashes the sweeper."""
    target = tmp_path / 'loop' / 'store'
    real_resolve = Path.resolve
    thread_errors = []

    def loop_resolve(self, *args, **kwargs):
        if self == target:
            raise RuntimeError(f'Symlink loop from {self}')
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'resolve', loop_resolve)
    monkeypatch.setattr(threading, 'excepthook', lambda args: thread_errors.append(args.exc_value))

    store = FilesystemStore(f'filesystem://{target.as_posix()}')
    store._sweeper.join(timeout=2)
    assert not store._sweeper.is_alive()
    assert thread_errors == []

    with pytest.raises(StoreUnavailable) as exc:
        _probe(store)
    assert exc.value.missing is False
    assert 'RuntimeError: Symlink loop from' in exc.value.reason


def test_filesystem_constructor_rejects_nul_bytes(tmp_path):
    """A filesystem URL containing a NUL byte is rejected at construction with ValueError."""
    bad_root = f'{tmp_path.as_posix()}/bad\x00store'
    with pytest.raises(ValueError, match='NUL'):
        FilesystemStore(f'filesystem://{bad_root}')


def test_filesystem_drive_relative_root_takes_its_drive_directory_at_construction():
    """A Windows ``C:store`` root is anchored to drive C's current directory, with ``..`` kept, not left unanchored."""
    import ntpath

    drive_dirs = {'C:': 'C:\\work'}
    nt = SimpleNamespace(
        isabs=ntpath.isabs,
        splitdrive=ntpath.splitdrive,
        join=ntpath.join,
        abspath=lambda drive: drive_dirs[drive],
    )
    # The process's current directory is on another drive: joining with it would keep 'C:store' as given
    assert ntpath.join('D:\\other', 'C:store') == 'C:store'
    assert filesystem_module._anchor_root('C:store\\..\\x', path=nt, getcwd=lambda: 'D:\\other') == (
        'C:\\work\\store\\..\\x'
    )
    # An absolute root is kept as given; a plain relative one joins the process's current directory
    assert filesystem_module._anchor_root('C:\\abs', path=nt, getcwd=lambda: 'D:\\other') == 'C:\\abs'
    assert filesystem_module._anchor_root('rel\\..\\x', path=nt, getcwd=lambda: 'D:\\other') == (
        'D:\\other\\rel\\..\\x'
    )


def test_filesystem_constructor_takes_its_root_from_anchor_root(tmp_path, monkeypatch):
    """The constructor anchors the URL's path through ``_anchor_root`` once, at construction, and keeps what it returns."""
    anchored = tmp_path / 'anchored'
    anchored.mkdir()
    calls = []

    def spy(raw):
        calls.append(raw)
        return str(anchored)

    monkeypatch.setattr(filesystem_module, '_anchor_root', spy)
    store = FilesystemStore('filesystem://C:store')
    store._sweeper.join(timeout=2)

    assert calls == ['C:store']
    assert store._raw_root == anchored


def test_filesystem_sweeper_and_probe_share_one_canonical_root(tmp_path, monkeypatch):
    """Redirecting a symlink after first resolution cannot split sweeper and operational roots."""
    if sys.platform == 'win32':
        pytest.skip('symlinks require elevated privileges on Windows')
    first = tmp_path / 'first'
    second = tmp_path / 'second'
    first.mkdir()
    second.mkdir()
    link = tmp_path / 'active'
    link.symlink_to(first)

    swept = []
    swept_done = threading.Event()

    def record_sweep(root):
        swept.append(root)
        swept_done.set()
        return 0

    monkeypatch.setattr(filesystem_module, '_sweep_stale_temporaries', record_sweep)
    store = FilesystemStore(f'filesystem://{link.as_posix()}')
    assert swept_done.wait(timeout=2)
    link.unlink()
    link.symlink_to(second)

    assert _probe(store) is None
    assert swept == [first.resolve()]
    assert store._root_path == first.resolve()


def test_filesystem_probe_makes_a_missing_root_as_the_first_write_would_and_leaves_it_empty(tmp_path):
    root = tmp_path / 'a' / 'store'
    assert _probe(FilesystemStore(f'filesystem://{root.as_posix()}')) is None
    assert root.is_dir()
    assert list(root.iterdir()) == []


def test_filesystem_probe_refuses_a_root_it_may_not_write(tmp_path, monkeypatch):
    """A read-only root (a read-only mount, a folder this user may not write): refused at the start, named."""
    real_write = Path.write_bytes

    def read_only(path, data):
        if Path(path).parent == Path(store._root_path):
            raise OSError(30, 'Read-only file system', str(path))
        return real_write(path, data)

    store = FilesystemStore(f'filesystem://{tmp_path.as_posix()}')
    monkeypatch.setattr(Path, 'write_bytes', read_only)
    with pytest.raises(StoreUnavailable) as exc:
        _probe(store)
    assert exc.value.missing is False
    assert exc.value.reason == 'could not write a test file in it: OSError: Read-only file system'
    assert list(tmp_path.iterdir()) == []


@pytest.mark.skipif(sys.platform == 'win32', reason='folder modes do not stop writes on Windows')
def test_filesystem_probe_refuses_a_folder_whose_mode_forbids_writing(tmp_path):
    import os

    if hasattr(os, 'geteuid') and os.geteuid() == 0:
        pytest.skip('root writes through any folder mode')
    root = tmp_path / 'store'
    root.mkdir()
    root.chmod(0o555)
    try:
        with pytest.raises(StoreUnavailable) as exc:
            _probe(FilesystemStore(f'filesystem://{root.as_posix()}'))
        assert exc.value.reason == 'could not write a test file in it: PermissionError: Permission denied'
    finally:
        root.chmod(0o755)


def test_filesystem_lost_root_is_not_recreated_and_recovers(tmp_path):
    """Once established, a vanished store root fails every operation and is never silently recreated."""
    root = tmp_path / 'store'
    moved = tmp_path / 'moved'
    store = FilesystemStore(f'filesystem://{root.as_posix()}')
    _probe(store)
    asyncio.run(store.write_file('qa/before.txt', 'kept'))

    root.rename(moved)
    try:
        ops = [
            store.write_file('qa/during.txt', 'lost'),
            store.write_bytes('qa/during.bin', b'lost'),
            store.write_object('qa/obj.bin', b'lost'),
            store.write_file_atomic('qa/atomic.txt', 'lost'),
            store.write_bytes_if_absent('qa/new.bin', b'lost'),
            store.open_write('qa/handle.txt'),
            store.move_file('qa/before.txt', 'qa/moved.txt'),
            store.read_file('qa/before.txt'),
            store.read_file_with_metadata('qa/before.txt'),
            store.read_bytes('qa/before.txt'),
            store.open_read('qa/before.txt'),
            store.get_file_info('qa/before.txt'),
            store.list_files('qa'),
            store.list_files(''),
            store.list_entries('qa'),
            store.list_entries(''),
            store.delete_file('qa/before.txt'),
            store.delete_tree('qa'),
            store.write_object_if_version('qa/before.txt', b'x', '0'),
        ]
        for coro in ops:
            with pytest.raises(StorageError) as exc:
                asyncio.run(coro)
            assert not isinstance(exc.value, (StorageNotFoundError, VersionMismatchError)), type(exc.value)
            assert 'store root' in str(exc.value).lower(), str(exc.value)
            assert not root.exists()
        with pytest.raises(StoreUnavailable) as probe_exc:
            _probe(store)
        assert probe_exc.value.missing is True
        assert not root.exists()
    finally:
        if moved.exists() and not root.exists():
            moved.rename(root)

    assert asyncio.run(store.read_file('qa/before.txt')) == 'kept'
    asyncio.run(store.write_file('qa/after.txt', 'ok'))
    assert asyncio.run(store.read_file('qa/after.txt')) == 'ok'


def test_filesystem_unprobed_root_lost_after_first_write_is_not_recreated(tmp_path):
    """An unprobed store makes its root on the first write, then refuses to recreate it if removed."""
    import shutil

    root = tmp_path / 'store'
    store = FilesystemStore(f'filesystem://{root.as_posix()}')
    asyncio.run(store.write_file('a.txt', '1'))
    shutil.rmtree(root)
    with pytest.raises(StorageError, match='store root'):
        asyncio.run(store.write_file('b.txt', '2'))
    assert not root.exists()


def test_filesystem_root_present_at_construction_and_gone_at_first_resolve_is_not_recreated(tmp_path, monkeypatch):
    """A root that existed when the store was built and is gone at the first call is refused, not recreated."""
    import shutil

    # No start-up sweep: the first resolve of the root is the call below, after the root is gone
    monkeypatch.setattr(FilesystemStore, 'start_sweep', lambda self: None)
    root = tmp_path / 'store'
    root.mkdir()
    store = FilesystemStore(f'filesystem://{root.as_posix()}')
    store._root_witness.join(timeout=2)
    assert store._resolved_root is None
    shutil.rmtree(root)

    with pytest.raises(StorageError, match='store root'):
        asyncio.run(store.write_file('a.txt', '1'))
    assert not root.exists()
    with pytest.raises(StoreUnavailable) as exc:
        _probe(store)
    assert exc.value.missing is True
    assert not root.exists()


def test_filesystem_construction_does_not_wait_for_a_hung_root_look(tmp_path, monkeypatch):
    """The construction-time look at the root runs off the caller's thread: a hung one does not hold up __init__."""
    release = threading.Event()
    monkeypatch.setattr(FilesystemStore, '_witness_root', lambda self: release.wait(5))
    monkeypatch.setattr(FilesystemStore, 'start_sweep', lambda self: None)
    try:
        started = time.monotonic()
        store = FilesystemStore(f'filesystem://{(tmp_path / "store").as_posix()}')
        assert time.monotonic() - started < 1
        assert store._root_witness.is_alive()
    finally:
        release.set()


def test_filesystem_root_replaced_by_file_fails_without_leaking_host_path(tmp_path):
    """A root replaced by a regular file fails reads, lists, stats and writes as a store-root error."""
    root = tmp_path / 'store'
    root.mkdir()
    store = FilesystemStore(f'filesystem://{root.as_posix()}')
    root.rmdir()
    root.write_text('not a dir')

    for coro in (
        store.write_file('a.txt', 'x'),
        store.open_write('b.txt'),
        store.read_file('a.txt'),
        store.list_files(''),
        store.list_entries(''),
        store.get_file_info('a.txt'),
    ):
        with pytest.raises(StorageError) as exc:
            asyncio.run(coro)
        assert not isinstance(exc.value, StorageNotFoundError)
        assert 'not a directory' in str(exc.value).lower()
        assert str(tmp_path) not in str(exc.value)


# Where NTFS parks a folder deleted while a handle on it is open (POSIX-semantics delete)
_NTFS_DELETED = Path('/$Extend/$Deleted/00020000001B6070243310E8')


def _resolve_root_into_deleted_space(monkeypatch, root: Path) -> None:
    """Windows' race on any OS: resolving the root returns NTFS's hidden deleted-item path, as a resolve that races the root's delete does."""
    real_resolve = Path.resolve

    def resolve(self, *args, **kwargs):
        if self == root:
            return _NTFS_DELETED
        return real_resolve(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'resolve', resolve)


def test_a_root_resolved_into_ntfs_deleted_space_resolves_under_its_parent(tmp_path, monkeypatch):
    """The root's own name, under its resolved parent, is kept, not the ``$Extend\\$Deleted`` path NTFS reported."""
    root = tmp_path / 'store'
    _resolve_root_into_deleted_space(monkeypatch, root)

    assert filesystem_module._resolve_root(root) == filesystem_module._os_path(tmp_path.resolve() / 'store')


def test_ntfs_deleted_space_is_told_apart_in_every_spelling():
    assert filesystem_module._in_ntfs_deleted_space(Path('/$Extend/$Deleted/0002'))
    assert filesystem_module._in_ntfs_deleted_space('\\\\?\\C:\\$Extend\\$Deleted\\0002')
    assert filesystem_module._in_ntfs_deleted_space('C:\\$extend\\$deleted\\0002')
    assert not filesystem_module._in_ntfs_deleted_space('C:\\Users\\$Extend\\$Deleted\\0002')
    assert not filesystem_module._in_ntfs_deleted_space(Path('/srv/store'))


def test_a_root_replaced_by_a_file_mid_resolve_still_says_not_a_directory(tmp_path, monkeypatch):
    """Windows CI: the resolve that raced the root's delete must not turn "not a directory" into "missing"."""
    root = tmp_path / 'store'
    root.mkdir()
    _resolve_root_into_deleted_space(monkeypatch, root)
    store = FilesystemStore(f'filesystem://{root.as_posix()}', defer_sweep=True)
    root.rmdir()
    root.write_text('not a dir')

    with pytest.raises(StorageError) as exc:
        asyncio.run(store.write_file('a.txt', 'x'))
    assert 'not a directory' in str(exc.value).lower()
    assert str(tmp_path) not in str(exc.value)
    assert '$deleted' not in str(exc.value).lower()

    # The folder coming back is seen again: the store was not left pointing at the deleted one
    root.unlink()
    root.mkdir()
    asyncio.run(store.write_file('a.txt', 'x'))
    assert (root / 'a.txt').read_text() == 'x'


def test_mkdir_under_root_never_recreates_missing_root(tmp_path):
    """TOCTOU guard: creating nested subdirs cannot create a missing root directory."""
    root = tmp_path / 'missing'
    with pytest.raises(FileNotFoundError):
        filesystem_module._mkdir_under_root(root, root / 'a' / 'b')
    assert not root.exists()


def test_memory_store_has_nothing_to_check():
    assert _probe(MemoryStore()) is None


# =============================================================================
# The server's refusal (ai.eaas._require_store)
# =============================================================================


def _require_store_with(monkeypatch, instance):
    """Run the server's check with ``Store.instance`` doing ``instance`` (a store, or an exception to raise)."""
    from ai import eaas

    def fake_instance():
        if isinstance(instance, Exception):
            raise instance
        return instance

    monkeypatch.setattr(Store, 'instance', staticmethod(fake_instance))
    return asyncio.run(eaas._require_store())


def _store_whose_probe(error):
    async def probe():
        if error is not None:
            raise error

    return SimpleNamespace(raw_store=lambda: SimpleNamespace(probe=probe))


def test_a_bucket_value_carrying_credentials_never_reaches_the_refusal_text(boto, monkeypatch):
    """
    ``s3://user:pass@bucket``: the SDK refuses the bucket value and quotes it whole in its validation error.

    Neither the user nor the password appears anywhere in the server's refusal, in the store's name or in the
    reason.
    """
    from botocore.exceptions import ParamValidationError

    boto.client_obj.put_object.side_effect = ParamValidationError(
        report='Invalid bucket name "user:pass@bucket": Bucket name must match the regex'
    )
    store = S3Store('s3://user:pass@bucket', None)
    with pytest.raises(SystemExit) as exc:
        _require_store_with(monkeypatch, SimpleNamespace(raw_store=lambda: store))
    text = str(exc.value)
    assert 'ParamValidationError' in text
    assert 'user' not in text and 'pass' not in text, text


def test_the_server_starts_when_the_store_answers(monkeypatch):
    assert _require_store_with(monkeypatch, _store_whose_probe(None)) is None


def test_the_server_refuses_a_missing_store_saying_it_never_creates_one(monkeypatch):
    with pytest.raises(SystemExit) as exc:
        _require_store_with(monkeypatch, _store_whose_probe(StoreUnavailable('The store bucket gone', missing=True)))
    assert str(exc.value) == (
        'The store bucket gone (RR_STORE_URL) does not exist. The server never creates its store: create it, '
        'or point RR_STORE_URL at one that exists, then start the server again.'
    )


def test_the_server_refuses_an_unreachable_store_with_the_providers_reason(monkeypatch):
    error = StoreUnavailable('The store bucket b', missing=False, reason='403: Forbidden')
    with pytest.raises(SystemExit) as exc:
        _require_store_with(monkeypatch, _store_whose_probe(error))
    assert str(exc.value) == (
        "The store bucket b (RR_STORE_URL) could not be reached: 403: Forbidden. Check the server's credentials and "
        "network for it (RR_STORE_SECRET_KEY, or the server's own cloud identity), then start the server again."
    )


def test_a_slow_store_is_refused_with_the_limit_named_so_slow_reads_apart_from_wrong(monkeypatch):
    reason = f"no answer within {PROBE_TIMEOUT_SECONDS} s, the start-up check's limit"
    with pytest.raises(SystemExit) as exc:
        _require_store_with(
            monkeypatch, _store_whose_probe(StoreUnavailable('The store bucket b', missing=False, reason=reason))
        )
    assert f'could not be reached: no answer within {PROBE_TIMEOUT_SECONDS} s' in str(exc.value)


def test_a_store_url_that_cannot_be_opened_is_refused_with_no_credential_in_the_sentence_or_the_log(
    monkeypatch, caplog
):
    error = ValueError('Invalid storage URL format: s3://AKIAKEY:supersecret@bucket-x/p')
    with caplog.at_level('DEBUG'), pytest.raises(SystemExit) as exc:
        _require_store_with(monkeypatch, error)
    message = str(exc.value)
    assert message.startswith('The store RR_STORE_URL names could not be opened: Invalid storage URL format: s3://')
    assert 'supersecret' not in message and 'AKIAKEY' not in message
    assert 'bucket-x' in message
    assert 'supersecret' not in caplog.text


def test_a_bucket_name_carrying_credentials_never_reaches_the_sentence(monkeypatch, boto):
    boto.client_obj.put_object.side_effect = _client_error('404', 'Not Found', 'PutObject')
    store = Store(S3Store('s3://AKIAKEY:supersecret@bucket-x', None))
    with pytest.raises(SystemExit) as exc:
        _require_store_with(monkeypatch, store)
    assert 'supersecret' not in str(exc.value)
    assert str(exc.value).startswith('The store bucket ***@bucket-x (RR_STORE_URL) does not exist.')


_DELIMITER_USERINFO = [
    ('AKIA:CANARY/xyz123', ('AKIA', 'CANARY', 'xyz123')),
    ('AKIA:CANARY?a=1', ('AKIA', 'CANARY')),
    ('AKIA:CANARY#frag', ('AKIA', 'CANARY', 'frag')),
    ('AKIA:CANARY@extra', ('AKIA', 'CANARY', 'extra')),
]


@pytest.mark.parametrize(('userinfo', 'secrets'), _DELIMITER_USERINFO)
def test_s3_probe_masks_userinfo_containing_delimiters(boto, userinfo, secrets):
    from botocore.exceptions import ParamValidationError

    raw_bucket = f'{userinfo}@bucket'
    boto.client_obj.put_object.side_effect = ParamValidationError(
        report=f'Invalid bucket name "{raw_bucket}": Bucket name must match the regex'
    )
    with pytest.raises(StoreUnavailable) as exc:
        _probe(S3Store(f's3://{raw_bucket}/p', None))
    assert exc.value.what == 'The store bucket ***@bucket'
    assert '***@bucket' in exc.value.reason
    assert '(p/.store-probe-' in exc.value.reason
    for secret in secrets:
        assert secret not in exc.value.what and secret not in exc.value.reason


@pytest.mark.parametrize(('userinfo', 'secrets'), _DELIMITER_USERINFO)
def test_azure_probe_masks_userinfo_containing_delimiters(userinfo, secrets):
    raw_container = f'{userinfo}@container'
    store = AzureBlobStore(f'azureblob://{raw_container}/p', '{"account_name": "acct", "account_key": "a2V5"}')
    service = Mock()
    blob_client = Mock()
    blob_client.upload_blob.side_effect = _AzureError(
        f'failed at http://127.0.0.1:9/qa/{quote(raw_container, safe="/")}/p/x ({raw_container})'
    )
    service.get_blob_client.return_value = blob_client
    store._blob_service_client = service
    with pytest.raises(StoreUnavailable) as exc:
        _probe(store)
    assert exc.value.what == 'The store container ***@container'
    assert '(p/.store-probe-' in exc.value.reason
    for secret in secrets:
        assert secret not in exc.value.what and secret not in exc.value.reason


@pytest.mark.parametrize(
    ('url', 'secrets'),
    [
        ('S3://AKIA:CANARY/xyz@bucket/p', ('AKIA', 'CANARY', 'xyz')),
        ('s3://AKIA:CANARY?sig=1/xyz@bucket/p', ('AKIA', 'CANARY', 'xyz')),
        ('s3://AKIA:CANARY#frag@bucket/p', ('AKIA', 'CANARY', 'frag')),
        ('s3://AKIA:CANARY@extra@bucket/p', ('AKIA', 'CANARY', 'extra')),
    ],
)
def test_require_store_redacts_store_url_with_delimiters_in_userinfo(monkeypatch, url, secrets):
    with pytest.raises(SystemExit) as exc:
        _require_store_with(monkeypatch, ValueError(f'Invalid S3 URL: {url}'))
    message = str(exc.value)
    assert 'bucket/p' in message
    for secret in secrets:
        assert secret not in message


def test_store_create_masks_userinfo_in_schemeless_url_error():
    with pytest.raises(ValueError) as exc:
        Store.create('AKIA:CANARY/xyz@bucket')
    assert 'AKIA' not in str(exc.value) and 'CANARY' not in str(exc.value) and 'xyz' not in str(exc.value)


def test_store_target_preserves_legitimate_at_in_prefix():
    s3 = S3Store('s3://my-bucket/users/alice@example.com/data', None)
    assert (s3._bucket, s3._prefix) == ('my-bucket', 'users/alice@example.com/data')
    azure = AzureBlobStore('azureblob://container/foo@bar', None)
    assert (azure._container, azure._prefix) == ('container', 'foo@bar')
    assert store_module.split_store_target(':SEC/x@b') == (':SEC/x@b', '')
    assert store_module.split_store_target('a@b/c@d') == ('a@b/c@d', '')
    assert store_module.split_store_target('/AKIA:CANARY@bucket/p') == ('/AKIA:CANARY@bucket', 'p')
    assert store_module.split_store_target('') == ('', '')
    legacy = S3Store('s3://legacy_bucket/users/alice@example.com/data', None)
    assert (legacy._bucket, legacy._prefix) == ('legacy_bucket', 'users/alice@example.com/data')
    legacy_upper = S3Store('s3://Legacy.Bucket_1/a@b', None)
    assert (legacy_upper._bucket, legacy_upper._prefix) == ('Legacy.Bucket_1', 'a@b')
    creds = S3Store('s3://user:pass/x@legacy_bucket/p', None)
    assert creds._prefix == 'p' and '@' in creds._bucket


@pytest.mark.parametrize(
    ('url', 'expected', 'secrets'),
    [
        ('S3://AKIA:CANARY/xyz@bucket/p', 'S3://***@bucket/p', ('AKIA', 'CANARY', 'xyz')),
        ('S3://AKIA:CANARY,part@bucket/p', 'S3://***@bucket/p', ('AKIA', 'CANARY', 'part')),
        ('S3://AKIA:CANARY part@bucket/p', 'S3://***@bucket/p', ('AKIA', 'CANARY', 'part')),
        ('AZURE://AKIA:CANARY,part@container/p', 'AZURE://***@container/p', ('AKIA', 'CANARY', 'part')),
        ('FILESYSTEM://AKIA:CANARY part@/tmp/store', 'FILESYSTEM://***@/tmp/store', ('AKIA', 'CANARY', 'part')),
    ],
)
def test_store_create_masks_userinfo_in_invalid_provider_url_error(url, expected, secrets):
    with pytest.raises(ValueError) as exc:
        Store.create(url)
    message = str(exc.value)
    assert expected in message
    for secret in secrets:
        assert secret not in message


@pytest.mark.parametrize(
    'encoder',
    [
        lambda s: quote(s, safe=''),
        lambda s: quote(s, safe='').lower(),
        lambda s: quote(s, safe=':'),
        quote_plus,
    ],
)
def test_redact_store_name_masks_percent_and_plus_encodings(encoder):
    raw_name = 'acct:CANARY xyz/1@container'
    masked = store_module.redact_store_name(f'failed at https://host/{encoder(raw_name)}/p', raw_name)
    assert masked == 'failed at https://host/***@container/p'


def test_only_the_server_probes_the_store():
    """The probe is called in ai/eaas.py alone: no engine path or command that reads a store makes one."""
    source = Path(store_module.__file__).resolve().parents[1]
    callers = sorted(
        str(path.relative_to(source)) for path in source.rglob('*.py') if '.probe()' in path.read_text(encoding='utf-8')
    )
    assert callers == ['eaas.py']


@pytest.mark.skipif(sys.platform == 'win32', reason='POSIX symlink traversal test')
def test_filesystem_store_preserves_parent_components_past_symlinks(tmp_path, monkeypatch):
    """Anchoring in __init__ must not lexically collapse '..' before Path.resolve() follows symlinks."""
    actual_child = tmp_path / 'actual' / 'child'
    actual_store = tmp_path / 'actual' / 'store'
    wrong_store = tmp_path / 'store'
    actual_child.mkdir(parents=True)
    actual_store.mkdir(parents=True)
    wrong_store.mkdir(parents=True)
    link = tmp_path / 'link'
    link.symlink_to(actual_child)

    abs_store = FilesystemStore(f'filesystem://{link}/../store')
    assert abs_store._root_path == actual_store.resolve()

    monkeypatch.chdir(tmp_path)
    rel_store = FilesystemStore('filesystem://link/../store')
    assert rel_store._root_path == actual_store.resolve()
