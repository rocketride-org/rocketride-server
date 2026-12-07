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
Who is calling, and what their label lets them reach (egress proxy plan §3).

The proxy asks two questions of every request, through this interface:

1. Which engine is calling? The engine proves itself with its per-launch
   token (written into its task file at launch) and, under the docker and
   Kubernetes runtimes, with the address its connection comes from.
2. What may this engine's label reach? The label names a control, an account
   and scopes; the answer is a :class:`Grant`: the upstream origin and the real
   key, which never leaves the proxy.

The standalone package defines the interface and a cache over it. E1 wires the
real answers to ``TaskControl`` and the keyring (plan §15); the tests use an
in-memory implementation. A cache in front of the real answers matters because
the first answer for a label is a hop to the server's main loop and a keyring
read, and every later request with the same label should cost a dictionary
lookup.
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import time
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Callable, Dict, Mapping, Optional, Protocol, Tuple

from .label import Label


#: The proxy's one sequence of reads and forgets: what tells whether a grant was read before a keyring row's forget
_TICKETS = itertools.count(1)


def ticket() -> int:
    """
    The next number in the process's one sequence of grant reads and row forgets.

    A logical clock, not a time: a number taken later is always larger, so
    a grant whose read took a smaller number than its row's forget was read
    before the forget (:meth:`ai.egress.flows.TokenFlow.forget_row`). Taking
    one needs no lock: ``itertools.count`` hands each caller its own number
    in one step, from any thread.

    Returns:
        A number larger than every one taken before it.
    """
    return next(_TICKETS)


class IdentityError(Exception):
    """
    A request the proxy refuses, with the HTTP status and an error code for the engine.

    Attributes:
        status: 401 when the caller is not known, 403 when it is known but not allowed.
        code: A stable code the engine's rocketlib maps to a node error.
    """

    def __init__(self, status: int, code: str, message: str) -> None:
        """
        Args:
            status: The HTTP status to answer with.
            code: The error code.
            message: A sentence for the user; never a key or a label.
        """
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class EngineRef:
    """
    A calling engine, as the proxy recognised it, and the binding its request names.

    Attributes:
        engine_id: The engine's id on this server.
        binding: The binding the request names (R396): the server-minted
            ``correlationId`` of the request the engine was serving, or
            ``''`` for engine-level work. The engine's recognition is cached
            without it; each lane sets it per request (:meth:`with_binding`).
        carrier: What carries the request (R396): the credential type it
            names (its path's, its gRPC service's, its login user's), or
            :data:`CONNECT_CARRIER` for the CONNECT lane, which names none,
            or :data:`SIGNING_CARRIER` for a signing SDK's session-token lane.
            The counters key a request that names no binding by it, and it
            decides whether such a request is exempt while a switch is on
            (``task_identity.UNBOUND_CARRIERS``).
        hooked: Whether the request names a binding part at all (R396). The
            three states a request's binding part reads as: a binding
            (``binding`` set, ``hooked``); the explicit none,
            :data:`~ai.egress.label.NO_BINDING` (``binding`` empty,
            ``hooked``: a gateway hook outside any request,
            ``task_identity.NONE_REFUSED``); no part at all (``binding``
            empty, not ``hooked``: node code that built its client without
            the hooks, from ``db_url()`` or ``Credential.headers()``,
            ``task_identity.UNHOOKED_REFUSED``). The two no-binding states
            are counted apart and switched apart. True by default, so a lane
            that never sets it reads as the explicit none.
        counted: Whether the identity counts this request as it admits it
            (R396: ``task_identity.unbound_accepted``, ``binding_refusals``).
            False on a check whose request is counted elsewhere: a waiter
            asking afresh after its shared lookup was cancelled
            (:meth:`CachedIdentity.grant`, counted when it first asked), and
            each type the unprefixed route tries before it knows the one
            that serves the request (counted once, under that type).
            Admission is checked either way.
        refusals_counted: Whether a binding refusal of this check is counted
            (``task_identity.binding_refusals``). False only where the same
            request's refusal is counted by a later check (the unprefixed
            route's candidates, :meth:`uncounted`); a waiter asking afresh
            keeps it (:meth:`recheck`): its first ask was admitted, so a
            refusal now is new and counted.
    """

    engine_id: str
    binding: str = ''
    carrier: str = ''
    hooked: bool = True
    counted: bool = True
    refusals_counted: bool = True

    def with_binding(self, binding: Optional[str], carrier: str = '') -> 'EngineRef':
        """
        The same engine, naming the binding part one request carries and what carries it.

        Args:
            binding: The binding part as :func:`~ai.egress.label.parse_binding`
                read it: the binding, ``''`` for the explicit none, or None
                for no part (an unhooked request).
            carrier: The credential type the request names, or the lane (:data:`CONNECT_CARRIER`,
                :data:`SIGNING_CARRIER`).

        Returns:
            The engine with that binding, carrier and hooked state.
        """
        return replace(self, binding=binding or '', carrier=carrier, hooked=binding is not None)

    def uncounted(self) -> 'EngineRef':
        """
        The same engine and request, checked without being counted (:attr:`counted`).

        Returns:
            The engine with ``counted`` and ``refusals_counted`` false.
        """
        return replace(self, counted=False, refusals_counted=False)

    def recheck(self) -> 'EngineRef':
        """
        The same engine and request, checked again: a request served on its hold is not counted twice, a refusal is.

        A waiter whose shared lookup was cancelled asks afresh: it was
        counted as it first asked (admitted then), so serving it again on
        its hold counts nothing, while a refusal now (its binding ended
        meanwhile) is a new refusal and counted once.

        Returns:
            The engine with ``counted`` false and ``refusals_counted`` kept.
        """
        return replace(self, counted=False)


