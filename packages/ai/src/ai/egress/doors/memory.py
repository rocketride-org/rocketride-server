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
The doors' byte pool: what bounds the memory every door operation of the process holds at once.

One pool per process (:data:`MEMORY`), sized by ``RR_DOORS_MEMORY_BYTES``.
Two kinds of holder take bytes from it, each under three parties, each a
kinded id and never empty: the **org** of the target, the **person** acting
(one person acting in many orgs is one person), and the pipeline's
**owner** (the person, team or org that deployed or runs the control, so
one pipeline called from many orgs is one owner):

- a PostgreSQL gate (:mod:`.pg_gate`) reserves three times a DataRow's or
  a CopyData's length (and 16 bytes a column of a DataRow, libpq's own cost
  of one) when it sees the message's header, before a byte of it reaches
  libpq. A statement that sends no row (``pg_sleep``, a lock wait)
  reserves nothing. After each batch the door settles the reservation to
  what it actually holds (:meth:`DoorMemory.settle`: the reply bytes it
  keeps, a chunked row's parts in progress, its cursor's page); pass and
  NULLed rows are given back at the cycle's end
  (:meth:`DoorMemory.release_some`). The door releases the rest when its
  reply is built or refused (``Gate.release``), and a closed gate ends its
  holder (:meth:`DoorMemory.end`), which gives back everything it held and
  is never granted again;
- the listener's parked pages (``service.DoorsService._paged``) reserve
  their reply bytes under the same three parties while they wait to be
  read, at once or refused, and give them back when read, dropped or
  expired (``PAGE_TTL``).

The rules (all of them):

1. **Hard caps, always.** A reservation is granted only when the pool fits
   it AND each of its three parties stays within its cap:
   :attr:`DoorMemory.cap`, the pool x ``RR_DOORS_ORG_SHARE`` (512 MiB of
   2 GiB by default), at all times. No count of holders or waiters changes
   it, so nothing another party does shrinks anyone's cap. On the
   single-tenant edition (:attr:`DoorMemory.single_tenant`, the account's
   ``oss`` capability) the cap is the whole pool unless
   ``RR_DOORS_ORG_SHARE`` is set.
