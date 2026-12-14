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
(the sentence names the limit), and that the probe makes one read-only request
and nothing else. Last, the server's refusal sentences, with no credential in
them.
"""

from __future__ import annotations

import asyncio
import logging
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError, NoCredentialsError

from ai.account import store as store_module
from ai.account.store import PROBE_TIMEOUT_SECONDS, Store, StorageError, StoreUnavailable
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
    boto.client_obj.list_objects_v2.side_effect = _client_error(code, 'Not Found')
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
    boto.client_obj.list_objects_v2.side_effect = error
    with pytest.raises(StoreUnavailable) as exc:
        _probe(S3Store('s3://bucket-x', None))
    assert exc.value.missing is False
    assert exc.value.reason.startswith(reason)


def test_s3_probe_is_one_listing_of_the_stores_own_prefix_on_a_client_with_short_timeouts_and_one_attempt(boto):
    """
    Read-only: one ListObjectsV2 of at most one key, under the store's own prefix, as the store's listings ask.

    An identity whose listing is limited to that prefix (an ``s3:prefix`` condition) is asked nothing wider; no
    HeadBucket, which carries no prefix. Nothing is created or written; the client is the probe's own.
    """
    _probe(S3Store('s3://bucket-x/tenant', None))
    boto.client_obj.list_objects_v2.assert_called_once_with(Bucket='bucket-x', Prefix='tenant', MaxKeys=1)
    for name in ('head_bucket', 'create_bucket', 'put_object', 'list_buckets', 'delete_object'):
        assert not getattr(boto.client_obj, name).called, name
    config = boto.module.client.call_args.kwargs['config']
    assert (config.connect_timeout, config.read_timeout) == (5, 5)
    assert config.retries == {'mode': 'standard', 'total_max_attempts': 1}


def test_s3_probe_of_a_store_with_no_prefix_lists_the_bucket_itself(boto):
    _probe(S3Store('s3://bucket-x', None))
    boto.client_obj.list_objects_v2.assert_called_once_with(Bucket='bucket-x', MaxKeys=1)


def test_s3_probe_starts_with_one_warning_when_the_identity_may_not_list_the_bucket(boto, caplog):
    """
    AccessDenied: the bucket answered, so it exists, and the server starts.

    An identity with object permissions only may not list; refusing the start would stop a server that works
    today. One warning names the store and says why.
    """
    boto.client_obj.list_objects_v2.side_effect = _client_error('AccessDenied', 'Access Denied')
    with caplog.at_level(logging.WARNING, logger=s3_module.__name__):
        assert _probe(S3Store('s3://bucket-x/tenant', None)) is None
    warnings = [r for r in caplog.records if r.name == s3_module.__name__ and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert 'The store bucket bucket-x' in warnings[0].getMessage()
    assert 'may not list it' in warnings[0].getMessage()


@pytest.mark.full
def test_s3_probe_that_gets_no_answer_in_time_is_unreachable_and_names_the_limit(boto, monkeypatch):
    monkeypatch.setattr(s3_module, 'PROBE_TIMEOUT_SECONDS', 0.2)
    boto.client_obj.list_objects_v2.side_effect = lambda **_: time.sleep(1.0)
    with pytest.raises(StoreUnavailable) as exc:
        _probe(S3Store('s3://slow-bucket', None))
    assert exc.value.missing is False
    assert exc.value.reason == "no answer within 0.2 s, the start-up check's limit"


@pytest.mark.full
def test_s3_probe_refusal_does_not_wait_for_a_call_still_blocked(boto, monkeypatch):
    """The refusal is handed back at the limit, not when a stuck SDK call (a DNS lookup, a socket) gives up."""
    monkeypatch.setattr(s3_module, 'PROBE_TIMEOUT_SECONDS', 0.2)
    release = threading.Event()
    boto.client_obj.list_objects_v2.side_effect = lambda **_: release.wait(5)
    refusal, seconds = _refusal_with_a_call_still_blocked(S3Store('s3://stuck-bucket', None), release)
    assert refusal.reason == "no answer within 0.2 s, the start-up check's limit"
    assert seconds < 2, seconds


def test_s3_probe_passes_an_existing_bucket(boto):
    boto.client_obj.list_objects_v2.return_value = {}
    assert _probe(S3Store('s3://bucket-x', None)) is None


def test_s3_probe_keeps_credentials_in_the_bucket_value_out_of_the_reason(boto):
    """
    A URL with credentials before the bucket name: the SDK refuses the name and quotes it whole.

    The refusal's reason names the bucket as the sentence does, with no credential in it.
    """
    from botocore.exceptions import ParamValidationError

    boto.client_obj.list_objects_v2.side_effect = ParamValidationError(
        report='Invalid bucket name "AKIAKEY:supersecret@bucket-x": Bucket name must match the regex'
    )
    with pytest.raises(StoreUnavailable) as exc:
        _probe(S3Store('s3://AKIAKEY:supersecret@bucket-x', None))
    assert exc.value.missing is False
    assert exc.value.reason.startswith('ParamValidationError: ')
    assert 'supersecret' not in exc.value.reason and 'AKIAKEY' not in exc.value.reason
    assert '***@bucket-x' in exc.value.reason


def test_s3_probe_masks_credentials_written_into_the_bucket_name(boto):
    boto.client_obj.list_objects_v2.side_effect = _client_error('404', 'Not Found')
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
    """An AzureBlobStore whose container read does ``behaviour``; returns the store and the container stand-in."""
    store = AzureBlobStore('azureblob://box/prefix', '{"account_name": "acct", "account_key": "a2V5"}')
    container = Mock()
    container.get_container_properties.side_effect = behaviour
    service = Mock()
    service.get_container_client.return_value = container
    store._blob_service_client = service
    return store, container, service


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
    store, _container, _service = _azure_store(error)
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
    store, _container, _service = _azure_store(error)
    with pytest.raises(StoreUnavailable) as exc:
        _probe(store)
    assert exc.value.missing is False
    assert exc.value.reason == reason


@pytest.mark.parametrize('code', ['AuthorizationFailure', 'AuthorizationPermissionMismatch'])
def test_azure_probe_starts_with_one_warning_when_the_identity_may_not_read_the_container(code, caplog):
    """
    An authorization refusal that is not an authentication one: the account answered, and the server starts.

    An identity with blob permissions only may not read the container's properties; refusing the start would stop
    a server that works today. One warning names the store and the code.
    """
    store, _container, _service = _azure_store(_AzureError('This request is not authorized.', code, 403))
    with caplog.at_level(logging.WARNING, logger=azure_module.__name__):
        assert _probe(store) is None
    warnings = [r for r in caplog.records if r.name == azure_module.__name__ and r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert 'The store container box' in warnings[0].getMessage()
    assert code in warnings[0].getMessage()


def test_azure_probe_is_one_property_read_with_short_timeouts_and_no_retry():
    store, container, service = _azure_store(None)
    container.get_container_properties.side_effect = None
    container.get_container_properties.return_value = {}
    assert _probe(store) is None
    service.get_container_client.assert_called_once_with('box')
    container.get_container_properties.assert_called_once_with(
        timeout=5, connection_timeout=5, read_timeout=5, retry_total=0
    )
    for name in ('create_container', 'list_blobs', 'upload_blob'):
        assert not getattr(container, name).called, name
    assert not service.create_container.called


@pytest.mark.full
def test_azure_probe_that_gets_no_answer_in_time_is_unreachable_and_names_the_limit(monkeypatch):
    monkeypatch.setattr(azure_module, 'PROBE_TIMEOUT_SECONDS', 0.2)
    store, _container, _service = _azure_store(lambda **_: time.sleep(1.0))
    with pytest.raises(StoreUnavailable) as exc:
        _probe(store)
    assert exc.value.reason == "no answer within 0.2 s, the start-up check's limit"


@pytest.mark.full
def test_azure_probe_refusal_does_not_wait_for_a_call_still_blocked(monkeypatch):
    """The refusal is handed back at the limit, not when a stuck SDK call gives up."""
    monkeypatch.setattr(azure_module, 'PROBE_TIMEOUT_SECONDS', 0.2)
    release = threading.Event()
    store, _container, _service = _azure_store(lambda **_: release.wait(5))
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


def test_filesystem_probe_passes_a_missing_root_and_creates_nothing(tmp_path):
    root = tmp_path / 'store'
    assert _probe(FilesystemStore(f'filesystem://{root.as_posix()}')) is None
    assert not root.exists()


def test_filesystem_probe_passes_an_existing_folder(tmp_path):
    assert _probe(FilesystemStore(f'filesystem://{tmp_path.as_posix()}')) is None


def test_filesystem_probe_refuses_a_root_that_is_a_file(tmp_path):
    root = tmp_path / 'store'
    root.write_text('not a folder')
    with pytest.raises(StoreUnavailable) as exc:
        _probe(FilesystemStore(f'filesystem://{root.as_posix()}'))
    assert exc.value.missing is False
    assert exc.value.reason == 'that path is a file, not a folder'
    assert root.read_text() == 'not a folder'


class _StuckRoot:
    """A store root on a filesystem that does not answer: its metadata reads block until ``release`` is set."""

    def __init__(self, release):
        self._release = release
        self.parent = self

    def stat(self):
        self._release.wait(5)
        raise FileNotFoundError(2, 'No such file or directory', '/mnt/stuck/store')

    def __str__(self):
        return '/mnt/stuck/store'


class _RefusedRoot:
    """A store root whose metadata read the system refuses."""

    def __init__(self):
        self.parent = self

    def stat(self):
        raise PermissionError(13, 'Permission denied', '/mnt/locked/store')

    def __str__(self):
        return '/mnt/locked/store'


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
    """Missing folders all the way up to an existing one: the first write makes them, so the start goes on."""
    root = tmp_path / 'a' / 'b' / 'store'
    assert _probe(FilesystemStore(f'filesystem://{root.as_posix()}')) is None
    assert not (tmp_path / 'a').exists()


def test_filesystem_probe_reads_a_refused_metadata_read_as_unreachable_with_the_reason(tmp_path):
    """No permission to look at the root: the start is refused with the system's reason, not crashed."""
    store = FilesystemStore(f'filesystem://{tmp_path.as_posix()}')
    store._root_path = _RefusedRoot()
    with pytest.raises(StoreUnavailable) as exc:
        _probe(store)
    assert exc.value.missing is False
    assert exc.value.reason == 'PermissionError: Permission denied'
    assert exc.value.what == 'The store folder /mnt/locked/store'


