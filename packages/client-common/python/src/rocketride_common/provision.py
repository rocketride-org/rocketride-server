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
agent docs bundle install, agent skills install, services catalog sync (a cache of the server's
node definitions keyed by each node's digest), stub marker merge,
gitignore entries, and ``/client/*`` artifact vendoring.

Everything here is plain stdlib (fs + urllib + zipfile) — no IDE or
framework APIs. Progress reporting is a caller-supplied callback.

Behavioral twin of ``client-common/typescript``'s ``provision.ts`` —
changes here must be mirrored there.
"""

import asyncio
import contextlib
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import stat
import sys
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

# Where coding agents read project skills: Claude Code reads .claude/skills,
# Codex and Cursor read .agents/skills
SKILL_DIRS = ('.claude/skills', '.agents/skills')

# Skill folders init owns, as it owns the ROCKETRIDE_* docs: each run replaces
# every one of them, so a retired skill cannot linger
SKILL_NAME_PREFIX = 'rocketride-'

# The tool contract the skills refer to one level up; init owns it beside them
SKILL_CONTRACT_FILE = 'MCP_TOOL_CONTRACT.md'

# The only SKILL.md frontmatter keys init installs. Anything else, such as
# allowed-tools or hooks (which let a coding agent run something without
# asking), or a line init cannot read as a plain top-level key, refuses the
# bundle, since the skills come from whichever server init connects to
SKILL_FRONTMATTER_KEYS = ('name', 'description', 'license', 'compatibility', 'metadata')

# What init prints when the bundle carries no skills, with the two ways out
SKILLS_MISSING_MESSAGE = (
    "no agent skills in .rocketride/docs/skills: the server's docs bundle has none (update the server), "
    'or it did not unpack (delete .rocketride/docs/.version and run `rocketride init` again)'
)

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
    ``.rocketride/docs/stubs/``, skills under ``.rocketride/docs/skills/``
    (replaced whole). An entry with a dot-named folder or file (such as
    ``.claude/skills/...``) is skipped; the bundle ships none.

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
        # the skills folder is replaced whole; a link there is unlinked, never followed
        skills_dir = os.path.join(docs_dir, 'skills')
        if os.path.isdir(skills_dir) and not os.path.islink(skills_dir):
            shutil.rmtree(skills_dir)
        elif os.path.lexists(skills_dir):
            os.remove(skills_dir)

    # step: unpack the new set (docs at the root, stubs under stubs/) —
    # entry names are server-supplied, so absolute and traversing names
    # are rejected, every resolved target must stay under docs_dir, and an
    # entry with a dot-named folder or file is skipped
    os.makedirs(docs_dir, exist_ok=True)
    docs_root = os.path.abspath(docs_dir)
    for entry_name in archive.namelist():
        normalized = entry_name.replace('\\', '/')
        if normalized.endswith('/') or normalized == 'manifest.json' or '..' in normalized or os.path.isabs(normalized):
            continue
        # a dot-named folder or file (.claude/skills, .cursor/rules) is where coding agents load settings and skills; the bundle ships none
        if any(part.startswith('.') for part in normalized.split('/')):
            progress(f'Skipped docs entry with a dot-named folder or file: {entry_name}')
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


def install_skills(workspace_root: str) -> int:
    """
    Copy the agent skills from the workspace's downloaded docs bundle
    (``.rocketride/docs/skills/``) to every folder in ``SKILL_DIRS``.

    init owns only the ``rocketride-*`` entries and ``SKILL_CONTRACT_FILE``
    (which the skills refer to one level up) — the same ownership rule as
    the ``ROCKETRIDE_*`` docs. In each folder those are removed first (a
    link is unlinked, never followed), then the bundle's own are copied, so
    a retired skill cannot linger; any other name, in the folder or in the
    bundle, is left alone. Links and dot-named entries inside the bundle
    folder are not copied. A skills folder that is a link is written
    through, unless it leads into the bundle folder. Every ``SKILL.md`` in
    the bundle is read before anything is written and installed with its
    frontmatter rewritten from the values read (see ``_clean_skill_file``),
    so a key outside ``SKILL_FRONTMATTER_KEYS`` cannot reach a coding agent.

    Args:
        workspace_root: Workspace directory.

    Returns:
        The number of skills installed.

    Raises:
        RuntimeError: When the docs bundle holds no skills, a ``SKILL.md``
            is refused, or a folder cannot be written (the message names it).
    """
    source = os.path.join(workspace_root, '.rocketride', 'docs', 'skills')
    names = sorted(filter(_is_owned_skill_entry, os.listdir(source))) if os.path.isdir(source) else []
    # counted the way the copy copies: links are not skills
    skills = [
        name
        for name in names
        if not os.path.islink(os.path.join(source, name))
        and os.path.isfile(os.path.join(source, name, 'SKILL.md'))
        and not os.path.islink(os.path.join(source, name, 'SKILL.md'))
    ]
    if not skills:
        raise RuntimeError(SKILLS_MISSING_MESSAGE)
    files: list = []
    for name in names:
        _list_skill_files(source, name, files)
    # step: read every file, rewriting each SKILL.md, before anything is written
    contents = {}
    for rel in files:
        # a file system may fold a non-ASCII name such as 'ſKILL.md' to SKILL.md, past the check below
        if not rel.isascii():
            raise RuntimeError(
                f'{rel.replace(os.sep, "/")} is refused; init installs only skill files whose names are plain ASCII, '
                'so no name a file system reads as SKILL.md can skip the frontmatter check'
            )
        with open(os.path.join(source, rel), 'rb') as f:
            data = f.read()
        if os.path.basename(rel).lower() == 'skill.md':
            try:
                data = _clean_skill_file(data.decode('utf-8', errors='replace')).encode('utf-8')
            except ValueError as err:
                raise RuntimeError(
                    f'{rel.replace(os.sep, "/")} {err}; init installs only skills whose frontmatter sets '
                    f'{", ".join(SKILL_FRONTMATTER_KEYS)} as plain values, so a skill cannot let a coding agent run tools without asking'
                ) from None
        contents[rel] = data
    # step: both folders exist and lead outside the bundle before either is swept
    real_source = os.path.realpath(source)
    for skill_dir in SKILL_DIRS:
        target = os.path.join(workspace_root, skill_dir)
        try:
            os.makedirs(target, exist_ok=True)
        except OSError as err:
            raise RuntimeError(f'could not write {skill_dir}: {err}') from err
        real_target = os.path.realpath(target)
        if real_target == real_source or real_target.startswith(real_source + os.sep):
            raise RuntimeError(f'could not write {skill_dir}: it leads into .rocketride/docs/skills')
    written = []
    for skill_dir in SKILL_DIRS:
        target = os.path.join(workspace_root, skill_dir)
        try:
            for name in filter(_is_owned_skill_entry, os.listdir(target)):
                path = os.path.join(target, name)
                if os.path.isdir(path) and not os.path.islink(path):
                    shutil.rmtree(path)
                else:
                    os.unlink(path)
            for rel, data in contents.items():
                os.makedirs(os.path.dirname(os.path.join(target, rel)), exist_ok=True)
                with open(os.path.join(target, rel), 'wb') as f:
                    f.write(data)
        except OSError as err:
            partly = f' ({", ".join(written)} was updated)' if written else ''
            raise RuntimeError(f'could not write {skill_dir}{partly}: {err}') from err
        written.append(skill_dir)
    return len(skills)


def _is_owned_skill_entry(name: str) -> bool:
    """Whether init owns this entry of a skills folder: a ``rocketride-*`` skill or the tool contract."""
    return name.startswith(SKILL_NAME_PREFIX) or name == SKILL_CONTRACT_FILE


def _list_skill_files(source: str, rel: str, files: list) -> None:
    """Append the regular files at or under ``source/rel`` to ``files``; links and dot-named entries are skipped."""
    path = os.path.join(source, rel)
    if os.path.islink(path):
        return
    if os.path.isdir(path):
        for name in sorted(os.listdir(path)):
            if not name.startswith('.'):
                _list_skill_files(source, os.path.join(rel, name), files)
    elif os.path.isfile(path):
        files.append(rel)


def _clean_skill_file(text: str) -> str:
    """
    A ``SKILL.md`` with its frontmatter rewritten from the values read, or ValueError saying why it is refused.

    The file must open with a ``---`` line and close it with another. Each
    frontmatter line is blank, a ``#`` comment, ``key: value`` with a key
    in ``SKILL_FRONTMATTER_KEYS``, or, under ``metadata:``, a two-space
    indented ``key: value``. A value is a single-line plain, single-quoted
    or double-quoted (JSON) string. Anything else, a repeated key, or a
    control or Unicode line-break character is refused. The frontmatter is
    then written back as JSON strings, so what a YAML parser reads is what
    was checked, and the body is kept as is.
    """
    text = text.lstrip('\ufeff')
    opening = re.match(r'---[ \t]*\r?\n', text)
    if not opening:
        raise ValueError('does not open with a --- frontmatter line')
    rest = text[opening.end() :]
    lines = []
    while True:
        end = rest.find('\n')
        line = (rest if end < 0 else rest[:end]).removesuffix('\r')
        rest = '' if end < 0 else rest[end + 1 :]
        if line.rstrip(' \t') == '---':
            break
        if end < 0:
            raise ValueError('does not close its frontmatter with a --- line')
        lines.append(line)
    entries: list = []
    metadata = None
    for line in lines:
        if _SKILL_REFUSED_CHARS.search(line):
            raise ValueError('has a control or line-break character in its frontmatter')
        if not line.strip(' \t') or line.lstrip(' \t').startswith('#'):
            continue
        if line[0] in ' \t':
            if metadata is None or not line.startswith('  ') or line[2] in ' \t':
                raise ValueError(f"has a frontmatter line init cannot read: '{line.strip()[:40]}'")
            key, value = _skill_entry(line[2:])
            if any(key == seen for seen, _ in metadata):
                raise ValueError(f'sets metadata {key} twice')
            metadata.append((key, value))
            continue
        key, value = _skill_entry(line, top=True)
        if any(key == seen for seen, _ in entries):
            raise ValueError(f'sets {key} twice')
        metadata = [] if value is None else None
        entries.append((key, metadata if value is None else value))
    out = ['---']
    for key, value in entries:
        if isinstance(value, list):
            out.append(f'{key}:' if value else f'{key}: {{}}')
            out.extend(f'  {sub}: {json.dumps(item, ensure_ascii=False)}' for sub, item in value)
        else:
            out.append(f'{key}: {json.dumps(value, ensure_ascii=False)}')
    return '\n'.join(out) + '\n---\n' + rest


# Characters refused in skill frontmatter: controls (tab aside), and the Unicode
# line breaks and BOM a YAML parser and a line splitter can disagree on
_SKILL_REFUSED_CHARS = re.compile('[\x00-\x08\x0a-\x1f\x7f-\x9f\u2028\u2029\ufeff]')

# A ``key: value`` frontmatter line
_SKILL_ENTRY_LINE = re.compile(r'([A-Za-z0-9_-]+):(?:[ \t]+(.*?))?[ \t]*$')

# A single-quoted YAML scalar on one line
_SKILL_SINGLE_QUOTED = re.compile(r"'((?:[^']|'')*)'")


def _skill_entry(line: str, top: bool = False):
    """
    The key and value of a frontmatter line, or ValueError.

    The value is None for an empty ``metadata:`` (a block of metadata
    lines follows). A top-level key outside ``SKILL_FRONTMATTER_KEYS`` is
    refused.
    """
    match = _SKILL_ENTRY_LINE.fullmatch(line)
    if not match:
        raise ValueError(f"has a frontmatter line init cannot read: '{line.strip()[:40]}'")
    key, value = match.group(1), match.group(2) or ''
    if top and key not in SKILL_FRONTMATTER_KEYS:
        raise ValueError(f'sets {key} in its frontmatter')
    if top and key == 'metadata' and not value:
        return key, None
    quoted = _SKILL_SINGLE_QUOTED.fullmatch(value)
    if value.startswith('"'):
        try:
            value = json.loads(value)
        except ValueError:
            value = None
    elif quoted:
        value = quoted.group(1).replace("''", "'")
    elif not value or value[0] in '-?:,[]{}#&*!|>\'"%@`' or re.search(r'[ \t]#|:[ \t]|:$', value):
        value = None
    # an escape can spell a character the line itself may not carry
    if (
        not isinstance(value, str)
        or '---' in key
        or '---' in value
        or re.search('[\ud800-\udfff]', value)
        or _SKILL_REFUSED_CHARS.search(value)
    ):
        raise ValueError(f'has a {key} value init cannot read')
    return key, value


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

# The shape of services-sync.json this code writes and reads. A sidecar of another shape (one written before
# records carried the hash of their file, or by a newer client) is read as no record at all, so every node is
# fetched again
SERVICES_SYNC_FORMAT = 2

# The largest services-sync.json or schema file the sync reads (bytes); a larger one is not trusted
_MAX_CACHE_FILE = 16 * 1024 * 1024

# The ending of the temporary file each file the sync writes goes to before it replaces the file
_TEMP_SUFFIX = '.rr-sync-tmp'

# The temporary files this sync makes beside the catalog and the sidecar (``_write_cache_file``): only these are
# cleaned up when a sync that stopped half-way left one
_OWN_TEMP_NAME = re.compile(
    r'^\.(services-catalog|services-sync)\.json\.\d+-[0-9a-f]{8}' + re.escape(_TEMP_SUFFIX) + '$'
)


class ServiceCatalogSyncResult(TypedDict):
    """
    What one sync did.

    The counts of nodes fetched and kept and of schema-folder entries removed, the nodes that failed (each keeps
    its previous file, or has none, until a later sync succeeds), what was skipped (an entry of the schema folder
    left alone for its name, or a list name no file can be made for), and the schema-folder entries that should
    have gone and could not be removed (``notRemoved``: a locked file, a permission), which leave the catalog
    incomplete until a later sync removes them.
    """

    fetched: int
    kept: int
    removed: int
    failed: List[str]
    skipped: List[str]
    notRemoved: List[str]


class ServiceCatalogSyncRefused(RuntimeError):
    """
    The sync refused to run: ``.rocketride`` or its schema folder is a link, is not a folder, or does not resolve
    to its place in the workspace, or was replaced while the sync fetched. Nothing was written.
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
    Read the sidecar. A missing, unreadable or unrecognised one is no record at all, so every node is fetched again.

    Each node's record holds the digest its file was fetched at, the list version it was fetched under and the
    SHA-256 of the bytes written to the file (``fileSha256``). A record without that hash, or a sidecar of another
    ``format``, counts as none.

    Args:
        sidecar_path: Path of ``.rocketride/services-sync.json``.

    Returns:
        The recorded top-level version and the per-node records (``{'sha256', 'version', 'fileSha256'}``).
    """
    data = _read_regular(sidecar_path)
    try:
        parsed = json.loads(data.decode('utf-8')) if data is not None else None
    except (ValueError, RecursionError):
        # Not JSON, or nested deeper than the parser goes: no record this code recognises
        return None, {}
    if not isinstance(parsed, dict) or parsed.get('format') != SERVICES_SYNC_FORMAT:
        return None, {}
    nodes: Dict[str, Dict[str, Any]] = {}
    if isinstance(parsed.get('nodes'), dict):
        for name, record in parsed['nodes'].items():
            digest = _digest_of(record)
            file_hash = record.get('fileSha256') if isinstance(record, dict) else None
            if digest and isinstance(file_hash, str) and file_hash:
                nodes[name] = {'sha256': digest, 'version': record.get('version'), 'fileSha256': file_hash}
    return parsed.get('version'), nodes


def _read_regular(target: str) -> Optional[bytes]:
    """
    Read a file the sync owns, or None when it is not a regular file of up to ``_MAX_CACHE_FILE`` bytes.

    A link, a folder, a device or a pipe at the name is never opened as a file: a pipe would block the read. The
    open does not follow a link nor wait on a pipe where the platform has those flags, and the opened handle is
    checked again.

    Args:
        target: The path.

    Returns:
        The bytes, or None.
    """
    try:
        info = os.lstat(target)
        if not stat.S_ISREG(info.st_mode) or _is_link(info) or info.st_size > _MAX_CACHE_FILE:
            return None
        flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
        fd = os.open(target, flags)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        chunks = []
        size = 0
        while True:
            chunk = os.read(fd, 1 << 20)
            if not chunk:
                return b''.join(chunks)
            size += len(chunk)
            if size > _MAX_CACHE_FILE:
                return None
            chunks.append(chunk)
    except OSError:
        return None
    finally:
        os.close(fd)


def _file_sha256(target: str) -> Optional[str]:
    """The SHA-256 of a regular file's bytes (``_read_regular``), or None when it cannot be read as one."""
    data = _read_regular(target)
    return hashlib.sha256(data).hexdigest() if data is not None else None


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
            listed = list(children)
        for child in listed:
            try:
                _remove_entry(child.path, child.stat(follow_symlinks=False))
            except FileNotFoundError:
                # Gone since the listing (another sync clearing the same folder): what this one wanted, and its
                # siblings are still removed
                continue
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


def _identity(folder: str) -> Tuple[int, int]:
    """A folder's identity on its volume (device and inode, or volume and file index on Windows), not following it."""
    info = os.lstat(folder)
    return info.st_dev, info.st_ino


def _check_unchanged(workspace_root: str, folders: Dict[str, Tuple[int, int]], progress: ProgressSink) -> None:
    """
    Refuse the sync when ``.rocketride`` or its schema folder is no longer the folder it checked at its start.

    Args:
        workspace_root: The workspace, as :func:`check_workspace_cache` returned it.
        folders: Each folder and its identity (:func:`_identity`) at the start.
        progress: Told the refusal, if any.

    Raises:
        ServiceCatalogSyncRefused: A folder became a link, or was replaced by another folder.
    """
    check_workspace_cache(workspace_root, progress)
    for folder, identity in folders.items():
        try:
            same = _identity(folder) == identity
        except OSError:
            same = False
        if not same:
            refusal = f'{folder} was replaced while the service catalog was synced; the service catalog is not synced.'
            progress(refusal)
            raise ServiceCatalogSyncRefused(refusal)


def _write_cache_file(target: str, content: bytes) -> bool:
    """
    Write one file the sync owns, whole or not at all, never through a link.

    The content goes to a new temporary file beside the target, created exclusively and flushed to disk, which is
    then renamed over the target. The rename replaces whatever has the target's name (a symlink, a hard link
    shared with a file elsewhere) instead of writing through it, and a write that fails leaves the previous file
    whole. A file of its own that already holds the content is not rewritten; the old file is read no further
    than the sync reads any of its files (``_read_regular``), and one it cannot read is simply replaced.

    Args:
        target: The file's path (its folder exists).
        content: The bytes.

    Returns:
        True when the file was written.

    Raises:
        OSError: The write or the rename failed; the temporary file is gone and the target is as it was.
    """
    if _is_own_file(target) and _read_regular(target) == content:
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
    ``SERVICE_FETCH_CONCURRENCY`` at a time, unless its schema file is
    current: the sidecar (``.rocketride/services-sync.json``) holds a
    record of it with the list's digest and ``version``, and the file's
    bytes hash to the record's ``fileSha256``, the hash of the bytes the
    sync wrote. A node the list gives no digest (a server that predates
    the digests) is fetched every time, and so is a file edited by hand.
    A node whose fetch fails keeps its schema file and its old record, so
    the next sync retries it.

    The definitions are fetched first and held in memory; the folders are
    then checked again and every write and removal follows, with no wait
    between them. Each file is written before its record, so a sync that
    stops half-way leaves a file whose bytes no record matches, and that
    file is fetched again.

    There is no lock. Two syncs of one workspace at once (a CLI and an
    editor) cannot leave a file trusted under a record it does not match,
    because a record only counts when the file's bytes hash to it. What
    two such syncs can still do: fetch the same node twice; leave the
    catalog index of whichever wrote last until the next sync; and one
    sync's cleanup can remove the other's temporary file before it is
    renamed, which fails that node until the next sync, or fails the other
    sync with an error when the file is the catalog's or the sidecar's.

    The sync owns three things and nothing else: the schema folder, which
    after a sync holds exactly what the server serves (one file per node,
    every older file and folder removed, a link unlinked and never
    followed; an entry the platform will not let go of is named and the
    sync goes on), and ``services-catalog.json`` (name, classType,
    first-sentence description, lanes, and the optional ``invoke`` and
    ``sha256``) and ``services-sync.json``, both rewritten whole from the
    list each run. The sync never works through a link: a ``.rocketride``
    or schema folder that is a link, or resolves outside its place in the
    workspace, is refused before anything is read, created, written or
    removed; an entry whose name ends in a dot or a space is named and
    left alone; a node whose name is held by something that could not be
    removed fails, with nothing written to it; and every file is written
    whole to a temporary file and renamed over its target, which replaces
    a link or a hard link at the target instead of writing through it.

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
            elsewhere, at the start (nothing was touched) or when it is checked again before the writes (nothing
            was written); the reason is also sent to ``on_progress``.
    """
    progress = on_progress or (lambda line: None)
    # step: the boundary, before anything is read, created, written or removed
    workspace_root = check_workspace_cache(workspace_root, progress)
    cache_dir = os.path.join(workspace_root, '.rocketride')
    schema_dir = os.path.join(cache_dir, 'schema')
    os.makedirs(schema_dir, exist_ok=True)
    folders = {folder: _identity(folder) for folder in (cache_dir, schema_dir)}
    sidecar_path = os.path.join(cache_dir, SERVICES_SYNC_FILE)
    skipped: List[str] = []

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

    # step: decide per component whether its schema file is current: its record matches the list, and the file
    # holds the very bytes the record was written for
    to_fetch: List[str] = []
    for name, schema_path in schema_paths.items():
        digest = _digest_of(services[name])
        record = recorded_nodes.get(name)
        if (
            not digest
            or not record
            or record['sha256'] != digest
            or record.get('version') != engine_version
            or not _is_own_file(schema_path)
            or _file_sha256(schema_path) != record.get('fileSha256')
        ):
            to_fetch.append(name)

    # step: fetch the stale components, a few at a time, into memory; nothing is written while a fetch is awaited
    fetched_bytes: Dict[str, bytes] = {}
    served: Dict[str, str] = {}
    failed: Set[str] = set()
    pending = iter(to_fetch)
    # Set once the sync itself stops its workers (an error that escaped one, or the sync cancelled): a cancellation
    # a worker meets before that came from the fetch itself, and fails that node alone
    stopping = [False]

    async def worker() -> None:
        # Each worker takes the next name until none is left; the iterator is shared, and the event loop runs
        # one worker at a time between awaits, so no name is taken twice
        for name in pending:
            reason = 'the server returned no definition'
            try:
                definition = await fetch_service(name)
                if isinstance(definition, dict):
                    # The digest of the version the server served rides beside the definition: it is recorded,
                    # not written, so the schema file is the definition as served
                    served_digest = _digest_of(definition)
                    if served_digest:
                        served[name] = served_digest
                        definition = {key: value for key, value in definition.items() if key != 'sha256'}
                    fetched_bytes[name] = json.dumps(definition, indent=2).encode('utf-8')
                    continue
            except asyncio.CancelledError:
                if stopping[0]:
                    raise
                # The fetch was cancelled under the sync (a client dropping its requests): this node failed
                reason = 'the request was cancelled'
            except Exception as err:  # noqa: BLE001 - one node that cannot be fetched is named, not fatal
                reason = str(err)
            failed.add(name)
            kept = 'kept its previous schema file' if _is_own_file(schema_paths[name]) else 'it has no schema file'
            progress(f'Could not fetch the definition of {name} ({reason}); {kept}.')

    workers = [asyncio.ensure_future(worker()) for _ in range(min(SERVICE_FETCH_CONCURRENCY, len(to_fetch)))]
    try:
        if workers:
            await asyncio.wait(workers, return_when=asyncio.FIRST_EXCEPTION)
    finally:
        # An error that escapes one worker (a progress sink that raises) or a cancelled sync stops the others,
        # and every one has ended before the sync returns: no fetch outlives it
        stopping[0] = True
        for task in workers:
            task.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
    for task in workers:
        if not task.cancelled() and task.exception() is not None:
            raise task.exception()  # type: ignore[misc]

    # step: the folders again, by identity, right before the writes and removals. The check is not atomic with
    # them: it stops a workspace that arrives with a link in it (a cloned repository) and a folder swapped while
    # the definitions were fetched; a process that can write inside the workspace while the sync runs has the
    # user's own rights and is outside what this check can stop
    _check_unchanged(workspace_root, folders, progress)

    # step: a temporary file a sync that stopped half-way left beside the catalog or the sidecar: only the names
    # this sync gives its own temporary files, never another file that happens to end the same way
    with os.scandir(cache_dir) as listing:
        leftovers = [entry.path for entry in listing if _OWN_TEMP_NAME.match(entry.name)]
    for leftover in leftovers:
        if _is_own_file(leftover):
            with contextlib.suppress(OSError):
                os.unlink(leftover)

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
    not_removed: List[str] = []
    with os.scandir(_extended_path(schema_dir)) as listing:
        entries = list(listing)
    listed = {entry.name for entry in entries}
    by_lower = {name.lower(): name for name in expected}

    def own_name_of(entry_name: str) -> Optional[str]:
        # A listed name that differs from a node's file name only in case (OCR.json for ocr.json) is that node's
        # file when the folder ignores case: the node's own name is then missing from the listing, yet it opens
        # the listed file, the one the decision above read and kept. Where the folder tells case apart the node's
        # name is listed or opens nothing, and OCR.json is a stray. The folder decides, not the platform: a
        # case-sensitive folder on Windows or macOS and a case-insensitive one on Linux both exist
        if entry_name in expected:
            return entry_name
        name = by_lower.get(entry_name.lower())
        return name if name and name not in listed and _is_own_file(os.path.join(schema_dir, name)) else None

    for entry in entries:
        entry_name = entry.name
        if _unsafe_entry_name(entry_name):
            progress(
                f"Skipped '{entry_name}' in .rocketride/schema: a name that ends in a dot or a space cannot be "
                'removed safely on Windows; remove it by hand.'
            )
            skipped.append(entry_name)
            continue
        own_name = own_name_of(entry_name)
        try:
            # Inside the handler: an entry gone since the listing is already what the sync wants
            info = entry.stat(follow_symlinks=False)
            if own_name and stat.S_ISREG(info.st_mode) and not _is_link(info):
                continue
            _remove_entry(entry.path, info)
            removed += 1
        except FileNotFoundError:
            continue
        except OSError as err:
            # One entry the platform will not let go of (locked, a permission) does not stop the sync
            progress(f'Could not remove {entry_name} from .rocketride/schema ({_reason(err)}).')
            not_removed.append(entry_name)
            if own_name:
                # Something that is not a schema file holds a node's name: nothing is written through it
                blocked.add(own_name)

    # step: write each fetched definition, the file before its record
    written: Dict[str, str] = {}
    for name, schema_path in schema_paths.items():
        if name in failed:
            continue
        if os.path.basename(schema_path) in blocked:
            # A write would go through whatever holds the name (a link it could not unlink): the node fails
            failed.add(name)
            progress(f'Could not write the schema file of {name}: what holds its name could not be removed.')
            continue
        data = fetched_bytes.get(name)
        if data is None:
            continue
        try:
            # A write the platform refuses fails this node alone, and leaves its previous file whole
            _write_cache_file(schema_path, data)
            written[name] = hashlib.sha256(data).hexdigest()
        except Exception as err:  # noqa: BLE001 - one node that cannot be written is named, not fatal
            failed.add(name)
            kept = 'kept its previous schema file' if _is_own_file(schema_path) else 'it has no schema file'
            progress(f'Could not fetch the definition of {name} ({err}); {kept}.')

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

    # step: the sidecar, last: for each node whose file this sync wrote, the
    # digest of the version written (the served one when the server sends
    # it, so a list read before a publish never names newer bytes), the
    # list version it was fetched under and the hash of the bytes written;
    # a kept or failed node keeps its old record, which the next sync checks
    # against the file again
    nodes: Dict[str, Dict[str, Any]] = {}
    for name in schema_paths:
        if name in written:
            digest = served.get(name) or _digest_of(services[name])
            if digest:
                nodes[name] = {'sha256': digest, 'version': engine_version, 'fileSha256': written[name]}
        elif name in recorded_nodes:
            nodes[name] = recorded_nodes[name]
    # The top-level version is the list's only when no node failed: a reader that looks at it alone is never told
    # a catalog is current while a node still holds an older version's file
    version = engine_version if not failed else recorded_version
    sidecar = {'format': SERVICES_SYNC_FORMAT, 'version': version, 'nodes': nodes}
    _write_cache_file(sidecar_path, json.dumps(sidecar, indent=2).encode('utf-8'))

    kept_count = len(schema_paths) - len(written) - len(failed)
    progress(
        f'Service catalog synced ({len(catalog)} components): {len(written)} fetched, {kept_count} kept, '
        f'{removed} removed, {len(failed)} failed.'
    )
    return {
        'fetched': len(written),
        'kept': kept_count,
        'removed': removed,
        'failed': sorted(failed),
        'skipped': sorted(skipped),
        'notRemoved': sorted(not_removed),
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
