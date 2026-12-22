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
# SEED APPS — edition-neutral platform-app seeding
#
# apps.json is the SEED, not a runtime catalog. Each entry becomes ONE
# ordinary artifact-rail row (kind 'app', state 'ready' — platform apps are
# pre-approved — with the entry itself as metadata.manifest and the built
# bundle mirrored into the version's dist/ tree, the SAME layout and minted
# serving path server builds use) plus ONE public publish binding (a pure
# pointer). Once an app has rail rows, apps.json loses authority for it.
#
# A seeded version also records its PIPES, the way a deploy does:
# the app build copies each app's *.pipe files into the folder BESIDE its
# bundle (seed/apps/<app_id>.source/, never served), and the seed lists
# them as metadata.pipes and writes their bytes into the version's source/
# tree, so the app can run its own pipes by reference.
#
# Everything here runs through the account's UPPER-LEVEL deploy/publish
# functions (deployments_versions / deployments_publish / publish_get /
# publish_set), so the SAME code seeds the SaaS DB edition and the OSS
# meta-file edition — the storage difference lives inside the deployment
# backend. What differs per edition is the ORCHESTRATION around this module:
# SaaS runs it from the explicit pod-deploy tool (never at boot — pods must
# not race) and adds platform-org bootstrap + billing; OSS runs it from its
# init sequence with a version-march policy.
# =============================================================================

"""Edition-neutral seeding of the fixed platform apps from apps.json."""

import hashlib
import io
import json
import os
import sys
import time
import zipfile
from typing import Any, Awaitable, Callable, Dict, List, Optional, Tuple

from rocketlib import debug, warning

# Display-semver FALLBACK for an apps.json entry that carries no version of
# its own — seeded rows normally show the app's real semver (the desktop
# card's version line), so the fallback only marks a manifest gap.
SEED_VERSION = '0'

# Registry comment stamped on every seeded version — the marker orchestrators
# use to tell seed rows from user deploys of the same app id.
SEED_COMMENT = 'Platform seed'

# System actor for seeded rows: no user FK (None), the display copy carries
# the identity in the audit trail.
SYSTEM_ACTOR = {'userId': None, 'display': 'Platform', 'email': ''}

# The public audience every seed binds to (the store rung).
PUBLIC_AUDIENCE = {'type': 'public', 'id': ''}

# The suffix of the folder beside an app's bundle that holds its pipes
# (scripts/lib/registerApp.js writes it): seed/apps/<app_id>.source/.
SOURCE_SUFFIX = '.source'

# The folder, beside the engine executable, that a build fills with what the
# server seeds onto the rail (scripts/lib/paths.js SEED_DIR names the same one).
SEED_FOLDER = 'seed'

# How a pipe's path enters the bundle digest. A bundle file's relative path
# never starts with '..', so a pipe never digests the same as a bundle file
# of the same name.
_SOURCE_DIGEST_PREFIX = '../source/'


# =============================================================================
# MANIFEST DISCOVERY
# =============================================================================


def seed_root() -> str:
    """
    The seed root: the folder ``seed`` beside the engine executable.

    A build writes each kind of seed under it (``seed/apps.json`` and
    ``seed/apps/``, ``seed/nodes.json`` and ``seed/nodes/``, ``seed/pipes.json``
    and ``seed/pipes/``). Only the seed step reads it; nothing is served or
    loaded from it.

    Returns:
        The folder's path (``dist/server/seed`` in a build, ``/opt/rocketride/seed`` in an image).
    """
    return os.path.join(os.path.dirname(sys.executable), SEED_FOLDER)


def find_apps_json() -> str:
    """
    Locate apps.json on disk.

    Checks the server's seed root first (production layout:
    ``<engine_dir>/seed/apps.json``), then falls back to the build
    directory used during development.

    Returns:
        Absolute path to apps.json.

    Raises:
        FileNotFoundError: If apps.json cannot be found in any known location.
    """
    # Production: the seed root next to the engine executable
    engine_dir = os.path.dirname(sys.executable)
    candidates = [
        os.path.join(seed_root(), 'apps.json'),
        # Development: build output at repo root
        os.path.join(engine_dir, '..', '..', 'build', 'apps.json'),
    ]
    for path in candidates:
        if os.path.isfile(path):
            return os.path.abspath(path)
    raise FileNotFoundError(f'apps.json not found in any of: {candidates}')


def load_manifest_entries() -> List[Dict[str, Any]]:
    """
    Read apps.json and return its app entries.

    Returns:
        The manifest's app entry list ([] when the manifest is empty).

    Raises:
        FileNotFoundError: If apps.json cannot be found (broken build).
    """
    apps_json_path = find_apps_json()
    debug(f'[seed_apps] loading {apps_json_path}')
    with open(apps_json_path, 'r', encoding='utf-8') as f:
        data = json.load(f)
    return data.get('apps', [])


