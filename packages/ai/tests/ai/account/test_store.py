"""
Unit tests for Store interface and implementations.

Tests cover:
- Store factory and URL parsing
- Filesystem backend (real I/O)
- S3 backend (mocked)
- Azure backend (mocked)
- Error handling
"""

import asyncio
import configparser
import ctypes
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

import pytest

from ai.account.file_store import FileStore
from ai.account.models import RequestContext
from ai.account.store import (
    STORE_MAX_RETRY_ATTEMPTS,
    Store,
    StorageError,
    StorageNotFoundError,
    VersionMismatchError,
)
from ai.account.store_providers.azure import AzureBlobStore
from ai.account.store_providers.filesystem import FilesystemStore
from ai.account.store_providers.filesystem.filesystem import _os_path
from ai.account.store_providers.memory import MemoryStore
from ai.account.store_providers.s3 import S3Store


async def _until_entered(entered: asyncio.Event, operation: asyncio.Future, timeout: float = 10) -> None:
    """
    Wait for a parked operation to reach its gate, raising (never waiting on) one that ends or stalls first.

    Args:
        entered: Set by the gate when the operation reaches it.
        operation: The operation's task.
        timeout: Seconds it may take to reach the gate.

    Raises:
        Exception: What the operation raised, when it ended before its gate.
        AssertionError: It ended without raising, or reached nothing within ``timeout`` (it is then cancelled).
    """
    gate = asyncio.ensure_future(entered.wait())
    try:
        await asyncio.wait({gate, operation}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
    finally:
        gate.cancel()
    if entered.is_set():
        return
    if operation.done():
        await operation
        raise AssertionError('the operation ended without reaching its gate')
    operation.cancel()
    raise AssertionError(f'the operation did not reach its gate within {timeout} seconds')


class BaseStoreTest:
    """Base test class for Store implementations.

    This class defines common tests for all Store implementations. Each specific
    backend (filesystem, memory, S3, Azure) will have its own test class that
    inherits from this and provides the appropriate store fixture.
    """

    @pytest.mark.asyncio
    async def test_write_and_read_file(self, store):
        """Test writing and reading a file."""
        filename = 'test/file.txt'
        data = 'Hello, World!'

        # Write file
        await store.write_file(filename, data)

        # Read file
        content = await store.read_file(filename)

        assert content == data

    @pytest.mark.asyncio
    async def test_write_bytes_round_trips_every_byte_value(self, store):
        """What a backend's own write_bytes stores, its own read_bytes returns byte-identical: every value 0x00-0xFF."""
        payload = bytes(range(256)) * 2

        await store.write_bytes('bytes/every-value.bin', payload)

        assert await store.read_bytes('bytes/every-value.bin') == payload

    @pytest.mark.asyncio
    async def test_overwrite_existing_file(self, store):
        """Test overwriting an existing file."""
        filename = 'overwrite.txt'

        # Write initial content
        await store.write_file(filename, 'Initial content')

        # Overwrite with new content
        new_data = 'New content'
        await store.write_file(filename, new_data)

        # Verify new content
        content = await store.read_file(filename)
        assert content == new_data

    @pytest.mark.asyncio
    async def test_read_nonexistent_file(self, store):
        """A missing file is StorageNotFoundError, not just any StorageError."""
        with pytest.raises(StorageNotFoundError) as exc_info:
            await store.read_file('nonexistent.txt')

        assert 'File not found' in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_open_read_nonexistent_file(self, store):
        """open_read is the path FileStore.read takes; a missing file must be StorageNotFoundError there too."""
        with pytest.raises(StorageNotFoundError, match='File not found'):
            await store.open_read('nonexistent.txt')

    @pytest.mark.asyncio
    async def test_unicode_content(self, store):
        """Test writing and reading Unicode content."""
        filename = 'unicode.txt'
        data = 'Hello 世界 🌍 Привет'

        await store.write_file(filename, data)
        content = await store.read_file(filename)

        assert content == data

    @pytest.mark.asyncio
    async def test_multiline_content(self, store):
        """Test writing and reading multiline content."""
        filename = 'multiline.txt'
        data = 'Line 1\nLine 2\nLine 3\n'

        await store.write_file(filename, data)
        content = await store.read_file(filename)

        assert content == data

    @pytest.mark.asyncio
    async def test_empty_file(self, store):
        """Test writing and reading an empty file."""
        filename = 'empty.txt'
        data = ''

        await store.write_file(filename, data)
        content = await store.read_file(filename)

        assert content == data

    @pytest.mark.asyncio
    async def test_path_traversal_protection(self, store):
        """Test that path traversal attempts are blocked."""
        with pytest.raises(StorageError) as exc_info:
            await store.write_file('../../../etc/passwd', 'malicious')

        assert 'Path traversal detected' in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_write_bytes_if_absent_creates_a_file_once(self, store):
        """The first create of a path stores its bytes; a later one finds the file there and leaves it as it is."""
        # The first create stores its bytes; the second is refused and changes nothing
        assert await store.write_bytes_if_absent('once/doc.json', b'{"id": "first"}') is True
        assert await store.write_bytes_if_absent('once/doc.json', b'{"id": "second"}') is False
        assert await store.read_bytes('once/doc.json') == b'{"id": "first"}'

    @pytest.mark.asyncio
    async def test_write_bytes_if_absent_takes_a_name_as_long_as_a_write_does(self, store):
        """A 255-byte name a plain write takes is created once too: the temporary file's name does not grow with it."""
        # A plain write of a 255-byte name, then a create-once of another name of the same length beside it
        name = 'n' * 250 + '.json'
        await store.write_bytes(f'long/{name}', b'written')
        assert await store.write_bytes_if_absent(f'long/other-{name[6:]}', b'created') is True
        assert await store.read_bytes(f'long/other-{name[6:]}') == b'created'

    @pytest.mark.asyncio
    async def test_write_bytes_if_absent_never_replaces_a_written_file(self, store):
        """A file written by any other operation is there too: the create leaves it as it is."""
        await store.write_bytes('kept.json', b'written')
        assert await store.write_bytes_if_absent('kept.json', b'created') is False
        assert await store.read_bytes('kept.json') == b'written'

    @pytest.mark.asyncio
    async def test_large_file(self, store):
        """Test writing and reading a large file."""
        filename = 'large.txt'
        # Create 1MB of data
        data = 'A' * (1024 * 1024)

        await store.write_file(filename, data)
        content = await store.read_file(filename)

        assert content == data
        assert len(content) == 1024 * 1024

    # -------------------------------------------------------------------------
    # list_entries
    # -------------------------------------------------------------------------

    @pytest.fixture
    async def populated_store(self, store):
        """Filesystem store pre-populated with a known directory tree."""
        await store.write_file('a.txt', '')
        await store.write_file('b.json', '')
        await store.write_file('sub/c.txt', '')
        await store.write_file('sub/d.json', '')
        await store.write_file('sub/nested/e.txt', '')
        await store.write_file('sub/nested/f.json', '')
        return store

    @pytest.mark.asyncio
    async def test_list_entries_default(self, populated_store):
        result = await populated_store.list_entries()
        assert result == [
            'a.txt',
            'b.json',
            'sub/',
            'sub/c.txt',
            'sub/d.json',
            'sub/nested/',
            'sub/nested/e.txt',
            'sub/nested/f.json',
        ]

    @pytest.mark.asyncio
    async def test_list_entries_files(self, populated_store):
        result = await populated_store.list_entries(include_dirs=False)
        assert result == [
            'a.txt',
            'b.json',
            'sub/c.txt',
            'sub/d.json',
            'sub/nested/e.txt',
            'sub/nested/f.json',
        ]

    @pytest.mark.asyncio
    async def test_list_entries_dirs(self, populated_store):
        result = await populated_store.list_entries(include_files=False)
        assert result == [
            'sub/',
            'sub/nested/',
        ]

    @pytest.mark.asyncio
    async def test_list_entries_non_recursive(self, populated_store):
        result = await populated_store.list_entries(recursive=False)
        assert result == [
            'a.txt',
            'b.json',
            'sub/',
        ]

    @pytest.mark.asyncio
    async def test_list_entries_non_recursive_files(self, populated_store):
        result = await populated_store.list_entries(include_dirs=False, recursive=False)
        assert result == [
            'a.txt',
            'b.json',
        ]

    @pytest.mark.asyncio
    async def test_list_entries_non_recursive_dirs(self, populated_store):
        result = await populated_store.list_entries(include_files=False, recursive=False)
        assert result == [
            'sub/',
        ]

    @pytest.mark.asyncio
    async def test_list_entries_prefix(self, populated_store):
        result = await populated_store.list_entries('sub')
        assert result == [
            'sub/c.txt',
            'sub/d.json',
            'sub/nested/',
            'sub/nested/e.txt',
            'sub/nested/f.json',
        ]

    @pytest.mark.asyncio
    async def test_list_entries_prefix_files(self, populated_store):
        result = await populated_store.list_entries('sub', include_dirs=False)
        assert result == [
            'sub/c.txt',
            'sub/d.json',
            'sub/nested/e.txt',
            'sub/nested/f.json',
        ]

    @pytest.mark.asyncio
    async def test_list_entries_prefix_dirs(self, populated_store):
        result = await populated_store.list_entries('sub', include_files=False)
        assert result == [
            'sub/nested/',
        ]

    @pytest.mark.asyncio
    async def test_list_entries_prefix_non_recursive(self, populated_store):
        result = await populated_store.list_entries('sub', recursive=False)
        assert result == [
            'sub/c.txt',
            'sub/d.json',
            'sub/nested/',
        ]

    @pytest.mark.asyncio
    async def test_list_entries_prefix_files_non_recursive(self, populated_store):
        result = await populated_store.list_entries('sub', include_dirs=False, recursive=False)
        assert result == [
            'sub/c.txt',
            'sub/d.json',
        ]

    @pytest.mark.asyncio
    async def test_list_entries_prefix_dirs_non_recursive(self, populated_store):
        result = await populated_store.list_entries('sub', include_files=False, recursive=False)
        assert result == [
            'sub/nested/',
        ]

    @pytest.mark.asyncio
    async def test_list_entries_prefix_traversal_protection(self, populated_store):
        with pytest.raises(StorageError) as exc_info:
            await populated_store.list_entries('sub/../..')

        assert 'Path traversal detected' in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_list_entries_prefix_nonexistent(self, populated_store):
        result = await populated_store.list_entries('nonexistent')
        assert result == []

    @pytest.mark.asyncio
    async def test_list_entries_pattern(self, populated_store):
        result = await populated_store.list_entries(name_pattern='*.txt')
        assert result == [
            'a.txt',
            'sub/c.txt',
            'sub/nested/e.txt',
        ]

    @pytest.mark.asyncio
    async def test_list_entries_pattern_non_recursive(self, populated_store):
        result = await populated_store.list_entries(name_pattern='*.txt', recursive=False)
        assert result == ['a.txt']

    @pytest.mark.asyncio
    async def test_list_entries_pattern_files(self, populated_store):
        result = await populated_store.list_entries(name_pattern='*', include_dirs=False)
        assert result == [
            'a.txt',
            'b.json',
            'sub/c.txt',
            'sub/d.json',
            'sub/nested/e.txt',
            'sub/nested/f.json',
        ]

    @pytest.mark.asyncio
    async def test_list_entries_pattern_dirs(self, populated_store):
        result = await populated_store.list_entries(name_pattern='*', include_files=False)
        assert result == [
            'sub/',
            'sub/nested/',
        ]

    @pytest.mark.asyncio
    async def test_list_entries_prefix_pattern(self, populated_store):
        result = await populated_store.list_entries('sub', name_pattern='*.txt')
        assert result == [
            'sub/c.txt',
            'sub/nested/e.txt',
        ]

    @pytest.mark.asyncio
    async def test_list_entries_prefix_pattern_non_recursive(self, populated_store):
        result = await populated_store.list_entries('sub', name_pattern='*.txt', recursive=False)
        assert result == ['sub/c.txt']

    @pytest.mark.asyncio
    async def test_list_entries_pattern_traversal_protection(self, populated_store):
        with pytest.raises(StorageError) as exc_info:
            await populated_store.list_entries(name_pattern='..')
        assert 'Path traversal detected' in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_list_entries_pattern_name_protection(self, populated_store):
        with pytest.raises(StorageError) as exc_info:
            await populated_store.list_entries(name_pattern='sub/*.txt')
        assert 'Invalid name pattern' in str(exc_info.value)


# ============================================================================
# Filesystem Tests (Real I/O)
# ============================================================================


#: A file name with a character outside the Basic Multilingual Plane (also TestFilesystemStore._ASTRAL_NAME)
_ASTRAL_FILE_NAME = 'report-\U0001f600.txt'


def _fs_represents(name: str) -> bool:
    """Whether this interpreter's file-system encoding can spell a name (UTF-8 can; ASCII cannot spell an emoji)."""
    try:
        os.fsencode(name)
    except UnicodeEncodeError:
        return False
    return True


class TestFilesystemStore(BaseStoreTest):
    """Test filesystem storage with real file operations."""

    @pytest.fixture
    def temp_dir(self):
        """Create temporary directory for tests."""
        temp_path = tempfile.mkdtemp()
        yield temp_path
        shutil.rmtree(temp_path, ignore_errors=True)

    @pytest.fixture
    def store(self, temp_dir):
        """Create filesystem store instance."""
        url = f'filesystem://{temp_dir}'
        return FilesystemStore(url)

    @pytest.mark.asyncio
    async def test_write_creates_directories(self, store, temp_dir):
        """Test that write_file creates parent directories."""
        filename = 'deep/nested/path/file.txt'
        data = 'Test data'

        await store.write_file(filename, data)

        # Verify directory structure was created
        full_path = Path(temp_dir) / 'deep' / 'nested' / 'path' / 'file.txt'
        assert full_path.exists()
        assert full_path.read_text() == data

    @pytest.mark.asyncio
    async def test_paths_past_windows_max_path(self, store, temp_dir):
        r"""Deployment-style trees must round-trip past Windows' 260-char
        MAX_PATH. The store's canonical internal spelling is the
        extended-length (``\\?\``) form — the root is prefixed once, every
        derived path inherits it — so write/read/stat/delete work where a
        plain path fails with a misleading ENOENT (the include-packing
        lesson: org guid + .deployments + version + source/<workspace tree>
        crossed the ceiling on a real deploy). The read-back specifically
        exercises the re-canonicalization after resolve(). On POSIX the
        same key is just a deep tree.
        """
        # A store key whose FULL resolved path clearly exceeds 260 chars
        # regardless of how long the temp root itself is.
        segment = 'component-directory-with-a-real-world-name'
        depth = max((300 - len(temp_dir)) // (len(segment) + 1) + 1, 3)
        key = '/'.join([segment] * depth) + '/GoogleDrivePickerWidget.tsx'
        assert len(str(Path(temp_dir) / key)) > 260

        payload = b'x' * 4096
        await store.write_bytes(key, payload)
        assert await store.read_bytes(key) == payload
        info = await store.get_file_info(key)
        assert info['size'] == len(payload)

        await store.delete_file(key)
        with pytest.raises(StorageError):
            await store.read_bytes(key)

        # Tidy the deep tree explicitly — the fixture's plain rmtree cannot
        # reach past MAX_PATH on Windows.
        deep_root = Path(temp_dir) / segment
        shutil.rmtree(f'\\\\?\\{deep_root}' if os.name == 'nt' else str(deep_root), ignore_errors=True)

    @pytest.mark.asyncio
    async def test_write_object_replaces_the_file_whole_or_not_at_all(self, store, temp_dir, monkeypatch):
        """A one-shot write that fails before it lands leaves the previous content, and no temporary file."""
        await store.write_object('doc/catalog.json', b'{"v": 1}')

        def refused(*args, **kwargs):
            raise OSError('the disk refused the rename')

        monkeypatch.setattr(os, 'replace', refused)
        with pytest.raises(StorageError):
            await store.write_object('doc/catalog.json', b'{"v": 2, "and": "more"}')
        monkeypatch.undo()

        assert await store.read_bytes('doc/catalog.json') == b'{"v": 1}'
        assert sorted(os.listdir(Path(temp_dir) / 'doc')) == ['catalog.json']
        # And a write that lands replaces it whole
        await store.write_object('doc/catalog.json', b'{"v": 3}')
        assert await store.read_bytes('doc/catalog.json') == b'{"v": 3}'

    @pytest.mark.asyncio
    async def test_a_reader_holding_the_file_open_never_loses_a_write(self, store, temp_dir, monkeypatch):
        """Windows refuses a replace while a reader holds the target open: write_object retries, then writes in place; write_bytes writes in place."""
        await store.write_object('doc/catalog.json', b'{"v": 1}')
        target = Path(temp_dir) / 'doc' / 'catalog.json'
        replaces = []
        real_replace = os.replace

        def held_open(source, destination):
            # What Windows does while a reader holds the target (on POSIX, made so here)
            replaces.append(destination)
            raise PermissionError(13, 'The process cannot access the file because it is being used by another process')

        monkeypatch.setattr('ai.account.store_providers.filesystem.filesystem._REPLACE_RETRY_SECONDS', 0)
        monkeypatch.setattr('ai.account.store_providers.filesystem.filesystem._A_READER_REFUSES_A_REPLACE', True)
        with open(target, 'rb') as reader:
            assert reader.read() == b'{"v": 1}'
            monkeypatch.setattr(os, 'replace', held_open)
            await store.write_object('doc/catalog.json', b'{"v": 2}')
            monkeypatch.setattr(os, 'replace', real_replace)
            # And the in-place write, with the reader still there
            await store.write_bytes('doc/other.json', b'{"w": 1}')
            await store.write_bytes('doc/catalog.json', b'{"v": 3, "longer": true}')

        # Tried, again and again, then written in place: the write landed whole, no temporary file left
        assert len(replaces) == 21
        assert await store.read_bytes('doc/catalog.json') == b'{"v": 3, "longer": true}'
        assert sorted(os.listdir(Path(temp_dir) / 'doc')) == ['catalog.json', 'other.json']

    @pytest.mark.asyncio
    async def test_a_real_reader_does_not_stop_a_write_object(self, store, temp_dir):
        """No monkeypatch: a reader holding the file open (on Windows, the real refusal) and the write still lands."""
        await store.write_object('doc/catalog.json', b'{"v": 1}')
        with open(Path(temp_dir) / 'doc' / 'catalog.json', 'rb') as reader:
            await store.write_object('doc/catalog.json', b'{"v": 2}')
            reader.read()
        assert await store.read_bytes('doc/catalog.json') == b'{"v": 2}'
        assert sorted(os.listdir(Path(temp_dir) / 'doc')) == ['catalog.json']

    @pytest.mark.skipif(os.name == 'nt', reason='POSIX file modes')
    @pytest.mark.asyncio
    async def test_a_file_written_by_rename_has_the_mode_a_plain_open_gives(self, store, temp_dir):
        """A temporary from mkstemp is 0o600: the store gives the file 0o666 less the umask, as write_bytes' open does."""
        current = os.umask(0)
        os.umask(current)
        expected = 0o666 & ~current
        await store.write_bytes('mode/plain.json', b'{}')
        await store.write_object('mode/renamed.json', b'{}')
        assert await store.write_bytes_if_absent('mode/created.json', b'{}') is True
        for name in ('plain.json', 'renamed.json', 'created.json'):
            assert (os.stat(Path(temp_dir) / 'mode' / name).st_mode & 0o777) == expected, name

    @pytest.mark.asyncio
    async def test_the_store_never_lists_its_own_temporary_files(self, store, temp_dir):
        """A write in flight, or one a crash left, is not a file of the store."""
        await store.write_object('runs/catalog.json', b'{}')
        (Path(temp_dir) / 'runs' / '.rr-create-abc123.new').write_bytes(b'half a catalog')
        assert await store.list_files('runs') == ['runs/catalog.json']
        assert await store.list_entries('runs', include_dirs=False) == ['runs/catalog.json']

    @pytest.mark.asyncio
    async def test_racing_creates_store_exactly_one_whole_file(self, store, temp_dir):
        """Creates racing on threads for one path: the kernel lets exactly one store its bytes, whole, and none leaves a temporary file."""
        # 1. Eight creates at once, each with its own bytes, on the loop's worker threads
        results = await asyncio.gather(
            *(store.write_bytes_if_absent('race/doc.json', f'writer-{i}'.encode()) for i in range(8))
        )

        # 2. One created the file, and it holds that one's bytes whole
        assert sorted(results) == [False] * 7 + [True]
        assert await store.read_bytes('race/doc.json') == f'writer-{results.index(True)}'.encode()

        # 3. Only the file is in its folder: every temporary name went
        assert os.listdir(Path(temp_dir) / 'race') == ['doc.json']

    @pytest.mark.asyncio
    async def test_a_discarded_write_handle_leaves_the_old_file_and_no_temporary(self, store, temp_dir):
        """A write abandoned before its close never touches the file: the open no longer truncates it, and the discard removes the temporary."""
        await store.write_object('doc/catalog.json', b'{"v": 1, "the": "old content"}')

        # 1. Opened and half written: the file still holds its old content, and the temporary is not listed
        context = (await store.open_write('doc/catalog.json'))['context']
        await store.write_chunk('doc/catalog.json', context, b'{"v": 2, "the')
        assert await store.read_bytes('doc/catalog.json') == b'{"v": 1, "the": "old content"}'
        assert await store.list_files('doc') == ['doc/catalog.json']

        # 2. Discarded: the old content stands and only the file is in its folder
        await store.discard_write('doc/catalog.json', context)
        assert await store.read_bytes('doc/catalog.json') == b'{"v": 1, "the": "old content"}'
        assert sorted(os.listdir(Path(temp_dir) / 'doc')) == ['catalog.json']

        # 3. A new file discarded never appears
        context = (await store.open_write('doc/new.json'))['context']
        await store.write_chunk('doc/new.json', context, b'half')
        await store.discard_write('doc/new.json', context)
        assert sorted(os.listdir(Path(temp_dir) / 'doc')) == ['catalog.json']

    @pytest.mark.asyncio
    async def test_a_write_handle_replaces_the_file_at_close_with_the_mode_a_plain_open_gives(self, store, temp_dir):
        """open_write, write_chunk, close_write: the new content whole, no temporary left, the mode 0o666 less the umask."""
        await store.write_object('doc/catalog.json', b'{"v": 1}')
        context = (await store.open_write('doc/catalog.json'))['context']
        await store.write_chunk('doc/catalog.json', context, b'{"v": 2, ')
        await store.write_chunk('doc/catalog.json', context, b'"and": "more"}')
        await store.close_write('doc/catalog.json', context)

        assert await store.read_bytes('doc/catalog.json') == b'{"v": 2, "and": "more"}'
        assert sorted(os.listdir(Path(temp_dir) / 'doc')) == ['catalog.json']
        if os.name != 'nt':
            current = os.umask(0)
            os.umask(current)
            assert (os.stat(Path(temp_dir) / 'doc' / 'catalog.json').st_mode & 0o777) == 0o666 & ~current

    @pytest.mark.asyncio
    async def test_a_reader_holding_the_file_open_never_loses_a_handle_write(self, store, temp_dir, monkeypatch):
        """close_write takes write_object's rule (one shared helper): the replace is retried, then the bytes go in place."""
        await store.write_object('doc/catalog.json', b'{"v": 1}')
        target = Path(temp_dir) / 'doc' / 'catalog.json'
        replaces = []
        real_replace = os.replace

        def held_open(source, destination):
            # What Windows does while a reader holds the target (on POSIX, made so here)
            replaces.append(destination)
            raise PermissionError(13, 'The process cannot access the file because it is being used by another process')

        monkeypatch.setattr('ai.account.store_providers.filesystem.filesystem._REPLACE_RETRY_SECONDS', 0)
        monkeypatch.setattr('ai.account.store_providers.filesystem.filesystem._A_READER_REFUSES_A_REPLACE', True)
        with open(target, 'rb') as reader:
            assert reader.read() == b'{"v": 1}'
            context = (await store.open_write('doc/catalog.json'))['context']
            await store.write_chunk('doc/catalog.json', context, b'{"v": 2, "longer": true}')
            monkeypatch.setattr(os, 'replace', held_open)
            await store.close_write('doc/catalog.json', context)
            monkeypatch.setattr(os, 'replace', real_replace)

        # Tried, again and again, then written in place: the write landed whole, no temporary file left
        assert len(replaces) == 21
        assert await store.read_bytes('doc/catalog.json') == b'{"v": 2, "longer": true}'
        assert sorted(os.listdir(Path(temp_dir) / 'doc')) == ['catalog.json']

    @pytest.mark.asyncio
    async def test_a_real_reader_does_not_stop_a_handle_write(self, store, temp_dir):
        """No monkeypatch: a reader holding the file open (on Windows, the real refusal) and the handle write still lands."""
        await store.write_object('doc/catalog.json', b'{"v": 1}')
        with open(Path(temp_dir) / 'doc' / 'catalog.json', 'rb') as reader:
            context = (await store.open_write('doc/catalog.json'))['context']
            await store.write_chunk('doc/catalog.json', context, b'{"v": 2}')
            await store.close_write('doc/catalog.json', context)
            reader.read()
        assert await store.read_bytes('doc/catalog.json') == b'{"v": 2}'
        assert sorted(os.listdir(Path(temp_dir) / 'doc')) == ['catalog.json']

    @staticmethod
    def _park_the_temporarys_close(context):
        """Park the open temporary's close until released: returns (entered, release) events."""
        entered, release = asyncio.Event(), asyncio.Event()
        real_close = context['file'].close

        async def parked_close():
            entered.set()
            await release.wait()
            return await real_close()

        context['file'].close = parked_close
        return entered, release

    @pytest.mark.parametrize('end', ['close_write', 'discard_write'])
    @pytest.mark.asyncio
    @pytest.mark.full
    async def test_a_close_or_discard_cancelled_while_the_temporary_closes_still_finishes(self, store, temp_dir, end):
        """Cancelled during the temporary's close: the close commits and the discard removes, then the cancel is raised; no temporary is orphaned."""
        await store.write_object('doc/catalog.json', b'the old content')
        context = (await store.open_write('doc/catalog.json'))['context']
        await store.write_chunk('doc/catalog.json', context, b'the new content')
        entered, release = self._park_the_temporarys_close(context)

        ending = asyncio.ensure_future(getattr(store, end)('doc/catalog.json', context))
        await _until_entered(entered, ending)
        ending.cancel()
        await asyncio.sleep(0.05)
        assert not ending.done()
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await ending

        expected = b'the new content' if end == 'close_write' else b'the old content'
        assert await store.read_bytes('doc/catalog.json') == expected
        assert sorted(os.listdir(Path(temp_dir) / 'doc')) == ['catalog.json']

    # ---- The Windows in-place fallback, pinned ------------------------------

    @staticmethod
    async def _commit(store, how, data):
        """Write ``doc/catalog.json`` whole, by write_object or through a write handle."""
        if how == 'write_object':
            await store.write_object('doc/catalog.json', data)
            return
        context = (await store.open_write('doc/catalog.json'))['context']
        await store.write_chunk('doc/catalog.json', context, data)
        await store.close_write('doc/catalog.json', context)

    @staticmethod
    def _spy_copies(monkeypatch):
        """Record every in-place copy (the fallback's shutil.copyfileobj) while still making it."""
        copies = []
        real_copy = shutil.copyfileobj

        def spy(source, destination, *args):
            copies.append(destination.name)
            return real_copy(source, destination, *args)

        monkeypatch.setattr(shutil, 'copyfileobj', spy)
        return copies

    @pytest.mark.parametrize('how', ['write_object', 'close_write'])
    @pytest.mark.asyncio
    async def test_an_in_place_copy_that_fails_partway_keeps_the_temporary_and_names_it(
        self, store, temp_dir, monkeypatch, how
    ):
        """The one write that can leave the file short: the whole new content stays in the temporary, and the error says where."""
        await store.write_object('doc/catalog.json', b'the old content')

        def held_open(source, destination):
            raise PermissionError(13, 'The process cannot access the file because it is being used by another process')

        def disk_full(source, destination, *args):
            destination.write(source.read(4))
            raise OSError(28, 'No space left on device')

        monkeypatch.setattr('ai.account.store_providers.filesystem.filesystem._REPLACE_RETRY_SECONDS', 0)
        monkeypatch.setattr('ai.account.store_providers.filesystem.filesystem._A_READER_REFUSES_A_REPLACE', True)
        monkeypatch.setattr(os, 'replace', held_open)
        # A reader that does not share delete refuses the POSIX-semantics rename too (on Windows; elsewhere it is never tried)
        monkeypatch.setattr(
            'ai.account.store_providers.filesystem.filesystem._replace_past_readers_sharing_delete', lambda *args: False
        )
        monkeypatch.setattr(shutil, 'copyfileobj', disk_full)
        with pytest.raises(StorageError, match='the whole new content is kept at') as refused:
            await self._commit(store, how, b'the new content, whole')
        monkeypatch.undo()

        kept = [name for name in os.listdir(Path(temp_dir) / 'doc') if name.startswith('.rr-create-')]
        assert len(kept) == 1 and kept[0] in str(refused.value)
        assert (Path(temp_dir) / 'doc' / kept[0]).read_bytes() == b'the new content, whole'
        assert await store.read_bytes('doc/catalog.json') == b'the '
        assert await store.list_files('doc') == ['doc/catalog.json']

    @pytest.mark.skipif(sys.platform != 'win32', reason='Windows refuses a rename over a file another handle holds')
    @pytest.mark.parametrize('how', ['write_object', 'close_write'])
    @pytest.mark.asyncio
    async def test_windows_a_target_held_open_is_written_in_place(self, store, temp_dir, monkeypatch, how):
        """The real refusal, no os.replace mock: the write still succeeds, in place, and leaves no temporary."""
        await store.write_object('doc/catalog.json', b'the old content')
        monkeypatch.setattr('ai.account.store_providers.filesystem.filesystem._REPLACE_RETRY_SECONDS', 0)
        monkeypatch.setattr('ai.account.store_providers.filesystem.filesystem._A_READER_REFUSES_A_REPLACE', True)
        copies = self._spy_copies(monkeypatch)
        with open(Path(temp_dir) / 'doc' / 'catalog.json', 'rb'):
            await self._commit(store, how, b'the new content')
        assert len(copies) == 1
        assert await store.read_bytes('doc/catalog.json') == b'the new content'
        assert sorted(os.listdir(Path(temp_dir) / 'doc')) == ['catalog.json']

    @pytest.mark.skipif(sys.platform == 'win32', reason='POSIX renames over a file another handle holds')
    @pytest.mark.parametrize('how', ['write_object', 'close_write'])
    @pytest.mark.asyncio
    async def test_posix_a_target_held_open_is_replaced_never_written_in_place(self, store, temp_dir, monkeypatch, how):
        """The rename is never refused: no in-place copy, and the holder keeps reading the old file whole."""
        await store.write_object('doc/catalog.json', b'the old content')
        copies = self._spy_copies(monkeypatch)
        with open(Path(temp_dir) / 'doc' / 'catalog.json', 'rb') as holder:
            await self._commit(store, how, b'the new content')
            assert holder.read() == b'the old content'
        assert copies == []
        assert await store.read_bytes('doc/catalog.json') == b'the new content'

    @pytest.mark.parametrize('how', ['write_object', 'close_write'])
    @pytest.mark.asyncio
    async def test_a_replace_that_never_fails_never_writes_in_place(self, store, temp_dir, monkeypatch, how):
        """POSIX's case on any platform: os.replace always succeeds, so the in-place copy is never made."""
        await store.write_object('doc/catalog.json', b'the old content')
        replaces = []
        real_replace = os.replace
        monkeypatch.setattr(
            os, 'replace', lambda source, target: replaces.append(target) or real_replace(source, target)
        )
        copies = self._spy_copies(monkeypatch)
        await self._commit(store, how, b'the new content')
        assert len(replaces) == 1 and copies == []
        assert await store.read_bytes('doc/catalog.json') == b'the new content'

    @pytest.mark.parametrize('how', ['write_object', 'close_write'])
    @pytest.mark.asyncio
    async def test_off_windows_a_refused_replace_fails_and_never_truncates_the_target(
        self, store, temp_dir, monkeypatch, how
    ):
        """POSIX: a refused rename (a sticky directory over another user's file) is the write's failure: tried once, no in-place copy, the target as it was, no temporary left."""
        await store.write_object('doc/catalog.json', b'the old content')
        replaces = []

        def refused(source, destination):
            replaces.append(destination)
            raise PermissionError(1, 'Operation not permitted')

        monkeypatch.setattr('ai.account.store_providers.filesystem.filesystem._A_READER_REFUSES_A_REPLACE', False)
        copies = self._spy_copies(monkeypatch)
        monkeypatch.setattr(os, 'replace', refused)
        with pytest.raises(StorageError, match='Operation not permitted'):
            await self._commit(store, how, b'the new content')
        monkeypatch.undo()

        assert len(replaces) == 1 and copies == []
        assert await store.read_bytes('doc/catalog.json') == b'the old content'
        assert sorted(os.listdir(Path(temp_dir) / 'doc')) == ['catalog.json']

    # ---- The start-up sweep of stale temporaries ---------------------------

    @staticmethod
    def _age(path, seconds):
        """Set a file's access and modification times ``seconds`` into the past."""
        then = time.time() - seconds
        os.utime(path, (then, then))

    @staticmethod
    def _record_warnings(monkeypatch):
        """Record every warning the store logs (it imports ``rocketlib.warning`` when it logs)."""
        import rocketlib

        warnings = []
        monkeypatch.setattr(rocketlib, 'warning', lambda message, *args, **kwargs: warnings.append(message))
        return warnings

    @staticmethod
    def _started(temp_dir):
        """A store on ``temp_dir`` whose start-up sweep has finished."""
        started = FilesystemStore(f'filesystem://{temp_dir}')
        started._sweeper.join(timeout=30)
        assert not started._sweeper.is_alive(), 'the start-up sweep did not finish'
        return started

    @pytest.mark.asyncio
    async def test_the_start_up_sweep_removes_a_stale_temporary_and_spares_the_rest(self, temp_dir, monkeypatch):
        """A temporary past the age limit goes, with one warning naming it; a fresh one, a kept one, a user's file and the lock folder stay."""
        from ai.account.store_providers.filesystem import filesystem

        stale_age = filesystem._STALE_TEMPORARY_SECONDS * 2
        runs = Path(temp_dir) / 'runs'
        locks = Path(temp_dir) / '.rr-locks'
        runs.mkdir()
        locks.mkdir()
        stale = runs / '.rr-create-stale001.new'
        fresh = runs / '.rr-create-fresh001.new'
        kept = runs / '.rr-create-kept-abc123.new'
        mine = runs / 'catalog.json'
        locked = locks / '.rr-create-inlocks1.new'
        for path in (stale, fresh, kept, mine, locked):
            path.write_bytes(b'content')
        for path in (stale, kept, mine, locked):
            self._age(path, stale_age)
        warnings = self._record_warnings(monkeypatch)

        self._started(temp_dir)

        assert not stale.exists()
        assert fresh.exists() and kept.exists() and mine.exists()
        assert locked.exists(), 'the lock folder is not walked'
        assert len(warnings) == 1 and 'runs/.rr-create-stale001.new' in warnings[0]

    @pytest.mark.asyncio
    async def test_the_start_up_sweep_spares_the_temporary_a_failed_in_place_copy_kept(
        self, store, temp_dir, monkeypatch
    ):
        """The one temporary that holds the only whole copy of a write: kept under its kept name, never swept however old."""
        from ai.account.store_providers.filesystem import filesystem

        store._sweeper.join(timeout=30)
        await store.write_object('doc/catalog.json', b'the old content')

        # 1. A write whose in-place copy fails partway (as the pinned test above makes it): its temporary is kept
        def held_open(source, destination):
            raise PermissionError(13, 'The process cannot access the file because it is being used by another process')

        def disk_full(source, destination, *args):
            destination.write(source.read(4))
            raise OSError(28, 'No space left on device')

        monkeypatch.setattr(filesystem, '_REPLACE_RETRY_SECONDS', 0)
        monkeypatch.setattr(filesystem, '_A_READER_REFUSES_A_REPLACE', True)
        monkeypatch.setattr(filesystem, '_replace_past_readers_sharing_delete', lambda *args: False)
        monkeypatch.setattr(os, 'replace', held_open)
        monkeypatch.setattr(shutil, 'copyfileobj', disk_full)
        with pytest.raises(StorageError, match='the whole new content is kept at'):
            await store.write_object('doc/catalog.json', b'the new content, whole')
        monkeypatch.undo()
        kept = [name for name in os.listdir(Path(temp_dir) / 'doc') if name.startswith('.rr-create-')]
        assert len(kept) == 1 and kept[0].startswith(filesystem._KEPT_PREFIX)

        # 2. Long past the age limit, a store starts on the same root: the kept temporary stays, whole
        self._age(Path(temp_dir) / 'doc' / kept[0], filesystem._STALE_TEMPORARY_SECONDS * 2)
        self._started(temp_dir)
        assert (Path(temp_dir) / 'doc' / kept[0]).read_bytes() == b'the new content, whole'

    @pytest.mark.asyncio
    async def test_a_stale_temporary_the_start_up_sweep_cannot_remove_is_logged_not_raised(self, temp_dir, monkeypatch):
        """A removal that fails leaves the file and a warning naming it; the store starts all the same."""
        from ai.account.store_providers.filesystem import filesystem

        stale = Path(temp_dir) / 'runs' / '.rr-create-stale001.new'
        stale.parent.mkdir()
        stale.write_bytes(b'content')
        self._age(stale, filesystem._STALE_TEMPORARY_SECONDS * 2)
        warnings = self._record_warnings(monkeypatch)
        real_unlink = os.unlink

        def refused(path, *args, **kwargs):
            if str(path).endswith('.rr-create-stale001.new'):
                raise PermissionError(13, 'Access is denied')
            return real_unlink(path, *args, **kwargs)

        monkeypatch.setattr(os, 'unlink', refused)
        started = self._started(temp_dir)
        monkeypatch.setattr(os, 'unlink', real_unlink)

        assert stale.exists()
        assert (
            len(warnings) == 1 and 'could not remove' in warnings[0] and 'runs/.rr-create-stale001.new' in warnings[0]
        )
        await started.write_object('runs/catalog.json', b'{}')
        assert await started.read_bytes('runs/catalog.json') == b'{}'

    @pytest.mark.parametrize('link', ['junction', 'symlink'])
    @pytest.mark.asyncio
    async def test_the_start_up_sweep_never_follows_a_link_out_of_the_root(self, temp_dir, link):
        """A junction or symlink inside the root naming a folder outside it is not descended: an old temporary beyond it stays."""
        from ai.account.store_providers.filesystem import filesystem

        stale_age = filesystem._STALE_TEMPORARY_SECONDS * 2
        outside = Path(tempfile.mkdtemp())
        linked = Path(temp_dir) / 'elsewhere'
        try:
            beyond = outside / '.rr-create-beyond01.new'
            beyond.write_bytes(b'not the store content')
            self._age(beyond, stale_age)
            inside = Path(temp_dir) / 'runs' / '.rr-create-stale001.new'
            inside.parent.mkdir()
            inside.write_bytes(b'content')
            self._age(inside, stale_age)

            # The link: a junction needs no privilege on Windows; a symlink may need one there
            if link == 'junction':
                if sys.platform != 'win32':
                    pytest.skip('a directory junction is a Windows link')
                import _winapi

                _winapi.CreateJunction(str(outside), str(linked))
            else:
                try:
                    os.symlink(outside, linked, target_is_directory=True)
                except (OSError, NotImplementedError) as e:
                    pytest.skip(f'cannot create a directory symlink here: {e}')

            self._started(temp_dir)

            assert not inside.exists(), 'the sweep ran over the root itself'
            assert beyond.exists(), 'a temporary outside the root, reached through a link, is never removed'
        finally:
            # The link goes first (never its target's content), then the folder outside
            if os.path.lexists(linked):
                try:
                    os.unlink(linked)
                except OSError:
                    os.rmdir(linked)
            shutil.rmtree(outside, ignore_errors=True)

    @pytest.mark.asyncio
    async def test_defer_startup_sweep_waits_for_start_sweep_and_is_idempotent(self, temp_dir):
        """R13-C07-05-b1: defer_startup_sweep keeps boot O(1); start_sweep launches the sweep once."""
        from ai.account.store_providers.filesystem import filesystem

        stale = Path(temp_dir) / 'runs' / '.rr-create-deferred1.new'
        stale.parent.mkdir(parents=True, exist_ok=True)
        stale.write_bytes(b'content')
        self._age(stale, filesystem._STALE_TEMPORARY_SECONDS * 2)

        with filesystem.defer_startup_sweep():
            deferred = FilesystemStore(f'filesystem://{temp_dir}')
        assert deferred._sweeper.ident is None and not deferred._sweeper.is_alive()
        assert stale.exists()

        deferred.start_sweep()
        deferred.start_sweep()  # idempotent
        deferred._sweeper.join(timeout=30)
        assert not deferred._sweeper.is_alive()
        assert not stale.exists()

        # Explicit defer_sweep overrides the context manager, and context resets on exception
        with pytest.raises(RuntimeError):
            with filesystem.defer_startup_sweep():
                immediate = FilesystemStore(f'filesystem://{temp_dir}', defer_sweep=False)
                immediate._sweeper.join(timeout=30)
                assert immediate._sweeper.ident is not None
                raise RuntimeError('boom')
        assert not filesystem._DEFER_SWEEP.get()

        explicit_deferred = FilesystemStore(f'filesystem://{temp_dir}', defer_sweep=True)
        assert explicit_deferred._sweeper.ident is None
        explicit_deferred.start_sweep()
        explicit_deferred._sweeper.join(timeout=30)
        assert not explicit_deferred._sweeper.is_alive()

    # ---- write_file and write_file_atomic replace the file whole -----------

    @pytest.mark.parametrize('how', ['write_file', 'write_file_atomic'])
    @pytest.mark.asyncio
    async def test_a_text_write_that_fails_before_its_replace_leaves_the_old_content_whole(
        self, store, temp_dir, monkeypatch, how
    ):
        """The new text goes to a temporary first: a failure before it takes the name leaves the file as it was, never truncated, and no temporary."""
        await store.write_file('doc/catalog.json', '{"v": 1, "the": "old content"}')

        def disk_full(source, destination):
            raise OSError(28, 'No space left on device')

        monkeypatch.setattr(os, 'replace', disk_full)
        with pytest.raises(StorageError, match='No space left on device'):
            await getattr(store, how)('doc/catalog.json', '{"v": 2}')
        monkeypatch.undo()

        assert await store.read_file('doc/catalog.json') == '{"v": 1, "the": "old content"}'
        assert sorted(os.listdir(Path(temp_dir) / 'doc')) == ['catalog.json']

    @pytest.mark.asyncio
    async def test_write_file_atomic_past_a_reader_that_holds_the_file_writes_in_place_at_a_new_version(
        self, store, temp_dir, monkeypatch
    ):
        """Every replace refused, as a Windows reader that does not share delete refuses it: the write still lands, in place, at a version past the old one."""
        from ai.account.store_providers.filesystem import filesystem

        version = await store.write_file_atomic('doc/catalog.json', 'the old content')

        def held_open(source, destination):
            raise PermissionError(13, 'The process cannot access the file because it is being used by another process')

        monkeypatch.setattr(filesystem, '_REPLACE_RETRIES', 1)
        monkeypatch.setattr(filesystem, '_REPLACE_RETRY_SECONDS', 0)
        monkeypatch.setattr(filesystem, '_A_READER_REFUSES_A_REPLACE', True)
        monkeypatch.setattr(filesystem, '_replace_past_readers_sharing_delete', lambda *args: False)
        monkeypatch.setattr(os, 'replace', held_open)
        copies = self._spy_copies(monkeypatch)
        new_version = await store.write_file_atomic('doc/catalog.json', 'the new content', expected_version=version)
        monkeypatch.undo()

        assert len(copies) == 1, 'written in place once the retries ran out'
        assert new_version != version
        assert await store.read_file('doc/catalog.json') == 'the new content'
        assert sorted(os.listdir(Path(temp_dir) / 'doc')) == ['catalog.json']

        # The version moved: a writer holding the old one is refused, one holding the new one writes
        with pytest.raises(VersionMismatchError):
            await store.write_file_atomic('doc/catalog.json', 'a stale writer', expected_version=version)
        await store.write_file_atomic('doc/catalog.json', 'the third content', expected_version=new_version)
        assert await store.read_file('doc/catalog.json') == 'the third content'

    @pytest.mark.skipif(sys.platform != 'win32', reason='Windows refuses a rename over a file another handle holds')
    @pytest.mark.asyncio
    async def test_windows_write_file_atomic_past_a_plain_reader_writes_in_place(self, store, temp_dir, monkeypatch):
        """The real refusal, a plain open that does not share delete: write_file_atomic still writes, at a new version."""
        monkeypatch.setattr('ai.account.store_providers.filesystem.filesystem._REPLACE_RETRY_SECONDS', 0)
        version = await store.write_file_atomic('doc/catalog.json', 'the old content')
        copies = self._spy_copies(monkeypatch)
        with open(Path(temp_dir) / 'doc' / 'catalog.json', 'rb'):
            new_version = await store.write_file_atomic('doc/catalog.json', 'the new content', expected_version=version)
        assert len(copies) == 1 and new_version != version
        assert await store.read_file('doc/catalog.json') == 'the new content'
        assert sorted(os.listdir(Path(temp_dir) / 'doc')) == ['catalog.json']

    @pytest.mark.parametrize('how', ['write_file', 'write_file_atomic'])
    @pytest.mark.asyncio
    async def test_a_text_write_stores_the_text_as_given_with_no_newline_translation(self, store, how):
        """Line ends are stored as sent on every platform (no CRLF on Windows), as every other store stores them."""
        await getattr(store, how)('doc/notes.txt', 'one\ntwo\r\nthree\n')
        assert await store.read_bytes('doc/notes.txt') == b'one\ntwo\r\nthree\n'

    @pytest.mark.skipif(sys.platform == 'win32', reason='POSIX permission bits')
    @pytest.mark.parametrize('how', ['write_file', 'write_file_atomic'])
    @pytest.mark.asyncio
    async def test_posix_a_text_write_keeps_the_mode_of_the_file_it_replaces(self, store, temp_dir, how):
        """The replace puts a new file in place: the old file's mode carries over to it, as the write in place kept it."""
        await store.write_file('doc/secret.txt', 'the old content')
        path = Path(temp_dir) / 'doc' / 'secret.txt'
        os.chmod(path, 0o640)
        await getattr(store, how)('doc/secret.txt', 'the new content')
        assert path.stat().st_mode & 0o7777 == 0o640
        assert path.read_text() == 'the new content'

    @pytest.mark.parametrize('how', ['write_file', 'write_file_atomic'])
    @pytest.mark.asyncio
    async def test_a_text_write_through_a_symlink_in_the_store_replaces_the_file_it_names(self, store, temp_dir, how):
        """A symlink in the store is written through, as the write in place wrote it: the link stays, the file it names takes the content."""
        real = Path(temp_dir) / 'doc' / 'real.txt'
        link = Path(temp_dir) / 'doc' / 'link.txt'
        await store.write_file('doc/real.txt', 'the old content')
        try:
            os.symlink(real, link)
        except (OSError, NotImplementedError) as e:
            pytest.skip(f'cannot create a symlink here: {e}')
        await getattr(store, how)('doc/link.txt', 'the new content')
        assert link.is_symlink()
        assert real.read_text() == 'the new content'

    # ---- The store's own readers share delete on Windows -------------------

    @pytest.mark.skipif(sys.platform != 'win32', reason='only Windows refuses a replace while a reader holds the file')
    @pytest.mark.parametrize('how', ['write_object', 'write_file'])
    @pytest.mark.asyncio
    async def test_windows_a_replace_succeeds_while_the_store_itself_reads_the_file(
        self, store, temp_dir, monkeypatch, how
    ):
        """open_read's handle shares delete: the replace lands in one step (no in-place copy), and the reader keeps reading the old file whole."""
        monkeypatch.setattr('ai.account.store_providers.filesystem.filesystem._REPLACE_RETRY_SECONDS', 0)
        await store.write_object('doc/catalog.json', b'the old content')
        copies = self._spy_copies(monkeypatch)

        opened = await store.open_read('doc/catalog.json')
        try:
            if how == 'write_object':
                await store.write_object('doc/catalog.json', b'the new content')
            else:
                await store.write_file('doc/catalog.json', 'the new content')
            held = await store.read_chunk('doc/catalog.json', opened['context'], 0)
        finally:
            await store.close_read('doc/catalog.json', opened['context'])

        assert copies == [], 'replaced in one step, never copied in place'
        assert held == b'the old content'
        assert await store.read_bytes('doc/catalog.json') == b'the new content'
        assert sorted(os.listdir(Path(temp_dir) / 'doc')) == ['catalog.json']

    # ---- A name outside the Basic Multilingual Plane --------------------------

    #: A file name with a character outside the Basic Multilingual Plane: two UTF-16 code units, one Python character
    _ASTRAL_NAME = 'report-\U0001f600.txt'

    @pytest.mark.parametrize('how', ['write_object', 'write_file', 'write_file_atomic'])
    @pytest.mark.asyncio
    async def test_a_write_to_a_name_outside_the_basic_multilingual_plane_lands(self, store, temp_dir, how):
        """Created and then replaced, under a name with an emoji: the content lands under that exact name, no temporary left."""
        path = f'doc/{self._ASTRAL_NAME}'
        for content in ('the old content', 'the new content'):
            if how == 'write_object':
                await store.write_object(path, content.encode('utf-8'))
            else:
                await getattr(store, how)(path, content)
        assert await store.read_bytes(path) == b'the new content'
        assert sorted(os.listdir(Path(temp_dir) / 'doc')) == [self._ASTRAL_NAME]

    @pytest.mark.skipif(sys.platform != 'win32', reason='only Windows refuses a replace while a reader holds the file')
    @pytest.mark.parametrize('how', ['write_object', 'write_file', 'write_file_atomic'])
    @pytest.mark.asyncio
    async def test_windows_a_replace_past_the_stores_own_reader_succeeds_for_a_name_outside_the_basic_multilingual_plane(
        self, store, temp_dir, monkeypatch, how
    ):
        """The rename past readers that share delete sizes the name in UTF-16 units: an emoji name is replaced in one step, under its exact name."""
        monkeypatch.setattr('ai.account.store_providers.filesystem.filesystem._REPLACE_RETRY_SECONDS', 0)
        path = f'doc/{self._ASTRAL_NAME}'
        await store.write_object(path, b'the old content')
        copies = self._spy_copies(monkeypatch)

        opened = await store.open_read(path)
        try:
            if how == 'write_object':
                await store.write_object(path, b'the new content')
            else:
                await getattr(store, how)(path, 'the new content')
            held = await store.read_chunk(path, opened['context'], 0)
        finally:
            await store.close_read(path, opened['context'])

        assert copies == [], 'replaced in one step, never copied in place'
        assert held == b'the old content'
        assert await store.read_bytes(path) == b'the new content'
        assert sorted(os.listdir(Path(temp_dir) / 'doc')) == [self._ASTRAL_NAME]

    @pytest.mark.skipif(
        sys.platform != 'win32', reason='the rename is a Windows call; elsewhere it answers False first'
    )
    @pytest.mark.parametrize(
        'error',
        [ValueError('string too long'), OSError(5, 'Access is denied'), ctypes.ArgumentError('argument 3')],
        ids=['ValueError', 'OSError', 'ArgumentError'],
    )
    def test_windows_the_rename_past_readers_answers_false_whatever_it_raises(self, temp_dir, monkeypatch, error):
        """A failure inside the rename never escapes: it answers False, and the handle it opened is closed."""
        from ai.account.store_providers.filesystem import filesystem

        closed = []

        def refused(*args):
            raise error

        monkeypatch.setattr(filesystem, '_create_file_sharing_all', lambda path, access: 4242)
        monkeypatch.setattr(
            filesystem, '_kernel32', SimpleNamespace(SetFileInformationByHandle=refused, CloseHandle=closed.append)
        )
        target = Path(temp_dir) / self._ASTRAL_NAME
        assert filesystem._replace_past_readers_sharing_delete(str(target) + '.new', target) is False
        assert closed == [4242]

    @pytest.mark.parametrize('how', ['write_object', 'write_file', 'write_file_atomic'])
    @pytest.mark.asyncio
    async def test_a_rename_past_readers_that_raises_falls_back_to_the_retries_and_the_in_place_copy(
        self, store, temp_dir, monkeypatch, how
    ):
        """The rename's call raising ValueError (the old sizing bug) does not fail the write: the in-place copy runs as before."""
        from ai.account.store_providers.filesystem import filesystem

        path = f'doc/{self._ASTRAL_NAME}'
        await store.write_object(path, b'the old content')

        def held_open(source, destination):
            raise PermissionError(13, 'The process cannot access the file because it is being used by another process')

        def too_long(*args):
            raise ValueError('string too long')

        monkeypatch.setattr(filesystem, '_REPLACE_RETRIES', 1)
        monkeypatch.setattr(filesystem, '_REPLACE_RETRY_SECONDS', 0)
        monkeypatch.setattr(filesystem, '_A_READER_REFUSES_A_REPLACE', True)
        # Off Windows these names do not exist and the rename answers False before using them
        monkeypatch.setattr(filesystem, '_create_file_sharing_all', lambda path, access: 4242, raising=False)
        monkeypatch.setattr(
            filesystem,
            '_kernel32',
            SimpleNamespace(SetFileInformationByHandle=too_long, CloseHandle=lambda handle: True),
            raising=False,
        )
        monkeypatch.setattr(os, 'replace', held_open)
        copies = self._spy_copies(monkeypatch)
        if how == 'write_object':
            await store.write_object(path, b'the new content')
        else:
            await getattr(store, how)(path, 'the new content')
        monkeypatch.undo()

        assert len(copies) == 1, 'written in place once the retries ran out'
        assert await store.read_bytes(path) == b'the new content'
        assert sorted(os.listdir(Path(temp_dir) / 'doc')) == [self._ASTRAL_NAME]

    # ---- A name the file-system encoding cannot represent ---------------------

    #: What the store says of a name its file system cannot spell (after the name it quotes)
    _UNREPRESENTABLE = "the name has characters this server's file system cannot represent"

    @staticmethod
    def _ascii_resolve(monkeypatch):
        """Make Path.resolve() raise for a non-ASCII path exactly as an ASCII file-system encoding does there."""
        real_resolve = Path.resolve

        def ascii_resolve(self, *args, **kwargs):
            text = str(self)
            for index, char in enumerate(text):
                if ord(char) > 127:
                    raise UnicodeEncodeError('ascii', text, index, index + 1, 'ordinal not in range(128)')
            return real_resolve(self, *args, **kwargs)

        monkeypatch.setattr(Path, 'resolve', ascii_resolve)

    @pytest.mark.parametrize('how', ['write_object', 'write_file', 'read_bytes'])
    @pytest.mark.asyncio
    async def test_a_name_the_file_system_encoding_cannot_represent_is_said_so_not_called_path_traversal(
        self, store, monkeypatch, how
    ):
        """
        Under an ASCII file-system encoding (imitated at resolve(), the call that meets it first), a non-ASCII
        name is refused for what it is, and a traversal is still a traversal, each quoting its path as often.
        """
        self._ascii_resolve(monkeypatch)

        async def attempt(path):
            with pytest.raises(StorageError) as refused:
                if how == 'write_object':
                    await store.write_object(path, b'x')
                elif how == 'write_file':
                    await store.write_file(path, 'x')
                else:
                    await store.read_bytes(path)
            return str(refused.value)

        unrepresentable = await attempt('doc/caf\u00e9.txt')
        assert f'Cannot use doc/caf\u00e9.txt: {self._UNREPRESENTABLE}' in unrepresentable
        assert 'traversal' not in unrepresentable

        traversal = await attempt('../outside.txt')
        assert 'Path traversal detected: ../outside.txt' in traversal
        assert self._UNREPRESENTABLE not in traversal

        # Neither says the name more often than the other: the store's own wrapper, then the sentence
        assert unrepresentable.count('doc/caf\u00e9.txt') == traversal.count('../outside.txt')

    @pytest.mark.skipif(
        _fs_represents(_ASTRAL_FILE_NAME), reason="this interpreter's file-system encoding represents the name"
    )
    @pytest.mark.asyncio
    async def test_where_the_file_system_encoding_cannot_represent_a_name_the_store_says_so(self, store):
        """Run for real where the interpreter's own file-system encoding cannot spell the name (an ASCII one)."""
        with pytest.raises(StorageError) as refused:
            await store.write_object(f'doc/{_ASTRAL_FILE_NAME}', b'x')
        assert self._UNREPRESENTABLE in str(refused.value)
        assert 'traversal' not in str(refused.value)


# ============================================================================
# Memory Tests
# ============================================================================


class TestMemoryStore(BaseStoreTest):
    """Test in-memory storage."""

    @pytest.fixture
    def store(self):
        """Create in-memory store instance."""
        return MemoryStore()

    @pytest.mark.asyncio
    async def test_a_discarded_write_handle_leaves_the_old_content(self, store):
        """The buffered default: a discard drops the buffer, and nothing reaches the stored file."""
        await store.write_bytes('doc.bin', b'old content')
        context = (await store.open_write('doc.bin'))['context']
        await store.write_chunk('doc.bin', context, b'half of the new')
        await store.discard_write('doc.bin', context)
        assert await store.read_bytes('doc.bin') == b'old content'
        assert context['buffer'] == bytearray()


# ============================================================================
# S3 Tests
# ============================================================================


class BaseS3StoreTest:
    @pytest.fixture
    def test_config(self):
        return {
            'secret_key': {
                'endpoint': os.getenv('ROCKETRIDE_TEST_S3_ENDPOINT'),
                'region': os.getenv('ROCKETRIDE_TEST_S3_REGION'),
                'access_key_id': os.getenv('ROCKETRIDE_TEST_S3_ACCESS_KEY_ID'),
                'secret_access_key': os.getenv('ROCKETRIDE_TEST_S3_SECRET_ACCESS_KEY'),
            },
            'bucket': os.getenv('ROCKETRIDE_TEST_S3_BUCKET'),
        }

    @pytest.fixture
    def client(self, test_config):
        """Create S3 client for direct bucket operations (setup/teardown)."""
        if not os.getenv('ROCKETRIDE_TEST_S3_ACCESS_KEY_ID'):
            pytest.skip('ROCKETRIDE_TEST_S3_ACCESS_KEY_ID not configured for S3 tests')

        import boto3

        return boto3.client(
            's3',
            endpoint_url=test_config['secret_key']['endpoint'],
            aws_access_key_id=test_config['secret_key']['access_key_id'],
            aws_secret_access_key=test_config['secret_key']['secret_access_key'],
            region_name=test_config['secret_key']['region'],
        )

    def _clean_bucket(self, client, bucket, prefix=''):
        """Delete all objects in the bucket."""
        paginator = client.get_paginator('list_objects_v2')
        for page in paginator.paginate(Bucket=bucket, Prefix=prefix):
            objects = [{'Key': obj['Key']} for obj in page.get('Contents', [])]
            if objects:
                client.delete_objects(Bucket=bucket, Delete={'Objects': objects})


class TestS3Store(BaseS3StoreTest, BaseStoreTest):
    """Test S3 storage with real boto3."""

    @pytest.fixture
    def store(self, test_config, client):
        """Create S3 store instance."""
        from botocore.exceptions import ClientError

        try:
            client.head_bucket(Bucket=test_config['bucket'])
        except ClientError as e:
            if e.response.get('Error', {}).get('Code') != '404':
                raise e
            client.create_bucket(Bucket=test_config['bucket'])

        prefix = f'tmp_{uuid4().hex[:8]}'
        url = f's3://{test_config["bucket"]}/{prefix}'
        secret_key = json.dumps(test_config['secret_key'])

        yield S3Store(url, secret_key)

        self._clean_bucket(client, test_config['bucket'], prefix='tmp_')  # Clean up all tmp_-s to be safe


class TestS3StoreNoPrefix(BaseS3StoreTest, BaseStoreTest):
    """Test S3 storage with no prefix (root of bucket)."""

    @pytest.fixture
    def store(self, test_config, client):
        """Create S3 store instance."""
        bucket_prefix = f'{test_config["bucket"]}-tmp-'
        bucket = f'{bucket_prefix}{uuid4().hex[:8]}'

        client.create_bucket(Bucket=bucket)

        url = f's3://{bucket}'
        secret_key = json.dumps(test_config['secret_key'])

        yield S3Store(url, secret_key)

        # Delete all temp buckets to be safe
        for b in client.list_buckets().get('Buckets', []):
            name = b.get('Name')
            if not name or not name.startswith(bucket_prefix):
                continue
            self._clean_bucket(client, name)
            client.delete_bucket(Bucket=name)


# ===========================================================================
# Azure Blob Tests
# ============================================================================


class BaseAzureStoreTest:
    @pytest.fixture
    def test_config(self):
        return {
            'account_name': os.getenv('ROCKETRIDE_TEST_AZURE_ACCOUNT_NAME'),
            'connection_string': (
                f'DefaultEndpointsProtocol={os.getenv("ROCKETRIDE_TEST_AZURE_DEFAULT_PROTOCOL")};'
                f'AccountName={os.getenv("ROCKETRIDE_TEST_AZURE_ACCOUNT_NAME")};'
                f'AccountKey={os.getenv("ROCKETRIDE_TEST_AZURE_ACCOUNT_KEY")};'
                f'BlobEndpoint={os.getenv("ROCKETRIDE_TEST_AZURE_BLOB_ENDPOINT")};'
            ),
            'container': os.getenv('ROCKETRIDE_TEST_AZURE_CONTAINER'),
        }

    @pytest.fixture
    def client(self, test_config):
        """Create Azure BlobServiceClient for direct container/blob operations (setup/teardown)."""
        if not os.getenv('ROCKETRIDE_TEST_AZURE_ACCOUNT_NAME'):
            pytest.skip('ROCKETRIDE_TEST_AZURE_ACCOUNT_NAME not configured')

        from azure.storage.blob import BlobServiceClient

        return BlobServiceClient.from_connection_string(test_config['connection_string'])


class TestAzureBlobStore(BaseAzureStoreTest, BaseStoreTest):
    """Test Azure Blob storage with a prefix inside a shared container."""

    @pytest.fixture
    def store(self, test_config, client):
        """Create Azure Blob storage instance."""
        from azure.core.exceptions import ResourceExistsError

        container_client = client.get_container_client(test_config['container'])
        try:
            container_client.create_container()
        except ResourceExistsError as e:
            if e.error_code != 'ContainerAlreadyExists':
                raise e

        prefix = f'tmp_{uuid4().hex[:8]}'
        secret_key = json.dumps({'connection_string': test_config['connection_string']})

        yield AzureBlobStore(f'azure://{test_config["container"]}/{prefix}', secret_key)

        for blob in container_client.list_blobs(name_starts_with='tmp_'):  # cleanup all tmp_-s to be safe
            container_client.delete_blob(blob.name)


class TestAzureBlobStoreNoPrefix(BaseAzureStoreTest, BaseStoreTest):
    """Test Azure Blob storage with no prefix (root of container)."""

    @pytest.fixture
    def store(self, test_config, client):
        """Create Azure Blob storage instance."""
        container_prefix = f'{test_config["container"]}-tmp-'
        container_name = f'{container_prefix}{uuid4().hex[:8]}'

        client.create_container(container_name)

        secret_key = json.dumps({'connection_string': test_config['connection_string']})

        yield AzureBlobStore(f'azure://{container_name}', secret_key)

        # Delete all temp containers to be safe
        for c in client.list_containers(name_starts_with=container_prefix):
            client.delete_container(c['name'])


# ============================================================================
# Store Factory Tests
# ============================================================================


class TestStoreFactory:
    """Test Store factory and URL parsing."""

    def test_create_filesystem_store(self, tmp_path):
        """Test creating filesystem store."""
        url = f'filesystem://{tmp_path}'
        store = Store.create(url=url)

        assert isinstance(store, Store)
        assert isinstance(store._store, FilesystemStore)
        # The root is stored in the CANONICAL spelling (Windows: \\?\).
        assert store._store._root_path == _os_path(tmp_path.resolve())

    def test_create_with_default_url(self, monkeypatch):
        """Test creating store with default URL."""
        # Clear BOTH names: with a lingering legacy STORE_URL and no
        # RR_STORE_URL, create() hard-fails by design (stale-deployment
        # guard) — this test asserts the default, not that migration error.
        # monkeypatch restores the caller's environment afterwards.
        monkeypatch.delenv('RR_STORE_URL', raising=False)
        monkeypatch.delenv('STORE_URL', raising=False)

        store = Store.create()

        assert isinstance(store, Store)
        assert isinstance(store._store, FilesystemStore)
        # Should use default: filesystem://~/.rocketlib/dtc (user home)
        # or filesystem://<temp>/.rocketlib/dtc (fallback)

    def test_the_default_store_is_under_the_home_folders_rocketlib(self, monkeypatch, tmp_path):
        """The default store is the store folder of rocketlib_folder(), the home folder the OSS keyring sits in."""
        from ai.account.store import rocketlib_folder

        # Path.home() reads USERPROFILE on Windows and HOME elsewhere
        monkeypatch.setenv('HOME', str(tmp_path))
        monkeypatch.setenv('USERPROFILE', str(tmp_path))

        assert rocketlib_folder() == tmp_path / '.rocketlib'
        assert Store._get_default_storage_url() == f'filesystem://{(tmp_path / ".rocketlib" / "store").as_posix()}'

    def test_with_no_home_folder_the_state_folder_is_in_temp(self, monkeypatch):
        """A user with no home folder that can be determined keeps the state folder in the temp folder."""
        from ai.account.store import rocketlib_folder

        def no_home():
            raise RuntimeError('Could not determine home directory.')

        monkeypatch.setattr(Path, 'home', staticmethod(no_home))

        assert rocketlib_folder() == Path(tempfile.gettempdir()) / '.rocketlib'

    def test_create_with_env_var(self, tmp_path, monkeypatch):
        """Test creating store from RR_STORE_URL environment variable."""
        monkeypatch.setenv('RR_STORE_URL', f'filesystem://{tmp_path}')

        store = Store.create()

        assert isinstance(store, Store)
        assert isinstance(store._store, FilesystemStore)
        # The root is stored in the CANONICAL spelling (Windows: \\?\).
        assert store._store._root_path == _os_path(tmp_path.resolve())

    def test_env_var_expansion_windows(self, tmp_path, monkeypatch):
        """Test environment variable expansion (Windows style)."""
        monkeypatch.setenv('TEST_VAR', str(tmp_path))

        url = 'filesystem://%TEST_VAR%/logs'
        store = Store.create(url=url)

        assert isinstance(store, Store)
        assert isinstance(store._store, FilesystemStore)
        assert str(tmp_path) in str(store._store._root_path)

    def test_env_var_expansion_unix(self, tmp_path, monkeypatch):
        """Test environment variable expansion (Unix style)."""
        monkeypatch.setenv('TEST_VAR', str(tmp_path))

        url = 'filesystem://${TEST_VAR}/logs'
        store = Store.create(url=url)

        assert isinstance(store, Store)
        assert isinstance(store._store, FilesystemStore)
        assert str(tmp_path) in str(store._store._root_path)

    def test_tilde_expansion(self):
        """Test tilde expansion to user home directory."""
        url = 'filesystem://~/.rocketlib/test-storage'
        store = Store.create(url=url)

        assert isinstance(store, Store)
        assert isinstance(store._store, FilesystemStore)
        # Should expand ~ to actual home directory
        home = str(Path.home())
        assert home in str(store._store._root_path)
        assert '.rocketlib' in str(store._store._root_path)

    def test_invalid_url_format(self):
        """Test error on invalid URL format."""
        with pytest.raises(ValueError) as exc_info:
            Store.create(url='invalid-url')

        assert 'Invalid storage URL format' in str(exc_info.value)

    def test_unsupported_backend(self):
        """Test error on unsupported backend."""
        with pytest.raises(ValueError) as exc_info:
            Store.create(url='ftp://server/path')

        assert 'Unsupported storage backend' in str(exc_info.value)

    @pytest.mark.parametrize(
        'url',
        [
            'filesystem://',
            'filesystem://${UNSET_RR_TEST_VAR}/store',
            'filesystem://%UNSET_RR_TEST_VAR%/store',
            'filesystem://u:CANARYSECRET@/${UNSET_RR_TEST_VAR}/store',
        ],
    )
    def test_filesystem_url_refuses_empty_and_unexpanded_roots(self, url, monkeypatch):
        """An empty or unexpanded filesystem root is refused without leaking credentials."""
        monkeypatch.delenv('UNSET_RR_TEST_VAR', raising=False)
        with pytest.raises(ValueError) as exc_info:
            Store.create(url=url)

        assert 'CANARYSECRET' not in str(exc_info.value)

    @pytest.mark.parametrize('rel', ['relative/path', './store'])
    def test_filesystem_url_anchors_relative_path_at_construction(self, rel, tmp_path, monkeypatch):
        """A relative filesystem URL is anchored once to CWD at construction and survives later chdir."""
        base = tmp_path / 'start'
        other = tmp_path / 'other'
        base.mkdir()
        other.mkdir()
        monkeypatch.chdir(base)

        store = Store.create(url=f'filesystem://{rel}')
        expected = _os_path((base / rel).resolve())

        monkeypatch.chdir(other)
        assert store._store._root_path == expected


# ============================================================================
# S3 Tests (Mocked)
# ============================================================================


class TestS3StoreMocked:
    """Test S3 storage with mocked boto3."""

    @pytest.fixture
    def mock_s3_client(self, monkeypatch):
        """Create mock S3 client."""
        # Mock boto3 module
        mock_boto3 = MagicMock()
        mock_client = Mock()
        mock_boto3.client.return_value = mock_client
        monkeypatch.setitem(sys.modules, 'boto3', mock_boto3)

        yield mock_client

    @pytest.fixture
    def store(self):
        """Create S3 store instance."""
        url = 's3://test-bucket/prefix'
        secret_key = '{"access_key_id":"AKIA","secret_access_key":"secret","region":"us-west-2"}'
        return S3Store(url, secret_key)

    def test_parse_url(self, store):
        """Test S3 URL parsing."""
        assert store._bucket == 'test-bucket'
        assert store._prefix == 'prefix'

    def test_parse_credentials(self, store):
        """Test S3 credentials parsing."""
        assert store._access_key_id == 'AKIA'
        assert store._secret_access_key == 'secret'
        assert store._region == 'us-west-2'

    def test_no_secret_key_uses_credential_chain(self, mock_s3_client):
        """Test that S3Store without secret_key uses AWS credential chain."""
        # Create store without secret_key - should use boto3 credential chain
        store = S3Store('s3://test-bucket/prefix', secret_key=None)

        # Verify no explicit credentials are set
        assert store._access_key_id is None
        assert store._secret_access_key is None
        assert store._region == 'us-east-1'  # Default region

        # When client is created, boto3 should use credential chain
        # (In real usage, this would read from ~/.aws/credentials)
        client = store._get_client()
        assert client is not None

        # Verify boto3.client was called without explicit credentials
        if 'boto3' in sys.modules:
            mock_boto3 = sys.modules['boto3']
            # Check that client was called with just region_name (no explicit credentials)
            calls = mock_boto3.client.call_args_list
            if calls:
                # Last call should be without explicit credentials
                last_call = calls[-1]
                call_kwargs = last_call[1] if len(last_call) > 1 else {}
                # Should not have aws_access_key_id or aws_secret_access_key
                assert 'aws_access_key_id' not in call_kwargs
                assert 'aws_secret_access_key' not in call_kwargs

    def test_empty_secret_key_uses_credential_chain(self, mock_s3_client):
        """Test that empty string secret_key falls back to AWS credential chain."""
        # Create store with empty secret_key - should treat as None
        store = S3Store('s3://test-bucket/prefix', secret_key='')

        # Verify no explicit credentials are set
        assert store._access_key_id is None
        assert store._secret_access_key is None

    def test_whitespace_secret_key_uses_credential_chain(self, mock_s3_client):
        """Test that whitespace-only secret_key falls back to AWS credential chain."""
        # Create store with whitespace-only secret_key - should treat as None
        store = S3Store('s3://test-bucket/prefix', secret_key='   ')

        # Verify no explicit credentials are set
        assert store._access_key_id is None
        assert store._secret_access_key is None

    @pytest.mark.asyncio
    async def test_write_file(self, store, mock_s3_client):
        """Test writing file to S3."""
        filename = 'test/file.txt'
        data = 'Test data'

        await store.write_file(filename, data)

        # Verify put_object was called
        mock_s3_client.put_object.assert_called_once()
        call_args = mock_s3_client.put_object.call_args
        assert call_args[1]['Bucket'] == 'test-bucket'
        assert call_args[1]['Key'] == 'prefix/test/file.txt'
        assert call_args[1]['Body'] == b'Test data'

    @pytest.mark.asyncio
    async def test_read_file(self, store, mock_s3_client):
        """Test reading file from S3."""
        filename = 'test/file.txt'

        # Mock response
        mock_response = {'Body': Mock(read=Mock(return_value=b'Test data'))}
        mock_s3_client.get_object.return_value = mock_response

        content = await store.read_file(filename)

        assert content == 'Test data'
        mock_s3_client.get_object.assert_called_once_with(Bucket='test-bucket', Key='prefix/test/file.txt')

    @pytest.mark.asyncio
    async def test_read_nonexistent_file(self, store, mock_s3_client):
        """Test reading nonexistent file from S3."""

        # Mock NoSuchKey exception with proper class name
        class NoSuchKeyError(Exception):
            pass

        mock_s3_client.exceptions.NoSuchKey = NoSuchKeyError
        mock_s3_client.get_object.side_effect = NoSuchKeyError('Not found')

        with pytest.raises(StorageNotFoundError) as exc_info:
            await store.read_file('nonexistent.txt')

        assert 'File not found' in str(exc_info.value)

    @pytest.mark.asyncio
    async def test_write_with_retry(self, store, mock_s3_client):
        """Test that write retries on connection errors."""
        filename = 'test/retry.txt'
        data = 'Test data'

        # Mock connection error on first 2 attempts, success on 3rd
        mock_s3_client.put_object.side_effect = [
            ConnectionError('Connection failed'),
            ConnectionError('Connection failed'),
            None,  # Success on 3rd attempt
        ]

        # Should succeed after retries
        await store.write_file(filename, data)

        # Verify it was called 3 times
        assert mock_s3_client.put_object.call_count == 3

    @pytest.mark.asyncio
    async def test_read_with_retry(self, store, mock_s3_client):
        """Test that read retries on timeout errors."""
        filename = 'test/retry.txt'

        # Mock timeout error on first 2 attempts, success on 3rd
        mock_response = {'Body': Mock(read=Mock(return_value=b'Test data'))}
        mock_s3_client.get_object.side_effect = [
            TimeoutError('Request timeout'),
            TimeoutError('Request timeout'),
            mock_response,  # Success on 3rd attempt
        ]

        # Should succeed after retries
        content = await store.read_file(filename)

        assert content == 'Test data'
        assert mock_s3_client.get_object.call_count == 3

    @pytest.mark.asyncio
    async def test_write_fails_after_max_retries(self, store, mock_s3_client, monkeypatch):
        """Test that write fails after max retries (with instant retry for speed)."""

        # Mock asyncio.sleep to make retries instant
        async def instant_sleep(seconds):
            pass

        monkeypatch.setattr(asyncio, 'sleep', instant_sleep)

        filename = 'test/fail.txt'
        data = 'Test data'

        # Mock connection error on all attempts
        mock_s3_client.put_object.side_effect = ConnectionError('Connection failed')

        # Should fail after STORE_MAX_RETRY_ATTEMPTS attempts
        with pytest.raises(ConnectionError):  # ConnectionError after retries exhausted
            await store.write_file(filename, data)

        # Verify it was called STORE_MAX_RETRY_ATTEMPTS times
        assert mock_s3_client.put_object.call_count == STORE_MAX_RETRY_ATTEMPTS

    @pytest.mark.asyncio
    async def test_write_atomic_with_deleted_file_and_version(self, store, mock_s3_client):
        """Test atomic write gracefully handles externally deleted file with stale version.

        Scenario: Client has an expectedVersion for a file that was deleted externally.
        When the conditional write (with IfMatch) fails with NoSuchKey, the method
        should retry without the condition, effectively recreating the file.
        """
        filename = 'projects/deleted-project.json'
        data = '{"name": "Recreated Project"}'
        stale_version = 'abc123'  # Version from before file was deleted

        # Mock head_object to show file doesn't exist
        class NoSuchKeyError(Exception):
            pass

        mock_s3_client.exceptions = Mock()
        mock_s3_client.exceptions.NoSuchKey = NoSuchKeyError
        mock_s3_client.head_object.side_effect = NoSuchKeyError('File not found')

        # Mock put_object to succeed (no IfMatch should be used since file doesn't exist)
        mock_s3_client.put_object.return_value = {'ETag': '"new-etag-456"'}

        # Call with expected_version but file doesn't exist
        new_version = await store.write_file_atomic(filename, data, expected_version=stale_version)

        # Should succeed and return new version
        assert new_version == 'new-etag-456'

        # Verify put_object was called WITHOUT IfMatch (since head_object showed no file)
        mock_s3_client.put_object.assert_called_once()
        call_kwargs = mock_s3_client.put_object.call_args[1]
        assert 'IfMatch' not in call_kwargs  # No conditional header

    @pytest.mark.asyncio
    async def test_write_atomic_race_condition_file_deleted_between_check_and_write(self, store, mock_s3_client):
        """Test atomic write handles race condition: file deleted between head_object and put_object.

        Scenario:
        1. head_object succeeds (file exists)
        2. File is deleted externally
        3. put_object with IfMatch fails with NoSuchKey
        4. Tenacity retries the entire method
        5. head_object now shows file doesn't exist
        6. put_object succeeds without IfMatch
        """
        filename = 'projects/race-condition.json'
        data = '{"name": "Race Condition Test"}'
        expected_version = 'original-etag'

        # Mock head_object: first call shows file exists, second call shows file deleted
        class NoSuchKeyError(Exception):
            pass

        mock_s3_client.head_object.side_effect = [
            {'ETag': '"original-etag"'},  # First attempt: file exists
            NoSuchKeyError('File not found'),  # Second attempt (after retry): file was deleted
        ]

        # Mock put_object: first call fails with NoSuchKey (race condition), second succeeds
        mock_s3_client.put_object.side_effect = [
            NoSuchKeyError('NoSuchKey during PutObject'),  # First attempt with IfMatch fails
            {'ETag': '"recreated-etag"'},  # Second attempt without IfMatch succeeds
        ]

        new_version = await store.write_file_atomic(filename, data, expected_version=expected_version)

        # Should succeed with new version
        assert new_version == 'recreated-etag'

        # Verify head_object was called twice (once per retry)
        assert mock_s3_client.head_object.call_count == 2

        # Verify put_object was called twice
        assert mock_s3_client.put_object.call_count == 2

        # First put_object call should have IfMatch (file existed at check time)
        first_call_kwargs = mock_s3_client.put_object.call_args_list[0][1]
        assert first_call_kwargs.get('IfMatch') == expected_version

        # Second put_object call should NOT have IfMatch (file doesn't exist on retry)
        second_call_kwargs = mock_s3_client.put_object.call_args_list[1][1]
        assert 'IfMatch' not in second_call_kwargs

    @pytest.mark.asyncio
    async def test_write_atomic_race_condition_retries_exhausted(self, store, mock_s3_client, monkeypatch):
        """Test atomic write fails after max retries on persistent race condition.

        Scenario: File keeps getting deleted between check and write, exhausting all retries.
        """

        # Mock asyncio.sleep to make retries instant
        async def instant_sleep(seconds):
            pass

        monkeypatch.setattr(asyncio, 'sleep', instant_sleep)

        filename = 'projects/unstable-file.json'
        data = '{"name": "Unstable"}'
        expected_version = 'some-version'

        # Mock head_object to always show file exists
        mock_s3_client.head_object.return_value = {'ETag': '"some-version"'}

        # Mock put_object to always fail with NoSuchKey (persistent race condition)
        class NoSuchKeyError(Exception):
            pass

        mock_s3_client.put_object.side_effect = NoSuchKeyError('NoSuchKey during PutObject')

        # Should fail after STORE_MAX_RETRY_ATTEMPTS
        with pytest.raises(S3Store._RaceConditionError):
            await store.write_file_atomic(filename, data, expected_version=expected_version)

        # Verify put_object was called STORE_MAX_RETRY_ATTEMPTS times
        assert mock_s3_client.put_object.call_count == STORE_MAX_RETRY_ATTEMPTS

    @staticmethod
    def _client_error(status, code):
        """The botocore ClientError S3 answers a refused request with."""
        from botocore.exceptions import ClientError

        return ClientError(
            {'Error': {'Code': code, 'Message': code}, 'ResponseMetadata': {'HTTPStatusCode': status}}, 'PutObject'
        )

    @pytest.mark.asyncio
    async def test_write_bytes_if_absent_is_one_conditional_put(self, store, mock_s3_client):
        """The create is one PutObject with If-None-Match: *, so S3 itself decides; no check precedes it."""
        mock_s3_client.put_object.return_value = {'ETag': '"new"'}
        assert await store.write_bytes_if_absent('a/doc.json', b'{}') is True
        mock_s3_client.put_object.assert_called_once_with(
            Bucket='test-bucket', Key='prefix/a/doc.json', Body=b'{}', IfNoneMatch='*'
        )
        mock_s3_client.head_object.assert_not_called()

    @pytest.mark.asyncio
    async def test_write_bytes_if_absent_reports_a_key_already_there(self, store, mock_s3_client):
        """S3's 412 PreconditionFailed is an object already there: the call created nothing."""
        mock_s3_client.put_object.side_effect = self._client_error(412, 'PreconditionFailed')
        assert await store.write_bytes_if_absent('a/doc.json', b'{}') is False
        assert mock_s3_client.put_object.call_count == 1

    @pytest.mark.asyncio
    async def test_write_bytes_if_absent_retries_a_conditional_conflict(self, store, mock_s3_client, monkeypatch):
        """S3's 409 ConditionalRequestConflict is retried, as the S3 API says to; any other refusal is a StorageError."""

        # 1. Retries without their waits
        async def instant_sleep(seconds):
            pass

        monkeypatch.setattr(asyncio, 'sleep', instant_sleep)

        # 2. A conflict, then the write that lands
        mock_s3_client.put_object.side_effect = [self._client_error(409, 'ConditionalRequestConflict'), {'ETag': '"e"'}]
        assert await store.write_bytes_if_absent('a/doc.json', b'{}') is True
        assert mock_s3_client.put_object.call_count == 2

        # 3. Access denied is no answer about the key: the call fails saying so
        mock_s3_client.put_object.side_effect = self._client_error(403, 'AccessDenied')
        with pytest.raises(StorageError, match='AccessDenied'):
            await store.write_bytes_if_absent('a/doc.json', b'{}')

    def test_verify_credential_chain_without_mock(self, tmp_path, monkeypatch):
        """Test that S3Store without secret_key attempts to use AWS credential chain.

        This test verifies the behavior without mocking boto3, so we can check
        if boto3 would use the credential chain (credentials file, env vars, etc.).

        To see which credential source is actually used, run:
        python rocketlib-ai/tests/ai/account/check_aws_credentials.py
        """
        # Temporarily remove STORE_SECRET_KEY if set
        original_store_secret = os.environ.pop('RR_STORE_SECRET_KEY', None)
        original_aws_key = os.environ.pop('AWS_ACCESS_KEY_ID', None)
        original_aws_secret = os.environ.pop('AWS_SECRET_ACCESS_KEY', None)

        try:
            # Create store without secret_key
            store = S3Store('s3://test-bucket/prefix', secret_key=None)

            # Verify no explicit credentials are set in S3Store
            assert store._access_key_id is None
            assert store._secret_access_key is None

            # Check if credentials file exists
            home = Path.home()
            credentials_file = home / '.aws' / 'credentials'
            has_credentials_file = credentials_file.exists()

            # Try to get client (this will trigger boto3 credential chain)
            # We expect this to either:
            # 1. Work if credentials file exists and is valid
            # 2. Raise an error if no credentials are found
            try:
                client = store._get_client()
                # If we get here, boto3 found credentials somewhere
                # Check if it's from credentials file by examining the client
                # Note: We can't directly inspect boto3's credential provider,
                # but we can verify the client was created without explicit credentials
                assert client is not None

                # Try to determine credential source using boto3's credential resolver
                try:
                    from botocore.credentials import create_credential_resolver
                    from botocore.session import Session

                    session = Session()
                    resolver = create_credential_resolver(session)
                    credentials = resolver.load_credentials()

                    if credentials:
                        # Check which source was used
                        credential_source = 'unknown'
                        if original_aws_key and credentials.access_key == original_aws_key:
                            credential_source = 'environment variables'
                        elif has_credentials_file:
                            credential_source = 'credentials file (~/.aws/credentials)'
                        else:
                            credential_source = 'credential chain (likely IAM role)'

                        print('\n✓ S3 client created successfully')
                        print(f'  Credentials file exists: {has_credentials_file}')
                        print(f'  Credential source: {credential_source}')
                        if has_credentials_file:
                            print(f'  Credentials file path: {credentials_file}')
                except Exception:
                    # If we can't determine source, just report what we know
                    print('\n✓ S3 client created successfully')
                    print(f'  Credentials file exists: {has_credentials_file}')
                    if has_credentials_file:
                        print(f'  Credentials file path: {credentials_file}')
                        print('  → Likely using credentials file or credential chain')
                    else:
                        print('  → Using environment variables or IAM role')

            except Exception as e:
                # If credentials are not found, that's expected in test environment
                error_msg = str(e).lower()
                if 'credentials' in error_msg or 'no credentials' in error_msg:
                    print('\n⚠️  No AWS credentials found (expected in test environment)')
                    print(f'  Credentials file exists: {has_credentials_file}')
                    if not has_credentials_file:
                        print('  → To test with credentials file, create ~/.aws/credentials')
                else:
                    # Re-raise unexpected errors
                    raise

        finally:
            # Restore environment variables
            if original_store_secret:
                os.environ['RR_STORE_SECRET_KEY'] = original_store_secret
            if original_aws_key:
                os.environ['AWS_ACCESS_KEY_ID'] = original_aws_key
            if original_aws_secret:
                os.environ['AWS_SECRET_ACCESS_KEY'] = original_aws_secret

    def test_verify_credential_source_with_file(self, tmp_path, monkeypatch):
        """Test that verifies credentials file is actually read when present.

        This creates a temporary credentials file and verifies boto3 reads it.
        """
        # Create temporary .aws directory
        aws_dir = tmp_path / '.aws'
        aws_dir.mkdir()
        credentials_file = aws_dir / 'credentials'

        # Write test credentials
        config = configparser.ConfigParser()
        config['default'] = {
            'aws_access_key_id': 'TEST_ACCESS_KEY_FROM_FILE',
            'aws_secret_access_key': 'TEST_SECRET_KEY_FROM_FILE',
        }
        with open(credentials_file, 'w') as f:
            config.write(f)

        # Temporarily override HOME/USERPROFILE to point to our temp directory
        home = tmp_path
        if os.name == 'nt':  # Windows
            monkeypatch.setenv('USERPROFILE', str(home))
        else:  # Unix
            monkeypatch.setenv('HOME', str(home))

        # Remove any existing AWS env vars
        original_aws_key = os.environ.pop('AWS_ACCESS_KEY_ID', None)
        original_aws_secret = os.environ.pop('AWS_SECRET_ACCESS_KEY', None)
        original_store_secret = os.environ.pop('RR_STORE_SECRET_KEY', None)

        try:
            # Create store without secret_key - should use credentials file
            store = S3Store('s3://test-bucket/prefix', secret_key=None)

            # Verify no explicit credentials in S3Store
            assert store._access_key_id is None
            assert store._secret_access_key is None

            # Mock boto3 to capture what credentials it would use
            with patch('boto3.client') as mock_boto3_client:
                mock_client = MagicMock()
                mock_boto3_client.return_value = mock_client

                # Get client - this should trigger boto3 to read credentials file
                store._get_client()

                # Verify boto3.client was called
                assert mock_boto3_client.called

                # Check the call - should NOT have explicit credentials
                # (boto3 will read them from file internally)
                call_args = mock_boto3_client.call_args
                call_kwargs = call_args[1] if len(call_args) > 1 else {}

                # Should not have explicit credentials passed
                assert 'aws_access_key_id' not in call_kwargs
                assert 'aws_secret_access_key' not in call_kwargs

                print('\n✓ Verified: boto3.client called without explicit credentials')
                print('  → boto3 will use credential chain (credentials file in this case)')
                print(f'  → Credentials file path: {credentials_file}')

        finally:
            # Restore environment variables
            if original_aws_key:
                os.environ['AWS_ACCESS_KEY_ID'] = original_aws_key
            if original_aws_secret:
                os.environ['AWS_SECRET_ACCESS_KEY'] = original_aws_secret
            if original_store_secret:
                os.environ['RR_STORE_SECRET_KEY'] = original_store_secret


# ============================================================================
# Azure Tests (Mocked)
# ============================================================================


class TestAzureBlobStoreMocked:
    """Test Azure Blob storage with mocked SDK."""

    @pytest.fixture
    def mock_blob_client(self, monkeypatch):
        """Create mock Azure Blob client."""
        # Mock Azure modules through monkeypatch, so every entry is put back after the test: a mock left in
        # sys.modules is what a later test in the same worker imports in place of the real SDK
        mock_azure_storage = MagicMock()
        mock_azure_core = MagicMock()
        monkeypatch.setitem(sys.modules, 'azure', MagicMock())
        monkeypatch.setitem(sys.modules, 'azure.storage', MagicMock())
        monkeypatch.setitem(sys.modules, 'azure.storage.blob', mock_azure_storage)
        monkeypatch.setitem(sys.modules, 'azure.core', mock_azure_core)
        monkeypatch.setitem(sys.modules, 'azure.core.credentials', mock_azure_core.credentials)

        mock_client = Mock()
        mock_blob = Mock()
        mock_client.get_blob_client.return_value = mock_blob
        mock_azure_storage.BlobServiceClient.from_connection_string.return_value = mock_client

        yield mock_client, mock_blob

    @pytest.fixture
    def store(self):
        """Create Azure store instance."""
        url = 'azureblob://test-container/prefix'
        secret_key = '{"connection_string":"DefaultEndpointsProtocol=https;AccountName=test"}'
        return AzureBlobStore(url, secret_key)

    def test_parse_url(self, store):
        """Test Azure URL parsing."""
        assert store._container == 'test-container'
        assert store._prefix == 'prefix'

    @pytest.mark.asyncio
    async def test_open_read_missing_blob_is_not_found(self, store, mock_blob_client):
        """A BlobNotFound error on the properties call is StorageNotFoundError; anything else is not."""
        mock_client, mock_blob = mock_blob_client
        mock_blob.get_blob_properties.side_effect = Exception('BlobNotFound: the specified blob does not exist')
        with pytest.raises(StorageNotFoundError, match='File not found'):
            await store.open_read('missing.txt')

        mock_blob.get_blob_properties.side_effect = Exception('ServerBusy')
        with pytest.raises(StorageError) as exc_info:
            await store.open_read('missing.txt')
        assert not isinstance(exc_info.value, StorageNotFoundError)

    @pytest.mark.asyncio
    async def test_move_file_tells_missing_from_failed(self, store, mock_blob_client):
        """move_file reports a missing source as StorageNotFoundError and any other properties error as a plain StorageError."""
        mock_client, mock_blob = mock_blob_client
        mock_blob.get_blob_properties.side_effect = Exception('BlobNotFound')
        with pytest.raises(StorageNotFoundError, match='File not found'):
            await store.move_file('a.txt', 'b.txt')

        mock_blob.get_blob_properties.side_effect = Exception('ServerBusy')
        with pytest.raises(StorageError) as exc_info:
            await store.move_file('a.txt', 'b.txt')
        assert not isinstance(exc_info.value, StorageNotFoundError)

    @pytest.mark.asyncio
    async def test_write_file(self, store, mock_blob_client):
        """Test writing file to Azure."""
        mock_client, mock_blob = mock_blob_client
        filename = 'test/file.txt'
        data = 'Test data'

        await store.write_file(filename, data)

        # Verify upload_blob was called
        mock_blob.upload_blob.assert_called_once()
        call_args = mock_blob.upload_blob.call_args
        assert call_args[0][0] == b'Test data'
        assert call_args[1]['overwrite'] is True

    @pytest.mark.asyncio
    async def test_write_bytes_if_absent_uploads_without_overwrite(self, store, mock_blob_client):
        """The create is one upload with overwrite=False (If-None-Match: *), so the service decides."""
        mock_client, mock_blob = mock_blob_client
        assert await store.write_bytes_if_absent('a/doc.json', b'{}') is True
        mock_blob.upload_blob.assert_called_once_with(b'{}', overwrite=False, retry_total=0)
        mock_blob.exists.assert_not_called()

    @pytest.mark.asyncio
    async def test_write_bytes_if_absent_reports_a_blob_already_there(self, store, mock_blob_client):
        """BlobAlreadyExists is a blob already there: the call created nothing; any other failure is a StorageError."""
        # 1. The service's answer for a name taken (azure-storage-blob's ResourceExistsError)
        mock_client, mock_blob = mock_blob_client
        taken = Exception('The specified blob already exists.')
        taken.error_code = 'BlobAlreadyExists'
        mock_blob.upload_blob.side_effect = taken
        assert await store.write_bytes_if_absent('a/doc.json', b'{}') is False

        # 2. Any other refusal is no answer about the name
        mock_blob.upload_blob.side_effect = Exception('AuthorizationFailure')
        with pytest.raises(StorageError, match='AuthorizationFailure'):
            await store.write_bytes_if_absent('a/doc.json', b'{}')

    @pytest.mark.asyncio
    async def test_read_file(self, store, mock_blob_client):
        """Test reading file from Azure."""
        mock_client, mock_blob = mock_blob_client
        filename = 'test/file.txt'

        # Mock download response
        mock_download = Mock(readall=Mock(return_value=b'Test data'))
        mock_blob.download_blob.return_value = mock_download

        content = await store.read_file(filename)

        assert content == 'Test data'
        mock_blob.download_blob.assert_called_once()

    @pytest.mark.asyncio
    async def test_write_with_retry(self, store, mock_blob_client):
        """Test that write retries on connection errors."""
        mock_client, mock_blob = mock_blob_client
        filename = 'test/retry.txt'
        data = 'Test data'

        # Mock connection error on first 2 attempts, success on 3rd
        mock_blob.upload_blob.side_effect = [
            ConnectionError('Connection failed'),
            ConnectionError('Connection failed'),
            None,  # Success on 3rd attempt
        ]

        # Should succeed after retries
        await store.write_file(filename, data)

        # Verify it was called 3 times
        assert mock_blob.upload_blob.call_count == 3

    @pytest.mark.asyncio
    async def test_read_with_retry(self, store, mock_blob_client):
        """Test that read retries on timeout errors."""
        mock_client, mock_blob = mock_blob_client
        filename = 'test/retry.txt'

        # Mock timeout error on first 2 attempts, success on 3rd
        mock_download = Mock(readall=Mock(return_value=b'Test data'))
        mock_blob.download_blob.side_effect = [
            TimeoutError('Request timeout'),
            TimeoutError('Request timeout'),
            mock_download,  # Success on 3rd attempt
        ]

        # Should succeed after retries
        content = await store.read_file(filename)

        assert content == 'Test data'
        assert mock_blob.download_blob.call_count == 3


# ============================================================================
# Store.get_file_store Tests
# ============================================================================


class TestStoreFileStore:
    """Test Store.get_file_store returns a working FileStore."""

    @pytest.fixture
    def temp_dir(self):
        """Create temporary directory for tests."""
        temp_path = tempfile.mkdtemp()
        yield temp_path
        shutil.rmtree(temp_path, ignore_errors=True)

    @pytest.fixture
    def store(self, temp_dir):
        """Create store instance."""
        url = f'filesystem://{temp_dir}'
        return Store.create(url=url)

    def test_file_store_returns_file_store(self, store):
        """Test that file_store returns a FileStore instance."""
        fs = store._file_store(RequestContext.internal('test'), client_id='test-user')
        assert isinstance(fs, FileStore)

    def test_file_store_instances_share_registries(self, store):
        """Instances are never cached (identity is per-session), but all of
        them coordinate on the Store's shared write-lock/handle registries.
        """
        fs1 = store._file_store(RequestContext.internal('test'), client_id='user-1')
        fs2 = store._file_store(RequestContext.internal('test'), client_id='user-1')
        fs3 = store._file_store(RequestContext.internal('test'), client_id='user-2')

        assert fs1 is not fs2
        assert fs1._write_locks is fs2._write_locks is fs3._write_locks
        assert fs1._handles is fs2._handles is fs3._handles

    @pytest.mark.asyncio
    async def test_file_store_write_and_read(self, store):
        """Test writing and reading via FileStore."""
        fs = store._file_store(RequestContext.internal('test'), client_id='test-user')

        await fs.write('test.txt', b'Hello, World!')
        data = await fs.read('test.txt')

        assert data == b'Hello, World!'

    @pytest.mark.asyncio
    async def test_file_store_isolation(self, store):
        """Test that different client_ids have isolated storage."""
        fs1 = store._file_store(RequestContext.internal('test'), client_id='user-1')
        fs2 = store._file_store(RequestContext.internal('test'), client_id='user-2')

        await fs1.write('shared-name.txt', b'user-1 data')
        await fs2.write('shared-name.txt', b'user-2 data')

        assert await fs1.read('shared-name.txt') == b'user-1 data'
        assert await fs2.read('shared-name.txt') == b'user-2 data'

    def test_internal_context_rejects_empty_client_id(self, store):
        """An internal-context view with NO anchor raises loudly.

        Regression pin: actor-free deploy runs carry an empty userId — a
        subsystem that anchors its store view at the run's user identity
        (instead of the run's OWNER, e.g. the team for a deploy run) hits
        this guard, and callers that swallow the error run WITHOUT their
        storage (the run-log writer did exactly that, leaving deploy runs
        unrecorded). The guard must stay loud so the anchor choice is made
        deliberately at every call site.
        """
        with pytest.raises(ValueError, match='explicit client_id'):
            store._file_store(RequestContext.internal('run-log'), client_id='')


class TestStoreIntegration:
    """Integration tests using real filesystem via Store + FileStore."""

    @pytest.fixture
    def temp_dir(self):
        """Create temporary directory for tests."""
        temp_path = tempfile.mkdtemp()
        yield temp_path
        shutil.rmtree(temp_path, ignore_errors=True)

    @pytest.mark.asyncio
    async def test_end_to_end_workflow(self, temp_dir):
        """Test complete workflow: create store, get FileStore, write, read."""
        url = f'filesystem://{temp_dir}'
        store = Store.create(url=url)
        fs = store._file_store(RequestContext.internal('test'), client_id='test-user')

        # Write multiple files
        await fs.write('logs/app.log', b'Application started\n')
        await fs.write('logs/app.log', b'Processing data\n')  # Overwrite
        await fs.write('data/config.json', b'{"key": "value"}')

        # Read files
        log_content = await fs.read('logs/app.log')
        config_content = await fs.read('data/config.json')

        assert log_content == b'Processing data\n'
        assert config_content == b'{"key": "value"}'

    @pytest.mark.asyncio
    async def test_concurrent_operations(self, temp_dir):
        """Test concurrent file operations."""
        url = f'filesystem://{temp_dir}'
        store = Store.create(url=url)
        fs = store._file_store(RequestContext.internal('test'), client_id='test-user')

        # Write multiple files concurrently
        tasks = [fs.write(f'file{i}.txt', f'Content {i}'.encode()) for i in range(10)]
        await asyncio.gather(*tasks)

        # Read files concurrently
        tasks = [fs.read(f'file{i}.txt') for i in range(10)]
        results = await asyncio.gather(*tasks)

        # Verify all files were written correctly
        for i, content in enumerate(results):
            assert content == f'Content {i}'.encode()

    @pytest.mark.asyncio
    async def test_handle_based_write_and_read(self, temp_dir):
        """Test handle-based streaming write and read."""
        url = f'filesystem://{temp_dir}'
        store = Store.create(url=url)
        fs = store._file_store(RequestContext.internal('test'), client_id='test-user')

        # Write in chunks via handles
        handle_id = await fs.open_write('chunked.bin')
        await fs.write_chunk(handle_id, b'chunk-1-')
        await fs.write_chunk(handle_id, b'chunk-2-')
        await fs.write_chunk(handle_id, b'chunk-3')
        await fs.close_write(handle_id)

        # Read back via handles
        info = await fs.open_read('chunked.bin')
        assert info['size'] == 23  # len('chunk-1-chunk-2-chunk-3')
        data = await fs.read_chunk(info['handle'], offset=0)
        await fs.close_read(info['handle'])

        assert data == b'chunk-1-chunk-2-chunk-3'

    @pytest.mark.asyncio
    async def test_close_all_handles_commits_by_default(self, temp_dir):
        """close_all_handles without discard commits each open write and cleans up."""
        url = f'filesystem://{temp_dir}'
        store = Store.create(url=url)
        fs = store._file_store(RequestContext.internal('test'), client_id='test-user')

        # Open a write handle and write some data
        handle_id = await fs.open_write('disconnect.bin')
        await fs.write_chunk(handle_id, b'partial-data')

        # Store-wide cleanup by connection id, with the API's default (commit)
        await store.close_all_handles(fs._ctx.conn_id)

        # Data should be committed and readable
        data = await fs.read('disconnect.bin')
        assert data == b'partial-data'

        # Write lock should be released — a new write must succeed
        handle_id2 = await fs.open_write('disconnect.bin')
        await fs.close_write(handle_id2)

    @pytest.mark.asyncio
    async def test_close_all_handles_discards_on_request_and_commits_otherwise(self, temp_dir):
        """discard=True (a node's or a client connection's end) leaves the file as it was; discard=False commits."""
        store = Store.create(url=f'filesystem://{temp_dir}')
        fs = store._file_store(RequestContext.internal('test'), client_id='test-user')
        await fs.write('kept.bin', b'the old content')

        # 1. Discarded: the old content stands, the lock and the handle are gone, no temporary is left
        handle_id = await fs.open_write('kept.bin')
        await fs.write_chunk(handle_id, b'half')
        await store.close_all_handles(fs._ctx.conn_id, discard=True)
        assert await fs.read('kept.bin') == b'the old content'
        assert not store._shared_handles and not store._shared_write_locks
        assert [e['name'] for e in (await fs.list_dir(''))['entries']] == ['kept.bin']
        assert await store._store.list_stored_files('') == await store._store.list_files('')

        # 2. Committed: the API's commit mode
        handle_id = await fs.open_write('kept.bin')
        await fs.write_chunk(handle_id, b'the new content')
        await store.close_all_handles(fs._ctx.conn_id, discard=False)
        assert await fs.read('kept.bin') == b'the new content'
        assert not store._shared_handles and not store._shared_write_locks

    @staticmethod
    def _parked(backend, name, monkeypatch):
        """Park the backend's ``name`` (an async method) until released: returns (entered, release) events."""
        entered, release = asyncio.Event(), asyncio.Event()
        original = getattr(backend, name)

        async def parked(*args, **kwargs):
            entered.set()
            await release.wait()
            return await original(*args, **kwargs)

        monkeypatch.setattr(backend, name, parked)
        return entered, release

    @pytest.mark.asyncio
    @pytest.mark.full
    async def test_a_discard_arriving_during_a_commit_waits_and_the_commit_lands_whole(self, monkeypatch):
        """The commit began first, so it wins: the teardown's discard waits for it, then finds the handle closed."""
        store = Store(MemoryStore())
        fs = store._file_store(RequestContext.internal('test'), client_id='test-user')
        await fs.write('doc.bin', b'the old content')
        handle_id = await fs.open_write('doc.bin')
        await fs.write_chunk(handle_id, b'the new content')
        entered, release = self._parked(store._store, 'close_write', monkeypatch)
        discards = []
        monkeypatch.setattr(store._store, 'discard_write', lambda *a: discards.append(a))

        closing = asyncio.ensure_future(fs.close_write(handle_id))
        await _until_entered(entered, closing)
        tearing = asyncio.ensure_future(store.close_all_handles(fs._ctx.conn_id, discard=True))
        await asyncio.sleep(0.05)
        assert not tearing.done()
        release.set()
        await closing
        await tearing

        assert discards == []
        assert await fs.read('doc.bin') == b'the new content'
        assert not store._shared_handles and not store._shared_write_locks

    @pytest.mark.asyncio
    @pytest.mark.full
    async def test_a_close_arriving_during_a_discard_is_refused_and_the_old_content_stands(self, monkeypatch):
        """The discard began first: the node's close waits for it, then is refused; nothing is committed."""
        store = Store(MemoryStore())
        fs = store._file_store(RequestContext.internal('test'), client_id='test-user')
        await fs.write('doc.bin', b'the old content')
        handle_id = await fs.open_write('doc.bin')
        await fs.write_chunk(handle_id, b'half of the n')
        entered, release = self._parked(store._store, 'discard_write', monkeypatch)

        tearing = asyncio.ensure_future(store.close_all_handles(fs._ctx.conn_id, discard=True))
        await _until_entered(entered, tearing)
        closing = asyncio.ensure_future(fs.close_write(handle_id))
        await asyncio.sleep(0.05)
        assert not closing.done()
        release.set()
        await tearing
        with pytest.raises(StorageError, match='Handle already closed'):
            await closing
        assert await fs.read('doc.bin') == b'the old content'
        assert not store._shared_handles and not store._shared_write_locks

    @pytest.mark.asyncio
    @pytest.mark.full
    async def test_a_teardown_cancelled_while_it_waits_for_a_handle_lock_still_ends_every_handle(self):
        """Cancelled while an operation holds the first handle's lock: it waits for it, ends that handle and the next, then raises the cancel; no path stays reserved."""
        store = Store(MemoryStore())
        fs = store._file_store(RequestContext.internal('test'), client_id='test-user')
        await fs.write('a.bin', b'the old a')
        await fs.write('b.bin', b'the old b')
        first = await fs.open_write('a.bin')
        await fs.write_chunk(first, b'half of the new a')
        second = await fs.open_write('b.bin')
        await fs.write_chunk(second, b'half of the new b')
        held = store._shared_handles[first].lock

        # An operation in flight on the first handle holds its lock; the teardown waits for it and is cancelled there
        await held.acquire()
        try:
            tearing = asyncio.ensure_future(store.close_all_handles(fs._ctx.conn_id, discard=True))
            await asyncio.sleep(0.05)
            assert not tearing.done()
            tearing.cancel()
            await asyncio.sleep(0.05)
            # Still waiting: nothing is torn down under an operation in flight
            assert not tearing.done()
            assert set(store._shared_handles) == {first, second}
        finally:
            held.release()

        with pytest.raises(asyncio.CancelledError):
            await tearing
        assert not store._shared_handles and not store._shared_write_locks
        assert await fs.read('a.bin') == b'the old a'
        assert await fs.read('b.bin') == b'the old b'
        reopened = await fs.open_write('a.bin')
        await fs.close_write(reopened)

    @pytest.mark.asyncio
    @pytest.mark.full
    async def test_a_commit_cancelled_mid_replace_holds_the_paths_lock_until_its_worker_ends(
        self, temp_dir, monkeypatch
    ):
        """The handler is cancelled while the replace worker runs: no other writer opens the path until it ends."""
        from ai.account.store_providers.filesystem import filesystem

        store = Store.create(url=f'filesystem://{temp_dir}')
        fs = store._file_store(RequestContext.internal('test'), client_id='test-user')
        await fs.write('doc.bin', b'the old content')
        handle_id = await fs.open_write('doc.bin')
        await fs.write_chunk(handle_id, b'the new content')

        # The replace parks on a thread event, as a slow disk would
        entered, release = threading.Event(), threading.Event()
        real = filesystem._replace_or_write_in_place

        def parked(temporary, target):
            entered.set()
            release.wait(10)
            return real(temporary, target)

        monkeypatch.setattr(filesystem, '_replace_or_write_in_place', parked)
        closing = asyncio.ensure_future(fs.close_write(handle_id))
        await asyncio.to_thread(entered.wait, 10)
        closing.cancel()
        await asyncio.sleep(0.05)

        # Cancelled, but the worker still runs: the path stays locked
        assert not closing.done()
        with pytest.raises(StorageError, match='already open for writing'):
            await fs.open_write('doc.bin')

        # The worker ends: the cancel comes through, the commit is whole, the path is free
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await closing
        assert await fs.read('doc.bin') == b'the new content'
        assert not store._shared_write_locks
        second = await fs.open_write('doc.bin')
        await fs.write_chunk(second, b'the newest')
        await fs.close_write(second)
        assert await fs.read('doc.bin') == b'the newest'

    @pytest.mark.asyncio
    async def test_write_lock_prevents_double_open(self, temp_dir):
        """Test that opening the same file for writing twice raises an error."""
        url = f'filesystem://{temp_dir}'
        store = Store.create(url=url)
        fs = store._file_store(RequestContext.internal('test'), client_id='test-user')

        handle_id = await fs.open_write('locked.bin')

        with pytest.raises(StorageError) as exc_info:
            await fs.open_write('locked.bin')
        assert 'already open for writing' in str(exc_info.value)

        # Clean up
        await fs.close_write(handle_id)

    @pytest.mark.asyncio
    async def test_delete_file_waits_for_write_fence_off_event_loop(self, temp_dir, monkeypatch):
        """delete_file must wait for a held write fence off the event loop while preserving fence ordering."""
        from ai.account.store_providers.filesystem import filesystem

        store = FilesystemStore(f'filesystem://{temp_dir}')
        await store.write_object('fenced.bin', b'initial')

        entered = threading.Event()
        release = threading.Event()
        real_replace = filesystem._replace_or_write_in_place

        def slow_replace(temporary, target, in_place=True):
            entered.set()
            release.wait(10)
            return real_replace(temporary, target, in_place)

        monkeypatch.setattr(filesystem, '_replace_or_write_in_place', slow_replace)

        write_task = asyncio.create_task(store.write_object('fenced.bin', b'in-flight'))
        await asyncio.to_thread(entered.wait, 10)

        # Start delete_file while write worker holds fence.lock; event loop must remain responsive
        delete_task = asyncio.create_task(store.delete_file('fenced.bin'))
        heartbeat = 0
        for _ in range(3):
            await asyncio.sleep(0.01)
            heartbeat += 1
        assert heartbeat == 3
        assert not delete_task.done()

        release.set()
        await asyncio.wait_for(asyncio.gather(write_task, delete_task), 5.0)
        full_path = store._get_full_path('fenced.bin')
        assert not full_path.exists()
        assert store._fence_key(full_path) not in filesystem._PATH_WRITE_FENCES

    @pytest.mark.asyncio
    async def test_delete_file_cancel_holds_lock_until_fenced_unlink_finishes(self, temp_dir, monkeypatch):
        """Cancelling delete_file mid-fence-wait must keep the OS lock held until unlink completes."""
        from ai.account.store_providers.filesystem import filesystem

        store = FilesystemStore(f'filesystem://{temp_dir}')
        await store.write_object('cancel-del.bin', b'initial')

        write_entered = threading.Event()
        unlink_entered = threading.Event()
        release = threading.Event()
        real_replace = filesystem._replace_or_write_in_place
        real_invalidate = filesystem._invalidate_path_write_fence

        def slow_first_replace(temporary, target, in_place=True):
            if not write_entered.is_set():
                write_entered.set()
                release.wait(10)
            return real_replace(temporary, target, in_place)

        def tracked_invalidate(path):
            fence = real_invalidate(path)
            unlink_entered.set()
            return fence

        monkeypatch.setattr(filesystem, '_replace_or_write_in_place', slow_first_replace)
        monkeypatch.setattr(filesystem, '_invalidate_path_write_fence', tracked_invalidate)

        write_task = asyncio.create_task(store.write_object('cancel-del.bin', b'in-flight'))
        await asyncio.to_thread(write_entered.wait, 10)

        delete_task = asyncio.create_task(store.delete_file('cancel-del.bin'))
        await asyncio.to_thread(unlink_entered.wait, 10)

        # Cancel delete_file while _fenced_unlink is waiting on fence.lock: OS lock must stay held
        delete_task.cancel()
        await asyncio.sleep(0.02)
        assert not delete_task.done()

        # A successor locked write must block until the fenced unlink finishes and releases the lock
        successor_write = asyncio.create_task(store.write_file_atomic('cancel-del.bin', 'successor'))
        await asyncio.sleep(0.02)
        assert not successor_write.done()

        release.set()
        await asyncio.wait_for(write_task, 5.0)
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(delete_task, 5.0)
        await asyncio.wait_for(successor_write, 5.0)

        assert await store.read_file('cancel-del.bin') == 'successor'
        assert store._fence_key(store._get_full_path('cancel-del.bin')) not in filesystem._PATH_WRITE_FENCES

    @pytest.mark.asyncio
    async def test_cancelled_queued_write_object_releases_fence_reference(self, temp_dir, monkeypatch):
        """Cancelling a queued write_object before worker start releases its fence ref without leaking."""
        from concurrent.futures import ThreadPoolExecutor

        from ai.account.store_providers.filesystem import filesystem

        store = FilesystemStore(f'filesystem://{temp_dir}')
        full_path = store._get_full_path('queued.bin')

        # Use a 1-worker executor so a second write_object sits queued while the single worker is busy
        pool = ThreadPoolExecutor(max_workers=1)
        loop = asyncio.get_running_loop()

        async def single_worker_to_thread(func, /, *args, **kwargs):
            return await loop.run_in_executor(pool, lambda: func(*args, **kwargs))

        monkeypatch.setattr(filesystem.asyncio, 'to_thread', single_worker_to_thread)

        worker_busy = threading.Event()
        release_worker = threading.Event()

        def occupy_worker():
            worker_busy.set()
            release_worker.wait(10)

        blocker = loop.run_in_executor(pool, occupy_worker)
        await loop.run_in_executor(None, worker_busy.wait, 10)

        try:
            queued_write = asyncio.create_task(store.write_object('queued.bin', b'never-started'))
            await asyncio.sleep(0)
            assert store._fence_key(full_path) in filesystem._PATH_WRITE_FENCES

            # Cancel while still queued: fence reference must be released immediately
            queued_write.cancel()
            with pytest.raises(asyncio.CancelledError):
                await queued_write
            assert store._fence_key(full_path) not in filesystem._PATH_WRITE_FENCES
        finally:
            release_worker.set()
            await blocker
            pool.shutdown(wait=True)

        assert not full_path.exists()

    @staticmethod
    def _hold_whole_writes(monkeypatch):
        """Hold every whole-file write before it starts; returns (entered, release) events."""
        from ai.account.store_providers.filesystem import filesystem

        entered = threading.Event()
        release = threading.Event()
        real_replace_whole = filesystem._replace_whole

        def held(*args, **kwargs):
            entered.set()
            release.wait(10)
            return real_replace_whole(*args, **kwargs)

        monkeypatch.setattr(filesystem, '_replace_whole', held)
        return entered, release

    @pytest.mark.asyncio
    async def test_a_write_fenced_out_by_a_delete_fails_instead_of_reporting_success(self, temp_dir, monkeypatch):
        """A write_object a delete_file invalidates before it commits stores nothing and raises: no false acknowledgement."""
        store = FilesystemStore(f'filesystem://{temp_dir}')
        await store.write_object('rejected.bin', b'initial')
        entered, release = self._hold_whole_writes(monkeypatch)

        write_task = asyncio.create_task(store.write_object('rejected.bin', b'in-flight'))
        await asyncio.to_thread(entered.wait, 10)
        await store.delete_file('rejected.bin')
        release.set()

        with pytest.raises(StorageError, match='superseded'):
            await asyncio.wait_for(write_task, 5.0)
        # The delete stands: the fenced-out write neither recreated the file nor left a temporary
        assert not store._get_full_path('rejected.bin').exists()
        assert [p.name for p in Path(temp_dir).rglob('.rr-create-*.new')] == []

    @pytest.mark.asyncio
    async def test_a_delete_in_another_letter_case_fences_an_in_flight_write(self, temp_dir, monkeypatch):
        """'a.json' and 'A.JSON' meet at one fence: the delete of one invalidates an in-flight write of the other."""
        from ai.account.store_providers.filesystem import filesystem

        store = FilesystemStore(f'filesystem://{temp_dir}')
        lower, upper = store._get_full_path('alias.json'), store._get_full_path('ALIAS.JSON')
        assert store._fence_key(lower) == store._fence_key(upper)
        # Both spellings exist: one file on a case-insensitive volume, two on a case-sensitive one
        await store.write_object('ALIAS.JSON', b'initial')
        await store.write_object('alias.json', b'initial')
        entered, release = self._hold_whole_writes(monkeypatch)

        write_task = asyncio.create_task(store.write_object('alias.json', b'resurrected'))
        await asyncio.to_thread(entered.wait, 10)
        assert store._fence_key(lower) in filesystem._PATH_WRITE_FENCES
        await store.delete_file('ALIAS.JSON')
        release.set()

        with pytest.raises(StorageError, match='superseded'):
            await asyncio.wait_for(write_task, 5.0)
        # The in-flight bytes never land (before, the deleted file came back holding them)
        assert not lower.exists() or lower.read_bytes() == b'initial'
        assert store._fence_key(lower) not in filesystem._PATH_WRITE_FENCES


if __name__ == '__main__':
    pytest.main([__file__, '-v'])
