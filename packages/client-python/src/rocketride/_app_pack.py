# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in
# all copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.
# =============================================================================

"""App source packing — the Python mirror of ``rocketride/app-pack``.

Selects and zips the files an app deploy carries, following the exact App
Builder rules (the TypeScript ``rocketride/app-pack`` module is the
canonical statement of them; keep the two in sync):

- The zip carries SOURCE only, laid out WORKSPACE-RELATIVE: the app folder
  packs at its real position (deploy metadata names it ``appRoot``) and
  ``appManifest.include`` entries pack at theirs, so relative references
  between packed roots resolve after the server unpacks.
- Filtering follows git: a hard baseline (``node_modules/``, ``dist/``,
  ``.git/`` — never re-includable by a negation) plus the workspace's
  ``.gitignore`` files applied hierarchically with git's deepest-wins
  precedence. Ignored directories are never descended into.
- ``*.rrapp`` markers always pack (deploy provenance); a pack root the
  user NAMED wins over rules that would exclude the root itself.
- Symlinks are followed only inside the workspace: a link whose real
  target escapes the workspace root is skipped (containment), and cycles
  are broken per-root.
- Caps: 100MB uncompressed (the server refuses a zip that unpacks past
  it), 50MB zipped (the server refuses larger uploads at receipt).
- A ``.env`` file that survives the filtering (:func:`is_env_file`)
  refuses the whole pack, naming the file: an upload never carries one.
  So does an ``.npmrc`` holding a registry credential
  (:func:`npmrc_holds_token`).
"""

from __future__ import annotations

import io
import json
import math
import os
import re
import zipfile
from dataclasses import dataclass
from typing import Any, Callable, Optional

from pathspec.gitignore import GitIgnoreSpec

# The verification report shapes are PUBLIC types (callers annotate a
# verify_app result with them), so they live in rocketride.types.deploy
from .types.deploy import AppVerifyCheck, AppVerifyReport

# App slug grammar: a dot-free address segment starting with a letter (the App Builder's rule).
_APP_SLUG_RE = re.compile(r'^[a-zA-Z][a-zA-Z0-9_-]*$')


def app_slug_of(manifest_id: Any) -> str:
    """
    The slug an app manifest names: the id with anything up to and including its LAST dot discarded.

    An app's files carry only the slug; the developer namespace is attached by
    the organization that deploys it, never read from the file. A manifest
    written before this rule may still carry ``<developerId>.<slug>``: the
    prefix is ignored as if it had never been specified.

    Args:
        manifest_id: ``appManifest.id`` as written.

    Returns:
        The slug ('' when the id is missing).
    """
    # No trimming: the deploy door validates the untrimmed suffix, so verify
    # must report what deploy will see
    if not isinstance(manifest_id, str) or not manifest_id:
        return ''
    return manifest_id.rsplit('.', 1)[-1]


#: The characters the SERVER allows in a manifest asset path, mirrored from ``_safe_asset_rel``
#: (ai/account/app_build.py). A path using anything else is refused there and the asset is
#: skipped, so it is refused here instead, where the developer can still fix it.
SERVER_ASSET_CHARS = re.compile(r'^[A-Za-z0-9_\-./ ]+$')


def app_asset_file(app_abs: str, declared: str) -> tuple[Optional[str], str]:
    """
    The file a manifest asset names, or None and the reason it names no file.

    Asked in two halves: first whether the SERVER will carry the declaration as spelled (it
    validates it again, and skips an asset it refuses without a word), then whether the path
    names a file inside the app folder at all.

    Existence was the whole test, and three things pass existence that the pack cannot carry.
    ``../icon.png`` names a real file OUTSIDE the app folder, which is not packed, so the app
    would be published without the icon its manifest promises. An absolute path is worse than
    wrong: ``os.path.join`` discards the folder when the second part is absolute (``path.join``
    does the same in the TypeScript client), so the check asked about a file on the developer's
    machine that has nothing to do with this app, and passed wherever that file happened to
    exist. A folder exists too, and is not an asset.

    Resolved lexically (``abspath``, not ``realpath``), so the answer is the path the pack will
    use and the two SDKs agree character for character; the file test itself follows a link, as
    reading the asset does.

    Args:
        app_abs: Absolute path of the app folder.
        declared: The manifest's path, app-folder-relative, with or without a leading ``./``.

    Returns:
        The absolute path and an empty string, or None and the reason as a fragment that follows
        the asset's name in a message.
    """
    # What the SERVER will carry, asked BEFORE anything is resolved. The pack carries the
    # declaration as the manifest wrote it, and the server validates it again on the other side
    # (``_safe_asset_rel``); an asset it refuses is SKIPPED there without a word, so the app
    # publishes without the icon its manifest promises -- the one failure a verify is for.
    # Resolving first hid two of these: ``abspath`` collapses ``missing/../icon.png`` into a file
    # that does exist, and an absolute path pointing INSIDE the folder resolves to itself.
    # ``strip()`` here IS the server's normalization, which is why this side needed no change: the
    # server calls the same ``str.strip()`` in ``_safe_asset_rel``. The TypeScript twin cannot say
    # it that briefly -- JavaScript's ``trim()`` removes U+FEFF, which python does not, and leaves
    # U+001C-U+001F and U+0085, which python strips -- so it spells the set out in
    # SERVER_STRIP_CHARS (scan.ts). Anything changed here has to move with it.
    spelled = declared.replace('\\', '/').strip()
    segments = [part for part in spelled.split('/') if part not in ('', '.')]
    if spelled.startswith('/') or ':' in spelled:
        return None, 'is an absolute path, and the server carries only a path inside the app folder'
    if '..' in segments:
        return None, 'has a ".." segment, which the server refuses, so the asset would be dropped'
    if spelled and not SERVER_ASSET_CHARS.match(spelled):
        return None, (
            'uses a character the server refuses in an asset path, which carries letters, digits, '
            '"_", "-", ".", "/" and spaces'
        )

    # The name the SERVER will look for, rebuilt its way: it strips the declaration and joins the
    # segments that carry something (``_safe_asset_rel``). Everything below is asked of THAT name,
    # because a lookup of the manifest's own text answers about a file the server will not read:
    # `icon.png ` with a file of that exact name used to pass here and be skipped there.
    carried = '/'.join(segments)
    root = os.path.abspath(app_abs)
    resolved = os.path.abspath(os.path.join(root, *segments)) if segments else root
    if resolved == root:
        return None, 'is the app folder itself, not a file'
    try:
        inside = os.path.commonpath([root, resolved]) == root
    except ValueError:  # another drive on Windows has no common path at all
        inside = False
    if not inside:
        # Unreachable while the rules above hold: a declaration with no `..` segment and no
        # absolute root cannot resolve outside the folder, and the resolve is lexical. Kept as
        # the one check that does not depend on those rules being right.
        return None, 'is not inside the app folder, so the pack would not carry it'
    if os.path.isdir(resolved):
        return None, 'is a folder, not a file'
    if not os.path.isfile(resolved):
        if carried != declared.removeprefix('./'):
            # Say which name was looked for, or a developer whose file is plainly there is left
            # to guess why it is not found
            return None, f'does not exist in the app folder (the server reads the path as "{carried}")'
        return None, 'does not exist in the app folder'
    return resolved, ''


