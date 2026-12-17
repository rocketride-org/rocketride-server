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
Workspace provisioning operations shared by RocketRide client front-ends:
agent docs bundle install, services catalog sync (a cache of the server's
node definitions keyed by each node's digest), stub marker merge,
gitignore entries, and ``/client/*`` artifact vendoring.

Everything here is plain stdlib (fs + urllib + zipfile) — no IDE or
framework APIs. Progress reporting is a caller-supplied callback.

Behavioral twin of ``client-common/typescript``'s ``provision.ts`` —
changes here must be mirrored there.
"""

import asyncio
import contextlib
import io
import json
import os
import re
import secrets
import stat
import sys
import time
import urllib.error
import urllib.request
import zipfile
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple, TypedDict

# Marker protocol delimiting the managed section of agent stub files
MARKER_BEGIN = '<!-- ROCKETRIDE:BEGIN -->'
MARKER_END = '<!-- ROCKETRIDE:END -->'

# Filename shape of installed agent docs — the install sweep's scope
DOC_FILE_PATTERN = re.compile(r'^ROCKETRIDE_.*\.md$')

# Workspace stamp file holding the installed bundle's content hash
DOCS_STAMP_FILE = '.version'

# Gitignore entries every provisioned workspace carries: the vendored docs and
# every .env and credentials file name an upload refuses (.npmrc excepted: a
# token-free one is registry config), then the re-includes of the three
# secret-free templates (last: git's last matching pattern wins). An entry
# counts as present only as the exact unanchored line: a root-only /.env.* or
# !/.env.sample does not reach apps/<app>/
GITIGNORE_ENTRIES = (
    '.rocketride/',
    '.env',
    '.env.*',
    '*.env',
    '.env-*',
    '.env_*',
    '.env~*',
    '.envrc',
    '.flaskenv',
    '.dev.vars',
    '.netrc',
    '!.env.example',
    '!.env.sample',
    '!.env.template',
)

# Progress line sink; consumers route it to their own output/logger
ProgressSink = Callable[[str], None]


def to_http_base(uri: str) -> str:
    """
    Normalize a connect URI to an http(s) base URL for /client/* downloads.

    Args:
        uri: The DAP connect URI (ws/wss/http/https).

    Returns:
        The http(s) origin with path noise stripped.
    """
    base = re.sub(r'^ws:', 'http:', uri, flags=re.IGNORECASE)
    base = re.sub(r'^wss:', 'https:', base, flags=re.IGNORECASE)
    base = re.sub(r'/task/service/?$', '', base, flags=re.IGNORECASE)
    return base.rstrip('/')


def write_if_changed(file_path: str, content: bytes) -> bool:
    """
    Write a file only when its content changed. Creates parent dirs.

    Args:
        file_path: Destination path.
        content: New content bytes.

    Returns:
        True when the file was written.
    """
    if os.path.isfile(file_path):
        with open(file_path, 'rb') as f:
            if f.read() == content:
                return False
    # A bare filename has no directory component; makedirs('') would raise
    parent = os.path.dirname(file_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(file_path, 'wb') as f:
        f.write(content)
    return True


def fetch_artifact(base: str, route: str, label: str, timeout: float = 60) -> bytes:
    """
    Download one /client/* artifact from the server.

    Args:
        base: The server's http(s) base URL.
        route: Route under the base (e.g. ``client/shell``).
        label: Human label for error messages.
        timeout: Request timeout in seconds.

    Returns:
        The artifact bytes.

    Raises:
        RuntimeError: When the server does not serve the artifact.
    """
    url = f'{base}/{route}'
    try:
        with urllib.request.urlopen(url, timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError as err:
        raise RuntimeError(f'{base} does not serve the {label} (HTTP {err.code})') from err


def install_docs_bundle(workspace_root: str, base: str, on_progress: Optional[ProgressSink] = None) -> bool:
    """
    Install the agent docs bundle into ``<workspace>/.rocketride/docs``
    with the sweep rule.

    Downloads GET /client/docs (docs.zip), compares its manifest hash to
    the workspace stamp, and on change deletes every ``ROCKETRIDE_*`` doc
    before unpacking the new set — renamed/retired docs cannot linger,
    while non-matching files a user added survive. Stubs land under
    ``.rocketride/docs/stubs/``.

    Args:
        workspace_root: Workspace directory.
        base: The server's http(s) base URL.
        on_progress: Progress line sink.

    Returns:
        True when docs were installed or refreshed.
    """
    progress = on_progress or (lambda line: None)
    docs_dir = os.path.join(workspace_root, '.rocketride', 'docs')
    stamp_path = os.path.join(docs_dir, DOCS_STAMP_FILE)

    # step: download and read the bundle manifest
    bundle = fetch_artifact(base, 'client/docs', 'agent docs bundle (docs.zip)')
    archive = zipfile.ZipFile(io.BytesIO(bundle))
    manifest: Dict[str, Any] = {'hash': '', 'files': []}
    if 'manifest.json' in archive.namelist():
        manifest = json.loads(archive.read('manifest.json').decode('utf-8'))
    bundle_hash = str(manifest.get('hash', ''))

    # step: unchanged bundle — stamp matches, nothing to do
    if bundle_hash and os.path.isfile(stamp_path):
        with open(stamp_path, 'r', encoding='utf-8') as f:
            if f.read().strip() == bundle_hash:
                progress('Agent docs already up to date.')
                return False

    # step: sweep — remove every ROCKETRIDE_* doc so renamed/retired docs
    # cannot fossilize; anything else in the directory survives
    if os.path.isdir(docs_dir):
        for file_name in os.listdir(docs_dir):
            if DOC_FILE_PATTERN.match(file_name):
                os.remove(os.path.join(docs_dir, file_name))

    # step: unpack the new set (docs at the root, stubs under stubs/) —
    # entry names are server-supplied, so absolute and traversing names
    # are rejected and every resolved target must stay under docs_dir
    os.makedirs(docs_dir, exist_ok=True)
    docs_root = os.path.abspath(docs_dir)
    for entry_name in archive.namelist():
        normalized = entry_name.replace('\\', '/')
        if normalized.endswith('/') or normalized == 'manifest.json' or '..' in normalized or os.path.isabs(normalized):
            continue
        target = os.path.abspath(os.path.join(docs_dir, normalized))
        if target != docs_root and not target.startswith(docs_root + os.sep):
            progress(f'Skipped docs entry outside the workspace: {entry_name}')
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, 'wb') as f:
            f.write(archive.read(entry_name))
    if bundle_hash:
        with open(stamp_path, 'w', encoding='utf-8') as f:
            f.write(bundle_hash + '\n')
    progress(f'Agent docs installed ({len(manifest.get("files", []))} files).')
    return True


def _first_sentence(description: Optional[str]) -> str:
    """
    Extract the first sentence from an HTML description string.

    Strips HTML tags first. The strip loops until idempotent so nested or
    malformed tags like ``<scri<x>pt>`` collapse fully — a single regex
    pass would leave ``<script>`` behind after consuming only the inner
    ``<x>``. Defense-in-depth: the output lands in a JSON catalog file,
    not rendered as HTML, but the consumer surface may grow.

    Args:
        description: Raw (possibly HTML) description.

    Returns:
        The first sentence, tags stripped.
    """
    if not description:
        return ''
    stripped = description
    while True:
        next_pass = re.sub(r'<[^>]*>', '', stripped)
        if next_pass == stripped:
            break
        stripped = next_pass
    text = stripped.strip()
    # Take first sentence (ends with . ! or ?)
    match = re.match(r'^[^.!?]*[.!?]', text)
    return match.group(0).strip() if match else text


def _percent_escape(match: 're.Match[str]') -> str:
    """
    Percent-escape one character as its uppercase UTF-8 byte sequence.

    Args:
        match: Regex match holding the single character to escape.

    Returns:
        The ``%XX`` escape (one pair per UTF-8 byte).
    """
    return ''.join(f'%{byte:02X}' for byte in match.group(0).encode('utf-8'))


def _sanitize_service_name(name: str) -> str:
    """
    Encode a service name so it is safe — and unique — as a filename.

    Only ``[a-zA-Z0-9._-]`` characters survive literally; every other
    character becomes the percent-escape of its UTF-8 bytes, and each
    leading dot becomes ``%2E`` so no schema file is hidden or traversing.
    The encoding is reversible, hence collision-free: names that differ
    (``a/b`` vs ``a_b``) can never land on the same schema file and
    silently overwrite each other. The TypeScript twin encodes identically
    so both clients produce the same workspace contents.

    Args:
        name: Raw service name from the server.

    Returns:
        Filename-safe name.
    """
    safe = re.sub(r'[^a-zA-Z0-9._-]', _percent_escape, name)
    return re.sub(r'^\.+', lambda match: '%2E' * len(match.group(0)), safe)


# Asks the server for one node's full definition (``get_service(name)``); None when the server has none
ServiceFetcher = Callable[[str], Awaitable[Optional[Dict[str, Any]]]]

# Workspace file recording which node versions the schema files hold
SERVICES_SYNC_FILE = 'services-sync.json'

# How many node definitions the sync asks the server for at once
SERVICE_FETCH_CONCURRENCY = 4

# Workspace file one sync holds while it runs, so a CLI and an editor never sync one workspace at once
SERVICES_SYNC_LOCK_FILE = 'services-sync.lock'

# How long a sync waits for another one's lock, how often it looks again, and the age at which a lock whose
# holder never removed it is taken over (seconds)
SERVICE_SYNC_LOCK_WAIT = 10.0
SERVICE_SYNC_LOCK_RETRY = 0.5
SERVICE_SYNC_LOCK_STALE = 300.0

# The ending of the temporary file each file the sync writes goes to before it replaces the file
_TEMP_SUFFIX = '.rr-sync-tmp'


class ServiceCatalogSyncResult(TypedDict):
    """
    What one sync did.

    The counts of nodes fetched and kept and of schema-folder entries removed, the nodes that failed (each keeps
    its previous file, or has none, until a later sync succeeds), and what was skipped (an entry of the schema
    folder left alone for its name, or a list name no file can be made for).
    """

    fetched: int
    kept: int
    removed: int
    failed: List[str]
    skipped: List[str]


class ServiceCatalogSyncRefused(RuntimeError):
    """
    The sync refused to run, and touched nothing.

    ``.rocketride`` or its schema folder is a link, is not a folder, or does not resolve to its place in the
    workspace; or another sync of the workspace held its lock for longer than the sync waits.
    """


def _digest_of(entry: Any) -> Optional[str]:
    """
    The digest an entry carries (a list entry, a single-node answer, a sidecar record), or None for none.

    Every node of a current server has one (a published node its row's, a node the engine serves itself a digest
    of its definition); only a server that predates the digests sends none, and such a node is fetched on every
    sync.

    Args:
        entry: The entry.

    Returns:
        The digest, or None.
    """
    digest = entry.get('sha256') if isinstance(entry, dict) else None
    return digest if isinstance(digest, str) and digest else None


def _read_sync_record(sidecar_path: str) -> Tuple[Any, Dict[str, Dict[str, Any]]]:
    """
    Read the sidecar. A missing or unreadable one is an empty record, so every node is fetched again.

    Each node's record holds the digest its file was fetched at and the list version it was fetched under. A
    record that names no version of its own takes the sidecar's top-level ``version``.

    Args:
        sidecar_path: Path of ``.rocketride/services-sync.json``.

    Returns:
        The recorded top-level version and the per-node records (``{'sha256', 'version'}``).
    """
    try:
        with open(sidecar_path, 'r', encoding='utf-8') as f:
            parsed = json.load(f)
    except (OSError, ValueError):
        return None, {}
    if not isinstance(parsed, dict):
        return None, {}
    nodes: Dict[str, Dict[str, Any]] = {}
    if isinstance(parsed.get('nodes'), dict):
        for name, record in parsed['nodes'].items():
            digest = _digest_of(record)
            if digest:
                nodes[name] = {'sha256': digest, 'version': record.get('version', parsed.get('version'))}
    return parsed.get('version'), nodes


# A reparse tag with this bit set names another place (a symlink, a junction, a WSL link): a link, never a folder
_REPARSE_NAME_SURROGATE = 0x20000000


def _is_link(info: os.stat_result) -> bool:
    """
    Whether a stat taken with no follow is a link: a symlink, or on Windows a junction or another name surrogate.

    Args:
        info: The stat result, taken without following a link.

    Returns:
        True for a link.
    """
    if stat.S_ISLNK(info.st_mode):
        return True
    if getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0):
        return bool(getattr(info, 'st_reparse_tag', 0) & _REPARSE_NAME_SURROGATE)
    return False


def _is_own_file(target: str) -> bool:
    """
    Whether a path is a regular file of its own: not a link, and not a hard link shared with another name.

    A shared file is not taken as current: the sync replaces it, so nothing it writes later goes through to the
    other name.

    Args:
        target: The path.

    Returns:
        True for a regular file with one name.
    """
    try:
        info = os.lstat(target)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and not _is_link(info) and info.st_nlink <= 1


def _extended_path(target: str) -> str:
    """
    The path a listing and a removal are made through: on Windows the extended-length (``\\\\?\\``) form.

    Without it Windows trims trailing dots and spaces from the last part of a path, so a removal of ``schema\\...``
    acts on the schema folder itself, and a listing of it goes through whatever ``...`` is. Elsewhere the path as
    is.

    Args:
        target: An absolute path.

    Returns:
        The path to list or remove through.
    """
    if os.name != 'nt' or target.startswith('\\\\?\\'):
        return target
    if target.startswith('\\\\'):
        return '\\\\?\\UNC\\' + target[2:]
    return '\\\\?\\' + target


def _unsafe_entry_name(name: str) -> bool:
    """
    Whether a listed name cannot be addressed safely on Windows: one that ends in a dot or a space.

    Windows trims those from the last part of an ordinary path, so such an entry would be read, listed or removed
    as a different one. It is named and left alone on every platform, so both clients treat a workspace alike;
    no schema file the sync writes has such a name.

    Args:
        name: The entry's name in its folder's listing.

    Returns:
        True for a name the sync does not touch.
    """
    return name.endswith('.') or name.endswith(' ')


def _remove_entry(target: str, info: os.stat_result) -> None:
    """
    Remove one entry the sync owns, never following a link.

    A link is unlinked and what it points at stays; a folder is emptied the same way entry by entry (a link found
    deeper is unlinked too) and removed; anything else is deleted. What an entry is comes from its folder's
    listing, never from a path rebuilt from its name.

    Args:
        target: The entry's path (extended-length on Windows), built from its folder's listing.
        info: The entry's stat taken with no follow, from that listing.

    Raises:
        OSError: The platform refuses a removal (a locked file, a permission).
    """
    if _is_link(info):
        if getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_DIRECTORY', 0):
            # A Windows link to a folder or a junction: rmdir removes the link alone, never its target's contents
            os.rmdir(target)
        else:
            os.unlink(target)
    elif stat.S_ISDIR(info.st_mode):
        with os.scandir(target) as children:
            listed = [(child.path, child.stat(follow_symlinks=False)) for child in children]
        for child_path, child_info in listed:
            _remove_entry(child_path, child_info)
        os.rmdir(target)
    else:
        os.unlink(target)


def _reason(err: OSError) -> str:
    """The platform's reason for a refused removal, without the (extended-length) path it was made through."""
    return err.strerror if err.strerror else str(err)


def _check_catalog_folder(folder: str, expected_real: str) -> Optional[str]:
    """
    Why the sync must not run through one of its folders, or None when the folder is safe (or absent).

    Args:
        folder: ``<workspace>/.rocketride`` or its ``schema`` folder.
        expected_real: The path the folder must resolve to: the same relative path under the workspace's real path.

    Returns:
        The refusal, or None.
    """
    try:
        info = os.lstat(folder)
    except FileNotFoundError:
        return None
    if _is_link(info):
        return f'{folder} is a link; the service catalog is not synced through a link.'
    if not stat.S_ISDIR(info.st_mode):
        return f'{folder} is not a folder; the service catalog is not synced.'
    real = os.path.realpath(folder)
    same = (
        real.lower() == expected_real.lower() if os.name == 'nt' or sys.platform == 'darwin' else real == expected_real
    )
    if not same:
        return f'{folder} resolves to {real}, not {expected_real}; the service catalog is not synced through a link.'
    return None


def check_workspace_cache(workspace_root: str, on_progress: Optional[ProgressSink] = None) -> str:
    """
    The boundary every writer under ``.rocketride`` checks first (the catalog sync, ``rocketride init``).

    ``.rocketride`` and ``.rocketride/schema`` must each be a folder of its own, or absent. A link there, or a
    folder that resolves elsewhere, would carry every write and removal to where it points.

    Args:
        workspace_root: Workspace directory.
        on_progress: Told the refusal, if any.

    Returns:
        The workspace's absolute path.

    Raises:
        ServiceCatalogSyncRefused: Either folder is a link, not a folder, or resolves elsewhere.
    """
    root = os.path.abspath(workspace_root)
    real_root = os.path.realpath(root)
    for relative in (('.rocketride',), ('.rocketride', 'schema')):
        refusal = _check_catalog_folder(os.path.join(root, *relative), os.path.join(real_root, *relative))
        if refusal:
            (on_progress or (lambda line: None))(refusal)
            raise ServiceCatalogSyncRefused(refusal)
    return root


def _write_cache_file(target: str, content: bytes) -> bool:
    """
    Write one file the sync owns, whole or not at all, never through a link.

    The content goes to a new temporary file beside the target, created exclusively and flushed to disk, which is
    then renamed over the target. The rename replaces whatever has the target's name (a symlink, a hard link
    shared with a file elsewhere) instead of writing through it, and a write that fails leaves the previous file
    whole. A file of its own that already holds the content is not rewritten.

    Args:
        target: The file's path (its folder exists).
        content: The bytes.

    Returns:
        True when the file was written.

    Raises:
        OSError: The write or the rename failed; the temporary file is gone and the target is as it was.
    """
    if _is_own_file(target):
        with open(target, 'rb') as f:
            if f.read() == content:
                return False
    folder, base = os.path.split(target)
    temp = os.path.join(folder, f'.{base}.{os.getpid()}-{secrets.token_hex(4)}{_TEMP_SUFFIX}')
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(temp, flags, 0o644)
    try:
        with open(fd, 'wb', closefd=True) as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise
    return True


def _pid_alive(pid: Any) -> bool:
    """
    Whether a process of this id runs on this machine; True when that cannot be told.

    Args:
        pid: The process id a lock names.

    Returns:
        False only for a process known to be gone (or an id no process can have).
    """
    if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == 'nt':
        try:
            import ctypes

            kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
            # PROCESS_QUERY_LIMITED_INFORMATION; an id no process has is refused as an invalid parameter (87)
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return ctypes.get_last_error() != 87
            try:
                code = ctypes.c_ulong()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return True
                return code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except (OSError, AttributeError):
            return True
    try:
        # Signal 0 delivers nothing: it only asks whether the process exists (never used on Windows, where
        # os.kill terminates)
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _read_lock(lock_path: str) -> Optional[Dict[str, Any]]:
    """The lock's content (``{'pid', 'timestamp'}``), or None when it is gone or holds no such content."""
    try:
        with open(lock_path, 'r', encoding='utf-8') as f:
            parsed = json.loads(f.read(4096))
    except (OSError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _lock_is_stale(lock_path: str, holder: Optional[Dict[str, Any]]) -> bool:
    """
    Whether a lock found in place was left by a sync that is gone.

    Args:
        lock_path: The lock file.
        holder: Its content as read, or None when it could not be read as a lock.

    Returns:
        True when the lock is older than ``SERVICE_SYNC_LOCK_STALE`` or its process no longer runs. A lock that
        cannot be read counts as stale once it is older than the wait, so one still being written is never taken.
    """
    now = time.time()
    if holder is None:
        try:
            return now - os.lstat(lock_path).st_mtime > SERVICE_SYNC_LOCK_WAIT
        except OSError:
            return False
    timestamp = holder.get('timestamp')
    if not isinstance(timestamp, (int, float)) or isinstance(timestamp, bool):
        return True
    if now - timestamp / 1000 > SERVICE_SYNC_LOCK_STALE:
        return True
    return not _pid_alive(holder.get('pid'))


async def _acquire_sync_lock(lock_path: str, progress: ProgressSink) -> Dict[str, Any]:
    """
    Take the workspace's sync lock, waiting a little for another sync to finish and taking over a stale lock.

    Args:
        lock_path: ``.rocketride/services-sync.lock``.
        progress: Progress line sink.

    Returns:
        The lock's content as written, which :func:`_release_sync_lock` matches before removing it.

    Raises:
        ServiceCatalogSyncRefused: Another sync of the workspace still holds the lock after the wait.
    """
    deadline = time.monotonic() + SERVICE_SYNC_LOCK_WAIT
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
    while True:
        mine = {'pid': os.getpid(), 'timestamp': int(time.time() * 1000)}
        try:
            fd = os.open(lock_path, flags, 0o644)
        except FileExistsError:
            holder = _read_lock(lock_path)
            # Taken over only if it is still the lock judged stale: another sync may have taken it meanwhile
            if _lock_is_stale(lock_path, holder) and _read_lock(lock_path) == holder:
                try:
                    os.unlink(lock_path)
                    continue
                except FileNotFoundError:
                    continue
                except OSError:
                    pass
            if time.monotonic() >= deadline:
                pid = holder.get('pid') if holder else None
                message = (
                    f'Another sync of this workspace is running (process {"unknown" if pid is None else pid}); '
                    'the service catalog was not synced.'
                )
                progress(message)
                raise ServiceCatalogSyncRefused(message) from None
            await asyncio.sleep(SERVICE_SYNC_LOCK_RETRY)
            continue
        with open(fd, 'w', encoding='utf-8', closefd=True) as f:
            f.write(json.dumps(mine))
        return mine


def _release_sync_lock(lock_path: str, mine: Dict[str, Any]) -> None:
    """Remove the sync lock, if it is still the one this sync wrote (a stale takeover may have replaced it)."""
    if _read_lock(lock_path) == mine:
        with contextlib.suppress(OSError):
            os.unlink(lock_path)


async def sync_service_catalog(
    workspace_root: str,
    services: Dict[str, Any],
    fetch_service: ServiceFetcher,
    on_progress: Optional[ProgressSink] = None,
    *,
    engine_version: Optional[int] = None,
) -> ServiceCatalogSyncResult:
    """
    Sync the services catalog + per-component schemas into .rocketride/.

    The workspace is a cache of what the server serves, keyed by each
    node's digest (``sha256`` on the list entry). A node's full definition
    is fetched, one node per request and at most
    ``SERVICE_FETCH_CONCURRENCY`` at a time, only when it has no schema
    file, the sidecar (``.rocketride/services-sync.json``) has no record
    of it, its digest differs from the recorded one, the list version it
    was fetched under differs from the list's ``version`` (an engine
    upgrade can change an expansion without changing a digest), or the
    list gives it no digest (a server that predates the digests). Every
    other schema file is left untouched. A node whose fetch fails keeps
    its schema file and its old record, so the next sync retries it.

    The sidecar records, per node, the digest of the version the server
    actually served (the ``sha256`` the single-node answer carries; the
    list's digest from a server that sends none) and the list version it
    was fetched under; its top-level ``version`` is the list's only when
    no node failed.

    The sync owns three things and nothing else: the schema folder, which
    after a sync holds exactly what the server serves (one file per node,
    every older file and folder removed, a link unlinked and never
    followed; an entry the platform will not let go of is named and the
    sync goes on), and ``services-catalog.json`` (name, classType,
    first-sentence description, lanes, and the optional ``invoke`` and
    ``sha256``) and ``services-sync.json``, both rewritten whole from the
    list each run. Nothing else under ``.rocketride/`` or in the workspace
    is touched but the sync's lock file (``services-sync.lock``), held
    while it runs so one workspace is synced by one process at a time.
    The sync never works through a link: a ``.rocketride`` or schema
    folder that is a link, or resolves outside its place in the workspace,
    is refused before anything is read, created, written or removed; an
    entry whose name ends in a dot or a space is named and left alone; a
    node whose name is held by something that could not be removed fails,
    with nothing written to it; and every file is written whole to a
    temporary file and renamed over its target, which replaces a link or
    a hard link at the target instead of writing through it.

    The schema file is the fetched definition as served (less the digest
    that rides beside it, which the sidecar records): the node's
    configuration schema as ``get_service(name)`` answers it for this
    connection, which is what anything writing a ``.pipe`` — a generator,
    a builder, an agent — reads to know what a component takes.

    Args:
        workspace_root: Workspace directory.
        services: The services map from the client's ``get_services()``.
        fetch_service: Asks the server for one node's full definition (``client.get_service``).
        on_progress: Progress line sink.
        engine_version: The list's ``version``.

    Returns:
        What the sync did (also told to ``on_progress`` in one summary line).

    Raises:
        ServiceCatalogSyncRefused: ``.rocketride`` or its schema folder is a link, not a folder, or resolves
            elsewhere, or another sync of the workspace holds its lock; the reason is also sent to
            ``on_progress``, and nothing was touched.
    """
    progress = on_progress or (lambda line: None)
    # step: the boundary, before anything is read, created, written or removed
    workspace_root = check_workspace_cache(workspace_root, progress)
    cache_dir = os.path.join(workspace_root, '.rocketride')
    schema_dir = os.path.join(cache_dir, 'schema')
    lock_path = os.path.join(cache_dir, SERVICES_SYNC_LOCK_FILE)
    os.makedirs(cache_dir, exist_ok=True)

    # step: one sync of a workspace at a time, across processes: two would read one record and each write files
    # the other's record does not describe
    mine = await _acquire_sync_lock(lock_path, progress)
    try:
        os.makedirs(schema_dir, exist_ok=True)
        return await _sync_locked(cache_dir, schema_dir, services, fetch_service, progress, engine_version)
    finally:
        _release_sync_lock(lock_path, mine)


async def _sync_locked(
    cache_dir: str,
    schema_dir: str,
    services: Dict[str, Any],
    fetch_service: ServiceFetcher,
    progress: ProgressSink,
    engine_version: Optional[int],
) -> ServiceCatalogSyncResult:
    """
    The sync itself, run while the workspace's sync lock is held (see :func:`sync_service_catalog`).

    Args:
        cache_dir: ``<workspace>/.rocketride``, checked and present.
        schema_dir: Its schema folder, checked and present.
        services: The services map from the list.
        fetch_service: Asks the server for one node's full definition.
        progress: Progress line sink.
        engine_version: The list's ``version``.

    Returns:
        What the sync did.
    """
    sidecar_path = os.path.join(cache_dir, SERVICES_SYNC_FILE)
    skipped: List[str] = []

    # step: a temporary file a sync that stopped half-way left beside the catalog or the sidecar
    with os.scandir(cache_dir) as listing:
        leftovers = [entry.path for entry in listing if entry.name.endswith(_TEMP_SUFFIX)]
    for leftover in leftovers:
        if _is_own_file(leftover):
            with contextlib.suppress(OSError):
                os.unlink(leftover)

    recorded_version, recorded_nodes = _read_sync_record(sidecar_path)

    # step: the schema file each component the list names is written to
    expected = set()
    schema_paths: Dict[str, str] = {}
    for name in services:
        safe_name = _sanitize_service_name(name)
        schema_path = os.path.join(schema_dir, f'{safe_name}.json')
        # Defense-in-depth after sanitization: the resolved path must stay
        # strictly inside the schema directory
        if not os.path.abspath(schema_path).startswith(os.path.abspath(schema_dir) + os.sep):
            progress(f'Skipped schema write for unsafe service name: {name}')
            skipped.append(name)
            continue
        expected.add(f'{safe_name}.json')
        schema_paths[name] = schema_path

    # step: the folder holds exactly what the server serves. Every direct
    # child that is not an expected schema FILE goes, by its name from the
    # listing: a file of a node no longer served (a rename leaves one), a
    # stray file, a temporary file a stopped sync left, a folder with
    # everything in it, a link (never followed), and an expected name
    # present as a folder. An older entry left beside the current ones
    # would be read as a node the server serves.
    # What each entry is comes from the listing itself, never from a path rebuilt from its name; the listing and
    # the removals go through the extended-length path on Windows, so no trimmed name can stand for another entry
    removed = 0
    blocked: Set[str] = set()
    with os.scandir(_extended_path(schema_dir)) as listing:
        entries = [(entry.name, entry.path, entry.stat(follow_symlinks=False)) for entry in listing]
    for entry_name, target, info in entries:
        if _unsafe_entry_name(entry_name):
            progress(
                f"Skipped '{entry_name}' in .rocketride/schema: a name that ends in a dot or a space cannot be "
                'removed safely on Windows; remove it by hand.'
            )
            skipped.append(entry_name)
            continue
        if entry_name in expected and stat.S_ISREG(info.st_mode) and not _is_link(info):
            continue
        try:
            _remove_entry(target, info)
            removed += 1
        except OSError as err:
            # One entry the platform will not let go of (locked, a permission) does not stop the sync
            progress(f'Could not remove {entry_name} from .rocketride/schema ({_reason(err)}).')
            if entry_name in expected:
                # Something that is not a schema file holds a node's name: nothing is written through it
                blocked.add(entry_name)

    # step: decide per component whether its schema file is current
    to_fetch: List[str] = []
    fetched: Set[str] = set()
    failed: Set[str] = set()
    served: Dict[str, str] = {}
    for name, schema_path in schema_paths.items():
        if os.path.basename(schema_path) in blocked:
            # A write would go through whatever holds the name (a link it could not unlink): the node fails
            failed.add(name)
            progress(f'Could not write the schema file of {name}: what holds its name could not be removed.')
            continue
        digest = _digest_of(services[name])
        record = recorded_nodes.get(name)
        if (
            not digest
            or not record
            or record['sha256'] != digest
            or record.get('version') != engine_version
            or not _is_own_file(schema_path)
        ):
            to_fetch.append(name)

    # step: fetch the stale components, a few at a time
    pending = iter(to_fetch)

    async def worker() -> None:
        # Each worker takes the next name until none is left; the iterator is shared, and the event loop runs
        # one worker at a time between awaits, so no name is taken twice
        for name in pending:
            schema_path = schema_paths[name]
            reason = 'the server returned no definition'
            written = False
            try:
                definition = await fetch_service(name)
                if isinstance(definition, dict):
                    # The digest of the version the server served rides beside the definition: it is recorded,
                    # not written, so the schema file is the definition as served
                    served_digest = _digest_of(definition)
                    if served_digest:
                        definition = {key: value for key, value in definition.items() if key != 'sha256'}
                    # Inside the try: a write the platform refuses (a folder that would not go) fails this
                    # node alone, not the sync, and leaves its previous file whole
                    _write_cache_file(schema_path, json.dumps(definition, indent=2).encode('utf-8'))
                    if served_digest:
                        served[name] = served_digest
                    written = True
            except Exception as err:  # noqa: BLE001 - one node that cannot be fetched is named, not fatal
                reason = str(err)
            if written:
                fetched.add(name)
            else:
                failed.add(name)
                kept = 'kept its previous schema file' if _is_own_file(schema_path) else 'it has no schema file'
                progress(f'Could not fetch the definition of {name} ({reason}); {kept}.')

    await asyncio.gather(*(worker() for _ in range(min(SERVICE_FETCH_CONCURRENCY, len(to_fetch)))))

    # step: the master catalog
    catalog = []
    for name, definition in services.items():
        entry: Dict[str, Any] = {
            'name': name,
            'classType': definition.get('classType', []),
            'description': _first_sentence(definition.get('description')),
            'lanes': definition.get('lanes', {}),
        }
        if definition.get('invoke') is not None:
            entry['invoke'] = definition['invoke']
        digest = _digest_of(definition)
        if digest:
            entry['sha256'] = digest
        catalog.append(entry)
    _write_cache_file(os.path.join(cache_dir, 'services-catalog.json'), json.dumps(catalog, indent=2).encode('utf-8'))

    # step: the sidecar, last: for each node whose file is current, the
    # digest of the version written (the served one when the server sends
    # it, so a list read before a publish never names newer bytes) and the
    # list version it was fetched under; a failed node keeps its old record,
    # so it differs next time and the node is fetched again
    nodes: Dict[str, Dict[str, Any]] = {}
    for name in schema_paths:
        if name in failed:
            if name in recorded_nodes:
                nodes[name] = recorded_nodes[name]
            continue
        if name in fetched:
            digest = served.get(name) or _digest_of(services[name])
            if digest:
                nodes[name] = {'sha256': digest, 'version': engine_version}
        elif name in recorded_nodes:
            nodes[name] = recorded_nodes[name]
    # The top-level version is the list's only when no node failed: a reader that looks at it alone is never told
    # a catalog is current while a node still holds an older version's file
    version = engine_version if not failed else recorded_version
    _write_cache_file(sidecar_path, json.dumps({'version': version, 'nodes': nodes}, indent=2).encode('utf-8'))

    kept_count = len(schema_paths) - len(fetched) - len(failed)
    progress(
        f'Service catalog synced ({len(catalog)} components): {len(fetched)} fetched, {kept_count} kept, '
        f'{removed} removed, {len(failed)} failed.'
    )
    return {
        'fetched': len(fetched),
        'kept': kept_count,
        'removed': removed,
        'failed': sorted(failed),
        'skipped': sorted(skipped),
    }


def merge_stub_content(existing: str, stub_content: str) -> str:
    """
    Merge stub content into existing file content using the marker
    protocol: replace between markers when present, else append with a
    separator, else the stub alone.

    Args:
        existing: Current target file content ('' when absent).
        stub_content: The stub template (with or without markers).

    Returns:
        The merged file content.
    """
    has_markers = MARKER_BEGIN in stub_content and MARKER_END in stub_content
    if has_markers:
        begin = stub_content.index(MARKER_BEGIN)
        end = stub_content.index(MARKER_END) + len(MARKER_END)
        block = stub_content[begin:end]
    else:
        block = f'{MARKER_BEGIN}\n{stub_content}\n{MARKER_END}'

    if existing == '':
        return stub_content if has_markers else block + '\n'
    begin_idx = existing.find(MARKER_BEGIN)
    end_idx = existing.find(MARKER_END)
    if begin_idx != -1 and end_idx != -1 and end_idx > begin_idx:
        # Replace the existing marked section
        return existing[:begin_idx] + block + existing[end_idx + len(MARKER_END) :]
    # Append with separator
    return existing.rstrip() + '\n\n' + block + '\n'


def strip_stub_content(content: str) -> str:
    """
    Remove the marked block (markers + content between) from a string.

    Args:
        content: The file content.

    Returns:
        The content without the managed block, whitespace-collapsed.
    """
    begin_idx = content.find(MARKER_BEGIN)
    end_idx = content.find(MARKER_END)
    if begin_idx == -1 or end_idx == -1 or end_idx <= begin_idx:
        return content
    before = content[:begin_idx]
    after = content[end_idx + len(MARKER_END) :]
    return re.sub(r'\n{3,}', '\n\n', before + after).strip()


def install_stub(workspace_root: str, stub_source: str, stub_target: str) -> bool:
    """
    Install one agent stub from the workspace's downloaded docs bundle.

    Reads ``.rocketride/docs/stubs/<stub_source>`` and merges it into
    ``<workspace>/<stub_target>`` via the marker protocol. Line-ending
    normalized change detection avoids dirtying the repo.

    Args:
        workspace_root: Workspace directory.
        stub_source: Stub filename inside the bundle's stubs/ dir.
        stub_target: Target path relative to the workspace root.

    Returns:
        True when the target was created or updated.

    Raises:
        RuntimeError: When the stub is not present in the docs bundle.
    """
    stub_path = os.path.join(workspace_root, '.rocketride', 'docs', 'stubs', stub_source)
    if not os.path.isfile(stub_path):
        raise RuntimeError(
            f'Stub {stub_source} is not present in the docs bundle — connect to a server to sync docs first'
        )
    with open(stub_path, 'r', encoding='utf-8') as f:
        stub_content = f.read()
    target_path = os.path.join(workspace_root, stub_target)
    existing = ''
    if os.path.isfile(target_path):
        with open(target_path, 'r', encoding='utf-8') as f:
            existing = f.read()
    merged = merge_stub_content(existing, stub_content)
    if merged.replace('\r\n', '\n') == existing.replace('\r\n', '\n'):
        return False
    os.makedirs(os.path.dirname(target_path) or '.', exist_ok=True)
    with open(target_path, 'w', encoding='utf-8') as f:
        f.write(merged)
    return True


def ensure_gitignore(workspace_root: str) -> bool:
    """
    Ensure the standard entries are git-ignored (the ``.env`` family, with
    the committed templates re-included). Creates ``.gitignore`` when
    absent; appends only missing entries.

    The re-includes (``!`` lines) must follow every ignore line that could
    match a template, as git's last match wins: when any ignore line is
    appended, all of the re-includes are appended after it, even those the
    file already holds earlier (a repeated line is harmless; a re-include
    left above a new ``.env.*`` would no longer apply).

    Args:
        workspace_root: Workspace directory.

    Returns:
        True when ``.gitignore`` was created or updated.
    """
    gitignore_path = os.path.join(workspace_root, '.gitignore')
    existing = ''
    if os.path.isfile(gitignore_path):
        with open(gitignore_path, 'r', encoding='utf-8') as f:
            existing = f.read()
    lines = [line.strip() for line in existing.splitlines()]
    ignores = [entry for entry in GITIGNORE_ENTRIES if not entry.startswith('!') and entry not in lines]
    negations = [entry for entry in GITIGNORE_ENTRIES if entry.startswith('!') and (ignores or entry not in lines)]
    missing = ignores + negations
    if not missing:
        return False
    next_content = (existing.rstrip() + '\n' + '\n'.join(missing) + '\n').lstrip('\n')
    with open(gitignore_path, 'w', encoding='utf-8') as f:
        f.write(next_content)
    return True