def seed_manifest_entries(path: str, key: str) -> List[Dict[str, Any]]:
    """
    The entries a seed manifest lists under ``key``.

    The nodes' and the pipelines' manifests (``seed/nodes.json``,
    ``seed/pipes.json``) are read through here; apps.json has a development
    fallback of its own (``find_apps_json``).

    Args:
        path: The manifest's path under the seed root.
        key: The key its entry list is under (``nodes``, ``pipes``).

    Returns:
        The entry list ([] when the manifest lists none).

    Raises:
        FileNotFoundError: The build wrote no such manifest (a broken build).
    """
    if not os.path.isfile(path):
        raise FileNotFoundError(f'{os.path.basename(path)} not found at {path}')
    debug(f'[seed] loading {os.path.abspath(path)}')
    with open(path, 'r', encoding='utf-8') as handle:
        data = json.load(handle)
    return data.get(key, [])


# =============================================================================
# THE BUNDLE — the local built tree, and its digest
# =============================================================================


def _local_bundle_root(app_id: str) -> str:
    """Where the app build emits an app's bundle: ``<engine_dir>/seed/apps/<app_id>/``."""
    return os.path.join(seed_root(), 'apps', app_id)


def _local_source_root(app_id: str) -> str:
    """
    Where the app build puts an app's pipes: ``<engine_dir>/seed/apps/<app_id>.source/``.

    BESIDE the bundle folder, never inside it: the bundle folder is what the
    seed copies into the version's servable ``dist/``, and a pipe is source,
    not something served. Derived from ``_local_bundle_root`` so the two
    folders always sit side by side.

    Args:
        app_id: The app's registry name.

    Returns:
        The folder's path.
    """
    return _local_bundle_root(app_id) + SOURCE_SUFFIX


def _tree_files(root: str) -> List[Tuple[str, str]]:
    """
    Every file under a folder, walked in sorted order, so every pod walks one build the same way.

    Args:
        root: The folder.

    Returns:
        ``[(path relative to root with '/' separators, absolute path)]``.

    Raises:
        OSError: When a directory under ``root`` cannot be listed. ``os.walk``
            skips such a directory unless told otherwise, which would digest or
            record only the readable part of the tree.
    """

    def unreadable_dir(exc: OSError) -> None:
        raise exc

    found: List[Tuple[str, str]] = []
    for dirpath, dirs, files in os.walk(root, onerror=unreadable_dir):
        dirs.sort()
        for filename in sorted(files):
            abs_path = os.path.join(dirpath, filename)
            found.append((os.path.relpath(abs_path, root).replace(os.sep, '/'), abs_path))
    return found


def local_source_files(app_id: str) -> List[Tuple[str, bytes]]:
    """
    The files of an app's source folder (``_local_source_root``), at their app-relative paths.

    Read once per seed: the records ``seed_app`` lists and the bytes it
    writes into the version's ``source/`` tree are the same bytes.

    Args:
        app_id: The app's registry name.

    Returns:
        ``[(app-relative path, bytes)]`` in sorted order; ``[]`` when the app
        ships no pipes (no folder).

    Raises:
        OSError: When the folder or one of its files cannot be read: a seed
            must not record a pipe list that misses a pipe the app ships.
    """
    root = _local_source_root(app_id)
    if not os.path.isdir(root):
        return []
    files: List[Tuple[str, bytes]] = []
    for rel, abs_path in _tree_files(root):
        with open(abs_path, 'rb') as handle:
            files.append((rel, handle.read()))
    return files


def seed_pipes(source_files: List[Tuple[str, bytes]]) -> List[Dict[str, Any]]:
    """
    A seeded version's ``metadata.pipes``, from its source folder's files.

    Each ``*.pipe`` file is recorded by ``app_deploy.pipe_record``, the ONE
    rule a deploy records its zip's pipes by, so a seeded pipe resolves by
    reference exactly as a deployed one does.

    Args:
        source_files: ``local_source_files``'s ``[(app-relative path, bytes)]``.

    Returns:
        ``[{path, projectId, sha256}]``; ``[]`` for an app that ships no runnable pipe.
    """
    from ai.account.app_deploy import PIPE_SUFFIX, pipe_record

    pipes: List[Dict[str, Any]] = []
    for rel, raw in source_files:
        if not rel.lower().endswith(PIPE_SUFFIX):
            continue
        record = pipe_record(rel, raw)
        if record is not None:
            pipes.append(record)
    return pipes


