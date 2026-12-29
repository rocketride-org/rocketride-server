"""
Storage Interface for RocketRide Account Data.

Unified storage abstraction supporting multiple backends:
- Filesystem: Local or network file storage
- AWS S3: Amazon S3 object storage
- Azure Blob: Azure Blob Storage

Configuration via RR_STORE_URL environment variable (the legacy STORE_URL
name hard-fails at startup so a stale deployment cannot silently fall back).
Defaults to filesystem://~/.rocketlib/store if not set (user home directory).
Falls back to temp directory if home directory cannot be determined.
"""

import asyncio
import io
import os
import re
import tempfile
import threading
import unicodedata
from abc import ABC, abstractmethod
from pathlib import Path
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Optional, Tuple

if TYPE_CHECKING:
    from .file_store import FileStore


# Retry configuration for cloud storage operations
STORE_MAX_RETRY_ATTEMPTS = 10

# Pagination configuration for log listing
LOG_PAGE_SIZE = 100


def fold_path(path: str) -> str:
    """
    One spelling for every spelling a case-insensitive volume reads as the same name.

    Unicode NFC, then case-folded: on Windows and on macOS by default
    ``a.json``, ``A.JSON`` and a decomposed ``é`` name one file. The
    filesystem store keys its path locks by it, and every check that must
    hold for each name a store answers as one (a reserved folder, a
    per-file cap) compares by it.

    Args:
        path: A name or a ``/``-joined path.

    Returns:
        The folded text.
    """
    return unicodedata.normalize('NFC', path).casefold()


def rocketlib_folder() -> Path:
    """
    The folder the server keeps its own state in: ``.rocketlib`` in the home folder of the user it runs as.

    The default account file store is its ``store`` folder, and the OSS keyring's
    ``credentials.json`` and ``credentials.key`` sit in it. The home folder outlives an
    engine upgrade, which replaces the engine's own folder whole.

    Returns:
        ``<home>/.rocketlib``, or ``<temp>/.rocketlib`` when the home folder cannot be determined.
    """
    # No home folder can be determined: the temp folder stands in, for the store only (home_rocketlib_folder)
    return home_rocketlib_folder() or Path(tempfile.gettempdir()) / '.rocketlib'


def home_rocketlib_folder() -> Optional[Path]:
    """
    ``.rocketlib`` in the home folder of the user the server runs as, or None when there is no home folder.

    The keyring reads it, never :func:`rocketlib_folder`'s temp stand-in: a
    shared temp folder is one another local user can make ``.rocketlib`` in
    first, with a key and connections of their own in it.

    Returns:
        ``<home>/.rocketlib``; None when the home folder cannot be determined
        (``HOME`` is not set on POSIX, nor ``USERPROFILE`` on Windows, and no
        home is known for the user).
    """
    try:
        # The user's home folder, on Windows, Linux and macOS alike
        return Path.home() / '.rocketlib'
    except Exception:
        # Path.home() raises when it finds no home folder for the user
        return None


async def run_to_end(awaitable: Awaitable[Any]) -> Any:
    """
    Await an operation that must finish whatever happens to its caller, and only then let a cancel through.

    A handle's commit or discard holds the path's write lock and owns its
    backend state (a temporary, a multipart upload). Cancelled halfway, the
    work would go on (a worker thread does not stop) after the caller had
    released the lock, and a later writer of the path could be overtaken by
    it. Here the work runs as its own task, which a cancel of the caller does
    not reach: the caller waits for its end, then raises the cancel.

    Args:
        awaitable: The operation (a coroutine, or ``asyncio.to_thread(...)``).

    Returns:
        What the operation returned.

    Raises:
        asyncio.CancelledError: The caller was cancelled meanwhile (raised once the operation has ended; a failure
            of the operation is then logged, since the caller sees only the cancel).
        Exception: Whatever the operation raised, when the caller was not cancelled.
    """
    task = asyncio.ensure_future(awaitable)
    cancelled = False
    while not task.done():
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            cancelled = True
    if cancelled:
        # The cancel is what the caller gets, so a failure of the operation is logged here, or no one would see it
        failure = None if task.cancelled() else task.exception()
        if failure is not None:
            from rocketlib import debug

            debug(f'run_to_end: an operation whose caller was cancelled failed: {failure!r}')
        raise asyncio.CancelledError
    return task.result()


class StorageError(Exception):
    """Base exception for storage operations."""

    pass


class StorageNotFoundError(StorageError):
    """The file does not exist. Raised by every provider so callers can tell
    a missing file from a read that failed.
    """


class VersionMismatchError(StorageError):
    """
    Exception raised when a version mismatch is detected during atomic operations.

    This error indicates that the file was modified by another process between
    reading and writing. Callers should handle this by re-reading the file
    and retrying the operation.

    Attributes:
        filename: The file that had a version mismatch
        expected_version: The version that was expected
        actual_version: The actual version found (may be None if unknown)
    """

    def __init__(self, filename: str, expected_version: Optional[str] = None, actual_version: Optional[str] = None):
        """
        Initialize VersionMismatchError.

        Args:
            filename (str): name of the file with version mismatch
            expected_version (Optional[str], optional): Expected version Defaults to None.
            actual_version (Optional[str], optional): Actual version. Defaults to None.
        """
        self.filename = filename
        self.expected_version = expected_version
        self.actual_version = actual_version

        # Build descriptive message
        msg = f'Version mismatch for {filename}'
        if expected_version is not None and actual_version is not None:
            msg += f': expected {expected_version}, found {actual_version}'
        elif expected_version is not None:
            msg += f': expected {expected_version}'

        super().__init__(msg)


