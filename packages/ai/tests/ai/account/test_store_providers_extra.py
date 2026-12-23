"""
Extended unit tests for the S3 and Azure store providers.

The original [test_store.py](test_store.py) covers the basic round-trip
write/read and the credential-chain fallback. This file adds tests for the
methods that produce the largest uncovered surface:

- ``read_file_with_metadata`` — ETag extraction
- ``write_file_atomic`` — conditional write happy path + race-condition retry
- ``delete_file`` — head_object preflight + conditional delete
- ``list_files`` — paginator-driven listing with prefix stripping
- ``open_write`` / ``write_chunk`` / ``close_write`` — multipart upload buffer
- ``open_read`` / ``read_chunk`` / ``close_read`` — ranged read
- ``get_file_info`` — head_object metadata extraction

Both S3 and Azure providers follow nearly identical contracts; tests are
grouped by provider.
"""

from __future__ import annotations

import asyncio
import sys
import threading
import types
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest

from ai.account.file_store import FileStore
from ai.account.models import RequestContext
from ai.account.store import Store, StorageError, StorageNotFoundError
from ai.account.store_providers.s3 import S3Store
from ai.account.store_providers.azure import AzureBlobStore


# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def s3_mock(monkeypatch):
    """Install a mock ``boto3`` module and return the underlying mock client."""
    mock_boto3 = MagicMock()
    mock_client = Mock()
    mock_boto3.client.return_value = mock_client
    monkeypatch.setitem(sys.modules, 'boto3', mock_boto3)
    return mock_client


@pytest.fixture
def s3_store(s3_mock):
    """An S3Store wired to the mock boto3 client (bucket=b, prefix=p)."""
    secret = '{"access_key_id":"AKIA","secret_access_key":"sek","region":"us-east-1"}'
    return S3Store('s3://b/p', secret)


@pytest.fixture
def azure_mocks(monkeypatch):
    """Install mock ``azure.storage.blob`` and return (mock_client, mock_blob)."""
    mock_storage = MagicMock()
    mock_core = MagicMock()
    monkeypatch.setitem(sys.modules, 'azure', MagicMock())
    monkeypatch.setitem(sys.modules, 'azure.storage', MagicMock())
    monkeypatch.setitem(sys.modules, 'azure.storage.blob', mock_storage)
    monkeypatch.setitem(sys.modules, 'azure.core', mock_core)
    monkeypatch.setitem(sys.modules, 'azure.core.credentials', mock_core.credentials)

    mock_service = Mock()
    mock_blob = Mock()
    mock_service.get_blob_client.return_value = mock_blob
    mock_storage.BlobServiceClient.from_connection_string.return_value = mock_service
    return mock_service, mock_blob


@pytest.fixture
def azure_store(azure_mocks):
    """An AzureBlobStore wired to the mock SDK (container=c, prefix=p)."""
    secret = '{"connection_string":"DefaultEndpointsProtocol=https;AccountName=test"}'
    return AzureBlobStore('azureblob://c/p', secret)


# ---------------------------------------------------------------------------
# S3 — read_file_with_metadata
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_s3_read_file_with_metadata_strips_quotes(s3_store, s3_mock):
    """ETag returned by S3 is quoted; the helper must strip the quotes."""
    body = Mock(read=Mock(return_value=b'hello'))
    s3_mock.get_object.return_value = {'Body': body, 'ETag': '"deadbeef"'}

    content, etag = await s3_store.read_file_with_metadata('f.txt')
    assert content == 'hello'
    assert etag == 'deadbeef'


@pytest.mark.asyncio
async def test_s3_read_file_with_metadata_missing_etag(s3_store, s3_mock):
    """A response without an ETag yields an empty string, not an error."""
    body = Mock(read=Mock(return_value=b'data'))
    s3_mock.get_object.return_value = {'Body': body}
    _, etag = await s3_store.read_file_with_metadata('f.txt')
    assert etag == ''


@pytest.mark.asyncio
async def test_s3_read_file_with_metadata_not_found(s3_store, s3_mock):
    """A NoSuchKey-class error becomes a StorageError 'File not found'."""

    class NoSuchKey(Exception):
        """Stand-in for boto3's NoSuchKey exception type."""

    s3_mock.get_object.side_effect = NoSuchKey('missing')
    with pytest.raises(StorageNotFoundError, match='File not found'):
        await s3_store.read_file_with_metadata('missing.txt')


# ---------------------------------------------------------------------------
# S3 — write_file_atomic
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_s3_write_file_atomic_creates_new_file(s3_store, s3_mock):
    """A new file (head_object raises NoSuchKey) is created without IfMatch."""

    class NoSuchKey(Exception):
        """Stand-in for boto3's NoSuchKey exception."""

    s3_mock.head_object.side_effect = NoSuchKey('missing')
    s3_mock.put_object.return_value = {'ETag': '"abc123"'}

    new_etag = await s3_store.write_file_atomic('new.txt', 'data')
    assert new_etag == 'abc123'
    # IfMatch should NOT be present on first creation
    call_kwargs = s3_mock.put_object.call_args.kwargs
    assert 'IfMatch' not in call_kwargs
    assert call_kwargs['Body'] == b'data'


@pytest.mark.asyncio
async def test_s3_write_file_atomic_updates_with_if_match(s3_store, s3_mock):
    """If the file exists and expected_version is given, IfMatch is set."""
    # head_object succeeds (file exists)
    s3_mock.head_object.return_value = {'ETag': '"old"'}
    s3_mock.put_object.return_value = {'ETag': '"new"'}

    new_etag = await s3_store.write_file_atomic('f.txt', 'data', expected_version='old')
    assert new_etag == 'new'
    call_kwargs = s3_mock.put_object.call_args.kwargs
    assert call_kwargs['IfMatch'] == 'old'


@pytest.mark.asyncio
async def test_s3_write_file_atomic_rejects_update_without_version(s3_store, s3_mock):
    """Updating an existing file without expected_version raises StorageError."""
    s3_mock.head_object.return_value = {'ETag': '"old"'}
    with pytest.raises(StorageError, match='Expected version is required'):
        await s3_store.write_file_atomic('f.txt', 'data')


# ---------------------------------------------------------------------------
# S3 — write_object_if_version (the strict conditional write)
# ---------------------------------------------------------------------------


def _s3_client_error(status, code, message=None):
    """The botocore ClientError S3 answers a refused request with."""
    exceptions = pytest.importorskip('botocore.exceptions')
    return exceptions.ClientError(
        {'Error': {'Code': code, 'Message': message or code}, 'ResponseMetadata': {'HTTPStatusCode': status}},
        'PutObject',
    )


@pytest.mark.asyncio
async def test_s3_versioned_delete_is_a_conditional_delete(s3_store, s3_mock):
    """The DeleteObject itself carries If-Match, so S3 decides between the check and the delete."""
    s3_mock.head_object.return_value = {'ETag': '"mine"'}

    await s3_store.delete_file('lease.lock', expected_version='mine')
    s3_mock.delete_object.assert_called_once_with(Bucket='b', Key='p/lease.lock', IfMatch='mine')


