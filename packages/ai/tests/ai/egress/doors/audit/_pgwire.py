# =============================================================================
# MIT License
# Copyright (c) 2024 RocketRide Inc.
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
A minimal PostgreSQL simple-query client over a raw socket, used as the audit's oracle.

It speaks protocol 3.0 with trust authentication only (the audit's own
throwaway server), sends one ``Query`` message and reports what the SERVER
did with it: one entry per ``CommandComplete`` (its tag) or
``EmptyQueryResponse``, and the SQLSTATE of an ``ErrorResponse``. That is how
many statements PostgreSQL itself split the text into and ran, with no driver
and no scanner of ours in between.
"""

from __future__ import annotations

import socket
import struct
from dataclasses import dataclass, field
from typing import List, Optional, Tuple


@dataclass
class QueryResult:
    """What the server did with one Query message."""

    #: One tag per statement the server completed (``SELECT 1``, ``INSERT 0 1``; ``EMPTY`` for an empty query).
    tags: List[str] = field(default_factory=list)
    #: The SQLSTATE of the error that ended the message, or None.
    error: Optional[str] = None
    #: The error's message text, or ''.
    message: str = ''


class PgWire:
    """One trust-authenticated connection speaking the simple query protocol."""

    def __init__(self, host: str, port: int, user: str = 'postgres', database: str = 'postgres') -> None:
        """Connect and log in (trust authentication only)."""
        self._sock = socket.create_connection((host, port), timeout=30)
        self._buf = b''
        params = b''.join(k.encode() + b'\0' + v.encode() + b'\0' for k, v in (('user', user), ('database', database)))
        body = struct.pack('!I', 196608) + params + b'\0'
        self._sock.sendall(struct.pack('!I', len(body) + 4) + body)
        while True:
            kind, payload = self._read()
            if kind == b'R' and struct.unpack('!I', payload[:4])[0] != 0:
                raise RuntimeError('the audit oracle speaks trust authentication only')
            if kind == b'E':
                raise RuntimeError(f'login failed: {self._fields(payload)}')
            if kind == b'Z':
                return

    def _recv(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise ConnectionError('server closed the connection')
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _read(self) -> Tuple[bytes, bytes]:
        head = self._recv(5)
        length = struct.unpack('!I', head[1:])[0]
        return head[:1], self._recv(length - 4)

    @staticmethod
    def _fields(payload: bytes) -> dict:
        out = {}
        for part in payload.split(b'\0'):
            if part:
                out[chr(part[0])] = part[1:].decode('utf-8', 'replace')
        return out

    def query(self, sql: str) -> QueryResult:
        """Send ``sql`` as one Query message (UTF-8) and read to ReadyForQuery."""
        body = sql.encode('utf-8') + b'\0'
        self._sock.sendall(b'Q' + struct.pack('!I', len(body) + 4) + body)
        result = QueryResult()
        while True:
            kind, payload = self._read()
            if kind == b'C':
                result.tags.append(payload.rstrip(b'\0').decode('utf-8', 'replace'))
            elif kind == b'I':
                result.tags.append('EMPTY')
            elif kind == b'E':
                fields = self._fields(payload)
                result.error, result.message = fields.get('C'), fields.get('M', '')
            elif kind == b'Z':
                return result

    def close(self) -> None:
        """Terminate and close."""
        try:
            self._sock.sendall(b'X' + struct.pack('!I', 4))
        finally:
            self._sock.close()