class PathInUseError(StorageError):
    """
    A write refused because another writer holds the path in this process (``File already open for writing``).

    The file store's single-process write lock (``FileStore._write_locks``): a
    handle open for writing, or a whole-file write in flight. Nothing was
    written. Its own type so a caller that must not tell what another writer
    is doing (the files door, for a key limited to endpoints) can answer it in
    its own words; the message is the one every caller has always read.
    """


class HandleLimitError(StorageError):
    """
    An open refused because its connection already holds ``MAX_HANDLES_PER_CONNECTION`` handles.

    Nothing was opened. Its own type so a caller can answer it without the
    connection's id, which the message names for the server's log.
    """


#: The most one start-up check of the store may take, in seconds. A store that has not answered by then is
#: refused as unreachable, and the refusal names this limit, so an operator can tell a slow store from a wrong one.
PROBE_TIMEOUT_SECONDS = 15


async def call_within(call: Callable[[], Any], seconds: float) -> Any:
    """
    Run one blocking call on a thread of its own and wait for it at most ``seconds``.

    The thread is a daemon outside the event loop's executor: a call that is
    still blocked when the time is up (a DNS lookup, a socket, a network
    filesystem's ``stat``) is left behind, and neither this await nor the
    loop's shutdown (``asyncio.run`` waits for its default executor) waits for
    it, so a start-up refusal finishes at the deadline. Its late answer is
    dropped.

    Args:
        call: The blocking call, with no arguments.
        seconds: The most to wait.

    Returns:
        What the call returned.

    Raises:
        asyncio.TimeoutError: The call had not returned within ``seconds``.
        Exception: What the call raised.
    """
    loop = asyncio.get_running_loop()
    done: 'asyncio.Future[Any]' = loop.create_future()

    def settle(result: Any, error: Optional[BaseException]) -> None:
        """Hand the call's outcome to the waiting future, unless the wait is already over."""
        if done.done():
            return
        if error is not None:
            done.set_exception(error)
        else:
            done.set_result(result)

    def run() -> None:
        """The call, on its own thread; its outcome goes back to the loop."""
        try:
            outcome: tuple = (call(), None)
        except BaseException as error:  # noqa: BLE001 - handed back to the waiting caller as raised
            outcome = (None, error)
        try:
            loop.call_soon_threadsafe(settle, *outcome)
        except RuntimeError:
            # The loop has closed: nobody is waiting any more
            pass

    threading.Thread(target=run, name='store-probe', daemon=True).start()
    return await asyncio.wait_for(done, seconds)


class StoreUnavailable(Exception):
    """
    The store a server names is missing, or cannot be reached (``IStore.probe``).

    Attributes:
        what: The store as a sentence names it (``The store bucket <name>``), with no credential in it.
        missing: True when the store answered that it does not exist; False for any other failure.
        reason: The provider's own reason, for an unreachable store ('' for a missing one).
    """

    def __init__(self, what: str, *, missing: bool, reason: str = ''):
        """Record what was found; the message is the reason (or 'does not exist')."""
        super().__init__(reason or 'does not exist')
        self.what = what
        self.missing = missing
        self.reason = reason


_STORE_TARGET_NAME = re.compile(r'[a-z0-9.-]+')
_LEGACY_S3_BUCKET_NAME = re.compile(r'[A-Za-z0-9._-]+')
_RFC3986_UNRESERVED = frozenset('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._~-')


def store_display_name(name: str) -> str:
    """A bucket, container or folder name as a sentence may quote it: any ``userinfo@`` before it is masked."""
    return name if '@' not in name else '***@' + name.rsplit('@', 1)[1]


def store_display_url(url: str) -> str:
    """A store URL as a sentence may quote it: any ``userinfo@`` is masked, preserving ``scheme://`` if present."""
    scheme, sep, rest = url.partition('://')
    return f'{scheme}://{store_display_name(rest)}' if sep and '@' not in scheme else store_display_name(url)


def split_store_target(path_part: str, *, allow_legacy_s3: bool = False) -> Tuple[str, str]:
    """Split ``<bucket-or-container>[/<prefix>]`` without cutting inside ``userinfo@``.

    A secret written into an object-store URL may hold a raw ``/``, ``?`` or ``#``; when ``@`` appears
    after the first ``/`` and the leading segment is empty or has a character outside ``[a-z0-9.-]``,
    split at the last ``@`` first (matching ``ai.common.utils.outbound.carries_userinfo``) so the whole
    userinfo stays in the target name for ``store_display_name`` to mask. Legitimate ``@`` segments under
    a valid bucket or container name remain in the prefix. Trailing ``/`` on the prefix is stripped so
    keys stay under ``<prefix>/``.
    """
    pattern = _LEGACY_S3_BUCKET_NAME if allow_legacy_s3 else _STORE_TARGET_NAME
    head, _sep, tail = path_part.partition('/')
    if '@' in tail and pattern.fullmatch(head) is None:
        userinfo, _at, rest = path_part.rpartition('@')
        name, _sep, prefix = rest.partition('/')
        return f'{userinfo}@{name}', prefix.rstrip('/')
    return head, tail.rstrip('/')


def redact_store_name(text: str, name: str) -> str:
    """Replace raw and percent-encoded occurrences of ``name`` with ``store_display_name(name)``."""
    if '@' not in name:
        return text
    parts = []
    for ch in name:
        if ch in _RFC3986_UNRESERVED:
            parts.append(re.escape(ch))
        else:
            encoded = ''.join(f'%{byte:02x}' for byte in ch.encode('utf-8'))
            alts = f'{encoded}|{re.escape(ch)}'
            if ch == ' ':
                alts += r'|\+'
            parts.append(f'(?:{alts})')
    masked = store_display_name(name)
    return re.compile(''.join(parts), re.IGNORECASE).sub(lambda _match: masked, text)


