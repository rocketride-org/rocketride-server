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
# SEED PIPES — edition-neutral seeding of the platform's own pipelines
#
# pipes.json is the SEED, as nodes.json is for nodes (seed_nodes.py). The
# build (pipelines/scripts/tasks.js) writes it beside the pipeline folders,
# under the seed root:
#
#   <engine_dir>/seed/pipes.json              one entry per pipeline
#   <engine_dir>/seed/pipes/<pipeId>/         the pipeline's folder: its .pipe,
#                                             README.md and icon
#
# Each entry becomes what a deploy of the folder's bundle followed by a publish
# to @public writes (rrext_deploy add kind='pipe', then deploy to @public):
# ONE rail row of kind 'pipe' under the registry name rocketride.<pipeId> (the
# pipe as its artifact, metadata.manifest shaped from its store block, its
# readme and icon in the version's store/ folder) plus ONE public binding, so
# the name resolves for every org. Unlike a deploy, the version is born
# 'ready' (the platform's own, as seeded apps and nodes are) and carries the
# seed's own record, metadata.build with the digest of the folder it was
# seeded from.
#
# Everything runs through the account's upper-level deploy and publish
# functions, so the same code seeds the SaaS database edition and the OSS
# file edition. Who runs it differs: the saas:seed tool on SaaS, the server's
# start on OSS, after the nodes (a pipe is checked against the nodes it names).
# =============================================================================

"""Edition-neutral seeding of the platform's own pipelines from pipes.json."""

import io
import os
import sys
import zipfile
from typing import Any, Dict, List, Optional, Tuple

from rocketlib import debug, warning

from ai.common.node_packages import content_digest

from .seed_apps import _tree_files, seed_manifest_entries, seed_root
from .seed_nodes import (
    bind_seed_public,
    mint_seed_version,
    newest_seed,
    seed_build_current,
    seed_lock,
    seed_public_current,
)

# The artifact kind of a pipeline on the rail.
KIND = 'pipe'


# =============================================================================
# MANIFEST DISCOVERY
# =============================================================================


def load_manifest_entries() -> List[Dict[str, Any]]:
    """
    Read ``<engine_dir>/seed/pipes.json`` and return its pipeline entries.

    Returns:
        The manifest's entry list ([] when the manifest is empty).

    Raises:
        FileNotFoundError: If pipes.json cannot be found (broken build).
    """
    return seed_manifest_entries(os.path.join(seed_root(), 'pipes.json'), 'pipes')


# =============================================================================
# THE PIPELINE FOLDER — its files, its digest, its bundle
# =============================================================================


def _local_pipe_root(folder: str) -> str:
    """Where the build puts a pipeline's seed: ``<engine_dir>/seed/pipes/<folder>/``."""
    return os.path.join(seed_root(), 'pipes', folder)


def local_pipe_files(folder: str) -> Dict[str, bytes]:
    """
    The files of a pipeline's seed folder, keyed by their path inside the folder.

    Read once per seed: the digest and the bundle come from the same bytes.

    Args:
        folder: The pipeline's folder name.

    Returns:
        ``{path with '/' separators: bytes}``; ``{}`` when there is no folder.

    Raises:
        OSError: When the folder or one of its files cannot be read: a seed
            must not record a digest that misses a file the pipeline ships.
    """
    root = _local_pipe_root(folder)
    if not os.path.isdir(root):
        return {}
    files: Dict[str, bytes] = {}
    for rel, abs_path in _tree_files(root):
        with open(abs_path, 'rb') as handle:
            files[rel] = handle.read()
    return files


def pipe_digest(files: Dict[str, bytes]) -> Optional[str]:
    """
    The digest of a pipeline folder's files (``node_packages.content_digest``), or None when there are none.

    Args:
        files: ``local_pipe_files``'s result.

    Returns:
        The digest, or None for a pipeline with no files to seed from.
    """
    return content_digest(files) if files else None


