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

# =============================================================================
# SEED NODES — edition-neutral seeding of the seeded nodes
#
# nodes.json is the SEED, as apps.json is for apps (seed_apps.py). The build
# writes it beside the node folders, under the seed root:
#
#   <engine_dir>/seed/nodes.json            one entry per definition file
#   <engine_dir>/seed/nodes/<moduleId>/     the node's folder
#
# Each entry becomes ONE ordinary rail row (kind 'node', state 'ready', the
# entry as metadata.manifest, and metadata.node: the node's id, folder, digest,
# definition file name, summary and credential declaration) plus ONE public
# publish binding. The version holds, in the store:
#
#   <content dir>/package.rrnode    the node's folder as a package: what a
#                                   run downloads and unpacks into its nodes/
#   <content dir>/dist/<file>       the files a browser is served: the
#                                   definition, the readme and the icons;
#                                   and the node's requirement and override
#                                   files (requirement*.txt, overrides.txt),
#                                   which the server hands a run in its task
#                                   file before the run has any node
#
# A folder can hold several definitions (tool_google_workspace defines Gmail,
# Calendar and more), so several ids can carry the same folder's package.
#
# Everything runs through the account's upper-level deploy and publish
# functions, so the same code seeds the SaaS database edition and the OSS
# file edition. Who runs it differs: the saas:seed tool on SaaS, the server's
# start on OSS.
# =============================================================================

"""Edition-neutral seeding of the seeded nodes from nodes.json."""

import asyncio
import hashlib
import inspect
import io
import json
import os
import sys
import time
import uuid
import zipfile
import zlib
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Any, AsyncIterator, Awaitable, Callable, Dict, FrozenSet, List, Optional

from rocketlib import debug, warning

from ai.common.node_packages import content_digest, is_requirement_file, pack, requirements_digest

from .seed_apps import (
    PUBLIC_AUDIENCE,
    SEED_COMMENT,
    _tree_files,
    manifest_changed,
    public_serves_user_deploy,
    seed_manifest_entries,
    seed_root,
)

# The artifact kind of a node on the rail.
KIND = 'node'

# The file names a browser is served from a node version: its readme, and
# (by extension) its icons. The definition file the entry names is served too.
_README = 'README.md'
_IMAGE_SUFFIXES = ('.svg', '.png', '.jpg', '.jpeg', '.gif', '.webp')

# Never part of a node: what an interpreter that once imported the folder left.
_PYCACHE = '__pycache__'

# The marker at the top of a packed node: ``{"name": <folder>}``.
MARKER_FILE = '.rrnode'

# Bounded concurrency for the startup manifest walk (remote store GETs + zip checks).
_SEED_CONCURRENCY = 16


def _supports_kwarg(fn: Any, name: str) -> bool:
    """Whether ``fn`` accepts keyword argument ``name`` (or arbitrary ``**kwargs``)."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return False
    return name in params or any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())


# Cross-process seed lock lease, wait bound, and poll interval (seconds).
_SEED_LOCK_TTL = 60.0
_SEED_LOCK_WAIT = 60.0
_SEED_LOCK_POLL = 0.05


# =============================================================================
# MANIFEST DISCOVERY
# =============================================================================


def load_manifest_entries() -> List[Dict[str, Any]]:
    """
    Read ``<engine_dir>/seed/nodes.json`` and return its node entries.

    Returns:
        The manifest's entry list ([] when the manifest is empty).

    Raises:
        FileNotFoundError: If nodes.json cannot be found (broken build).
    """
    return seed_manifest_entries(os.path.join(seed_root(), 'nodes.json'), 'nodes')


def seeded_node_ids() -> FrozenSet[str]:
    """Return the node ids declared in ``seed/nodes.json``, or empty when no manifest is present."""
    try:
        entries = load_manifest_entries()
    except FileNotFoundError:
        return frozenset()
    return frozenset(str(entry['id']) for entry in entries if entry.get('id'))


# =============================================================================
# THE NODE FOLDER — its files, its digest, its package
# =============================================================================


def _local_node_root(module_id: str) -> str:
    """Where the build puts a node's seed: ``<engine_dir>/seed/nodes/<module_id>/``."""
    return os.path.join(seed_root(), 'nodes', module_id)