# Ceiling on the UNCOMPRESSED source the deploy zip may carry: the server's
# deploy door refuses a zip that unpacks past it (``_ZIP_MAX_UNPACKED`` in
# ai/account/app_deploy.py), so a larger pack could never deploy.
MAX_PACK_BYTES = 100 * 1024 * 1024

# The most files the deploy zip may carry: the deploy door refuses a zip of
# more entries (``_ZIP_MAX_FILES``).
MAX_PACK_FILES = 2000

# The largest package.json the deploy door reads (``_ZIP_MAX_MANIFEST``).
MAX_MANIFEST_BYTES = 1 * 1024 * 1024

# The appManifest fields the deploy door holds to the types ``AppManifestEntry``
# declares (``MANIFEST_ENTRY_FIELDS`` in ai/account/app_deploy.py); ``configuration``
# is read from ``contributes.configuration`` when the manifest has that block.
MANIFEST_ENTRY_FIELDS = (
    'name',
    'description',
    'icon',
    'readme',
    'categories',
    'shells',
    'mode',
    'requiredPermissions',
    'authenticated',
    'public',
    'configuration',
)

# The monetization models a manifest may declare in ``mode`` (left out = free).
APP_MODES = ('free', 'paywall', 'subscription')

# The deploy door's refusal of a runnable pipe without its format marker.
_FORMAT_MARKER_MISSING = 'This pipeline was saved without its format marker: add "schema": 2 to the pipeline'

# The upload cap on the ZIPPED package — the server refuses larger uploads
# at receipt, so packing fails fast client-side with the same bound.
MAX_ZIP_BYTES = 50 * 1024 * 1024

# Fixed timestamp stamped on every zip entry. The default writestr metadata
# carries the current clock, which would make two packs of identical source
# hash differently; the ZIP epoch keeps the bytes a function of content only.
ZIP_ENTRY_DATE_TIME = (1980, 1, 1, 0, 0, 0)

# Always-on excludes in gitignore syntax, anchored at the workspace root.
# Slash-less dir patterns match at every depth (git semantics). `.git/` is
# here because a real .gitignore never lists it.
_BASELINE_PATTERNS = ['node_modules/', 'dist/', '.git/']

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


def _clean_segment(segment: str) -> str:
    """One reading of a segment: without leading whitespace or trailing dots and whitespace, lowercased."""
    return _TRAILING.sub('', _LEADING.sub('', segment)).lower()


def _path_segments(path: str) -> list[list[str]]:
    """
    Split a path on ``/`` or ``\\`` into the readings a store may make of each segment, empties dropped.

    Each reading is lowercased and without leading whitespace or trailing dots and whitespace: the segment as
    written (a POSIX store, where a colon is an ordinary character: ``db:prod.env`` is a file named so), and
    the segment without an NTFS stream suffix (a Windows store: ``.env::$DATA`` opens ``.env``). A segment is
    the file the test looks for when either reading is.
    """
    segments = []
    for segment in re.split(r'[\\/]', path):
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


def is_credentials_file(path: str) -> bool:
    """
    Whether a path's file name is ``.dev.vars`` or ``.netrc``, a credentials file no upload carries.

    Exact names or their 8.3 short names (``NETRC~1``, ``DEV~1.VAR``), read as :func:`is_env_file` reads them (any case, trailing
    dots and spaces dropped). :func:`is_env_file` refuses these too; this
    test only picks the wording, since neither is a ``.env`` file. A
    token-free ``.npmrc`` is legitimate registry config and is not refused
    by name; a token-bearing one is refused by its content
    (:func:`is_npmrc_file`, :func:`npmrc_holds_token`). Mirrors the
    TypeScript ``isCredentialsFile`` and the server's ``is_credentials_file``.

    Args:
        path: A file path, relative or absolute, with either separator.

    Returns:
        True when the file name is a credentials file name.
    """
    segments = _path_segments(path)
    return bool(segments) and any(_is_credentials_name(read) for read in segments[-1])


def is_npmrc_file(path: str) -> bool:
    """
    Whether a path's file name is ``.npmrc``, the one file a pack is refused for by its content.

    Read as :func:`is_env_file` reads a name (any case, either reading of the
    name, without leading whitespace or trailing dots and whitespace), and by
    its 8.3 short name (``NPMRC~1``). The name alone refuses nothing: an
    ``.npmrc`` is refused only when :func:`npmrc_holds_token` finds a
    registry credential in it. Mirrors the TypeScript ``isNpmrcFile`` and the
    server's ``is_npmrc_file``.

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
    Whether an ``.npmrc``'s content holds a registry credential, which refuses the pack carrying it.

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
    without one is plain registry config and packs.
    Mirrors the TypeScript ``npmrcHoldsToken`` and the server's
    ``npmrc_holds_token``.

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


def _token_npmrc(files: list[tuple[str, str]]) -> Optional[str]:
    """The first packed ``.npmrc`` (zip path) holding a registry credential, or None; reads only ``.npmrc`` files."""
    for zip_path, abs_path in files:
        if is_npmrc_file(zip_path):
            with open(abs_path, 'rb') as f:
                if npmrc_holds_token(f.read()):
                    return zip_path
    return None


def is_env_file(path: str) -> bool:
    """
    Whether a path is a ``.env`` file, or lies inside a folder named ``.env``.

    The one client-side test the deploy pack applies before it zips anything:
    an app upload never carries a developer env file, because every file of a
    deployed version's source is readable by store reviewers. Credentials live
    in Agent Connections, not in files. Mirrors the TypeScript ``isEnvFile``;
    the server applies the same rule again at the deploy door.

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
    which the SDK packers, the server and the agent's predicate are tested against too.

    The credentials files ``.dev.vars`` and ``.netrc`` are refused too (exact
    names, R469; :func:`is_credentials_file` words their refusal). A token-free
    ``.npmrc`` is legitimate registry config and is not refused by name; one
    holding a registry credential refuses the pack by its content
    (:func:`is_npmrc_file`, :func:`npmrc_holds_token`).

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


