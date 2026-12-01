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
  open the label's account of that provider to that control. The store is
  :class:`KeyringAccountStore`: the label's account part is a node id, and the
  credential is the keyring row the control resolved for that node when it
  started (plan §4). With no keyring registered every label is refused.

Nothing here imports the task or database modules: the server hands in
``holds`` and the control's credentials, so the package stays standalone.
"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import logging
import threading
from typing import Callable, Dict, Optional, Protocol, Tuple

from .catalog import DEFAULT_CATALOG, Catalog
from .identity import EngineRef, Grant, Identity, IdentityError
from .keyring import AccountRef, KeyringBackend, keyring_backend, secret_fields
from .label import Label

_log = logging.getLogger(__name__)

#: How many times a lookup reads a row and its secret before giving up on a
#: row that keeps changing under it. One update during a read costs one more
#: read; one during every read is an edit in a loop, answered "try again".
_READS = 3

#: ``(engine_id, control_id) -> whether that engine holds that control now``.
Holds = Callable[[str, str], bool]

#: ``(control_id, node_id) -> (the row, the node's scopes)`` the live control
#: resolved for that node, or None when the control is gone or the node has none.
CredentialOf = Callable[[str, str], Optional[Tuple[AccountRef, Tuple[str, ...]]]]


class AccountStore(Protocol):
    """Where the proxy finds the account a label names: the keyring (plan §4; :class:`KeyringAccountStore`)."""

    async def lookup(self, control_id: str, account: str, provider: str) -> Optional[Grant]:
        """
        The grant for one account of one provider, as one control resolves it.

        Args:
            control_id: The control the label names (``=control/<hex>``).
            account: The label's account part: the id of the node whose
                credential it names.
            provider: The provider named in the request's path.

        Returns:
            The grant, with the real key and ``control_id`` the one asked for
            (the cache drops a control's grants by it), or None when the
            control has no such account.
        """
        ...


class _RowChanging(Exception):
    """The row changed during every read of it and its secret; the lookup answers 503, so the engine tries again."""


def _current(backend: KeyringBackend, row_id: str, provider: str) -> Optional[Tuple[str, str]]:
    """
    A row as it is now and its secret, of one revision: the blocking half of a lookup, run on the proxy's worker pool.

    The row is read again rather than trusted from the control: a row deleted,
    deactivated or moved to another type since the control started is refused
    at the next request the cache does not answer.

    ``get`` and ``secret`` are two reads, and an update can commit between
    them: one that moves a row to a new origin with a new key would pair the
    old origin with the new key. So the row is read once more after its
    secret, and the pair is used only when the row is unchanged; otherwise
    all three are read again.

    Args:
        backend: The keyring.
        row_id: The row the control resolved.
        provider: The credential type the request names.

    Returns:
        ``(origin, sealed secret)``: the secret as the keyring keeps it, a
        JSON object of the credential's secret fields. None when the row is
        gone, inactive or of another type.

    Raises:
        _RowChanging: The row changed during each of :data:`_READS` reads.
    """
    for _ in range(_READS):
        before = backend.get(row_id)
        if before is None or before.provider != provider:
            return None
        try:
            sealed = backend.secret(row_id)
        except KeyError:
            # Deleted between the two reads
            return None
        if backend.get(row_id) == before:
            return before.origin, sealed
    raise _RowChanging()


def _one_secret(sealed: str, provider: str) -> str:
    """
    The one key in a row's secret, which the keyring keeps as a JSON object of its secret fields.

    A credential type seals every ``secret: true`` field of its credential
    together (``{"apikey": "..."}``), in the form ``keyring.secret_fields``
    reads and every backend checks before sealing. The proxy places one key
    per request for now; a type with several (a key and a signing secret)
    waits for E3's per-placement members. No refusal quotes the text or any
    member of it.

    Args:
        sealed: What ``KeyringBackend.secret`` returned.
        provider: The credential type, for the refusal.

    Returns:
        The one member's value.

    Raises:
        IdentityError: 403 ``unsupported_credential`` for a type with more
            than one secret field, or a secret that is not one object of text.
    """
    # Step 1: the keyring's one form, read where every backend checks it
    members = secret_fields(sealed)
    if members is None:
        raise IdentityError(
            403, 'unsupported_credential', f'The {provider} credential is not stored as the proxy reads it'
        )

    # Step 2: exactly one secret field
    if len(members) > 1:
        raise IdentityError(
            403,
            'unsupported_credential',
            f'The {provider} credential has several secret fields: '
            'multi-secret credential types are not supported by the proxy yet',
        )
    (secret,) = members.values()
    return secret