# A lane's carrier holds a ":", which no credential type's name can
# (credential_types.TYPE_NAME): a type a node registers is never read as a
# lane, so it never shares the lane's counts or its exemption
# (task_identity.UNBOUND_CARRIERS)

#: The carrier of a labelled request on the CONNECT lane, which names no credential type (R396).
CONNECT_CARRIER = 'lane:connect'

#: The carrier of a request whose engine token rides where a signing SDK puts
#: its session token (boto3/botocore through the proxy, R396). botocore names
#: its binding part through the engine-wide hook the node gateway installs
#: (``aws_sdk.install_botocore_binding_hook``, R401); a client built before
#: that, or another signing SDK, names none and is unhooked. The C++ S3
#: signer sends ``x-rr-engine`` and is carried by its type.
SIGNING_CARRIER = 'lane:signing'


@dataclass(frozen=True)
class Grant:
    """
    What one label may reach: the upstream, the connection's fields and the scopes granted.

    Attributes:
        control_id: The control the label names (``=control/<hex>``).
        account: The label's account part: the node whose credential it names.
        provider: The connection's credential type.
        origin: The upstream origin the request goes to (``https://host[:port]``,
            a connection's own origin with its base path).
        secrets: The connection's secret fields by short name (``{"apikey": ...}``).
            They exist only inside the proxy's process and never print.
        scopes: The scope names granted: what the label asked for, within
            what the node declares and the connection allows.
        fields: The connection's plain fields by short name, which a
            placement's value may name as it names a secret one.
        targets: The node's targets the connection allows (its collections):
            what a rule's ``$scopes`` stands for. Never in the label.
        row_id: The keyring row the grant was read from, or empty when it
            came from none: what a deleted or changed row's withdrawal
            (:meth:`CachedIdentity.forget_row`) finds its grants by.
        whole_list: Its targets are every one its connection lists (a
            per-call node), not the node's own configured ones: what a
            refusal of a target names as the list it is missing from.
        read: The :func:`ticket` taken as the grant's read began: by
            :meth:`CachedIdentity.grant` before it asks, else as the grant
            is made. A token flow keeps nothing for a grant whose row was
            forgotten after it (R339).
    """

    control_id: str
    account: str
    provider: str
    origin: str
    # Not hashed: a mapping is not hashable, and the other parts tell two grants apart
    secrets: Mapping[str, str] = field(repr=False, hash=False)
    scopes: Tuple[str, ...] = ()
    fields: Mapping[str, str] = field(default_factory=dict, hash=False)
    targets: Tuple[str, ...] = ()
    row_id: str = field(default='', hash=False)
    read: int = field(default_factory=ticket, hash=False, compare=False, repr=False)
    whole_list: bool = field(default=False, hash=False)

    def __post_init__(self) -> None:
        """Freeze the fields and secrets, so a grant the cache shares cannot change under a request."""
        object.__setattr__(self, 'secrets', MappingProxyType(dict(self.secrets)))
        object.__setattr__(self, 'fields', MappingProxyType(dict(self.fields)))
        object.__setattr__(self, 'scopes', tuple(self.scopes))
        object.__setattr__(self, 'targets', tuple(self.targets))

    def value(self, name: str) -> Optional[str]:
        """
        A field's value for a placement: the secret field of that name, else the plain one.

        Args:
            name: The field's short name.

        Returns:
            The value, or None when the connection holds no such field.
        """
        found = self.secrets.get(name)
        return found if found is not None else self.fields.get(name)