@pytest.mark.full
def test_filesystem_probe_that_gets_no_answer_in_time_is_unreachable_and_does_not_hold_the_start(tmp_path, monkeypatch):
    """A network filesystem that does not answer: refused at the limit, the event loop never blocked on its stat."""
    monkeypatch.setattr(filesystem_module, 'PROBE_TIMEOUT_SECONDS', 0.2)
    release = threading.Event()
    store = FilesystemStore(f'filesystem://{tmp_path.as_posix()}')
    store._root_path = _StuckRoot(release)
    refusal, seconds = _refusal_with_a_call_still_blocked(store, release)
    assert refusal.missing is False
    assert refusal.reason == "no answer within 0.2 s, the start-up check's limit"
    assert seconds < 2, seconds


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

    boto.client_obj.list_objects_v2.side_effect = ParamValidationError(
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
    boto.client_obj.list_objects_v2.side_effect = _client_error('404', 'Not Found')
    store = Store(S3Store('s3://AKIAKEY:supersecret@bucket-x', None))
    with pytest.raises(SystemExit) as exc:
        _require_store_with(monkeypatch, store)
    assert 'supersecret' not in str(exc.value)
    assert str(exc.value).startswith('The store bucket ***@bucket-x (RR_STORE_URL) does not exist.')


def test_only_the_server_probes_the_store():
    """The probe is called in ai/eaas.py alone: no engine path or command that reads a store makes one."""
    source = Path(store_module.__file__).resolve().parents[1]
    callers = sorted(
        str(path.relative_to(source)) for path in source.rglob('*.py') if '.probe()' in path.read_text(encoding='utf-8')
    )
    assert callers == ['eaas.py']