def local_node_files(module_id: str) -> Dict[str, bytes]:
    """
    The files of a node's seed folder, keyed by their path inside the node.

    Read once per seed: the digest, the package and the served files all come
    from the same bytes.

    Args:
        module_id: The node's folder name.

    Returns:
        ``{path with '/' separators: bytes}``; ``{}`` when there is no folder.

    Raises:
        OSError: When the folder or one of its files cannot be read: a seed
            must not record a digest that misses a file the node ships.
    """
    root = _local_node_root(module_id)
    if not os.path.isdir(root):
        return {}
    files: Dict[str, bytes] = {}
    for rel, abs_path in _tree_files(root):
        if _PYCACHE in rel.split('/'):
            continue
        with open(abs_path, 'rb') as handle:
            files[rel] = handle.read()
    if files:
        # The package's marker, as the build writes it into a packed node
        # (nodes/scripts/tasks.js packageNode): with it the digest here is the
        # one the build computes for the same folder
        files[MARKER_FILE] = json.dumps({'name': module_id}, separators=(',', ':')).encode('utf-8')
    return files


def node_digest(files: Dict[str, bytes]) -> Optional[str]:
    """
    The digest of a node's files, or None when there are none.

    The one ``node_packages.content_digest`` gives: a run compares it with the
    digest of the copy in its ``nodes/`` folder to decide whether to download.

    Args:
        files: ``local_node_files``'s result.

    Returns:
        The digest, or None for a node with no files to seed from.
    """
    return content_digest(files) if files else None


def served_files(entry: Dict[str, Any], files: Dict[str, bytes]) -> Dict[str, bytes]:
    """
    The files of a node kept apart from its package: what a browser is served, and its requirement files.

    A browser is served the definition, the readme and the icons. The requirement and override files
    (``requirement*.txt``, ``overrides.txt``, at any depth, under the same path) are kept beside them for
    the server: it writes them into a run's task file (``node_store.requirement_files``), so the run can
    install before it has downloaded a node.

    The node's code is not among them. It travels in the package, which only
    a run is handed.

    Args:
        entry: The node's nodes.json entry; ``services`` names its definition file.
        files: ``local_node_files``'s result.

    Returns:
        ``{path: bytes}`` of that subset, each file's bytes as the folder holds them.
    """
    definition = str(entry.get('services') or '')
    served: Dict[str, bytes] = {}
    for rel, data in files.items():
        if rel in (definition, _README) or rel.lower().endswith(_IMAGE_SUFFIXES) or is_requirement_file(rel):
            served[rel] = data
    return served


def node_summary_of(entry: Dict[str, Any], files: Dict[str, bytes]) -> Dict[str, Any]:
    """
    What a seeded node's rail row holds of its definition: its summary, and its credential declaration.

    The list of the nodes a caller is served is built from the summaries alone, and the credential types
    from the declarations alone (``ai.common.node_summary``). The definition itself stays in the version's
    ``dist/`` files, where a lookup of the one node reads it. The engine expands the definition here: one
    it refuses fails the node's seed with the engine's sentence. A blocking engine call.

    Args:
        entry: The node's nodes.json entry; ``services`` names its definition file.
        files: ``local_node_files``'s result.

    Returns:
        ``{summary}``, with ``declaration`` when the definition's credentials block declares a form.

    Raises:
        ValueError: The definition file is missing from the folder or is not a JSON object, or the server's
            credentials block parser, which every validate and start runs, refuses its credentials block
            (``node_summary.refuse_bad_credentials``).
        Exception: The engine refuses the definition.
    """
    from ai.common.node_summary import declaration_of, entry_of, refuse_bad_credentials, summary_of

    name = str(entry.get('services') or '')
    if name not in files:
        raise ValueError(f'{entry.get("moduleId")}: definition file {name!r} is not in the node folder')
    # A definition may carry comments, as every services.json does. Imported here: the module is
    # imported for its constants before the server's requirements are resolved
    import json5

    definition = json5.loads(files[name].decode('utf-8'))
    if not isinstance(definition, dict):
        raise ValueError(f'{entry.get("moduleId")}/{name} is not a JSON object')
    icon_svg: Optional[str] = None
    icon = definition.get('icon')
    if isinstance(icon, str) and icon.lower().endswith('.svg') and icon in files:
        # utf-8-sig: an icon file may carry a BOM. A file that is not UTF-8 text is no icon: the node is
        # seeded without one, as the engine's own catalogue lists it (services_catalog._read_icon)
        try:
            icon_svg = files[icon].decode('utf-8-sig')
        except UnicodeDecodeError as exc:
            warning(f'[seed_nodes] {entry.get("moduleId")}/{icon} is not UTF-8 text and is not carried: {exc}')
    listed = entry_of(definition)
    record: Dict[str, Any] = {'summary': summary_of(listed, icon_svg)}
    # A credentials block every validate and start refuses fails the seed as one the engine refuses does, so the
    # version before stays bound
    refuse_bad_credentials(definition, listed)
    declaration = declaration_of(definition)
    if declaration is not None:
        record['declaration'] = declaration
    return record


