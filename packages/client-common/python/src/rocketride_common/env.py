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
Workspace ``.env`` handling shared by RocketRide client front-ends.

The reader loads the workspace ``.env`` into ``os.environ`` without
overriding the real environment (real environment wins). The writer is
line-preserving: credential updates rewrite only the keys they own and
leave every other line of the user's ``.env`` (comments, unrelated
variables, ordering) untouched.

Behavioral twin of ``client-common/typescript``'s ``env.ts`` — changes
here must be mirrored there.
"""

import os
import stat
import subprocess
from typing import Dict, Mapping, Optional, Tuple

from .atomic_write import write_file_atomic

# The two connection pairs the clients read and write
ENV_DEV_URI = 'ROCKETRIDE_URI'
ENV_DEV_APIKEY = 'ROCKETRIDE_APIKEY'
ENV_DEPLOY_URI = 'ROCKETRIDE_DEPLOY_URI'
ENV_DEPLOY_APIKEY = 'ROCKETRIDE_DEPLOY_APIKEY'

# The connection settings for which an empty value in the environment is never the setting: a blank one is
# unset, so the workspace .env fills it. The rule is not general: for any other variable an empty value can be
# the setting (a blank proxy variable is no proxy), so the environment's blank stands there.
BLANK_IS_UNSET_NAMES = frozenset({ENV_DEV_URI, ENV_DEV_APIKEY, ENV_DEPLOY_URI, ENV_DEPLOY_APIKEY})

# The standard hard-stop message for a missing deploy pair
NO_DEPLOY_TARGET_MESSAGE = 'No deployment target configured. Set ROCKETRIDE_DEPLOY_URI / ROCKETRIDE_DEPLOY_APIKEY (or pass --uri/--apikey) - the development connection is never a deploy fallback.'

# The standard hard-stop message for a deploy target URI with no deploy API key
NO_DEPLOY_APIKEY_MESSAGE = 'No deployment API key configured. Set ROCKETRIDE_DEPLOY_APIKEY (or pass --apikey) - the development key is never a deploy fallback.'


def parse_env_line(line: str) -> Optional[Tuple[str, str]]:
    """
    Parse one ``.env`` line into a key/value pair.

    Supports ``KEY=VALUE``, an optional ``export `` prefix, single or
    double quotes around the value, and ``#`` comment lines.

    Args:
        line: Raw line from the file.

    Returns:
        The parsed (key, value) pair, or None for non-assignment lines.
    """
    stripped = line.strip()
    if not stripped or stripped.startswith('#'):
        return None
    if stripped.startswith('export '):
        stripped = stripped[7:].strip()
    eq = stripped.find('=')
    if eq <= 0:
        return None
    key = stripped[:eq].strip()
    value = stripped[eq + 1 :].strip()
    # Strip one matching pair of surrounding quotes
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        value = value[1:-1]
    return key, value


def read_dot_env(cwd: Optional[str] = None, environ: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """
    The variables ``<cwd>/.env`` sets over ``environ``, by the loader's own rule.

    This is the loader's reader: ``load_dot_env`` applies what it returns to
    ``os.environ``, so a check that reads the file through it (with no
    ``environ``: the file alone) resolves a repeated key exactly as every
    command loads it. An assignment fills a variable that is unset, and a
    connection setting (``BLANK_IS_UNSET_NAMES``) that is blank; so of a
    repeated key the first assignment counts, and for a connection setting
    the first non-blank one.

    Args:
        cwd: Directory holding the ``.env`` file (default: os.getcwd()).
        environ: The variables already set (default: none).

    Returns:
        The variables the file sets, empty when there is no file.
    """
    env_path = os.path.join(cwd or os.getcwd(), '.env')
    base = environ if environ is not None else {}
    values: Dict[str, str] = {}
    if not os.path.isfile(env_path):
        return values
    # step: parse every assignment line; it fills a variable that is unset, or a connection setting that is
    # blank, counting the file's own earlier assignments, as a loop setting each line into the environment would
    with open(env_path, 'r', encoding='utf-8') as f:
        for line in f:
            pair = parse_env_line(line)
            if pair is None:
                continue
            current = values[pair[0]] if pair[0] in values else base.get(pair[0])
            if current is None or (pair[0] in BLANK_IS_UNSET_NAMES and not current.strip()):
                values[pair[0]] = pair[1]
    return values


def load_dot_env(cwd: Optional[str] = None) -> None:
    """
    Load ``<cwd>/.env`` into ``os.environ`` without overriding variables
    the real environment already defines (real environment wins).

    A connection setting (``BLANK_IS_UNSET_NAMES``) the environment sets to
    nothing, or to whitespace alone, is unset: the file fills it, so a blank
    ``ROCKETRIDE_APIKEY=`` in a shell never hides the key the ``.env`` holds.
    Any other variable the environment sets stands, even when empty.

    Args:
        cwd: Directory holding the ``.env`` file (default: os.getcwd()).
    """
    # step: the reader decides what the file sets over the environment; this only applies it
    os.environ.update(read_dot_env(cwd, os.environ))


def _git_probe_env() -> Dict[str, str]:
    """
    The environment the git probes below run in: this process's, without any ``GIT_*`` variable.

    ``load_dot_env`` copies every key of the workspace ``.env`` into this
    process, so a ``.env`` (or a shell) that sets ``GIT_INDEX_FILE``,
    ``GIT_DIR``, ``GIT_WORK_TREE``, ``GIT_CEILING_DIRECTORIES`` and the like
    would make git answer for another index or repository than the one this
    folder is in. No ``GIT_*`` variable is needed to ask about the folder's
    own repository, so all of them are left out. ``LC_ALL=C`` keeps git's
    messages in English, since one of them is read.

    Returns:
        The child environment for a git probe.
    """
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith('GIT_')}
    env.pop('LANGUAGE', None)
    env['LC_ALL'] = 'C'
    env['LANG'] = 'C'
    return env


def _inside_git_work_tree(folder: str, env: Mapping[str, str]) -> Optional[bool]:
    """
    Whether ``folder`` is inside a git work tree, by ``git rev-parse --is-inside-work-tree``.

    Exit 0 answers by its output: ``true`` is inside (True), anything else
    (the ``.git`` folder itself, a bare repository) is not (False). Git exits
    128 both when it found no repository and when it found one it could not
    read (a config it cannot parse, the dubious-ownership refusal), so the
    exit code cannot tell them apart; the message does. Only git's own
    discovery message, ``not a git repository (or any ...``, printed when it
    walked up from the folder and found nothing, answers False. Every other
    failure is no answer (None): an unrecognised message can only refuse a
    write, never allow one.

    Args:
        folder: The directory to ask about.
        env: The child environment (``_git_probe_env``).

    Returns:
        True inside a work tree, False outside any, None when git gave no answer.

    Raises:
        FileNotFoundError: git is not installed.
        OSError: git could not be started.
        subprocess.SubprocessError: git timed out.
    """
    inside = subprocess.run(
        ['git', 'rev-parse', '--is-inside-work-tree'],
        cwd=folder,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        timeout=10,
    )
    if inside.returncode == 0:
        return (inside.stdout or '').strip() == 'true'
    if 'not a git repository (or any ' in (inside.stderr or '').lower():
        return False
    return None


def dot_env_stageable_by_git(cwd: Optional[str] = None) -> Optional[bool]:
    """
    Whether an ordinary ``git add`` would stage ``<cwd>/.env``: it is in a work tree and no rule ignores it.

    A line ``.env`` in ``.gitignore`` does not settle this: a later ``!.env``,
    or a rule in another exclude file, re-includes the file. ``git
    check-ignore -q .env`` is git's own answer over every rule: exit 0 is
    ignored (False here), exit 1 is not ignored (True), and any other exit
    code or a timeout is unknown (None), which a caller treats as refusing
    the write. Git missing, or a folder outside any work tree, answers False:
    nothing there can stage the file. Asked like the tracked check, without
    the ``GIT_*`` variables of this process.

    Args:
        cwd: Directory holding the ``.env`` file (default: os.getcwd()).

    Returns:
        True when git would stage the file, False when git ignores it or
        there is no repository, None when git could not be asked.
    """
    folder = cwd or os.getcwd()
    env = _git_probe_env()
    try:
        # step: outside a work tree nothing can stage the file; no answer stays no answer
        inside = _inside_git_work_tree(folder, env)
        if not inside:
            return inside
        # step: check-ignore exits 0 for an ignored path and 1 for one no rule ignores
        checked = subprocess.run(
            ['git', 'check-ignore', '-q', '--', '.env'],
            cwd=folder,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
    except FileNotFoundError:
        # git is not installed: there is no repository to stage the file
        return False
    except (OSError, subprocess.SubprocessError):
        # git did not answer (a timeout, or it could not be started): whether the file is ignored is unknown
        return None
    # step: only the two documented exit codes are an answer
    if checked.returncode == 0:
        return False
    if checked.returncode == 1:
        return True
    return None


def dot_env_tracked_by_git(cwd: Optional[str] = None) -> Optional[bool]:
    """
    Whether git tracks ``<cwd>/.env``, so a key written into it would go out with the next commit.

    Git missing, or a folder git says is outside any work tree
    (``_inside_git_work_tree``), answers False; a repository check that
    failed any other way is unknown (None). Inside a work tree,
    ``git ls-files --error-unmatch .env`` decides: exit 0 is tracked (True),
    exit 1 is not tracked (False), and any other exit code or a timeout is
    unknown (None), which a caller treats as refusing the write. Both
    questions are asked without the ``GIT_*`` variables of this process
    (``_git_probe_env``), so they answer for this folder's own repository.

    Args:
        cwd: Directory holding the ``.env`` file (default: os.getcwd()).

    Returns:
        True when git tracks the file, False when it does not or there is no
        repository, None when git could not be asked.
    """
    folder = cwd or os.getcwd()
    env = _git_probe_env()
    try:
        # step: a folder outside a work tree has nothing that could commit the file; no answer stays no answer
        inside = _inside_git_work_tree(folder, env)
        if not inside:
            return inside
        # step: --error-unmatch exits 1 for a path git does not track; any other failure is no answer
        listed = subprocess.run(
            ['git', 'ls-files', '--error-unmatch', '--', '.env'],
            cwd=folder,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
        )
    except FileNotFoundError:
        # git is not installed: there is no repository to commit the file
        return False
    except (OSError, subprocess.SubprocessError):
        # git did not answer (a timeout, or it could not be started): whether the file is tracked is unknown
        return None
    # step: only the two documented exit codes are an answer
    if listed.returncode == 0:
        return True
    if listed.returncode == 1:
        return False
    return None


def write_dot_env(updates: Dict[str, str], cwd: Optional[str] = None) -> str:
    """
    Update keys in ``<cwd>/.env``, preserving every other line verbatim.

    Existing assignments to the given keys are rewritten in place, keeping
    an ``export `` prefix; keys with no existing assignment are appended at
    the end. The file keeps its line ending (CRLF when it has one).

    A key or value holding a line break (or NUL) is refused, since it would
    add a line, and so a variable, to the file. A ``.env`` that is a symbolic
    link is refused too: writing through it would put the key into whatever
    file it points at, outside the workspace or into a tracked file.

    The file is written atomically (``write_file_atomic``): a temporary file
    beside it, flushed to disk and renamed over it, so a reader never sees it
    half written and a failed write or a crash leaves the old file whole. A new file is readable by its owner only (0600) where the
    platform has POSIX permissions; an existing file keeps its mode.

    Args:
        updates: Key/value pairs to persist.
        cwd: Directory holding the ``.env`` file (default: os.getcwd()).

    Returns:
        The path of the file written.

    Raises:
        ValueError: A key or value holds a line break, or ``.env`` is a symbolic link.
    """
    folder = cwd or os.getcwd()
    env_path = os.path.join(folder, '.env')

    # step: a line break in a key or value would write a second assignment, so it is refused, never escaped
    for key, value in updates.items():
        if any(c in key or c in value for c in ('\r', '\n', '\0')):
            raise ValueError(f'The key or value for {key!r} holds a line break, so nothing was written to {env_path}.')

    # step: a symbolic link is never written through (lstat does not follow it)
    try:
        existing = os.lstat(env_path)
    except FileNotFoundError:
        existing = None
    if existing is not None and stat.S_ISLNK(existing.st_mode):
        raise ValueError(
            f'{env_path} is a symbolic link, so nothing was written to it (the key would go into the file it '
            'points at). Replace it with a regular file, then try again.'
        )

    pending = dict(updates)
    content = ''
    if existing is not None:
        with open(env_path, 'r', encoding='utf-8', newline='') as f:
            content = f.read()
    eol = '\r\n' if '\r\n' in content else '\n'
    lines = content.splitlines()

    # step: rewrite lines that assign one of the updated keys, keeping an ``export `` prefix
    output = []
    for line in lines:
        pair = parse_env_line(line)
        if pair and pair[0] in pending:
            prefix = 'export ' if line.strip().startswith('export ') else ''
            output.append(f'{prefix}{pair[0]}={pending.pop(pair[0])}')
        else:
            output.append(line)

    # step: append keys that had no existing assignment
    if pending:
        while output and not output[-1].strip():
            output.pop()
        for key, value in pending.items():
            output.append(f'{key}={value}')

    # step: write it whole beside the .env and rename it over it. The temporary file is created 0600 (it holds
    # credentials) and takes an existing file's mode; its name (``.env.<pid>-<hex>.tmp``) is one
    # GITIGNORE_ENTRIES ignores. Windows takes only the read-only bit from a mode, which 0600 leaves clear
    write_file_atomic(
        env_path,
        (eol.join(output) + eol).encode('utf-8'),
        temp_suffix='.tmp',
        mode=0o600,
        chmod=stat.S_IMODE(existing.st_mode) if existing is not None else None,
    )
    return env_path
