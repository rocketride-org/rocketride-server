"""Azure Blob Storage implementation."""

import asyncio
import functools
import json
import math
import uuid
from enum import Enum
from fnmatch import fnmatch
from typing import Any, Optional
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception
from ...store import (
    PROBE_TIMEOUT_SECONDS,
    STORE_MAX_RETRY_ATTEMPTS,
    IStore,
    StorageError,
    StorageNotFoundError,
    StoreUnavailable,
    VersionMismatchError,
    call_within,
    redact_store_name,
    split_store_target,
    store_display_name,
    store_display_url,
)


def _transient_errors() -> tuple:
    """
    The failures of a request worth another attempt: a connection or timeout one.

    The built-in ConnectionError and TimeoutError, and the Azure SDK's own
    transport errors (ServiceRequestError: the request never reached the
    service; ServiceResponseError: no answer came back), which derive from
    neither. The SDK is imported here, not at module load: it is optional.
    Every retried method lets these through to its retry (an except
    clause takes this call) and turns any other failure into the store's error.
    """
    try:
        from azure.core.exceptions import ServiceRequestError, ServiceResponseError
    except ImportError:
        return (ConnectionError, TimeoutError)
    return (ConnectionError, TimeoutError, ServiceRequestError, ServiceResponseError)


def _is_transient(error: BaseException) -> bool:
    """Whether a request's failure is a connection or timeout one, worth another attempt (_transient_errors)."""
    return isinstance(error, _transient_errors())


def _never_sent(error: BaseException) -> bool:
    """
    Whether a request's failure means it never reached the service (the SDK's ServiceRequestError).

    Any other transport failure (no answer came back, a reset, a timeout) may follow a request the service
    carried out, so a retry cannot tell its own earlier success from someone else's.
    """
    try:
        from azure.core.exceptions import ServiceRequestError
    except ImportError:
        return False
    return isinstance(error, ServiceRequestError)


def _error_code(error: BaseException) -> str:
    """Azure's error code string, unwrapping ``StorageErrorCode`` ``(str, Enum)`` members."""
    code = getattr(error, 'error_code', None)
    if isinstance(code, Enum):
        code = code.value
    return str(code or '')


#: The per-request option that turns off the Azure SDK's own retries (azure-core's ``retry_total``). Every MUTATING
#: request of a method that is not idempotent carries it: the SDK resends a request after a lost answer or a
#: retryable 5xx, so a committed conditional upload came back 412 (a conflict for a write that happened), a
#: committed create came back BlobAlreadyExists, a committed delete 404. Their only retry is ``_retried``'s.
NO_SDK_RETRY = {'retry_total': 0}

#: What a failure that may have followed the service carrying out the request reads as
OUTCOME_UNKNOWN = 'the outcome is unknown'


def _if_not_modified() -> Any:
    """
    The SDK's condition "only if the blob is still at this ETag" (``MatchConditions.IfNotModified``).

    The SDK takes this enum and nothing else: a string such as ``'IfMatch'`` raises ``TypeError`` in its header
    builder. Imported here, not at module load: the SDK is optional.
    """
    from azure.core import MatchConditions

    return MatchConditions.IfNotModified


def _retried(method=None, *, idempotent: bool = True):
    """
    A store method retried on a transient failure, whose last transient failure is the store's error.

    An IDEMPOTENT method (a read, a list, an unconditional overwrite with the same bytes) is retried on any
    connection or timeout error (``_transient_errors``): doing it twice is doing it once. Any other method (a
    conditional create, a versioned write, a delete, a move) is retried only on the error that means its request
    never reached the service (``_never_sent``). After any other transport failure the service may have carried
    the request out, and a replay could act on what another writer put there meanwhile (delete it, overwrite it,
    answer that this call created nothing): that failure is raised at once as ``StorageError`` naming
    :data:`OUTCOME_UNKNOWN`.

    Retries back off exponentially, up to ``STORE_MAX_RETRY_ATTEMPTS`` attempts. When the last attempt fails that
    way too, the failure is raised as ``StorageError``, outside the retry. A caller that carries on past one
    file's store error (``FileStore.rmdir``, a directory's ``rename``) then gets one, as for any other failure,
    instead of an SDK or built-in transport error that stops it. The retry stays reachable as the method's
    ``retry``.

    Args:
        method: The method (when used without arguments).
        idempotent: Whether doing the method twice is the same as doing it once.
    """
    if method is None:
        return functools.partial(_retried, idempotent=idempotent)
    attempts = retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception(_is_transient if idempotent else _never_sent),
        reraise=True,
    )(method)

    @functools.wraps(attempts)
    async def run(*args, **kwargs):
        try:
            return await attempts(*args, **kwargs)
        except _transient_errors() as e:
            if idempotent or _never_sent(e):
                raise StorageError(
                    f'Azure {method.__name__} failed after {STORE_MAX_RETRY_ATTEMPTS} attempts: {e}'
                ) from e
            target = args[1] if len(args) > 1 else ''
            raise StorageError(
                f'Azure {method.__name__} of {target} failed in transit, after the service may have carried it out: '
                f'{OUTCOME_UNKNOWN} ({e})'
            ) from e

    return run