def pipe_version_of(files: Dict[str, bytes]) -> Tuple[Any, Dict[str, Any], Dict[str, Any], Dict[str, Any]]:
    """
    The folder as the pipe door reads a deployed bundle: the bundle, the artifact, its store block and its manifest.

    The folder is zipped as a packer zips one, and read by the door's own reader
    (``pipe_bundle.read_pipe_bundle``: one ``.pipe`` at the root, the store block
    checked, each file under its cap). The artifact is what
    ``cmd_deploy._deploy_add_pipe`` makes of that bundle: a missing display name
    filled with the file's stem, and the default store block for a pipe that
    carries none.

    The manifest is where a seed differs from a deploy: a seeded pipeline is
    internal (the platform's own code calls it by name) and is NOT listed, so
    its ``metadata.manifest`` is the name alone, the manifest of a version that
    carries no listing (``pipe_bundle.is_listed``). The Catalog shows no row for
    it, and it serves free, as an unlisted version does. The block's README and
    icon are still stored with the version.

    Args:
        files: ``local_pipe_files``'s result.

    Returns:
        ``(bundle, pipeline, block, manifest)``.

    Raises:
        ValueError: The folder is no pipeline bundle, or its pipe is not a pipe.
    """
    from ai.account.pipe_bundle import default_store_block, read_pipe_bundle, validate_store_block

    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w', zipfile.ZIP_DEFLATED) as archive:
        for rel in sorted(files):
            archive.writestr(rel, files[rel])
    bundle = read_pipe_bundle(data.getvalue())
    pipeline = bundle.pipeline
    if not pipeline.get('name'):
        pipeline['name'] = bundle.stem
    if str(pipeline.get('kind') or 'pipe') != KIND:
        raise ValueError(f'{bundle.stem}.pipe is not a pipe (kind {pipeline.get("kind")!r})')
    if 'store' not in pipeline:
        pipeline = {**pipeline, 'store': default_store_block()}
    block = validate_store_block(pipeline)
    return bundle, pipeline, block, {'name': str(pipeline['name'])}


# =============================================================================
# THE PRIMITIVE — mint one seed version, store its bundle's files
# =============================================================================


async def seed_pipe(
    account: Any, org_id: str, entry: Dict[str, Any], actor: Dict[str, Any], files: Dict[str, bytes], digest: str
) -> Dict[str, Any]:
    """
    Mint one pipes.json entry as a fresh, pre-approved rail version (``seed_nodes.mint_seed_version``).

    The version is checked as a deploy checks it (``deployments_publish``: the
    address grammar, the file's id against the name, the format marker, each
    component against the node it names, the parameters), its nodes read as
    the rail serves them with no caller, as a run with none reads them. What
    it uses is recorded from those nodes as the pipe door records it
    (``metadata.uses``, ``connection_uses.uses_of``). Its files are stored as
    the door stores a bundle's (``pipe_bundle.write_pipe_content``).

    Args:
        account: The active Account (either edition).
        org_id: Owning org: the platform org on SaaS, 'local' on OSS.
        entry: One pipes.json entry.
        actor: Audit actor for the registry rows.
        files: ``local_pipe_files``'s result for the entry's folder.
        digest: ``pipe_digest(files)``.

    Returns:
        The new registry entry.

    Raises:
        ValueError: The folder is no pipeline bundle, or the deploy checks refuse the pipe.
    """
    from ai.account.pipe_bundle import write_pipe_content
    from ai.modules.task import node_store
    from ai.modules.task.connection_uses import USES_KEY, uses_of

    pipe_name = str(entry['id'])
    bundle, pipeline, block, manifest = pipe_version_of(files)

    async def write_files(registered: Dict[str, Any]) -> None:
        # The seed has no user: the store view is the org's own, every path it writes is the org's
        await write_pipe_content(org_id, org_id, registered, bundle, block)

    with node_store.using(await node_store.resolve(None, pipeline, strict=False)):
        # What the version uses, read from its nodes as the rail serves them, as the pipe door records it
        metadata = {'manifest': manifest, USES_KEY: uses_of(pipeline)}
        return await mint_seed_version(account, org_id, pipe_name, pipeline, metadata, actor, digest, write_files, KIND)


# =============================================================================
# ONE ENTRY — current check, mint, bind
# =============================================================================


def _snapshot_of(row: Dict[str, Any]) -> Dict[str, Any]:
    """
    The public binding's snapshot of a pipe version: the one a deploy to ``@public`` writes, its display name.

    Args:
        row: The version's rail row.

    Returns:
        ``{'name': ...}``: the row's ``pipelineName``, else its manifest's name.
    """
    metadata = row.get('metadata') if isinstance(row.get('metadata'), dict) else {}
    manifest = metadata.get('manifest') if isinstance(metadata.get('manifest'), dict) else {}
    return {'name': str(row.get('pipelineName') or manifest.get('name') or '')}


