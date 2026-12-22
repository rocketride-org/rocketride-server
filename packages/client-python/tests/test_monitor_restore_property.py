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

"""Monitor restore, retry and the drain rule under random interleavings — no server required.

A seeded generator drives the event mixin through random interleavings of
the login replay, retries, add_monitor, remove_monitor, clear_all_monitors,
logout and login, with every request committed in any order and any of them
refused (final codes included), and an answer sometimes held back, to reach
the client after answers the server committed later. Updates for one key overlap freely: adds of
the same or different types, removes, a clear. A fake server keeps, per key,
the type set of the last request it processed, in the order the answers are
released. When everything settles, four properties hold:

(a) the server's set equals the registry's set for every key;
(b) no monitor request is sent while no login is accepted: after a logout's
    deauth, or while a login is not yet answered, until the login is answered;
(c) no retry, request or explicit call is left running;
(d) every reference the registry holds has a caller behind it: each type's
    count is the successful adds less the removes (a remove gives up a
    reference a landed add holds, as an app's remove does), reset by a clear
    (an add still in flight when the clear starts holds nothing after it).

Declared out of scope, so excluded by construction rather than by loosening
the assertion:

- A request that times out locally and commits late. Requests here have no
  timeout.
- A remove issued before the caller's own add is answered: a remove here
  gives up only a type a landed add holds.

The stop rule is by design, not out of scope: a key whose restore was
refused with a final code, given up after six attempts, or whose resync was
refused, is reported and left until the next login or explicit update.
Such a key is compared only once one of those has resynchronised it.
"""

import asyncio
import contextvars
import random

import pytest

from rocketride.mixins.events import EventMixin

SEEDS = range(1, 2001)
KEYS = ('k1', 'k2')
TYPES = ('a', 'b', 'c')
STEPS = 40
STOP_RULE_MARKERS = ('asking again cannot help', 'giving up until the next login', 'was not reconciled')

# Which explicit call (add, remove, clear) the current task is running, or 'resync' in a resync's task; None in a
# restore's or a retry's
_EXPLICIT = contextvars.ContextVar('explicit', default=None)


class _Refusal(Exception):
    """A refusal as the client raises it, with the server's code when it sent one."""

    def __init__(self, code=None):
        super().__init__('refused')
        self.code = code


class _Request:
    """One request in flight: what was sent, whether it was explicit, and the future its answer settles."""

    def __init__(self, number, command, token, types, explicit, add, kind=None):
        self.number = number
        self.command = command
        self.token = token
        self.types = types
        self.explicit = explicit
        self.add = add
        self.kind = kind
        self.future = asyncio.get_running_loop().create_future()


