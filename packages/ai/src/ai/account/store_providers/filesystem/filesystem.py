"""Filesystem storage implementation."""

import aiofiles
import aiofiles.os
import asyncio
import contextlib
import contextvars
import errno
import hashlib
import os
import re
import shutil
import stat
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path, PureWindowsPath
from typing import Any, Callable, Optional
import fnmatch
from ...store import (
    PROBE_TIMEOUT_SECONDS,
    IStore,
    StorageError,
    StorageNotFoundError,
    StoreUnavailable,
    VersionMismatchError,
    call_within,
    fold_path,
    run_to_end,
    store_display_name,
    store_display_url,
)

# Import platform-specific locking
if sys.platform == 'win32':
    import ctypes
    import msvcrt
    from ctypes import wintypes
else:
    import fcntl  # type: ignore # Unix-only, not available on Windows

# The name a create-once write's temporary file starts with: short and fixed, so the temporary name fits the
# filesystem's filename limit whatever the target's own name is
_CREATE_PREFIX = '.rr-create-'

# ... and ends with: the pair names ONLY this store's own temporaries, never a user's file that happens to share the prefix
_CREATE_SUFFIX = '.new'

#: The name a temporary takes when it is KEPT (an in-place copy failed partway, so it holds the only whole copy of
#: the new content, ``_KeptTemporary``). Still a temporary to the listings (same prefix and suffix), but the
#: start-up sweep never removes it. ``tempfile.mkstemp``'s random part has no ``-``, so a fresh temporary's name
#: never starts with this.
_KEPT_PREFIX = _CREATE_PREFIX + 'kept-'

#: How old (by modification time) a temporary must be before the start-up sweep removes it: far longer than any
#: write takes, and a write handle's temporary is touched by every chunk, so only a write a crash abandoned is this old.
_STALE_TEMPORARY_SECONDS = 60 * 60

#: How long the first resolve of the root waits for the construction-time look at it (``_witness_root``) before
#: going on without it: that look is one ``stat`` of the root, so only a mount that does not answer takes this long.
_ROOT_WITNESS_WAIT_SECONDS = 5.0

_UNEXPANDED_ENV_RE = re.compile(r'\$\{[^}]+\}|%[^%]+%')

#: The folder, directly under the store's root, holding the lock file of every path a locked operation names
#: (``FilesystemStore._lock_path``). It is outside every user, team and org tree, so no client path resolves into
#: it: a lock file is never listed, never blocks a directory delete, never moves with a rename, and cannot be read
#: or deleted through the file API.
_LOCK_DIR = '.rr-locks'

# Bounded lock-stripe count under ``_LOCK_DIR``: mapping every store path onto a
# fixed pool of lock files prevents unbounded inode/directory growth across file
# deletions while preserving cross-process mutual exclusion without ever
# unlinking an active lock file under a waiter.
_LOCK_STRIPES = 128


def _read_umask() -> int:
    """The process's umask, read once at import (os.umask can only be read by setting it)."""
    current = os.umask(0)
    os.umask(current)
    return current


#: The mode a file created with a plain ``open(path, 'wb')`` gets here (0o666
#: less the umask). ``tempfile.mkstemp`` creates 0o600, so a file that takes
#: its name by rename is given this mode first: a reader under another uid
#: sharing the volume (a sidecar, a backup) keeps reading it.
_NEW_FILE_MODE = 0o666 & ~_read_umask()

#: How many times a replace refused by a reader that holds the target open
#: (Windows: PermissionError) is tried again, and how long apart, before the
#: write goes in place instead.
_REPLACE_RETRIES = 20
_REPLACE_RETRY_SECONDS = 0.025

#: Whether a refused replace can be a reader's hold on the target, which the
#: in-place copy gets past: Windows only. Elsewhere a rename is not refused by a
#: reader, so a refusal (a sticky directory over another user's file) is the
#: write's failure, and the target keeps its old content.
_A_READER_REFUSES_A_REPLACE = os.name == 'nt'

#: The Windows refusals of a removal that pass on their own (``WinError``): access denied (5) for an entry another
#: delete of the same tree is removing (delete pending), a sharing violation (32) while a scanner holds it open,
#: and a folder not empty (145) while a file in it is still pending. ``delete_tree`` tries such an entry again,
#: ``_DELETE_RETRIES`` times ``_DELETE_RETRY_SECONDS`` apart, and an entry gone meanwhile counts as removed
_PASSING_DELETE_REFUSALS = frozenset({5, 32, 145})
_DELETE_RETRIES = 20
_DELETE_RETRY_SECONDS = 0.025


def _anchor_root(raw: str, path=os.path, getcwd: Callable[[], str] = os.getcwd) -> str:
    """Anchor a relative store root to the current directory now, without resolving it or collapsing ``..``.

    A Windows drive-relative root (``C:store``) names the current directory of its own drive, which
    ``os.path.join`` with the process's current directory keeps unanchored when that directory is on
    another drive; the drive's current directory is taken here, at construction, so a later change of
    that drive's directory cannot move the root before it is first resolved.

    Args:
        raw: The path after ``filesystem://``.
        path: The path module (``os.path``; ``ntpath`` in tests).
        getcwd: The process's current directory.

    Returns:
        str: The root, absolute (``..`` kept for the later symlink-aware resolve).
    """
    if path.isabs(raw):
        return raw
    drive, rest = path.splitdrive(raw)
    if drive:
        # abspath of a bare drive is that drive's current directory (GetFullPathName)
        return path.join(path.abspath(drive), rest)
    return path.join(getcwd(), raw)


def _is_temporary(path: Path) -> bool:
    """
    Whether a name is one of this store's own temporary files (a write in flight, or left by a crash).

    ``list_files`` and ``list_entries`` never show one; ``list_stored_files``
    does, so a whole-folder delete or move takes it with the folder.
    """
    name = path.name
    return (
        name.startswith(_CREATE_PREFIX)
        and name.endswith(_CREATE_SUFFIX)
        and len(name) > len(_CREATE_PREFIX) + len(_CREATE_SUFFIX)
    )


def _is_kept(name: str) -> bool:
    """Whether a temporary's name marks it kept: the whole new content of a write whose in-place copy failed."""
    return name.startswith(_KEPT_PREFIX)


def _keep_temporary(temporary: str) -> str:
    """
    Give a temporary its kept name (``_KEPT_PREFIX``), so the start-up sweep spares it.

    Args:
        temporary: The temporary that holds the whole new content of a write that failed.

    Returns:
        The path that now holds it: the kept name, or the temporary's own name when the rename failed (the content
        is not lost either way, but a temporary left under its own name is removed by a later start-up sweep once
        it is ``_STALE_TEMPORARY_SECONDS`` old).
    """
    folder, name = os.path.split(temporary)
    kept = os.path.join(folder, _KEPT_PREFIX + name[len(_CREATE_PREFIX) :])
    try:
        os.rename(temporary, kept)
    except OSError:
        return temporary
    return kept


def _is_link_or_junction(path: str) -> bool:
    """
    Whether a folder entry is a link the start-up sweep must not descend: a symlink, or on Windows any reparse point.

    ``os.walk(followlinks=False)`` stops at a symlink, but before Python 3.12 it descends a Windows directory
    junction, which can name a folder anywhere. The reparse-point attribute covers junctions and every other
    Windows link. An entry that cannot be examined is treated as a link (not descended).

    Args:
        path: The entry's path.

    Returns:
        True when the sweep must not descend it.
    """
    try:
        if os.path.islink(path):
            return True
        attributes = getattr(os.stat(path, follow_symlinks=False), 'st_file_attributes', 0)
    except OSError:
        return True
    return bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _is_within(folder: str, real_root: str) -> bool:
    """Whether a folder, its links resolved, is the root (already resolved) or under it."""
    try:
        real = os.path.realpath(folder)
        return os.path.normcase(os.path.commonpath([real_root, real])) == os.path.normcase(real_root)
    except (OSError, ValueError):
        # Another drive, or a path that cannot be resolved: not provably inside
        return False


# Context flag allowing the server boot path (_require_store) to defer launching
# FilesystemStore's background temporary sweep until after Uvicorn binds its sockets,
# avoiding GIL contention during startup without changing Store.instance()'s signature.
_DEFER_SWEEP: contextvars.ContextVar[bool] = contextvars.ContextVar('fs_store_defer_sweep', default=False)


@contextlib.contextmanager
def defer_startup_sweep():
    """Defer FilesystemStore's start-up sweep thread until ``start_sweep()`` is called."""
    token = _DEFER_SWEEP.set(True)
    try:
        yield
    finally:
        _DEFER_SWEEP.reset(token)


def _sweep_stale_temporaries(root: Path) -> int:
    """
    Remove the temporaries a crash left under the store's root: the start-up sweep, run once on a worker thread.

    Every ``.rr-create-*.new`` file whose modification time is ``_STALE_TEMPORARY_SECONDS`` old or more is removed,
    with one warning naming it (relative to the root). A kept temporary (``_is_kept``) is never removed: it holds
    the only whole copy of a write's new content. The lock folder (``_LOCK_DIR``) is not walked. A file that cannot
    be removed is logged and left; nothing here raises.

    The sweep stays inside the root's own tree: it walks with ``os.scandir`` and never descends a symlink or a
    Windows junction (``entry.is_symlink``, ``entry.is_junction`` / ``_is_link_or_junction``), and before removing
    a temporary it checks that the temporary's folder, its links resolved, is under the root (``_is_within``).

    Args:
        root: The store's root (its canonical spelling).

    Returns:
        How many temporaries were removed.
    """
    from rocketlib import warning

    removed = 0
    try:
        cutoff = time.time() - _STALE_TEMPORARY_SECONDS
        top = str(root)
        real_root = os.path.realpath(top)
        is_windows = os.name == 'nt'
        min_tmp_len = len(_CREATE_PREFIX) + len(_CREATE_SUFFIX)
        stack = [top]
        while stack:
            folder = stack.pop()
            inside = None
            try:
                with os.scandir(folder) as it:
                    for entry in it:
                        name = entry.name
                        try:
                            if entry.is_symlink() or (is_windows and getattr(entry, 'is_junction', lambda: False)()):
                                continue
                            is_dir = entry.is_dir(follow_symlinks=False)
                        except OSError:
                            continue
                        if is_dir:
                            # The lock folder holds only lock files; on Windows reparse points must not be descended
                            if folder == top and name == _LOCK_DIR:
                                continue
                            if is_windows and _is_link_or_junction(entry.path):
                                continue
                            stack.append(entry.path)
                            continue
                        if (
                            not name.startswith(_CREATE_PREFIX)
                            or not name.endswith(_CREATE_SUFFIX)
                            or len(name) <= min_tmp_len
                            or name.startswith(_KEPT_PREFIX)
                        ):
                            continue
                        path = entry.path
                        relative = Path(path).relative_to(root).as_posix()
                        try:
                            if entry.stat(follow_symlinks=False).st_mtime > cutoff:
                                continue
                            # Checked once per folder, and only when it holds a stale temporary
                            if inside is None:
                                inside = _is_within(folder, real_root)
                            if not inside:
                                continue
                            os.unlink(path)
                        except FileNotFoundError:
                            # Finished or removed meanwhile: nothing to sweep
                            continue
                        except OSError as e:
                            warning(f'FilesystemStore: could not remove the stale temporary {relative}: {e}')
                            continue
                        removed += 1
                        warning(
                            f'FilesystemStore: removed the stale temporary {relative} (a write a crash left unfinished)'
                        )
            except OSError:
                continue
    except Exception as e:
        warning(f'FilesystemStore: the sweep of stale temporaries under {root} stopped: {e}')
    return removed