# =============================================================================
# THE PRIMITIVE — mint one seed version, store its package and served files
# =============================================================================


def seed_artifact_of(entry: Dict[str, Any], digest: str) -> Dict[str, Any]:
    """
    The kind='node' artifact record of one nodes.json entry.

    Args:
        entry: The nodes.json entry.
        digest: The digest of the node's files.

    Returns:
        The artifact, in the shape an uploaded node's has (``cmd_deploy``).
    """
    node_id = str(entry['id'])
    return {
        'kind': KIND,
        'nodeId': node_id,
        'module': str(entry['moduleId']),
        'sha256': digest,
        'name': str(entry.get('name') or node_id),
    }


async def _write_version_files(
    org_id: str, registered: Dict[str, Any], package: bytes, served: Dict[str, bytes]
) -> None:
    """
    Store a seeded version's package and the files kept apart from it.

    Args:
        org_id: The owning org.
        registered: The version's registry entry (its ``artifactPath`` names where).
        package: The node's package.
        served: ``served_files``'s result, written under the version's ``dist/``: the definition, the
            readme, the icons, and the node's requirement and override files.
    """
    from ai.account.deployment_backend import artifact_content_dir
    from ai.account.node_deploy import write_package
    from ai.account.store import Store

    # The package, where read_package finds it for a run
    await write_package(org_id, org_id, registered, package)

    # The served files and the requirement files, in the version's dist/ tree as an app's bundle is
    dest_root = f'{artifact_content_dir(str(registered.get("artifactPath") or ""))}/dist'
    store = Store.instance()._store
    for rel, data in served.items():
        await store.write_bytes(f'{dest_root}/{rel}', data)


async def mint_seed_version(
    account: Any,
    org_id: str,
    name: str,
    artifact: Dict[str, Any],
    metadata: Dict[str, Any],
    actor: Dict[str, Any],
    digest: str,
    write_files: Callable[[Dict[str, Any]], Awaitable[Any]],
    what: str,
    *,
    lease: Optional['SeedLease'] = None,
) -> Dict[str, Any]:
    """
    Mint one seed entry as a fresh, pre-approved rail version, its files stored beside it.

    The one mint of the node and pipeline seeders. Registers the version
    (born 'ready', its build 'seeding'), stores its files (``write_files``),
    then stamps its build 'ok' with the digest it was seeded from. A store
    write that fails stamps the build FAILED before the error goes on. Either
    way a version whose files are not all stored never reads as current
    (``seed_build_current``), also when the process stops between the two
    writes: it is never bound and the next seed mints a new one.

    Args:
        account: The active Account (either edition).
        org_id: Owning org: the platform org on SaaS, 'local' on OSS.
        name: The registry name.
        artifact: The version's artifact.
        metadata: The version's metadata, without its ``build`` (this stamps it).
        actor: Audit actor for the registry rows.
        digest: The digest of the files the version is seeded from.
        write_files: Stores the version's files, given its registry entry.
        what: The kind of seed, for the failure stamp (``node``, ``pipe``).
        lease: Optional active ``SeedLease`` fenced before registry mutations.

    Returns:
        The new registry entry.
    """
    active_lease = lease or _active_lease_for(org_id, name)

    async def publish_guard(_meta: Optional[Dict[str, Any]]) -> None:
        """The mint's fence, inside the registry's write: the lease is still this seeder's."""
        if active_lease is not None:
            await active_lease.ensure_held()

    # Not 'ok' until the files are stored: a process that stops before then leaves no version that
    # the next seed would take for a complete one and bind
    seeding = {**metadata, 'build': {'status': 'seeding', 'seeded': True}}
    guarded_publish = getattr(account, 'deployments_publish_guarded', None)
    if callable(guarded_publish):
        registered = await guarded_publish(
            org_id, name, artifact, actor, publish_guard, comment=SEED_COMMENT, metadata=seeding, state='ready'
        )
    else:
        await publish_guard(None)
        registered = await account.deployments_publish(
            org_id, name, artifact, actor, comment=SEED_COMMENT, metadata=seeding, state='ready'
        )
    mine = int(registered.get('version', 0))
    try:
        await write_files(registered)
    except Exception as exc:
        broken = {
            'status': 'failed',
            'seeded': True,
            'errors': [f'seed {what} copy failed: {exc}'],
            'endedAt': time.time(),
        }
        try:
            await account.deployments_set_build(org_id, name, mine, broken)
        except Exception as stamp_exc:
            debug(f'[seed] {name}: failed-build stamp failed: {stamp_exc}')
        registered.setdefault('metadata', {})['build'] = broken
        raise
    build: Dict[str, Any] = {'status': 'ok', 'seeded': True, 'endedAt': time.time(), 'bundleSha256': digest}

    async def ok_guard(meta: Optional[Dict[str, Any]]) -> None:
        """The fence on 'ok', inside the registry's write: the lease is held and no newer live seed was minted.

        A newer seed that failed does not count: it carries ``seeded`` too, but
        refusing on it would leave this complete mint at 'seeding'.
        """
        if active_lease is not None:
            await active_lease.ensure_held()
        for row in (meta or {}).get('versions', ()):
            row_build = (row.get('metadata') or {}).get('build') if isinstance(row.get('metadata'), dict) else None
            if (
                int(row.get('version', 0)) > mine
                and isinstance(row_build, dict)
                and row_build.get('seeded')
                and row_build.get('status') != 'failed'
                and row.get('state') != 'failed'
            ):
                raise SeedLeaseLostError(f'{name}: seed v{row.get("version")} was minted after v{mine}')

    # An expired lease holder must never mark a stale mint complete
    guarded_build = getattr(account, 'deployments_set_build_guarded', None)
    if callable(guarded_build):
        await guarded_build(org_id, name, mine, build, ok_guard)
    else:
        await ok_guard(None)
        await account.deployments_set_build(org_id, name, mine, build)
    registered.setdefault('metadata', {})['build'] = build
    return registered