class _Harness(EventMixin):
    """The event mixin over a fake socket and a fake server; the driver releases every answer."""

    def __init__(self, rng):
        # Deliberately skip DAPClient.__init__: only the monitor bookkeeping runs here
        self._monitor_keys = {}
        self._monitor_adds = {}
        self._monitor_add_id = 0
        self._monitor_adds_landed = set()
        self._set_events_locks = {}
        self._monitor_replace_epoch = {}
        self._monitor_clear_epoch = 0
        self._monitor_replace_snapshots = set()
        self._monitor_resyncs = set()
        self._monitor_retries = {}
        self._monitor_restore_generation = 0
        self._monitor_session = 0
        self._monitor_acked = {}
        self._monitor_in_flight = {}
        self._monitor_overlapped = set()
        self._connect_subscribers = []
        self._authenticated = False
        self.rng = rng
        # Requests the server has not committed yet
        self.pending = []
        # Committed requests whose answer is held back: (request, result), delivered later and out of order
        self.late = []
        self.sent = 0
        self.server = {}
        self.server_authenticated = False
        self.deauth_sent = None
        self.violations = []
        self.stopped = set()
        # Explicit add/remove calls in flight, per key (two at once only in the F77 step)
        self.explicit_in_flight = {}
        # The types of the add in flight for a key, as the call named them (for the F77 step)
        self.add_types = {}
        # (d): the references callers hold, per key and type: successful adds less removes
        self.model = {}
        self.clear_in_flight = False
        # How many clears started: an add in flight when one starts holds nothing after it
        self.clears = 0
        self.tick = asyncio.Event()
        self.trace = []

    def _monitor_drained(self, *args):
        """The drain check; a resync task it starts inherits the 'resync' tag, never the explicit call's."""
        token = _EXPLICIT.set('resync')
        try:
            super()._monitor_drained(*args)
        finally:
            _EXPLICIT.reset(token)

    def model_add(self, key, types):
        held = self.model.setdefault(key, {})
        for type_ in types:
            held[type_] = held.get(type_, 0) + 1

    def model_remove(self, key, type_):
        held = self.model.get(key, {})
        left = held.get(type_, 0) - 1
        if left > 0:
            held[type_] = left
        else:
            held.pop(type_, None)

    def is_connected(self) -> bool:
        return True

    def debug_message(self, msg: str) -> None:
        for marker in STOP_RULE_MARKERS:
            if marker in msg:
                self.stopped.add(msg.split(' ')[1])

    async def call(self, command, **kwargs):
        self.sent += 1
        token = kwargs.get('token')
        kind = _EXPLICIT.get()
        explicit = kind in ('add', 'remove', 'clear')
        request = _Request(self.sent, command, token, list(kwargs.get('types', [])), explicit, kind == 'add', kind)
        if self.deauth_sent is not None:
            self.violations.append(f'request {self.sent} ({command} {token} {request.types}) sent after the deauth')
        self.pending.append(request)
        via = f' explicit {kind}' if explicit else f' {kind or "restore/retry"}'
        self.trace.append(f'send #{request.number} {token} {request.types}{via}')
        answer = await request.future
        if answer is not True:
            raise _Refusal(answer)

    async def _monitor_retry_wait(self, delay, stop):
        tick = self.tick
        waiters = [asyncio.ensure_future(stop.wait()), asyncio.ensure_future(tick.wait())]
        await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        for waiter in waiters:
            waiter.cancel()
        return stop.is_set()


async def _settle_tasks(turns=30):
    for _ in range(turns):
        await asyncio.sleep(0)


async def _explicit(harness, kind, key, types):
    """Run one explicit call the way an app would, recording which requests are explicit."""
    _EXPLICIT.set(kind)
    try:
        if kind == 'add':
            clears = harness.clears
            await harness.add_monitor({'token': key}, types)
            if clears == harness.clears:
                harness.model_add(key, types)
        else:
            await harness.remove_monitor({'token': key}, types)
    except _Refusal:
        pass
    finally:
        left = harness.explicit_in_flight.get(key, 0) - 1
        if left > 0:
            harness.explicit_in_flight[key] = left
        else:
            harness.explicit_in_flight.pop(key, None)
            harness.add_types.pop(key, None)


async def _clear(harness):
    _EXPLICIT.set('clear')
    try:
        await harness.clear_all_monitors()
    finally:
        harness.clear_in_flight = False


def _releasable(harness):
    """The requests whose answer may be released now: a deauth only once every request sent before it is answered."""
    return [
        request
        for request in harness.pending
        if request.command != 'deauth'
        or not any(other.number < request.number for other in harness.pending if other is not request)
    ]


def _newest(harness, kind, key):
    """The newest unanswered request of this kind for the key."""
    return next((r for r in reversed(harness.pending) if r.kind == kind and r.token == key), None)


def _deliver(harness, request, result):
    """The server's answer reaching the client."""
    request.future.set_result(result)
    if result is True:
        harness.trace.append(f'answer #{request.number} {request.token} {request.types}')
    else:
        harness.trace.append(f'refuse #{request.number} {request.token}{" " + result if result else ""}')


