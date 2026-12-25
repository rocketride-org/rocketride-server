"""
Unit tests for FileStore interface.

Tests cover:
- Generic file operations (read, write, delete, list_dir, mkdir, stat)
- Path validation and traversal prevention
- Directory listing with file/dir type detection
- Handle-based I/O (open/close/read/write handles)
- User isolation between different client_ids
"""

import pytest
import tempfile
import shutil
from pathlib import Path

from ai.account.store import Store, StorageError, StorageNotFoundError
from ai.account.file_store import FileStore, DIR_MARKER
from ai.account.models import RequestContext
from ai.account.store_providers.filesystem import FilesystemStore


# ============================================================================
# Fixtures
# ============================================================================


@pytest.fixture
def temp_dir():
    """Create temporary directory for tests."""
    temp_path = tempfile.mkdtemp()
    yield temp_path
    shutil.rmtree(temp_path, ignore_errors=True)


@pytest.fixture
def istore(temp_dir):
    """Create filesystem IStore backend."""
    url = f'filesystem://{temp_dir}'
    return FilesystemStore(url)


@pytest.fixture
def store(istore):
    """Create a Store wrapper (owner of the shared registries)."""
    return Store(istore)


@pytest.fixture
def fs(store):
    """Create a FileStore for test-user-1.

    Internal identity: these suites pin the I/O and path semantics that
    predate authorization; the permission matrix lives in test_store_auth.py.
    """
    return FileStore(store, 'test-user-1', RequestContext.internal('test'))


@pytest.fixture
def fs2(store):
    """Create a FileStore for test-user-2 (isolation tests)."""
    return FileStore(store, 'test-user-2', RequestContext.internal('test'))


# ============================================================================
# FileStore Construction
# ============================================================================


class TestFileStoreInit:
    """Test FileStore initialization."""

    def test_requires_client_id(self, store):
        """FileStore requires a non-empty client_id."""
        with pytest.raises(ValueError, match='client_id is required'):
            FileStore(store, '', RequestContext.internal('test'))

    def test_creates_with_valid_client_id(self, store):
        """FileStore creates successfully with a valid client_id."""
        fs = FileStore(store, 'user-123', RequestContext.internal('test'))
        assert fs._client_id == 'user-123'

    def test_rejects_client_id_with_slash(self, store):
        """client_id with path separators is rejected."""
        with pytest.raises(ValueError, match='path separators'):
            FileStore(store, 'user/evil', RequestContext.internal('test'))

    def test_rejects_client_id_dotdot(self, store):
        """client_id of '..' is rejected."""
        with pytest.raises(ValueError, match=r'\.\.'):
            FileStore(store, '..', RequestContext.internal('test'))

    def test_requires_request_context(self, store):
        """Omitting or mistyping the ctx is a TypeError — never an
        unauthorized-by-accident store.
        """
        with pytest.raises(TypeError):
            FileStore(store, 'user-123')  # auth deliberately omitted
        with pytest.raises(TypeError, match='RequestContext'):
            FileStore(store, 'user-123', 'not-an-auth')


# ============================================================================
# Store.get_file_store Factory
# ============================================================================


class TestFileStoreFactory:
    """Test Store.file_store() factory method."""

    def test_returns_file_store(self, store):
        """file_store returns a FileStore instance."""
        fs = store._file_store(RequestContext.internal('test'), client_id='user-123')
        assert isinstance(fs, FileStore)

    def test_instances_are_not_cached(self, store):
        """Identity is bound per instance, so instances are never cached —
        two calls yield two wrappers over the SAME shared registries.
        """
        fs1 = store._file_store(RequestContext.internal('test'), client_id='user-123')
        fs2 = store._file_store(RequestContext.internal('test'), client_id='user-123')
        assert fs1 is not fs2
        assert fs1._handles is fs2._handles
        assert fs1._write_locks is fs2._write_locks

    def test_different_client_ids_share_registries(self, store):
        """Different users' instances still coordinate on one registry."""
        fs1 = store._file_store(RequestContext.internal('test'), client_id='user-1')
        fs2 = store._file_store(RequestContext.internal('test'), client_id='user-2')
        assert fs1 is not fs2
        assert fs1._write_locks is fs2._write_locks


