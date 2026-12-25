"""AWS S3 storage implementation."""

import asyncio
from fnmatch import fnmatch
import json
import uuid
from typing import Optional
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception_type
from ...store import (
    PROBE_TIMEOUT_SECONDS,
    call_within,
    STORE_MAX_RETRY_ATTEMPTS,
    IStore,
    StorageError,
    StorageNotFoundError,
    StoreUnavailable,
    VersionMismatchError,
    redact_store_name,
    split_store_target,
    store_display_name,
    store_display_url,
)

# botocore raises its OWN exception types for transport failures, and none of
# them inherit from the builtin `ConnectionError` or `TimeoutError`:
#
#     EndpointConnectionError  builtin ConnectionError = False
#     ConnectTimeoutError      builtin ConnectionError = False
#     ReadTimeoutError         builtin ConnectionError = False
#
# So a retry tuple of `(ConnectionError, TimeoutError)` matches nothing boto
# actually raises. Every real S3 transport failure fell through to the bare
# `except Exception`, got wrapped in StorageError, and Tenacity never saw it —
# the retry logic in this module had never once retried the failure it exists
# for.
#
# Two base classes cover the family: botocore's own `ConnectionError` (parent of
# EndpointConnectionError, ConnectTimeoutError, ProxyConnectionError, SSLError)
# and `HTTPClientError` (parent of ReadTimeoutError, ConnectionClosedError,
# ResponseStreamingError). `IncompleteReadError` sits under neither and is added
# by name — a truncated body is exactly the transient case worth another try.
#
# `EndpointResolutionError` is deliberately NOT retried. It is nearly always a
# misconfigured region or endpoint, and retrying a config error only delays the
# message that would have explained it.
#
# The import is GUARDED because boto3 is optional here (e.g. unit tests that
# import this module directly with mocked clients without installing boto3).
# `_get_client()` handles a missing boto3 with a readable error at call time;
# a hard import here would replace it with an ImportError at import time.
try:
    from botocore.exceptions import (
        ConnectionError as _BotoConnectionError,
        HTTPClientError as _BotoHTTPClientError,
        IncompleteReadError as _BotoIncompleteReadError,
    )

    _BOTO_TRANSIENT: tuple = (_BotoConnectionError, _BotoHTTPClientError, _BotoIncompleteReadError)
except ImportError:  # pragma: no cover - boto3 not installed; S3 is unusable anyway
    _BOTO_TRANSIENT = ()

# One tuple, used by every retry decorator and every pass-through `except` in
# this file, so the two can never disagree about what counts as transient.
TRANSIENT_ERRORS: tuple = (ConnectionError, TimeoutError) + _BOTO_TRANSIENT


class _Attempts:
    """What one call of a conditional put knows across its retries: whether an earlier attempt may have landed."""

    def __init__(self) -> None:
        """No attempt has failed in transit yet."""
        self.maybe_landed = False


