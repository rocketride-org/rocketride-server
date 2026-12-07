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
The engines this server launched, each by its per-launch token.

:class:`TaskIdentity` keeps each engine launch's token by its SHA-256 digest
only, so nothing in the server's memory can be replayed as a token. Under
spawn every engine is a subprocess on the server's own machine, so a
connection from any other address is refused whatever it presents.
"""

from __future__ import annotations

import hashlib
import ipaddress
import threading
from typing import Dict, Optional

from .identity import EngineRef, Identity, IdentityError


def _digest(token: str) -> bytes:
    """
    The form a token is kept and looked up in.

    Args:
        token: The engine's per-launch token.

    Returns:
        Its SHA-256 digest.
    """
    return hashlib.sha256(token.encode('utf-8')).digest()


def _is_loopback(peer: Optional[str]) -> bool:
    """
    Whether a connection comes from this machine.

    Args:
        peer: The connection's address, or None when the listener could not tell.

    Returns:
        True for a loopback address, IPv4, IPv6 or IPv4-mapped IPv6.
    """
    if not peer:
        return False
    try:
        address = ipaddress.ip_address(peer)
    except ValueError:
        return False
    mapped = getattr(address, 'ipv4_mapped', None)
    return (mapped or address).is_loopback


class TaskIdentity(Identity):
    """The engines this server launched, each by its per-launch token: what the database doors' listener asks."""

    def __init__(self) -> None:
        """Hold no engine yet."""
        # Written from the server's thread, read on the listener's loop. The two
        # maps keep one live token per engine: digest -> engine, engine -> digest
        self._lock = threading.Lock()
        self._engine_of: Dict[bytes, str] = {}
        self._digest_of: Dict[str, bytes] = {}

    # ==== Engine tokens ===============================================================

    def register(self, engine_id: str, token: str) -> bool:
        """
        Make a token the engine's one live proof, replacing any earlier one.

        Args:
            engine_id: The engine's id.
            token: The token just minted for it.

        Returns:
            True when an earlier token was replaced.
        """
        digest = _digest(token)
        with self._lock:
            old = self._digest_of.pop(engine_id, None)
            if old is not None:
                self._engine_of.pop(old, None)
            self._engine_of[digest] = engine_id
            self._digest_of[engine_id] = digest
        return old is not None

    def revoke(self, engine_id: str) -> None:
        """
        Drop an engine's token; an engine with none is left as it is.

        Args:
            engine_id: The engine's id.
        """
        with self._lock:
            digest = self._digest_of.pop(engine_id, None)
            if digest is not None:
                self._engine_of.pop(digest, None)

    # ==== Identity ====================================================================

    async def engine_for(self, token: Optional[str], peer: Optional[str]) -> EngineRef:
        """
        Recognise the calling engine by its token, from this machine only.

        Args:
            token: The engine's per-launch token, or None.
            peer: The connection's address.

        Returns:
            The engine.

        Raises:
            IdentityError: 401 when the connection is not from this machine, or
                the token is missing or not one this server issued.
        """
        # Step 1: under spawn every engine runs on this machine; a connection
        # from elsewhere is not one of ours, whatever it presents
        if not _is_loopback(peer):
            raise IdentityError(401, 'unknown_engine', 'The request does not come from this machine')

        # Step 2: the token, looked up by its digest. The dictionary compares
        # digests, never the token, and a caller cannot steer a digest's bytes,
        # so the lookup's timing tells it nothing about any token
        if not token:
            raise IdentityError(401, 'unknown_engine', 'The request carries no engine token')
        with self._lock:
            engine_id = self._engine_of.get(_digest(token))
        if engine_id is None:
            raise IdentityError(401, 'unknown_engine', 'The request does not come from an engine of this server')
        return EngineRef(engine_id)