def env_file_refusal(path: str) -> str:
    """
    The refusal for a pack that would carry a ``.env`` file, worded as the server's deploy door words its own.

    A credentials file (``.dev.vars``, ``.netrc``) is not a ``.env``
    file and is named as what it is.

    Args:
        path: The packed path that ``is_env_file`` refuses.

    Returns:
        The message, naming the file.
    """
    if is_credentials_file(path):
        return (
            f'{path} is a credentials file: uploads never include it. Remove it or add it to .gitignore. '
            'Credentials live in Agent Connections.'
        )
    return (
        f'{path} is a .env file: uploads never include .env files. Remove it or add it to .gitignore. '
        'Credentials live in Agent Connections; public build-time settings do not come from .env files; '
        "put them in the app's own source (a config module)."
    )


def npmrc_token_refusal(path: str) -> str:
    """
    The refusal for a pack that would carry an ``.npmrc`` holding a registry credential.

    Worded as the server's deploy door words its own.

    Args:
        path: The packed path whose content ``npmrc_holds_token`` refuses.

    Returns:
        The message, naming the file.
    """
    return (
        f'{path} holds a registry credential (_authToken, _auth or _password): uploads never include one. '
        'Remove the line, or remove the file or add it to .gitignore. Credentials live in Agent Connections.'
    )


@dataclass
class PackedApp:
    """The result of :func:`pack_app_source`."""

    data: bytes
    """The zip bytes to pass as ``deploy.add(kind='app', data=...)``."""
    app_root: str
    """Workspace-relative POSIX path of the app folder (``metadata.appRoot``)."""
    file_count: int
    """Number of files packed."""
    uncompressed_bytes: int
    """Total uncompressed bytes packed."""
    zipped_bytes: int
    """Size of the zip itself."""


@dataclass
class _Matcher:
    """An ignore matcher scoped to the directory whose rules it carries."""

    base_rel: str
    """Workspace-relative POSIX dir the rules anchor at ('' = root)."""
    spec: GitIgnoreSpec
    """The compiled matcher for that directory's patterns."""
    hard: bool = False
    """Always-on baseline exclude: a floor no negation can re-include."""


def _gitignore_matcher_of(abs_dir: str, base_rel: str) -> Optional[_Matcher]:
    """Load a directory's .gitignore, or None when absent/unreadable (like git)."""
    try:
        with open(os.path.join(abs_dir, '.gitignore'), 'r', encoding='utf-8') as f:
            return _Matcher(base_rel, GitIgnoreSpec.from_lines(f.read().splitlines()))
    except OSError:
        return None


def _scope_into(rel: str, base_rel: str) -> Optional[str]:
    """Scope a path into a matcher's base dir, or None when outside it."""
    if base_rel == '':
        return rel
    if rel.startswith(base_rel + '/'):
        return rel[len(base_rel) + 1 :]
    return None


def _is_ignored(rel: str, is_dir: bool, matchers: list[_Matcher]) -> bool:
    """Test a path against every containing matcher, following git precedence.

    1. The hard baseline wins unconditionally — node_modules/, dist/, .git/
       are never re-includable by a negation.
    2. The .gitignore matchers resolve DEEPEST-WINS: the closest directory's
       verdict (ignore or an explicit ``!`` re-include) wins; a matcher with
       no verdict defers outward. ``matchers`` is outermost-first, so this
       pass iterates it in reverse.
    """
    # step: baseline floor first
    for m in matchers:
        if not m.hard:
            continue
        scoped = _scope_into(rel, m.base_rel)
        if scoped is None:
            continue
        if m.spec.check_file(scoped + '/' if is_dir else scoped).include is True:
            return True

    # step: .gitignore precedence — deepest directory's verdict decides
    for m in reversed(matchers):
        if m.hard:
            continue
        scoped = _scope_into(rel, m.base_rel)
        if scoped is None:
            continue
        verdict = m.spec.check_file(scoped + '/' if is_dir else scoped).include
        if verdict is True:
            return True
        if verdict is False:
            return False
    return False


def _ancestor_matchers_of(workspace_root: str, root_rel: str) -> list[_Matcher]:
    """Matchers for every .gitignore on a pack root's ancestor chain.

    The workspace root's, then each intermediate directory's down to (and
    including) the root's parent; the pack root's own .gitignore is picked
    up by the walk itself when it enters the directory.
    """
    matchers: list[_Matcher] = []
    root = _gitignore_matcher_of(workspace_root, '')
    if root:
        matchers.append(root)
    segments = [] if root_rel == '' else root_rel.split('/')
    base_rel = ''
    for segment in segments[:-1]:
        base_rel = segment if base_rel == '' else f'{base_rel}/{segment}'
        found = _gitignore_matcher_of(os.path.join(workspace_root, base_rel), base_rel)
        if found:
            matchers.append(found)
    return matchers


def _contained(contain_root: str, abs_path: str) -> bool:
    """SECURITY: True when ``abs_path`` really is inside ``contain_root``, links resolved.

    Asked of the REAL path, so a link, a junction or any other reparse point that leaves the
    workspace answers False whatever its name looks like. ``_walk_dir`` used to ask this only of
    an entry it had itself recognised as a link, which left two ways out of the workspace: an
    include root that is a link (nothing resolved it), and a reparse point the platform does not
    report as a symlink. Asking it of every path that becomes a packed file, and of every root a
    walk starts at, closes both without having to enumerate the kinds of link there are.
    """
    try:
        return _is_within(contain_root, os.path.realpath(abs_path))
    except OSError:
        return False


def _is_within(root: str, target: str) -> bool:
    """SECURITY: symlink containment — True when target is inside root."""
    try:
        rel = os.path.relpath(target, root)
    except ValueError:
        # Windows raises for paths on different drives; nothing on another
        # drive is inside root, and _walk_dir catches only OSError
        return False
    return rel == '.' or (not rel.startswith('..' + os.sep) and rel != '..' and not os.path.isabs(rel))