class KeyringAccountStore:
    """
    The real account store: a label's node, through the live control, to its keyring row and secret.

    A label names ``<control>~<node id>~<scopes>``. The control resolved one
    keyring row per node that has a credential when it started
    (``TaskControl.credentials``); this store reads that entry through
    ``credential_of`` and decrypts the row's secret on the proxy's worker
    pool, never on its loop. It reads the registered keyring at every lookup,
    so a backend registered after the server started is the one used, and with
    none registered every label is refused.
    """

    def __init__(self, credential_of: CredentialOf, *, catalog: Catalog = DEFAULT_CATALOG) -> None:
        """
        Args:
            credential_of: The live control's entry for a node. It runs on the
                proxy's loop, so it must not block and must be safe to call
                from the proxy's thread.
            catalog: Where a provider's fixed origin is found when its row names none.
        """
        self._credential_of = credential_of
        self._catalog = catalog

    async def lookup(self, control_id: str, account: str, provider: str) -> Optional[Grant]:
        """
        The grant for one node's credential, as its control resolved it.

        Args:
            control_id: The control the label names (``=control/<hex>``).
            account: The label's account part: the node's id.
            provider: The provider (credential type) the request's path names.

        Returns:
            The grant, or None when the control is gone, the node has no
            credential, the row is of another type, gone or inactive, no
            keyring is registered, or there is no origin to send it to.

        Raises:
            IdentityError: 503 ``keyring_unavailable`` when the keyring failed
                to answer, or the row changed during every read of it: not a
                refusal, so the engine may try again; 403
                ``unsupported_credential`` for a type with several secret
                fields, which the proxy cannot place yet.
        """
        # Step 1: the control's entry for that node, read where the server keeps it
        entry = self._credential_of(control_id, account)
        if entry is None:
            return None
        ref, scopes = entry

        # Step 2: a key goes only to the type it is: refused before anything is decrypted
        if ref.provider != provider:
            return None
        backend = keyring_backend()
        if backend is None:
            return None

        # Step 3: the row as it is now and its secret, on the worker pool (the
        # proxy loop's default executor): a keyring read may block on a
        # database or a file. A failure is logged by its type alone, since a
        # message could quote what the backend was handling
        loop = asyncio.get_running_loop()
        try:
            found = await loop.run_in_executor(None, _current, backend, ref.row_id, provider)
        except Exception as error:
            _log.warning('The keyring could not be read for a %s credential: %s', provider, type(error).__name__)
            raise IdentityError(503, 'keyring_unavailable', 'The keyring could not be read; try again') from None
        if found is None:
            return None
        origin, sealed = found
        secret = _one_secret(sealed, provider)

        # Step 4: the row's own origin, else the provider's fixed one; with
        # neither there is nowhere to send the key
        catalog_entry = self._catalog.get(provider)
        origin = origin or (catalog_entry.origin if catalog_entry is not None else '')
        if not origin:
            return None

        # TODO(E7): check the label's scopes lie within the node's names and
        # the caller's approval for the node (the server keeps the node's
        # names and targets on the control), and grant only their
        # intersection with what the row holds (ref.scopes)
        return Grant(control_id, account, provider, origin, secret, scopes)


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
                403, 'no_account', f'Node {label.account!r} has no {provider} credential open to this control'
            )

        # Step 3: a key goes only to the provider it belongs to
        if granted.provider != provider:
            raise IdentityError(
                403, 'wrong_provider', f'The credential of node {label.account!r} is not a {provider} one'
            )
        return granted
