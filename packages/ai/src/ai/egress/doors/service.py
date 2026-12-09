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
The doors listener: hello, the handle registry, the close hooks, the idle sweep and paging (R7, plan Appendix K §7.2).

An engine's nodes reach their database, vector and graph doors through one
connection per engine process to this listener, framed as :mod:`ai.egress.doors`
describes. The first frame is ``gw.hello {token}``: the engine's per-launch
token, proven exactly as every other listener proves it
(``Identity.engine_for``, which under spawn also refuses a peer that is not
loopback). A bad or revoked token closes the connection. The connection then
belongs to that one engine, and every later request carries the binding it
works for (``correlationId``).

**Opening.** ``gw.open {correlationId, door, scope, instance}`` decides on
the SERVER's main loop, one hop per handle and never per statement, in this
order, and nothing reaches a database before all of it:

1. the binding's control and caller, of the token's engine only
   (``TaskEngine.binding_control`` / ``binding_caller``); a request binding
   with no caller is refused (C20), and so is engine-level work (an empty
   ``correlationId``) on an engine that does not drive itself;
2. the scope (``door_scope.resolve_door_scope_live``: a person's own run
   with no caller that names ``=team/<tid>`` is judged against the person's
   teams, read live from the account's ``person_teams``);
3. the caller's credential limits (C21), from the account's
   ``credential_limits`` (``{}`` for a run with no caller; a hook that
   raises refuses the open), and the account's ``authorize_door_target``
   with the target of interface §3, the limits in it;
   a denial is refused with its reason, and every denial and every
   named-team allow is audited (C23);
4. the physical target (:mod:`.targets`).

``instance`` is the node's door object's own name (1 to 64 of ``A-Z``,
``a-z``, ``0-9``, ``_`` and ``-``; rocketlib sends one per door object, the
same on each of its opens), checked before anything is asked; a missing or
malformed one is refused naming it (:data:`INSTANCE_REFUSAL`). The backend
is then built on the doors' worker pool, and the handle (128 random bits) is
recorded under (engine, correlationId, door, scope, instance): one handle per
such tuple, so a second ``gw.open`` of it answers the handle already open.
Two nodes of one pipeline serving one request build two door objects, so
they hold two handles even on the same door and scope, and neither's open
touches the other's transaction. A binding holds at most
:data:`MAX_BINDING_HANDLES`, and one instance at most
:data:`MAX_INSTANCE_HANDLES` (the engine-level work of an engine, ``''``,
counts as one binding, with the same rule per instance). Nothing bounds the
bindings of an engine: a shared engine serves as many at once as its callers
send. The reply is ``{handle, dialect, inTransaction}``, and
``inTransaction`` is always false: a door object opens again only when it
lost its handle, so a transaction still open on ITS handle (the same
instance's) is one the opener cannot see, and it is rolled back (the backend
closed; the next operation reopens) before the handle is answered.

**The worker pools.** Backends are built and called on the doors' OWN pool
(:data:`DOORS_WORKERS` threads), committed on a pool of their own
(:data:`DOORS_COMMIT_WORKERS`), and closed (rolled back) on a small pool of
their own (:data:`DOORS_CLOSE_WORKERS`), never on the core's default pool,
which name resolution uses: a stalled database never stalls DNS, and a close
never waits behind door work or a commit. An operation starts only when a
worker is free and its engine runs fewer than :data:`MAX_ENGINE_OPERATIONS`
(half the pool), so no engine holds more than half of it; otherwise it waits
its turn, first come first served, for at most its own timeout. One that
waited its whole timeout without starting is answered busy (``KIND_BUSY``),
never as a timeout: it never ran, and the handle's transaction is unchanged.
No operation is refused for want of a worker.

What ends a transaction never waits in that line, on every door
that has one (:data:`TRANSACTION_DOORS`: the database and vector doors; the
graph door has none, C9). ``gw.close`` runs its backend's close on the close
pool and takes its handle's operation still waiting in a line out of it
(answered ``handle_gone``). A rollback (and an ``execute`` of a bare
ROLLBACK or ABORT) runs on the close pool at once, counted against no cap. A
commit (and an ``execute`` of a bare COMMIT or END) runs on the commit pool,
since one can run to its statement timeout (deferred constraint triggers),
and four slow ones would otherwise hold every close: an engine
runs at most :data:`MAX_ENGINE_COMMITS` commits at once (an eighth of that
pool, so starving one engine takes eight others' slow commits at once), and
one more WAITS for a slot, first come first served, then runs; it is never
refused for the share. Its wait is bounded only by its own timeout; a commit
whose whole timeout passed before a slot came never ran, and is answered
``busy`` in :data:`COMMIT_WAIT_TIMEOUT`'s words: ``busy`` is the one kind that
ends nothing (rocketlib keeps the transaction open on it), so the node's door
never takes a commit that did not run for the transaction's end. The doors'
probes (:mod:`.probe`) take their turn in the work line, all of them
together as one share (:data:`PROBE_LANE`, at most
:data:`MAX_PROBE_OPERATIONS`).

**Operating.** ``gw.<door>.<op>`` runs on the handle's backend on the worker
pool, one operation at a time per handle. A handle named with another
engine's token or another binding's ``correlationId`` is refused as if it did
not exist: every handle the listener no longer holds for a request
is answered ``{class: 'refused', kind: 'handle_gone'}``. ``gw.db.begin`` is
forwarded as it is: the database backend holds the cap of open transactions
per binding (C13; a backend is built on its target with the binding as
``Target.holder``). A reply whose ``rows`` are larger than one
page is answered page by page (``gw.page``); its unread pages are kept at
most :data:`PAGE_TTL` seconds from when they were kept, and one binding keeps
at most :data:`MAX_BINDING_PARKED_BYTES` of them. While kept, their bytes
are reserved in the doors' byte pool under the target's three parties, its
org, person and owner (:mod:`.memory`), and given back when
read, dropped or expired; a result the pool or any party's cap has no room
for is refused, class ``memory`` (:func:`parked_memory_refusal`). A short pool drops expired
pages at once (``DoorMemory.on_short``) before it refuses anything. Every
operation is counted per control.

**Every operation has one deadline**: its own timeout from
when it starts on a worker (:func:`_run_seconds`), across every statement it
sends, its FETCHes and its COMMIT included; each backend bounds its
statements by the time left of it. A watchdog backstops that bound, which a
statement can lift from inside the database (a function or trigger setting
``statement_timeout`` to 0): :data:`WATCHDOG_GRACE` past the deadline it
calls the backend's ``cancel()`` (on a thread of its own), and the operation
is answered ``timeout`` in :data:`OPERATION_TIMEOUT`'s words; the handle's
backend is then closed, rolling back (one with a transaction open leaves the
registry, and its next request names the rollback), and its next operation
opens a new one. A WRITE (every database ``execute`` but a bare transaction
verb, :func:`_is_write`) has no deadline of the door's own while
``backend.WRITE_DEADLINE`` is None: no watchdog,
and its statements under the node's own timeout; it lives as long as its
request. Nothing waits on a running operation for ever: ``gw.close``, the
binding's end, the engine's end and the listener's stop cancel the operation
a handle runs (the backend's ``cancel()``), then take its lock; the idle sweep
never waits on a lock, and passes a running handle by (it is not idle).

**A target that cannot be reached.** A backend raises
``DoorConnectFailure`` (a fixed sentence, never the driver's text) for a
connect or login failure, at the open, on an operation or on a reopen; the
listener drops the target's cached DSN, so the next open resolves it again,
and answers the sentence as a refusal. On an operation it also closes the
handle's backend, rolling back, unless the failed connect was not the
handle's own (``handle_intact``: a database cursor's connection of its
own), when the handle and its transaction stay as they are.
No other failure drops the DSN.

**Closing.** A handle closes, rolling back, on the first of ``gw.close``, its
binding's end (:func:`end_binding`; ``''`` ends the engine-level handles, as
does a change of the engine's holds), its engine's end or revocation
(:func:`end_engine`), its database's retirement, seen as the provisioner's
409 on any open or decision on that database (its team deleted, its user
gone from the organization: every handle open on it), and
:data:`IDLE_SECONDS` with no operation (C14). One
closed idle with no transaction reopens on its next operation. One closed
with a transaction open by anything but the node's own ``gw.close`` is gone,
and its next request's ``handle_gone`` names what was rolled back. The
listener's stop (:meth:`DoorsService.aclose`) closes every handle's backend,
waiting at most :data:`SHUTDOWN_SECONDS` for an operation still running.

**In process.** :meth:`DoorsService.answer` (and :func:`answer`, on the
running service) answers one request as the listener would, with no socket
and no hello; the listener answers every request after the hello through it.

Nothing here logs a statement, a bound value, a DSN or a password, and no
reply carries a statement, a DSN or a password. A query failure's message
is the database's own (``format_db_error``), answered to the node that sent
the statement: it can quote a value that node itself bound (a
``SELECT $1::int`` with ``'abc'`` names ``"abc"``), as interface §2 says.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import math
import re
import secrets
import threading
import time
from collections import OrderedDict, deque
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any, Callable, Deque, Dict, Iterator, List, Mapping, Optional, Sequence, Set, Tuple

from . import MAX_FRAME, MAX_HELLO_FRAME, PAGE_BYTES, FrameError, RawJSON, decode_message, encode_parts, frame_length
from .authorize import AUDIT_ALLOW_SECONDS, audit_door, authorize_door
from .backend import (
    forget_frames,
    DOORS,
    KIND_BUSY,
    KIND_TIMEOUT,
    MAX_EXECUTE_TIMEOUT,
    MAX_TIMEOUT,
    WRITE_DEADLINE,
    Backend,
    DoorConnectFailure,
    DoorMemoryFailure,
    DoorQueryFailure,
    DoorRefusal,
    Target,
)
from .charge import Charge, Reply, release_reply
from .memory import MEMORY, REQUEST_RESERVE_FRAME_BYTES, DoorMemory, short_of
from .targets import TargetResolver, TargetRetired
from ..identity import EngineRef, IdentityError

if TYPE_CHECKING:
    from ai.modules.task.door_scope import DoorScope

# ==== Constants ==================================================================

#: Seconds a handle may sit with no operation before it is closed (C14).
IDLE_SECONDS = 600.0

#: Seconds between two idle sweeps.
SWEEP_SECONDS = 30.0

#: Seconds a gate's short reservation waits for the service's loop to drop expired pages: the drop
#: is a few dictionary steps, so this bounds only a loop that is busy or gone; the reservation then goes on.
SHORT_SWEEP_WAIT = 0.5

#: Seconds a new connection has to present its hello.
HELLO_TIMEOUT = 10.0

#: Requests one connection may have in flight at once; a further frame waits to be read.
MAX_IN_FLIGHT = 32

#: Connections one engine may hold to the listener at once. An engine's client keeps ONE (one gateway per engine
#: process, every binding's requests multiplexed on it by seq) and opens another only when that one dropped, so
#: any older connection is one it no longer uses (closed, or not yet seen closed here). A hello past the cap closes
#: the engine's oldest connection and is taken: honest work never meets the cap.
MAX_CONNECTIONS_PER_ENGINE = 4

#: Requests one engine may have in flight at once, across all its connections, closed ones included until their
#: requests end: an engine that reconnects in a loop never piles up requests past it.
MAX_IN_FLIGHT_PER_ENGINE = MAX_CONNECTIONS_PER_ENGINE * MAX_IN_FLIGHT

#: Seconds a request's payload has to arrive once its length is read and its charge taken: a frame announced and
#: never sent gives its charge back then, and its connection closes.
FRAME_READ_TIMEOUT = 60.0

#: Seconds each slice of a reply frame has to drain to the node: a node that stops reading has its connection closed
#: then, and everything its requests held (their frames' charges, their replies' charges, their slots) goes back.
FRAME_WRITE_TIMEOUT = 60.0

#: Why a reply's write ended when the node stopped reading (the connection is closed).
WRITE_STALLED = 'the node stopped reading its replies; its connection was closed'

#: What a request frame is charged at in the byte pool, per byte of it: the frame as read, and what it decodes to
#: (its header's objects and its payload's copy), each at most about the frame's own size.
FRAME_CHARGE = 2

#: Bytes charged per element of a frame's JSON header before it is decoded (an upper bound of what one costs as
#: Python objects: a str object's head and its list or dict slot; the text's own bytes are charged beside), and per
#: container (a list's or a dict's own object as it grows).
DECODED_ELEMENT_BYTES = 64
DECODED_CONTAINER_BYTES = 256

#: And a fixed allowance per header: the decoder's own objects beside what it builds.
DECODED_FIXED_BYTES = 4096


#: A UTF-8 lead byte of a character past the BMP (a str of 4 bytes a character), and of one past Latin-1 (2).
_UTF8_ASTRAL = re.compile(b'[\xf0-\xf4]')
_UTF8_WIDE = re.compile(b'[\xc4-\xdf\xe0-\xef]')

#: The same characters written as JSON escapes in ASCII text: a surrogate half (part of a character past the BMP), and
#: any other escape past Latin-1. An escaped backslash before a u is counted too, which errs high.
_ESCAPED_ASTRAL = re.compile(rb'\\u[dD][89abAB]')
_ESCAPED_WIDE = re.compile(rb'\\u(?!00)[0-9a-fA-F]{4}')


def decoded_charge(raw: bytes) -> int:
    """
    An upper bound of what a frame's JSON header decodes to, counted at C speed before ``json.loads`` builds it (the outermost value counted as one more container).

    The header is the frame up to its first newline (``decode_message``). Each element is counted by the separator
    after it (a comma or a colon: one more for the last), each container by its bracket; the text's bytes are
    counted once more for the strings built from it. A separator inside a string counts too, so it errs high. The
    frame itself and its copies are charged before it is read (:data:`FRAME_CHARGE`).

    Args:
        raw: The frame's message, without its length prefix.

    Returns:
        Bytes to reserve before the header is decoded.
    """
    cut = raw.find(b'\n')
    end = len(raw) if cut < 0 else cut
    elements = raw.count(b',', 0, end) + raw.count(b':', 0, end) + 1
    containers = raw.count(b'[', 0, end) + raw.count(b'{', 0, end) + 1
    # The header's text decoded, and the strings built from it, at the widest character it holds: a 4-byte UTF-8
    # sequence makes a str of 4 bytes a character, a 3-byte one (or a 2-byte one past Latin-1) of 2
    if _UTF8_ASTRAL.search(raw, 0, end) or _ESCAPED_ASTRAL.search(raw, 0, end):
        width = 4
    elif _UTF8_WIDE.search(raw, 0, end) or _ESCAPED_WIDE.search(raw, 0, end):
        width = 2
    else:
        width = 1
    return (
        DECODED_FIXED_BYTES + 2 * width * end + DECODED_ELEMENT_BYTES * elements + DECODED_CONTAINER_BYTES * containers
    )


#: The refusal of a request frame the byte pool cannot hold; the connection closes, its bytes unread.
FRAME_TOO_LARGE = "the doors' memory cannot hold this request now; send it again, or a smaller one"

#: Threads the doors build and call their backends on: the doors' OWN pool, never the core's default one,
#: which the loop's name resolution uses, so a stalled database never stalls DNS.
DOORS_WORKERS = 32

#: Threads the doors close their backends on (C13's rollbacks among them): a small pool of its own, so a close
#: runs even while every one of the DOORS_WORKERS threads is busy. Rollbacks run here too; commits
#: do not (DOORS_COMMIT_WORKERS), so a close never waits behind a slow commit.
DOORS_CLOSE_WORKERS = 4

#: Threads the doors commit on: a pool of its own. A commit can run to its statement timeout
#: (deferred constraint triggers fire at COMMIT), so on the close pool four slow commits would hold every
#: engine's commits, rollbacks, closes and sweeps; here they hold only other commits, and at most an engine's share.
#: Sixteen with MAX_ENGINE_COMMITS two: starving one engine's commits takes eight other engines' slow commits at
#: once (at eight threads and a share of four, two engines took the whole pool). Its threads
#: start only as commits need them.
DOORS_COMMIT_WORKERS = 16

#: Door operations (a backend's build among them) one engine may have running at once: half the pool, so no
#: engine holds more than half of it. One more WAITS its turn, first come first served, for at most
#: its own timeout; it is never refused (a shared engine serves unbounded bindings).
MAX_ENGINE_OPERATIONS = DOORS_WORKERS // 2

#: Commits one engine may have running at once: an eighth of the commit pool, so no two engines' slow commits (nor
#: seven's) starve a third's. A fixed share, not one that shrinks as engines arrive: a running
#: commit cannot be taken back, so a shrinking share binds only commits not yet started, and an engine that
#: committed alone keeps the larger share it started with (at eight threads and workers // (engines + 1), one
#: engine's four, then two engines' two each, fill the pool and starve a fourth). A fixed share binds every engine
#: from its first commit. Its cost: one engine runs at most two commits at once, and its third waits for a slot,
#: first come first served, and then runs; it is never refused for the share. Its wait is bounded only by its own
#: timeout; past it the commit never ran and is answered busy (COMMIT_WAIT_TIMEOUT), which ends nothing.
MAX_ENGINE_COMMITS = 2

#: The doors that hold a transaction across operations (``begin``/``commit``/``rollback``): the database and the
#: vector door. The graph door has none (C9): one transaction per call.
TRANSACTION_DOORS = frozenset({'database', 'vector'})

#: The operations that end a transaction, on every door of TRANSACTION_DOORS. Like a close, each frees what it
#: holds (C13's slot, the transaction's locks), so neither waits in the work line behind its engine's cap:
#: a rollback runs on the close pool at once, uncounted; a commit on the commit pool within its
#: engine's MAX_ENGINE_COMMITS.
ENDING_OPERATIONS = frozenset({'commit', 'rollback'})

#: The lane a commit runs in (``_ending``): the commit pool, within its engine's commit share.
LANE_COMMIT = 'commit'

#: The lane a rollback runs in (``_ending``): the close pool, at once.
LANE_ROLLBACK = 'rollback'

#: The longest ``execute`` text the listener reads for a bare COMMIT or ROLLBACK (the door's own commit or
#: rollback, ``statements.transaction_verb``), on its loop: a bare verb with its comments fits well inside it,
#: and a longer text is never scanned here (it takes its turn, as any statement).
_BARE_VERB_CHARS = 256

#: The share of the worker pool the doors' on-demand probes (:mod:`.probe`) count against, together: they take
#: their turn in the operation line as one engine would, capped at MAX_PROBE_OPERATIONS, so a burst of probes
#: never takes the workers from the engines. No engine's id: engine ids are the server's launch numbers.
PROBE_LANE = 'doors-probe'

#: Probes that may run on the worker pool at once; the rest wait their turn.
MAX_PROBE_OPERATIONS = 2

#: Handles one binding may hold at once, across all its door objects (instances). One handle per (door, scope,
#: instance), so a pipeline holds one per door object its nodes use: a pipeline of sixteen nodes, each using all
#: three doors on two scopes, holds 96. One more is refused (sized for real pipelines).
#: An engine's engine-level work ('') counts as one binding.
MAX_BINDING_HANDLES = 96

#: Handles one door object (one ``instance`` of one binding) may hold at once. rocketlib sends one instance per
#: door object, and a door object names one door and one scope, so it holds one; the bound allows a client that
#: names its door's scope words ('', @me, @team, @org and two named teams) under one instance, and stops one
#: instance from taking the binding's whole cap. One more is refused.
MAX_INSTANCE_HANDLES = 6

#: What an ``instance`` may be: the door object's own name, as rocketlib sends it (``uuid4().hex``).
_INSTANCE = re.compile(r'[A-Za-z0-9_-]{1,64}')

#: Bytes of unread result pages one binding may have kept at once; a result that would take it past this is
#: refused. Two whole results at MAX_RESULT_BYTES.
MAX_BINDING_PARKED_BYTES = 128 * 1024 * 1024

#: Seconds a result's unread pages are kept from when they were kept, whatever the handle does meanwhile (a
#: ``gw.page`` read never extends them); then they expire.
PAGE_TTL = 60.0

#: Seconds the listener's stop waits for an operation still running before it closes the backend under it, and
#: again for the closes themselves: twice this stays inside the egress service's 10-second stop wait.
SHUTDOWN_SECONDS = 4.0

#: Seconds past an operation's deadline (its timeout from its start) before the watchdog cancels it.
#: The backend's own bound answers first in every ordinary case (its statements are bounded by the time left, a
#: little stale at most, and the first one may start after the backend's connect, up to its 10 s connect timeout),
#: so the watchdog is the backstop for a bound the statement lifted from inside the database.
WATCHDOG_GRACE = 15.0

#: The names of the three pools' threads, and of the threads cancels run on.
_WORKER_THREADS = 'rr-doors-work'
_CLOSE_THREADS = 'rr-doors-close'
_COMMIT_THREADS = 'rr-doors-commit'
_CANCEL_THREADS = 'rr-doors-cancel'

#: The command prefix of each door's operations.
_PREFIXES = (('gw.db.', 'database'), ('gw.vec.', 'vector'), ('gw.graph.', 'graph'))

#: The requests a frame read through the request reserve may carry (memory rule 9): what frees memory or reads what is
#: held (a cursor's next rows or its close, a transaction's end, a handle's close, a parked page). The reserve's
#: charge is given back once the frame is decoded and classified, before any of these runs: a cursor's fetch then
#: waits on the pool for its rows like any other, holding nothing of the reserve.
RESERVE_COMMANDS = frozenset(
    {'gw.close', 'gw.page'}
    | {f'{prefix}{op}' for prefix, _ in _PREFIXES for op in ('cursor_fetch', 'cursor_close', 'commit', 'rollback')}
)

#: The refusal of any other request the reserve carried: answered under its own seq, never run, the connection kept.
RESERVE_REFUSED = (
    'The server is short of memory for database door requests, so this request was not run. This is temporary: '
    'send it again'
)

#: The refusal of a frame read through the reserve whose command is not text.
COMMAND_NOT_TEXT = "a request's command is the command's name, as text"

#: The request reserve's one part for every engine with no org (a shared engine names none): such engines together
#: hold at most one org's part. Not an org id or an engine id, so no org or engine shares it by name.
RESERVE_PARTY_NO_ORG = 'engines-without-an-org'

#: The kind of a refusal of a handle the listener no longer holds for this request (rocketlib reopens on it).
KIND_HANDLE_GONE = 'handle_gone'

#: The sentence for a handle this request may not use, whether it is closed or another's.
HANDLE_REFUSED = (
    "this door's handle is not open for this binding: its pipe ended, it was closed, or it was never "
    'opened here; the door opens again on its next call'
)

#: The sentence for a handle closed with its transaction open: what was rolled back.
LOST_REFUSAL = (
    'this {door} door was closed {why} while a transaction was open, and the server rolled the '
    'transaction back: nothing of it was committed'
)

#: Handles closed with a transaction open, remembered so their next request names the rollback.
_REMEMBERED = 1024

#: The reply to a failure that is the server's own, never its text.
TRANSPORT_MESSAGE = 'the {door} door failed on the server; the server log names the cause'

#: The sentence for engine-level work (no ``correlationId``) on an engine that does not drive itself.
NO_BINDING_REFUSAL = (
    'the {door} door: this request names no binding (its correlationId is empty); only an engine that drives '
    'itself (a listener or a scan) does engine-level work, and every other request reaches its door through '
    'its own binding'
)

#: The sentence for an operation that waited its whole timeout for one of its engine's door workers:
#: answered busy (KIND_BUSY), never as a timeout: the operation never ran, and nothing about the handle's
#: transaction changed.
WAIT_TIMEOUT = (
    "this {door} operation waited its whole timeout for one of its engine's door workers (an engine runs at most "
    '{limit} door operations at once, MAX_ENGINE_OPERATIONS, the rest waiting their turn) and was not run: '
    "nothing of it reached the database, and the handle's transaction, if one is open, is unchanged"
)

#: The sentence for a commit whose whole timeout passed before one of its engine's commit slots came:
#: answered busy (KIND_BUSY), the one kind that ends nothing, because it never ran: the transaction is still
#: open, and committing again commits it.
COMMIT_WAIT_TIMEOUT = (
    "this {door} commit waited its whole timeout for one of its engine's commit slots (an engine runs at most "
    '{limit} commits at once, MAX_ENGINE_COMMITS, the rest waiting their turn) and was not run: nothing was '
    'committed, and the transaction is still open; commit again, or roll it back'
)

#: The sentence for an operation the watchdog cancelled past its deadline, answered as a timeout;
#: ``{after}`` says what became of the handle's connection and its transaction (OPERATION_TIMEOUT_*).
OPERATION_TIMEOUT = (
    'this {door} operation ran past its {seconds:g} s timeout, which holds across every statement it sends, and '
    "the server cancelled it and closed the handle's connection{after}"
)
#: ... with no transaction open: the door opens again on its next call.
OPERATION_TIMEOUT_NO_TRANSACTION = '; the door opens again on its next call'
#: ... with the node's transaction open: it was rolled back.
OPERATION_TIMEOUT_ROLLED_BACK = (
    ': the transaction open on it was rolled back, and nothing of it was committed; begin again'
)
#: ... a commit: it may or may not have been applied.
OPERATION_TIMEOUT_COMMIT = (
    ': whether the commit was applied is not known; check what is in the database before repeating its work'
)

#: The sentence for the per-binding cap on open handles.
HANDLES_REFUSAL = (
    'this binding already holds {limit} door handles open, the most one binding may hold (MAX_BINDING_HANDLES); '
    'close one of its doors, then open this one again'
)

#: The sentence for the per-instance cap on open handles.
INSTANCE_HANDLES_REFUSAL = (
    'this door object already holds {limit} door handles open, the most one door object may hold '
    '(MAX_INSTANCE_HANDLES); close one of its doors, then open this one again'
)

#: The sentence for a ``gw.open`` with no ``instance``, or one not of its shape.
INSTANCE_REFUSAL = (
    "gw.open: instance is the door object's own name, the same on each of its opens: 1 to 64 characters of "
    'A-Z, a-z, 0-9, _ and -'
)

#: The sentence for a result whose unread pages would take its binding past its cap.
PARKED_REFUSAL = (
    'the result of this {door} operation was not kept: with it this binding would hold more than {limit} bytes '
    'of unread result pages (MAX_BINDING_PARKED_BYTES). The operation itself ran, and what it wrote stands '
    "(inside an open transaction, as part of it): read the binding's other results to their ends first"
)

#: The sentence for a result whose unread pages the doors' byte pool cannot hold now (RR_DOORS_MEMORY_BYTES,
#: or the cap of RR_DOORS_ORG_SHARE of it on the org, the person or the owner), after the words of the limit that
#: held them (``{held}``, :func:`parked_memory_refusal`). The operation ran; nothing was kept.
PARKED_MEMORY_REFUSAL = (
    'the result of this {door} operation was not kept: {held}, so its unread result pages could not be held. The '
    'operation itself ran, and what it wrote stands (inside an open transaction, as part of it): ask for fewer rows '
    'at once, or try again'
)


def parked_memory_refusal(door: str, limit: Optional[str] = None) -> str:
    """
    :data:`PARKED_MEMORY_REFUSAL` for a door, naming the limit that held its pages (:func:`.memory.short_of`).

    Args:
        door: The door.
        limit: One of :data:`.memory.LIMITS`; None is the pool's.

    Returns:
        The sentence.
    """
    return PARKED_MEMORY_REFUSAL.format(door=door, held=short_of(limit, door, capital=False))


#: The sentence for a page asked for after its result's pages expired.
PAGE_EXPIRED = (
    "gw.page: this result's unread pages expired {ttl} seconds after they were kept (PAGE_TTL); run the "
    'operation again and read its pages as they come'
)

# What stopped a reply the backend returned from reaching the node: each is the ``why`` of the
# backend's ``forfeit``, which closes what the operation moved (a database cursor's fetch) in its own sentence, so the
# next operation that follows it is told this, never answered the rows after the ones the node never got

#: The node's connection closed (or failed) while the reply's frame was written.
_LOST_WRITE = "the node's connection closed while the reply was being written"
#: The reply's frame could not be built or written for a failure of the listener's own (a MemoryError, say).
_LOST_FRAME = 'the listener failed while it wrote the reply'
#: The listener stopped (its requests cancelled) before the reply was written.
_LOST_STOPPED = 'the listener stopped before it wrote the reply'
#: The watchdog fired: the operation was answered as timed out, whatever the backend went on to return.
_LOST_TIMEOUT = 'the fetch ran past its {seconds:g} s timeout and was answered as timed out'
#: The rows over one page could not be kept for ``gw.page`` (PARKED_REFUSAL, PARKED_MEMORY_REFUSAL).
_LOST_UNKEPT = 'the listener could not keep the rest of its rows for gw.page, and refused the fetch'
#: Anything else that failed between the backend's return and the reply.
_LOST_FAILED = 'the listener failed after the database answered'
#: The rows kept for ``gw.page`` were dropped unread: the handle's next operation, its close, its connection's.
_LOST_PAGES = 'the rest of its rows, kept for gw.page, were dropped before they were read'
#: The rows kept for ``gw.page`` expired unread (PAGE_TTL).
_LOST_EXPIRED = 'the rest of its rows, kept for gw.page, expired unread after {ttl} seconds (PAGE_TTL)'

#: Lost replies a handle remembers, newest last, to tell a backend reopened under it (``_Handle.forfeits``).
_FORFEITS_KEPT = 16

#: The sentence for an open while the listener stops.
STOPPING_REFUSAL = 'the doors listener is stopping, and its doors are closed'

#: Why a handle closed with a transaction open on a connect failure.
_WHY_UNREACHABLE = 'when its database could not be reached'

#: Why a handle closed with a transaction open when its scope, decided again, was refused.
_WHY_REDECIDED = 'when its scope was decided again and refused'

#: Why a handle closed with a transaction open when its database was retired.
_WHY_RETIRED = 'when its database was retired (its team was deleted, or its user left the organization)'

#: Seconds of use after which a handle on a scope the caller may lose (a named team, ``@team``, ``@org``) is
#: decided again before its next operation: the same window as the allow's audit, so a
#: removed member keeps a busy handle at most this long, not for the binding's life. The caller's own scope
#: (unscoped, ``@me``) is not decided again.
REDECIDE_SECONDS = AUDIT_ALLOW_SECONDS

_log = logging.getLogger(__name__)


class HandleGone(DoorRefusal):
    """
    A request names a handle the listener no longer holds for it: unknown, closed, ended, or another engine's or binding's.

    Answered as ``{class: 'refused', kind: 'handle_gone', message}``. The
    node's door reopens on it when it had no transaction open; when one was
    open, the message names what was rolled back.
    """

    kind = KIND_HANDLE_GONE


#: The errors a backend raises for arguments not of an operation's shape: a wrong value (ValueError), a number
#: too large for its type (OverflowError: ``timeout=10**400`` is valid JSON) or a wrong type (TypeError). Each is
#: answered as a refusal naming the command, never as a transport failure, and never drops a DSN.
_ARGUMENT_ERRORS = (ValueError, OverflowError, TypeError)


# ==== A handle ===================================================================


@dataclass(eq=False)
class _Handle:
    """
    One open door: a backend on one target, for one door object of one binding of one engine.

    Attributes:
        id: The handle's id: 128 random bits as hex.
        engine_id: The engine whose token opened it.
        correlation_id: The binding it works for ('' for engine-level work).
        door: ``database``, ``vector`` or ``graph``.
        scope: The scope word it was opened with.
        instance: The node's door object that opened it (``gw.open``'s ``instance``).
        control_id: The control that owns the binding: what its operations are counted under.
        target: The physical database.
        backend: Its connection; None once closed idle.
        lock: One operation at a time.
        used: When its last operation ended (the core loop's clock).
        pages: The cursor of its result's next page and the pages still to read, each with its bytes.
        parked: The bytes of the pages still to read.
        parked_at: When those pages were kept (the core loop's clock); they expire PAGE_TTL after it.
        waiter: Its operation's place in the operation line while it waits its turn, else None:
            what a close takes out of the line, so the close never waits behind the cap.
        decided: When the account last decided its scope (the core loop's clock): at the open, at a reopen, and
            every :data:`REDECIDE_SECONDS` of use on a scope the caller may lose.
        paged_by: The operation and arguments whose rows :attr:`pages` holds, while it holds any: what
            dropping them unread forfeits.
        forfeits: The replies the node never got (operation, arguments, why), newest last, at most
            :data:`_FORFEITS_KEPT`: told to each backend the handle reopens with, so a cursor's next fetch
            names its cause there too.
    """

    id: str
    engine_id: str
    correlation_id: str
    door: str
    scope: str
    instance: str
    control_id: str
    target: Target
    backend: Optional[Backend]
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    used: float = 0.0
    pages: Optional[Tuple[str, Deque[Tuple[list, int]]]] = None
    parked: int = 0
    parked_at: float = 0.0
    waiter: Optional['_Waiter'] = None
    decided: float = 0.0
    paged_by: Optional[Tuple[str, Dict[str, Any]]] = None
    forfeits: List[Tuple[str, Dict[str, Any], str]] = field(default_factory=list)

    @property
    def redecided(self) -> bool:
        """Whether its scope is one the caller may lose (a named team, ``@team``, ``@org``): decided again in use."""
        from ai.modules.task.door_scope import WORD_ME, WORD_NONE, ScopeRefused, scope_word

        try:
            kind, _ = scope_word(self.scope)
        except ScopeRefused:
            return True
        return kind not in (WORD_NONE, WORD_ME)

    @property
    def key(self) -> Tuple[str, str, str, str, str]:
        """What it is recorded under: (engine, binding, door, scope folded, instance); one handle per key."""
        return (self.engine_id, self.correlation_id, self.door, self.scope.lower(), self.instance)

    @property
    def binding(self) -> Tuple[str, str]:
        """The binding it belongs to, (engine, correlationId): what its handle and page caps count under."""
        return (self.engine_id, self.correlation_id)

    @property
    def owner(self) -> Tuple[str, str, str]:
        """The door object it belongs to, (engine, correlationId, instance): what its instance cap counts under."""
        return (self.engine_id, self.correlation_id, self.instance)

    @property
    def dialect(self) -> str:
        """The dialect ``gw.open`` answers: its backend's, or its target's while it is closed idle."""
        return self.backend.dialect if self.backend is not None else self.target.dialect


@dataclass(eq=False)
class _Line:
    """
    One admission line: a pool's workers, given out first come first served within each engine's share.

    The work line serves every door operation (:data:`MAX_ENGINE_OPERATIONS`
    per engine, the probes together :data:`MAX_PROBE_OPERATIONS`); the commit
    line serves commits (:data:`MAX_ENGINE_COMMITS` per engine). Read and
    written on the core's loop only.

    Attributes:
        workers: The pool's threads: nothing starts without a free one, so nothing waits in the pool's own queue.
        share: Operations one engine may run at once.
        probe_share: Operations :data:`PROBE_LANE` may run at once, all probes together.
        busy: Operations running, per engine.
        running: Operations running, in all.
        waiting: The waiters, in order.
    """

    workers: int
    share: int
    probe_share: int = 0
    busy: Dict[str, int] = field(default_factory=dict)
    running: int = 0
    waiting: Deque['_Waiter'] = field(default_factory=deque)

    def limit(self, engine_id: str) -> int:
        """The share of an engine, or of the probes together."""
        return self.probe_share if engine_id == PROBE_LANE else self.share

    def may_start(self, engine_id: str) -> bool:
        """Whether a worker is free and the engine (or the probes' share) runs fewer than its share."""
        return self.running < self.workers and self.busy.get(engine_id, 0) < self.limit(engine_id)


@dataclass(eq=False)
class _Waiter:
    """
    One door operation waiting for a worker or a commit slot.

    Attributes:
        engine_id: The engine it counts against (or :data:`PROBE_LANE`).
        turn: Done when it may start: a worker is free and its engine runs fewer than its share.
        line: The line it waits in.
        cut: Its handle closed while it waited: it left the line and is answered ``handle_gone``.
    """

    engine_id: str
    turn: 'asyncio.Future[None]'
    line: _Line
    cut: bool = False


@dataclass(eq=False)
class _Watchdog:
    """
    One running operation's deadline: armed when it starts on a worker, disarmed when it returns.

    Attributes:
        backend: The backend it runs on, whose ``cancel()`` the watchdog calls.
        seconds: Its timeout (:func:`_run_seconds`); the watchdog fires ``grace`` seconds past it. None: no
            deadline of the door's own (a write while ``WRITE_DEADLINE`` is None), and nothing is armed; the
            operation ends with its request (its binding's end, its engine's, ``gw.close``, the stop).
        grace: :data:`WATCHDOG_GRACE`, or the service's own.
        fired: The deadline passed while it ran, and its backend was told to cancel it.
        timer: The armed call, while it runs.
    """

    backend: Backend
    seconds: Optional[float]
    grace: float
    fired: bool = False
    timer: Optional[asyncio.TimerHandle] = None

    def arm(self, loop: asyncio.AbstractEventLoop) -> None:
        """Start the clock: the operation has just started on a worker (nothing, with no deadline)."""
        if self.seconds is not None:
            self.timer = loop.call_later(max(0.0, self.seconds + self.grace), self._fire)

    def disarm(self) -> None:
        """The operation returned; nothing fires any more."""
        if self.timer is not None:
            self.timer.cancel()
            self.timer = None

    def _fire(self) -> None:
        self.timer = None
        self.fired = True
        # The running operation only: a watchdog firing after it returned (before disarm) keeps nothing for the next
        _cancel_detached(self.backend, running_only=True)


# ==== Framing on the stream ======================================================


async def read_frame(reader: asyncio.StreamReader, limit: int) -> Tuple[Dict[str, Any], Optional[bytes]]:
    """
    Read one frame from a stream.

    Args:
        reader: The connection.
        limit: The longest message accepted.

    Returns:
        ``(header, data)``.

    Raises:
        asyncio.IncompleteReadError: The connection ended.
        FrameError: Too long, or not a JSON object.
    """
    length = frame_length(await reader.readexactly(4), limit)
    return decode_message(await reader.readexactly(length))


def _error(seq: Any, cls: str, message: str, kind: Optional[str] = None) -> Dict[str, Any]:
    """
    An error reply (interface §2): ``success`` false, the class and the sentence in the body.

    Args:
        seq: The request's seq.
        cls: ``refused``, ``query``, ``memory`` (a refusal the doors' byte pool caused) or ``transport``.
        message: The sentence; never a statement, a value or a DSN.
        kind: A query or memory failure's kind.

    Returns:
        The reply.
    """
    error: Dict[str, Any] = {'class': cls, 'message': message}
    if kind is not None:
        error['kind'] = kind
    return {'seq': seq, 'success': False, 'message': message, 'body': {'error': error}}


def _peer(writer: asyncio.StreamWriter) -> Optional[str]:
    """The address a connection comes from, or None when the transport cannot tell."""
    peer = writer.get_extra_info('peername')
    if isinstance(peer, (tuple, list)) and peer:
        return str(peer[0])
    return None


#: The most bytes one write to a connection carries: a frame goes out in slices of this, each drained before
#: the next, so no transport copies more than a slice of it (the proactor's write copies what it is given).
WRITE_SLICE = 1024 * 1024


def _write_slices(parts: List[bytes]) -> Iterator[Any]:
    """
    A frame's pieces as writes of at most :data:`WRITE_SLICE`: small pieces gathered, a large one cut into views.

    Args:
        parts: The frame's pieces (:func:`~ai.egress.doors.encode_parts`).

    Yields:
        Bytes, or a memoryview of a large piece.
    """
    small: List[bytes] = []
    gathered = 0
    for part in parts:
        size = len(part)
        if size < WRITE_SLICE:
            if small and gathered + size > WRITE_SLICE:
                yield b''.join(small)
                small, gathered = [], 0
            small.append(part)
            gathered += size
            continue
        if small:
            yield b''.join(small)
            small, gathered = [], 0
        view = memoryview(part)
        for at in range(0, size, WRITE_SLICE):
            yield view[at : at + WRITE_SLICE]
        view = None
    if small:
        yield b''.join(small)


def _row_bytes(row: Any) -> int:
    """The bytes one row takes in a reply, as its JSON and the comma after it (a row kept as its JSON, by its length)."""
    if row.__class__ is RawJSON:
        return len(row) + 1
    return len(json.dumps(row, separators=(',', ':'), ensure_ascii=False, default=str).encode('utf-8')) + 1


def _default_backend(door: str) -> Callable[[Target], Backend]:
    """
    The backend class of a door, imported when a handle first opens one.

    Args:
        door: ``database``, ``vector`` or ``graph``.

    Returns:
        The class, built as ``Backend(target)``.
    """
    if door == 'database':
        from .database import DatabaseBackend

        return DatabaseBackend
    if door == 'vector':
        from .vector import VectorBackend

        return VectorBackend
    from .graph import GraphBackend

    return GraphBackend


# ==== The service ================================================================


class DoorsService:
    """The doors listener's state on the egress core's loop: proven connections and handles."""

    def __init__(
        self,
        *,
        identity: Any,
        engine_of: Callable[[str], Any],
        server_loop: Optional[asyncio.AbstractEventLoop] = None,
        account: Any = None,
        resolver: Optional[TargetResolver] = None,
        backends: Optional[Mapping[str, Callable[[Target], Backend]]] = None,
        clock: Callable[[], float] = time.monotonic,
        idle_seconds: float = IDLE_SECONDS,
        page_bytes: int = PAGE_BYTES,
        workers: int = DOORS_WORKERS,
        close_workers: int = DOORS_CLOSE_WORKERS,
        commit_workers: int = DOORS_COMMIT_WORKERS,
        max_operations: Optional[int] = None,
        max_commits: Optional[int] = None,
        max_probe_operations: int = MAX_PROBE_OPERATIONS,
        max_binding_handles: int = MAX_BINDING_HANDLES,
        max_instance_handles: int = MAX_INSTANCE_HANDLES,
        max_binding_parked_bytes: int = MAX_BINDING_PARKED_BYTES,
        page_ttl: float = PAGE_TTL,
        shutdown_seconds: float = SHUTDOWN_SECONDS,
        watchdog_grace: float = WATCHDOG_GRACE,
        memory: Optional[DoorMemory] = None,
    ) -> None:
        """
        Args:
            identity: What proves an engine's token (``engine_for(token, peer)``):
                the egress service's ``TaskIdentity``.
            engine_of: The ``TaskEngine`` of an engine launch's id, or None
                once it ended; called on the server's loop only.
            server_loop: The server's main loop, where bindings, controls and
                the account live; None runs those steps on the core's loop (tests).
            account: The account layer (``authorize_door_target``,
                ``resolve_db_dsn``, ``audit``); the server's when None.
            resolver: The owner-to-target map; the process's when None.
            backends: A backend class per door; the three real ones when None.
            clock: A monotonic clock, injectable for tests.
            idle_seconds: Seconds a handle may sit idle (C14).
            page_bytes: The bytes of rows one reply page holds.
            workers: Threads of the doors' own worker pool.
            close_workers: Threads of the doors' close pool.
            commit_workers: Threads of the doors' commit pool.
            max_operations: Door operations one engine may run at once; half
                of ``workers`` when None (MAX_ENGINE_OPERATIONS for the default pool).
            max_commits: Commits one engine may run at once; MAX_ENGINE_COMMITS
                when None, held to at most ``commit_workers``.
            max_probe_operations: Probes that may run on the worker pool at once, all together.
            max_binding_handles: Handles one binding may hold at once.
            max_instance_handles: Handles one door object (instance) of a binding may hold at once.
            max_binding_parked_bytes: Bytes of unread pages one binding may have kept.
            page_ttl: Seconds unread pages are kept from when they were kept.
            shutdown_seconds: Seconds the stop waits for a running operation, and again for the closes.
            watchdog_grace: Seconds past an operation's deadline before its watchdog cancels it.
            memory: The doors' byte pool unread pages reserve in; the process's when None.
        """
        self._identity = identity
        self._engine_of = engine_of
        self._server_loop = server_loop
        self._account = account
        self._resolver = resolver
        self._backends = dict(backends or {})
        self._clock = clock
        self._idle = idle_seconds
        self._page_bytes = page_bytes
        self._max_operations = max_operations if max_operations is not None else max(1, workers // 2)
        self._max_commits = max_commits if max_commits is not None else max(1, min(MAX_ENGINE_COMMITS, commit_workers))
        self._max_probes = max_probe_operations
        self._max_handles = max_binding_handles
        self._max_instance_handles = max_instance_handles
        self._max_parked = max_binding_parked_bytes
        self._page_ttl = page_ttl
        self._shutdown_seconds = shutdown_seconds
        self._watchdog_grace = watchdog_grace
        self._memory = memory if memory is not None else MEMORY
        # The core's loop this service lives on, once a request or a sweep has run on it: where a short pool's
        # sweep of expired pages runs (_drop_expired_now). One service per pool: the last one built is the pool's
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._memory.on_short = self._drop_expired_now

        # The doors' own pools: their threads start on first use
        self._workers = ThreadPoolExecutor(max_workers=workers, thread_name_prefix=_WORKER_THREADS)
        self._closers = ThreadPoolExecutor(max_workers=close_workers, thread_name_prefix=_CLOSE_THREADS)
        self._committers = ThreadPoolExecutor(max_workers=commit_workers, thread_name_prefix=_COMMIT_THREADS)

        # Everything below lives on the core's loop
        self._handles: Dict[str, _Handle] = {}
        self._keyed: Dict[Tuple[str, str, str, str, str], str] = {}

        # Per binding, (engine, correlationId): its handles and its unread page bytes; per door
        # object, (engine, correlationId, instance): its handles
        self._binding_handles: Dict[Tuple[str, str], int] = {}
        self._instance_handles: Dict[Tuple[str, str, str], int] = {}
        self._parked: Dict[Tuple[str, str], int] = {}

        # The admission lines: the work line, and the commit line, each first come first
        # served across every engine within each engine's share
        self._line = _Line(workers, self._max_operations, max_probe_operations)
        self._commit_line = _Line(commit_workers, self._max_commits)
        # Each engine's connections, oldest first (a dict keeps insertion order), and its in-flight slots across them
        self._connections: Dict[str, Dict[asyncio.StreamWriter, None]] = {}
        self._engine_slots: Dict[str, asyncio.Semaphore] = {}
        self._operations: Dict[str, int] = {}
        self._tasks: Set[asyncio.Task] = set()
        self._stopped = False

        # Handles out of the registry whose close waits its turn (_shut_later), and those closes' tasks
        # (also in _tasks): the stop closes them itself, never abandons them
        self._closing: Set[_Handle] = set()
        self._shutters: Set[asyncio.Task] = set()

        # Handles closed with a transaction open, by id: (engine, binding, the
        # sentence naming the rollback), so the next request names it; bounded
        self._rolled_back: 'OrderedDict[str, Tuple[str, str, str]]' = OrderedDict()

        # Ends that arrive while a handle is opening: an open that began before
        # one of them is refused when it finishes (the login lane's epochs)
        self._epoch = 0
        self._opening = 0
        self._cut_engines: Dict[str, int] = {}
        self._cut_bindings: Dict[Tuple[str, str], int] = {}
        self._cut_targets: Dict[str, int] = {}

    # ==== Counters ====================================================================

    def operations(self) -> Dict[str, int]:
        """
        The door operations served so far, per control.

        Returns:
            ``{control id: count}``.
        """
        return dict(self._operations)

    def open_handles(self, engine_id: Optional[str] = None) -> int:
        """
        The handles open now, of one engine or of all.

        Args:
            engine_id: The engine, or None for every one.

        Returns:
            The count.
        """
        return sum(1 for h in self._handles.values() if engine_id is None or h.engine_id == engine_id)

    def parked_bytes(self, engine_id: Optional[str] = None, correlation_id: Optional[str] = None) -> int:
        """
        The bytes of unread result pages kept now, of one binding, one engine or all.

        Args:
            engine_id: The engine, or None for every one.
            correlation_id: The binding of that engine ('' for its engine-level work), or None for every one.

        Returns:
            The bytes.
        """
        return sum(
            size
            for (engine, binding), size in self._parked.items()
            if (engine_id is None or engine == engine_id) and (correlation_id is None or binding == correlation_id)
        )

    def running(self, engine_id: Optional[str] = None) -> int:
        """
        The door operations running on the worker pool now, of one engine or of all.

        Args:
            engine_id: The engine, or None for every one.

        Returns:
            The count.
        """
        return self._line.running if engine_id is None else self._line.busy.get(engine_id, 0)

    def committing(self, engine_id: Optional[str] = None) -> int:
        """
        The commits running on the commit pool now, of one engine or of all.

        Args:
            engine_id: The engine, or None for every one.

        Returns:
            The count.
        """
        line = self._commit_line
        return line.running if engine_id is None else line.busy.get(engine_id, 0)

    @property
    def _waiting(self) -> Deque[_Waiter]:
        """The work line's waiters, in order."""
        return self._line.waiting

    # ==== Connections =================================================================

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """
        Serve one connection: its hello, then its requests, each as a task of its own.

        Args:
            reader: The connection's reader.
            writer: The connection's writer.
        """
        engine: Optional[EngineRef] = None
        written = asyncio.Lock()
        try:
            # Step 1: the hello, small and soon, before anything else is read
            try:
                header, _ = await asyncio.wait_for(read_frame(reader, MAX_HELLO_FRAME), HELLO_TIMEOUT)
            except (asyncio.TimeoutError, asyncio.IncompleteReadError, FrameError, ConnectionError, OSError):
                return
            seq = header.get('seq')
            if header.get('command') != 'gw.hello':
                await self._write(writer, written, _error(seq, 'refused', 'the first request is gw.hello'))
                return

            # Step 2: the token, proven as every listener proves it; a bad or
            # revoked one is answered and the connection closed
            arguments = header.get('arguments')
            token = arguments.get('token') if isinstance(arguments, dict) else None
            try:
                engine = await self._identity.engine_for(token if isinstance(token, str) else None, _peer(writer))
            except IdentityError as error:
                await self._write(writer, written, _error(seq, 'refused', str(error)))
                return
            # At the cap, the engine's oldest connection closes (its client uses only its newest): its serve loop
            # ends on the closed reader and its requests in flight lose their replies; its handles stay the engine's
            mine = self._connections.setdefault(engine.engine_id, {})
            while len(mine) >= MAX_CONNECTIONS_PER_ENGINE:
                oldest = next(iter(mine))
                del mine[oldest]
                oldest.close()
            mine[writer] = None
            await self._write(writer, written, {'seq': seq, 'success': True, 'message': '', 'body': {}})

            # Step 3: each request runs as its own task, at most MAX_IN_FLIGHT at once. A frame is charged to the byte
            # pool, under its engine, from its length (read first) until its request is answered, so what the frames
            # of every connection hold is held within the pool; a small one the pool cannot hold takes the request
            # reserve beside it (memory rule 9: a fetch or a close still reaches its door and is answered in words);
            # one neither can hold closes the connection with its bytes unread
            gate = asyncio.Semaphore(MAX_IN_FLIGHT)
            slots = self._engine_slots.setdefault(engine.engine_id, asyncio.Semaphore(MAX_IN_FLIGHT_PER_ENGINE))
            # Charged under the engine's org (the party its door work counts under) and the engine itself as owner, so
            # one org's frames, from any number of its engines, stay within the org's share of the pool
            task_engine = self._engine_of(engine.engine_id) if self._engine_of is not None else None
            org = str(getattr(task_engine, 'org_id', '') or '')
            party = org or f'engine:{engine.engine_id}'
            owner = f'engine:{engine.engine_id}'
            # The request reserve's part (memory rule 9): the org's, and ONE part for every engine with no org (a
            # shared engine serves many orgs and names none), so engines without an org never hold more than one part
            reserve_party = org or RESERVE_PARTY_NO_ORG
            while True:
                await gate.acquire()
                await slots.acquire()
                # The frame's charge: what the pool holds of it, and what the request reserve beside it holds
                charged = [0, 0]
                handed = False
                try:
                    # Every exit before the request is handed on (a refusal, a timeout, a dropped connection, a
                    # cancel, any exception) gives back its charge and its slots in the finally below
                    try:
                        length = frame_length(await reader.readexactly(4), MAX_FRAME)
                    except (asyncio.IncompleteReadError, FrameError, ConnectionError, OSError):
                        return
                    if not self._charge_frame(party, owner, FRAME_CHARGE * length, charged, reserve_party):
                        await self._write(writer, written, _error(None, 'memory', FRAME_TOO_LARGE))
                        return
                    try:
                        raw = await asyncio.wait_for(reader.readexactly(length), FRAME_READ_TIMEOUT)
                    except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError, OSError):
                        return
                    # What the header decodes to, reserved before json.loads builds it (its objects can outweigh its
                    # text several times over); one the pool cannot hold closes the connection, nothing decoded
                    if not self._charge_frame(party, owner, decoded_charge(raw), charged, reserve_party):
                        await self._write(writer, written, _error(None, 'memory', FRAME_TOO_LARGE))
                        return
                    try:
                        header, data = decode_message(raw)
                    except FrameError:
                        return
                    del raw
                    if charged[1]:
                        # The request reserve pays for READING a frame, not for running it (memory rule 9): given
                        # back once the frame is decoded and classified, so a request that waits (a cursor's fetch
                        # waits on the pool for its rows) never holds it. Only what frees memory or reads what is
                        # held is run; any other request is answered under its own seq, never run, the connection
                        # kept, the answer's write bounded like a frame's read
                        self._memory.release_request(reserve_party, charged[1])
                        charged[1] = 0
                        command = header.get('command')
                        refusal = None
                        if not isinstance(command, str):
                            refusal = _error(header.get('seq'), 'refused', COMMAND_NOT_TEXT)
                        elif command not in RESERVE_COMMANDS:
                            refusal = _error(header.get('seq'), 'memory', RESERVE_REFUSED)
                        if refusal is not None:
                            try:
                                # Bounded like every reply (FRAME_WRITE_TIMEOUT a slice, then the connection closes)
                                await self._write(writer, written, refusal)
                            except (ConnectionError, OSError):
                                return
                            continue
                    task = asyncio.ensure_future(self._serve_one(engine, header, data, writer, written))
                    handed = True
                    del header, data
                    self._tasks.add(task)

                    def done(finished: asyncio.Task, charged: List[int] = charged) -> None:
                        self._tasks.discard(finished)
                        self._release_frame(party, owner, charged, reserve_party)
                        slots.release()
                        gate.release()

                    task.add_done_callback(done)
                finally:
                    if not handed:
                        self._release_frame(party, owner, charged, reserve_party)
                        slots.release()
                        gate.release()
        finally:
            # The connection goes; its handles stay the engine's, for its next connection
            if engine is not None:
                mine = self._connections.get(engine.engine_id)
                if mine is not None:
                    mine.pop(writer, None)
                    if not mine:
                        del self._connections[engine.engine_id]
            writer.close()

    def _charge_frame(self, party: str, owner: str, size: int, charged: List[int], reserve_party: str) -> bool:
        """
        Charge part of a request frame: to the byte pool, else to the request reserve beside it (memory rule 9).

        Args:
            party: The org the frame is charged under in the pool (the engine's own id when it has no org).
            owner: Its engine, as the pool's owner.
            size: The bytes to charge.
            charged: The frame's charge so far, ``[pool, reserve]``, added to in place.
            reserve_party: The reserve's part it is charged to: the org's, or the one part of engines with no org.

        Returns:
            False when neither could take it (the frame is refused).
        """
        if self._memory.reserve_parked(party, size, owner=owner):
            charged[0] += size
            return True
        # The reserve's per-frame bound is the frame's whole charge there, both its parts
        if charged[1] + size <= REQUEST_RESERVE_FRAME_BYTES and self._memory.reserve_request(reserve_party, size):
            charged[1] += size
            return True
        return False

    def _release_frame(self, party: str, owner: str, charged: List[int], reserve_party: str) -> None:
        """Give back a request frame's charge (``[pool, reserve]``, as :meth:`_charge_frame` took it)."""
        if charged[0]:
            self._memory.release_parked(party, charged[0], owner=owner)
        if charged[1]:
            self._memory.release_request(reserve_party, charged[1])
        charged[0] = charged[1] = 0

    async def _serve_one(
        self,
        engine: EngineRef,
        header: Dict[str, Any],
        data: Optional[bytes],
        writer: asyncio.StreamWriter,
        written: asyncio.Lock,
    ) -> None:
        """
        Answer one request: its body, or its error reply by class.

        Args:
            engine: The connection's engine.
            header: The request.
            data: Its binary payload.
            writer: Where the reply goes.
            written: The connection's write lock.
        """
        # Step 1: the request's parts
        seq = header.get('seq')
        command = header.get('command')
        arguments = header.get('arguments')
        command = command if isinstance(command, str) else ''

        # Step 2: the answer, through the one path answer() also takes; what it moved is forfeited if it is lost
        undelivered: List[Callable[[str], None]] = []
        success, body, payload = await self._answer(engine, command, arguments, data, undelivered)
        reply = {'seq': seq, 'success': success, 'message': '' if success else body['error']['message'], 'body': body}

        # Step 3: the reply. One the node never gets whole forfeits what its operation moved (a database
        # cursor's fetch), so the next fetch is told why, never answered the rows after these. One that cannot be
        # framed (a MemoryError among it) is answered as a transport failure
        try:
            await self._write(writer, written, reply, payload)
        except asyncio.CancelledError:
            _lose(undelivered, _LOST_STOPPED)
            raise
        except (ConnectionError, OSError):
            # The connection is gone; the engine's next connection goes on
            _lose(undelivered, _LOST_WRITE)
        except Exception as error:  # noqa: BLE001 - answered as a transport failure; its type is logged
            _lose(undelivered, _LOST_FRAME)
            _log.error('The doors listener could not frame its reply to %s: %s', command, type(error).__name__)
            try:
                await self._write(
                    writer,
                    written,
                    _error(seq, 'transport', TRANSPORT_MESSAGE.format(door=_door_of(command) or 'doors')),
                )
            except Exception:  # noqa: BLE001 - the connection is gone
                pass

    async def answer(
        self, engine: EngineRef, command: str, arguments: Dict[str, Any], data: Optional[bytes] = None
    ) -> Tuple[Dict[str, Any], Optional[bytes]]:
        """
        Answer one door request as the listener would, with no socket and no hello: the in-process entry point.

        The listener itself answers every request after the hello through the
        same path, so the two never drift. Call it on the core's loop.

        Args:
            engine: The engine the hello would have proven.
            command: The command (``gw.open``, ``gw.db.execute`` ...).
            arguments: Its arguments.
            data: Its binary payload.

        Returns:
            The reply body exactly as the wire carries it, and its binary
            payload: the success body, or ``{error: {class, kind?, message}}``.
            Never raises for a refusal or a failure. A body that counts its
            bytes in the byte pool (a :class:`~.charge.Reply`) keeps its
            charge: the caller gives it back as the listener's write does
            (:func:`~.charge.release_reply`); the module's :func:`answer`
            does so as it hands the body back.
        """
        _, body, payload = await self._answer(engine, command, arguments, data)
        return body, payload

    async def _answer(
        self,
        engine: EngineRef,
        command: Any,
        arguments: Any,
        data: Optional[bytes],
        undelivered: Optional[List[Callable[[str], None]]] = None,
    ) -> Tuple[bool, Dict[str, Any], Optional[bytes]]:
        """
        One request's answer, or the error body its class asks for.

        Args:
            engine: The proven engine.
            command: The command.
            arguments: Its arguments (anything but an object counts as none).
            data: Its binary payload.
            undelivered: Where a successful answer leaves what to call, with the words of what stopped it, if its
                reply never reaches the node; None when the answer is handed back in process.

        Returns:
            ``(success, body, payload)``; an error's body is ``{error: {class, kind?, message}}``.
        """
        # The loop this service lives on: where a short pool's sweep of expired pages runs (_drop_expired_now)
        self._loop = asyncio.get_running_loop()
        command = command if isinstance(command, str) else ''
        if not isinstance(arguments, dict):
            arguments = {}
        # A failure, once its words are read, lets go of what its frames held (forget_frames)
        try:
            body, payload = await self._dispatch(engine, command, arguments, data, undelivered)
            return True, body, payload
        except DoorRefusal as refusal:
            forget_frames(refusal)
            return False, _error(None, 'refused', str(refusal), getattr(refusal, 'kind', None))['body'], None
        except DoorQueryFailure as failure:
            # A database's failure is ``query``; one the doors' byte pool caused is ``memory`` (DoorMemoryFailure)
            forget_frames(failure)
            return False, _error(None, failure.error_class, str(failure), failure.kind)['body'], None
        except _ARGUMENT_ERRORS as error:
            # Arguments not of the operation's shape, whatever the error's class
            forget_frames(error)
            return False, _error(None, 'refused', f'{command}: {error}')['body'], None
        except asyncio.CancelledError:
            raise
        except Exception as error:  # noqa: BLE001 - answered generically; its type is logged, never its text
            _log.error('The doors listener failed %s: %s', command or 'a request', type(error).__name__)
            forget_frames(error)
            message = TRANSPORT_MESSAGE.format(door=_door_of(command) or 'doors')
            return False, _error(None, 'transport', message)['body'], None

    @staticmethod
    async def _write(
        writer: asyncio.StreamWriter, written: asyncio.Lock, header: Dict[str, Any], data: Optional[bytes] = None
    ) -> None:
        """
        Write one frame, whole, under the connection's write lock, a slice at a time; then its reply's charge goes back.

        The frame is never joined: its pieces (:func:`encode_parts`:
        the prefix, the header's JSON, each row kept as its RawJSON) are
        written in slices of at most :data:`WRITE_SLICE`, each drained before
        the next, so the transport copies a slice at most, never the frame.
        Once the last slice is written the reply's bytes are given back to the
        doors' byte pool (:func:`~.charge.release_reply`), however the write
        ended.

        Args:
            writer: The connection.
            written: Its write lock.
            header: The reply.
            data: Its binary payload.
        """
        try:
            parts = encode_parts(header, data)
            async with written:
                try:
                    for piece in _write_slices(parts):
                        writer.write(piece)
                        # Each slice drained within FRAME_WRITE_TIMEOUT: a node that stops reading closes its
                        # connection, so its reply's charge, its request's charge and its slots all go back
                        await asyncio.wait_for(writer.drain(), FRAME_WRITE_TIMEOUT)
                except asyncio.TimeoutError:
                    # Caught before OSError (TimeoutError is one): the frame is cut part way, so the connection closes
                    writer.close()
                    raise ConnectionError(WRITE_STALLED) from None
                except (ConnectionError, OSError):
                    raise
                except BaseException:
                    # A frame cut part way by a failure of the listener's own (a MemoryError, a cancel): nothing
                    # more can be framed on this connection, so it closes, and the node is told its connection
                    # dropped, never left reading a frame that does not end
                    writer.close()
                    raise
            parts = None
        finally:
            release_reply(header.get('body') if isinstance(header, dict) else None)

    async def _dispatch(
        self,
        engine: EngineRef,
        command: str,
        arguments: Dict[str, Any],
        data: Optional[bytes],
        undelivered: Optional[List[Callable[[str], None]]] = None,
    ) -> Tuple[Dict[str, Any], Optional[bytes]]:
        """
        Route one request to what serves it.

        Args:
            engine: The connection's engine.
            command: The command.
            arguments: Its arguments.
            data: Its binary payload.
            undelivered: Where an operation or a page leaves what forfeits it if its reply is lost.

        Returns:
            The reply body and its binary payload.

        Raises:
            DoorRefusal: An unknown command, or a refusal of what serves it.
        """
        if command == 'gw.open':
            return await self._open(engine, arguments), None
        if command == 'gw.close':
            return await self._close(engine, arguments), None
        if command == 'gw.page':
            return await self._page(engine, arguments, undelivered), None
        door = _door_of(command)
        if door:
            return await self._operate(engine, door, command.split('.', 2)[2], arguments, data, undelivered)
        if command == 'gw.hello':
            raise DoorRefusal('this connection already said hello')
        raise DoorRefusal(f'the doors listener serves no command {command!r}')

    # ==== Opening =====================================================================

    async def _open(self, engine: EngineRef, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``gw.open``: decide, build the backend, and record the handle.

        Args:
            engine: The connection's engine.
            arguments: ``{correlationId, door, scope, instance}``.

        Returns:
            ``{handle, dialect, inTransaction}``: the handle already open for
            this (engine, binding, door, scope, instance), any transaction on
            it rolled back first, or a new one; ``inTransaction``
            is false.

        Raises:
            DoorRefusal: An argument (an ``instance`` missing or not of its
                shape among them), the binding's or the instance's
                handle cap, the stop, or any step of the decision.
            DoorQueryFailure: The build waited its whole bound for one of the engine's door workers (busy).
        """
        # Step 1: the arguments, refused before anything is asked
        if self._stopped:
            raise DoorRefusal(STOPPING_REFUSAL)
        correlation_id = _correlation(arguments)
        door = arguments.get('door')
        if door not in DOORS:
            raise DoorRefusal(f'gw.open: door is one of {", ".join(DOORS)}')
        word = arguments.get('scope')
        if word is not None and not isinstance(word, str):
            raise DoorRefusal('gw.open: scope is a scope word')
        word = word or ''
        instance = arguments.get('instance')
        if not isinstance(instance, str) or not _INSTANCE.fullmatch(instance):
            raise DoorRefusal(INSTANCE_REFUSAL)
        # The key folds case as the scope grammar does (@Team is @team): one handle per scope, not per spelling;
        # and it names the door object, so two nodes' doors of one binding never share a handle
        key = (engine.engine_id, correlation_id, door, word.lower(), instance)

        # Step 2: one handle per (engine, binding, door, scope, instance): the one open is the answer,
        # in a fresh state (only this same door object reopens it, having lost its handle). One
        # that left the registry while its turn came is no answer: look again
        existing = self._keyed_handle(key)
        while existing is not None:
            reply = await self._fresh(existing)
            if reply is not None:
                return reply
            existing = self._keyed_handle(key)
        binding = (engine.engine_id, correlation_id)
        owner = (engine.engine_id, correlation_id, instance)
        self._check_handle_cap(binding, owner)

        # Step 3: the decision and the backend; the build waits for a worker at most the door's own default
        deadline = asyncio.get_running_loop().time() + _wait_seconds(door, '', {})
        control_id, target, backend = await self._admit(engine.engine_id, correlation_id, door, word, deadline)

        # Step 4: what changed while it opened: the stop, an open of the same key that finished first
        # (its handle is the answer), or opens of the binding's other keys that took it or the instance to a cap
        existing = self._keyed_handle(key)
        refusal = self._handle_cap_refusal(binding, owner)
        if self._stopped or existing is not None or refusal:
            await self._quietly(backend.close)
            if self._stopped:
                raise DoorRefusal(STOPPING_REFUSAL)
            if existing is not None:
                # Answered as Step 2 answers a handle already open
                return await self._open(engine, arguments)
            raise DoorRefusal(refusal)

        # Step 5: the handle, recorded under (engine, binding, door, scope, instance)
        handle = _Handle(
            id=secrets.token_hex(16),
            engine_id=engine.engine_id,
            correlation_id=correlation_id,
            door=door,
            scope=word,
            instance=instance,
            control_id=control_id,
            target=target,
            backend=backend,
            used=self._clock(),
            decided=self._clock(),
        )
        self._register(handle)
        return {'handle': handle.id, 'dialect': backend.dialect, 'inTransaction': False}

    async def _fresh(self, handle: _Handle) -> Optional[Dict[str, Any]]:
        """
        A handle already open answered to a ``gw.open`` of its key, its transaction rolled back first.

        The key names the door object (``instance``), and a door
        object opens its key again only when it lost its handle (a lost
        reply, a lost close), so a transaction still open on it is one the
        opener cannot see: it must not survive into the state the reply
        names. Another node's door of the same binding, door and scope has a
        key of its own, so its open never reaches here for this handle. The
        backend is closed, which rolls it back (the one place that does, as
        on every other close), and the handle's next operation reopens
        through the decision, as after an idle close.

        Args:
            handle: The handle registered under the key.

        Returns:
            ``{handle, dialect, inTransaction: False}``, or None when the
            handle left the registry while this waited for its running
            operation (the open then looks again).
        """
        async with handle.lock:
            if self._handles.get(handle.id) is not handle:
                return None
            backend = handle.backend
            if backend is not None and _in_transaction(backend):
                handle.backend = None
                self._drop_pages(handle)
                await self._quietly(backend.close)
            return {'handle': handle.id, 'dialect': handle.dialect, 'inTransaction': False}

    def _keyed_handle(self, key: Tuple[str, str, str, str, str]) -> Optional[_Handle]:
        """The handle open under (engine, binding, door, scope, instance), or None."""
        handle_id = self._keyed.get(key)
        return self._handles.get(handle_id) if handle_id is not None else None

    def _handle_cap_refusal(self, binding: Tuple[str, str], owner: Tuple[str, str, str]) -> str:
        """
        The sentence refusing a new handle of a binding or a door object at its cap, or ''.

        Args:
            binding: (engine, correlationId); '' is the engine's engine-level work, one binding.
            owner: (engine, correlationId, instance): the door object.

        Returns:
            HANDLES_REFUSAL or INSTANCE_HANDLES_REFUSAL with its limit, or '' when neither cap is reached.
        """
        if self._instance_handles.get(owner, 0) >= self._max_instance_handles:
            return INSTANCE_HANDLES_REFUSAL.format(limit=self._max_instance_handles)
        if self._binding_handles.get(binding, 0) >= self._max_handles:
            return HANDLES_REFUSAL.format(limit=self._max_handles)
        return ''

    def _check_handle_cap(self, binding: Tuple[str, str], owner: Tuple[str, str, str]) -> None:
        """
        Refuse a new handle of a binding, or of one of its door objects, at its cap.

        Args:
            binding: (engine, correlationId); '' is the engine's engine-level work, one binding.
            owner: (engine, correlationId, instance): the door object.

        Raises:
            DoorRefusal: The door object holds MAX_INSTANCE_HANDLES handles already, or the binding
                MAX_BINDING_HANDLES.
        """
        refusal = self._handle_cap_refusal(binding, owner)
        if refusal:
            raise DoorRefusal(refusal)

    def _register(self, handle: _Handle) -> None:
        """Record a handle: by its id, by its key, and in its binding's and its door object's counts."""
        self._handles[handle.id] = handle
        self._keyed[handle.key] = handle.id
        self._binding_handles[handle.binding] = self._binding_handles.get(handle.binding, 0) + 1
        self._instance_handles[handle.owner] = self._instance_handles.get(handle.owner, 0) + 1

    def _unregister(self, handle: _Handle) -> None:
        """Take a handle out of the registry, its key and its counts, and drop its unread pages; idempotent."""
        if self._handles.pop(handle.id, None) is None:
            return
        if self._keyed.get(handle.key) == handle.id:
            del self._keyed[handle.key]
        _count_down(self._binding_handles, handle.binding)
        _count_down(self._instance_handles, handle.owner)
        self._drop_pages(handle)

    async def _admit(
        self,
        engine_id: str,
        correlation_id: str,
        door: str,
        word: str,
        deadline: float,
        *,
        ending: str = '',
        handle: Optional[_Handle] = None,
    ) -> Tuple[str, Target, Backend]:
        """
        The decision on the server's loop, then the backend on the worker pool; refused if the binding or engine ended meanwhile.

        Args:
            engine_id: The engine.
            correlation_id: The binding.
            door: The door.
            word: The scope word.
            deadline: The loop time by which the build must have started on a worker.
            ending: The lane of the commit or rollback whose reopen this is (``_ending``), '' for none:
                it is built in that lane, never in the work line.
            handle: The handle it reopens, whose close takes the build out of the line.

        Returns:
            ``(control id, target, backend)``.

        Raises:
            DoorRefusal: A step refused, or the binding or engine ended, or the
                listener stopped, while the door opened.
            HandleGone: The handle closed while its reopen waited its turn.
            DoorQueryFailure: The build did not start on a worker by the deadline (busy).
        """
        # Step 1: the ends from here on are recorded, so this open can tell
        self._opening += 1
        started = self._epoch
        try:
            control_id, target = await self._decided(engine_id, correlation_id, door, word)
            # The backend counts its open transactions by the binding it works for, not by the target that the
            # whole org may share
            target = replace(target, holder=f'{engine_id}:{correlation_id}')
            backend = await self._build(engine_id, door, target, deadline, ending=ending, handle=handle)
            ended = (
                self._cut_engines.get(engine_id, 0) > started
                or self._cut_bindings.get((engine_id, correlation_id), 0) > started
            )
            retired = self._cut_targets.get(target.key, 0) > started
        finally:
            self._opening -= 1
            if not self._opening:
                self._cut_engines.clear()
                self._cut_bindings.clear()
                self._cut_targets.clear()

        # Step 2: an end that came while it opened closes it again, and so does the listener's
        # stop (whose own closes may have passed this handle by while it was built); a retirement
        # of its database that came meanwhile is refused as the retirement
        if ended or retired or self._stopped:
            await self._quietly(backend.close)
            if self._stopped:
                raise DoorRefusal(STOPPING_REFUSAL)
            if retired and not ended:
                raise TargetRetired(target.key, target.kind)
            raise DoorRefusal('this pipe ended while its door was opening')
        return control_id, target, backend

    async def _on_server(self, coro: Any) -> Any:
        """
        Run a coroutine on the server's main loop and wait for it here.

        Args:
            coro: The coroutine.

        Returns:
            Its result.
        """
        loop = self._server_loop
        if loop is None or loop is asyncio.get_running_loop():
            return await coro
        return await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(coro, loop))

    async def _decided(self, engine_id: str, correlation_id: str, door: str, word: str) -> Tuple[str, Target]:
        """
        :meth:`_decide` on the server's loop; a retired target ends every handle open on it first.

        Args:
            engine_id: The engine.
            correlation_id: The binding.
            door: The door.
            word: The scope word.

        Returns:
            ``(control id, target)``.

        Raises:
            DoorRefusal: :meth:`_decide`'s; the retired target's (:class:`TargetRetired`) after the end.
        """
        try:
            return await self._on_server(self._decide(engine_id, correlation_id, door, word))
        except TargetRetired as retired:
            self.end_target_now(retired.key)
            raise

    def _account_layer(self) -> Any:
        """The account layer: the one given, else the server's."""
        if self._account is not None:
            return self._account
        from ai.account import account

        return account

    def _target_resolver(self) -> TargetResolver:
        """The owner-to-target map: the one given, else the process's."""
        if self._resolver is not None:
            return self._resolver
        from . import targets

        return targets._resolver

    async def _decide(self, engine_id: str, correlation_id: str, door: str, word: str) -> Tuple[str, Target]:
        """
        The binding, the scope, the account's decision and the target: on the server's main loop.

        Args:
            engine_id: The engine the token proved.
            correlation_id: The binding.
            door: The door.
            word: The scope word.

        Returns:
            ``(control id, target)``.

        Raises:
            DoorRefusal: No such binding on this engine, engine-level work
                on an engine that does not drive itself, a request binding
                with no caller (C20), a scope refused, the caller's credential
                limits unreadable, the account's denial, or a target that
                cannot be had.
        """
        from ai.modules.task.door_scope import ScopeRefused, resolve_door_scope_live

        # Step 1: the binding, of the token's engine only. Engine-level work (no correlationId) is
        # a self-driven engine's only (a listener, a scan): on any other engine '' would reach the engine's
        # one control with no caller, past C20 and the credential limits
        task = self._engine_of(engine_id)
        if task is None:
            raise DoorRefusal('this engine has ended; its doors are closed')
        self_driven = bool(getattr(task, 'self_driven', False))
        if not correlation_id and not self_driven:
            raise DoorRefusal(NO_BINDING_REFUSAL.format(door=door))
        control = task.binding_control(correlation_id)
        caller = task.binding_caller(correlation_id)
        if control is None:
            raise DoorRefusal(
                f'the {door} door: this binding belongs to no control the server can name; '
                'the doors work inside a call through a control'
            )

        # Step 2: a request binding is served as its caller, never as anyone else (C20). The caller is the
        # binding's own (binding_caller, recorded at admission): a shared control (R48) names no one caller
        if correlation_id and not self_driven and caller is None:
            raise DoorRefusal(f'the {door} door: this request has no caller, so it reaches no database')

        # Step 3: the scope; a person's callerless run naming a team id reads the person's teams live. The byte
        # pool learns the edition here, from the account's own capabilities (the caps are the whole
        # pool on the single-tenant edition)
        account = self._account_layer()
        self._memory.single_tenant = _single_tenant(account)
        try:
            scope = await resolve_door_scope_live(control, caller, word, account=account)
        except ScopeRefused as refused:
            raise DoorRefusal(f'the {door} door, {word or "unscoped"}: {refused}') from None

        # Steps 4 and 5: the caller's credential limits (C21) and the account's decision on the target (interface
        # §3), denials and named-team allows audited (C23): the one implementation self.state and self.files share
        # (authorize.authorize_door); its refusal is a DoorRefusal in these same words
        await authorize_door(account, task, correlation_id, control, caller, scope, word, door)

        # Step 6: the physical target, which only now may be provisioned, with the byte pool's three parties: its
        # org (control/<id> where the scope names none), who the binding acts for, and the pipeline's owner (each
        # capped, never empty)
        resolved = await self._target_resolver().target_for(account, scope)
        resolved = replace(
            resolved,
            org_id=resolved.org_id or _control_party(control),
            person=door_person(control, caller),
            owner=door_owner(control),
        )
        return str(control.control_id or control.key), resolved

    async def _audit(self, account: Any, reason: str, target: Dict[str, Any], why: str) -> None:
        """
        One audit entry through the account's audit hook (a no-op on OSS), and a log line with no secret.

        Args:
            account: The account layer.
            reason: ``door_denied`` or ``door_named_team``.
            target: The target the account decided on.
            why: The decision's reason.
        """
        await audit_door(account, reason, target, why)

    async def _build(
        self,
        engine_id: str,
        door: str,
        target: Target,
        deadline: float,
        *,
        ending: str = '',
        handle: Optional[_Handle] = None,
    ) -> Backend:
        """
        A door's backend on a target, built on the doors' worker pool, as one of the engine's operations.

        A build whose wait is cancelled (the request's connection went, or
        the listener stops) still finishes on its thread; the backend it
        built is closed, since no handle will hold it.

        Args:
            engine_id: The engine the build counts against (MAX_ENGINE_OPERATIONS).
            door: The door.
            target: The target.
            deadline: The loop time by which it must have started on a worker.
            ending: The lane of a commit's or rollback's reopen (``_ending``), '' for none: built in that
                lane, never in the work line.
            handle: The handle it is built for, whose close takes the build out of the line.

        Returns:
            The backend.

        Raises:
            DoorConnectFailure: The target could not be reached or logged in
                to; its DSN is dropped from the cache, so the next open
                resolves it again.
            DoorRefusal: The backend refused the target (the graph door on SQLite).
            DoorQueryFailure: It did not start on a worker by the deadline (busy).
            Exception: Any other failure, answered as the server's own; it drops no DSN.
        """
        factory = self._backends.get(door) or _default_backend(door)
        try:
            backend = await self._work(
                engine_id, door, deadline, factory, target, orphan=self._discard, ending=ending, handle=handle
            )
        except DoorConnectFailure:
            self._target_resolver().forget(target.key)
            raise
        # The engine its operations count against, for a backend that shares a process-wide resource fairly
        # between engines (the database door's unwrapped-row slots): named here, never read from the target
        if hasattr(backend, 'engine_id'):
            backend.engine_id = engine_id
        return backend

    # ==== Operating ===================================================================

    def _owned(self, engine: EngineRef, arguments: Dict[str, Any]) -> _Handle:
        """
        The handle a request names, if it is this engine's and this binding's.

        Args:
            engine: The connection's engine.
            arguments: The request; ``handle`` and ``correlationId`` are read.

        Returns:
            The handle.

        Raises:
            HandleGone: No such open handle, or another engine's or binding's;
                one this request's own binding had closed with a transaction
                open names the rollback.
        """
        handle_id = arguments.get('handle')
        handle = self._handles.get(handle_id) if isinstance(handle_id, str) else None
        correlation_id = _correlation(arguments)
        if handle is None or handle.engine_id != engine.engine_id or handle.correlation_id != correlation_id:
            # A handle of this engine and binding closed with its transaction open says
            # so, once; any other is gone with no more said
            remembered = self._rolled_back.get(handle_id) if handle is None and isinstance(handle_id, str) else None
            if remembered is not None and remembered[:2] == (engine.engine_id, correlation_id):
                del self._rolled_back[handle_id]
                raise HandleGone(remembered[2])
            raise HandleGone(HANDLE_REFUSED)
        return handle

    def _remember(self, handle: _Handle, why: str) -> None:
        """
        Remember a handle closed with its transaction open, so its next request names the rollback.

        Args:
            handle: The handle, already out of the registry.
            why: How it was closed (``after 600 seconds with no operation``, ``when its pipe ended`` ...).
        """
        self._rolled_back[handle.id] = (
            handle.engine_id,
            handle.correlation_id,
            LOST_REFUSAL.format(door=handle.door, why=why),
        )
        while len(self._rolled_back) > _REMEMBERED:
            self._rolled_back.popitem(last=False)

    async def _operate(
        self,
        engine: EngineRef,
        door: str,
        op: str,
        arguments: Dict[str, Any],
        data: Optional[bytes],
        undelivered: Optional[List[Callable[[str], None]]] = None,
    ) -> Tuple[Dict[str, Any], Optional[bytes]]:
        """
        ``gw.<door>.<op>``: one operation on the handle's backend, in order with its others.

        Once the backend has returned, what the operation moved (a database
        cursor's fetch) is forfeited if its reply does not reach the node: a
        failure here before the reply is handed back, the watchdog's timeout,
        or (through ``undelivered``) a frame the listener could not write
        (:meth:`_forfeit`).

        Args:
            engine: The connection's engine.
            door: The door the command names.
            op: The operation.
            arguments: Its arguments, with ``handle`` and ``correlationId``.
            data: Its binary payload.
            undelivered: Where the answer leaves what forfeits it if its frame is not written; None in process.

        Returns:
            The reply body (its first page) and binary payload.

        Raises:
            DoorRefusal: The handle (HandleGone), the door, the binding's
                page cap (MAX_BINDING_PARKED_BYTES), or the backend's own
                refusal (the begin cap of C13 among them).
            DoorConnectFailure: The target could not be reached or logged in
                to: its DSN is dropped, and the handle's backend closed so its
                next operation reopens and resolves the DSN again; unless the
                failed connect was not the handle's own (``handle_intact``),
                when the handle and its transaction stay.
            DoorQueryFailure: The database's failure, or busy: the operation
                did not start on one of its engine's door workers within its
                own timeout (it never ran, and nothing about the handle's
                transaction changed). A rollback is never busy: it runs on
                the close pool at once. A commit never waits in
                the work line either; it waits only for one of its engine's
                commit slots, and is busy only when its whole timeout passed
                before one came: it never ran, and the transaction is still
                open (COMMIT_WAIT_TIMEOUT). ``timeout`` when the
                watchdog cancelled it past its deadline (OPERATION_TIMEOUT).
            HandleGone: Its handle closed while it waited, or under it while it ran (the close cancelled it).
        """
        # Step 1: the handle, and the door it was opened as
        handle = self._owned(engine, arguments)
        if handle.door != door:
            raise DoorRefusal(f'this handle is a {handle.door} door, not a {door} door')

        # Step 1a: a commit or rollback, on any door with a transaction, frees what it holds: it never waits
        # behind its engine's cap in the work line; a commit takes its lane's slot
        args = {k: v for k, v in arguments.items() if k not in ('handle', 'correlationId')}
        ending = _ending(door, op, args, handle.dialect)
        async with handle.lock:
            # Step 1b: how long it may wait for a worker, its reopen's build included: its own timeout,
            # from when its handle's turn came
            deadline = asyncio.get_running_loop().time() + _wait_seconds(door, op, args)

            # Step 2: still registered once its turn came: an end or an idle close
            # with a transaction open, while it waited, took the handle away
            if self._owned(engine, arguments) is not handle:
                raise HandleGone(HANDLE_REFUSED)

            # Step 2b: a new operation drops the last result's unread pages; it counts
            self._drop_pages(handle)
            handle.used = self._clock()
            self._operations[handle.control_id] = self._operations.get(handle.control_id, 0) + 1

            # Step 3: a handle closed idle with no transaction open reopens
            # transparently (one that had one open left the registry: sweep())
            if handle.backend is None:
                _, handle.target, handle.backend = await self._admit(
                    handle.engine_id,
                    handle.correlation_id,
                    handle.door,
                    handle.scope,
                    deadline,
                    ending=ending,
                    handle=handle,
                )
                handle.decided = self._clock()
                # A cursor whose reply was lost under the old backend is named lost to the new one too
                for lost in handle.forfeits:
                    _forfeit_on(handle.backend, *lost)
            # Step 3b: a busy handle on a scope the caller may lose is decided again every REDECIDE_SECONDS of
            # use, not only at a reopen after an idle close. A rollback reads and keeps
            # nothing, so it is never held up by the decision
            elif ending != LANE_ROLLBACK and handle.redecided and self._clock() - handle.decided >= REDECIDE_SECONDS:
                await self._redecide(handle)

            # Step 4: the operation on the doors' worker pool, once its turn comes (a rollback on the close
            # pool at once, a commit on the commit pool in its engine's share). Only a connect or login failure
            # drops the target's DSN, and closes the backend that failed, so the next operation reopens through
            # the decision and the DSN is resolved again; a failed connect that was not the handle's own (a
            # database cursor's) leaves the handle and its transaction as they are. Its one deadline is watched
            # from when it starts on a worker
            backend = handle.backend
            held = _in_transaction(backend)
            watchdog = _Watchdog(backend, _run_seconds(door, op, args, ending), self._watchdog_grace)
            try:
                body, payload = await self._work(
                    handle.engine_id,
                    door,
                    deadline,
                    backend.call,
                    op,
                    args,
                    data,
                    orphan=lambda result: self._orphaned(handle, op, args, result),
                    ending=ending,
                    handle=handle,
                    watchdog=watchdog,
                )
            except DoorConnectFailure as failure:
                if watchdog.fired:
                    raise await self._timed_out(handle, door, watchdog, ending, held) from None
                self._target_resolver().forget(handle.target.key)
                if not failure.handle_intact:
                    await self._unhook(handle, _WHY_UNREACHABLE)
                raise
            except HandleGone:
                raise
            except Exception:
                # A handle closed under its running operation (gw.close, an end, the stop) cancelled it: the
                # failure is the close's, and says so; one the watchdog cancelled is its timeout
                if self._handles.get(handle.id) is not handle:
                    raise HandleGone(HANDLE_REFUSED) from None
                if watchdog.fired:
                    # Answered as its timeout: a cursor it moved is named lost, so the handle's next backend tells
                    # its next fetch why
                    self._forfeit(handle, op, args, _LOST_TIMEOUT.format(seconds=watchdog.seconds))
                    raise await self._timed_out(handle, door, watchdog, ending, held) from None
                raise
            finally:
                handle.used = self._clock()

            try:
                # Step 4b: it returned after the watchdog fired: its connection, which the cancel may have reached,
                # is let go. With no transaction left open what it did stands and is answered; a transaction the
                # close rolled back takes the handle with it, and the answer says so
                if watchdog.fired:
                    failure = await self._timed_out(handle, door, watchdog, ending, held)
                    if self._handles.get(handle.id) is not handle:
                        raise failure

                # Step 5: rows over one page are answered page by page, the rest kept for gw.page
                reply = self._paged(handle, body)
                handle.paged_by = (op, args) if handle.pages is not None else None
            except BaseException as error:
                # Step 5b: the backend moved what this reply carries, and the node will not get it; its bytes go back
                # to the pool now, never when the reply happens to be collected (a refused _paged, a timeout
                # answered after the return, a cancel)
                self._forfeit(handle, op, args, _lost_after_return(error, watchdog))
                release_reply(body)
                raise

            # Step 6: a frame the listener then cannot write forfeits it too (_serve_one)
            if undelivered is not None:
                kept = handle.pages[1] if handle.pages is not None else None
                undelivered.append(functools.partial(self._lose_reply, handle, op, args, kept))
            return reply, payload

    def _orphaned(self, handle: _Handle, op: str, args: Dict[str, Any], result: Any) -> None:
        """
        An operation's result that came back after its wait was cancelled (the stop, a handle's close): never answered.

        What it moved is forfeited, and its reply's bytes go back to the
        pool now, its rows let go first (they waited for the reply
        to be collected).
        """
        self._forfeit(handle, op, args, _LOST_STOPPED)
        body = result[0] if isinstance(result, tuple) and result else None
        release_reply(body)

    def _paged(self, handle: _Handle, body: Any) -> Any:
        """
        A reply body whose ``rows`` fit one page, the rest kept on the handle under a cursor.

        Args:
            handle: The handle.
            body: The backend's whole reply body.

        Returns:
            The body itself, or its first page with ``cursor``.

        Raises:
            DoorRefusal: The pages to keep would take the handle's binding
                past MAX_BINDING_PARKED_BYTES of unread pages.
            DoorMemoryFailure: The doors' byte pool, or a cap of one of the
                target's parties, has no room for them (class ``memory``,
                no kind: :func:`parked_memory_refusal`).
        """
        # Step 1: only a body of rows over one page is split
        rows = body.get('rows') if isinstance(body, dict) else None
        if not isinstance(rows, list) or not rows:
            return body
        sizes = [_row_bytes(row) for row in rows]
        if sum(sizes) <= self._page_bytes:
            return body

        # Step 2: pages of at most page_bytes each (a single larger row is a page of its own), each with its bytes
        pages: Deque[Tuple[list, int]] = deque()
        page: list = []
        used = 0
        for row, size in zip(rows, sizes):
            if page and used + size > self._page_bytes:
                pages.append((page, used))
                page, used = [], 0
            page.append(row)
            used += size
        pages.append((page, used))

        # Step 3: the pages kept are the binding's, within its cap. A reply that is one row over a page
        # is its own only page: answered whole, with no cursor to a page that does not exist
        first, _ = pages.popleft()
        if not pages:
            return body
        parked = sum(size for _, size in pages)
        held = self._parked.get(handle.binding, 0)
        if held + parked > self._max_parked:
            raise DoorRefusal(PARKED_REFUSAL.format(door=handle.door, limit=self._max_parked))

        # Step 3b: while kept, their bytes are reserved in the doors' byte pool under the target's org, person and
        # owner: at once or not at all, since they are in memory already; they expire at PAGE_TTL.
        # A reply that counts its bytes already (its charge) moves them to the parked pages instead, under
        # the same parties: nothing is reserved twice, and nothing goes uncounted between the two
        org, person, owner = _parties(handle)
        charge = body.take_charge() if body.__class__ is Reply else None
        if charge is not None and charge.parties == (org, person, owner) and charge.size >= parked:
            charge.detach(parked)
        elif not self._memory.reserve_parked(org, parked, person=person, owner=owner):
            if charge is not None:
                charge.release()
            # A memory refusal (class memory) of no kind: the operation ran, and the words name what held its pages
            limit = self._memory.limit_of(org, parked, person=person, owner=owner)
            raise DoorMemoryFailure(None, parked_memory_refusal(handle.door, limit))

        # Step 4: the first page answered, the rest under a cursor, kept PAGE_TTL from now
        cursor = secrets.token_hex(16)
        handle.pages = (cursor, pages)
        handle.parked = parked
        handle.parked_at = self._clock()
        # Read again, not ``held``: a short pool's sweep inside reserve_parked may have dropped expired pages of this
        # binding meanwhile, and taken them off its count
        self._parked[handle.binding] = self._parked.get(handle.binding, 0) + parked
        first_page = {**body, 'rows': first, 'cursor': cursor}
        # The first page keeps what is left of the reply's charge until its frame is written
        return Reply.of(first_page, charge) if charge is not None else first_page

    def _drop_pages(self, handle: _Handle, why: Optional[str] = _LOST_PAGES) -> None:
        """
        Drop a handle's unread pages, and give their bytes back to its binding's count; idempotent.

        Pages dropped unread forfeit what their operation moved: a
        database cursor's fetch whose rest the node never read is closed, and
        its next fetch told ``why``.

        Args:
            handle: The handle.
            why: What dropped them, for that fetch's words; None forfeits nothing (the caller already did).
        """
        unread = handle.pages is not None and bool(handle.pages[1])
        paged_by, handle.paged_by = handle.paged_by, None
        self._unpark(handle, handle.parked)
        handle.pages = None
        if unread and paged_by is not None and why:
            self._forfeit(handle, paged_by[0], paged_by[1], why)

    def _forfeit(self, handle: _Handle, op: str, args: Dict[str, Any], why: str) -> None:
        """
        A reply its backend returned that the node will not get: what the operation moved is forfeited.

        The backend's ``forfeit`` (a database cursor's fetch: the cursor
        closes before the handle's next operation reads a row, and its next
        fetch is told ``why``) is told now, and the handle remembers it for
        any backend it reopens with. On the service's loop; never raises.

        Args:
            handle: The handle.
            op: The operation whose reply was lost.
            args: Its arguments, without ``handle`` and ``correlationId``.
            why: What stopped it (``_LOST_*``).
        """
        handle.forfeits.append((op, args, why))
        del handle.forfeits[:-_FORFEITS_KEPT]
        _forfeit_on(handle.backend, op, args, why)

    def _lose_reply(
        self, handle: _Handle, op: str, args: Dict[str, Any], kept: Optional[Deque[Tuple[list, int]]], why: str
    ) -> None:
        """
        A reply whose frame was not written: its operation's move forfeited, and the pages kept with it dropped.

        Args:
            handle: The handle.
            op: The operation the reply answered (for a page, the one whose rows it carried).
            args: Its arguments.
            kept: The pages that reply left for ``gw.page``, None for none: dropped if they are still the handle's.
            why: What stopped it (``_LOST_*``).
        """
        self._forfeit(handle, op, args, why)
        if kept is not None and handle.pages is not None and handle.pages[1] is kept:
            self._drop_pages(handle, None)

    def _unpark(self, handle: _Handle, size: int, *, keep: bool = False) -> Optional[Charge]:
        """
        Take bytes of a handle's unread pages off it and off its binding's count; out of the byte pool, or kept.

        Args:
            handle: The handle.
            size: The pages' bytes.
            keep: True for a page being answered: its bytes stay
                counted in the pool, under the same org, person and owner, as
                the charge returned, which its reply gives back once its frame
                is written (``_write``).

        Returns:
            With ``keep``, the page's charge (None for no bytes); otherwise None.
        """
        if size <= 0:
            return None
        org, person, owner = _parties(handle)
        moved = min(size, handle.parked)
        charge: Optional[Charge] = None
        if keep:
            charge = Charge(self._memory, org, person, owner, moved) if moved > 0 else None
        else:
            self._memory.release_parked(org, moved, person=person, owner=owner)
        handle.parked = max(0, handle.parked - size)
        left = self._parked.get(handle.binding, 0) - size
        if left > 0:
            self._parked[handle.binding] = left
        else:
            self._parked.pop(handle.binding, None)
        return charge

    async def _page(
        self,
        engine: EngineRef,
        arguments: Dict[str, Any],
        undelivered: Optional[List[Callable[[str], None]]] = None,
    ) -> Dict[str, Any]:
        """
        ``gw.page``: the next page of the handle's last result.

        A page lost (expired unread, or its frame not written) forfeits what
        its result's operation moved, as that operation's own reply would
        (a database cursor's fetch).

        Args:
            engine: The connection's engine.
            arguments: ``{correlationId, handle, cursor}``.
            undelivered: Where the answer leaves what forfeits it if its frame is not written; None in process.

        Returns:
            ``{rows, cursor?}``; no ``cursor`` on the last page.

        Raises:
            DoorRefusal: The handle, a cursor that is not its next page, or
                pages kept longer than PAGE_TTL.
        """
        handle = self._owned(engine, arguments)
        async with handle.lock:
            # Step 1: pages kept past PAGE_TTL are gone, however often they were read meanwhile
            pending = handle.pages
            if pending is not None and self._clock() - handle.parked_at > self._page_ttl:
                self._drop_pages(handle, _LOST_EXPIRED.format(ttl=int(self._page_ttl)))
                raise DoorRefusal(PAGE_EXPIRED.format(ttl=int(self._page_ttl)))
            # The handle's own cursor with nothing behind it (a reply that was whole): the end of the result, never
            # a refusal, so a reader following a cursor never fails on a page that does not exist
            if pending is not None and arguments.get('cursor') == pending[0] and not pending[1]:
                self._drop_pages(handle)
                return {'rows': []}
            if pending is None or arguments.get('cursor') != pending[0]:
                raise DoorRefusal(
                    "gw.page: this cursor is not the handle's next page; a result's pages are read in "
                    "order, before the handle's next operation"
                )

            # Step 2: the next page, off the handle's unread pages; its bytes stay counted in the byte pool until its
            # frame is written (a page can be one row of up to the reply cap), as a reply's charge. A frame
            # of it not written forfeits its result's operation, and drops the pages after it
            handle.used = self._clock()
            rows, size = pending[1].popleft()
            charge = self._unpark(handle, size, keep=True)
            if undelivered is not None and handle.paged_by is not None:
                op, args = handle.paged_by
                undelivered.append(functools.partial(self._lose_reply, handle, op, args, pending[1]))
            if not pending[1]:
                self._drop_pages(handle)
                return Reply.of({'rows': rows}, charge)
            cursor = secrets.token_hex(16)
            handle.pages = (cursor, pending[1])
            return Reply.of({'rows': rows, 'cursor': cursor}, charge)

    # ==== Closing =====================================================================

    async def _close(self, engine: EngineRef, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """
        ``gw.close``: close the handle, rolling back; a handle already closed answers the same.

        Args:
            engine: The connection's engine.
            arguments: ``{correlationId, handle}``.

        Returns:
            ``{}``.

        Raises:
            DoorRefusal: The handle is another engine's or binding's.
        """
        handle_id = arguments.get('handle')
        if not isinstance(handle_id, str) or handle_id not in self._handles:
            return {}
        handle = self._owned(engine, arguments)
        self._unregister(handle)
        await self._shut(handle)
        return {}

    async def _shut(self, handle: _Handle, why: str = '') -> None:
        """
        Close one handle's backend on the close pool, after the operation it is running, which it cancels.

        An operation of the handle still waiting its turn in the line is
        taken out of it (answered ``handle_gone``; it never runs), so the
        close never waits behind its engine's cap. One running is
        cancelled (the backend's ``cancel()``) and answered
        ``handle_gone``, so the close waits only for the cancel to land.

        Args:
            handle: The handle, already out of the registry.
            why: How it closed, for a node that had a transaction open on it;
                '' for the node's own close, which it knows of.
        """
        # Its operation still waiting its turn leaves the line, so the close never waits behind the cap;
        # one running is cancelled, so the close never waits on it for ever
        self._cut_line(handle)
        self._cancel_running(handle)
        async with handle.lock:
            backend, handle.backend = handle.backend, None
            self._drop_pages(handle)
            if backend is not None:
                if why and _in_transaction(backend):
                    self._remember(handle, why)
                await self._quietly(backend.close)

    async def _unhook(self, handle: _Handle, why: str) -> None:
        """
        Close a handle's backend from under it, rolling back; called with its lock held.

        One with no transaction open stays registered, and its next operation
        reopens through the decision. One whose transaction was open leaves
        the registry, and its next request is answered ``handle_gone`` naming
        the rollback.

        Args:
            handle: The handle.
            why: How it closed, for the node that had a transaction open on it.
        """
        backend, handle.backend = handle.backend, None
        self._drop_pages(handle)
        if backend is None:
            return
        if _in_transaction(backend):
            self._unregister(handle)
            self._remember(handle, why)
        await self._quietly(backend.close)

    async def _redecide(self, handle: _Handle) -> None:
        """
        Decide an open handle's scope again, as an open would; called with its lock held.

        The account decides on live facts (a removed member is refused), and
        the scope must still name the database the handle is connected to (a
        caller whose ``@team`` moved has this operation refused, and the next
        one reopens on the new team's database). A refusal closes the backend
        from under the handle, rolling
        back (:meth:`_unhook`), and is raised; the handle's next operation
        reopens through the decision, which refuses it the same way.

        Args:
            handle: The handle.

        Raises:
            DoorRefusal: The account refused the scope, the binding ended, or
                the scope names another database now.
        """
        held = handle.backend is not None and _in_transaction(handle.backend)
        # A transaction the close rolls back is said in the refusal itself, not only to the next request
        rolled = '; the transaction open on this handle was rolled back' if held else ''
        try:
            _, target = await self._decided(handle.engine_id, handle.correlation_id, handle.door, handle.scope)
        except DoorRefusal as refusal:
            # A retirement this decision met is said as its neighbours on the same database say it
            await self._unhook(handle, _WHY_RETIRED if isinstance(refusal, TargetRetired) else _WHY_REDECIDED)
            if not held:
                raise
            raise DoorRefusal(f'{refusal}{rolled}') from None
        if target.key != handle.target.key:
            await self._unhook(handle, _WHY_REDECIDED)
            raise DoorRefusal(
                f'the {handle.door} door, {handle.scope}: this scope names another database now, so this operation '
                f'did not run; the next one runs on that database{rolled}'
            )
        # A decision that came back yes can still have been overtaken: an end (its database retired, its binding or
        # engine ended) that ran while it awaited took the handle out of the registry, and its close is pending.
        # Nothing more runs on it, so a COMMIT cannot slip in before the close rolls the transaction back
        if self._handles.get(handle.id) is not handle:
            raise HandleGone(HANDLE_REFUSED)
        handle.decided = self._clock()

    async def _timed_out(
        self, handle: _Handle, door: str, watchdog: _Watchdog, ending: str, held: bool
    ) -> DoorQueryFailure:
        """
        The answer to an operation the watchdog cancelled past its deadline; called with its lock held.

        The backend the cancel reached is closed, rolling back (:meth:`_unhook`:
        a transaction that was open takes the handle out of the registry, and
        its next request names the rollback); the handle's next operation
        opens a new one.

        Args:
            handle: The handle.
            door: The door, for the words.
            watchdog: The operation's watchdog, which fired.
            ending: The operation's lane (``_ending``): a commit's outcome is not known.
            held: Whether a transaction was open when the operation started.

        Returns:
            The ``timeout`` failure to raise, in :data:`OPERATION_TIMEOUT`'s words.
        """
        why = f'after its operation ran past its {watchdog.seconds:g} s timeout'
        await self._unhook(handle, why)
        if ending == LANE_COMMIT:
            after = OPERATION_TIMEOUT_COMMIT
        elif held:
            after = OPERATION_TIMEOUT_ROLLED_BACK
        else:
            after = OPERATION_TIMEOUT_NO_TRANSACTION
        _log.warning('A %s door operation ran past its %g s timeout and was cancelled', door, watchdog.seconds)
        return DoorQueryFailure(
            KIND_TIMEOUT, OPERATION_TIMEOUT.format(door=door, seconds=watchdog.seconds, after=after)
        )

    def _shut_later(self, handles: List[_Handle], why: str) -> None:
        """
        Close handles already out of the registry, each as a task on the core's loop.

        Each stays in ``_closing`` until its close is done, so the listener's
        stop closes it itself if its turn has not come.

        Args:
            handles: The handles.
            why: How they closed.
        """
        for handle in handles:
            self._closing.add(handle)
            task = asyncio.ensure_future(self._shut(handle, why))
            self._tasks.add(task)
            self._shutters.add(task)

            def done(finished: asyncio.Task, handle: _Handle = handle) -> None:
                self._tasks.discard(finished)
                self._shutters.discard(finished)
                self._closing.discard(handle)

            task.add_done_callback(done)

    def _cut(self, engine_id: str, correlation_id: Optional[str] = None) -> None:
        """
        Record an end for the opens in flight, which refuse themselves when they finish.

        Args:
            engine_id: The engine.
            correlation_id: The binding, or None for the whole engine.
        """
        if not self._opening:
            return
        self._epoch += 1
        if correlation_id is None:
            self._cut_engines[engine_id] = self._epoch
        else:
            self._cut_bindings[(engine_id, correlation_id)] = self._epoch

    def end_binding_now(self, engine_id: str, correlation_id: str) -> None:
        """
        A binding ended: its handles close, rolling back; on the core's loop.

        ``''`` names the engine's engine-level handles, decided on the holds
        the engine had: they close when those holds change.

        Args:
            engine_id: The engine.
            correlation_id: The binding, or '' for the engine-level handles.
        """
        self._cut(engine_id, correlation_id)
        doomed = [h for h in self._handles.values() if h.engine_id == engine_id and h.correlation_id == correlation_id]
        for handle in doomed:
            self._unregister(handle)
        self._shut_later(doomed, 'when its pipe ended')

    def end_engine_now(self, engine_id: str) -> None:
        """
        An engine ended or its token was revoked: its handles close, rolling back, and its connections drop; on the core's loop.

        Args:
            engine_id: The engine.
        """
        # Step 1: the opens in flight, and every handle
        self._cut(engine_id)
        doomed = [h for h in self._handles.values() if h.engine_id == engine_id]
        for handle in doomed:
            self._unregister(handle)
        self._shut_later(doomed, 'when its engine ended')

        # Step 2: its connections, so nothing more is read from them
        for writer in list(self._connections.pop(engine_id, ())):
            writer.close()

    def end_target_now(self, target_key: str) -> None:
        """
        A database was retired (its team deleted, its user gone from the organization): every handle open on it closes, rolling back; on the core's loop.

        The provisioner's 409 is the one sign of it the server gets (an open,
        a reopen or a decision again on that database, :class:`TargetRetired`);
        a 409 refuses only the open that met it, so without this the handles
        already open on the database, of every engine and binding, would keep
        their connections and transactions until their own next decision or
        their idle close. Each leaves the registry: its backend's
        connection is closed, rolling back, and its next request is answered
        ``handle_gone``, naming the rollback when a transaction was open.

        Args:
            target_key: The retired target's key (:attr:`Target.key`).
        """
        # The opens in flight on it refuse themselves when they finish (_admit), as an engine's end does
        if self._opening:
            self._epoch += 1
            self._cut_targets[target_key] = self._epoch
        doomed = [h for h in self._handles.values() if h.target.key == target_key]
        for handle in doomed:
            self._unregister(handle)
        self._shut_later(doomed, _WHY_RETIRED)

    def forget_target(self, target_key: str) -> None:
        """
        Drop a target's cached DSN from this service's resolver; safe from any thread.

        The account retired the database: its next open asks the provisioner
        again and meets the retirement there, rather than reaching the
        retired database through a DSN still cached; and a provisioner answer
        for it still in flight is neither cached nor used
        (:meth:`TargetResolver.retire`). The resolver takes its own lock, so
        this needs no hop to the core's loop; the handles already open on the
        target end with :meth:`end_target_now`, on it, and so do the opens
        past the resolver that have not registered yet.

        Args:
            target_key: The retired target's key (:attr:`Target.key`).
        """
        self._target_resolver().retire(target_key)

    async def sweep(self) -> None:
        """
        Close every handle idle for longer than the bound (C14), rolling back, and drop pages kept past PAGE_TTL.

        One with no transaction open stays registered and reopens on its next
        operation. One whose transaction was open leaves the registry, and its
        next request is answered ``handle_gone`` naming the rollback. Unread
        pages kept longer than :data:`PAGE_TTL` go, however recently the
        handle was used.
        """
        self._loop = asyncio.get_running_loop()
        now = self._clock()
        # Step 1: pages past their time go, whatever the handle does
        self._drop_expired_pages()
        for handle in list(self._handles.values()):
            # Step 2: a handle in an operation is not idle; one already closed has nothing to close
            if handle.backend is None or handle.lock.locked() or now - handle.used < self._idle:
                continue
            async with handle.lock:
                if handle.id not in self._handles or handle.backend is None or self._clock() - handle.used < self._idle:
                    continue

                # Step 3: closed, rolling back; a transaction that was open takes the handle with it
                await self._unhook(handle, f'after {int(self._idle)} seconds with no operation')

    def _drop_expired_pages(self) -> int:
        """
        Drop every handle's pages kept longer than :data:`PAGE_TTL`, giving their bytes back (on the service's loop).

        Returns:
            The handles whose pages were dropped.
        """
        now = self._clock()
        dropped = 0
        for handle in list(self._handles.values()):
            if handle.pages is not None and now - handle.parked_at > self._page_ttl:
                self._drop_pages(handle, _LOST_EXPIRED.format(ttl=int(self._page_ttl)))
                dropped += 1
        return dropped

    def _drop_expired_now(self) -> None:
        """
        The byte pool is short (``DoorMemory.on_short``): drop expired pages now, not at the sweep's timer.

        Thread-safe. On the service's own loop the drop runs inline (a
        parked reservation about to be refused); from any other thread (a
        gate's waiter, on a worker of the gate's loop) it is scheduled on the
        service's loop and waited for at most :data:`SHORT_SWEEP_WAIT`
        seconds, so the pool's retry sees what it gave back. Before the
        service has run anything there is no loop, and nothing to drop.
        """
        loop = self._loop
        if loop is None or loop.is_closed():
            return
        try:
            running: Optional[asyncio.AbstractEventLoop] = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._drop_expired_pages()
            return
        done = threading.Event()

        def drop() -> None:
            try:
                self._drop_expired_pages()
            finally:
                done.set()

        try:
            loop.call_soon_threadsafe(drop)
        except RuntimeError:
            return
        done.wait(SHORT_SWEEP_WAIT)

    async def sweep_forever(self) -> None:
        """Run the idle sweep every :data:`SWEEP_SECONDS`; run it as a task on the core's loop."""
        while True:
            await asyncio.sleep(SWEEP_SECONDS)
            try:
                await self.sweep()
            except Exception as error:  # noqa: BLE001 - the next sweep runs
                _log.error('The doors idle sweep failed: %s', type(error).__name__)

    async def aclose(self) -> None:
        """
        Stop: every connection closed, every handle's backend closed (rolling back), and the pools let go.

        The requests in flight are cancelled. Every handle, whether still
        registered or already on its way out (a binding's end whose close
        waits its turn), has its backend closed once the operation it runs
        ends, or after :data:`SHUTDOWN_SECONDS` whatever it runs: so every
        rollback runs and every open-transaction slot is given back. The
        closes are waited for up to :data:`SHUTDOWN_SECONDS` more; one
        slower than that still runs to its end on the close pool.
        """
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self._shutdown_seconds

        # Step 1: no new request is served, and none opens a door
        self._stopped = True
        for writers in list(self._connections.values()):
            for writer in writers:
                writer.close()
        self._connections.clear()
        # Every operation still running is cancelled, so the requests and the backends are free well inside the
        # waits below
        for handle in list(self._handles.values()) + list(self._closing):
            self._cancel_running(handle)
        requests = [task for task in self._tasks if task not in self._shutters]
        for task in requests:
            task.cancel()
        if requests:
            await asyncio.wait(requests, timeout=max(0.0, deadline - loop.time()))

        # Step 2: every handle, registered or on its way out, and its backend, taken once its
        # operation ends or at the deadline
        handles = list(self._handles.values()) + [h for h in self._closing if h.id not in self._handles]
        for handle in list(self._handles.values()):
            self._unregister(handle)
        taken = await asyncio.gather(*(self._take_for_stop(handle, deadline) for handle in handles))

        # Step 3: every backend closed on the close pool, waited for a bounded time
        closing = [self._close_soon(backend.close) for backend in taken if backend is not None]
        waiters = [_watch(loop, future) for future in closing if future is not None]
        if waiters:
            await asyncio.wait(waiters, timeout=self._shutdown_seconds)

        # Step 4: the closes that waited their turn have nothing left to close
        for task in list(self._shutters):
            task.cancel()

        # Step 5: the pools take nothing new; what they hold still runs
        self._workers.shutdown(wait=False)
        self._committers.shutdown(wait=False)
        self._closers.shutdown(wait=False)

    async def _take_for_stop(self, handle: _Handle, deadline: float) -> Optional[Backend]:
        """
        A handle's backend for the stop: once its running operation ends, or at the deadline whatever it runs.

        Args:
            handle: The handle.
            deadline: The loop's time after which the backend is taken from under its operation.

        Returns:
            The backend, now no handle's, or None when it had none.
        """
        loop = asyncio.get_running_loop()
        acquired = False
        try:
            await asyncio.wait_for(handle.lock.acquire(), max(0.0, deadline - loop.time()))
            acquired = True
        except asyncio.TimeoutError:
            # Its operation still runs: the backend is closed under it
            pass
        try:
            backend, handle.backend = handle.backend, None
            self._drop_pages(handle)
            return backend
        finally:
            if acquired:
                handle.lock.release()

    # ==== The worker pools ============================================================

    async def _work(
        self,
        engine_id: str,
        door: str,
        deadline: float,
        fn: Callable[..., Any],
        *args: Any,
        orphan: Any = None,
        ending: str = '',
        handle: Optional[_Handle] = None,
        watchdog: Optional[_Watchdog] = None,
    ) -> Any:
        """
        Run one blocking door operation of an engine on the doors' own worker pool, once its turn comes.

        Its turn comes when a worker is free and its engine runs fewer than
        MAX_ENGINE_OPERATIONS, first come first served; it waits no longer
        than its deadline, and one whose deadline passes first never runs.
        Since nothing starts without a free worker, nothing waits in the
        pool's own queue, where no deadline would reach it.

        An ending operation (a commit, a rollback, or a reopen for one) frees
        what it holds, so it never takes a turn in the work line.
        A rollback runs on the close pool at once, counted against no
        engine's share, and is never answered busy. A commit runs on the
        commit pool, in the commit line: it starts when a commit
        worker is free and its engine runs fewer than MAX_ENGINE_COMMITS,
        and until then it WAITS, bounded only by its own timeout; one whose
        timeout passes first never runs and is answered busy
        (COMMIT_WAIT_TIMEOUT), which ends nothing.

        Args:
            engine_id: The engine the operation counts against (or :data:`PROBE_LANE`).
            door: The door, for the words of a wait that ran out.
            deadline: The loop time by which it must have started: its own timeout from its request.
            fn: The call.
            *args: Its arguments.
            orphan: Called with the call's result when the wait was cancelled
                and the call still returned one (a backend no handle will hold).
            ending: The operation's lane (``_ending``): :data:`LANE_ROLLBACK`
                on the close pool, :data:`LANE_COMMIT` in the commit line, ''
                in the work line.
            handle: The handle it works on, whose close takes it out of its line.
            watchdog: Its run's deadline, armed as it starts on a worker and disarmed as it returns.

        Returns:
            Its result.

        Raises:
            DoorQueryFailure: Its deadline passed before its turn came (KIND_BUSY); it was not run.
            HandleGone: Its handle closed while it waited its turn; it was not run.
        """
        loop = asyncio.get_running_loop()
        if ending == LANE_ROLLBACK:
            if watchdog is not None:
                watchdog.arm(loop)
            try:
                return await _wait_on(self._closers, fn, args, orphan)
            finally:
                if watchdog is not None:
                    watchdog.disarm()
        line, pool = (self._commit_line, self._committers) if ending == LANE_COMMIT else (self._line, self._workers)
        await self._turn(engine_id, door, deadline, handle, line)
        if watchdog is not None:
            watchdog.arm(loop)
        try:
            return await _wait_on(pool, fn, args, orphan)
        finally:
            if watchdog is not None:
                watchdog.disarm()
            self._release(engine_id, line)

    async def _turn(
        self,
        engine_id: str,
        door: str,
        deadline: float,
        handle: Optional[_Handle] = None,
        line: Optional[_Line] = None,
    ) -> None:
        """
        Wait for an operation's turn in a line, and take its worker and its engine's slot.

        Args:
            engine_id: The engine (or :data:`PROBE_LANE`).
            door: The door, for the words of a wait that ran out.
            deadline: The loop time after which it waits no more.
            handle: The handle it works on: its place in line is recorded on it while it waits, so the
                handle's close can take it out.
            line: The line: the work line when None, or the commit line.

        Raises:
            DoorQueryFailure: The deadline passed first (KIND_BUSY): it never ran, and nothing about
                the handle's transaction changed, so the node's door must not read it as ending one;
                a commit's words say the transaction is still open (COMMIT_WAIT_TIMEOUT).
            HandleGone: The handle closed while it waited.
        """
        # Step 1: into the line, which is served at once: with a free worker, its engine under its share
        # and none of its engine's ahead of it, its turn is now
        line = line or self._line
        loop = asyncio.get_running_loop()
        waiter = _Waiter(engine_id, loop.create_future(), line)
        line.waiting.append(waiter)
        self._grant(line)
        if waiter.turn.done():
            return

        # Step 2: in line, first come first served, until its turn, its deadline or its handle's close
        if handle is not None:
            handle.waiter = waiter
        try:
            await asyncio.wait({waiter.turn}, timeout=max(0.0, deadline - loop.time()))
        except asyncio.CancelledError:
            # A turn given as the wait was cancelled is passed on; otherwise it leaves the line
            if waiter.turn.done() and not waiter.turn.cancelled():
                self._release(engine_id, line)
            else:
                self._leave(waiter)
            raise
        finally:
            if handle is not None and handle.waiter is waiter:
                handle.waiter = None

        # Step 3: its turn came (the line is read on this loop, so no turn comes between this and the leaving)
        if waiter.turn.done() and not waiter.turn.cancelled():
            return
        self._leave(waiter)
        if waiter.cut:
            raise HandleGone(HANDLE_REFUSED)
        if line is self._commit_line:
            raise DoorQueryFailure(KIND_BUSY, COMMIT_WAIT_TIMEOUT.format(door=door, limit=line.share))
        raise DoorQueryFailure(KIND_BUSY, WAIT_TIMEOUT.format(door=door, limit=line.limit(engine_id)))

    @staticmethod
    def _cancel_running(handle: _Handle) -> None:
        """Cancel the operation a closing handle runs, if it runs one; on a thread of its own."""
        backend = handle.backend
        if backend is not None and handle.lock.locked():
            _cancel_detached(backend)

    def _cut_line(self, handle: _Handle) -> None:
        """Take a closing handle's operation out of its line, if one waits there: it is answered ``handle_gone``."""
        waiter = handle.waiter
        if waiter is not None and not waiter.turn.done():
            waiter.cut = True
            self._leave(waiter)

    def _may_start(self, engine_id: str) -> bool:
        """Whether a worker of the work line is free and the engine (or the probes' share, PROBE_LANE) runs fewer than its share."""
        return self._line.may_start(engine_id)

    @staticmethod
    def _leave(waiter: _Waiter) -> None:
        """Take a waiter out of its line, its turn never to come."""
        try:
            waiter.line.waiting.remove(waiter)
        except ValueError:
            pass
        waiter.turn.cancel()

    def _release(self, engine_id: str, line: Optional[_Line] = None) -> None:
        """An operation of an engine ended (or gave back a turn it never used): its worker goes to its line."""
        line = line or self._line
        line.running = max(0, line.running - 1)
        _count_down(line.busy, engine_id)
        self._grant(line)

    @staticmethod
    def _grant(line: _Line) -> None:
        """
        Give a line's free workers to its waiters, in order.

        Each waiter whose engine is under its share gets a worker while one is
        free, so a waiter of an engine at its share never holds up another
        engine's, and one engine's own operations keep their order.
        """
        if not line.waiting:
            return
        kept: Deque[_Waiter] = deque()
        while line.waiting:
            waiter = line.waiting.popleft()
            if waiter.turn.done():
                continue
            if line.may_start(waiter.engine_id):
                line.running += 1
                line.busy[waiter.engine_id] = line.busy.get(waiter.engine_id, 0) + 1
                waiter.turn.set_result(None)
            else:
                kept.append(waiter)
        line.waiting = kept

    async def _quietly(self, fn: Callable[[], Any]) -> None:
        """
        A backend's close on the close pool, waited for; a failure is logged by its type.

        Args:
            fn: The close.
        """
        try:
            await _wait_on(self._closers, _call_quietly, (fn,))
        except RuntimeError:
            # The close pool stopped with the listener: the close runs on a thread of its own
            _close_detached(fn)

    def _close_soon(self, fn: Callable[[], Any]) -> Optional['Future[None]']:
        """
        A backend's close on the close pool, not waited for.

        Args:
            fn: The close.

        Returns:
            The close's future, or None when the pool has stopped and it runs on a thread of its own.
        """
        try:
            return self._closers.submit(_call_quietly, fn)
        except RuntimeError:
            _close_detached(fn)
            return None

    def _discard(self, backend: Backend) -> None:
        """Close a backend no handle will hold (its open's wait was cancelled while it was built)."""
        self._close_soon(backend.close)


# ==== The target the account decides on ==========================================


def door_target(
    control: Any, caller: Any, scope: 'DoorScope', word: str, door: str, limits: Mapping[str, Any]
) -> Dict[str, Any]:
    """
    The target dict of interface §3, which ``authorize_door_target`` decides on.

    Args:
        control: The control that owns the binding.
        caller: The binding's caller, or None.
        scope: The resolved scope.
        word: The scope word the node named.
        door: The door.
        limits: The caller's credential limits (C21), ``{}`` with no caller.

    Returns:
        ``{org_id, kind, id, how, actor_user_id, door, control_id, rung,
        limits, owner_kind, owner_id}``, every key present. ``kind`` and
        ``id`` are the scope's owner (the database reached); ``owner_kind``
        (``user``, ``team`` or ``org``, '' when the control names none) and
        ``owner_id`` are the CONTROL's own owner, so the account's hook checks
        a ``deployment`` target against it with no lookup: kind ``team`` with
        ``id == owner_id`` on a team deployment, kind ``org`` with
        ``id == org_id`` on an org deployment (C3).
    """
    from ai.account.audience import parse_owner
    from ai.modules.task.door_scope import WORD_ME, WORD_NAMED, WORD_NONE, WORD_ORG, WORD_TEAM_ID, scope_word

    # Step 1: the owner the scope resolved to
    owner = parse_owner(scope.owner)
    kind, _ = scope_word(word)

    # Step 2: how the scope was reached: the caller's own, their default team,
    # the org, a named team (by name, or by id with a caller or on a person's own
    # callerless run, whose person acts), or the deployment's own target on a run
    # with no caller (a team deployment's own team id among it)
    owner_type = str(getattr(control, 'owner_type', '') or '')
    owner_kind = owner_type if owner_type in ('user', 'team', 'org') else ''
    if kind == WORD_ORG:
        how = 'org'
    elif kind == WORD_NAMED or (kind == WORD_TEAM_ID and (caller is not None or owner_type == 'user')):
        how = 'named_team'
    elif caller is None and owner_type in ('team', 'org'):
        how = 'deployment'
    elif kind in (WORD_NONE, WORD_ME):
        how = 'own'
    else:
        how = 'default_team'

    # Step 3: who acts: the caller, or the publisher of a callerless run of a person's
    if caller is not None:
        actor = str(getattr(caller, 'userId', '') or '')
    elif owner_type == 'user':
        actor = str(getattr(control, 'owner_id', '') or '')
    else:
        actor = ''

    return {
        'org_id': str(scope.org_id or ''),
        'kind': owner.kind,
        'id': owner.id,
        'how': how,
        'actor_user_id': actor,
        'door': door,
        'control_id': str(getattr(control, 'control_id', '') or getattr(control, 'key', '') or ''),
        'rung': f'@{getattr(control, "rung", "") or "spec"}',
        'limits': dict(limits),
        'owner_kind': owner_kind,
        'owner_id': str(getattr(control, 'owner_id', '') or '') if owner_kind else '',
    }


def door_person(control: Any, caller: Any) -> str:
    """
    Who a binding acts for, as the byte pool counts a person: a kinded id, never ''.

    - A binding with a caller: ``user/<caller.userId>`` (a scoped key or a
      delegated token is its own user).
    - A callerless run of a person's control (a schedule, a listener, a
      scan, a person's deployment): ``user/<control.owner_id>``.
    - A team's deployment: ``team/<tid>``; an org's: ``org/<oid>`` (it has
      no person; its own id stands for itself).
    - Anything else (a caller or a control that names no one):
      ``control/<control id>``, never shared with another control by accident.

    Args:
        control: The control that owns the binding.
        caller: The binding's caller, or None.

    Returns:
        The kinded id.
    """
    owner_type = str(getattr(control, 'owner_type', '') or '')
    owner_id = str(getattr(control, 'owner_id', '') or '')
    if caller is not None:
        user = str(getattr(caller, 'userId', '') or '')
        if user:
            return f'user/{user}'
    elif owner_id and owner_type in ('user', 'team', 'org'):
        return f'{owner_type}/{owner_id}'
    return _control_party(control)


def door_owner(control: Any) -> str:
    """
    The pipeline's owner, as the byte pool caps an owner: a kinded id, never ''.

    The control's own owner by its owner type: ``user/<owner_id>``,
    ``team/<tid>`` or ``org/<oid>``; a control that names none:
    ``control/<control id>``. Whoever calls it, one pipeline is one owner,
    so one node's code is bounded as one whatever orgs its callers act in.

    Args:
        control: The control that owns the binding.

    Returns:
        The kinded id.
    """
    owner_type = str(getattr(control, 'owner_type', '') or '')
    owner_id = str(getattr(control, 'owner_id', '') or '')
    if owner_id and owner_type in ('user', 'team', 'org'):
        return f'{owner_type}/{owner_id}'
    return _control_party(control)


def _control_party(control: Any) -> str:
    """A control's own party, ``control/<control id>``: what stands for an org, person or owner none names."""
    control_id = str(getattr(control, 'control_id', '') or getattr(control, 'key', '') or '')
    return f'control/{control_id or f"unnamed-{id(control):x}"}'


def _single_tenant(account: Any) -> bool:
    """Whether the account is the single-tenant edition: ``'oss'`` among its capabilities, never the environment."""
    try:
        return 'oss' in tuple(getattr(account, 'capabilities', ()) or ())
    except TypeError:
        return False


def _in_transaction(backend: Backend) -> bool:
    """Whether a backend has a transaction open; one that cannot say is taken as having one."""
    try:
        return bool(backend.in_transaction)
    except Exception:  # noqa: BLE001 - naming a rollback that did not happen is the safe error
        return True


def _ending(door: str, op: str, args: Mapping[str, Any], dialect: str) -> str:
    """
    The lane of an operation that ends a transaction, which never takes a turn in the work line.

    On every door that holds a transaction (:data:`TRANSACTION_DOORS`: the
    database and the vector door), its commit and rollback
    (:data:`ENDING_OPERATIONS`); on the database door also an ``execute`` of a
    bare COMMIT, END, ROLLBACK or ABORT, which the backend runs as its own
    commit or rollback (``statements.transaction_verb``). Only a short text is
    read for that (:data:`_BARE_VERB_CHARS`); one the scanner refuses is no
    bare verb, and the backend refuses it in its turn.

    Args:
        door: The door.
        op: The operation.
        args: Its arguments (``sql`` is read for an ``execute``).
        dialect: The handle's dialect.

    Returns:
        :data:`LANE_COMMIT` for a commit (the commit pool, within its
        engine's share), :data:`LANE_ROLLBACK` for a rollback (the close pool,
        at once), '' for any other operation (the work line).
    """
    if door not in TRANSACTION_DOORS:
        return ''
    if op in ENDING_OPERATIONS:
        return LANE_COMMIT if op == 'commit' else LANE_ROLLBACK
    sql = args.get('sql')
    if door != 'database' or op != 'execute' or not isinstance(sql, str) or len(sql) > _BARE_VERB_CHARS:
        return ''
    from ai.common.database.statements import parse_statement, transaction_verb

    try:
        verb = transaction_verb(parse_statement(sql, dialect))
    except ValueError:
        return ''
    if verb == 'commit':
        return LANE_COMMIT
    return LANE_ROLLBACK if verb == 'rollback' else ''


def _count_down(counts: Dict[Any, int], key: Any) -> None:
    """Take one off a count, dropping the key at zero."""
    left = counts.get(key, 0) - 1
    if left > 0:
        counts[key] = left
    else:
        counts.pop(key, None)


def _parties(handle: _Handle) -> Tuple[str, str, str]:
    """
    What a handle's unread pages are reserved under in the byte pool: its target's org, person, owner.

    Each the listener left empty (a target built with none) is the handle's control's own, ``control/<id>``, so
    parked pages are never counted under no party.
    """
    own = f'control/{handle.control_id}'
    target = handle.target
    return (target.org_id or own, target.person or own, target.owner or own)


def _correlation(arguments: Mapping[str, Any]) -> str:
    """The binding a request names: its ``correlationId``, '' for engine-level work."""
    value = arguments.get('correlationId')
    return value if isinstance(value, str) else ''


def _wait_seconds(door: str, op: str, args: Mapping[str, Any]) -> float:
    """
    How long an operation may wait for one of its engine's door workers: its own timeout.

    The request's ``timeout`` when it names a usable one, held to the
    door's ceiling (the backend refuses one past it); else the door's own
    default for the operation, as the backend would apply it; for a
    database operation with no statement timeout of its own (begin, a
    cursor's fetch and close) the door's ceiling. ``op`` '' is a
    ``gw.open``'s build: the door's general default. A rollback never waits
    for a worker; a commit waits at most this for one of its
    engine's commit slots: the door's ceiling, since a commit
    names no timeout of its own.

    Args:
        door: ``database``, ``vector`` or ``graph``.
        op: The operation, '' for the build of a ``gw.open``.
        args: The request's arguments.

    Returns:
        Seconds.
    """
    # Step 1: the door's defaults and ceiling, from the backends' own constants
    if door == 'database':
        from .database import DEFAULT_EXECUTE_TIMEOUT, DEFAULT_READ_TIMEOUT, EXPLAIN_TIMEOUT, SCHEMA_TIMEOUT

        ceiling = max(MAX_TIMEOUT, MAX_EXECUTE_TIMEOUT)
        defaults = {
            '': DEFAULT_READ_TIMEOUT,
            'execute': DEFAULT_EXECUTE_TIMEOUT,
            'read': DEFAULT_READ_TIMEOUT,
            'cursor_open': DEFAULT_READ_TIMEOUT,
            'explain': EXPLAIN_TIMEOUT,
            'schema': SCHEMA_TIMEOUT,
        }
        default = defaults.get(op, ceiling)
    elif door == 'graph':
        from .graph import DEFAULT_TIMEOUT, MAX_GRAPH_TIMEOUT

        default, ceiling = DEFAULT_TIMEOUT, MAX_GRAPH_TIMEOUT
    else:
        from .vector import MAX_VECTOR_TIMEOUT

        default = ceiling = MAX_VECTOR_TIMEOUT

    # Step 2: the request's own, when it is a positive number
    value = args.get('timeout')
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            seconds = float(value)
        except OverflowError:
            seconds = math.inf
        if seconds > 0 and not math.isnan(seconds):
            return min(seconds, ceiling)
    return float(default)


def _is_write(door: str, op: str, ending: str) -> bool:
    """
    Whether an operation is a WRITE (``backend.WRITE_DEADLINE``): a database ``execute`` that is no bare transaction verb.

    The rule is the path, never the text: every ``execute`` of the database
    door (the path that takes DML and DDL; the read-only path is read,
    explain, cursor and schema), but one the listener reads as a bare
    COMMIT, END, ROLLBACK or ABORT (``_ending``: the door's commit or
    rollback, with the commit's own deadline). A SELECT sent to execute is a
    write too: it can call a function that writes, and the door does not
    judge that from the text (R10 does not either).

    Args:
        door: The door.
        op: The operation.
        ending: Its lane (``_ending``).

    Returns:
        True for a write.
    """
    return door == 'database' and op == 'execute' and not ending


def _run_seconds(door: str, op: str, args: Mapping[str, Any], ending: str = '') -> Optional[float]:
    """
    An operation's one deadline once it runs, in seconds from its start: what its watchdog waits.

    Its own timeout, as :func:`_wait_seconds` reads it (a cursor fetch's,
    which names none, the door's ceiling), except a database ``schema``,
    whose reflection as a whole is bounded by ``SCHEMA_TOTAL_SECONDS`` (each
    catalog query by ``SCHEMA_TIMEOUT``), a write (:func:`_is_write`): none
    while ``WRITE_DEADLINE`` is None, its own
    timeout held to ``WRITE_DEADLINE`` when it names one, and a database
    commit (the commit lane: ``commit``, or an ``execute`` of a bare COMMIT
    or END): the commit's own bound, ``database.COMMIT_TIMEOUT``, read here,
    never copied. PostgreSQL turns statement_timeout off
    before it commits (``finish_xact_command`` calls
    ``disable_statement_timeout`` before ``CommitTransactionCommand``), so a
    deferred trigger running at COMMIT is bounded by nothing of its own: the
    watchdog cancels it at that bound plus its grace, then severs.

    Args:
        door: The door.
        op: The operation.
        args: The request's arguments.
        ending: Its lane (``_ending``).

    Returns:
        Seconds, or None for no deadline of the door's own (no watchdog).
    """
    if _is_write(door, op, ending):
        if WRITE_DEADLINE is None:
            return None
        from .database import DEFAULT_EXECUTE_TIMEOUT

        own = float(DEFAULT_EXECUTE_TIMEOUT)
        value = args.get('timeout')
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            try:
                seconds = float(value)
            except OverflowError:
                seconds = math.inf
            if seconds > 0 and not math.isnan(seconds):
                own = seconds
        return min(own, float(WRITE_DEADLINE))
    if door == 'database' and ending == LANE_COMMIT:
        from .database import COMMIT_TIMEOUT

        return float(COMMIT_TIMEOUT)
    if door == 'database' and op == 'schema':
        from .database import SCHEMA_TOTAL_SECONDS

        return float(SCHEMA_TOTAL_SECONDS)
    return _wait_seconds(door, op, args)


def _door_of(command: str) -> str:
    """The door a ``gw.<door>.<op>`` command names, or ''."""
    for prefix, door in _PREFIXES:
        if command.startswith(prefix) and len(command) > len(prefix):
            return door
    return ''


# ==== Blocking calls off the loop ================================================


async def _wait_on(
    executor: Executor, fn: Callable[..., Any], args: Sequence[Any], orphan: Optional[Callable[[Any], None]] = None
) -> Any:
    """
    Run a blocking call on one of the doors' pools and wait for it.

    A cancelled wait still waits for the call to return before it lets go,
    so a handle's lock is never released while its backend is in use on
    another thread, and an engine's count of running operations stays true.

    Args:
        executor: The pool: the doors' workers or their closers, never the loop's default one.
        fn: The call.
        args: Its arguments.
        orphan: Called with the call's result when the wait was cancelled and the call returned one.

    Returns:
        Its result.

    Raises:
        RuntimeError: The pool has stopped (the listener's stop).
    """
    future = asyncio.get_running_loop().run_in_executor(executor, fn, *args)
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        while not future.done():
            try:
                await asyncio.wait({future})
            except asyncio.CancelledError:
                continue
        if not future.cancelled() and future.exception() is None and orphan is not None:
            orphan(future.result())
        raise
    except BaseException:
        # The call's failure is held by its future, and this frame (in the failure's traceback) holds the future:
        # a cycle only the cycle collector frees. Let the future go, so the failure is freed when it is answered
        future = None  # noqa: F841 - the frame's last reference
        raise


def _call_quietly(fn: Callable[[], Any]) -> None:
    """A backend's close, on whichever thread runs it; a failure is logged by its type (close never raises by contract)."""
    try:
        fn()
    except Exception as error:  # noqa: BLE001 - logged by its type, never its text
        _log.warning('A door backend did not close cleanly: %s', type(error).__name__)


def _close_detached(fn: Callable[[], Any]) -> None:
    """A backend's close on a thread of its own: the close pool has stopped, and the rollback still runs."""
    threading.Thread(target=_call_quietly, args=(fn,), name=_CLOSE_THREADS, daemon=True).start()


def _cancel_detached(backend: Backend, *, running_only: bool = False) -> None:
    """
    A backend's ``cancel()`` on a thread of its own: it may block for its grace, and no pool waits.

    A backend with no ``cancel`` (one built before the interface had it)
    has nothing to call; a failure is logged by its type.

    Args:
        backend: The backend whose running operation is cancelled.
        running_only: The watchdog's cancel: the operation running now and
            nothing later (``cancel_running``, where the backend has one; the
            database door keeps a plain ``cancel`` for its next operation).
            A backend that numbers its operations (``running_seq``)
            is asked which runs now, here, on the loop; the thread then cuts
            that one only, never one that began after it ended,
            and nothing when none runs.
    """
    running = getattr(backend, 'cancel_running', None) if running_only else None
    cancel = running or getattr(backend, 'cancel', None)
    if cancel is None:
        return
    target: Callable[[], Any] = cancel
    seq_of = getattr(backend, 'running_seq', None) if running is not None else None
    if seq_of is not None:
        seq = seq_of()
        if seq is None:
            return
        target = functools.partial(cancel, seq)
    threading.Thread(target=_call_quietly, args=(target,), name=_CANCEL_THREADS, daemon=True).start()


def _forfeit_on(backend: Optional[Backend], op: str, args: Dict[str, Any], why: str) -> None:
    """
    Tell a backend that an operation's reply never reached the node: its ``forfeit``, where it has one.

    A backend with nothing a later operation follows has none, and nothing
    is called; a failure is logged by its type. Never raises.

    Args:
        backend: The handle's backend, None while it is closed (the handle tells the next one).
        op: The operation.
        args: Its arguments.
        why: What stopped its reply (``_LOST_*``).
    """
    forfeit = getattr(backend, 'forfeit', None) if backend is not None else None
    if forfeit is None:
        return
    try:
        forfeit(op, args, why)
    except Exception as error:  # noqa: BLE001 - logged by its type, never its text
        _log.warning('A door backend did not take a lost reply: %s', type(error).__name__)


def _lose(undelivered: List[Callable[[str], None]], why: str) -> None:
    """Forfeit each answer a frame that was not written carried; one that fails is logged by its type."""
    for lose in undelivered:
        try:
            lose(why)
        except Exception as error:  # noqa: BLE001 - logged by its type, never its text
            _log.warning('The doors listener could not forfeit a lost reply: %s', type(error).__name__)


def _lost_after_return(error: BaseException, watchdog: _Watchdog) -> str:
    """What stopped a reply between its backend's return and its answer: the ``_LOST_*`` words for ``error``."""
    if watchdog.fired:
        return _LOST_TIMEOUT.format(seconds=watchdog.seconds)
    if isinstance(error, asyncio.CancelledError):
        return _LOST_STOPPED
    if isinstance(error, (DoorRefusal, DoorMemoryFailure)):
        return _LOST_UNKEPT
    return _LOST_FAILED


def _watch(loop: asyncio.AbstractEventLoop, future: 'Future[None]') -> 'asyncio.Future[None]':
    """
    A loop future done when a pool's future is done; never cancels the pool's work, and quiet once the loop has closed.

    Args:
        loop: The loop to wait on.
        future: The pool's future.

    Returns:
        The loop's future.
    """
    waiter: 'asyncio.Future[None]' = loop.create_future()

    def settle() -> None:
        if not waiter.done():
            waiter.set_result(None)

    def done(_: Any) -> None:
        try:
            loop.call_soon_threadsafe(settle)
        except RuntimeError:
            # The loop has closed: nobody waits any more
            pass

    future.add_done_callback(done)
    return waiter


# ==== The server's calls =========================================================

#: The running service and the egress core's loop it lives on; set by the egress service.
_active: Optional[Tuple[DoorsService, asyncio.AbstractEventLoop]] = None
_active_lock = threading.Lock()


def install(service: Optional[DoorsService], loop: Optional[asyncio.AbstractEventLoop] = None) -> None:
    """
    Make a service the one :func:`end_binding` and :func:`end_engine` reach; None removes it.

    Args:
        service: The service, or None.
        loop: The egress core's loop it runs on (required with a service).
    """
    global _active
    with _active_lock:
        _active = (service, loop) if service is not None and loop is not None else None


def _post(name: str, *args: str) -> None:
    """
    Run one of the running service's end calls on its loop, from any thread, without waiting.

    Args:
        name: The method (``end_binding_now`` or ``end_engine_now``).
        *args: Its arguments.
    """
    with _active_lock:
        active = _active
    if active is None:
        return
    service, loop = active
    try:
        loop.call_soon_threadsafe(getattr(service, name), *args)
    except RuntimeError:
        # The core's loop has closed: the egress service stopped, and its handles with it
        pass


async def answer(
    engine: EngineRef, command: str, arguments: Dict[str, Any], data: Optional[bytes] = None
) -> Tuple[Dict[str, Any], Optional[bytes]]:
    """
    Answer one door request as the running listener would, with no socket and no hello.

    The in-process entry point (:meth:`DoorsService.answer`, which the
    listener answers every request through) of the service :func:`install`
    made current, run on its proxy loop from whichever loop awaits this.

    Args:
        engine: The engine the hello would have proven.
        command: The command.
        arguments: Its arguments.
        data: Its binary payload.

    Returns:
        The reply body exactly as the wire carries it (the success body, or
        ``{error: {class, kind?, message}}``) and its binary payload; never
        raises for a refusal or a failure.
    """
    # Step 1: no listener runs: every door is closed
    with _active_lock:
        active = _active
    if active is None:
        return _error(None, 'transport', 'this server runs no doors listener')['body'], None

    # Step 2: on the service's own loop
    service, loop = active
    if asyncio.get_running_loop() is loop:
        body, payload = await service.answer(engine, command, arguments, data)
    else:
        pending = asyncio.run_coroutine_threadsafe(service.answer(engine, command, arguments, data), loop)
        try:
            body, payload = await asyncio.wrap_future(pending)
        except asyncio.CancelledError:
            # The caller left: what the service still answers is handed back to no one, its bytes given back
            pending.add_done_callback(_hand_back_done)
            raise

    # Step 3: handed back is this path's write: the reply's bytes go back to the pool now, its rows the
    # caller's from here, never left counted until the caller's reply is collected
    _hand_back(body)
    return body, payload


def _hand_back(body: Any) -> None:
    """A reply handed to an in-process caller: its charge given back as a written frame's is, its rows left as they are."""
    charge = body.take_charge() if body.__class__ is Reply else None
    if charge is not None:
        charge.release()


def _hand_back_done(future: Any) -> None:
    """An in-process answer its caller left before it came: its body's charge given back, its rows let go."""
    if future.cancelled() or future.exception() is not None:
        return
    result = future.result()
    release_reply(result[0] if isinstance(result, tuple) and result else None)


def end_binding(engine_id: Any, correlation_id: str) -> None:
    """
    A binding ended (``TaskEngine.end_binding``): its handles close, rolling back.

    Posted to the core's loop and returns at once; safe from any thread,
    and a no-op with no doors listener running.

    Args:
        engine_id: The engine launch's id.
        correlation_id: The binding, or '' for the engine's engine-level
            handles (``TaskEngine.release``: the holds they were decided on
            changed).
    """
    _post('end_binding_now', str(engine_id), str(correlation_id or ''))


def end_engine(engine_id: Any) -> None:
    """
    An engine ended (its teardown, beside ``node_doors.release_engine``): its handles close and its connections drop.

    Posted to the core's loop and returns at once; safe from any thread,
    and a no-op with no doors listener running.

    Args:
        engine_id: The engine launch's id.
    """
    _post('end_engine_now', str(engine_id))


__all__ = [
    'COMMIT_WAIT_TIMEOUT',
    'DOORS_CLOSE_WORKERS',
    'DOORS_COMMIT_WORKERS',
    'DOORS_WORKERS',
    'ENDING_OPERATIONS',
    'HANDLES_REFUSAL',
    'HANDLE_REFUSED',
    'HELLO_TIMEOUT',
    'IDLE_SECONDS',
    'INSTANCE_HANDLES_REFUSAL',
    'INSTANCE_REFUSAL',
    'KIND_HANDLE_GONE',
    'LANE_COMMIT',
    'LANE_ROLLBACK',
    'LOST_REFUSAL',
    'MAX_BINDING_HANDLES',
    'MAX_BINDING_PARKED_BYTES',
    'MAX_ENGINE_COMMITS',
    'MAX_ENGINE_OPERATIONS',
    'MAX_INSTANCE_HANDLES',
    'MAX_IN_FLIGHT',
    'MAX_PROBE_OPERATIONS',
    'NO_BINDING_REFUSAL',
    'OPERATION_TIMEOUT',
    'OPERATION_TIMEOUT_COMMIT',
    'OPERATION_TIMEOUT_NO_TRANSACTION',
    'OPERATION_TIMEOUT_ROLLED_BACK',
    'PAGE_EXPIRED',
    'PAGE_TTL',
    'PARKED_MEMORY_REFUSAL',
    'SHORT_SWEEP_WAIT',
    'PARKED_REFUSAL',
    'PROBE_LANE',
    'SHUTDOWN_SECONDS',
    'STOPPING_REFUSAL',
    'SWEEP_SECONDS',
    'TRANSACTION_DOORS',
    'WAIT_TIMEOUT',
    'WATCHDOG_GRACE',
    'DoorsService',
    'HandleGone',
    'answer',
    'door_owner',
    'door_person',
    'door_target',
    'end_binding',
    'end_engine',
    'install',
    'parked_memory_refusal',
    'read_frame',
]
