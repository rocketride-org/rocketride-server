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
Whole-or-nothing file writes shared by the client-common modules (the services-catalog sync and the ``.env`` writer).

Behavioral twin of ``client-common/typescript``'s ``atomic-write.ts``.
"""

import contextlib
import os
import secrets
from typing import Optional


def atomic_temp_path(target: str, temp_suffix: str) -> str:
    """
    The temporary file's path for a target: beside it, named after it, with the process id and a random part.

    A target whose name starts with a dot keeps it (``.env`` gives ``.env.<pid>-<hex><suffix>``), so a pattern
    that ignores the target's siblings (``.env.*``) also ignores its temporary file.

    Args:
        target: The file's path.
        temp_suffix: The name's ending.

    Returns:
        The temporary file's path.
    """
    folder, base = os.path.split(target)
    stem = base if base.startswith('.') else f'.{base}'
    return os.path.join(folder, f'{stem}.{os.getpid()}-{secrets.token_hex(4)}{temp_suffix}')


def write_file_atomic(
    target: str,
    content: bytes,
    *,
    temp_suffix: str,
    mode: int = 0o644,
    chmod: Optional[int] = None,
) -> None:
    """
    Write a file whole or not at all, never through a link.

    The content goes to a new temporary file beside the target, created exclusively (never following a link) and
    flushed to disk, which is then renamed over the target. The rename replaces whatever has the target's name (a
    symlink, a hard link shared with a file elsewhere) instead of writing through it, and a write that fails, or a
    crash before the rename, leaves the previous file whole.

    Args:
        target: The file's path (its folder exists).
        content: The bytes.
        temp_suffix: The temporary file's name ends with this (callers' cleanups match it).
        mode: The temporary file's mode when created (before the umask).
        chmod: A mode set on the temporary file before the rename, not narrowed by the umask (an existing file's).

    Raises:
        OSError: The write or the rename failed; the temporary file is gone and the target is as it was.
    """
    temp = atomic_temp_path(target, temp_suffix)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(temp, flags, mode)
    try:
        with open(fd, 'wb', closefd=True) as f:
            if chmod is not None:
                # os.fchmod is missing on Windows before 3.13, where only the read-only bit applies anyway
                if hasattr(os, 'fchmod'):
                    os.fchmod(f.fileno(), chmod)
                else:
                    os.chmod(temp, chmod)
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise
