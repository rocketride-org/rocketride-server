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
A launch's own home folder: what a hosted or shared-host engine's task gets in place of the operator's (R455).

The engine process runs as the operator's service account, and its HOME,
USERPROFILE, APPDATA, LOCALAPPDATA and XDG_* values name that account's home,
where credential files live (``~/.aws``, ``~/.config/gcloud``, ``~/.netrc``,
``~/.docker/config.json``, ``~/.git-credentials``, a token a CLI cached). A task
of a hosted engine, or one on the engine's host, runs a tenant's pipeline code,
so its environment never carries those values (task_engine
``_passing_subprocess_env``): ``TaskEngine._build_subprocess_env`` makes a
fresh, empty folder for the launch instead (``make_task_home``) and points the
home names at it (``task_home_env``), and the launch's end removes it
(``remove_task_home``, from ``TaskEngine._terminated``).

The folder sits beside the launch's task file, under the system temp folder
the server already writes each task file to (``launcher.subprocess.write_task_file``),
named ``task-home-<task id>-<random>``; ``mkdtemp`` makes it owner-only on
POSIX. The environment keeps a task from being TOLD where the operator's home
is; it does not keep it from looking: a process running as the same account can
still open the home by its path. That is the ops half of R455 (the service
account's own home, file permissions, the container's layout), which is the
operator's, not the server's.
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
import tempfile
from typing import Any, Callable, Dict, Optional, Tuple

from rocketlib import warning

# ==== Constants ==================================================================

#: The names that tell a process where its user's home is, compared case-insensitively. On a hosted or
#: shared-host engine none of the operator's values passes, by default or by any opt-in (task_engine
#: ``_passing_subprocess_env``); the launch's own take their place (``task_home_env``).
CONST_TASK_HOME_NAMES = frozenset({'HOME', 'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH', 'APPDATA', 'LOCALAPPDATA'})

#: The name prefixes of the same kind: the XDG base directories, which default to folders under the home. On a
#: hosted or shared-host engine no operator's XDG_* value passes (XDG_RUNTIME_DIR, XDG_SESSION_TYPE and the rest
#: included: they describe the operator's login session, which is no task's); the launch's own
#: XDG_CONFIG_HOME, XDG_DATA_HOME, XDG_CACHE_HOME and XDG_STATE_HOME take their place.
CONST_TASK_HOME_PREFIXES = ('XDG_',)

#: The start of a launch home's folder name: ``task-home-<task id>-<random>``, beside the task file's ``task-<task id>-``
CONST_TASK_HOME_PREFIX = 'task-home-'

#: The XDG base directories a launch gets, at the folders the XDG specification defaults them to under the home,
#: so a program that reads ``~/.cache`` without asking XDG_CACHE_HOME lands in the same folder as one that asks
_TASK_HOME_XDG: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ('XDG_CONFIG_HOME', ('.config',)),
    ('XDG_DATA_HOME', ('.local', 'share')),
    ('XDG_CACHE_HOME', ('.cache',)),
    ('XDG_STATE_HOME', ('.local', 'state')),
)

#: The Windows application-data folders a launch gets, where a Windows profile keeps them under the home
_TASK_HOME_WINDOWS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ('APPDATA', ('AppData', 'Roaming')),
    ('LOCALAPPDATA', ('AppData', 'Local')),
)


# ==== The folder ==================================================================


def task_home_root() -> str:
    """
    The folder launch homes are made under: the system temp folder, where the server writes each task file.

    Returns:
        ``tempfile.gettempdir()``.
    """
    return tempfile.gettempdir()


def _is_windows(windows: Optional[bool]) -> bool:
    """
    Whether to lay a home out for Windows.

    Args:
        windows: The caller's answer, or None for this process's platform.

    Returns:
        ``windows``, or ``os.name == 'nt'`` when it is None.
    """
    return os.name == 'nt' if windows is None else windows


