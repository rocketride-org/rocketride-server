"""FilesystemStore — reads keep working when the store root or .rr-locks is read-only."""

import errno
import os
import sys

import pytest

from ai.account.store import StorageError, StorageNotFoundError
from ai.account.store_providers.filesystem import filesystem as filesystem_module
from ai.account.store_providers.filesystem.filesystem import FilesystemStore

needs_non_root = pytest.mark.skipif(os.name != 'posix' or os.geteuid() == 0, reason='root bypasses permission checks')


def _chmod_tree(root, *, dir_mode: int, file_mode: int) -> None:
    """Recursively chmod files and directories under ``root`` (bottom-up for dirs)."""
    for dirpath, _, filenames in os.walk(root):
        for name in filenames:
            os.chmod(os.path.join(dirpath, name), file_mode)
    for dirpath, _, _ in os.walk(root, topdown=False):
        os.chmod(dirpath, dir_mode)


def _restore_tree(root) -> None:
    """Restore owner write/traverse bits top-down so pytest cleanup can remove the tree."""
    for dirpath, _, filenames in os.walk(root):
        os.chmod(dirpath, 0o755)
        for name in filenames:
            os.chmod(os.path.join(dirpath, name), 0o644)


@needs_non_root
async def test_reads_succeed_on_read_only_root_and_lock_dir(tmp_path):
    """read_file, read_file_with_metadata, read_bytes and listings succeed when the root is read-only."""
    store = FilesystemStore(f'filesystem://{tmp_path}')
    store._sweeper.join(timeout=10)
    await store.write_file('orgs/local/meta.json', '{"name": "demo"}')
    # Also create .rr-locks via an atomic write so both missing-lock and read-only-lock-dir cases hold
    version = await store.write_file_atomic('orgs/local/versioned.json', '{"v": 1}')

    _chmod_tree(tmp_path, dir_mode=0o555, file_mode=0o444)
    try:
        assert await store.read_file('orgs/local/meta.json') == '{"name": "demo"}'
        content, mtime = await store.read_file_with_metadata('orgs/local/versioned.json')
        assert content == '{"v": 1}'
        assert mtime == version
        assert await store.read_bytes('orgs/local/meta.json') == b'{"name": "demo"}'
        assert sorted(await store.list_files('orgs/local')) == ['orgs/local/meta.json', 'orgs/local/versioned.json']
        with pytest.raises(StorageNotFoundError):
            await store.read_file('orgs/local/missing.json')
        with pytest.raises(StorageNotFoundError):
            await store.read_file_with_metadata('orgs/local/missing.json')
    finally:
        _restore_tree(tmp_path)


@needs_non_root
async def test_reads_do_not_create_lock_dir_on_fresh_tree(tmp_path):
    """Reading on POSIX never creates .rr-locks even when the root is read-only with no .rr-locks yet."""
    nested = tmp_path / 'a'
    nested.mkdir()
    (nested / 'doc.json').write_text('{"ok": true}', encoding='utf-8')

    store = FilesystemStore(f'filesystem://{tmp_path}')
    store._sweeper.join(timeout=10)

    _chmod_tree(tmp_path, dir_mode=0o555, file_mode=0o444)
    try:
        assert not (tmp_path / '.rr-locks').exists()
        assert await store.read_file('a/doc.json') == '{"ok": true}'
        content, version = await store.read_file_with_metadata('a/doc.json')
        assert content == '{"ok": true}'
        assert version
        assert not (tmp_path / '.rr-locks').exists()
    finally:
        _restore_tree(tmp_path)


async def test_windows_read_lock_falls_back_on_read_only_error(tmp_path, monkeypatch):
    """On Windows, a read-only lock directory (EACCES/EROFS) falls back to an unlocked read."""
    store = FilesystemStore(f'filesystem://{tmp_path}')
    store._sweeper.join(timeout=10)
    await store.write_file('doc.txt', 'hello')

    monkeypatch.setattr(sys, 'platform', 'win32')
    attempts = 0

    def deny_open(*args, **kwargs):
        nonlocal attempts
        attempts += 1
        raise PermissionError(errno.EACCES, 'Access denied')

    monkeypatch.setattr(os, 'open', deny_open)

    assert await store.read_file('doc.txt') == 'hello'
    content, version = await store.read_file_with_metadata('doc.txt')
    assert content == 'hello'
    assert version
    assert attempts == 2


async def test_windows_read_lock_opens_existing_readonly_lockfile_for_shared_locking(tmp_path, monkeypatch):
    """When .rr-locks/<hash>.lock already exists and O_RDWR is denied, open O_RDONLY to keep shared locking."""
    store = FilesystemStore(f'filesystem://{tmp_path}')
    store._sweeper.join(timeout=10)
    await store.write_file_atomic('doc.txt', 'hello')
    full_path = store._get_full_path('doc.txt')
    lock_path = store._lock_path(full_path)
    assert lock_path.exists()

    monkeypatch.setattr(sys, 'platform', 'win32')
    real_open = os.open
    opened_flags = []
    acquired = []

    def deny_rw_allow_ro(path, flags, *args, **kwargs):
        if str(path) == str(lock_path):
            opened_flags.append(flags)
            if flags & os.O_RDWR:
                raise PermissionError(errno.EACCES, 'read-only lock file')
        return real_open(path, flags, *args, **kwargs)

    # The read takes its lock in its worker thread (_run_with_open_lock -> _lock_blocking), not through _acquire_lock
    def fake_lock(lock_fd, shared=False, filename='', cancel=None):
        acquired.append((lock_fd, shared))

    def fake_unlock(_lock_fd):
        return None

    monkeypatch.setattr(os, 'open', deny_rw_allow_ro)
    monkeypatch.setattr(filesystem_module, '_lock_blocking', fake_lock)
    monkeypatch.setattr(filesystem_module, '_unlock_blocking', fake_unlock)

    assert await store.read_file('doc.txt') == 'hello'
    content, version = await store.read_file_with_metadata('doc.txt')
    assert content == 'hello'
    assert version
    assert len(acquired) == 2
    assert all(shared is True for _, shared in acquired)
    assert opened_flags.count(os.O_RDONLY) == 2

    def io_error(*args, **kwargs):
        raise OSError(errno.EIO, 'I/O error')

    monkeypatch.setattr(os, 'open', io_error)
    with pytest.raises(StorageError):
        await store.read_file('doc.txt')


@needs_non_root
async def test_unreadable_file_still_raises_storage_error(tmp_path):
    """An unreadable data file itself still fails with StorageError rather than succeeding silently."""
    store = FilesystemStore(f'filesystem://{tmp_path}')
    store._sweeper.join(timeout=10)
    await store.write_file('secret.txt', 'data')
    target = tmp_path / 'secret.txt'
    target.chmod(0o000)
    try:
        with pytest.raises(StorageError):
            await store.read_file('secret.txt')
        with pytest.raises(StorageError):
            await store.read_file_with_metadata('secret.txt')
    finally:
        target.chmod(0o644)