def _release(harness, request, refuse=False, code=None, later=False):
    """The fake server commits one request, in release order; a monitor request's answer may be held back."""
    harness.pending.remove(request)
    if request.command == 'deauth':
        harness.server_authenticated = False
        harness.server.clear()
        request.future.set_result(True)
        harness.trace.append(f'answer #{request.number} deauth')
        return
    if request.command == 'auth':
        harness.server_authenticated = True
        harness.deauth_sent = None
        request.future.set_result(True)
        harness.trace.append(f'answer #{request.number} auth')
        return
    if not refuse:
        harness.server[request.token] = list(request.types)
        if request.explicit:
            # An explicit request processed: the server holds what the registry asked for the key, so the stop
            # rule's mark (set before this, in release order) goes. A key a clear skipped keeps its mark
            harness.stopped.discard(f't:{request.token}')
    result = code if refuse else True
    if later:
        harness.late.append((request, result))
        what = ' (refused)' if refuse else f' {request.types}'
        harness.trace.append(f'commit #{request.number} {request.token}{what}, answer held back')
    else:
        _deliver(harness, request, result)


def _deliver_late(harness, index):
    """A held-back answer reaches the client, after answers the server committed later."""
    request, result = harness.late.pop(index)
    _deliver(harness, request, result)


def _may_refuse(harness, request):
    """Whether the generator may refuse this request: any monitor request."""
    return request.command not in ('auth', 'deauth')


async def _login(harness):
    """A login: the session ends, the auth goes out, and its answer starts the replay."""
    harness._end_monitor_session()
    # (b): no monitor request until this login is answered
    if harness.deauth_sent is None:
        harness.deauth_sent = 0
    harness.sent += 1
    request = _Request(harness.sent, 'auth', None, [], False, False)
    harness.pending.append(request)
    harness.trace.append(f'send #{request.number} auth')
    await request.future
    harness._authenticated = True
    # What on_connected does once the server accepts the login
    harness._monitor_session_live = True
    harness.trace.append('login answered; replay')
    # The login answers bring every monitor back; the stop rule starts again
    harness.stopped.clear()
    await harness._resubscribe_all_monitors()


async def _logout(harness):
    """A logout: the session ends, then the deauth goes out and is answered."""
    harness._end_monitor_session()
    harness._authenticated = False
    harness.sent += 1
    request = _Request(harness.sent, 'deauth', None, [], False, False)
    harness.deauth_sent = request.number
    harness.pending.append(request)
    harness.trace.append(f'send #{request.number} deauth')
    await request.future