async def seed_node(
    account: Any, org_id: str, entry: Dict[str, Any], actor: Dict[str, Any], files: Dict[str, bytes], digest: str
) -> Dict[str, Any]:
    """
    Mint one nodes.json entry as a fresh, pre-approved rail version (``mint_seed_version``).

    The version stores the node's package and its served files.

    Args:
        account: The active Account (either edition).
        org_id: Owning org: the platform org on SaaS, 'local' on OSS.
        entry: One nodes.json entry.
        actor: Audit actor for the registry rows.
        files: ``local_node_files``'s result for the entry's folder.
        digest: ``node_digest(files)``.

    Returns:
        The new registry entry.
    """
    node_id = str(entry['id'])
    module_id = str(entry['moduleId'])
    # The summary and the declaration, from the definition as the engine expands it (a blocking call)
    node = {
        'nodeId': node_id,
        'module': module_id,
        'sha256': digest,
        'requirementsSha256': requirements_digest(files),
        'definition': str(entry.get('services') or ''),
        **(await asyncio.to_thread(node_summary_of, entry, files)),
    }

    async def write_files(registered: Dict[str, Any]) -> None:
        await _write_version_files(org_id, registered, pack(module_id, files), served_files(entry, files))

    return await mint_seed_version(
        account,
        org_id,
        node_id,
        seed_artifact_of(entry, digest),
        {'manifest': dict(entry), 'node': node},
        actor,
        digest,
        write_files,
        'node',
    )


# =============================================================================
# ONE ENTRY — current check, mint, bind
# =============================================================================


def newest_seed(rows: Optional[List[Dict[str, Any]]]) -> Optional[Dict[str, Any]]:
    """
    The newest seed version among a name's rail rows, or None when the platform never seeded it.

    A user's own deploy of the name is never a seed row, so it is never what a seed compares with.

    Args:
        rows: The name's rail rows, newest first (``deployments_versions``).

    Returns:
        The newest row whose comment is ``SEED_COMMENT``, or None.
    """
    return next((row for row in rows or [] if row.get('comment') == SEED_COMMENT), None)


def seed_build_current(row: Dict[str, Any], digest: str) -> bool:
    """
    Whether a seed version's files are all stored and were seeded from the files that give ``digest``.

    Args:
        row: A seed version's rail row.
        digest: The digest of the files this build seeds from.

    Returns:
        True when its build is 'ok' and records ``digest``.
    """
    metadata = row.get('metadata') if isinstance(row.get('metadata'), dict) else {}
    build = metadata.get('build') if isinstance(metadata.get('build'), dict) else {}
    return str(build.get('status') or '') == 'ok' and build.get('bundleSha256') == digest


def _seed_is_current(row: Dict[str, Any], entry: Dict[str, Any], digest: str) -> bool:
    """
    Whether a seed row records this entry and this folder, with its files stored.

    Args:
        row: The newest seed row of the node.
        entry: The nodes.json entry.
        digest: The digest of the node's files.

    Returns:
        True when the row needs no new version.
    """
    metadata = row.get('metadata') if isinstance(row.get('metadata'), dict) else {}
    if manifest_changed(metadata, entry):
        return False
    # A row that holds no summary of the node was seeded in an older shape: it is seeded again
    node = metadata.get('node') if isinstance(metadata.get('node'), dict) else {}
    if not isinstance(node.get('summary'), dict):
        return False
    return seed_build_current(row, digest)