class IStore(ABC):
    """Abstract base class for storage implementations."""

    #: Whether two names that differ only in letter case or Unicode form may be one file here (``fold_path``).
    #: Object stores (S3, Azure) keep every spelling apart; the filesystem store sits on a volume that may not.
    folds_names: bool = False

    #: Whether a name ending in a dot or a space opens the name without them here (Windows' path rules).
    #: Object stores, and a filesystem store on Linux or macOS, open every name as written.
    drops_trailing_dots: bool = False

    #: Whether ``write_object_if_version`` / ``write_bytes_if_absent`` serialize atomically against
    #: non-conditional writers (``write_object``, ``close_write``, ``move_file``). False by default
    #: so backends whose non-conditional writers bypass the conditional check stay coordinated.
    atomic_conditional_writes: bool = False

    #: Whether ``delete_file(expected_version=...)`` executes atomically against concurrent
    #: conditional writes. False by default so backends with non-atomic HEAD+DELETE stay coordinated.
    atomic_conditional_delete: bool = False

    def __init__(self, url: str, secret_key: Optional[str] = None):
        """
        Initialize storage backend.

        Args:
            url: Storage URL
            secret_key: Optional authentication credentials
        """
        self._url = url
        self._secret_key = secret_key

    async def probe(self) -> None:
        """
        Check, once before a server serves, that the store it names exists and this server can use it.

        A probe does what the store does at run time, under the store's own
        root or prefix and with no wider permission: it writes one small test
        file, reads it back and deletes it, so a store this server may read
        but not write is refused at the start, not at its first write. It
        never creates a bucket or container, and takes at most
        ``PROBE_TIMEOUT_SECONDS``. The server calls it (``ai.eaas``); an engine
        and a command that only reads a store never do. A store with nothing
        to check (one held in memory) passes.

        Raises:
            StoreUnavailable: The store does not exist (``missing``), or could not be reached or used; the reason
                names the step that failed.
        """
        return None

    @abstractmethod
    async def write_file(self, filename: str, data: str) -> None:  # noqa: D102
        """
        Write data to file.

        Args:
            filename: Relative path to file
            data: String data to write

        Raises:
            StorageError: If write operation fails
        """
        pass

    @abstractmethod
    async def read_file(self, filename: str) -> str:  # noqa: D102
        """
        Read data from file.

        Args:
            filename: Relative path to file

        Returns:
            File contents as string

        Raises:
            StorageError: If file doesn't exist or read fails
        """
        pass

    @abstractmethod
    async def read_file_with_metadata(self, filename: str) -> tuple:  # noqa: D102
        """
        Read data from file with metadata (version/etag).

        Args:
            filename: Relative path to file

        Returns:
            Tuple of (content, version_identifier)

        Raises:
            StorageError: If file doesn't exist or read fails
        """
        pass

    @abstractmethod
    async def write_file_atomic(self, filename: str, data: str, expected_version: Optional[str] = None) -> str:  # noqa: D102
        """
        Write data to file atomically with optional version check.

        Args:
            filename: Relative path to file
            data: String data to write
            expected_version: Expected current version (for atomic update)

        Returns:
            New version identifier after write

        Raises:
            StorageError: If write fails or version mismatch
        """
        pass

    @abstractmethod
    async def write_bytes_if_absent(self, filename: str, data: bytes) -> bool:
        """
        Create a file holding ``data`` only when no file is at ``filename``, atomically.

        Of any number of concurrent calls for one path, on any number of
        servers sharing the backend, exactly one creates the file; the others
        find it there and leave it as it is. Each backend uses its own atomic
        primitive (an exclusive link or rename on a filesystem, a conditional
        put on an object store), never a check followed by a write. A reader
        sees no file or the whole of ``data``, never part of it.

        A backend that retries a request whose first attempt landed reports
        the file as already there: a caller that needs the stored value reads
        it back rather than trusting its own.

        Args:
            filename: Relative path to the file.
            data: The bytes of the new file.

        Returns:
            True when this call created the file; False when a file was already there.

        Raises:
            StorageError: If the write fails for any other reason.
        """

    @abstractmethod
    async def write_object_if_version(self, filename: str, data: bytes, expected_version: str) -> str:
        """
        Replace the object at ``filename`` with ``data`` only while it is still at ``expected_version``, atomically.

        The conditional twin of :meth:`write_object`: the bytes are stored
        exactly as given, whole or not at all, and only when an object is at
        ``filename`` AND its version is ``expected_version`` (the version
        :meth:`read_file_with_metadata` answered). Each backend decides with
        its own primitive (a conditional put on an object store, a check and a
        replace under the file's lock on a filesystem), never a read followed
        by an unguarded write, so of two writers holding the same version
        exactly one succeeds.

        Stricter than :meth:`write_file_atomic`, which recreates a file that is
        gone: here an ABSENT file is a mismatch too, so a writer holding the
        version of a document another writer deleted cannot bring it back.

        A version is an opaque string: callers compare it for equality only.

        Args:
            filename: Relative path to the file.
            data: The object's whole new content.
            expected_version: The version the caller last read.

        Returns:
            The new version, in the form :meth:`read_file_with_metadata` answers it.

        Raises:
            VersionMismatchError: If no object is at ``filename`` or it is at another version; nothing was written.
            StorageError: If the write fails for any other reason.
        """

    @abstractmethod
    async def delete_file(self, filename: str, expected_version: Optional[str] = None) -> None:  # noqa: D102
        """
        Delete file with optional version check.

        Args:
            filename: Relative path to file
            expected_version: Expected current version (for atomic delete)

        Raises:
            StorageError: If file doesn't exist, delete fails, or version mismatch
        """
        pass

    async def delete_tree(self, prefix: str) -> int:
        """
        Delete every file under a prefix (the store's ``rmtree``).

        The provider-neutral default lists the prefix and deletes each file;
        a provider with real directories overrides it to remove the
        directory itself as well (the filesystem provider), so nothing of
        the tree remains. A prefix with no files is a no-op, never an
        error: the caller is removing storage that may already be gone.

        Args:
            prefix: Directory-style prefix (a trailing ``/`` is added when
                missing, so a sibling whose name merely starts with the
                prefix is never touched).

        Returns:
            The number of files deleted.

        Raises:
            StorageError: If a listing or a delete fails.
        """
        if not prefix:
            raise StorageError('delete_tree requires a non-empty prefix')
        if not prefix.endswith('/'):
            prefix += '/'
        deleted = 0
        for filename in await self.list_files(prefix):
            # A provider that normalizes the trailing slash away would list
            # ``v10/`` under ``v1/``: the tree boundary is enforced here.
            if not filename.replace('\\', '/').startswith(prefix):
                continue
            try:
                await self.delete_file(filename)
            except StorageNotFoundError:
                continue
            deleted += 1
        return deleted

    async def get_modified_time(self, filename: str) -> float:
        """
        Get the last modified time of a file as an epoch timestamp.

        Default implementation delegates to get_file_info.

        Args:
            filename: Relative path to file

        Returns:
            float: Last modified time as Unix epoch timestamp

        Raises:
            StorageError: If file doesn't exist
        """
        info = await self.get_file_info(filename)
        return info['modified']

    async def get_file_info(self, filename: str) -> dict:
        """
        Get file metadata: size and modification time.

        Default implementation reads the file to confirm existence and
        returns approximate values. Backends should override with native
        metadata (stat, head_object, get_blob_properties).

        Args:
            filename: Relative path to file

        Returns:
            dict with 'size' (int, bytes) and 'modified' (float, epoch timestamp)

        Raises:
            StorageError: If file doesn't exist
        """
        import time

        data = await self.read_bytes(filename)
        return {'size': len(data), 'modified': time.time()}

    async def write_bytes(self, filename: str, data: bytes) -> None:
        """
        Write binary data to file.

        Default implementation encodes to string via latin-1.
        Backends should override for proper binary I/O.

        Args:
            filename: Relative path to file
            data: Binary data to write

        Raises:
            StorageError: If write operation fails
        """
        await self.write_file(filename, data.decode('latin-1'))

    async def write_object(self, filename: str, data: bytes) -> None:
        """
        Store ``data`` as the whole object at ``filename``, its bytes exactly as given, in one request.

        What the handle API (``open_read`` / ``read_chunk``) reads back is
        then ``data`` itself: the twin of a write through the handle API, in
        one request. ``write_bytes`` does not promise that on a backend that
        keeps the base one: that goes through ``write_file`` as Latin-1 text,
        which a text backend may store re-encoded, and it is undone only by
        the base ``read_bytes``. The filesystem, S3 and Azure each store the
        bytes as given in their own ``write_bytes``. This method is for
        callers that read with the handle API (``FileStore.put_bytes``).

        A write that does not complete leaves the object as it was.

        Args:
            filename: Relative path to the file.
            data: The object's whole content.

        Raises:
            StorageError: If the write fails.
        """
        # Every backend whose write_bytes stores the bytes as given (the
        # filesystem, S3) is this already; a backend that does not overrides it
        await self.write_bytes(filename, data)

    async def read_bytes(self, filename: str) -> bytes:
        """
        Read binary data from file.

        Default implementation decodes from string via latin-1.
        Backends should override for proper binary I/O.

        Args:
            filename: Relative path to file

        Returns:
            File contents as bytes

        Raises:
            StorageError: If file doesn't exist or read fails
        """
        content = await self.read_file(filename)
        return content.encode('latin-1')

    async def move_file(self, src: str, dst: str) -> None:
        """
        Move a file onto ``dst``, replacing it if it exists.

        Backends override this with a native primitive that leaves the destination alone
        until the new content is in place and never routes the bytes through this process.
        This fallback has neither property — it exists for backends without one.

        Args:
            src: Relative path to move from
            dst: Relative path to move onto

        Raises:
            StorageError: If the source is missing or the move fails
        """
        data = await self.read_bytes(src)
        await self.write_bytes(dst, data)
        await self.delete_file(src)

    # =========================================================================
    # Handle-Based I/O — open / read / write / close
    # =========================================================================
    #
    # Default implementations buffer everything in memory and delegate to
    # read_bytes/write_bytes on close.  Backends should override with native
    # streaming (S3 multipart, Azure staged blocks, filesystem fd).

    async def open_write(self, filename: str) -> dict:
        """
        Begin a write session for the given file.

        Returns:
            dict with backend-specific context. Must include key 'context'.
        """
        return {'context': {'buffer': bytearray(), 'filename': filename}}

    async def write_chunk(self, filename: str, context: Any, data: bytes) -> int:
        """
        Append a chunk of data to an open write session.

        Returns:
            Number of bytes written.
        """
        context['buffer'].extend(data)
        return len(data)

    async def close_write(self, filename: str, context: Any) -> None:
        """Finalize and commit the write session."""
        await self.write_bytes(filename, bytes(context['buffer']))

    async def discard_write(self, filename: str, context: Any) -> None:
        """
        End a write session WITHOUT committing it: the file keeps the content it had before the open.

        What a write abandoned before its own ``close_write`` gets (the call
        that opened it ended in an exception, a cancel or a timeout): the
        bytes written so far go, and nothing reaches the stored file. This
        default holds the bytes in a buffer until close, so the buffer is
        simply dropped. A backend that holds the bytes anywhere else
        overrides it (an S3 multipart upload, a filesystem temporary).
        Best-effort: whatever it cannot clean up is never committed.

        Args:
            filename: The file the session was opened on.
            context: Opaque context from open_write.
        """
        buffer = context.get('buffer') if isinstance(context, dict) else None
        if buffer is not None:
            buffer.clear()

    async def open_read(self, filename: str) -> dict:
        """
        Begin a read session for the given file.

        Returns:
            dict with 'context' (opaque) and 'size' (total bytes).
        """
        data = await self.read_bytes(filename)
        buf = io.BytesIO(data)
        return {'context': {'buf': buf}, 'size': len(data)}

    async def read_chunk(self, filename: str, context: Any, offset: int, length: int = 4_194_304) -> bytes:
        """
        Read a chunk of data from an open read session.

        Args:
            filename: The file being read.
            context: Opaque context from open_read.
            offset: Byte offset to read from.
            length: Number of bytes to read (default 4 MB).

        Returns:
            The requested bytes. Empty bytes indicates EOF.
        """
        buf: io.BytesIO = context['buf']
        buf.seek(offset)
        return buf.read(length)

    async def close_read(self, filename: str, context: Any) -> None:
        """Close a read session and release resources."""
        buf = context.get('buf')
        if buf:
            buf.close()

    async def get_url(
        self, filename: str, expires_in: int = 3600, content_disposition: Optional[str] = None
    ) -> Optional[str]:
        """
        Get a direct HTTP URL for accessing the file.

        Cloud backends (S3, Azure) return a presigned/SAS URL that grants
        temporary read access without further authentication.  The local
        filesystem backend returns ``None``, signaling the caller to
        generate a JWT-signed URL pointing at the ``/task/fetch`` endpoint.

        Args:
            filename: Relative path to the file within the store.
            expires_in: URL validity in seconds (default 1 hour).
            content_disposition: Optional ``Content-Disposition`` header value
                for cloud backends to bake into the URL. Ignored by the local
                filesystem backend (which handles disposition at ``/task/fetch``).

        Returns:
            A presigned URL string, or ``None`` when the backend cannot
            produce a direct URL (filesystem).
        """
        return None

    @abstractmethod
    async def list_files(self, prefix: str = '') -> list:  # noqa: D102
        """
        List all files with given prefix.

        Args:
            prefix: Path prefix to filter files

        Returns:
            List of relative file paths

        Raises:
            StorageError: If listing fails
        """
        pass

    async def list_stored_files(self, prefix: str = '') -> list:
        """
        List every stored file under the prefix, the store's own temporary files included.

        ``list_files`` leaves out a store's own temporaries (the filesystem
        store's write-in-flight files). A whole-folder delete or move must
        not: a temporary a crash left would keep the folder alive. A store
        with no such files lists the same as ``list_files``.

        Args:
            prefix: Path prefix to filter files

        Returns:
            List of relative file paths

        Raises:
            StorageError: If listing fails
        """
        return await self.list_files(prefix)

    @abstractmethod
    async def list_entries(
        self,
        prefix: str = '',
        *,
        recursive: bool = True,
        include_files: bool = True,
        include_dirs: bool = True,
        name_pattern: Optional[str] = None,
    ) -> list:
        """
        Browse files and/or folders under a prefix.

        Directories are returned with a trailing ``/`` to distinguish them from
        files.

        Args:
            prefix: Path prefix to list under (relative to store root).
            recursive: When ``True`` (default) descend into all sub-directories.
                When ``False`` list only the immediate children of ``prefix``.
            include_files: Include regular files in the result.
            include_dirs: Include directory entries (with trailing ``/``) in the
                result.
            name_pattern: Optional glob pattern applied to the **basename** of
                each result.  Must not contain path separators (``/`` or
                ``\\``); backends will raise ``ValueError`` for patterns that
                do.

        Returns:
            Sorted list of relative paths.  Directory entries end with ``/``.

        Raises:
            StorageError: If the underlying listing operation fails.
        """
        pass