def _walk_dir(
    abs_dir: str,
    rel_dir: str,
    contain_root: str,
    matchers: list[_Matcher],
    visited: set,
    out: dict,
    left_out: list,
) -> None:
    """Recursively collect the surviving files under one directory.

    Paths skipped for containment are appended to ``left_out``, so that pack and verify can SAY
    which ones and why. A silent skip is the wrong shape for this: on Windows an app with a
    junction to a shared folder used to pack it, and now ships without it while verify still says
    ready -- the first sign being a server build that fails on files nobody mentioned.
    """
    # step: cycle guard — a symlink loop must not walk forever
    try:
        real = os.path.realpath(abs_dir)
    except OSError:
        return
    if real in visited:
        return
    visited.add(real)

    # step: this directory's own .gitignore joins the active rule set
    own = _gitignore_matcher_of(abs_dir, rel_dir)
    active = [*matchers, own] if own else matchers

    try:
        entries = sorted(os.scandir(abs_dir), key=lambda e: e.name)
    except OSError:
        return
    for entry in entries:
        rel = entry.name if rel_dir == '' else f'{rel_dir}/{entry.name}'
        abs_path = os.path.join(abs_dir, entry.name)

        # step: classify, following symlinks (a junctioned shared dir is
        # legitimate); a broken link is silently skipped
        try:
            is_dir = entry.is_dir(follow_symlinks=False)
            is_file = entry.is_file(follow_symlinks=False)
            if entry.is_symlink():
                # step: containment (SECURITY) — a link whose real target
                # escapes the workspace is a data-exfiltration path; skip it.
                try:
                    real_target = os.path.realpath(abs_path)
                except OSError:
                    continue
                if not _is_within(contain_root, real_target):
                    left_out.append(rel)
                    continue
                is_dir = os.path.isdir(abs_path)
                is_file = os.path.isfile(abs_path)
        except OSError:
            continue

        if is_dir:
            if _is_ignored(rel, True, active):
                continue
            # step: containment (SECURITY) — asked of the DIRECTORY before descending into it.
            # Asking only of the files inside packs nothing either, but it reads the whole tree to
            # get there: a junction to a drive root had this enumerate the drive and open every
            # ignore file on it before refusing each file one at a time. The answer is known here.
            if not _contained(contain_root, abs_path):
                left_out.append(rel)
                continue
            _walk_dir(abs_path, rel, contain_root, active, visited, out, left_out)
        elif is_file:
            # step: .rrapp markers are deploy provenance — always packed
            if not entry.name.endswith('.rrapp') and _is_ignored(rel, False, active):
                continue
            # step: containment (SECURITY) — asked of every file that is about to be packed, and
            # of its real path, so nothing whose bytes live outside the workspace is carried
            # however it was reached
            if not _contained(contain_root, abs_path):
                left_out.append(rel)
                continue
            if rel not in out:
                out[rel] = abs_path


def collect_packed_files(
    workspace_root: str, pack_roots: list[str], left_out: Optional[list] = None
) -> list[tuple[str, str]]:
    """Collect every file the deploy zip should carry.

    :param workspace_root: Absolute path of the workspace the zip is rooted at.
    :param pack_roots: Workspace-relative POSIX paths to pack (the app folder
        first, then any include entries). '' packs the workspace root itself.
    :returns: ``(zip_path, abs_path)`` pairs sorted by zip path (code-unit
        order) so the zip bytes of an immutable version are machine-identical.
    :param left_out: Optional list, filled with the workspace-relative path of every file or
        directory skipped because it resolves outside the workspace. Pack and verify report these
        so a quietly smaller pack cannot look like a complete one.
    :raises ValueError: when a pack root does not exist.
    """
    out: dict = {}
    skipped = left_out if left_out is not None else []
    baseline = _Matcher('', GitIgnoreSpec.from_lines(_BASELINE_PATTERNS), hard=True)

    try:
        contain_root = os.path.realpath(workspace_root)
    except OSError:
        contain_root = os.path.abspath(workspace_root)

    for root_rel in pack_roots:
        abs_path = workspace_root if root_rel == '' else os.path.join(workspace_root, root_rel)
        if not os.path.exists(abs_path):
            raise ValueError(f'Pack path "{root_rel}" does not exist in the workspace.')

        # step: containment (SECURITY) — the named root itself. Only links found INSIDE a walk
        # were resolved, so a root that is a link to somewhere else entirely was walked from
        # there and everything under it packed, with `app verify` reporting the app ready.
        #
        # Refused by name, not skipped. Skipping it packs nothing, and the caller then reads
        # 'Nothing to pack under "apps/clock" - is the folder empty or fully ignored?', which
        # sends whoever hit it looking for an ignore rule when the real answer is that the folder
        # leads out of the workspace. A refusal should say what it refused and why. The
        # TypeScript client refuses the same root with the same words.
        if not _contained(contain_root, abs_path):
            raise ValueError(f'Pack path "{root_rel}" leads outside the workspace.')

        if os.path.isdir(abs_path):
            # step: the named root wins over rules that would exclude it
            candidates = [baseline, *_ancestor_matchers_of(workspace_root, root_rel)]
            active = candidates if root_rel == '' else [m for m in candidates if not _is_ignored(root_rel, True, [m])]

            # step: re-anchor the hard baseline AT the named root, so a
            # deliberately-named excluded root still filters its own
            # nested node_modules/.git/dist descendants.
            if root_rel != '' and not any(m.hard for m in active):
                active.append(_Matcher(root_rel, GitIgnoreSpec.from_lines(_BASELINE_PATTERNS), hard=True))

            # Per-root cycle guard; cross-root dedup is by zip path via `out`.
            _walk_dir(abs_path, root_rel, contain_root, active, set(), out, skipped)
        elif os.path.isfile(abs_path):
            if root_rel not in out:
                out[root_rel] = abs_path

    # A path reachable from two roots -- an `include` under the app folder, say -- is skipped by
    # each walk that reaches it, so without this it is named twice: two progress lines for one
    # path, and a count of two in verify's note. Order is kept, so the report still reads in the
    # order the walk met them. Each root keeps its OWN cycle guard, which is a different job.
    skipped[:] = list(dict.fromkeys(skipped))

    return sorted(out.items())


