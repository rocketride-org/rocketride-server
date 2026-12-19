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
The File System node's policy: its gates, its path whitelist and its sink settings.

Every one of them is the node's configuration, never a call's: the agent
tool's allow-flags and path whitelist (services.tool.json) and the pipeline
sink's target directory, conflict policy, signed-URL switch and lifetime and
path whitelist (services.store.json). Each widens what a call may do in the
caller's ``.node-storage`` folder, so ``IGlobal`` reads them once from the
control's configuration with :func:`node_policy`, and the instance enforces
that policy before every tool call and every sink write.

A switch is on when it reads exactly true. At start the configuration is the
resolved view, which gives a switch the stored config leaves absent or None
the schema's default: allowRead, allowWrite, allowList, allowMkdir and
allowStat default to on, allowDelete to off. Reading ``is True`` keeps a
non-boolean value off, and an absent or None switch off for a direct caller
that passes a plain mapping. A value the checks here refuse fails the node's
start with a sentence naming the setting.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from enum import IntEnum
from typing import Any, NamedTuple

#: The logical type of the File Store sink (services.store.json). It declares no write switch: writing is its job.
SINK_TYPE = 'rocketride.filestore'

#: The logical type of the File Store source (services.source.json). Its config lives on IEndpoint, not policy.
SOURCE_TYPE = 'rocketride.filestore_source'

#: The longest lifetime, in seconds, of a signed download URL the sink emits (the schema's maximum).
MAX_URL_EXPIRES_IN = 3600


class OnConflict(IntEnum):
    """What to do when the sink's target path is already taken.

    Member names are the services.store.json enum values uppercased, so
    :func:`sink_config` resolves one to the other by name.
    """

    UNIQUE = 0
    OVERWRITE = 1
    SKIP = 2


class NodePolicy(NamedTuple):
    """The node's gates, compiled path whitelist and sink settings. Every gate defaults to off."""

    allow_read: bool = False
    allow_write: bool = False
    allow_list: bool = False
    allow_mkdir: bool = False
    allow_stat: bool = False
    allow_delete: bool = False
    path_patterns: tuple[re.Pattern, ...] = ()
    target_dir: str = 'output/'
    emit_url: bool = False
    url_expires_in: int = MAX_URL_EXPIRES_IN
    on_conflict: OnConflict = OnConflict.UNIQUE


def build_path_patterns(cfg: Mapping) -> list[re.Pattern]:
    """
    Compile the repeated ``whitelistPattern`` rows into regexes.

    A blank row is the editor's empty row and is skipped. Anything else that is
    not a valid pattern is refused: skipping it would leave a whitelist that
    allows more than the one the builder wrote, or none at all.

    Args:
        cfg: The control's configuration.

    Returns:
        The compiled patterns, in order.

    Raises:
        ValueError: The whitelist is not a list of rows, or a row holds no valid regular expression.
    """
    rows = cfg.get('pathWhitelist')
    if rows is None:
        return []
    if not isinstance(rows, (list, tuple)):
        raise ValueError('The path whitelist (pathWhitelist) must be a list of patterns.')

    patterns: list[re.Pattern] = []
    for row in rows:
        if not isinstance(row, Mapping):
            raise ValueError('The path whitelist (pathWhitelist) holds a row that is not a pattern.')
        pattern = row.get('whitelistPattern')
        if pattern is None:
            continue
        if not isinstance(pattern, str):
            raise ValueError('The path whitelist (pathWhitelist) holds a pattern that is not text.')
        pattern = pattern.strip()
        if not pattern:
            continue
        try:
            patterns.append(re.compile(pattern))
        except re.error:
            # The pattern itself stays out of the message: the error names the setting
            raise ValueError(
                'The path whitelist (pathWhitelist) holds a pattern that is not a valid regular expression.'
            ) from None

    return patterns


def sink_config(cfg: Mapping) -> tuple[str, bool, int, OnConflict]:
    """
    Read the sink settings as ``(target_dir, emit_url, url_expires_in, on_conflict)``.

    An absent or None value takes the sink's schema default; the download-URL
    switch is on only when it is exactly true. The tool definition declares
    none of these, so there each is its default.

    Args:
        cfg: The control's configuration.

    Returns:
        The target directory, whether to emit a signed URL, its lifetime and the conflict policy.

    Raises:
        ValueError: A value is not one the sink can use.
    """
    target_dir = cfg.get('targetDir')
    if target_dir is None:
        target_dir = 'output/'
    elif not isinstance(target_dir, str):
        raise ValueError('The target directory (targetDir) must be text.')

    emit_url = cfg.get('emitUrl') is True

    url_expires_in = cfg.get('urlExpiresIn')
    if url_expires_in is None:
        url_expires_in = MAX_URL_EXPIRES_IN
    elif (
        not isinstance(url_expires_in, int)
        or isinstance(url_expires_in, bool)
        or not 1 <= url_expires_in <= MAX_URL_EXPIRES_IN
    ):
        raise ValueError(
            f'The URL expiry (urlExpiresIn) must be a whole number of seconds from 1 to {MAX_URL_EXPIRES_IN}.'
        )

    choice = cfg.get('onConflict')
    if choice is None:
        on_conflict = OnConflict.UNIQUE
    elif isinstance(choice, str) and choice.upper() in OnConflict.__members__:
        on_conflict = OnConflict[choice.upper()]
    else:
        names = ', '.join(member.name.lower() for member in OnConflict)
        raise ValueError(f'The conflict policy (onConflict) must be one of: {names}.')

    return target_dir, emit_url, url_expires_in, on_conflict


def _definition(cfg: Mapping) -> str:
    """The logical type of the definition the node runs under, from the configuration's node record ('' if none)."""
    node: Any = cfg.get('node')
    return str(getattr(node, 'provider', '') or '')


def node_policy(cfg: Mapping) -> NodePolicy:
    """
    The policy the control's configuration describes, read once when the node starts.

    The tool's switches are on only when the configuration holds exactly true.
    The File Store sink declares no write switch: writing is what it is wired
    for, so under its definition the sink writes, through the same whitelist.

    Args:
        cfg: The control's configuration (``IGlobal.config``), under whichever definition the node runs.

    Returns:
        The node's gates, whitelist and sink settings.

    Raises:
        ValueError: A setting holds a value the node refuses; the message names the setting.
    """
    target_dir, emit_url, url_expires_in, on_conflict = sink_config(cfg)
    return NodePolicy(
        allow_read=cfg.get('allowRead') is True,
        allow_write=_definition(cfg) == SINK_TYPE or cfg.get('allowWrite') is True,
        allow_list=cfg.get('allowList') is True,
        allow_mkdir=cfg.get('allowMkdir') is True,
        allow_stat=cfg.get('allowStat') is True,
        allow_delete=cfg.get('allowDelete') is True,
        path_patterns=tuple(build_path_patterns(cfg)),
        target_dir=target_dir,
        emit_url=emit_url,
        url_expires_in=url_expires_in,
        on_conflict=on_conflict,
    )