def _package_matches(data: bytes, module_id: str, files: Dict[str, bytes]) -> bool:
    """Whether ``data`` is a valid zip rooted at ``module_id/`` holding ``files`` unchanged."""
    prefix = f'{module_id}/'
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if any(not entry.filename.startswith(prefix) for entry in entries):
                return False
            expected_dirs = {prefix}
            for rel in files:
                parts = rel.split('/')[:-1]
                for idx in range(1, len(parts) + 1):
                    expected_dirs.add(f'{prefix}{"/".join(parts[:idx])}/')
            file_entries = []
            for entry in entries:
                if entry.is_dir():
                    if entry.filename not in expected_dirs or entry.flag_bits & 0x1:
                        return False
                else:
                    file_entries.append(entry)
            if len(file_entries) != len(files):
                return False
            seen = set()
            for entry in file_entries:
                rel = entry.filename[len(prefix) :]
                expected = files.get(rel)
                if (
                    expected is None
                    or rel in seen
                    or entry.flag_bits & 0x1
                    or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                    or entry.file_size != len(expected)
                ):
                    return False
                with archive.open(entry) as stream:
                    if stream.read(len(expected) + 1) != expected:
                        return False
                seen.add(rel)
            return len(seen) == len(files)
    except (
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        zlib.error,
        EOFError,
        KeyError,
        OSError,
        ValueError,
        RuntimeError,
        NotImplementedError,
    ):
        return False


async def _stored_package_intact(org_id: str, row: Dict[str, Any], module_id: str, files: Dict[str, bytes]) -> bool:
    """Whether a seed row's stored ``package.rrnode`` exists and holds ``files`` intact."""
    from ai.account.node_deploy import read_package
    from ai.account.store import StorageNotFoundError

    try:
        data = await read_package({'orgId': org_id, 'artifactPath': row.get('artifactPath')})
    except (StorageNotFoundError, FileNotFoundError, ValueError):
        return False
    return await asyncio.to_thread(_package_matches, data, module_id, files)


class SeedLeaseLostError(RuntimeError):
    """Raised when a seeder's lease expired or was reclaimed before a registry or binding write."""


class SeedLease:
    """Renewable, CAS-fenced handle for an active ``seed_lock`` lease."""

    def __init__(self, store: Any, path: str, org_id: str, name: str, token: str, ttl: float) -> None:
        self._store = store
        self._path = path
        self.org_id = org_id
        self._name = name
        self.token = token
        self._ttl = ttl
        self._lost = False
        self._lock = asyncio.Lock()

    def _payload(self) -> bytes:
        return json.dumps({'token': self.token, 'expiresAt': time.time() + self._ttl}).encode('utf-8')

    async def renew(self) -> bool:
        """Atomically extend this lease if it is still held and unexpired; return False once lost."""
        from ai.account.store import StorageNotFoundError, VersionMismatchError

        async with self._lock:
            if self._lost:
                return False
            try:
                raw, cas_version = await self._store.read_file_with_metadata(self._path)
                parsed = json.loads(raw)
            except (StorageNotFoundError, ValueError, TypeError):
                self._lost = True
                return False
            if not isinstance(parsed, dict) or parsed.get('token') != self.token:
                self._lost = True
                return False
            try:
                expires_at = float(parsed.get('expiresAt', 0))
            except (ValueError, TypeError):
                self._lost = True
                return False
            if time.time() >= expires_at:
                self._lost = True
                return False
            try:
                await self._store.write_object_if_version(self._path, self._payload(), cas_version)
                return True
            except (VersionMismatchError, StorageNotFoundError):
                self._lost = True
                return False

    async def ensure_held(self) -> None:
        """Verify ownership via CAS renewal right before committing; raise ``SeedLeaseLostError`` if lost."""
        if not await self.renew():
            raise SeedLeaseLostError(f'{self._name}: seed lease lost before commit')


_ACTIVE_SEED_LEASE: ContextVar[Optional[SeedLease]] = ContextVar('_ACTIVE_SEED_LEASE', default=None)


def _active_lease_for(org_id: str, name: str) -> Optional[SeedLease]:
    """Return the current task's active ``SeedLease`` when it covers ``(org_id, name)``."""
    lease = _ACTIVE_SEED_LEASE.get()
    if lease is not None and lease.org_id == org_id and lease._name == name:
        return lease
    return None


