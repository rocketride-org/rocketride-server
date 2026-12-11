# =============================================================================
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
How the engine started this task: the flags on its command line.

``--hosted``: the task belongs to a hosted engine. Its rules hold wherever the
task runs: a credit check before every pipe.

``--shared-host``: the guards for a shared machine apply: the sandbox keeps to
its default modules, ``tool_python`` ignores ``allowed_modules``, stdio MCP is
refused. A hosted engine gives it to every task, whatever the runtime (see
``TaskEngine._shares_host`` in ai.modules.task.task_engine).

``--modelserver=<address>``: GPU inference is delegated to a model server, so
this task neither installs nor imports torch and the other tensor runtimes
(``ai.common.models.gpu_guard``, ``ai/common/torch/_depends_hooks.py``). This
is the only flag that keeps torch off a task; a hosted engine without a model
server loads it itself.

``--oauth-broker=<url>``: the operator's self-hosted OAuth broker
(``RR_OAUTH_BROKER_URL`` on the server), a host the Google and Microsoft nodes
trust for a token refresh beside the built-in ones.

``--media-ffmpeg=<path>``: the FFmpeg executable the media nodes run
(``RR_MEDIA_FFMPEG`` on the server).

``--media-ffmpeg-timeout=<seconds>``: the bound on each FFmpeg encode
(``RR_MEDIA_FFMPEG_TIMEOUT`` on the server), as text: the node parses and
checks it.

The server reads these three settings from its own environment and hands them
to every task this way; no task finds them in its environment, and no node
reads an environment variable for them.

The engine passes them as it starts the task (ai.modules.task.launcher). A pipeline's own
args can add ``--hosted`` or ``--shared-host``, which only makes the task stricter; the
engine skips a pipeline's own copy of every other option it sets for a task (the data
channel's, ``--autoterm``, ``--monitor``, ``--oauth-broker``, ``--media-ffmpeg``,
``--media-ffmpeg-timeout``; launcher ``CONST_ENGINE_SET_ARGS``, task_engine
``CONST_OPERATOR_ONLY_ARGS``), with its value when written as two tokens: those are
the operator's. ``--modelserver`` is skipped wherever the engine names a model server,
and always on a hosted or shared-host engine (``CONST_SHARED_ENGINE_ONLY_ARGS``). Standard library only: nodes and ``_depends_hooks.py`` files import this,
and importing ``ai`` or ``ai.common`` would run ``depends()``.
"""

import os
import sys
from typing import Optional

HOSTED_FLAG = '--hosted'
SHARED_HOST_FLAG = '--shared-host'
MODEL_SERVER_FLAG = '--modelserver='
OAUTH_BROKER_FLAG = '--oauth-broker='
MEDIA_FFMPEG_FLAG = '--media-ffmpeg='
MEDIA_FFMPEG_TIMEOUT_FLAG = '--media-ffmpeg-timeout='


def _flag_value(flag: str) -> Optional[str]:
    """
    The text after ``flag`` on the command line, exactly as given; None when absent or empty.

    The first occurrence wins: an empty one is None, whatever follows it.

    Args:
        flag: The flag with its ``=``, e.g. ``'--modelserver='``.

    Returns:
        The value, or None.
    """
    for arg in sys.argv:
        if arg.startswith(flag):
            value = arg[len(flag) :]
            return value if value else None
    return None


def is_hosted() -> bool:
    """True when this task belongs to a hosted engine."""
    return HOSTED_FLAG in sys.argv


def is_shared_host() -> bool:
    """True when the guards for a shared host apply to this task."""
    return SHARED_HOST_FLAG in sys.argv


def model_server_address() -> Optional[str]:
    """
    The address after ``--modelserver=``, exactly as given; None when absent or empty.

    The first occurrence wins. No parsing and no protocol prefixing: the client
    SDK normalises the URI (ws vs wss, default ports).
    """
    return _flag_value(MODEL_SERVER_FLAG)


def delegates_to_model_server() -> bool:
    """True when this task runs its GPU inference on a model server (``--modelserver=<address>``)."""
    return model_server_address() is not None


def oauth_broker_url() -> Optional[str]:
    """
    The operator's OAuth broker after ``--oauth-broker=``, exactly as given; None when absent or empty.

    The first occurrence wins. The server passes it from ``RR_OAUTH_BROKER_URL``.
    """
    return _flag_value(OAUTH_BROKER_FLAG)


def media_ffmpeg() -> Optional[str]:
    """
    The FFmpeg executable after ``--media-ffmpeg=``, exactly as given; None when absent or empty.

    The first occurrence wins. The server passes it from ``RR_MEDIA_FFMPEG``.
    """
    return _flag_value(MEDIA_FFMPEG_FLAG)


def bundled_ffmpeg() -> Optional[str]:
    """
    imageio-ffmpeg's own bundled FFmpeg binary, found without reading the environment or starting a process.

    The media nodes start it when ``--media-ffmpeg=`` names none. ``imageio_ffmpeg.get_ffmpeg_exe()`` would
    return ``IMAGEIO_FFMPEG_EXE`` first, unchecked, letting the engine's environment choose the binary, and its
    env-free detection starts ``ffmpeg -version`` to validate each candidate; the bundled path is built from the
    package's own platform table instead. Both names it uses are private to imageio-ffmpeg; a test pins them.
    Imported here, never at module scope: this module is standard library only.

    Returns:
        The bundled executable's path, or None when imageio-ffmpeg, its binaries or the file are absent.
    """
    try:
        from imageio_ffmpeg._definitions import FNAME_PER_PLATFORM, get_platform
        from imageio_ffmpeg._utils import _get_bin_dir

        name = FNAME_PER_PLATFORM.get(get_platform(), '')
        exe = os.path.join(_get_bin_dir(), name) if name else ''
    except Exception:  # noqa: BLE001 - no imageio-ffmpeg, or no binaries package: no bundled binary
        return None
    return exe if exe and os.path.isfile(exe) else None


def media_ffmpeg_timeout() -> Optional[str]:
    """
    The FFmpeg encode bound after ``--media-ffmpeg-timeout=``, exactly as given; None when absent or empty.

    The first occurrence wins. The text is not parsed here: the node checks it.
    The server passes it from ``RR_MEDIA_FFMPEG_TIMEOUT``.
    """
    return _flag_value(MEDIA_FFMPEG_TIMEOUT_FLAG)