class AzureBlobStore(IStore):
    """
    Azure Blob Storage implementation.

    Uses in-memory buffering for simplicity.
    """

    atomic_conditional_writes = True
    atomic_conditional_delete = True

    # =========================================================================
    # Initialization
    # =========================================================================

    def __init__(self, url: str, secret_key: Optional[str] = None):
        """Initialize Azure Blob storage."""
        super().__init__(url, secret_key)

        if url.startswith('azureblob://'):
            path_part = url[len('azureblob://') :]
        elif url.startswith('azure://'):
            path_part = url[len('azure://') :]
        else:
            raise ValueError(f'Invalid Azure Blob URL: {store_display_url(url)}')

        # Keep any userinfo (including raw '/') inside the container name so it is masked instead of spilling into the
        # prefix; also strip a trailing '/' on the prefix so blobs remain under ``<prefix>/``
        self._container, self._prefix = split_store_target(path_part)

        # Parse credentials
        self._account_name = None
        self._account_key = None
        self._connection_string = None

        if secret_key:
            try:
                creds = json.loads(secret_key)
                self._connection_string = creds.get('connection_string')
                if not self._connection_string:
                    self._account_name = creds.get('account_name')
                    self._account_key = creds.get('account_key')
            except json.JSONDecodeError:
                raise ValueError('Invalid Azure credentials format (expected JSON)')

        self._blob_service_client = None

    # =========================================================================
    # Public Methods (IStore Interface Implementation)
    # =========================================================================

    async def probe(self) -> None:
        """
        Check that the container exists and this server may use it: upload, download and delete one blob.

        The requests are the store's own run-time ones, under the store's own prefix: an upload of a small blob
        named ``.store-probe-<random>``, a download of it (its bytes must come back unchanged), and a delete. An
        identity with exactly the blob permissions the store uses passes (a container-scoped SAS, a data role on
        the container); one that may read but not write is refused here, not at the first write. Nothing at
        container or account level (container properties, container creation) is asked. Each request is bounded to
        ``PROBE_TIMEOUT_SECONDS`` to connect and read with no retry, on a thread of its own, and the whole probe is
        held to ``PROBE_TIMEOUT_SECONDS`` (``call_within``: a call still blocked then does not hold the start). A
        blob whose download or delete failed is deleted once more, as far as the identity may.

        The answer is classed by Azure's error code:
        - ``ContainerNotFound`` (or a 404) on the upload: the container is missing; refused as missing.
        - anything else (an ``Authorization…`` code, ``AuthenticationFailed``, a transport failure, other bytes
          read back, no answer in time, no client at all): refused, the reason naming the request that failed
          (``could not write a test blob (<name>): AuthorizationPermissionMismatch: ...``).

        Raises:
            StoreUnavailable: The container does not exist, or could not be written, read or deleted.
        """
        what = f'The store container {store_display_name(self._container)}'
        name = self._get_blob_name(f'.store-probe-{uuid.uuid4().hex}')
        body = b'rocketride store probe'
        # Bounded strictly above PROBE_TIMEOUT_SECONDS with no SDK retry on every request, so a slow-but-working
        # store passes while call_within deterministically wins the overall deadline (Azure's ?timeout= must be an int)
        sdk_timeout = PROBE_TIMEOUT_SECONDS + 1
        limits = {
            'timeout': math.ceil(PROBE_TIMEOUT_SECONDS) + 1,
            'connection_timeout': sdk_timeout,
            'read_timeout': sdk_timeout,
            'retry_total': 0,
        }
        # The request in progress, so a failure names it
        step = {'name': f'write a test blob ({name})', 'first': True}

        def round_trip() -> None:
            """Upload the test blob, download it back and delete it, each request under the probe's ``limits``.

            Runs on a worker thread (``call_within``). ``step`` names the request
            in progress, for the refusal. A failure after the upload deletes the
            blob once more before raising.

            Raises:
                Exception: What the failed request raised (the SDK's error, or the connection's).
                StorageError: The blob downloaded held other bytes than were uploaded.
            """
            blob = self._get_client().get_blob_client(container=self._container, blob=name)

            # Upload: the request a missing container or a read-only identity fails
            blob.upload_blob(body, overwrite=True, **limits)
            step.update(name='read the test blob back', first=False)
            try:
                # Download it: the bytes must be the ones written, or the store does not keep what it is given
                read = blob.download_blob(**limits).readall()
                if bytes(read) != body:
                    raise StorageError(f'it held {len(read)} bytes, not the {len(body)} written')

                # Delete: the store deletes files at run time, and the probe leaves nothing behind
                step['name'] = 'delete the test blob'
                blob.delete_blob(**limits)
            except Exception:
                # The blob may still be there: one more delete, whose own failure the first failure outranks
                try:
                    blob.delete_blob(**limits)
                except Exception:  # noqa: BLE001 - the probe's refusal names the first failure
                    pass
                raise

        try:
            await call_within(round_trip, PROBE_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            raise StoreUnavailable(
                what, missing=False, reason=f"no answer within {PROBE_TIMEOUT_SECONDS} s, the start-up check's limit"
            ) from None
        except Exception as e:  # noqa: BLE001 - every failure is classed below
            code = _error_code(e)

            # Only the first request tells a missing container: a 404 later is the blob, not the container
            if step['first'] and (code == 'ContainerNotFound' or getattr(e, 'status_code', None) == 404):
                raise StoreUnavailable(what, missing=True) from None

            # The reason is Azure's code and the first line of its message (the rest is a request id and a time)
            first_line = (str(getattr(e, 'message', '') or e).strip().splitlines() or [''])[0]
            detail = f'{code}: {first_line}' if code else f'{type(e).__name__}: {first_line}'
            reason = redact_store_name(f'could not {step["name"]}: {detail}', self._container)
            raise StoreUnavailable(what, missing=False, reason=reason) from None

    @_retried
    async def write_object(self, filename: str, data: bytes) -> None:
        """
        Upload bytes to Azure Blob unchanged, in one request, with retry logic.

        ``write_bytes`` is this same upload, and ``read_bytes`` and the handle
        API read the blob's raw bytes back, so every write path stores what
        it was given and every read path returns it.

        Retries with exponential backoff on connection or timeout errors,
        the Azure SDK's transport errors included (``_is_transient``).
        """
        try:
            client = self._get_client()
            blob_client = client.get_blob_client(
                container=self._container,
                blob=self._get_blob_name(filename),
            )
            await asyncio.to_thread(blob_client.upload_blob, bytes(data), overwrite=True)

        except Exception as e:
            # A connection or timeout failure bubbles up for the retry; anything else is the store's error
            if _is_transient(e):
                raise
            raise StorageError(f'Failed to write file {filename} to Azure: {e}') from e

    async def write_bytes(self, filename: str, data: bytes) -> None:
        """
        Store ``data`` as the blob's bytes, exactly as given (``write_object``'s upload, with its retries).

        The base class's ``write_bytes`` goes through ``write_file`` as
        Latin-1 text, which this store uploads as UTF-8: every byte above
        0x7F was stored as two, so the handle API, a signed URL or another
        server read back something other than what was written. No
        environment keeps its store on Azure, so nothing stored that way is
        read with this method.

        Args:
            filename: Relative path to the file.
            data: The bytes to store.

        Raises:
            StorageError: If the write fails.
        """
        await self.write_object(filename, data)

    @_retried
    async def read_bytes(self, filename: str) -> bytes:
        """
        Read the blob's bytes exactly as stored, with retry logic.

        The base class's ``read_bytes`` decodes the blob as UTF-8 text first
        (``read_file``), which fails on bytes that are not UTF-8 (an image, an
        archive) and returns other bytes for text outside Latin-1.

        Args:
            filename: Relative path to the file.

        Returns:
            The blob's content.

        Raises:
            StorageNotFoundError: If the blob does not exist.
            StorageError: If the read fails.
        """
        try:
            client = self._get_client()
            blob_client = client.get_blob_client(
                container=self._container,
                blob=self._get_blob_name(filename),
            )
            return bytes(await asyncio.to_thread(lambda: blob_client.download_blob().readall()))

        except _transient_errors():
            # Let these bubble up for retry
            raise
        except Exception as e:
            if 'BlobNotFound' in str(e) or 'ResourceNotFound' in str(e):
                raise StorageNotFoundError(f'File not found: {filename}')
            raise StorageError(f'Failed to read file {filename} from Azure: {e}') from e

    @_retried
    async def write_file(self, filename: str, data: str) -> None:
        """
        Write data to Azure Blob with retry logic.

        Retries with exponential backoff on connection or timeout errors.
        """
        try:
            client = self._get_client()
            blob_name = self._get_blob_name(filename)

            blob_client = client.get_blob_client(
                container=self._container,
                blob=blob_name,
            )
            await asyncio.to_thread(blob_client.upload_blob, data.encode('utf-8'), overwrite=True)

        except _transient_errors():
            # Let these bubble up for retry
            raise
        except Exception as e:
            raise StorageError(f'Failed to write file {filename} to Azure: {e}') from e

    @_retried
    async def read_file(self, filename: str) -> str:
        """
        Read data from Azure Blob with retry logic.

        Retries with exponential backoff on connection or timeout errors.
        """
        try:
            client = self._get_client()
            blob_name = self._get_blob_name(filename)

            blob_client = client.get_blob_client(
                container=self._container,
                blob=blob_name,
            )
            data = await asyncio.to_thread(lambda: blob_client.download_blob().readall())
            return data.decode('utf-8')

        except _transient_errors():
            # Let these bubble up for retry
            raise
        except Exception as e:
            if 'BlobNotFound' in str(e) or 'ResourceNotFound' in str(e):
                raise StorageNotFoundError(f'File not found: {filename}')
            raise StorageError(f'Failed to read file {filename} from Azure: {e}') from e

    @_retried
    async def read_file_with_metadata(self, filename: str) -> tuple:
        """
        Read data from Azure Blob with ETag metadata, both from ONE download.

        The ETag is the one the download itself answered (its
        ``properties``), never a second lookup: a blob replaced between two
        requests would pair the old content with the new version, and a
        conditional write on that version would then pass over a change its
        caller never read.

        Returns tuple of (content, etag)
        """
        try:
            client = self._get_client()
            blob_name = self._get_blob_name(filename)

            blob_client = client.get_blob_client(
                container=self._container,
                blob=blob_name,
            )

            def download() -> tuple:
                """The blob's bytes and the ETag of exactly those bytes, from one request."""
                downloader = blob_client.download_blob()
                return downloader.readall(), downloader.properties.etag

            data, etag = await asyncio.to_thread(download)
            return (data.decode('utf-8'), str(etag).strip('"'))

        except _transient_errors():
            raise
        except Exception as e:
            if 'BlobNotFound' in str(e) or 'ResourceNotFound' in str(e):
                raise StorageNotFoundError(f'File not found: {filename}')
            raise StorageError(f'Failed to read file {filename} from Azure: {e}') from e

    @_retried(idempotent=False)
    async def write_file_atomic(self, filename: str, data: str, expected_version: Optional[str] = None) -> str:
        """
        Write data to Azure Blob atomically with ETag check.

        Uses Azure's conditional write with if-match for atomicity.
        """
        try:
            client = self._get_client()
            blob_name = self._get_blob_name(filename)

            blob_client = client.get_blob_client(
                container=self._container,
                blob=blob_name,
            )

            # Check if blob exists - expected_version is REQUIRED for updates
            file_exists = False
            try:
                file_exists = await asyncio.to_thread(blob_client.exists)
            except Exception:
                # If we can't check existence, continue (will fail later if needed)
                pass

            if file_exists and expected_version is None:
                raise StorageError(f'Expected version is required when updating existing file: {filename}')

            # Prepare upload kwargs
            upload_kwargs = {'data': data.encode('utf-8'), 'overwrite': True}

            # If expected version provided, use conditional upload
            if expected_version is not None:
                upload_kwargs['etag'] = expected_version
                upload_kwargs['match_condition'] = _if_not_modified()

            # The upload's own answer carries the new ETag, so nothing that could fail and be retried follows the
            # commit: a retry would send the old expected_version and read as a conflict
            result = await asyncio.to_thread(lambda: blob_client.upload_blob(**upload_kwargs, **NO_SDK_RETRY))
            etag = result.get('etag') if isinstance(result, dict) else None
            if etag:
                return str(etag).strip('"')
            try:
                properties = await asyncio.to_thread(blob_client.get_blob_properties)
            except Exception as e:
                # Written already: not a transient failure to retry, for the same reason
                raise StorageError(f'Wrote {filename}, but its new version could not be read: {e}') from e
            return properties.etag.strip('"')

        except _transient_errors():
            raise
        except Exception as e:
            # A versioned write is never replayed after a possible commit (_retried), so a refused condition is
            # always another writer's version, even one holding the same bytes
            if 'ConditionNotMet' in str(e) or 'PreconditionFailed' in str(e):
                raise VersionMismatchError(
                    filename=filename,
                    expected_version=expected_version,
                ) from e
            raise StorageError(f'Failed to write file {filename} to Azure: {e}') from e

    @_retried(idempotent=False)
    async def write_bytes_if_absent(self, filename: str, data: bytes) -> bool:
        """
        Create a blob holding ``data`` only when none has the name, atomically.

        ``upload_blob(overwrite=False)`` sends the upload with
        ``If-None-Match: *`` (azure-storage-blob's ``upload_block_blob``), so
        the service stores the blob only when none has the name and answers
        ``BlobAlreadyExists`` (a ``ResourceExistsError``) otherwise; of racing
        uploads exactly one is stored.

        Returns:
            True when this call created the blob; False when one was already there.

        Raises:
            StorageError: If the upload fails for any other reason, or fails in transit after the service may have
                stored it (the outcome is unknown: neither True nor False can be answered).
        """
        try:
            # 1. The conditional upload: the service decides between racing writers
            client = self._get_client()
            blob_client = client.get_blob_client(container=self._container, blob=self._get_blob_name(filename))
            try:
                await asyncio.to_thread(lambda: blob_client.upload_blob(bytes(data), overwrite=False, **NO_SDK_RETRY))
            except Exception as e:
                # 2. A blob with the name is left as it is
                if _error_code(e) == 'BlobAlreadyExists' or 'BlobAlreadyExists' in str(e):
                    return False
                # 3. Any other failure is the store's; a transport failure after which the upload may have been
                # stored is never replayed (_retried): a replay would find this call's own blob and answer False
                raise
            return True

        except _transient_errors():
            raise
        except StorageError:
            raise
        except Exception as e:
            raise StorageError(f'Failed to create file {filename} in Azure: {e}') from e

    @_retried(idempotent=False)
    async def write_object_if_version(self, filename: str, data: bytes, expected_version: str) -> str:
        """
        Replace the blob with ``data`` only while its ETag is ``expected_version``; an absent blob is a mismatch.

        One conditional upload, the bytes as given (``write_object``'s rule),
        with ``If-Match`` built by the SDK from the ETag and
        ``MatchConditions.IfNotModified`` (the SDK takes the enum and nothing
        else, ``_if_not_modified``): the service stores the bytes only when the
        blob is still at that ETag, answering ``ConditionNotMet`` otherwise,
        and ``BlobNotFound`` when there is no blob; both are a mismatch. The
        SDK's own retries are off and a request is replayed only when it never
        reached the service (``_retried``), so a refused condition is always
        another writer's version.

        Returns:
            The new ETag, without its quotes (as ``read_file_with_metadata`` answers it).

        Raises:
            VersionMismatchError: If the blob is absent or at another ETag; nothing was written.
            StorageError: If the upload fails for any other reason, or fails in transit after the service may have
                stored it (the outcome is unknown).
        """
        try:
            # 1. The conditional upload: the service decides between racing writers
            client = self._get_client()
            blob_client = client.get_blob_client(container=self._container, blob=self._get_blob_name(filename))
            try:
                result = await asyncio.to_thread(
                    lambda: blob_client.upload_blob(
                        bytes(data),
                        overwrite=True,
                        etag=expected_version,
                        match_condition=_if_not_modified(),
                        **NO_SDK_RETRY,
                    )
                )
            except Exception as e:
                # 2. Another ETag, or no blob at all: refused, nothing written
                text = f'{_error_code(e)} {e}'
                if any(
                    word in text
                    for word in ('ConditionNotMet', 'PreconditionFailed', 'BlobNotFound', 'ResourceNotFound')
                ):
                    raise VersionMismatchError(filename=filename, expected_version=expected_version) from e
                raise

            # 3. The new version, from the upload's own answer: nothing that could fail and be retried follows the commit
            etag = result.get('etag') if isinstance(result, dict) else None
            if etag:
                return str(etag).strip('"')
            try:
                properties = await asyncio.to_thread(blob_client.get_blob_properties)
            except Exception as e:
                raise StorageError(f'Wrote {filename}, but its new version could not be read: {e}') from e
            return properties.etag.strip('"')

        except _transient_errors():
            raise
        except StorageError:
            raise
        except Exception as e:
            raise StorageError(f'Failed to write file {filename} to Azure: {e}') from e

    @_retried(idempotent=False)
    async def delete_file(self, filename: str, expected_version: Optional[str] = None) -> None:
        """
        Delete file from Azure Blob with optional ETag check.

        Uses Azure's conditional delete with if-match for atomicity. A delete is never replayed after a failure
        that may have followed the service deleting the blob (``_retried``): during the backoff another writer may
        create a new blob at the path, which the replay would delete. Such a failure is settled by looking: a path
        that is now absent is the delete done, and this returns None as any delete does; a path that holds a blob
        is :data:`OUTCOME_UNKNOWN` (this call's delete may not have happened, or may have been followed by another
        writer's blob), raised as ``StorageError``.
        """
        try:
            client = self._get_client()
            blob_name = self._get_blob_name(filename)

            blob_client = client.get_blob_client(
                container=self._container,
                blob=blob_name,
            )

            # Check if blob exists and get current ETag if needed
            try:
                properties = await asyncio.to_thread(blob_client.get_blob_properties)
                current_etag = properties.etag.strip('"')

                # Optimistic-concurrency check only when a version is supplied.
                # With no version we fall through to an unconditional delete,
                # matching the filesystem/memory backends so deleting your own
                # file always works (cloud backends previously rejected this,
                # breaking deletes in prod while local worked).
                if expected_version is not None and current_etag != expected_version:
                    raise VersionMismatchError(
                        filename=filename,
                        expected_version=expected_version,
                        actual_version=current_etag,
                    )

            except Exception as e:
                if 'BlobNotFound' in str(e) or 'ResourceNotFound' in str(e):
                    raise StorageNotFoundError(f'File not found: {filename}')
                raise

            # Delete the blob
            delete_kwargs = {}
            if expected_version is not None:
                delete_kwargs['etag'] = expected_version
                delete_kwargs['match_condition'] = _if_not_modified()

            try:
                await asyncio.to_thread(lambda: blob_client.delete_blob(**delete_kwargs, **NO_SDK_RETRY))
            except Exception as e:
                if not _is_transient(e) or _never_sent(e):
                    raise
                # The service may have deleted it: an absent path is the delete done, anything else is unknown
                if await self._absent(blob_client):
                    return
                raise StorageError(
                    f'Azure delete_file of {filename} failed in transit and a blob is at the path: {OUTCOME_UNKNOWN}'
                ) from e

        except _transient_errors():
            raise
        except StorageError:
            raise
        except Exception as e:
            if 'ConditionNotMet' in str(e) or 'PreconditionFailed' in str(e):
                raise VersionMismatchError(
                    filename=filename,
                    expected_version=expected_version,
                ) from e
            raise StorageError(f'Failed to delete file {filename} from Azure: {e}') from e

    @staticmethod
    async def _absent(blob_client) -> bool:
        """Whether no blob is at the client's path now; False when that cannot be told (a failed look)."""
        try:
            return not await asyncio.to_thread(blob_client.exists)
        except Exception:
            return False

    @_retried(idempotent=False)
    async def move_file(self, src: str, dst: str) -> None:
        """Move a blob onto ``dst``, replacing it if it exists.

        The copy is server-side and the destination is replaced only once it completes, so a
        failure leaves the old blob as it was. The status is checked rather than assumed. The copy
        takes the source exactly as it was read (its ETag), and once it has succeeded nothing runs
        it again: ``_retried`` retries the move only up to the copy. The source's delete is retried
        alone (``_delete_moved_source``), on the same ETag, so a source another writer replaced
        meanwhile is neither copied nor deleted. A failure that may have followed the copy is
        ``StorageError`` naming :data:`OUTCOME_UNKNOWN`.

        Args:
            src: Source path, relative to the container prefix.
            dst: Destination path, relative to the container prefix.

        Raises:
            StorageError: If the source is missing or the move fails.
        """
        try:
            client = self._get_client()
            src_client = client.get_blob_client(container=self._container, blob=self._get_blob_name(src))
            dst_client = client.get_blob_client(container=self._container, blob=self._get_blob_name(dst))

            try:
                properties = await asyncio.to_thread(src_client.get_blob_properties)
            except Exception as e:
                if 'BlobNotFound' in str(e) or 'ResourceNotFound' in str(e):
                    raise StorageNotFoundError(f'File not found: {src}') from e
                raise
            source_etag = properties.etag

            # Without requires_sync the copy can return 'pending' having already started
            # overwriting the destination, which this process cannot undo. The copy takes the
            # source only at the ETag read above.
            result = await asyncio.to_thread(
                lambda: dst_client.start_copy_from_url(
                    src_client.url,
                    requires_sync=True,
                    source_etag=source_etag,
                    source_match_condition=_if_not_modified(),
                    **NO_SDK_RETRY,
                )
            )
            if str(result.get('copy_status', '')).lower() != 'success':
                raise StorageError(f'Copy of {src} to {dst} did not complete: {result.get("copy_status")}')

        except _transient_errors():
            raise
        except StorageError:
            raise
        except Exception as e:
            if 'ConditionNotMet' in str(e) or 'PreconditionFailed' in str(e):
                raise StorageError(f'{src} changed while it was being moved to {dst}: nothing was moved') from e
            raise StorageError(f'Failed to move {src} to {dst} in Azure: {e}') from e

        # The destination is written: from here nothing runs the copy again
        await self._delete_moved_source(src_client, source_etag, src, dst)

    async def _delete_moved_source(self, src_client, source_etag: str, src: str, dst: str) -> None:
        """
        Delete a moved blob's source, only at the ETag it was copied at; never raising a transport error.

        A request that never reached the service is sent again (``_delete_source_at``); every other failure is
        ``StorageError``, so ``move_file``'s retry never runs the copy again.

        Args:
            src_client: The source's blob client.
            source_etag: The ETag the source was copied at.
            src: The source path, for messages.
            dst: The destination path, for messages.

        Raises:
            StorageError: The source was replaced meanwhile (left in place), its delete never reached the service,
                or the delete failed in a way that may have followed it with a blob still at the path.
        """
        try:
            await self._delete_source_at(src_client, source_etag)
        except Exception as e:
            if 'ConditionNotMet' in str(e) or 'PreconditionFailed' in str(e):
                raise StorageError(
                    f'Moved {src} to {dst}, but the source was replaced during the move and was left in place'
                ) from e
            if 'BlobNotFound' in str(e) or 'ResourceNotFound' in str(e):
                return
            if _never_sent(e):
                raise StorageError(
                    f'Moved {src} to {dst}: the destination is written and the source remains, its delete never '
                    f'reached the service: {OUTCOME_UNKNOWN}'
                ) from e
            if _is_transient(e):
                if await self._absent(src_client):
                    return
                raise StorageError(
                    f'Moved {src} to {dst}: the destination is written and the source may remain: {OUTCOME_UNKNOWN}'
                ) from e
            raise StorageError(f'Moved {src} to {dst}, but the source could not be deleted: {e}') from e

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception(_never_sent),
        reraise=True,
    )
    async def _delete_source_at(self, src_client, source_etag: str) -> None:
        """Delete the source only while it is at ``source_etag``; retried alone, only when the request never left."""
        await asyncio.to_thread(
            lambda: src_client.delete_blob(etag=source_etag, match_condition=_if_not_modified(), **NO_SDK_RETRY)
        )

    @_retried
    async def list_files(self, prefix: str = '') -> list:
        """
        List all blobs in Azure container with given prefix.
        """
        try:
            client = self._get_client()
            container_client = client.get_container_client(self._container)

            # The store's root is everything under ``<prefix>/``: the bare prefix would also match a sibling
            # (``tenant`` matches ``tenant-other/b.txt``), listed as a name no file of this store has
            if prefix:
                blob_prefix = self._get_blob_name(prefix)
            else:
                blob_prefix = f'{self._prefix}/' if self._prefix else ''

            files = []
            blob_list = await asyncio.to_thread(container_client.list_blobs, name_starts_with=blob_prefix)

            for blob in blob_list:
                blob_name = blob.name
                # Remove prefix to get relative path
                if self._prefix and blob_name.startswith(self._prefix + '/'):
                    relative_name = blob_name[len(self._prefix) + 1 :]
                elif self._prefix and blob_name.startswith(self._prefix):
                    relative_name = blob_name[len(self._prefix) :]
                else:
                    relative_name = blob_name
                files.append(relative_name)

            return sorted(files)

        except _transient_errors():
            raise
        except Exception as e:
            raise StorageError(f'Failed to list files with prefix {prefix} from Azure: {e}') from e

    @_retried
    async def list_entries(
        self,
        prefix: str = '',
        *,
        recursive: bool = True,
        include_files: bool = True,
        include_dirs: bool = True,
        name_pattern=None,
    ) -> list:
        def _match(name):
            return not name_pattern or fnmatch(name, name_pattern)

        if name_pattern and ('/' in name_pattern or '\\' in name_pattern):
            raise StorageError(f'Invalid name pattern: {name_pattern}')
        if name_pattern == '..':
            raise StorageError(f'Path traversal detected: {name_pattern}')

        try:

            def _part_len(path):
                return path.count('/') + 1 if path else 0

            client = self._get_client()
            container_client = client.get_container_client(self._container)

            files = []
            seen_dirs = set() if recursive and include_dirs else None

            blob_prefix = self._get_blob_name(prefix) if prefix else self._prefix
            prefix_part_len = _part_len(blob_prefix) - _part_len(self._prefix)
            list_prefix = f'{blob_prefix.rstrip("/")}/' if blob_prefix else ''

            blob_list = (
                await asyncio.to_thread(container_client.list_blobs, name_starts_with=list_prefix)
                if recursive
                else await asyncio.to_thread(
                    container_client.walk_blobs,
                    name_starts_with=list_prefix,
                    delimiter='/',
                )
            )

            for blob in blob_list:
                # Remove prefix to get relative path
                if self._prefix and blob.name.startswith(self._prefix + '/'):
                    relative_name = blob.name[len(self._prefix) + 1 :]
                elif self._prefix and blob.name.startswith(self._prefix):
                    relative_name = blob.name[len(self._prefix) :]
                else:
                    relative_name = blob.name

                if recursive and include_dirs:
                    parts = relative_name.split('/')
                    for i in range(prefix_part_len + 1, len(parts)):
                        dir_path = '/'.join(parts[:i])
                        if dir_path not in seen_dirs:
                            seen_dirs.add(dir_path)
                            if _match(parts[i - 1]):
                                files.append(dir_path + '/')

                is_dir = relative_name.endswith('/')
                file_name = relative_name.rstrip('/').split('/')[-1]
                if ((include_files and not is_dir) or (include_dirs and is_dir)) and _match(file_name):
                    files.append(relative_name)

            return sorted(files)

        except _transient_errors():
            raise
        except Exception as e:
            raise StorageError(f'Failed to list files with prefix {prefix} from Azure: {e}') from e

    # =========================================================================
    # Handle-Based I/O
    # =========================================================================

    # Azure recommended block size (4 MB)
    _AZURE_BLOCK_SIZE = 4 * 1024 * 1024

    async def open_write(self, filename: str) -> dict:
        """Prepare a staged block upload session."""
        blob_name = self._get_blob_name(filename)
        return {
            'context': {
                'blob_name': blob_name,
                'block_ids': [],
                'block_counter': 0,
                'buffer': bytearray(),
            },
        }

    async def write_chunk(self, filename: str, context, data: bytes) -> int:
        """Buffer data and stage blocks when buffer reaches 4 MB."""
        try:
            context['buffer'].extend(data)
            written = len(data)

            while len(context['buffer']) >= self._AZURE_BLOCK_SIZE:
                chunk = bytes(context['buffer'][: self._AZURE_BLOCK_SIZE])
                await self._stage_block(context, chunk)
                # Only discard from buffer after successful staging
                del context['buffer'][: self._AZURE_BLOCK_SIZE]

            return written
        except Exception as e:
            raise StorageError(f'Failed to write chunk to {filename}: {e}') from e

    async def close_write(self, filename: str, context) -> None:
        """Commit staged blocks or do a simple upload for small files."""
        try:
            client = self._get_client()
            blob_client = client.get_blob_client(
                container=self._container,
                blob=context['blob_name'],
            )
            remaining = bytes(context['buffer'])

            if not context['block_ids']:
                # Small file — no blocks were staged, simple upload
                await asyncio.to_thread(blob_client.upload_blob, remaining, overwrite=True)
            else:
                # Flush remaining buffer as the final block
                if remaining:
                    await self._stage_block(context, remaining)

                await asyncio.to_thread(blob_client.commit_block_list, context['block_ids'])

            # Only clear buffer after successful commit
            context['buffer'].clear()

        except Exception as e:
            raise StorageError(f'Failed to finalize upload for {filename}: {e}') from e

    async def discard_write(self, filename: str, context) -> None:
        """
        Drop the upload uncommitted: the blob keeps the content it had before the open.

        Nothing is called on Azure. A staged block is not part of the blob
        until a block list naming it is committed, and none will be:
        uncommitted blocks expire on their own (Azure garbage-collects them a
        week after the blob's last Put Block, or at its next commit, which
        discards every uncommitted block). The buffer and the block ids are
        dropped here.

        Args:
            filename: Relative path to the file.
            context: The context from ``open_write``.
        """
        context['buffer'].clear()
        context['block_ids'].clear()

    async def open_read(self, filename: str) -> dict:
        """Get blob properties for ranged reads."""
        try:
            client = self._get_client()
            blob_name = self._get_blob_name(filename)
            blob_client = client.get_blob_client(
                container=self._container,
                blob=blob_name,
            )
            properties = await asyncio.to_thread(blob_client.get_blob_properties)
            size = properties.size
            return {'context': {'blob_name': blob_name}, 'size': size}
        except Exception as e:
            if 'BlobNotFound' in str(e) or 'ResourceNotFound' in str(e):
                raise StorageNotFoundError(f'File not found: {filename}')
            raise StorageError(f'Failed to open {filename} for reading: {e}') from e

    @_retried
    async def read_chunk(self, filename: str, context, offset: int, length: int = 4_194_304) -> bytes:
        """Read a range of bytes from Azure Blob, retried on a transient failure as read_file is (a ranged read is idempotent)."""
        try:
            client = self._get_client()
            blob_client = client.get_blob_client(
                container=self._container,
                blob=context['blob_name'],
            )
            data = await asyncio.to_thread(lambda: blob_client.download_blob(offset=offset, length=length).readall())
            return data
        except _transient_errors():
            # Let these bubble up for retry
            raise
        except Exception as e:
            error_str = str(e)
            if 'InvalidRange' in error_str or '416' in error_str:
                return b''
            raise StorageError(f'Failed to read chunk from {filename}: {e}') from e

    async def close_read(self, filename: str, context) -> None:
        """No-op — Azure reads are stateless."""
        pass

    async def get_file_info(self, filename: str) -> dict:
        """Get file size and modification time via get_blob_properties."""
        try:
            client = self._get_client()
            blob_name = self._get_blob_name(filename)
            blob_client = client.get_blob_client(
                container=self._container,
                blob=blob_name,
            )
            properties = await asyncio.to_thread(blob_client.get_blob_properties)
            return {
                'size': properties.size,
                'modified': properties.last_modified.timestamp(),
            }
        except Exception as e:
            if 'BlobNotFound' in str(e) or 'ResourceNotFound' in str(e):
                raise StorageNotFoundError(f'File not found: {filename}')
            raise StorageError(f'Failed to get file info for {filename}: {e}') from e

    async def _stage_block(self, context: dict, data: bytes) -> None:
        """Stage a single block and record its ID."""
        import base64

        client = self._get_client()
        blob_client = client.get_blob_client(
            container=self._container,
            blob=context['blob_name'],
        )
        block_id = base64.b64encode(f'block-{context["block_counter"]:06d}'.encode()).decode()
        await asyncio.to_thread(blob_client.stage_block, block_id=block_id, data=data)
        context['block_ids'].append(block_id)
        context['block_counter'] += 1

    # =========================================================================
    # URL Generation
    # =========================================================================

    async def get_url(
        self, filename: str, expires_in: int = 3600, content_disposition: Optional[str] = None
    ) -> str | None:
        """
        Generate a SAS URL for direct browser access to an Azure blob.

        Args:
            filename: Relative store path.
            expires_in: URL validity in seconds.
            content_disposition: Optional ``Content-Disposition`` header value
                (e.g. ``attachment; filename="report.pdf"``). Signed into the
                SAS so it survives cross-origin, where the browser
                ``<a download>`` hint is ignored.
        """
        from datetime import datetime, timedelta, timezone

        blob_name = self._get_blob_name(filename)
        try:
            from azure.storage.blob import generate_blob_sas, BlobSasPermissions

            # Extract account name and key for SAS generation
            account_name = self._account_name
            account_key = self._account_key

            if not account_name or not account_key:
                # If using connection string, parse account name and key from it
                if self._connection_string:
                    parts = dict(p.split('=', 1) for p in self._connection_string.split(';') if '=' in p)
                    account_name = parts.get('AccountName')
                    account_key = parts.get('AccountKey')

            if not account_name or not account_key:
                return None  # Cannot generate SAS without credentials

            sas_token = generate_blob_sas(
                account_name=account_name,
                container_name=self._container,
                blob_name=blob_name,
                account_key=account_key,
                permission=BlobSasPermissions(read=True),
                expiry=datetime.now(timezone.utc) + timedelta(seconds=expires_in),
                content_disposition=content_disposition,
            )

            # Derive the base URL from the actual blob client rather than a
            # hardcoded host. This yields the correct scheme/host (custom,
            # sovereign, or Azurite endpoints from the connection string) and a
            # properly URL-encoded blob path, then append the SAS query string.
            client = self._get_client()
            blob_client = client.get_blob_client(
                container=self._container,
                blob=blob_name,
            )
            blob_url = f'{blob_client.url}?{sas_token}'
            return blob_url
        except ImportError:
            raise StorageError('Azure SDK not installed. Install with: pip install azure-storage-blob')
        except Exception as e:
            raise StorageError(f'Failed to generate SAS URL: {e}') from e

    # =========================================================================
    # Private Methods
    # =========================================================================

    def _get_client(self):
        """Get or create Azure Blob Service client."""
        if self._blob_service_client is None:
            try:
                from azure.storage.blob import BlobServiceClient

                if self._connection_string:
                    self._blob_service_client = BlobServiceClient.from_connection_string(self._connection_string)
                elif self._account_name and self._account_key:
                    from azure.core.credentials import AzureNamedKeyCredential

                    account_url = f'https://{self._account_name}.blob.core.windows.net'
                    credential = AzureNamedKeyCredential(self._account_name, self._account_key)
                    self._blob_service_client = BlobServiceClient(
                        account_url=account_url,
                        credential=credential,
                    )
                else:
                    raise StorageError('Azure credentials not provided')

            except ImportError:
                raise StorageError('Azure SDK not installed. Install with: pip install azure-storage-blob')
            except Exception as e:
                raise StorageError(f'Failed to create Azure client: {e}') from e

        return self._blob_service_client

    def _get_blob_name(self, path: str) -> str:
        """Convert relative path to blob name."""
        import posixpath

        path = path.replace('\\', '/')
        if self._prefix:
            full_name = posixpath.normpath(f'{self._prefix}/{path}')
            # Ensure the resolved name stays within the prefix
            if not full_name.startswith(self._prefix + '/') and full_name != self._prefix:
                raise StorageError(f'Path traversal detected: {path}')
        else:
            full_name = posixpath.normpath(path)
            # This isn't a path traversal case, but let's still raise
            # an error to ensure consistency across all providers
            if full_name.startswith('../') or full_name == '..':
                raise StorageError(f'Path traversal detected: {path}')
        return full_name