def task_home_env(home: str, *, windows: Optional[bool] = None) -> Dict[str, str]:
    """
    The home names a launch's environment carries, all pointing into its own folder.

    HOME and USERPROFILE name the folder on every platform (git, ssh and most
    POSIX tools read HOME on Windows too; Python's ``expanduser`` reads
    USERPROFILE there). The XDG base directories name its ``.config``,
    ``.local/share``, ``.cache`` and ``.local/state``. On Windows, APPDATA and
    LOCALAPPDATA name its ``AppData\\Roaming`` and ``AppData\\Local``, and
    HOMEDRIVE and HOMEPATH are set to the folder's drive and the rest of its
    path, so a program that builds the home from those two lands in the folder
    too; leaving them out would send such a program to the operating system's
    own record of the account's profile, the operator's home. POSIX has no
    such names, so they are not set there.

    Args:
        home: The launch's home folder (``make_task_home``).
        windows: Lay it out for Windows; None for this process's platform.

    Returns:
        ``{name: path}``, every path at or under ``home``.
    """
    env = {'HOME': home, 'USERPROFILE': home}
    for name, parts in _TASK_HOME_XDG:
        env[name] = os.path.join(home, *parts)
    if _is_windows(windows):
        for name, parts in _TASK_HOME_WINDOWS:
            env[name] = os.path.join(home, *parts)
        drive, path = os.path.splitdrive(home)
        env['HOMEDRIVE'] = drive
        env['HOMEPATH'] = path
    return env


def make_task_home(task_id: str, *, windows: Optional[bool] = None) -> str:
    """
    Make a fresh, empty home folder for one engine launch, with the folders ``task_home_env`` names inside it.

    Args:
        task_id: The task's id, part of the folder's name.
        windows: Lay it out for Windows; None for this process's platform.

    Returns:
        The new folder's path.

    Raises:
        OSError: If the folder or one inside it cannot be made; what was made is removed first.
    """
    home = tempfile.mkdtemp(prefix=f'{CONST_TASK_HOME_PREFIX}{task_id}-', dir=task_home_root())
    folders = _TASK_HOME_XDG + (_TASK_HOME_WINDOWS if _is_windows(windows) else ())
    try:
        for _, parts in folders:
            os.makedirs(os.path.join(home, *parts), mode=0o700, exist_ok=True)
    except BaseException:
        remove_task_home(home)
        raise
    return home


def _clear_read_only(function: Callable[..., Any], path: str, _error: Any) -> None:
    """
    ``shutil.rmtree``'s error handler: clear a read-only bit (Windows refuses to delete such a file) and retry once.

    Args:
        function: The call that failed (``os.unlink``, ``os.rmdir``, ...).
        path: The path it failed on.
        _error: The failure, unused.

    Raises:
        OSError: If the retry fails too.
    """
    os.chmod(path, stat.S_IWRITE)
    function(path)


#: ``shutil.rmtree``'s error-handler keyword: ``onexc`` from Python 3.12, where ``onerror`` is deprecated
_RMTREE_HANDLER = 'onexc' if sys.version_info >= (3, 12) else 'onerror'


def remove_task_home(home: str) -> bool:
    """
    Remove a launch's home folder and everything in it; never raises.

    A home the task replaced with a link (a symlink, or a junction on Windows)
    is removed as the link, never by following it; links inside the folder are
    removed as links by ``shutil.rmtree`` itself. A folder that is already
    gone counts as removed. A failure is logged, naming the folder, and left.

    Args:
        home: The folder ``make_task_home`` made.

    Returns:
        True when the folder is gone, False when it could not be removed.
    """
    try:
        # Step 1: what is there now, without following a link the task may have put in its place
        try:
            status = os.lstat(home)
        except FileNotFoundError:
            return True
        reparse = os.name == 'nt' and bool(
            getattr(status, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
        )

        # Step 2: a link is removed as the link (unlink takes a symlink, and on Windows a directory link or
        # junction too; rmdir is the fallback for a directory reparse point it does not take)
        if stat.S_ISLNK(status.st_mode) or reparse:
            try:
                os.unlink(home)
            except OSError:
                os.rmdir(home)
            return True

        # Step 3: the folder and everything in it
        shutil.rmtree(home, **{_RMTREE_HANDLER: _clear_read_only})
        return True
    except Exception as error:
        warning(f'The launch home {home} could not be removed ({type(error).__name__}: {error}); it is left behind')
        return False