@asynccontextmanager
async def seed_lock(org_id: str, kind: str, name: str) -> AsyncIterator[SeedLease]:
    """
    Serialize seeding of one ``(org_id, kind, name)`` entry across processes sharing the store.

    Claims a renewable lease file via ``write_bytes_if_absent`` under the org's ``.deployments``
    system tree (a flat file, so ``_project_ids`` directory listings and per-project directories for
    unoffered nodes are untouched). Expired leases are reclaimed atomically via ``write_object_if_version``,
    and a background heartbeat renews the lease while active. Callers fence critical mutations with
    ``await lease.ensure_held()``.
    """
    from ai.account.store import StorageNotFoundError, Store, VersionMismatchError

    store = Store.instance().raw_store()
    filename = f'.seed-{kind}-{name}.lock'
    if len(filename.encode('utf-8')) > 255:
        filename = f'.seed-{kind}-{hashlib.sha256(name.encode("utf-8")).hexdigest()[:32]}.lock'
    path = f'orgs/{org_id}/files/.deployments/{filename}'
    token = uuid.uuid4().hex
    ttl = _SEED_LOCK_TTL
    deadline = time.monotonic() + _SEED_LOCK_WAIT
    lease = SeedLease(store, path, org_id, name, token, ttl)

    async def _release() -> None:
        try:
            raw, cas_version = await store.read_file_with_metadata(path)
            if json.loads(raw).get('token') == token:
                await store.delete_file(path, expected_version=cas_version)
        except Exception as exc:
            debug(f'[seed] {name}: seed lock release skipped: {exc}')

    async def _acquire(coro: Awaitable[Any]) -> Any:
        task = asyncio.ensure_future(coro)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            try:
                await task
            except Exception:
                pass
            await _release()
            raise

    while True:
        if await _acquire(store.write_bytes_if_absent(path, lease._payload())):
            break
        try:
            raw, cas_version = await store.read_file_with_metadata(path)
        except StorageNotFoundError:
            continue
        try:
            expires_at = float(json.loads(raw).get('expiresAt', 0))
        except (ValueError, TypeError, AttributeError):
            expires_at = 0.0
        if time.time() >= expires_at:
            try:
                await _acquire(store.write_object_if_version(path, lease._payload(), cas_version))
                break
            except (VersionMismatchError, StorageNotFoundError):
                continue
        if time.monotonic() >= deadline:
            raise TimeoutError(f'{name}: timed out waiting for seed lock')
        await asyncio.sleep(_SEED_LOCK_POLL)

    renew_interval = max(ttl / 3.0, 0.02)
    stop_renewal = asyncio.Event()

    async def _renew_loop() -> None:
        while not stop_renewal.is_set():
            try:
                await asyncio.wait_for(stop_renewal.wait(), renew_interval)
                return
            except asyncio.TimeoutError:
                pass
            try:
                if not await lease.renew():
                    return
            except Exception as exc:
                debug(f'[seed] {name}: seed lease renewal error: {exc}')

    renew_task = asyncio.create_task(_renew_loop())
    ctx_token = _ACTIVE_SEED_LEASE.set(lease)
    try:
        yield lease
    finally:
        _ACTIVE_SEED_LEASE.reset(ctx_token)
        stop_renewal.set()
        try:
            await asyncio.shield(renew_task)
        except asyncio.CancelledError:
            try:
                await renew_task
            except BaseException:
                pass
            await _release()
            raise
        except Exception:
            pass
        await _release()


async def seed_public_current(
    account: Any, org_id: str, kind: str, name: str, rows: Optional[List[Dict[str, Any]]], version: int
) -> bool:
    """Whether ``@public`` already points at ``version`` or serves a user's own deploy."""
    public = await account.publish_get(org_id, kind, name, PUBLIC_AUDIENCE)
    return public is not None and (
        int(public.get('version') or 0) == version or public_serves_user_deploy(rows or [], public)
    )


