# Copyright 2026 Aparavi Software AG. MIT License.
"""Server-owned task registry.

The RocketRide SDK has no client-side task registry: ``use()`` returns a
control id in its token slot and the task address beside it, and
enumerate/terminate/monitor across separate tool calls need somewhere to
keep ``{address -> instance + metadata}``. This is a plain in-memory dict,
scoped to a single asyncio event loop (one process, one persistent
``RocketRideClient``) — it is NOT thread-safe and must not be shared across
event loops or accessed concurrently from multiple threads.

Entries are keyed by the task ADDRESS (``developerId.pipelineId.source``,
stable across runs) and carry the INSTANCE: the control id ``use()`` minted
for this run (plan section 1, C.22). Every MCP verb names the control id in
its ``address`` argument, so ``get``/``remove`` find an entry by either
handle.

The registry is also where the dropper widget's upload nonces live (plan
3.7): ``run_dropper_pipe`` mints a one-time nonce bound to the task instance
it just started and to the caller credential the tool call ran under, and
the ``/mcp/upload/{nonce}`` route consumes it. A nonce is valid only while
its INSTANCE is the one tracked at that address -- a fresh launch at the
same address (a new control id) drops the earlier run's nonces, ``remove``
(the ``terminate`` tool) and eviction drop them with the task, and a
replacement link is refused once the instance it was minted for is gone.
A run restarted or terminated OUTSIDE MCP never reaches this registry; the
route asks the engine whether the control id is still live at upload time
and drops that run's nonces when it is not (``drop_run_upload_nonces``).

Eviction never takes a run whose upload link is live: a run whose latest
link was issued less than ``UPLOAD_LINK_IDLE_SECONDS`` ago (an engine run's
default idle ttl; an upload accepted on a live link renews it, and issues
the next link), or less than the run's own idle ``ttl`` ago when the run
was started with a shorter one (the engine ends such a run at that ttl, so its link
holds nothing past it). A full registry evicts the oldest run without a
live link. At most ``MAX_UPLOAD_LINK_RUNS`` runs (half of ``MAX_TASKS``)
hold live links at once, so there is always such a run to evict, and one
caller (one credential) holds at most ``MAX_UPLOAD_LINK_RUNS_PER_CALLER`` of
them, so no caller can take every slot; a link for one more run (a run
another caller's live link holds included) is refused (``UploadLinksFull``)
rather than taken from another caller.

The per-caller cap is per credential, not per user or org: the MCP module
forwards the caller's credential to the engine, which resolves it, and never
learns the principal behind it, so one principal holding several credentials
(API keys, OAuth tokens) holds a share of links for each.
"""

import hashlib
import secrets
import time
from typing import Any, Dict, List, Optional

from ai.constants import CONST_DEFAULT_TTL

# Bound on registry size: entries leak when cleanup paths are skipped (a
# failed terminate, a client that stops mid-run and never polls monitor to
# a terminal state). The registry is advisory metadata — evicting an entry
# never invalidates the engine-side task, it only drops bookkeeping — so a
# cap keeps a long-lived process bounded. The oldest entry without a live
# upload link goes first.
MAX_TASKS = 512

# Bound on live (unconsumed) nonces per task: every ``run_dropper_pipe`` call
# and every accepted upload mints one, so a caller re-running the tool with
# ``use_existing`` against the same task would otherwise grow the map
# unboundedly. The oldest nonce for that task is dropped first.
MAX_UPLOAD_NONCES_PER_TASK = 8

# How long an issued upload link keeps its run from eviction: the idle ttl an
# engine run gets by default, after which such a run has ended on its own. A
# link older than this still redeems while its run is tracked; it only stops
# holding the run in the registry.
UPLOAD_LINK_IDLE_SECONDS = CONST_DEFAULT_TTL

# Bound on runs holding a live upload link at once. Kept below ``MAX_TASKS`` so
# a full registry always has a run without one to evict; a link for one more
# run is refused instead.
MAX_UPLOAD_LINK_RUNS = MAX_TASKS // 2

# Bound on runs holding a live upload link for ONE caller (one credential, or
# the shared client when no credential is bound): an eighth of the slots, so a
# single caller starting runs in a loop cannot take every slot and lock the
# other callers out for the link window. Its next run is refused instead.
MAX_UPLOAD_LINK_RUNS_PER_CALLER = MAX_UPLOAD_LINK_RUNS // 8

# The clock link ages are read on (monotonic: immune to wall-clock changes).
_now = time.monotonic


