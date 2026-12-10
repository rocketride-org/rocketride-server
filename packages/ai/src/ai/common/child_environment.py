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
The environment a node gives a program it starts: the OS basics, then the node's own settings.

A node reads its connection and its config, never an environment variable, and
a program it starts (a stdio MCP server, say) inherits nothing from the engine
either: the engine's environment holds the operator's settings and whatever the
server handed the task, none of it the program's. The child gets only what an
operating system needs to start a process (the executable search path, the home
and temp directories, the locale, the Windows system folders, TLS trust and
proxies, the interpreter's own tooling) and the pipelines' own namespace,
``ROCKETRIDE_*``, then ``PYTHONUNBUFFERED=1``, then the node's own setting for
it, which wins. Never ``RR_*``, ``AWS_*``, ``HF_*`` or a provider's API key: a
variable the program needs goes in the node's setting.

``ROCKETRIDE_*`` passes because it is the namespace a pipeline already reads
(``${ROCKETRIDE_*}`` in any config value), so a program gets nothing its pipe
could not name, and because the MCP client node's own default server
(``python -m rocketride_mcp``) reads ``ROCKETRIDE_URI`` and its key there. Two
exceptions: the database credential map's name (``ROCKETRIDE_DB_DSNS``, which
an operator's environment may still carry) passes only when the node's own
setting names it, and a ``PYTHON*``, ``UV_*`` or ``PIP_*`` name that looks
like a secret (``UV_PUBLISH_TOKEN``, ``UV_INDEX_<NAME>_PASSWORD``; the rule the
hosted task filter uses, ``ai.common.secret_names``) does not pass.
Only a self-hosted engine starts such a program: RocketRide Cloud refuses the
stdio transport.

The home names (HOME, USERPROFILE, HOMEDRIVE, HOMEPATH, APPDATA, LOCALAPPDATA,
XDG_*) are read from the engine's own environment, never from the server's, so
the program gets the home its engine has: on a self-hosted engine the
operator's, and on a hosted one the launch's own fresh folder,
which the engine's end removes (in a container or a pod, the image's own
home); none of the operator's values reaches such an
engine at all (``ai.modules.task.task_home``).
"""

import os
from typing import Dict, Mapping, Optional

from ai.common.secret_names import looks_like_a_secret

# ==== Constants ==================================================================

#: The names a child process needs to start, compared case-insensitively (Windows
#: spells ``Path``, POSIX proxies are conventionally lowercase).
CHILD_ENVIRONMENT_NAMES = frozenset(
    {
        # Process basics (POSIX)
        'PATH',
        'HOME',
        'USER',
        'LOGNAME',
        'SHELL',
        'PWD',
        'TERM',
        'TZ',
        'LANG',
        'LANGUAGE',
        'TMPDIR',
        'TMP',
        'TEMP',
        # Shared-library lookup
        'LD_LIBRARY_PATH',
        'DYLD_LIBRARY_PATH',
        'DYLD_FALLBACK_LIBRARY_PATH',
        'DYLD_FRAMEWORK_PATH',
        # TLS trust and proxies
        'SSL_CERT_FILE',
        'SSL_CERT_DIR',
        'REQUESTS_CA_BUNDLE',
        'CURL_CA_BUNDLE',
        'HTTP_PROXY',
        'HTTPS_PROXY',
        'ALL_PROXY',
        'NO_PROXY',
        'FTP_PROXY',
        # Windows process basics
        'PATHEXT',
        'SYSTEMROOT',
        'WINDIR',
        'SYSTEMDRIVE',
        'COMSPEC',
        'USERPROFILE',
        'USERNAME',
        'HOMEDRIVE',
        'HOMEPATH',
        'APPDATA',
        'LOCALAPPDATA',
        'PROGRAMDATA',
        'PROGRAMFILES',
        'PROGRAMFILES(X86)',
        'PROGRAMW6432',
        'COMMONPROGRAMFILES',
        'COMMONPROGRAMFILES(X86)',
        'ALLUSERSPROFILE',
        'PUBLIC',
        'OS',
        'NUMBER_OF_PROCESSORS',
        'PROCESSOR_ARCHITECTURE',
        'PROCESSOR_IDENTIFIER',
        'PROCESSOR_LEVEL',
        'PROCESSOR_REVISION',
    }
)

#: The name prefixes a child process gets, compared case-insensitively: the interpreter and its package
#: tooling, the locale and the XDG base directories, and the pipelines' own namespace, ROCKETRIDE_ (see the
#: module's docstring). That last one may narrow once R437 decides how a node's own env defaults name
#: ${ROCKETRIDE_*} values; until then a program reads what its pipe could already reference.
CHILD_ENVIRONMENT_PREFIXES = ('PYTHON', 'UV_', 'PIP_', 'VIRTUAL_ENV', 'LC_', 'XDG_', 'ROCKETRIDE_')

#: The interpreter's and its package tooling's prefixes, whose names pass only when they do not look like a
#: secret (``ai.common.secret_names``): uv's publish token and an index's password live under them.
CHILD_ENVIRONMENT_TOOLING_PREFIXES = ('PYTHON', 'UV_', 'PIP_')

#: The names a prefix admits that never pass by it: the database credential map's name, which no engine is handed
#: any more (the nodes reach the platform database through the doors) but an operator's environment may still carry.
#: The node's own setting may still name it.
CHILD_ENVIRONMENT_NEVER = frozenset({'ROCKETRIDE_DB_DSNS'})

#: Whether environment names are case-insensitive here (Windows), so a node's ``Path`` replaces an inherited
#: ``PATH``; on POSIX ``Path`` and ``PATH`` are two variables.
_NAMES_IGNORE_CASE = os.name == 'nt'


# ==== The environment ============================================================


def _inherits(name: str) -> bool:
    """
    Whether a child inherits the engine's variable ``name`` (before the node's own setting).

    Args:
        name: The variable's name, as spelled.

    Returns:
        True for a basic (``CHILD_ENVIRONMENT_NAMES``), or a name under ``CHILD_ENVIRONMENT_PREFIXES`` that is
        not in ``CHILD_ENVIRONMENT_NEVER`` and, under a tooling prefix, does not look like a secret.
    """
    key = name.upper()
    if key in CHILD_ENVIRONMENT_NAMES:
        return True
    if key in CHILD_ENVIRONMENT_NEVER or not key.startswith(CHILD_ENVIRONMENT_PREFIXES):
        return False
    return not (key.startswith(CHILD_ENVIRONMENT_TOOLING_PREFIXES) and looks_like_a_secret(key))


def child_environment(
    extra: Optional[Mapping[str, str]] = None, environ: Optional[Mapping[str, str]] = None
) -> Dict[str, str]:
    """
    Build the environment for a process a node starts: the OS basics, ``PYTHONUNBUFFERED=1``, then ``extra``.

    Args:
        extra: The node's own setting for the child (its ``env``); applied last,
            so it wins over a basic of the same name (on Windows, whatever the
            case of either). Each value is passed as text.
        environ: The environment to take the basics from (default: this process's).

    Returns:
        A new dict: each inherited name that is set (``_inherits``), under its
        original spelling, ``PYTHONUNBUFFERED`` as ``'1'``, and every name in ``extra``.
    """
    environ = os.environ if environ is None else environ

    # Step 1: only the basics, matched case-insensitively and kept under the name as spelled
    env = {name: value for name, value in environ.items() if _inherits(name)}

    # Step 2: the child's output arrives line by line, never held in its buffer
    env['PYTHONUNBUFFERED'] = '1'

    # Step 3: the node's own setting, last, so it wins. On Windows a name is one variable in any case, so an
    # inherited spelling of a name the node sets is dropped first (else the child could read the inherited value)
    if extra:
        if _NAMES_IGNORE_CASE:
            overridden = {name.upper() for name in extra}
            env = {name: value for name, value in env.items() if name.upper() not in overridden}
        env.update({name: str(value) for name, value in extra.items()})
    return env