if sys.platform == 'win32':
    # The Windows calls the store's own readers and its replace need (one place, Windows only)
    _kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _kernel32.CreateFileW.argtypes = (
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    )
    _kernel32.CreateFileW.restype = wintypes.HANDLE
    _kernel32.SetFileInformationByHandle.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    _kernel32.SetFileInformationByHandle.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _kernel32.CloseHandle.restype = wintypes.BOOL

    _GENERIC_READ = 0x80000000
    _DELETE = 0x00010000
    _FILE_SHARE_READ_WRITE_DELETE = 0x1 | 0x2 | 0x4
    _OPEN_EXISTING = 3
    _FILE_ATTRIBUTE_NORMAL = 0x80
    _INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
    _FILE_RENAME_INFO_EX = 22
    _FILE_RENAME_FLAG_REPLACE_IF_EXISTS = 0x1
    _FILE_RENAME_FLAG_POSIX_SEMANTICS = 0x2

    def _create_file_sharing_all(path: str, access: int) -> int:
        """
        Open an existing file with ``CreateFileW``, sharing read, write AND delete with every other handle.

        Args:
            path: The file's path.
            access: The access wanted (``_GENERIC_READ``, ``_DELETE``).

        Returns:
            The Win32 handle (the caller closes it).

        Raises:
            OSError: The open failed (the subclass Windows' error maps to: FileNotFoundError, PermissionError, ...).
        """
        handle = _kernel32.CreateFileW(
            path, access, _FILE_SHARE_READ_WRITE_DELETE, None, _OPEN_EXISTING, _FILE_ATTRIBUTE_NORMAL, None
        )
        if handle is None or handle == _INVALID_HANDLE_VALUE:
            code = ctypes.get_last_error()
            raise OSError(None, ctypes.FormatError(code).strip(), path, code)
        return handle

    def _open_sharing_delete(path, flags: int) -> int:
        """
        The opener of the store's own readers (``open``'s ``opener``): a read-only descriptor that shares delete.

        A handle Python's ``open`` makes shares read and write but not delete, so while it is open Windows refuses
        every rename over the file. One that shares delete lets the store's replace through
        (``_replace_past_readers_sharing_delete``): the reader keeps reading the old file whole, and the name
        holds the new one.

        Args:
            path: The file's path.
            flags: The ``os.open`` flags ``open`` asks for; only a read is served.

        Returns:
            A C runtime file descriptor over the handle (closing it closes the handle).

        Raises:
            ValueError: The open asked to write.
            OSError: The open failed.
        """
        if flags & (os.O_WRONLY | os.O_RDWR):
            raise ValueError('the shared opener serves reads only')
        handle = _create_file_sharing_all(os.fspath(path), _GENERIC_READ)
        try:
            # The handle is not inheritable (CreateFileW without security attributes), so neither is the descriptor
            return msvcrt.open_osfhandle(handle, os.O_RDONLY)
        except BaseException:
            _kernel32.CloseHandle(handle)
            raise

    _READ_OPENER = _open_sharing_delete
else:
    _READ_OPENER = None


def _open_shared(path: Path, mode: str = 'rb', encoding: Optional[str] = None):
    """
    Open a file for one of the store's own reads: on Windows, sharing read, write and delete; elsewhere a plain open.

    THE reader open of this store (``read_file``, ``read_file_with_metadata``, ``read_bytes``, ``open_read``). On
    Windows the handle shares delete (``_open_sharing_delete``), so a replace of the file while the store itself
    reads it succeeds in one step instead of waiting out the retries and copying in place. A reader outside the
    store (a plain ``open``) still holds the file the old way.

    Args:
        path: The file's path.
        mode: A read mode (``'rb'``, ``'r'``).
        encoding: The text encoding, for a text mode.

    Returns:
        The ``aiofiles`` open: awaited, or used as an async context manager.
    """
    return aiofiles.open(path, mode, encoding=encoding, opener=_READ_OPENER)


