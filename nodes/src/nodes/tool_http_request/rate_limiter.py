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
Rate limits for HTTP requests, counted in the caller's ``self.state``.

Three independent limits:
  - requests per second  (a one-second window)
  - requests per minute  (a one-minute window)
  - concurrent requests  (an in-flight count)

The counts live in the node's state, which the server keeps in the caller's
scope (the default door), so every replica serving the caller counts against
the same limits (a limiter held per process let N replicas send N times the
limit). Each caller has limits of their own: N callers of one deployment may
together send N times a limit.

A LIMITER is named by what it limits, never by a node: the URL whitelist the
node may reach (``limiter_id``). Every http node of one caller with the same
whitelist counts against one set of counters, each refusing by its own
configured numbers, so two nodes calling one API share its budget; a node with
another whitelist counts apart. Its keys are ``tool_http_request.<limiter>.``
followed by ``inflight``, ``second:<n>`` or ``minute:<n>``.

The window counters move with the state store's atomic ``incr`` and expire a
window after they close, so a limiter holds at most seven live keys of the
caller's pool of 64, which every node of every pipeline shares: a write the
full pool refuses fails the request with that refusal, not a rate-limit error.
The windows are fixed, not sliding: a burst straddling a boundary can reach
twice a limit for an instant.

The in-flight slots are one value, ``{slot id: taken at}``, read and written
under the state lock. Each slot expires on its own, ``_SLOT_TTL`` after it was
taken, so a replica that died mid-request gives its slot back then whatever
traffic follows; a refused attempt writes nothing, so it never keeps a dead
slot alive. A request refused by one limit, or stopped by a failing state
operation, gives back what it took from the others.
"""

from __future__ import annotations

import contextlib
import hashlib
import time
import uuid
from typing import Any, Dict, Iterable, NamedTuple

from rocketlib import warning


class RateLimitError(Exception):
    """Raised when a request is rejected due to rate limiting."""


# Defaults used when services.json omits the fields.
DEFAULT_MAX_PER_SECOND = 10
DEFAULT_MAX_PER_MINUTE = 100
DEFAULT_MAX_CONCURRENT = 5

#: Every key of the node starts with its provider: the caller's pool is shared by every node.
_KEY_PREFIX = 'tool_http_request'

#: The limiter of a node whose whitelist is empty: every public URL.
ANY_URL = 'any'

#: The name of the in-flight slots under a limiter: ``{slot id: taken at (epoch seconds)}``.
_INFLIGHT = 'inflight'

#: A slot outlives the longest request (300 s) by a margin, so a replica that
#: died mid-request gives its slot back this long after it took it.
_SLOT_TTL = 330


class RateLimits(NamedTuple):
    """The control's limits, which every call of it is counted against."""

    per_second: int
    per_minute: int
    concurrent: int


def limiter_id(url_patterns: Iterable[str]) -> str:
    """
    The name of the limiter a node's requests count against: what the node may reach.

    The whitelist is what the limits protect: every node of the caller that
    may reach the same URLs counts against the same counters, whatever its
    node id or pipeline, and a node that reaches others counts apart. The
    order and repetition of the patterns do not matter.

    Args:
        url_patterns: The whitelist's regex sources, as configured.

    Returns:
        ``ANY_URL`` for an empty whitelist (every public URL), else the first
        16 hex digits of the SHA-256 of the distinct patterns, sorted.
    """
    # Step 1: the patterns as a set: two whitelists listing the same patterns are one
    patterns = sorted({str(pattern) for pattern in url_patterns if str(pattern)})
    if not patterns:
        return ANY_URL

    # Step 2: a short fixed-length name, so a long whitelist never makes a long key
    return hashlib.sha256('\n'.join(patterns).encode('utf-8')).hexdigest()[:16]