@pytest.mark.asyncio
async def test_s3_versioned_delete_of_an_object_replaced_after_the_check_is_refused(s3_store, s3_mock):
    """Another writer replaced the object after the HeadObject: S3 answers 412 and its object stays."""
    from ai.account.store import VersionMismatchError

    s3_mock.head_object.return_value = {'ETag': '"mine"'}
    s3_mock.delete_object.side_effect = _s3_client_error(412, 'PreconditionFailed')

    with pytest.raises(VersionMismatchError):
        await s3_store.delete_file('lease.lock', expected_version='mine')
    assert s3_mock.delete_object.call_count == 1


@pytest.mark.asyncio
async def test_s3_unversioned_delete_stays_unconditional(s3_store, s3_mock):
    s3_mock.head_object.return_value = {'ETag': '"any"'}

    await s3_store.delete_file('f.txt')
    s3_mock.delete_object.assert_called_once_with(Bucket='b', Key='p/f.txt')


@pytest.mark.asyncio
async def test_s3_conditional_write_is_one_put_with_if_match_and_answers_the_new_etag(s3_store, s3_mock):
    """No existence check precedes it (write_file_atomic's head_object), so nothing comes between check and write."""
    s3_mock.put_object.return_value = {'ETag': '"new"'}

    assert await s3_store.write_object_if_version('f.json', b'{"n": 2}', 'old') == 'new'
    s3_mock.put_object.assert_called_once_with(Bucket='b', Key='p/f.json', Body=b'{"n": 2}', IfMatch='old')
    s3_mock.head_object.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(('status', 'code'), [(412, 'PreconditionFailed'), (404, 'NoSuchKey')])
async def test_s3_conditional_write_over_another_etag_or_no_object_is_a_mismatch_and_recreates_nothing(
    s3_store, s3_mock, status, code
):
    from ai.account.store import VersionMismatchError

    s3_mock.put_object.side_effect = _s3_client_error(status, code)

    with pytest.raises(VersionMismatchError):
        await s3_store.write_object_if_version('f.json', b'{}', 'old')
    assert s3_mock.put_object.call_count == 1, 'no second, unconditional put'


@pytest.fixture
def instant_retries(monkeypatch):
    """Tenacity's backoff without its waits."""

    async def instant_sleep(seconds):
        pass

    monkeypatch.setattr(asyncio, 'sleep', instant_sleep)


def _stored(data: bytes, etag: str = '"landed"') -> dict:
    """A get_object answer holding ``data``."""
    return {'Body': Mock(read=Mock(return_value=data)), 'ETag': etag}


@pytest.mark.asyncio
async def test_s3_a_412_to_a_retry_after_a_lost_answer_over_this_calls_own_bytes_is_its_write(
    s3_store, s3_mock, instant_retries
):
    """The first attempt landed but its answer was lost; the retry is refused over it: those exact bytes are the write."""
    s3_mock.put_object.side_effect = [ConnectionError('reset'), _s3_client_error(412, 'PreconditionFailed')]
    s3_mock.get_object.return_value = _stored(b'{"n": 2}')
    assert await s3_store.write_object_if_version('f.json', b'{"n": 2}', 'old') == 'landed'

    s3_mock.put_object.side_effect = [ConnectionError('reset'), _s3_client_error(412, 'PreconditionFailed')]
    assert await s3_store.write_bytes_if_absent('f.json', b'{"n": 2}') is True


@pytest.mark.asyncio
async def test_s3_a_412_to_a_first_attempt_is_a_mismatch_even_over_equal_bytes_and_other_bytes_after_a_retry_too(
    s3_store, s3_mock, instant_retries
):
    """No attempt failed in transit: equal bytes there are another writer's. After one did, only exact bytes count."""
    from ai.account.store import VersionMismatchError

    s3_mock.get_object.return_value = _stored(b'{"n": 2}')
    s3_mock.put_object.side_effect = _s3_client_error(412, 'PreconditionFailed')
    with pytest.raises(VersionMismatchError):
        await s3_store.write_object_if_version('f.json', b'{"n": 2}', 'old')
    assert await s3_store.write_bytes_if_absent('f.json', b'{"n": 2}') is False
    s3_mock.get_object.assert_not_called()

    s3_mock.get_object.return_value = _stored(b'{"n": 3}')
    s3_mock.put_object.side_effect = [ConnectionError('reset'), _s3_client_error(412, 'PreconditionFailed')]
    with pytest.raises(VersionMismatchError):
        await s3_store.write_object_if_version('f.json', b'{"n": 2}', 'old')


def _azure_file_store(azure_store):
    """A FileStore over the Azure store and its mocked SDK."""
    return FileStore(Store(azure_store), 'user-1', RequestContext.internal('test'))


@pytest.mark.asyncio
async def test_azure_two_creates_of_the_same_bytes_give_one_success_and_one_mismatch(azure_store, azure_mocks):
    """The blob already there holds equal bytes: the second create is still refused (a create-once claim)."""
    import json

    from ai.account.store import VersionMismatchError

    _, mock_blob = azure_mocks
    payload = json.dumps({'rev': 'same'}, indent=2).encode('utf-8')
    mock_blob.upload_blob.side_effect = [None, Exception('BlobAlreadyExists')]
    mock_blob.download_blob.return_value = SimpleNamespace(
        readall=lambda: payload, properties=SimpleNamespace(etag='"e1"')
    )
    fs = _azure_file_store(azure_store)

    assert (await fs.put_json_with_version('m.json', {'rev': 'same'}, if_version=None))[1] == 'e1'
    with pytest.raises(VersionMismatchError):
        await fs.put_json_with_version('m.json', {'rev': 'same'}, if_version=None)


@pytest.mark.asyncio
async def test_azure_a_stale_version_write_of_the_same_bytes_is_a_mismatch(azure_store, azure_mocks):
    import json

    from ai.account.store import VersionMismatchError

    _, mock_blob = azure_mocks
    payload = json.dumps({'n': 2}, indent=2).encode('utf-8')
    mock_blob.upload_blob.side_effect = Exception('ConditionNotMet')
    mock_blob.download_blob.return_value = SimpleNamespace(
        readall=lambda: payload, properties=SimpleNamespace(etag='"e2"')
    )

    with pytest.raises(VersionMismatchError):
        await _azure_file_store(azure_store).put_json('m.json', {'n': 2}, if_version='e1')


@pytest.mark.asyncio
async def test_s3_conditional_write_refused_for_another_reason_is_no_mismatch_whatever_its_text_says(s3_store, s3_mock):
    """Decided from S3's parsed status and code: a message that merely holds '404' or 'NotFound' is no missing key."""
    s3_mock.put_object.side_effect = _s3_client_error(403, 'AccessDenied', 'denied for key reports/404/NotFound.json')

    with pytest.raises(StorageError) as refused:
        await s3_store.write_object_if_version('f.json', b'{}', 'old')
    assert type(refused.value) is StorageError


# ---------------------------------------------------------------------------
# S3 — list_files
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_s3_list_files_strips_prefix(s3_store, s3_mock):
    """Keys returned by S3 have the bucket prefix stripped (so callers see relative paths)."""
    paginator = Mock()
    paginator.paginate.return_value = [
        {'Contents': [{'Key': 'p/a.txt'}, {'Key': 'p/sub/b.txt'}]},
    ]
    s3_mock.get_paginator.return_value = paginator

    result = await s3_store.list_files()
    assert sorted(result) == ['a.txt', 'sub/b.txt']