class Store:
    """
    Unified storage interface with multi-backend support and high-level project operations.

    Store provides a two-layer architecture:
    1. **Low-level operations**: Direct file I/O via proxy methods to IStore implementations
    2. **High-level operations**: Business logic for project management (save, get, delete, list)

    Architecture:
    -------------
    - Factory pattern: Store.create() instantiates backend-specific IStore implementations
    - Wrapper pattern: Store wraps IStore to add high-level business logic
    - Strategy pattern: Different storage backends (Filesystem, S3, Azure) via IStore interface

    Supported Backends:
    -------------------
    - **Filesystem**: Local or network file storage with OS-level locking
    - **AWS S3**: Cloud object storage with ETag-based versioning
    - **Azure Blob**: Cloud blob storage with ETag-based versioning

    Key Features:
    -------------
    - Atomic operations with version checking (optimistic locking)
    - Automatic retry with exponential backoff for cloud operations
    - Environment variable expansion in storage URLs
    - Per-user project isolation using client IDs

    Usage Example:
    --------------
    ```python
    from ai.account.store import Store
    from ai.account import AccountInfo

    # Create store (uses RR_STORE_URL env var or defaults to filesystem)
    store = Store.create()

    # Or specify backend explicitly
    store = Store.create('s3://my-bucket/data', secret_key='{"access_key_id": "..."}')

    # High-level project operations
    account_info = AccountInfo(clientid='user-123', ...)
    result = await store.save_project(account_info, 'proj-1', pipeline_data)
    project = await store.get_project(account_info, 'proj-1')

    # Low-level file operations
    content = await store.read_file('path/to/file.json')
    await store.write_file('path/to/file.json', '{"key": "value"}')
    ```

    Thread Safety:
    --------------
    - Instance methods are async and should be called from the same event loop
    - Multiple Store instances can safely access the same backend
    - Atomic operations use backend-specific locking mechanisms

    Attributes:
    -----------
    _store : IStore
        The underlying storage backend implementation (Filesystem, S3, Azure)
    """

    # =========================================================================
    # Initialization
    # =========================================================================

    # The process-wide singleton. A server has exactly ONE store (one
    # RR_STORE_URL) — production code accesses it via Store.instance() /
    # Store.file_store(ctx), never by constructing stores ad hoc. The
    # constructor stays reachable for backend-specific tests only.
    _instance: 'Optional[Store]' = None

    # Guards lazy creation: two threads racing instance() (e.g. two handlers
    # building a node's self.files at once) must never each build a
    # Store — the loser's copy would carry its own _shared_handles /
    # _shared_write_locks and silently defeat cross-instance write exclusion.
    _instance_lock = threading.Lock()

    def __init__(self, store: IStore):
        """
        Initialize Store wrapper with an IStore backend.

        Note: Production code uses the process singleton (Store.instance() /
        Store.file_store(ctx)); constructing directly is for backend-specific
        tests and tools.

        Args:
            store: Backend storage implementation (FilesystemStore, S3Store, AzureBlobStore)
        """
        self._store = store
        # SHARED single-process guards for every FileStore constructed from
        # this Store: the open-handle registry and the set of physical paths
        # currently open for writing. They live HERE (not on FileStore)
        # because instances are per-consumer and identity-bound — two users'
        # instances addressing the same team file must still exclude each
        # other. NOT distributed locks: cross-node consistency remains the
        # backend's whole-object atomicity / CAS.
        self._shared_handles: dict = {}
        self._shared_write_locks: set = set()
        self._shared_conditional_writes: dict[str, int] = {}

    # =========================================================================
    # Singleton access
    # =========================================================================

    @classmethod
    def instance(cls) -> 'Store':
        """
        The process-wide store singleton, connected lazily on first use.

        Resolves the backend from RR_STORE_URL / RR_STORE_SECRET_KEY (see
        create() for the resolution and failure rules). Both the server and
        the engine subprocess use this — the subprocess inherits the env, so
        the SAME mechanism works on both sides of the process boundary.
        """
        # Double-checked locking: the fast path stays lock-free once built;
        # the lock only serializes first-use creation so exactly one Store
        # (and one shared handle/lock registry) ever exists per process.
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = cls.create()
        return cls._instance

    @classmethod
    def reset(cls) -> None:
        """
        Drop the process singleton (next instance() reconnects from the env).

        Lifecycle hook: used between test cases and by any future
        reconfigure-on-the-fly path. Does not close backend connections —
        backends are stateless per-operation.
        """
        cls._instance = None

    def raw_store(self) -> IStore:
        """
        The underlying IStore backend, for subsystems that operate on raw
        store paths (e.g. the deployment backend's org-registry tree).

        Public accessor so callers never reach into the private ``_store``
        attribute — identity-bound file access still goes through
        ``file_store()``.
        """
        return self._store

    @classmethod
    def file_store(cls, ctx, client_id: Optional[str] = None, root: Optional[str] = None) -> 'FileStore':
        """
        The one-liner every call site uses: an identity-bound FileStore view
        over the process singleton.

        Args:
            ctx: The per-request RequestContext (the handler's ctx, or
                 RequestContext.internal()/engine() for server subsystems).
            client_id: Whose plain-path namespace the view anchors to.
                 Sessions may omit it (derived from ctx.account_info.userId)
                 and may NOT name a foreign one (mismatch raises) — only
                 internal/engine identities address other users' namespaces,
                 and must pass it explicitly.
            root: ENGINE contexts only — the ``.node-storage`` folder all
                 paths resolve under; see FileStore.__init__.

        Returns:
            A new FileStore bound to (singleton store, client_id, ctx).
        """
        return cls.instance()._file_store(ctx, client_id, root)

    @classmethod
    def node_file_store(cls, owner: str, conn_id: str, org_id: str = '') -> 'FileStore':
        """
        The FileStore behind a node's ``self.files``: the ``.node-storage`` folder of one resolved scope (plan 5.7).

        The server builds it per request from the scope the binding resolved
        to (``ai.doors.scope.resolve_door_scope``), never from anything the engine
        subprocess says, so a node can neither name nor reach another scope's
        folder. The engine context is the most restricted one: plain relative
        paths inside the folder, every root refused.

        Args:
            owner: The resolved scope identity (``=user/<uid>``, ``=team/<tid>`` or ``=org/<oid>``).
            conn_id: Whose handles these are: the engine they were opened
                from, so they close with it.
            org_id: The org the scope resolved in: a person's folder is one an org.

        Returns:
            An engine-context FileStore rooted at ``node_storage_root(owner, org_id)``.

        Raises:
            ValueError: The owner is not a kind-qualified identity with a path-safe id.
        """
        from .audience import parse_owner
        from .file_store import node_storage_root
        from .models import RequestContext

        # Step 1: the folder, validated (a malformed owner fails here, before any store exists)
        root = node_storage_root(owner, org_id)

        # Step 2: the engine view over it; the scope's id names the namespace
        # only for the record, every path resolves under the root
        client_id = parse_owner(owner).id
        return cls.file_store(RequestContext.engine(client_id, conn_id=conn_id), client_id=client_id, root=root)

    @classmethod
    def node_tmp_file_store(cls, owner: str, conn_id: str) -> 'FileStore':
        """
        The FileStore behind a node's ``self.files.tmp``: the ``.tmp`` folder of one resolved scope.

        The same engine view as :meth:`node_file_store`, over the folder a
        client's own ``.tmp/...`` path names (``node_tmp_root``), so a node
        reads what its caller uploaded and writes what the caller reads back.

        Args:
            owner: The resolved scope identity (``=user/<uid>``, ``=team/<tid>`` or ``=org/<oid>``).
            conn_id: Whose handles these are: the engine they were opened
                from, so they close with it.

        Returns:
            An engine-context FileStore rooted at ``node_tmp_root(owner)``.

        Raises:
            ValueError: The owner is not a kind-qualified identity with a path-safe id.
        """
        from .audience import parse_owner
        from .file_store import node_tmp_root
        from .models import RequestContext

        # Step 1: the folder, validated (a malformed owner fails here, before any store exists)
        root = node_tmp_root(owner)

        # Step 2: the engine view over it, as node_file_store's
        client_id = parse_owner(owner).id
        return cls.file_store(RequestContext.engine(client_id, conn_id=conn_id), client_id=client_id, root=root)

    # =========================================================================
    # Public Static Methods
    # =========================================================================

    @staticmethod
    def create(
        url: Optional[str] = None,
        secret_key: Optional[str] = None,
    ) -> 'Store':
        """
        Create storage instance.

        Args:
            url: Storage URL (overrides the RR_STORE_URL env var)
                 Default: filesystem://~/.rocketlib/store (user home directory)
                 Fallback: filesystem://<temp>/.rocketlib/store (if home unavailable)
            secret_key: Authentication credentials (overrides RR_STORE_SECRET_KEY)

        Raises:
            EnvironmentError: If the LEGACY variable (STORE_URL /
                STORE_SECRET_KEY) is set while its RR_-prefixed replacement is
                not — a hard fail so stale deployments get updated instead of
                silently flipping to the default directory.

        Returns:
            Store instance wrapping the appropriate storage backend

        Raises:
            ValueError: If URL format is invalid or backend not supported
        """
        # Get configuration from environment if not provided. The variables
        # live in the RR_* server-internal tier; the LEGACY unprefixed names
        # are a HARD ERROR (no fallback — a fallback would never get updated,
        # and silently ignoring the legacy value would flip that deployment
        # onto the default directory, which is worse than failing).
        if url is None:
            url = os.environ.get('RR_STORE_URL')
            if url is None and os.environ.get('STORE_URL'):
                raise EnvironmentError(
                    'STORE_URL has been renamed to RR_STORE_URL — update the deployment configuration.'
                )

        # Use default if not provided
        if url is None:
            url = Store._get_default_storage_url()

        if secret_key is None:
            secret_key = os.environ.get('RR_STORE_SECRET_KEY')
            if secret_key is None and os.environ.get('STORE_SECRET_KEY'):
                raise EnvironmentError(
                    'STORE_SECRET_KEY has been renamed to RR_STORE_SECRET_KEY — update the deployment configuration.'
                )

        # Expand environment variables
        url = Store._expand_url_path(url)

        # Parse URL scheme
        if '://' not in url:
            raise ValueError(f'Invalid storage URL format: {store_display_url(url)}')

        scheme, _ = url.split('://', 1)
        scheme = scheme.lower()

        # Create appropriate backend
        if scheme == 'filesystem':
            from .store_providers.filesystem import FilesystemStore

            backend = FilesystemStore(url, secret_key)

        elif scheme == 's3':
            from .store_providers.s3 import S3Store

            backend = S3Store(url, secret_key)

        elif scheme == 'azureblob' or scheme == 'azure':
            from .store_providers.azure import AzureBlobStore

            backend = AzureBlobStore(url, secret_key)

        else:
            raise ValueError(f'Unsupported storage backend: {scheme}')

        # Wrap backend in Store instance
        return Store(backend)

    def _file_store(self, ctx, client_id: 'Optional[str]' = None, root: 'Optional[str]' = None) -> 'FileStore':
        """
        Construct an identity-bound FileStore view (see Store.file_store).

        Instances are cheap per-consumer wrappers and identity must NEVER be
        cached — a user's concurrent sessions can carry different permission
        envelopes (PAT-scoped sessions, the deploy dispatch's synthetic sessions). The
        shared write-lock/handle registries live on this Store, so
        non-caching loses no coordination.

        The client_id rules make cross-namespace mistakes unwritable:
          - session ctx: client_id is DERIVED from ctx.account_info.userId;
            an explicit value must match (a session can never anchor to a
            foreign user's namespace).
          - internal/engine ctx: client_id is REQUIRED (whose namespace the
            subsystem operates in — e.g. the run-log writer targets the task
            owner's area while acting as 'internal').
        """
        from .file_store import FileStore
        from .models import RequestContext

        if not isinstance(ctx, RequestContext):
            raise TypeError('ctx must be a RequestContext')

        sys_perms = (ctx.account_info.sysPermissions or []) if ctx.account_info else []
        # Trusted (engine/internal) contexts name the namespace they operate
        # in. Account-LESS contexts also take the explicit-client_id branch:
        # they stay constructible (pre-auth paths, backend tests) because
        # resolve_scope already denies their every operation with
        # 'Not authenticated' — nothing is reachable through them.
        is_session = ctx.account_info is not None and ctx.source != 'engine' and 'internal' not in sys_perms

        if is_session:
            # Sessions anchor to their own namespace, always — derived from
            # the authenticated identity, never from an explicit client_id.
            # A session-shaped ctx with no userId (e.g. a team-owned deploy
            # run's synthetic AccountInfo, which carries no user) is rejected
            # outright: accepting a client_id for it would unlock an
            # arbitrary user's store.
            session_user = getattr(ctx.account_info, 'userId', '') or ''
            if not session_user:
                raise PermissionError('Session identity carries no userId — cannot anchor a file store')
            if client_id and client_id != session_user:
                raise PermissionError('A session cannot anchor to a foreign user namespace')
            client_id = session_user
        elif not client_id:
            raise ValueError('internal/engine contexts must pass an explicit client_id')

        return FileStore(self, client_id, ctx, root)

    async def close_all_handles(self, connection_id, *, discard: bool = False) -> None:
        """
        Force-close every open file handle owned by a connection.

        Disconnect-time cleanup over the SHARED handle registry (handles are
        recorded store-wide, so this covers every FileStore instance the
        connection ever constructed). Every server caller passes
        ``discard=True``: a write handle still open when its owner ends was
        abandoned before its own close, so it is discarded and the file keeps
        its old content. That owner is a NODE whose binding or engine ended
        (``ai.doors``), or a CLIENT connection that disconnected or whose
        session ended (``TaskServer._dapbase_on_disconnected``,
        ``TaskConn._end_session``): a client must close a write to save it.
        ``discard=False`` commits every write handle instead. Failures are
        logged and swallowed (best-effort, mirrors FileStore._force_close_handle).

        Every handle is torn down even when this is cancelled: each handle's
        teardown runs to its end (``_teardown_handle``), the rest are then torn
        down too, and the cancel is raised last, so no handle stays registered
        with its path reserved.

        Args:
            connection_id: The ctx.conn_id string (or legacy int, coerced).
            discard: True (a node's binding or engine ended, or a client connection
                or its session ended) drops every write handle uncommitted
                (``IStore.discard_write``). False commits every write handle.

        Raises:
            asyncio.CancelledError: This was cancelled meanwhile (raised once every handle is torn down).
        """
        conn_id = str(connection_id)
        doomed = [h for h in self._shared_handles.values() if h.connection_id == conn_id]
        cancelled = False
        for handle in doomed:
            try:
                await self._teardown_handle(handle, discard=discard)
            except asyncio.CancelledError:
                # This handle's teardown still ran to its end; the remaining handles go too, then the cancel
                cancelled = True
        if cancelled:
            raise asyncio.CancelledError

    async def _teardown_handle(self, handle, *, discard: bool = False) -> None:
        """
        Force-close ONE handle: commit/close at the backend, then drop its
        registry entry and release any write lock. Best-effort — backend
        failures are logged and swallowed.

        THE single per-handle teardown sequence: both disconnect-time cleanup
        (close_all_handles above) and FileStore._force_close_handle delegate
        here so the close/commit/mark-closed/release-lock steps cannot drift.

        The handle's own lock (``FileHandle.lock``, which ``write_chunk``,
        ``close_write`` and ``discard_write`` take too) serializes this with
        an operation in flight on the handle: a teardown that finds the handle
        closing waits for that close and then finds it closed, so a commit
        that has begun is never discarded halfway, nor a discard committed.
        The whole teardown, the wait for that lock included, runs to its end
        even when this is cancelled (``run_to_end``): the handle is always
        dropped from the registry and its write lock released, and only after
        the backend call has ended.

        Args:
            handle: A FileHandle from the shared registry (None/closed = no-op).
            discard: True ends a write handle with ``IStore.discard_write`` (nothing
                is committed, the file keeps its old content) instead of
                ``close_write``. A read handle closes the same either way.

        Raises:
            asyncio.CancelledError: This was cancelled meanwhile (raised once the teardown has ended).
        """
        if handle is None or handle.closed:
            return
        await run_to_end(self._teardown_under_lock(handle, discard))

    async def _teardown_under_lock(self, handle, discard: bool) -> None:
        """
        The body of ``_teardown_handle``: under the handle's lock, end it at the backend, then drop it and its write lock.

        Args:
            handle: A FileHandle from the shared registry.
            discard: True discards a write handle instead of committing it.
        """
        from rocketlib import debug

        from .file_store import FileHandleMode

        async with handle.lock:
            # Ended while this waited for the lock (its own close or discard): nothing is left to do
            if handle.closed:
                return
            try:
                # Commit (or discard) a write handle, close a read handle, at the backend.
                if handle.mode == FileHandleMode.WRITE and (discard or handle.write_error is not None):
                    await run_to_end(self._store.discard_write(handle.path, handle.context))
                elif handle.mode == FileHandleMode.WRITE:
                    await run_to_end(self._store.close_write(handle.path, handle.context))
                else:
                    await self._store.close_read(handle.path, handle.context)
            except Exception as exc:
                # Best-effort cleanup — log at debug level so commit failures are
                # traceable rather than silently lost.
                debug(
                    f'Store._teardown_handle: failed to close {handle.handle_id} mode={handle.mode.value} path={handle.path}: {exc}'
                )
            finally:
                # Drop the registry entry and release any write lock.
                handle.closed = True
                self._shared_handles.pop(handle.handle_id, None)
                if handle.mode == FileHandleMode.WRITE:
                    self._shared_write_locks.discard(handle.path)

    # =========================================================================
    # Private Static Methods
    # =========================================================================

    @staticmethod
    def _get_default_storage_url() -> str:
        """
        Get the default storage URL for RocketRide DTC data.

        The ``store`` folder of :func:`rocketlib_folder`: ``~/.rocketlib/store``,
        or ``<temp>/.rocketlib/store`` when the home folder cannot be determined.

        Returns:
            str: Filesystem URL for the default storage path
        """
        storage_path = rocketlib_folder() / 'store'
        return f'filesystem://{storage_path.as_posix()}'

    @staticmethod
    def _expand_url_path(url: str) -> str:
        """Expand environment variables and tilde in URL."""

        # Expand %VAR% style (Windows)
        def replace_percent(match):
            var_name = match.group(1)
            return os.environ.get(var_name, match.group(0))

        url = re.sub(r'%([^%]+)%', replace_percent, url)

        # Expand ${VAR} style (Unix)
        def replace_brace(match):
            var_name = match.group(1)
            return os.environ.get(var_name, match.group(0))

        url = re.sub(r'\$\{([^}]+)\}', replace_brace, url)

        # Expand ~ to user home directory (only for filesystem URLs)
        if url.startswith('filesystem://'):
            scheme, path = url.split('://', 1)
            if path.startswith('~'):
                expanded_path = os.path.expanduser(path)
                url = f'{scheme}://{expanded_path}'

        return url


__all__ = [
    'Store',
    'IStore',
    'StorageError',
    'VersionMismatchError',
    'STORE_MAX_RETRY_ATTEMPTS',
    'LOG_PAGE_SIZE',
]