async def _run_case(seed):
    rng = random.Random(seed)
    harness = _Harness(rng)
    tasks = []
    # Monitors exist before the first login
    for key in KEYS:
        if rng.random() < 0.8:
            # As an add made before the connection records it: one landed reference
            type_ = rng.choice(TYPES)
            harness._monitor_add_id += 1
            harness._monitor_keys[f't:{key}'] = {type_: 1}
            harness._monitor_adds[f't:{key}'] = {type_: [harness._monitor_add_id]}
            harness._monitor_adds_landed.add(harness._monitor_add_id)
            harness.model_add(key, [type_])
    session_task = asyncio.ensure_future(_login(harness))
    await _settle_tasks()

    def add(key, types, note=''):
        """An app's add, whatever else for the key is in flight."""
        harness.explicit_in_flight[key] = harness.explicit_in_flight.get(key, 0) + 1
        harness.add_types[key] = types
        harness.trace.append(f'add {key} {types}{note}')
        tasks.append(asyncio.ensure_future(_explicit(harness, 'add', key, types)))

    def remove(key, type_, note=''):
        """(d): an app's remove gives up a reference a landed add holds."""
        harness.explicit_in_flight[key] = harness.explicit_in_flight.get(key, 0) + 1
        harness.model_remove(key, type_)
        harness.trace.append(f'remove {key} {[type_]}{note}')
        tasks.append(asyncio.ensure_future(_explicit(harness, 'remove', key, [type_])))

    def clear(note=''):
        harness.clear_in_flight = True
        harness.clears += 1
        harness.model.clear()
        harness.trace.append(f'clear{note}')
        tasks.append(asyncio.ensure_future(_clear(harness)))

    for _ in range(STEPS):
        authenticated = harness.server_authenticated and harness._authenticated and harness.deauth_sent is None
        roll = rng.random()
        key = rng.choice(KEYS)
        if roll < 0.15 and authenticated:
            # Adds of the same or different types overlap
            add(key, [rng.choice(TYPES)])
        elif roll < 0.22 and authenticated:
            held = list(harness.model.get(key, {}))
            if held:
                remove(key, rng.choice(held))
        elif roll < 0.27 and authenticated and harness.explicit_in_flight.get(key) == 1 and key in harness.add_types:
            # An add in flight is refused while a later add of its type is in flight; or, after that later add
            # landed and a remove gave up a reference (it must give up the landed add's, never the first's)
            first = _newest(harness, 'add', key)
            if first is not None:
                type_ = harness.add_types[key][0]
                landed = rng.random() < 0.5
                harness.trace.append(f'{"second add lands, then a remove" if landed else "second add"} {key} {type_}')
                add(key, [type_])
                await asyncio.sleep(0)
                if landed:
                    second = _newest(harness, 'add', key)
                    if second is not None and second is not first:
                        _release(harness, second)
                    await _settle_tasks()
                    if harness.model.get(key, {}).get(type_, 0) > 0:
                        remove(key, type_)
                        await asyncio.sleep(0)
                        removal = _newest(harness, 'remove', key)
                        if removal is not None:
                            _release(harness, removal)
                        await _settle_tasks()
                if first in harness.pending:
                    _release(harness, first, refuse=True)
                    await _settle_tasks()
                    # The key drained: the SDK's resync, which a newer add may overtake (the server finishing it last)
                    resync = _newest(harness, 'resync', key)
                    if resync is not None and rng.random() < 0.5:
                        add(key, [rng.choice(TYPES)], ' (overtakes the resync)')
                        await asyncio.sleep(0)
                        later = _newest(harness, 'add', key)
                        if later is not None:
                            _release(harness, later)
                        await _settle_tasks()
                        _release(harness, resync)
        elif roll < 0.30 and authenticated and not harness.clear_in_flight:
            held = list(harness._monitor_keys)
            variant = rng.random() if len(held) >= 2 else 1
            emptying = variant < 0.2
            put_back = 0.2 <= variant < 0.4
            if emptying:
                clear(', with a remove that empties a later key refused')
            elif put_back:
                clear(', with an add that puts a later key back refused')
            else:
                clear()
            if emptying or put_back:
                # While the clear's [] for the first key is unanswered, the later key is added again; the clear
                # then reaches it and skips it. Either the add is refused, or it lands and a remove empties the
                # key and is refused
                later = held[1][2:]
                type_ = rng.choice(TYPES)
                await _settle_tasks()
                add(later, [type_])
                await asyncio.sleep(0)
                added = _newest(harness, 'add', later)
                first = _newest(harness, 'clear', held[0][2:])
                if emptying:
                    if added is not None:
                        _release(harness, added)
                    await _settle_tasks()
                    if harness.model.get(later, {}).get(type_, 0) > 0:
                        remove(later, type_)
                        await asyncio.sleep(0)
                        removal = _newest(harness, 'remove', later)
                        if first is not None:
                            _release(harness, first)
                        await _settle_tasks()
                        if removal is not None:
                            _release(harness, removal, refuse=True)
                else:
                    if first is not None:
                        _release(harness, first)
                    await _settle_tasks()
                    if added is not None:
                        _release(harness, added, refuse=True)
        elif roll < 0.33 and session_task.done() and authenticated and not harness.explicit_in_flight:
            # A logout may come while a clear is in flight: the clear must send nothing after the deauth
            harness.trace.append('logout')
            session_task = asyncio.ensure_future(_logout(harness))
        elif roll < 0.36 and session_task.done() and not harness._authenticated:
            harness.trace.append('login')
            session_task = asyncio.ensure_future(_login(harness))
        elif roll < 0.39 and not authenticated:
            # An explicit call while no login is accepted (logged out, or a login not yet answered): it records
            # locally and sends nothing; the next accepted login's replay sends the set
            kind = rng.choice(['add', 'remove', 'clear'])
            if kind == 'add':
                add(key, [rng.choice(TYPES)], ' (no login)')
            elif kind == 'remove' and harness.model.get(key):
                remove(key, rng.choice(list(harness.model[key])), ' (no login)')
            elif kind == 'clear' and not harness.clear_in_flight:
                clear(' (no login)')
        elif roll < 0.49:
            harness.trace.append('tick')
            harness.tick.set()
            await _settle_tasks()
            harness.tick = asyncio.Event()
        else:
            releasable = _releasable(harness)
            if harness.late and (not releasable or rng.random() < 0.4):
                _deliver_late(harness, rng.randrange(len(harness.late)))
            elif releasable:
                request = rng.choice(releasable)
                later = rng.random() < 0.3
                if _may_refuse(harness, request) and rng.random() < 0.3:
                    code = 'TASK_NOT_REGISTERED' if rng.random() < 0.15 else None
                    _release(harness, request, refuse=True, code=code, later=later)
                else:
                    _release(harness, request, later=later)
        await _settle_tasks()

    # Settle: log in if logged out, then answer everything with success until nothing is left
    for _ in range(200):
        releasable = _releasable(harness)
        if harness.late:
            _deliver_late(harness, 0)
        elif releasable:
            _release(harness, releasable[0])
        elif session_task.done() and not harness._authenticated:
            harness.trace.append('login (settle)')
            session_task = asyncio.ensure_future(_login(harness))
        else:
            harness.trace.append('tick (settle)')
            harness.tick.set()
            await _settle_tasks()
            harness.tick = asyncio.Event()
        await _settle_tasks()
        busy = (
            harness.pending
            or harness.late
            or harness._monitor_retries
            or harness._monitor_in_flight
            or not session_task.done()
            or any(not task.done() for task in tasks)
        )
        if not busy and harness._authenticated:
            break
    return harness, tasks, session_task


