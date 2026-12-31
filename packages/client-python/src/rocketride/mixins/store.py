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

"""
Storage Management for RocketRide Client.

Handle-based I/O: use fs_open/fs_read/fs_write/fs_close for streaming.
Convenience wrappers (fs_read_string, fs_write_json, etc.) handle
open/close internally.
"""

import asyncio
import os
from typing import Dict, Any, Iterator, List, NamedTuple, Optional
from ..core import DAPClient
from ..core.constants import STREAM_CHUNK


class VersionedJson(NamedTuple):
    """
    A JSON document and the version of exactly what was read (``fs_read_json_versioned``).

    ``version`` is an OPAQUE string: whatever the server's storage backend
    uses as a version (an object store's ETag, a filesystem modification
    time). Compare it for equality only and never parse it. It is None when
    there is none to tell.

    ``versioned`` says whether the server has versions at all: True when its
    answer carried a ``version`` (a string or null), False when it predates
    versions and answered none, in which case writes to it are never
    conditional.
    """

    value: Any
    version: Optional[str]
    versioned: bool


class JsonWrite(NamedTuple):
    """
    What a JSON write answered (``fs_write_json_versioned``).

    ``version`` is the file's new version (OPAQUE: compare it for equality
    only), or None when there is none to tell: an unconditional write, or a
    create whose bytes another writer replaced already or that could not be
    read back. A caller that conditions its next write reads the version
    first.

    ``versioned`` is False when the server predates versions: it then also
    ignored ``if_version`` and wrote unconditionally.
    """

    version: Optional[str]
    versioned: bool


class _AnyVersion:
    """The type of the default ``if_version``: no condition, the write or delete applies to whatever is there."""

    def __repr__(self) -> str:
        """Name it in a signature."""
        return 'ANY_VERSION'


#: The default ``if_version`` of ``fs_write_json``, ``fs_write_json_versioned`` and ``fs_delete``: no condition,
#: as these calls always were. (None is NOT this: for a write, None means "only while no file is there".)
ANY_VERSION: Any = _AnyVersion()


def _upload_chunks(file: Any) -> Iterator[bytes]:
    """
    The bytes of an upload's source, in chunks of at most ``STREAM_CHUNK`` bytes.

    Args:
        file: A local path (``str`` or ``os.PathLike``), bytes (``bytes``,
            ``bytearray``, ``memoryview``), or a binary file object (anything
            with ``read(size)`` returning bytes). A caller's file object is
            read, never closed; a path is opened here and closed again.

    Yields:
        The chunks, in order.

    Raises:
        TypeError: The source is none of these, or a file object returned text.
        OSError: A local path cannot be opened or read.
    """
    size = STREAM_CHUNK
    if isinstance(file, (str, os.PathLike)):
        with open(file, 'rb') as handle:
            while True:
                chunk = handle.read(size)
                if not chunk:
                    return
                yield chunk
    elif isinstance(file, (bytes, bytearray, memoryview)):
        view = memoryview(file)
        for offset in range(0, len(view), size):
            yield bytes(view[offset : offset + size])
    elif callable(getattr(file, 'read', None)):
        while True:
            chunk = file.read(size)
            if not chunk:
                return
            if isinstance(chunk, str):
                raise TypeError('An upload file object must be opened in binary mode: it returned text')
            yield bytes(chunk)
    else:
        raise TypeError('Cannot upload this: pass a local path, bytes or a binary file object')


def _answered_version(body: Any) -> 'tuple[Optional[str], bool]':
    """The version an answer carried and whether it carried the key at all (the server has versions)."""
    if not isinstance(body, dict) or 'version' not in body:
        return None, False
    version = body['version']
    return (version if isinstance(version, str) and version else None), True