@pytest.mark.asyncio
async def test_s3_list_files_empty_when_no_contents(s3_store, s3_mock):
    """A response without 'Contents' yields an empty list, not an exception."""
    paginator = Mock()
    paginator.paginate.return_value = [{}]
    s3_mock.get_paginator.return_value = paginator

    assert await s3_store.list_files() == []


# ---------------------------------------------------------------------------
# S3 — open_read / read_chunk / close_read
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_s3_open_read_returns_size(s3_store, s3_mock):
    """open_read returns the context plus the file size from head_object."""
    s3_mock.head_object.return_value = {'ContentLength': 1024}
    handle = await s3_store.open_read('f.txt')
    assert handle['size'] == 1024
    assert handle['context']['key'] == 'p/f.txt'


@pytest.mark.asyncio
async def test_s3_open_read_raises_not_found(s3_store, s3_mock):
    """A NoSuchKey-class error from head_object becomes a StorageError."""

    class NotFound(Exception):
        """Stand-in for an S3 not-found error."""

    s3_mock.head_object.side_effect = NotFound('404')
    with pytest.raises(StorageNotFoundError, match='File not found'):
        await s3_store.open_read('missing.txt')


@pytest.mark.asyncio
async def test_s3_read_chunk_returns_bytes(s3_store, s3_mock):
    """read_chunk runs get_object with a Range header and returns the bytes."""
    body = Mock(read=Mock(return_value=b'partial'))
    s3_mock.get_object.return_value = {'Body': body}

    context = {'key': 'p/f.txt'}
    result = await s3_store.read_chunk('f.txt', context, offset=0, length=10)
    assert result == b'partial'
    range_header = s3_mock.get_object.call_args.kwargs['Range']
    assert range_header == 'bytes=0-9'


@pytest.mark.asyncio
async def test_s3_read_chunk_returns_empty_at_eof(s3_store, s3_mock):
    """An InvalidRange / 416 response returns an empty bytes object."""
    s3_mock.get_object.side_effect = Exception('InvalidRange')
    result = await s3_store.read_chunk('f.txt', {'key': 'p/f.txt'}, offset=999, length=10)
    assert result == b''


@pytest.mark.asyncio
@pytest.mark.parametrize('offset', [0, 4], ids=['first chunk', 'later chunk'])
async def test_s3_read_chunk_retries_a_transient_failure_as_read_bytes_does(s3_store, s3_mock, monkeypatch, offset):
    """A response body that times out is read again, at the same range, never surfaced as the store's error."""
    from tenacity import wait_none

    monkeypatch.setattr(S3Store.read_chunk.retry, 'wait', wait_none())
    body = Mock(read=Mock(side_effect=[TimeoutError('read timed out'), b'abcd']))
    s3_mock.get_object.return_value = {'Body': body}

    result = await s3_store.read_chunk('f.bin', {'key': 'p/f.bin'}, offset=offset, length=4)

    assert result == b'abcd'
    assert s3_mock.get_object.call_count == 2
    assert {c.kwargs['Range'] for c in s3_mock.get_object.call_args_list} == {f'bytes={offset}-{offset + 3}'}


@pytest.mark.asyncio
async def test_s3_read_chunk_still_fails_at_once_on_an_error_that_is_not_transient(s3_store, s3_mock):
    """Only a transient failure is retried: anything else is the store's error on the first attempt."""
    s3_mock.get_object.side_effect = Exception('AccessDenied')
    with pytest.raises(StorageError, match='Failed to read chunk'):
        await s3_store.read_chunk('f.bin', {'key': 'p/f.bin'}, offset=0, length=4)
    assert s3_mock.get_object.call_count == 1


@pytest.mark.asyncio
async def test_s3_close_read_is_noop(s3_store):
    """close_read on S3 is intentionally a no-op (returns None)."""
    assert await s3_store.close_read('f.txt', {'key': 'p/f.txt'}) is None


# ---------------------------------------------------------------------------
# S3 — open_write / write_chunk (small buffer) / close_write
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_s3_close_write_small_buffer_uses_put_object(s3_store, s3_mock):
    """Buffers smaller than 5 MB are uploaded via put_object (no multipart)."""
    handle = await s3_store.open_write('small.txt')
    context = handle['context']
    n = await s3_store.write_chunk('small.txt', context, b'tiny')
    assert n == 4

    await s3_store.close_write('small.txt', context)
    s3_mock.put_object.assert_called_once()
    assert s3_mock.create_multipart_upload.call_count == 0


# ---------------------------------------------------------------------------
# S3 / Azure — discard_write: an abandoned write commits nothing
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_s3_discard_before_a_multipart_started_calls_nothing(s3_store, s3_mock):
    """Below 5 MB the bytes are only in the buffer: dropping it is all, and nothing reaches S3."""
    context = (await s3_store.open_write('small.txt'))['context']
    await s3_store.write_chunk('small.txt', context, b'half')
    await s3_store.discard_write('small.txt', context)
    assert context['buffer'] == bytearray()
    for call in ('abort_multipart_upload', 'put_object', 'create_multipart_upload', 'complete_multipart_upload'):
        getattr(s3_mock, call).assert_not_called()


@pytest.mark.asyncio
async def test_s3_discard_after_a_multipart_started_aborts_it(s3_store, s3_mock):
    """Past 5 MB a multipart upload holds parts: the discard aborts it, and nothing completes or puts the object."""
    s3_mock.create_multipart_upload.return_value = {'UploadId': 'upload-1'}
    s3_mock.upload_part.return_value = {'ETag': '"part-1"'}
    context = (await s3_store.open_write('big.bin'))['context']
    await s3_store.write_chunk('big.bin', context, b'x' * (S3Store._S3_MIN_PART_SIZE + 10))
    assert context['upload_id'] == 'upload-1'

    await s3_store.discard_write('big.bin', context)
    s3_mock.abort_multipart_upload.assert_called_once_with(Bucket='b', Key=context['key'], UploadId='upload-1')
    s3_mock.complete_multipart_upload.assert_not_called()
    s3_mock.put_object.assert_not_called()
    assert context['buffer'] == bytearray() and context['upload_id'] is None


@pytest.mark.asyncio
async def test_azure_discard_commits_nothing(azure_store, azure_mocks):
    """Staged blocks are never committed (they expire on their own) and a small write is never uploaded."""
    _, mock_blob = azure_mocks
    context = (await azure_store.open_write('big.bin'))['context']
    await azure_store.write_chunk('big.bin', context, b'x' * (AzureBlobStore._AZURE_BLOCK_SIZE + 10))
    assert mock_blob.stage_block.call_count == 1

    await azure_store.discard_write('big.bin', context)
    mock_blob.commit_block_list.assert_not_called()
    mock_blob.upload_blob.assert_not_called()
    assert context['buffer'] == bytearray() and context['block_ids'] == []


# ---------------------------------------------------------------------------
# S3 / Azure — a teardown's discard and the node's own close never overlap
# ---------------------------------------------------------------------------