async def bind_seed_public(
    account: Any,
    org_id: str,
    kind: str,
    name: str,
    rows: Optional[List[Dict[str, Any]]],
    version: int,
    snapshot: Dict[str, Any],
    actor: Dict[str, Any],
    *,
    lease: Optional[SeedLease] = None,
) -> bool:
    """
    Point the public audience of a seeded name at ``version``, unless it already serves ``>= version`` or a user's deploy.

    The binding is read here, at the write: one an admin disabled meanwhile stays disabled. The public
    binding is left alone while it serves a version someone deployed on purpose (``public_serves_user_deploy``)
    or a newer seed version already bound by another seeder.

    Args:
        account: The active Account (either edition).
        org_id: Owning org: the platform org on SaaS, 'local' on OSS.
        kind: The name's artifact kind (``node``, ``pipe``).
        name: The registry name.
        rows: The name's rail rows (the user deploys among them are looked for).
        version: The seed version to serve.
        snapshot: The binding's snapshot.
        actor: Audit actor for the binding row.
        lease: Optional active ``SeedLease`` fenced before writing the binding.

    Returns:
        True when the binding was written, False when it was left as it is.
    """
    active_lease = lease or _active_lease_for(org_id, name)

    async def guard(public: Optional[Dict[str, Any]]) -> Optional[str]:
        """The state to bind with, or None to leave the binding; fenced on the lease at the write itself."""
        if active_lease is not None:
            await active_lease.ensure_held()
        if public is not None:
            if int(public.get('version') or 0) >= version:
                return None
            if public_serves_user_deploy(rows or [], public):
                warning(
                    f'[seed_{kind}s] {name}: @public serves a non-seed deployment; platform seed v{version} left unbound'
                )
                return None
        return 'disabled' if public is not None and public.get('state') == 'disabled' else 'enabled'

    guarded_set = getattr(account, 'publish_set_guarded', None)
    if callable(guarded_set):
        # The check and the write are one compare-and-swap on the registry: a seeder that paused past
        # its lease finds the newer binding another seeder made, and leaves it
        written = await guarded_set(org_id, kind, name, PUBLIC_AUDIENCE, version, snapshot, actor, guard)
        return written is not None
    # An account without the guarded write: the check reads first, and a binding disabled after that read
    # still stays disabled where its publish_set can keep it so inside the write
    state = await guard(await account.publish_get(org_id, kind, name, PUBLIC_AUDIENCE))
    if state is None:
        return False
    kwargs: Dict[str, Any] = {'state': state}
    if _supports_kwarg(account.publish_set, 'preserve_disabled'):
        kwargs['preserve_disabled'] = True
    await account.publish_set(org_id, kind, name, PUBLIC_AUDIENCE, version, snapshot, actor, **kwargs)
    return True


async def seed_manifest_node(
    account: Any,
    org_id: str,
    entry: Dict[str, Any],
    actor: Dict[str, Any],
    *,
    files_cache: Optional[Dict[str, Dict[str, bytes]]] = None,
) -> bool:
    """
    Register one nodes.json entry: a rail version and its public binding.

    - No seed version yet: version 1, bound to the public audience.
    - The newest seed version records this entry and this folder: nothing,
      except restoring a public binding that is missing or was left on an
      older seed version.
    - The entry or the folder changed: the next version, and the public
      binding moves to it. Older versions stay.

    The public binding is left alone while it serves a version someone
    deployed on purpose: a build never repoints that.

    Args:
        account: The active Account (either edition).
        org_id: Owning org: the platform org on SaaS, 'local' on OSS.
        entry: One nodes.json entry.
        actor: Audit actor for the registry rows.

    Returns:
        True when a version was minted or a binding restored, False when nothing was done.

    Raises:
        RuntimeError: The version lookup failed. A failed lookup must not read
            as an empty rail (it would mint a duplicate version).
    """
    from ai.account.app_deploy import manifest_snapshot

    node_id = str(entry['id'])
    module_id = str(entry['moduleId'])

    # Step 1: the folder this build seeds from (shared across definitions of one folder during a walk)
    if files_cache is not None:
        files = files_cache.get(module_id)
        if files is None:
            files = local_node_files(module_id)
            files_cache[module_id] = files
    else:
        files = local_node_files(module_id)
    digest = node_digest(files)
    if digest is None:
        warning(f'[seed_nodes] no node folder at {_local_node_root(module_id)}: {node_id} is not seeded (rebuild)')
        return False

    async def _load_rows() -> List[Dict[str, Any]]:
        try:
            return await account.deployments_versions(org_id, node_id)
        except Exception as exc:
            raise RuntimeError(f'{node_id}: version lookup failed, refusing to seed') from exc

    # Fast path (no lock): already current, bound, and its stored package intact on steady-state starts
    rows = await _load_rows()
    seed = newest_seed(rows)
    if seed is not None and _seed_is_current(seed, entry, digest):
        if await seed_public_current(
            account, org_id, KIND, node_id, rows, int(seed.get('version', 1))
        ) and await _stored_package_intact(org_id, seed, module_id, files):
            return False

    artifact = seed_artifact_of(entry, digest)
    async with seed_lock(org_id, KIND, node_id) as lease:
        # Step 2: re-read under the lock so a concurrent seeder's version or binding is observed
        rows = await _load_rows()
        seed = newest_seed(rows)
        if seed is not None and _seed_is_current(seed, entry, digest):
            if await _stored_package_intact(org_id, seed, module_id, files):
                # The version is there. A pointer that is not on it (none at all, or one an earlier seed left on
                # an older seed version when its move failed) is bound to it, a disabled binding staying disabled
                version = int(seed.get('version', 1))
                snapshot = manifest_snapshot(seed, artifact)
                if not await bind_seed_public(
                    account, org_id, KIND, node_id, rows, version, snapshot, actor, lease=lease
                ):
                    return False
                debug(f'[seed_nodes] restored the public binding of {node_id} v{version}')
                return True
            warning(
                f'[seed_nodes] {node_id} v{seed.get("version")} package is missing or damaged; seeding a fresh version'
            )

        # Step 3: mint the version
        registered = await seed_node(account, org_id, entry, actor, files, digest)
        version = int(registered.get('version', 1))

        # Step 4: bind the public audience, unless it serves a deliberate deploy. The binding is read at the
        # write: the mint expanded the definition and stored the files, and a binding disabled meanwhile stays so
        snapshot = manifest_snapshot(registered, artifact)
        await bind_seed_public(account, org_id, KIND, node_id, rows, version, snapshot, actor, lease=lease)
        return True