# ============================================================================
# Path Validation
# ============================================================================


class TestPathValidation:
    """Test path validation and normalization."""

    def test_rejects_traversal(self):
        """Paths with .. are rejected."""
        with pytest.raises(ValueError, match='Path traversal'):
            FileStore._validate_path('../escape')

    def test_rejects_embedded_traversal(self):
        """Paths with embedded .. are rejected."""
        with pytest.raises(ValueError, match='Path traversal'):
            FileStore._validate_path('a/../../escape')

    def test_strips_leading_slash(self):
        """Leading slashes are stripped."""
        assert FileStore._validate_path('/foo/bar') == 'foo/bar'

    def test_normalizes_backslash(self):
        """Backslashes are converted to forward slashes."""
        assert FileStore._validate_path('foo\\bar') == 'foo/bar'

    def test_empty_path(self):
        """Empty path normalizes to empty string."""
        assert FileStore._validate_path('') == ''

    def test_normal_path(self):
        """Normal paths pass through unchanged."""
        assert FileStore._validate_path('data/input.csv') == 'data/input.csv'

    def test_rejects_glob_chars(self):
        """Paths with glob/wildcard characters are rejected."""
        with pytest.raises(ValueError, match='invalid characters'):
            FileStore._validate_path('data/file*.txt')

    def test_rejects_question_mark(self):
        """Paths with ? are rejected."""
        with pytest.raises(ValueError, match='invalid characters'):
            FileStore._validate_path('data/file?.txt')

    def test_rejects_angle_brackets(self):
        """Paths with < or > are rejected."""
        with pytest.raises(ValueError, match='invalid characters'):
            FileStore._validate_path('data/<bad>.txt')


# ============================================================================
# Generic File Operations
# ============================================================================


class TestReadWrite:
    """Test read and write operations."""

    @pytest.mark.asyncio
    async def test_write_and_read(self, fs):
        """Write then read returns the same content."""
        await fs.write('test.txt', b'Hello, World!')
        data = await fs.read('test.txt')
        assert data == b'Hello, World!'

    @pytest.mark.asyncio
    async def test_write_creates_nested_dirs(self, fs):
        """Writing to a nested path creates intermediate directories."""
        await fs.write('a/b/c/deep.txt', b'deep content')
        data = await fs.read('a/b/c/deep.txt')
        assert data == b'deep content'

    @pytest.mark.asyncio
    async def test_overwrite(self, fs):
        """Overwriting a file replaces its content."""
        await fs.write('file.txt', b'v1')
        await fs.write('file.txt', b'v2')
        data = await fs.read('file.txt')
        assert data == b'v2'

    @pytest.mark.asyncio
    async def test_read_nonexistent(self, fs):
        """Reading a nonexistent file raises StorageError."""
        with pytest.raises(StorageError):
            await fs.read('does-not-exist.txt')


class TestCreateJson:
    """create_json: a JSON document created only when no file is at the path, by the backend's atomic create."""

    @pytest.mark.asyncio
    async def test_the_first_create_stores_and_a_later_one_leaves_it(self, fs):
        """The first call creates the document; a later one is told a file is there and changes nothing."""
        assert await fs.create_json('owner/id.json', {'id': 'first'}) is True
        assert await fs.create_json('owner/id.json', {'id': 'second'}) is False
        assert await fs.get_json('owner/id.json') == {'id': 'first'}

    @pytest.mark.asyncio
    async def test_a_file_put_there_before_is_left_as_it_is(self, fs):
        """A document put_json wrote is a file there: the create refuses to replace it."""
        await fs.put_json('owner/id.json', {'id': 'put'})
        assert await fs.create_json('owner/id.json', {'id': 'created'}) is False
        assert await fs.get_json('owner/id.json') == {'id': 'put'}

    @pytest.mark.asyncio
    async def test_each_account_creates_its_own(self, fs, fs2):
        """One path in two accounts' trees is two files: each account's first create stores its own."""
        assert await fs.create_json('id.json', {'id': 'one'}) is True
        assert await fs2.create_json('id.json', {'id': 'two'}) is True
        assert (await fs.get_json('id.json'), await fs2.get_json('id.json')) == ({'id': 'one'}, {'id': 'two'})

    @pytest.mark.asyncio
    async def test_a_value_that_cannot_be_stored_or_a_path_open_for_writing_is_refused(self, fs):
        """The same refusals put_json makes: an unserialisable value, a path a handle holds open for writing."""
        # 1. A value JSON cannot hold
        with pytest.raises(StorageError, match='not JSON-serialisable'):
            await fs.create_json('bad.json', {'n': float('nan')})

        # 2. A path open for writing, until its handle closes
        handle = await fs.open_write('open.json')
        with pytest.raises(StorageError, match='already open for writing'):
            await fs.create_json('open.json', {'id': 'x'})
        await fs.close_write(handle)