def _file_store_over(backend):
    """A Store over the faked backend, and an internal FileStore view of it."""
    store = Store(backend)
    return store, store._file_store(RequestContext.internal('test'), client_id='u')


def _park(mock_method):
    """Make a faked SDK call (run on a worker thread) wait for a release: returns (entered, release) thread events."""
    entered, release = threading.Event(), threading.Event()
    answer = mock_method.return_value

    def parked(*args, **kwargs):
        entered.set()
        release.wait(10)
        return answer

    mock_method.side_effect = parked
    return entered, release


async def _discard_during_close(store, fs, handle_id, entered, release):
    """The node's close parks in the SDK; the binding ends (a discarding teardown) meanwhile; then the SDK answers."""
    closing = asyncio.ensure_future(fs.close_write(handle_id))
    await asyncio.to_thread(entered.wait, 10)
    tearing = asyncio.ensure_future(store.close_all_handles(fs._ctx.conn_id, discard=True))
    await asyncio.sleep(0.05)
    assert not tearing.done()
    release.set()
    await closing
    await tearing


@pytest.mark.asyncio
@pytest.mark.full
async def test_azure_a_discard_during_a_commit_never_strips_its_blocks(azure_store, azure_mocks):
    """The commit began first: the discard waits, and the block list committed names every block, never the last alone."""
    _, mock_blob = azure_mocks
    store, fs = _file_store_over(azure_store)
    handle_id = await fs.open_write('big.bin')
    await fs.write_chunk(handle_id, b'x' * (AzureBlobStore._AZURE_BLOCK_SIZE + 10))
    entered, release = _park(mock_blob.commit_block_list)

    await _discard_during_close(store, fs, handle_id, entered, release)
    (committed,), _ = mock_blob.commit_block_list.call_args
    assert len(committed) == 2 and mock_blob.stage_block.call_count == 2
    assert not store._shared_handles and not store._shared_write_locks


@pytest.mark.asyncio
@pytest.mark.full
async def test_s3_a_discard_during_a_commit_never_aborts_it(s3_store, s3_mock):
    """The multipart's completion began first: the discard waits, and no abort races the completion."""
    s3_mock.create_multipart_upload.return_value = {'UploadId': 'upload-1'}
    s3_mock.upload_part.return_value = {'ETag': '"part"'}
    store, fs = _file_store_over(s3_store)
    handle_id = await fs.open_write('big.bin')
    await fs.write_chunk(handle_id, b'x' * (S3Store._S3_MIN_PART_SIZE + 10))
    entered, release = _park(s3_mock.complete_multipart_upload)

    await _discard_during_close(store, fs, handle_id, entered, release)
    s3_mock.complete_multipart_upload.assert_called_once()
    assert len(s3_mock.complete_multipart_upload.call_args.kwargs['MultipartUpload']['Parts']) == 2
    s3_mock.abort_multipart_upload.assert_not_called()
    assert not store._shared_handles and not store._shared_write_locks


@pytest.mark.asyncio
@pytest.mark.full
async def test_s3_a_close_during_a_discard_is_refused_and_completes_nothing(s3_store, s3_mock):
    """The abort began first: the node's close waits, then is refused, and the upload is never completed."""
    s3_mock.create_multipart_upload.return_value = {'UploadId': 'upload-1'}
    s3_mock.upload_part.return_value = {'ETag': '"part"'}
    store, fs = _file_store_over(s3_store)
    handle_id = await fs.open_write('big.bin')
    await fs.write_chunk(handle_id, b'x' * (S3Store._S3_MIN_PART_SIZE + 10))
    entered, release = _park(s3_mock.abort_multipart_upload)

    tearing = asyncio.ensure_future(store.close_all_handles(fs._ctx.conn_id, discard=True))
    await asyncio.to_thread(entered.wait, 10)
    closing = asyncio.ensure_future(fs.close_write(handle_id))
    await asyncio.sleep(0.05)
    assert not closing.done()
    release.set()
    await tearing
    with pytest.raises(StorageError, match='Handle already closed'):
        await closing
    s3_mock.complete_multipart_upload.assert_not_called()
    s3_mock.put_object.assert_not_called()


# ---------------------------------------------------------------------------
# S3 — get_file_info
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_s3_get_file_info_returns_size_and_modified(s3_store, s3_mock):
    """get_file_info returns size + modified timestamp from head_object."""
    s3_mock.head_object.return_value = {
        'ContentLength': 42,
        'LastModified': datetime(2026, 1, 1, tzinfo=timezone.utc),
    }
    info = await s3_store.get_file_info('f.txt')
    assert info['size'] == 42
    assert info['modified'] == datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()


# ---------------------------------------------------------------------------
# S3 — _is_no_such_key_error (pure logic)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    'exc, expected',
    [
        (Exception('NoSuchKey'), True),
        (Exception('NotFound'), True),
        (Exception('404 error'), True),
        (Exception('unrelated'), False),
    ],
)
def test_s3_is_no_such_key_error(exc, expected):
    """The class-static helper recognises every documented "missing" signal."""
    assert S3Store._is_no_such_key_error(exc) is expected


def test_s3_is_no_such_key_error_recognises_class_name():
    """A class named ``NoSuchKey`` is recognised regardless of message text."""

    class NoSuchKey(Exception):
        """Exception type whose name alone identifies the missing-key case."""

    assert S3Store._is_no_such_key_error(NoSuchKey('whatever')) is True


# ---------------------------------------------------------------------------
# Azure — read_file_with_metadata
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_azure_write_object_uploads_the_bytes_unchanged(azure_store, azure_mocks):
    """Bytes from 0x80 up are uploaded as they are, never re-encoded as UTF-8 text."""
    _, mock_blob = azure_mocks
    await azure_store.write_object('seg/0.jsonl', b'\xff\x00\x80ok')
    mock_blob.upload_blob.assert_called_once_with(b'\xff\x00\x80ok', overwrite=True)


@pytest.mark.asyncio
async def test_azure_write_object_retries_the_sdks_transport_errors(azure_store, azure_mocks, monkeypatch):
    """The SDK's ServiceRequestError derives from neither ConnectionError nor TimeoutError: it is retried all the same; another error is the store's, at once."""
    import types

    from tenacity import wait_none

    class ServiceRequestError(Exception):
        """The request never reached the service."""

    class ServiceResponseError(Exception):
        """No answer came back."""

    exceptions = types.ModuleType('azure.core.exceptions')
    exceptions.ServiceRequestError = ServiceRequestError
    exceptions.ServiceResponseError = ServiceResponseError
    monkeypatch.setitem(sys.modules, 'azure.core.exceptions', exceptions)
    monkeypatch.setattr(AzureBlobStore.write_object.retry, 'wait', wait_none())
    _, mock_blob = azure_mocks

    mock_blob.upload_blob.side_effect = [ServiceRequestError('no route'), ServiceResponseError('reset'), None]
    await azure_store.write_object('seg/0.jsonl', b'ok')
    assert mock_blob.upload_blob.call_count == 3

    mock_blob.upload_blob.reset_mock()
    mock_blob.upload_blob.side_effect = ValueError('the blob name is not valid')
    with pytest.raises(StorageError):
        await azure_store.write_object('seg/0.jsonl', b'ok')
    assert mock_blob.upload_blob.call_count == 1