# =============================================================================
# THE WALK — shared loop over nodes.json
# =============================================================================


async def seed_nodes_from_manifest(account: Any, org_id: str, actor: Dict[str, Any]) -> Dict[str, Any]:
    """
    Walk nodes.json and seed every node that is absent or changed.

    Safe to run again: a node whose newest seed version matches the build is
    left as it is. One node's failure is reported and does not stop the rest.

    Args:
        account: The active Account (either edition).
        org_id: Owning org: the platform org on SaaS, 'local' on OSS.
        actor: Audit actor for the registry rows.

    Returns:
        ``{total, seeded, skipped, failed}`` counts, plus ``error`` when the
        manifest itself is missing: a broken build must not read as a clean
        all-zero seed.
    """
    try:
        entries = load_manifest_entries()
    except (OSError, ValueError) as exc:
        warning(f'[seed_nodes] failed to load seed/nodes.json: {exc}')
        return {'total': 0, 'seeded': 0, 'skipped': 0, 'failed': 0, 'error': str(exc)}

    from ai.common.node_summary import NotOffered

    files_cache: Dict[str, Dict[str, bytes]] = {}
    sem = asyncio.Semaphore(_SEED_CONCURRENCY)

    async def _seed_one(entry: Dict[str, Any]) -> str:
        async with sem:
            try:
                if await seed_manifest_node(account, org_id, entry, actor, files_cache=files_cache):
                    return 'seeded'
                return 'skipped'
            except NotOffered as exc:
                # A node this engine does not offer (a debug-only node in a release engine) is not put on the
                # rail, as it was never in this engine's catalogue: left out, and no failure of the seed
                debug(f'[seed_nodes] {entry.get("id", "?")} is not offered by this engine and is not seeded: {exc}')
                return 'skipped'
            except Exception as exc:
                debug(f'[seed_nodes] FAILED to seed {entry.get("id", "?")}: {exc}')
                # Where the operator who ran the seed is looking
                print(f'seed FAILED: {entry.get("id", "?")}: {exc}', file=sys.stderr)
                return 'failed'

    outcomes = await asyncio.gather(*(_seed_one(entry) for entry in entries))
    seeded = outcomes.count('seeded')
    skipped = outcomes.count('skipped')
    failed = outcomes.count('failed')

    debug(f'[seed_nodes] seeded {seeded} node(s), {skipped} already on the rail or not offered, {failed} failed')
    # Once for the walk, when it wrote anything: the servers running meanwhile fetch their node lists again
    if seeded:
        await announce_nodes_changed(org_id)
    return {'total': len(entries), 'seeded': seeded, 'skipped': skipped, 'failed': failed}


async def announce_nodes_changed(org_id: str) -> None:
    """
    Tell every server process that node rows were written: one message on the server bus (``TOPIC_NODES_CHANGED``).

    Each process that hears it reads its nodes' credential types again and tells its open screens the node list
    changed, so a tab that fetched the list while the seed was writing fetches it again
    (``TaskServer.push_services_changed``). A seed runs in a process of its own: the message reaches the servers
    on a bus they share (a networked one installed in this process too); on the in-process bus it reaches only
    this process. Sent from a worker thread (``publish`` may wait on the network). Never raises: a message lost
    leaves an open screen's list as it was until it loads again.

    Args:
        org_id: The org whose nodes were written.
    """
    import uuid

    from .server_bus import TOPIC_NODES_CHANGED, server_bus

    try:
        await asyncio.to_thread(server_bus().publish, TOPIC_NODES_CHANGED, {'org_id': org_id}, sender=uuid.uuid4().hex)
    except Exception as exc:  # noqa: BLE001 - the seed stands; only the open screens are not told
        warning(f'[seed_nodes] the servers were not told the nodes changed: {type(exc).__name__}')