def seed_uses(source_files: List[Tuple[str, bytes]], pipes: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    A seeded version's ``metadata.uses``: what an app deploy records for a bundle holding the same files.

    The source folder is zipped as a packer zips one and read by the deploy's own function
    (``app_deploy.uses_of_zip``), so a seeded version records exactly what a deployed one would.

    Args:
        source_files: ``local_source_files``'s ``[(app-relative path, bytes)]``.
        pipes: ``seed_pipes(source_files)``.

    Returns:
        The entries of every listed pipe, each with ``pipe``, its path; ``[]`` for an app that ships no pipe.
    """
    # No listed pipe uses nothing, as the deploy's reading of such a bundle answers: no bundle is built for it
    if not pipes:
        return []
    from ai.account.app_deploy import uses_of_zip

    with _source_zip(source_files) as archive:
        return uses_of_zip(archive, pipes)


async def seed_nodes(source_files: List[Tuple[str, bytes]], pipes: List[Dict[str, Any]]) -> Dict[str, Dict[str, Any]]:
    """
    The nodes the rail serves for a seeded app's pipes, as an app deploy resolves a bundle holding the same files.

    Read with no person (the server's own seed), through the deploy's own function (``app_deploy.pipes_nodes``).

    Args:
        source_files: ``local_source_files``'s ``[(app-relative path, bytes)]``.
        pipes: ``seed_pipes(source_files)``.

    Returns:
        provider -> the node; empty for an app that ships no pipe.
    """
    if not pipes:
        return {}
    from ai.account.app_deploy import pipes_nodes

    with _source_zip(source_files) as archive:
        return await pipes_nodes(None, archive, pipes)


def seed_refusal(source_files: List[Tuple[str, bytes]], pipes: List[Dict[str, Any]]) -> Optional[str]:
    """
    Why an app deploy would refuse a bundle holding the same files, or None.

    The source folder is zipped as a packer zips one and checked by the deploy's own function
    (``app_deploy.unmarked_pipe``): a ``.pipe`` file that is no JSON pipe with a ``project_id``, or a listed pipe
    without its format marker, with a source whose type is not its node's full name, or with a node that takes a
    connection and names none.

    Args:
        source_files: ``local_source_files``'s ``[(app-relative path, bytes)]``.
        pipes: ``seed_pipes(source_files)``.

    Returns:
        The deploy's refusal, ``"<path>: <the refusal>"``; None when it would take the bundle.
    """
    from ai.account.app_deploy import PIPE_SUFFIX, unmarked_pipe

    # An app with no .pipe file at all has nothing to refuse; one whose every .pipe was left out still does
    if not pipes and not any(rel.lower().endswith(PIPE_SUFFIX) for rel, _ in source_files):
        return None

    with _source_zip(source_files) as archive:
        return unmarked_pipe(archive)


def _source_zip(source_files: List[Tuple[str, bytes]]) -> zipfile.ZipFile:
    """
    An app's source folder as a zip a packer would make of it, open for reading.

    Args:
        source_files: ``local_source_files``'s ``[(app-relative path, bytes)]``.

    Returns:
        The zip, in memory; the caller closes it.
    """
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w') as archive:
        for rel, raw in source_files:
            archive.writestr(rel, raw)
    return zipfile.ZipFile(data)


def bundle_digest(app_id: str) -> Optional[str]:
    """sha256 of an app's built bundle in the local static tree, or None when there is none.

    Covers each file's path relative to the bundle root and its bytes, walked
    in sorted order, so the same build gives the same digest on every pod and
    a changed, added, removed or renamed file changes it. The app's source
    folder (``_local_source_root``, its pipes) is covered too, after the
    bundle, so a change to a pipe alone reseeds the app; an app that
    ships no pipes digests exactly as it did before the folder existed.
    Seeded rows record it as ``metadata.build.bundleSha256``;
    ``bundle_changed`` compares against it.

    None means "no digest": no directory, an empty one (the copy would find no
    files and fail the seed), or a file or directory that can't be read. Callers
    then seed without a digest rather than fail, which is how rows looked before
    the field.
    """
    root = _local_bundle_root(app_id)
    if not os.path.isdir(root):
        return None
    digest = hashlib.sha256()
    found = False

    try:
        for rel, abs_path in _tree_files(root):
            with open(abs_path, 'rb') as handle:
                content = hashlib.sha256(handle.read()).digest()
            digest.update(rel.encode('utf-8') + b'\0' + content)
            found = True
        # Pipes alone are nothing to serve: without a bundle there is no digest
        source_root = _local_source_root(app_id)
        if found and os.path.isdir(source_root):
            for rel, abs_path in _tree_files(source_root):
                with open(abs_path, 'rb') as handle:
                    content = hashlib.sha256(handle.read()).digest()
                digest.update(f'{_SOURCE_DIGEST_PREFIX}{rel}'.encode('utf-8') + b'\0' + content)
    except OSError as exc:
        debug(f'[seed_apps] {app_id}: bundle digest unavailable: {exc}')
        return None
    return digest.hexdigest() if found else None


# =============================================================================
# THE PRIMITIVE — mint one seed version + copy its bundle
# =============================================================================


def seed_artifact_of(entry: Dict[str, Any]) -> Dict[str, Any]:
    """The kind='app' artifact record derived from one apps.json entry.

    Deliberately NO explicit ``entry``: seeded versions serve from their own
    ``dist/`` tree via constructed versioned URLs, exactly like server-built
    versions — one layout, one serving path, and every seeded VERSION serves
    its own bytes (the retired static-entry short-circuit always pointed at
    the CURRENT static tree, so older seeded versions served the wrong
    bundle). ``appVersion`` is the app's REAL semver from apps.json — the
    desktop card's version line — falling back to SEED_VERSION only when the
    manifest carries none.
    """
    app_id = str(entry['id'])
    return {
        'kind': 'app',
        'appId': app_id,
        'moduleId': str(entry.get('moduleId') or app_id.replace('.', '_')),
        'name': str(entry.get('name') or app_id),
        'appVersion': str(entry.get('version') or SEED_VERSION),
    }


def _manifest_for_compare(manifest: Any) -> Dict[str, Any]:
    """A manifest reduced to its comparable fields.

    Strips ``entry`` (modern rows never store it, but legacy rows may carry
    the dead build-time static path) so a stored-vs-current comparison keys
    on the semantic manifest only.
    """
    if not isinstance(manifest, dict):
        return {}
    return {k: v for k, v in manifest.items() if k != 'entry'}


def manifest_changed(metadata: Any, entry: Dict[str, Any]) -> bool:
    """
    Whether a seeded row's stored manifest differs from the app's apps.json entry.

    The build writes the app's latest manifest into apps.json (its name,
    ``mode``, ``billing`` and the rest), and none of that is in the bundle
    tree the digest covers: an app turned free, repriced or renamed changes
    no bundle file. Every change trigger therefore asks this beside the
    digest.

    Args:
        metadata: The row's ``metadata`` (its ``manifest`` is what was seeded).
        entry: The app's apps.json entry (the current manifest).

    Returns:
        True when the comparable fields differ.
    """
    stored = metadata.get('manifest') if isinstance(metadata, dict) else None
    return _manifest_for_compare(stored) != _manifest_for_compare(entry)


def seed_is_current(entry: Dict[str, Any], latest_row: Dict[str, Any]) -> bool:
    """Whether the latest rail row still matches the local build output.

    The change signal behind ``reseed_changed``: compares the apps.json entry
    against the row's stored ``metadata.manifest`` AND the local bundle tree's
    hash against the row's stamped ``metadata.build.bundleSha256``. A missing
    LOCAL bundle reads as current — there is nothing servable to reseed from,
    so minting a version would only strand a failed-build row. A missing
    STORED hash (row seeded before hashes were stamped, or a user deploy on
    the latest version) reads as changed — the one-time bump that establishes
    the baseline.

    Args:
        entry:      The apps.json entry (current manifest truth).
        latest_row: The newest registry row for the app.

    Returns:
        True when nothing changed (skip), False when a reseed is due.
    """
    local = bundle_digest(str(entry['id']))
    if local is None:
        return True
    metadata = latest_row.get('metadata') if isinstance(latest_row.get('metadata'), dict) else {}
    if manifest_changed(metadata, entry):
        return False
    build = metadata.get('build') if isinstance(metadata.get('build'), dict) else {}
    return str(build.get('bundleSha256') or '') == local


async def copy_bundle_to_store(app_id: str, artifact_path: str) -> int:
    """Copy an app's built bundle from the local seed tree INTO the file
    store, at the version's ``dist/`` serving tree.

    The registry JSON is ``.deployments/<app_id>/v<N>-<sha8>.json``; the
    bundle mirrors into ``.deployments/<app_id>/v<N>-<sha8>/dist/`` — the
    SAME subtree the server build worker writes, and the one entry minting
    serves. The subtree (never the content root) keeps the directory-scoped
    entry token from ever granting a deployed version's ``source/`` or
    ``bundle/``, and gives every seeded VERSION its own servable bytes.

    Source: ``<engine_dir>/seed/apps/<app_id>/`` (what the app build
    emits). Best-effort per app: a missing or empty local tree (apps not
    rebuilt) warns and returns 0 rather than aborting the seed — but with the
    static-entry short-circuit retired the caller treats 0 as "cannot serve",
    so it is a warning and not a debug line. Returns the file count copied. Writes go through the raw store's ``write_bytes`` (a
    server-side bulk copy, not a user operation).
    """
    from ai.account.deployment_backend import artifact_content_dir
    from ai.account.store import Store

    local_root = _local_bundle_root(app_id)
    if not os.path.isdir(local_root):
        warning(f'[seed_apps] no local bundle at {local_root} — store copy skipped for {app_id} (rebuild the app)')
        return 0
    if not artifact_path:
        debug(f'[seed_apps] no artifactPath for {app_id} — store copy skipped')
        return 0

    # The version's dist/ tree under the content home (the one convention).
    dest_root = f'{artifact_content_dir(artifact_path)}/dist'
    store = Store.instance()._store
    count = 0
    # Walk the built tree and mirror every file into the dist/ serving tree.
    for dirpath, _dirs, files in os.walk(local_root):
        for filename in files:
            abs_path = os.path.join(dirpath, filename)
            rel = os.path.relpath(abs_path, local_root).replace(os.sep, '/')
            with open(abs_path, 'rb') as handle:
                data = handle.read()
            await store.write_bytes(f'{dest_root}/{rel}', data)
            count += 1
    if not count:
        # A bundle folder with nothing in it: the version cannot be served
        warning(f'[seed_apps] no files found under {local_root} — nothing copied for {app_id} (rebuild the app)')
        return 0
    debug(f'[seed_apps] copied {count} bundle file(s) for {app_id} -> {dest_root}')
    return count


async def copy_source_to_store(app_id: str, artifact_path: str, source_files: List[Tuple[str, bytes]]) -> int:
    """
    Write an app's source folder INTO the file store, at the version's ``source/`` tree.

    The same place a deploy unpacks its zip, ``<content_dir>/source/<path>``,
    which is where ``app_pipe.resolve_app_pipe`` reads a pipe by reference
    and checks it against the version's ``metadata.pipes``. ``source/`` lies
    outside the ``dist/`` serving tree, so no serving route reaches it.

    Args:
        app_id: The app's registry name (for the log line).
        artifact_path: The registry version's artifact path.
        source_files: ``local_source_files``'s ``[(app-relative path, bytes)]``.

    Returns:
        The file count written (0 when the app ships no pipes or the row has no artifact path).
    """
    # Nothing to write: return before touching the store
    if not source_files or not artifact_path:
        return 0

    from ai.account.deployment_backend import artifact_content_dir
    from ai.account.store import Store

    dest_root = f'{artifact_content_dir(artifact_path)}/source'
    store = Store.instance()._store
    for rel, data in source_files:
        await store.write_bytes(f'{dest_root}/{rel}', data)
    debug(f'[seed_apps] copied {len(source_files)} source file(s) for {app_id} -> {dest_root}')
    return len(source_files)


async def seed_app(account: Any, org_id: str, entry: Dict[str, Any], actor: Dict[str, Any]) -> Dict[str, Any]:
    """
    Mint one apps.json entry as a fresh, pre-approved rail version.

    The PRIMITIVE: registers the seed artifact (born 'ready') as the next
    registry version and copies the built bundle into the store next to it.
    An EMPTY copy (no local bundle), or one that raises partway, re-stamps
    the row's build FAILED — an empty or half-written ``dist/`` must never
    pass the built gate, so callers withhold the binding and the self-heal
    path retries the copy on a later run. Binding
    the version to an audience is deliberately the CALLER's job — each
    edition records visibility its own way.

    The version records its pipes as a deploy does: the app's source
    folder (``seed/apps/<app_id>.source/``) is read once, listed as
    ``metadata.pipes`` through ``app_deploy.pipe_record`` and written into
    the version's ``source/`` tree, so ``resolve_app_pipe`` loads a seeded
    app's pipe by reference. What those pipes use is recorded as
    ``metadata.uses`` (``seed_uses``). Whoever the public binding serves the app to
    may run that app's ``rocketride.*`` pipes by reference, charged to the
    caller (no gate beyond the serving verdict).

    Rollout: versions seeded before R303 carry no ``metadata.pipes``, so
    their pipes stay refused by reference until one ``saas:seed --reseed``
    (OSS: the next engine start). The bundle digest now covers the source
    folder, so every app that ships a pipe reads as changed and gains a
    version that records them.

    Args:
        account: The active Account (either edition).
        org_id:  Owning org — the platform org on SaaS, 'local' on OSS.
        entry:   One apps.json app entry (the manifest truth for the seed).
        actor:   Audit actor for the registry rows.

    Returns:
        The new registry entry (version, sha256, artifactPath, ...) with
        ``metadata.build`` reflecting the copy outcome.

    Raises:
        ValueError: A pipe of the app's source folder that an app deploy
            refuses (``seed_refusal``), in the deploy's words; no row is minted.
    """
    app_id = str(entry['id'])
    # The stored manifest carries NO entry URL: serving URLs are constructed
    # from version numbers everywhere, so recording apps.json's build-time
    # static path would only seed a dead field into every new row.
    manifest = {k: v for k, v in entry.items() if k != 'entry'}
    # Digest the local tree BEFORE the copy so the stamp records exactly the
    # bytes this version was seeded from — ``seed_is_current`` and
    # ``bundle_changed`` both compare later rebuilds against it to decide
    # whether a reseed is due.
    build: Dict[str, Any] = {'status': 'ok', 'seeded': True, 'endedAt': time.time()}
    digest = bundle_digest(app_id)
    if digest:
        build['bundleSha256'] = digest
    # The app's pipes, read ONCE: the records published below and the
    # bytes written into source/ after it are the same bytes, so the digest a
    # by-reference run checks always matches what was written. An unreadable
    # folder raises here, before any row is minted: a version must not record
    # a pipe list that misses a pipe the app ships.
    source_files = local_source_files(app_id)
    pipes = seed_pipes(source_files)
    # A pipe an app deploy would refuse is refused here too, in its words, before any row is minted; both readings
    # see the nodes the rail serves the pipes, as a deploy's do (``seed_nodes``)
    from ai.modules.task import node_store

    with node_store.using(await seed_nodes(source_files, pipes)):
        refusal = seed_refusal(source_files, pipes)
        uses = seed_uses(source_files, pipes)
    if refusal is not None:
        raise ValueError(refusal)
    registered = await account.deployments_publish(
        org_id,
        app_id,
        seed_artifact_of(entry),
        actor,
        comment=SEED_COMMENT,
        # build.status 'ok': the seed's dist/ is populated by the copy below
        # from an already-built static tree, so seeded versions pass the SAME
        # built gate server builds do (no special-casing anywhere downstream).
        # What the pipes use is recorded as a deploy records it.
        metadata={'manifest': manifest, 'build': build, 'pipes': pipes, 'uses': uses},
        state='ready',
    )
    artifact_path = str(registered.get('artifactPath') or '')
    try:
        copied = await copy_bundle_to_store(app_id, artifact_path)
        await copy_source_to_store(app_id, artifact_path, source_files)
    except Exception as exc:
        # A copy that dies partway leaves a HALF-written dist/, which is as
        # unservable as an empty one — the row must never keep the 'ok' it was
        # published with. Stamp the build FAILED on the way out (same contract
        # as the empty-copy branch below) so the built gate refuses the row and
        # a later run's self-heal retries the copy, then re-raise.
        broken = {
            'status': 'failed',
            'seeded': True,
            'errors': [f'seed bundle copy failed: {exc}'],
            'endedAt': time.time(),
        }
        try:
            await account.deployments_set_build(org_id, app_id, int(registered.get('version', 0)), broken)
        except Exception as stamp_exc:
            debug(f'[seed_apps] {app_id}: failed-build stamp failed: {stamp_exc}')
        registered.setdefault('metadata', {})['build'] = broken
        raise
    if copied == 0:
        # With the static-entry short-circuit retired, the dist/ copy IS the
        # serving path — an empty copy means this seed cannot serve at all.
        # Re-stamp the build FAILED (visible on the DEPLOY rail) so the
        # built gate refuses it everywhere and the caller withholds the
        # binding; a later run's self-heal retries the copy once the built
        # tree exists.
        failed = {
            'status': 'failed',
            'seeded': True,
            'errors': ['seed bundle copy found no local files — rebuild the app'],
            'endedAt': time.time(),
        }
        try:
            await account.deployments_set_build(org_id, app_id, int(registered.get('version', 0)), failed)
        except Exception as exc:
            debug(f'[seed_apps] {app_id}: failed-build stamp failed: {exc}')
        registered.setdefault('metadata', {})['build'] = failed
        debug(f'[seed_apps] WARNING: {app_id} seeded with an EMPTY dist/ — binding withheld (rebuild the app)')
    return registered


def _build_ok(entry: Dict[str, Any]) -> bool:
    """Whether a registry row's build completed (``metadata.build.status`` ok)."""
    metadata = entry.get('metadata') if isinstance(entry.get('metadata'), dict) else {}
    build = metadata.get('build') if isinstance(metadata.get('build'), dict) else {}
    return str(build.get('status') or '') == 'ok'