def _fail_once(sdk_method, error: Exception, value) -> None:
    """Make a faked SDK call raise ``error`` on its first call and return ``value`` after."""
    calls = []

    def answer(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise error
        return value

    sdk_method.side_effect = answer


#: Each retried AzureBlobStore method, the SDK call it makes first (on the blob or the container client),
#: what that call answers when it succeeds, and the method's arguments.
_RETRIED = [
    ('write_object', 'blob', 'upload_blob', None, ('a.bin', b'x')),
    ('write_file', 'blob', 'upload_blob', None, ('a.txt', 'x')),
    ('read_file', 'blob', 'download_blob', SimpleNamespace(readall=lambda: b'x'), ('a.txt',)),
    (
        'read_chunk',
        'blob',
        'download_blob',
        SimpleNamespace(readall=lambda: b'x'),
        ('a.bin', {'blob_name': 'p/a.bin'}, 4, 4),
    ),
    (
        'read_file_with_metadata',
        'blob',
        'download_blob',
        SimpleNamespace(readall=lambda: b'x', properties=SimpleNamespace(etag='"e"')),
        ('a.txt',),
    ),
    ('write_file_atomic', 'blob', 'upload_blob', None, ('a.txt', 'x', '1')),
    ('write_bytes_if_absent', 'blob', 'upload_blob', None, ('a.bin', b'x')),
    ('write_object_if_version', 'blob', 'upload_blob', {'etag': '"e2"'}, ('a.json', b'{}', 'e')),
    ('delete_file', 'blob', 'delete_blob', None, ('a.txt',)),
    ('move_file', 'blob', 'start_copy_from_url', {'copy_status': 'success'}, ('a.txt', 'b.txt')),
    ('list_files', 'container', 'list_blobs', [], ('',)),
    ('list_entries', 'container', 'list_blobs', [], ('',)),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(('method', 'client', 'call', 'value', 'args'), _RETRIED, ids=[r[0] for r in _RETRIED])
async def test_every_retried_azure_method_retries_the_sdks_transport_error(
    azure_store, azure_mocks, monkeypatch, method, client, call, value, args
):
    """A ServiceRequestError (it derives from neither ConnectionError nor TimeoutError) is retried, never the store's error."""
    import types

    from tenacity import wait_none

    class ServiceRequestError(Exception):
        """The request never reached the service."""

    class ServiceResponseError(Exception):
        """No answer came back."""

    exceptions = types.ModuleType('azure.core.exceptions')
    exceptions.ServiceRequestError = ServiceRequestError
    exceptions.ServiceResponseError = ServiceResponseError
    monkeypatch.setitem(sys.modules, 'azure.core.exceptions', exceptions)
    monkeypatch.setattr(getattr(AzureBlobStore, method).retry, 'wait', wait_none())
    mock_service, mock_blob = azure_mocks
    container = mock_service.get_container_client.return_value
    container.list_blobs.return_value = []
    container.walk_blobs.return_value = []
    target = mock_blob if client == 'blob' else container
    _fail_once(getattr(target, call), ServiceRequestError('no route'), value)

    await getattr(azure_store, method)(*args)

    assert getattr(target, call).call_count == 2, f'{method} did not retry {call} after the transport error'


@pytest.mark.asyncio
async def test_azure_write_object_reads_back_through_the_handle_api_byte_for_byte(azure_store, azure_mocks):
    """Every byte value 0x00-0xFF written by write_object comes back unchanged from open_read + read_chunk (the run log's segment read)."""
    _, mock_blob = azure_mocks
    stored = {}
    mock_blob.upload_blob.side_effect = lambda data, overwrite=True: stored.update(blob=bytes(data))
    mock_blob.get_blob_properties.side_effect = lambda: Mock(size=len(stored['blob']))
    mock_blob.download_blob.side_effect = lambda offset=0, length=None: Mock(
        readall=Mock(return_value=stored['blob'][offset : offset + length if length is not None else None])
    )
    payload = bytes(range(256)) * 2
    await azure_store.write_object('seg/0.jsonl', payload)
    opened = await azure_store.open_read('seg/0.jsonl')
    assert opened['size'] == len(payload)
    read = b''
    while len(read) < opened['size']:
        read += await azure_store.read_chunk('seg/0.jsonl', opened['context'], len(read), 100)
    assert read == payload


@pytest.mark.asyncio
async def test_azure_write_bytes_still_pairs_with_read_bytes(azure_store, azure_mocks):
    """write_bytes is left as it was: what it stored is read back whole by read_bytes, so data already stored that way still reads."""
    _, mock_blob = azure_mocks
    stored = {}
    mock_blob.upload_blob.side_effect = lambda data, overwrite=True: stored.update(blob=data)
    mock_blob.download_blob.side_effect = lambda: Mock(readall=Mock(return_value=stored['blob']))
    payload = bytes(range(256))
    await azure_store.write_bytes('dist/app.bin', payload)
    assert await azure_store.read_bytes('dist/app.bin') == payload


@pytest.mark.asyncio
async def test_s3_write_bytes_round_trips_every_byte_value(s3_store, s3_mock):
    """S3's own write_bytes stores the bytes as given, and its own read_bytes returns them byte-identical."""
    stored = {}
    s3_mock.put_object.side_effect = lambda Bucket, Key, Body: stored.update({Key: bytes(Body)})
    s3_mock.get_object.side_effect = lambda Bucket, Key: {'Body': Mock(read=Mock(return_value=stored[Key]))}
    payload = bytes(range(256))
    await s3_store.write_bytes('dist/app.bin', payload)
    assert stored == {'p/dist/app.bin': payload}
    assert await s3_store.read_bytes('dist/app.bin') == payload


@pytest.mark.asyncio
async def test_azure_read_file_with_metadata_returns_the_etag_of_the_download_itself(azure_store, azure_mocks):
    """Content and ETag come from ONE download: a second lookup could pair old content with a newer ETag."""
    _, mock_blob = azure_mocks
    mock_blob.download_blob.return_value = SimpleNamespace(
        readall=lambda: b'hello', properties=SimpleNamespace(etag='"az-etag"')
    )
    mock_blob.get_blob_properties.side_effect = AssertionError('a second request for the version')

    content, etag = await azure_store.read_file_with_metadata('f.txt')
    assert content == 'hello'
    assert etag == 'az-etag'


# ---------------------------------------------------------------------------
# Azure — list_files
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_azure_list_files_strips_prefix(azure_store, azure_mocks):
    """list_blobs yields blob names; the prefix should be stripped on output."""
    mock_service, _ = azure_mocks
    mock_container = Mock()
    mock_service.get_container_client.return_value = mock_container

    blob_a = Mock()
    blob_a.name = 'p/a.txt'
    blob_b = Mock()
    blob_b.name = 'p/sub/b.txt'
    mock_container.list_blobs.return_value = [blob_a, blob_b]

    result = await azure_store.list_files()
    assert sorted(result) == ['a.txt', 'sub/b.txt']


# ---------------------------------------------------------------------------
# Azure — open_read / close_read
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_azure_open_read_returns_size(azure_store, azure_mocks):
    """open_read returns the blob size from blob.get_blob_properties()."""
    _, mock_blob = azure_mocks
    props = Mock()
    props.size = 2048
    mock_blob.get_blob_properties.return_value = props

    handle = await azure_store.open_read('f.txt')
    assert handle['size'] == 2048


@pytest.mark.asyncio
async def test_azure_close_read_is_noop(azure_store):
    """close_read on Azure is intentionally a no-op."""
    assert await azure_store.close_read('f.txt', {}) is None


# ---------------------------------------------------------------------------
# Azure — get_file_info
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_azure_get_file_info_returns_size_and_modified(azure_store, azure_mocks):
    """get_file_info reads size + last_modified from blob.get_blob_properties()."""
    _, mock_blob = azure_mocks
    props = Mock()
    props.size = 99
    props.last_modified = datetime(2026, 2, 1, tzinfo=timezone.utc)
    mock_blob.get_blob_properties.return_value = props

    info = await azure_store.get_file_info('f.txt')
    assert info['size'] == 99
    assert info['modified'] == datetime(2026, 2, 1, tzinfo=timezone.utc).timestamp()


# ---------------------------------------------------------------------------
# Azure — a committed atomic write is never retried into a conflict, and an exhausted retry is the store's error
# ---------------------------------------------------------------------------


@pytest.fixture
def service_request_error(monkeypatch):
    """The Azure SDK's transport error (it derives from neither ConnectionError nor TimeoutError), installed."""
    import types

    class ServiceRequestError(Exception):
        """The request never reached the service."""

    class ServiceResponseError(Exception):
        """No answer came back."""

    exceptions = types.ModuleType('azure.core.exceptions')
    exceptions.ServiceRequestError = ServiceRequestError
    exceptions.ServiceResponseError = ServiceResponseError
    monkeypatch.setitem(sys.modules, 'azure.core.exceptions', exceptions)
    return ServiceRequestError


@pytest.fixture
def no_wait(monkeypatch):
    """Every retried AzureBlobStore method retries at once."""
    from tenacity import wait_none

    for method, *_ in _RETRIED:
        monkeypatch.setattr(getattr(AzureBlobStore, method).retry, 'wait', wait_none())


@pytest.mark.asyncio
async def test_azure_atomic_write_takes_its_new_version_from_the_uploads_answer(azure_store, azure_mocks):
    """No lookup follows the commit, so nothing after it can fail and be retried with the old version."""
    _, mock_blob = azure_mocks
    mock_blob.upload_blob.return_value = {'etag': '"v2"'}
    mock_blob.get_blob_properties.side_effect = AssertionError('looked up after the commit')

    assert await azure_store.write_file_atomic('meta.json', '{"n": 2}', expected_version='v1') == 'v2'


@pytest.mark.asyncio
async def test_azure_atomic_write_retries_a_request_that_never_reached_the_service_into_a_plain_conflict(
    azure_store, azure_mocks, service_request_error, no_wait
):
    from ai.account.store import VersionMismatchError

    _, mock_blob = azure_mocks
    mock_blob.upload_blob.side_effect = [service_request_error('no route'), Exception('ConditionNotMet')]

    with pytest.raises(VersionMismatchError):
        await azure_store.write_file_atomic('meta.json', '{"nextVersion": 3}', expected_version='v1')
    assert mock_blob.upload_blob.call_count == 2


@pytest.mark.asyncio
async def test_azure_atomic_write_refused_over_another_writers_equal_bytes_is_still_a_conflict(
    azure_store, azure_mocks
):
    """Nothing is replayed after a possible commit, so a refused condition is another writer's version, whatever it holds."""
    from ai.account.store import VersionMismatchError

    _, mock_blob = azure_mocks
    mock_blob.upload_blob.side_effect = Exception('ConditionNotMet')
    mock_blob.download_blob.return_value = SimpleNamespace(
        readall=lambda: b'{}', properties=SimpleNamespace(etag='"v2"')
    )

    with pytest.raises(VersionMismatchError):
        await azure_store.write_file_atomic('meta.json', '{}', expected_version='v1')
    mock_blob.download_blob.assert_not_called()


@pytest.mark.asyncio
async def test_azure_atomic_write_whose_version_lookup_fails_is_not_retried(
    azure_store, azure_mocks, service_request_error, no_wait
):
    """An upload answer without an ETag falls back to a lookup; its failure is the store's error, never a second upload."""
    _, mock_blob = azure_mocks
    mock_blob.upload_blob.return_value = None
    mock_blob.get_blob_properties.side_effect = service_request_error('no route')

    with pytest.raises(StorageError, match='new version could not be read'):
        await azure_store.write_file_atomic('meta.json', '{}', expected_version='v1')
    assert mock_blob.upload_blob.call_count == 1


#: The retried methods that are not idempotent: retried only on the SDK's never-sent error (test_azure_*_lost_*)
_NOT_IDEMPOTENT = frozenset(
    {'write_file_atomic', 'write_bytes_if_absent', 'write_object_if_version', 'delete_file', 'move_file'}
)

#: Each retried method with each transport error it retries
_EXHAUSTED = [
    pytest.param(*retried, kind, id=f'{retried[0]}-{kind}')
    for retried in _RETRIED
    for kind in ('sdk', 'connection', 'timeout')
    if retried[0] not in _NOT_IDEMPOTENT or kind == 'sdk'
]


@pytest.mark.asyncio
@pytest.mark.parametrize(('method', 'client', 'call', 'value', 'args', 'kind'), _EXHAUSTED)
async def test_every_retried_azure_method_raises_the_stores_error_when_its_retries_run_out(
    azure_store, azure_mocks, service_request_error, no_wait, method, client, call, value, args, kind
):
    """FileStore.rmdir and rename carry on past a StorageError only: an exhausted transport error must be one."""
    from ai.account.store import STORE_MAX_RETRY_ATTEMPTS

    error = {'sdk': service_request_error, 'connection': ConnectionError, 'timeout': TimeoutError}[kind]
    mock_service, mock_blob = azure_mocks
    container = mock_service.get_container_client.return_value
    container.list_blobs.return_value = []
    container.walk_blobs.return_value = []
    target = mock_blob if client == 'blob' else container
    getattr(target, call).side_effect = error('no route')

    with pytest.raises(StorageError, match=f'Azure {method} failed after {STORE_MAX_RETRY_ATTEMPTS} attempts'):
        await getattr(azure_store, method)(*args)
    assert getattr(target, call).call_count == STORE_MAX_RETRY_ATTEMPTS


@pytest.fixture
def service_response_error(service_request_error):
    """The Azure SDK's no-answer error, installed with the never-sent one."""
    return sys.modules['azure.core.exceptions'].ServiceResponseError


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['response', 'connection', 'timeout'])
async def test_azure_create_if_absent_whose_answer_may_be_lost_is_an_unknown_outcome(
    azure_store, azure_mocks, service_response_error, no_wait, kind
):
    """The create may have been stored: never retried into BlobAlreadyExists, which would answer False for this call's own blob."""
    error = {'response': service_response_error, 'connection': ConnectionError, 'timeout': TimeoutError}[kind]
    _, mock_blob = azure_mocks
    mock_blob.upload_blob.side_effect = [error('reset after the write'), Exception('BlobAlreadyExists')]

    with pytest.raises(StorageError, match='the outcome is unknown'):
        await azure_store.write_bytes_if_absent('claim.json', b'{}')
    assert mock_blob.upload_blob.call_count == 1


@pytest.mark.asyncio
async def test_azure_create_if_absent_retries_a_request_that_never_reached_the_service(
    azure_store, azure_mocks, service_request_error, no_wait
):
    _, mock_blob = azure_mocks
    mock_blob.upload_blob.side_effect = [service_request_error('no route'), None]

    assert await azure_store.write_bytes_if_absent('claim.json', b'{}') is True
    assert mock_blob.upload_blob.call_count == 2


@pytest.mark.asyncio
async def test_azure_create_if_absent_of_a_blob_already_there_is_false(azure_store, azure_mocks):
    _, mock_blob = azure_mocks
    mock_blob.upload_blob.side_effect = Exception('BlobAlreadyExists')

    assert await azure_store.write_bytes_if_absent('claim.json', b'{}') is False


#: Each non-idempotent method, the request after which the service may have acted, and the method's arguments
_LOST = [
    ('write_file_atomic', 'upload_blob', ('meta.json', '{}', 'v1')),
    ('write_bytes_if_absent', 'upload_blob', ('claim.json', b'{}')),
    ('write_object_if_version', 'upload_blob', ('manifest.json', b'{}', 'v1')),
    ('delete_file', 'delete_blob', ('a.txt',)),
    ('move_file', 'start_copy_from_url', ('a.txt', 'b.txt')),
    ('move_file', 'delete_blob', ('a.txt', 'b.txt')),
]


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['response', 'connection', 'timeout'])
@pytest.mark.parametrize(('method', 'call', 'args'), _LOST, ids=[f'{m}-{c}' for m, c, _ in _LOST])
async def test_a_lost_answer_to_a_non_idempotent_azure_request_is_never_replayed(
    azure_store, azure_mocks, service_response_error, no_wait, method, call, args, kind
):
    """CodeRabbit round 3 on #3785: a replay could delete, overwrite or copy what another writer put there meanwhile."""
    error = {'response': service_response_error, 'connection': ConnectionError, 'timeout': TimeoutError}[kind]
    _, mock_blob = azure_mocks
    mock_blob.start_copy_from_url.return_value = {'copy_status': 'success'}
    mock_blob.exists.return_value = True  # a blob is at the path: a delete cannot be settled by looking
    getattr(mock_blob, call).side_effect = error('reset after the request')

    with pytest.raises(StorageError, match='the outcome is unknown'):
        await getattr(azure_store, method)(*args)
    assert getattr(mock_blob, call).call_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['response', 'connection', 'timeout'])