def read_include_entries(
    app_folder: str,
    workspace_root: str,
    on_progress: Optional[Callable[[str], None]] = None,
) -> list[str]:
    """Read and validate the app's ``appManifest.include`` list.

    Entries are WORKSPACE-RELATIVE POSIX paths packed verbatim at those
    paths; every entry must exist — a typo fails the pack loudly.
    """
    try:
        with open(os.path.join(app_folder, 'package.json'), 'r', encoding='utf-8') as f:
            pkg = json.load(f)
    except (OSError, ValueError) as err:
        raise ValueError(f"Could not read the app's package.json: {err}") from err

    # A malformed package.json or a non-object appManifest must fail as the
    # documented ValueError: `or {}` absorbs only the falsy shapes, so a
    # string or a non-empty list would reach .get() and raise AttributeError
    if not isinstance(pkg, dict):
        raise ValueError('The app package.json must contain a JSON object.')
    block = pkg.get('appManifest')
    if block is not None and not isinstance(block, dict):
        raise ValueError('appManifest must be an object in the app package.json.')

    raw = (block or {}).get('include')
    if raw is None:
        return []
    if not isinstance(raw, list) or any(not isinstance(e, str) for e in raw):
        raise ValueError('appManifest.include must be an array of workspace-relative path strings.')

    entries: list[str] = []
    for item in raw:
        entry = item.replace('\\', '/').rstrip('/')
        if not entry:
            raise ValueError('appManifest.include contains an empty entry.')
        parts = entry.split('/')
        if entry.startswith('/') or ':' in entry or '..' in parts or '.' in parts:
            raise ValueError(
                f'appManifest.include entry "{item}" must be a plain workspace-relative path (no absolute paths, drive letters, "." or "..").'
            )
        # An interior ``//`` is not a segment: the filesystem reads "apps//clock" as "apps/clock",
        # and so does the deploy, but the pack used the entry's own TEXT as the zip name, so the
        # zip carried "apps//clock/..." and verify -- comparing the clean path -- reported the
        # asset missing from an app that deploys correctly. Dropped HERE, after the checks above,
        # so a leading slash is still refused as the absolute path it is rather than filtered away.
        entry = '/'.join(part for part in parts if part)
        abs_path = os.path.join(workspace_root, entry)
        if not os.path.exists(abs_path):
            if on_progress:
                on_progress(f'check include "{entry}" - FAILED: does not exist in the workspace')
            raise ValueError(f'appManifest.include entry "{entry}" does not exist in the workspace.')
        # step: containment (SECURITY) — the text of the entry is already held to a plain relative
        # path, which says nothing about where it LEADS: `data` may be a link to anywhere. Verify
        # reported such an entry as OK and the app as ready to deploy, and the pack carried the
        # bytes it pointed at. Checked against the real path of the workspace, since the workspace
        # itself may legitimately be reached through a link.
        if not _contained(os.path.realpath(workspace_root), abs_path):
            if on_progress:
                on_progress(f'check include "{entry}" - FAILED: leads outside the workspace')
            raise ValueError(
                f'appManifest.include entry "{entry}" leads outside the workspace. An include may '
                f'only carry files that live in the workspace, and this one resolves elsewhere.'
            )
        if on_progress:
            kind = 'directory' if os.path.isdir(abs_path) else 'file'
            on_progress(f'check include "{entry}" - OK ({kind})')
        entries.append(entry)
    return entries


def manifest_field_errors(manifest: dict) -> list[str]:
    """
    Why the deploy door would refuse an appManifest's listing fields: one line per field, naming it.

    The door's own rule (``manifest_errors`` in ai/account/app_deploy.py), on the
    same type: each field in ``MANIFEST_ENTRY_FIELDS`` is validated strictly
    against ``AppManifestEntry`` (a list of strings is a JSON list of strings, a
    flag is ``true`` or ``false``), and ``mode`` is one of ``APP_MODES``. A
    field set to ``null`` counts as left out.

    Args:
        manifest: The appManifest block from the app's package.json.

    Returns:
        ``appManifest.<field>: <what is wrong>`` for each field that does not
        fit; empty when the door would take the manifest.
    """
    from pydantic import TypeAdapter, ValidationError

    from .types.client import AppManifestEntry

    # step: the entry's fields as the manifest gives them, a null left out,
    # each with the manifest path it came from
    errors: list[str] = []
    entry: dict = {}
    paths: dict = {}
    for field in MANIFEST_ENTRY_FIELDS:
        value = manifest.get(field)
        if value is not None:
            entry[field], paths[field] = value, field

    # step: with a contributes block the settings come from it alone, as the door reads them
    contributes = manifest.get('contributes')
    if isinstance(contributes, dict):
        entry.pop('configuration', None)
        if contributes.get('configuration') is not None:
            entry['configuration'], paths['configuration'] = contributes['configuration'], 'contributes.configuration'

    # step: the declared types, strictly, each failing field named by its manifest path
    try:
        TypeAdapter(AppManifestEntry).validate_python(entry, strict=True)
    except ValidationError as exc:
        for error in exc.errors():
            location = [str(part) for part in error['loc']]
            if location:
                location[0] = paths.get(location[0], location[0])
            errors.append(f'appManifest.{".".join(location)}: {error["msg"]}')

    # step: the monetization model, one of the known ones
    mode = entry.get('mode')
    if isinstance(mode, str) and mode not in APP_MODES:
        errors.append(f'appManifest.mode: must be one of {", ".join(APP_MODES)} (or left out), not {mode!r}')
    return errors


def _is_format_marker(marker: Any) -> bool:
    """
    Whether a ``schema`` value is the format marker: a number with an integer value of at least 2.

    The server's rule (``is_format_marker`` in ai/modules/task/pipeline.py). ``2`` and ``2.0`` are one JSON number, so both are the marker; a later format raises the number. A
    fraction, a number below 2, NaN, an infinity, a bool, a string and None are not. The value is judged
    as a double, as the engine and a JavaScript reader hold it, so an integer too large for one is refused.

    Args:
        marker: The root ``schema`` member as ``json.loads`` read it, or None when there is none.

    Returns:
        True when the value is the marker.
    """
    from .types.pipeline import PIPELINE_FORMAT_SCHEMA

    # The type is tested exactly, not with isinstance: a bool is an int here and True must not read as a number
    if type(marker) not in (int, float):
        return False

    # The value as a double: an int beyond its range overflows, as it does for the engine and JSON.parse
    try:
        value = float(marker)
    except OverflowError:
        return False

    # The marker rule, in one place: a number with an integer value, at least 2
    return math.isfinite(value) and value.is_integer() and value >= PIPELINE_FORMAT_SCHEMA


