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
The server's answers to the proxy's two questions (egress proxy plan §3).

:class:`TaskIdentity` is the real :class:`~ai.egress.identity.Identity` the
server's egress service runs, behind a ``CachedIdentity``:

- **Which engine is calling?** The engine's per-launch token, minted by the
  server at launch and written into the engine's task file. Only the token's
  SHA-256 digest is kept here, mapped to the engine's id, so nothing in the
  server's memory can be replayed as a token. Under spawn (the only runtime
  wired so far) every engine is a subprocess on the server's own machine, so a
  connection from any other address is refused whatever it presents.
- **What may its label reach?** The engine must hold the label's control right
  now (the server answers that through ``holds``), and the account store must
  open the label's account of that provider to that control. The store is the
  keyring, built in E2 (plan §4); until then there is none and every label is
  refused.

Nothing here imports the task or database modules: the server hands in
``holds`` and the store, so the package stays standalone.
"""

from __future__ import annotations

import hashlib
import ipaddress
import threading
from typing import Callable, Dict, Optional, Protocol

from .identity import EngineRef, Grant, Identity, IdentityError
from .label import Label

#: ``(engine_id, control_id) -> whether that engine holds that control now``.
Holds = Callable[[str, str], bool]


class AccountStore(Protocol):
    """Where the proxy finds the account a label names: the keyring (plan §4, built in E2)."""

    async def lookup(self, control_id: str, account: str, provider: str) -> Optional[Grant]:
        """
        The grant for one account of one provider, as one control resolves it.

        Args:
            control_id: The control the label names (``=control/<hex>``).
            account: The account's name, resolved through the control's
                caller's layers (their own, their home team's, the org's).
            provider: The provider named in the request's path.

        Returns:
            The grant, with the real key and ``control_id`` the one asked for
            (the cache drops a control's grants by it), or None when the
            control has no such account.
        """
        ...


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
    """The real answers: engines by their per-launch token, labels by ``holds`` and the account store."""

    def __init__(self, *, holds: Holds, accounts: Optional[AccountStore] = None) -> None:
        """
        Args:
            holds: Whether an engine holds a control now. It runs on the
                proxy's loop for every first use of a label, so it must not
                block and must be safe to call from the proxy's thread.
            accounts: The account store, or None until the keyring exists.
        """
        self._holds = holds
        self._accounts = accounts

        # Written from the server's thread, read on the proxy's loop. The two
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
            True when an earlier token was replaced (the caller must then drop
            the cache's recognition of it).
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

    async def admits(self, engine: EngineRef, label: Label) -> None:
        """
        Check that the engine holds the label's control now, with no account asked for.

        The CONNECT lane asks this for every labelled request, and ``grant``
        asks it first.

        Args:
            engine: The calling engine.
            label: The label the request carries.

        Raises:
            IdentityError: 403 ``not_held`` when the engine does not hold the
                label's control.
        """
        if not self._holds(engine.engine_id, label.control_id):
            raise IdentityError(403, 'not_held', 'The calling engine does not hold the control its label names')

    async def grant(self, engine: EngineRef, label: Label, provider: str) -> Grant:
        """
        Resolve a label for a calling engine.

        Args:
            engine: The calling engine.
            label: The label the request carries.
            provider: The provider named in the request's path.

        Returns:
            The grant.

        Raises:
            IdentityError: 403 ``not_held`` when the engine does not hold the
                label's control; 403 ``no_account`` when there is no account
                store or it has no such account for the control; 403
                ``wrong_provider`` when the store's grant is for another provider.
        """
        # Step 1: the engine must hold the label's control now; the store is
        # never asked about a control the engine does not hold
        await self.admits(engine, label)

        # Step 2: the account, as the control resolves it
        if self._accounts is None:
            raise IdentityError(403, 'no_account', 'This server has no account store, so no account can be used')
        granted = await self._accounts.lookup(label.control_id, label.account, provider)
        if granted is None:
            raise IdentityError(
                403, 'no_account', f'No {provider} account named {label.account!r} is open to this control'
            )

        # Step 3: a key goes only to the provider it belongs to
        if granted.provider != provider:
            raise IdentityError(403, 'wrong_provider', f'Account {label.account!r} is not a {provider} account')
        return granted