async def test_a_delete_whose_answer_was_lost_is_done_when_the_path_is_absent(
    azure_store, azure_mocks, service_response_error, no_wait, kind
):
    """An unknown outcome on a path that is now absent is the delete done: delete_file returns None, as any delete."""
    error = {'response': service_response_error, 'connection': ConnectionError, 'timeout': TimeoutError}[kind]
    _, mock_blob = azure_mocks
    mock_blob.delete_blob.side_effect = error('reset after the delete')
    mock_blob.exists.return_value = False

    assert await azure_store.delete_file('a.txt') is None
    assert mock_blob.delete_blob.call_count == 1


@pytest.mark.asyncio
async def test_a_delete_whose_path_cannot_be_looked_at_after_a_lost_answer_is_an_unknown_outcome(
    azure_store, azure_mocks, service_response_error, no_wait
):
    _, mock_blob = azure_mocks
    mock_blob.delete_blob.side_effect = service_response_error('reset')
    mock_blob.exists.side_effect = service_response_error('reset again')

    with pytest.raises(StorageError, match='the outcome is unknown'):
        await azure_store.delete_file('a.txt')


#: Each non-idempotent method, its mutating SDK calls, and its arguments
_MUTATING = [
    ('write_file_atomic', ('upload_blob',), ('meta.json', '{}', 'v1')),
    ('write_bytes_if_absent', ('upload_blob',), ('claim.json', b'{}')),
    ('write_object_if_version', ('upload_blob',), ('manifest.json', b'{}', 'v1')),
    ('delete_file', ('delete_blob',), ('a.txt',)),
    ('move_file', ('start_copy_from_url', 'delete_blob'), ('a.txt', 'b.txt')),
]