def _replace_past_readers_sharing_delete(temporary: str, target: Path) -> bool:
    """
    Windows: give the temporary the target's name with a POSIX-semantics rename, past readers that share delete.

    ``os.replace`` (``MoveFileExW``) is refused while ANY handle holds the target, even one that shares delete. A
    rename with ``FILE_RENAME_FLAG_POSIX_SEMANTICS`` is not, when every handle on the target shares delete (the
    store's own readers, ``_open_shared``): those readers keep the old file, and the name holds the new one. It is
    refused by a handle that does not share delete, and unsupported on some volumes (FAT, some network shares) and
    on Windows before 10 1709; then this answers False and the caller goes on as before.

    The name is passed as Windows holds it, in UTF-16 code units: a character outside the Basic Multilingual Plane
    (an emoji) is two units, so the buffer and ``FileNameLength`` (in bytes) are sized from the UTF-16-LE encoding,
    never from the count of Python characters. Any failure here (an open refused, a name that does not encode, a
    ``ctypes`` error) answers False, so the caller's retries and in-place copy run as they did before this rename
    existed: this step can only make a write succeed sooner, never make one fail.

    Args:
        temporary: The finished temporary beside the target.
        target: The file it replaces.

    Returns:
        True when the temporary took the target's name; False when it did not (always False off Windows).
    """
    if sys.platform != 'win32':
        return False
    try:
        handle = _create_file_sharing_all(temporary, _DELETE)
    except Exception:
        return False
    try:
        # The target's name in UTF-16 code units, as the call reads it; a lone surrogate (a name Windows allows but
        # that is not valid Unicode) passes through as the unit it is
        encoded = str(target).encode('utf-16-le', 'surrogatepass')

        class _RenameInfo(ctypes.Structure):
            """``FILE_RENAME_INFO`` with room for the target's name and its terminating null."""

            _fields_ = [
                ('Flags', wintypes.DWORD),
                ('RootDirectory', wintypes.HANDLE),
                ('FileNameLength', wintypes.DWORD),
                ('FileName', wintypes.WCHAR * (len(encoded) // 2 + 1)),
            ]

        # The structure starts zeroed, so the unit after the name is its terminating null
        info = _RenameInfo(_FILE_RENAME_FLAG_REPLACE_IF_EXISTS | _FILE_RENAME_FLAG_POSIX_SEMANTICS, None, len(encoded))
        ctypes.memmove(ctypes.addressof(info) + _RenameInfo.FileName.offset, encoded, len(encoded))
        return bool(
            _kernel32.SetFileInformationByHandle(handle, _FILE_RENAME_INFO_EX, ctypes.byref(info), ctypes.sizeof(info))
        )
    except Exception:
        # Whatever went wrong, the target is as it was: the caller goes on as before
        return False
    finally:
        _kernel32.CloseHandle(handle)


def _mkdir_under_root(root: Path, directory: Path) -> None:
    """Create missing subdirectories below ``root`` without ever creating ``root`` itself."""
    if directory == root:
        return
    rel = directory.relative_to(root)
    if directory.is_dir():
        return
    current = root
    for part in rel.parts:
        current = current / part
        current.mkdir(exist_ok=True)


def _write_in_place(target: Path, data: bytes, *, root: Path) -> None:
    """Open the target for writing (truncating it) and write the whole content: one blocking unit, for a worker thread."""
    _mkdir_under_root(root, target.parent)
    with open(target, 'wb') as f:
        f.write(data)


def _replace_or_write_in_place(temporary: str, target: Path, in_place: bool = True) -> bool:
    """
    Give a finished temporary the target's name, or past a reader that holds the target open, copy it in place.

    ``in_place`` False (a conditional write, ``write_object_if_version``) never
    copies in place: a copy truncates the target first, so a failure during it
    leaves the file short, and a copy that completes writes a time of its own.
    When the reader still holds the target after the retries, the call fails
    and the target is exactly as it was (the temporary is left for the caller
    to remove).

    THE replace rule of this store (``write_object`` and a write handle's
    ``close_write`` both end here): ``os.replace``, one step, so a reader sees
    the old file or the whole new one. On Windows a replace is refused
    (PermissionError) while a reader holds the target open (a catalog being
    read as the run ends). Each refusal first tries a POSIX-semantics rename
    (``_replace_past_readers_sharing_delete``), which succeeds when every
    reader shares delete, as the store's own readers do (``_open_shared``).
    Past a reader that does not, it is tried again ``_REPLACE_RETRIES`` times,
    ``_REPLACE_RETRY_SECONDS`` apart, and then the temporary's bytes are
    written into the target in place, which a reader does not block: the
    write is never lost to a reader. One blocking unit, for a worker thread.

    The in-place write is the one way a write here can leave the file other
    than old or new: it truncates the target first, as develop's writes
    always did, so a failure during that copy (a full disk) can leave the file
    short. The temporary then stays beside it under its kept name
    (``_keep_temporary``, which the start-up sweep spares), holding the whole
    new content, and its path is in the error and a warning: that write is
    recoverable. POSIX never takes this path (a rename is not refused by a
    reader): a refused rename there is raised, and the target is left as it was.

    Args:
        temporary: The temporary file beside the target, holding the whole new content.
        target: The file it replaces.

    Returns:
        True when the temporary took the target's name (it is gone); False when
        its bytes were written in place (the temporary is still there, for the
        caller to remove).

    Raises:
        _KeptTemporary: The in-place write failed partway; the temporary is kept, named in the message.
        OSError: If the replace fails other than by a reader's hold (on POSIX, any refusal).
    """
    for attempt in range(_REPLACE_RETRIES + 1):
        try:
            os.replace(temporary, str(target))
            return True
        except PermissionError:
            # Not a reader's hold off Windows: copying in place would truncate a file this write may not replace
            if not _A_READER_REFUSES_A_REPLACE:
                raise
            # Windows: a reader holds the target open. When every reader shares delete (the store's own), a
            # POSIX-semantics rename gets past them in one step
            if _replace_past_readers_sharing_delete(temporary, target):
                return True
            # Past a reader that does not, wait for it briefly; past that, write in place (a reader does not
            # block that), as write_bytes always has
            if attempt < _REPLACE_RETRIES:
                time.sleep(_REPLACE_RETRY_SECONDS)
    if not in_place:
        # A conditional write is whole or nothing: the target was never touched
        raise StorageError(
            f'{target.name} was not written: a reader held it open past every attempt to replace it whole. '
            f'The file is unchanged'
        )
    try:
        with open(temporary, 'rb') as source, open(target, 'wb') as destination:
            shutil.copyfileobj(source, destination)
    except OSError as e:
        # The target may now be short: the temporary, the whole new content, stays under its kept name (which the
        # start-up sweep spares) and is named
        from rocketlib import warning

        kept_at = _keep_temporary(temporary)
        kept = f'the write in place of {target} failed partway ({e}); the whole new content is kept at {kept_at}'
        warning(f'FilesystemStore: {kept}')
        raise _KeptTemporary(kept) from e
    return False


class _KeptTemporary(StorageError):
    """An in-place write failed partway; the temporary holding the whole new content is kept (its path is in the message)."""


#: How far a conditional write moves a file's modification time past the one it replaced, at least: a file's
#: version here is its modification time, which the clock can leave unchanged across two quick writes (one tick of
#: a coarse filesystem clock), and a version that does not change cannot refuse the writer that held the old one.
#: One microsecond is more than the 100 ns a Windows timestamp resolves and the ~240 ns a float ``st_mtime`` resolves
#: today, so the version string differs too.
_VERSION_STEP_NS = 1_000

#: The steps a conditional write tries, in turn, to set a modification time that moved: a volume that keeps coarse
#: times (10 ms, 1 s, 2 s: FAT/exFAT, ext3, some network shares and container mounts) truncates the smaller ones
#: back onto the old version, so a larger step is tried until the time read back has moved.
_VERSION_STEPS_NS = (_VERSION_STEP_NS, 1_000_000, 10_000_000, 100_000_000, 1_000_000_000, 2_000_000_000)


def _version_moved(before_ns: int, after_ns: int) -> bool:
    """Whether a modification time moved far enough past the one replaced to be another version (string included)."""
    return after_ns - before_ns >= _VERSION_STEP_NS


def _move_version_past(path: str, before_ns: int) -> bool:
    """
    Set the file's modification time to the first step past ``before_ns`` that the volume keeps (read back).

    Returns:
        True when the time read back moved past ``before_ns`` (``_version_moved``); False when no step did.
    """
    stat = os.stat(path)
    for step in _VERSION_STEPS_NS:
        os.utime(path, ns=(stat.st_atime_ns, max(stat.st_mtime_ns, before_ns + step)))
        if _version_moved(before_ns, os.stat(path).st_mtime_ns):
            return True
    return False


def _carry_over_mode_and_owner(temporary: str, replaced: os.stat_result) -> None:
    """
    POSIX: give the temporary the replaced file's permission bits, and its owner and group where this process may.

    A write in place keeps the file's mode, owner and group; a replace puts a new file in its place, so they are
    copied onto it first. Giving a file to another owner needs privilege: a refused ``chown`` leaves the temporary
    owned by this process (the store's own files already are). Hard links to the replaced file cannot carry over:
    they keep naming the old content.

    Args:
        temporary: The finished temporary, before it takes the name.
        replaced: The status of the file it replaces.
    """
    try:
        os.chown(temporary, replaced.st_uid, replaced.st_gid)
    except OSError:
        pass
    # After chown, which can clear the set-id bits
    os.chmod(temporary, stat.S_IMODE(replaced.st_mode))


def _replace_whole(
    target: Path,
    data: bytes,
    prepare: Optional[Callable[[str], None]] = None,
    in_place: bool = True,
    keep_mode: bool = False,
    commit_lock: Optional[threading.Lock] = None,
    should_commit: Optional[Callable[[], bool]] = None,
    *,
    root: Path,
) -> None:
    """
    Store ``data`` as the whole file: written to a temporary beside the target, which then takes its name.

    THE whole-object write of this store (``write_object``, ``write_object_if_version``, ``write_file``,
    ``write_file_atomic``): one blocking unit, for a worker thread. A reader sees the old file or the whole new one
    (``_replace_or_write_in_place`` says when a Windows reader's hold makes it an in-place write instead, unless
    ``in_place`` is False). The target is a resolved path (``FilesystemStore._get_full_path``), so a symlink in the
    store is written through: the file it names is replaced and the link stays.

    ``keep_mode`` is for the text writes (``write_file``, ``write_file_atomic``), which once opened the file and
    wrote it in place: on POSIX the replaced file's mode, and its owner where this process may set it, carry over
    to the new file (``_carry_over_mode_and_owner``), as they did. Hard links cannot: a replace gives the name a
    new file, and another link keeps the old content.

    Args:
        target: The file to replace.
        data: Its whole new content.
        prepare: Called with the finished temporary before it takes the target's name; what it raises stops the
            write, and the target is left as it was.
        in_place: False for a conditional write: never an in-place copy past a reader's hold; the write fails
            instead and the target is left as it was.
        keep_mode: True to keep the replaced file's mode and owner (POSIX).

    Raises:
        _KeptTemporary: The in-place write failed partway; the temporary is kept, named in the message.
        OSError: If the write or the replace fails.
        _CommitRejected: ``should_commit`` said no under ``commit_lock``; the target is left as it was.
    """
    replaced = None
    if keep_mode and os.name != 'nt':
        try:
            replaced = os.stat(target)
        except FileNotFoundError:
            pass
    _mkdir_under_root(root, target.parent)
    descriptor, temporary = tempfile.mkstemp(dir=str(target.parent), prefix=_CREATE_PREFIX, suffix=_CREATE_SUFFIX)
    try:
        with os.fdopen(descriptor, 'wb') as f:
            f.write(data)
        if os.name != 'nt':
            if replaced is not None:
                _carry_over_mode_and_owner(temporary, replaced)
            else:
                os.chmod(temporary, _NEW_FILE_MODE)
        if prepare is not None:
            prepare(temporary)
        if commit_lock is not None:
            with commit_lock:
                if should_commit is not None and not should_commit():
                    # Fenced out by a later write or a delete of this path: nothing was stored, so the
                    # caller is told so (a silent return acknowledged a write whose bytes never landed)
                    raise _CommitRejected('superseded by a later write or delete of the same path; not stored')
                if _replace_or_write_in_place(temporary, target, in_place):
                    temporary = None
        elif _replace_or_write_in_place(temporary, target, in_place):
            temporary = None
    except _KeptTemporary:
        # Named in the error: it holds the whole new content, so it is not removed
        temporary = None
        raise
    finally:
        if temporary is not None:
            _remove_temporary(temporary)


class _CommitRejected(OSError):
    """A fenced whole-file write that a later write or delete of its path invalidated before it committed."""


# Per-path write serialization & stale-write fence for ``write_object``.
# When a caller cancels ``write_object`` mid-flight (e.g., a bounded handoff
# timeout), ``asyncio.to_thread`` cannot stop the worker thread; fencing the
# final replace step with a per-path lock and monotonic generation guarantees
# the cancelled worker can never overwrite a successor's write or resurrect a
# deleted file. The table is keyed by the store path folded to one spelling
# (``FilesystemStore._fence_key``, the fold ``_lock_path`` uses), so 'a.json'
# and 'A.JSON' on a case-insensitive volume meet at one fence.
class _PathWriteFence:
    __slots__ = ('lock', 'gen', 'active')

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.gen = 0
        self.active = 0


_PATH_WRITE_FENCES: dict[str, _PathWriteFence] = {}
_PATH_WRITE_FENCES_LOCK = threading.Lock()


def _enter_path_write_fence(target: str) -> tuple[_PathWriteFence, int]:
    """Claim a new write generation for ``target`` and increment its active refcount."""
    with _PATH_WRITE_FENCES_LOCK:
        fence = _PATH_WRITE_FENCES.get(target)
        if fence is None:
            fence = _PathWriteFence()
            _PATH_WRITE_FENCES[target] = fence
        fence.gen += 1
        fence.active += 1
        return fence, fence.gen


def _exit_path_write_fence(target: str, fence: _PathWriteFence) -> None:
    """Release an active write reference, pruning the table entry once idle."""
    with _PATH_WRITE_FENCES_LOCK:
        fence.active -= 1
        if fence.active <= 0 and _PATH_WRITE_FENCES.get(target) is fence:
            _PATH_WRITE_FENCES.pop(target, None)


def _invalidate_path_write_fence(target: str) -> Optional[_PathWriteFence]:
    """Bump any active write fence for ``target`` so older workers cannot commit over a delete/mutation."""
    with _PATH_WRITE_FENCES_LOCK:
        fence = _PATH_WRITE_FENCES.get(target)
        if fence is not None:
            fence.gen += 1
        return fence


def _replace_at_new_version(
    target: Path,
    data: bytes,
    filename: str,
    before_ns: Optional[int],
    in_place: bool = False,
    keep_mode: bool = False,
    *,
    root: Path,
) -> str:
    """
    Replace the file whole with ``data`` at a version that moved past the replaced one: the versioned write's last step.

    THE versioned whole-file write of this store (``write_object_if_version``, ``write_file_atomic``), called with
    the path's exclusive lock held: one blocking unit, for a worker thread. The bytes go through ``_replace_whole``.
    The new content's modification time is set on the temporary BEFORE it takes the name, to the first step past
    the replaced time that the volume keeps (``_move_version_past``); when no step moves it, the write stops and
    the file is left as it was. After the write the time is read again: a volume that did not keep it through the
    rename, or an in-place copy (which writes a time of its own), is moved past the replaced version there.

    ``in_place`` False (``write_object_if_version``): the file is replaced in one step or not at all, never
    truncated; past a Windows reader that holds the file beyond the retries the write fails and the file is as it
    was. ``in_place`` True (``write_file_atomic``, which always wrote in place before it replaced): past such a
    reader the content is copied in place, as ``write_object`` does, and the version still moves past the replaced
    one; a copy that fails partway keeps the temporary (``_KeptTemporary``).

    Args:
        target: The file to replace.
        data: Its whole new content.
        filename: The caller's name for the file, for the messages.
        before_ns: The replaced file's modification time in nanoseconds, or None when there was no file (any time
            is then a new version).
        in_place: True to copy in place past a Windows reader's hold rather than fail.
        keep_mode: Passed to ``_replace_whole``: keep the replaced file's mode and owner (POSIX).

    Returns:
        The new version (the file's modification time, as ``str(st_mtime)``).

    Raises:
        StorageError: The write failed; the message says when the new content landed nonetheless.
        OSError: If the write or the replace fails.
    """

    def moved_on(temporary: str) -> None:
        """Give the new content a modification time the volume keeps past the replaced one."""
        if before_ns is not None and not _move_version_past(temporary, before_ns):
            raise StorageError(
                f'{filename} was not written: this volume keeps no modification time past the '
                f'current one, so the new content could not take a new version. The file is unchanged'
            )

    # Whole or nothing unless the caller allows the in-place copy past a reader's hold
    _replace_whole(target, data, prepare=moved_on, in_place=in_place, keep_mode=keep_mode, root=root)

    # The version moved (a rename keeps the temporary's time); a volume that did not keep it, or an in-place copy
    # that wrote a time no later than the replaced one, is moved on here, or the call fails naming what the file
    # now holds
    after = target.stat()
    if before_ns is not None and not _version_moved(before_ns, after.st_mtime_ns):
        try:
            moved = _move_version_past(str(target), before_ns)
        except OSError:
            moved = False
        if not moved:
            raise StorageError(
                f'{filename} holds the new content, but its version could not be moved past the one '
                f'it replaced: a writer holding that version can still replace it'
            )
        after = target.stat()
    return str(after.st_mtime)


#: How long a lock is waited for before the call fails, and how often it is tried meanwhile
_LOCK_WAIT_SECONDS = 10.0
_LOCK_RETRY_SECONDS = 0.05
# macOS has EDEADLK without the EDEADLOCK alias; Windows and Linux share the same number for both
_LOCK_TIMEOUT_ERRNO = getattr(errno, 'EDEADLOCK', errno.EDEADLK)

if sys.platform == 'win32':

    class _Overlapped(ctypes.Structure):
        """``OVERLAPPED``: here only the offset of the byte a lock covers (zero)."""

        _fields_ = (
            ('Internal', ctypes.c_void_p),
            ('InternalHigh', ctypes.c_void_p),
            ('Offset', wintypes.DWORD),
            ('OffsetHigh', wintypes.DWORD),
            ('hEvent', wintypes.HANDLE),
        )

    _kernel32.LockFileEx.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_Overlapped),
    )
    _kernel32.LockFileEx.restype = wintypes.BOOL
    _kernel32.UnlockFileEx.argtypes = (
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.POINTER(_Overlapped),
    )
    _kernel32.UnlockFileEx.restype = wintypes.BOOL

    # The two lock calls, bound once: the lock does not depend on what the replace's calls are set to
    _lock_file_ex = _kernel32.LockFileEx
    _unlock_file_ex = _kernel32.UnlockFileEx

    _LOCKFILE_FAIL_IMMEDIATELY = 0x1
    _LOCKFILE_EXCLUSIVE_LOCK = 0x2
    _ERROR_LOCK_VIOLATION = 33
    _ERROR_NOT_LOCKED = 158