class TestDelete:
    """Test delete operations."""

    @pytest.mark.asyncio
    async def test_delete_file(self, fs):
        """Delete removes the file."""
        await fs.write('to-delete.txt', b'temp')
        await fs.delete('to-delete.txt')

        with pytest.raises(StorageError):
            await fs.read('to-delete.txt')

    @pytest.mark.asyncio
    async def test_delete_nonexistent(self, fs):
        """Deleting a nonexistent file raises StorageError."""
        with pytest.raises(StorageError):
            await fs.delete('ghost.txt')


# ============================================================================
# Directory Operations
# ============================================================================


class TestListDir:
    """Test list_dir operation."""

    @pytest.mark.asyncio
    async def test_list_files_only(self, fs):
        """list_dir shows files in the directory."""
        await fs.write('root1.txt', b'a')
        await fs.write('root2.txt', b'b')

        result = await fs.list_dir('')
        assert result['count'] == 2
        names = {e['name'] for e in result['entries']}
        assert names == {'root1.txt', 'root2.txt'}
        assert all(e['type'] == 'file' for e in result['entries'])

    @pytest.mark.asyncio
    async def test_list_files_have_size_and_modified(self, fs):
        """list_dir returns size and modified timestamps for file entries."""
        await fs.write('timestamped.txt', b'data')

        result = await fs.list_dir('')
        file_entry = next(e for e in result['entries'] if e['name'] == 'timestamped.txt')
        assert file_entry['size'] == 4
        assert isinstance(file_entry['modified'], float)

    @pytest.mark.asyncio
    async def test_list_mixed(self, fs):
        """list_dir shows both files and directories."""
        await fs.write('file.txt', b'a')
        await fs.write('subdir/nested.txt', b'b')

        result = await fs.list_dir('')
        entries = {e['name']: e['type'] for e in result['entries']}
        assert entries == {'file.txt': 'file', 'subdir': 'dir'}

    @pytest.mark.asyncio
    async def test_list_dirs_no_size_or_modified(self, fs):
        """list_dir does not include size or modified for directory entries."""
        await fs.write('subdir/nested.txt', b'a')

        result = await fs.list_dir('')
        dir_entry = next(e for e in result['entries'] if e['type'] == 'dir')
        assert 'size' not in dir_entry
        assert 'modified' not in dir_entry

    @pytest.mark.asyncio
    async def test_list_empty(self, fs):
        """list_dir on empty/nonexistent dir returns empty entries."""
        result = await fs.list_dir('empty')
        assert result['count'] == 0
        assert result['entries'] == []

    @pytest.mark.asyncio
    async def test_list_nested(self, fs):
        """list_dir shows only immediate children, not grandchildren."""
        await fs.write('parent/child1.txt', b'a')
        await fs.write('parent/child2.txt', b'b')
        await fs.write('parent/grandchild/deep.txt', b'c')

        result = await fs.list_dir('parent')
        entries = {e['name']: e['type'] for e in result['entries']}
        assert entries == {'child1.txt': 'file', 'child2.txt': 'file', 'grandchild': 'dir'}

    @pytest.mark.asyncio
    async def test_list_filters_dirmarker(self, fs):
        """list_dir filters out .dirmarker sentinel files."""
        await fs.mkdir('mydir')
        result = await fs.list_dir('mydir')

        names = {e['name'] for e in result['entries']}
        assert DIR_MARKER not in names