@pytest.mark.asyncio
@pytest.mark.parametrize(('method', 'calls', 'args'), _MUTATING, ids=[m for m, _, _ in _MUTATING])
async def test_every_mutating_request_of_a_non_idempotent_method_turns_the_sdks_own_retries_off(
    azure_store, azure_mocks, method, calls, args
):
    """CodeRabbit round 4 on #3785: the SDK resends a request after a lost answer or a 5xx, beneath _retried."""
    _, mock_blob = azure_mocks
    mock_blob.upload_blob.return_value = {'etag': '"v2"'}
    mock_blob.start_copy_from_url.return_value = {'copy_status': 'success'}

    await getattr(azure_store, method)(*args)

    for call in calls:
        assert getattr(mock_blob, call).call_args.kwargs.get('retry_total') == 0, call


@pytest.mark.asyncio
async def test_an_idempotent_write_keeps_the_sdks_own_retries(azure_store, azure_mocks):
    _, mock_blob = azure_mocks

    await azure_store.write_object('seg/0.jsonl', b'ok')

    assert 'retry_total' not in mock_blob.upload_blob.call_args.kwargs


# ---------------------------------------------------------------------------
# Azure — conditions as the SDK's enum; a move never runs its copy twice (CodeRabbit round 5 on #3785)
# ---------------------------------------------------------------------------


def _moving(mock_blob, *, delete_side_effect):
    """A source at ETag "v1" whose copy succeeds; its delete answers ``delete_side_effect``."""
    mock_blob.get_blob_properties.return_value = SimpleNamespace(etag='"v1"')
    mock_blob.start_copy_from_url.return_value = {'copy_status': 'success'}
    mock_blob.delete_blob.side_effect = delete_side_effect


@pytest.fixture
def no_wait_source_delete(monkeypatch):
    """The source delete's own retry retries at once."""
    from tenacity import wait_none

    monkeypatch.setattr(AzureBlobStore._delete_source_at.retry, 'wait', wait_none())


@pytest.mark.asyncio
async def test_a_source_delete_that_never_left_is_retried_alone_and_the_copy_is_sent_once(
    azure_store, azure_mocks, service_request_error, no_wait, no_wait_source_delete
):
    _, mock_blob = azure_mocks
    _moving(mock_blob, delete_side_effect=[service_request_error('no route'), None])

    await azure_store.move_file('a.txt', 'b.txt')

    assert mock_blob.start_copy_from_url.call_count == 1
    assert mock_blob.delete_blob.call_count == 2