# =============================================================================
# CHANGED-BUILD POLICY — for orchestrators that re-seed only what moved
# =============================================================================


def public_serves_user_deploy(rows: List[Dict[str, Any]], public: Optional[Dict[str, Any]]) -> bool:
    """Whether the public audience is bound to a direct (non-seed) deploy.

    The guard every automatic re-seed honors: when someone deployed the id on
    purpose and the public rung serves that deploy, a release must not
    repoint it. ``rows`` are the app's rail rows; ``public`` is the public
    publish binding (None when unbound). An unbound rung, or a binding to a
    version not among ``rows``, is not a user deploy.
    """
    if public is None:
        return False
    bound = int(public.get('version', 0))
    live = next((row for row in rows or [] if int(row.get('version', 0)) == bound), None)
    return live is not None and live.get('comment') != SEED_COMMENT


async def bundle_changed(account: Any, org_id: str, entry: Dict[str, Any]) -> bool:
    """Whether this pod's build of the app differs from the one it was last seeded with.

    The policy behind an orchestrator's changed-only re-seed: force an app
    only when its build changed, so an unchanged app does not gain a version
    on every deploy. The build is the bundle tree AND the manifest it wrote
    into apps.json: the newest SEED row's stored manifest is compared with
    the entry (``manifest_changed``: an app turned free or repriced changes
    no bundle file), then the local bundle digest with its ``bundleSha256``.
    User deploys of the same id are not seeds and are ignored. A seed row without a digest counts as changed: either it
    predates the field (one re-seed records a digest), or its build failed
    and was stamped without one, so the next deploy retries the seed.

    Returns False when there is no local bundle (nothing to seed from), no
    rail rows (the plain seed handles a fresh app), no seed rows (a user
    deployed the id first, and it is left alone), or when the public audience
    serves a direct deploy rather than a seed: a release must not replace what
    someone deployed on purpose. The SaaS fleet pass (``saas:seed --reseed``)
    honors this guard too; the deliberate per-app replace is the
    ``admin_reseed`` verb.
    """
    app_id = str(entry['id'])
    local = bundle_digest(app_id)
    if local is None:
        return False
    rows = await account.deployments_versions(org_id, app_id)
    # Rows are newest-first, so the first seed row is the latest seed.
    seeds = [row for row in rows or [] if row.get('comment') == SEED_COMMENT]
    if not seeds:
        return False
    public = await account.publish_get(org_id, 'app', app_id, PUBLIC_AUDIENCE)
    if public_serves_user_deploy(rows, public):
        return False
    metadata = seeds[0].get('metadata') if isinstance(seeds[0].get('metadata'), dict) else {}
    if manifest_changed(metadata, entry):
        return True
    build = metadata.get('build') if isinstance(metadata.get('build'), dict) else {}
    return build.get('bundleSha256') != local


