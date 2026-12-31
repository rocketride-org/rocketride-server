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
The docker runtime: each task runs in its own container from ``rocketride/node``.

The ``docker`` CLI drives it through ``asyncio.create_subprocess_exec``, never a
library: ``docker start -a -i`` is a real process whose stdout, stderr and stdin
are the container's, so the stdio reader and ``--autoterm`` work as they do for
a subprocess. A run is five commands — ``create -i``, ``cp -``, ``start -a -i``,
``wait``, ``rm -f`` — and the exit code comes from ``docker wait``, not from the
CLI, which can die before the container does; the CLI's code stands only when
the daemon cannot say (see ``_wait_for_exit``). The launch line, when the
launch has one, goes to the attached stdin once the container has started, as
a child's goes to its own. Nothing copies nodes in: the run downloads the
nodes its pipeline names from the server over its own channel after it starts.
"""

from __future__ import annotations

import asyncio
import io
import ipaddress
import json
import os
import re
import socket
import stat
import sys
import tarfile
import time
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, List, Mapping, Optional, Sequence, Tuple, Union
from urllib.parse import urlsplit, urlunsplit

from rocketlib import debug, nodesSourceDir, warning

from ai import constants
from ai.common.utils.outbound import CA_FILE_VARIABLE
from ai.constants import CONST_CUSTOM_NODE_MAX_LIFETIME, CONST_SUBPROCESS_BUFFER_LIMIT

from .base import CONST_BOX_COMMAND, CONST_BOX_PORT, CONST_BOX_SCRATCH
from .base import CONST_CUSTOM_NODES_ENV, CONST_ENV_DIR_ENV, CONST_ENV_NODES_DIR
from .base import (
    BoxSpec,
    Launch,
    Launcher,
    LaunchSpec,
    Leftovers,
    OutputTooLong,
    check_launch_line,
    communicate_within,
    drain_killed,
    finish_through_cancels,
    task_argv,
)
from .base import wait_through_cancels
from .subprocess import write_launch_line

if TYPE_CHECKING:
    from ..task_server import TaskServer

# Where node.py listens inside every container; the address outside is the launcher's
CONST_TASK_DATA_PORT_CONTAINER = 5570

# Seconds a short docker command may take: a daemon that takes the connection and
# never answers would otherwise hang every task start
CONST_CLI_TIMEOUT = 60.0

# What the daemon says of a published port it could not bind, and the seconds such a port stays out of the pool
CONST_PORT_TAKEN = re.compile(r'address already in use|port is already allocated|ports are not available')
CONST_PORT_TAKEN_SECONDS = 60.0

# Seconds the daemon may take for a container's CPU total: a reading is made while a task ends, and the end
# waits for it. And the bytes of its answer, a few thousand on a machine with many cores
STATS_TIMEOUT = 3.0
STATS_LIMIT = 256 * 1024

# After a create its CLI's timeout cut short, how long the rollback looks for what the runtime may still make, and how
# often. The API server gives up a request after 60 s by default; the docker daemon has no such bound
CONST_LATE_CREATE_WINDOW = CONST_CLI_TIMEOUT
CONST_LATE_CREATE_POLL = 2.0

# A container still not started this many seconds after its create has no start waiting for it: from the create to
# docker start and its look, a start takes at most four commands of CONST_CLI_TIMEOUT each
CONST_ABANDONED_AFTER = 600

# Bytes of what a CLI attached to a starting task passed on that are masked; 4000 characters take at most 16000 bytes
CONST_SAID_KEPT = 16000

# Seconds the look for an oom event may take; the engine asks it while it ends a task that crashed
CONST_OOM_LOOK_TIMEOUT = 2.0

# Container IPs route only from the daemon's own Linux host: an engine on macOS or
# Windows reaches the containers of a daemon in a VM through published ports alone
ENGINE_ON_LINUX = sys.platform.startswith('linux')

# The engine's data directory inside the image (engine-base: mkdir /opt/data)
CONST_CONTAINER_DATA_PATH = '/opt/data'

# Where the host directories named in docker.mounts are mounted inside a container
CONST_CONTAINER_MOUNT_ROOT = '/opt/mounts'
# The folder under the data directory that holds what is copied in beside the task file
CONST_STAGED_DIR = 'mounts'

# The image's own user and group (rocketride); the group can write what a run installs
CONST_IMAGE_UID = 1000
CONST_IMAGE_GID = 1000

# The task's command line inside the image (WORKDIR /opt/rocketride)
CONST_CONTAINER_ENGINE = './engine'
CONST_CONTAINER_NODE_SCRIPT = 'ai/node.py'

# Which task a container runs, and which engine instance owns it
LABEL_TASK = 'rocketride.task'
LABEL_EAS = 'rocketride.eas'

# Loopback inside a container is the container; a loopback host moves to this name
HOST_GATEWAY = 'host.docker.internal'

# Variables describing the engine's host: inside the image they would replace
# its own values (PATH, UV_CACHE_DIR) or point at paths that do not exist there.
# Every home and model-cache name of task_home is one: a task keeps the image's home
HOST_ONLY_ENV_NAMES = frozenset(
    {
        'PATH',
        'HOME',
        'USER',
        'LOGNAME',
        'SHELL',
        'PWD',
        'TMPDIR',
        'TMP',
        'TEMP',
        'LD_LIBRARY_PATH',
        'DYLD_LIBRARY_PATH',
        'DYLD_FALLBACK_LIBRARY_PATH',
        'DYLD_FRAMEWORK_PATH',
        'SSL_CERT_FILE',
        'SSL_CERT_DIR',
        'REQUESTS_CA_BUNDLE',
        'CURL_CA_BUNDLE',
        'SYSTEMROOT',
        'WINDIR',
        'SYSTEMDRIVE',
        'COMSPEC',
        'PATHEXT',
        'USERPROFILE',
        'USERNAME',
        'HOMEDRIVE',
        'HOMEPATH',
        'APPDATA',
        'LOCALAPPDATA',
        # Windows system and shared folders
        'PROGRAMDATA',
        'PROGRAMFILES',
        'PROGRAMFILES(X86)',
        'PROGRAMW6432',
        'COMMONPROGRAMFILES',
        'COMMONPROGRAMFILES(X86)',
        'COMMONPROGRAMW6432',
        'ALLUSERSPROFILE',
        'PUBLIC',
        # Python's own folders and files
        'VIRTUAL_ENV',
        'PYTHONPATH',
        'PYTHONHOME',
        'PYTHONSTARTUP',
        'PYTHONUSERBASE',
        'PYTHONPYCACHEPREFIX',
        'PYTHONEXECUTABLE',
        'PYTHON_HISTORY',
        'PYTHONDUMPREFSFILE',
        'PYTHON_EGG_CACHE',
        'PYTHONPLATLIBDIR',
        # uv's and pip's settings the image makes, folders, logs, config and certificate files. Not a name whose
        # value may be a URL (an index, find-links), nor the requirement and constraint files: a URL there works
        'UV_CACHE_DIR',
        # The host's choice to skip its own cache: a task installs from the image's
        'UV_NO_CACHE',
        'UV_LINK_MODE',
        'UV_PYTHON',
        'UV_CONFIG_FILE',
        'UV_ENV_FILE',
        'UV_CREDENTIALS_DIR',
        'UV_INSTALL_DIR',
        'UV_UNMANAGED_INSTALL',
        'UV_PROJECT',
        'UV_PROJECT_ENVIRONMENT',
        'UV_WORKING_DIR',
        'UV_WORKING_DIRECTORY',
        'UV_PYTHON_BIN_DIR',
        'UV_PYTHON_CACHE_DIR',
        'UV_PYTHON_INSTALL_DIR',
        'UV_PYTHON_SEARCH_PATH',
        'UV_TOOL_BIN_DIR',
        'UV_TOOL_DIR',
        'PIP_CACHE_DIR',
        'PIP_CONFIG_FILE',
        'PIP_CERT',
        'PIP_CLIENT_CERT',
        'PIP_LOG',
        'PIP_LOG_FILE',
        'PIP_LOCAL_LOG',
        'PIP_PYTHON',
        'PIP_TARGET',
        'PIP_PREFIX',
        'PIP_ROOT',
        'PIP_SRC',
        'PIP_SOURCE',
        'PIP_SOURCE_DIR',
        'PIP_SOURCE_DIRECTORY',
        'PIP_DEST',
        'PIP_DESTINATION_DIR',
        'PIP_DESTINATION_DIRECTORY',
        'PIP_WHEEL_DIR',
        'PIP_PATH',
        'PIP_BUILD',
        # The engine's crash-reporting overrides: in the image, the engine's own defaults apply
        'RR_CRASHPAD_HANDLER',
        'RR_CRASHDB_DIR',
        # The ML libraries' caches and data: a host path there would win over the
        # image's home and over the models mount
        'HF_HOME',
        'HF_HUB_CACHE',
        'HF_ASSETS_CACHE',
        'HF_DATASETS_CACHE',
        'HF_DATASETS_DOWNLOADED_DATASETS_PATH',
        'HF_DATASETS_EXTRACTED_DATASETS_PATH',
        'HF_EVALUATE_CACHE',
        'HF_METRICS_CACHE',
        'HF_MODULES_CACHE',
        'HF_XET_CACHE',
        'HF_TOKEN_PATH',
        'HUGGINGFACE_HUB_CACHE',
        'HUGGINGFACE_ASSETS_CACHE',
        'TRANSFORMERS_CACHE',
        'PYTORCH_TRANSFORMERS_CACHE',
        'PYTORCH_PRETRAINED_BERT_CACHE',
        'TORCH_HOME',
        'TORCH_EXTENSIONS_DIR',
        'PYTORCH_KERNEL_CACHE_PATH',
        'TIKTOKEN_CACHE_DIR',
        'NLTK_DATA',
        'EASYOCR_MODULE_PATH',
        # EasyOCR's fallback name for its folder, which an operator's opt-in passes (task_home.model_cache_env)
        'MODULE_PATH',
        'DOCTR_CACHE_DIR',
        # torch's debug and log output, the CUDA toolkit (torch looks for it at CUDA_HOME, then
        # CUDA_PATH) and the CUDA JIT cache
        'TORCH_COMPILE_DEBUG_DIR',
        'TORCH_LOGS_OUT',
        'TORCH_TRACE',
        'TORCH_DTRACE',
        'TORCH_NCCL_DEBUG_INFO_TEMP_FILE',
        'TORCH_NCCL_DEBUG_INFO_PIPE_FILE',
        'CUDA_HOME',
        'CUDA_PATH',
        'CUDA_CACHE_PATH',
    }
)
# The XDG folders, and the toolkit folder the CUDA installer on Windows sets per version (CUDA_PATH_V12_4)
HOST_ONLY_ENV_PREFIXES = ('XDG_', 'CUDA_PATH_V')

# Admitted tooling/ML prefixes whose path/cache/file/dir-named variables carry host paths, even when new
# library releases add names not yet listed in HOST_ONLY_ENV_NAMES.
_HOST_ONLY_TOOL_PREFIXES = (
    'PYTHON',
    'UV_',
    'PIP_',
    'HF_',
    'HUGGINGFACE_',
    'TRANSFORMERS_',
    'TORCH_',
    'PYTORCH_',
    'TIKTOKEN_',
    'NLTK_',
)
_HOST_ONLY_PATH_SUFFIXES = ('_CACHE', '_CACHE_DIR', '_DIR', '_DIRECTORY', '_PATH', '_HOME', '_FILE')

# What the docker CLI itself needs from the engine's environment
CLI_ENV_NAMES = (
    'PATH',
    'HOME',
    'DOCKER_HOST',
    'DOCKER_CONFIG',
    'DOCKER_CONTEXT',
    'DOCKER_CERT_PATH',
    'DOCKER_TLS_VERIFY',
    'DOCKER_TLS',
    'DOCKER_API_VERSION',
    'XDG_RUNTIME_DIR',
    # Windows: where the CLI finds its config and contexts, and what it needs to run
    'USERPROFILE',
    'APPDATA',
    'LOCALAPPDATA',
    'SYSTEMROOT',
    'TEMP',
    'TMP',
)

# docker.* settings, their RR_DOCKER_* variables and defaults ('' = derived)
DEFAULT_CONFIG: Dict[str, str] = {
    'image': '',
    'publish': 'auto',
    'memory': '',
    # Seconds a container may live; 0 for no limit
    'max_lifetime': '',
    'cpus': '1',
    # Threads count too: room for a model's thread pools, not for a fork bomb
    'pids_limit': '4096',
    'network': 'bridge',
    'models': '',
    'mounts': '',
    'log_driver': 'none',
    'instance': '',
    # 'false': uv consults the package index for a task's packages and takes from the image's wheel cache what it
    # already holds. 'true' is an operator's choice for an installation with no route to an index: the task starts
    # with UV_OFFLINE=1 and installs from the cache alone; a step the cache cannot serve is run again with the
    # network (depends.py), and fails if there is none
    'uv_offline': 'false',
}

# What a setting left empty is for one task, by whether it runs published custom nodes. 1g holds the heaviest ones
# measured: some 400 MB with pandas, scikit-learn and spacy, and 400 to 530 MB for a pipeline that reads documents
TASK_DEFAULTS: Dict[bool, Dict[str, str]] = {
    False: {'memory': '2g', 'max_lifetime': '0'},
    True: {'memory': '1g', 'max_lifetime': str(CONST_CUSTOM_NODE_MAX_LIFETIME)},
}

# Names that put another package index in PyPI's place. With uv_offline true, uv reads only the cache of the index
# it uses, and the image's was filled from PyPI: a task finds nothing. An index added to PyPI's (UV_EXTRA_INDEX_URL,
# UV_INDEX) or UV_FIND_LINKS leaves that cache in reach
UV_OFFLINE_INDEX_NAMES = ('UV_INDEX_URL', 'UV_DEFAULT_INDEX')
# PyPI's own index, spelled as uv spells it: the cache was filed under it. With a trailing slash it is another
# cache key, and a task finds nothing
PYPI_INDEX_URL = 'https://pypi.org/simple'


def refuse_an_index_offline(environ: Mapping[str, str], runtime: str, configured: bool) -> None:
    """
    Refuse a package index in PyPI's place while tasks install offline from the image's wheel cache.

    Called only when ``uv_offline`` is true, which it is not by default.

    Args:
        environ: The engine's environment.
        runtime: ``docker`` or ``k8s``: names the setting and its variable in the message.
        configured: Whether the server config sets ``uv_offline``: it wins over the variable, so the message names
            the config's key in its place.

    Raises:
        ValueError: If ``UV_INDEX_URL`` or ``UV_DEFAULT_INDEX`` names an index other than PyPI's; the message
            names the variable, never its value.
    """
    named = ' and '.join(name for name in UV_OFFLINE_INDEX_NAMES if environ.get(name, '') not in ('', PYPI_INDEX_URL))
    if named:
        setting = (
            f'{runtime}.uv_offline to false in the server configuration'
            if configured
            else f'RR_{runtime.upper()}_UV_OFFLINE=false'
        )
        raise ValueError(
            f"{runtime}.uv_offline is true, but the engine's environment sets {named}, a package index in PyPI's "
            "place: a task installs offline from the node image's wheel cache, filled from PyPI, and would find "
            f'nothing. Set {setting} to have tasks download from that index, or unset {named}'
        )


def check_max_lifetime(config: Mapping[str, str], runtime: str) -> None:
    """
    Refuse a ``max_lifetime`` that is no number of seconds.

    Args:
        config: The runtime's settings.
        runtime: ``docker`` or ``k8s``, for the message.

    Raises:
        ValueError: If it is neither empty nor a whole number.
    """
    value = config['max_lifetime']
    if value and not (value.isascii() and value.isdigit()):
        raise ValueError(f'{runtime}.max_lifetime must be a number of seconds, or 0 for no limit, not {value!r}')


def with_defaults(config: Mapping[str, str], defaults: Mapping[str, str]) -> Dict[str, str]:
    """
    The settings one task runs with.

    Args:
        config: The runtime's settings.
        defaults: What an empty one is for this task (``TASK_DEFAULTS``).

    Returns:
        The settings, those filled in.
    """
    return {**config, **{key: value for key, value in defaults.items() if not config[key]}}


class DockerError(RuntimeError):
    """A docker CLI command failed, or the daemon cannot be used."""


def engine_version() -> str:
    """
    The engine version as images are tagged: ``major.minor.patch``.

    Returns:
        The version, e.g. ``3.4.0`` for an engine reporting ``3.4.0.9999``.
    """
    from rocketlib import getVersion

    return '.'.join(str(getVersion()['version']).split('.')[:3])


def container_name(task_id: str) -> str:
    """
    A new container name for a task: ``rr-<task id>-<12 hex>``.

    Chosen before ``docker create`` runs: a create cut short gives no id back
    while the daemon may make the container all the same, and the rollback
    removes it by this name, looking for it for one more CLI timeout
    (``remove_made_late``). One the daemon makes later still is never
    started, and the sweep of abandoned starts removes it
    (``_sweep_abandoned``). The id is cut to what a name allows; the suffix
    tells two runs of one task, and two engines on one daemon, apart.

    Args:
        task_id: The task's id.

    Returns:
        The name.
    """
    stem = re.sub(r'[^A-Za-z0-9_.-]+', '-', task_id).strip('-_.')[:40].strip('-_.') or 'task'
    return f'rr-{stem}-{uuid.uuid4().hex[:12]}'


async def answer_through_cancels(command: Awaitable[CliResult]) -> CliResult:
    """
    Run a create to its answer, even when the caller is cancelled meanwhile.

    The runtime makes what a create asks for once the request has reached it,
    its CLI killed or not: the docker daemon a container (measured on Linux),
    the API server a Job (measured on k3s). A removal right after the kill can
    find nothing yet, and the thing is made after it. So a cancel waits for the
    answer, through further cancels, and then goes on: the caller's rollback
    then comes after the create, and finds what it made. The CLI's own timeout
    still bounds the wait.

    Args:
        command: The CLI command, not started yet.

    Returns:
        Its result.

    Raises:
        asyncio.CancelledError: When cancelled, once the command has ended.
    """
    running = asyncio.ensure_future(command)
    try:
        return await asyncio.shield(running)
    except asyncio.CancelledError:
        await wait_through_cancels(running)
        # Its own error (a refusal, a timeout) is taken here, or asyncio reports it as never retrieved
        if not running.cancelled():
            running.exception()
        raise


def masked_said(said: Union[bytes, bytearray], scrub: Callable[[str], str], cut: bool = False) -> str:
    """
    What a CLI attached to a starting task passed on, masked from its last ``CONST_SAID_KEPT`` bytes alone.

    The bound keeps the mask's work small on the event loop that also undoes
    the start, however much the task wrote. When more came, the first line of
    the kept bytes may be only a part of one, which may hold a part of a value
    the mask would not know, so it goes. A value of several lines that began
    before the kept bytes is the engine's mask's (``masked_cut_text``): it
    masks a head that ends a held value.

    Args:
        said: What the CLI passed on.
        scrub: Masks it (``LaunchSpec.scrub``).
        cut: More came before ``said`` than it holds: its reader kept only the last bytes.

    Returns:
        The kept text, masked; its caller cuts it to 4000 characters.
    """
    cut = cut or len(said) > CONST_SAID_KEPT
    text = said[-CONST_SAID_KEPT:].decode(errors='replace')
    if cut:
        text = text.partition('\n')[2] or f'(one line longer than the last {CONST_SAID_KEPT} bytes kept, not shown)'
    return scrub(text)


async def remove_made_late(what: str, remove: Callable[[float, bool], Awaitable[bool]], leftovers: Leftovers) -> bool:
    """
    Remove what a create its CLI's timeout cut short may still make: at once, then for ``CONST_LATE_CREATE_WINDOW``.

    The runtime makes it once the request has reached it, its CLI killed or
    not, so a removal right after the kill can find nothing, and the thing
    comes after it. ``remove`` is tried every ``CONST_LATE_CREATE_POLL``
    seconds until it removes something or the window ends, each try given
    what is left of the window; what the runtime makes later still is left to
    the sweep of abandoned starts (``cleanup_leftovers``). Failed tries are
    logged once, at the end. When the last one failed, nobody knows whether
    the thing is there, and the leftovers go on trying.

    Args:
        what: What is looked for, for the log.
        remove: Removes it by its name within the seconds given, and is told whether an earlier try failed: True when
            there was something to remove, False when there was nothing; raises when the try failed.
        leftovers: The runtime's leftovers.

    Returns:
        Whether something was removed.
    """
    loop = asyncio.get_running_loop()
    deadline = loop.time() + CONST_LATE_CREATE_WINDOW
    failed, last = 0, ''
    unanswered: Optional[Exception] = None
    while True:
        # No more than the window: with Python 3.12 the Windows clock ticks every 15.6 ms, and when it has not moved
        # since the deadline was set, deadline - now can round above the window
        left = max(min(deadline - loop.time(), CONST_LATE_CREATE_WINDOW), CONST_LATE_CREATE_POLL)
        try:
            if await remove(left, failed > 0):
                return True
            unanswered = None
        except Exception as e:
            failed, last, unanswered = failed + 1, str(e), e
        if loop.time() >= deadline:
            break
        await asyncio.sleep(CONST_LATE_CREATE_POLL)
    if failed:
        debug(f'{what}: {failed} looks for it after its create timed out failed, the last: {last}')
    if unanswered is not None:
        leftovers.hold(what, lambda: remove(CONST_CLI_TIMEOUT, True), unanswered)
    return False


def docker_config(config: Mapping[str, Any], environ: Mapping[str, str]) -> Dict[str, str]:
    """
    The docker runtime's settings: ``server.config['docker']``, then ``RR_DOCKER_*``, then defaults.

    Args:
        config: The server config (``port`` names the default instance id).
        environ: The engine's environment (``.env`` is already loaded into it).

    Returns:
        Every key of ``DEFAULT_CONFIG``, filled in.

    Raises:
        ValueError: If ``network`` is not the task's own, ``publish`` is not auto, true or false, or
            ``uv_offline`` is not true or false, or is true with a package index in PyPI's place, or
            ``max_lifetime`` is no number.
    """
    merged = dict(DEFAULT_CONFIG)
    for key in DEFAULT_CONFIG:
        value = environ.get(f'RR_DOCKER_{key.upper()}')
        if value:
            merged[key] = value
    for key, value in (config.get('docker') or {}).items():
        if value not in (None, ''):
            merged[key] = str(value)

    # host would bind every task's port 5570 on the host itself, none leaves it out of reach,
    # container:<name> shares another container's: none of them is a network of the task's own
    network = merged['network'].strip()
    if network.lower() in ('host', 'none') or network.lower().startswith('container:'):
        raise ValueError(f'docker.network must give each task a network of its own, not {network!r}')
    merged['publish'] = merged['publish'].strip().lower()
    if merged['publish'] not in ('auto', 'true', 'false'):
        raise ValueError(f'docker.publish must be auto, true or false, not {merged["publish"]!r}')
    merged['uv_offline'] = merged['uv_offline'].strip().lower()
    if merged['uv_offline'] not in ('true', 'false'):
        raise ValueError(f'docker.uv_offline must be true or false, not {merged["uv_offline"]!r}')
    if merged['uv_offline'] == 'true':
        refuse_an_index_offline(environ, 'docker', (config.get('docker') or {}).get('uv_offline') not in (None, ''))
    check_max_lifetime(merged, 'docker')
    if not merged['image']:
        merged['image'] = f'rocketride/node:{engine_version()}'
    # Stable across restarts, or the startup sweep finds nothing to remove
    if not merged['instance']:
        merged['instance'] = f'{socket.gethostname()}:{config.get("port", 5565)}'
    return merged


def is_host_only(name: str) -> bool:
    """
    Whether a variable describes the engine's host and stays out of the container.

    The name is judged UPPER-CASED, against the names and the prefixes alike, as
    the task's own environment filter judges it (``task_engine``) and as the
    environment a node gives a program does (``ai.common.child_environment``).
    A launcher is handed the spelling the variable was written in, which for a
    name that came from a ``.env`` file is often lower case, and a variable
    describes the host however it is spelled: a container handed
    ``hf_home=/home/eas/.cache/huggingface`` is told a path of the operator's
    that is not in the image, and their home folder and user name with it.

    What the other spelling does NOT do is take the image's own ``HF_HOME``: a
    library reads that name exactly, and nothing turns the lower-case spelling
    back into it inside a container, where ``task_home.model_cache_env`` does
    not run (``task_engine`` applies it only for a launcher that is not
    ``isolated``). The name stays out because the boundary is the point - and
    because ``k8s.mounts`` asks this same question before it copies a host
    directory into every task pod.

    Args:
        name: The variable name, as spelled.

    Returns:
        True to keep it out.
    """
    key = name.upper()
    if key in HOST_ONLY_ENV_NAMES or key.startswith(HOST_ONLY_ENV_PREFIXES):
        return True
    return key.startswith(_HOST_ONLY_TOOL_PREFIXES) and key.endswith(_HOST_ONLY_PATH_SUFFIXES)


def is_cli_name(name: str) -> bool:
    """
    Whether the docker CLI takes its own value of this variable, so none of the task's goes in.

    Judged UPPER-CASED, as ``is_host_only`` judges a name: a launcher is handed
    the spelling the variable was written in, and a ``.env`` file's names - which
    the engine loads into its own environment - are often lower case. A docker
    setting of the engine's host is the host's however it is spelled, and a
    ``docker_config`` directory holds the registry credentials the operator
    signed in with.

    This answers the two questions asked ABOUT a name: whether it goes into a
    container, and whether a mount may name it. What the CLI is actually GIVEN
    (``cli_env``) is looked up under these exact names and stays that way - the
    CLI reads ``DOCKER_HOST``, not ``docker_host``, so a value written under
    another spelling is not the CLI's to use, and passing it on would be a new
    feature rather than this fix.

    Args:
        name: The variable name, as spelled.

    Returns:
        True if the CLI needs it and the container must not have it.
    """
    return name.upper() in CLI_ENV_NAMES


def cli_names(environ: Mapping[str, str]) -> Dict[str, str]:
    """
    Only the variables the docker CLI itself needs.

    Args:
        environ: The engine's environment.

    Returns:
        The variables the CLI gets.
    """
    return {name: environ[name] for name in CLI_ENV_NAMES if name in environ}


def java_heap(memory: Optional[float]) -> Dict[str, str]:
    """
    The variable that fits the document parser's Java into a task's memory limit.

    The engine gives it a heap of 5000 MB, which suits a machine. In a smaller container Java would not clean up
    before the kernel ends the task. ``_JAVA_OPTIONS`` is read last, so it wins.

    Args:
        memory: The task's memory limit in bytes; None or 0 for none.

    Returns:
        The variable, with some 45% of the limit: the rest is Python's and Java's own. Empty where the engine's
        heap fits.
    """
    heap = int((memory or 0) * 0.45) // 2**20
    return {'_JAVA_OPTIONS': f'-Xmx{heap}m'} if 0 < heap < 5000 else {}


def memory_bytes(text: str) -> Optional[float]:
    """A docker memory limit such as ``2g`` or ``512m`` in bytes, or None when it cannot be read."""
    match = re.fullmatch(r'([0-9.]+) ?([kmgt]?)(?:i?b)?', text.strip().lower())
    try:
        return float(match[1]) * 1024 ** ' kmgt'.index(match[2] or ' ') if match else None
    except ValueError:
        return None


# Variables carrying a host directory path unless explicitly mounted via docker.mounts or k8s.mounts.
# Kept outside is_host_only so mount validation still accepts them.
_UNMOUNTED_HOST_PATH_ENV_NAMES = frozenset({'RR_MOCK'})


def filter_isolated_task_env(env: Mapping[str, str], *, drop_cli_names: bool = False) -> Dict[str, str]:
    """
    Filter ``spec.env`` for an isolated runtime (docker container or k8s pod).

    Drops host-only variables and unmounted host-directory variables (such as ``RR_MOCK``); when a mount
    names such a variable, the caller puts the container/pod path back via overrides. Docker also drops
    CLI-owned names.
    """
    return {
        name: value
        for name, value in env.items()
        if not is_host_only(name)
        and name.upper() not in _UNMOUNTED_HOST_PATH_ENV_NAMES
        and not (drop_cli_names and is_cli_name(name))
    }


# RR_NODE_BOX_* settings of a box, a container that holds one custom node and its light Python host, and their
# defaults ('' = derived). docker and k8s take the same ones
BOX_DEFAULTS: Dict[str, str] = {
    'image': '',
    'memory': constants.CONST_NODE_BOX_MEMORY,
    'cpus': constants.CONST_NODE_BOX_CPUS,
    'pids': str(constants.CONST_NODE_BOX_PIDS),
    # The size of /scratch, the one folder of its disk a box can write to: its node's files, packages, temporary files
    'scratch': constants.CONST_NODE_BOX_SCRATCH,
    'max_lifetime': str(constants.CONST_NODE_BOX_MAX_LIFETIME),
    'ready_seconds': str(constants.CONST_NODE_BOX_READY_SECONDS),
    'start_timeout': str(constants.CONST_NODE_BOX_START_TIMEOUT),
    'fargate': '',
}

# What the box that builds a node's packages at publish has instead, whatever the operator set for nodes
BUILD_BOX: Dict[str, str] = {'memory': '2g', 'scratch': '4g', 'max_lifetime': '420', 'ready_seconds': '0'}


@dataclass(frozen=True)
class BoxSettings:
    """What one box is started with; memory and scratch in MiB."""

    image: str
    memory: int
    scratch: int
    cpus: str
    pids: str
    # Seconds after which its runtime ends it whatever it does, even with no server left
    lifetime: int
    # Seconds its pod may take to run: a machine may have to start, and pull the image
    start_timeout: int
    # Every pod gets a machine of its own, sized by its requests (AWS Fargate)
    fargate: bool


def box_settings(environ: Mapping[str, str], kind: str) -> BoxSettings:
    """
    The settings of a box: ``RR_NODE_BOX_*``, then ``BOX_DEFAULTS``; a build box's own on top.

    Read at each start, not with the runtime's own settings, so a wrong one refuses custom nodes and no
    other pipeline.

    Args:
        environ: The engine's environment.
        kind: ``node`` or ``build``.

    Returns:
        The settings.

    Raises:
        ValueError: If one cannot be used; the message names it.
    """
    values = {key: environ.get(f'RR_NODE_BOX_{key.upper()}', '').strip() or BOX_DEFAULTS[key] for key in BOX_DEFAULTS}
    if kind == 'build':
        values.update(BUILD_BOX)

    def refused(key: str, wanted: str) -> ValueError:
        return ValueError(f'RR_NODE_BOX_{key.upper()} must be {wanted}, not {values[key]!r}')

    def mebibytes(key: str) -> int:
        # As docker writes a size (1g), or as Kubernetes does (1Gi)
        size = memory_bytes(values[key].lower().removesuffix('i'))
        if not size or size < 2**20:
            raise refused(key, 'a size such as 512m or 1g')
        return int(size) // 2**20

    for key in ('pids', 'max_lifetime', 'ready_seconds', 'start_timeout'):
        if not (values[key].isascii() and values[key].isdigit()):
            raise refused(key, 'a whole number')
        if int(values[key]) == 0 and key != 'ready_seconds':
            raise refused(key, 'above zero')
    if not re.fullmatch(r'[0-9]+(\.[0-9]+)?', values['cpus']) or float(values['cpus']) == 0:
        raise refused('cpus', 'a number of CPUs such as 1 or 0.5')
    if values['fargate'].lower() not in ('', '0', 'false', '1', 'true'):
        raise refused('fargate', '1 or 0')
    return BoxSettings(
        image=values['image'] or f'rocketride/nodebox:{engine_version()}',
        memory=mebibytes('memory'),
        scratch=mebibytes('scratch'),
        cpus=values['cpus'],
        pids=values['pids'],
        # The keeper ends a node's box sooner; it may have waited in the ready list first
        lifetime=int(values['max_lifetime']) + int(values['ready_seconds']),
        start_timeout=int(values['start_timeout']),
        fargate=values['fargate'].lower() in ('1', 'true'),
    )


def rootless_daemon(info: Mapping[str, Any]) -> bool:
    """
    Whether ``docker info`` describes a rootless daemon.

    Args:
        info: ``docker info`` as JSON.

    Returns:
        True when its security options name rootless.
    """
    return any('name=rootless' in str(option) for option in info.get('SecurityOptions') or ())


def engine_is_root() -> bool:
    """
    Whether this engine runs as root; never on Windows, which has no uid.

    Returns:
        True for uid 0.
    """
    getuid = getattr(os, 'getuid', None)
    return getuid is not None and getuid() == 0


def remote_daemon(endpoint: str) -> bool:
    """
    Whether a docker endpoint names another host.

    Args:
        endpoint: ``unix://...``, ``npipe://...``, ``tcp://host:port`` or ``ssh://[user@]host``.

    Returns:
        True for a TCP or SSH endpoint whose host is not a loopback address.
    """
    parts = urlsplit(endpoint)
    if parts.scheme.lower() not in ('tcp', 'ssh', 'http', 'https'):
        return False
    return not is_loopback(parts.hostname or '')


#: The characters of an IPv4 address in the spellings inet_aton reads besides the dotted four (127.1, 0x7f000001)
_INET_ATON_SPELLING = re.compile(r'[0-9a-fA-FxX.]+')


def is_loopback(host: str) -> bool:
    """
    Whether a host names the machine that dials it, read as a task's C library reads it.

    ``localhost`` and the names under it, 127/8 in any spelling ``inet_aton`` reads (``127.1``, ``0x7f000001``,
    ``2130706433``), ``::1``, the unspecified ``0.0.0.0`` and ``::``, and each of these IPv4 ones written as IPv6
    (``::ffff:127.0.0.1``); one trailing dot (the DNS root) is dropped first. Any other name is not resolved.

    Args:
        host: A host name or address, without brackets or port.

    Returns:
        True for such a host.
    """
    name = host[:-1] if host.endswith('.') else host
    if name.lower() == 'localhost' or name.lower().endswith('.localhost'):
        return True
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        if not _INET_ATON_SPELLING.fullmatch(name):
            return False
        try:
            address = ipaddress.IPv4Address(socket.inet_aton(name))
        except OSError:
            return False
    address = getattr(address, 'ipv4_mapped', None) or address
    return address.is_loopback or address.is_unspecified


def _swap_loopback_host(netloc: str, gateway: str = HOST_GATEWAY) -> str:
    """
    Replace a loopback host in ``[userinfo@]host[:port]`` with the host gateway name.

    Args:
        netloc: The authority part of an address.
        gateway: The name the host is reached by.

    Returns:
        The netloc, rewritten only when its host is a loopback address.
    """
    userinfo, at, hostport = netloc.rpartition('@')
    # A host list stays as it is: only a single host is rewritten
    if ',' in hostport:
        return netloc
    if hostport.startswith('['):
        host, _, rest = hostport[1:].partition(']')
        port = rest
    elif hostport.count(':') == 1:
        host, colon, port_number = hostport.partition(':')
        port = colon + port_number
    else:
        host, port = hostport, ''
    if not is_loopback(host):
        return netloc
    return f'{userinfo}{at}{gateway}{port}'


def rewrite_loopback(address: str, gateway: str = HOST_GATEWAY) -> str:
    """
    Point a loopback address at the host gateway, so a container reaches the host.

    Handles ``host:port`` and ``scheme://[user@]host:port/...``. A bare port
    (``5590``) has no host and is left alone, as is any other host.

    Args:
        address: A model server address.
        gateway: The name the host is reached by; ``host.docker.internal`` under docker.

    Returns:
        The address, with a loopback host rewritten to the gateway; any other
        address exactly as it was given.
    """
    if '://' in address:
        parts = urlsplit(address)
        netloc = _swap_loopback_host(parts.netloc, gateway)
        # urlunsplit is no exact round trip (scheme case, an empty ?, a host-less //)
        return address if netloc == parts.netloc else urlunsplit(parts._replace(netloc=netloc))
    if address.isdigit():
        return address
    return _swap_loopback_host(address, gateway)


def task_tar(
    data: bytes,
    uid: int = CONST_IMAGE_UID,
    gid: int = CONST_IMAGE_GID,
    files: Optional[Mapping[str, bytes]] = None,
) -> bytes:
    """
    The task file, and the files staged beside it, as a tar stream for ``docker cp -``.

    The headers set owner and mode, so each file is 0600 and belongs to the
    user the task runs as, and the engine writes no copy of any to disk. A
    file the operator keeps readable by root alone (the CA file) is readable
    by the task this way, with nothing of the operator's changed and no
    staged copy to remove: it ends with the container.

    Args:
        data: The task file.
        uid: The task's uid.
        gid: The task's gid.
        files: Further files, by their path under the data directory.

    Returns:
        The tar archive.
    """
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode='w') as tar:
        tar.addfile(tar_member('task.json', 0o600, len(data), uid=uid, gid=gid), io.BytesIO(data))
        folders = set()
        for name in sorted(files or {}):
            folder = name.rpartition('/')[0]
            if folder and folder not in folders:
                folders.add(folder)
                tar.addfile(tar_member(folder, 0o700, directory=True, uid=uid, gid=gid))
            content = (files or {})[name]
            tar.addfile(tar_member(name, 0o600, len(content), uid=uid, gid=gid), io.BytesIO(content))
    return buffer.getvalue()


def tar_member(
    name: str, mode: int, size: int = 0, directory: bool = False, uid: int = CONST_IMAGE_UID, gid: int = CONST_IMAGE_GID
) -> tarfile.TarInfo:
    """
    The header of one member of a tar stream for a task, owned by the user the task runs as.

    Args:
        name: The member's path.
        mode: Its permissions.
        size: Its length, for a file.
        directory: Whether it is a directory.
        uid: The task's uid.
        gid: The task's gid.

    Returns:
        The header.
    """
    info = tarfile.TarInfo(name)
    info.size = size
    info.mode = mode
    info.uid, info.gid = uid, gid
    # Names only for the image's own user; any other is known by number alone
    if (uid, gid) == (CONST_IMAGE_UID, CONST_IMAGE_GID):
        info.uname = info.gname = 'rocketride'
    info.mtime = int(time.time())
    if directory:
        info.type = tarfile.DIRTYPE
    return info


def add_directory(
    tar: tarfile.TarFile, source: str, target: str, budget: int, uid: int = CONST_IMAGE_UID, gid: int = CONST_IMAGE_GID
) -> int:
    """
    Put a host directory into a tar stream for a task: its directories and its regular files, not links.

    Args:
        tar: The archive being written.
        source: The directory on this host.
        target: Its path in the archive.
        budget: The bytes of the archive it may still take, headers included.
        uid: The task's uid.
        gid: The task's gid.

    Returns:
        What is left of the budget; below zero when the directory does not fit, which ends the reading.

    Raises:
        OSError: If the directory, or a directory in it, cannot be read.
    """

    def unreadable(error: OSError) -> None:
        # os.walk skips a directory it cannot list: the task would get part of it, or none, without a word
        if not isinstance(error, FileNotFoundError) or error.filename == source:
            raise error

    end = tar.offset + budget
    for root, directories, files in os.walk(source, onerror=unreadable):
        # os.walk enters a Windows junction, which is a link to a directory
        directories[:] = sorted(name for name in directories if not os.path.isjunction(os.path.join(root, name)))
        relative = os.path.relpath(root, source).replace(os.sep, '/')
        base = target if relative == '.' else f'{target}/{relative}'
        tar.addfile(tar_member(base, 0o755, directory=True, uid=uid, gid=gid))
        for name in sorted(files):
            if tar.offset > end:
                break
            path = os.path.join(root, name)
            try:
                seen = os.stat(path, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(seen.st_mode):
                continue
            try:
                f = open(path, 'rb')
            except FileNotFoundError:
                # Removed after its look: left out, as one removed before it
                continue
            with f:
                # A link swapped in after the look is not followed: only the file looked at is read
                opened = os.fstat(f.fileno())
                if (opened.st_dev, opened.st_ino) != (seen.st_dev, seen.st_ino):
                    continue
                # One byte more than fits shows a file is too big without reading all of it
                data = f.read(end - tar.offset + 1)
            mode = 0o755 if seen.st_mode & 0o100 else 0o644
            tar.addfile(tar_member(f'{base}/{name}', mode, len(data), uid=uid, gid=gid), io.BytesIO(data))
        if tar.offset > end:
            break
    return end - tar.offset


_SIZE_UNITS = {
    '': 1,
    'b': 1,
    'kb': 1000,
    'kib': 1024,
    'mb': 1000**2,
    'mib': 1024**2,
    'gb': 1000**3,
    'gib': 1024**3,
    'tb': 1000**4,
    'tib': 1024**4,
}


def parse_size(text: str) -> Optional[int]:
    """
    A ``docker stats`` size such as ``12.5MiB`` in bytes.

    Args:
        text: The size text.

    Returns:
        Bytes, or None when it cannot be read.
    """
    match = re.fullmatch(r'\s*([0-9]*\.?[0-9]+)\s*([A-Za-z]*)\s*', text or '')
    if not match or match.group(2).lower() not in _SIZE_UNITS:
        return None
    return int(float(match.group(1)) * _SIZE_UNITS[match.group(2).lower()])


def parse_percent(text: str) -> Optional[float]:
    """
    A ``docker stats`` percentage such as ``12.34%``.

    Args:
        text: The percentage text.

    Returns:
        The number, or None when it cannot be read.
    """
    try:
        return float(str(text).strip().rstrip('%'))
    except ValueError:
        return None


@dataclass
class CliResult:
    """What one docker CLI command returned."""

    returncode: int
    stdout: str
    stderr: str


class DockerCli:
    """Runs the docker CLI; tests replace it with a fake that records every argv."""

    def __init__(self, executable: str = 'docker') -> None:
        """
        Remember which binary to run.

        Args:
            executable: The docker CLI.
        """
        self.executable = executable

    async def run(
        self,
        args: Sequence[str],
        *,
        stdin: Optional[bytes] = None,
        env: Optional[Mapping[str, str]] = None,
        check: bool = True,
        timeout: Optional[float] = CONST_CLI_TIMEOUT,
        output_limit: Optional[int] = None,
    ) -> CliResult:
        """
        Run one command to completion.

        Args:
            args: The arguments after ``docker``.
            stdin: Bytes to feed it, if any.
            env: The CLI's environment; by default only what the CLI itself needs (``cli_names``).
            check: Raise on a non-zero exit code.
            timeout: Seconds before the command is killed; None for one that lasts as long as a task.
            output_limit: Bytes of stdout and of stderr taken before the command is killed; None takes all.

        Returns:
            Its exit code and output.

        Raises:
            DockerError: If ``check`` and the command failed, or if it did not end within ``timeout`` or
                ``output_limit``.
        """
        process = await asyncio.create_subprocess_exec(
            self.executable,
            *args,
            stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=dict(env) if env is not None else cli_names(os.environ),
        )
        try:
            output = (
                process.communicate(stdin) if output_limit is None else communicate_within(process, output_limit, stdin)
            )
            stdout, stderr = await asyncio.wait_for(output, timeout)
        except BaseException as e:
            # A timeout or a cancel: the command does not go on alone, and its pipes are read to
            # their end, or it is never reaped (but not for as long as a helper it left holds them)
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            await drain_killed(process)
            if isinstance(e, asyncio.TimeoutError):
                # No exit code is coming: the caller learns it from the error, whatever check says
                raise DockerError(f'docker {args[0]} timed out after {timeout:g} s') from None
            if isinstance(e, OutputTooLong):
                raise DockerError(f'docker {args[0]} was cut: {e}') from None
            raise
        result = CliResult(process.returncode, stdout.decode(errors='replace'), stderr.decode(errors='replace'))
        if check and result.returncode != 0:
            detail = result.stderr.strip() or result.stdout.strip()
            raise DockerError(f'docker {args[0]} failed (exit {result.returncode}): {detail}')
        return result

    async def attach(self, args: Sequence[str]) -> asyncio.subprocess.Process:
        """
        Start a long-running command whose stdio the caller reads (``start -a -i``).

        Args:
            args: The arguments after ``docker``.

        Returns:
            The running process, with its stdin, stdout and stderr piped.
        """
        return await asyncio.create_subprocess_exec(
            self.executable,
            *args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=cli_names(os.environ),
            limit=CONST_SUBPROCESS_BUFFER_LIMIT,
        )


def removed_without_us(said: str, *, again: bool = False) -> bool:
    """
    Whether a refused ``docker rm -f`` leaves nothing to do: the container is gone, or the daemon is removing it.

    ``--rm`` starts that removal as the task exits, and it ends without us. After an earlier ``rm -f`` failed, 'already
    in progress' means that this removal is stuck: the container is not gone yet.

    Args:
        said: What the daemon said.
        again: An earlier removal of the container failed.

    Returns:
        True when it counts as removed.
    """
    said = said.lower()
    return 'no such container' in said or (not again and 'already in progress' in said)


async def remove_container(cli: DockerCli, container: str, *, again: bool = False) -> None:
    """
    ``docker rm -f``; a container already gone, or on its way (``removed_without_us``), counts as removed.

    Args:
        cli: The docker CLI.
        container: The container.
        again: An earlier removal of it failed.

    Raises:
        DockerError: If the daemon did not remove it, or the CLI did not end in time.
    """
    result = await cli.run(['rm', '-f', container], check=False)
    if result.returncode == 0 or removed_without_us(result.stderr, again=again):
        return
    raise DockerError(f'docker rm failed (exit {result.returncode}): {result.stderr.strip()}')


class DockerStatsSampler:
    """CPU and memory of one container, from ``docker stats``."""

    # A docker stats call takes about a second
    min_interval = 1.0

    def __init__(self, cli: DockerCli, container_id: str) -> None:
        """
        Bind to a container.

        Args:
            cli: The docker CLI.
            container_id: The container to read.
        """
        self._cli = cli
        self._container_id = container_id
        self._said = False
        self._total_said = False

    async def cpu_seconds(self) -> Optional[float]:
        """
        The CPU the container has used in all, as the daemon counts it.

        ``docker stats`` prints a rate of the last second only. The API it
        reads that from has the running total: the CPU of any stretch is one
        difference, up to the moment of the reading, so what a task used just
        before it ended can be read. The daemon measures it outside the
        container. The CLI has no command that prints it, so the request goes
        through ``docker system dial-stdio``, the CLI's own pipe to the daemon
        (what it runs at the far end of an ``ssh://`` host).

        Returns:
            Seconds, or None when it cannot be read: the container is gone, or the CLI or daemon does not serve it.
        """
        request = f'GET /containers/{self._container_id}/stats?stream=false&one-shot=true HTTP/1.0\r\n\r\n'
        try:
            result = await self._cli.run(
                ['system', 'dial-stdio'],
                stdin=request.encode(),
                timeout=STATS_TIMEOUT,
                output_limit=STATS_LIMIT,
            )
            # The head and the body; the daemon's refusal is a body with a message and no total
            total = json.loads(result.stdout.partition('\r\n\r\n')[2])['cpu_stats']['cpu_usage']['total_usage']
        except (OSError, ValueError, KeyError, TypeError, DockerError) as e:
            if not self._total_said:
                self._total_said = True
                debug(f'[docker] the CPU total of {self._container_id[:12]} was not read: {type(e).__name__}: {e}')
            return None
        # A container that has ended reads zero
        return total / 1e9 if total else None

    async def sample(self) -> Optional[Tuple[float, int]]:
        """
        One reading.

        Returns:
            ``(cpu_percent, memory_bytes)``, or None when stats are unavailable; the first time, the log says why.
        """
        try:
            result = await self._cli.run(
                ['stats', '--no-stream', '--format', '{{json .}}', self._container_id],
                check=False,
            )
            if result.returncode != 0:
                # --rm: the last sample comes after the task ended, and the container is gone
                if 'no such container' not in result.stderr.lower():
                    self._unavailable(result.stderr.strip())
                return None
            row = json.loads(result.stdout.strip().splitlines()[0])
        except (OSError, ValueError, IndexError, DockerError) as e:
            self._unavailable(f'{type(e).__name__}: {e}')
            return None
        cpu = parse_percent(row.get('CPUPerc', ''))
        memory = parse_size(str(row.get('MemUsage', '')).split('/')[0])
        if cpu is None or memory is None:
            self._unavailable(f'CPU {row.get("CPUPerc")!r}, memory {row.get("MemUsage")!r}')
            return None
        return cpu, memory

    def _unavailable(self, reason: str) -> None:
        """
        Say once why the task reads no CPU or memory: a daemon that cannot serve stats answers the same every time.

        Args:
            reason: What the daemon said, or what could not be read.
        """
        if not self._said:
            self._said = True
            debug(
                f'[docker] the stats of {self._container_id[:12]} cannot be read, '
                f'the task reads no CPU or memory: {reason}'
            )


class DockerLaunch(Launch):
    """A task running in a container; ``process`` is the ``docker start -a -i`` that carries its stdio."""

    def __init__(
        self,
        process: asyncio.subprocess.Process,
        address: str,
        cli: DockerCli,
        container_id: str,
        port: Optional[int],
        server: 'TaskServer',
        leftovers: Leftovers,
    ) -> None:
        """
        Start watching for the container's exit.

        Args:
            process: The attached CLI process.
            address: ``host:port`` of the task's ``/task/data``.
            cli: The docker CLI.
            container_id: The container.
            port: The published port taken from the pool, or None.
            server: The server whose pool the port came from.
            leftovers: Takes over a container ``cleanup`` could not remove.
        """
        super().__init__(process, address)
        self.container_id = container_id
        self._cli = cli
        self._port = port
        self._server = server
        self._leftovers = leftovers
        self._returncode: Optional[int] = None
        self._removed = False
        # A cleanup could not remove the container
        self._kept = False
        self._signals: set = set()
        self._wait_task = asyncio.ensure_future(self._wait_for_exit())
        # The write of the launch line, while it runs (a reference keeps the task alive)
        self._delivery: Optional[asyncio.Task] = None

    def deliver(self, line: bytes) -> None:
        """
        Start writing the launch line to the attached CLI's stdin, without waiting for it.

        Args:
            line: The launch line, its newline included.
        """
        self._delivery = asyncio.create_task(write_launch_line(self.process, line))

    async def _wait_for_exit(self) -> int:
        """
        ``docker wait``: the container's own exit code.

        Falls back to the CLI's code only when the daemon cannot say: the
        container already exited and was removed (``--rm``), in which case
        ``docker start -a`` returned the container's code itself, or
        ``docker wait`` could not even be started.

        Returns:
            The exit code.
        """
        # As long as the task runs: no time limit
        try:
            result = await self._cli.run(['wait', self.container_id], check=False, timeout=None)
        except OSError as e:
            debug(f'[docker] docker wait for {self.container_id[:12]} could not run: {e}')
            result = None
        text = result.stdout.strip() if result is not None else ''
        if result is not None and result.returncode == 0 and text.lstrip('-').isdigit():
            self._returncode = int(text)
        else:
            self._returncode = await self.process.wait()
        return self._returncode

    @property
    def returncode(self) -> Optional[int]:
        """The container's exit code, or None while it runs."""
        return self._returncode

    async def oom_killed(self) -> bool:
        """
        Whether the daemon saw the kernel kill the container for lack of memory: its ``oom`` event.

        The daemon's events keep it after ``--rm`` removed the container and
        ``inspect`` no longer finds it; with no ``--since`` it answers from all
        it keeps, and ``--until`` now ends the answer at once (measured on
        Docker Engine 29.9, 0.2 s). The daemon reads ``--until`` by its own
        clock: one ahead of the engine's misses the event, one behind holds
        the answer to the timeout. An answer that does not come counts as no
        oom; the SIGKILL alone already says the task crashed.

        Returns:
            Whether an oom event was seen.
        """
        args = [
            'events',
            '--until',
            f'{time.time():.3f}',
            '--filter',
            f'container={self.container_id}',
            '--filter',
            'event=oom',
            '--format',
            '{{.Action}}',
        ]
        try:
            result = await self._cli.run(args, check=False, timeout=CONST_OOM_LOOK_TIMEOUT)
        except (OSError, DockerError) as e:
            debug(f'[docker] the oom events of {self.container_id[:12]} could not be read: {e}')
            return False
        return 'oom' in result.stdout.split()

    async def wait(self) -> int:
        """Wait for the container to exit; a timeout around this does not stop the watch."""
        return await asyncio.shield(self._wait_task)

    def _signal(self, args: List[str]) -> None:
        """Send a signal through the daemon in the background, as Process.terminate does synchronously."""
        if self._returncode is not None or self._removed:
            return
        task = asyncio.ensure_future(self._cli.run(args, check=False))
        self._signals.add(task)
        task.add_done_callback(self._signals.discard)

        def report(done: asyncio.Future) -> None:
            """A signal that was not delivered has no one to tell but the log: the exit watch reports the end."""
            if done.cancelled():
                return
            failed = done.exception()
            if failed is None and done.result().returncode != 0:
                said = done.result().stderr.strip()
                answer = said.lower()
                # --rm: the daemon answers that the container already ended or is gone, nothing was left to stop; the
                # CLI's own "the docker daemon is not running" is no answer of the daemon's and is still a failure
                if 'error response from daemon:' in answer and (
                    'no such container' in answer or 'is not running' in answer
                ):
                    return
                failed = said or f'exit {done.result().returncode}'
            if failed is not None:
                warning(f'[docker] docker {" ".join(args[:-1])} of {self.container_id[:12]} failed: {failed}')

        task.add_done_callback(report)

    def terminate(self) -> None:
        """SIGTERM to the container, an explicit command to the daemon."""
        self._signal(['kill', '-s', 'TERM', self.container_id])

    def kill(self) -> None:
        """SIGKILL to the container."""
        self._signal(['kill', self.container_id])

    def metrics(self) -> Dict[str, Any]:
        """CPU and memory from ``docker stats``; no local PID, so the GPU half reads zero."""
        return {'sampler': DockerStatsSampler(self._cli, self.container_id)}

    async def cleanup(self) -> None:
        """
        Stop a launch line write still waiting, remove the container and give a published port back; safe to call twice.

        A container the daemon did not remove may still run, so it keeps its
        port: the launcher's leftovers try again until it is gone, and the port
        goes back then.

        Raises:
            DockerError: If the container could not be removed.
        """
        if self._delivery is not None and not self._delivery.done():
            self._delivery.cancel()
        self._delivery = None
        if not self._removed:
            try:
                await remove_container(self._cli, self.container_id, again=self._kept)
            except BaseException as e:
                # A cancel too: the CLI was killed, and what the daemon does with the request is not known
                self._kept = True
                self._leftovers.hold(
                    self._held_as,
                    lambda: remove_container(self._cli, self.container_id, again=True),
                    e,
                    self._container_gone if self._port else None,
                )
                raise
        self._container_gone()

    @property
    def _held_as(self) -> str:
        """What the leftovers call the container."""
        return f'[docker] container {self.container_id[:12]}'

    def when_removed(self, then: Callable[[], None]) -> None:
        """
        Have ``then`` called once the container is gone: now, or when the leftovers have removed it.

        Args:
            then: Called once.
        """
        if self._removed or not self._leftovers.follow(self._held_as, then):
            then()

    def _container_gone(self) -> None:
        """The container is gone: nothing is left to signal or remove, and its port goes back, once."""
        self._removed = True
        if self._port:
            self._server.release_port(self._port)
            self._port = None


class DockerLauncher(Launcher):
    """Starts each task in its own container through a local docker daemon."""

    name = 'docker'
    isolated = True

    # The attached `docker start -a -i` carries the container's stdin: the launch line goes there
    delivers_launch_line = True

    def __init__(
        self,
        server: 'TaskServer',
        config: Optional[Mapping[str, str]] = None,
        cli: Optional[DockerCli] = None,
        environ: Optional[Mapping[str, str]] = None,
    ) -> None:
        """
        Bind to the server and settle the settings.

        Args:
            server: The task server (port pool, config).
            config: The docker settings; by default from ``docker_config``.
            cli: The docker CLI; tests pass a fake.
            environ: The engine's environment; by default ``os.environ``.
        """
        super().__init__()
        self._server = server
        self._environ = environ if environ is not None else os.environ
        self.config = dict(config) if config is not None else docker_config(server._config, self._environ)
        self._cli = cli or DockerCli()
        # The containers a cleanup, a rollback or the startup sweep could not remove
        self._leftovers = Leftovers()
        # prepare() found a daemon tasks can run on: only that one is swept
        self._ready = False
        self._prepared: Optional[asyncio.Future] = None
        # Decided by prepare(): dial a published port (True) or the container IP (False)
        self.published: Optional[bool] = None
        # Decided by prepare(): the (uid, gid) tasks run as, or None for the image's own user
        self.user: Optional[Tuple[int, int]] = None

    @property
    def task_data_path(self) -> str:
        """The data directory inside the image."""
        return CONST_CONTAINER_DATA_PATH

    def cleanup_leftovers(self) -> None:
        """
        Remove, in the background, the containers an earlier removal could not, and now and then the abandoned ones
        (``_sweep_abandoned``).
        """
        self._leftovers.look(self._sweep_abandoned if self._ready else None)

    async def prepare(self) -> None:
        """
        ``docker info`` and the startup sweep, once per process.

        ``TaskServer`` runs this at start and every ``start()`` waits for it,
        so this sweep happens before the first task and never again. A failure
        (no daemon) is raised to each caller and retried by the next one.

        Raises:
            DockerError: If the daemon cannot be used.
        """
        if self._prepared is None:
            self._prepared = asyncio.ensure_future(self._prepare())
        prepared = self._prepared
        try:
            await asyncio.shield(prepared)
        except Exception:
            if self._prepared is prepared:
                self._prepared = None
            raise

    async def _prepare(self) -> None:
        """
        Pick the address mode from what the daemon is, then sweep.

        Raises:
            DockerError: If there is no daemon, or it is on another host.
        """
        try:
            result = await self._cli.run(['info', '--format', '{{json .}}'])
            info = json.loads(result.stdout)
        except (OSError, ValueError) as e:
            raise DockerError(f'No usable docker daemon for --runtime=docker: {e}') from e
        # A port published there is out of this engine's reach, and a mount names that host's files
        endpoint = await self.daemon_endpoint()
        if remote_daemon(endpoint):
            raise DockerError(
                f'The docker daemon at {endpoint} is on another host; --runtime=docker needs one on this host'
            )
        self.published = self.published_mode(info)
        self.user = self.task_user(info)
        who = f'{self.user[0]}:{self.user[1]}' if self.user else 'the image user'
        debug(
            f'[docker] daemon {info.get("OperatingSystem", "?")} ({info.get("OSType", "?")}); '
            f'tasks dialled at {"a published port" if self.published else "the container IP"}, running as {who}'
        )
        await self._sweep()
        self._ready = True

    async def daemon_endpoint(self) -> str:
        """
        The daemon the CLI talks to, as its current context resolves it.

        ``docker context inspect`` sees ``DOCKER_HOST`` and ``DOCKER_CONTEXT``
        alike; when the CLI cannot say, ``DOCKER_HOST`` is all there is.

        Returns:
            The endpoint, such as ``unix:///var/run/docker.sock``, or ''.
        """
        result = await self._cli.run(['context', 'inspect', '--format', '{{.Endpoints.docker.Host}}'], check=False)
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
        return str(self._environ.get('DOCKER_HOST', ''))

    def task_user(self, info: Mapping[str, Any]) -> Optional[Tuple[int, int]]:
        """
        The user a task container runs as: the engine's own, so it reads a mount as the engine does.

        A bind mount keeps the owners and modes it has on the host, so the
        task runs as the engine's uid and gid and reaches the image's writable
        tree through the image's group (``--group-add``). Under a rootless
        daemon the container's root is the engine's user. With no uid at all
        (an engine on Windows) the image's own user stays, and so it does for
        an engine that runs as root: a root task would be root on the host of
        a daemon without user namespaces.

        Args:
            info: ``docker info`` as JSON.

        Returns:
            ``(uid, gid)``, or None for the image's own user.
        """
        if rootless_daemon(info):
            return 0, 0
        getuid = getattr(os, 'getuid', None)
        getgid = getattr(os, 'getgid', None)
        if getuid is None or getgid is None or engine_is_root():
            return None
        return getuid(), getgid()

    def user_args(self) -> List[str]:
        """
        ``--user`` and ``--group-add`` for a task container, or nothing for the image's own user.

        Returns:
            The arguments.
        """
        if self.user is None:
            return []
        uid, gid = self.user
        args = ['--user', f'{uid}:{gid}']
        if gid != CONST_IMAGE_GID:
            args += ['--group-add', str(CONST_IMAGE_GID)]
        return args

    def published_mode(self, info: Mapping[str, Any]) -> bool:
        """
        Whether to publish the data port instead of dialling the container IP.

        The IP routes only from the daemon's own host, and only to a rootful
        daemon's bridge: an engine on that Linux host with a local Linux Engine.
        Not Docker Desktop's VM, not a rootless daemon's network namespace, not
        a VM's daemon seen from macOS or Windows. A daemon on another host never
        gets here (see ``_prepare``).

        Args:
            info: ``docker info`` as JSON.

        Returns:
            True for the published mode.
        """
        publish = self.config['publish']
        if publish in ('true', 'false'):
            return publish == 'true'
        local_engine = (
            ENGINE_ON_LINUX
            and not rootless_daemon(info)
            and info.get('OSType') == 'linux'
            and not str(info.get('OperatingSystem', '')).startswith('Docker Desktop')
        )
        return not local_engine

    async def _sweep(self) -> None:
        """Remove the containers an earlier life of this engine instance left behind; one that stays is held."""
        result = await self._cli.run(['ps', '-aq', '--filter', f'label={LABEL_EAS}={self.config["instance"]}'])
        ids = result.stdout.split()
        if ids:
            try:
                removed = await self._cli.run(['rm', '-f', *ids], check=False)
            except (DockerError, OSError) as e:
                # A removal that does not end in time, like a refused one, must not keep tasks from starting
                removed = CliResult(-1, '', str(e))
            if removed.returncode != 0:
                said = removed.stderr.strip()
                debug(
                    f'[docker] could not remove all of {len(ids)} container(s) left by an earlier run of '
                    f'{self.config["instance"]}: {said}'
                )
                # rm prints each container it removed; a CLI that timed out printed nothing that is known
                gone = removed.stdout.split()
                for container in ids:
                    # The daemon's own words on it, if it has any: another one's say nothing of this one
                    own = next((line for line in said.splitlines() if container in line), None)
                    if container in gone or (own is not None and removed_without_us(own)):
                        continue
                    self._hold(container, DockerError(f'left by an earlier run: {(own or said)[:300]}'))
            else:
                debug(f'[docker] removed {len(ids)} container(s) left by an earlier run of {self.config["instance"]}')

    def _hold(self, container: str, why: BaseException, gone: Optional[Callable[[], None]] = None) -> None:
        """
        Leave a container that was not removed to the leftovers.

        Args:
            container: The container.
            why: What its removal failed with.
            gone: Called once when it is gone.
        """
        self._leftovers.hold(
            f'[docker] container {container[:12]}',
            lambda: remove_container(self._cli, container, again=True),
            why,
            gone,
        )

    async def _sweep_abandoned(self) -> None:
        """
        Remove the old task containers that do not run, of any engine instance.

        The daemon may make a container after the start that asked for it gave up looking, or make it and lose the
        answer: nobody will start it, and the instance it is labelled with may never start again. ``prune`` takes no
        container that runs, and the daemon tells the age by its own clock. One that ran and was not removed as it
        ended (``--rm``) goes the same way. The daemon does one prune at a time: while another engine's runs, this one
        has nothing to do.

        Raises:
            DockerError: If the daemon refused, or the CLI did not end in time.
        """
        result = await self._cli.run(
            [
                'container',
                'prune',
                '--force',
                '--filter',
                f'label={LABEL_TASK}',
                '--filter',
                f'until={CONST_ABANDONED_AFTER}s',
            ],
            check=False,
        )
        if result.returncode != 0:
            if 'prune operation is already running' in result.stderr.lower():
                debug('[docker] the sweep of abandoned containers is left to a prune that runs already')
                return
            raise DockerError(f'docker container prune failed (exit {result.returncode}): {result.stderr.strip()}')
        # One id a line, after a heading and before the space reclaimed
        removed = [line for line in result.stdout.split() if re.fullmatch(r'[0-9a-f]{64}', line)]
        if removed:
            debug(f'[docker] removed {len(removed)} abandoned task container(s) that did not run')

    @staticmethod
    def task_args(spec: LaunchSpec, modelserver: Optional[str], max_lifetime: str) -> List[str]:
        """
        The command line inside the container: the task's argv with the container's paths.

        The data port is fixed and bound on every interface of the container's
        own network namespace.

        A server started with no node sources has the task look for its nodes in the launch's own nodes
        folder (``<env dir>/nodes``), which the task makes. A server started with node sources passes no
        folder, as before: a container cannot see the server's.

        A task with a longest lifetime is run by ``timeout``, inside the container, so it ends even when no
        server is left. It is killed, not asked to stop: that reads as a crash, after which a listener is started
        again and a shared engine starts with its next request.

        Args:
            spec: What to launch.
            modelserver: The model server address as the container dials it, if any.
            max_lifetime: Seconds the task may run; 0 for no limit.

        Returns:
            The argv after the image name.
        """
        nodes_source = None
        if spec.env_dir and not nodesSourceDir():
            nodes_source = f'{spec.env_dir}/{CONST_ENV_NODES_DIR}'
        limit = ['timeout', '--signal=KILL', max_lifetime] if int(max_lifetime) else []
        return [
            *limit,
            CONST_CONTAINER_ENGINE,
            *task_argv(
                spec,
                CONST_CONTAINER_NODE_SCRIPT,
                f'{CONST_CONTAINER_DATA_PATH}/task.json',
                CONST_TASK_DATA_PORT_CONTAINER,
                '0.0.0.0',
                modelserver,
                nodes_source,
            ),
        ]

    def container_env(self, spec: LaunchSpec, overrides: Mapping[str, str]) -> Dict[str, str]:
        """
        The task's environment as the container gets it.

        Host-only variables stay out, and the runtime's own values (the mounted directories, the model cache,
        ``UV_OFFLINE`` where ``uv_offline`` is true, and last the launch's own folder, ``RR_ENV_DIR``) go on top.
        No database DSN is in it: a task's environment carries none (``TaskEngine._build_subprocess_env``).

        Args:
            spec: What to launch.
            overrides: Variables the runtime sets.

        Returns:
            The container's environment.
        """
        # docker create gives the CLI's own value to a name it needs itself: none goes in, in any spelling.
        # Unmounted RR_MOCK carries a host directory path; when mounted via docker.mounts it is added by overrides below.
        env = filter_isolated_task_env(spec.env, drop_cli_names=True)
        if spec.custom_nodes:
            memory = with_defaults(self.config, TASK_DEFAULTS[True])['memory']
            env = {**java_heap(memory_bytes(memory)), **env, CONST_CUSTOM_NODES_ENV: '1'}
        if self.config['models']:
            env['HF_HOME'] = '/models'
        # Only where the operator turned it on; by default the task keeps the engine's own UV_OFFLINE, if it passes
        # one. Set here: a run that names a published node passes the task no UV_* name unless RR_SUBPROCESS_ENV
        # lists it
        if self.config['uv_offline'] == 'true':
            env['UV_OFFLINE'] = '1'
        env.update(overrides)
        # Last: the launch's folder is the runtime's to name, never the engine's environment's or a mount's
        if spec.env_dir:
            env[CONST_ENV_DIR_ENV] = spec.env_dir
        return env

    def cli_env(self, container_env: Mapping[str, str]) -> Dict[str, str]:
        """
        The CLI's environment for ``create``: the container's values, so ``-e NAME`` finds them.

        Args:
            container_env: The container's environment.

        Returns:
            The container's variables plus what the CLI itself needs.
        """
        env = dict(container_env)
        # Looked up under these exact names: the CLI reads DOCKER_HOST, not docker_host, so a value
        # written under another spelling is not the CLI's to use (is_cli_name's docstring)
        env.update(cli_names(self._environ))
        return env

    def create_args(
        self,
        spec: LaunchSpec,
        container_env: Mapping[str, str],
        mounts: Sequence[Tuple[str, str, str]],
        port: Optional[int],
        name: str,
    ) -> List[str]:
        """
        The ``docker create`` argv.

        Values never go on argv: ``-e NAME`` takes each one from the CLI's own
        environment, so ``ps`` shows names only and the engine writes no
        environment file.

        Args:
            spec: What to launch.
            container_env: The container's environment.
            mounts: ``(source, target, mode)`` bind mounts.
            port: The published port, or None to dial the container IP.
            name: The container's name (``container_name``).

        Returns:
            The arguments after ``docker``.

        Raises:
            DockerError: If ``docker.models`` names no directory on this host that a mount can take.
        """
        cfg = with_defaults(self.config, TASK_DEFAULTS[spec.custom_nodes])
        args = [
            'create',
            '-i',
            '--name',
            name,
            # The daemon removes the container when it exits, even if this engine died first
            '--rm',
            # Never a pull while a task starts: a missing image is an error saying how to get it
            '--pull',
            'never',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges',
            *self.user_args(),
            '--memory',
            str(cfg['memory']),
            '--cpus',
            str(cfg['cpus']),
            '--pids-limit',
            cfg['pids_limit'],
            '--network',
            cfg['network'],
            '--log-driver',
            cfg['log_driver'],
            '--add-host',
            f'{HOST_GATEWAY}:host-gateway',
            '--label',
            f'{LABEL_TASK}={spec.task_id}',
            '--label',
            f'{LABEL_EAS}={cfg["instance"]}',
        ]
        if port:
            args += ['-p', f'127.0.0.1:{port}:{CONST_TASK_DATA_PORT_CONTAINER}']
        if cfg['models']:
            models = cfg['models']
            # docker -v reads a bare name as a named volume, not a directory
            if not os.path.isabs(models):
                models = os.path.abspath(models)
            if not os.path.isdir(models):
                raise DockerError(f'docker.models is mounted into task containers, but {models} is no directory')
            # docker -v splits its argument on ':', a Windows drive letter aside
            if os.name != 'nt' and ':' in models:
                raise DockerError(
                    f'docker.models is mounted into task containers, but {models} has a ":", '
                    'which a docker mount cannot take'
                )
            args += ['-v', f'{models}:/models:ro']
        for source, target, mode in mounts:
            args += ['-v', f'{source}:{target}' + (f':{mode}' if mode else '')]
        for name in sorted(container_env):
            args += ['-e', name]
        args.append(cfg['image'])
        args += self.task_args(spec, spec.modelserver and rewrite_loopback(spec.modelserver), cfg['max_lifetime'])
        return args

    def image_missing(self, said: str, image: str) -> Optional[DockerError]:
        """
        The error for an image the daemon does not have, saying how to get it.

        Args:
            said: What docker said when a command that needs the image failed.
            image: The image.

        Returns:
            The error, or None when ``said`` is about something else.
        """
        # Only the image: a network or a path that is not found is a fault of its own
        if not re.search(r'no such image|unable to find image', said, flags=re.IGNORECASE):
            return None
        # The builder makes the default images only
        fix = 'pull or load it'
        for name, task in (('node', 'container:build'), ('nodebox', 'container:build-box')):
            if image == f'rocketride/{name}:{engine_version()}':
                fix = f'run ./builder {task}'
        return DockerError(f'Image {image} not found; {fix} (the runtime never pulls while a task starts)')

    def staged_files(self, spec: LaunchSpec, overrides: Dict[str, str]) -> Dict[str, bytes]:
        """
        The files copied into the container beside the task file: the operator's CA file, when the task is given it.

        Copied in, not mounted: a bind mount keeps the host file's owner and mode, and a CA file readable by
        root alone could not be read by the user the task runs as. The variable is pointed at the copy.

        Args:
            spec: What to launch.
            overrides: The container's values of the engine's variables; the CA file's is added.

        Returns:
            Each file's content by its path under the data directory.

        Raises:
            DockerError: The variable names a file this server cannot read.
        """
        ca_file = str(spec.env.get(CA_FILE_VARIABLE) or '').strip()
        if not ca_file:
            return {}
        try:
            with open(ca_file, 'rb') as handle:
                content = handle.read()
        except OSError as error:
            raise DockerError(
                f'{CA_FILE_VARIABLE} is copied into task containers, but its file cannot be read ({error.strerror})'
            ) from None
        name = f'{CONST_STAGED_DIR}/{CA_FILE_VARIABLE}'
        overrides[CA_FILE_VARIABLE] = f'{CONST_CONTAINER_DATA_PATH}/{name}'
        return {name: content}

    def mounted_directories(self, spec: LaunchSpec) -> Tuple[List[Tuple[str, str, str]], Dict[str, str]]:
        """
        The host directories a task is told about through a variable named in ``docker.mounts``.

        Each is mounted read-only at ``/opt/mounts/<NAME>``, and the variable
        points there; one that names no directory stops the task, since the
        host path would reach it unchanged and mean nothing in the container.

        Args:
            spec: What to launch.

        Returns:
            ``(mounts, overrides)``.

        Raises:
            DockerError: If a variable names no directory a mount can take, or describes the engine host.
        """
        mounts: List[Tuple[str, str, str]] = []
        overrides: Dict[str, str] = {}
        for name in filter(None, (n.strip() for n in self.config['mounts'].split(','))):
            # docker create takes the CLI's own value of these, and the task would get it
            if is_cli_name(name) or is_host_only(name):
                raise DockerError(
                    f'{name} cannot be mounted into task containers (docker.mounts): it describes the engine host'
                )
            path = spec.env.get(name)
            if not path:
                continue
            # docker -v reads a bare name as a named volume, not a directory
            if not os.path.isabs(path):
                path = os.path.abspath(path)
            if not os.path.isdir(path):
                raise DockerError(f'{name} is mounted into task containers (docker.mounts), but {path} is no directory')
            # docker -v splits its argument on ':', a Windows drive letter aside
            if os.name != 'nt' and ':' in path:
                raise DockerError(
                    f'{name} is mounted into task containers (docker.mounts), but {path} has a ":", '
                    'which a docker mount cannot take'
                )
            target = f'{CONST_CONTAINER_MOUNT_ROOT}/{name}'
            mounts.append((path, target, 'ro'))
            overrides[name] = target

        return mounts, overrides

    async def _wait_started(
        self,
        container_id: str,
        process: asyncio.subprocess.Process,
        scrub: Callable[[str], str],
        last_inspect: _LastInspect,
    ) -> None:
        """
        Poll until the daemon has started the container.

        ``docker start -a`` attaches before it starts the container, and
        ``docker wait`` returns at once, with 0, for a container that is only
        created; so its exit is watched only once it has left that state.

        Args:
            container_id: The container.
            process: The attached CLI, to stop polling if it already died.
            scrub: Masks what the CLI said (``LaunchSpec.scrub``).
            last_inspect: Keeps why the last inspect failed, for a caller whose timeout cancels the polling.

        Raises:
            DockerError: If the container does not start; with the daemon's reason when the CLI gave up, and
                why the last inspect failed, unless it failed because the container is gone.
        """
        for _ in range(200):
            result = await self._cli.run(['inspect', '--format', '{{.State.Status}}', container_id], check=False)
            last_inspect.note(result)
            status = result.stdout.strip()
            # --rm removes a task that ran and ended and a start the daemon refused alike: the CLI's exit tells which
            if (result.returncode == 0 and status == 'removing') or (
                result.returncode != 0 and 'no such' in (result.stderr + result.stdout).lower()
            ):
                await process.wait()
                refusal = await _start_refusal(process, scrub)
                if refusal:
                    raise DockerError(f'Container {container_id[:12]} did not start: {refusal}')
                return
            if result.returncode == 0 and status and status != 'created':
                return
            if process.returncode is not None:
                # The daemon's reason, a port already allocated for one, is on the CLI's stderr
                _, said = await process.communicate()
                detail = masked_said(said, scrub).strip()[-4000:]
                raise DockerError(
                    f'Container {container_id[:12]} did not start: {detail or "no message"}{last_inspect.suffix()}'
                )
            await asyncio.sleep(0.05)
        raise DockerError(f'Container {container_id[:12]} did not start{last_inspect.suffix()}')

    async def _container_address(
        self, container_id: str, process: asyncio.subprocess.Process, last_inspect: _LastInspect, listens: int
    ) -> str:
        """
        The container's IP on its network, polled until the daemon has started it.

        Args:
            container_id: The container.
            process: The attached CLI, to stop polling if it already died.
            last_inspect: Keeps why the last inspect failed, for a caller whose timeout cancels the polling.
            listens: The port it listens on.

        Returns:
            ``ip:port``.

        Raises:
            DockerError: If no address appears.
        """
        for _ in range(40):
            result = await self._cli.run(
                ['inspect', '--format', '{{json .NetworkSettings.Networks}}', container_id],
                check=False,
            )
            last_inspect.note(result)
            ip = _network_ip(result.stdout, self.config['network']) if result.returncode == 0 else ''
            if ip:
                return f'{ip}:{listens}'
            if process.returncode is not None:
                break
            await asyncio.sleep(0.05)
        if process.returncode is not None:
            raise DockerError(
                f'Container {container_id[:12]} exited (code {process.returncode}) before its address was read'
            )
        if last_inspect.failed:
            raise DockerError(f'Container {container_id[:12]} address could not be read{last_inspect.suffix()}')
        raise DockerError(
            f'Container {container_id[:12]} has no IPv4 address on network {self.config["network"]} '
            '(task containers need IPv4)'
        )

    async def start(self, spec: LaunchSpec) -> DockerLaunch:
        """
        ``create -i``, ``cp -`` (the task file), ``start -a -i``; on any failure remove what was made and raise.

        The launch line is checked before anything is taken (``check_launch_line``)
        and written once the container has started, by a task of its own
        (``write_launch_line``), as the subprocess runtime does.

        Args:
            spec: What to launch.

        Returns:
            The running task.

        Raises:
            DockerError: If the daemon or the image cannot be used.
            RuntimeError: If the launch line is over its cap.
        """
        check_launch_line(self, spec.launch_line)
        await self.prepare()
        mounts, overrides = self.mounted_directories(spec)
        staged = self.staged_files(spec, overrides)

        name = container_name(spec.task_id)
        env = self.container_env(spec, overrides)
        owner = self.user or (CONST_IMAGE_UID, CONST_IMAGE_GID)
        launch = await self._run(
            name,
            lambda port: self.create_args(spec, env, mounts, port, name),
            image=self.config['image'],
            listens=CONST_TASK_DATA_PORT_CONTAINER,
            task_id=spec.task_id,
            scrub=spec.scrub,
            env=self.cli_env(env),
            files=task_tar(spec.task_file, *owner, files=staged),
            hand_over=spec.hand_over,
        )
        if spec.launch_line is not None:
            launch.deliver(spec.launch_line)
        return launch

    def box_args(self, spec: BoxSpec, box: BoxSettings, port: Optional[int]) -> List[str]:
        """
        The ``docker create`` argv of a box.

        Stricter than a task's: always the image's own user, a root nothing can write to, no name for the
        host, no variable and no mount. ``/scratch`` is memory (docker limits the size of no other folder), so the
        memory limit rises by its size, and no swap stretches it.

        Args:
            spec: Which box.
            box: Its settings.
            port: The published port, or None to dial the container IP.

        Returns:
            The arguments after ``docker``.
        """
        memory = f'{box.memory + box.scratch}m'
        args = [
            'create',
            '-i',
            '--name',
            spec.box_id,
            '--rm',
            '--pull',
            'never',
            '--cap-drop',
            'ALL',
            '--security-opt',
            'no-new-privileges',
            '--user',
            f'{CONST_IMAGE_UID}:{CONST_IMAGE_GID}',
            '--read-only',
            # exec: a package's compiled part is loaded from here
            '--tmpfs',
            f'{CONST_BOX_SCRATCH}:rw,exec,nosuid,nodev,size={box.scratch}m,mode=1777',
            '--memory',
            memory,
            '--memory-swap',
            memory,
            '--cpus',
            box.cpus,
            '--pids-limit',
            box.pids,
            '--network',
            self.config['network'],
            # Whatever the tasks' is: nothing a box writes is kept on this host
            '--log-driver',
            'none',
            '--label',
            f'{LABEL_TASK}={spec.box_id}',
            '--label',
            f'{LABEL_EAS}={self.config["instance"]}',
        ]
        if port:
            args += ['-p', f'127.0.0.1:{port}:{CONST_BOX_PORT}']
        return [*args, box.image, 'timeout', '--signal=KILL', str(box.lifetime), *CONST_BOX_COMMAND]

    async def start_box(self, spec: BoxSpec) -> DockerLaunch:
        """
        Start a box as a task's container is started, with nothing copied in, and write its link to its stdin.

        Args:
            spec: Which box.

        Returns:
            The running box (``Launcher.start_box``).

        Raises:
            DockerError: If the daemon or the image cannot be used.
            ValueError: If an ``RR_NODE_BOX_*`` setting cannot be used.
        """
        box = box_settings(self._environ, spec.kind)
        await self.prepare()
        launch = await self._run(
            spec.box_id,
            lambda port: self.box_args(spec, box, port),
            image=box.image,
            listens=CONST_BOX_PORT,
            task_id=spec.box_id,
            scrub=spec.scrub,
        )
        launch.deliver(spec.link)
        return launch

    async def _run(self, name: str, create_args: Callable[[Optional[int]], List[str]], **how: Any) -> DockerLaunch:
        """
        ``_run_once``, and once more on the pool's next port when the daemon could not bind the one it was given.

        The pool probes a port where the server runs, and the daemon binds it where it runs, which may be another
        machine: a port that is free here and taken there would otherwise be handed to every start that follows.
        """
        try:
            return await self._run_once(name, create_args, **how)
        except DockerError as e:
            if not (self.published and CONST_PORT_TAKEN.search(str(e))):
                raise
        return await self._run_once(name, create_args, **how)

    async def _run_once(
        self,
        name: str,
        create_args: Callable[[Optional[int]], List[str]],
        *,
        image: str,
        listens: int,
        task_id: str,
        scrub: Callable[[str], str],
        env: Optional[Mapping[str, str]] = None,
        files: Optional[bytes] = None,
        hand_over: Optional[Callable[[], None]] = None,
    ) -> DockerLaunch:
        """
        Create a container, start it and find its address; on any failure undo what was made and raise.

        Args:
            name: The container's name.
            create_args: Its ``docker create`` argv, given the published port or None.
            image: Its image, for the error that it is missing.
            listens: The port it listens on.
            task_id: The task's id, for the log.
            scrub: Masks what the CLI said (``LaunchSpec.scrub``).
            env: The CLI's environment for the create; None is only what the CLI itself needs.
            files: What goes into the data directory before the start, as a tar stream.
            hand_over: Told right before the container starts (``LaunchSpec.hand_over``); a box has none.

        Returns:
            The running container.

        Raises:
            DockerError: If the daemon or the image cannot be used.
        """
        port: Optional[int] = None
        container_id = ''
        process: Optional[asyncio.subprocess.Process] = None
        try:
            if self.published:
                port = self._server.assign_port()
            args = create_args(port)
            # Until the daemon answers, the container may be made: a create the CLI's timeout cut short gives
            # no id, and the rollback looks for it by its name
            container_id = name

            async def create() -> CliResult:
                """The create to its answer, which says what the rollback removes, a stop come meanwhile or not."""
                nonlocal container_id
                try:
                    answer = await self._cli.run(args, env=env, check=False)
                except OSError:
                    # The CLI did not start: no create reached the daemon
                    container_id = ''
                    raise
                # Refused: no container was made
                container_id = answer.stdout.strip() if answer.returncode == 0 else ''
                return answer

            # A stop waits for the daemon's answer, then the rollback removes what it made
            created = await answer_through_cancels(create())
            if created.returncode != 0:
                detail = created.stderr.strip() or created.stdout.strip()
                failed = DockerError(f'docker create failed (exit {created.returncode}): {detail}')
                raise self.image_missing(str(failed), image) or failed
            if files is not None:
                await self._cli.run(['cp', '-', f'{container_id}:{CONST_CONTAINER_DATA_PATH}'], stdin=files)
            if hand_over is not None:
                hand_over()
            process = await self._cli.attach(['start', '-a', '-i', container_id])
            # Why the last inspect failed, if it did: kept here so a timeout can still say
            last_inspect = _LastInspect()
            try:
                # Counted looks that each answer slowly would stretch a start without end
                await asyncio.wait_for(
                    self._wait_started(container_id, process, scrub, last_inspect), CONST_CLI_TIMEOUT
                )
                address = (
                    f'127.0.0.1:{port}'
                    if port
                    else await asyncio.wait_for(
                        self._container_address(container_id, process, last_inspect, listens), CONST_CLI_TIMEOUT
                    )
                )
            except asyncio.TimeoutError:
                raise DockerError(
                    f'Container {container_id[:12]} did not start within {CONST_CLI_TIMEOUT:g} s{last_inspect.suffix()}'
                ) from None
        except BaseException as e:
            # A stop that comes while a failed start rolls back cancels it: the rollback runs to its end all the same,
            # or the container and its port stay with no launch to give them back
            rollback = self._roll_back(
                task_id,
                process,
                container_id,
                port,
                unanswered=container_id == name,
                scrub=scrub,
                taken=isinstance(e, DockerError) and bool(CONST_PORT_TAKEN.search(str(e))),
            )
            await finish_through_cancels(rollback)
            raise
        return DockerLaunch(process, address, self._cli, container_id, port, self._server, self._leftovers)

    async def _roll_back(
        self,
        task_id: str,
        process: Optional[asyncio.subprocess.Process],
        container_id: str,
        port: Optional[int],
        unanswered: bool = False,
        *,
        scrub: Callable[[str], str],
        taken: bool = False,
    ) -> None:
        """
        Undo a start that failed or was stopped: reap the attached CLI, remove the container, then give the port back.

        The port goes back once the container is gone, or when ``docker start`` never ran: one that started and could
        not be removed may still hold it. As in ``DockerLaunch.cleanup``, the leftovers take over a container that was
        not removed, and its port with it.

        Args:
            task_id: The task's id, for the log.
            process: The attached ``docker start``, or None before it ran.
            container_id: The container, or its name until its create answered; '' when none was made.
            port: The published port, or None.
            unanswered: The create never answered (its CLI's timeout): the daemon may make the container later.
            scrub: Masks what the task wrote (``LaunchSpec.scrub``).
            taken: The daemon could not bind the port: it goes back to the pool only after a while.
        """
        # The attached CLI goes with the container: left alone, its pipes stay open
        if process is not None:
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
            _, said = await process.communicate()
            # What the task wrote before its start was undone: its crash message, for one
            if said:
                written = masked_said(said, scrub)[-4000:]
                debug(f'[docker] task {task_id} wrote before its start was undone: {written}')

        def give_port_back() -> None:
            """The port is free; called once, by the rollback or by the leftovers."""
            if port and taken:
                asyncio.get_running_loop().call_later(CONST_PORT_TAKEN_SECONDS, self._server.release_port, port)
            elif port:
                self._server.release_port(port)

        # A container docker start ran keeps its published port until it is gone, as in cleanup()
        started = process is not None
        # The start's own failure is the one to report: what the rollback meets is logged
        if unanswered:
            await remove_made_late(
                f'[docker] container {container_id}',
                lambda timeout, again: self._remove_if_made(container_id, timeout, again),
                self._leftovers,
            )
        elif container_id:
            try:
                await remove_container(self._cli, container_id)
            except Exception as e:
                self._hold(container_id, e, give_port_back if started and port else None)
                if started:
                    return
        give_port_back()

    async def _remove_if_made(self, name: str, timeout: float, again: bool) -> bool:
        """
        ``rm -f`` by name of a container a create cut short may have made.

        Args:
            name: The container's name.
            timeout: Seconds the CLI may take.
            again: An earlier removal of it failed.

        Returns:
            True when there was one, or the daemon is removing it (``removed_without_us``); False when there was none.

        Raises:
            DockerError: If the daemon refused, or the CLI did not end within ``timeout``.
        """
        result = await self._cli.run(['rm', '-f', name], check=False, timeout=timeout)
        if result.returncode == 0:
            # It names the container it removed; from docker 20.10 an rm -f of none ends with 0 and says nothing
            return bool(result.stdout.strip())
        if 'no such container' in result.stderr.lower():
            return False
        if removed_without_us(result.stderr, again=again):
            return True
        raise DockerError(f'docker rm failed (exit {result.returncode}): {result.stderr.strip()}')

    async def remove_all(self) -> None:
        """Remove every container of this engine instance; one that stays is held, as at the start."""
        await self._sweep()


async def _start_refusal(process: asyncio.subprocess.Process, scrub: Callable[[str], str]) -> str:
    """
    The daemon's refusal to start the container, read from the CLI that has exited; '' when the task ran.

    A refused start leaves only the CLI's own error on its stderr, with exit
    code 1. Otherwise that stderr is the task's, which the engine reads next,
    so it is put back as it was.

    Args:
        process: The attached CLI, exited.
        scrub: Masks the refusal (``LaunchSpec.scrub``).

    Returns:
        The refusal's last 4000 characters, masked, or ''.
    """
    said = await process.stderr.read()
    if process.returncode == 1 and said.startswith(b'Error response from daemon:'):
        return masked_said(said, scrub).strip()[-4000:]
    process.stderr = asyncio.StreamReader(limit=CONST_SUBPROCESS_BUFFER_LIMIT)
    process.stderr.feed_data(said)
    process.stderr.feed_eof()
    return ''


class _LastInspect:
    """Why the last ``docker inspect`` of one start failed; '' when it answered, or before the first one."""

    def __init__(self) -> None:
        """Nothing failed yet."""
        self.failed = ''

    def note(self, result: CliResult) -> None:
        """
        Keep why this inspect failed, or forget the last failure when it answered: a message names the last one.

        Args:
            result: The inspect's result.
        """
        self.failed = (result.stderr.strip() or f'exit {result.returncode}') if result.returncode != 0 else ''

    def suffix(self) -> str:
        """``: docker inspect failed: <why>`` when the last inspect failed, else ''."""
        return f': docker inspect failed: {self.failed}' if self.failed else ''


def _network_ip(networks_json: str, network: str) -> str:
    """
    The container's IP from ``docker inspect``'s ``.NetworkSettings.Networks``.

    The top-level ``.NetworkSettings.IPAddress`` is empty on API 1.56, so the
    address is read per network: the configured one, else the first that has one.

    Args:
        networks_json: The networks as JSON.
        network: The network the container was created on.

    Returns:
        The IP, or '' when there is none yet.
    """
    try:
        networks = json.loads(networks_json or 'null') or {}
    except ValueError:
        return ''
    preferred = networks.get(network) or {}
    if preferred.get('IPAddress'):
        return preferred['IPAddress']
    for settings in networks.values():
        if (settings or {}).get('IPAddress'):
            return settings['IPAddress']
    return ''
