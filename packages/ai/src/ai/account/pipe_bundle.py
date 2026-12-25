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

"""The pipeline BUNDLE on the server side (plan 9, C.17b): the store block, the zip, the content.

A pipe's store manifest is the root ``store`` block INSIDE the pipeline JSON
(:data:`STORE_KEYS`): display facts only, beside the pipe's own root keys
(``project_id``, ``name``, ``description``, ``source``), which are never
duplicated. Every pipe version carries the block: a pipe deployed without
one gets the default block at the door (:func:`default_store_block`), and
the version's ``metadata.manifest`` is shaped from the block plus the root
keys (:func:`pipe_manifest`). ``icon`` is optional: a pipe without one
leaves it unset; a declared icon must be in the bundle.

The client packs the pipe's folder into one zip and sends it as the binary
``data`` frame of ``rrext_deploy add kind='pipe'`` beside the pipeline dict:
exactly one ``.pipe`` at the zip root (the artifact) plus the files the block
declares (``icon``, ``readme``) and the files the readme references, with
their layout relative to the pipe's directory (``docs/README.md``,
``images/a.png``). :func:`read_pipe_bundle` parses and guards the zip,
:func:`write_pipe_content` stores only declared and README-referenced entries
under the version's content dir (``<content dir>/store/``, the serving root
``/pipelines/<id>/v<N>/<path>`` maps to), compensating like the app door. A
file the block declares but the zip lacks fails the write, so the version
lands on ``failed`` with a message naming the file. The zip guards are the app
door's (``app_deploy._zip_guard``): one bomb rule for every kind.
"""

import io
import json
import re
import zipfile
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from rocketlib import debug

from ai.account.deployment_backend import artifact_content_dir
from ai.account.roots import KIND_ORG, format_root
from ai.account.store import fold_path

# ==== Limits ==================================================================

#: The readme cap (a store page, not a book).
MAX_PIPE_README_BYTES = 1024 * 1024

#: The icon cap (the app packer's bound).
MAX_PIPE_ICON_BYTES = 256 * 1024

#: The cap on any other bundled file, a readme image for one (the app packer's bound).
MAX_PIPE_FILE_BYTES = 10 * 1024 * 1024

#: The listing's title (a pipe's root ``name``, an app's ``appManifest.name``), a tagline and a link's label, in
#: characters (code points): one line on a store card, the bound the shell contract puts on a page title.
MAX_LISTING_TITLE = 300

#: The listing's description (a pipe's root ``description``, an app's ``appManifest.description``), in characters:
#: the bound the shell contract puts on a page description. The long form is the readme.
MAX_LISTING_DESCRIPTION = 1000

#: The most entries ``categories`` and ``tags`` each hold, and the most ``links``.
MAX_LISTING_ENTRIES = 20

#: One category or tag, in characters: a word or two on a chip.
MAX_LISTING_TERM = 64

#: One link's URL, in characters: the bound the shell contract puts on a URL.
MAX_LISTING_URL = 2048

#: The dir under a pipe version's content dir that holds the bundle's files: its serving root.
PIPE_STORE_DIR = 'store'

#: The keys of the root ``store`` block; anything else refuses the deploy.
STORE_KEYS = frozenset({'tagline', 'categories', 'tags', 'icon', 'readme', 'links', 'mode', 'billing', 'version'})

#: The pipeline's own version, set by its author as an app's is in package.json:
#: major.minor.patch with an optional pre-release tag. It is what a tile shows;
#: the registry's version NUMBER stays what a deploy or a pin names.
STORE_VERSION = re.compile(
    r'(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(-(0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*)(\.(0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*))*)?'
)

#: The listing modes, the app model (plan 8.4).
STORE_MODES = ('free', 'subscription', 'paywall')


# ==== Types ===================================================================


@dataclass
class PipeBundle:
    """One parsed bundle zip."""

    pipeline: Dict[str, Any]
    """The pipe's JSON (the artifact)."""
    stem: str
    """The pipe file's stem (its basename without ``.pipe``)."""
    entries: List[str] = field(default_factory=list)
    """Every entry stored beside the artifact (never the pipe itself), with its layout."""
    archive: Any = None
    """The open zip (content is read from it at write time)."""


# ==== The store block =========================================================


