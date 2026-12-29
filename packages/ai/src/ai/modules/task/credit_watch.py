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
The credit watch: what the server knows about each paying org's credit, kept in one place.

Whether an org may spend is one question per ORG, not one per pipeline, per
request or per task: every control an org pays for draws on the same balance.
The watch asks the account once (``AccountBase.check_spend``), remembers the
answer, and says when it will look again: soon for an org that is nearly out
or already refused, seldom for one with plenty
(``AccountBase.spend_allow_seconds``, kept between
``CONST_SPEND_ALLOW_SECONDS`` and ``CONST_SPEND_ALLOW_MAX_SECONDS``).

Three callers read it, and none of them asks the account itself:

- the request path (``DataCommands._require_credit``): a request of a control
  whose paying org is refused is not routed to its engine;
- every start, restart and engine build (``TaskServer._require_start_credit``);
- the task's own pipe gate (``spend.check``), for the pipes the server never
  sees: a scan's, a listener's.

The server's sweep (``TaskServer._watch_credit``) looks again at the orgs that
pay for its open controls and engines as each one comes due. When an org that
was allowed is refused, the watch tells the server (``on_stop``), which tells
the engines running that org's work to forget the allows they hold: their next
pipe asks, and is refused here without the account being asked again.

An org's balance may end below zero: the work in flight when it is refused
finishes and is charged.
"""

import asyncio
import time
from typing import Callable, Dict, Iterable, List, NamedTuple, Optional

from rocketlib import debug

from ai.constants import CONST_SPEND_ALLOW_MAX_SECONDS, CONST_SPEND_ALLOW_SECONDS


class _Verdict(NamedTuple):
    """What the account last said about an org, and when the watch looks again.

    Attributes:
        refusal: Why the org may not spend, or None while it may.
        due: The monotonic time from which the verdict is read afresh.
    """

    refusal: Optional[str]
    due: float


def _next_look(allow_seconds: float) -> float:
    """
    Seconds until an allowed org is looked at again, kept within the server's shortest and longest wait.

    Args:
        allow_seconds: What the account answered (``AccountBase.spend_allow_seconds``).

    Returns:
        ``allow_seconds`` when it lies between the two bounds, else the bound
        it passed. Anything that is not a number of seconds above the
        shortest (zero, a negative, NaN) is the shortest.
    """
    if allow_seconds >= CONST_SPEND_ALLOW_MAX_SECONDS:
        return CONST_SPEND_ALLOW_MAX_SECONDS
    if allow_seconds > CONST_SPEND_ALLOW_SECONDS:
        return allow_seconds
    return CONST_SPEND_ALLOW_SECONDS


class CreditWatch:
    """The server's record of which paying orgs may spend, read from the account only as each org comes due."""

    def __init__(self) -> None:
        """Create a watch that knows no org and tells nobody."""
        self._verdicts: Dict[str, _Verdict] = {}
        # One read of the account at a time per org: everyone who asks meanwhile waits for that one answer
        self._reading: Dict[str, 'asyncio.Future[Optional[str]]'] = {}
        self._on_stop: Optional[Callable[[str], None]] = None

    def reset(self, on_stop: Optional[Callable[[str], None]] = None) -> None:
        """
        Forget every org, and name who is told when an org stops (a server's start, and tests).

        Args:
            on_stop: Called with the org id when an org that was allowed, or
                not known yet, is refused. None for nobody.
        """
        self._verdicts.clear()
        self._reading.clear()
        self._on_stop = on_stop

    def refusal(self, org_id: str) -> Optional[str]:
        """
        Why the org is refused, from what the watch already holds. Asks nobody.

        Args:
            org_id: The paying org.

        Returns:
            The refusal while the org's last verdict is one; None for an org
            that is allowed or not known.
        """
        verdict = self._verdicts.get(org_id)
        return verdict.refusal if verdict is not None else None

    def due(self, org_id: str, now: float) -> bool:
        """
        Whether the org's verdict is to be read afresh.

        Args:
            org_id: The paying org.
            now: The monotonic time.

        Returns:
            True for an org the watch does not know, or whose verdict's time has come.
        """
        verdict = self._verdicts.get(org_id)
        return verdict is None or now >= verdict.due

    async def verdict(self, org_id: str) -> Optional[str]:
        """
        Whether the org may spend: None, or the refusal to show.

        The verdict the watch holds answers until it is due; then the account
        is asked, once however many callers ask together.

        Args:
            org_id: The paying org.

        Returns:
            None while the org may spend, else the account's refusal.

        Raises:
            Exception: The account could not be read. Nothing is remembered,
                so the next caller asks again.
        """
        if not self.due(org_id, time.monotonic()):
            return self._verdicts[org_id].refusal
        return await self._read(org_id)

    def _reading_of(self, org_id: str) -> 'asyncio.Future[Optional[str]]':
        """
        The read of the account about the org: the one under way, or a new one started now.

        A read runs to its end whoever waits for it. One that fails is logged here, since nobody may be
        waiting (the sweep waits for none), and remembers nothing: the org stays due.

        Args:
            org_id: The paying org.

        Returns:
            The read: its result is the account's refusal or None, its exception the read's failure.
        """
        reading = self._reading.get(org_id)
        if reading is None:
            reading = self._reading[org_id] = asyncio.ensure_future(self._ask(org_id))

            def ended(done: 'asyncio.Future[Optional[str]]') -> None:
                # The next caller starts a new read
                if self._reading.get(org_id) is done:
                    del self._reading[org_id]
                failure = None if done.cancelled() else done.exception()
                if failure is not None:
                    debug(f'Credit watch: org {org_id} could not be read: {failure}')

            reading.add_done_callback(ended)
        return reading

    async def _read(self, org_id: str) -> Optional[str]:
        """
        Ask the account about the org, joining a read already under way.

        Args:
            org_id: The paying org.

        Returns:
            The account's refusal, or None.

        Raises:
            Exception: The read failed (every caller waiting on it gets the same failure).
        """
        # A caller that is cancelled leaves the read to the others waiting on it
        return await asyncio.shield(self._reading_of(org_id))

    async def _ask(self, org_id: str) -> Optional[str]:
        """
        One read of the account: the verdict, when to look again, and the stop when the org just ran out.

        Args:
            org_id: The paying org.

        Returns:
            The account's refusal, or None.
        """
        from ai.account import account

        # Step 1: the verdict, and for an allow how long the account says it may stand
        refusal = await account.check_spend(org_id)
        if refusal:
            # A refused org is looked at again soon, so a top-up is seen within the shortest wait
            wait = CONST_SPEND_ALLOW_SECONDS
        else:
            wait = _next_look(float(await account.spend_allow_seconds(org_id)))

        # Step 2: remember it; an org that was not refused before and is now has just stopped
        was = self._verdicts.get(org_id)
        self._verdicts[org_id] = _Verdict(refusal or None, time.monotonic() + wait)
        if refusal and (was is None or was.refusal is None) and self._on_stop is not None:
            self._on_stop(org_id)
        return refusal or None

    def sweep(self, org_ids: Iterable[str]) -> List['asyncio.Future[Optional[str]]']:
        """
        Start a read of each of the orgs whose verdict is due, and forget the orgs nobody names any more.

        Waits for nothing. Each org is read on its own, so a slow answer
        about one org delays neither the look at another nor the next sweep;
        an org whose read is still under way is not read a second time. A
        failed read is logged and leaves the org's verdict as it was, due
        still, so the next sweep reads it again.

        Args:
            org_ids: The orgs that pay for the server's open work now.

        Returns:
            The reads this sweep started, for a caller that wants to wait for them.
        """
        watched = {org_id for org_id in org_ids if org_id}
        now = time.monotonic()
        # Step 1: an org with no open work is forgotten once its verdict is due (a request that
        # arrives for it later reads it afresh)
        for org_id in [known for known in self._verdicts if known not in watched and self.due(known, now)]:
            del self._verdicts[org_id]
        # Step 2: the due ones that are not being read already, each started once
        return [
            self._reading_of(org_id)
            for org_id in sorted(watched)
            if self.due(org_id, now) and org_id not in self._reading
        ]


# The one watch of this process; see the module docstring
credit_watch = CreditWatch()
