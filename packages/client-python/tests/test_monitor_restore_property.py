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

"""Monitor restore, retry and reconcile under random interleavings (R403) — no server required.

A seeded generator drives the event mixin through random interleavings of
the login replay, retries, add_monitor, remove_monitor, clear_all_monitors,
logout and login, with every request answered in any order and some refused
(final codes included). A fake server keeps, per key, the type set of the
last request it processed, in the order the answers are released. When
everything settles, three properties hold:

(a) the server's set equals the registry's set for every key;
(b) no monitor request is sent while no login is accepted: after a logout's
    deauth, or while a login is not yet answered, until the login is answered;
(c) no retry, reconcile or explicit call is left running;
(d) every reference the registry holds has a caller behind it: each type's
    count is the successful adds less the removes (a remove gives up a
    reference a landed add holds, as an app's remove does), reset by a clear.

Declared out of scope, so excluded by construction rather than by loosening
the assertion:

- EXPLICIT_VS_EXPLICIT (the class tracked as "5"): two explicit requests for
  one key in flight together can be finished by the server in either order.
  The generator never starts an add or remove for a key while another
  explicit request for it (an add, a remove, or the clear's [] for it) is
  unanswered, and answers a clear's request only while no add or remove is
  in flight, so a clear never reaches a key whose add is unanswered. An add
  or a remove may still come between a clear's per-key sends (N1). The one
  overlap generated is F77's: an add in flight, optionally a remove of its
  type (answered at once, and only while that add is the type's sole
  holder), another add of the same type, and the first add refused. A
  refused add changes nothing on the server, so the order cannot matter.
- OPTIMISTIC_RECONCILE (also "5"): a reconcile sent while an add is
  unanswered carries the add's types; if the add is then refused the server
  keeps them. The generator refuses an add only when no restore, retry or
  reconcile for its key went out after it.
- F76: a request that times out locally and commits late. Requests here
  have no timeout.
- NO_ROLLBACK: remove_monitor and clear_all_monitors keep their local change
  when refused (they always have). The generator never refuses them.

The stop rule is by design, not out of scope: a key whose restore was
refused with a final code, given up after six attempts, or whose reconcile
was refused, is reported and left until the next login or explicit update.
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

# Which explicit call (add, remove, clear) the current task is running, if any; every request it sends is explicit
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
        self.followed = False
        self.future = asyncio.get_running_loop().create_future()


class _Harness(EventMixin):
    """The event mixin over a fake socket and a fake server; the driver releases every answer."""

    def __init__(self, rng):
        # Deliberately skip DAPClient.__init__: only the monitor bookkeeping runs here
        self._monitor_keys = {}
        self._monitor_adds = {}
        self._monitor_add_id = 0
        self._monitor_adds_landed = set()
        self._monitor_resyncs = set()
        self._monitor_retries = {}
        self._monitor_restore_generation = 0
        self._monitor_sends = {}
        self._monitor_landed = {}
        self._monitor_session = 0
        self._monitor_reconciles = {}
        self._connect_subscribers = []
        self._authenticated = False
        self.rng = rng
        self.pending = []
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
        self.tick = asyncio.Event()
        self.trace = []

    def _resync_monitor(self, *args):
        """The SDK's resend after a refused add's rollback (N2), tagged as such (never refused here)."""
        token = _EXPLICIT.set('resend')
        try:
            super()._resync_monitor(*args)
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
        explicit = _EXPLICIT.get()
        request = _Request(
            self.sent, command, token, list(kwargs.get('types', [])), explicit is not None, explicit == 'add', explicit
        )
        if not request.explicit:
            # OPTIMISTIC_RECONCILE: an unanswered add for this key is now followed by a non-explicit request
            for other in self.pending:
                if other.add and other.token == token:
                    other.followed = True
        if self.deauth_sent is not None:
            self.violations.append(f'request {self.sent} ({command} {token} {request.types}) sent after the deauth')
        self.pending.append(request)
        self.trace.append(f'send #{request.number} {token} {request.types}{" explicit" if request.explicit else ""}')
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
            await harness.add_monitor({'token': key}, types)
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
    """The requests whose answer may be released now.

    A deauth only once every request sent before it is answered; a clear's
    request only while no add or remove is in flight.
    """
    out = []
    for request in harness.pending:
        if request.command == 'deauth' and any(
            other.number < request.number for other in harness.pending if other is not request
        ):
            continue
        if request.kind == 'clear' and harness.explicit_in_flight:
            continue
        out.append(request)
    return out


def _explicit_pending_for(harness, key):
    """Whether any explicit request for the key is unanswered (an add, a remove, a clear's [], the SDK's resend)."""
    return any(request.explicit and request.token == key for request in harness.pending)


def _clear_pending_for(harness, key):
    """Whether the clear's [] for this key is unanswered."""
    return any(request.kind == 'clear' and request.token == key for request in harness.pending)