class StoreMixin(DAPClient):
    """
    Provides handle-based file store and domain storage capabilities.

    Core methods (fs_open, fs_read, fs_write, fs_close) use handles for
    streaming I/O. Convenience wrappers handle open/close internally.
    Domain methods (save_project, get_template, etc.) are client-side
    wrappers that call the convenience methods with well-known paths.
    """

    _INVALID_PATH_CHARS = frozenset('*?<>|"\x00')

    def __init__(self, **kwargs):
        """Initialize storage capabilities."""
        super().__init__(**kwargs)

    # =========================================================================
    # Handle-Based I/O
    # =========================================================================

    async def fs_open(self, path: str, mode: str = 'r') -> Dict[str, Any]:
        """
        Open a file handle for reading or writing.

        Args:
            path: Relative path within the account store.
            mode: 'r' for read, 'w' for write.

        Returns:
            Dict with 'handle' (str). Read mode also includes 'size' (int).
        """
        self._validate_store_path(path)
        return await self.call('rrext_store', subcommand='fs_open', path=path, mode=mode)

    async def fs_read(self, handle: str, offset: int = 0, length: int = 4_194_304) -> bytes:
        """
        Read data from an open read handle.

        Args:
            handle: Handle ID returned by fs_open.
            offset: Byte offset to read from.
            length: Max bytes to read (default 4 MB).

        Returns:
            Bytes read. Empty bytes indicates EOF.
        """
        # fs_read returns binary data in response.arguments (not body), so use raw request
        request = self.build_request(
            command='rrext_store',
            arguments={'subcommand': 'fs_read', 'handle': handle, 'offset': offset, 'length': length},
        )
        response = await self.request(request)
        if self.did_fail(response):
            raise RuntimeError(response.get('message', 'Failed to read from handle'))
        return response.get('arguments', {}).get('data', b'')

    async def fs_write(self, handle: str, data: bytes) -> int:
        """
        Write data to an open write handle.

        Args:
            handle: Handle ID returned by fs_open.
            data: Raw bytes to write.

        Returns:
            Number of bytes written.
        """
        body = await self.call('rrext_store', subcommand='fs_write', handle=handle, data=data)
        return body.get('bytesWritten', 0)

    async def fs_close(self, handle: str, mode: str = 'r', *, discard: bool = False) -> None:
        """
        Close a file handle.

        Args:
            handle: Handle ID returned by fs_open.
            mode: 'r' or 'w' (must match the mode used in fs_open).
            discard: For a write handle, end the write without committing it:
                the file keeps the content it had before the open.
        """
        extra = {'discard': True} if discard else {}
        await self.call('rrext_store', subcommand='fs_close', handle=handle, mode=mode, **extra)

    async def fs_upload(self, path: str, file: Any) -> Dict[str, Any]:
        """
        Upload a file to the caller's file space, written in chunks through one write handle.

        The file is read in chunks of ``STREAM_CHUNK`` bytes, as
        ``fs_write_string`` writes, and each is sent with ``fs_write`` on the
        handle ``fs_open(path, 'w')`` opened; the close commits it. The first
        chunk is read before the handle is opened, so a source that cannot be
        read (a missing path) fails with the store untouched. A failure after
        the open discards the handle (``fs_close(handle, 'w', discard=True)``),
        so the file keeps what it had and a new one is not created; so does a
        cancel of the caller's task, whose discard is sent on its own.

        Args:
            path: The destination: a relative path in the caller's file space,
                such as ``.tmp/photo.png``.
            file: A local path (``str`` or ``os.PathLike``), bytes (``bytes``,
                ``bytearray``, ``memoryview``), or a binary file object (read,
                not closed).

        Returns:
            ``{'path': str, 'size': int}``: the stored path and its size in bytes.

        Raises:
            ValueError: The path is refused.
            TypeError: The file is none of the kinds taken.
            OSError: A local path cannot be opened or read.
            Exception: A store call failed.

        Example:
            stored = await client.fs_upload('.tmp/photo.png', 'photo.png')
        """
        self._validate_store_path(path)
        chunks = _upload_chunks(file)
        try:
            # Step 1: the first chunk, read before any handle exists: a source that cannot be read leaves the store untouched
            chunk = next(chunks, None)
            info = await self.fs_open(path, 'w')
            handle = info['handle']

            # Step 2: every chunk written on the one handle, then committed by the close
            size = 0
            try:
                while chunk is not None:
                    await self.fs_write(handle, chunk)
                    size += len(chunk)
                    chunk = next(chunks, None)
                await self.fs_close(handle, 'w')
            except asyncio.CancelledError:
                # The caller's task is ending and cannot wait here: the handle is discarded on its own,
                # so it holds no write lock and the next upload to the path is not refused
                discarding = asyncio.ensure_future(self.fs_close(handle, 'w', discard=True))
                discarding.add_done_callback(lambda done: done.cancelled() or done.exception())
                raise
            except Exception:
                # A failed upload is discarded, never committed: the file keeps what it had, and the
                # handle is closed so it holds no write lock
                try:
                    await self.fs_close(handle, 'w', discard=True)
                except Exception:
                    pass  # best-effort: the server discards a handle still open when the connection ends
                raise
            return {'path': path, 'size': size}
        finally:
            # The source is released: a local file is closed
            chunks.close()

    # =========================================================================
    # Other File Operations
    # =========================================================================

    async def fs_delete(self, path: str, *, if_version: Any = ANY_VERSION) -> None:
        """
        Delete a file; with ``if_version``, only while it is at that version.

        Args:
            path: Relative path within the account store.
            if_version: Left out, the delete is unconditional, as it always
                was. A version string ``fs_read_json_versioned`` returned:
                the server deletes the file only while it is still at that
                version (a file that is gone is a mismatch too). On S3 the
                version is checked and then the file deleted, not in one
                atomic step: a writer that replaces the file between the two
                can have its file deleted. The version is an OPAQUE string:
                compare it for equality only, never parse it. A server that
                predates versions ignores it and deletes unconditionally.
                None is refused: it means "only while no file is there" for a
                write, which a delete cannot mean.

        Raises:
            ValueError: ``if_version`` is None or not a version string.
            CommandException: The delete failed; ``code`` is
                ``STORE_VERSION_MISMATCH`` when the file is at another version
                or gone (the refused attempt deleted nothing).
        """
        self._validate_store_path(path)
        if if_version is not ANY_VERSION and (not isinstance(if_version, str) or not if_version):
            raise ValueError('fs_delete: if_version is a version string; leave it out for an unconditional delete')
        if if_version is ANY_VERSION:
            await self.call('rrext_store', subcommand='fs_delete', path=path)
            return
        await self.call('rrext_store', subcommand='fs_delete', path=path, ifVersion=if_version)

    async def fs_list_dir(self, path: str = '') -> Dict[str, Any]:
        """
        List immediate children of a directory.

        Args:
            path: Relative directory path (default: account root).

        Returns:
            Dict with keys: entries (list of {name, type, size?, modified?}), count.
            File entries include size (bytes) and modified (epoch timestamp).
        """
        if path:
            self._validate_store_path(path)
        return await self.call('rrext_store', subcommand='fs_list_dir', path=path)

    async def fs_mkdir(self, path: str) -> None:
        """
        Create a directory.

        Args:
            path: Relative directory path.
        """
        self._validate_store_path(path)
        await self.call('rrext_store', subcommand='fs_mkdir', path=path)

    async def fs_rmdir(self, path: str, *, recursive: bool = False) -> None:
        """
        Remove a directory.

        Args:
            path: Relative directory path. Must be non-empty and must not start
                with ``/`` or ``\\`` — destructive ops reject absolute-like
                paths so a bad input cannot act on the account root.
            recursive: Keyword-only. If True, delete all contents recursively
                (default: False).

        Raises:
            ValueError: If ``path`` is empty or absolute-like.
            RuntimeError: If directory is not empty and recursive is False.
        """
        self._validate_relative_path(path, 'path')
        await self.call('rrext_store', subcommand='fs_rmdir', path=path, recursive=recursive)

    async def fs_stat(self, path: str) -> Dict[str, Any]:
        """
        Get file or directory metadata.

        Args:
            path: Relative path within the account store.

        Returns:
            Dict with keys: exists, type (file|dir), size (bytes, files only),
            modified (epoch timestamp, files only).
        """
        self._validate_store_path(path)
        return await self.call('rrext_store', subcommand='fs_stat', path=path)

    async def fs_rename(self, old_path: str, new_path: str) -> None:
        """
        Rename a file or directory.

        On object stores this is implemented as copy + delete. For directories,
        all contents are moved recursively.

        Args:
            old_path: Current relative path within the account store. Must be
                non-empty and must not start with ``/`` or ``\\``.
            new_path: New relative path within the account store. Same
                constraints as ``old_path``.

        Raises:
            ValueError: If either path is empty or absolute-like.
            RuntimeError: If old_path does not exist or rename fails.
        """
        self._validate_relative_path(old_path, 'old_path')
        self._validate_relative_path(new_path, 'new_path')
        await self.call('rrext_store', subcommand='fs_rename', old_path=old_path, new_path=new_path)

    async def fs_get_url(self, path: str, expires_in: int = 3600, download_name: str = None) -> str:
        """
        Get a direct HTTP URL for accessing a file in the store.

        For cloud backends (S3, Azure) this returns a presigned/SAS URL.
        For local filesystem backends this returns a JWT-signed URL pointing
        at the server's ``/task/fetch`` endpoint.

        The returned URL can be used directly in browsers for streaming
        media, downloading files, or embedding in ``<img>``/``<video>`` tags.

        Args:
            path: Relative path within the account store.
            expires_in: URL validity in seconds (default 3600).
            download_name: If set, the URL forces a browser download with this
                filename (``Content-Disposition: attachment``). This is the only
                reliable way to set the download filename for cross-origin cloud
                URLs, where the browser ``<a download>`` attribute is ignored.
                When ``None`` (default) the URL is served inline for streaming.

        Returns:
            A direct HTTP(S) URL to the file.
        """
        self._validate_relative_path(path, 'path')
        result = await self.call(
            'rrext_store',
            subcommand='fs_geturl',
            path=path,
            expires_in=expires_in,
            download_name=download_name,
        )
        return result['url']

    async def fs_read_many(self, paths: List[str]) -> List[Dict[str, Any]]:
        """
        Batch-read many small files in one round trip.

        Designed for many-small-file access patterns (the App Builder's
        lockfile-resolved node_modules view, type manifests) where per-file
        open/read/close is too chatty. Missing/unreadable files are
        per-entry results (``ok: False``), never a call failure.

        Args:
            paths: Store paths to read (max 256 per call; 32 MiB total).

        Returns:
            One dict per requested path IN ORDER:
            ``{'path': str, 'ok': bool, 'data': bytes | None, 'error': str | None}``.
        """
        # Client-side cap with a clear error before any wire traffic
        if not paths:
            return []
        if len(paths) > 256:
            raise ValueError(f'fs_read_many caps at 256 paths per call (got {len(paths)})')
        for p in paths:
            self._validate_relative_path(p, 'path')

        # The blobs ride response.arguments.data as one binary frame (4-byte
        # big-endian length prefix per blob, in request order); body.entries
        # carries the per-path metadata — so use a raw request like fs_read.
        request = self.build_request(
            command='rrext_store',
            arguments={'subcommand': 'fs_read_many', 'paths': paths},
        )
        response = await self.request(request)
        if self.did_fail(response):
            raise RuntimeError(response.get('message', 'fs_read_many failed'))

        entries = response.get('body', {}).get('entries', [])
        frame = response.get('arguments', {}).get('data', b'') or b''

        # Decode the length-prefixed frame in entry order
        results: List[Dict[str, Any]] = []
        offset = 0
        for entry in entries:
            # Every entry (failed ones included) contributes one blob, so a
            # short frame is corruption — fail loudly, never return wrong bytes.
            if offset + 4 > len(frame):
                raise RuntimeError('fs_read_many frame truncated (missing length prefix)')
            length = int.from_bytes(frame[offset : offset + 4], 'big')
            offset += 4
            if offset + length > len(frame):
                raise RuntimeError('fs_read_many frame truncated (payload shorter than its length prefix)')
            data = bytes(frame[offset : offset + length])
            offset += length
            if entry.get('ok'):
                results.append({'path': entry.get('path'), 'ok': True, 'data': data, 'error': None})
            else:
                results.append({'path': entry.get('path'), 'ok': False, 'data': None, 'error': entry.get('error')})
        if offset != len(frame):
            raise RuntimeError(f'fs_read_many frame has {len(frame) - offset} trailing bytes')
        return results

    # =========================================================================
    # Convenience Wrappers (text/JSON over binary)
    # =========================================================================

    async def fs_read_string(self, path: str, encoding: str = 'utf-8') -> str:
        """Read a file as a decoded string."""
        info = await self.fs_open(path, 'r')
        handle = info['handle']
        try:
            chunks = []
            offset = 0
            while True:
                chunk = await self.fs_read(handle, offset)
                if not chunk:
                    break
                chunks.append(chunk)
                offset += len(chunk)
            return b''.join(chunks).decode(encoding)
        finally:
            await self.fs_close(handle, 'r')

    async def fs_write_string(self, path: str, text: str, encoding: str = 'utf-8') -> None:
        """
        Write a string to a file.

        The text is encoded before the write handle is opened: closing a write
        handle commits it, so text the encoding cannot carry must fail while the
        file still holds its old content.

        The text goes out in writes of at most ``STREAM_CHUNK`` bytes on the one
        handle. A single write of the whole text could be over the transport's
        message limit, which refuses it before anything is sent; the handle,
        already open, was then closed with nothing written, and that close
        replaced the file with an empty one.

        Args:
            path: Relative path within the account store.
            text: The file's new content.
            encoding: The text encoding (default UTF-8).

        Raises:
            UnicodeEncodeError: The encoding cannot carry the text (nothing was opened).
            Exception: A store call failed.
        """
        # Encode first: a failure here leaves no handle to commit
        data = text.encode(encoding)
        info = await self.fs_open(path, 'w')
        handle = info['handle']
        try:
            # At least one write, so an empty text is sent as it always was
            for offset in range(0, max(len(data), 1), STREAM_CHUNK):
                await self.fs_write(handle, data[offset : offset + STREAM_CHUNK])
            await self.fs_close(handle, 'w')
        except Exception:
            # A failed write is still closed, which commits what reached the server.
            # The client API has no verb that drops a write handle; one left open
            # would hold the path's write lock for the rest of this connection (the
            # server discards it, unsaved, only when the connection ends)
            try:
                await self.fs_close(handle, 'w')
            except Exception:
                pass
            raise

    async def fs_read_json(self, path: str) -> Any:
        """Read a JSON file in ONE round trip. Returns the parsed object."""
        self._validate_store_path(path)
        body = await self.call('rrext_store', subcommand='fs_get_json', path=path)
        return body.get('value')

    async def fs_read_json_versioned(self, path: str) -> VersionedJson:
        """
        Read a JSON file in ONE round trip, with the version of exactly what was read.

        Pass the version to ``fs_write_json`` / ``fs_write_json_versioned`` as
        ``if_version`` (or to ``fs_delete``) to have the server refuse the
        write when another writer changed the file in between.

        The version is an OPAQUE string: whatever the server's storage backend
        uses (an object store's ETag, a filesystem modification time). Compare
        it for equality only and never parse it.

        Args:
            path: Relative path within the account store.

        Returns:
            ``VersionedJson(value, version, versioned)``: ``versioned`` is
            False (and ``version`` None) when the server predates versions,
            whose answer carries no ``version`` at all.
        """
        self._validate_store_path(path)
        body = await self.call('rrext_store', subcommand='fs_get_json', path=path, withVersion=True)
        version, versioned = _answered_version(body)
        return VersionedJson((body or {}).get('value'), version, versioned)

    async def fs_write_json(self, path: str, obj: Any, if_version: Any = ANY_VERSION) -> None:
        """
        Write an object as JSON in ONE round trip; optionally only while the file is at a version.

        The handle sequence (fs_open, fs_write, fs_close) takes three round
        trips, and its write is saved only by its fs_close: one still open
        when the connection ends is discarded. A single request writes the
        whole document or nothing: one that never arrives leaves the file
        untouched.

        The whole value travels in that message, so this is for complete
        documents (it always was). Large payloads belong on the handle API.

        ``if_version`` is as for ``fs_write_json_versioned``, which also
        returns the file's new version.

        Raises:
            CommandException: The write failed; ``code`` is
                ``STORE_VERSION_MISMATCH`` when the ``if_version`` condition
                did not hold. The refused attempt wrote nothing; an earlier
                request whose answer was lost, or on S3 an earlier attempt of
                the same call, may already have stored the bytes, and another
                writer may since have replaced them.
        """
        await self.fs_write_json_versioned(path, obj, if_version)

    async def fs_write_json_versioned(self, path: str, obj: Any, if_version: Any = ANY_VERSION) -> JsonWrite:
        """
        Write an object as JSON in ONE round trip and return what it answered: the file's new version.

        Args:
            path: Relative path within the account store.
            obj: Any JSON-serialisable value.
            if_version: Left out, the write replaces whatever is there (as
                ``fs_write_json`` always has). A version string (as
                ``fs_read_json_versioned`` returned it): only while the file
                is still at that version. None: only while no file is there,
                for creating a file that must not exist yet (a version read as
                None is no version to condition on: read again, or stop). The
                server decides atomically. The version is an OPAQUE string:
                compare it for equality only, never parse it.

        Returns:
            ``JsonWrite(version, versioned)``. ``version`` is the new version,
            or None when there is none to tell (an unconditional write, or a
            create whose bytes another writer replaced already or that could
            not be read back): a caller that conditions its next write reads
            the version first. ``versioned`` is False when the server predates
            versions: it then also ignored ``if_version`` and wrote
            unconditionally.

        Raises:
            CommandException: The write failed; ``code`` is
                ``STORE_VERSION_MISMATCH`` when the ``if_version`` condition
                did not hold. The refused attempt wrote nothing; an earlier
                request whose answer was lost, or on S3 an earlier attempt of
                the same call, may already have stored the bytes, and another
                writer may since have replaced them.
        """
        self._validate_store_path(path)
        if if_version is ANY_VERSION:
            body = await self.call('rrext_store', subcommand='fs_put_json', path=path, value=obj)
        else:
            body = await self.call('rrext_store', subcommand='fs_put_json', path=path, value=obj, ifVersion=if_version)
        return JsonWrite(*_answered_version(body))

    # =========================================================================
    # Domain Convenience - Projects
    # =========================================================================
    # Domain Convenience - Templates
    # =========================================================================

    async def save_template(self, template_id: str, pipeline: Dict[str, Any]) -> None:
        """Save a template pipeline to .templates/<template_id>.json."""
        self._validate_id(template_id, 'template_id')
        if not pipeline or not isinstance(pipeline, dict):
            raise ValueError('pipeline must be a non-empty dictionary')

        await self.fs_write_json(f'.templates/{template_id}.json', pipeline)

    async def get_template(self, template_id: str) -> Dict[str, Any]:
        """Get a template by ID from .templates/<template_id>.json."""
        self._validate_id(template_id, 'template_id')

        return await self.fs_read_json(f'.templates/{template_id}.json')

    async def delete_template(self, template_id: str) -> None:
        """Delete a template by ID."""
        self._validate_id(template_id, 'template_id')

        await self.fs_delete(f'.templates/{template_id}.json')

    async def get_all_templates(self) -> Dict[str, Any]:
        """List all templates with summaries."""
        return await self._get_all_items('.templates', 'id', 'templates')

    # =========================================================================
    # Domain Convenience - Logs (Retired)
    # =========================================================================

    async def save_log(self, project_id: str, source: str, contents: Dict[str, Any]) -> str:
        """
        Retired: fails on RocketRide 4.0+ servers for non-``sys.admin`` callers.

        ``.logs/`` is system-owned (``SYSTEM_TREES``) and ``rrext_store`` rejects
        direct access with ``.logs/ is system-owned (use its API)``. Use the
        run-log API (``client.log.*`` / ``rrext_log``) for server-recorded run
        logs, or store custom JSON documents with ``fs_write_json`` under a
        regular path outside ``.logs/``.

        For ``sys.admin`` callers or older servers, ``contents`` must be a
        non-empty dict containing ``contents['body']['startTime']``; writes
        ``.logs/<project_id>/<source>-<startTime>.log`` and returns the
        generated filename (``<source>-<startTime>.log``).
        """
        self._validate_id(project_id, 'project_id')
        self._validate_id(source, 'source')
        if not contents or not isinstance(contents, dict):
            raise ValueError('contents must be a non-empty dictionary')

        start_time = contents.get('body', {}).get('startTime')
        if start_time is None:
            raise ValueError('contents must contain body.startTime')

        filename = f'{source}-{start_time}.log'
        await self.fs_write_json(f'.logs/{project_id}/{filename}', contents)
        return filename

    async def get_log(self, project_id: str, name: str) -> Dict[str, Any]:
        """
        Retired: fails on RocketRide 4.0+ servers for non-``sys.admin`` callers.

        ``.logs/`` is system-owned (``SYSTEM_TREES``) and ``rrext_store`` rejects
        direct access with ``.logs/ is system-owned (use its API)``. Use
        ``client.log.*`` (``rrext_log``) for server-recorded run logs, or
        ``fs_read_json`` under a regular path outside ``.logs/``.
        """
        self._validate_id(project_id, 'project_id')
        if not name:
            raise ValueError('name is required')

        return await self.fs_read_json(f'.logs/{project_id}/{name}')

    async def delete_log(self, project_id: str, name: str) -> None:
        """
        Retired: fails on RocketRide 4.0+ servers for non-``sys.admin`` callers.

        ``.logs/`` is system-owned (``SYSTEM_TREES``) and ``rrext_store`` rejects
        direct access with ``.logs/ is system-owned (use its API)``. Use
        ``client.log.delete()`` (``rrext_log``) for server-recorded run logs, or
        ``fs_delete`` under a regular path outside ``.logs/``.
        """
        self._validate_id(project_id, 'project_id')
        if not name:
            raise ValueError('name is required')

        await self.fs_delete(f'.logs/{project_id}/{name}')

    async def list_logs(self, project_id: str, source: Optional[str] = None) -> list[dict]:
        """
        Retired: fails on RocketRide 4.0+ servers for non-``sys.admin`` callers.

        ``.logs/`` is system-owned (``SYSTEM_TREES``) and ``rrext_store`` rejects
        direct access with ``.logs/ is system-owned (use its API)``. Use
        ``client.log.streams()`` / ``client.log.chapters()`` (``rrext_log``) for
        server-recorded run logs, or ``fs_list_dir`` under a regular path
        outside ``.logs/``.
        """
        self._validate_id(project_id, 'project_id')
        if source:
            self._validate_id(source, 'source')

        dir_result = await self.fs_list_dir(f'.logs/{project_id}')
        logs = [
            {'name': e['name'], 'modified': e.get('modified')}
            for e in dir_result.get('entries', [])
            if e['type'] == 'file' and e['name'].endswith('.log')
        ]

        if source:
            logs = [entry for entry in logs if entry['name'].startswith(f'{source}-')]

        logs.sort(key=lambda entry: entry.get('modified') or 0)
        return logs

    # =========================================================================
    # Private
    # =========================================================================

    async def _get_all_items(self, directory: str, id_key: str, list_key: str) -> Dict[str, Any]:
        """List all items in a domain directory with pipeline summaries."""
        dir_result = await self.fs_list_dir(directory)
        json_entries = [e for e in dir_result.get('entries', []) if e['type'] == 'file' and e['name'].endswith('.json')]

        items = []
        for entry in json_entries:
            try:
                item_id = entry['name'][:-5]
                pipeline = await self.fs_read_json(f'{directory}/{entry["name"]}')
                sources = []
                for component in pipeline.get('components', []):
                    config = component.get('config', {})
                    if config.get('mode') == 'Source':
                        sources.append(
                            {
                                'id': component.get('id'),
                                'provider': component.get('provider'),
                                'name': config.get('name', component.get('id')),
                            }
                        )
                items.append(
                    {
                        id_key: item_id,
                        'name': pipeline.get('name', 'Untitled'),
                        'description': pipeline.get('description', ''),
                        'sources': sources,
                        'totalComponents': len(pipeline.get('components', [])),
                    }
                )
            except Exception as e:
                import logging

                logging.getLogger(__name__).debug('Failed to read %s/%s: %s', directory, entry['name'], e)
                continue

        return {list_key: items, 'count': len(items)}

    @staticmethod
    def _validate_store_path(path: str) -> None:
        """Validate a store path before sending to the server."""
        for segment in path.replace('\\', '/').split('/'):
            if segment == '..':
                raise ValueError(f'Path traversal not allowed: {path}')
            if segment and any(c in StoreMixin._INVALID_PATH_CHARS or ord(c) < 0x20 for c in segment):
                raise ValueError(f'Path contains invalid characters: {path}')

    @staticmethod
    def _validate_relative_path(path: str, name: str = 'path') -> None:
        """
        Validate a path for destructive operations (rmdir, rename).

        Stricter than ``_validate_store_path``: rejects empty strings and paths
        with a leading ``/`` or ``\\`` so a bad input cannot slip past and act
        on the account root. Delegates to ``_validate_store_path`` for the
        per-segment character/traversal checks.
        """
        if not isinstance(path, str) or not path:
            raise ValueError(f'{name} must be a non-empty string')
        if path.startswith('/') or path.startswith('\\'):
            raise ValueError(f'{name} must be a relative path (got {path!r})')
        StoreMixin._validate_store_path(path)

    @staticmethod
    def _validate_id(value: str, name: str) -> None:
        """Validate that a domain identifier is a safe single path segment."""
        if not value:
            raise ValueError(f'{name} is required')
        if '/' in value or '\\' in value:
            raise ValueError(f'{name} must not contain path separators')
        if any(c in StoreMixin._INVALID_PATH_CHARS or ord(c) < 0x20 for c in value):
            raise ValueError(f'{name} contains invalid characters: {value}')

    def _check_response(self, response: Dict[str, Any]) -> None:
        """Raise RuntimeError if the response indicates failure."""
        if self.did_fail(response):
            raise RuntimeError(response.get('message', 'Unknown storage error'))