class Identity(Protocol):
    """The two questions the proxy asks of every request."""

    async def engine_for(self, token: Optional[str], peer: Optional[str]) -> EngineRef:
        """
        Recognise the calling engine.

        Args:
            token: The engine's per-launch token, or None when the request carries none.
            peer: The address the connection comes from.

        Returns:
            The engine.

        Raises:
            IdentityError: 401 when neither proves an engine of this server.
        """
        ...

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
            IdentityError: 403 when the engine does not hold the label's
                control, the account is not the control's, it belongs to
                another provider, or a scope is outside the approval.
        """
        ...

    async def admits(self, engine: EngineRef, label: Label) -> None:
        """
        Check that a calling engine holds the control its label names, inside that control's binding, and nothing more.

        The CONNECT lane's check: open egress names no account, so it cannot
        ask for a grant, but a label still speaks for one control only, and
        only an engine holding that control may use it, inside a request of
        that control (R396). :class:`CachedIdentity` asks it before every
        grant too, a cached one included.

        Args:
            engine: The calling engine, with the binding its request names.
            label: The label the request carries.

        Raises:
            IdentityError: 403 ``not_held`` when the engine does not hold the
                label's control; 403 ``not_bound`` when the request names a
                binding that is not a live request of the label's control on
                that engine; 403 ``no_binding`` for a request naming none, only
                while ``task_identity``'s switch for its state is on.
        """
        ...

    async def engine_matching(self, peer: Optional[str], check: Callable[[bytes], bool]) -> EngineRef:
        """
        Recognise the calling engine by a check of its stored token digest (the login lane's MySQL proof).

        A ``caching_sha2_password`` scramble is made from SHA-256 of the
        password, the digest the identity keeps, so the token itself is
        never needed.

        Args:
            peer: The address the connection comes from.
            check: Takes an engine's SHA-256 of its token; True when the login
                was made from it. It compares in constant time.

        Returns:
            The one engine whose digest passes.

        Raises:
            IdentityError: 401 when the connection is not from this machine, or
                no engine's digest passes, or more than one does.
        """
        ...


class CachedIdentity:
    """
    A cache in front of an :class:`Identity`: one real answer per engine and label, kept for a while.

    Grants are kept for at most ``ttl`` seconds (60 by default, the plan's bound
    on how long a decrypted key may sit in memory) and dropped at once by
    :meth:`forget_control`, :meth:`forget_engine` and :meth:`forget_row`, which
    the server calls when a control releases its engine, its accounts change,
    an engine ends, or a keyring row is deleted or changed.
    Refusals are never cached, so a control that has just been granted an
    account is served on the next request. What is cached is the grant, never
    the right to use it: every request, a cache hit included, first asks the
    inner identity's :meth:`Identity.admits` (the engine holds the label's
    control now, and the request's binding is that control's, R396), one
    dictionary read each in the server, so a grant one binding fetched serves
    no request of another control.

    Concurrent first requests for the same label share one real answer. An
    answer still being fetched when a forget arrives serves the requests that
    asked for it, but is not kept: otherwise a revocation could be undone by a
    lookup that started before it.

    The engine cache is keyed on the token's SHA-256, so the raw token is never
    held here beyond the request that carried it.
    """

    def __init__(self, inner: Identity, *, ttl: float = 60.0, clock: Callable[[], float] = time.monotonic) -> None:
        """
        Args:
            inner: The real answers.
            ttl: Seconds a grant is kept.
            clock: A monotonic clock, injectable for tests.
        """
        self._inner = inner
        self._ttl = ttl
        self._clock = clock
        self._engines: Dict[Tuple[Optional[str], Optional[str]], Tuple[float, EngineRef]] = {}
        self._grants: Dict[Tuple[str, str, str], Tuple[float, Grant]] = {}
        self._pending: Dict[Tuple[str, str, str], asyncio.Future] = {}
        # Advanced by every forget: an answer fetched across a forget is not kept
        self._epoch = 0
        # Expired entries are dropped by a sweep, not only when their key is
        # asked again, so a decrypted key leaves memory near its expiry
        self._next_sweep = clock() + ttl

    def sweep(self) -> None:
        """Drop every expired grant and engine recognition."""
        now = self._clock()
        self._next_sweep = now + self._ttl
        for key in [k for k, (expires, _) in self._grants.items() if expires <= now]:
            del self._grants[key]
        for key in [k for k, (expires, _) in self._engines.items() if expires <= now]:
            del self._engines[key]

    async def sweep_forever(self) -> None:
        """
        Drop each entry at its expiry, for a proxy that may sit idle; run it as a task on the proxy's loop.

        It sleeps until the earliest expiry in the cache, or one TTL when the
        cache is empty. An entry added while it sleeps expires a full TTL after
        it was added, never before the wake-up, so no entry outlives its
        expiry by more than the loop's scheduling delay.
        """
        while True:
            self.sweep()
            expiries = [e for e, _ in self._grants.values()] + [e for e, _ in self._engines.values()]
            now = self._clock()
            await asyncio.sleep(max(0.0, min(expiries, default=now + self._ttl) - now))

    def clear(self) -> None:
        """Drop every cached answer and every lookup in flight: the service calls it when the proxy stops."""
        self._epoch += 1
        self._pending.clear()
        self._grants.clear()
        self._engines.clear()

    def _sweep_if_due(self) -> None:
        """Sweep when a TTL has passed since the last sweep: the busy path's share of the work."""
        if self._clock() >= self._next_sweep:
            self.sweep()

    async def engine_for(self, token: Optional[str], peer: Optional[str]) -> EngineRef:
        """
        Recognise the calling engine, from the cache when it can.

        Args:
            token: The engine's per-launch token, or None.
            peer: The connection's address.

        Returns:
            The engine.

        Raises:
            IdentityError: As the inner identity raises it.
        """
        # Step 1: a recent answer for the same proof, found by the token's digest
        self._sweep_if_due()
        digest = hashlib.sha256(token.encode('utf-8')).hexdigest() if token is not None else None
        key = (digest, peer)
        now = self._clock()
        hit = self._engines.get(key)
        if hit is not None and hit[0] > now:
            return hit[1]

        # Step 2: the real answer, kept unless a forget arrived meanwhile
        epoch = self._epoch
        engine = await self._inner.engine_for(token, peer)
        if epoch == self._epoch:
            self._engines[key] = (now + self._ttl, engine)
        return engine

    async def grant(self, engine: EngineRef, label: Label, provider: str) -> Grant:
        """
        Resolve a label, from the cache when it can.

        Args:
            engine: The calling engine.
            label: The label.
            provider: The provider named in the request's path.

        Returns:
            The grant.

        Raises:
            IdentityError: As the inner identity raises it.
        """
        # Step 0: the engine holds the label's control now, inside a binding of
        # that control (R396). Asked of every request, before the cache: the
        # grant is keyed by engine and label, never by binding, so a hit (or a
        # lookup another request started) is served only to a request this check passed
        await self._inner.admits(engine, label)

        # Step 1: a recent grant for the same engine, label and provider
        self._sweep_if_due()
        key = (engine.engine_id, str(label), provider)
        now = self._clock()
        hit = self._grants.get(key)
        if hit is not None and hit[0] > now:
            return hit[1]

        # Step 2: a first request already asking: wait for its answer
        pending = self._pending.get(key)
        if pending is not None:
            try:
                return await asyncio.shield(pending)
            except asyncio.CancelledError:
                # The request that asked was cancelled (its stream cut, its
                # client gone), not this one: this request asks afresh. One
                # asked to cancel itself too (a control release cuts both in one
                # tick) stays cancelled, whatever became of the shared lookup
                task = asyncio.current_task()
                if not pending.cancelled() or (task is not None and task.cancelling()):
                    raise
                # Its admission is checked again: it was counted as it first
                # asked, so serving it on its hold counts nothing more, but a
                # refusal now (its binding ended meanwhile) is new (R396)
                return await self.grant(engine.recheck(), label, provider)

        # Step 3: ask once; share the answer (or the refusal) with the waiters,
        # and keep only a grant. The grant carries the ticket taken before it
        # was asked for, so a token flow knows it as read before any row
        # forget that came while it was asked, waited on or held (R339)
        future: asyncio.Future = asyncio.get_running_loop().create_future()
        self._pending[key] = future
        epoch = self._epoch
        read = ticket()
        try:
            granted = replace(await self._inner.grant(engine, label, provider), read=read)
        except asyncio.CancelledError:
            # This request was cancelled, not the lookup's answer: the waiters
            # see a cancelled lookup and ask afresh (Step 2), never this error
            future.cancel()
            raise
        except BaseException as error:
            future.set_exception(error)
            future.exception()  # retrieved here, so an unwaited refusal is not logged as lost
            raise
        else:
            # A forget during the lookup may have revoked what it found: serve
            # the requests that asked, keep nothing
            if epoch == self._epoch:
                self._grants[key] = (self._clock() + self._ttl, granted)
            future.set_result(granted)
            return granted
        finally:
            # Only this lookup's own entry: a forget may have dropped it, and a
            # newer lookup for the same key may have taken its place
            if self._pending.get(key) is future:
                del self._pending[key]

    async def admits(self, engine: EngineRef, label: Label) -> None:
        """
        Check that the engine holds the label's control, every time: never cached.

        The answer is one dictionary read in the server, and a cached yes would
        outlive a released hold.

        Args:
            engine: The calling engine.
            label: The label the request carries.

        Raises:
            IdentityError: As the inner identity raises it.
        """
        await self._inner.admits(engine, label)

    async def engine_matching(self, peer: Optional[str], check: Callable[[bytes], bool]) -> EngineRef:
        """
        Recognise an engine by a check of its stored digest, every time: never cached.

        Each login brings its own nonce, so no answer could be reused.

        Args:
            peer: The connection's address.
            check: Takes an engine's digest; True when the login was made from it.

        Returns:
            The engine.

        Raises:
            IdentityError: As the inner identity raises it.
        """
        return await self._inner.engine_matching(peer, check)

    def forget_control(self, control_id: str) -> None:
        """
        Drop every grant of one control.

        Args:
            control_id: The control's id (``=control/<hex>``).
        """
        # Lookups in flight serve the requests already waiting on them; a
        # request from now on starts its own, so none joins a stale answer
        self._epoch += 1
        self._pending.clear()
        for key in [k for k, (_, g) in self._grants.items() if g.control_id == control_id]:
            del self._grants[key]

    def forget_row(self, row_id: str) -> None:
        """
        Drop every grant read from one keyring row: the row was deleted, or its secret, fields, scopes or status changed.

        As :meth:`forget_control`, a lookup in flight across it serves the
        requests already waiting on it and keeps nothing.

        Args:
            row_id: The row's id; an empty one drops nothing (a grant from no row carries an empty one).
        """
        if not row_id:
            return
        self._epoch += 1
        self._pending.clear()
        for key in [k for k, (_, g) in self._grants.items() if g.row_id == row_id]:
            del self._grants[key]

    def forget_engine(self, engine_id: str) -> None:
        """
        Drop an engine's recognition and every grant it was given.

        Args:
            engine_id: The engine's id.
        """
        self._epoch += 1
        self._pending.clear()
        for key in [k for k, (_, e) in self._engines.items() if e.engine_id == engine_id]:
            del self._engines[key]
        for key in [k for k in self._grants if k[0] == engine_id]:
            del self._grants[key]
