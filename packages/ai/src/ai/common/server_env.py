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

"""
The server's own settings live under ``RR_*``; ``ROCKETRIDE_*`` is not theirs.

``ROCKETRIDE_*`` is what clients read (the SDKs, the CLIs and the extension
take ``ROCKETRIDE_URI`` and ``ROCKETRIDE_APIKEY``), so a setting the server
reads for itself is an ``RR_*`` name and the two never mix. No pipeline reads
either: a ``${ROCKETRIDE_*}`` in a pipeline is text nothing fills.

A retired spelling of a server setting is a hard error at startup, never a
fallback, as ``STORE_URL`` -> ``RR_STORE_URL`` is (``ai.account.store``): a
fallback is never removed, and a value the operator set that the server
silently ignored would be worse than refusing to start. Most retired spellings
are ``ROCKETRIDE_*`` names; ``MEDIA_TOOLKIT_FFMPEG`` is not, but it too was a
setting tasks read from their environment, which the server now reads as
``RR_MEDIA_FFMPEG`` and hands them on the command line.

Settings a task needs (the OAuth broker, the media toolkit's FFmpeg) are read
here, from the server's own environment, and reach the task as command-line
flags (``ai.modules.task.launcher.base.task_argv``, rocketlib's ``hosting``):
a node reads its connection and its config, never an environment variable.
"""

import os
from typing import Mapping, Optional
from urllib.parse import urlsplit

# ==== Constants ==================================================================

#: Each retired spelling of a server setting (a ``ROCKETRIDE_*`` name, or a bare name a node once read) and the
#: ``RR_*`` setting that replaced it.
RENAMED_SETTINGS = {
    'ROCKETRIDE_MOCK': 'RR_MOCK',
    # The data-core provisioner the server calls for tenant databases
    'ROCKETRIDE_DB_BROKER_URL': 'RR_DB_BROKER_URL',
    'ROCKETRIDE_DB_BROKER_TOKEN': 'RR_DB_BROKER_TOKEN',
    # The media toolkit's FFmpeg and its encode bound, which the media nodes read from their
    # environment; the server now reads them and passes --media-ffmpeg / --media-ffmpeg-timeout
    'MEDIA_TOOLKIT_FFMPEG': 'RR_MEDIA_FFMPEG',
    'ROCKETRIDE_MEDIA_FFMPEG_TIMEOUT': 'RR_MEDIA_FFMPEG_TIMEOUT',
    # The engine's crash-reporting overrides on Linux, which the engine and each task's engine read as they start
    'ROCKETRIDE_CRASHPAD_HANDLER': 'RR_CRASHPAD_HANDLER',
    'ROCKETRIDE_CRASHDB_DIR': 'RR_CRASHDB_DIR',
}

#: The settings the server hands every task as a command-line flag (rocketlib's ``hosting`` reads them).
OAUTH_BROKER_SETTING = 'RR_OAUTH_BROKER_URL'
MEDIA_FFMPEG_SETTING = 'RR_MEDIA_FFMPEG'
MEDIA_FFMPEG_TIMEOUT_SETTING = 'RR_MEDIA_FFMPEG_TIMEOUT'


# ==== The startup check ==========================================================


def check_server_environment(environ: Optional[Mapping[str, str]] = None, *, hosted: bool = False) -> None:
    """
    Refuse to start with a retired spelling of a server setting (``RENAMED_SETTINGS``), a bad OAuth broker URL, or a
    bad download-link signing key.

    Called once the server has loaded its ``.env``, before anything reads a
    setting. Engine processes never call it: they read the values the server
    hands them. ``RR_OAUTH_BROKER_URL`` is checked here as well as where it is
    read (``oauth_broker_url``), so a bad one stops the server at start rather
    than failing every task it would have been handed to. ``RR_SIGNING_KEY`` is
    checked the same way (``ai.account.file_store.fetch_signing_key``), so a
    bad one stops the server at start rather than failing every download link.

    On a hosted engine, whose every task shares its host, the environment its
    tasks would be handed is checked too, with the words each task's start
    would refuse in (task_engine ``subprocess_env_refusals``): an
    ``RR_SUBPROCESS_ENV`` entry the engine would have to narrow, and a
    variable the tasks would get (or a package index or proxy variable)
    holding a URL with a user name or password, whatever its name. Each
    task's start checks again, as a guard.

    Args:
        environ: The environment to check (default: this process's).
        hosted: The server is the hosted engine (task_engine ``_is_saas_engine``:
            its ``--saas`` startup argument or its account's ``saas`` capability).

    Raises:
        EnvironmentError: Naming every retired variable that is set and what
            replaced it, a bad ``RR_OAUTH_BROKER_URL`` or ``RR_SIGNING_KEY``
            (never their values), and on
            a hosted engine every refusal its tasks' environment would meet.
    """
    environ = os.environ if environ is None else environ

    # Step 1: every retired name that is set, with its replacement
    problems = [f'{old} has been renamed to {new}' for old, new in RENAMED_SETTINGS.items() if environ.get(old)]

    # Step 2: the OAuth broker every task is handed, when one is set
    try:
        oauth_broker_url(environ)
    except ValueError as e:
        problems.append(str(e))

    # Step 3: the key that signs download links, when one is set. Imported here, as the task engine is below, so
    # importing this module stays light
    from ai.account.file_store import fetch_signing_key

    try:
        fetch_signing_key(environ)
    except ValueError as e:
        problems.append(str(e))

    # Step 4: on a hosted engine, what every task's start would refuse its environment for. Imported here: the
    # task engine imports this module, and by the time the server checks, it has been loaded
    if hosted:
        from ai.modules.task.task_engine import subprocess_env_refusals

        problems.extend(refusal.rstrip('.') for refusal in subprocess_env_refusals(environ))

    # Step 5: one error naming them all, so one restart fixes the whole list
    if problems:
        raise EnvironmentError('; '.join(problems) + ' — update the deployment configuration.')


