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
import io
import json
import os
import re
import stat
import sys
import urllib.error
import urllib.request
import zipfile
from typing import Any, Awaitable, Callable, Dict, List, Optional, Set, Tuple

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


def _digest_of(entry: Any) -> Optional[str]:
    """
    The digest the list gives a node, or None for a node with none.

    Every node of a current server has one (a published node its row's, a node the engine serves itself a digest
    of its definition); only a server that predates the digests sends none, and such a node is fetched on every
    sync.

    Args:
        entry: The node's list entry.

    Returns:
        The digest, or None.
    """
    digest = entry.get('sha256') if isinstance(entry, dict) else None
    return digest if isinstance(digest, str) and digest else None


def _read_sync_record(sidecar_path: str) -> Tuple[Any, Dict[str, Dict[str, str]]]:
    """
    Read the sidecar. A missing or unreadable one is an empty record, so every node is fetched again.

    Args:
        sidecar_path: Path of ``.rocketride/services-sync.json``.

    Returns:
        The recorded list version and the per-node records.
    """
    try:
        with open(sidecar_path, 'r', encoding='utf-8') as f:
            parsed = json.load(f)
    except (OSError, ValueError):
        return None, {}
    if not isinstance(parsed, dict):
        return None, {}
    nodes: Dict[str, Dict[str, str]] = {}
    if isinstance(parsed.get('nodes'), dict):
        for name, record in parsed['nodes'].items():
            digest = _digest_of(record)
            if digest:
                nodes[name] = {'sha256': digest}
    return parsed.get('version'), nodes


def _is_regular_file(target: str) -> bool:
    """
    Whether a path is a regular file itself (a link to one is not).

    Args:
        target: The path.

    Returns:
        True for a regular file.
    """
    try:
        return stat.S_ISREG(os.lstat(target).st_mode)
    except OSError:
        return False


class ServiceCatalogSyncRefused(RuntimeError):
    """The sync refused to run: the workspace's catalog folder is a link or does not resolve inside the workspace."""


# A reparse tag with this bit set names another place (a symlink, a junction, a WSL link): a link, never a folder
_REPARSE_NAME_SURROGATE = 0x20000000


def _is_link(info: os.stat_result) -> bool:
    """
    Whether an lstat result (or a listing entry's stat with no follow) is a link: a symlink, or on Windows a junction
    or any other reparse point that names another place.

    Args:
        info: The stat result, taken without following a link.

    Returns:
        True for a link.
    """
    if stat.S_ISLNK(info.st_mode):
        return True
    if getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return bool(getattr(info, 'st_reparse_tag', 0) & _REPARSE_NAME_SURROGATE)
    return False


def _extended_path(target: str) -> str:
    """
    The path a removal is made through: on Windows the extended-length (``\\\\?\\``) form of the absolute path.

    Without it Windows trims trailing dots and spaces from the last part of a path, so a removal of ``schema\\...``
    acts on the schema folder itself, and a listing of it goes through whatever ``...`` is. Elsewhere the path as is.

    Args:
        target: An absolute path.

    Returns:
        The path to remove through.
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
    Remove one entry the sync owns, never following a link: a link is unlinked and what it points at stays, a
    folder is emptied the same way entry by entry (a link found deeper is unlinked too) and removed, anything else
    is deleted.

    Args:
        target: The entry's path (extended-length on Windows), built from its folder's listing.
        info: The entry's stat taken with no follow, from that listing.

    Raises:
        OSError: The platform refuses a removal (a locked file, a permission).
    """
    if _is_link(info):
        if getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_DIRECTORY:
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