def _raise_lock_timeout(shared: bool, filename: str) -> None:
    """Log a warning (when ``filename`` is given) and raise the lock-timeout ``OSError``."""
    kind = 'shared' if shared else 'exclusive'
    msg = f'the {kind} lock was not granted in {_LOCK_WAIT_SECONDS:g} seconds: another holder kept it'
    if filename:
        from rocketlib import warning

        warning(f'FilesystemStore: {filename}: {msg}')
    raise OSError(_LOCK_TIMEOUT_ERRNO, msg) from None


def _lock_blocking(
    lock_fd: int,
    shared: bool,
    filename: str = '',
    cancel: Optional[threading.Event] = None,
) -> None:
    """
    Take a file's lock (``FilesystemStore._acquire_lock``'s rule), blocking: for a worker thread.

    A shared lock is held by any number of readers at once; an exclusive lock is held alone. On every
    platform the lock is polled non-blocking until it is granted, ``cancel`` is set, or
    ``_LOCK_WAIT_SECONDS`` have passed (``fcntl.flock`` with ``LOCK_NB`` on POSIX; ``LockFileEx`` on
    byte 0 on Windows). Returns cleanly without raising or warning if ``cancel`` is set first.

    Raises:
        OSError: When the lock was not granted in time (``_LOCK_TIMEOUT_ERRNO``), or the call failed.
    """
    deadline = time.monotonic() + _LOCK_WAIT_SECONDS
    if sys.platform != 'win32':
        op = (fcntl.LOCK_SH if shared else fcntl.LOCK_EX) | fcntl.LOCK_NB
        while cancel is None or not cancel.is_set():
            try:
                fcntl.flock(lock_fd, op)
                return
            except OSError as e:
                if e.errno not in (errno.EAGAIN, errno.EWOULDBLOCK, errno.EINTR):
                    raise
                if cancel is not None and cancel.is_set():
                    return
                if time.monotonic() >= deadline:
                    _raise_lock_timeout(shared, filename)
                if e.errno != errno.EINTR:
                    if cancel is not None:
                        cancel.wait(_LOCK_RETRY_SECONDS)
                    else:
                        time.sleep(_LOCK_RETRY_SECONDS)
        return

    handle = msvcrt.get_osfhandle(lock_fd)
    flags = _LOCKFILE_FAIL_IMMEDIATELY | (0 if shared else _LOCKFILE_EXCLUSIVE_LOCK)
    while cancel is None or not cancel.is_set():
        if _lock_file_ex(handle, flags, 0, 1, 0, ctypes.byref(_Overlapped())):
            return
        error = ctypes.get_last_error()
        if error != _ERROR_LOCK_VIOLATION:
            raise ctypes.WinError(error)
        if cancel is not None and cancel.is_set():
            return
        if time.monotonic() >= deadline:
            _raise_lock_timeout(shared, filename)
        if cancel is not None:
            cancel.wait(_LOCK_RETRY_SECONDS)
        else:
            time.sleep(_LOCK_RETRY_SECONDS)


def _unlock_blocking(lock_fd: int) -> None:
    """
    Release a file's lock taken by ``_lock_blocking``: for a worker thread.

    A lock that was never taken is no error, so a release in a ``finally`` does not hide why the lock failed.
    """
    if sys.platform != 'win32':
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        return

    if _unlock_file_ex(msvcrt.get_osfhandle(lock_fd), 0, 1, 0, ctypes.byref(_Overlapped())):
        return
    error = ctypes.get_last_error()
    if error != _ERROR_NOT_LOCKED:
        raise ctypes.WinError(error)


def _remove_temporary(temporary: str) -> None:
    """Remove one of this store's temporary files; one already gone is no error."""
    try:
        os.unlink(temporary)
    except FileNotFoundError:
        pass


def _os_path(path: Path) -> Path:
    r"""Canonical spelling of a RESOLVED absolute path (Windows: ``\\?\``).

    Windows MAX_PATH (260 chars) fails deep store trees with a misleading
    ENOENT — deployment content mirrors real workspace depth (org guid +
    .deployments + app id + version + source/<workspace tree>), which
    crossed the ceiling on a real deploy. The extended-length prefix lifts
    the limit to ~32K and is equally valid for SHORT paths, so the store
    adopts it as the ONE canonical internal spelling: the root is prefixed
    once at init, every joined child inherits it, and OS calls and path
    comparisons alike see a single consistent form. Elsewhere: unchanged.

    Only RESOLVED paths may be prefixed — ``\\?\`` disables Win32
    normalization, so separators and dot segments must already be clean.
    """
    if os.name != 'nt':
        return path
    text = str(path)
    if text.startswith('\\\\?\\'):
        return path
    if text.startswith('\\\\'):
        return Path('\\\\?\\UNC\\' + text[2:])
    return Path('\\\\?\\' + text)


def _in_ntfs_deleted_space(path: Path) -> bool:
    r"""Whether ``path`` names NTFS's hidden home for deleted items still held open (``<volume>\$Extend\$Deleted``)."""
    parts = PureWindowsPath(str(path)).parts
    return len(parts) > 2 and parts[1].lower() == '$extend' and parts[2].lower() == '$deleted'


def _resolve_root(raw: Path) -> Path:
    r"""
    Resolve the store root to its canonical spelling (``_os_path``), never to where NTFS parks a deleted folder.

    Windows deletes with POSIX semantics: a folder removed while a handle on it is open is moved to
    ``\$Extend\$Deleted\<id>`` until the handle closes. ``resolve()`` opens the path and reads its final name from
    the handle, so a resolve that races the delete (the start-up sweep resolves the root on its own thread) returns
    that hidden path. A root cached there would call a file put in its place "missing", not "not a directory", and
    would never see the folder again if it came back. The root's name is gone by then, so its parent is resolved
    instead and the name kept as given.
    """
    resolved = raw.resolve()
    if _in_ntfs_deleted_space(resolved) and raw.parent != raw:
        resolved = _resolve_root(raw.parent) / raw.name
    return _os_path(resolved)


def _run_with_lock(lock_path: Path, shared: bool, fn, filename: str = ''):
    """Acquire ``lock_path``, run ``fn()``, and release/close in one blocking unit.

    Keeping acquire, I/O, and release on the same worker thread prevents
    ThreadPoolExecutor starvation deadlocks when concurrent tasks share a
    lock stripe. The wait is bounded (``_lock_blocking``: ``_LOCK_WAIT_SECONDS``);
    ``filename`` is named in the timeout warning.
    """
    lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
    return _run_with_open_lock(lock_fd, shared, fn, filename)


def _run_with_open_lock(lock_fd: int, shared: bool, fn, filename: str = ''):
    """``_run_with_lock`` for a lock file the caller already opened (``_try_open_read_lock``); closes ``lock_fd``."""
    try:
        _lock_blocking(lock_fd, shared=shared, filename=filename)
        try:
            return fn()
        finally:
            _unlock_blocking(lock_fd)
    finally:
        os.close(lock_fd)


