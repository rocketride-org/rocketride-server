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
The send and receive buffers of a web server's listening sockets.

A listening socket is given its buffer sizes once, when it is bound. Every
socket accepted from it takes them from it, so the sizes reach each caller's
connection (WebSocket and HTTP alike) with nothing done per connection.

Why: with the operating system's default (64 KiB on Windows) a message larger
than the receiver's buffer does not cross in one go, and on Windows the rest
waits for a timer of about 16 ms. A 1,000,000-byte upload took about 10 ms to
cross each hop (client to server, server to task) with about 3 ms of work in the
handlers. The sizes are ``CONST_EAAS_SOCKET_BUFFER_BYTES`` and
``CONST_NODE_SOCKET_BUFFER_BYTES`` (``ai.constants``).

An operating system may give less than it is asked for, and does not say so:

- Linux caps a size a process sets at ``net.core.rmem_max`` / ``net.core.wmem_max``
  (about 208 KiB by default), and a socket whose size was set is no longer sized
  by the kernel as the traffic needs, which by default reaches several MiB. So
  where that limit is below the size asked, the size is not set at all: a capped,
  fixed buffer would be smaller than the one the kernel grows by itself.
- Elsewhere the size is set and read back.

Either way a size that was not given is said once, as a warning, and is never
an error: the server serves with the buffers it has.
"""

import socket
from typing import Callable, Dict, Iterable, Optional

from rocketlib import debug, warning

#: The two buffers of a socket: what a log line calls it, its socket option, and Linux's limit on setting it.
_BUFFERS = (
    ('send', socket.SO_SNDBUF, '/proc/sys/net/core/wmem_max'),
    ('receive', socket.SO_RCVBUF, '/proc/sys/net/core/rmem_max'),
)


def _read_limit(path: str) -> Optional[int]:
    """
    The limit Linux puts on a buffer size a process sets, or None where there is none to read.

    Args:
        path: The limit's file under ``/proc/sys/net/core``.

    Returns:
        The limit in bytes; None on an operating system without that file, or when it cannot be read.
    """
    try:
        with open(path, encoding='ascii') as handle:
            return int(handle.read().strip())
    except (OSError, ValueError):
        return None


def size_socket(
    sock: socket.socket, size: int, read_limit: Callable[[str], Optional[int]] = _read_limit
) -> Dict[str, str]:
    """
    Give one socket its send and receive buffer size, and read back what the operating system gave.

    Args:
        sock: The socket (a listening socket: the sockets accepted from it take its sizes).
        size: The size asked for each buffer, in bytes.
        read_limit: Reads Linux's limit on a buffer size from its file (``_read_limit``).

    Returns:
        ``{'send' | 'receive': reason}`` for each buffer that was not given the size; empty when both were.
    """
    short: Dict[str, str] = {}
    for name, option, limit_file in _BUFFERS:
        limit = read_limit(limit_file)
        if limit is not None and limit < size:
            # Not set: the kernel sizes this buffer itself, past what the limit would fix it at
            short[name] = f'left to the kernel: {limit_file[len("/proc/sys/") :].replace("/", ".")} is {limit}'
            continue
        try:
            sock.setsockopt(socket.SOL_SOCKET, option, size)
            granted = sock.getsockopt(socket.SOL_SOCKET, option)
        except OSError as exc:
            short[name] = f'refused ({exc})'
            continue
        if granted < size:
            short[name] = f'{granted} bytes given'
    return short


def size_listen_sockets(sockets: Iterable[socket.socket], size: int, what: str) -> None:
    """
    Give a server's listening sockets their buffer size, and say once what was not given.

    Called once, when the server has bound: before any connection is served.

    Args:
        sockets: The server's listening sockets.
        size: The size asked for each buffer, in bytes.
        what: The server, for the log line (its address).
    """
    count = 0
    told: Dict[str, str] = {}
    for sock in sockets:
        count += 1
        # One line for the server, not one per socket: its sockets are bound alike
        told.update(size_socket(sock, size))
    if told:
        reasons = '; '.join(f'{name}: {reason}' for name, reason in told.items())
        warning(f'socket buffers of {what}: {size} bytes were asked for and not given ({reasons})')
    elif count:
        debug(f'socket buffers of {what}: {size} bytes, send and receive')