class S3Store(IStore):
    """
    AWS S3 storage implementation.

    Uses in-memory buffering since S3 doesn't support true append operations.
    """

    atomic_conditional_writes = True
    # The DeleteObject carries If-Match, but an S3-compatible endpoint may ignore it (delete_file's
    # docstring), so FileStore still coordinates a conditional delete against conditional writes
    atomic_conditional_delete = False

    # =========================================================================
    # Nested Classes
    # =========================================================================

    class _RaceConditionError(Exception):
        """Internal exception to trigger retry on race condition (file deleted externally)."""

    class _ConditionalConflictError(Exception):
        """Internal exception to trigger a retry: S3 answered a conditional write 409 ConditionalRequestConflict."""

    # =========================================================================
    # Initialization
    # =========================================================================

    def __init__(self, url: str, secret_key: Optional[str] = None):
        """Initialize S3 storage."""
        super().__init__(url, secret_key)

        if not url.startswith('s3://'):
            raise ValueError(f'Invalid S3 URL: {store_display_url(url)}')

        path_part = url[len('s3://') :]
        # Keep any userinfo (including raw '/') inside the bucket name so it is masked instead of spilling into the
        # prefix; also strip a trailing '/' on the prefix so keys remain under ``<prefix>/``
        self._bucket, self._prefix = split_store_target(path_part, allow_legacy_s3=True)

        # Parse credentials
        self._access_key_id = None
        self._secret_access_key = None
        self._region = 'us-east-1'
        self._endpoint = None

        # Only parse secret_key if it's provided and not empty
        # Empty string or None will fall back to AWS credential chain (credentials file, env vars, IAM roles)
        if secret_key and secret_key.strip():
            try:
                creds = json.loads(secret_key)
                self._access_key_id = creds.get('access_key_id')
                self._secret_access_key = creds.get('secret_access_key')
                self._region = creds.get('region', 'us-east-1')
                self._endpoint = creds.get('endpoint')
            except json.JSONDecodeError:
                raise ValueError('Invalid S3 credentials format (expected JSON)')

        self._s3_client = None

    # =========================================================================
    # Public Methods (IStore Interface Implementation)
    # =========================================================================

    async def probe(self) -> None:
        """
        Check that the bucket exists and this server may use it: write, read back and delete one object.

        The requests are the store's own run-time ones, under the store's own prefix: ``PutObject`` of a small
        object named ``.store-probe-<random>``, ``GetObject`` of it (its bytes must come back unchanged), and
        ``DeleteObject``. An identity with exactly the object permissions the store uses on its prefix passes; one
        that may read or list but not write is refused here, not at the first write. Nothing at bucket or account
        level (``HeadBucket``, ``ListAllMyBuckets``, ``CreateBucket``) is asked. The requests go on a client of
        their own bounded to ``PROBE_TIMEOUT_SECONDS`` to connect and read with one attempt each, on a thread of
        their own, and the whole probe is held to ``PROBE_TIMEOUT_SECONDS`` (``call_within``: a call still blocked
        then does not hold the start). An object whose read or delete failed is deleted once more, as far as the
        identity may.

        The answer is classed by S3's error code:
        - ``NoSuchBucket`` (or a 404) on the write: the bucket is missing; refused as missing.
        - anything else (``AccessDenied``, a key S3 does not know, a signature it refuses, an expired token, no
          credentials, a transport failure, other bytes read back, no answer in time): refused, the reason naming
          the request that failed (``could not write a test object (<key>): AccessDenied: ...``).

        Raises:
            StoreUnavailable: The bucket does not exist, or could not be written, read or deleted.
        """
        what = f'The store bucket {store_display_name(self._bucket)}'
        key = self._get_key(f'.store-probe-{uuid.uuid4().hex}')
        body = b'rocketride store probe'
        # The request in progress, so a failure names it
        step = {'name': f'write a test object ({key})', 'first': True}

        def round_trip() -> None:
            """Write the test object, read it back and delete it, on a client of the probe's own.

            Runs on a worker thread (``call_within``). ``step`` names the request
            in progress, for the refusal. A failure after the write deletes the
            object once more before raising.

            Raises:
                Exception: What the failed request raised (the SDK's error, or the connection's).
                StorageError: The object read back held other bytes than were written.
            """
            from botocore.config import Config

            # The probe's own client: bounded strictly above PROBE_TIMEOUT_SECONDS with one attempt, so a slow-but-working
            # store passes while call_within deterministically wins the overall deadline on a hung request
            sdk_timeout = PROBE_TIMEOUT_SECONDS + 1
            config = Config(
                connect_timeout=sdk_timeout,
                read_timeout=sdk_timeout,
                retries={'mode': 'standard', 'total_max_attempts': 1},
            )
            client = self._new_client(config)

            # Write: the request a missing bucket or a read-only identity fails
            client.put_object(Bucket=self._bucket, Key=key, Body=body)
            step.update(name='read the test object back', first=False)
            try:
                # Read it back: the bytes must be the ones written, or the store does not keep what it is given
                read = client.get_object(Bucket=self._bucket, Key=key)['Body'].read()
                if bytes(read) != body:
                    raise StorageError(f'it held {len(read)} bytes, not the {len(body)} written')

                # Delete: the store deletes files at run time, and the probe leaves nothing behind
                step['name'] = 'delete the test object'
                client.delete_object(Bucket=self._bucket, Key=key)
            except Exception:
                # The object may still be there: one more delete, whose own failure the first failure outranks
                try:
                    client.delete_object(Bucket=self._bucket, Key=key)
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
            response = getattr(e, 'response', None)
            error = response.get('Error', {}) if isinstance(response, dict) else {}
            code = str(error.get('Code') or '')

            # Only the first request tells a missing bucket: a 404 later is the object, not the bucket
            if step['first'] and code in ('404', 'NoSuchBucket', 'NotFound'):
                raise StoreUnavailable(what, missing=True) from None

            # The reason is S3's code and message, or the error's own type and text
            if code:
                message = str(error.get('Message') or '').strip()
                detail = f'{code}: {message}' if message else code
            else:
                detail = f'{type(e).__name__}: {e}'
            reason = f'could not {step["name"]}: {detail}'

            # The SDK can quote the bucket value whole (raw or percent-encoded, e.g. a ParamValidationError); a URL
            # that carries credentials before the bucket name would put them in the sentence, so mask them there too
            reason = redact_store_name(reason, self._bucket)
            raise StoreUnavailable(what, missing=False, reason=reason) from None

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type(TRANSIENT_ERRORS),
        reraise=True,
    )
    async def write_file(self, filename: str, data: str) -> None:
        """
        Write data to S3 with retry logic.

        Retries with exponential backoff on connection or timeout errors.
        """
        try:
            client = self._get_client()
            key = self._get_key(filename)

            await asyncio.to_thread(client.put_object, Bucket=self._bucket, Key=key, Body=data.encode('utf-8'))

        except TRANSIENT_ERRORS:
            # Let these bubble up for retry
            raise
        except Exception as e:
            raise StorageError(f'Failed to write file {filename} to S3: {e}') from e

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type(TRANSIENT_ERRORS),
        reraise=True,
    )
    async def read_file(self, filename: str) -> str:
        """
        Read data from S3 with retry logic.

        Retries with exponential backoff on connection or timeout errors.
        """
        try:
            client = self._get_client()
            key = self._get_key(filename)

            def _read():
                response = client.get_object(Bucket=self._bucket, Key=key)
                return response['Body'].read()

            data = await asyncio.to_thread(_read)
            return data.decode('utf-8')

        except TRANSIENT_ERRORS:
            # Let these bubble up for retry
            raise
        except Exception as e:
            # Check for NoSuchKey exception (can be ClientError with 'NoSuchKey' in message or class name)
            if self._is_no_such_key_error(e):
                raise StorageNotFoundError(f'File not found: {filename}')
            raise StorageError(f'Failed to read file {filename} from S3: {e}') from e

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type(TRANSIENT_ERRORS),
        reraise=True,
    )
    async def write_bytes(self, filename: str, data: bytes) -> None:
        """
        Write binary data to S3 with retry logic.

        Overrides the base implementation, which routes bytes through
        ``str`` via latin-1 and would re-encode them as UTF-8 on the way
        out -- doubling every byte above 0x7F in the stored object.
        """
        try:
            client = self._get_client()
            key = self._get_key(filename)

            await asyncio.to_thread(client.put_object, Bucket=self._bucket, Key=key, Body=data)

        except TRANSIENT_ERRORS:
            # Let these bubble up for retry
            raise
        except Exception as e:
            raise StorageError(f'Failed to write file {filename} to S3: {e}') from e

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type(TRANSIENT_ERRORS),
        reraise=True,
    )
    async def read_bytes(self, filename: str) -> bytes:
        """
        Read binary data from S3 with retry logic.

        Overrides the base implementation, which calls :meth:`read_file`
        and therefore UTF-8 decodes the object body. Any object that is
        not valid UTF-8 -- a zip, an image, a font -- raises
        ``UnicodeDecodeError`` there before the caller sees a byte.
        """
        try:
            client = self._get_client()
            key = self._get_key(filename)

            def _read():
                response = client.get_object(Bucket=self._bucket, Key=key)
                return response['Body'].read()

            return await asyncio.to_thread(_read)

        except TRANSIENT_ERRORS:
            # Let these bubble up for retry
            raise
        except Exception as e:
            if self._is_no_such_key_error(e):
                raise StorageNotFoundError(f'File not found: {filename}')
            raise StorageError(f'Failed to read file {filename} from S3: {e}') from e

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type(TRANSIENT_ERRORS),
        reraise=True,
    )
    async def read_file_with_metadata(self, filename: str) -> tuple:
        """
        Read data from S3 with ETag metadata.

        Returns tuple of (content, etag)
        """
        try:
            client = self._get_client()
            key = self._get_key(filename)

            def _read():
                response = client.get_object(Bucket=self._bucket, Key=key)
                data = response['Body'].read()
                return data, response.get('ETag', '').strip('"')

            data, etag = await asyncio.to_thread(_read)
            return (data.decode('utf-8'), etag)

        except TRANSIENT_ERRORS:
            raise
        except Exception as e:
            # Check for NoSuchKey exception (can be ClientError with 'NoSuchKey' in message or class name)
            if self._is_no_such_key_error(e):
                raise StorageNotFoundError(f'File not found: {filename}')
            raise StorageError(f'Failed to read file {filename} from S3: {e}') from e

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type(TRANSIENT_ERRORS + (_RaceConditionError,)),
        reraise=True,
    )
    async def write_file_atomic(self, filename: str, data: str, expected_version: Optional[str] = None) -> str:
        """
        Write data to S3 atomically with ETag check.

        Uses S3's conditional write with If-Match header for atomicity.

        If expected_version is provided but the file was deleted externally,
        the file will be recreated (graceful handling of stale version references).
        Retries automatically on connection errors, timeouts, and race conditions.
        """
        try:
            client = self._get_client()
            key = self._get_key(filename)

            # Check if file exists - expected_version is REQUIRED for updates
            file_exists = False
            try:
                await asyncio.to_thread(client.head_object, Bucket=self._bucket, Key=key)
                file_exists = True
            except Exception as e:
                # Check if it's a NoSuchKey error (file doesn't exist)
                if not self._is_no_such_key_error(e):
                    # Some other error occurred
                    raise

            if file_exists and expected_version is None:
                raise StorageError(f'Expected version is required when updating existing file: {filename}')

            put_kwargs = {
                'Bucket': self._bucket,
                'Key': key,
                'Body': data.encode('utf-8'),
            }

            # Only use conditional put if file exists AND expected_version is provided
            # If expected_version is provided but file doesn't exist (was deleted externally),
            # we just create the file without the IfMatch condition
            if expected_version is not None and file_exists:
                put_kwargs['IfMatch'] = expected_version

            try:
                response = await asyncio.to_thread(lambda: client.put_object(**put_kwargs))
            except Exception as put_error:
                # Handle race condition: file was deleted between head_object and put_object
                # When IfMatch is used but key doesn't exist, S3 returns NoSuchKey
                if self._is_no_such_key_error(put_error) and expected_version is not None:
                    # File state changed - trigger tenacity retry
                    raise self._RaceConditionError(
                        f'Race condition detected for {filename}: file deleted between check and write'
                    ) from put_error
                raise

            new_etag = response.get('ETag', '').strip('"')
            return new_etag

        except TRANSIENT_ERRORS + (self._RaceConditionError,):
            # Let tenacity handle retries
            raise
        except Exception as e:
            # Check for PreconditionFailed (version mismatch)
            # Can be ClientError with 'PreconditionFailed' in message, or HTTP 412
            if 'PreconditionFailed' in str(e) or '412' in str(e):
                raise VersionMismatchError(
                    filename=filename,
                    expected_version=expected_version,
                ) from e
            raise StorageError(f'Failed to write file {filename} to S3: {e}') from e

    async def write_bytes_if_absent(self, filename: str, data: bytes) -> bool:
        """
        Create an object holding ``data`` only when none has the key, atomically.

        One conditional ``PutObject`` with ``If-None-Match: *`` (S3 conditional
        writes): S3 stores the object only when no object has the key and
        answers 412 PreconditionFailed otherwise; of racing conditional writes
        the first to finish wins and every other gets 412. A 409
        ConditionalRequestConflict (a conflicting operation on the key during
        the write) is retried, as the S3 API says to. An S3-compatible endpoint
        holds the guarantee only when it implements conditional writes.

        A transient failure is retried, and the attempt that failed may have
        landed: a 412 to a LATER attempt of this same call is then read back
        (``_retried_own_write``), and exactly this call's bytes in place are
        this call's create. A 412 to the first attempt is always another
        writer's object, whatever it holds: of two callers with equal bytes,
        one creates and the other gets False.

        Returns:
            True when this call created the object; False when one was already there.

        Raises:
            StorageError: If the write fails for any other reason.
        """
        return await self._write_bytes_if_absent(filename, data, _Attempts())

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type(TRANSIENT_ERRORS + (_ConditionalConflictError,)),
        reraise=True,
    )
    async def _write_bytes_if_absent(self, filename: str, data: bytes, attempts: '_Attempts') -> bool:
        """One attempt of ``write_bytes_if_absent`` (the retry runs it again with the same ``attempts`` note)."""
        try:
            # 1. The conditional put: S3 itself decides between racing writers
            client = self._get_client()
            key = self._get_key(filename)
            try:
                await asyncio.to_thread(
                    client.put_object, Bucket=self._bucket, Key=key, Body=bytes(data), IfNoneMatch='*'
                )
            except Exception as e:
                # 2. 412: an object has the key and is left as it is, unless an earlier attempt of THIS call may
                #    have put it there; 409: try again; a transport failure: try again, noting it may have landed
                status, code = self._error_status(e)
                if status == 412 or code == 'PreconditionFailed':
                    return attempts.maybe_landed and await self._retried_own_write(key, data) is not None
                if status == 409 or code == 'ConditionalRequestConflict':
                    raise self._ConditionalConflictError(f'Conditional write of {filename} conflicted') from e
                if isinstance(e, TRANSIENT_ERRORS):
                    attempts.maybe_landed = True
                raise
            return True

        except TRANSIENT_ERRORS + (self._ConditionalConflictError,):
            # Let tenacity handle retries
            raise
        except StorageError:
            raise
        except Exception as e:
            raise StorageError(f'Failed to create file {filename} in S3: {e}') from e

    async def write_object_if_version(self, filename: str, data: bytes, expected_version: str) -> str:
        """
        Replace the object with ``data`` only while its ETag is ``expected_version``; an absent key is a mismatch.

        One conditional ``PutObject`` with ``If-Match`` (S3 conditional
        writes): S3 stores the bytes only when the object's ETag still matches
        and answers 412 PreconditionFailed otherwise, and 404 NoSuchKey when no
        object has the key; both are a mismatch, and nothing is written. Unlike
        ``write_file_atomic`` there is no existence check first and no
        recreate. A 409 ConditionalRequestConflict is retried, as the S3 API
        says to. A transient failure is retried like this store's other
        writes, and the attempt that failed may have landed: the retry then
        finds the new ETag and is refused. Only then, a 412 to a LATER attempt
        of this same call, is the object read back (``_retried_own_write``):
        exactly this call's bytes in place are this call's write, and their
        ETag is answered. A 412 to the first attempt is always a mismatch,
        whatever the object holds. An S3-compatible endpoint holds the
        guarantee only when it implements conditional writes.

        Returns:
            The new ETag, without its quotes (as ``read_file_with_metadata`` answers it).

        Raises:
            VersionMismatchError: If the key is absent or at another ETag; nothing was written.
            StorageError: If the write fails for any other reason.
        """
        return await self._write_object_if_version(filename, data, expected_version, _Attempts())

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type(TRANSIENT_ERRORS + (_ConditionalConflictError,)),
        reraise=True,
    )
    async def _write_object_if_version(
        self, filename: str, data: bytes, expected_version: str, attempts: '_Attempts'
    ) -> str:
        """One attempt of ``write_object_if_version`` (the retry runs it again with the same ``attempts`` note)."""
        try:
            # 1. The conditional put: S3 itself decides between racing writers
            client = self._get_client()
            key = self._get_key(filename)
            try:
                response = await asyncio.to_thread(
                    client.put_object, Bucket=self._bucket, Key=key, Body=bytes(data), IfMatch=expected_version
                )
            except Exception as e:
                # 2. Another ETag, or no object at all: refused, nothing written; 409: try again
                # From S3's parsed answer only (status and code), never from the message text, which can hold a
                # key that merely contains '404' (the text match _is_no_such_key_error falls back to)
                status, code = self._error_status(e)
                if status == 412 or code == 'PreconditionFailed':
                    # An earlier attempt of THIS call that failed in transit may have landed: its bytes are its write
                    own = await self._retried_own_write(key, data) if attempts.maybe_landed else None
                    if own is not None:
                        return own
                    raise VersionMismatchError(filename=filename, expected_version=expected_version) from e
                if status == 404 or code in ('NoSuchKey', 'NotFound'):
                    raise VersionMismatchError(filename=filename, expected_version=expected_version) from e
                if status == 409 or code == 'ConditionalRequestConflict':
                    raise self._ConditionalConflictError(f'Conditional write of {filename} conflicted') from e
                if isinstance(e, TRANSIENT_ERRORS):
                    attempts.maybe_landed = True
                raise
            return str(response.get('ETag', '')).strip('"')

        except TRANSIENT_ERRORS + (self._ConditionalConflictError,):
            # Let tenacity handle retries
            raise
        except StorageError:
            raise
        except Exception as e:
            raise StorageError(f'Failed to write file {filename} to S3: {e}') from e

    async def _retried_own_write(self, key: str, data: bytes) -> Optional[str]:
        """
        After a refused retry of a conditional put: the object's ETag when it holds exactly ``data``, else None.

        Called only when an earlier attempt of the same call failed in transit
        (``_Attempts.maybe_landed``) and a later one was refused with 412: that
        refusal may be over this call's own first attempt. The object holding
        exactly the bytes this call sent is this call's write. A failed read is
        None (the refusal stands).
        """
        try:

            def _read() -> tuple:
                response = self._get_client().get_object(Bucket=self._bucket, Key=key)
                return response['Body'].read(), str(response.get('ETag', '')).strip('"')

            stored, etag = await asyncio.to_thread(_read)
        except Exception:
            return None
        return etag if stored == bytes(data) else None

    @staticmethod
    def _error_status(e: Exception) -> tuple:
        """The HTTP status and error code S3 answered with (a botocore ClientError's response), or (None, '')."""
        # A ClientError carries S3's answer as parsed fields; any other exception carries none
        response = getattr(e, 'response', None)
        if not isinstance(response, dict):
            return None, ''
        status = (response.get('ResponseMetadata') or {}).get('HTTPStatusCode')
        return status, str((response.get('Error') or {}).get('Code') or '')

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type(TRANSIENT_ERRORS),
        reraise=True,
    )
    async def delete_file(self, filename: str, expected_version: Optional[str] = None) -> None:
        """
        Delete file from S3 with optional ETag check.

        With ``expected_version`` the ``DeleteObject`` itself carries
        ``If-Match`` (S3 conditional deletes): S3 deletes the object only while
        its ETag still matches and answers 412 PreconditionFailed otherwise, so
        a writer that replaced the object after the ``HeadObject`` check keeps
        its object. A version that no longer matches, at the check or at the
        delete, is refused (``VersionMismatchError``) and nothing is deleted.
        An S3-compatible endpoint holds that guarantee only when it implements
        conditional deletes.
        """
        try:
            client = self._get_client()
            key = self._get_key(filename)

            # Verify file exists first
            try:
                head_response = await asyncio.to_thread(client.head_object, Bucket=self._bucket, Key=key)
                current_etag = head_response.get('ETag', '').strip('"')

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
                # Check for NotFound/NoSuchKey (can be ClientError with error code in message)
                if self._is_no_such_key_error(e):
                    raise StorageNotFoundError(f'File not found: {filename}')
                raise

            # Delete the file; with a version, only while the object is still at it
            if expected_version is None:
                await asyncio.to_thread(client.delete_object, Bucket=self._bucket, Key=key)
                return
            try:
                await asyncio.to_thread(client.delete_object, Bucket=self._bucket, Key=key, IfMatch=expected_version)
            except Exception as e:
                status, code = self._error_status(e)
                if status == 412 or code == 'PreconditionFailed':
                    raise VersionMismatchError(filename=filename, expected_version=expected_version) from e
                if status == 404 or code in ('NoSuchKey', 'NotFound'):
                    raise StorageNotFoundError(f'File not found: {filename}') from e
                raise

        except TRANSIENT_ERRORS:
            raise
        except StorageError:
            raise
        except Exception as e:
            raise StorageError(f'Failed to delete file {filename} from S3: {e}') from e

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type(TRANSIENT_ERRORS),
        reraise=True,
    )
    async def move_file(self, src: str, dst: str) -> None:
        """Move an object onto ``dst``, replacing it if it exists.

        ``CopyObject`` runs inside S3 and the destination key is replaced only once the copy
        has succeeded, so a failure leaves the old object as it was.

        Args:
            src: Source path, relative to the store prefix.
            dst: Destination path, relative to the store prefix.

        Raises:
            StorageError: If the source is missing or the move fails.
        """
        try:
            client = self._get_client()
            src_key = self._get_key(src)
            dst_key = self._get_key(dst)
            try:
                await asyncio.to_thread(
                    client.copy_object,
                    Bucket=self._bucket,
                    Key=dst_key,
                    CopySource={'Bucket': self._bucket, 'Key': src_key},
                )
            except Exception as e:
                if self._is_no_such_key_error(e):
                    raise StorageNotFoundError(f'File not found: {src}')
                raise
            await asyncio.to_thread(client.delete_object, Bucket=self._bucket, Key=src_key)
        except TRANSIENT_ERRORS:
            raise
        except StorageError:
            raise
        except Exception as e:
            raise StorageError(f'Failed to move {src} to {dst} in S3: {e}') from e

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type(TRANSIENT_ERRORS),
        reraise=True,
    )
    async def list_files(self, prefix: str = '') -> list:
        """
        List all files in S3 with given prefix.
        """
        try:
            client = self._get_client()
            key_prefix = self._get_key(prefix) if prefix else self._prefix

            def _list():
                result = []
                paginator = client.get_paginator('list_objects_v2')
                page_kwargs = {'Bucket': self._bucket}
                if key_prefix:
                    page_kwargs['Prefix'] = key_prefix
                for page in paginator.paginate(**page_kwargs):
                    if 'Contents' in page:
                        for obj in page['Contents']:
                            k = obj['Key']
                            if self._prefix and k.startswith(self._prefix + '/'):
                                relative_key = k[len(self._prefix) + 1 :]
                            elif self._prefix and k.startswith(self._prefix):
                                relative_key = k[len(self._prefix) :]
                            else:
                                relative_key = k
                            result.append(relative_key)
                return sorted(result)

            return await asyncio.to_thread(_list)

        except TRANSIENT_ERRORS:
            raise
        except Exception as e:
            raise StorageError(f'Failed to list files with prefix {prefix} from S3: {e}') from e

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type(TRANSIENT_ERRORS),
        reraise=True,
    )
    async def list_entries(
        self,
        prefix: str = '',
        *,
        recursive: bool = True,
        include_files: bool = True,
        include_dirs: bool = True,
        name_pattern: Optional[str] = None,
    ) -> list:
        try:
            if name_pattern and ('/' in name_pattern or '\\' in name_pattern):
                raise StorageError(f'Invalid name pattern: {name_pattern}')
            if name_pattern == '..':
                raise StorageError(f'Path traversal detected: {name_pattern}')

            def _part_len(path):
                return path.count('/') + 1 if path else 0

            client = self._get_client()
            key_prefix = self._get_key(prefix) if prefix else self._prefix
            prefix_part_len = _part_len(key_prefix) - _part_len(self._prefix)

            def _match(name):
                return not name_pattern or fnmatch(name, name_pattern)

            def _iter_keys():
                paginator = client.get_paginator('list_objects_v2')
                page_kwargs = {'Bucket': self._bucket}
                if key_prefix:
                    page_kwargs['Prefix'] = key_prefix + '/'
                if not recursive:
                    page_kwargs['Delimiter'] = '/'

                for page in paginator.paginate(**page_kwargs):
                    if include_dirs and not recursive:
                        for prefix in page.get('CommonPrefixes', []):
                            yield prefix['Prefix']

                    for obj in page.get('Contents', []):
                        yield obj['Key']

            def _list_entries():
                files = []
                dirs = set() if include_dirs else None

                for key in _iter_keys():
                    store_root = (self._prefix + '/') if self._prefix else ''
                    rel = key[len(store_root) :] if store_root and key.startswith(store_root) else key
                    if not rel:  # key equals the prefix itself (directory marker object)
                        continue

                    if rel.endswith('/'):
                        if include_dirs and _match(rel.rstrip('/').split('/')[-1]):
                            dirs.add(rel)

                    else:
                        parts = rel.split('/')

                        if include_dirs:
                            for i in range(prefix_part_len + 1, len(parts)):
                                if _match(parts[i - 1]):
                                    dir = '/'.join(parts[:i]) + '/'
                                    dirs.add(dir)

                        if include_files and _match(parts[-1]):
                            files.append(rel)

                return sorted(files + (list(dirs) if include_dirs else []))

            return await asyncio.to_thread(_list_entries)

        except TRANSIENT_ERRORS:
            raise
        except Exception as e:
            raise StorageError(f'Failed to list entries with prefix {prefix} from S3: {e}') from e

    # =========================================================================
    # Handle-Based I/O
    # =========================================================================

    # S3 minimum part size (5 MB) — all parts except the last must be >= this
    _S3_MIN_PART_SIZE = 5 * 1024 * 1024

    async def open_write(self, filename: str) -> dict:
        """Prepare a write session. Multipart upload is deferred until needed."""
        try:
            key = self._get_key(filename)
            return {
                'context': {
                    'key': key,
                    'upload_id': None,
                    'parts': [],
                    'part_number': 1,
                    'buffer': bytearray(),
                },
            }
        except Exception as e:
            raise StorageError(f'Failed to prepare upload for {filename}: {e}') from e

    async def write_chunk(self, filename: str, context, data: bytes) -> int:
        """Buffer data and flush as S3 parts when buffer reaches 5 MB."""
        try:
            context['buffer'].extend(data)
            written = len(data)

            # Flush parts while buffer is large enough
            while len(context['buffer']) >= self._S3_MIN_PART_SIZE:
                # Lazily create multipart upload on first flush
                if context['upload_id'] is None:
                    client = self._get_client()
                    response = await asyncio.to_thread(
                        client.create_multipart_upload, Bucket=self._bucket, Key=context['key']
                    )
                    context['upload_id'] = response['UploadId']

                chunk = bytes(context['buffer'][: self._S3_MIN_PART_SIZE])
                await self._upload_part(context, chunk)
                del context['buffer'][: self._S3_MIN_PART_SIZE]

            return written
        except Exception as e:
            raise StorageError(f'Failed to write chunk to {filename}: {e}') from e

    async def close_write(self, filename: str, context) -> None:
        """Finalize the upload — single put_object if small, complete multipart otherwise."""
        try:
            client = self._get_client()
            remaining = bytes(context['buffer'])
            context['buffer'].clear()

            if context['upload_id'] is None:
                # No multipart was started — simple put_object
                await asyncio.to_thread(client.put_object, Bucket=self._bucket, Key=context['key'], Body=remaining)
            else:
                # Flush remaining buffer as the final part (can be < 5 MB)
                if remaining:
                    await self._upload_part(context, remaining)

                await asyncio.to_thread(
                    client.complete_multipart_upload,
                    Bucket=self._bucket,
                    Key=context['key'],
                    UploadId=context['upload_id'],
                    MultipartUpload={'Parts': context['parts']},
                )
        except Exception as e:
            # Best-effort abort on failure (only if multipart was started)
            if context.get('upload_id'):
                try:
                    await asyncio.to_thread(
                        self._get_client().abort_multipart_upload,
                        Bucket=self._bucket,
                        Key=context['key'],
                        UploadId=context['upload_id'],
                    )
                except Exception:
                    pass
            raise StorageError(f'Failed to finalize upload for {filename}: {e}') from e

    async def discard_write(self, filename: str, context) -> None:
        """
        Drop the upload uncommitted: the object keeps the content it had before the open.

        Below the first 5 MB nothing has reached S3 (the bytes wait in the
        buffer), so dropping the buffer is all. Past it a multipart upload was
        started: it is aborted, so its parts are never completed into the
        object and stop being stored.

        Args:
            filename: Relative path to the file.
            context: The context from ``open_write``.

        Raises:
            StorageError: If the abort fails. The object is untouched either way; the parts
                then stay until the bucket's rule for incomplete multipart uploads removes them.
        """
        context['buffer'].clear()
        upload_id = context.get('upload_id')
        if upload_id is None:
            return
        try:
            await asyncio.to_thread(
                self._get_client().abort_multipart_upload,
                Bucket=self._bucket,
                Key=context['key'],
                UploadId=upload_id,
            )
        except Exception as e:
            raise StorageError(f'Failed to abort the upload of {filename}: {e}') from e
        context['upload_id'] = None
        context['parts'] = []

    async def open_read(self, filename: str) -> dict:
        """Get file size via head_object for ranged reads."""
        try:
            client = self._get_client()
            key = self._get_key(filename)
            response = await asyncio.to_thread(client.head_object, Bucket=self._bucket, Key=key)
            size = response['ContentLength']
            return {'context': {'key': key}, 'size': size}
        except Exception as e:
            if self._is_no_such_key_error(e):
                raise StorageNotFoundError(f'File not found: {filename}')
            raise StorageError(f'Failed to open {filename} for reading: {e}') from e

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type(TRANSIENT_ERRORS),
        reraise=True,
    )
    async def read_chunk(self, filename: str, context, offset: int, length: int = 4_194_304) -> bytes:
        """Read a range of bytes from S3, retried on a transient failure as read_bytes is (a ranged read is idempotent)."""
        try:
            client = self._get_client()
            end = offset + length - 1

            def _read_range():
                response = client.get_object(Bucket=self._bucket, Key=context['key'], Range=f'bytes={offset}-{end}')
                return response['Body'].read()

            return await asyncio.to_thread(_read_range)
        except TRANSIENT_ERRORS:
            # Let these bubble up for retry
            raise
        except Exception as e:
            # Empty response at EOF
            error_str = str(e)
            if 'InvalidRange' in error_str or '416' in error_str:
                return b''
            raise StorageError(f'Failed to read chunk from {filename}: {e}') from e

    async def close_read(self, filename: str, context) -> None:
        """No-op — S3 reads are stateless."""
        pass

    async def get_file_info(self, filename: str) -> dict:
        """Get file size and modification time via head_object."""
        try:
            client = self._get_client()
            key = self._get_key(filename)
            response = await asyncio.to_thread(client.head_object, Bucket=self._bucket, Key=key)
            return {
                'size': response['ContentLength'],
                'modified': response['LastModified'].timestamp(),
            }
        except Exception as e:
            if self._is_no_such_key_error(e):
                raise StorageNotFoundError(f'File not found: {filename}')
            raise StorageError(f'Failed to get file info for {filename}: {e}') from e

    async def _upload_part(self, context: dict, data: bytes) -> None:
        """Upload a single part and record its ETag."""
        client = self._get_client()
        response = await asyncio.to_thread(
            client.upload_part,
            Bucket=self._bucket,
            Key=context['key'],
            UploadId=context['upload_id'],
            PartNumber=context['part_number'],
            Body=data,
        )
        context['parts'].append(
            {
                'PartNumber': context['part_number'],
                'ETag': response['ETag'],
            }
        )
        context['part_number'] += 1

    # =========================================================================
    # Private Static Methods
    # =========================================================================

    @staticmethod
    def _is_no_such_key_error(e: Exception) -> bool:
        """Check if exception indicates file/key does not exist in S3."""
        error_str = str(e)
        class_name = type(e).__name__
        return 'NoSuchKey' in error_str or 'NoSuchKey' in class_name or 'NotFound' in error_str or '404' in error_str

    # =========================================================================
    # URL Generation
    # =========================================================================

    async def get_url(
        self, filename: str, expires_in: int = 3600, content_disposition: Optional[str] = None
    ) -> str | None:
        """
        Generate a presigned S3 URL for direct browser access.

        Args:
            filename: Relative store path.
            expires_in: URL validity in seconds.
            content_disposition: Optional ``Content-Disposition`` header value
                (e.g. ``attachment; filename="report.pdf"``). Baked into the
                presigned URL via ``ResponseContentDisposition`` so it survives
                cross-origin, where the browser ``<a download>`` hint is ignored.
        """
        key = self._get_key(filename)
        try:
            client = self._get_client()
            params = {'Bucket': self._bucket, 'Key': key}
            if content_disposition:
                params['ResponseContentDisposition'] = content_disposition
            url = client.generate_presigned_url(
                'get_object',
                Params=params,
                ExpiresIn=expires_in,
            )
            return url
        except Exception as e:
            raise StorageError(f'Failed to generate presigned URL: {e}') from e

    # =========================================================================
    # Private Methods
    # =========================================================================

    def _get_client(self):
        """Get or create S3 client."""
        if self._s3_client is None:
            self._s3_client = self._new_client()
        return self._s3_client

    def _new_client(self, config=None):
        """
        A new S3 client with this store's credentials, region and endpoint.

        Args:
            config: A botocore ``Config`` for this client (the probe's short timeouts), or None for the defaults.

        Returns:
            The client.

        Raises:
            StorageError: boto3 is not installed, or the client could not be made.
        """
        try:
            import boto3

            extra = {'config': config} if config is not None else {}
            if self._access_key_id and self._secret_access_key:
                return boto3.client(
                    's3',
                    aws_access_key_id=self._access_key_id,
                    aws_secret_access_key=self._secret_access_key,
                    region_name=self._region,
                    endpoint_url=self._endpoint,
                    **extra,
                )
            return boto3.client('s3', region_name=self._region, endpoint_url=self._endpoint, **extra)
        except ImportError:
            raise StorageError('boto3 library not installed. Install with: pip install boto3')
        except Exception as e:
            raise StorageError(f'Failed to create S3 client: {e}') from e

    def _get_key(self, path: str) -> str:
        """Convert relative path to S3 key."""
        import posixpath

        path = path.replace('\\', '/')
        if self._prefix:
            full_key = posixpath.normpath(f'{self._prefix}/{path}')
            # Ensure the resolved key stays within the prefix
            if not full_key.startswith(self._prefix + '/') and full_key != self._prefix:
                raise StorageError(f'Path traversal detected: {path}')
        else:
            full_key = posixpath.normpath(path)
            # This isn't a path traversal case, but let's still raise
            # an error to ensure consistency across all providers
            if full_key.startswith('../') or full_key == '..':
                raise StorageError(f'Path traversal detected: {path}')
        return full_key