2. **Arrival order, within a party**. A reservation that
   does not fit waits in a queue served in arrival order. A waiter its own
   caps hold back is passed over (it waits for its own parties' bytes,
   never anyone else's). A waiter its caps allow that does not fit the pool
   keeps its place ahead of every later request sharing its org or its
   person, so its own party's small rows never overtake it; it never holds
   back a request that shares neither and fits, so one identity's large
   row never stalls another caller's rows. The pipeline's owner is no such
   party: a published pipeline is called from many orgs, and its
   owner's cap still bounds what it holds. Nor is a holder that holds bytes
   already ever held back: it is mid-statement, and finishing frees what it
   holds (held back, it and the waiter waited for each other to their
   ceilings). It still ends at the ceiling (rule 3). Keeping a large row from being
   overtaken by other parties' rows for good takes them holding all but
   less than it of the pool, which is 1 / share identities at their caps:
   the stated limit below, not a new one.
3. **One short ceiling, per operation.** The waits of one door operation
   end, all of them together, at ``RR_DOORS_POOL_WAIT`` seconds
   (:data:`DEFAULT_POOL_WAIT_SECONDS`) or the caller's deadline, the
   earlier, whatever the statement's own timeout. The operation (the
   door's call) owns one :class:`WaitBudget`, which counts the seconds it
   has waited in line, every wait of every holder of it together: its
   door gives it to each of its holders as it begins
   (:meth:`DoorMemory.begin`), a connection opened mid-operation too, and
   each wait is bounded by what is left of it: an operation whose FETCH
   reserves a row whole and then its parts, on any of its connections,
   waits at most the ceiling in all, never the ceiling each time. A waiter
   that already holds bytes (a holder's own next row) is held to the same
   ceiling, so no set of waiters holds each other past it. Past it the
   gate NULLs the row and flags the statement ``memory``. A timeout of an
   operation whose waits took at least half the time the statement had
   (:func:`waits_took_timeout`) is answered as a memory refusal
   naming the limit that held its wait (:attr:`WaitBudget.limit`): the
   wait used its time. A shorter wait leaves the statement's own timeout
   words: it was slow, not starved.
4. **Nothing is cancelled for memory.** A holder keeps what it holds until
   its own operation settles or releases it.
5. **Expired pages first**. When a reservation does not fit, the
   pool calls ``on_short`` (the listener's sweep of pages past
   ``PAGE_TTL``, thread-safe) at most once per
   :data:`SHORT_SWEEP_SECONDS`, outside its lock. Parked pages about to be
   refused run it inline and try once more. A gate's reservation runs it
   on the gate's own daemon threads (``reserve``'s ``executor``), never the
   loop's default executor, and never waits for it: it
   queues first, and the bytes the sweep gives back serve the queue in
   order, so the sweep's time counts against the same ceiling and a worker
   busy elsewhere (a stalled DNS lookup, SCRAM's PBKDF2) never stretches a
   wait. One such sweep is queued on the threads at a time.
6. **An ended holder**. :meth:`DoorMemory.end` marks
   the holder dead, takes its waiters out of the queue (woken), then gives
   back all it holds: nothing is ever granted to it again. A waiter whose
   loop has closed is taken out of the queue and never granted.
7. **The stated limit, told to the operator.** When a wait ends unserved
   at its bound while its own caps allowed it (the POOL was full, not its
   party), the pool logs one WARNING prefixed ``[doors][ops]`` naming the
   waiting org, the orgs holding most (by id, :data:`OPS_TOP_ORGS`) and
   the pool's size: at most one per org per :data:`OPS_ORG_SECONDS`, and
   at most :data:`OPS_PER_MINUTE` in all.
8. **The limit, told to the caller.** A refused reservation records on its
   holder which limit held it (:attr:`Holder.limit`): ``owner`` when the
   pipeline's owner would pass its cap, else ``org``, else ``person``,
   else ``pool`` (the pool was full, or a waiter of its own party the pool
   did not fit was ahead of it). A cap that is the whole pool names the
   pool. A request larger than the cap, or the pool, by itself is
   ``oversize`` (:data:`LIMIT_OVERSIZE`): refused at once, never
   waited for and never shrunk to fit, as it was (the grant then counted
   less than the process held); its words say the value is too large for
   one reply, never to try again. Parked pages ask
   :meth:`DoorMemory.limit_of`.
   The refusal's words name that limit (:func:`short_of`), never a number,
   another org or another person.
9. **A small request always gets in.** The listener charges each request
   frame to the pool while it holds it (``service``). A frame the pool, or
   its org's cap, cannot take is charged instead to a fixed reserve beside
   the pool, :data:`REQUEST_RESERVE_BYTES`, when the frame's whole charge
   there is at most :data:`REQUEST_RESERVE_FRAME_BYTES` (a cursor's fetch
   or close charges a few KiB), each org holding at most
   :data:`REQUEST_RESERVE_SHARE` of it (:meth:`DoorMemory.reserve_request`),
   and every engine with no org (a shared engine names none) sharing ONE
   such part. The reserve pays for READING a frame, not for running it:
   its charge is given back once the frame is decoded and classified.
   Only a request that frees memory or reads what is held is then run
   (``service.RESERVE_COMMANDS``: a cursor's fetch or close, a commit or
   rollback, a handle's close, a parked page); any other is answered as
   memory under its own seq, never run, the connection kept. So a node can
   still close a cursor, read its parked pages, or be told in words why
   its next rows cannot come while the pool is full; a fetch that then
   waits on the pool for its rows holds nothing of the reserve. A frame
   neither takes closes its connection. The reserve is held only while a
   frame is read (at most ``service.FRAME_READ_TIMEOUT``, one frame at a
   time per connection), so shutting every org out of it takes 1 /
   :data:`REQUEST_RESERVE_SHARE` parties (four) each keeping its part full
   of frames being read: the pool's sybil limit (below), stated for the
   reserve. Stated: a request run after a reserve read holds its decoded
   header (at most 64 KiB) outside both while it runs, at most
   ``service.MAX_IN_FLIGHT_PER_ENGINE`` (128) of them an engine.

The bound: one identity (org, person or owner) holds at most its cap, so
the rest of the pool (three quarters by default) stays for everyone else,
whatever it does and however long it holds. Denying the pool to others
takes 1 / share identities each at its cap (four by default), for as long
as their statements run; a write's statement has no ceiling of its own.
That is the sybil limit, the account layer's to stop, stated; the
operator sizes the pool for the identities that must work at once
(``RR_DOORS_MEMORY_BYTES`` = cap x that number). What the doors hold in
all is the pool, the 16 MiB request reserve beside it (rule 9), and the
two schema caches, the database door's at most
``database.SCHEMA_CACHE_BYTES`` (32 MiB) and the graph door's at most
``graph.SCHEMA_CACHE_BYTES`` (16 MiB): a cache every handle shares has no
operation to be charged to, so each has a fixed size of its own beside
the pool.

The numbers: one operation reserves at most
:data:`OPERATION_CEILING`, 384 MiB (a cursor's full 64 MiB page and the
64 MiB row past it, at json's 3.0); the pool's floor is four of them,
:data:`MIN_MEMORY_BYTES`, 1536 MiB. The default pool, 2 GiB, gives each
org (and each person, each owner) 512 MiB at the default share of 0.25:
one operation at its very largest and 128 MiB beside it, or, of the
commoner kinds, two 64 MiB text reads (2.0 a reply byte, 128 MiB each)
and a json one (192 MiB), or five results of 32 MiB of json (96 MiB
each). Four orgs at their caps fill the pool.

The settings are read once, at import, as ``RR_DOORS_MAX_TRANSACTIONS`` is
(``database.max_open_transactions``): unset or empty is the default, and a
value that is not a usable number in its range (:data:`MAX_MEMORY_BYTES`,
:data:`POOL_WAIT_RANGE_SECONDS`) stops the server at start
(``SystemExit``) with a sentence naming it and its range. A pool below
:data:`MIN_MEMORY_BYTES` is raised to it, and
a share whose cap is below one operation's largest reservation
(:data:`OPERATION_CEILING`) is raised to fit it, each with a warning
(:func:`fit_share`), so no large row is refused by the cap itself.

Thread-safe: the gates take and wait on the gate thread's loop, the door
settles and releases from its worker thread, and the listener parks pages
from the egress core's loop. A waiter is woken on its own loop.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import itertools
import logging
import math
import os
import threading
import time
from collections import deque
from typing import Any, Callable, Deque, Dict, List, Optional, Set, Tuple

from .backend import MAX_RESULT_BYTES
from .charge import CHARGE_JSON

_log = logging.getLogger(__name__)

# ==== Settings ===================================================================

#: The pool's size in bytes when ``RR_DOORS_MEMORY_BYTES`` names none (2 GiB). With the base pod limit (6 GiB,
#: rocketride-alb k8s/alb/deployment.yaml) it leaves room for the rest of the server.
DEFAULT_MEMORY_BYTES = 2 * 1024 * 1024 * 1024

#: One operation's largest reservation, from the code's own worst case: a door cursor's fetch holds a full
#: page (rows up to the 64 MiB reply cap) and the one row past it that did not fit (up to the cap itself), each row
#: at the largest per-byte factor a row is charged without a content top-up, json's CHARGE_JSON (3.0): 2 x 3.0 x
#: 64 MiB = 384 MiB. That is above the gate's own largest (RESERVE_FACTOR 3 x WIRE_FACTOR 1.5 x 64 MiB = 288 MiB).
#: A text row's escaping is charged on top of its 2.0, but per byte of its reply it never passes 2.0 (escaping only
#: lengthens the reply, which the cap bounds); a json row's growth is charged at 2.0 a byte of it, so per reply byte
#: it never passes 3.0 either. A read's, execute's and the door cursor's queries all come under the chunk guard, so
#: this holds on every path. Every party's cap is at least this (:func:`fit_share`), so no one operation
#: is refused by its cap.
OPERATION_CEILING = int(2 * CHARGE_JSON * MAX_RESULT_BYTES)

#: The smallest pool ``RR_DOORS_MEMORY_BYTES`` may set: four operations at their largest (1536 MiB). A smaller
#: value is raised to it, with a warning.
MIN_MEMORY_BYTES = 4 * OPERATION_CEILING

#: Bytes kept beside the pool for small request frames the pool cannot take (rule 9): what the doors hold is the
#: pool and this.
REQUEST_RESERVE_BYTES = 16 * 1024 * 1024

#: The largest charge one frame may take from that reserve.
REQUEST_RESERVE_FRAME_BYTES = 64 * 1024

#: The part of that reserve one org holds at most, so one org's frames never shut another's out of it.
REQUEST_RESERVE_SHARE = 0.25

#: Each party's cap, as a fraction of the pool, when ``RR_DOORS_ORG_SHARE`` names none (rule 1): 512 MiB of 2 GiB.
DEFAULT_ORG_SHARE = 0.25

#: The largest pool ``RR_DOORS_MEMORY_BYTES`` may set (1 TiB): far past any server's memory, and a bound on the
#: number, so an absurd value is refused in words at start rather than overflowing the cap's arithmetic.
MAX_MEMORY_BYTES = 1 << 40

#: Seconds every pool wait may take at most, when ``RR_DOORS_POOL_WAIT`` names none (rule 3).
DEFAULT_POOL_WAIT_SECONDS = 10.0

#: The seconds ``RR_DOORS_POOL_WAIT`` may name, both included: 0 would refuse every row that does not fit at once,
#: and rule 3 calls the ceiling short.
POOL_WAIT_RANGE_SECONDS = (0.5, 60.0)

#: The least seconds between two calls of the pool's ``on_short`` (the listener's sweep of expired pages): a
#: pool short for many requests at once sweeps once, not once per request.
SHORT_SWEEP_SECONDS = 1.0

#: The least seconds between two ``[doors][ops]`` messages for the same waiting org (rule 7).
OPS_ORG_SECONDS = 60.0

#: The most ``[doors][ops]`` messages in any 60 seconds, all orgs together (rule 7).
OPS_PER_MINUTE = 10

#: The orgs a ``[doors][ops]`` message names: those holding most, by bytes (rule 7).
OPS_TOP_ORGS = 3

# ==== The limit that held a refusal (rule 8) =====================================

#: The pool itself was full (or a waiter of the request's own party, which the pool did not fit, was ahead of it).
LIMIT_POOL = 'pool'
#: The pipeline's owner held its cap.
LIMIT_OWNER = 'owner'
#: The org held its cap.
LIMIT_ORG = 'org'
#: The person held their cap.
LIMIT_PERSON = 'person'
#: The request alone is larger than a party's cap, or the whole pool: refused at once, never waited for and
#: never shrunk to fit (a shrunk grant counted less than the process then held). Not "try again": the value is too
#: large for one reply, and is read in parts.
LIMIT_OVERSIZE = 'oversize'

#: Every limit a refusal may name.
LIMITS = (LIMIT_POOL, LIMIT_OWNER, LIMIT_ORG, LIMIT_PERSON, LIMIT_OVERSIZE)

#: What a memory refusal's sentence says held it, by limit: ``{door}`` is the door, ``{verb}`` ``is`` or ``was``.
#: Never a number, another org or another person: only the caller's own share, or the server's.
_HELD_BY = {
    LIMIT_POOL: 'The server {verb} short of memory for {door} door results',
    LIMIT_OWNER: "This pipeline's share of the server's memory for {door} door results {verb} in use",
    LIMIT_ORG: "Your organization's share of the server's memory for {door} door results {verb} in use",
    LIMIT_PERSON: "Your share of the server's memory for {door} door results {verb} in use",
    LIMIT_OVERSIZE: 'One value of this result is too large for the server to hold for {door} door results at once',
}


def short_of(limit: Optional[str], door: str, *, past: bool = False, capital: bool = True) -> str:
    """
    The head of a memory refusal's sentence: what held the door's results, in the words of the limit (rule 8).

    Each door ends it with what happened to its statement, cursor or
    pages (one table of tails a door).

    Args:
        limit: One of :data:`LIMITS`; None or any other is the pool's.
        door: The door, as its words name it (``database``, ``vector``, ``graph``).
        past: ``was`` for a wait that ended earlier in the operation; ``is`` for the state now.
        capital: Starts a sentence; False for words after a colon.

    Returns:
        A clause, with no full stop.
    """
    words = _HELD_BY.get(limit or LIMIT_POOL, _HELD_BY[LIMIT_POOL]).format(door=door, verb='was' if past else 'is')
    return words if capital else words[0].lower() + words[1:]


def gate_limit(gate: Any) -> str:
    """
    The limit that held a gate's latest refused reservation (``pg_gate.Gate.memory_limit``, rule 8).

    Args:
        gate: The gate; None, or a connection's stand-in with no such method, is the pool's.

    Returns:
        One of :data:`LIMITS`.
    """
    read = getattr(gate, 'memory_limit', None)
    try:
        limit = read() if callable(read) else None
    except Exception:  # noqa: BLE001 - the words of a refusal never fail it
        limit = None
    return limit if limit in LIMITS else LIMIT_POOL


def gate_waited(gate: Any) -> float:
    """
    The seconds a gate's running operation has waited in the pool's line (``pg_gate.Gate.pool_waited``, rule 3).

    Args:
        gate: The gate; None, or a connection's stand-in with no such method, never waited.

    Returns:
        Seconds, 0 or more.
    """
    read = getattr(gate, 'pool_waited', None)
    try:
        waited = read() if callable(read) else 0.0
    except Exception:  # noqa: BLE001 - the words of a timeout never fail it
        waited = 0.0
    return float(waited) if isinstance(waited, (int, float)) and waited > 0 else 0.0


def gate_wait_limit(gate: Any) -> str:
    """
    The limit that held a gate's running operation's latest wait in the pool's line (``pg_gate.Gate.wait_limit``, rule 8).

    Args:
        gate: The gate; None, or a stand-in with no such method, is the pool's.

    Returns:
        One of :data:`LIMITS`.
    """
    read = getattr(gate, 'wait_limit', None)
    try:
        limit = read() if callable(read) else None
    except Exception:  # noqa: BLE001 - the words of a timeout never fail it
        limit = None
    return limit if limit in LIMITS else LIMIT_POOL


def _text(environ: Any, name: str) -> str:
    """A setting's text, stripped; '' when it is unset or empty."""
    return str(environ.get(name, '') or '').strip()


def _number(environ: Any, name: str) -> Optional[float]:
    """
    A setting as a finite number, or None when it is unset, empty or not one.

    Args:
        environ: The environment it is read from.
        name: The variable.

    Returns:
        The number, or None.
    """
    try:
        value = float(_text(environ, name))
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def memory_bytes(environ: Any = os.environ) -> int:
    """
    The pool's size: ``RR_DOORS_MEMORY_BYTES``, else :data:`DEFAULT_MEMORY_BYTES`; never below :data:`MIN_MEMORY_BYTES`.

    Args:
        environ: The environment it is read from.

    Returns:
        A count of bytes: the default when the variable is unset or empty; the floor, with a warning, when it
        is a whole number below the floor.

    Raises:
        SystemExit: The value is not a whole number of bytes from 1 to :data:`MAX_MEMORY_BYTES` (``16GiB``,
            ``2e9``, ``0``): the server does not start, and the sentence names the variable and its range.
    """
    text = _text(environ, 'RR_DOORS_MEMORY_BYTES')
    if not text:
        return DEFAULT_MEMORY_BYTES
    value = int(text) if text.isascii() and text.isdigit() and len(text) <= 16 else 0
    if not 1 <= value <= MAX_MEMORY_BYTES:
        raise SystemExit(
            f'RR_DOORS_MEMORY_BYTES is {text[:40]!r}: it must be a whole number of bytes from 1 to '
            f'{MAX_MEMORY_BYTES} (the doors memory pool; written in digits only, so 16 GiB is 17179869184; '
            f'unset means {DEFAULT_MEMORY_BYTES}, and a value below {MIN_MEMORY_BYTES} is raised to it)'
        )
    if value < MIN_MEMORY_BYTES:
        _log.warning(
            'RR_DOORS_MEMORY_BYTES is below the doors memory pool floor; the pool is %s bytes '
            '(four operations at their largest)',
            MIN_MEMORY_BYTES,
        )
        return MIN_MEMORY_BYTES
    return value


def org_share(environ: Any = os.environ) -> float:
    """
    Each party's cap as a fraction of the pool: ``RR_DOORS_ORG_SHARE``, else :data:`DEFAULT_ORG_SHARE`.

    Args:
        environ: The environment it is read from.

    Returns:
        A fraction above 0 and at most 1; the default when the variable is unset or empty.

    Raises:
        SystemExit: The value is not a number above 0 and at most 1 (``1/32``, ``25``, ``0``): the server does
            not start, and the sentence names the variable and its range.
    """
    text = _text(environ, 'RR_DOORS_ORG_SHARE')
    if not text:
        return DEFAULT_ORG_SHARE
    value = _number(environ, 'RR_DOORS_ORG_SHARE')
    if value is None or not 0 < value <= 1:
        raise SystemExit(
            f'RR_DOORS_ORG_SHARE is {text[:40]!r}: it must be a decimal number above 0 and at most 1 (the share of '
            f'the doors memory pool each org, person and owner may hold, so 1/32 is 0.03125; unset means '
            f'{DEFAULT_ORG_SHARE:g})'
        )
    return value


def org_share_named(environ: Any = os.environ) -> bool:
    """
    Whether ``RR_DOORS_ORG_SHARE`` names a share: then it binds on the single-tenant edition too (rule 1).

    Args:
        environ: The environment it is read from.

    Returns:
        True when it is set (and usable: :func:`org_share` refuses any other value).

    Raises:
        SystemExit: The value is not usable (:func:`org_share`).
    """
    org_share(environ)
    return bool(_text(environ, 'RR_DOORS_ORG_SHARE'))


def pool_wait(environ: Any = os.environ) -> float:
    """
    Seconds every pool wait may take at most: ``RR_DOORS_POOL_WAIT``, else :data:`DEFAULT_POOL_WAIT_SECONDS`.

    Args:
        environ: The environment it is read from.

    Returns:
        Seconds within :data:`POOL_WAIT_RANGE_SECONDS`; the default when the variable is unset or empty.

    Raises:
        SystemExit: The value is not a number of seconds within :data:`POOL_WAIT_RANGE_SECONDS` (``0``,
            ``3600``, ``10s``): the server does not start, and the sentence names the variable and its range.
    """
    text = _text(environ, 'RR_DOORS_POOL_WAIT')
    if not text:
        return DEFAULT_POOL_WAIT_SECONDS
    low, high = POOL_WAIT_RANGE_SECONDS
    value = _number(environ, 'RR_DOORS_POOL_WAIT')
    if value is None or not low <= value <= high:
        raise SystemExit(
            f'RR_DOORS_POOL_WAIT is {text[:40]!r}: it must be a number of seconds from {low:g} to {high:g} (the '
            f'longest any doors memory wait may take; unset means {DEFAULT_POOL_WAIT_SECONDS:g})'
        )
    return value


def fit_share(capacity: int, share: float) -> float:
    """
    The share, raised so each party's cap holds one operation at its largest (:data:`OPERATION_CEILING`), with a warning.

    A pool x share below the ceiling would refuse every large row by the
    cap alone (its waits end at the ceiling, busy), however idle the pool:
    the share is raised to fit, and the warning names both knobs and the
    pool's floor.

    Args:
        capacity: The pool's size in bytes.
        share: The share read.

    Returns:
        The share, or the smallest that fits the ceiling (at most 1).
    """
    if int(capacity * share) >= OPERATION_CEILING:
        return share
    # The smallest share whose cap holds the ceiling: exactly a quarter at the floor (four operations), a float
    # step up only where the division rounds the cap below it
    fitted = OPERATION_CEILING / max(1, capacity)
    while int(capacity * fitted) < OPERATION_CEILING and fitted < 1.0:
        fitted = math.nextafter(fitted, 2.0)
    fitted = min(1.0, fitted)
    _log.warning(
        'RR_DOORS_ORG_SHARE x RR_DOORS_MEMORY_BYTES gives each party of the doors memory pool %s bytes, below one '
        "operation's largest reservation (%s bytes), so every large row would be refused: the share is raised to "
        '%.4f. Set RR_DOORS_ORG_SHARE or RR_DOORS_MEMORY_BYTES (never below %s bytes, MIN_MEMORY_BYTES) so that '
        'their product is at least that reservation',
        int(capacity * share),
        OPERATION_CEILING,
        fitted,
        MIN_MEMORY_BYTES,
    )
    return fitted


def waits_took_timeout(waited: float, seconds: float) -> bool:
    """
    Whether a statement's timeout is told as a memory refusal (rule 3): its pool waits took half its time.

    An operation that queued a moment and then ran a slow statement to its
    own timeout is a slow statement, told in its timeout's words (a memory
    refusal would invite a retry of a query that is simply slow). One whose
    waits in the pool's line took at least half the time the statement had
    lost it to the pool. Every door uses this one rule.

    Args:
        waited: The seconds the operation waited in the pool's line (:attr:`WaitBudget.waited`).
        seconds: The time the statement had (its timeout).

    Returns:
        True when the waits took at least half of ``seconds``.
    """
    return waited > 0 and waited >= max(0.0, float(seconds)) / 2


# ==== Holders and waiters ========================================================


class WaitBudget:
    """
    One door operation's waits in the pool's line, every holder's together (rule 3).

    The operation (a door's call) owns it and gives it to each of its
    holders as it begins (:meth:`DoorMemory.begin`): every connection's gate,
    one opened mid-operation too, draws on the same ``RR_DOORS_POOL_WAIT``
    seconds, never that many each. Its counts move under the pool's lock.
    The database, graph and vector doors use it alike.

    Attributes:
        waited: The seconds the operation has waited in line so far, every wait of every holder of it together.
        limit: The limit that held its latest wait (rule 8), granted or not; None when it has not waited.
    """

    __slots__ = ('waited', 'limit')

    def __init__(self) -> None:
        """Nothing waited."""
        self.waited = 0.0
        self.limit: Optional[str] = None

    def took_timeout(self, seconds: float) -> bool:
        """Whether a timeout of ``seconds`` is the pool's (:func:`waits_took_timeout`)."""
        return waits_took_timeout(self.waited, seconds)

    def __repr__(self) -> str:
        """What it waited."""
        return f'WaitBudget(waited={self.waited:.3f}, limit={self.limit!r})'


#: The numbers of holders given no party of their own (:class:`Holder`): each once.
_HOLDER_NUMBERS = itertools.count(1)


class Holder:
    """
    One holder of the pool's bytes: a gate's connection, under its three parties (rule 1).

    Attributes:
        party: The org it holds for.
        person: The person acting.
        owner: The pipeline's owner (the control's).
        held: The bytes it holds now.
        dead: Ended (:meth:`DoorMemory.end`): it holds nothing and is never granted again.
        limit: The limit that held its latest refused reservation (rule 8, one of :data:`LIMITS`); None until
            one is refused.
        budget: Its operation's waits (:class:`WaitBudget`), shared by every holder of the operation; its own
            until its door begins an operation with one (:meth:`DoorMemory.begin`).
        waited: The seconds its operation has waited in the pool's line so far, every wait of every holder of it
            together (rule 3): its budget's.
        wait_limit: The limit that held its operation's latest wait in line (rule 8), granted or not, which a
            timeout after the wait names; None when the operation has not waited: its budget's.
    """

    __slots__ = ('party', 'person', 'owner', 'held', 'dead', 'limit', 'budget')

    def __init__(self, party: str, *, person: str = '', owner: str = '') -> None:
        """
        A holder that holds nothing yet.

        Args:
            party: The org it holds for.
            person: The person acting.
            owner: The pipeline's owner.

        Each one empty is ``holder/<n>``, a number never given twice in the process (never ``id()``, which a
        later holder may reuse while bytes of an earlier one are still counted under it), so it never merges
        with another's.
        """
        own = f'holder/{next(_HOLDER_NUMBERS)}'
        self.party = party or own
        self.person = person or own
        self.owner = owner or own
        self.held = 0
        self.dead = False
        self.limit: Optional[str] = None
        self.budget = WaitBudget()

    @property
    def waited(self) -> float:
        """The seconds its operation has waited in line (its budget's)."""
        return self.budget.waited

    @waited.setter
    def waited(self, seconds: float) -> None:
        self.budget.waited = seconds

    @property
    def wait_limit(self) -> Optional[str]:
        """The limit that held its operation's latest wait (its budget's)."""
        return self.budget.limit

    @wait_limit.setter
    def wait_limit(self, limit: Optional[str]) -> None:
        self.budget.limit = limit

    def __repr__(self) -> str:
        """Its parties and bytes."""
        return f'Holder(party={self.party!r}, person={self.person!r}, owner={self.owner!r}, held={self.held})'


class _Waiter:
    """One reservation waiting its turn, woken on its own loop."""

    __slots__ = ('holder', 'size', 'future', 'loop', 'since', 'granted')

    def __init__(
        self, holder: Holder, size: int, future: 'asyncio.Future[None]', loop: asyncio.AbstractEventLoop, since: float
    ) -> None:
        self.holder = holder
        self.size = size
        self.future = future
        self.loop = loop
        self.since = since
        self.granted = False


def _wake(future: 'asyncio.Future[None]') -> None:
    """Wake a waiter (on its own loop)."""
    if not future.done():
        future.set_result(None)


def _wake_soon(waiter: _Waiter) -> bool:
    """Wake a waiter from any thread; False when its loop has closed (nothing waits on it any more)."""
    try:
        waiter.loop.call_soon_threadsafe(_wake, waiter.future)
    except RuntimeError:
        return False
    return True


def _run_short(callback: Callable[[], None]) -> None:
    """Run the pool's ``on_short``; a failure is logged by its type and the reservation goes on."""
    try:
        callback()
    except Exception as error:  # noqa: BLE001 - a sweep that fails never fails a reservation
        _log.warning('The doors memory pool could not sweep expired pages: %s', type(error).__name__)


# ==== The pool ===================================================================


class DoorMemory:
    """
    The process-wide byte pool (see the module's docstring for its rules).

    Args:
        capacity: Its size in bytes.
        share: Each party's cap, as a fraction of it (rule 1).
        pool_wait: Seconds every wait may take at most (rule 3).
        single_tenant: The single-tenant edition: the cap is the whole pool unless ``share_named`` (rule 1).
        share_named: ``RR_DOORS_ORG_SHARE`` was set, so the share binds on the single-tenant edition too.
        clock: The monotonic clock waits are read on.
    """

    def __init__(
        self,
        capacity: int = DEFAULT_MEMORY_BYTES,
        share: float = DEFAULT_ORG_SHARE,
        *,
        pool_wait: float = DEFAULT_POOL_WAIT_SECONDS,
        single_tenant: bool = False,
        share_named: bool = False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Build an empty pool."""
        self.capacity = max(1, int(capacity))
        self.share = share
        self.pool_wait = max(0.0, float(pool_wait))
        #: The single-tenant edition (OSS): set by the doors listener from the account's ``capabilities``
        #: (``'oss'``) when it decides a target, never from the environment (rule 1).
        self.single_tenant = single_tenant
        self.share_named = share_named
        self.clock = clock
        self._lock = threading.Lock()
        self._used = 0
        # What each org, person and owner holds; one holding nothing has no entry
        self._orgs: Dict[str, int] = {}
        self._persons: Dict[str, int] = {}
        self._owners: Dict[str, int] = {}
        self._queue: List[_Waiter] = []
        #: Called, outside the lock and at most once per SHORT_SWEEP_SECONDS, when a reservation does not fit:
        #: the doors listener's thread-safe sweep of expired pages, so a page past PAGE_TTL never costs
        #: a refusal while it waits for the sweep's 30 s timer. It may block briefly (a gate runs it on its own
        #: daemon threads, never on the loop); a failure is logged and the reservation goes on.
        self.on_short: Optional[Callable[[], None]] = None
        self._short_at = -math.inf
        # A sweep queued on a gate's threads and not yet run (rule 5): one at a time, so threads busy elsewhere
        # never collect one a second
        self._sweep_queued = False
        # The [doors][ops] messages' rate (rule 7): when each org's last went out, and every one of the last minute
        self._ops_org: Dict[str, float] = {}
        self._ops_times: Deque[float] = deque()
        # The request reserve beside the pool (rule 9): what it holds in all and per org
        self._reserve_used = 0
        self._reserve_orgs: Dict[str, int] = {}

    @classmethod
    def from_environ(cls, environ: Any = os.environ) -> 'DoorMemory':
        """
        The pool as the environment sizes it (``RR_DOORS_MEMORY_BYTES``, ``RR_DOORS_ORG_SHARE``, ``RR_DOORS_POOL_WAIT``).

        The share is raised to fit one operation at its largest (:func:`fit_share`).

        Args:
            environ: The environment it is read from.

        Returns:
            The pool.
        """
        capacity = memory_bytes(environ)
        return cls(
            capacity,
            fit_share(capacity, org_share(environ)),
            pool_wait=pool_wait(environ),
            share_named=org_share_named(environ),
        )

    # ---- Reading it -----------------------------------------------------------

    @property
    def cap(self) -> int:
        """Each party's cap in bytes (rule 1): the pool x the share; the whole pool on the single-tenant edition."""
        if self.single_tenant and not self.share_named:
            return self.capacity
        return max(1, min(self.capacity, int(self.capacity * self.share)))

    @property
    def used(self) -> int:
        """The bytes held now, by every holder and every parked page."""
        return self._used

    def held(self, party: Optional[str] = None, *, person: Optional[str] = None, owner: Optional[str] = None) -> int:
        """
        The bytes held now: one org's, one person's, one owner's, or everyone's.

        Args:
            party: The org, or None.
            person: The person, or None; read when no org is named.
            owner: The owner, or None; read when no org or person is named.

        Returns:
            Bytes.
        """
        with self._lock:
            if party is not None:
                return self._orgs.get(party, 0)
            if person is not None:
                return self._persons.get(person, 0)
            if owner is not None:
                return self._owners.get(owner, 0)
            return self._used

    def waiting(self) -> int:
        """The reservations waiting now."""
        with self._lock:
            return len(self._queue)

    def arm_ceiling(self, holder: Holder) -> int:
        """
        The largest wire budget one statement of this holder may be armed with: what keeps one operation under its cap.

        Each forwarded message reserves three times its wire bytes, so a
        budget of ``(cap - held) / 3`` keeps the operation's reservation of
        its rows within the cap. Every cap is at least
        :data:`OPERATION_CEILING` (:func:`fit_share`), so with nothing held
        this clamps no budget of 1.5 x the reply cap.

        Args:
            holder: The gate's holder: what this operation holds already.

        Returns:
            Bytes, 0 or more.
        """
        return max(0, self.cap - holder.held) // 3

    # ---- A gate's reservations ------------------------------------------------

    def begin(self, holder: Holder, budget: Optional[WaitBudget] = None) -> None:
        """
        A door operation starts on this holder: its waits draw on the operation's budget from here (rule 3).

        From here every wait of the operation, at the door and at every
        gate of it, draws on one budget of :attr:`pool_wait` seconds
        (:meth:`wait_left`): ``budget``, the operation's own, given to each of
        its holders, one that joins mid-operation too. None: a new budget of
        the holder's own (what earlier operations waited is forgotten).

        Args:
            holder: The holder (a gate's).
            budget: The operation's budget (:class:`WaitBudget`), or None.
        """
        with self._lock:
            holder.budget = budget if budget is not None else WaitBudget()

    def wait_left(self, holder: Holder) -> float:
        """
        The seconds the holder's operation may still wait in the pool's line (rule 3): the ceiling less what it waited.

        Args:
            holder: The holder.

        Returns:
            Seconds, 0 or more.
        """
        return max(0.0, self.pool_wait - holder.waited)

    def try_reserve(self, holder: Holder, size: int, *, note: bool = True) -> bool:
        """
        Reserve at once when the bytes fit the pool and the holder's caps and no waiter of its parties is ahead (rules 1, 2).

        Never waits.

        Args:
            holder: The holder.
            size: Bytes.
            note: Whether a refusal records on the holder which limit held it. False for an ask whose refusal
                no caller sees (a larger step tried at once before a smaller one is waited for), so a later
                refusal never names a limit that held only that ask.

        Returns:
            True when reserved; never for an ended holder, nor for a request larger than the cap or the pool
            (:data:`LIMIT_OVERSIZE`). A refusal with ``note`` records on the holder which limit held it
            (:attr:`Holder.limit`, rule 8).
        """
        size = max(0, int(size))
        if self._oversize(holder, size) if note else size > min(self.cap, self.capacity):
            return False
        with self._lock:
            if not self._may_take(holder, size):
                if note and not holder.dead:
                    holder.limit = self._limit(self._cap_held(holder.party, holder.person, holder.owner, size), size)
                return False
            self._grant(holder, size)
            return True

    async def reserve(
        self, holder: Holder, size: int, deadline: float, *, executor: Optional[concurrent.futures.Executor] = None
    ) -> bool:
        """
        Reserve, waiting in arrival order until the bytes fit, or the wait's bound passes (rule 3).

        The bound is the earlier of ``deadline`` and what is left of the
        operation's :attr:`pool_wait` seconds (:meth:`wait_left`: every wait
        since its door began it counts, rule 3), and nothing else is waited
        for; the time this one waits is added to the holder's
        (:attr:`Holder.waited`), and the limit that held it is kept
        (:attr:`Holder.wait_limit`). A short pool's sweep runs on
        ``executor`` while this waits in line (rule 5). A
        request larger than the cap, or the pool, is refused at once
        (:data:`LIMIT_OVERSIZE`): no wait could ever serve it, and a
        grant shrunk to fit would count less than the process then holds.

        Args:
            holder: The holder.
            size: Bytes.
            deadline: The caller's own deadline, on the pool's clock.
            executor: Where ``on_short`` runs (the gate's own daemon threads, rule 5), never waited for; None
                runs it inline before the wait (a caller with no loop to keep free: a test's).

        Returns:
            True when reserved; False when the bound passed first, or the holder ended (:meth:`end`) before
            or while it waited (nothing is held for it). A wait that ends unserved records on the holder which
            limit held it (:attr:`Holder.limit`, rule 8).
        """
        size = max(0, int(size))
        if self._oversize(holder, size):
            return False
        loop = asyncio.get_running_loop()
        started = self.clock()
        bound = min(deadline, started + self.wait_left(holder))

        # Step 1: never for an ended holder; at once when it fits and nothing is ahead of it
        with self._lock:
            if holder.dead:
                return False
            if self._may_take(holder, size):
                self._grant(holder, size)
                return True
            short = self._short_due()

        # Step 2: short, with no executor (a test's caller): expired pages go first, inline, then one more try (the
        # sweep's time is the operation's wait, rule 3)
        if short is not None and executor is None:
            _run_short(short)
            short = None
            with self._lock:
                if holder.dead:
                    return False
                if self._may_take(holder, size):
                    self._grant(holder, size)
                    self._count_wait(holder, started)
                    return True

        # Step 3: in line; the limit that holds it now is kept for a timeout after the wait (rule 8)
        with self._lock:
            if holder.dead:
                return False
            if self._may_take(holder, size):
                self._grant(holder, size)
                self._count_wait(holder, started)
                return True
            waiter = _Waiter(holder, size, loop.create_future(), loop, self.clock())
            holder.wait_limit = self._limit(self._cap_held(holder.party, holder.person, holder.owner, size), size)
            self._queue.append(waiter)
            self._serve()

        # Step 3b: short, with the gate's threads: the sweep runs there while this waits in line, never waited for
        # (those threads also resolve hosts and derive SCRAM keys, so a free one may be long in
        # coming); what it gives back serves the queue in order, and the wait below is the only one, to the bound
        if short is not None and executor is not None:
            self._sweep_on(executor, short)

        # Step 4: wait until served, ended, or the bound
        ops: Optional[Tuple[Any, ...]] = None
        try:
            while not waiter.granted and not holder.dead:
                left = bound - self.clock()
                if left <= 0:
                    break
                await asyncio.wait({waiter.future}, timeout=left)
        finally:
            # Step 5: out of the queue however it ends; one left unserved records the limit that held it (rule 8),
            # and one the POOL left unserved at its bound (its own caps allowed it) is told to the operator (rule
            # 7); what it leaves may let the next one in
            with self._lock:
                self._count_wait(holder, started)
                queued = waiter in self._queue
                if queued:
                    self._queue.remove(waiter)
                if not waiter.granted and not holder.dead:
                    capped = self._cap_held(holder.party, holder.person, holder.owner, size)
                    holder.limit = holder.wait_limit = self._limit(capped, size)
                    now = self.clock()
                    if queued and now >= bound and capped is None:
                        ops = self._ops_note(holder, size, now - waiter.since, now)
                if queued:
                    self._serve()
                granted = waiter.granted and not holder.dead
        if ops is not None:
            _log.warning(
                '[doors][ops] the doors memory pool is full: a request of org %s for %s bytes waited %.1f s and was '
                'refused within its own caps; the pool holds %s of %s bytes (RR_DOORS_MEMORY_BYTES, each party '
                'capped at %s); the orgs holding most: %s. Size the pool for the identities that must work at once',
                *ops,
            )
        return granted

    def release(self, holder: Holder) -> int:
        """
        Give back everything a holder holds; idempotent and total (the holder holds zero after it).

        A waiter of the same holder still in the queue stays there and may be
        served from what this frees: a holder that is going away ends with
        :meth:`end` instead.

        Args:
            holder: The holder.

        Returns:
            The bytes given back.
        """
        with self._lock:
            size = self._give_back(holder, holder.held)
            self._serve()
        return size

    def release_some(self, holder: Holder, size: int) -> int:
        """
        Give back up to ``size`` bytes of what a holder holds (never below zero): rows that were transient.

        Args:
            holder: The holder.
            size: Bytes.

        Returns:
            The bytes given back.
        """
        with self._lock:
            given = self._give_back(holder, size)
            self._serve()
        return given

    def settle(self, holder: Holder, held: int) -> int:
        """
        Set a holder's reservation down to what its operation actually holds; never raises it.

        Called by the door after each batch it consumed, with the bytes it
        holds now: the reply bytes it keeps, a chunked row's parts in
        progress, its cursor's page. What arrived beyond them (rows
        dropped, the PGresult's text) is given back. Nothing else is told
        or reset: the pool keeps no clock of a holder's.

        Args:
            holder: The holder.
            held: The bytes its operation holds now.

        Returns:
            The bytes given back.
        """
        with self._lock:
            given = self._give_back(holder, holder.held - max(0, int(held)))
            self._serve()
        return given

    def end(self, holder: Holder, *, keep: bool = False) -> int:
        """
        End a holder: it is dead, its waiters leave the queue, then it gives back all it holds; idempotent.

        Its waiters' ``reserve`` returns False, never granted; nothing is
        granted to it again (rule 6). A gate calls this when it ends, and
        when its loop dies.

        Args:
            holder: The holder.
            keep: True leaves what it holds counted on it, for its owner to
                give back (:meth:`settle`, :meth:`release`) or move to a
                reply (:meth:`hand_over`): a gate whose own end comes while
                its door still holds the statement's rows.

        Returns:
            The bytes given back.
        """
        with self._lock:
            # Step 1: dead first, so a waiter woken below finds it so at once (never a wake that
            # finds it alive and not granted)
            holder.dead = True

            # Step 2: its waiters out of the queue and woken, before a byte frees, so none is served from them
            for waiter in [waiter for waiter in self._queue if waiter.holder is holder]:
                self._queue.remove(waiter)
                _wake_soon(waiter)

            # Step 3: everything it holds given back, unless its owner gives it back later; the next waiters may then
            # be served
            size = 0 if keep else self._give_back(holder, holder.held)
            self._serve()
        return size

    def hand_over(self, holder: Holder, size: int) -> int:
        """
        Move up to ``size`` bytes a holder holds to its parties' count of bytes held for no holder.

        The pool's totals do not change: the bytes stay counted under the
        holder's org, person and owner, as parked pages' are, and nothing can
        take them between the holder and the reply that keeps them. They go
        back with :meth:`release_parked` under the same three parties
        (``holder.party``, ``holder.person``, ``holder.owner``): the reply's
        charge (:class:`~ai.egress.doors.charge.Charge`), given back once its
        frame is written.

        Args:
            holder: The holder whose bytes move.
            size: Bytes.

        Returns:
            The bytes moved: at most what the holder holds.
        """
        with self._lock:
            moved = max(0, min(int(size), holder.held))
            holder.held -= moved
        return moved

    # ---- Parked pages ---------------------------------------------------------

    def reserve_parked(self, party: str, size: int, *, person: str = '', owner: str = '') -> bool:
        """
        Reserve parked pages' bytes at once, or not at all: the pages are already in memory, so nothing waits.

        Refused when they would take the pool past its size, or any of
        their parties past its cap (rule 1). They may take room a waiter
        could not use yet (the bytes are held either way). Before a
        refusal, a short pool runs ``on_short`` (expired pages dropped) and
        tries once more.

        Called on the doors listener's loop, so ``on_short`` runs there, inline.

        Args:
            party: The org the pages are kept for.
            size: Their bytes.
            person: The person they are kept for (the target's); empty: not counted under a person.
            owner: The pipeline's owner they are kept for (the target's); empty: not counted under an owner.

        Returns:
            True when reserved.
        """
        size = max(0, int(size))
        if self._take_parked(party, person, owner, size):
            return True
        with self._lock:
            short = self._short_due()
        if short is None:
            return False
        _run_short(short)
        return self._take_parked(party, person, owner, size)

    def reserve_request(self, party: str, size: int) -> bool:
        """
        Reserve a small request frame's charge from the reserve beside the pool (rule 9), at once or not at all.

        For a frame :meth:`reserve_parked` refused. Refused when the charge is
        over :data:`REQUEST_RESERVE_FRAME_BYTES`, or would take the reserve,
        or the org's part of it, past its size.

        Args:
            party: The org the frame is charged under.
            size: Its charge.

        Returns:
            True when reserved; give it back with :meth:`release_request`.
        """
        size = max(0, int(size))
        if size > REQUEST_RESERVE_FRAME_BYTES:
            return False
        with self._lock:
            held = self._reserve_orgs.get(party, 0)
            if self._reserve_used + size > REQUEST_RESERVE_BYTES:
                return False
            if held + size > REQUEST_RESERVE_BYTES * REQUEST_RESERVE_SHARE:
                return False
            if size:
                self._reserve_used += size
                self._reserve_orgs[party] = held + size
            return True

    def release_request(self, party: str, size: int) -> None:
        """
        Give back a frame's charge taken by :meth:`reserve_request`.

        Args:
            party: The org it was charged under.
            size: Its charge.
        """
        size = max(0, int(size))
        with self._lock:
            self._reserve_used = max(0, self._reserve_used - size)
            left = self._reserve_orgs.get(party, 0) - size
            if left > 0:
                self._reserve_orgs[party] = left
            else:
                self._reserve_orgs.pop(party, None)

    @property
    def request_reserve_used(self) -> int:
        """Bytes the request reserve beside the pool holds now (rule 9)."""
        with self._lock:
            return self._reserve_used

    def limit_of(self, party: str, size: int, *, person: str = '', owner: str = '') -> str:
        """
        The limit that holds back ``size`` bytes under these parties now (rule 8): what refused parked pages name.

        Parked pages have no holder to record it on, so the listener asks
        right after :meth:`reserve_parked` refused them.

        Args:
            party: The org.
            size: Bytes.
            person: The person; empty: not counted.
            owner: The pipeline's owner; empty: not counted.

        Returns:
            One of :data:`LIMITS`: a party at its cap, owner first, else the pool.
        """
        size = max(0, int(size))
        with self._lock:
            return self._limit(self._cap_held(party, person, owner, size), size)

    def _take_parked(self, party: str, person: str, owner: str, size: int) -> bool:
        """Reserve parked pages' bytes if they fit the pool and every party's cap (rule 1)."""
        with self._lock:
            if size > self.capacity or self._used + size > self.capacity:
                return False
            if not self._within_caps(party, person, owner, size):
                return False
            self._add(party, person, owner, size)
            return True

    def release_parked(self, party: str, size: int, *, person: str = '', owner: str = '') -> None:
        """
        Give back bytes of parked pages (read, dropped or expired).

        Args:
            party: The org they were kept for.
            size: Their bytes.
            person: The person they were kept for, as reserved.
            owner: The owner they were kept for, as reserved.
        """
        with self._lock:
            self._take_back(party, person, owner, max(0, int(size)))
            self._serve()

    # ---- Inside the lock ------------------------------------------------------

    def _count_wait(self, holder: Holder, started: float) -> None:
        """A wait of the holder's operation since ``started`` is over: its seconds are added to the operation's (rule 3)."""
        holder.waited += max(0.0, self.clock() - started)

    def _oversize(self, holder: Holder, size: int) -> bool:
        """
        Whether a request is larger than a party's cap or the pool: refused at once, the limit recorded.

        Never shrunk to fit, as it was: the grant then counted less than the
        process held. Recorded on a live holder as :data:`LIMIT_OVERSIZE`.
        """
        if size <= min(self.cap, self.capacity):
            return False
        with self._lock:
            if not holder.dead:
                holder.limit = LIMIT_OVERSIZE
        return True

    def _cap_held(self, party: str, person: str, owner: str, size: int) -> Optional[str]:
        """
        The first party ``size`` more would take past its cap (rule 1): the owner, the org, then the person; '' is not counted.

        Returns:
            :data:`LIMIT_OWNER`, :data:`LIMIT_ORG` or :data:`LIMIT_PERSON`; None when each stays within the cap.
        """
        cap = self.cap
        for limit, totals, key in (
            (LIMIT_OWNER, self._owners, owner),
            (LIMIT_ORG, self._orgs, party),
            (LIMIT_PERSON, self._persons, person),
        ):
            if key and totals.get(key, 0) + size > cap:
                return limit
        return None

    def _within_caps(self, party: str, person: str, owner: str, size: int) -> bool:
        """Whether ``size`` more keeps the org, the person and the owner each within the cap (rule 1); '' is not counted."""
        return self._cap_held(party, person, owner, size) is None

    def _limit(self, capped: Optional[str], size: int) -> str:
        """
        The limit a refusal names (rule 8): the party whose cap held it (``capped``, :meth:`_cap_held`), else the pool.

        Always the pool when the cap is the whole pool (the single-tenant
        edition, or a share of 1: no party has a share smaller than the
        server's, so none is named), and for a request larger than the pool
        itself (parked pages, which are never held to the cap).
        """
        if capped is None or self.cap >= self.capacity or size > self.capacity:
            return LIMIT_POOL
        return capped

    def _allowed(self, waiter: _Waiter) -> bool:
        """Whether a waiter's own caps allow it now (the lock held)."""
        holder = waiter.holder
        return self._within_caps(holder.party, holder.person, holder.owner, waiter.size)

    def _blocks(self, waiter: _Waiter, holder: Holder) -> bool:
        """
        Whether a waiter keeps its place ahead of a holder's request (the lock held, rule 2).

        It does when its own caps allow it, it does not fit the pool, it
        shares the holder's org or person (a party's later rows never
        overtake its earlier one), and the holder holds nothing yet. The
        pipeline's owner is no such party (one published pipeline is
        called from many orgs, and a waiter of one of them held back all the
        others); the owner's cap still bounds what the pipeline holds. A
        holder that already holds bytes is mid-statement: it is never held
        back, so it finishes and frees what it holds (else it and the waiter
        could each wait for the other to their ceilings). A waiter that
        shares neither never holds the holder back.
        """
        other = waiter.holder
        return (
            not holder.held
            and self._used + waiter.size > self.capacity
            and (other.party == holder.party or other.person == holder.person)
            and self._allowed(waiter)
        )

    def _may_take(self, holder: Holder, size: int) -> bool:
        """
        Whether a holder may be granted ``size`` bytes at once (the lock held).

        Alive; the pool fits it and its caps allow it; and no waiter that
        holds it back is ahead of it (:meth:`_blocks`: one of its org or
        person that its own caps allow and the pool does not fit, while this
        holder holds nothing yet: arrival order within a party, rule 2).
        Waiters only their own caps hold back, and waiters of other parties,
        are no concern of this one.
        """
        return (
            not holder.dead
            and self._used + size <= self.capacity
            and self._within_caps(holder.party, holder.person, holder.owner, size)
            and not any(self._blocks(waiter, holder) for waiter in self._queue)
        )

    def _add(self, party: str, person: str, owner: str, size: int) -> None:
        """Count bytes under the pool and each named party (the lock held); nothing for none, so no empty entry."""
        if size <= 0:
            return
        self._used += size
        for totals, key in ((self._orgs, party), (self._persons, person), (self._owners, owner)):
            if key:
                totals[key] = totals.get(key, 0) + size

    def _grant(self, holder: Holder, size: int) -> None:
        """Give a holder bytes (the lock held)."""
        if size <= 0:
            return
        holder.held += size
        self._add(holder.party, holder.person, holder.owner, size)

    def _give_back(self, holder: Holder, size: int) -> int:
        """
        Take up to ``size`` bytes off a holder (the lock held).

        Returns:
            The bytes taken.
        """
        given = max(0, min(int(size), holder.held))
        holder.held -= given
        self._take_back(holder.party, holder.person, holder.owner, given)
        return given

    def _take_back(self, party: str, person: str, owner: str, size: int) -> None:
        """Take bytes off the pool and each named party (the lock held)."""
        if size <= 0:
            return
        self._used = max(0, self._used - size)
        for totals, key in ((self._orgs, party), (self._persons, person), (self._owners, owner)):
            if not key:
                continue
            left = totals.get(key, 0) - size
            if left > 0:
                totals[key] = left
            else:
                totals.pop(key, None)

    def _short_due(self) -> Optional[Callable[[], None]]:
        """``on_short`` when it is set and its rate allows a call now (the lock held), else None."""
        if self.on_short is None:
            return None
        now = self.clock()
        if now - self._short_at < SHORT_SWEEP_SECONDS:
            return None
        self._short_at = now
        return self.on_short

    def _serve(self) -> None:
        """
        Grant waiters in arrival order, within each party (the lock held, rule 2).

        A waiter its own caps hold back is passed over. One its caps allow
        that does not fit the pool holds back every later waiter sharing its
        org or person that holds nothing yet, and no other (:meth:`_blocks`,
        never by the owner, and never a holder mid-statement): a waiter
        that shares neither and fits is served past it. A waiter of an ended
        holder, or on a closed loop, leaves the queue unserved (rule 6). One pass serves all it can: a grant only
        adds bytes, so it never lets in a waiter passed over before it.
        """
        # Step 1: an ended holder's waiter, or one on a closed loop, leaves unserved (woken where it can be)
        for waiter in [waiter for waiter in self._queue if waiter.holder.dead or waiter.loop.is_closed()]:
            self._queue.remove(waiter)
            _wake_soon(waiter)

        # Step 2: the walk in arrival order; the orgs and persons of each waiter the pool does not fit wait behind it,
        # but a holder that holds bytes already (mid-statement)
        orgs: Set[str] = set()
        persons: Set[str] = set()
        for waiter in list(self._queue):
            if not self._allowed(waiter):
                continue
            holder = waiter.holder
            if self._used + waiter.size > self.capacity:
                orgs.add(holder.party)
                persons.add(holder.person)
                continue
            if not holder.held and (holder.party in orgs or holder.person in persons):
                continue
            self._admit(waiter)

    def _sweep_on(self, executor: concurrent.futures.Executor, short: Callable[[], None]) -> None:
        """
        Queue ``on_short`` on a gate's threads, never waited for (rule 5); one at a time.

        Called outside the lock. Nothing is queued while an earlier sweep
        has not run yet, so threads stalled elsewhere never collect one a
        second; an executor that takes no more work leaves the sweep to the
        listener's own timer.
        """
        with self._lock:
            if self._sweep_queued:
                return
            self._sweep_queued = True

        def sweep() -> None:
            try:
                _run_short(short)
            finally:
                with self._lock:
                    self._sweep_queued = False

        try:
            executor.submit(sweep)
        except RuntimeError:
            with self._lock:
                self._sweep_queued = False

    def _admit(self, waiter: _Waiter) -> None:
        """Grant a waiter its bytes and wake it (the lock held); a loop closed meanwhile gets nothing."""
        self._queue.remove(waiter)
        self._grant(waiter.holder, waiter.size)
        waiter.granted = True
        if not _wake_soon(waiter):
            # Its loop has closed: nothing is waiting on it any more, so nothing stays held for it
            waiter.granted = False
            self._give_back(waiter.holder, waiter.size)

    def _ops_note(self, holder: Holder, size: int, waited: float, now: float) -> Optional[Tuple[Any, ...]]:
        """
        The ``[doors][ops]`` message's values for a wait the full POOL ended, when its rate allows one (rule 7).

        Called only for a wait its own caps allowed (:meth:`_cap_held` None):
        one its own caps held back is the cap working, nothing to tell. None when
        the org's or the global rate allows none now. The lock held; the
        caller logs outside it.
        """
        last = self._ops_org.get(holder.party)
        if last is not None and now - last < OPS_ORG_SECONDS:
            return None
        while self._ops_times and now - self._ops_times[0] >= 60.0:
            self._ops_times.popleft()
        if len(self._ops_times) >= OPS_PER_MINUTE:
            return None
        # The per-org record keeps only the orgs told within the bound, so it never grows past the rate
        for org in [org for org, at in self._ops_org.items() if now - at >= OPS_ORG_SECONDS]:
            del self._ops_org[org]
        self._ops_org[holder.party] = now
        self._ops_times.append(now)
        top = sorted(self._orgs.items(), key=lambda item: item[1], reverse=True)[:OPS_TOP_ORGS]
        holding = ', '.join(f'{org} ({held} bytes)' for org, held in top) or 'none'
        return (holder.party, size, waited, self._used, self.capacity, self.cap, holding)


#: The one pool of the process, sized at import from the environment.
MEMORY = DoorMemory.from_environ()

__all__ = [
    'DEFAULT_MEMORY_BYTES',
    'DEFAULT_ORG_SHARE',
    'DEFAULT_POOL_WAIT_SECONDS',
    'LIMITS',
    'LIMIT_ORG',
    'LIMIT_OWNER',
    'LIMIT_PERSON',
    'LIMIT_OVERSIZE',
    'LIMIT_POOL',
    'MAX_MEMORY_BYTES',
    'MEMORY',
    'MIN_MEMORY_BYTES',
    'OPERATION_CEILING',
    'OPS_ORG_SECONDS',
    'OPS_PER_MINUTE',
    'OPS_TOP_ORGS',
    'POOL_WAIT_RANGE_SECONDS',
    'SHORT_SWEEP_SECONDS',
    'DoorMemory',
    'Holder',
    'WaitBudget',
    'waits_took_timeout',
    'fit_share',
    'gate_limit',
    'gate_wait_limit',
    'gate_waited',
    'memory_bytes',
    'org_share',
    'org_share_named',
    'pool_wait',
    'short_of',
]