def _unmarked_pipe(files: list[tuple[str, str]]) -> Optional[str]:
    """
    The first packed runnable pipe without its format marker, as the deploy door refuses it.

    The door lists every ``*.pipe`` entry that parses to a pipeline naming a
    ``project_id`` (wrapped in ``{"pipeline": ...}`` or flat) and refuses the
    version when one lacks the root ``schema`` marker, a number with an integer
    value of at least ``PIPELINE_FORMAT_SCHEMA`` (``unmarked_pipe`` in ai/account/app_deploy.py).
    A ``.pipe`` that is not such a pipeline could never run, and is refused too, as there.

    Args:
        files: The packed ``(zip_path, abs_path)`` pairs.

    Returns:
        ``"<zip path>: <the refusal>"``, or None.
    """
    for zip_path, abs_path in files:
        # step: the pipeline files, by name
        if not zip_path.lower().endswith('.pipe'):
            continue
        # step: a runnable pipe is a JSON pipeline naming its project id; anything else is refused
        # in the door's words. A file nested too deeply to decode raises RecursionError, no ValueError
        try:
            with open(abs_path, 'rb') as f:
                raw = f.read()
        except OSError:
            continue
        try:
            parsed = json.loads(raw)
        except (ValueError, RecursionError):
            return f'{zip_path}: This file is not valid JSON, so it can never run as a pipeline'
        pipeline = parsed.get('pipeline', parsed) if isinstance(parsed, dict) else None
        if not isinstance(pipeline, dict):
            return f'{zip_path}: This file holds no pipeline object, so it can never run as a pipeline'
        # step: the marker is judged as the server judges it, before the project id
        if not _is_format_marker(pipeline.get('schema')):
            return f'{zip_path}: {_FORMAT_MARKER_MISSING}'
        project_id = pipeline.get('project_id')
        if not isinstance(project_id, str) or not project_id:
            return f'{zip_path}: This pipeline names no "project_id", so it can never run'
    return None


def _resolve_app_root(workspace_root: str, app_root: str) -> tuple[str, str, str]:
    """Resolve and validate the workspace/app-root pair shared by pack and verify."""
    ws_abs = os.path.abspath(workspace_root)
    app_abs = os.path.abspath(app_root) if os.path.isabs(app_root) else os.path.abspath(os.path.join(ws_abs, app_root))
    if not os.path.isdir(app_abs):
        raise ValueError(f'App folder "{app_root}" does not exist or is not a directory.')
    rel_native = os.path.relpath(app_abs, ws_abs)
    if rel_native.startswith('..') or os.path.isabs(rel_native):
        raise ValueError(f'App folder "{app_root}" is outside the workspace root "{workspace_root}".')
    app_root_rel = '' if rel_native == '.' else rel_native.replace(os.sep, '/')
    return ws_abs, app_abs, app_root_rel