# =============================================================================
# ONE ENTRY — presence check, self-heal, mint, bind
# =============================================================================


async def seed_manifest_app(
    account: Any,
    org_id: str,
    entry: Dict[str, Any],
    actor: Dict[str, Any],
    *,
    force: bool = False,
    reseed_changed: bool = False,
    repoint_latest: Optional[Callable[[str, int, int, Dict[str, Any]], Awaitable[None]]] = None,
) -> bool:
    """
    Register one apps.json entry: rail artifact + public publish binding.

    The INSERT-if-absent gate: an app whose rail already has rows is skipped
    unless ``force`` (the deliberate-update path — which appends a NEW
    version and repoints the public row; it never rewrites history) or
    ``reseed_changed`` detects the local build no longer matches the latest
    rail row (same append-and-repoint path, but only for apps that actually
    changed). Edition extras (billing, org bootstrap) are the caller's
    responsibility.

    Args:
        entry:          One apps.json app entry (the manifest truth).
        force:          Append a new version even when rail rows exist.
        reseed_changed: Compare the entry + local bundle hash against the
                        latest rail row (``seed_is_current``) and reseed the
                        app when they differ — per-app change detection
                        instead of the all-or-nothing ``force``.
        repoint_latest: Optional fleet-bump hook for ``force``: called with
                        (app_id, old_latest, new_version, snapshot) to
                        re-point every pin on the old latest. When None the
                        force path repoints only the public binding via
                        ``publish_set``.

    Returns:
        True when the app was (re)registered, False when skipped.

    Raises:
        RuntimeError: When the presence lookup fails — a transient error must
            not read as an empty rail (it would append a duplicate version).
    """
    from ai.account.app_deploy import manifest_snapshot

    app_id = str(entry['id'])
    artifact = seed_artifact_of(entry)

    # Step 1: decide what to do with an app that already has rail rows.
    try:
        existing = await account.deployments_versions(org_id, app_id)
    except Exception as exc:
        raise RuntimeError(f'{app_id}: version lookup failed — refusing to seed') from exc
    old_latest: Optional[int] = None
    if existing and force:
        # Deliberate update: roll a NEW version below, then re-point pins on
        # the CURRENT latest -> the new version (append-only — prior
        # artifacts and pins deliberately held on OLDER versions stay put).
        old_latest = max(int(v.get('version', 0)) for v in existing)
    elif existing:
        # Self-heal (no force): the INSERT-if-absent gate keys on the
        # ARTIFACT, but the public BINDING is a SEPARATE row — an install
        # with the artifact but no pointer strands the app off the store.
        # Backfill just the binding rather than skip.
        pub = await account.publish_get(org_id, 'app', app_id, PUBLIC_AUDIENCE)
        if pub is not None:
            # Fully seeded. With reseed_changed, a local build that no longer
            # matches the LATEST rail row (manifest or bundle hash) promotes
            # this entry onto the force path below — the per-app equivalent
            # of --reseed: mint the next version, repoint the pins on the
            # old latest. The newest row is the comparison target whatever
            # its origin (a user deploy there reads as changed and gets a
            # fresh seed baseline), mirroring the fleet-bump semantics.
            latest = max(existing, key=lambda v: int(v.get('version', 0)))
            if not reseed_changed or seed_is_current(entry, latest):
                return False  # fully seeded and current, nothing to do.
            force = True
            old_latest = int(latest.get('version', 0))
            debug(f'[seed_apps] {app_id}: local build differs from v{old_latest} — reseeding')
        else:
            # Point the public audience at the latest ready AND BUILT version —
            # binding an unbuilt row would expose a version with no servable
            # bytes (seeds are born 'ready'; deployments_versions is
            # newest-first). A ready seed row whose earlier bundle copy failed
            # gets the copy RETRIED here (idempotent — the dist path derives
            # from the row's artifactPath), so a rebuilt tree heals on the next
            # run without minting runaway versions.
            ready = [v for v in existing if v.get('state') == 'ready'] or existing
            target = next((row for row in ready if _build_ok(row)), None)
            if target is None:
                for row in ready:
                    # Newest SEED row only — user deploys are the worker's job.
                    if str(row.get('comment') or '') != SEED_COMMENT:
                        continue
                    try:
                        artifact_path = str(row.get('artifactPath') or '')
                        if await copy_bundle_to_store(app_id, artifact_path) > 0:
                            # The source folder rides along. The row's
                            # pipes were listed when it was minted: a pipe
                            # whose bytes changed since fails its digest at
                            # run time and is refused, never run.
                            source_files = local_source_files(app_id)
                            await copy_source_to_store(app_id, artifact_path, source_files)
                            # The retried copy serves the CURRENT local tree,
                            # so the heal stamp carries its digest — the
                            # change baseline. Not when the row's pipes are
                            # not the folder's (listed from an older tree, or
                            # before seeds recorded pipes): no digest reads
                            # as changed, so the next changed-only reseed
                            # mints a version that records them. A row with
                            # no list and an app with no pipes agree: neither
                            # has a pipe to run.
                            stamp = {'status': 'ok', 'seeded': True, 'endedAt': time.time()}
                            digest = bundle_digest(app_id)
                            metadata = row.get('metadata') if isinstance(row.get('metadata'), dict) else {}
                            if digest and (metadata.get('pipes') or []) == seed_pipes(source_files):
                                stamp['bundleSha256'] = digest
                            await account.deployments_set_build(org_id, app_id, int(row.get('version', 0)), stamp)
                            row.setdefault('metadata', {})['build'] = stamp
                            target = row
                    except Exception as exc:
                        debug(f'[seed_apps] {app_id}: bundle-copy retry failed: {exc}')
                    break
            if target is None:
                debug(f'[seed_apps] {app_id}: no BUILT ready version — public binding withheld (rebuild the app)')
                return False
            version = int(target.get('version', 1))
            await account.publish_set(
                org_id, 'app', app_id, PUBLIC_AUDIENCE, version, manifest_snapshot(target, artifact), actor
            )
            debug(f'[seed_apps] backfilled missing public binding for {app_id} v{version}')
            return True

    # Step 2: mint the seed version + copy its bundle (the primitive).
    registered = await seed_app(account, org_id, entry, actor)
    version = int(registered.get('version', 1))
    # The primitive stamps the build FAILED when the copy found no bundle —
    # never bind (or fleet-repoint!) an empty version: the pointer would
    # serve nothing, and a fleet bump would walk EVERY pin onto it. The
    # self-heal path above retries the copy on the next run.
    if not _build_ok(registered):
        return False
    snapshot = manifest_snapshot(registered, artifact)

    # Step 3: bind the public audience. The deployment was registered 'ready'
    # above (platform apps are pre-approved), so the binding legitimately
    # serves it.
    if force and old_latest is not None and repoint_latest is not None:
        # Fleet bump: the edition hook re-points every pin on the OLD latest
        # (public AND any team/user pins) to this fresh version in one pass.
        await repoint_latest(app_id, old_latest, version, snapshot)
    else:
        # publish_set writes the binding 'enabled' unless told otherwise, so a
        # reseed would silently re-enable a built-in the admin disabled. The
        # prior state rides INTO the binding write: one row update, no window
        # in which a disabled app serves, and nothing left to repair when the
        # process dies between two writes (the new version is still bound, so
        # re-enabling later serves the current build).
        prior = await account.publish_get(org_id, 'app', app_id, PUBLIC_AUDIENCE) if old_latest is not None else None
        state = 'disabled' if prior is not None and prior.get('state') == 'disabled' else 'enabled'
        await account.publish_set(org_id, 'app', app_id, PUBLIC_AUDIENCE, version, snapshot, actor, state=state)
    return True


