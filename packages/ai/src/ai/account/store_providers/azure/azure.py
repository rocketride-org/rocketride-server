"""Azure Blob Storage implementation."""

import asyncio
import json
from fnmatch import fnmatch
from typing import Optional
from tenacity import retry, stop_after_attempt, wait_exponential, retry_if_exception, retry_if_exception_type
from ...store import IStore, StorageError, StorageNotFoundError, VersionMismatchError, STORE_MAX_RETRY_ATTEMPTS


def _is_transient(error: BaseException) -> bool:
    """
    Whether an upload failure is a connection or timeout one, worth another attempt.

    The built-in ConnectionError and TimeoutError, and the Azure SDK's own
    transport errors (ServiceRequestError: the request never reached the
    service; ServiceResponseError: no answer came back), which derive from
    neither. The SDK is imported here, not at module load: it is optional.
    """
    if isinstance(error, (ConnectionError, TimeoutError)):
        return True
    try:
        from azure.core.exceptions import ServiceRequestError, ServiceResponseError
    except ImportError:
        return False
    return isinstance(error, (ServiceRequestError, ServiceResponseError))


class AzureBlobStore(IStore):
    """
    Azure Blob Storage implementation.

    Uses in-memory buffering for simplicity.
    """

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
            raise ValueError(f'Invalid Azure Blob URL: {url}')

        parts = path_part.split('/', 1)
        self._container = parts[0]
        self._prefix = parts[1] if len(parts) > 1 else ''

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

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception(_is_transient),
        reraise=True,
    )
    async def write_object(self, filename: str, data: bytes) -> None:
        """
        Upload bytes to Azure Blob unchanged, in one request, with retry logic.

        ``write_bytes`` (the base class's) is left as it is: it goes through
        ``write_file`` as Latin-1 text, which this store uploads as UTF-8, and
        the base ``read_bytes`` undoes that. Data already stored that way (app
        builds, seeded apps) keeps being read correctly. This method is the
        one that stores the bytes as given, for callers that read them back
        with the handle API, which returns the blob's raw bytes
        (``FileStore.put_bytes``).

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

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type((ConnectionError, TimeoutError)),
        reraise=True,
    )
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

        except (ConnectionError, TimeoutError):
            # Let these bubble up for retry
            raise
        except Exception as e:
            raise StorageError(f'Failed to write file {filename} to Azure: {e}') from e

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type((ConnectionError, TimeoutError)),
        reraise=True,
    )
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

        except (ConnectionError, TimeoutError):
            # Let these bubble up for retry
            raise
        except Exception as e:
            if 'BlobNotFound' in str(e) or 'ResourceNotFound' in str(e):
                raise StorageNotFoundError(f'File not found: {filename}')
            raise StorageError(f'Failed to read file {filename} from Azure: {e}') from e

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type((ConnectionError, TimeoutError)),
        reraise=True,
    )
    async def read_file_with_metadata(self, filename: str) -> tuple:
        """
        Read data from Azure Blob with ETag metadata.

        Returns tuple of (content, etag)
        """
        try:
            client = self._get_client()
            blob_name = self._get_blob_name(filename)

            blob_client = client.get_blob_client(
                container=self._container,
                blob=blob_name,
            )
            data = await asyncio.to_thread(lambda: blob_client.download_blob().readall())
            content = data.decode('utf-8')

            # Get properties to retrieve ETag
            properties = await asyncio.to_thread(blob_client.get_blob_properties)
            etag = properties.etag.strip('"')

            return (content, etag)

        except (ConnectionError, TimeoutError):
            raise
        except Exception as e:
            if 'BlobNotFound' in str(e) or 'ResourceNotFound' in str(e):
                raise StorageNotFoundError(f'File not found: {filename}')
            raise StorageError(f'Failed to read file {filename} from Azure: {e}') from e

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type((ConnectionError, TimeoutError)),
        reraise=True,
    )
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
                upload_kwargs['match_condition'] = 'IfMatch'

            await asyncio.to_thread(lambda: blob_client.upload_blob(**upload_kwargs))

            # Get new ETag
            properties = await asyncio.to_thread(blob_client.get_blob_properties)
            new_etag = properties.etag.strip('"')
            return new_etag

        except (ConnectionError, TimeoutError):
            raise
        except Exception as e:
            if 'ConditionNotMet' in str(e) or 'PreconditionFailed' in str(e):
                raise VersionMismatchError(
                    filename=filename,
                    expected_version=expected_version,
                ) from e
            raise StorageError(f'Failed to write file {filename} to Azure: {e}') from e

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type((ConnectionError, TimeoutError)),
        reraise=True,
    )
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
            StorageError: If the upload fails for any other reason.
        """
        try:
            # 1. The conditional upload: the service decides between racing writers
            client = self._get_client()
            blob_client = client.get_blob_client(container=self._container, blob=self._get_blob_name(filename))
            try:
                await asyncio.to_thread(blob_client.upload_blob, bytes(data), overwrite=False)
            except Exception as e:
                # 2. A blob with the name is left as it is
                if getattr(e, 'error_code', None) == 'BlobAlreadyExists' or 'BlobAlreadyExists' in str(e):
                    return False
                raise
            return True

        except (ConnectionError, TimeoutError):
            raise
        except StorageError:
            raise
        except Exception as e:
            raise StorageError(f'Failed to create file {filename} in Azure: {e}') from e

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type((ConnectionError, TimeoutError)),
        reraise=True,
    )
    async def delete_file(self, filename: str, expected_version: Optional[str] = None) -> None:
        """
        Delete file from Azure Blob with optional ETag check.

        Uses Azure's conditional delete with if-match for atomicity.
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
                delete_kwargs['match_condition'] = 'IfMatch'

            await asyncio.to_thread(lambda: blob_client.delete_blob(**delete_kwargs))

        except (ConnectionError, TimeoutError):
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

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type((ConnectionError, TimeoutError)),
        reraise=True,
    )
    async def move_file(self, src: str, dst: str) -> None:
        """Move a blob onto ``dst``, replacing it if it exists.

        The copy is server-side and the destination is replaced only once it completes, so a
        failure leaves the old blob as it was. The status is checked rather than assumed.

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
                await asyncio.to_thread(src_client.get_blob_properties)
            except Exception as e:
                if 'BlobNotFound' in str(e) or 'ResourceNotFound' in str(e):
                    raise StorageNotFoundError(f'File not found: {src}') from e
                raise

            # Without requires_sync the copy can return 'pending' having already started
            # overwriting the destination, which this process cannot undo.
            result = await asyncio.to_thread(dst_client.start_copy_from_url, src_client.url, requires_sync=True)
            if str(result.get('copy_status', '')).lower() != 'success':
                raise StorageError(f'Copy of {src} to {dst} did not complete: {result.get("copy_status")}')

            await asyncio.to_thread(src_client.delete_blob)

        except (ConnectionError, TimeoutError):
            raise
        except StorageError:
            raise
        except Exception as e:
            raise StorageError(f'Failed to move {src} to {dst} in Azure: {e}') from e

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type((ConnectionError, TimeoutError)),
        reraise=True,
    )
    async def list_files(self, prefix: str = '') -> list:
        """
        List all blobs in Azure container with given prefix.
        """
        try:
            client = self._get_client()
            container_client = client.get_container_client(self._container)

            blob_prefix = self._get_blob_name(prefix) if prefix else self._prefix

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

        except (ConnectionError, TimeoutError):
            raise
        except Exception as e:
            raise StorageError(f'Failed to list files with prefix {prefix} from Azure: {e}') from e

    @retry(
        stop=stop_after_attempt(STORE_MAX_RETRY_ATTEMPTS),
        wait=wait_exponential(multiplier=1, min=1),
        retry=retry_if_exception_type((ConnectionError, TimeoutError)),
        reraise=True,
    )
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

        except (ConnectionError, TimeoutError):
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

    async def read_chunk(self, filename: str, context, offset: int, length: int = 4_194_304) -> bytes:
        """Read a range of bytes from Azure Blob."""
        try:
            client = self._get_client()
            blob_client = client.get_blob_client(
                container=self._container,
                blob=context['blob_name'],
            )
            data = await asyncio.to_thread(lambda: blob_client.download_blob(offset=offset, length=length).readall())
            return data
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