def verify_app_source(workspace_root: str, app_root: str) -> AppVerifyReport:
    """Pre-check everything an app deploy needs, WITHOUT deploying.

    Purely local: manifest shape, id grammar, the listing fields' types and
    ``mode``, declared assets, include entries, and a pack dry run against
    the deploy door's caps (bytes, files, names), the ``.env`` refusal, and
    the format marker of every runnable pipe. What only the server knows
    (the organization's developer id, the build, store review) is out of
    scope.

    Args:
        workspace_root: The workspace the zip would be rooted at.
        app_root: The app folder, absolute or relative to workspace_root.

    Returns:
        The report; ``ok`` only when every check passed.

    Raises:
        ValueError: When the app folder is missing or outside the workspace.
    """
    checks: list[AppVerifyCheck] = []

    def add(check_id: str, ok: bool, note: str) -> None:
        checks.append(AppVerifyCheck(check_id, ok, note))

    ws_abs, app_abs, app_root_rel = _resolve_app_root(workspace_root, app_root)

    # The files the pack would carry, taken once, and only when an asset is actually declared. The
    # roots are the PACK'S OWN: the app folder and the manifest's ``include`` entries. The app
    # folder alone is not enough, because a named root WINS over a rule that would exclude it
    # (``collect_packed_files``, "the named root wins over rules that would exclude it"), so an
    # asset inside an ignored folder that an include entry names IS packed -- and asking the app
    # root alone called it left out and failed an app that deploys correctly. Taken separately from
    # the pack dry run below rather than sharing its call, so a broken include entry -- which makes
    # the whole selection throw -- leaves these checks SILENT about selection (``pack_carries``
    # answers None) instead of taking them down with it. That costs one extra read of the app's
    # package.json, which is the price of the asset checks surviving a selection that cannot run.
    packed: Optional[set] = None
    packed_failed = False

    def pack_zip_path(root_abs: str, abs_path: str) -> str:
        return os.path.relpath(abs_path, root_abs).replace(os.sep, '/')

    def pack_carries(abs_path: str) -> Optional[bool]:
        nonlocal packed, packed_failed
        if packed is None and not packed_failed:
            try:
                roots = [app_root_rel, *read_include_entries(app_abs, ws_abs)]
                packed = {zip_path for zip_path, _ in collect_packed_files(ws_abs, roots)}
            except (OSError, ValueError):
                packed_failed = True
        if packed_failed or packed is None:
            return None
        return pack_zip_path(ws_abs, abs_path) in packed

    # step: manifest readable + shaped
    manifest: Optional[dict] = None
    try:
        package_path = os.path.join(app_abs, 'package.json')
        with open(package_path, 'r', encoding='utf-8') as f:
            root = json.load(f)
        # A non-object root or appManifest (list, string, ...) is as good as
        # absent: this is a report, so it must not raise downstream — a bare
        # .get() on a truthy non-dict root would escape as AttributeError
        if os.path.getsize(package_path) > MAX_MANIFEST_BYTES:
            # The deploy door reads no more of package.json than its cap
            add('package-json', False, f'package.json exceeds the {MAX_MANIFEST_BYTES}-byte manifest cap')
        elif isinstance(root, dict):
            block = root.get('appManifest')
            manifest = block if isinstance(block, dict) else None
            add('package-json', True, 'package.json parses')
        else:
            add('package-json', False, 'package.json must contain a JSON object')
    except (OSError, ValueError) as err:
        add('package-json', False, f'package.json unreadable: {err}')

    if manifest is None:
        add('manifest', False, 'package.json has no appManifest block')
    else:
        add('manifest', True, 'appManifest present')

        # step: identity — id grammar and name
        app_id = manifest.get('id') if isinstance(manifest.get('id'), str) else ''
        slug = app_slug_of(app_id)
        if not app_id:
            add('id', False, 'appManifest.id is missing')
        elif not _APP_SLUG_RE.match(slug):
            add('id', False, f'appManifest.id "{app_id}" is not an app slug (a letter, then letters, digits, _ or -)')
        elif slug != app_id:
            add(
                'id',
                True,
                f'id "{app_id}" is read as the slug "{slug}": the prefix is ignored, the deploying organization\'s developer id is attached at deploy',
            )
        else:
            add('id', True, f'slug "{slug}" is well-formed; the registry name is <developerId>.<slug> once deployed')
        name = manifest.get('name') if isinstance(manifest.get('name'), str) else ''
        add(
            'name',
            bool(name and name.strip()),
            f'display name "{name}"' if name and name.strip() else 'appManifest.name is missing or empty',
        )

        # step: the listing fields the deploy door holds to their declared types
        problems = manifest_field_errors(manifest)
        add(
            'manifest-fields',
            not problems,
            '; '.join(problems) if problems else 'listing fields have the types the server stores',
        )

        # step: a declared asset must be a FILE INSIDE the app folder (app-folder-relative
        # paths) that the PACK WILL CARRY; existence alone passed a path the pack leaves behind
        for key in ('icon', 'readme'):
            declared = manifest.get(key) if isinstance(manifest.get(key), str) else ''
            if not declared:
                add(key, True, f'no {key} declared (optional; the store listing benefits from one)')
            else:
                resolved, refusal = app_asset_file(app_abs, declared)
                if resolved is None:
                    add(key, False, f'{key} "{declared}" {refusal}')
                else:
                    zip_path = pack_zip_path(ws_abs, resolved)
                    selected = pack_carries(resolved)
                    # False is the only answer that refuses. None means the selection could not be
                    # taken at all, and a check that cannot see the pack's files must not fail an
                    # app over what it did not see.
                    add(
                        key,
                        selected is not False,
                        f'{key} "{declared}" exists'
                        if selected is not False
                        else (
                            f'{key} "{declared}" exists but the pack leaves it out, so the app would '
                            f'deploy without it: nothing the pack carries is named "{zip_path}"'
                        ),
                    )

    # step: include entries + the layout rule
    includes: list[str] = []
    try:
        includes = read_include_entries(app_abs, ws_abs)
        count = len(includes)
        add(
            'include',
            True,
            f'{count} include entr{"y" if count == 1 else "ies"} valid' if count else 'no include entries',
        )
    except ValueError as err:
        add('include', False, str(err))
    if app_root_rel == '' and includes:
        add(
            'include-layout',
            False,
            'appManifest.include needs the app inside a larger workspace - the workspace folder IS the app folder here',
        )

    # step: pack dry run — selection + uncompressed size vs the caps
    file_count = 0
    uncompressed = 0
    try:
        left_out: list = []
        files = collect_packed_files(ws_abs, [app_root_rel, *includes], left_out)
        # Reported, and NOT a failure: the app is still deployable, it just carries less than the
        # folder suggests. Said here because the alternative is an app that silently ships without
        # a junctioned folder while this report says ready. A verify check is pass-or-fail in both
        # SDKs, so a passing check carries the note -- failing it would refuse an app that
        # deploys. Same words as the TypeScript client.
        if left_out:
            add(
                'left-out',
                True,
                f'{len(left_out)} path(s) left out because they resolve outside the workspace: ' + ', '.join(left_out),
            )
        file_count = len(files)
        uncompressed = sum(os.path.getsize(abs_path) for _, abs_path in files)
        env_file = next((zip_path for zip_path, _ in files if is_env_file(zip_path)), None)
        token_file = None if env_file is not None else _token_npmrc(files)
        if env_file is not None:
            add('env-files', False, env_file_refusal(env_file))
        elif token_file is not None:
            add('env-files', False, npmrc_token_refusal(token_file))
        # step: a runnable pipe without its format marker refuses the whole version at the door.
        # A selection already over a cap is refused below on its size alone, so its pipes are
        # not read: the scan loads each one whole, and one of them may be the oversized file.
        over_caps = file_count > MAX_PACK_FILES or uncompressed > MAX_PACK_BYTES
        unmarked = None if over_caps else _unmarked_pipe(files)
        if unmarked is not None:
            add('pipes', False, unmarked)
        # The deploy door refuses an entry name holding ':' before anything is stored
        colon_name = next((zip_path for zip_path, _ in files if ':' in zip_path), None)
        if file_count == 0:
            add('pack', False, f'nothing to pack under "{app_root_rel or "."}" - empty or fully ignored')
        elif colon_name is not None:
            add('pack', False, f"{colon_name}: a file name may not contain ':'")
        elif file_count > MAX_PACK_FILES:
            add('pack', False, _too_many_files_refusal(file_count))
        elif uncompressed > MAX_PACK_BYTES:
            add(
                'pack',
                False,
                f'source is {uncompressed // (1024 * 1024)} MB uncompressed - over the {MAX_PACK_BYTES // (1024 * 1024)} MB cap; narrow appManifest.include or add ignores',
            )
        else:
            add(
                'pack',
                True,
                f'{file_count} files, {uncompressed} bytes uncompressed (zip cap {MAX_ZIP_BYTES // (1024 * 1024)} MB checked at pack time)',
            )
    except (ValueError, OSError) as err:
        add('pack', False, str(err))

    return AppVerifyReport(
        ok=all(c.ok for c in checks),
        checks=checks,
        file_count=file_count,
        uncompressed_bytes=uncompressed,
    )


def _too_many_files_refusal(file_count: int) -> str:
    """
    The words for a pack of more files than the deploy door takes, shared by verify and pack.

    Args:
        file_count: How many files the pack selected.

    Returns:
        The refusal, naming the count and the cap.
    """
    return f'{file_count} files - over the {MAX_PACK_FILES} files the server takes; narrow appManifest.include or add ignores'