def mocks_path(environ: Optional[Mapping[str, str]] = None) -> str:
    """
    The test-mock module directory a server or engine runs with (``RR_MOCK``), or ''.

    Args:
        environ: The environment to read (default: this process's).

    Returns:
        The directory, or '' when mocks are off.
    """
    environ = os.environ if environ is None else environ
    return str(environ.get('RR_MOCK') or '')


# ==== Settings handed to tasks ===================================================


def _task_setting(name: str, environ: Optional[Mapping[str, str]]) -> Optional[str]:
    """
    One setting the server hands its tasks as a flag: its value stripped, or None when unset or blank.

    Args:
        name: The ``RR_*`` setting.
        environ: The environment to read (default: this process's).

    Returns:
        The value, or None.
    """
    environ = os.environ if environ is None else environ
    value = str(environ.get(name) or '').strip()
    return value or None


def oauth_broker_url(environ: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """
    The operator's self-hosted OAuth broker (``RR_OAUTH_BROKER_URL``), for every task's ``--oauth-broker=``.

    The Google and Microsoft nodes trust the broker's host with the tokens of
    the accounts they connect, so only an https URL with a host, a valid port
    when it names one, no userinfo, and no query or fragment is accepted: a
    plain-http one would carry those tokens in the clear, and a user name or
    password, or a query or fragment (the consumers use only the host), would
    reach every task's command line.

    Args:
        environ: The environment to read (default: this process's).

    Returns:
        The URL, or None when unset or blank.

    Raises:
        ValueError: The URL is not https, names no host, has a malformed port,
            carries a user name or password, or carries a query or a fragment;
            the message names the setting, never its value.
    """
    # Step 1: the setting, stripped; unset or blank is no broker
    url = _task_setting(OAUTH_BROKER_SETTING, environ)
    if url is None:
        return None

    # Step 2: https, a host, a valid port, no userinfo, no query or fragment (urlsplit refuses a malformed URL,
    # such as an unclosed IPv6 bracket, and reading the port refuses a non-numeric or out-of-range one)
    try:
        parts = urlsplit(url)
        _ = parts.port
        valid = (
            parts.scheme.lower() == 'https'
            and bool(parts.hostname)
            and '@' not in parts.netloc
            and '?' not in url
            and '#' not in url
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(
            f'{OAUTH_BROKER_SETTING} must be an https URL with a host and no user name, password, query or fragment '
            'in it'
        )
    return url


def media_ffmpeg(environ: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """
    The FFmpeg executable the media nodes run (``RR_MEDIA_FFMPEG``), for every task's ``--media-ffmpeg=``.

    Args:
        environ: The environment to read (default: this process's).

    Returns:
        The path, or None when unset or blank.
    """
    return _task_setting(MEDIA_FFMPEG_SETTING, environ)


def media_ffmpeg_timeout(environ: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """
    The bound on each FFmpeg encode (``RR_MEDIA_FFMPEG_TIMEOUT``), for every task's ``--media-ffmpeg-timeout=``.

    Passed as text: the node parses it and refuses a value out of range, so a
    bad one fails where it is used, naming the setting, as it did before.

    Args:
        environ: The environment to read (default: this process's).

    Returns:
        The seconds as written, or None when unset or blank.
    """
    return _task_setting(MEDIA_FFMPEG_TIMEOUT_SETTING, environ)