class TestMkdir:
    """Test mkdir operation."""

    @pytest.mark.asyncio
    async def test_mkdir_creates_directory(self, fs):
        """Mkdir creates a directory that shows up in stat."""
        await fs.mkdir('newdir')
        result = await fs.stat('newdir')

        assert result['exists'] is True
        assert result['type'] == 'dir'

    @pytest.mark.asyncio
    async def test_mkdir_nested(self, fs):
        """Mkdir creates nested directory."""
        await fs.mkdir('a/b/c')
        result = await fs.stat('a/b/c')
        assert result['exists'] is True


class TestStat:
    """Test stat operation."""

    @pytest.mark.asyncio
    async def test_stat_file(self, fs):
        """Stat returns file metadata with size and modified timestamp."""
        await fs.write('hello.txt', b'world')
        result = await fs.stat('hello.txt')

        assert result['exists'] is True
        assert result['type'] == 'file'
        assert result['size'] == 5
        assert isinstance(result['modified'], float)

    @pytest.mark.asyncio
    async def test_stat_dir(self, fs):
        """Stat returns directory metadata."""
        await fs.write('mydir/file.txt', b'content')
        result = await fs.stat('mydir')

        assert result['exists'] is True
        assert result['type'] == 'dir'

    @pytest.mark.asyncio
    async def test_stat_nonexistent(self, fs):
        """Stat returns exists=False for missing paths."""
        result = await fs.stat('nope')

        assert result['exists'] is False


# ============================================================================
# User Isolation
# ============================================================================


class TestUserIsolation:
    """Test that different client_ids are isolated."""

    @pytest.mark.asyncio
    async def test_files_isolated(self, fs, fs2):
        """Files written by one user are not visible to another."""
        await fs.write('secret.txt', b'user1 data')

        with pytest.raises(StorageError):
            await fs2.read('secret.txt')

    @pytest.mark.asyncio
    async def test_list_isolated(self, fs, fs2):
        """list_dir only shows files for the scoped user."""
        await fs.write('file1.txt', b'a')
        await fs2.write('file2.txt', b'b')

        result1 = await fs.list_dir('')
        result2 = await fs2.list_dir('')

        names1 = {e['name'] for e in result1['entries']}
        names2 = {e['name'] for e in result2['entries']}

        assert 'file1.txt' in names1
        assert 'file2.txt' not in names1
        assert 'file2.txt' in names2
        assert 'file1.txt' not in names2


# ============================================================================
# Handle-Based I/O
# ============================================================================