class FilesystemStore(IStore):
    """
    Filesystem storage implementation.

    Stores data in local or network filesystem with persistent file handles.
    Uses OS-level file locking for atomic operations.
    """

    # The volume may fold letter case and Unicode form (Windows, macOS by default): names that ``fold_path`` maps
    # to one spelling may be one file here
    folds_names = True

    # Windows drops a trailing dot or space when it opens a name (every path here is resolved through its path
    # rules, ``_get_full_path``): ``report.`` opens ``report`` there, while Linux and macOS open ``report.`` itself
    drops_trailing_dots = os.name == 'nt'

    # Non-conditional writers (write_object, close_write, move_file) bypass the file lock used by
    # write_object_if_version; delete_file takes that same exclusive lock.
    atomic_conditional_writes = False
    atomic_conditional_delete = True

    # =========================================================================
    # Initialization
    # =========================================================================

    def __init__(self, url: str, secret_key: str = None, *, defer_sweep: Optional[bool] = None):
        """
        Initialize filesystem storage, and start the sweep of the temporaries a crash left under its root.

        The sweep (``_sweep_stale_temporaries``) runs on a daemon thread of its own, so a large store does not hold
        up the start; it removes only temporaries ``_STALE_TEMPORARY_SECONDS`` old or more, never a kept one, and
        logs what it removes or fails to remove. ``_sweeper`` is that thread. When ``defer_sweep`` is true (or
        inside :func:`defer_startup_sweep`), the thread is created but not started until :meth:`start_sweep` is
        called (e.g. once the server has bound its listening sockets).

        Whether the root is a folder is looked at once as the store is built, on another daemon thread
        (``_witness_root``), so a root that existed then and is gone at the first call is refused, not recreated,
        and construction still never waits on a hung mount.

        Args:
            url: ``filesystem://<root>``.
            secret_key: Passed to the base store.
            defer_sweep: Whether to defer starting ``_sweeper`` until :meth:`start_sweep`.

        Raises:
            ValueError: If the URL is not a filesystem URL, is empty, contains NUL bytes, or has an unexpanded
                environment variable placeholder.
        """
        super().__init__(url, secret_key)

        if not url.startswith('filesystem://'):
            raise ValueError(f'Invalid filesystem URL: {store_display_url(url)}')

        raw = url[len('filesystem://') :]
        if '\x00' in raw:
            raise ValueError('Filesystem store URL path must not contain NUL bytes')
        if not raw:
            raise ValueError('Filesystem store URL requires a non-empty path')
        if _UNEXPANDED_ENV_RE.search(raw):
            raise ValueError(
                f'Filesystem store URL contains an unexpanded environment variable: filesystem://{store_display_name(raw)}'
            )

        # Anchor relative paths to the working directory once without touching the
        # store path on disk or collapsing '..' ahead of symlink resolution; defer
        # Path.resolve() until first use (or probe() on its worker thread) so
        # construction never blocks on a hung network mount.
        self._raw_root = Path(_anchor_root(raw))
        self._resolved_root: Optional[Path] = None
        self._root_lock = threading.Lock()
        self._sweep_needed = False

        # Whether the root has been seen as a folder (``_ensure_root``). The first look is taken as the store is
        # built, on a thread of its own (``_witness_root``) so construction never waits on a hung mount; the first
        # resolve of the root waits for it, so a root that was there then and is gone at first use is refused, not
        # recreated
        self._root_established = False
        self._root_missing_logged = False
        self._root_witness = threading.Thread(
            target=self._witness_root,
            name='FilesystemStore-root',
            daemon=True,
        )
        self._root_witness.start()

        # The start-up sweep of stale temporaries, off the caller's thread
        self._sweep_lock = threading.Lock()
        self._sweep_started = False
        self._sweeper = self._new_sweeper()
        should_defer = _DEFER_SWEEP.get() if defer_sweep is None else defer_sweep
        if not should_defer:
            self.start_sweep()

    def _new_sweeper(self) -> threading.Thread:
        """A (not yet started) daemon thread that resolves the root and sweeps its stale temporaries."""
        return threading.Thread(
            target=self._run_sweep,
            name='FilesystemStore-sweep',
            daemon=True,
        )

    def start_sweep(self) -> None:
        """Start the background stale-temporary sweep if it has not been started yet."""
        with self._sweep_lock:
            if self._sweep_started:
                return
            self._sweeper.start()
            self._sweep_started = True

    def _witness_root(self) -> None:
        """Record whether the root is a folder as the store is built (``_root_established``), off the caller's thread."""
        try:
            if os.path.isdir(self._raw_root):
                self._root_established = True
        except (OSError, ValueError):
            pass

    @property
    def _root_path(self) -> Path:
        """The canonical (resolved, Windows ``\\\\?\\``-prefixed) store root, resolved once lazily."""
        retry_sweep = False
        if self._resolved_root is None:
            with self._root_lock:
                if self._resolved_root is None:
                    # The construction-time look at the root first: a root seen then stays established even if it
                    # is gone by now. Bounded, so a look that hangs leaves the decision to the check below
                    self._root_witness.join(_ROOT_WITNESS_WAIT_SECONDS)
                    resolved = _resolve_root(self._raw_root)
                    try:
                        self._root_established = self._root_established or resolved.is_dir()
                    except OSError:
                        pass
                    self._resolved_root = resolved
                    if self._sweep_needed:
                        self._sweep_needed = False
                        retry_sweep = True
        if retry_sweep:
            # The started sweep could not resolve the root and gave up; run it again now that the root is known
            with self._sweep_lock:
                self._sweeper = self._new_sweeper()
                self._sweeper.start()
                self._sweep_started = True
        return self._resolved_root

    def _run_sweep(self) -> None:
        """Resolve the shared canonical root off the caller's thread, then sweep stale temporaries."""
        try:
            root = self._root_path
        except (OSError, RuntimeError):
            with self._root_lock:
                if self._resolved_root is None:
                    self._sweep_needed = True
                    return
                root = self._resolved_root
        _sweep_stale_temporaries(root)

    # =========================================================================
    # Public Methods (IStore Interface Implementation)
    # =========================================================================

    async def probe(self) -> None:
        """
        Check the store's root at a server's start: it is a folder this server can write, read and delete in.

        A root that exists and is not a folder (a file in its place), or one
        below a file (``/srv/blocker/store`` with ``/srv/blocker`` a file),
        which no write could create, is refused first, by what it is. The
        nearest path that exists, the root or the closest folder above it,
        decides; a missing path is told apart by ``stat`` alone
        (``Path.exists`` reads a path below a file as merely missing).

        Then the probe does what the store does at run time: it makes a
        missing root with its parents, as the first write would, writes a
        small file named ``.store-probe-<random>`` in it, reads it back (the
        bytes must be the ones written) and deletes it. A read-only root (a
        read-only mount, a folder this user may not write) is refused here,
        naming the step that failed, not at the first write. A test file whose
        read or delete failed is removed once more, as far as the system lets.

        The filesystem calls run on a thread of their own, held to
        ``PROBE_TIMEOUT_SECONDS`` (``call_within``): on a network filesystem
        that does not answer they would otherwise block the event loop with
        no limit. A root that has not answered by then is unreachable.

        A call the system refuses (no permission to look at the path, an I/O
        error on the mount) is an unreachable store, with the system's own
        reason, not a crash of the start.

        Raises:
            StoreUnavailable: The root is not a folder, could not be made, written, read or deleted in, or did not
                answer in time.
        """
        display_root = self._resolved_root if self._resolved_root is not None else self._raw_root
        what = {'value': f'The store folder {store_display_name(str(display_root))}'}
        body = b'rocketride store probe'
        # Whether the root was already seen as a folder, read once it is resolved (in ``check``)
        established = {'value': False}
        # The step in progress once the root's kind is known, so a failure names it ('' while looking at the path)
        step = {'name': ''}

        def nearest(root: Path) -> str:
            """What the root is: 'folder', 'file', 'missing' (a folder above it can hold it) or 'under-a-file'."""
            path = root
            while True:
                try:
                    mode = path.stat().st_mode
                except (FileNotFoundError, NotADirectoryError):
                    # Not there (POSIX says ENOTDIR below a file, Windows says not found): ask the folder above
                    if path.parent == path:
                        return 'missing'
                    path = path.parent
                    continue
                if path == root:
                    return 'folder' if stat.S_ISDIR(mode) else 'file'
                return 'missing' if stat.S_ISDIR(mode) else 'under-a-file'

        def check() -> str:
            """What the root is (``nearest``); a folder, or a missing one, is then made and written, read and deleted in.

            Returns:
                str: ``nearest``'s answer as it was before the check: 'file' or
                'under-a-file' (nothing made or written), else 'folder' or
                'missing' once the root exists and took the test file.

            Raises:
                OSError: The system refused a step (``step['name']`` names it).
                StorageError: The test file read back other bytes than were written.
            """
            root = self._root_path
            established['value'] = self._root_established
            what['value'] = f'The store folder {store_display_name(str(root))}'
            found = nearest(root)
            if found in ('file', 'under-a-file') or (established['value'] and found == 'missing'):
                return found

            # Make a missing root with its parents, as the store's first write would
            step['name'] = 'create the folder'
            root.mkdir(parents=True, exist_ok=True)

            probe_file = root / f'.store-probe-{uuid.uuid4().hex}'
            try:
                # Write a test file: the step a read-only root fails
                step['name'] = 'write a test file in it'
                probe_file.write_bytes(body)

                # Read it back: the bytes must be the ones written
                step['name'] = 'read the test file back'
                read = probe_file.read_bytes()
                if read != body:
                    raise StorageError(f'it held {len(read)} bytes, not the {len(body)} written')

                # Delete it: the store deletes files at run time, and the probe leaves nothing behind
                step['name'] = 'delete the test file'
                probe_file.unlink()
            except (OSError, StorageError):
                # The file may still be there: one more removal, whose own failure the first failure outranks
                try:
                    probe_file.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            return found

        try:
            found = await call_within(check, PROBE_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            raise StoreUnavailable(
                what['value'],
                missing=False,
                reason=f"no answer within {PROBE_TIMEOUT_SECONDS} s, the start-up check's limit",
            ) from None
        except (OSError, RuntimeError, StorageError) as e:
            # The system's own reason, after the step it refused when there was one
            detail = getattr(e, 'strerror', None) or str(e) or type(e).__name__
            reason = f'{type(e).__name__}: {detail}'
            if step['name']:
                reason = f'could not {step["name"]}: {reason}'
            raise StoreUnavailable(what['value'], missing=False, reason=reason) from None
        if found == 'file':
            raise StoreUnavailable(what['value'], missing=False, reason='that path is a file, not a folder')
        if found == 'under-a-file':
            raise StoreUnavailable(
                what['value'], missing=False, reason='a path above it is a file, so the folder can never be made'
            )
        if established['value'] and found == 'missing':
            raise StoreUnavailable(
                what['value'], missing=True, reason='the store root is missing; refusing to recreate it'
            )
        self._root_established = True
        self._root_missing_logged = False

    async def write_file(self, filename: str, data: str) -> None:
        """
        Write text to a file, whole: its UTF-8 bytes go to a temporary beside it, which then takes its name.

        ``write_object``'s write (``_replace_whole``): a write that fails leaves the previous content, and a
        reader sees the old file or the whole new one, never a truncated one; the one exception is
        ``write_object``'s, an in-place copy past a Windows reader that holds the file beyond the retries. The
        text is stored as given (no newline translation), as every other store stores it.

        What the open-and-write this replaced kept is kept where a replace can (``keep_mode``): a symlink in the
        store is written through (the path is resolved first, as it always was), and on POSIX the file's mode, and
        its owner where this process may set it, carry over. A hard link to the old file keeps the old content.

        Args:
            filename: Relative path to the file.
            data: The file's whole content.

        Raises:
            StorageError: If the write fails.
        """
        try:
            self._ensure_root(create=True)
            await asyncio.to_thread(
                _replace_whole,
                self._get_full_path(filename),
                data.encode('utf-8'),
                keep_mode=True,
                root=self._root_path,
            )
        except Exception as e:
            raise StorageError(f'Failed to write file {filename}: {e}') from e

    async def append_file(self, filename: str, data: str) -> None:
        """Append UTF-8 text to a file under its exclusive lock without rewriting existing bytes."""
        try:
            self._ensure_root(create=True)
            full_path = self._get_full_path(filename)
            lock_path = self._lock_path(full_path)
            payload = data.encode('utf-8')

            def _append() -> None:
                _mkdir_under_root(self._root_path, full_path.parent)
                with open(full_path, 'ab') as f:
                    start_pos = f.tell()
                    try:
                        f.write(payload)
                        f.flush()
                    except Exception:
                        try:
                            f.truncate(start_pos)
                        except OSError:
                            pass
                        raise

            await run_to_end(asyncio.to_thread(_run_with_lock, lock_path, False, _append, filename))
        except StorageError:
            raise
        except Exception as e:
            raise StorageError(f'Failed to append file {filename}: {e}') from e

    async def read_file(self, filename: str) -> str:
        """
        Read data from file.

        On POSIX every writer replaces the target atomically (``os.replace``), so reads open
        the file directly without creating or locking files in ``.rr-locks`` (allowing a
        read-only store root to serve reads); a reader sees either the previous or the new
        whole file and is not stalled by a stuck lock holder. On Windows a conditional write
        can fall back to an in-place copy past a reader's hold, so reads take a shared lock
        when the store is writable and fall back to an unlocked read on a read-only root.
        """
        try:
            self._ensure_root()
            full_path = self._get_full_path(filename)
            if not full_path.exists():
                raise StorageNotFoundError(f'File not found: {filename}')

            if sys.platform != 'win32':
                try:
                    async with _open_shared(full_path, 'r', encoding='utf-8') as f:
                        return await f.read()
                except FileNotFoundError:
                    self._ensure_root()
                    raise StorageNotFoundError(f'File not found: {filename}') from None

            # Windows: a conditional write can fall back to an in-place copy past a reader, so read under the
            # path's shared lock when the store is writable; a read-only root reads unlocked
            def _read() -> str:
                try:
                    with open(full_path, 'r', encoding='utf-8', opener=_READ_OPENER) as f:
                        return f.read()
                except FileNotFoundError:
                    self._ensure_root()
                    raise StorageNotFoundError(f'File not found: {filename}') from None

            lock_fd = self._try_open_read_lock(full_path)
            if lock_fd is None:
                return await asyncio.to_thread(_read)
            return await asyncio.to_thread(_run_with_open_lock, lock_fd, True, _read, filename)

        except FileNotFoundError:
            self._ensure_root()
            raise StorageNotFoundError(f'File not found: {filename}') from None
        except StorageError:
            raise
        except Exception as e:
            raise StorageError(f'Failed to read file {filename}: {e}') from e

    async def read_file_with_metadata(self, filename: str) -> tuple:
        """
        Read data from file with metadata.

        Reads the modification time from the open file descriptor so content and version match
        the same file even without taking a lock on POSIX or on a read-only store root.
        """
        try:
            self._ensure_root()
            full_path = self._get_full_path(filename)
            if not full_path.exists():
                raise StorageNotFoundError(f'File not found: {filename}')

            # The version is the modification time of the open descriptor just read, not whatever the name points
            # at afterwards, so content and version always match. On Windows the read shares delete, so a replace
            # is not held off, and takes the path's shared lock when the store is writable; POSIX and a read-only
            # root read unlocked (_try_open_read_lock)
            def _read_meta() -> tuple:
                try:
                    with open(full_path, 'r', encoding='utf-8', opener=_READ_OPENER) as f:
                        content = f.read()
                        mtime = os.fstat(f.fileno()).st_mtime
                    return (content, str(mtime))
                except FileNotFoundError:
                    self._ensure_root()
                    raise StorageNotFoundError(f'File not found: {filename}') from None

            lock_fd = self._try_open_read_lock(full_path)
            if lock_fd is None:
                return await asyncio.to_thread(_read_meta)
            return await asyncio.to_thread(_run_with_open_lock, lock_fd, True, _read_meta, filename)

        except FileNotFoundError:
            self._ensure_root()
            raise StorageNotFoundError(f'File not found: {filename}') from None
        except StorageError:
            raise
        except Exception as e:
            raise StorageError(f'Failed to read file {filename}: {e}') from e

    async def write_file_atomic(self, filename: str, data: str, expected_version: Optional[str] = None) -> str:
        """
        Write data to file atomically with version check.

        Uses file locking to prevent race conditions during read-check-write sequence. The write replaces the
        file whole (``_replace_at_new_version``): its UTF-8 bytes go to a temporary beside it, given a
        modification time past the replaced one, which then takes the file's name in one step. A write that
        fails before the replace leaves the file exactly as it was, never truncated. Past a Windows reader that
        holds the file beyond the retries the content is copied in place, as ``write_object`` does and as this
        write always wrote, and the version still moves past the replaced one; only a copy that fails partway
        can leave the file short, and its temporary is then kept and named in the error. A symlink at the path
        is written through, and the file's mode and owner carry over (``write_file``). A caller cancelled
        meanwhile does not stop the write: it runs to its end before the lock is released.

        Args:
            filename: Relative path to the file.
            data: The file's whole content.
            expected_version: The version (modification time) the file must be at, or None for any.

        Returns:
            The new version.

        Raises:
            VersionMismatchError: If the file is at another version; nothing was written.
            StorageError: If the write fails.
        """
        try:
            self._ensure_root(create=True)
            full_path = self._get_full_path(filename)
            lock_path = self._lock_path(full_path)
            payload = data.encode('utf-8')

            def _write() -> str:
                _mkdir_under_root(self._root_path, full_path.parent)
                try:
                    before = full_path.stat()
                except FileNotFoundError:
                    before = None
                if before is not None and expected_version is not None:
                    current_mtime = str(before.st_mtime)
                    if current_mtime != expected_version:
                        raise VersionMismatchError(
                            filename=filename,
                            expected_version=expected_version,
                            actual_version=current_mtime,
                        )
                return _replace_at_new_version(
                    full_path,
                    payload,
                    filename,
                    before.st_mtime_ns if before is not None else None,
                    in_place=True,
                    keep_mode=True,
                    root=self._root_path,
                )

            return await run_to_end(asyncio.to_thread(_run_with_lock, lock_path, False, _write, filename))

        except StorageError:
            raise
        except Exception as e:
            raise StorageError(f'Failed to write file {filename}: {e}') from e

    async def delete_file(self, filename: str, expected_version: Optional[str] = None) -> None:
        """
        Delete file with optional version check.

        Uses file locking to prevent race conditions during read-check-delete sequence.
        """
        try:
            self._ensure_root()
            full_path = self._get_full_path(filename)
            if not full_path.exists():
                raise StorageNotFoundError(f'File not found: {filename}')
            lock_path = self._lock_path(full_path)
            fence_key = self._fence_key(full_path)

            def _delete() -> None:
                try:
                    st = full_path.stat()
                except FileNotFoundError:
                    self._ensure_root()
                    raise StorageNotFoundError(f'File not found: {filename}') from None
                if expected_version is not None:
                    current_mtime = str(st.st_mtime)
                    if current_mtime != expected_version:
                        raise VersionMismatchError(
                            filename=filename,
                            expected_version=expected_version,
                            actual_version=current_mtime,
                        )
                # Delete while holding the lock, fencing out any in-flight write_object worker
                fence = _invalidate_path_write_fence(fence_key)
                try:
                    if fence is not None:
                        with fence.lock:
                            _invalidate_path_write_fence(fence_key)
                            full_path.unlink()
                    else:
                        full_path.unlink()
                except FileNotFoundError:
                    raise StorageNotFoundError(f'File not found: {filename}') from None

            await run_to_end(asyncio.to_thread(_run_with_lock, lock_path, False, _delete, filename))

        except StorageError:
            raise
        except Exception as e:
            raise StorageError(f'Failed to delete file {filename}: {e}') from e

    async def delete_tree(self, prefix: str) -> int:
        """
        Remove a directory tree whole (``shutil.rmtree`` under the store root).

        The per-file default would leave the directories themselves (and
        any lock files) behind; a deleted version's content dir must be
        gone entirely. Runs off the event loop like the other blocking
        filesystem calls. A prefix that is not a directory is a no-op, and
        so is an entry another delete of the same tree removed first: the
        walk goes on with what is left, and ends only when the tree is gone.
        """
        if not prefix:
            raise StorageError('delete_tree requires a non-empty prefix')
        full_path = self._get_full_path(prefix.rstrip('/'))
        if full_path == self._root_path:
            raise StorageError('delete_tree cannot target the store root')
        self._ensure_root()

        def remove_tree() -> int:
            """Count the files, then remove the tree — one blocking unit off the loop."""
            if not full_path.is_dir():
                return 0
            # os.walk passes over a folder that is gone by the time it is read
            count = sum(len(names) for _folder, _folders, names in os.walk(full_path))

            def failed(function: Any, path: Any, error: BaseException) -> None:
                """Carry on past an entry that is not there any more; any other failure ends the removal.

                On Windows another delete of the same tree, or a scanner, can refuse this one's removal of an
                entry for a moment (``_PASSING_DELETE_REFUSALS``): the entry still reads as there (``lstat``
                falls back to the folder's listing), so the removal is tried again, briefly, before it fails.
                """
                try:
                    os.lstat(path)
                except FileNotFoundError:
                    return
                if function not in (os.unlink, os.remove, os.rmdir):
                    raise error
                refusal = error
                for _attempt in range(_DELETE_RETRIES):
                    if getattr(refusal, 'winerror', None) not in _PASSING_DELETE_REFUSALS:
                        break
                    time.sleep(_DELETE_RETRY_SECONDS)
                    try:
                        function(path)
                        return
                    except FileNotFoundError:
                        return
                    except OSError as again:
                        refusal = again
                raise refusal

            shutil.rmtree(full_path, onexc=failed)
            return count

        try:
            count = await asyncio.to_thread(remove_tree)
        except Exception as e:
            raise StorageError(f'Failed to delete tree {prefix}: {e}') from e
        if count == 0:
            self._ensure_root()
        return count

    async def get_modified_time(self, filename: str) -> float:
        """Get the last modified time of a file as an epoch timestamp."""
        info = await self.get_file_info(filename)
        return info['modified']

    async def get_file_info(self, filename: str) -> dict:
        """Get file size and modification time in a single stat call."""
        try:
            self._ensure_root()
            full_path = self._get_full_path(filename)
            if not full_path.is_file():
                raise StorageNotFoundError(f'File not found: {filename}')
            st = full_path.stat()
            return {'size': st.st_size, 'modified': st.st_mtime}
        except StorageError:
            raise
        except Exception as e:
            raise StorageError(f'Failed to stat file {filename}: {e}') from e

    async def write_bytes(self, filename: str, data: bytes) -> None:
        """
        Write binary data to file, in place.

        The open (which truncates) and the write are ONE blocking unit off
        the loop: a caller cancelled meanwhile cannot leave the file
        truncated between them, because the thread finishes the unit (it
        lands after the cancel). A write that FAILS part-way (a full disk)
        can still leave the file short, as an in-place write always could;
        ``write_object`` is the whole-or-nothing write. In place, it works
        on Windows while a reader holds the file open, and the file keeps
        the mode a plain open gives it.

        Args:
            filename: Relative path to the file.
            data: The file's whole content.

        Raises:
            StorageError: If the write fails.
        """
        try:
            self._ensure_root(create=True)
            await asyncio.to_thread(_write_in_place, self._get_full_path(filename), data, root=self._root_path)
        except Exception as e:
            raise StorageError(f'Failed to write file {filename}: {e}') from e

    async def write_object(self, filename: str, data: bytes) -> None:
        """
        Store ``data`` as the whole file, its bytes exactly as given: whole or not at all, but for one case below.

        The bytes go to a temporary file beside the target, given the mode a
        plain open would give, which then takes the target's name in one step
        (``os.replace``); all of it is one blocking unit off the loop. A write
        that fails leaves the previous content, and a reader sees the old file
        or the whole new one, never a truncated one. A caller cancelled
        meanwhile does not stop the unit: the thread finishes it and the
        write lands after the cancel.

        The one case: on Windows a replace is refused while another open
        handle holds the target (a catalog being read as the run ends). It is
        tried again for about half a second, and then written in place, which
        such a handle does not block, as develop wrote: the write is never lost
        to a reader (``_replace_or_write_in_place``, the rule a write handle's
        ``close_write`` shares). A failure during that in-place copy can leave
        the file short; the temporary, the whole new content, is then kept
        beside it and named in the error.

        A later ``write_object`` or ``delete_file`` of the same path (in any
        letter case the volume folds) that comes before this one commits
        fences it out: nothing is stored, and this call fails instead of
        acknowledging bytes that never landed.

        Args:
            filename: Relative path to the file.
            data: The file's whole content.

        Raises:
            StorageError: If the write fails, or a later write or delete of the path fenced it out.
        """
        full_path = self._get_full_path(filename)
        fence_key = self._fence_key(full_path)
        fence, my_gen = _enter_path_write_fence(fence_key)
        claimed = False

        def _fenced_replace() -> None:
            nonlocal claimed
            with _PATH_WRITE_FENCES_LOCK:
                if claimed:
                    return
                claimed = True
            try:
                _replace_whole(
                    full_path,
                    data,
                    commit_lock=fence.lock,
                    should_commit=lambda: fence.gen == my_gen,
                    root=self._root_path,
                )
            finally:
                _exit_path_write_fence(fence_key, fence)

        try:
            self._ensure_root(create=True)
            await asyncio.to_thread(_fenced_replace)
        except BaseException as e:
            with _PATH_WRITE_FENCES_LOCK:
                if not claimed:
                    claimed = True
                    fence.active -= 1
                    if fence.active <= 0 and _PATH_WRITE_FENCES.get(fence_key) is fence:
                        _PATH_WRITE_FENCES.pop(fence_key, None)
            if isinstance(e, Exception):
                raise StorageError(f'Failed to write file {filename}: {e}') from e
            raise

    async def write_object_if_version(self, filename: str, data: bytes, expected_version: str) -> str:
        """
        Replace the file with ``data`` only while it is at ``expected_version`` (its modification time); absent is a mismatch.

        Under the file's exclusive lock (the lock ``write_file_atomic`` and
        ``delete_file`` take, plus ``read_file_with_metadata`` on writable
        Windows roots), so the check and
        the write cannot interleave with another of those on any process
        sharing the volume: of two writers holding one version exactly one
        succeeds. The write is ``write_object``'s whole-file replace, so a
        reader never sees it half done. The lock, the check, the write and the
        release are one blocking unit off the loop that runs to its end (a
        cancelled caller cannot release the lock under a write still running).

        The new version always differs from the replaced one, or the write
        does not report success. The new content's modification time is set
        on the temporary BEFORE it takes the file's name, to the first step
        past the replaced time that the volume keeps (``_VERSION_STEPS_NS``,
        read back: a coarse volume truncates the small steps). When no step
        moves it, the write stops there and the file is left exactly as it
        was.

        The replace is atomic or the write does not happen. Unlike
        ``write_object`` it never falls back to an in-place copy: when a
        Windows reader holds the file open past every retry, the call fails
        and the file is exactly as it was (a copy would truncate it first,
        and could leave it short, or holding new content under the old time).
        After the replace the time is read again, as a last check that the
        volume kept the temporary's time through the rename; if it did not,
        the call fails saying the file holds the NEW content at the OLD
        version (a writer holding that version can still replace it).

        The guarantee holds among the writers that take this lock. A writer
        that does not (``write_object``, ``write_bytes_if_absent``,
        ``move_file``, a write handle) is not ordered against this check.

        Returns:
            The new version.

        Raises:
            VersionMismatchError: If the file is absent or at another version; nothing was written.
            StorageError: If the write fails (the message says when the new content landed nonetheless).
        """
        self._ensure_root()
        full_path = self._get_full_path(filename)
        if not full_path.is_file():
            raise VersionMismatchError(filename=filename, expected_version=expected_version)
        lock_path = self._lock_path(full_path)

        def replace_at_version() -> str:
            """Lock, check, replace, move the version on, unlock: one blocking unit."""
            lock_fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
            try:
                _lock_blocking(lock_fd, shared=False, filename=filename)
                try:
                    # 1. Only the version the caller read may be replaced (gone meanwhile: a mismatch too)
                    try:
                        before = full_path.stat()
                    except FileNotFoundError:
                        raise VersionMismatchError(filename=filename, expected_version=expected_version) from None
                    if str(before.st_mtime) != expected_version:
                        raise VersionMismatchError(
                            filename=filename, expected_version=expected_version, actual_version=str(before.st_mtime)
                        )

                    # 2. The whole new content, as write_object stores it, its new version set before it takes
                    #    the name (a volume that keeps no time past the old one stops the write here, untouched),
                    #    and read back after it (_replace_at_new_version)
                    return _replace_at_new_version(full_path, data, filename, before.st_mtime_ns, root=self._root_path)
                finally:
                    _unlock_blocking(lock_fd)
            finally:
                os.close(lock_fd)

        try:
            return await run_to_end(asyncio.to_thread(replace_at_version))
        except VersionMismatchError:
            self._ensure_root()
            raise
        except StorageError:
            raise
        except Exception as e:
            raise StorageError(f'Failed to write file {filename}: {e}') from e

    async def write_bytes_if_absent(self, filename: str, data: bytes) -> bool:
        """
        Create a file holding ``data`` only when none is at ``filename``, atomically.

        The bytes go to a temporary file beside the target first, which then
        takes the target's name with a primitive that fails when the name is
        taken: ``os.link`` on POSIX (``link(2)`` never replaces), ``os.rename``
        on Windows (``MoveFileExW`` without ``MOVEFILE_REPLACE_EXISTING``
        raises ``FileExistsError`` for an existing target). The kernel decides
        between racing calls, on one host or several sharing the volume, and a
        reader sees no file or the whole of it.

        Args:
            filename: Relative path to the file.
            data: The bytes of the new file.

        Returns:
            True when this call created the file; False when a file was already there.

        Raises:
            StorageError: If the write fails for any other reason (a filesystem without hard links on POSIX).
        """

        def create(target: Path) -> bool:
            """Write the bytes aside, then give them the target's name unless it is taken: one blocking unit off the loop."""
            # 1. The whole content in a temporary file in the target's own folder (one filesystem, so
            #    the link or rename stays atomic), under a short name of its own: a name built from the target's
            #    would pass the 255-byte filename limit for a long target the write itself supports
            _mkdir_under_root(self._root_path, target.parent)
            descriptor, temporary = tempfile.mkstemp(
                dir=str(target.parent), prefix=_CREATE_PREFIX, suffix=_CREATE_SUFFIX
            )
            try:
                with os.fdopen(descriptor, 'wb') as f:
                    f.write(data)
                # The mode a plain open would give, not mkstemp's 0o600
                if os.name != 'nt':
                    os.chmod(temporary, _NEW_FILE_MODE)

                # 2. The name, only when free: a taken one is the answer False, the target left as it is
                try:
                    if sys.platform == 'win32':
                        os.rename(temporary, str(target))
                        temporary = None
                    else:
                        os.link(temporary, str(target))
                except FileExistsError:
                    return False
                return True
            finally:
                # 3. The temporary name goes (on POSIX the target keeps its own link to the bytes)
                if temporary is not None:
                    try:
                        os.unlink(temporary)
                    except FileNotFoundError:
                        pass

        try:
            self._ensure_root(create=True)
            return await asyncio.to_thread(create, self._get_full_path(filename))
        except StorageError:
            raise
        except Exception as e:
            raise StorageError(f'Failed to create file {filename}: {e}') from e

    async def move_file(self, src: str, dst: str) -> None:
        """Move a file onto ``dst``, replacing it if it exists.

        ``os.replace`` is atomic within a filesystem: readers see the old file or the new
        one, never a partial write, and the destination is never truncated first.

        Args:
            src: Source path, relative to the store root.
            dst: Destination path, relative to the store root.

        Raises:
            StorageError: If the source is missing or the move fails.
        """
        try:
            self._ensure_root()
            src_path = self._get_full_path(src)
            dst_path = self._get_full_path(dst)
            if not src_path.exists():
                raise StorageNotFoundError(f'File not found: {src}')
            _mkdir_under_root(self._root_path, dst_path.parent)
            await asyncio.to_thread(os.replace, str(src_path), str(dst_path))
        except StorageError:
            raise
        except Exception as e:
            raise StorageError(f'Failed to move {src} to {dst}: {e}') from e

    async def read_bytes(self, filename: str) -> bytes:
        """Read binary data from file."""
        try:
            self._ensure_root()
            full_path = self._get_full_path(filename)
            if not full_path.exists():
                raise StorageNotFoundError(f'File not found: {filename}')
            async with _open_shared(full_path, 'rb') as f:
                return await f.read()
        except StorageError:
            raise
        except Exception as e:
            raise StorageError(f'Failed to read file {filename}: {e}') from e

    async def list_files(self, prefix: str = '') -> list:
        """List all files with given prefix (this store's own temporary files left out)."""
        return await self._list_files(prefix, temporaries=False)

    async def list_stored_files(self, prefix: str = '') -> list:
        """
        List every file under the prefix, this store's own temporary files included.

        What a whole-folder delete or move enumerates: a temporary a crash
        left goes with its folder, instead of keeping the folder alive.
        """
        return await self._list_files(prefix, temporaries=True)

    async def _list_files(self, prefix: str, *, temporaries: bool) -> list:
        """List the files under the prefix, with or without this store's own temporary files."""
        try:
            self._ensure_root()
            if prefix:
                search_path = self._get_full_path(prefix)
            else:
                search_path = self._root_path

            files = []

            if search_path.exists():
                if search_path.is_file():
                    # If prefix points to a file, return just that file
                    relative_path = str(search_path.relative_to(self._root_path))
                    files.append(relative_path.replace('\\', '/'))
                elif search_path.is_dir():
                    # If prefix points to a directory, list all files recursively
                    for item in search_path.rglob('*'):
                        if self._is_lock_entry(item):
                            continue
                        if item.is_file() and (temporaries or not _is_temporary(item)):
                            relative_path = str(item.relative_to(self._root_path))
                            files.append(relative_path.replace('\\', '/'))

            return sorted(files)

        except Exception as e:
            raise StorageError(f'Failed to list files with prefix {prefix}: {e}') from e

    async def list_entries(
        self,
        prefix: str = '',
        *,
        recursive: bool = True,
        include_files: bool = True,
        include_dirs: bool = True,
        name_pattern: Optional[str] = None,
    ) -> list:
        """List files and/or directories under prefix."""
        try:
            self._ensure_root()
            search_path = self._get_full_path(prefix) if prefix else self._root_path

            if name_pattern and ('/' in name_pattern or '\\' in name_pattern):
                raise StorageError(f'Invalid name pattern: {name_pattern}')
            if name_pattern == '..':
                raise StorageError(f'Path traversal detected: {name_pattern}')

            if not search_path.exists():
                return []

            result = []

            if search_path.is_file():
                if include_files:
                    rel = str(search_path.relative_to(self._root_path)).replace('\\', '/')
                    if name_pattern is None or fnmatch.fnmatch(search_path.name, name_pattern):
                        result.append(rel)
                return result

            pattern = name_pattern or '*'
            items = search_path.rglob(pattern) if recursive else search_path.glob(pattern)

            for item in items:
                # The store's own lock folder (at its root) is not a folder of the store
                if self._is_lock_entry(item):
                    continue
                if item.is_file():
                    # A write in flight (or one a crash left) is not a file of the store
                    if include_files and not _is_temporary(item):
                        rel = str(item.relative_to(self._root_path)).replace('\\', '/')
                        result.append(rel)
                elif item.is_dir():
                    if include_dirs:
                        rel = str(item.relative_to(self._root_path)).replace('\\', '/') + '/'
                        result.append(rel)

            return sorted(result)

        except StorageError:
            raise
        except Exception as e:
            raise StorageError(f'Failed to list entries with prefix {prefix}: {e}') from e

    # =========================================================================
    # Handle-Based I/O
    # =========================================================================

    async def open_write(self, filename: str) -> dict:
        """
        Open a file for writing: the bytes go to a temporary beside it, and the file changes only at ``close_write``.

        Until the close the file keeps its old content (a new file does not
        exist yet): a reader sees the old file whole, and a write abandoned
        before its close (``discard_write``, or a crash) never touches it.
        The close replaces it whole, except in ``close_write``'s one Windows
        case (another handle holding the file past the retry window).
        The temporary is named as ``write_object``'s are (``.rr-create-*.new``),
        so listings skip it, and a folder's delete or move takes one a crash
        left along with the folder.

        Args:
            filename: Relative path to the file.

        Returns:
            ``{'context': {'file', 'path', 'temporary'}}``: the open temporary,
            the target's path, and the temporary's.

        Raises:
            StorageError: If the folder or the temporary cannot be made or opened.
        """
        temporary = None
        try:
            self._ensure_root(create=True)
            # Step 1: the temporary, in the target's own folder (one filesystem, so the replace at close is one step)
            full_path = self._get_full_path(filename)
            _mkdir_under_root(self._root_path, full_path.parent)
            descriptor, temporary = tempfile.mkstemp(
                dir=str(full_path.parent), prefix=_CREATE_PREFIX, suffix=_CREATE_SUFFIX
            )
            os.close(descriptor)

            # Step 2: opened for the chunks
            f = await aiofiles.open(temporary, 'wb')
            return {'context': {'file': f, 'path': full_path, 'temporary': temporary}}
        except BaseException as e:
            # A failed or cancelled open leaves no temporary behind (BaseException: a cancel is one)
            if temporary is not None:
                try:
                    _remove_temporary(temporary)
                except OSError:
                    pass
            if not isinstance(e, Exception):
                raise
            raise StorageError(f'Failed to open file {filename} for writing: {e}') from e

    async def write_chunk(self, filename: str, context, data: bytes) -> int:
        """Write a chunk to the open file handle."""
        try:
            f = context['file']
            await f.write(data)
            return len(data)
        except Exception as e:
            raise StorageError(f'Failed to write chunk to {filename}: {e}') from e

    async def close_write(self, filename: str, context) -> None:
        """
        Commit the write: close the temporary and give it the file's name.

        The replace is ``_replace_or_write_in_place``, the rule ``write_object``
        uses: one step, or past another handle that holds the file open on
        Windows beyond the retry window, the bytes written in place, as
        develop wrote. The file gets the mode a plain open gives
        (0o666 less the umask), not ``mkstemp``'s 0o600. A close that fails
        removes the temporary and leaves the file as it was, except when that
        in-place copy fails partway: the file can then be short, and the
        temporary, the whole new content, is kept and named in the error. A caller
        cancelled at any point does not stop it (``run_to_end``): the
        temporary is closed and committed, or removed on a failure, and only
        then is the cancel raised, so nothing is orphaned and nothing lands
        after this returns.

        Args:
            filename: Relative path to the file.
            context: The context from ``open_write``.

        Raises:
            StorageError: If the temporary cannot be closed or put in the file's place.
        """
        temporary = context['temporary']

        def commit() -> None:
            """Give the closed temporary the file's mode and name: one blocking unit off the loop."""
            spare = False
            try:
                if os.name != 'nt':
                    os.chmod(temporary, _NEW_FILE_MODE)
                spare = _replace_or_write_in_place(temporary, context['path'])
            except _KeptTemporary:
                # Named in the error: it holds the whole new content, so it is not removed
                spare = True
                raise
            finally:
                if not spare:
                    _remove_temporary(temporary)

        async def finish() -> None:
            """Close the temporary, then commit it; a failed close removes it."""
            # Step 1: the temporary closed (its buffered bytes on disk); failing, it goes
            try:
                await context['file'].close()
            except Exception as e:
                try:
                    _remove_temporary(temporary)
                except OSError:
                    pass
                raise StorageError(f'Failed to close file {filename}: {e}') from e

            # Step 2: in the file's place
            try:
                await asyncio.to_thread(commit)
            except Exception as e:
                raise StorageError(f'Failed to close file {filename}: {e}') from e

        await run_to_end(finish())

    async def discard_write(self, filename: str, context) -> None:
        """
        Drop the write uncommitted: close the temporary and remove it; the file was never touched.

        A caller cancelled meanwhile does not stop it (``run_to_end``): the
        temporary is closed and removed, and only then is the cancel raised.

        Args:
            filename: Relative path to the file.
            context: The context from ``open_write``.

        Raises:
            StorageError: If the temporary cannot be closed or removed (the file is untouched either way,
                and a temporary left behind is skipped by listings).
        """

        async def drop() -> None:
            """Close the temporary, then remove it, whichever fails."""
            failure = None
            try:
                await context['file'].close()
            except Exception as e:
                failure = e
            try:
                await asyncio.to_thread(_remove_temporary, context['temporary'])
            except Exception as e:
                failure = failure or e
            if failure is not None:
                raise StorageError(f'Failed to discard the write of {filename}: {failure}') from failure

        await run_to_end(drop())

    async def open_read(self, filename: str) -> dict:
        """
        Open a file for reading. Returns context with aiofiles handle and file size.

        On Windows the handle shares delete (``_open_shared``): a replace of the file while it is open succeeds,
        and this handle keeps reading the old file whole.
        """
        try:
            self._ensure_root()
            full_path = self._get_full_path(filename)
            if not full_path.exists():
                raise StorageNotFoundError(f'File not found: {filename}')
            size = full_path.stat().st_size
            f = await _open_shared(full_path, 'rb')
            return {'context': {'file': f, 'path': full_path}, 'size': size}
        except StorageError:
            raise
        except Exception as e:
            raise StorageError(f'Failed to open file {filename} for reading: {e}') from e

    async def read_chunk(self, filename: str, context, offset: int, length: int = 4_194_304) -> bytes:
        """Read a chunk from the open file handle at the given offset."""
        try:
            f = context['file']
            await f.seek(offset)
            return await f.read(length)
        except Exception as e:
            raise StorageError(f'Failed to read chunk from {filename}: {e}') from e

    async def close_read(self, filename: str, context) -> None:
        """Close the read file handle."""
        try:
            f = context['file']
            await f.close()
        except Exception as e:
            raise StorageError(f'Failed to close file {filename}: {e}') from e

    # =========================================================================
    # Private Methods
    # =========================================================================

    async def _acquire_lock(self, lock_fd: int, shared: bool = False, filename: str = '') -> None:
        """
        Acquire file lock (platform-specific).

        Args:
            lock_fd: File descriptor for lock file
            shared: If True, acquire shared lock (multiple readers).
                   If False, acquire exclusive lock (single writer).
            filename: Optional store-relative path named in the timeout warning.

        Note: the wait is bounded (``_LOCK_WAIT_SECONDS``) on every platform. On cancellation,
        the worker thread is signalled to stop and awaited before returning so the caller's
        ``finally`` never closes ``lock_fd`` while ``_lock_blocking`` is still using it.
        """
        cancel = threading.Event()
        future = asyncio.get_event_loop().run_in_executor(None, _lock_blocking, lock_fd, shared, filename, cancel)
        try:
            await asyncio.shield(future)
        except BaseException:
            cancel.set()
            try:
                await run_to_end(future)
            except (OSError, asyncio.CancelledError):
                pass
            raise

    async def _release_lock(self, lock_fd: int) -> None:
        """Release file lock (platform-specific)."""
        await asyncio.get_event_loop().run_in_executor(None, _unlock_blocking, lock_fd)

    def _log_root_unavailable(self, detail: str) -> None:
        """Log once per outage when the established store root disappears or stops being a directory."""
        if self._root_missing_logged:
            return
        from rocketlib import warning

        self._root_missing_logged = True
        warning(f'FilesystemStore: store root {store_display_name(str(self._root_path))} {detail}')

    def _ensure_root(self, *, create: bool = False) -> None:
        """
        Verify the store root directory is still present once established.

        An unprobed store whose root has never existed yet still creates it on the first write
        (matching ``probe()``). Once the root has been seen as a directory (as the store was built,
        by ``_witness_root``; at the first resolve; after ``probe()``; or after the first write), it is
        never silently recreated if it disappears or is replaced by a non-directory; calls fail with
        ``StorageError`` naming the store. A root that existed when the store was built and is gone
        by the first call is refused too.
        """
        try:
            mode = self._root_path.stat().st_mode
        except FileNotFoundError:
            if not self._root_established:
                if create:
                    try:
                        self._root_path.mkdir(parents=True, exist_ok=True)
                    except OSError as e:
                        detail = e.strerror or type(e).__name__
                        self._log_root_unavailable(f'is unavailable: {detail}')
                        raise StorageError(f'The filesystem store root is unavailable: {detail}') from None
                    self._root_established = True
                    self._root_missing_logged = False
                return
            self._log_root_unavailable('is missing; refusing to recreate it')
            raise StorageError('The filesystem store root is missing') from None
        except NotADirectoryError:
            self._log_root_unavailable('is not a directory')
            raise StorageError('The filesystem store root is not a directory') from None
        except OSError as e:
            detail = e.strerror or type(e).__name__
            self._log_root_unavailable(f'is unavailable: {detail}')
            raise StorageError(f'The filesystem store root is unavailable: {detail}') from None

        if not stat.S_ISDIR(mode):
            self._log_root_unavailable('is not a directory')
            raise StorageError('The filesystem store root is not a directory')

        self._root_established = True
        self._root_missing_logged = False

    def _get_full_path(self, path: str) -> Path:
        """Convert relative path to full filesystem path (canonical spelling)."""
        path = path.replace('\\', '/')
        full_path = self._root_path / path

        # Security check: ensure path is within root
        try:
            # resolve() round-trips through Win32 normalization and may drop
            # the \\?\ prefix — re-canonicalize so the comparison against the
            # (already canonical, already resolved) root sees one spelling.
            full_path = _os_path(full_path.resolve())
            full_path.relative_to(self._root_path)
        except UnicodeEncodeError as exc:
            # A name the file-system encoding cannot spell (any non-ASCII name under an ASCII one) is
            # a ValueError too, but no traversal: say what it is
            raise StorageError(
                f"Cannot use {path}: the name has characters this server's file system cannot represent"
            ) from exc
        except ValueError as exc:
            raise StorageError(f'Path traversal detected: {path}') from exc

        return full_path

    def _fence_key(self, full_path: Path) -> str:
        """
        The key of one store path in the write-fence table: the store root, then the path folded as ``_lock_path`` folds it.

        On a case-insensitive volume 'a.json' and 'A.JSON' are one file, and the resolved path keeps the caller's
        spelling, so an unfolded key let ``delete_file('A.JSON')`` miss an in-flight ``write_object('a.json')``,
        whose commit then brought the deleted file back. On a case-sensitive volume two files that fold alike share
        a fence: a delete of one can only fence out (fail) a concurrent write of the other, never lose a byte.
        """
        relative = fold_path(full_path.relative_to(self._root_path).as_posix())
        return f'{self._root_path}\0{relative}'

    def _try_open_read_lock(self, full_path: Path) -> Optional[int]:
        """Open a path's lock file for a shared read lock on Windows, or return None on POSIX / read-only roots."""
        if sys.platform != 'win32':
            return None
        lock_path: Optional[Path] = None
        try:
            lock_path = self._lock_path(full_path)
            return os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
        except OSError as e:
            if e.errno not in (errno.EACCES, errno.EPERM, errno.EROFS):
                raise
            # If the lock file already exists (for example, only .rr-locks is read-only),
            # open it read-only so LockFileEx still takes a shared lock against writers.
            if lock_path is not None and lock_path.exists():
                try:
                    return os.open(str(lock_path), os.O_RDONLY)
                except FileNotFoundError:
                    return None
                except OSError:
                    if e.errno != errno.EROFS and os.access(str(full_path), os.W_OK):
                        raise
                    return None
            return None

    def _lock_path(self, full_path: Path) -> Path:
        """
        The lock file of one store path: in the store's own lock folder, named by a hash of the path.

        Every locked operation on a path (``write_file_atomic``, ``write_object_if_version``,
        ``delete_file``, plus ``read_file`` and ``read_file_with_metadata`` on writable Windows
        roots) takes the same file, on every process sharing the volume.
        It lives under ``_LOCK_DIR`` at the store root, outside every user tree, so a client never sees, moves,
        reads or deletes it. A lock file is never removed: one removed while another caller waits on it would let
        a newcomer lock a new file while the waiter locks the old one, both inside one critical section. Paths hash
        into ``_LOCK_STRIPES`` fixed empty stripe files so ``_LOCK_DIR`` stays O(1)-bounded across delete churn.

        Args:
            full_path: The file's canonical path (``_get_full_path``).

        Returns:
            The path of its lock file (the lock folder is created when missing).
        """
        # The key is the path folded to one spelling (fold_path: Unicode NFC, then case-folded): on a case-insensitive
        # volume (Windows, macOS by default) 'a.json' and 'A.JSON' are one file, and the resolved path keeps the
        # caller's spelling for a file that does not exist yet (and on macOS for one that does), so unfolded keys
        # would give one file two locks. Folding on a case-sensitive volume only makes two files share a lock: they
        # wait for each other, and nothing is lost
        relative = fold_path(full_path.relative_to(self._root_path).as_posix())
        folder = self._root_path / _LOCK_DIR
        folder.mkdir(exist_ok=True)
        stripe = int.from_bytes(hashlib.sha256(relative.encode('utf-8')).digest()[:2], 'big') % _LOCK_STRIPES
        return folder / f'stripe-{stripe:03d}.lock'

    def _is_lock_entry(self, item: Path) -> bool:
        """Whether a listed item is the store's lock folder or inside it (only a listing of the root can meet one)."""
        parts = item.relative_to(self._root_path).parts
        return bool(parts) and parts[0] == _LOCK_DIR