class UploadLinksFull(Exception):
    """No upload link was issued: every slot is held live, or the caller holds its own share of them."""


def _caller_key(caller_auth: Optional[str]) -> str:
    """The key a link's holder is counted under: a digest of its credential, so no second copy of it is kept.

    Args:
        caller_auth: The credential the minting call ran under, or ``None`` on the shared-client path.

    Returns:
        str: The SHA-256 hex digest of the credential; ``''`` for the shared client.
    """
    return '' if caller_auth is None else hashlib.sha256(caller_auth.encode('utf-8')).hexdigest()


class TaskRegistry:
    """In-memory ``{address -> {'instance': control id, **metadata}}`` registry, bounded at ``MAX_TASKS``.

    Single-event-loop use only; not thread-safe.
    """

    def __init__(self) -> None:
        self._tasks: Dict[str, Dict[str, Any]] = {}
        # nonce -> {'token': task address, 'instance': the control id it was
        #           minted for, 'caller_auth': credential or None}
        self._upload_nonces: Dict[str, Dict[str, Any]] = {}
        # address -> when its latest upload link was issued (``_now``), and
        # who it was issued to (``_caller_key``); an address leaves both with
        # its nonces (``_drop_upload_nonces``)
        self._link_issued: Dict[str, float] = {}
        self._link_holder: Dict[str, str] = {}

    # ------------------------------------------------------------------
    # Tasks
    # ------------------------------------------------------------------

    def _address_of(self, handle: str) -> Optional[str]:
        """The address of the entry ``handle`` names: the address itself, or the instance (control id)."""
        if handle in self._tasks:
            return handle
        return next((address for address, entry in self._tasks.items() if entry.get('instance') == handle), None)

    def add(self, address: str, *, instance: str, **metadata: Any) -> None:
        """Register the run ``instance`` at ``address``, replacing any prior entry.

        At ``MAX_TASKS`` entries the oldest without a live upload link is
        evicted (dict preserves insertion order) so leaked tokens can't grow
        the process forever; ``MAX_UPLOAD_LINK_RUNS`` keeps one available. An
        evicted task takes its upload nonces with it.

        The address is reused by every later run of the same project/source
        and the engine never tells this registry when a run expires, so the
        INSTANCE decides what a re-add means: the same control id (``use()``
        with ``use_existing`` attached to the live run) refreshes the entry
        and keeps its nonces; a different one is a new run, and the earlier
        run's nonces die with it -- they must never redeem into a run that
        is not the one they were minted for, carrying the earlier caller.

        Args:
            address: The task address (``use()``'s ``address``).
            instance: The control id of this run (``use()``'s token slot).
            **metadata: Advisory metadata stored with the entry. ``ttl`` is
                the idle ttl (seconds) the run was started with: when shorter
                than ``UPLOAD_LINK_IDLE_SECONDS`` it bounds how long the run's
                upload link holds a slot. A re-add of the same run without one
                keeps the ttl already recorded (an attach does not restart the run).
        """
        previous = self._tasks.pop(address, None)  # re-add moves the entry to newest
        if previous is not None and previous.get('instance') != instance:
            self._drop_upload_nonces(address)
        elif previous is not None and 'ttl' not in metadata and 'ttl' in previous:
            # The same run attached again: its ttl is still the one it was started with
            metadata['ttl'] = previous['ttl']
        # Room for one more: the oldest run holding no live upload link goes
        # (the oldest of all only if every run holds one, which the link cap
        # rules out)
        while len(self._tasks) >= MAX_TASKS:
            now = _now()
            evicted = next(
                (held for held in self._tasks if not self._holds_live_link(held, now)), next(iter(self._tasks))
            )
            self._tasks.pop(evicted)
            self._drop_upload_nonces(evicted)
        self._tasks[address] = {'instance': instance, **metadata}

    def remove(self, handle: str) -> None:
        """Drop the entry ``handle`` names (address or control id) and its upload nonces. A no-op if absent."""
        address = self._address_of(handle)
        if address is None:
            return
        self._tasks.pop(address, None)
        self._drop_upload_nonces(address)

    def get(self, handle: str) -> Optional[Dict[str, Any]]:
        """Return ``{'token': address, 'instance': control id, **metadata}`` for ``handle``, or ``None``."""
        address = self._address_of(handle)
        if address is None:
            return None
        return {'token': address, **self._tasks[address]}

    def list(self) -> List[Dict[str, Any]]:
        """Return ``[{'token': address, 'instance': control id, **metadata}, ...]`` for every registered task."""
        return [{'token': address, **entry} for address, entry in self._tasks.items()]

    def instance_of(self, handle: str) -> Optional[str]:
        """The control id tracked for ``handle`` (address or control id), or ``None`` when untracked."""
        address = self._address_of(handle)
        return None if address is None else self._tasks[address]['instance']

    # ------------------------------------------------------------------
    # Upload nonces (plan 3.7)
    # ------------------------------------------------------------------

    def issue_upload_nonce(self, handle: str, caller_auth: Optional[str], *, instance: Optional[str] = None) -> str:
        """Mint a one-time upload nonce for the tracked task ``handle`` names.

        The nonce is bound to the task INSTANCE (the control id tracked at
        that address when it is minted) AND to ``caller_auth`` -- the
        credential the minting tool call ran under (``identity.CALLER_AUTH``;
        ``None`` on the shared-client path) -- so the upload route can
        forward the bytes into that run as that caller. Only a tracked task
        can carry a nonce: the route must never accept an upload into a task
        this registry has already let go.

        Args:
            handle: The task address or its control id, already registered via ``add``.
            caller_auth: The caller credential to forward the upload with.
            instance: When given (a replacement link for a redeemed nonce),
                the control id that nonce was minted for; the link is refused
                when a fresh launch has since taken the address over, since
                it would carry the earlier caller into the new run.

        Returns:
            str: The URL-safe nonce.

        Raises:
            KeyError: nothing is tracked for ``handle``, or ``instance`` is
                not the control id tracked there.
            UploadLinksFull: the run holds no live link and
                ``MAX_UPLOAD_LINK_RUNS`` other runs do; or the run holds no
                live link of this caller's (none, or another caller's, which
                this one would take over) and ``MAX_UPLOAD_LINK_RUNS_PER_CALLER``
                live runs are this caller's already. No link is taken from them,
                and a refused takeover leaves the run with its holder.
        """
        address = self._address_of(handle)
        if address is None:
            raise KeyError(handle)
        current = self._tasks[address]['instance']
        if instance is not None and instance != current:
            raise KeyError(handle)

        # A run that does not hold a live link yet takes one of the capped
        # slots; when none is free the new link is refused, never an old one dropped
        now = _now()
        caller = _caller_key(caller_auth)
        held = self._holds_live_link(address, now)
        if not held or self._link_holder.get(address) != caller:
            live = [run for run in self._link_issued if self._holds_live_link(run, now)]
            retry = (
                f'no upload link was issued for {handle}. Retry once one of those runs ends (terminate) or its '
                f"link goes unused for {UPLOAD_LINK_IDLE_SECONDS // 60} minutes (or the run's shorter ttl)"
            )
            # Only a run taking a free slot adds to the total; a live run changing holders does not
            if not held and len(live) >= MAX_UPLOAD_LINK_RUNS:
                raise UploadLinksFull(
                    f'this MCP server already holds live upload links for {len(live)} runs, its limit; {retry}'
                )

            # Nor may one caller hold more than its share, so it cannot lock the other callers out: that
            # counts a live run another caller holds (an attach to it) as one more of this caller's
            mine = sum(1 for run in live if self._link_holder.get(run) == caller)
            if mine >= MAX_UPLOAD_LINK_RUNS_PER_CALLER:
                raise UploadLinksFull(
                    f'you already hold live upload links for {mine} runs, the limit for one caller on this MCP '
                    f'server; {retry}'
                )

        # Mint the nonce and renew the run's hold on the registry, in the minting caller's name
        self._make_nonce_room(address)
        nonce = secrets.token_urlsafe(32)
        self._upload_nonces[nonce] = {'token': address, 'instance': current, 'caller_auth': caller_auth}
        self._link_issued[address] = now
        self._link_holder[address] = caller
        return nonce

    def restore_upload_nonce(self, nonce: str, bound: Dict[str, Any]) -> bool:
        """Put a redeemed nonce back, unspent, while the run it names is still the one tracked.

        For a request that redeemed ``nonce`` and then could not learn whether
        its run is still live (the engine did not answer the status call): no
        link is spent on a transport failure, so the same URL retries. Refused
        when the entry has left the tracker or a fresh launch took the address
        over meanwhile -- the nonce died with that run, as it would have unredeemed.

        Args:
            nonce: The nonce ``consume_upload_nonce`` just redeemed.
            bound: What that redemption returned (``token``, ``instance``, ``caller_auth``).

        Returns:
            bool: True when the nonce is live again.
        """
        address = bound['token']
        entry = self._tasks.get(address)
        if entry is None or entry['instance'] != bound['instance']:
            return False
        self._make_nonce_room(address)
        self._upload_nonces[nonce] = dict(bound)
        return True

    def drop_run_upload_nonces(self, address: str, instance: str) -> None:
        """Forget every nonce of the run ``instance`` at ``address``: the engine no longer serves that control.

        The upload route calls this when the status lookup of a redeemed
        nonce's control id is refused (a run restarted or terminated outside
        MCP). Only that run's nonces go: a no-op when a fresh launch took the
        address over meanwhile (its nonces are the new run's) or the entry is
        gone (its nonces went with it). The entry itself stays; it is advisory.

        Args:
            address: The task address the nonce was bound to.
            instance: The control id the engine refused.
        """
        entry = self._tasks.get(address)
        if entry is not None and entry['instance'] == instance:
            self._drop_upload_nonces(address)

    def has_upload_nonce(self, nonce: str) -> bool:
        """Report whether ``nonce`` is live, WITHOUT redeeming it.

        For checks the route must answer before it is willing to spend the
        nonce (a declared body size over the cap): a dead nonce is refused as
        unknown there, never echoed back as a link to retry with.
        """
        return nonce in self._upload_nonces

    def consume_upload_nonce(self, nonce: str) -> Optional[Dict[str, Any]]:
        """Redeem ``nonce`` exactly once.

        An upload accepted while its run's link holds a slot renews that hold
        from now: the upload is the run's activity, and the slot must outlast
        the forwarding so the next link is issued into it. A link redeemed
        after its window took no slot and is given none here, so the caps hold.

        Args:
            nonce: The path segment the upload route received.

        Returns:
            Optional[Dict[str, Any]]: ``{'token', 'instance', 'caller_auth'}`` on
                the first use of a live nonce; ``None`` for an unknown, already
                used, or dead (task removed/evicted/relaunched) nonce. The
                cases are indistinguishable on purpose: the route answers 404
                for all.
        """
        # Spend the nonce; an unknown or spent one renews nothing
        bound = self._upload_nonces.pop(nonce, None)
        if bound is None:
            return None

        # The run keeps the slot it holds for the upload now under way, in the same holder's name
        now = _now()
        if self._holds_live_link(bound['token'], now):
            self._link_issued[bound['token']] = now
        return bound

    def _make_nonce_room(self, address: str) -> None:
        """Drop the oldest nonces of ``address`` until one more fits under ``MAX_UPLOAD_NONCES_PER_TASK``."""
        live = [nonce for nonce, bound in self._upload_nonces.items() if bound['token'] == address]
        while len(live) >= MAX_UPLOAD_NONCES_PER_TASK:
            self._upload_nonces.pop(live.pop(0), None)

    def _holds_live_link(self, address: str, now: float) -> bool:
        """True when ``address`` was issued an upload link within its link window before ``now``.

        The window is ``UPLOAD_LINK_IDLE_SECONDS``, or the run's own idle
        ``ttl`` when it was started with a shorter one: the engine ends an
        idle run at its ttl, and each accepted upload (activity) issues the
        next link, so a link older than the ttl names a run that has ended.
        Covers a link being redeemed right now as well: its nonce is spent,
        but the run must stay tracked for the route to issue the next one, so
        redeeming a live link renews it (``consume_upload_nonce``).

        Args:
            address: The task address.
            now: The current reading of ``_now``.

        Returns:
            bool: True while the run's latest link holds its slot.
        """
        # No link issued: nothing held
        issued = self._link_issued.get(address)
        if issued is None:
            return False

        # The window: the run's own ttl when positive and shorter (0 is no timeout)
        window = UPLOAD_LINK_IDLE_SECONDS
        ttl = (self._tasks.get(address) or {}).get('ttl')
        if isinstance(ttl, (int, float)) and not isinstance(ttl, bool) and 0 < ttl < window:
            window = ttl
        return now - issued < window

    def _drop_upload_nonces(self, address: str) -> None:
        """Forget every nonce bound to ``address``, and its hold on the registry."""
        for nonce in [n for n, bound in self._upload_nonces.items() if bound['token'] == address]:
            self._upload_nonces.pop(nonce, None)
        self._link_issued.pop(address, None)
        self._link_holder.pop(address, None)