class TestHandleIO:
    """Test handle-based read and write operations."""

    @pytest.mark.asyncio
    async def test_write_chunks_and_read(self, fs):
        """Write multiple chunks via handle, then read back."""
        handle_id = await fs.open_write('chunked.bin')
        await fs.write_chunk(handle_id, b'part-1-')
        await fs.write_chunk(handle_id, b'part-2-')
        await fs.write_chunk(handle_id, b'part-3')
        await fs.close_write(handle_id)

        data = await fs.read('chunked.bin')
        assert data == b'part-1-part-2-part-3'

    @pytest.mark.asyncio
    async def test_read_chunks(self, fs):
        """Read a file in chunks via handle with explicit offsets."""
        await fs.write('big.bin', b'A' * 100)

        info = await fs.open_read('big.bin')
        assert info['size'] == 100

        chunk = await fs.read_chunk(info['handle'], offset=0, length=40)
        assert len(chunk) == 40

        chunk2 = await fs.read_chunk(info['handle'], offset=40, length=40)
        assert len(chunk2) == 40

        chunk3 = await fs.read_chunk(info['handle'], offset=80, length=40)
        assert len(chunk3) == 20  # Only 20 bytes left

        chunk4 = await fs.read_chunk(info['handle'], offset=100)
        assert chunk4 == b''  # EOF

        await fs.close_read(info['handle'])

    @pytest.mark.asyncio
    async def test_write_lock(self, fs, store):
        """Cannot open the same file for writing twice — even from another
        connection's view (the lock registry is store-wide).
        """
        other = FileStore(store, 'test-user-1', RequestContext.internal('conn2'))
        handle_id = await fs.open_write('locked.bin')

        with pytest.raises(StorageError, match='already open for writing'):
            await other.open_write('locked.bin')

        await fs.close_write(handle_id)

        # After close, can open again
        handle_id2 = await other.open_write('locked.bin')
        await other.close_write(handle_id2)

    @pytest.mark.asyncio
    async def test_close_all_handles(self, fs):
        """close_all_handles() commits this connection's data and releases locks."""
        handle_id = await fs.open_write('orphan.bin')
        await fs.write_chunk(handle_id, b'orphan-data')

        await fs.close_all_handles()

        # Data should be committed
        data = await fs.read('orphan.bin')
        assert data == b'orphan-data'

        # Lock should be released
        handle_id2 = await fs.open_write('orphan.bin')
        await fs.close_write(handle_id2)

    @staticmethod
    def _fails_halfway(istore, monkeypatch):
        """Make the backend's next chunk write store half of its bytes and then fail, as a full disk does."""
        writing = istore.write_chunk

        async def half_then_fails(path, context, data):
            await writing(path, context, data[: len(data) // 2])
            raise StorageError('No space left on device')

        monkeypatch.setattr(istore, 'write_chunk', half_then_fails)

    @pytest.mark.asyncio
    async def test_a_write_that_fails_partway_leaves_the_old_content(self, fs, istore, store, monkeypatch):
        """write() raising partway saves none of it: the file keeps its old bytes, and no temporary is left."""
        await fs.write('doc.bin', b'the old content')
        stored = await istore.list_stored_files('')
        self._fails_halfway(istore, monkeypatch)

        with pytest.raises(StorageError, match='No space left'):
            await fs.write('doc.bin', b'the new content, never finished')

        assert await fs.read('doc.bin') == b'the old content'
        assert await istore.list_stored_files('') == stored
        assert not store._shared_handles and not store._shared_write_locks

    @pytest.mark.asyncio
    async def test_a_write_of_a_new_file_that_fails_partway_creates_nothing(self, fs, istore, store, monkeypatch):
        """write() raising partway on a path with no file leaves no file there, partial or empty."""
        self._fails_halfway(istore, monkeypatch)

        with pytest.raises(StorageError, match='No space left'):
            await fs.write('new.bin', b'the new content, never finished')

        assert (await fs.stat('new.bin'))['exists'] is False
        assert await istore.list_stored_files('') == []
        assert not store._shared_handles and not store._shared_write_locks

    @pytest.mark.asyncio
    async def test_close_write_after_failed_chunk_discards_and_keeps_old_content(self, fs, istore, store, monkeypatch):
        """close_write() after a failed write_chunk discards instead of committing, and rejects further chunks."""
        await fs.write('doc.bin', b'the old content')
        stored = await istore.list_stored_files('')
        self._fails_halfway(istore, monkeypatch)

        handle_id = await fs.open_write('doc.bin')
        with pytest.raises(StorageError, match='No space left'):
            await fs.write_chunk(handle_id, b'the new content, never finished')

        with pytest.raises(StorageError, match='already failed'):
            await fs.write_chunk(handle_id, b'more bytes')

        with pytest.raises(StorageError, match='discarded without committing'):
            await fs.close_write(handle_id)

        assert await fs.read('doc.bin') == b'the old content'
        assert await istore.list_stored_files('') == stored
        assert not store._shared_handles and not store._shared_write_locks

    @pytest.mark.asyncio
    async def test_close_write_after_failed_chunk_on_new_file_creates_nothing(self, fs, istore, store, monkeypatch):
        """close_write() after a failed write_chunk on a new file discards and leaves no file or temporary."""
        self._fails_halfway(istore, monkeypatch)

        handle_id = await fs.open_write('new.bin')
        with pytest.raises(StorageError, match='No space left'):
            await fs.write_chunk(handle_id, b'partial new content')

        with pytest.raises(StorageError, match='discarded without committing'):
            await fs.close_write(handle_id)

        assert (await fs.stat('new.bin'))['exists'] is False
        assert await istore.list_stored_files('') == []
        assert not store._shared_handles and not store._shared_write_locks

    @pytest.mark.asyncio
    async def test_close_write_after_failed_chunk_releases_handle_if_discard_fails(
        self, fs, istore, store, monkeypatch
    ):
        """If discard_write also fails after a failed write_chunk, the handle and lock are still released."""
        await fs.write('doc.bin', b'the old content')
        self._fails_halfway(istore, monkeypatch)
        discarding = istore.discard_write

        async def discard_then_fails(path, context):
            await discarding(path, context)
            raise StorageError('Failed to flush temporary on close')

        monkeypatch.setattr(istore, 'discard_write', discard_then_fails)

        handle_id = await fs.open_write('doc.bin')
        with pytest.raises(StorageError, match='No space left'):
            await fs.write_chunk(handle_id, b'partial')

        with pytest.raises(StorageError, match='discard also failed'):
            await fs.close_write(handle_id)

        assert await fs.read('doc.bin') == b'the old content'
        assert not store._shared_handles and not store._shared_write_locks

    @pytest.mark.asyncio
    async def test_close_all_handles_after_failed_chunk_discards(self, fs, istore, store, monkeypatch):
        """Commit-mode teardown (close_all_handles) still discards a handle whose write_chunk failed."""
        await fs.write('doc.bin', b'the old content')
        stored = await istore.list_stored_files('')
        self._fails_halfway(istore, monkeypatch)

        handle_id = await fs.open_write('doc.bin')
        with pytest.raises(StorageError, match='No space left'):
            await fs.write_chunk(handle_id, b'partial')

        await fs.close_all_handles()

        assert await fs.read('doc.bin') == b'the old content'
        assert await istore.list_stored_files('') == stored
        assert not store._shared_handles and not store._shared_write_locks

    @pytest.mark.asyncio
    async def test_invalid_handle(self, fs):
        """Operations on invalid handles raise StorageError."""
        with pytest.raises(StorageError, match='Invalid handle'):
            await fs.write_chunk('nonexistent-handle', b'data')

        with pytest.raises(StorageError, match='Invalid handle'):
            await fs.read_chunk('nonexistent-handle', offset=0)

    @pytest.mark.asyncio
    async def test_wrong_mode(self, fs):
        """Using a read handle for writing (or vice versa) raises StorageError."""
        await fs.write('mode-test.bin', b'data')
        info = await fs.open_read('mode-test.bin')

        with pytest.raises(StorageError, match='Wrong handle mode'):
            await fs.write_chunk(info['handle'], b'nope')

        await fs.close_read(info['handle'])


# ============================================================================
# Safety guards: empty-path rmdir, destination checks, subtree locks, handle cap
# ============================================================================


class TestRmdirGuards:
    """rmdir must refuse empty/root paths and open-handle subtrees."""

    @pytest.mark.asyncio
    async def test_rmdir_empty_path_rejected(self, fs):
        """rmdir('') must not wipe the account store."""
        await fs.write('survivor.txt', b'stay')
        with pytest.raises(StorageError, match='non-empty path'):
            await fs.rmdir('', recursive=True)
        # Survivor still there
        assert await fs.read('survivor.txt') == b'stay'

    @pytest.mark.asyncio
    async def test_rmdir_slash_path_rejected(self, fs):
        """rmdir('/') normalises to empty — also rejected."""
        await fs.write('survivor.txt', b'stay')
        with pytest.raises(StorageError, match='non-empty path'):
            await fs.rmdir('/', recursive=True)
        assert await fs.read('survivor.txt') == b'stay'

    @pytest.mark.asyncio
    async def test_rmdir_never_deletes_a_sibling_sharing_its_name_prefix(self, fs, istore, monkeypatch):
        """An object store lists 'kb/' by the raw prefix 'kb' (normpath drops the '/'): 'kbx/' must survive."""
        await fs.write('kb/a.txt', b'gone')
        await fs.write('kbx/b.txt', b'stay')
        listed = istore.list_files

        async def by_raw_prefix(prefix=''):
            return [f for f in await listed('') if f.startswith(prefix.rstrip('/'))]

        monkeypatch.setattr(istore, 'list_files', by_raw_prefix)
        await fs.rmdir('kb', recursive=True)
        assert await fs.read('kbx/b.txt') == b'stay'
        with pytest.raises(StorageNotFoundError):
            await fs.read('kb/a.txt')

    @pytest.mark.asyncio
    async def test_list_dir_never_lists_a_sibling_sharing_its_name_prefix(self, fs, istore, monkeypatch):
        """An object store lists 'kb/' by the raw prefix 'kb': 'kbx/' is not one of its entries."""
        await fs.write('kb/a.txt', b'mine')
        await fs.write('kbx/b.txt', b'other')
        listed = istore.list_files

        async def by_raw_prefix(prefix=''):
            return [f for f in await listed('') if f.startswith(prefix.rstrip('/'))]

        monkeypatch.setattr(istore, 'list_files', by_raw_prefix)
        names = [entry['name'] for entry in (await fs.list_dir('kb'))['entries']]
        assert names == ['a.txt']

    @pytest.mark.asyncio
    async def test_rmdir_refuses_when_writer_open(self, fs):
        """Open writer under the prefix must block rmdir."""
        handle_id = await fs.open_write('project/data.bin')
        try:
            with pytest.raises(StorageError, match='open for writing'):
                await fs.rmdir('project', recursive=True)
        finally:
            await fs.close_write(handle_id)

    @pytest.mark.asyncio
    async def test_rmdir_refuses_when_reader_open(self, fs):
        """Open reader under the prefix must block rmdir."""
        await fs.write('project/data.bin', b'x')
        info = await fs.open_read('project/data.bin')
        try:
            with pytest.raises(StorageError, match='handle open under'):
                await fs.rmdir('project', recursive=True)
        finally:
            await fs.close_read(info['handle'])


class TestCrashLeftTemporaries:
    """A temporary the filesystem store's write left behind goes with its folder on a delete or a move."""

    @staticmethod
    def _leave_temporary(fs, temp_dir, folder):
        """Put a crash-left write temporary into a folder, beside the folder's file; returns its disk path."""
        disk = Path(temp_dir) / fs._full_path(folder)
        temporary = disk / '.rr-create-k3j9x2a1.new'
        temporary.write_bytes(b'half a catalog')
        return temporary

    @pytest.mark.asyncio
    async def test_rmdir_deletes_a_temporary_a_crash_left(self, fs, istore, temp_dir):
        """The folder's listing hides the temporary; the delete still takes it."""
        await fs.write('runs/catalog.json', b'{}')
        temporary = self._leave_temporary(fs, temp_dir, 'runs')
        assert await istore.list_files(fs._full_path('runs') + '/') == [fs._full_path('runs/catalog.json')]

        await fs.rmdir('runs', recursive=True)

        assert not temporary.exists()
        assert await istore.list_stored_files(fs._full_path('runs') + '/') == []

    @pytest.mark.asyncio
    async def test_a_directory_rename_moves_a_temporary_a_crash_left(self, fs, istore, temp_dir):
        """Nothing of the store stays under the old name."""
        await fs.write('old_dir/catalog.json', b'{}')
        temporary = self._leave_temporary(fs, temp_dir, 'old_dir')

        await fs.rename('old_dir', 'new_dir')

        assert not temporary.exists()
        assert await istore.list_stored_files(fs._full_path('old_dir') + '/') == []
        assert await fs.read('new_dir/catalog.json') == b'{}'

    @pytest.mark.asyncio
    async def test_a_users_file_that_shares_the_prefix_is_listed(self, fs, istore):
        """Only the store's own temporaries are hidden: '.rr-create-' then '.new'."""
        await fs.write('notes/.rr-create-checklist.md', b'mine')
        await fs.write('notes/.rr-create-.new', b'mine too')
        listed = await istore.list_files(fs._full_path('notes') + '/')
        assert sorted(name.rsplit('/', 1)[-1] for name in listed) == ['.rr-create-.new', '.rr-create-checklist.md']


class TestRenameGuards:
    """rename must refuse destination collisions and open-handle subtrees."""

    @pytest.mark.asyncio
    async def test_rename_refuses_existing_file_destination(self, fs):
        """Refuse to clobber an existing file without overwrite=True."""
        await fs.write('src.bin', b'source')
        await fs.write('dest.bin', b'destination')

        with pytest.raises(StorageError, match='Destination already exists'):
            await fs.rename('src.bin', 'dest.bin')

        # Both preserved
        assert await fs.read('src.bin') == b'source'
        assert await fs.read('dest.bin') == b'destination'

    @pytest.mark.asyncio
    async def test_rename_overwrite_replaces_destination(self, fs):
        """rename(..., overwrite=True) replaces the destination file."""
        await fs.write('src.bin', b'source')
        await fs.write('dest.bin', b'destination')

        await fs.rename('src.bin', 'dest.bin', overwrite=True)

        # Source is gone, destination has source's content
        with pytest.raises(StorageError):
            await fs.read('src.bin')
        assert await fs.read('dest.bin') == b'source'

    @pytest.mark.asyncio
    async def test_rename_refuses_existing_dir_destination(self, fs):
        """Refuse to merge into an existing directory without overwrite."""
        await fs.write('src_dir/a.bin', b'a')
        await fs.write('src_dir/b.bin', b'b')
        await fs.write('dest_dir/existing.bin', b'existing')

        with pytest.raises(StorageError, match='Destination already exists'):
            await fs.rename('src_dir', 'dest_dir')

        assert await fs.read('dest_dir/existing.bin') == b'existing'

    @pytest.mark.asyncio
    async def test_rename_file_refuses_when_source_open(self, fs):
        """Refuse rename if the source file is open for writing."""
        handle_id = await fs.open_write('src.bin')
        try:
            with pytest.raises(StorageError, match='open for writing'):
                await fs.rename('src.bin', 'dest.bin')
        finally:
            await fs.close_write(handle_id)

    @pytest.mark.asyncio
    async def test_rename_file_refuses_when_destination_locked(self, fs):
        """Refuse rename if the destination file is open for writing."""
        await fs.write('src.bin', b'source')
        handle_id = await fs.open_write('dest.bin')
        try:
            with pytest.raises(StorageError, match='open for writing'):
                await fs.rename('src.bin', 'dest.bin', overwrite=True)
        finally:
            await fs.close_write(handle_id)

    @pytest.mark.asyncio
    async def test_rename_dir_refuses_when_subtree_writer_open(self, fs):
        """Directory rename refuses if any file under the source prefix is open."""
        await fs.write('src_dir/a.bin', b'a')
        handle_id = await fs.open_write('src_dir/b.bin')
        try:
            with pytest.raises(StorageError, match='open for writing'):
                await fs.rename('src_dir', 'dest_dir')
        finally:
            await fs.close_write(handle_id)


class TestHandleCap:
    """open_read/open_write must refuse beyond MAX_HANDLES_PER_CONNECTION."""

    @pytest.mark.asyncio
    async def test_write_handle_cap_enforced(self, fs):
        """Opening beyond the cap on an owned connection raises StorageError."""
        from ai.account.file_store import MAX_HANDLES_PER_CONNECTION

        handles = []
        for i in range(MAX_HANDLES_PER_CONNECTION):
            handles.append(await fs.open_write(f'file-{i}.bin'))

        with pytest.raises(StorageError, match='Too many open handles'):
            await fs.open_write('overflow.bin')

        # Cleanup
        for h in handles:
            await fs.close_write(h)

    @pytest.mark.asyncio
    async def test_handle_cap_not_enforced_for_unowned_context(self, store):
        """A ctx without a conn_id ('' = unowned) bypasses the cap."""
        from ai.account.file_store import MAX_HANDLES_PER_CONNECTION

        # RequestContext with no account is unauthenticated for user auth —
        # use an internal identity with an empty conn_id instead.
        ctx = RequestContext.internal('cap')
        ctx.conn_id = ''
        unowned = FileStore(store, 'test-user-1', ctx)
        handles = []
        for i in range(MAX_HANDLES_PER_CONNECTION + 2):
            handles.append(await unowned.open_write(f'nocap-{i}.bin'))
        for h in handles:
            await unowned.close_write(h)


class TestPathValidationColon:
    """Windows drive-letter syntax must be rejected by _validate_path."""

    def test_rejects_colon_in_segment(self, fs):
        """A path segment containing ':' (e.g. Windows 'C:') must be rejected."""
        with pytest.raises(ValueError, match='invalid characters'):
            fs._validate_path('C:/foo/bar')

    def test_rejects_backslash_colon_combo(self, fs):
        """Windows-style 'C:\\foo' converts to 'C:/foo' and is rejected."""
        with pytest.raises(ValueError, match='invalid characters'):
            fs._validate_path('C:\\foo\\bar')