def _relative_path(block_key: str, value: Any) -> str:
    """A declared file path, normalised; refuses an absolute or escaping one."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'store.{block_key} must be a relative file path')
    rel = value.strip().replace('\\', '/')
    parts = [p for p in rel.split('/') if p not in ('', '.')]
    if rel.startswith('/') or not parts or '..' in parts:
        raise ValueError(f'store.{block_key} must be a path inside the pipeline folder')
    return '/'.join(parts)


def _string_list(block_key: str, value: Any) -> List[str]:
    """A list of strings, or the refusal naming the key."""
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError(f'store.{block_key} must be a list of strings')
    return list(value)


def _check_billing(value: Any) -> Dict[str, Any]:
    """The billing shape: ``{'plans': [...]}`` with a list of plan objects.

    The shape rule only, as the app door applies at deploy on every edition:
    the plan FLOORS (what a plan may charge) are checked where the plans
    become prices, at approval (the SaaS marketplace's ``validate_plan_floors``).
    """
    if not isinstance(value, dict):
        raise ValueError('store.billing must be an object with a plans list')
    unknown = [key for key in value if key != 'plans']
    if unknown:
        raise ValueError(f'store.billing: unknown key "{unknown[0]}" (allowed: plans)')
    plans = value.get('plans')
    if not isinstance(plans, list) or any(not isinstance(plan, dict) for plan in plans):
        raise ValueError('store.billing.plans must be a list of plan objects')
    return {'plans': [dict(plan) for plan in plans]}


def listing_text_problems(fields: Dict[str, Any], prefix: str) -> List[str]:
    """
    Why a listing's text fields do not fit the store: one line per field past its bound, naming it.

    The one rule for both kinds: a pipe's store block and root keys, and an
    app's ``appManifest``. Only the bounds are checked here; a field of the
    wrong type is the caller's own shape check's to refuse, and is skipped.
    Lengths are characters (code points).

    Args:
        fields: The listing's fields as given: any of ``name`` and
            ``tagline`` (:data:`MAX_LISTING_TITLE`), ``description``
            (:data:`MAX_LISTING_DESCRIPTION`), ``categories`` and ``tags``
            (:data:`MAX_LISTING_ENTRIES` entries of :data:`MAX_LISTING_TERM`)
            and ``links`` (:data:`MAX_LISTING_ENTRIES` labels of
            :data:`MAX_LISTING_TITLE`, URLs of :data:`MAX_LISTING_URL`).
        prefix: What names a field in a message (``store.``, ``appManifest.``).

    Returns:
        ``<prefix><field>: ...`` for each field past its bound; empty when every one fits.
    """
    problems: List[str] = []

    # Step 1: the one-line and the paragraph texts
    texts = (('name', MAX_LISTING_TITLE), ('tagline', MAX_LISTING_TITLE), ('description', MAX_LISTING_DESCRIPTION))
    for key, bound in texts:
        value = fields.get(key)
        if isinstance(value, str) and len(value) > bound:
            problems.append(f'{prefix}{key}: at most {bound} characters ({len(value)} given)')

    # Step 2: the term lists, by count and by entry
    for key in ('categories', 'tags'):
        value = fields.get(key)
        if not isinstance(value, list):
            continue
        if len(value) > MAX_LISTING_ENTRIES:
            problems.append(f'{prefix}{key}: at most {MAX_LISTING_ENTRIES} entries ({len(value)} given)')
        elif any(isinstance(term, str) and len(term) > MAX_LISTING_TERM for term in value):
            problems.append(f'{prefix}{key}: each entry at most {MAX_LISTING_TERM} characters')

    # Step 3: the links, by count, then each label and URL
    links = fields.get('links')
    if isinstance(links, dict):
        if len(links) > MAX_LISTING_ENTRIES:
            problems.append(f'{prefix}links: at most {MAX_LISTING_ENTRIES} links ({len(links)} given)')
        elif any(isinstance(label, str) and len(label) > MAX_LISTING_TITLE for label in links):
            problems.append(f'{prefix}links: each label at most {MAX_LISTING_TITLE} characters')
        elif any(isinstance(url, str) and len(url) > MAX_LISTING_URL for url in links.values()):
            problems.append(f'{prefix}links: each URL at most {MAX_LISTING_URL} characters')
    return problems


def validate_store_block(pipeline: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The pipe's root ``store`` block, checked, or None when the pipe carries none.

    The listing's text is bounded with it (:func:`listing_text_problems`):
    the block's own fields, and the pipe's root ``name`` and ``description``,
    which are the listing's title and description.

    Args:
        pipeline: The pipe's JSON.

    Returns:
        The block with its paths normalised (``icon``/``readme`` relative,
        forward slashes), or None for a pipe without one (the deploy door
        gives it :func:`default_store_block`).

    Raises:
        ValueError: The block is not an object, carries an unknown key, a
            value of the wrong type, a mode outside :data:`STORE_MODES`, a
            declared path outside the folder, a malformed billing block, or
            a listing text past its bound.
    """
    if 'store' not in pipeline:
        return None
    block = pipeline['store']
    if not isinstance(block, dict):
        raise ValueError('store must be an object')
    # Step 1: the key set
    unknown = [key for key in block if key not in STORE_KEYS]
    if unknown:
        raise ValueError(f'store: unknown key "{unknown[0]}" (allowed: {", ".join(sorted(STORE_KEYS))})')
    # Step 2: each value's shape
    out: Dict[str, Any] = {}
    if 'tagline' in block:
        if not isinstance(block['tagline'], str):
            raise ValueError('store.tagline must be a string')
        out['tagline'] = block['tagline']
    if 'version' in block:
        if not isinstance(block['version'], str) or not STORE_VERSION.fullmatch(block['version']):
            raise ValueError('store.version must be a version such as 1.0.0 (major.minor.patch)')
        out['version'] = block['version']
    for key in ('categories', 'tags'):
        if key in block:
            out[key] = _string_list(key, block[key])
    for key in ('icon', 'readme'):
        if key in block:
            out[key] = _relative_path(key, block[key])
    if 'links' in block:
        links = block['links']
        if not isinstance(links, dict) or any(
            not isinstance(k, str) or not isinstance(v, str) for k, v in links.items()
        ):
            raise ValueError('store.links must be an object of strings')
        out['links'] = dict(links)
    if 'mode' in block:
        if block['mode'] not in STORE_MODES:
            raise ValueError('store.mode must be free, subscription or paywall')
        out['mode'] = block['mode']
    if 'billing' in block:
        out['billing'] = _check_billing(block['billing'])

    # Step 3: the listing's text within its bounds: the pipe's title and description, then the block's fields
    root = {key: pipeline[key] for key in ('name', 'description') if key in pipeline}
    # Text or nothing: the manifest writes either as str(value), so a list would be published as its repr,
    # brackets and quotes included, and the length check below reads strings only. null means none, as before
    for key, value in root.items():
        if value is not None and not isinstance(value, str):
            raise ValueError(f'pipeline.{key} must be a string')
    problems = listing_text_problems(root, 'pipeline.') + listing_text_problems(out, 'store.')
    if problems:
        raise ValueError('; '.join(problems))
    return out


def default_store_block() -> Dict[str, Any]:
    """The block the deploy door gives a pipe that carries none: a fresh dict each call.

    The SDK scaffolds' default block without its file keys: no ``icon`` (a
    pipe without one leaves it unset) and no ``readme`` (the server cannot
    know of a file nobody declared). It lists the pipe as free, with nothing
    to store beside the artifact.

    Returns:
        The block: ``version``, ``tagline``, ``categories``, ``tags``,
        ``links``, ``mode`` and ``billing``.
    """
    return {
        'version': '1.0.0',
        'tagline': '',
        'categories': ['pipeline'],
        'tags': [],
        'links': {},
        'mode': 'free',
        'billing': {'plans': []},
    }


def declared_files(block: Optional[Dict[str, Any]]) -> Dict[str, str]:
    """The files a block names, ``{key: path}`` (``icon``, ``readme``); empty without a block."""
    return {key: block[key] for key in ('icon', 'readme') if block and block.get(key)}


def _role_key(name: str) -> str:
    """
    The one spelling of a bundle path for every spelling some store writes as the same file.

    The store's path rule (``file_store.normalize_path``) turns ``\\`` into
    ``/`` and drops empty and ``.`` segments, and a store on a volume that
    folds names (``store.fold_path``) writes ``README.md`` and ``readme.MD``
    as one file. The key does both, on every store, so a bundle is judged
    the same wherever it is deployed.

    Args:
        name: A zip entry name or a declared path.

    Returns:
        The path, ``/``-joined without empty or ``.`` segments, folded.
    """
    parts = [part for part in name.replace('\\', '/').split('/') if part not in ('', '.')]
    return fold_path('/'.join(parts))


# ==== Read ====================================================================


def read_pipe_bundle(data: 'bytes | bytearray | memoryview') -> PipeBundle:
    """Parse and guard a bundle zip.

    The caps are per role: the file the block names as ``readme`` may hold
    :data:`MAX_PIPE_README_BYTES`, the ``icon`` :data:`MAX_PIPE_ICON_BYTES`,
    every other entry :data:`MAX_PIPE_FILE_BYTES`. An entry takes a role's
    cap when the store would write it as that role's file (:func:`_role_key`),
    whatever its spelling in the zip. Presence of a declared
    file is NOT checked here: that is the content stage's job
    (:func:`write_pipe_content`), so a missing file fails the version
    instead of refusing the deploy.

    Args:
        data: The zip bytes (or memoryview) from the ``data`` frame.

    Returns:
        The bundle: the pipe's JSON, its stem and the content entry names.

    Raises:
        ValueError: Not a zip, an unsafe or oversized archive, not exactly
            one ``.pipe`` at the root, an unparseable pipe, an invalid store
            block, or an entry over its cap.
    """
    # Deferred: the zip guard has one home on the app door; app_deploy
    # imports this package's siblings
    from ai.account import app_deploy

    data_len = data.nbytes if isinstance(data, memoryview) else len(data)
    if data_len > app_deploy._ZIP_MAX_ZIPPED:
        raise ValueError(f'pipeline bundle is over the {app_deploy._ZIP_MAX_ZIPPED // (1024 * 1024)} MB limit')
    _zip_guard = app_deploy._zip_guard

    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise ValueError('data is not a valid zip archive (the pipeline bundle)') from exc
    guard_error = _zip_guard(archive)
    if guard_error:
        raise ValueError(guard_error)

    # Step 1: exactly one .pipe at the root
    names = [n for n in archive.namelist() if not n.endswith('/')]
    pipes = [n for n in names if n.endswith('.pipe') and '/' not in n]
    if len(pipes) != 1:
        raise ValueError(f'a pipeline bundle holds exactly one .pipe at its root ({len(pipes)} found)')
    stem = pipes[0][: -len('.pipe')]
    try:
        pipeline = json.loads(archive.read(pipes[0]).decode('utf-8'))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValueError(f'{pipes[0]} is not valid JSON: {exc}') from exc
    if not isinstance(pipeline, dict) or not pipeline:
        raise ValueError(f'{pipes[0]} must hold a non-empty JSON object')

    # Step 2: every other entry under its role's cap. The role is the file the store writes: an entry that is
    # another spelling of the declared readme or icon (another case, a './' or '//', a backslash) lands on that
    # same file on a store that folds names or paths, so it takes that role's cap whatever its spelling
    declared = declared_files(validate_store_block(pipeline))
    roles = (('readme', MAX_PIPE_README_BYTES), ('icon', MAX_PIPE_ICON_BYTES))
    caps = {_role_key(declared[key]): cap for key, cap in roles if declared.get(key)}
    entries: List[str] = []
    for name in names:
        if name == pipes[0]:
            continue
        cap = caps.get(_role_key(name), MAX_PIPE_FILE_BYTES)
        if archive.getinfo(name).file_size > cap:
            raise ValueError(f'{name} exceeds {cap} bytes')
        entries.append(name)
    return PipeBundle(pipeline=pipeline, stem=stem, entries=entries, archive=archive)


# ==== Manifest ================================================================


def pipe_manifest(pipeline: Dict[str, Any], block: Dict[str, Any]) -> Dict[str, Any]:
    """The ``metadata.manifest`` of a LISTED pipe version: the block plus the pipe's root keys (plan 9).

    The field names an app's manifest carries: ``name``, ``description`` and
    ``defaultSource`` from the pipe's root keys; ``tagline``, ``categories``,
    ``tags``, ``icon``, ``readme`` (relative paths; the catalog row turns
    them into URLs), ``links`` and ``mode`` from the block, and the pricing
    EXACTLY as an app manifest stores it: ``billing: {plans: [...]}``, present
    only when the block carries it (the SaaS approve path and review listing read
    ``manifest.billing`` for both kinds). Never a publisher or author
    (derived at publish, plan S7).

    Args:
        pipeline: The pipe's JSON.
        block: The validated store block (:func:`validate_store_block`).

    Returns:
        The manifest dict.
    """
    manifest: Dict[str, Any] = {
        'name': str(pipeline.get('name') or pipeline.get('project_id') or ''),
        'description': str(pipeline.get('description') or ''),
        'defaultSource': str(pipeline.get('source') or ''),
        'tagline': str(block.get('tagline') or ''),
        'categories': list(block.get('categories') or []),
        'tags': list(block.get('tags') or []),
        'icon': str(block.get('icon') or ''),
        'readme': str(block.get('readme') or ''),
        'links': dict(block.get('links') or {}),
        'mode': str(block.get('mode') or 'free'),
    }
    # The author's version, when the block declares one (a block written
    # before the key existed declares none, and its tile shows none)
    if block.get('version'):
        manifest['version'] = str(block['version'])
    if block.get('billing'):
        manifest['billing'] = {'plans': list(block['billing'].get('plans') or [])}
    return manifest


def is_listed(manifest: Any) -> bool:
    """Whether a pipe version's ``metadata.manifest`` was shaped from a store block.

    Both backends synthesize a minimal ``{'name': ...}`` manifest for a
    deploy that carried none, so presence alone says nothing; the block's
    ``mode`` is written on every listed manifest and on no other.
    """
    return isinstance(manifest, dict) and 'mode' in manifest


# ==== The README rule =========================================================


def _is_starter_readme(text: str) -> bool:
    """Whether ``text`` is the starter README every scaffold writes, unchanged, for whatever name it was given."""
    from rocketride._pipe_bundle import pipe_readme_stub

    title = text.split('\n', 1)[0]
    return title.startswith('# ') and text == pipe_readme_stub(title[2:]).strip()


def readme_refusal(path: str, data: Optional[bytes]) -> Optional[str]:
    """Why a pipe version may not go live for want of a real README, or None when it has one (plan 5).

    A README is real when the store block names it, the version holds the
    file, and the file says more than whitespace or the scaffold's starter
    text (``rocketride._pipe_bundle.pipe_readme_stub``, the browser's twin
    included). Line endings and surrounding whitespace don't count.

    Args:
        path: The README the store block names ('' when it names none).
        data: The file's bytes, or None when the version doesn't hold it.

    Returns:
        The refusal, saying how to fix it, or None.
    """
    if not path:
        problem = 'its store block names none'
    elif data is None:
        problem = f'its store block names "{path}", but the file is missing'
    else:
        text = data.decode('utf-8', errors='replace').replace('\r\n', '\n').strip()
        if text and not _is_starter_readme(text):
            return None
        problem = f'"{path}" is empty' if not text else f'"{path}" is still the starter text'
    return (
        f"A pipe can't go live without a README that says what it does: {problem}. "
        'Write README.md beside the .pipe, name it in the store block ("readme": "README.md"), '
        "then add the folder as a new version and point the audience at it: the browser's Deploy card, "
        '`rocketride deploy add <file>.pipe --deploy-to <target>`, or deploy.add_pipe in the SDK.'
    )


def bundle_readme(block: Dict[str, Any], bundle: Optional[PipeBundle]) -> Tuple[str, Optional[bytes]]:
    """The README a store block names, and its bytes in the bundle (None when the bundle lacks it)."""
    path = str(block.get('readme') or '')
    if not path or bundle is None or path not in bundle.entries:
        return path, None
    return path, bundle.archive.read(path)


# ==== Content ================================================================


def store_home_of(org_id: str, entry: Dict[str, Any]) -> str:
    """The Store path of a pipe version's serving dir (``=org/<oid>/.../store``).

    Raises:
        ValueError: The entry carries no usable artifact path.
    """
    content_root = artifact_content_dir(str(entry.get('artifactPath') or ''))
    org_prefix = f'orgs/{org_id}/files/'
    if not content_root.startswith(org_prefix):
        raise ValueError(f'registry entry carries no usable artifactPath ({content_root!r})')
    return format_root(KIND_ORG, org_id, by_id=True, rest=f'{content_root[len(org_prefix) :]}/{PIPE_STORE_DIR}')


async def write_pipe_content(
    org_id: str, user_id: str, entry: Dict[str, Any], bundle: Optional[PipeBundle], block: Dict[str, Any]
) -> List[str]:
    """Store the bundle's files under the version's serving dir, keeping their layout.

    Everything goes through the Store interface under the internal identity
    (the same pattern as the app door and the run-log writer). A file the
    block declares that the bundle lacks raises BEFORE any write; on any
    failure every path written so far is deleted, best effort, and the
    error is raised for the door to flip the version 'failed'.

    What is stored is what the block accounts for: the files it names
    (``icon``, ``readme``) and, when a ``readme`` is declared, the files that
    ``readme`` actually references (resolved relative to the ``readme`` using
    the same scanner as the SDK packers). Every other zip entry is left out,
    because the serving dir is public for a published version and a hand-made
    zip may carry unreferenced files.

    Args:
        org_id: The publisher org.
        user_id: The deploying user (the store's client id).
        entry: The registry entry the publish returned (its artifactPath names the home).
        bundle: The parsed bundle, or None when the deploy sent no zip.
        block: The validated store block.

    Returns:
        The store paths written.

    Raises:
        ValueError: The entry carries no usable artifact path, a declared
            file is missing from the bundle, or the declared readme stream
            exceeds :data:`MAX_PIPE_README_BYTES`.
        Exception: A store write failed (after the compensation delete).
    """
    from ai.account.models import RequestContext
    from ai.account.store import Store

    # Step 1: every declared file is in the zip
    declared = declared_files(block)
    present = set(bundle.entries) if bundle else set()
    for key, path in declared.items():
        if path not in present:
            raise ValueError(f'the store block names {key} "{path}" but the bundle has no such file')
    if bundle is None:
        return []

    # Step 2: the entries the block accounts for (see the docstring)
    named = set(declared.values())
    readme = declared.get('readme')
    if readme:
        from rocketride._pipe_bundle import pipe_store_files

        with bundle.archive.open(readme) as handle:
            raw = handle.read(MAX_PIPE_README_BYTES + 1)
        if len(raw) > MAX_PIPE_README_BYTES:
            raise ValueError(f'{readme} exceeds {MAX_PIPE_README_BYTES} bytes')
        readme_text = raw.decode('utf-8', errors='replace')
        named.update(pipe_store_files(block, readme_text, readme)['referenced'])
    names = [name for name in bundle.entries if name in named]
    if not names:
        return []

    # Step 3: the writes, recorded before each so a partial write is still rolled back
    home = store_home_of(org_id, entry)
    fs = Store.file_store(RequestContext.internal('pipe-deploy'), client_id=user_id)
    written: List[str] = []
    try:
        for name in names:
            path = f'{home}/{name}'
            written.append(path)
            await fs.write(path, bundle.archive.read(name))
    except Exception:
        for path in written:
            try:
                await fs.delete(path)
            except Exception:
                pass  # best-effort: the 'failed' state alone gates serving
        debug(f'[pipe_bundle] content write failed for {entry.get("version")}: rolled back {len(written)} path(s)')
        raise
    return written


async def stored_readme(org_id: str, entry: Dict[str, Any]) -> Tuple[str, Optional[bytes]]:
    """The README a stored pipe version's manifest names, and its bytes (None when the version doesn't hold it).

    Raises:
        StorageError: The read failed for any reason but a missing file.
    """
    from ai.account.models import RequestContext
    from ai.account.store import StorageNotFoundError, Store

    metadata = entry.get('metadata') if isinstance(entry.get('metadata'), dict) else {}
    manifest = metadata.get('manifest') if isinstance(metadata.get('manifest'), dict) else {}
    path = str(manifest.get('readme') or '')
    if not path:
        return '', None
    # The content sits under its publisher org's id root, which anchors the read
    fs = Store.file_store(RequestContext.internal('pipe-deploy'), client_id=org_id)
    try:
        return path, await fs.read(f'{store_home_of(org_id, entry)}/{path}', max_size=MAX_PIPE_README_BYTES)
    except StorageNotFoundError:
        return path, None
