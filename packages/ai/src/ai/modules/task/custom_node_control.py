# =============================================================================
# MIT License
# Copyright (c) 2026 Aparavi Software AG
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
Who may run published custom nodes, how much, and one log line for each thing that happens to such a run.

The account answers the policy of an organization (``AccountBase.custom_node_policy``);
a self-hosted server's account sets none, so nothing here changes it. The task
server keeps each answer for a short time (``CustomNodeControl.remember``) and
asks again every cleanup pass, so a change is seen by the next start and by the
runs already up. An answer that is missing, too old or malformed refuses: a
custom node never runs on a policy nobody could read.

Two things run such a node: a container of its own (a box, ``NodeBox``) or a
whole pipeline's engine in a container. An organization's limits count both
together. What it used (its starts this hour, its run time this day, both UTC)
is kept in the server's state store, so with a shared store every replica
counts the same and a restart forgets nothing. What runs right now is counted
in this process only.
"""

import asyncio
import math
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import quote

from rocketlib import warning

from ai.account.state_store import state_store
from ai.constants import CONST_NODE_BOX_LOG_BYTES

#: Seconds an account's answer is used before it must have been read again (three cleanup passes)
CONST_POLICY_MAX_AGE = 180.0

#: What starts every log line of this module: one line per event, ``name=value`` after it
CONST_LOG_PREFIX = '[custom-node]'

#: The two counts kept of an organization, each with the seconds of its window: starts by the hour, seconds run by the day
CONST_USAGE_WINDOWS = {'starts': 3600, 'seconds': 86400}

#: The state store's pool for one organization's counts. No node reaches it: a node's pool ends in an owner
#: (``=user/<id>``, ``state_scope``), never in this
CONST_USAGE_SCOPE = 'custom-nodes/used-by-'

#: More counts than an organization ever holds: two windows, each for its own length after its last write
CONST_USAGE_MAX_KEYS = 64

#: Seconds a stopping server waits for the last counts to be written
CONST_USAGE_FLUSH_SECONDS = 2.0

#: Seconds one read of an organization's counts may take; after that the last figures read stay
CONST_USAGE_READ_SECONDS = 5.0

#: Characters of one line of a box's output that are written to the run's log; the rest of it is dropped
CONST_BOX_LINE_CHARS = 8192

#: What an organization's answer is kept under (``CustomNodeControl.key``)
PolicyKey = Tuple[str, str, Tuple[str, ...]]


@dataclass(frozen=True)
class CustomNodePolicy:
    """
    What one organization may do with published custom nodes.

    Attributes:
        refusal: Why it may not run them, as the caller is told; None when it may.
        max_running: How many of its boxes and engines with custom nodes run at once; None for no limit of its own.
        always_on: Whether it may run them in a pipeline whose source drives itself and so never goes idle.
        starts_per_hour: How many of those it may start in an hour; None for no limit.
        hours_per_day: How many hours those may run for it in a day, added up; None for no limit.
        priority: Whether it may take the places kept back (``RR_CUSTOM_NODE_RESERVED``); without it, its boxes
            share ``RR_NODE_BOX_FREE_MAX`` places with those of every other organization without it.
    """

    refusal: Optional[str] = None
    max_running: Optional[int] = None
    always_on: bool = True
    starts_per_hour: Optional[int] = None
    hours_per_day: Optional[float] = None
    priority: bool = True


#: The policy of a server whose account sets none
CONST_ALLOW = CustomNodePolicy()


def parse_policy(answer: Any) -> CustomNodePolicy:
    """
    The policy an account answered.

    Args:
        answer: None for no policy, or a dict with any of ``refusal``, ``maxRunning``, ``alwaysOn``,
            ``startsPerHour``, ``hoursPerDay`` and ``priority``.

    Returns:
        The policy.

    Raises:
        ValueError: The answer is not one of those, or a value has the wrong type. The caller refuses the run.
    """
    if answer is None:
        return CONST_ALLOW
    if not isinstance(answer, dict):
        raise ValueError('a custom node policy is a dict or None')
    refusal = answer.get('refusal')
    if refusal is not None and (not isinstance(refusal, str) or not refusal):
        raise ValueError('refusal is a sentence or None')

    def _number(name: str, kinds: Tuple[type, ...]) -> Any:
        value = answer.get(name)
        if value is None:
            return None
        # No nan and no infinity: every count compares false with the one and stays under the other, so no limit
        if isinstance(value, bool) or not isinstance(value, kinds) or not value >= 0 or value == math.inf:
            raise ValueError(f'{name} is a number, zero or more, or None')
        return value

    for name in ('alwaysOn', 'priority'):
        if not isinstance(answer.get(name, True), bool):
            raise ValueError(f'{name} is true or false')
    return CustomNodePolicy(
        refusal=refusal,
        max_running=_number('maxRunning', (int,)),
        always_on=answer.get('alwaysOn', True),
        starts_per_hour=_number('startsPerHour', (int,)),
        hours_per_day=_number('hoursPerDay', (int, float)),
        priority=answer.get('priority', True),
    )


@dataclass
class NodeBox:
    """
    One container that runs one custom node for one caller, from the moment its place is taken until it has ended.

    Attributes:
        box_id: Its id (``BoxSpec.box_id``).
        key: Whose policy it runs on.
        priority: Whether that organization had priority when the box started.
        stop: Ends the box, given why; None when nothing can.
        started: When its place was taken (``time.monotonic``).
        ending: It was told to end, and its container may still be there.
    """

    box_id: str
    key: PolicyKey
    priority: bool = True
    stop: Optional[Callable[[str], Awaitable[Any]]] = None
    started: float = field(default_factory=time.monotonic)
    ending: bool = False

    @property
    def org_id(self) -> str:
        """The organization whose policy it runs on."""
        return self.key[0]


@dataclass
class _Count:
    """
    One count of one organization in one window.

    Attributes:
        ends: When the window is over (``time.time``).
        saved: The highest total the store answered.
        saving: What this process added and the store has not answered for yet.
        kept: What this process added and could not write: counted here only.
        held: Starts kept for something that may still start nothing (``hold_start``): counted here only.
        writing: A write of ``saving`` is under way; what is added meanwhile goes with the next one.
    """

    ends: float
    saved: int = 0
    saving: int = 0
    kept: int = 0
    held: int = 0
    writing: bool = False

    @property
    def total(self) -> int:
        """The count."""
        return self.saved + self.saving + self.kept + self.held


class CustomNodeControl:
    """The policies the server holds, what each organization used, and the counters, of one server process."""

    def __init__(self) -> None:
        """Start with nothing known: every start asks the account first."""
        self._policies: Dict[PolicyKey, Tuple[float, CustomNodePolicy]] = {}
        self._counts: Dict[str, _Count] = {}
        self._saving: Set['asyncio.Task[None]'] = set()
        #: The boxes that run for somebody, by id. A ready one that nobody has claimed is not here
        self.boxes: Dict[str, NodeBox] = {}
        self.counters: Counter = Counter()

    @staticmethod
    def key(org_id: str, user_id: str, nodes: Iterable[str]) -> PolicyKey:
        """What one answer is kept under: the organization, the person and the nodes it was asked for."""
        return (org_id or '', user_id or '', tuple(sorted(nodes)))

    def remember(self, key: PolicyKey, policy: CustomNodePolicy) -> None:
        """Keep ``policy`` as the account's answer for ``key``, read now."""
        self._policies[key] = (time.monotonic(), policy)

    def recall(self, key: PolicyKey) -> Optional[CustomNodePolicy]:
        """The answer kept for ``key``, or None when there is none or it is older than ``CONST_POLICY_MAX_AGE``."""
        kept = self._policies.get(key)
        if kept is None:
            return None
        if time.monotonic() - kept[0] > CONST_POLICY_MAX_AGE:
            del self._policies[key]
            return None
        return kept[1]

    @staticmethod
    def _usage_key(org_id: str, what: str) -> str:
        """The state store's key of an organization's count ``what`` for the window that runs now."""
        window = CONST_USAGE_WINDOWS[what]
        return f'{CONST_USAGE_SCOPE}{quote(org_id, safe="")}/{what}.{int(time.time() // window)}'

    def _count(self, org_id: str, what: str) -> _Count:
        """That count as this process holds it, made when it has none; counts whose window is over are dropped."""
        key, now = self._usage_key(org_id, what), time.time()
        if key not in self._counts:
            self._counts = {held: count for held, count in self._counts.items() if count.ends > now}
            window = CONST_USAGE_WINDOWS[what]
            self._counts[key] = _Count(ends=(now // window + 1) * window)
        return self._counts[key]

    def _add(self, org_id: str, what: str, amount: int) -> None:
        """Add to a count now, and write it to the state store behind the caller, who may hold the start gate."""
        key, count = self._usage_key(org_id, what), self._count(org_id, what)
        count.saving += amount
        if count.writing:
            return
        count.writing = True
        task = asyncio.ensure_future(self._save(key, count, CONST_USAGE_WINDOWS[what]))
        self._saving.add(task)
        task.add_done_callback(self._saving.discard)

    async def _save(self, key: str, count: _Count, window: int) -> None:
        """
        Write what a count has waiting, until nothing waits. A write that fails stays counted in this process.

        One write of a count at a time: the total a write is answered with then holds
        every write of this process before it, and none that is still counted as waiting.
        """
        scope = key.rpartition('/')[0]
        try:
            while count.saving:
                amount = count.saving
                try:
                    total = await state_store().incr(scope, key, amount, 2 * window, CONST_USAGE_MAX_KEYS)
                except BaseException as e:
                    # Whatever ended the write, an error of the store's client or a cancel too: it stays counted here
                    count.kept += amount
                    count.saving -= amount
                    if not isinstance(e, Exception):
                        raise
                    self.log('usage_not_saved', error=type(e).__name__)
                else:
                    # A read may have set a higher total meanwhile: a count only grows
                    count.saved = max(count.saved, total)
                    count.saving -= amount
        finally:
            count.writing = False

    async def read_usage(self, org_id: str) -> None:
        """
        Read what every replica counted for ``org_id``, for the gate that follows.

        A store that does not answer, or not in ``CONST_USAGE_READ_SECONDS``,
        refuses nobody and holds no start up: the last figures read, and what
        this process added since, still hold the limits.
        """
        for what in CONST_USAGE_WINDOWS:
            key, count = self._usage_key(org_id, what), self._count(org_id, what)
            try:
                total = int(await asyncio.wait_for(state_store().get(key), CONST_USAGE_READ_SECONDS) or 0)
            except Exception as e:
                # An error of the store's client too, as for a write, and no answer in time: the last figures stay
                self.log('usage_unreadable', error=type(e).__name__)
                return
            # A write under way answers with the total itself; read now, it could be counted twice
            if not count.saving:
                count.saved = max(count.saved, total)

    async def flush(self) -> None:
        """Let the counts still being written finish, for a moment (the server stops)."""
        if self._saving:
            await asyncio.wait(set(self._saving), timeout=CONST_USAGE_FLUSH_SECONDS)

    def note_start(self, org_id: str) -> None:
        """Count one box or engine with custom nodes started for ``org_id``."""
        self._add(org_id, 'starts', 1)

    def hold_start(self, org_id: str) -> Callable[[bool], None]:
        """
        Keep one of ``org_id``'s starts of this hour for something that may yet start nothing.

        It counts in this process at once, so nothing else takes its place meanwhile.

        Args:
            org_id: The organization the start would be counted for.

        Returns:
            What settles it, once: called with True the start is counted as ``note_start`` counts it, with
            False it is given back. A second call does nothing.
        """
        count = self._count(org_id, 'starts')
        count.held += 1
        settled = False

        def settle(started: bool) -> None:
            nonlocal settled
            if settled:
                return
            settled = True
            count.held -= 1
            if started:
                self.note_start(org_id)

        return settle

    def starts_in_hour(self, org_id: str) -> int:
        """How many of those were started for ``org_id`` this hour."""
        return self._count(org_id, 'starts').total

    @staticmethod
    def in_day(seconds: float) -> float:
        """The part of ``seconds``, a time that ends now, that lies in this day (a window of the count of seconds)."""
        return min(seconds, time.time() % CONST_USAGE_WINDOWS['seconds'])

    def note_end(self, org_id: str, seconds: float) -> None:
        """Add what one of those, which ran ``seconds`` and ended now, ran for ``org_id`` this day."""
        seconds = self.in_day(seconds)
        if seconds > 0:
            self._add(org_id, 'seconds', math.ceil(seconds))

    def hours_in_day(self, org_id: str, running_seconds: float = 0.0) -> float:
        """The hours those ran for ``org_id`` this day: the ended ones, ``running_seconds``, and its boxes that run."""
        count, now = self._count(org_id, 'seconds'), time.monotonic()
        boxes = sum(self.in_day(now - box.started) for box in self.boxes_of(org_id))
        return (count.total + running_seconds + boxes) / 3600

    def boxes_of(self, org_id: str) -> List[NodeBox]:
        """The boxes that run for ``org_id``."""
        return [box for box in self.boxes.values() if box.org_id == org_id]

    def log(self, event: str, **fields: Any) -> None:
        """
        Count ``event`` and write its one line: ``[custom-node] event=<event> name=value ...``.

        Args:
            event: ``started``, ``refused``, ``ended`` or ``stopped``; for a box, the first and third are
                ``box_started`` and ``box_ended``.
            **fields: What the line names, in the order given. ``reason`` is counted with the event. A value
                is written without spaces; None and '' are left out. No field carries a caller's data.
        """
        reason = fields.get('reason')
        self.counters[f'{event}:{reason}' if reason else event] += 1
        said = ' '.join(
            f'{name}={str(value).replace(" ", "_")}' for name, value in fields.items() if value not in (None, '')
        )
        warning(f'{CONST_LOG_PREFIX} event={event} {said}'.rstrip())


async def relay_box_log(
    stream: asyncio.StreamReader,
    scrub: Callable[[str], str],
    say: Callable[[str], Awaitable[Any]],
    limit: int = CONST_NODE_BOX_LOG_BYTES,
) -> None:
    """
    Pass what a box writes on its stderr to the run's log, until the box ends.

    Whatever is over ``limit`` is read and dropped, so a box that writes
    without end neither fills the log nor blocks on a full pipe. Every byte
    it wrote counts, also the end of a line and what was cut from a long one.

    Args:
        stream: The box's stderr (``Launch.process.stderr``).
        scrub: Masks the caller's values (``BoxSpec.scrub``). It gets whole lines, but for one over 16 KB.
        say: Writes one line to the run's log.
        limit: The most bytes of one box that are passed on.
    """
    left = limit

    async def passed_on(raw: bytes) -> None:
        # Masked whole, then cut to what is left of the limit
        text = scrub(raw.rstrip(b'\r').decode('utf-8', 'replace'))[:CONST_BOX_LINE_CHARS]
        text = text.encode('utf-8')[: max(left, 0)].decode('utf-8', 'ignore')
        if text:
            await say(text)

    # ``cut``: the line being read is too long, its beginning was passed on, and its rest is dropped
    line, cut = b'', False
    while True:
        piece = await stream.read(65536)
        if left <= 0:
            if not piece:
                return
            continue
        # The last line may have no end of its own
        lines = (line + piece).split(b'\n') if piece else [line, b'']
        line = lines.pop()
        for whole in lines:
            if left > 0 and not cut:
                await passed_on(whole)
            left -= len(whole) + 1
            cut = False
        if not piece:
            return
        # Twice the length kept, so that a value across the cut is masked whole
        if cut or len(line) > 2 * CONST_BOX_LINE_CHARS:
            if not cut:
                await passed_on(line)
            left -= len(line)
            line, cut = b'', True
        # A line still without its end counts too: whoever sent it may have stopped at the same limit. It is not
        # passed on: only a whole line is masked whole, and this one may end inside a value
        if left <= len(line):
            left, line = 0, b''
            await say(f'This custom node wrote more than {limit // 1024} KB of output: the rest is not shown.')