class StateRateLimiter:
    """One call's rate limits over the caller's state, counted under one limiter."""

    def __init__(self, state: Any, limits: RateLimits, limiter: str) -> None:
        """
        Bind the limits to a binding's state door and to the limiter they count under.

        Args:
            state: The instance's ``self.state``.
            limits: The call's limits.
            limiter: The limiter's name (``limiter_id``): the keys this call's counts live under.
        """
        # The door, this call's numbers, and the name every key of the limiter carries
        self._state = state
        self._limits = limits
        self._limiter = limiter

    def _key(self, name: str) -> str:
        """The state key of one of this limiter's counters: ``tool_http_request.<limiter>.<name>``."""
        return f'{_KEY_PREFIX}.{self._limiter}.{name}'

    def acquire(self) -> str:
        """
        Take an in-flight slot and a request from both windows, or raise.

        Returns:
            The slot taken, for ``release``.

        Raises:
            RateLimitError: A limit is reached; nothing stays taken.
            Exception: A state operation failed; what was taken is given back
                (as far as the state store lets it) and the failure is raised.
        """
        # 1. The in-flight slot first, so a refused request never spends a window
        slot = self._take_slot()

        # 2. The two windows; a refusal or a failure gives the slot back
        try:
            self._spend_windows()
        except BaseException:
            # Best effort: a slot that cannot be given back expires on its own
            with contextlib.suppress(Exception):
                self._give_back(slot)
            raise
        return slot

    def release(self, slot: str) -> None:
        """
        Give an in-flight slot back after its request completes.

        Best effort: the request has already run, so a failing state operation
        here must not turn its response into an error, nor replace the error the
        request raised. A slot that is not given back expires on its own,
        ``_SLOT_TTL`` seconds after it was taken.

        Args:
            slot: What ``acquire`` returned.
        """
        try:
            self._give_back(slot)
        except Exception as error:
            warning(
                f'tool_http_request: a rate-limit slot was not given back ({error}); it expires within {_SLOT_TTL} s'
            )

    # ---- The in-flight slots --------------------------------------------------

    def _live_slots(self, now: float) -> Dict[str, float]:
        """The slots not yet expired; the caller holds the slots' lock."""
        slots = self._state.get(self._key(_INFLIGHT)) or {}
        return {slot: taken for slot, taken in slots.items() if now - taken < _SLOT_TTL}

    def _take_slot(self) -> str:
        """
        Take an in-flight slot, atomically across every replica.

        Returns:
            The slot's id.

        Raises:
            RateLimitError: Every slot is taken; nothing is written, so no slot's expiry moves.
        """
        # Step 1: the limiter's slots, read and written under their lock
        state, key = self._state, self._key(_INFLIGHT)
        concurrent = self._limits.concurrent
        with state.lock(key):
            # Step 2: a full set of live slots refuses before anything is written
            now = time.time()
            slots = self._live_slots(now)
            if len(slots) >= max(concurrent, 1):
                raise RateLimitError(
                    f'Too many concurrent requests: max {concurrent} in-flight. '
                    'Please wait for an ongoing request to complete.'
                )

            # Step 3: a new slot; the value outlives its newest slot, each slot expires by its own time
            slot = uuid.uuid4().hex
            slots[slot] = now
            state.put(key, slots, ttl=_SLOT_TTL)
        return slot

    def _give_back(self, slot: str) -> None:
        """Remove one slot (a slot already expired is simply gone)."""
        # Under the slots' lock: the live slots, written back only when this one was among them
        state, key = self._state, self._key(_INFLIGHT)
        with state.lock(key):
            slots = self._live_slots(time.time())
            if slots.pop(slot, None) is not None:
                state.put(key, slots, ttl=_SLOT_TTL)

    # ---- The windows ----------------------------------------------------------

    def _spend_windows(self) -> None:
        """
        Take one request from the second and the minute window.

        Raises:
            RateLimitError: A window is full.
            Exception: A state operation failed.
            In both cases every window this call counted is given back.
        """
        # Step 1: this second's and this minute's counters of the limiter, each with its expiry and refusal
        state = self._state
        limits = self._limits
        now = time.time()
        windows = (
            (
                self._key(f'second:{int(now)}'),
                2,
                limits.per_second,
                f'Rate limit exceeded: max {limits.per_second} requests per second. Please retry after a short delay.',
            ),
            (
                self._key(f'minute:{int(now // 60)}'),
                120,
                limits.per_minute,
                f'Rate limit exceeded: max {limits.per_minute} requests per minute. Please retry after a short delay.',
            ),
        )

        # Step 2: each window counted in turn, remembered so a refusal gives it back
        counted = []
        try:
            for key, ttl, limit, refusal in windows:
                count = state.incr(key, 1, ttl=ttl)
                counted.append((key, ttl))
                if count > max(limit, 1):
                    raise RateLimitError(refusal)
        except BaseException:
            # Each counted window once, newest first; a window that cannot be
            # given back closes within its own ttl
            for key, ttl in reversed(counted):
                with contextlib.suppress(Exception):
                    state.incr(key, -1, ttl=ttl)
            raise