def _release(harness, request, refuse=False, code=None):
    """The fake server processes one request, in release order."""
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
    if refuse:
        request.future.set_result(code)
        harness.trace.append(f'refuse #{request.number} {request.token}{" " + code if code else ""}')
        return
    harness.server[request.token] = list(request.types)
    if request.explicit:
        # An explicit request processed: the server holds what the registry asked for the key, so the stop
        # rule's mark (set before this, in release order) goes. A key a clear skipped keeps its mark
        harness.stopped.discard(f't:{request.token}')
    request.future.set_result(True)
    harness.trace.append(f'answer #{request.number} {request.token} {request.types}')


def _may_refuse(harness, request):
    """Whether the generator may refuse this request without stepping into a declared out-of-scope case."""
    if request.command in ('auth', 'deauth'):
        return False
    if request.explicit and not request.add:
        return False  # NO_ROLLBACK
    if request.add:
        # OPTIMISTIC_RECONCILE: no restore, retry or reconcile for the key went out after the add
        return not request.followed
    return True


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

    for _ in range(STEPS):
        authenticated = harness.server_authenticated and harness._authenticated and harness.deauth_sent is None
        roll = rng.random()
        key = rng.choice(KEYS)
        if (
            roll < 0.15
            and authenticated
            and key not in harness.explicit_in_flight
            and not _explicit_pending_for(harness, key)
        ):
            types = [rng.choice(TYPES)]
            harness.explicit_in_flight[key] = 1
            harness.add_types[key] = types
            harness.trace.append(f'add {key} {types}')
            tasks.append(asyncio.ensure_future(_explicit(harness, 'add', key, types)))
        elif (
            roll < 0.22
            and authenticated
            and key not in harness.explicit_in_flight
            and not _explicit_pending_for(harness, key)
        ):
            # (d): a remove gives up a reference a landed add holds
            held = list(harness.model.get(key, {}))
            if held:
                types = [rng.choice(held)]
                harness.explicit_in_flight[key] = 1
                harness.model_remove(key, types[0])
                harness.trace.append(f'remove {key} {types}')
                tasks.append(asyncio.ensure_future(_explicit(harness, 'remove', key, types)))
        elif (
            roll < 0.27
            and authenticated
            and harness.explicit_in_flight.get(key) == 1
            and key in harness.add_types
            and not _clear_pending_for(harness, key)
        ):
            # F77: the add in flight is refused while a later add of its type is in flight; N2: after that add
            # landed and a remove gave up a reference (it must give up the landed add's, never the first's)
            first = next((r for r in harness.pending if r.add and r.token == key), None)
            if first is not None and _may_refuse(harness, first):
                type_ = harness.add_types[key][0]
                n2 = rng.random() < 0.5
                harness.trace.append(f'{"N2" if n2 else "F77"} {key} {type_}')
                harness.explicit_in_flight[key] = harness.explicit_in_flight.get(key, 0) + 1
                tasks.append(asyncio.ensure_future(_explicit(harness, 'add', key, [type_])))
                await asyncio.sleep(0)
                if n2:
                    second = next(
                        (r for r in harness.pending if r.add and r.token == key and r.number > first.number), None
                    )
                    if second is not None:
                        _release(harness, second)
                    await _settle_tasks()
                    if harness.model.get(key, {}).get(type_, 0) > 0:
                        harness.explicit_in_flight[key] = harness.explicit_in_flight.get(key, 0) + 1
                        harness.model_remove(key, type_)
                        tasks.append(asyncio.ensure_future(_explicit(harness, 'remove', key, [type_])))
                        await asyncio.sleep(0)
                        removal = next((r for r in harness.pending if r.kind == 'remove' and r.token == key), None)
                        if removal is not None:
                            _release(harness, removal)
                        await _settle_tasks()
                # Refused only while still refusable (no restore, retry or reconcile carried its type meanwhile)
                if first in harness.pending and _may_refuse(harness, first):
                    # F1: a logout, a clear or another add may run in the gap between the refused add's rollback
                    # and its resend's first step (woken in the same loop turn, after the refusal is handled)
                    gap = None
                    if n2 and rng.random() < 0.5 and session_task.done() and set(harness.explicit_in_flight) <= {key}:
                        gap = rng.choice(['logout', 'clear', 'add'])
                        if gap == 'clear' and harness.clear_in_flight:
                            gap = None
                    ready = asyncio.Event()
                    if gap is not None:
                        harness.trace.append(f'gap {gap}')
                        if gap == 'logout':

                            async def gap_logout():
                                await ready.wait()
                                await _logout(harness)

                            session_task = asyncio.ensure_future(gap_logout())
                        elif gap == 'clear':
                            harness.clear_in_flight = True

                            async def gap_clear():
                                await ready.wait()
                                harness.model.clear()
                                await _clear(harness)

                            tasks.append(asyncio.ensure_future(gap_clear()))
                        else:
                            extra = [rng.choice(TYPES)]
                            harness.explicit_in_flight[key] = harness.explicit_in_flight.get(key, 0) + 1

                            async def gap_add(extra=extra):
                                await ready.wait()
                                await _explicit(harness, 'add', key, extra)

                            tasks.append(asyncio.ensure_future(gap_add()))
                        await asyncio.sleep(0)
                    _release(harness, first, refuse=True)
                    ready.set()
                    # The SDK's resend of the key's set after the rollback (N2), answered in the same step, and the
                    # gap's own explicit requests with it, in the order they went out
                    await _settle_tasks()
                    if gap is None:
                        resend = next((r for r in harness.pending if r.kind == 'resend' and r.token == key), None)
                        if resend is not None:
                            _release(harness, resend)
                    elif gap != 'logout':
                        for _ in range(4):
                            for request in sorted((r for r in harness.pending if r.explicit), key=lambda r: r.number):
                                _release(harness, request)
                            await _settle_tasks()
        elif (
            roll < 0.30
            and authenticated
            and not harness.explicit_in_flight
            and not harness.clear_in_flight
            and not any(request.explicit for request in harness.pending)
        ):
            harness.clear_in_flight = True
            harness.model.clear()
            harness.trace.append('clear')
            tasks.append(asyncio.ensure_future(_clear(harness)))
        elif roll < 0.33 and session_task.done() and authenticated and not harness.explicit_in_flight:
            # A logout may come while a clear is in flight: the clear must send nothing after the deauth
            harness.trace.append('logout')
            session_task = asyncio.ensure_future(_logout(harness))
        elif roll < 0.36 and session_task.done() and not harness._authenticated:
            harness.trace.append('login')
            session_task = asyncio.ensure_future(_login(harness))
        elif (
            roll < 0.39
            and not authenticated
            and key not in harness.explicit_in_flight
            and not _explicit_pending_for(harness, key)
            and not harness.clear_in_flight
        ):
            # an explicit call while no login is accepted (logged out, or a login not yet answered): it
            # records locally and sends nothing; the next accepted login's replay sends the set
            kind = rng.choice(['add', 'remove', 'clear'])
            if kind == 'add':
                types = [rng.choice(TYPES)]
                harness.explicit_in_flight[key] = 1
                harness.add_types[key] = types
                harness.trace.append(f'add {key} {types} (no login)')
                tasks.append(asyncio.ensure_future(_explicit(harness, 'add', key, types)))
            elif kind == 'remove' and harness.model.get(key):
                types = [rng.choice(list(harness.model[key]))]
                harness.explicit_in_flight[key] = 1
                harness.model_remove(key, types[0])
                harness.trace.append(f'remove {key} {types} (no login)')
                tasks.append(asyncio.ensure_future(_explicit(harness, 'remove', key, types)))
            elif kind == 'clear' and not harness.explicit_in_flight and not any(r.explicit for r in harness.pending):
                harness.clear_in_flight = True
                harness.model.clear()
                harness.trace.append('clear (no login)')
                tasks.append(asyncio.ensure_future(_clear(harness)))
        elif roll < 0.49:
            harness.trace.append('tick')
            harness.tick.set()
            await _settle_tasks()
            harness.tick = asyncio.Event()
        else:
            releasable = _releasable(harness)
            if releasable:
                request = rng.choice(releasable)
                if _may_refuse(harness, request) and rng.random() < 0.3:
                    code = 'TASK_NOT_REGISTERED' if rng.random() < 0.15 else None
                    _release(harness, request, refuse=True, code=code)
                else:
                    _release(harness, request)
        await _settle_tasks()

    # Settle: log in if logged out, then answer everything with success until nothing is left
    for _ in range(200):
        releasable = _releasable(harness)
        if releasable:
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
            or harness._monitor_retries
            or harness._monitor_reconciles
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
        assert not harness.pending, _failure(
            seed, harness, f'requests left unanswered: {[r.number for r in harness.pending]}'
        )
        assert not harness._monitor_retries, _failure(seed, harness, f'retries left: {list(harness._monitor_retries)}')
        assert not harness._monitor_reconciles, _failure(
            seed, harness, f'reconciles left: {list(harness._monitor_reconciles)}'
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
