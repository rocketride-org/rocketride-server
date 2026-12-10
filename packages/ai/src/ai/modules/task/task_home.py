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
A launch's own home folder: what a hosted engine's task gets in place of the operator's.

Which launches: a container or a pod (``launcher.isolated``) keeps its image's
own home, new with each one, hosted or not: the launchers drop the engine's
(``HOST_ONLY_ENV_NAMES``, launcher/docker.py). Of the spawn launches, those of
the engines ``TaskEngine._build_subprocess_env`` builds the hosted environment
for, ``_is_saas_engine() or self._shares_host()``, get the folder and the
model caches below. Today ``TaskEngine._shares_host()`` answers
``_is_saas_engine()``, so ONLY a hosted server's spawn tasks get a home of
their own; a self-hosted server's keep the operator's. "Hosted" below means
exactly that condition.

The engine process runs as the operator's service account, and its HOME,
USERPROFILE, APPDATA, LOCALAPPDATA and XDG_* values name that account's home,
where credential files live (``~/.aws``, ``~/.config/gcloud``, ``~/.netrc``,
``~/.docker/config.json``, ``~/.git-credentials``, a token a CLI cached). A task
of a hosted engine runs a tenant's pipeline code,
so its environment never carries those values (task_engine
``_passing_subprocess_env``): ``TaskEngine._build_subprocess_env`` makes a
fresh, empty folder for the launch instead (``make_task_home``) and points the
home names at it (``task_home_env``), and its temporary-folder names (TMPDIR, TMP
and TEMP) at a ``tmp`` folder inside it, so what the task writes as a temporary
file neither lands beside other launches' nor in the engine's own temporary
folder, and goes with the home; the launch's end removes it, best
effort (``remove_task_home``, from ``TaskEngine._terminated``: a failure is
logged and the folder left for a later server start's sweep).

The folder sits beside the launch's task file, under the system temp folder
the server already writes each task file to (``launcher.subprocess.write_task_file``),
named ``task-home-<task id>-<server pid>-<random>``; ``mkdtemp`` makes it
owner-only on POSIX. A home whose removal failed, or one a killed server
left, is removed by the next server's start-up sweep once it is a day old and
its server is gone (``sweep_stale_task_homes``). The environment keeps a task from being TOLD where the operator's home
is, but for the model caches below; it does not keep it from looking: a process
running as the same account can still open the home by its path. That is the
ops half of keeping a task out of that home (the service account's own
home, file permissions, the container's layout), which is the operator's,
not the server's.

The model caches are the exception (``CONST_MODEL_CACHE_NAMES``,
``model_cache_env``). EasyOCR, DocTR, nltk, Hugging Face and torch download
their models, and uv and pip the wheels ``depends()`` installs, into a folder
under the home unless their own variable names another. Those folders hold
downloaded models and wheels, not credentials, and a task
today finds there what an earlier launch in the same container downloaded; a
fresh home per launch would download every model again on every launch. So
the launch keeps each cache where it is today: the operator's own variable
when it sets one, else the folder its library defaults to under the
OPERATOR's home, read from the server's own environment. Such a path names a
folder under the operator's home, so it tells the task where that home is;
reading the home by that path is what the ops half closes.
"""

from __future__ import annotations

import ntpath
import os
import posixpath
import shutil
import stat
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

from rocketlib import warning

# ==== Constants ==================================================================

#: The names that tell a process where its user's home and temporary folder are, compared case-insensitively. On
#: a hosted engine none of the operator's values passes, by default or by any opt-in (task_engine
#: ``_passing_subprocess_env``); a spawn launch's own take their place (``task_home_env``), and a container or a
#: pod keeps its image's.
CONST_TASK_HOME_NAMES = frozenset(
    {'HOME', 'USERPROFILE', 'HOMEDRIVE', 'HOMEPATH', 'APPDATA', 'LOCALAPPDATA', 'TMPDIR', 'TMP', 'TEMP'}
)

#: The name prefixes of the same kind: the XDG base directories, which default to folders under the home. On a
#: hosted engine no operator's XDG_* value passes (XDG_RUNTIME_DIR, XDG_SESSION_TYPE and the rest
#: included: they describe the operator's login session, which is no task's); the launch's own
#: XDG_CONFIG_HOME, XDG_DATA_HOME, XDG_CACHE_HOME and XDG_STATE_HOME take their place.
CONST_TASK_HOME_PREFIXES = ('XDG_',)

#: The start of a launch home's folder name: ``task-home-<task id>-<server pid>-<random>``, beside the task file's
#: ``task-<task id>-``. The server's pid lets the start-up sweep tell a live server's home from a leftover
CONST_TASK_HOME_PREFIX = 'task-home-'

#: How old a launch home must be, by the newest change anywhere in it, before the start-up sweep removes it
#: (``sweep_stale_task_homes``): a day, as the app builder's scratch sweep. A launch home a live server still uses is
#: skipped whatever its age when its server's pid is running
CONST_TASK_HOME_STALE_SECONDS = 24 * 3600

#: How many entries the sweep reads in one home to find its newest change; a home with more counts as recent
_SWEEP_ENTRY_LIMIT = 100_000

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

#: The temporary-folder names a launch gets, all naming one folder inside its home: TMPDIR is POSIX's, TMP and
#: TEMP Windows'; Python's ``tempfile`` reads all three on every platform, so they are set on every platform. The
#: engine's own values name the temporary folder the server and every other launch on the host write to
_TASK_HOME_TEMP_NAMES: Tuple[str, ...] = ('TMPDIR', 'TMP', 'TEMP')

#: The folder they name, under the home
_TASK_HOME_TEMP: Tuple[str, ...] = ('tmp',)

#: The model-cache variables a hosted launch always carries (``model_cache_env``), a closed list:
#: each names the folder its library downloads models into, and each library defaults it to a folder under the
#: home. Downloaded models, not credentials: the launch keeps each where it is today, under the OPERATOR's home,
#: so launches in one container share what any of them downloaded. Each default, as its library derives it:
#:
#: - ``EASYOCR_MODULE_PATH``: ``~/.EasyOCR`` (easyocr/config.py, which reads EASYOCR_MODULE_PATH, then its
#:   generic fallback name MODULE_PATH, then that default). MODULE_PATH passes only by the operator's opt-in;
#:   when it is passed and EASYOCR_MODULE_PATH is not set, EASYOCR_MODULE_PATH takes its value, so the folder
#:   the operator chose is the one the task reads, not the default
#: - ``DOCTR_CACHE_DIR``: ``~/.cache/doctr`` (doctr/utils/data.py; not XDG_CACHE_HOME)
#: - ``NLTK_DATA``: ``~/nltk_data``; on Windows ``~\nltk_data`` when that folder exists, else
#:   ``%APPDATA%\nltk_data``. nltk.data.path lists NLTK_DATA, then ``~/nltk_data``, then folders under sys.prefix,
#:   then (Windows) ``%APPDATA%\nltk_data``; its downloader writes to the first of those that exists and is
#:   writable, else to ``%APPDATA%\nltk_data`` on Windows and ``~/nltk_data`` elsewhere. nltk skips a NLTK_DATA
#:   folder that does not exist, so the launch's default is made
#: - ``HF_HOME``: ``$XDG_CACHE_HOME/huggingface``, ``~/.cache/huggingface`` without it (huggingface_hub constants)
#: - ``TORCH_HOME``: ``$XDG_CACHE_HOME/torch``, ``~/.cache/torch`` without it (torch.hub)
#: - ``UV_CACHE_DIR``: ``$XDG_CACHE_HOME/uv``, ``~/.cache/uv`` without it; on Windows ``%LOCALAPPDATA%\uv\cache``
#:   (uv; the wheels ``depends()`` installs, torch-sized among them, which the engine image does not pre-set)
#: - ``PIP_CACHE_DIR``: ``$XDG_CACHE_HOME/pip``, ``~/.cache/pip`` without it; on macOS ``~/Library/Caches/pip``
#:   (platformdirs ignores XDG there); on Windows ``%LOCALAPPDATA%\pip\Cache`` (pip, as ``depends()`` bootstraps it)
#:
#: The last two are package caches rather than model caches; they hold downloaded wheels, not credentials, and
#: are kept for the same reason.
#:
#: A value the operator sets passes as given, a relative one included (the task resolves it against its working
#: folder, the engine's, as before). An empty one counts as unset. A value starting with ``~`` is expanded against
#: the OPERATOR's home for the tools that expand it themselves (``_EXPANDS_TILDE``), which would otherwise read the
#: launch's home there; the others take ``~`` literally, as before, and get it as given.
CONST_MODEL_CACHE_NAMES = (
    'EASYOCR_MODULE_PATH',
    'DOCTR_CACHE_DIR',
    'NLTK_DATA',
    'HF_HOME',
    'TORCH_HOME',
    'UV_CACHE_DIR',
    'PIP_CACHE_DIR',
)

#: The model-cache variables whose tool expands a leading ``~`` in the value itself: huggingface_hub
#: (``os.path.expanduser`` on HF_HOME), torch.hub (on TORCH_HOME) and pip (its cache-dir option is
#: ``expanduser``-normalised). nltk, EasyOCR and DocTR use the value as written; uv is not counted, as its
#: expansion of an environment value is not confirmed here, so its value passes as given
_EXPANDS_TILDE = frozenset({'HF_HOME', 'TORCH_HOME', 'PIP_CACHE_DIR'})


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
    such names, so they are not set there. TMPDIR, TMP and TEMP name its
    ``tmp`` folder on every platform, so a temporary file the task makes is
    its own and goes with the home.

    Args:
        home: The launch's home folder (``make_task_home``).
        windows: Lay it out for Windows; None for this process's platform.

    Returns:
        ``{name: path}``, every path at or under ``home``.
    """
    env = {'HOME': home, 'USERPROFILE': home}
    for name, parts in _TASK_HOME_XDG:
        env[name] = os.path.join(home, *parts)
    for name in _TASK_HOME_TEMP_NAMES:
        env[name] = os.path.join(home, *_TASK_HOME_TEMP)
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
    home = tempfile.mkdtemp(prefix=f'{CONST_TASK_HOME_PREFIX}{task_id}-{os.getpid()}-', dir=task_home_root())
    folders = [parts for _, parts in _TASK_HOME_XDG + (_TASK_HOME_WINDOWS if _is_windows(windows) else ())]
    try:
        for parts in [*folders, _TASK_HOME_TEMP]:
            os.makedirs(os.path.join(home, *parts), mode=0o700, exist_ok=True)
    except BaseException:
        remove_task_home(home)
        raise
    return home


# ==== The model caches ============================================================


def operator_home(environ: Optional[Mapping[str, str]] = None, *, windows: Optional[bool] = None) -> str:
    """
    The operator's home, as the server's own environment names it: never the launch's.

    Args:
        environ: The server's environment (default: this process's).
        windows: Read it as Windows does; None for this process's platform.

    Returns:
        USERPROFILE on Windows, HOME elsewhere, when set; else ``os.path.expanduser('~')``.
    """
    environ = os.environ if environ is None else environ
    return environ.get('USERPROFILE' if _is_windows(windows) else 'HOME') or os.path.expanduser('~')


def _is_macos(macos: Optional[bool]) -> bool:
    """
    Whether to derive defaults as on macOS.

    Args:
        macos: The caller's answer, or None for this process's platform.

    Returns:
        ``macos``, or ``sys.platform == 'darwin'`` when it is None.
    """
    return sys.platform == 'darwin' if macos is None else macos


def model_cache_defaults(
    environ: Optional[Mapping[str, str]] = None, *, windows: Optional[bool] = None, macos: Optional[bool] = None
) -> Dict[str, str]:
    """
    The folder each model cache (``CONST_MODEL_CACHE_NAMES``) defaults to under the operator's home.

    Derived as each library derives it (the table at ``CONST_MODEL_CACHE_NAMES``),
    from the server's own environment (``operator_home``, its XDG_CACHE_HOME
    and, on Windows, its APPDATA and LOCALAPPDATA, LOCALAPPDATA falling back to
    where a Windows profile keeps it), so the path is the one a task found
    before its launch had a home of its own. Paths are joined with the target
    platform's own rules (``ntpath`` for Windows, ``posixpath`` otherwise),
    whatever platform runs this. The only filesystem read is whether the
    operator's ``~\\nltk_data`` exists, on Windows.

    Args:
        environ: The server's environment (default: this process's).
        windows: Derive them as on Windows; None for this process's platform.
        macos: Derive them as on macOS; None for this process's platform.

    Returns:
        ``{name: folder}`` for every name in ``CONST_MODEL_CACHE_NAMES``.
    """
    environ = os.environ if environ is None else environ
    windows = _is_windows(windows)
    macos = not windows and _is_macos(macos)
    path = ntpath if windows else posixpath
    home = operator_home(environ, windows=windows)
    cache = environ.get('XDG_CACHE_HOME') or path.join(home, '.cache')
    nltk = path.join(home, 'nltk_data')
    if windows:
        # nltk downloads to ~\nltk_data when it exists (it comes first on its path), else to %APPDATA%\nltk_data
        roaming = environ.get('APPDATA')
        if roaming and not os.path.isdir(nltk):
            nltk = path.join(roaming, 'nltk_data')
        local = environ.get('LOCALAPPDATA') or path.join(home, 'AppData', 'Local')
        uv_cache = path.join(local, 'uv', 'cache')
        pip_cache = path.join(local, 'pip', 'Cache')
    else:
        uv_cache = path.join(cache, 'uv')
        pip_cache = path.join(home, 'Library', 'Caches', 'pip') if macos else path.join(cache, 'pip')
    return {
        'EASYOCR_MODULE_PATH': path.join(home, '.EasyOCR'),
        'DOCTR_CACHE_DIR': path.join(home, '.cache', 'doctr'),
        'NLTK_DATA': nltk,
        'HF_HOME': path.join(cache, 'huggingface'),
        'TORCH_HOME': path.join(cache, 'torch'),
        'UV_CACHE_DIR': uv_cache,
        'PIP_CACHE_DIR': pip_cache,
    }


def _expand_operator_tilde(value: str, home: str, *, windows: bool) -> str:
    """
    A value's leading ``~`` expanded against the OPERATOR's home, as its tool would have before the launch's home.

    Args:
        value: The operator's value, starting with ``~``.
        home: The operator's home (``operator_home``).
        windows: Expand as on Windows (``\\`` is a separator too).

    Returns:
        ``~`` or ``~/rest`` under ``home``; ``~user/rest`` as ``os.path.expanduser`` reads it (that account's
        home, which no HOME names).
    """
    separators = '/\\' if windows else '/'
    if value == '~' or value[1] in separators:
        rest = value[1:].lstrip(separators)
        return (ntpath if windows else posixpath).join(home, rest) if rest else home
    return os.path.expanduser(value)


def _make_cache_folder(path: str) -> None:
    """
    Make a model-cache folder the launch names, best effort: a failure is logged and the launch goes on.

    Args:
        path: The folder.
    """
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as error:
        warning(f'The model cache {path} could not be made ({type(error).__name__}: {error}); its library will skip it')


def _passed_value(passed: Mapping[str, str], name: str) -> str:
    """
    A variable's value in what the task's filter passed, the name matched case-insensitively as the filter matches it.

    Args:
        passed: What the filter passed, names as spelled.
        name: The name, upper-case.

    Returns:
        Its value, or ``''`` when it did not pass.
    """
    for key, value in passed.items():
        if key.upper() == name:
            return value
    return ''


def model_cache_env(
    environ: Optional[Mapping[str, str]] = None,
    *,
    passed: Optional[Mapping[str, str]] = None,
    windows: Optional[bool] = None,
    macos: Optional[bool] = None,
) -> Dict[str, str]:
    """
    The model-cache variables a hosted launch gets set, so each cache stays where it is today.

    A variable the server's environment sets passes to the task unchanged,
    through the task's filter, and is not returned: a relative value too (the
    task resolves it against its working folder, the engine's, as before),
    and one starting with ``~`` for a tool that takes ``~`` literally. A
    ``~`` value for a tool that expands it itself (``_EXPANDS_TILDE``) is
    returned expanded against the OPERATOR's home, which the tool would
    otherwise read as the launch's. A variable unset or set empty is returned
    set to its library's default under the operator's home
    (``model_cache_defaults``), so the task reads and fills the folder it did
    before its launch had a home of its own, never the launch's fresh one.
    One exception: EASYOCR_MODULE_PATH unset or empty, while the filter
    passed a non-empty MODULE_PATH (EasyOCR's fallback name, passed only by
    the operator's opt-in), is returned set to MODULE_PATH's value as given,
    so EasyOCR keeps the folder the operator chose. Of the defaults only
    NLTK_DATA's folder is made here (nltk skips a search folder that does not
    exist; the other libraries make their own), best effort.

    Args:
        environ: The server's environment (default: this process's).
        passed: What the task's filter passed (``filter_subprocess_env``), read for MODULE_PATH; None for nothing.
        windows: Derive the defaults as on Windows; None for this process's platform.
        macos: Derive the defaults as on macOS; None for this process's platform.

    Returns:
        ``{name: folder}`` for the names to set over what the filter passed.
    """
    environ = os.environ if environ is None else environ
    windows = _is_windows(windows)
    home = operator_home(environ, windows=windows)
    env: Dict[str, str] = {}
    for name, folder in model_cache_defaults(environ, windows=windows, macos=macos).items():
        value = environ.get(name)
        if not value:
            env[name] = folder
        elif name in _EXPANDS_TILDE and value.startswith('~'):
            env[name] = _expand_operator_tilde(value, home, windows=windows)
    # EasyOCR reads EASYOCR_MODULE_PATH before MODULE_PATH, so a default there would hide the opted-in folder
    module_path = _passed_value(passed or {}, 'MODULE_PATH')
    if module_path and 'EASYOCR_MODULE_PATH' in env:
        env['EASYOCR_MODULE_PATH'] = module_path
    if 'NLTK_DATA' in env:
        _make_cache_folder(env['NLTK_DATA'])
    return env


def _is_link_status(status: os.stat_result) -> bool:
    """
    Whether an ``lstat`` result is a link: a symlink, or on Windows any reparse point (a junction among them).

    Args:
        status: The entry's ``os.lstat`` (or ``DirEntry.stat(follow_symlinks=False)``) result.

    Returns:
        True for a link, which is removed as itself and never followed, chmodded through or descended into.
    """
    reparse = getattr(status, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
    return stat.S_ISLNK(status.st_mode) or bool(reparse)


def _is_link(path: str) -> bool:
    """
    Whether ``path`` is a link now (``_is_link_status``); a path that cannot be read counts as one, so it is left alone.

    Args:
        path: The entry.

    Returns:
        True for a link or an entry that cannot be read.
    """
    try:
        return _is_link_status(os.lstat(path))
    except OSError:
        return True


def _open_up(folder: str) -> None:
    """
    Give the owner read, write and search on a real folder, never through a link.

    The task may have taken them away (``chmod 500`` on a folder in its
    home), which would leave the folder's entries undeletable. The folder is
    checked to be no link immediately before; a link is left as it is.

    Args:
        folder: A folder inside a launch's home.
    """
    if not _is_link(folder):
        os.chmod(folder, stat.S_IRWXU)


def _open_up_tree(home: str) -> None:
    """
    Open up every real folder under ``home`` (``_open_up``) before it is removed, never descending through a link.

    A folder the task made unreadable or unwritable (``chmod 000`` or ``500``)
    could otherwise not be listed or emptied. The walk is its own, on
    ``lstat`` results, so a symlink or a junction inside the home is never
    entered, whatever the Python version's ``os.walk`` does with junctions.
    Best effort: a folder that cannot be opened up is left to the removal,
    which reports what it cannot remove.

    Args:
        home: The launch's home, already known to be a real folder.
    """
    pending = [home]
    while pending:
        folder = pending.pop()
        try:
            _open_up(folder)
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        status = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(status.st_mode) and not _is_link_status(status):
                        pending.append(entry.path)
        except OSError:
            continue


def _retry_removal(function: Callable[..., Any], path: str, error: Any) -> None:
    """
    ``shutil.rmtree``'s error handler: retry a removal the entry's permissions refused, once, without following a link.

    Only an ``unlink`` or ``rmdir`` that failed for permission (EACCES or
    EPERM) is retried. Deleting an entry takes write and search on the folder
    that holds it, so that PARENT folder is opened up (``_open_up``: never
    through a link); on Windows the entry's own read-only attribute is cleared
    too (``FILE_ATTRIBUTE_READONLY`` sits on the entry itself there), on a
    link only where ``os.lchmod`` can do it without following it. Nothing is
    ever chmodded on POSIX but a real folder of the home, so a link the task
    planted to a file outside never has that file's mode changed.

    Args:
        function: The call that failed (``os.unlink``, ``os.rmdir``, ...).
        path: The path it failed on.
        error: The failure: the exception (``onexc``) or ``sys.exc_info()`` (``onerror``).

    Raises:
        OSError: The failure itself when it is not one to retry, or the retry's own.
    """
    failure = error[1] if isinstance(error, tuple) else error
    if isinstance(failure, FileNotFoundError):
        return
    if function not in (os.unlink, os.remove, os.rmdir) or not isinstance(failure, PermissionError):
        raise failure
    _open_up(os.path.dirname(path))
    if os.name == 'nt':
        if not _is_link(path):
            os.chmod(path, stat.S_IWRITE)
        elif hasattr(os, 'lchmod'):
            os.lchmod(path, stat.S_IWRITE)
    function(path)


#: ``shutil.rmtree``'s error-handler keyword: ``onexc`` from Python 3.12, where ``onerror`` is deprecated
_RMTREE_HANDLER = 'onexc' if sys.version_info >= (3, 12) else 'onerror'


def remove_task_home(home: str) -> bool:
    """
    Remove a launch's home folder and everything in it; never raises.

    A home the task replaced with a link (a symlink, or a junction on Windows)
    is removed as the link, never by following it. Inside the folder, links
    are removed as links by ``shutil.rmtree`` itself (it treats a junction as
    one too), every real folder is first opened up to its owner without
    descending through a link (``_open_up_tree``), and a removal a permission
    still refuses is retried once (``_retry_removal``); no chmod ever goes
    through a link. A folder that is already gone counts as removed. A
    failure is logged, naming the folder, and the folder left (the next
    server's start-up sweep, ``sweep_stale_task_homes``, tries again once it
    is old).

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

        # Step 2: a link is removed as the link (unlink takes a symlink, and on Windows a directory link or
        # junction too; rmdir is the fallback for a directory reparse point it does not take)
        if _is_link_status(status):
            try:
                os.unlink(home)
            except OSError:
                os.rmdir(home)
            return True

        # Step 3: every real folder opened up to its owner, then the folder and everything in it
        _open_up_tree(home)
        shutil.rmtree(home, **{_RMTREE_HANDLER: _retry_removal})
        return True
    except Exception as error:
        warning(f'The launch home {home} could not be removed ({type(error).__name__}: {error}); it is left behind')
        return False


# ==== The start-up sweep ==========================================================


def _owner_pid(name: str) -> Optional[int]:
    """
    The pid of the server that made a launch home, read from its name (``task-home-<task id>-<pid>-<random>``).

    Args:
        name: The folder's name.

    Returns:
        The pid, or None when the name carries none.
    """
    parts = name.rsplit('-', 2)
    return int(parts[1]) if len(parts) == 3 and parts[1].isdigit() else None


def _server_running(pid: Optional[int]) -> bool:
    """
    Whether the server that made a launch home may still be using it.

    Args:
        pid: Its pid (``_owner_pid``), or None.

    Returns:
        True for this process and for a running process of that pid (a pid
        reused by another process reads as running, which only keeps the home
        longer); False when the name carries no pid or no such process runs.
    """
    if pid is None:
        return False
    if pid == os.getpid():
        return True
    try:
        import psutil

        return psutil.pid_exists(pid)
    except Exception:
        return True


def _newest_change(home: str) -> float:
    """
    When anything in a launch home last changed: the newest mtime of the folder and every entry under it.

    A folder's own mtime changes only when an entry directly in it is added,
    removed or renamed, so a home whose task writes only deep inside it would
    look old by its top folder alone; every entry is read instead, on
    ``lstat`` results, never through a link. A home with more entries than
    ``_SWEEP_ENTRY_LIMIT`` counts as changed now, so it is kept.

    Args:
        home: The launch home, a real folder.

    Returns:
        The newest mtime, in seconds since the epoch.

    Raises:
        OSError: If the home itself cannot be read.
    """
    newest = os.lstat(home).st_mtime
    pending = [home]
    seen = 0
    while pending:
        folder = pending.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    seen += 1
                    if seen > _SWEEP_ENTRY_LIMIT:
                        return float('inf')
                    try:
                        status = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    newest = max(newest, status.st_mtime)
                    if stat.S_ISDIR(status.st_mode) and not _is_link_status(status):
                        pending.append(entry.path)
        except OSError:
            continue
    return newest


def sweep_stale_task_homes(
    root: Optional[str] = None, *, max_age: float = CONST_TASK_HOME_STALE_SECONDS, now: Optional[float] = None
) -> List[str]:
    """
    Remove the launch homes a previous server left behind; never raises.

    A home is left when its server was killed before the launch ended, or when
    its removal failed (on Windows, a file a process that outlived the task
    still holds open: the runtime ends only the task's own process). Only the
    root launch homes are made under (``task_home_root``) is read, and in it
    only real folders whose name starts with ``CONST_TASK_HOME_PREFIX``; a
    link of that name is no home of this server's and is left, and on POSIX
    so is a folder another account owns. Such a folder is removed when its
    server is gone (``_server_running``) AND nothing in it has changed for
    ``max_age`` (``_newest_change``), by ``remove_task_home``, which never
    descends through a link. Each removal, and each failure, is logged.

    Args:
        root: The folder to sweep (default: ``task_home_root()``).
        max_age: How long, in seconds, a home must be unchanged.
        now: The time to measure age from (default: now).

    Returns:
        The homes removed.
    """
    root = task_home_root() if root is None else root
    now = time.time() if now is None else now
    removed: List[str] = []
    try:
        with os.scandir(root) as listing:
            candidates = [entry for entry in listing if entry.name.startswith(CONST_TASK_HOME_PREFIX)]
    except OSError as error:
        warning(f'The launch homes under {root} could not be read for the start-up sweep ({type(error).__name__})')
        return removed

    for entry in candidates:
        try:
            # Step 1: a real folder of this account's, never a link of that name
            status = entry.stat(follow_symlinks=False)
            if not stat.S_ISDIR(status.st_mode) or _is_link_status(status):
                continue
            if hasattr(os, 'getuid') and status.st_uid != os.getuid():
                continue

            # Step 2: its server gone, and nothing in it changed for max_age
            if _server_running(_owner_pid(entry.name)):
                continue
            if now - _newest_change(entry.path) < max_age:
                continue

            # Step 3: removed as any launch home is
            if remove_task_home(entry.path):
                removed.append(entry.path)
                warning(f'Removed the launch home {entry.path}, which a previous server left behind')
        except Exception as error:
            warning(f'The launch home {entry.path} was not swept ({type(error).__name__}: {error})')
    return removed


def start_task_home_sweep() -> threading.Thread:
    """
    Run ``sweep_stale_task_homes`` once, on a daemon thread of its own, so the server's start never waits on it.

    Returns:
        The thread, started.
    """
    thread = threading.Thread(target=sweep_stale_task_homes, name='rr-task-home-sweep', daemon=True)
    thread.start()
    return thread