@pytest.mark.asyncio
async def test_a_source_delete_that_never_leaves_names_the_written_destination_and_the_remaining_source(
    azure_store, azure_mocks, service_request_error, no_wait, no_wait_source_delete
):
    from ai.account.store import STORE_MAX_RETRY_ATTEMPTS

    _, mock_blob = azure_mocks
    _moving(mock_blob, delete_side_effect=service_request_error('no route'))

    with pytest.raises(StorageError, match='the destination is written and the source remains'):
        await azure_store.move_file('a.txt', 'b.txt')
    assert mock_blob.start_copy_from_url.call_count == 1
    assert mock_blob.delete_blob.call_count == STORE_MAX_RETRY_ATTEMPTS


@pytest.mark.asyncio
async def test_a_source_replaced_during_the_move_is_neither_copied_nor_deleted(
    azure_store, azure_mocks, service_request_error, no_wait, no_wait_source_delete
):
    """The delete is conditioned on the ETag copied: a replacement answers 412 and is left in place."""
    core = sys.modules['azure.core']
    _, mock_blob = azure_mocks
    _moving(mock_blob, delete_side_effect=[service_request_error('no route'), Exception('ConditionNotMet')])

    with pytest.raises(StorageError, match='replaced during the move and was left in place'):
        await azure_store.move_file('a.txt', 'b.txt')

    assert mock_blob.start_copy_from_url.call_count == 1
    copy = mock_blob.start_copy_from_url.call_args.kwargs
    assert copy['source_etag'] == '"v1"' and copy['source_match_condition'] == core.MatchConditions.IfNotModified
    for call in mock_blob.delete_blob.call_args_list:
        assert call.kwargs['etag'] == '"v1"' and call.kwargs['match_condition'] == core.MatchConditions.IfNotModified


@pytest.mark.asyncio
async def test_a_versioned_write_and_a_versioned_delete_pass_the_sdks_enum(azure_store, azure_mocks):
    core = sys.modules['azure.core']
    _, mock_blob = azure_mocks
    mock_blob.upload_blob.return_value = {'etag': '"v2"'}
    mock_blob.get_blob_properties.return_value = SimpleNamespace(etag='"v1"')

    await azure_store.write_file_atomic('meta.json', '{}', expected_version='v1')
    await azure_store.delete_file('meta.json', expected_version='v1')

    assert mock_blob.upload_blob.call_args.kwargs['match_condition'] == core.MatchConditions.IfNotModified
    assert mock_blob.delete_blob.call_args.kwargs['match_condition'] == core.MatchConditions.IfNotModified

    await azure_store.write_object_if_version('manifest.json', b'{"n": 2}', 'v1')
    upload = mock_blob.upload_blob.call_args
    assert upload.kwargs['etag'] == 'v1'
    assert upload.kwargs['match_condition'] == core.MatchConditions.IfNotModified
    assert upload.args == (b'{"n": 2}',) and upload.kwargs['overwrite'] is True, 'the bytes as given'


@pytest.mark.asyncio
async def test_azure_conditional_write_answers_the_uploads_etag(azure_store, azure_mocks):
    _, mock_blob = azure_mocks
    mock_blob.upload_blob.return_value = {'etag': '"v2"'}
    mock_blob.get_blob_properties.side_effect = AssertionError('looked up after the commit')

    assert await azure_store.write_object_if_version('manifest.json', b'{}', 'v1') == 'v2'


@pytest.mark.asyncio
@pytest.mark.parametrize('answer', ['ConditionNotMet', 'BlobNotFound'])
async def test_azure_conditional_write_over_another_etag_or_no_blob_is_a_mismatch(azure_store, azure_mocks, answer):
    """Unlike write_file_atomic's callers, an absent blob is refused too: nothing is recreated."""
    from ai.account.store import VersionMismatchError

    _, mock_blob = azure_mocks
    mock_blob.upload_blob.side_effect = Exception(answer)

    with pytest.raises(VersionMismatchError):
        await azure_store.write_object_if_version('manifest.json', b'{}', 'v1')
    assert mock_blob.upload_blob.call_count == 1


def _mocked_azure_modules():
    """The azure entries of sys.modules that are not real modules: what a test left behind in place of the SDK."""
    return sorted(
        name
        for name, module in list(sys.modules.items())
        if (name == 'azure' or name.startswith('azure.')) and not isinstance(module, types.ModuleType)
    )


@pytest.fixture
def real_conditions(monkeypatch):
    """The installed SDK's own header builders, beside a blob client that never dials (azure.core stays real).

    It takes the real modules explicitly: a mock another test left in sys.modules fails this test loudly, naming
    the entry, instead of reaching the real builder as a mock condition.
    """
    leaked = _mocked_azure_modules()
    if leaked:
        pytest.fail(f'a mock stands in sys.modules for {leaked}: a test patched the azure SDK and did not restore it')
    core = pytest.importorskip('azure.core')
    serialize = pytest.importorskip('azure.storage.blob._serialize')
    assert serialize.MatchConditions is core.MatchConditions, 'the builder compares against the installed enum'
    mock_storage = MagicMock()
    monkeypatch.setitem(sys.modules, 'azure.storage.blob', mock_storage)
    mock_service, mock_blob = Mock(), Mock()
    mock_service.get_blob_client.return_value = mock_blob
    mock_storage.BlobServiceClient.from_connection_string.return_value = mock_service
    store = AzureBlobStore('azureblob://c/p', '{"connection_string":"DefaultEndpointsProtocol=https;AccountName=test"}')
    return serialize, store, mock_blob


@pytest.mark.asyncio
async def test_the_conditions_the_store_passes_build_real_if_match_headers(real_conditions):
    """Driven through the SDK's real builders, so a mock that ignores the value can never hide a wrong condition."""
    serialize, store, mock_blob = real_conditions
    mock_blob.upload_blob.return_value = {'etag': '"v2"'}
    mock_blob.get_blob_properties.return_value = SimpleNamespace(etag='"v1"')
    mock_blob.start_copy_from_url.return_value = {'copy_status': 'success'}

    # The store's versions are ETags without their quotes, as it returns them
    await store.write_file_atomic('meta.json', '{}', expected_version='v1')
    upload = mock_blob.upload_blob.call_args.kwargs
    assert serialize.get_modify_conditions(dict(upload)).if_match == 'v1'

    await store.delete_file('meta.json', expected_version='v1')
    delete = mock_blob.delete_blob.call_args.kwargs
    assert serialize.get_modify_conditions(dict(delete)).if_match == 'v1'

    # The conditional JSON write (FileStore.put_json with if_version) is its own upload path
    await store.write_object_if_version('manifest.json', b'{}', 'v1')
    conditional = mock_blob.upload_blob.call_args.kwargs
    assert serialize.get_modify_conditions(dict(conditional)).if_match == 'v1'

    await store.move_file('a.txt', 'b.txt')
    copy = mock_blob.start_copy_from_url.call_args.kwargs
    assert serialize.get_source_conditions(dict(copy)).source_if_match == '"v1"'
    assert serialize.get_modify_conditions(dict(mock_blob.delete_blob.call_args.kwargs)).if_match == '"v1"'

    with pytest.raises(TypeError, match='Invalid match condition'):
        serialize.get_modify_conditions({'etag': '"v1"', 'match_condition': 'IfMatch'})