async def sync_service_catalog(
    workspace_root: str,
    services: Dict[str, Any],
    fetch_service: ServiceFetcher,
    on_progress: Optional[ProgressSink] = None,
    *,
    engine_version: Optional[int] = None,
) -> None:
    """
    Sync the services catalog + per-component schemas into .rocketride/.

    The workspace is a cache of what the server serves, keyed by each
    node's digest (``sha256`` on the list entry). A node's full definition
    is fetched, one node per request and at most
    ``SERVICE_FETCH_CONCURRENCY`` at a time, only when it has no schema
    file, the sidecar (``.rocketride/services-sync.json``) has no record
    of it, its digest differs from the recorded one, the list gives it no
    digest (a server that predates the digests), or the list's ``version`` differs from the recorded one (an
    engine upgrade can change an expansion without changing a digest).
    Every other schema file is left untouched. A node whose fetch fails
    keeps its schema file and its old record, so the next sync retries it.

    The sync owns three things and nothing else: the schema folder, which
    after a sync holds exactly what the server serves (one file per node,
    every older file and folder removed, a link unlinked and never
    followed; an entry the platform will not let go of is named and the
    sync goes on), and ``services-catalog.json`` (name, classType,
    first-sentence description, lanes, and the optional ``invoke``,
    ``sourceKind``, ``capabilities`` and ``sha256``) and
    ``services-sync.json``, both rewritten whole from the list each run.
    Nothing else under ``.rocketride/`` or in the workspace is touched.
    The sync never works through a link: a ``.rocketride`` or schema folder
    that is a link, or resolves outside its place in the workspace, is
    refused before anything is read, written or removed; an entry whose
    name ends in a dot or a space is named and left alone; and a node
    whose name is held by something that could not be removed fails, with
    nothing written to it.

    The schema file is the fetched definition VERBATIM: the node's
    configuration schema as ``get_service(name)`` answers it for this
    connection, which is what anything writing a ``.pipe`` — a generator,
    a builder, an agent — reads to know what a component takes.

    Args:
        workspace_root: Workspace directory.
        services: The services map from the client's ``get_services()``.
        fetch_service: Asks the server for one node's full definition.
        on_progress: Progress line sink.
        engine_version: The list's ``version``.

    Raises:
        ServiceCatalogSyncRefused: ``.rocketride`` or its schema folder is a link, not a folder, or resolves
            elsewhere; the reason is also sent to ``on_progress``, and nothing was touched.
    """
    progress = on_progress or (lambda line: None)
    workspace_root = os.path.abspath(workspace_root)
    cache_dir = os.path.join(workspace_root, '.rocketride')
    schema_dir = os.path.join(cache_dir, 'schema')
    sidecar_path = os.path.join(cache_dir, SERVICES_SYNC_FILE)

    # step: the boundary, before anything is read, written or removed. A .rocketride or schema folder that is a
    # link (or resolves elsewhere) would carry every write and every removal of the sync to where it points
    real_root = os.path.realpath(workspace_root)
    for folder, relative in ((cache_dir, ('.rocketride',)), (schema_dir, ('.rocketride', 'schema'))):
        refusal = _check_catalog_folder(folder, os.path.join(real_root, *relative))
        if refusal:
            progress(refusal)
            raise ServiceCatalogSyncRefused(refusal)
    os.makedirs(schema_dir, exist_ok=True)

    recorded_version, recorded_nodes = _read_sync_record(sidecar_path)
    version_changed = recorded_version != engine_version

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
            continue
        expected.add(f'{safe_name}.json')
        schema_paths[name] = schema_path

    # step: the folder holds exactly what the server serves. Every direct
    # child that is not an expected schema FILE goes, by its name from the
    # listing: a file of a node no longer served (a rename leaves one), a
    # stray file, a folder with everything in it, a link (never followed),
    # and an expected name present as a folder. An older entry left beside
    # the current ones would be read as a node the server serves
    # What each entry is comes from the listing itself, never from a path rebuilt from its name; removals go
    # through the extended-length path on Windows, so no trimmed name can stand for another entry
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
    for name, schema_path in schema_paths.items():
        if os.path.basename(schema_path) in blocked:
            # A write would go through whatever holds the name (a link it could not unlink): the node fails
            failed.add(name)
            progress(f'Could not write the schema file of {name}: what holds its name could not be removed.')
            continue
        digest = _digest_of(services[name])
        record = recorded_nodes.get(name)
        if (
            version_changed
            or not digest
            or not record
            or record['sha256'] != digest
            or not _is_regular_file(schema_path)
        ):
            to_fetch.append(name)

    # step: fetch the stale components, a few at a time
    pending = iter(to_fetch)

    async def worker() -> None:
        # Each worker takes the next name until none is left; the iterator is shared, and the event loop
        # runs one worker at a time between awaits, so no name is taken twice
        for name in pending:
            schema_path = schema_paths[name]
            reason = 'the server returned no definition'
            written = False
            try:
                definition = await fetch_service(name)
                if isinstance(definition, dict):
                    # Inside the try: a write the platform refuses (a folder that would not go) fails this
                    # node alone, not the sync
                    write_if_changed(schema_path, json.dumps(definition, indent=2).encode('utf-8'))
                    written = True
            except Exception as err:  # noqa: BLE001 - one node that cannot be fetched is named, not fatal
                reason = str(err)
            if written:
                fetched.add(name)
            else:
                failed.add(name)
                kept = 'kept its previous schema file' if _is_regular_file(schema_path) else 'it has no schema file'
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
        # How work reaches a source, and the engine flags a component
        # declares: a chooser cannot derive either from the fields above
        if definition.get('sourceKind') is not None:
            entry['sourceKind'] = definition['sourceKind']
        if definition.get('capabilities') is not None:
            entry['capabilities'] = definition['capabilities']
        digest = _digest_of(definition)
        if digest:
            entry['sha256'] = digest
        catalog.append(entry)
    write_if_changed(
        os.path.join(workspace_root, '.rocketride', 'services-catalog.json'),
        json.dumps(catalog, indent=2).encode('utf-8'),
    )

    # step: the sidecar, last: a record only for a node whose file now
    # matches its digest; a failed node keeps its old record so its digest
    # still differs next time and it is fetched again
    nodes: Dict[str, Dict[str, str]] = {}
    for name in schema_paths:
        digest = _digest_of(services[name])
        if name in failed:
            if name in recorded_nodes:
                nodes[name] = recorded_nodes[name]
        elif digest:
            nodes[name] = {'sha256': digest}
    # A refetch of everything for a new list version that did not complete
    # keeps the old version, so the next sync refetches everything again: the
    # old record of a node that failed would otherwise match its digest
    version = recorded_version if version_changed and failed else engine_version
    write_if_changed(sidecar_path, json.dumps({'version': version, 'nodes': nodes}, indent=2).encode('utf-8'))

    kept_count = len(schema_paths) - len(fetched) - len(failed)
    progress(
        f'Service catalog synced ({len(catalog)} components): {len(fetched)} fetched, {kept_count} kept, '
        f'{removed} removed, {len(failed)} failed.'
    )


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