def _failure(seed, harness, message):
    return f'seed {seed}: {message}\n' + '\n'.join(f'  {line}' for line in harness.trace)


@pytest.mark.asyncio
async def test_monitor_restore_under_random_interleavings_keeps_server_and_registry_in_step():
    for seed in SEEDS:
        harness, tasks, session_task = await _run_case(seed)
        # (c) nothing left running
        assert not harness.pending and not harness.late, _failure(
            seed,
            harness,
            f'requests left unanswered: {[r.number for r in harness.pending] + [r.number for r, _ in harness.late]}',
        )
        assert not harness._monitor_retries, _failure(seed, harness, f'retries left: {list(harness._monitor_retries)}')
        assert not harness._monitor_in_flight, _failure(
            seed, harness, f'requests left in flight: {harness._monitor_in_flight}'
        )
        assert session_task.done() and all(task.done() for task in tasks), _failure(
            seed, harness, 'a call is still running'
        )
        # (b) nothing sent between a deauth and the next login's answer
        assert not harness.violations, _failure(seed, harness, '; '.join(harness.violations))
        # (d) every reference the registry holds has a caller behind it
        for key in KEYS:
            registry = harness._monitor_keys.get(f't:{key}', {})
            held = harness.model.get(key, {})
            for type_ in set(registry) | set(held):
                assert registry.get(type_, 0) == held.get(type_, 0), _failure(
                    seed,
                    harness,
                    f'{key}: {type_} held {registry.get(type_, 0)} times in the registry, {held.get(type_, 0)} by callers',
                )
        # (a) the server holds what the registry says, for every key the stop rule has not set aside
        for key in KEYS:
            if f't:{key}' in harness.stopped:
                continue
            want = sorted(harness._monitor_keys.get(f't:{key}', {}))
            have = sorted(harness.server.get(key, []))
            assert have == want, _failure(seed, harness, f'{key}: server {have}, registry {want}')
