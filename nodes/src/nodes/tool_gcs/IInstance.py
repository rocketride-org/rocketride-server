# =============================================================================
# RocketRide Engine
# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""
Google Cloud Storage tool node instance.

The bucket, the object prefix and the download cap are this call's
(``self.settings``). A download is written to the caller's ``.node-storage``
(``self.files``, under the provider's own ``tool_gcs/`` folder), not to the
engine host's disk, so whichever replica serves the next call, and the
filesystem tool, can read it. Only the most recent download of a bucket and
prefix is kept: its path is the node's state (``tool_gcs.last_download:``
followed by the bucket and prefix), and a new download from them deletes it
from any replica. The caller's ``.node-storage`` and state pool are shared by
every node of every pipeline the caller runs, so every download gets a path
of its own (no download overwrites another's file), and the record is per
bucket and prefix: a node deleting its previous download never reaches a
file a node reading another bucket or prefix still names.
"""

from __future__ import annotations

import contextlib
import secrets
from typing import Any

from rocketlib import IInstanceBase, tool_function, warning

from .IGlobal import IGlobal

# ==== Constants ==================================================================

#: Where downloads land in the caller's ``.node-storage``: the provider's own folder.
DOWNLOAD_ROOT = 'tool_gcs'

#: The start of the state key holding the path of the most recent download of a bucket and prefix.
LAST_DOWNLOAD_KEY = 'tool_gcs.last_download'


def join_gcs_prefix(node_prefix: str, extra: str = '') -> str:
    """Join the configured bucket prefix with an optional runtime path.

    A non-empty node prefix always ends with ``/`` so ``list_blobs`` matches
    that directory rather than any key that merely starts with the same text.
    """
    full_prefix = ''
    if node_prefix:
        full_prefix = node_prefix.rstrip('/') + '/'
    if extra:
        full_prefix += extra.lstrip('/')
    return full_prefix


def _as_dict(args: Any) -> dict:
    return args if isinstance(args, dict) else {}


def last_download_key(bucket: str, prefix: str) -> str:
    """
    The state key recording the most recent download from one bucket and prefix.

    The caller's state pool is shared by every node of every pipeline, so
    the record is named by what it records downloads OF: two nodes reading
    one bucket and prefix keep one most recent download between them, and a
    node reading another bucket or prefix never deletes theirs.

    Args:
        bucket: The call's bucket name.
        prefix: The call's object prefix ('' for the whole bucket).

    Returns:
        ``tool_gcs.last_download:<bucket>/<prefix>/`` (``.../<bucket>/`` for no prefix).
    """
    # The prefix normalized as list and download join it, so 'data' and 'data/' name one record
    return f'{LAST_DOWNLOAD_KEY}:{bucket}/{join_gcs_prefix(prefix)}'


def download_path(object_name: str, download_id: str) -> str:
    """
    The ``.node-storage`` path one download of an object lands at.

    Args:
        object_name: The object's full name in the bucket (prefix included).
        download_id: This download's id, which leads the file name.

    Returns:
        A relative path under ``tool_gcs/`` that keeps the object's folders,
        its file name led by the download's id (``tool_gcs/data/<id>-a.txt``).
    """
    # The object's own folders, every empty, '.' and '..' segment dropped, so
    # the path stays under the provider's folder whatever the object is called
    parts = [part for part in object_name.replace('\\', '/').split('/') if part not in ('', '.', '..')]
    *folders, name = parts or ['object']

    # The download's id leads the file name: no two downloads share a path
    return '/'.join([DOWNLOAD_ROOT, *folders, f'{download_id}-{name}'])


class IInstance(IInstanceBase):
    """GCS instance, providing tool functions for reading and listing files."""

    IGlobal: IGlobal

    def _bucket_settings(self) -> tuple[str, str]:
        """This call's bucket name (the connection's one bucket when the call names none) and object prefix."""
        settings = self.settings
        bucket = str(settings.bucketName or '').strip() or str(self.IGlobal.only_bucket() or '')
        return bucket, str(settings.prefix or '').strip()

    def _publish_download(self, data: bytes, object_name: str) -> str:
        """
        Store ``data`` as the most recent download of the call's bucket and prefix, and delete the one it replaces.

        The path is this download's own, so the write needs no lock (a write
        of up to ``maxDownloadBytes`` would outlast the lock's lease and the
        other callers' wait), and a concurrent download can neither overwrite
        it nor delete it before it is recorded: a path is recorded once, and
        only the download that replaces that record deletes it. The record is
        read and written under the state lock.

        Args:
            data: The object's bytes.
            object_name: The object's full name in the bucket.

        Returns:
            The download's path in the caller's ``.node-storage``.
        """
        # Step 1: the bytes at a path of their own, and the record of this bucket and prefix
        path = download_path(object_name, secrets.token_hex(8))
        key = last_download_key(*self._bucket_settings())
        self.files.write(path, data)

        # Step 2: the record now names this download; the one it named before is returned
        try:
            with self.state.lock(key):
                previous = self.state.get(key)
                self.state.put(key, path)
        except BaseException:
            # Never recorded, so nothing would ever delete it
            with contextlib.suppress(Exception):
                self.files.delete(path)
            raise

        # Step 3: the download it replaced goes; a failure leaves a stray file, never a lost one
        if previous and previous != path:
            try:
                self.files.delete(previous)
            except Exception as e:
                warning(f'tool_gcs: failed to remove the previous download {previous}: {e}')
        return path

    @staticmethod
    def _read_capped(blob: Any, max_bytes: int) -> bytes | None:
        """
        Read one object, refusing more than ``max_bytes``.

        Args:
            blob: The object's blob handle.
            max_bytes: This call's download cap.

        Returns:
            The object's bytes, or None when it grew past the cap since it was sized.
        """
        with blob.open('rb') as reader:
            data = reader.read(max_bytes + 1)
        return None if len(data) > max_bytes else data

    @tool_function(
        description=(
            "Download a file from Google Cloud Storage into the caller's node storage. Returns a "
            'dictionary containing the path of the downloaded file there (readable with the '
            'filesystem tool). Only the most recent download from this bucket and prefix is kept: a new '
            'download deletes the previous one. Objects larger than the configured maxDownloadBytes are rejected.'
        ),
        input_schema={
            'type': 'object',
            'required': ['file_name'],
            'properties': {
                'file_name': {
                    'type': 'string',
                    'description': 'The name/path of the file in the bucket to download.',
                },
            },
        },
    )
    def download_file(self, args: dict | None = None) -> dict[str, Any]:
        """Download one object of the call's bucket into the caller's ``.node-storage``; a failure is ``{'error'}``."""
        # Step 1: the object the agent names, and a connected client
        args = _as_dict(args)
        file_name = str(args.get('file_name') or '')
        client = self.IGlobal.gcs_client()
        if not client:
            return {'error': 'GCS client is not connected.'}

        # Step 2: this call's bucket, and the object's full name under its prefix
        bucket_name, prefix = self._bucket_settings()
        if not bucket_name:
            return {'error': 'Bucket name not configured.'}
        if not self.IGlobal.may_read(bucket_name):
            return {'error': f'Bucket {bucket_name!r} is not one this connection may read.'}
        file_name = join_gcs_prefix(prefix, file_name)
        max_bytes = self.settings.maxDownloadBytes

        try:
            # Step 3: the object's listed size, refused before any byte is fetched when over the cap
            bucket = client.bucket(bucket_name)
            blob = bucket.blob(file_name)
            blob.reload()
            size = blob.size or 0
            if size > max_bytes:
                return {
                    'error': (
                        f'Object {file_name!r} is {size} bytes, which exceeds '
                        f'maxDownloadBytes ({max_bytes}). Increase the limit or download a smaller object.'
                    )
                }

            # Step 4: the bytes, capped again. Read through a fresh handle of the generation
            # just sized, so the size check and the read name one version
            current = bucket.blob(file_name, generation=blob.generation)
            data = self._read_capped(current, max_bytes)
            if data is None:
                return {
                    'error': (
                        f'Object {file_name!r} grew past maxDownloadBytes ({max_bytes}) while it was read. '
                        'Increase the limit or download a smaller object.'
                    )
                }

            # Step 5: into the caller's .node-storage, replacing this bucket and prefix's previous download
            path = self._publish_download(data, file_name)
            return {'success': True, 'path': path, 'size': len(data)}
        except Exception as e:
            return {'error': f'Failed to download file: {e}'}

    @tool_function(
        description='List files in the configured Google Cloud Storage bucket.',
        input_schema={
            'type': 'object',
            'properties': {
                'prefix': {'type': 'string', 'description': 'Optional prefix to filter files.'},
                'max_results': {
                    'type': 'integer',
                    'description': 'Maximum number of files to return (default 10).',
                },
            },
        },
    )
    def list_files(self, args: dict | None = None) -> list[str]:
        args = _as_dict(args)
        prefix = str(args.get('prefix') or '')
        try:
            max_results = int(args.get('max_results') or 10)
        except (TypeError, ValueError):
            max_results = 10

        client = self.IGlobal.gcs_client()
        if not client:
            return ['Error: GCS client is not connected.']

        bucket_name, node_prefix = self._bucket_settings()
        if not bucket_name:
            return ['Error: Bucket name not configured.']
        if not self.IGlobal.may_read(bucket_name):
            return [f'Error: Bucket {bucket_name!r} is not one this connection may read.']

        full_prefix = join_gcs_prefix(node_prefix, prefix)

        try:
            bucket = client.bucket(bucket_name)
            blobs = bucket.list_blobs(prefix=full_prefix, max_results=max_results)
            return [blob.name for blob in blobs]
        except Exception as e:
            return [f'Failed to list files: {e}']