async def seed_manifest_pipe(account: Any, org_id: str, entry: Dict[str, Any], actor: Dict[str, Any]) -> bool:
    """
    Register one pipes.json entry: a rail version and its public binding.

    - No seed version yet: the next version, bound to the public audience.
    - The newest seed version was seeded from this folder: nothing, except
      restoring a public binding that is missing or was left on an older seed
      version.
    - The folder changed: the next version, and the public binding moves to
      it. Older versions stay.

    A user's own deploy of the name is never replaced: it is no seed version,
    and while the public binding serves it a build never repoints it.

    Args:
        account: The active Account (either edition).
        org_id: Owning org: the platform org on SaaS, 'local' on OSS.
        entry: One pipes.json entry.
        actor: Audit actor for the registry rows.

    Returns:
        True when a version was minted or a binding restored, False when nothing was done.

    Raises:
        RuntimeError: The version lookup failed. A failed lookup must not read
            as an empty rail (it would mint a duplicate version).
    """
    pipe_name = str(entry['id'])
    folder = str(entry['folder'])

    # Step 1: the folder this build seeds from
    files = local_pipe_files(folder)
    digest = pipe_digest(files)
    if digest is None:
        warning(f'[seed_pipes] no pipeline folder at {_local_pipe_root(folder)}: {pipe_name} is not seeded (rebuild)')
        return False

    async def _load_rows() -> List[Dict[str, Any]]:
        try:
            return await account.deployments_versions(org_id, pipe_name)
        except Exception as exc:
            raise RuntimeError(f'{pipe_name}: version lookup failed, refusing to seed') from exc

    # Fast path (no lock): already current and bound on steady-state starts
    rows = await _load_rows()
    seed = newest_seed(rows)
    if seed is not None and seed_build_current(seed, digest):
        if await seed_public_current(account, org_id, KIND, pipe_name, rows, int(seed.get('version', 1))):
            return False

    async with seed_lock(org_id, KIND, pipe_name) as lease:
        # Step 2: re-read under the lock so a concurrent seeder's version or binding is observed
        rows = await _load_rows()
        seed = newest_seed(rows)

        if seed is not None and seed_build_current(seed, digest):
            # The version is there: a pointer that is not on it is bound to it
            version = int(seed.get('version', 1))
            if not await bind_seed_public(
                account, org_id, KIND, pipe_name, rows, version, _snapshot_of(seed), actor, lease=lease
            ):
                return False
            debug(f'[seed_pipes] restored the public binding of {pipe_name} v{version}')
            return True

        # Step 3: mint the version
        registered = await seed_pipe(account, org_id, entry, actor, files, digest)
        version = int(registered.get('version', 1))

        # Step 4: bind the public audience, unless it serves a deliberate deploy
        if not await bind_seed_public(
            account, org_id, KIND, pipe_name, rows, version, _snapshot_of(registered), actor, lease=lease
        ):
            debug(f'[seed_pipes] {pipe_name}: the public binding serves a direct deploy and is left alone')
        return True


# =============================================================================
# THE WALK — shared loop over pipes.json
# =============================================================================


async def seed_pipes_from_manifest(account: Any, org_id: str, actor: Dict[str, Any]) -> Dict[str, Any]:
    """
    Walk pipes.json and seed every pipeline that is absent or changed.

    Safe to run again: a pipeline whose newest seed version matches the build
    is left as it is. One pipeline's failure is reported and does not stop the
    rest. Run after the nodes: a pipe is checked against the nodes it names.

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
        warning(f'[seed_pipes] failed to load seed/pipes.json: {exc}')
        return {'total': 0, 'seeded': 0, 'skipped': 0, 'failed': 0, 'error': str(exc)}

    # A pipe is checked against its nodes, and a node's credential type is known only once the
    # declarations of the seeded nodes have been read. The node seed has just put them on the rail and
    # the server reads them after its start, so they are read here first: without this every pipe's
    # node is logged as declaring a credential type the server does not know.
    from ai.modules.task import node_store

    await node_store.refresh_declarations()

    seeded = 0
    skipped = 0
    failed = 0
    for entry in entries:
        try:
            if await seed_manifest_pipe(account, org_id, entry, actor):
                seeded += 1
            else:
                skipped += 1
        except Exception as exc:
            failed += 1
            debug(f'[seed_pipes] FAILED to seed {entry.get("id", "?")}: {exc}')
            # Where the operator who ran the seed is looking
            print(f'seed FAILED: {entry.get("id", "?")}: {exc}', file=sys.stderr)

    debug(f'[seed_pipes] seeded {seeded} pipeline(s), {skipped} already on the rail, {failed} failed')
    return {'total': len(entries), 'seeded': seeded, 'skipped': skipped, 'failed': failed}
