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
FileStore - General-purpose binary file system interface for RocketRide.

Provides directory-like semantics (read, write, delete, list_dir, mkdir, stat)
over the flat key-value IStore backends (Filesystem, S3, Azure). Each FileStore
instance is scoped to a single account via client_id.

Supports handle-based I/O for streaming reads and writes (handles are owned
by the bound context's conn_id):
    handle = await fs.open_write(path)
    await fs.write_chunk(handle, chunk1)
    await fs.write_chunk(handle, chunk2)
    await fs.close_write(handle)

Usage:
    from ai.account.store import Store

    fs = Store.file_store(ctx)  # the handler's RequestContext

    await fs.write('data/input.csv', b'col1,col2\\n1,2\\n')
    data = await fs.read('data/input.csv')
    entries = await fs.list_dir('data/')
    shared = await fs.list_dir('@Development/reports')
"""

import asyncio
import json
import re
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import PurePosixPath
from typing import Any, NamedTuple, Optional

from rocketlib.doors import FILES_NODE_STORAGE, FILES_TMP

from .audience import AudienceError, parse_owner
from .models import RequestContext, resolve_task_permissions, team_id_of_name
from .roots import (
    KIND_CONTROL,
    KIND_ME,
    KIND_NONE,
    KIND_ORG,
    KIND_PUBLIC,
    KIND_TEAM,
    KIND_USER,
    Root,
    format_root,
    parse_root,
    team_name_key,
)
from .store import (
    HandleLimitError,
    IStore,
    PathInUseError,
    StorageError,
    StorageNotFoundError,
    VersionMismatchError,
    fold_path,
    run_to_end,
)

# Sentinel file used to represent empty directories on object stores
DIR_MARKER = '.dirmarker'

# Maximum bytes a single read_chunk call may return
MAX_CHUNK_SIZE = 4_194_304  # 4 MB

# Maximum bytes the convenience read() method will materialize in memory.
# Larger files must use the streaming handle API (open_read + read_chunk).
MAX_READ_SIZE = 100 * 1024 * 1024  # 100 MB

# Maximum open handles per connection (DoS bound). Only enforced when the
# ctx conn_id is non-empty — '' means "unowned", used by tests.
MAX_HANDLES_PER_CONNECTION = 64

# Generation of the /task/fetch claim (issue #1767). v1 carried the WIRE
# path and the handler re-resolved it; v2 carries the RESOLVED physical path
# and the handler serves it verbatim. Tokens outlive a deploy, so both meet
# at every upgrade — BUMP THIS whenever a claim's meaning changes, and the
# handler will refuse the older generation instead of misreading it.
FETCH_CLAIM_VERSION = 2

# Maximum lifetime (seconds) for a signed/presigned store URL returned by FileStore.get_url.
MAX_URL_EXPIRES_IN = 3600


def fetch_signing_key() -> str:
    """
    Return the key that signs and verifies ``/task/fetch`` claims.

    The one reader of ``RR_SIGNING_KEY``: the minting side (``mint_directory_url``,
    ``FileStore.get_url``) and the verifying side (``ai.modules.task.fetch``)
    both call it, so they cannot resolve different keys. The value is the
    operator's, or the one the engine's web server drew for this process as it
    was constructed (``ai.web.server._ensure_signing_key``). There is no
    default: a key anyone could know would let them sign a claim for any
    stored path.

    Returns:
        The non-empty signing key.

    Raises:
        RuntimeError: If no key is set, which means no engine web server has
            been constructed in this process.
    """
    import os

    # Read at every call, not cached: the web server publishes the key in the
    # environment as it is constructed, which may be after this module loads.
    # An empty value is no key, since an empty HMAC secret signs for anyone.
    signing_key = os.environ.get('RR_SIGNING_KEY', '')
    if not signing_key:
        raise RuntimeError(
            'RR_SIGNING_KEY is not set — configure it in .env or ensure'
            ' the web server has started before generating or serving fetch URLs'
        )
    return signing_key


# Characters forbidden inside any single path segment. ':' blocks Windows
# drive-letter syntax (C:\...) from leaking through after the '\\' -> '/'
# conversion in _validate_path.
_INVALID_SEGMENT_CHARS = frozenset('*?<>|":\x00')


class _Unconditional:
    """The type of :data:`UNCONDITIONAL`: one instance, told apart from every version and from None by identity."""

    def __repr__(self) -> str:
        """Name it in a signature or a log."""
        return 'UNCONDITIONAL'


#: The ``if_version`` of a JSON write that replaces whatever is at the path, as ``put_json`` always has (its default).
#: A string there means "only while the file is at this version", None "only while no file is there".
UNCONDITIONAL: Any = _Unconditional()


def mint_directory_url(dir_path: str, entry_file: str, expires_in: int = 86400, sub: str = 'system') -> str:
    """
    Mint a signed DIRECTORY-capability fetch URL for a multi-file bundle.

    Module Federation remotes are multi-file: ``remoteEntry.js`` fetches its
    async chunks RELATIVE to its own URL, so a single-file query-token URL
    (``/task/fetch?token=...``) cannot serve one — the chunk requests would
    resolve tokenless against ``/task/fetch/``. This mints the path-embedded
    form instead: ``{base}/task/fetch/{token}/{entry_file}``, whose token
    authorizes the whole ``dir_path`` directory. Every relative chunk request
    then inherits the token naturally
    (``/task/fetch/{token}/static/js/async/...``).

    The caller is responsible for AUTHORIZING ``dir_path`` before minting —
    like ``FileStore.get_url``, the signed JWT is the capability and the
    fetch handler serves it verbatim. Bundle directories are immutable, so
    the default expiry is generous (24h); manifest deliveries re-mint on
    every login/account push.

    Args:
        dir_path:   RESOLVED physical store path of the bundle directory
                    (e.g. ``marketplace/apps/<id>/<ver>``, no trailing slash).
        entry_file: File within the directory the URL should address
                    (e.g. ``remoteEntry.js``).
        expires_in: Token validity in seconds (default 24 hours).
        sub:        Audit-trail subject baked into the claim.

    Returns:
        Absolute URL to ``entry_file`` inside the signed directory.

    Raises:
        ValueError:   If ``expires_in`` is not positive.
        RuntimeError: If ``RR_BASE_URL`` is not configured, or no signing
                      key is set (see ``fetch_signing_key``).
    """
    import os
    import time

    import jwt

    if expires_in <= 0:
        raise ValueError('expires_in must be positive')

    # The operator's key or this process's own; with neither, nothing is minted
    signing_key = fetch_signing_key()

    # Directory claim: `dir` (not `path`) so the fetch handler knows the
    # capability covers a subtree, gated by the same claim generation.
    payload = {
        'sub': sub,
        'dir': dir_path.rstrip('/'),
        'v': FETCH_CLAIM_VERSION,
        'exp': int(time.time()) + expires_in,
    }
    token = jwt.encode(payload, signing_key, algorithm='HS256')

    base_url = os.environ.get('RR_BASE_URL')
    if not base_url:
        raise RuntimeError(
            'RR_BASE_URL is not set — configure it in .env or ensure'
            ' the web server has started before generating fetch URLs'
        )
    return f'{base_url}/task/fetch/{token}/{entry_file}'


# =============================================================================
# SCOPE GRAMMAR + PERMISSION POLICY
#
# The storage layer is the security boundary: every path of every operation
# is authorized HERE, at the single point where it resolves, against the
# RequestContext the FileStore was constructed with (the same per-request
# identity every on_* handler carries — see models.RequestContext).
#
# Store paths open with an optional ROOT, the first part before the first
# '/', which says whose tree is meant (plan 2.5). The grammar is read by
# ``roots.parse_root`` alone; this module only decides which roots are
# storage places and who may resolve them:
#   <rest>               → users/<client_id>/files/<rest>   (the caller's own)
#   @me/<rest>           → users/<client_id>/files/<rest>   (the same tree)
#   @<team>/<rest>       → teams/<teamId>/files/<rest>      (a team, by name,
#                          from the caller's own membership, ignoring case)
#   @org/<rest>          → orgs/<myOrgId>/files/<rest>      (the caller's
#                          active org; org.admin only)
#   =team/<tid>/<rest>   → teams/<tid>/files/<rest>         (a team, by id)
#   =org/<oid>/<rest>    → orgs/<oid>/files/<rest>          (an org, by id)
#   =user/<uid>/<rest>   → users/<uid>/files/<rest>         (a user, by id:
#                          sys.admin and internal subsystems only)
# '@public' and '=control/<id>' are roots of the grammar but no storage
# places, and are refused, as the retired '@spec' is by the grammar itself. '@' itself is a virtual listing served by
# cmd_store (one entry per root the caller can open), never resolved here.
# Names on the wire, ids on disk; name resolution consults ONLY the caller's
# own membership. Unknown, foreign, permission-less, and ambiguous references
# deny with ONE identical message (no existence leak). Under any root the
# first entry name may not start with '=' or '@' (so a root can never be
# shadowed by a real file).
# =============================================================================

# SYSTEM-OWNED subtrees: written by the engine, served by their own domain
# APIs (rrext_log today, rrext_deploy later). Through the FILE API they are
# fully reserved — a user could corrupt them, and they can contain
# information the user must not see raw — so only internal identities and
# sys.admin sessions may touch them (sys.admin: anything). Everyone else:
# invisible in listings (cmd_store filters) and denied on access.
SYSTEM_TREES = frozenset({'.logs', '.deployments'})

# The NODES' folder at the root of every file space (a user's, a team's, an
# org's), beside .projects and .agents: a node's self.files reaches this
# folder of the scope its binding resolves to, any path inside it and nothing
# outside it. Not a system tree: whoever may open the file space sees it and
# may read what nodes left there through the file API like any folder.
# The name is rocketlib.doors' (the node side of the files channel).
NODE_STORAGE = FILES_NODE_STORAGE

# The SHORT-LIVED folder at the root of every file space, one folder for both
# directions: a client writes there what it attaches before it asks (the plain
# path `.tmp/...`, `@<team>/.tmp/...`, `@org/.tmp/...`), and a node writes
# there what it generates. A node's self.files reaches it as its second
# folder (node_tmp_root), the very folder those client paths name, so a node
# reads what its caller uploaded. Not a system tree, and not hidden from a
# listing: whoever may open the file space reads and writes it like any folder.
TMP = FILES_TMP

#: The folders a node's self.files may be rooted at, the first the default.
NODE_FOLDERS = (NODE_STORAGE, TMP)

# Everything outside the system trees requires the file-storage permission.
_DEFAULT_PERMISSION = 'task.store'

# The uniform denial for scoped paths — identical for unknown, foreign,
# permission-less, and ambiguous references so nothing leaks existence.
_DENIED = 'Access denied for scoped path'

# The physical top directory of each id root's tree.
_PHYSICAL_ROOTS = {KIND_TEAM: 'teams', KIND_ORG: 'orgs', KIND_USER: 'users'}


def _audit_crossing(ctx: 'RequestContext', client_id: str, target: str) -> None:
    """Record a sys.admin ``=id`` cross-boundary storage resolution.

    These are the ONLY resolutions where the storage boundary is crossed
    rather than enforced (the platform support capability), so each one is
    traced server-side with actor, connection, and target scope. Trace-only —
    the wire response never distinguishes a crossing from an ordinary resolve,
    preserving the uniform-denial / no-oracle posture.
    """
    from rocketlib import debug

    debug(f'AUDIT storage crossing (sys.admin): client={client_id} conn={getattr(ctx, "conn_id", None)} -> {target}')


def _system_tree(rest: str, fold_names: bool = False) -> 'Optional[str]':
    """
    Return the system-tree name when ``rest`` enters one, else None.

    Args:
        rest: The path under its scope root.
        fold_names: The store may answer names that differ only in letter
            case or Unicode form as one folder (``IStore.folds_names``): the
            first segment is compared folded (``store.fold_path``), so
            ``.Deployments`` enters ``.deployments`` there. An object store
            keeps the spellings apart, and compares them exactly.

    Returns:
        The system tree's own name (``.logs``, ``.deployments``), or None.
    """
    first = rest.split('/', 1)[0] if rest else ''
    # Where the store folds names, every spelling it answers as a system tree is that tree
    if fold_names:
        folded = fold_path(first)
        return next((tree for tree in sorted(SYSTEM_TREES) if fold_path(tree) == folded), None)
    return first if first in SYSTEM_TREES else None


# An 8.3 short name as Windows generates one: a base of at most 8 characters that ends in `~` and a number
# (`LOGS~1`, `DEPLOY~1`, `PROGRA~10`), then at most one dot and an extension of at most 3 characters
# (`PROGRA~1.EXE`). Digits and the separators carry no case, so the match is the same in any letter case
_WINDOWS_SHORT_NAME = re.compile(r'(?=[^.]{1,8}(?:\.|$))[^.]+~[0-9]+(?:\.[^.]{1,3})?')


def _ends_in_dropped_character(segment: str) -> bool:
    """
    Return True when ``segment`` is a name that ends in a dot or a space.

    Windows drops those characters when it opens a name (``.logs.`` opens
    ``.logs``). The ``.`` segment is no name (``normalize_path`` collapses it).

    Args:
        segment: One segment of a normalized path.

    Returns:
        True for a name ending in ``.`` or a space, False otherwise.
    """
    return segment not in ('', '.') and segment != segment.rstrip('. ')


def _refuse_windows_aliases(normalized: str, root: Root, fold_names: bool, drops_trailing_dots: bool = False) -> None:
    """
    Refuse a path whose folder or file the store opens as another name, past every check made on the spelling.

    Two spellings do that, each where its own rule holds. A name ending in a
    dot or a space opens the name without them where Windows' path rules
    open it (``.logs./a.txt`` opens ``.logs/a.txt``): the filesystem store on
    Windows, where no such name can be created either. On Linux and macOS
    ``report.`` is a name of its own and stays reachable. An 8.3 short name
    (``LOGS~1`` is ``.logs``) is answered by an NTFS volume itself, whichever
    system mounts it, so the filesystem store, which may sit on one, refuses
    it everywhere: every file there is named by its long name. An object
    store keeps ``notes.``, ``Q1 `` and ``LOGS~1`` as names of their own.

    Only what the store opens is read: the path under the root, and the id of
    an ``=`` root (``teams/<tid>/files``). A root word (``@me``, ``@org``,
    ``=team``) and a team name (``@QA~1``, which resolves to its team's id)
    name no folder.

    Args:
        normalized: The path, through ``normalize_path``, for the message.
        root: The path's root, through ``parse_scope``.
        fold_names: The store answers names that differ only in letter case
            or Unicode form as one (``IStore.folds_names``): it may sit on a
            volume that answers short names.
        drops_trailing_dots: The store opens a name ending in a dot or a
            space as the name without them (``IStore.drops_trailing_dots``).

    Raises:
        ValueError: A folder or file name, or an id, ends in a dot or a space
            on a store that drops them, or is an 8.3 short name on a store
            that folds names.
    """
    # The names the store opens: an id root's id, then every segment of the path under the root
    opened = ([root.ref] if root.by_id else []) + root.rest.split('/')
    for segment in opened:
        # A trailing dot or space is dropped when Windows opens the name, so the spelling reaches another name
        if drops_trailing_dots and _ends_in_dropped_character(segment):
            raise ValueError(f'Path contains a name that ends in "." or a space: {normalized}')
        # A short name opens the long name it stands for, on a volume that may answer short names
        if fold_names and _WINDOWS_SHORT_NAME.fullmatch(segment):
            raise ValueError(f'Path contains a Windows short name ({segment}); use the long name: {normalized}')


def normalize_path(path: str) -> str:
    """Validate and normalize a user-provided wire path — THE normalization.

    Every consumer that makes a decision about a wire path (the resolver
    below via ``FileStore._validate_path``, cmd_store's scope-root filter)
    must run this SAME routine first, so no two components can ever disagree
    about which location a spelling addresses ('@me//x', '@me/./x' and
    '\\@me\\x' all normalize to '@me/x' — deciding on the raw spelling
    while resolving the normalized one is a filter bypass).

    Rules: backslashes become '/', leading slashes drop, '..' and control /
    reserved characters raise, empty and '.' segments collapse away.

    A name ending in '.' or a space is a name of its own on an object store
    (an existing ``notes.`` object stays readable there), and on a
    filesystem store on Linux or macOS; the filesystem store on Windows,
    which drops those characters, refuses it in ``resolve_scope``
    (``_refuse_windows_aliases``), which knows the store.

    Raises:
        ValueError: On path traversal or invalid characters.
    """
    path = path.replace('\\', '/')

    if path.startswith('/'):
        path = path.lstrip('/')

    parts = path.split('/')
    if '..' in parts:
        raise ValueError(f'Path traversal not allowed: {path}')

    for part in parts:
        if part and any(c in _INVALID_SEGMENT_CHARS or ord(c) < 0x20 for c in part):
            raise ValueError(f'Path contains invalid characters: {path}')

    normalized = str(PurePosixPath(path)) if path else ''
    if normalized == '.':
        normalized = ''

    return normalized


# Name prefixes that make a file a .env file (`.env.local`, `.env-production`, `.env_local`, `.env~`)
_ENV_FILE_PREFIXES = ('.env.', '.env-', '.env_', '.env~')

# Whole names that are .env files without the `.env` stem's prefixes or suffix
_ENV_FILE_NAMES = frozenset({'.env', '.envrc', '.flaskenv'})

# A .env file's name without its leading dot, followed by one or more known mode suffixes (`env.local`,
# `env.production`, `env.development.local`); `env.ts` and `env.example` are not
_BARE_ENV_NAME = re.compile(
    r'env(?:\.(?:local|dev|development|prod|production|stage|staging|test|testing|ci|qa|uat|preview|preprod))+'
)

# The name suffix of a JSON env file (`x.env.json`, `prod.env.json`)
_ENV_JSON_SUFFIX = '.env.json'

# Whole names of the credentials files refused beside them: Wrangler's `.dev.vars`, `.netrc` logins
_CREDENTIALS_FILE_NAMES = frozenset({'.dev.vars', '.netrc'})

# The whitespace npm's ini parser trims from a key and a value: JavaScript's String.prototype.trim set (tab, line
# tabulation, form feed, the space separators, the line terminators and U+FEFF), spelled out so every copy of the
# .npmrc check trims the same characters
_INI_SPACE = (
    '\t\n\x0b\x0c\r \xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a'
    '\u2028\u2029\u202f\u205f\u3000\ufeff'
)

# A line ini skips as a comment: whitespace, then `;` or `#`
_INI_COMMENT = re.compile(f'[{_INI_SPACE}]*[;#]')

# A section header line (`[name]`), which sets no key
_INI_SECTION = re.compile(r'\[[^\]]*\]')

# An escape pair of ini's unquoted text: a backslash and whatever character follows it
_INI_ESCAPE_PAIR = re.compile(r'\\[\s\S]')

# An inline comment's marker
_INI_MARKER = re.compile(r'[;#]')

# ini's unescaping of the text before an inline comment: `\;`, `\#` and `\\` drop the backslash, any other pair
# stays as written
_INI_UNESCAPE = re.compile(r'\\([\\;#])|(\\[^\\;#])')

# A piece of a line between unescaped comment markers that holds an `=`, matched on the line with its escape pairs
# and its quoted key or value masked, from the start of a piece only (so a piece without `=` is scanned once)
_INI_PIECE_WITH_KEY = re.compile(r'(?:^|(?<=[;#]))[^;#]*=[^;#]*')

# Comment markers inside a quoted key or value, which ini does not cut at
_INI_UNMARK = str.maketrans(';#', '\x00\x00')

# JSON nested deeper than this counts as not parsing, so no copy depends on its language's recursion limit
_JSON_MAX_DEPTH = 100

# Text that can hold a credential key at all: `auth` or `password` written out (any case), or a JSON `\u`
# escape that may spell one. ini's unescaping only drops a backslash before `\`, `;` or `#`, and String()
# joins array items with `,`, so neither can put a credential key's letters together; a line or piece
# without this cannot set one and is not read further (it only saves work: every answer is the same)
_NPMRC_MAY_HOLD_KEY = re.compile(r'auth|password|\\u', re.IGNORECASE)

# The credential keys of an `.npmrc`, matched against the last `:`-separated segment of a key
# (`//registry.npmjs.org/:_authToken`), in any (ASCII) case
_NPMRC_CREDENTIAL_KEY = re.compile(r'_authtoken|_auth|_password', re.IGNORECASE | re.ASCII)

# A value that is exactly an environment reference, which npm fills in when it reads the file: it holds no secret
_NPMRC_ENV_REFERENCE = re.compile(r'\$\{[A-Za-z_][A-Za-z0-9_]*\}')

# The conventionally secret-free templates a project commits beside its .env files
_ENV_FILE_TEMPLATES = frozenset({'.env.example', '.env.sample', '.env.template'})

# The whitespace a segment is read without, at either end: JavaScript's `\s` and Python's `str.isspace()`
# together, spelled out so every copy of this test reads the same characters
_SPACE = r' \t\n\v\f\r\x1c-\x1f\x85\xa0  -     　﻿'
_LEADING = re.compile(f'^[{_SPACE}]+')
_TRAILING = re.compile(f'[.{_SPACE}]+$')

# An 8.3 short name, by which a Windows store also opens a long name: a stem (which may hold a `~`), `~` and
# a number, and an extension of at most three characters (`ENV~1` for `.env`, `ENV~1.LOC` for `.env.local`,
# `ENV~~1` for `.env~`)
_SHORT_NAME = re.compile(r'([^.]{1,7})~[0-9]+(?:\.([^.]{1,3}))?')

# Short-name stems only an env file's long name gives: `ENV...` (`.env`, `.env.local`, `.env-prod`,
# `.env.local.bak` as `ENVLOC~1.BAK`) and `FLASKE...` (`.flaskenv`), and the hashed form a store falls back
# to after `~4`, which keeps the first two letters (`EN3F2A~1`)
_ENV_SHORT_STEM = re.compile(r'env|flaske|(?:en|fl)[0-9a-f]{4}$')

# Short-name stems of the credentials files: `NETRC~1` (`.netrc`), and `DEV~1.VAR` (`.dev.vars`) with its extension
_NETRC_SHORT_STEM = re.compile(r'netrc|ne[0-9a-f]{4}$')
_DEV_VARS_SHORT_STEM = re.compile(r'dev|de[0-9a-f]{4}')

# Short-name stem of `.npmrc` (`NPMRC~1`), whose content check reads it by that name too
_NPMRC_SHORT_STEM = re.compile(r'npmrc|np[0-9a-f]{4}$')


def _clean_segment(segment: str) -> str:
    """One reading of a segment: without leading whitespace or trailing dots and whitespace, lowercased."""
    return _TRAILING.sub('', _LEADING.sub('', segment)).lower()


def _path_segments(path: str) -> list:
    """
    Split a path on ``/`` or ``\\`` into the readings a store may make of each segment, empties dropped.

    Each reading is lowercased and without leading whitespace or trailing dots and whitespace: the segment as
    written (a POSIX store, where a colon is an ordinary character: ``db:prod.env`` is a file named so), and
    the segment without an NTFS stream suffix (a Windows store: ``.env::$DATA`` opens ``.env``). A segment is
    the file the test looks for when either reading is.
    """
    segments = []
    for segment in re.split(r'[\\/]', str(path or '')):
        readings = [_clean_segment(segment), _clean_segment(segment.split(':', 1)[0])]
        readings = [read for read in dict.fromkeys(readings) if read]
        if readings:
            segments.append(readings)
    return segments


def _is_env_name(name: str) -> bool:
    """Whether one reading of a name (see :func:`_path_segments`) is an env file's name; the templates are not."""
    if name in _ENV_FILE_TEMPLATES:
        return False
    return (
        name in _ENV_FILE_NAMES
        or name.startswith(_ENV_FILE_PREFIXES)
        or name.endswith('.env')
        or name.endswith(_ENV_JSON_SUFFIX)
        or _BARE_ENV_NAME.fullmatch(name) is not None
        or _is_env_short_name(name)
    )


def _is_env_short_name(segment: str) -> bool:
    """Whether a segment (read by :func:`_path_segments`) is an 8.3 short name only an env file's long name gives."""
    short = _SHORT_NAME.fullmatch(segment)
    return short is not None and _ENV_SHORT_STEM.match(short.group(1)) is not None


def _is_credentials_name(name: str) -> bool:
    """Whether a file name (read by :func:`_path_segments`) is ``.dev.vars`` or ``.netrc``, or one of their 8.3 short names."""
    if name in _CREDENTIALS_FILE_NAMES:
        return True
    short = _SHORT_NAME.fullmatch(name)
    if short is None:
        return False
    stem, extension = short.group(1), short.group(2)
    if _NETRC_SHORT_STEM.match(stem):
        return extension is None
    return _DEV_VARS_SHORT_STEM.fullmatch(stem) is not None and extension == 'var'


def is_credentials_file(path: str) -> bool:
    """
    Whether a path's file name is ``.dev.vars`` or ``.netrc``, a credentials file no upload carries.

    Exact names or their 8.3 short names (``NETRC~1``, ``DEV~1.VAR``), read as :func:`is_env_file` reads them (any case, trailing
    dots and spaces dropped). :func:`is_env_file` refuses these too; this
    test only picks the wording, since neither is a ``.env`` file. A
    token-free ``.npmrc`` is legitimate registry config and is not refused
    by name; a token-bearing one is refused by its content
    (:func:`is_npmrc_file`, :func:`npmrc_holds_token`).

    Args:
        path: A file path, relative or absolute, with either separator.

    Returns:
        True when the file name is a credentials file name.
    """
    segments = _path_segments(path)
    return bool(segments) and any(_is_credentials_name(read) for read in segments[-1])


def is_npmrc_file(path: str) -> bool:
    """
    Whether a path's file name is ``.npmrc``, the one file an upload is refused for by its content.

    Read as :func:`is_env_file` reads a name (any case, either reading of the
    name, without leading whitespace or trailing dots and whitespace), and by
    its 8.3 short name (``NPMRC~1``). The name alone refuses nothing: an
    ``.npmrc`` is refused only when :func:`npmrc_holds_token` finds a
    registry credential in it.

    Args:
        path: A file path, relative or absolute, with either separator.

    Returns:
        True when the file name is ``.npmrc``.
    """
    segments = _path_segments(path)
    if not segments:
        return False
    for read in segments[-1]:
        if read == '.npmrc':
            return True
        short = _SHORT_NAME.fullmatch(read)
        if short is not None and short.group(2) is None and _NPMRC_SHORT_STEM.match(short.group(1)):
            return True
    return False


def _no_json_constant(name: str) -> Any:
    """Refuse ``NaN`` and ``Infinity``, which Python's JSON reader takes and JavaScript's ``JSON.parse`` does not."""
    raise ValueError(f'{name} is not JSON')


def _json_depth(value: Any) -> int:
    """How deeply a parsed JSON value nests arrays and objects, counted without recursion (stops past the cap)."""
    deepest = 0
    stack = [(value, 0)]
    while stack:
        item, depth = stack.pop()
        if isinstance(item, list):
            children = item
        elif isinstance(item, dict):
            children = list(item.values())
        else:
            continue
        deepest = max(deepest, depth + 1)
        if deepest > _JSON_MAX_DEPTH:
            break
        stack.extend((child, depth + 1) for child in children)
    return deepest


def _js_string(value: Any) -> str:
    """
    A parsed JSON value as JavaScript's ``String()`` gives it, which is how ini uses a key or value that parsed.

    A string is itself; ``null``, ``true`` and ``false`` their names; an array its items joined with ``,`` (a
    ``null`` item empty, an array item joined the same way); an object ``[object Object]``; a number its
    JavaScript form where that can matter (no number's form holds a ``:``, a letter of a credential key or a
    ``$``, so no answer turns on a number's digits).
    """
    if isinstance(value, str):
        return value
    if value is None:
        return 'null'
    if value is True:
        return 'true'
    if value is False:
        return 'false'
    if isinstance(value, list):
        return ','.join('' if item is None else _js_string(item) for item in value)
    if isinstance(value, dict):
        return '[object Object]'
    if value in (float('inf'), float('-inf')):
        return 'Infinity' if value > 0 else '-Infinity'
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e21:
        return str(int(value))
    return str(value)


def _ini_unsafe(raw: str) -> Any:
    """
    A key or a value as npm's ini parser reads it (its ``unsafe``).

    The text is trimmed of :data:`_INI_SPACE`. Wrapped in a matching pair of ``"`` or ``'`` it is unquoted:
    single quotes are dropped, then the text is JSON-parsed when it parses as JavaScript's ``JSON.parse``
    parses it (so ``"\\u005fauth"`` reads ``_auth`` and ``["_auth"]`` an array; numbers are read as
    JavaScript's doubles; JSON nested deeper than :data:`_JSON_MAX_DEPTH` counts as not parsing). Otherwise it
    ends at the first unescaped ``;`` or ``#`` (``\\;``, ``\\#`` and ``\\\\`` are escapes, any other
    backslash stays) and is trimmed again.

    Args:
        raw: The key (the text before a line's first ``=``) or the value (the text after it).

    Returns:
        The text as read, or the JSON value it parsed to.
    """
    val = raw.strip(_INI_SPACE)
    if val and val[0] == val[-1] and val[0] in '"\'':
        if val[0] == "'":
            val = val[1:-1]
        try:
            parsed = json.loads(val, parse_int=float, parse_constant=_no_json_constant)
        except (ValueError, RecursionError):
            return val
        return parsed if _json_depth(parsed) <= _JSON_MAX_DEPTH else val
    cut = _INI_MARKER.search(_INI_ESCAPE_PAIR.sub('\x00\x00', val))
    text = val if cut is None else val[: cut.start()]
    return _INI_UNESCAPE.sub(r'\1\2', text).strip(_INI_SPACE)


def _npmrc_read_line(line: str) -> bool:
    """
    Whether one ``.npmrc`` line, read as npm's ini parser reads it, sets a credential.

    A section header or a line without a key before an ``=`` sets nothing. The key and the value are read by
    :func:`_ini_unsafe`; a key that reads as a string ending ``[]`` (an array key) is read without it. A key or
    value that parsed as JSON is used as JavaScript's ``String()`` gives it (:func:`_js_string`), as ini uses
    it. The line sets a credential when the key's last ``:``-separated segment is ``_authToken``, ``_auth`` or
    ``_password`` (any case) and the value is anything but exactly ``${NAME}``.

    Args:
        line: One line, without its line break.

    Returns:
        True when the line sets a credential.
    """
    if _INI_SECTION.fullmatch(line):
        return False
    eq = line.find('=')
    if eq < 1:
        return False
    key = _ini_unsafe(line[:eq])
    value = _ini_unsafe(line[eq + 1 :])
    if isinstance(key, str) and len(key) > 2 and key.endswith('[]'):
        key = key[:-2]
    return (
        _NPMRC_CREDENTIAL_KEY.fullmatch(_js_string(key).rsplit(':', 1)[-1]) is not None
        and _NPMRC_ENV_REFERENCE.fullmatch(_js_string(value)) is None
    )


def _npmrc_hidden_lines(line: str) -> list[str]:
    """
    The pieces of a line between its unescaped comment markers that hold an ``=``, each to be read as a line.

    ini drops the text after a key's or value's first unescaped ``;`` or ``#``; a credential commented out that
    way still ships in the file. The line is cut at every unescaped marker in one pass, so text behind any
    number of markers is read: escape pairs (``\\;``, ``\\#``, ``\\\\``) never cut, and neither does a
    marker inside the line's key or value when ini reads that key or value as quoted. A piece without ``=``, or
    without a credential key's word (:data:`_NPMRC_MAY_HOLD_KEY`), sets nothing and is not returned. The work
    is linear in the line's length.

    Args:
        line: One line, without its line break.

    Returns:
        The pieces holding an ``=``, or an empty list when the line has no unescaped marker.
    """
    eq = line.find('=')
    if eq < 0:
        return []
    masked = _INI_ESCAPE_PAIR.sub('\x00\x00', line)
    for start, end in ((0, eq), (eq + 1, len(line))):
        part = line[start:end]
        lead = len(part) - len(part.lstrip(_INI_SPACE))
        inner = part.strip(_INI_SPACE)
        if inner and inner[0] == inner[-1] and inner[0] in '"\'':
            first, last = start + lead, start + lead + len(inner)
            masked = masked[:first] + masked[first:last].translate(_INI_UNMARK) + masked[last:]
    if _INI_MARKER.search(masked) is None:
        return []
    pieces = (line[piece.start() : piece.end()] for piece in _INI_PIECE_WITH_KEY.finditer(masked))
    return [piece for piece in pieces if _NPMRC_MAY_HOLD_KEY.search(piece)]


def npmrc_holds_token(content: bytes) -> bool:
    """
    Whether an ``.npmrc``'s content holds a registry credential, which refuses the upload carrying it.

    The content is read as npm reads it (UTF-8, ini 2.0.0's ``decode``):
    lines split at ``\\r`` and ``\\n``; a key is the text before a line's
    first ``=``, the value the text after it; each is trimmed of every
    whitespace JavaScript's ``trim`` drops (tab, form feed, vertical tab, NBSP,
    U+FEFF, the other Unicode spaces), unquoted from a matching pair of ``"``
    or ``'`` (then JSON-parsed when it parses, and used as JavaScript's
    ``String()`` gives it: ``'["_authToken"]'`` is the key ``_authToken``), and
    otherwise cut at an inline ``;`` or ``#`` comment; a key ending ``[]`` is
    an array key. A credential is a key whose last ``:``-separated segment is
    ``_authToken``, ``_auth`` or ``_password`` (any case), bare or under a
    registry scope (``//registry.npmjs.org/:_authToken=...``), quoted or not.
    A value that is exactly an environment reference after that reading
    (``${NPM_TOKEN}``, ``"${NPM_TOKEN}"``, ``'${NPM_TOKEN}'``) holds no secret
    and is not one; ``${NPM_TOKEN}x``, ``$NPM_TOKEN`` and a literal value are.
    A commented-out credential ships in the file all the same, so a comment
    line is read without its markers, and every piece of a line between
    unescaped comment markers is read as a line too, however many markers
    stand before it (one pass, linear in the line's length). An ``.npmrc``
    without one is plain registry config and ships.
    The SDK packers read the same bytes the same way, so every copy answers
    alike.

    Args:
        content: The file's bytes.

    Returns:
        True when a line sets one of the credential keys.
    """
    text = content.decode('utf-8', errors='replace')
    for line in re.split(r'[\r\n]+', text):
        if not _NPMRC_MAY_HOLD_KEY.search(line):
            continue
        if _INI_COMMENT.match(line):
            line = line.lstrip(_INI_SPACE + ';#')
        if _npmrc_read_line(line) or any(_npmrc_read_line(piece) for piece in _npmrc_hidden_lines(line)):
            return True
    return False


def is_env_file(path: str) -> bool:
    """
    Whether a path is a ``.env`` file, or lies inside a folder named ``.env``.

    The one server-side test shared by every door that must never store or
    show developer env files (the app upload, the build worker's unpack, the
    store reviewer's source view); the SDK packers apply the same rule
    (``isEnvFile`` / ``is_env_file``). Credentials live in Agent Connections,
    never in files an app ships.

    The path is split on ``/`` or ``\\``; each segment is read without its
    trailing dots and spaces (a Windows store drops them, so ``.env `` and
    ``.env.`` open ``.env``) and in any case. The name matches when it is
    ``.env``, ``.envrc`` or ``.flaskenv``, starts with ``.env.``, ``.env-``,
    ``.env_`` or ``.env~``, ends with ``.env`` (``prod.env``) or ``.env.json``
    (``x.env.json``), or is ``env.`` without the leading dot followed by known
    mode suffixes (``env.local``, ``env.production``, ``env.development.local``);
    any folder segment named ``.env`` matches the whole path. The
    secret-free templates ``.env.example``, ``.env.sample`` and
    ``.env.template`` are not env files (outside a ``.env`` folder).
    ``.environment``, ``.envoy.yaml``, ``environment.ts``, ``env.ts`` and
    ``env.example`` are not env files either.

    Each segment is read twice, each time without leading whitespace
    or trailing dots and whitespace: as written (a POSIX store, where a colon
    is an ordinary character) and without an NTFS stream suffix (a Windows
    store: ``.env::$DATA`` and ``.env:x`` open ``.env``); it matches when
    either reading does. An 8.3 short name whose stem only an env file gives
    is one (``ENV~1``, ``ENV~1.LOC``, ``ENV~~1``, a folder ``ENV~1``), even
    when its long name may be harmless (``ENVIRO~1.TS``): the long name always
    works. The cases are pinned in ``testdata/contracts/env_file_cases.json``,
    which the SDK packers and the agent's predicate are tested against too.

    The credentials files ``.dev.vars`` and ``.netrc`` are refused too (exact
    names, R469; :func:`is_credentials_file` words their refusal). A token-free
    ``.npmrc`` is legitimate registry config and is not refused by name; one
    holding a registry credential is refused by its content where the bytes
    are read (:func:`is_npmrc_file`, :func:`npmrc_holds_token`).

    Args:
        path: A file path, relative or absolute, with either separator.

    Returns:
        True when the path is a ``.env`` file, a credentials file, or lies under a ``.env`` folder.
    """
    segments = _path_segments(path)
    if not segments:
        return False
    name = segments.pop()
    if any(read == '.env' or _is_env_short_name(read) for folder in segments for read in folder):
        return True
    return any(_is_credentials_name(read) or _is_env_name(read) for read in name)


def parse_scope(normalized: str) -> Root:
    """Split a NORMALIZED path into its storage root and the rest.

    Must be fed the output of ``_validate_path``: normalizing first is what
    defeats the ``\\=team\\x``, ``/=team/x``, ``./@me/x`` bypass family (all
    of those normalize INTO the root grammar and are parsed there, never
    around it). The grammar itself is ``roots.parse_root``; this function
    only refuses the roots that are not storage places.

    Kinds returned (``Root.kind``, with ``by_id`` and ``ref``):
      - ``none``                    the caller's own tree (a plain path)
      - ``me``                      the caller's own tree (``@me/``)
      - ``team`` by name or by id   ``@<team>/`` or ``=team/<tid>/``
      - ``org`` by word or by id    ``@org/`` or ``=org/<oid>/``
      - ``user`` by id              ``=user/<uid>/``

    Raises:
        ValueError: The path is not in the root grammar (bare ``@``, the
            retired ``@/User``, ``@/Team/<ref>`` and ``@/Org`` spellings, an
            unknown ``=`` kind, a first entry starting with ``@`` or ``=``),
            or its root is no storage place (``@public``, ``=control/<id>``;
            the retired ``@spec`` is refused by the grammar).
    """
    root = parse_root(normalized)
    if root.kind in (KIND_PUBLIC, KIND_CONTROL):
        raise ValueError(f'{format_root(root.kind, root.ref, root.by_id)} is not a storage place')
    return root


def _team_ids(account_info) -> 'set[str]':
    """The caller's own team ids, from the session membership list."""
    org = getattr(account_info, 'organization', None) or {}
    return {t['id'] for t in (org.get('teams', []) if isinstance(org, dict) else []) if t.get('id')}


def validate_storage_root(root: str) -> str:
    """Validate an engine storage anchor and return it normalized.

    The anchor is built by trusted server code (``storage_root_for``) from
    identifiers that came in with a request, so validate shape defensively:
    a physical path of the form ``users|teams|orgs/<id>/files[/<subtree>]``
    built from path-safe segments. Anything else raises ValueError.
    """
    if not isinstance(root, str) or not root:
        raise ValueError('storage root must be a non-empty string')
    segments = root.strip('/').split('/')
    if len(segments) < 3 or segments[0] not in ('users', 'teams', 'orgs') or segments[2] != 'files':
        raise ValueError(f'Invalid storage root: {root!r} (expected users|teams|orgs/<id>/files[/...])')
    for segment in segments[1:]:
        if not segment or segment in ('.', '..') or '\\' in segment or segment.startswith(('@', '=')):
            raise ValueError(f'Invalid storage root segment: {segment!r}')
    return '/'.join(segments)


def node_storage_root(owner: str, org_id: str = '') -> str:
    """
    Where a node's ``self.files`` resolves for one scope: the ``.node-storage`` folder of that scope's file space.

    One folder per scope, shared by every node of every pipeline that
    resolves to the scope (no per-node or per-pipeline subfolder): nodes
    keep apart by the names they choose, as tables of one database do.

    A person's folder is one an org: a person may be a member of several
    orgs, and what a node keeps for them in one is not what it keeps for
    them in another, as with the person's state and database. A team and
    an org belong to one org already, so their folders name none.

    Args:
        owner: The resolved scope identity (``=user/<uid>``, ``=team/<tid>``
            or ``=org/<oid>``, ``ai.doors.scope.DoorScope.owner``).
        org_id: The org the scope resolved in (``DoorScope.org_id``); '' on
            a server with none, where a person's folder names none.

    Returns:
        ``users/<uid>/files/.node-storage/<org id>``,
        ``teams/<tid>/files/.node-storage`` or
        ``orgs/<oid>/files/.node-storage``, validated.

    Raises:
        ValueError: The owner is not kind-qualified, or its id is not a
            path-safe segment.
    """
    # Step 1: the scope's kind and its file space; parse_owner refuses a bare id and every other spelling
    kind, space = _node_file_space(owner)

    # Step 2: the reserved folder at the root of that file space,
    # validated as every engine anchor is (an id that is no path segment fails)
    root = f'{space}/{NODE_STORAGE}'
    if kind == 'user' and org_id:
        # One segment: an org id holding a separator would name a folder inside another org's
        if '/' in org_id:
            raise ValueError(f'a node storage org is one path segment, got {org_id!r}')
        root = f'{root}/{org_id}'
    return validate_storage_root(root)


def node_tmp_root(owner: str) -> str:
    """
    Where a node's ``self.files.tmp`` resolves for one scope: the ``.tmp`` folder at the top of that scope's file space.

    It is the folder a client names with its own paths, so what a client
    uploads before it asks is what the node of the same owner reads, and what
    a node generates the client reads back: a person's ``.tmp/<rest>``
    (``users/<uid>/files/.tmp``), a team's ``@<team>/.tmp/<rest>`` or
    ``=team/<tid>/.tmp/<rest>`` (``teams/<tid>/files/.tmp``), an org's
    ``@org/.tmp/<rest>`` (``orgs/<oid>/files/.tmp``). Unlike a person's
    ``.node-storage`` it names no org: a client's plain path names none, and
    the folder must be the one the client writes.

    Args:
        owner: The resolved scope identity (``=user/<uid>``, ``=team/<tid>``
            or ``=org/<oid>``, ``ai.doors.scope.DoorScope.owner``).

    Returns:
        ``users/<uid>/files/.tmp``, ``teams/<tid>/files/.tmp`` or
        ``orgs/<oid>/files/.tmp``, validated.

    Raises:
        ValueError: The owner is not kind-qualified, or its id is not a
            path-safe segment.
    """
    _, space = _node_file_space(owner)
    return validate_storage_root(f'{space}/{TMP}')


def _node_file_space(owner: str) -> 'tuple[str, str]':
    """
    The kind and the file space (``users/<uid>/files`` ...) of a node's scope identity.

    Args:
        owner: ``=user/<uid>``, ``=team/<tid>`` or ``=org/<oid>``.

    Returns:
        ``(kind, space)``: ``user``, ``team`` or ``org``, and its file space, not yet validated.

    Raises:
        ValueError: The owner is not kind-qualified.
    """
    try:
        decoded = parse_owner(str(owner or ''))
    except AudienceError:
        raise ValueError(f'a node storage scope is =user/<uid>, =team/<tid> or =org/<oid>, got {owner!r}') from None
    return decoded.kind, f'{_PHYSICAL_ROOTS[decoded.kind]}/{decoded.id}/files'


def _node_folder(engine_root: str) -> str:
    """
    The node folder an engine anchor is rooted at (``.node-storage`` or ``.tmp``), for a refusal's words.

    Args:
        engine_root: A validated engine anchor (``users|teams|orgs/<id>/files/<folder>[/<org id>]``).

    Returns:
        The folder's name; ``.node-storage`` for an anchor that names none.
    """
    segments = engine_root.split('/')
    return segments[3] if len(segments) > 3 else NODE_STORAGE


def _resolve_team_name(account_info, name: str) -> str:
    """Resolve a team display name to its id — caller's own org ONLY.

    Names match ignoring case (``models.team_id_of_name``, by the key the
    teams table is unique on) and must name exactly one of the caller's teams
    (fail closed on a duplicate). Unknown or ambiguous names raise the SAME
    uniform error — and a foreign org's names are inexpressible by
    construction, since the only dictionary consulted is the caller's own
    membership list.
    """
    team_id = team_id_of_name(account_info, name)
    if not team_id:
        raise PermissionError(_DENIED)
    return team_id


class DeclaredRoot(NamedTuple):
    """
    One root a pipeline declared (``"roots": ["@Development/kb"]``), resolved through its run's owner (plan 2.5).

    Resolved when a control starts, so a root the owner could not reach
    refuses the start. ``self.files`` does not read it: a node's files are
    the ``.node-storage`` folder of the scope its binding resolves to.

    Attributes:
        kind: ``team`` or ``org``.
        ref_id: The team or org id the root resolved to.
        name_key: The casefolded team name it was declared by ('' when by id, or the org).
        rest: The path under the tree the declaration names ('' for the whole tree).
        physical: The tree's physical root (``teams/<tid>/files``, ``orgs/<oid>/files``).
        text: The declaration as written, for messages.
    """

    kind: str
    ref_id: str
    name_key: str
    rest: str
    physical: str
    text: str


def _parsed_roots(roots: Any) -> 'list[tuple[str, Any]]':
    """
    A ``roots`` value's entries, each with its parsed root, refusing what no run of any owner could declare.

    Args:
        roots: The spec's ``roots`` value (absent: None or empty).

    Returns:
        ``(text, root)`` per entry, in the spec's order.

    Raises:
        ValueError: ``roots`` is not a list of non-empty strings, or an entry
            is outside the grammar or names no team or org tree.
        PermissionError: An entry names a folder no declaration may name.
    """
    if roots is None or roots == []:
        return []
    if not isinstance(roots, list) or not all(isinstance(entry, str) and entry for entry in roots):
        raise ValueError('"roots" must be a list of storage paths such as "@Development/kb"')
    out = []
    for text in roots:
        root = parse_scope(normalize_path(text))
        rest = root.rest
        if root.kind not in (KIND_TEAM, KIND_ORG):
            raise ValueError(
                f'roots: {text!r} names no team or org tree (declare @<team>/..., =team/<tid>/... or @org/...)'
            )
        # A declaration names no store, so every spelling any store opens as a system tree is refused: each
        # letter case and Unicode form, a name ending in a dot or a space, and a Windows short name
        if _system_tree(rest, fold_names=True):
            raise PermissionError(f'roots: {text!r} enters a system tree')
        if any(_ends_in_dropped_character(segment) for segment in rest.split('/')):
            raise PermissionError(
                f'roots: {text!r} names a folder ending in "." or a space, which may be a system tree'
            )
        if _WINDOWS_SHORT_NAME.fullmatch(rest.split('/', 1)[0]):
            raise PermissionError(
                f'roots: {text!r} names its folder by a Windows short name, which may be a system tree'
            )
        out.append((text, root))
    return out


#: How many entries of a ``roots`` the publish and validate checks read, as they run on the server's request loop and a
#: list may be very long. The start reads every one, so a mistake past this is found there
MAX_CHECKED_ROOTS = 1000


def roots_problem(roots: Any) -> Optional[str]:
    """
    Why every start refuses a ``roots`` value, whoever runs it, or None when a start may take it.

    What publish and validate can say of a pipeline's declaration, read up to :data:`MAX_CHECKED_ROOTS` entries. Whether a
    person reaches a root is theirs to find at the start
    (:func:`declared_roots`): a publisher may name a team only its callers are in.

    Args:
        roots: The spec's ``roots`` value.

    Returns:
        The start's own sentence, or None.
    """
    try:
        _parsed_roots(roots[:MAX_CHECKED_ROOTS] if isinstance(roots, list) else roots)
    except (ValueError, PermissionError) as error:
        return str(error)
    return None


def roots_text(roots: Any) -> str:
    """A ``roots`` value as a refusal names it: its entries, or the value itself when it is no list."""
    return ', '.join(map(str, roots)) if isinstance(roots, list) else repr(roots)


def declared_roots(
    roots: Any,
    *,
    owner_kind: str,
    owner_id: str,
    org_id: str,
    account_info: Any = None,
) -> 'tuple[DeclaredRoot, ...]':
    """
    Resolve a pipeline's declared ``roots`` through the run's OWNER, refusing what the owner could not reach (plan 2.5).

    Called when a control starts. Each entry is a storage path whose first
    segment is a team or org root (``@Development/kb``, ``=team/<tid>/kb``,
    ``@org/shared``). The owner reaches what it could reach in a session: a
    USER its own tree (no declaration needed), the teams where it holds
    ``task.store`` and the org with ``org.admin``, judged on its own session
    (``account_info``); a TEAM its own tree; the ORG the org tree. ``@me/``
    and ``=user/`` are never declarable, and neither are the store words.

    Args:
        roots: The spec's ``roots`` value (absent: None or empty).
        owner_kind: ``user``, ``team`` or ``org``.
        owner_id: The owning user, team or org id.
        org_id: The run's org.
        account_info: The session a team NAME resolves through and, for a
            user owner, whose reach is judged: the caller of the run (a user
            owner is its caller). None for a run with no caller.

    Returns:
        The resolved declarations, in the spec's order.

    Raises:
        ValueError: ``roots`` is not a list of non-empty strings, or an entry
            is outside the grammar or names no team or org tree.
        PermissionError: The owner could not reach an entry (the start is
            refused, naming it).
    """
    out = []
    for text, root in _parsed_roots(roots):
        rest = root.rest
        refused = PermissionError(f"roots: {text!r} is outside what this run's owner may reach")

        # The org tree: the run's own org, for an org owner or an org admin
        if root.kind == KIND_ORG:
            if root.by_id and root.ref != org_id:
                raise refused
            if owner_kind == KIND_USER:
                org = getattr(account_info, 'organization', None) or {}
                if str(org.get('id') or '') != org_id or 'org.admin' not in (org.get('permissions') or []):
                    raise refused
            elif owner_kind != KIND_ORG:
                raise refused
            out.append(DeclaredRoot(KIND_ORG, org_id, '', rest, f'orgs/{org_id}/files', text))
            continue

        # A team tree: by id, or by name through the owner's session
        team_id = root.ref if root.by_id else (team_id_of_name(account_info, root.ref) if account_info else '')
        if not team_id:
            raise refused
        if owner_kind == KIND_USER:
            if account_info is None or 'task.store' not in resolve_task_permissions(account_info, team_id):
                raise refused
        elif owner_kind != KIND_TEAM or team_id != owner_id:
            raise refused
        name_key = '' if root.by_id else team_name_key(root.ref)
        out.append(DeclaredRoot(KIND_TEAM, team_id, name_key, rest, f'teams/{team_id}/files', text))
    return tuple(out)


def resolve_scope(
    ctx: RequestContext,
    client_id: str,
    normalized: str,
    engine_root: 'Optional[str]' = None,
    fold_names: bool = False,
    drops_trailing_dots: bool = False,
) -> 'tuple[str, str, str]':
    """Authorize and resolve a normalized path to its physical scope root.

    THE enforcement point: called for every path of every operation, against
    the bound RequestContext. Returns ``(kind, scope_root, rest)`` — kind is
    whose tree resolved ('own'/'team'/'org'/'user'), returned so callers
    never re-parse a path this function already parsed.

    Who may resolve what (plan 2.5):
      - ``ctx.source == 'engine'`` (a node's ``self.files``): plain paths
        only, landing in the ``.node-storage`` or ``.tmp`` folder the door
        resolved (``engine_root``, ``node_storage_root``,
        ``node_tmp_root``); every root is rejected
        (the door consumed the one scope word a path may begin with), so
        an LLM-generated path never leaves that folder.
      - ``'internal'`` sysPermission (trusted subsystems: the run-log writer,
        the deploy commands): they hold ids, so they write ``=`` roots,
        resolved by id with no checks, system trees included. A team name or
        ``@org/`` means nothing to them and is refused.
      - sys.admin sessions: everything, system trees included; a team of
        their own org by name, any team, org or user by id. Every non-member
        or foreign crossing is audited.
      - ordinary sessions: the OWN tree (plain paths and ``@me/``) is
        unconditional — ownership is the authorization, no team or org grant
        consulted; ``@<team>/`` and ``=team/<tid>/`` as a member holding
        ``task.store``; ``@org/`` and ``=org/<oid>/`` in their own org with
        ``org.admin``; ``=user/<uid>/`` never. SYSTEM TREES ARE FULLY DENIED —
        logs/deployments are reachable only through their domain APIs
        (rrext_log / rrext_deploy), never the file API.

    Args:
        ctx: The request's identity.
        client_id: The account id plain paths anchor to.
        normalized: The path, through ``normalize_path``.
        engine_root: An engine context's ``.node-storage`` or ``.tmp`` folder.
        fold_names: The store answers names that differ only in letter case
            or Unicode form as one (``IStore.folds_names``): a system tree
            is then refused by every such spelling, and a Windows short name
            is refused.
        drops_trailing_dots: The store opens a name ending in a dot or a
            space as the name without them (``IStore.drops_trailing_dots``):
            such a name is then refused.

    Raises:
        PermissionError: Identity may not touch the addressed location (or
            the reference is unknown/foreign/ambiguous — uniform message).
        ValueError: The path is not in the root grammar, its root is no
            storage place, or a folder or file name or an id in it ends in
            a dot or a space on a store that drops them, or is a Windows
            short name on a store that folds names (a team name is a lookup
            name and is not read so).
    """
    # The root first: a team name is looked up, never opened, so only what follows it names folders
    root = parse_scope(normalized)
    rest = root.rest

    # A trailing dot or space, or a short name, opens another name on such a store, past every check below
    _refuse_windows_aliases(normalized, root, fold_names, drops_trailing_dots)

    own = root.kind in (KIND_NONE, KIND_ME)

    # -- Engine (a node's self.files): most restricted — plain paths under its folder
    # Every path is relative to the .node-storage or .tmp folder of the scope
    # the door resolved (chroot semantics, node_storage_root, node_tmp_root).
    # The root kinds are refused here whatever the door did before:
    # normalization already refused '..', so nothing a node writes resolves
    # outside that folder.
    if ctx.source == 'engine':
        if root.kind != KIND_NONE:
            folder = _node_folder(engine_root) if engine_root else NODE_STORAGE
            raise PermissionError(
                f'{format_root(root.kind, root.ref, root.by_id)}/ leaves {folder}: a node reaches only '
                f'the {NODE_STORAGE} and {TMP} folders of its scope (name a scope word at most, first, as "@team/x")'
            )
        if not engine_root:
            raise PermissionError(f'a node has no {NODE_STORAGE} folder to resolve {normalized!r} in')
        return ('own', engine_root, rest)

    account_info = ctx.account_info
    if account_info is None:
        raise PermissionError('Not authenticated')

    sys_perms = account_info.sysPermissions or []
    is_internal = 'internal' in sys_perms
    is_sys_admin = 'sys.admin' in sys_perms

    # -- Internal subsystems: mechanical, ids only, no checks ----------------
    # Deliberately BEFORE the system-tree gate below (intent, not
    # fall-through): the run-log writer and the domain APIs (rrext_log,
    # rrext_deploy) write .logs/.deployments through exactly this identity —
    # pinned by test_internal_identity_writes_logs.
    if is_internal:
        if own:
            return ('own', f'users/{client_id}/files', rest)
        if not root.by_id:
            raise PermissionError(_DENIED)  # internal has no name dictionary and no org context
        return (root.kind, f'{_PHYSICAL_ROOTS[root.kind]}/{root.ref}/files', rest)

    # -- System trees: sys.admin may do anything, everyone else nothing ------
    # (Checked before scope resolution so the denial is uniform and early.)
    # Compared as the store answers names: on a store that folds them, any
    # spelling of a system tree's name is that tree
    tree = _system_tree(rest, fold_names)
    if tree and not is_sys_admin:
        raise PermissionError(f'{tree}/ is system-owned (use its API)')

    # -- Own namespace: plain paths and @me/<rest> ---------------------------
    # Ownership IS the authorization: this branch resolves to the caller's
    # own users/<id>/files tree by construction, so an authenticated
    # identity needs no team- or org-carried permission. Personal storage
    # must survive every org/team context switch — routing it through the
    # active org's team grants denied users their own files whenever an
    # org switch landed them somewhere they hold no team membership.
    if own:
        return ('own', f'users/{client_id}/files', rest)

    # -- =user/<uid>: the support spelling — sys.admin only, always audited --
    if root.kind == KIND_USER:
        if not is_sys_admin:
            raise PermissionError(_DENIED)
        _audit_crossing(ctx, client_id, f'users/{root.ref}')
        return ('user', f'users/{root.ref}/files', rest)

    # -- @org and =org/<oid>: MY org with org.admin; another org for sys.admin
    if root.kind == KIND_ORG:
        org = account_info.organization if isinstance(account_info.organization, dict) else {}
        if root.by_id and root.ref != org.get('id'):
            if not is_sys_admin:
                raise PermissionError(_DENIED)
            _audit_crossing(ctx, client_id, f'orgs/{root.ref}')
            return ('org', f'orgs/{root.ref}/files', rest)
        if not org.get('id'):
            raise PermissionError(_DENIED)
        if 'org.admin' not in (org.get('permissions') or []) and not is_sys_admin:
            raise PermissionError(_DENIED)
        return ('org', f'orgs/{org["id"]}/files', rest)

    # -- @<team> and =team/<tid> ---------------------------------------------
    # (parse_scope let only none/me/user/org/team through, so this is a team.)
    if root.kind != KIND_TEAM:
        raise ValueError(f'Unknown storage root kind: {root.kind!r}')
    if root.by_id:
        if root.ref in _team_ids(account_info):
            team_id = root.ref
        elif is_sys_admin:
            # A team the caller is NOT a member of — a boundary crossing,
            # unlike the member resolution above (which crosses nothing).
            _audit_crossing(ctx, client_id, f'teams/{root.ref}')
            team_id = root.ref
        else:
            raise PermissionError(_DENIED)
    else:
        team_id = _resolve_team_name(account_info, root.ref)

    if is_sys_admin:
        return ('team', f'teams/{team_id}/files', rest)

    perms = resolve_task_permissions(account_info, team_id)
    if _DEFAULT_PERMISSION not in perms:
        raise PermissionError(_DENIED)
    return ('team', f'teams/{team_id}/files', rest)


def _sanitize_download_name(name: str) -> str:
    """
    Make a filename safe to embed in a ``Content-Disposition`` header value.

    Strips characters that could break out of the quoted ``filename="..."``
    token or inject header content (CR/LF, double quotes, backslashes, control
    chars) and falls back to a default if nothing usable remains.

    Args:
        name: The caller-supplied download filename.

    Returns:
        A sanitized, quote-safe ASCII-ish filename.
    """
    # Drop CR/LF (header injection), quotes/backslashes (quoting), and control chars.
    cleaned = ''.join(c for c in name if c >= ' ' and c not in '"\\\r\n').strip()
    return cleaned or 'download'


class FileHandleMode(Enum):
    """Mode for an open file handle."""

    READ = 'r'
    WRITE = 'w'


@dataclass
class FileHandle:
    """Tracks an open file handle and its backend-specific context."""

    handle_id: str = field(default_factory=lambda: str(uuid.uuid4()))
    path: str = ''
    mode: FileHandleMode = FileHandleMode.READ
    # The owning ctx.conn_id ('' = unowned) — scopes handles per connection
    # for ownership checks, the DoS cap, and disconnect cleanup.
    connection_id: str = ''
    context: Any = None
    bytes_written: int = 0
    closed: bool = False
    # Non-None once a write_chunk fails or is cancelled; prevents close_write or teardown from committing partial data.
    write_error: Optional[str] = None
    # One operation at a time on the handle: a chunk write, its close (a commit), its discard and a teardown
    # (Store._teardown_handle) never overlap, so a discard cannot strip a commit in flight nor a commit land a
    # discarded write; whichever comes second finds the handle as the first left it
    lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)


class FileStore:
    """
    General-purpose binary file system interface built on top of IStore.

    THE STORAGE SECURITY BOUNDARY: every path of every operation resolves —
    and is AUTHORIZED — in one place (``_full_path`` → ``resolve_scope``),
    against the ``RequestContext`` bound at construction — the SAME
    per-request identity the DAP handlers carry, so identity flows wire →
    handler → store unchanged. Plain paths scope to
    ``users/<client_id>/files/`` exactly as before; the ``@<team>/``, ``=team/<tid>/`` and
    ``@org/`` roots resolve to ``teams/<id>/files/`` /
    ``orgs/<id>/files/`` with the policy table deciding the required
    access rule per subtree (system trees are internal/sys.admin only).

    Instances are cheap per-consumer wrappers constructed via
    ``Store.file_store(ctx)`` — identity is NEVER cached across
    sessions (concurrent sessions of one user can carry different permission
    envelopes, e.g. PAT-scoped). The write-lock set and open-handle registry
    are SHARED on the owning Store so two instances addressing the same
    physical file still exclude each other; both are single-process guards
    only — cross-node consistency is the backend's whole-object atomicity.

    Handle-based operations (open_write/read, write_chunk/read_chunk, close)
    allow streaming large files without buffering everything in memory.
    Each handle is tagged with a connection_id so it can be cleaned up when
    the owning connection terminates.
    """

    def __init__(
        self,
        owner,
        client_id: str,
        ctx: RequestContext,
        root: 'Optional[str]' = None,
    ):
        """Bind this instance to its owning Store, account, and identity.

        Args:
            owner: The Store wrapper providing the IStore backend and the
                   SHARED write-lock/handle registries.
            client_id: Account id for plain-path scoping.
            ctx: REQUIRED per-request identity (the handler's ctx, or
                 RequestContext.internal()/engine() for server subsystems) —
                 omission is a TypeError, not a silently-unauthorized store.
            root: ENGINE contexts only, and required there — the
                  ``.node-storage`` or ``.tmp`` folder of the scope the
                  binding resolved (``node_storage_root``,
                  ``node_tmp_root``); every path a node's ``self.files``
                  speaks resolves relative to it (chroot semantics).
                  Validated by ``validate_storage_root``; forbidden for other
                  identities (their anchor is their own namespace).
        """
        # Step 1: the account id that anchors plain paths, one path-safe segment
        if not client_id:
            raise ValueError('client_id is required')
        if '/' in client_id or '\\' in client_id:
            raise ValueError('client_id must not contain path separators')
        if client_id in ('.', '..'):
            raise ValueError('client_id must not be "." or ".."')
        if not isinstance(ctx, RequestContext):
            raise TypeError('ctx must be a RequestContext')

        # Step 2: an engine context resolves inside its root and nowhere else,
        # so it cannot be built without one; no other identity takes one
        if root is not None:
            if ctx.source != 'engine':
                raise ValueError('storage root overrides exist for engine contexts only')
            root = validate_storage_root(root)
        elif ctx.source == 'engine':
            raise ValueError(f'an engine context needs its {NODE_STORAGE} root')

        # Step 3: the shared backend and registries, and this view's identity
        self._owner = owner
        self._store: IStore = owner._store
        self._client_id = client_id
        self._ctx = ctx
        self._root = root

    # Shared single-process guards live on the owning Store so every
    # FileStore instance — regardless of which user or identity constructed
    # it — coordinates on the same physical paths.
    @property
    def _handles(self) -> 'dict[str, FileHandle]':
        """The Store-wide open-handle registry."""
        return self._owner._shared_handles

    @property
    def _write_locks(self) -> 'set[str]':
        """The Store-wide set of physical paths open for writing."""
        return self._owner._shared_write_locks

    @property
    def _conditional_writes(self) -> 'dict[str, int]':
        """The Store-wide count of in-flight conditional writes per physical path."""
        return self._owner._shared_conditional_writes

    def _has_exclusive_conflict(self, full_path: str, *, deletes: bool = False) -> bool:
        """Whether an exclusive write, delete, or rename conflicts with an in-flight writer on ``full_path``."""
        if full_path in self._write_locks:
            return True
        if full_path not in self._conditional_writes:
            return False
        if not self._store.atomic_conditional_writes:
            return True
        return deletes and not self._store.atomic_conditional_delete

    # =========================================================================
    # Handle-Based Write Operations
    # =========================================================================

    async def open_write(self, path: str) -> str:
        """
        Open a file for writing. The handle is owned by the bound context's
        conn_id (cleanup on disconnect; ownership-checked on use).

        Args:
            path: Relative path within the account store.

        Returns:
            Handle ID string.

        Raises:
            PathInUseError: If the path is already open for writing.
            HandleLimitError: If the connection already holds ``MAX_HANDLES_PER_CONNECTION`` handles.
        """
        connection_id = self._ctx.conn_id
        full_path = self._full_path(path)
        if self._has_exclusive_conflict(full_path):
            raise PathInUseError(f'File already open for writing: {path}')
        if connection_id and self._count_handles_for(connection_id) >= MAX_HANDLES_PER_CONNECTION:
            raise HandleLimitError(f'Too many open handles for connection {connection_id}')

        # Acquire lock before awaiting to prevent races at suspension points
        self._write_locks.add(full_path)
        try:
            result = await self._store.open_write(full_path)
        except BaseException:
            # Catch BaseException so asyncio.CancelledError (BaseException
            # subclass since Python 3.8) still releases the lock on cancel.
            self._write_locks.discard(full_path)
            raise

        handle = FileHandle(
            path=full_path,
            mode=FileHandleMode.WRITE,
            connection_id=connection_id,
            context=result['context'],
        )
        self._handles[handle.handle_id] = handle
        return handle.handle_id

    async def write_chunk(self, handle_id: str, data: bytes) -> int:
        """
        Write data to an open write handle (ownership checked via the ctx).

        Args:
            handle_id: Handle returned by open_write.
            data: Bytes to append.

        Returns:
            Number of bytes written.
        """
        handle = self._get_handle(handle_id, FileHandleMode.WRITE)
        async with handle.lock:
            # Step 1: still open once it is this write's turn (a close, discard or teardown may have gone first)
            self._check_still_open(handle)
            if handle.write_error is not None:
                raise StorageError(f'Write handle already failed ({handle.write_error}); cannot write further chunks')

            # Step 2: the append, finished even if this caller is cancelled, so no close overtakes it
            try:
                written = await run_to_end(self._store.write_chunk(handle.path, handle.context, data))
            except BaseException as exc:
                handle.write_error = str(exc) or type(exc).__name__
                raise
            handle.bytes_written += written
            return written

    async def close_write(self, handle_id: str) -> None:
        """
        Close a write handle, committing the data.

        Under the handle's lock (``FileHandle.lock``): a discard or teardown
        that arrives during the commit waits for it and then finds the handle
        closed. The commit runs to its end even when this caller is cancelled
        (``run_to_end``), so the path's write lock is released only once the
        backend is done: no later writer of the path can be overtaken by it.

        Args:
            handle_id: Handle returned by open_write.

        Raises:
            StorageError: If the handle is unknown, already closed or discarded, a read handle or
                another connection's, or the commit fails.
        """
        handle = self._get_handle(handle_id, FileHandleMode.WRITE)
        async with handle.lock:
            self._check_still_open(handle)
            if handle.write_error is not None:
                try:
                    await run_to_end(self._store.discard_write(handle.path, handle.context))
                except StorageError as e:
                    raise StorageError(
                        f'Write failed earlier ({handle.write_error}); discard also failed (file untouched): {e}'
                    ) from e
                finally:
                    self._release_handle(handle)
                raise StorageError(f'Write failed earlier ({handle.write_error}); handle discarded without committing')
            try:
                await run_to_end(self._store.close_write(handle.path, handle.context))
            except StorageError as e:
                # Enrich the error with bytes-written so callers can assess damage
                raise StorageError(
                    f'Close failed after {handle.bytes_written} bytes; file state indeterminate: {e}'
                ) from e
            finally:
                self._release_handle(handle)

    async def discard_write(self, handle_id: str) -> None:
        """
        Close a write handle WITHOUT committing it: the file keeps the content it had before the open.

        For a writer whose source failed partway: what it wrote so far never
        reaches the file (``IStore.discard_write``). The handle is checked as
        ``close_write`` checks it (a write handle, of this context's
        connection), and is released, with its write lock, whatever the
        backend answers. Under the handle's lock, as ``close_write``: a
        discard that arrives during a commit waits for it and is then refused
        (the handle is closed), and the discard runs to its end even when this
        caller is cancelled.

        Args:
            handle_id: Handle returned by open_write.

        Raises:
            StorageError: If the handle is unknown, already closed or discarded, a read handle or
                another connection's, or the backend cannot clean up (the file is untouched either way).
        """
        handle = self._get_handle(handle_id, FileHandleMode.WRITE)
        async with handle.lock:
            self._check_still_open(handle)
            try:
                await run_to_end(self._store.discard_write(handle.path, handle.context))
            finally:
                self._release_handle(handle)

    # =========================================================================
    # Handle-Based Read Operations
    # =========================================================================

    async def open_read(self, path: str) -> dict:
        """
        Open a file for reading. The handle is owned by the bound context's
        conn_id (cleanup on disconnect; ownership-checked on use).

        Args:
            path: Relative path within the account store.

        Returns:
            Dict with 'handle' (str) and 'size' (int).

        Raises:
            HandleLimitError: If the connection already holds ``MAX_HANDLES_PER_CONNECTION`` handles.
        """
        connection_id = self._ctx.conn_id
        full_path = self._full_path(path)
        if connection_id and self._count_handles_for(connection_id) >= MAX_HANDLES_PER_CONNECTION:
            raise HandleLimitError(f'Too many open handles for connection {connection_id}')
        result = await self._store.open_read(full_path)
        handle = FileHandle(
            path=full_path,
            mode=FileHandleMode.READ,
            connection_id=connection_id,
            context=result['context'],
        )
        self._handles[handle.handle_id] = handle
        return {'handle': handle.handle_id, 'size': result['size']}

    async def read_chunk(self, handle_id: str, offset: int, length: int = MAX_CHUNK_SIZE) -> bytes:
        """
        Read data from an open read handle.

        Args:
            handle_id: Handle returned by open_read.
            offset: Byte offset to read from.
            length: Max bytes to read (default 4 MB, capped at MAX_CHUNK_SIZE).

        Returns:
            Bytes read. Empty bytes indicates EOF.
        """
        if offset < 0:
            raise StorageError(f'Offset must be non-negative, got {offset}')
        if length <= 0:
            raise StorageError(f'Read length must be positive, got {length}')
        length = min(length, MAX_CHUNK_SIZE)
        handle = self._get_handle(handle_id, FileHandleMode.READ)
        return await self._store.read_chunk(handle.path, handle.context, offset, length)

    async def close_read(self, handle_id: str) -> None:
        """Close a read handle."""
        handle = self._get_handle(handle_id, FileHandleMode.READ)
        try:
            await self._store.close_read(handle.path, handle.context)
        finally:
            self._release_handle(handle)

    # =========================================================================
    # Connection Cleanup
    # =========================================================================

    async def close_all_handles(self) -> None:
        """
        Force-close all handles owned by this instance's connection, committing each open write.

        Store.close_all_handles(conn_id) is the disconnect-time cleanup that
        covers every instance (and discards a client's open writes); this is
        the per-view convenience.
        """
        conn_id = self._ctx.conn_id
        handles_to_close = [h for h in self._handles.values() if h.connection_id == conn_id]
        for handle in handles_to_close:
            await self._force_close_handle(handle.handle_id)

    # =========================================================================
    # Convenience Methods (fire-and-forget, use handles internally)
    # =========================================================================

    async def read(self, path: str, max_size: int = MAX_READ_SIZE) -> bytes:
        """
        Read file contents as raw bytes.

        This convenience method materializes the entire file in memory.
        For files larger than ``max_size`` use the streaming handle API
        (``open_read`` + ``read_chunk`` + ``close_read``).

        Args:
            path: Relative path within the account store.
            max_size: Maximum file size in bytes (default 100 MB). Files
                exceeding this are rejected to prevent OOM.

        Returns:
            Raw bytes of the file.

        Raises:
            StorageError: If the file does not exist, exceeds max_size, or
                read fails.
        """
        info = await self.open_read(path)
        # Fail fast if the backend reports a size larger than the cap
        if info.get('size', 0) > max_size:
            await self.close_read(info['handle'])
            raise StorageError(
                f'File exceeds max_size ({info["size"]} > {max_size}); use the streaming handle API for large files'
            )
        try:
            chunks = []
            offset = 0
            while True:
                chunk = await self.read_chunk(info['handle'], offset)
                if not chunk:
                    break
                chunks.append(chunk)
                offset += len(chunk)
            return b''.join(chunks)
        finally:
            await self.close_read(info['handle'])

    async def write(self, path: str, data: bytes) -> None:
        """
        Write raw bytes to a file.

        A write that fails before its commit saves none of it: the file keeps
        the content it had (a new file is not created). A commit that fails
        does not tell which content the file holds (its error reads "file
        state indeterminate"): the content it had (no file, for a new one) or
        the whole new content. An S3 or Azure commit can be carried out with
        its answer lost on the way back, and the filesystem store reports a
        failure when it cannot remove its temporary file after a completed
        in-place copy (below). Nothing reads the file back after a failed
        commit: read it to know which content it holds.

        On Windows the file can also be left short: when another handle holds
        the file open past the retry window, the filesystem store commits by
        copying the new content into the file in place, and a failure partway
        through that copy leaves the file short. The whole new content is then
        kept in a temporary file beside it, whose path the error names.

        Args:
            path: Relative path within the account store.
            data: Raw bytes to write.

        Raises:
            StorageError: If write fails.
        """
        handle_id = await self.open_write(path)
        try:
            await self.write_chunk(handle_id, data)
            await self.close_write(handle_id)
        except Exception:
            # Drop the handle unsaved: committing it would replace the file with the part written before the failure
            await self._force_close_handle(handle_id, discard=True)
            raise

    async def put_bytes(self, path: str, data: bytes) -> int:
        """
        Write bytes to a file in ONE operation.

        The bytes twin of :meth:`put_json`, for the same reason: the handle
        API that :meth:`write` uses spreads the write over several backend
        calls, and a write CANCELLED there (a bounded stop) leaves its handle
        open, holding the path's write lock, until its connection's cleanup
        discards it. One request, one backend write (``IStore.write_object``):
        it lands whole or not at all. A cancel does not stop a request already sent: it may land after
        the caller gave up (the filesystem store's write runs to its end in
        a worker thread). Its callers write one path one at a time under the
        caller's own lock (the run log's writer), so an older write landing
        after a newer one does not arise there.

        Args:
            path: Relative path within the account store.
            data: The file's whole content.

        Returns:
            Number of bytes written.

        Raises:
            PathInUseError: If the file is already open for writing.
            StorageError: If the write fails.
        """
        full_path = self._full_path(path)
        if self._has_exclusive_conflict(full_path):
            raise PathInUseError(f'File already open for writing: {path}')
        self._write_locks.add(full_path)
        try:
            # The bytes as given, so what read() returns through the handle
            # API is exactly them, on every backend (IStore.write_object)
            await self._store.write_object(full_path, data)
        finally:
            self._write_locks.discard(full_path)
        return len(data)

    async def put_json(self, path: str, value: Any, *, if_version: Any = UNCONDITIONAL) -> int:
        """
        Write a JSON value to a file in ONE operation; optionally only while the file is at a version.

        :meth:`put_json_with_version` with the new version left out: see it
        for ``if_version``. Left out, the write is exactly what it always was.

        Returns:
            Number of bytes written.
        """
        written, _version = await self.put_json_with_version(path, value, if_version=if_version)
        return written

    async def put_json_with_version(
        self, path: str, value: Any, *, if_version: Any = UNCONDITIONAL
    ) -> 'tuple[int, Optional[str]]':
        """
        Write a JSON value to a file in ONE operation, and say the version it now has.

        The handle API (open_write / write_chunk / close_write) spreads a
        write across several round trips, and only its close_write saves it:
        a handle that never reaches close_write is discarded by disconnect
        cleanup, and the file keeps its old content.

        This takes one request, one backend write, with no open handle in
        between. A request that never arrives leaves the file exactly as it
        was.

        Deliberately NOT a temp-file-then-rename: object stores have no
        rename (a move is copy + delete — more round trips, no atomicity,
        and stray objects), while their PUT already replaces an object
        atomically. The single write is both the simplest and the most
        atomic thing every backend can offer.

        ``if_version`` makes the write conditional, decided by the backend's
        own atomic primitive, so a writer that lands between a caller's read
        and its write is refused rather than overwritten:

        - left out (:data:`UNCONDITIONAL`): replace whatever is there, as this
          method always has;
        - a version string (as :meth:`get_json_with_version` answered it):
          only while the file is still at that version
          (``IStore.write_object_if_version``); an absent file is a mismatch;
        - None: only while no file is at the path
          (``IStore.write_bytes_if_absent``).

        A version is an opaque string (an object store's ETag, a filesystem
        modification time): compare it for equality only, never parse it.

        Args:
            path: Relative path within the account store.
            value: Any JSON-serialisable value.
            if_version: The condition, as above.

        Returns:
            The number of bytes written, and the file's new version: the
            backend's answer for a conditional write; for a create (None), the
            version a read-back finds when it holds exactly these bytes (None
            when another writer replaced them already, or the read-back
            failed: the caller then holds no version and reads before its next
            conditional write); None for an unconditional write, whose backend
            write answers no version and a read-back could pair these bytes
            with another writer's version.

        Raises:
            VersionMismatchError: The condition did not hold (the file is at
                another version, absent when a version was given, or present
                when None was); nothing was written. It names ``path`` and no
                version. It holds even when the file already holds exactly
                these bytes: a create is a create-once claim, and a version
                is the caller's view, not the content's.
            PathInUseError: The path is open for writing here (a handle, or
                an unconditional write in flight); nothing was written.
            StorageError: If the value is not serialisable, exceeds
                MAX_CHUNK_SIZE, or the write fails.
        """
        # 1. The document's bytes, refused before any write when the value cannot be stored whole
        payload = self._json_payload(path, value)

        # 2. Authorized and resolved before anything reads or writes the backend: a path the
        #    caller may not write is refused here, the same whatever is stored there
        #
        # Go through the raw store operation, not self.write(): the handle
        # API spreads the write over several backend calls with a handle
        # open between them, and the conditional writes need one backend
        # call. Unconditional writes hold the exclusive write lock. Conditional
        # writes refuse an exclusive write lock, let concurrent conditional
        # writes serialize at the backend so losers get VersionMismatchError,
        # and register in _conditional_writes on every backend: the filesystem's
        # unconditional writers and S3's non-atomic delete wait on them, and a
        # rename without overwrite refuses a destination a create may be landing on.
        full_path = self._full_path(path)
        if if_version is UNCONDITIONAL:
            if self._has_exclusive_conflict(full_path):
                raise PathInUseError(f'File already open for writing: {path}')
            self._write_locks.add(full_path)
            try:
                # 3. One backend write. write_object stores the payload's bytes as given, which
                #    get_json reads back through the handle API; write_bytes may not (on Azure it re-encodes them as
                #    UTF-8 text, R447). The payload is ASCII today (json.dumps escapes the rest), so this keeps it right
                #    whatever the document holds
                await self._store.write_object(full_path, payload)
                return len(payload), None
            finally:
                self._write_locks.discard(full_path)
        if if_version is not None and (not isinstance(if_version, str) or not if_version):
            raise StorageError(f'A JSON write condition is a version string or None, not {if_version!r}: {path}')
        if full_path in self._write_locks:
            raise PathInUseError(f'File already open for writing: {path}')
        self._conditional_writes[full_path] = self._conditional_writes.get(full_path, 0) + 1
        try:
            if if_version is None:
                # A refusal is final here: the create is a create-once claim, so of two callers with the same bytes
                # exactly one succeeds (a backend that retries its own request settles that itself, S3's)
                if not await self._store.write_bytes_if_absent(full_path, payload):
                    raise VersionMismatchError(path)
                return len(payload), await self._version_of(full_path, payload)
            try:
                version = await self._store.write_object_if_version(full_path, payload, if_version)
            except VersionMismatchError:
                # The backend's error names the physical path and the stored version: the caller gets neither
                raise VersionMismatchError(path) from None
            return len(payload), version or None
        finally:
            remaining = self._conditional_writes.get(full_path, 0) - 1
            if remaining > 0:
                self._conditional_writes[full_path] = remaining
            else:
                self._conditional_writes.pop(full_path, None)

    async def _version_of(self, full_path: str, payload: bytes) -> Optional[str]:
        """
        The version of the file this call just created, when a read-back shows it still holds exactly ``payload``.

        ``write_bytes_if_absent`` answers no version. A read-back holding these
        very bytes names a version under which the file holds them: a later
        write conditioned on it can only replace these bytes. Anything else
        (another writer replaced them already, or the read failed) is None.
        Only ever after a create that succeeded, never to turn a refusal into
        a success. The create has landed, so a failed read-back is no failure
        of the call: any ordinary exception (a store error, or a transport
        error a backend raises as it is, S3's ConnectionError or TimeoutError
        once its retries run out) gives None. A cancellation, and any other
        exit that is no ``Exception``, goes on.
        """
        try:
            content, version = await self._store.read_file_with_metadata(full_path)
        except Exception:
            return None
        # The payload is ASCII (_json_payload), so every backend's text decoding of it is the payload itself
        return version if version and content == payload.decode('ascii') else None

    async def create_json(self, path: str, value: Any) -> bool:
        """
        Create a JSON document only when no file is at ``path``, atomically.

        Of any number of concurrent calls for one path, from any number of
        servers sharing the backend, exactly one creates the document and the
        others leave it as it is: the backend's own create-if-absent primitive
        decides (``IStore.write_bytes_if_absent``), so a value proposed by
        several callers at once settles on one. A reader sees no document or
        the whole of it. A caller that needs the stored value reads it back
        after a False.

        Args:
            path: Relative path within the account store.
            value: Any JSON-serialisable value.

        Returns:
            True when this call created the document; False when a file was already there.

        Raises:
            PathInUseError: The path is open for writing here; nothing was written.
            StorageError: If the value is not serialisable, exceeds
                MAX_CHUNK_SIZE, or the write fails.
        """
        # 1. The document, bounded as put_json's is
        payload = self._json_payload(path, value)

        # 2. The single-process write lock, as put_json holds it, then the backend's atomic create
        full_path = self._full_path(path)
        if self._has_exclusive_conflict(full_path):
            raise PathInUseError(f'File already open for writing: {path}')
        self._write_locks.add(full_path)
        try:
            return await self._store.write_bytes_if_absent(full_path, payload)
        finally:
            self._write_locks.discard(full_path)

    @staticmethod
    def _json_payload(path: str, value: Any) -> bytes:
        """
        The bytes a JSON document is stored as, bounded so one channel message carries it whole.

        Raises:
            StorageError: If the value is not serialisable or exceeds MAX_CHUNK_SIZE.
        """
        try:
            # allow_nan=False: NaN/Infinity would serialize to text the
            # browser's JSON.parse rejects, making the file unreadable.
            payload = json.dumps(value, indent=2, allow_nan=False).encode('utf-8')
        except (TypeError, ValueError) as exc:
            raise StorageError(f'Value is not JSON-serialisable for {path}: {exc}') from exc

        # One message carries the whole document, so it is bounded by the
        # same chunk ceiling a single fs_write is.
        if len(payload) > MAX_CHUNK_SIZE:
            raise StorageError(f'JSON payload for {path} exceeds {MAX_CHUNK_SIZE} bytes; use the streaming handle API')
        return payload

    async def get_json(self, path: str) -> Any:
        """
        Read a file and parse it as JSON — the counterpart to ``put_json``,
        in one operation rather than open / read / close.

        Args:
            path: Relative path within the account store.

        Returns:
            The parsed value.

        Raises:
            StorageError: If the file is missing, unreadable, or not valid
                JSON.
        """
        raw = await self.read(path)
        try:
            return json.loads(raw.decode('utf-8'))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise StorageError(f'File is not valid JSON: {path}: {exc}') from exc

    async def get_json_with_version(self, path: str) -> 'tuple[Any, str]':
        """
        Read and parse a JSON file together with the version of exactly what was read.

        The content and its version come from ONE backend read
        (``IStore.read_file_with_metadata``), so the version names the bytes
        parsed: a write conditioned on it (:meth:`put_json_with_version`)
        succeeds only while the file is still what this call returned.

        A version is an opaque string (an object store's ETag, a filesystem
        modification time): compare it for equality only, never parse it.

        Args:
            path: Relative path within the account store.

        Returns:
            The parsed value and its version.

        Raises:
            PermissionError: The caller may not read ``path`` (raised before
                the backend is asked anything, so it says nothing about what
                is stored there).
            StorageNotFoundError: No file is at ``path`` (``File not found: <path>``,
                naming the path as the caller sent it).
            StorageError: If the file exceeds MAX_READ_SIZE (the cap
                :meth:`read` applies), is unreadable, or is not valid JSON.
        """
        # 1. Authorized and resolved before the backend is read: a refusal is the same whatever is stored there
        full_path = self._full_path(path)

        # 2. Bounded as read() is, before anything is read whole; then the content and its version, from one read
        try:
            size = (await self._store.get_file_info(full_path))['size']
            if size > MAX_READ_SIZE:
                raise StorageError(f'File exceeds {MAX_READ_SIZE} bytes; use the streaming handle API: {path}')
            content, version = await self._store.read_file_with_metadata(full_path)
        except StorageNotFoundError:
            # The backend's message names the physical path: the caller's own spelling instead
            raise StorageNotFoundError(f'File not found: {path}') from None
        try:
            return json.loads(content), version
        except json.JSONDecodeError as exc:
            raise StorageError(f'File is not valid JSON: {path}: {exc}') from exc

    async def delete(self, path: str, *, if_version: Optional[str] = None) -> None:
        """
        Delete a file; optionally only while it is at a version.

        Args:
            path: Relative path within the account store.
            if_version: When given, the file is deleted only while it is at
                this version (as :meth:`get_json_with_version` answered it),
                checked by the backend (``IStore.delete_file``; on S3 a check
                followed by the delete, not one atomic request). A version is
                an opaque string: compare it for equality only.

        Raises:
            VersionMismatchError: ``if_version`` was given and the file is at
                another version or is gone: this request deleted nothing. A
                file that is absent is not at the version the caller read,
                whichever backend reports it. It names ``path`` and no version.
            StorageError: If file does not exist (an unconditional delete), delete fails, or file is open for writing.
        """
        full_path, kind, rest = self._resolve(path)
        # Root guard: deleting a root — the caller's own account root
        # included — is never meaningful; reject uniformly like rmdir/rename.
        if not rest:
            raise StorageError('Cannot delete a scope root')
        if full_path in self._write_locks:
            raise StorageError(f'Cannot delete file while it is open for writing: {path}')
        if if_version is None:
            await self._store.delete_file(full_path)
            return
        need_lock = not self._store.atomic_conditional_delete
        # A backend whose delete is atomic against conditional writes only (the filesystem: the compare and the
        # unlink hold the file lock the unconditional writers skip) counts the delete as a conditional write
        # while it runs, as put_json_with_version does, so an unconditional writer cannot replace the file
        # between the compare and the unlink
        track_conditional = not need_lock and not self._store.atomic_conditional_writes
        if need_lock:
            if full_path in self._conditional_writes:
                raise StorageError(f'Cannot delete file while it is open for writing: {path}')
            self._write_locks.add(full_path)
        elif track_conditional:
            self._conditional_writes[full_path] = self._conditional_writes.get(full_path, 0) + 1
        try:
            await self._store.delete_file(full_path, expected_version=if_version)
        except (VersionMismatchError, StorageNotFoundError):
            # A file gone is not at the version read (the memory and filesystem backends report it as not found
            # before they compare). The backend's error names the physical path and the stored version: the
            # caller gets neither
            raise VersionMismatchError(path) from None
        finally:
            if need_lock:
                self._write_locks.discard(full_path)
            elif track_conditional:
                remaining = self._conditional_writes.get(full_path, 0) - 1
                if remaining > 0:
                    self._conditional_writes[full_path] = remaining
                else:
                    self._conditional_writes.pop(full_path, None)

    async def list_dir(self, path: str = '', *, with_info: bool = True) -> dict:
        """
        List immediate children of a directory.

        Args:
            path: Relative directory path (default: account root).
            with_info: False lists names and types only, without the one
                stat per file that ``size`` and ``modified`` cost (a caller
                that matches names in a directory of many files).

        Returns:
            Dict with keys: entries (list of {name, type, size?, modified?}), count.
            File entries include size (bytes) and modified (epoch timestamp)
            unless ``with_info`` is False.
        """
        prefix = self._full_path(path)
        if not prefix.endswith('/'):
            prefix += '/'

        # Only the keys under the directory itself: the S3 and Azure backends
        # list by a prefix normpath stripped of its '/', so 'kb/' would also
        # return 'kbx/...' (rmdir filters the same way)
        all_files = [f for f in await self._store.list_files(prefix) if f.startswith(prefix)]

        # Track entries; for files, keep the full path for mtime lookup
        entries_map: dict[str, dict] = {}
        for file_path in all_files:
            relative = file_path[len(prefix) :]
            if not relative:
                continue

            parts = relative.split('/')
            name = parts[0]

            if name == DIR_MARKER:
                continue

            if len(parts) == 1:
                if name not in entries_map:
                    entries_map[name] = {'type': 'file', 'full_path': file_path}
            else:
                entries_map[name] = {'type': 'dir'}

        entries = []
        for name in sorted(entries_map):
            meta = entries_map[name]
            entry: dict = {'name': name, 'type': meta['type']}
            if meta['type'] == 'file' and with_info:
                try:
                    file_info = await self._store.get_file_info(meta['full_path'])
                    entry['size'] = file_info['size']
                    entry['modified'] = file_info['modified']
                except StorageError:
                    pass
            entries.append(entry)

        return {'entries': entries, 'count': len(entries)}

    async def mkdir(self, path: str) -> None:
        """
        Create a directory.

        Writes a zero-length .dirmarker sentinel file for object store
        compatibility.

        Args:
            path: Relative directory path.
        """
        marker_path = self._full_path(path.rstrip('/') + '/' + DIR_MARKER)
        await self._store.write_bytes(marker_path, b'')

    async def rmdir(self, path: str, recursive: bool = False) -> None:
        """
        Remove a directory.

        Args:
            path: Relative directory path. Must be non-empty — an empty/root
                path is rejected to prevent accidental account wipes.
            recursive: If True, delete all contents recursively (default: False).

        Raises:
            StorageError: If the directory is not empty and recursive is False,
                any file under the prefix is currently open, or one or more
                backend deletes fail (partial-failure errors are aggregated).
        """
        # Reject empty/root paths up front: _full_path('') resolves to the
        # account root, and list_files on that prefix would enumerate every
        # file owned by the account — a single bad caller could wipe the store.
        validated = self._validate_path(path)
        if not validated:
            raise StorageError('rmdir requires a non-empty path')

        # Scope-root guard: NO root — '@<team>', '=team/<tid>', '@org', or the
        # caller's own account root — may be the rmdir target; each would
        # wipe a whole file area. Universal (not kind-conditional) like the
        # delete/rename guards, so it holds even if a future normalization
        # change lets an own-root spelling slip past the empty-path check.
        _full, kind, rest = self._resolve(validated)
        if not rest:
            raise StorageError('rmdir cannot target a scope root')

        full_prefix = self._full_path(validated.rstrip('/') + '/')

        # Refuse if any open handle or write-lock lives under this prefix;
        # otherwise the writer's next write_chunk/close would reference a
        # deleted backend path with undefined behavior.
        self._assert_no_active_handles_under(full_prefix)

        # Only the keys under the directory itself: the S3 and Azure backends
        # build the listing prefix with normpath, which drops the trailing '/',
        # so 'kb/' would also list 'kbx/...' and the loop below would delete it
        # (and _full_path normalizes the separator away too, so it is restored)
        directory = full_prefix.rstrip('/') + '/'
        # Every stored file, the store's own temporaries included: one a crash
        # left must go with the folder, not keep it alive
        all_files = [f for f in await self._store.list_stored_files(full_prefix) if f.startswith(directory)]

        # Ignore the dirmarker sentinel when checking emptiness
        non_marker = [f for f in all_files if not f.endswith('/' + DIR_MARKER)]

        if not recursive and non_marker:
            raise StorageError(f'Directory not empty: {path}')

        # Collect per-file failures so a partial rmdir is visible to callers
        # rather than silently reported as success.
        errors: list[str] = []
        for f in all_files:
            try:
                await self._store.delete_file(f)
            except StorageError as e:
                errors.append(f'{f}: {e}')
        if errors:
            raise StorageError(f'rmdir partial failure ({len(errors)} file(s)): {"; ".join(errors)}')

    async def rename(self, old_path: str, new_path: str, overwrite: bool = False) -> None:
        """
        Rename a file or directory.

        Files and directories alike ride the backend's native move primitive
        (server-side on object stores — no bytes pass through this process);
        a directory moves as one native move per file under its prefix.

        A directory rename is therefore NOT atomic: with no atomic backend
        primitive to ride, a mid-loop backend failure leaves the tree split
        between both paths. That case is reported, never swallowed — every
        file is attempted and the survivors are named in the raised error
        (the same partial-failure contract ``rmdir`` carries).

        Args:
            old_path: Current relative path within the account store.
            new_path: New relative path within the account store.
            overwrite: When False (default) the call fails if the destination
                already exists. Pass True to replace the destination.

        Raises:
            StorageError: If old_path does not exist, is open for reading or
                writing, the destination already exists without ``overwrite``,
                or the operation fails — including a partial directory rename,
                whose message lists the files left under ``old_path``.
        """
        old_full, old_kind, old_rest = self._resolve(old_path)
        new_full, new_kind, new_rest = self._resolve(new_path)
        # Root guard: NO root — the caller's own account root included — may
        # be source or destination. An empty old_rest would make dir_prefix
        # the whole account/scope tree and the copy loop below a whole-store
        # move (mirror of the rmdir root protection).
        if not old_rest or not new_rest:
            raise StorageError('rename cannot target a scope root')

        # Listing a prefix also returns the file at that path; counting it would send every
        # plain file down the directory branch. Same test stat() uses.
        dir_prefix = old_full.rstrip('/') + '/'
        # Every stored file, the store's own temporaries included: one a crash
        # left moves with the folder instead of keeping the old one alive
        listed = await self._store.list_stored_files(dir_prefix)
        all_files = [f for f in listed if f != old_full and f.startswith(dir_prefix)]

        # stat()'s 'both': neither branch covers it, and the directory one would move the
        # children and leave the file, reporting success.
        if all_files and old_full in listed:
            raise StorageError(f'Cannot rename {old_path!r}: it is both a file and a directory')

        if all_files:
            # Directory rename: refuse if any source file is open, then check
            # destination collision before starting the copy loop.
            self._assert_no_active_handles_under(dir_prefix)
            new_dir_prefix = new_full.rstrip('/') + '/'
            self._assert_no_active_handles_under(new_dir_prefix)
            if not overwrite:
                existing = await self._store.list_files(new_dir_prefix)
                if existing:
                    raise StorageError(f'Destination already exists: {new_path}')
            # No backend offers an atomic directory move, and rolling completed
            # moves back is itself fallible — a failed reverse move would only
            # scatter the tree further. Take rmdir's contract instead: attempt
            # EVERY file, then name the ones that stayed behind, so a directory
            # split across both paths is visible to the caller rather than
            # hidden behind whichever file failed first.
            errors: list[str] = []
            for file_path in all_files:
                relative_to_old = file_path[len(dir_prefix) :]
                new_file_path = new_dir_prefix + relative_to_old
                # Native move per file — no whole-file buffering in this
                # process, and each destination is untouched until its new
                # content is in place (same guarantee as the file branch).
                try:
                    await self._store.move_file(file_path, new_file_path)
                except StorageError as e:
                    errors.append(f'{file_path}: {e}')
            if errors:
                raise StorageError(
                    f'rename partial failure ({len(errors)} of {len(all_files)} file(s) still under {old_path}): '
                    f'{"; ".join(errors)}'
                )
        else:
            # File rename: check both source and destination locks, then
            # check destination existence unless overwrite was requested.
            if self._has_exclusive_conflict(old_full, deletes=True):
                raise StorageError(f'Cannot rename file while it is open for writing: {old_path}')
            if self._has_exclusive_conflict(new_full):
                raise StorageError(f'Cannot rename onto file that is open for writing: {new_path}')
            # A conditional write in flight may be creating the destination: the existence check below could pass
            # before it lands and the move then replace it, so a rename that must not overwrite refuses it
            if not overwrite and new_full in self._conditional_writes:
                raise StorageError(f'Cannot rename onto file that is open for writing: {new_path}')
            locked_paths = (old_full,) if old_full == new_full else (old_full, new_full)
            for locked in locked_paths:
                self._write_locks.add(locked)
            try:
                if not overwrite:
                    dest_exists = False
                    try:
                        info = await self._store.get_file_info(new_full)
                        dest_exists = bool(info)
                    except StorageError:
                        # get_file_info raises when the key does not exist — good,
                        # destination is clear and rename can proceed.
                        pass
                    if dest_exists:
                        raise StorageError(f'Destination already exists: {new_path}')
                # Native move — the destination is untouched until the new content is in place.
                await self._store.move_file(old_full, new_full)
            finally:
                for locked in locked_paths:
                    self._write_locks.discard(locked)

    async def stat(self, path: str) -> dict:
        """
        Get file or directory metadata.

        Args:
            path: Relative path within the account store.

        Returns:
            Dict with keys: exists, type (``'file'``, ``'dir'``, or ``'both'``
            when a file and a same-named directory co-exist on an object store),
            size (bytes, files only), modified (epoch timestamp, files only).
        """
        full_path = self._full_path(path)

        # Check for directory children under path/
        dir_prefix = full_path.rstrip('/') + '/'
        files = await self._store.list_files(dir_prefix)
        is_dir = any(f != full_path and f.startswith(dir_prefix) for f in files)

        # Check for a file at the exact path
        file_info = None
        try:
            file_info = await self._store.get_file_info(full_path)
        except StorageError:
            pass

        # On object stores both a key "foo" and keys "foo/*" can co-exist;
        # surface that rather than silently shadowing the file.
        if is_dir and file_info:
            return {'exists': True, 'type': 'both', 'size': file_info['size'], 'modified': file_info['modified']}
        if is_dir:
            return {'exists': True, 'type': 'dir'}
        if file_info:
            return {'exists': True, 'type': 'file', 'size': file_info['size'], 'modified': file_info['modified']}

        return {'exists': False}

    # =========================================================================
    # Private Methods
    # =========================================================================

    def _get_handle(self, handle_id: str, expected_mode: FileHandleMode) -> FileHandle:
        """Look up a handle and validate its state and ownership (via ctx)."""
        handle = self._handles.get(handle_id)
        if handle is None:
            raise StorageError(f'Invalid handle: {handle_id}')
        if handle.closed:
            raise StorageError(f'Handle already closed: {handle_id}')
        if handle.mode != expected_mode:
            raise StorageError(f'Wrong handle mode: expected {expected_mode.value}, got {handle.mode.value}')
        # STRICT ownership: the registry is Store-wide (every identity in the
        # process), so a lenient empty-conn_id bypass would let any default
        # RequestContext reach another connection's live handle. Fail closed —
        # only the exact owning conn_id (including '' == '' for unowned
        # test contexts) may touch a handle.
        if handle.connection_id != self._ctx.conn_id:
            raise StorageError('Handle belongs to another connection')
        return handle

    @staticmethod
    def _check_still_open(handle: FileHandle) -> None:
        """
        Refuse an operation that waited for the handle's lock while another one closed or discarded the handle.

        Raises:
            StorageError: The handle was closed meanwhile (the words ``_get_handle`` uses).
        """
        if handle.closed:
            raise StorageError(f'Handle already closed: {handle.handle_id}')

    def _release_handle(self, handle: FileHandle) -> None:
        """Remove a handle from the registry and release any write lock."""
        handle.closed = True
        self._handles.pop(handle.handle_id, None)
        if handle.mode == FileHandleMode.WRITE:
            self._write_locks.discard(handle.path)

    def _count_handles_for(self, connection_id: str) -> int:
        """Count currently-open handles owned by ``connection_id`` (for the DoS cap)."""
        return sum(1 for h in self._handles.values() if h.connection_id == connection_id)

    def _assert_no_active_handles_under(self, prefix: str) -> None:
        """
        Refuse mutating operations (rmdir, rename) when any file under ``prefix``
        is currently held by a write lock or an open handle.

        Keeps the operation consistent with open writers/readers: otherwise a
        rmdir/rename would pull the rug out from under an in-flight handle,
        leading to undefined backend behavior.
        """
        root = prefix.rstrip('/')
        for locked in self._write_locks:
            if locked == root or locked.startswith(prefix):
                raise StorageError(f'Cannot modify: file open for writing under {prefix}')
        for locked in self._conditional_writes:
            if locked == root or locked.startswith(prefix):
                raise StorageError(f'Cannot modify: file open for writing under {prefix}')
        for handle in self._handles.values():
            if handle.path == root or handle.path.startswith(prefix):
                raise StorageError(f'Cannot modify: handle open under {prefix}')

    async def _force_close_handle(self, handle_id: str, *, discard: bool = False) -> None:
        """Force-close a handle. Best-effort.

        Delegates to the owning Store's single per-handle teardown sequence
        (shared with disconnect-time Store.close_all_handles).

        Args:
            handle_id: The handle to close (unknown or already closed: nothing happens).
            discard: True drops a write handle's data uncommitted (the file keeps
                its old content); False commits it. A read handle closes the same either way.
        """
        await self._owner._teardown_handle(self._handles.get(handle_id), discard=discard)

    @staticmethod
    def _validate_path(path: str) -> str:
        """Validate and normalize a user-provided path (module normalize_path)."""
        return normalize_path(path)

    async def get_url(self, path: str, expires_in: int = 3600, download_name: Optional[str] = None) -> str:
        """
        Get a direct HTTP URL for accessing the file.

        Cloud backends (S3, Azure) return a presigned/SAS URL directly.
        The local filesystem backend generates a JWT-signed URL pointing at
        the server's ``/task/fetch`` endpoint.

        Args:
            path: Relative path within the account store.
            expires_in: URL validity in seconds (default 1 hour, max 1 hour).
            download_name: If provided, the URL forces a browser download with
                this filename via ``Content-Disposition: attachment``. This is
                the only way to control the download filename for cross-origin
                cloud URLs, where the ``<a download>`` attribute is ignored.
                When ``None`` (default) the URL is served inline, so media
                viewers can stream it.

        Returns:
            A direct HTTP(S) URL to the file.

        Raises:
            ValueError: If ``expires_in`` is not a positive integer.
            RuntimeError: If the backend requires a locally-signed URL and
                ``RR_BASE_URL`` is not configured or no signing key is set
                (see ``fetch_signing_key``).
        """
        import os

        if isinstance(expires_in, bool) or not isinstance(expires_in, int) or expires_in <= 0:
            raise ValueError('expires_in must be a positive integer')
        expires_in = min(expires_in, MAX_URL_EXPIRES_IN)

        # Build the Content-Disposition header the backend should bake into the
        # URL. Sanitize the filename so it cannot inject header/quote characters.
        content_disposition = None
        if download_name:
            safe_name = _sanitize_download_name(download_name)
            content_disposition = f'attachment; filename="{safe_name}"'

        full_path = self._full_path(path)
        url = await self._store.get_url(full_path, expires_in, content_disposition=content_disposition)
        if url is not None:
            return url

        # Local filesystem backend — generate a JWT-signed fetch URL
        import time
        import jwt

        # The operator's key or this process's own; with neither, nothing is minted
        signing_key = fetch_signing_key()

        # The claim carries the RESOLVED physical store path, not the wire
        # spelling: authorization already ran above (_full_path under THIS
        # session's identity), and the signed JWT is the capability. The
        # fetch handler serves the claim verbatim — it re-resolves nothing,
        # because its internal identity has no name dictionary and no org
        # context, so a name-based '@<team>' or '@org' wire path
        # could never resolve there (it would 500 instead of serving).
        payload = {
            'sub': self._client_id,
            'path': full_path,
            'v': FETCH_CLAIM_VERSION,
            'exp': int(time.time()) + expires_in,
        }
        # Carry the download filename in the signed claim so /task/fetch can set
        # Content-Disposition: attachment (else it serves the file inline).
        if download_name:
            payload['download_name'] = _sanitize_download_name(download_name)
        token = jwt.encode(payload, signing_key, algorithm='HS256')

        # This was set by the main web server at startup
        base_url = os.environ.get('RR_BASE_URL')
        if not base_url:
            raise RuntimeError(
                'RR_BASE_URL is not set — configure it in .env or ensure'
                ' the web server has started before generating fetch URLs'
            )
        return f'{base_url}/task/fetch?token={token}'

    def _resolve(self, path: str) -> 'tuple[str, str, str]':
        """Normalize, authorize, and resolve a path for one operation class.

        THE single resolver+authorizer: normalization happens FIRST (via
        ``_validate_path`` — the one normalizer, which is what defeats the
        ``\\=team\\x`` / ``/=team/x`` / ``./@me/x`` bypass family),
        then ``resolve_scope`` maps the scope grammar to the
        physical root and enforces the policy-required permission for the
        bound identity.

        Returns:
            (full_physical_path, scope_kind, rest) — scope_kind/rest let
            mutating callers (rmdir/rename) apply scope-root guards.
        """
        validated = self._validate_path(path)
        # resolve_scope hands back the kind it parsed — no second parse; the
        # scope-root guards key off (kind, rest). The system trees are judged
        # as this store answers names: folded where it may fold them, a trailing dot dropped where it drops one
        kind, scope_root, rest = resolve_scope(
            self._ctx,
            self._client_id,
            validated,
            engine_root=self._root,
            fold_names=self._store.folds_names,
            drops_trailing_dots=self._store.drops_trailing_dots,
        )
        full = f'{scope_root}/{rest}' if rest else scope_root
        return full, kind, rest

    def _full_path(self, path: str) -> str:
        """Authorize + resolve ``path`` to its full physical storage path."""
        full, _kind, _rest = self._resolve(path)
        return full


__all__ = [
    'DeclaredRoot',
    'FileStore',
    'FileHandle',
    'FileHandleMode',
    'MAX_CHUNK_SIZE',
    'MAX_READ_SIZE',
    'MAX_HANDLES_PER_CONNECTION',
    'FETCH_CLAIM_VERSION',
    'DIR_MARKER',
    'UNCONDITIONAL',
]