def pack_app_source(
    workspace_root: str,
    app_root: str,
    on_progress: Optional[Callable[[str], None]] = None,
) -> PackedApp:
    """Pack an app's source into the deploy zip, exactly as the App Builder does.

    :param workspace_root: Absolute path of the workspace the zip is rooted
        at (the directory ``include`` entries are relative to).
    :param app_root: The app folder — absolute, or relative to workspace_root.
        Must be inside the workspace.
    :param on_progress: Optional per-step narration (include checks,
        per-file adds, totals) for hosts that surface pack progress.
    :raises ValueError: on a missing folder, an invalid include entry, a
        ``.env`` file or a credential-bearing ``.npmrc`` in the packed tree,
        more files than the server takes, or a breached size cap.
    """
    ws_abs, app_abs, app_root_rel = _resolve_app_root(workspace_root, app_root)

    # step: select the files — the app folder plus its declared includes
    includes = read_include_entries(app_abs, ws_abs, on_progress)
    left_out: list = []
    files = collect_packed_files(ws_abs, [app_root_rel, *includes], left_out)
    # A path that resolves outside the workspace is not packed, and the pack still succeeds -- so
    # it is SAID, once per path. Silence here means an app that used to carry a junctioned folder
    # now ships without it, verify says ready, and the first sign is a server build failing on
    # files nobody mentioned. The same words as the TypeScript client's progress line.
    if on_progress:
        for rel in left_out:
            on_progress(f'left out "{rel}" - it resolves outside the workspace')
    if not files:
        raise ValueError(f'Nothing to pack under "{app_root_rel}" - is the folder empty or fully ignored?')

    # step: refuse a .env file before a byte is read — the server refuses
    # the same upload, and its source tree is readable by store reviewers
    env_file = next((zip_path for zip_path, _ in files if is_env_file(zip_path)), None)
    if env_file is not None:
        if on_progress:
            on_progress(f'pack ABORTED - {env_file} is a .env file')
        raise ValueError(env_file_refusal(env_file))
    # step: refuse an .npmrc holding a registry credential: only the
    # .npmrc files are read here, and the server reads the same bytes again
    token_file = _token_npmrc(files)
    if token_file is not None:
        if on_progress:
            on_progress(f'pack ABORTED - {token_file} holds a registry credential')
        raise ValueError(npmrc_token_refusal(token_file))
    # step: refuse more files than the deploy door takes before a byte is read or uploaded
    if len(files) > MAX_PACK_FILES:
        if on_progress:
            on_progress(f'pack ABORTED - {len(files)} files exceed the {MAX_PACK_FILES} the server takes')
        raise ValueError(_too_many_files_refusal(len(files)))
    if on_progress:
        extras = f', include={",".join(includes)}' if includes else ''
        on_progress(f'packing {len(files)} files (appRoot={app_root_rel or "."}{extras})')

    # step: build the zip in memory, enforcing the uncompressed cap as we go
    buffer = io.BytesIO()
    uncompressed = 0
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as zf:
        for zip_path, abs_path in files:
            with open(abs_path, 'rb') as f:
                data = f.read()
            uncompressed += len(data)
            if uncompressed > MAX_PACK_BYTES:
                if on_progress:
                    on_progress(f'pack ABORTED - source exceeds {MAX_PACK_BYTES // (1024 * 1024)} MB')
                raise ValueError(
                    f'Pack exceeds {MAX_PACK_BYTES // (1024 * 1024)}MB uncompressed - narrow appManifest.include or add ignores.'
                )
            # An explicit ZipInfo carries the fixed timestamp; it must also
            # restate the compression and mode that writestr's own default
            # ZipInfo would have applied
            info = zipfile.ZipInfo(zip_path, date_time=ZIP_ENTRY_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            zf.writestr(info, data)
            if on_progress:
                on_progress(f'+ {zip_path} ({len(data)} bytes)')
    zipped = buffer.getvalue()
    if len(zipped) > MAX_ZIP_BYTES:
        if on_progress:
            on_progress(
                f'pack ABORTED - {len(zipped) // (1024 * 1024)} MB zipped exceeds the {MAX_ZIP_BYTES // (1024 * 1024)} MB upload cap'
            )
        raise ValueError(
            f'Zip exceeds {MAX_ZIP_BYTES // (1024 * 1024)}MB - the server refuses larger uploads; narrow appManifest.include or add ignores.'
        )
    if on_progress:
        on_progress(f'pack complete - {len(files)} files, {uncompressed} bytes source, {len(zipped)} bytes zipped')

    return PackedApp(
        data=zipped,
        app_root=app_root_rel,
        file_count=len(files),
        uncompressed_bytes=uncompressed,
        zipped_bytes=len(zipped),
    )


def read_project_id_at(workspace_root: str, app_root: str) -> Optional[str]:
    """Read the working-copy projectId of the app at ``app_root`` without writing.

    The appManifest's ``projectId`` wins; a legacy ``{id, projectId}``
    ``<name>.rrapp`` marker is the fallback. Deploys only forward this id
    as provenance and never stamp it: it is written at creation
    (``create_app_workspace``) and by the editor, so CI and read-only
    checkouts deploy unchanged. Mirrors the TypeScript ``readProjectIdAt``.

    :param workspace_root: The workspace the app folder resolves against.
    :param app_root: The app folder, absolute or workspace-relative.
    :returns: The projectId, or None when the working copy has none.
    :raises ValueError: When the folder is missing or outside the workspace.
    """
    _, app_abs, _ = _resolve_app_root(workspace_root, app_root)
    try:
        with open(os.path.join(app_abs, 'package.json'), 'r', encoding='utf-8') as f:
            manifest = (json.load(f) or {}).get('appManifest') or {}
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(manifest, dict):
        return None
    project_id = manifest.get('projectId')
    if isinstance(project_id, str) and project_id:
        return project_id
    app_id = manifest.get('id')
    if not isinstance(app_id, str) or not app_id:
        return None
    try:
        with open(os.path.join(app_abs, f'{app_id.split(".")[-1]}.rrapp'), 'r', encoding='utf-8') as f:
            legacy = json.load(f)
    except (OSError, ValueError):
        return None
    legacy_id = legacy.get('projectId') if isinstance(legacy, dict) else None
    return legacy_id if isinstance(legacy_id, str) and legacy_id else None