# =============================================================================
# THE WALK — shared loop over apps.json
# =============================================================================


async def seed_apps_from_manifest(
    account: Any,
    org_id: str,
    actor: Dict[str, Any],
    *,
    force: bool = False,
    seed_entry: Optional[Callable[[Dict[str, Any], bool], Awaitable[bool]]] = None,
) -> Dict[str, Any]:
    """
    Walk apps.json and register every absent platform app.

    Idempotent by default: an app already on the rail with its public
    binding is a no-op; an artifact missing its binding is self-healed.
    ``seed_entry`` lets an edition wrap the per-entry step (SaaS adds
    billing); it defaults to ``seed_manifest_app``.

    Returns:
        ``{total, seeded, skipped, failed}`` counts (plus ``error`` when the
        manifest itself is missing — a broken build must not read as a clean
        all-zero seed).
    """
    try:
        entries = load_manifest_entries()
    except FileNotFoundError as exc:
        debug(f'[seed_apps] skipping: {exc}')
        return {'total': 0, 'seeded': 0, 'skipped': 0, 'failed': 0, 'error': str(exc)}
    if not entries:
        debug('[seed_apps] apps.json is empty — nothing to seed')
        return {'total': 0, 'seeded': 0, 'skipped': 0, 'failed': 0}

    async def default_entry(entry: Dict[str, Any], entry_force: bool) -> bool:
        return await seed_manifest_app(account, org_id, entry, actor, force=entry_force)

    step = seed_entry or default_entry
    seeded = 0
    skipped = 0
    failed = 0
    for entry in entries:
        try:
            if await step(entry, force):
                seeded += 1
            else:
                skipped += 1
        except Exception as exc:
            failed += 1
            debug(f'[seed_apps] FAILED to seed {entry.get("id", "?")}: {exc}')
            # A failed app is an operator-visible error — print the full
            # failure to stderr where the operator is looking.
            print(f'seed FAILED: {entry.get("id", "?")}: {exc}', file=sys.stderr)
            import traceback

            traceback.print_exc(file=sys.stderr)

    debug(f'[seed_apps] seeded {seeded} app(s), {skipped} already on the rail, {failed} failed')
    return {'total': len(entries), 'seeded': seeded, 'skipped': skipped, 'failed': failed}
