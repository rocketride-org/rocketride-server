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
Processes, threads and event loops for node code, charged to the request that started them.

Node code reaches all of this as ``self.process`` (``ProcessApi``) and starts
nothing any other way. Every call charges the request current when it is
made; a call made outside any request charges none.

- A child process (``run``, ``popen``) is linked to the request from birth.
  Its CPU, and that of every descendant it waits for, is read while it runs
  and taken from the operating system when it is reaped (``os.wait4``), so
  the request is charged exactly what the child used. The request's tree
  stays open until its last linked child is reaped.
- A thread (``submit``, ``executor``, ``thread``) runs its work in a copy of
  the starting context, so the request stays current inside it, and books
  the CPU the work uses on that thread's own clock as it uses it: every
  snapshot reads the clock of each thread working for a request
  (``_THREADS``), so long work weighs while it runs, not only at its end.
- An event loop (``run_async``) runs on the calling thread, whose request
  step is already measured; its default executor is the metered one.
- A loop of the node's own (``new_event_loop``) may run on a thread of its
  own that never ends (a runner other threads hand coroutines to). Each
  step of each of its tasks is timed on the loop's thread and booked to the
  request current where the task was made: for ``run_coroutine_threadsafe``,
  the submitter's. The step is the innermost frame on that thread while it
  runs, so no frame around it counts it again.
- A pool (``iglobal``, ``engine``) keeps long-lived items (a worker process,
  a client holding one) made with no request; while a request holds an item,
  the item's processes are charged to it.

rocketlib does not import ``ai``: the engine's metrics module registers a
``ProcessMeter`` (``_set_meter``) when it loads. Until one is registered,
everything here works and nothing is charged.

The metering is the engine's: registering the meter, running work as
the engine's (``_engine_work``), work charged to no request
(``MeteredExecutor._submit_detached``), and the engine's tables of linked
children, measured threads, held pool items and engine pools (``_CHILDREN``,
``_THREADS``, ``_HELD``, ``_ENGINE_POOLS``) are private, so no public call switches charging off,
moves a request's CPU to nobody, or names another request. Node code shares
this process, so a private name stays reachable: this closes the public
surface only, and node review is the boundary for code that reaches one.
``tests/ai/web/metrics/test_public_surface.py`` fails on any new public name.

Our own threads charge the request that needed them: a pool item made for a
take is that request's from its start (``create()`` included), pools are
defined outside requests, and work a request step runs in a context of its
own on the step's thread (``contextvars.Context().run``) is still the step's
(the engine marks the thread). The stated limit, by name: work node code
runs on a stdlib ``threading.Thread`` it starts itself, or in a
``contextvars.Context()`` it runs on another thread, carries no request and
is charged to none; ``self.process`` is the way to start either.
"""

import asyncio
import contextvars
import os
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Coroutine
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from concurrent.futures import wait as wait_all
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Deque, Dict, Iterator, List, Optional, Protocol, Set, Tuple

import psutil


# ============================================================================
# CONSTANTS
# ============================================================================

#: Whether the platform reports a reaped child's CPU (Linux, macOS; not Windows)
HAS_WAIT4 = hasattr(os, 'wait4')

#: Seconds a pool item's processes get to end after a terminate before they are killed
CONST_POOL_ITEM_STOP_SECONDS = 5.0

#: Reads of a pool item's process, as a request takes it, before one that is whole is given up on
CONST_BASELINE_READS = 3

#: Seconds after which a pool item's ``create()`` still running is NAMED: logged
#: once per pool and counted (``pool_create_overruns``), never failed.
#: A legitimate ``create()`` can run for minutes (a model's first load on a
#: cold cache downloads its weights; a slow disk or a busy GPU), so failing it
#: would be a loss; and with ``define_pool`` confined to a node global's
#: ``beginGlobal`` its work cannot be chosen per request, so there is nothing
#: per request for a cap to bound. The take simply waits for the item.
CONST_POOL_CREATE_SECONDS = 60.0

#: How many pool ``create()`` calls ran past ``CONST_POOL_CREATE_SECONDS`` in this process
pool_create_overruns = 0

#: The operator-tier switch that bills a pool item's start-up. The
#: billing decision is the owner's, so its default is today's
#: billing: unset, a ``create()`` runs charged to no request and its processes
#: are charged only what they use while a request holds them. Set to '1', the
#: ``create()`` a take ran is charged to that take's request, its processes
#: from their start. The server passes it to task engines by name (the
#: subprocess environment allowlist, ``task_engine``)
CONST_POOL_STARTUP_BILLED_ENV = 'RR_POOL_STARTUP_BILLED'

#: The switch as this engine read it, once, as rocketlib.process loaded (the
#: engine loads it before any node code runs)
_POOL_STARTUP_BILLED = os.environ.get(CONST_POOL_STARTUP_BILLED_ENV, '').strip() == '1'


# ============================================================================
# METER
# ============================================================================


class ProcessMeter(Protocol):
    """What charges a request: the engine's metrics module implements it."""

    def current_request(self) -> Optional[int]:
        """The request (bare traceId) the current work belongs to, or None."""
        ...

    def add_time_to(self, request: int, timers: Dict[str, float]) -> None:
        """Book milliseconds to a request, from any thread."""
        ...

    def hold(self, request: int) -> None:
        """Keep a request's tree open until ``release``."""
        ...

    def release(self, request: int) -> None:
        """Drop one hold; the tree closes with its last hold once its close was asked for."""
        ...

    def detach(self) -> Any:
        """Make no request current on this thread; returns what ``restore`` puts back."""
        ...

    def restore(self, previous: Any) -> None:
        """Put back what ``detach`` returned."""
        ...


class _NoMeter:
    """The meter before the engine registers one: no request, nothing booked."""

    def current_request(self) -> Optional[int]:
        return None

    def add_time_to(self, request: int, timers: Dict[str, float]) -> None:
        pass

    def hold(self, request: int) -> None:
        pass

    def release(self, request: int) -> None:
        pass

    def detach(self) -> Any:
        return None

    def restore(self, previous: Any) -> None:
        pass


_meter: ProcessMeter = _NoMeter()


def _set_meter(meter: Optional[ProcessMeter]) -> None:
    """
    Register what charges requests (the engine's metrics module does, when it loads).

    The engine's alone: ``ai.web.metrics`` registers its meter once,
    when the engine imports it. Set by node code, the meter could switch
    charging off for every request on the engine (None) or charge through
    anything.

    Args:
        meter: The meter, or None to charge nothing.
    """
    global _meter
    _meter = meter if meter is not None else _NoMeter()


#: The window of the block running now, open while a node global's ``beginGlobal`` runs (rocketlib.filters): the
#: only place a pool is defined. A one-item list the block closes as it ends, so a thread or executor work
#: that copied this context while the block ran (``self.process.thread``) is refused once it has ended
_IN_BEGIN_GLOBAL: contextvars.ContextVar[Optional[List[bool]]] = contextvars.ContextVar(
    'rr_in_begin_global', default=None
)


@contextmanager
def _defining_pools(allowed: bool = True) -> Iterator[None]:
    """
    Run a block where pools may be defined (``allowed``) or may not.

    rocketlib's alone: ``rocketlib.filters`` runs a node global's
    ``beginGlobal`` in it, and its ``endGlobal`` with ``allowed`` False.
    Tests that define pools outside a node global enter it themselves. Node
    code shares the process, so this private name stays reachable; node
    review is the boundary for code that reaches one.

    Args:
        allowed: Whether a pool may be defined inside the block.
    """
    window = [allowed]
    token = _IN_BEGIN_GLOBAL.set(window)
    try:
        yield
    finally:
        # Closed for every context copied from the block, not only this one
        window[0] = False
        _IN_BEGIN_GLOBAL.reset(token)


@contextmanager
def _engine_work() -> Iterator[None]:
    """
    Run work that belongs to the engine, not to the request that happened to trigger it.

    A node global is built and ended inside whichever request first or last
    touches it, but it serves every control that shares it. Inside this
    block no request is current, so what it starts (threads, processes) is
    charged to no request, and the CPU it uses on this thread is booked to
    none (``_THREADS``: the block is a frame of no request on the thread).
    That CPU stays in the engine's total: the owner's on a private engine,
    part of the rest a shared engine splits by share.

    The engine's alone: rocketlib runs a node global's
    ``beginGlobal``, ``endGlobal`` and pool close in it. Node code that ran
    its own request's work in it would move that CPU onto the other callers
    of a shared engine.
    """
    # ONE meter for both halves. The module global can be rebound
    # while this block is open - ai.web.metrics registers the real meter when
    # it first loads, and what runs in here is beginGlobal, which is where a
    # node does its first imports and asks for its credential. Reading the
    # global twice would then hand the NEW meter the OLD one's detach value:
    # starting under the no-op meter and finishing under the real one gives
    # restore a None to unpack, and the TypeError comes out of this finally,
    # masking whatever the block was doing
    meter = _meter
    previous = meter.detach()
    frame = _THREADS.begin(None)
    try:
        yield
    finally:
        _THREADS.end(frame)
        meter.restore(previous)


# ============================================================================
# CPU OF A PROCESS
# ============================================================================


def subtree_cpu_ms(pid: int, whole: bool = False) -> Optional[float]:
    """
    The CPU a live process and its live descendants have used, including the descendants they reaped.

    Args:
        pid: The process.
        whole: True to refuse a read that leaves out a descendant's CPU: one
            that ended mid-read may have been reaped by a process already
            read, and one that cannot be read reaches its parent's counters
            once reaped; either way its CPU would be left out of this read
            and counted in full in a later one.

    Returns:
        Milliseconds, or None when the process is gone or cannot be read,
        its own CPU included (with ``whole``, also when a descendant ended
        mid-read or cannot be read).
    """
    # Step 1: the process and every live descendant
    try:
        root = psutil.Process(pid)
        processes = [root] + root.children(recursive=True)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return None

    # Step 2: each one's running total, with the descendants it has reaped;
    # without the process's own, what is left is no figure for it at all
    total = 0.0
    for process in processes:
        try:
            times = process.cpu_times()
        except psutil.NoSuchProcess:
            if whole or process is root:
                return None
            continue
        except psutil.AccessDenied:
            # A descendant read now cannot keep its CPU out of a whole read: it
            # reaches its parent's reaped counters once the parent waits for it
            if whole or process is root:
                return None
            continue
        total += (
            times.user + times.system + getattr(times, 'children_user', 0.0) + getattr(times, 'children_system', 0.0)
        )
    return total * 1000.0


def _process_state(pid: int) -> tuple:
    """
    A process's start time (what ties it to its pid) and whether it is still running.

    Returns:
        ``(start, running)``: ``start`` is None when the process is gone;
        ``running`` is False for a zombie waiting to be reaped.
    """
    try:
        process = psutil.Process(pid)
        return process.create_time(), process.status() != psutil.STATUS_ZOMBIE
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return None, False


# ============================================================================
# CHILD PROCESSES
# ============================================================================


@dataclass
class _Child:
    """A child process linked to a request."""

    request: int  # The request it is charged to
    charged_ms: float  # Its running CPU total already charged (its total when linked, for a pool item)
    started: Optional[float] = None  # Its start time when linked: a pid reused by another process has another


def _is_linked_process(child: _Child, started: Optional[float]) -> bool:
    """Whether a process's start time (None: gone) is the linked process's: a pid reused by another has another."""
    return started is not None and (child.started is None or abs(started - child.started) <= 0.01)


class _ChildTable:
    """The child processes charged to a request, by pid (one per node engine: ``_CHILDREN``)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_pid: Dict[int, _Child] = {}
        # Pids inside os.wait4 (and how many waits): whatever entry the pid
        # has, a pool item's next holder included, is left to the reap
        self._reaping: Dict[int, int] = {}

    def link(self, pid: int, request: Optional[int], baseline: float = 0.0) -> Optional[_Child]:
        """
        Charge a process to a request from now on; the request stays open until it is unlinked or reaped.

        Args:
            pid: The process.
            request: The request, or None to charge nothing.
            baseline: The process's running CPU total already used before the link.

        Returns:
            The entry made for it, which its ``unlink`` or ``reaped`` names;
            None when nothing is charged.
        """
        if request is None:
            return None
        started, _ = _process_state(pid)
        child = _Child(request, baseline, started)
        # Held before the entry is seen: a sample that finds the process gone
        # at once releases a hold that exists
        _meter.hold(request)
        with self._lock:
            replaced = self._by_pid.get(pid)
            self._by_pid[pid] = child
        # An entry for a process that ended unseen, whose pid this one now has
        if replaced is not None:
            _meter.release(replaced.request)
        return child

    def _pop(self, pid: int, child: Optional[_Child]) -> bool:
        """
        Remove a process's entry, only if it is still the one named (caller holds the lock).

        Its pid is free once the process is reaped: a child started in the
        meantime may have it, linked to another request, and that entry is
        left alone.

        Args:
            pid: The process.
            child: The entry ``link`` made for it, or None.

        Returns:
            True when the entry was removed.
        """
        if child is None or self._by_pid.get(pid) is not child:
            return False
        del self._by_pid[pid]
        return True

    def unlink(self, pid: int, child: Optional[_Child]) -> bool:
        """
        Stop charging a process (a pool item given back): book what it used since the last read.

        Args:
            pid: The process.
            child: The entry ``link`` made for it.

        Returns:
            False when the entry is left to a reap under way (``mark_reaping``),
            which books the rest and releases the request; True otherwise.
        """
        with self._lock:
            if child is None or self._by_pid.get(pid) is not child:
                return True
        # Step 1: the last read, taken before the entry: a reap meanwhile still finds it.
        # It counts only if the pid still names the linked process after it
        total = subtree_cpu_ms(pid)
        linked = _is_linked_process(child, _process_state(pid)[0])

        # Step 2: book and release, unless its reap settled it meanwhile, or the
        # process is gone into a reap under way (which books the rest)
        with self._lock:
            if self._by_pid.get(pid) is not child:
                return True
            if not linked and pid in self._reaping:
                return False
            del self._by_pid[pid]
            delta = total - child.charged_ms if linked and total is not None else 0.0
            if delta > 0:
                _meter.add_time_to(child.request, {'cpu_child': delta})
        _meter.release(child.request)
        return True

    def reaped(self, pid: int, lifetime_ms: float, child: Optional[_Child]) -> None:
        """
        A linked process was reaped: book the rest of its lifetime CPU and release its request.

        Args:
            pid: The process.
            lifetime_ms: Its whole CPU, with the descendants it waited for (``os.wait4``).
            child: The entry ``link`` made for it.
        """
        with self._lock:
            if not self._pop(pid, child):
                return
        if lifetime_ms > child.charged_ms:
            _meter.add_time_to(child.request, {'cpu_child': lifetime_ms - child.charged_ms})
        _meter.release(child.request)

    def mark_reaping(self, pid: int, reaping: bool) -> None:
        """
        Mark a process as inside ``os.wait4``, or no longer.

        Once ``os.wait4`` returns, the process is gone until ``reaped`` books
        what the reap reported; a sample in that gap would release the request
        without it. A sample leaves the pid's entry to its reap, whichever
        entry it is: a pool item handed to the next request during a blocking
        wait has a new one.

        Args:
            pid: The process.
            reaping: True as the wait starts; False once the reap is booked, or
                when the wait reaped nothing.
        """
        with self._lock:
            waits = self._reaping.get(pid, 0) + (1 if reaping else -1)
            if waits > 0:
                self._reaping[pid] = waits
            else:
                self._reaping.pop(pid, None)

    def sample(self) -> None:
        """
        Book what each linked process used since the last read; release one that ended unseen.

        Called before each periodic snapshot. A process that exited and was
        reaped by someone else, or sits unreaped, is unlinked here so its
        request can close. A pid that now names another process (the kernel
        reused it) is released without reading it. A process inside its reap
        (``mark_reaping``) is left to the reap.
        """
        # Step 0: the children dropped before they were reaped: reaped here, their CPU booked.
        # Through this class's own poll, never an override a node's subclass gave its
        # child: this runs in the snapshot's path, so one that blocked or raised
        # would hang or skip every snapshot. One that fails anyway is let go, logged
        for _ in range(len(_DROPPED)):
            dropped = _DROPPED.popleft()
            try:
                if MeteredPopen.poll(dropped) is None:
                    _DROPPED.append(dropped)
            except Exception as e:
                from .engine import warning

                warning(f'A dropped child could not be reaped; it is let go: {e}')

        with self._lock:
            linked = list(self._by_pid.items())
        for pid, child in linked:
            # Step 1: still the process that was linked?
            started, running = _process_state(pid)
            if not _is_linked_process(child, started):
                with self._lock:
                    # Gone because it is being reaped: the reap books the rest
                    gone = self._by_pid.get(pid) is child and pid not in self._reaping
                    if gone:
                        del self._by_pid[pid]
                if gone:
                    _meter.release(child.request)
                continue

            # Step 2: what it used since the last read, booked under the lock:
            # a reap or unlink on another thread cannot release the request
            # (and its snapshot deliver the tree) before the charge is on it
            total = subtree_cpu_ms(pid)
            if total is not None:
                # A read of the linked process only: reaped mid-read, its pid may
                # already name another (the reap, or the next sample, settles it)
                if not _is_linked_process(child, _process_state(pid)[0]):
                    continue
                with self._lock:
                    current = self._by_pid.get(pid) is child
                    delta = total - child.charged_ms if current else 0.0
                    if delta > 0:
                        child.charged_ms = total
                        _meter.add_time_to(child.request, {'cpu_child': delta})

            # Step 3: a zombie's total is final: release its request (unless its reap is under way)
            if not running:
                # Only the entry read above: the pid may have been linked anew since
                with self._lock:
                    final = self._by_pid.get(pid) is child and pid not in self._reaping
                    if final:
                        del self._by_pid[pid]
                if final:
                    _meter.release(child.request)


_CHILDREN = _ChildTable()

#: Set while a pool item is being made: the processes started then are part of the item
_CAPTURE: contextvars.ContextVar[Optional[List['MeteredPopen']]] = contextvars.ContextVar(
    'rr_process_capture', default=None
)

#: Linked children dropped before they were reaped: the next ``_CHILDREN.sample`` reaps them
_DROPPED: Deque['MeteredPopen'] = deque()


class MeteredPopen(subprocess.Popen):
    """
    ``subprocess.Popen`` whose child is charged to the request that started it.

    The child is linked to the current request at birth. Where the platform
    reports it (``os.wait4``), the reap returns the child's whole CPU, with
    the descendants it waited for; elsewhere the reap releases the request
    with what the last read saw. A process started while a pool item is
    being made belongs to the item instead, and is charged to whichever
    request holds the item.
    """

    #: The entry ``_CHILDREN.link`` made for the child; None while it is charged to no request
    _rr_child: Optional[_Child] = None

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Start the child exactly as ``subprocess.Popen`` does, then link it."""
        super().__init__(*args, **kwargs)
        captured = _CAPTURE.get()
        if captured is not None:
            captured.append(self)
        else:
            self._rr_child = _CHILDREN.link(self.pid, _meter.current_request())

    def __del__(self, _dropped: Deque['MeteredPopen'] = _DROPPED) -> None:
        """
        ``Popen.__del__``, except for a linked child still unreaped: the next sample reaps it.

        The original reaps such a child later (``subprocess._cleanup``) with
        ``os.waitpid``, which reports no CPU. A finalizer runs inside garbage
        collection, where taking a lock could deadlock, so it only queues the
        child; the queue keeps it alive until it is reaped.
        """
        if self._rr_child is not None and self.returncode is None:
            _dropped.append(self)
            return
        super().__del__()

    def _wait4(self, wait_flags: int) -> tuple:
        """
        ``os.wait4`` on the child, booking a reap's CPU; the child table leaves the child to it meanwhile.

        Args:
            wait_flags: ``os.wait4``'s options (0, or ``os.WNOHANG``).

        Returns:
            ``(pid, status)`` as ``os.waitpid`` returns them.

        Raises:
            ChildProcessError: The child was reaped elsewhere (its request is
                released with nothing more booked).
        """
        _CHILDREN.mark_reaping(self.pid, True)
        try:
            try:
                pid, sts, usage = os.wait4(self.pid, wait_flags)
            except ChildProcessError:
                _CHILDREN.reaped(self.pid, 0.0, self._rr_child)
                raise
            # The entry read now: a pool item handed on during a blocking wait has its next holder's
            if pid == self.pid:
                _CHILDREN.reaped(self.pid, (usage.ru_utime + usage.ru_stime) * 1000.0, self._rr_child)
            return pid, sts
        finally:
            # Booked, or still running (WNOHANG): a sample may read, or release, it again
            _CHILDREN.mark_reaping(self.pid, False)

    def _try_wait(self, wait_flags: int):
        """The reap inside ``Popen.wait`` (subprocess 3.12 and 3.14), through ``os.wait4`` where it exists."""
        if not HAS_WAIT4:
            return super()._try_wait(wait_flags)
        try:
            return self._wait4(wait_flags)
        except ChildProcessError:
            # The original's own handling: the child is gone and its status unknown
            return self.pid, 0

    def poll(self) -> Optional[int]:
        """``Popen.poll``, reaping through ``os.wait4`` where it exists."""
        if self.returncode is not None:
            return self.returncode
        if not HAS_WAIT4:
            returncode = super().poll()
            if returncode is not None:
                _CHILDREN.unlink(self.pid, self._rr_child)
            return returncode
        # The reap holds the Popen's own lock, as the original's does: a thread
        # inside wait() holds it, and that wait books the exit
        if not self._waitpid_lock.acquire(False):
            return None
        try:
            if self.returncode is not None:
                return self.returncode
            try:
                pid, sts = self._wait4(os.WNOHANG)
            except ChildProcessError:
                # Reaped outside this object: status unknown, as the original reports it
                self.returncode = 0
                return self.returncode
            if pid == self.pid:
                self.returncode = os.waitstatus_to_exitcode(sts)
            return self.returncode
        finally:
            self._waitpid_lock.release()

    def wait(self, timeout: Optional[float] = None) -> int:
        """``Popen.wait``; without ``os.wait4`` the reap releases the request with what the last read saw."""
        returncode = super().wait(timeout)
        if not HAS_WAIT4:
            _CHILDREN.unlink(self.pid, self._rr_child)
        return returncode


# ============================================================================
# CPU OF A THREAD
# ============================================================================


class _WindowsThreadClock:
    """The calling thread's CPU on Windows, readable from any thread: a handle with the right to query it only."""

    def __init__(self) -> None:
        import ctypes
        from ctypes import wintypes

        kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel32.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenThread.restype = wintypes.HANDLE
        kernel32.GetThreadTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
        kernel32.GetThreadTimes.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        self._kernel32 = kernel32
        self._times = [wintypes.FILETIME() for _ in range(4)]
        self._refs = [ctypes.byref(times) for times in self._times]
        # THREAD_QUERY_LIMITED_INFORMATION: GetThreadTimes and nothing else
        self._handle = kernel32.OpenThread(0x0800, False, threading.get_native_id())
        if not self._handle:
            raise OSError(ctypes.get_last_error(), 'OpenThread failed')

    def __call__(self) -> float:
        """The thread's user and kernel CPU, in ms (the counter ``time.thread_time()`` reads on Windows)."""
        if not self._kernel32.GetThreadTimes(self._handle, *self._refs):
            raise OSError('GetThreadTimes failed')
        kernel, user = self._times[2], self._times[3]
        ticks = (kernel.dwHighDateTime << 32 | kernel.dwLowDateTime) + (user.dwHighDateTime << 32 | user.dwLowDateTime)
        return ticks / 10_000.0

    def __del__(self) -> None:
        try:
            if self._handle:
                self._kernel32.CloseHandle(self._handle)
        except Exception:
            pass


class _MachThreadClock:
    """The calling thread's CPU on macOS, readable from any thread: its Mach thread port."""

    def __init__(self) -> None:
        import ctypes

        libc = ctypes.CDLL(None)
        libc.pthread_mach_thread_np.argtypes = [ctypes.c_void_p]
        libc.pthread_mach_thread_np.restype = ctypes.c_uint
        libc.thread_info.argtypes = [
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_int),
            ctypes.POINTER(ctypes.c_uint),
        ]
        libc.thread_info.restype = ctypes.c_int
        self._libc = libc
        self._ctypes = ctypes
        # threading.get_ident() is the thread's pthread_t there; the port is the thread's own, not a new right
        self._port = libc.pthread_mach_thread_np(threading.get_ident())
        if not self._port:
            raise OSError('pthread_mach_thread_np failed')

    def __call__(self) -> float:
        """The thread's user and system CPU, in ms (``THREAD_BASIC_INFO``: user, system, as seconds and us)."""
        ctypes = self._ctypes
        info = (ctypes.c_int * 10)()
        count = ctypes.c_uint(10)
        if self._libc.thread_info(self._port, 3, info, ctypes.byref(count)) != 0:
            raise OSError('thread_info failed')
        return (info[0] + info[2]) * 1000.0 + (info[1] + info[3]) / 1000.0


def _clock_of_this_thread() -> Optional[Callable[[], float]]:
    """
    A reader of the calling thread's CPU (ms) any thread may call while it lives; None where there is none.

    The counter is the one ``time.thread_time()`` reads, taken through a
    handle the thread makes for itself, so only threads of this process are
    ever read. Linux, and any platform whose Python has it, through
    ``time.pthread_getcpuclockid``; Windows through ``GetThreadTimes`` on a
    handle with the right to query it only; macOS, which has no
    ``pthread_getcpuclockid``, through the thread's Mach port. A platform
    with none, or whose reader cannot read: the thread's CPU is read on the
    thread itself, at its frames' edges only.
    """
    try:
        getcpuclockid = getattr(time, 'pthread_getcpuclockid', None)
        if getcpuclockid is not None:
            clock = getcpuclockid(threading.get_ident())
            return _read_once(lambda: time.clock_gettime(clock) * 1000.0)
        if os.name == 'nt':
            return _read_once(_WindowsThreadClock())
        if sys.platform == 'darwin':
            return _read_once(_MachThreadClock())
    except Exception as e:
        _clock_unavailable(e)
    return None


def _read_once(reader: Callable[[], float]) -> Callable[[], float]:
    """Read ``reader`` once and return it: one made that cannot read would book nothing, not even at a frame's end."""
    reader()
    return reader


def _clock_unavailable(error: Exception) -> None:
    """Say once per process that a thread's CPU cannot be read from another thread here."""
    global _CLOCK_WARNED
    if _CLOCK_WARNED:
        return
    _CLOCK_WARNED = True
    try:
        from .engine import warning

        warning(
            f"A thread's CPU cannot be read from another thread here; a running step weighs at its end only: {error}"
        )
    except Exception:
        pass


#: Whether the warning of ``_clock_unavailable`` was given
_CLOCK_WARNED = False


class _ThreadFrame:
    """A stretch of one thread's work charged to one request (or to none): ``_ThreadTable.begin`` makes it."""

    __slots__ = ('request', 'thread')

    def __init__(self, request: Optional[int], thread: '_MeasuredThread') -> None:
        self.request = request  # The request its CPU is booked to; None for none (engine work)
        self.thread = thread  # The thread it runs on


class _MeasuredThread:
    """One thread's frames, its clock and the CPU already settled (the table's lock guards all but ``read``)."""

    __slots__ = ('read', 'remote', 'marked', 'frames')

    def __init__(self, clock: Optional[Callable[[], float]]) -> None:
        self.remote = clock is not None  # Whether another thread may read it
        self.read: Callable[[], float] = clock if clock is not None else (lambda: time.thread_time() * 1000.0)
        self.marked: Optional[float] = None  # The thread's CPU (ms) up to which its frames are booked
        self.frames: List[_ThreadFrame] = []  # Innermost last: the one the thread's CPU goes to now


class _ThreadTable:
    """
    The CPU of each thread working for a request, booked as it is used (one per node engine: ``_THREADS``).

    A thread works in frames: a request step, an item of the metered pool,
    a coroutine step, engine work. Frames nest on one thread, and the
    thread's CPU goes to the innermost: an engine-work frame (no request)
    inside a step books the step nothing for its time, and a coroutine step
    on a metered thread books its request what the thread's own frame then
    does not get. Each millisecond goes to one frame, once.

    The CPU is settled, under one lock, when a frame begins or ends and at
    every snapshot (``sample``): what the thread used since the last
    settling goes to the innermost frame's request as ``cpu_thread``. So a
    step that runs for minutes weighs in each snapshot's split, not only in
    the one after it ends. Only the thread itself begins and ends its
    frames, and the clock is the thread's own (``_clock_of_this_thread``).
    """

    def __init__(self, clock: Callable[[], Optional[Callable[[], float]]] = _clock_of_this_thread) -> None:
        """
        Args:
            clock: Makes the calling thread's clock (injectable for tests).
        """
        self._clock = clock
        self._lock = threading.Lock()
        self._local = threading.local()
        # The threads with a frame open, which a sample reads
        self._open: Set[_MeasuredThread] = set()

    def begin(self, request: Optional[int]) -> _ThreadFrame:
        """
        Start a frame on the calling thread: its CPU goes to ``request`` until it ends or another begins inside it.

        Args:
            request: The request to charge, or None for none (engine work).

        Returns:
            The frame, which ``end`` names.
        """
        thread = getattr(self._local, 'thread', None)
        if thread is None:
            thread = self._local.thread = _MeasuredThread(self._clock())
        frame = _ThreadFrame(request, thread)
        with self._lock:
            # An edge left unread: the CPU on its two sides cannot be told apart, so neither frame gets it
            if not self._settle(thread):
                thread.marked = None
            thread.frames.append(frame)
            self._open.add(thread)
        return frame

    def end(self, frame: _ThreadFrame) -> None:
        """
        End a frame: the thread's CPU since the last settling goes to it; the frame around it takes over.

        Args:
            frame: What ``begin`` returned, on the same thread.
        """
        thread = frame.thread
        with self._lock:
            # A frame is ended where it began; a clock only the thread reads is read only there
            settled = (thread.remote or getattr(self._local, 'thread', None) is thread) and self._settle(thread)
            # An edge left unread: as in begin, neither the frame nor the one that takes over gets the CPU around it
            if not settled:
                thread.marked = None
            if thread.frames and thread.frames[-1] is frame:
                thread.frames.pop()
            elif frame in thread.frames:
                thread.frames.remove(frame)
            if not thread.frames:
                self._open.discard(thread)

    def sample(self) -> None:
        """
        Book what each thread with a frame open used since the last settling: called at every snapshot.

        A thread whose clock only it can read is settled at its frames'
        edges alone. A read that fails is skipped: the frame's end books it.
        """
        with self._lock:
            for thread in self._open:
                if thread.remote:
                    self._settle(thread)

    @staticmethod
    def _settle(thread: _MeasuredThread) -> bool:
        """
        Book the thread's CPU since the last settling to its innermost frame (caller holds the lock).

        Booked under the lock: a frame that ends meanwhile on its own thread
        waits, so its request's tree is never closed and delivered while a
        sample still holds part of its CPU.

        Args:
            thread: The thread.

        Returns:
            Whether the clock was read.
        """
        try:
            now = thread.read()
        except Exception:
            # Mid-frame, the next settling books it; before the first frame, the CPU since the last one is nobody's
            if not thread.frames:
                thread.marked = None
            return False
        used = now - thread.marked if thread.frames and thread.marked is not None else 0.0
        if used < 0:
            return True
        thread.marked = now
        request = thread.frames[-1].request if thread.frames else None
        if request is not None and used > 0:
            _meter.add_time_to(request, {'cpu_thread': used})
        return True


#: The threads working for a request now, settled at every snapshot (``ai.web.metrics.cpu``)
_THREADS = _ThreadTable()


# ============================================================================
# THREADS
# ============================================================================


def _metered(fn: Callable[..., Any], request: Optional[int], context: contextvars.Context) -> Callable[..., Any]:
    """
    Wrap ``fn`` to run in ``context`` and book the CPU it uses on its thread to ``request``, as it uses it.

    Args:
        fn: The work.
        request: The request to charge, or None.
        context: The context it runs in (a copy of the starter's).

    Returns:
        The wrapped work.
    """

    def run(*args: Any, **kwargs: Any) -> Any:
        # A frame of the request on this thread: every snapshot books what it used so far
        frame = _THREADS.begin(request)
        try:
            return context.run(fn, *args, **kwargs)
        finally:
            _THREADS.end(frame)

    return run


class MeteredExecutor(ThreadPoolExecutor):
    """A thread pool whose every item runs in its submitter's context and is charged to its request."""

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future:
        """Submit work charged to the current request."""
        return super().submit(_metered(fn, _meter.current_request(), contextvars.copy_context()), *args, **kwargs)

    def _submit_detached(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future:
        """
        Submit work that belongs to no request: nothing it does is charged to one.

        The engine's alone: node code reaches this executor as
        ``self.process.executor``, and its own request's work submitted here
        would move its CPU onto the other callers of a shared engine.
        """
        context = contextvars.Context()
        return super().submit(_metered(fn, None, context), *args, **kwargs)


class _SharedExecutor(ThreadPoolExecutor):
    """
    The metered executor as an event loop's default: the loop's shutdown leaves the shared pool running.

    A ``ThreadPoolExecutor`` because ``set_default_executor`` accepts nothing
    else; it never starts a thread of its own, since every submit goes to
    the shared pool. Its shutdown waits for the work its own loop submitted,
    as ``asyncio.run`` expects of a loop's default executor; other loops'
    work keeps running.
    """

    def __init__(self) -> None:
        super().__init__()
        self._jobs_lock = threading.Lock()
        self._jobs: Set[Future] = set()  # This loop's work not yet done

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future:
        job = _EXECUTOR.submit(fn, *args, **kwargs)
        with self._jobs_lock:
            self._jobs.add(job)
        job.add_done_callback(self._job_done)
        return job

    def _job_done(self, job: Future) -> None:
        with self._jobs_lock:
            self._jobs.discard(job)

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        with self._jobs_lock:
            jobs = list(self._jobs)
        if cancel_futures:
            for job in jobs:
                job.cancel()
        if wait:
            wait_all(jobs)


class _EngineExecutor(MeteredExecutor):
    """The node engine's one metered pool (``self.process.executor``): every node shares it, so none may shut it down."""

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        """
        Does nothing: a node that shut the shared pool down would stop every other node's work on the engine.

        Its threads end with the engine. A node that needs a pool it can
        shut down, or whose queued work it cancels, takes its own
        (``self.process.new_executor``).
        """


#: The node engine's one metered thread pool
METERED_EXECUTOR = _EngineExecutor(thread_name_prefix='rr-process')

#: The engine's own reference, taken at import: what self.process and the
#: loops' default executor submit to. Rebinding the public name redirects
#: none of it
_EXECUTOR = METERED_EXECUTOR


class _MeteredCoroutine(Coroutine):
    """
    A task's coroutine, each step of which is booked to the request the task was made in.

    The task drives it as it drives the coroutine inside: ``send``, ``throw``
    and ``close`` pass straight through, and every other attribute is the
    coroutine's own (its frame and name, for the task's repr and stack), so
    the task's results, exceptions, cancellation and context are unchanged.
    """

    __slots__ = ('_coro', '_request')

    def __init__(self, coro: Coroutine, request: int) -> None:
        """
        Args:
            coro: The task's coroutine.
            request: The request its steps are booked to.
        """
        self._coro = coro
        self._request = request

    def send(self, value: Any) -> Any:
        return self._step(self._coro.send, value)

    def throw(self, typ: Any, val: Any = None, tb: Any = None) -> Any:
        if val is None and tb is None:
            return self._step(self._coro.throw, typ)
        return self._step(self._coro.throw, typ, val, tb)

    def close(self) -> None:
        self._coro.close()

    def __await__(self) -> Any:
        return self._coro.__await__()

    def __getattr__(self, name: str) -> Any:
        if name in _MeteredCoroutine.__slots__:
            raise AttributeError(name)
        return getattr(self._coro, name)

    def _step(self, resume: Callable[..., Any], *args: Any) -> Any:
        """
        Run one step of the coroutine as a frame of its request on this thread.

        The frame is the innermost while the step runs: engine work inside it
        (a node global built there) is a frame of its own, booked to none, and
        a frame around it (the loop thread's ``_metered``, a request step) gets
        nothing of the step's time.
        """
        frame = _THREADS.begin(self._request)
        try:
            return resume(*args)
        finally:
            _THREADS.end(frame)


def _metered_task(loop: asyncio.AbstractEventLoop, coro: Coroutine, **kwargs: Any) -> asyncio.Task:
    """
    The task factory of a loop made by ``new_event_loop``: each task's steps are booked to its request.

    The request is the one current in the context the task runs in, as it is
    made: for ``run_coroutine_threadsafe`` that is a copy of the submitter's
    context, so the submitter's request. A task made with no request current
    is a plain task, and books nothing.

    Args:
        loop: The loop.
        coro: The task's coroutine.
        **kwargs: What ``create_task`` passes on (``context``; from 3.13 also ``name``, ``eager_start``).

    Returns:
        The task.
    """
    context = kwargs.get('context')
    # Read from a copy: the task may be made from inside its own context, which cannot be entered twice
    request = context.copy().run(_meter.current_request) if context is not None else _meter.current_request()
    if request is not None:
        coro = _MeteredCoroutine(coro, request)
    return asyncio.Task(coro, loop=loop, **kwargs)


def new_event_loop() -> asyncio.AbstractEventLoop:
    """
    ``asyncio.new_event_loop``, with each task's steps charged to its request and the metered thread pool as the loop's default executor.

    A loop like this often runs on a thread of its own that never ends (a
    runner other threads hand coroutines to with
    ``run_coroutine_threadsafe``), where nothing measures the work per
    request. So its task factory runs each step of each task on the loop's
    thread as a frame of the request current where the task was made (the
    submitter's, for ``run_coroutine_threadsafe``), its CPU booked as
    ``cpu_thread``; a task made with no request books nothing. The step is
    the innermost frame while it runs, so no frame around it counts it again.

    ``run_in_executor(None, ...)`` and ``asyncio.to_thread`` on the loop go to
    the metered pool, charged to the request of the coroutine that called
    them; closing the loop leaves the shared pool running. It backs
    ``ProcessApi.new_event_loop``. The engine's own server loop
    (``ai.node.server_loop``) keeps asyncio's executor: data_conn's request
    steps run on it, and they must not share the node pool.
    """
    loop = asyncio.new_event_loop()
    loop.set_default_executor(_SharedExecutor())
    loop.set_task_factory(_metered_task)
    return loop


class MeteredThread(threading.Thread):
    """A thread whose target runs in its starter's context and is charged to its request."""

    def __init__(self, target: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
        super().__init__(
            *args,
            target=_metered(target, _meter.current_request(), contextvars.copy_context()),
            **kwargs,
        )


# ============================================================================
# POOLS
# ============================================================================


@dataclass
class _Item:
    """One pool item: what ``create()`` returned, the processes it started, and the request holding it."""

    value: Any
    procs: List[MeteredPopen] = field(default_factory=list)
    request: Optional[int] = None


class _HeldItems:
    """Pool items out, by the request that took them (one per node engine: ``_HELD``)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_request: Dict[int, List[tuple]] = {}

    def add(self, request: int, pool: 'ProcessPool', item: _Item) -> None:
        with self._lock:
            self._by_request.setdefault(request, []).append((pool, item))

    def remove(self, request: int, pool: 'ProcessPool', item: _Item) -> None:
        with self._lock:
            held = self._by_request.get(request, [])
            self._by_request[request] = [(p, i) for p, i in held if i is not item]
            if not self._by_request[request]:
                del self._by_request[request]

    def request_ended(self, request: int) -> None:
        """
        The request's pipe was released: put back every item it still holds, naming each pool.

        Args:
            request: The request (bare traceId).
        """
        with self._lock:
            held = self._by_request.pop(request, [])
        for pool, item in held:
            # Imported here: rocketlib's logging needs the engine
            from .engine import warning

            # Each item on its own: a node thread may be putting the same item
            # back at this moment (and another request taking it next), and
            # the request's close must still happen
            try:
                if pool._put_held(item, request):
                    warning(f'Pool "{pool.name}": an item was still out when its request ended; put back')
            except Exception as e:
                warning(f'Pool "{pool.name}": putting back an item of an ended request failed: {e}')


_HELD = _HeldItems()


def _close_procs(procs: List[MeteredPopen]) -> None:
    """End the processes a pool item's ``create()`` started: terminate each, and kill one still running after the grace period."""
    for proc in procs:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=CONST_POOL_ITEM_STOP_SECONDS)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


def _close_item(item: _Item) -> None:
    """Close a pool item: its own ``close()`` if it has one, then end the processes it started."""
    close = getattr(item.value, 'close', None)
    if callable(close):
        try:
            close()
        except Exception:
            pass
    _close_procs(item.procs)


def _baseline_ms(pid: int) -> Optional[float]:
    """
    A pool item's process total as a request takes it, from a whole read.

    A read that lost a descendant reaped mid-read would leave that CPU out
    of the baseline and in the next read, charging the request for work done
    before it took the item: such a read is taken again.

    Args:
        pid: The process.

    Returns:
        Milliseconds, or None when no read was whole (the process is gone).
    """
    for _ in range(CONST_BASELINE_READS):
        total = subtree_cpu_ms(pid, whole=True)
        if total is not None:
            return total
    return None


class ProcessPool:
    """Items made by ``create()`` when needed, at most ``max_items``, each held by one request at a time."""

    def __init__(
        self, name: str, create: Callable[[], Any], max_items: int, validate: Optional[Callable[[Any], bool]]
    ) -> None:
        self.name = name
        self.max_items = max_items
        self._create = create
        self._validate = validate
        self._cond = threading.Condition()
        self._idle: List[_Item] = []
        self._out: Dict[int, _Item] = {}  # id(value) -> item, for the items taken and not put back
        # id(value) -> item, for the items put back or retired and not yet kept or closed
        self._returning: Dict[int, _Item] = {}
        self._count = 0  # items idle + out
        self._closed = False
        self._overrun_named = False  # a create() past CONST_POOL_CREATE_SECONDS logged already

    def get(self, timeout: Optional[float] = None, *, out_elsewhere: Optional[Callable[[Any], bool]] = None) -> Any:
        """
        Take an item; its processes are charged to the current request until ``put``.

        An item made for this take (none was idle) is charged as the
        operator's switch says (``RR_POOL_STARTUP_BILLED``). Unset (the
        default, today's billing): its start-up is unpaid, ``create()`` runs
        charged to no request and its processes are charged only what they
        use from this take on. Set: ``create()`` runs charged to this take's
        request, and its processes are charged everything they used, start-up
        included. Either way a ``create()`` still running after
        ``CONST_POOL_CREATE_SECONDS`` is named and waited for, never failed.

        Args:
            timeout: Seconds to wait for a free item; None waits as long as it takes.
            out_elsewhere: Whether an object is still out of another pool of this
                name (one its scope closed with items out).

        Returns:
            The item.

        Raises:
            TimeoutError: No item was free in time.
            RuntimeError: The pool is closed, or closed while the item was made.
            ValueError: ``create()`` returned an object that is already out.
        """
        request = _meter.current_request()
        item, fresh = self._take(timeout, request if _POOL_STARTUP_BILLED else None)
        # Start-up billed: an item made for this take is the request's from its start
        fresh = fresh and _POOL_STARTUP_BILLED
        with self._cond:
            # put finds an item by its object: an object already out, idle,
            # or still being given back (and maybe closed) cannot be a second item
            duplicate = (
                id(item.value) in self._out
                or id(item.value) in self._returning
                or any(idle.value is item.value for idle in self._idle)
                or (out_elsewhere is not None and out_elsewhere(item.value))
            )
            # A pool closed while the item was made or taken hands nothing more out
            refused = duplicate or self._closed
            if refused:
                self._count -= 1
                self._cond.notify()
            else:
                self._out[id(item.value)] = item
        if duplicate:
            # Only the processes this create() started: the object is the other item's
            _close_procs(item.procs)
            raise ValueError(f'Pool "{self.name}": create() returned an object already out; each item must be its own')
        if refused:
            _close_item(item)
            raise RuntimeError(f'Pool "{self.name}" is closed')
        item.request = request
        if item.request is not None:
            for proc in item.procs:
                baseline = _baseline_ms(proc.pid)
                # A process with no whole read is not linked: it has ended, and what it used is not this request's.
                # One made for this take with start-up billed is the request's from its start; else from now
                if baseline is not None:
                    proc._rr_child = _CHILDREN.link(proc.pid, item.request, 0.0 if fresh else baseline)
                else:
                    proc._rr_child = None
            _HELD.add(item.request, self, item)
        return item.value

    def put(self, value: Any, *, discard: bool = False) -> None:
        """Give an item back; ``discard`` closes it instead of keeping it."""
        with self._cond:
            item = self._out.pop(id(value), None)
            if item is not None:
                self._returning[id(value)] = item
        if item is None:
            raise ValueError(f'Pool "{self.name}": that item is not out of this pool')
        self._return(item, discard)

    def _put_held(self, item: _Item, request: int) -> bool:
        """
        Give back an item that a request still held when it ended.

        Args:
            item: The item, as the request took it.
            request: The request that ended.

        Returns:
            False when the request had already given it back: the item may
            be out to another request by now, and stays with it.
        """
        with self._cond:
            if self._out.get(id(item.value)) is not item or item.request != request:
                return False
            del self._out[id(item.value)]
            self._returning[id(item.value)] = item
        self._return(item, False)
        return True

    def _is_out(self, value: Any) -> bool:
        """Whether ``value`` is an item taken from this pool and not yet given back."""
        with self._cond:
            return id(value) in self._out

    def _is_held(self, value: Any) -> bool:
        """Whether ``value`` is an item taken from this pool, or given back and not yet kept or closed."""
        with self._cond:
            return id(value) in self._out or id(value) in self._returning

    def _return(self, item: _Item, discard: bool) -> None:
        """Stop charging an item to the request that took it, then keep or close it."""
        kept = False
        try:
            if item.request is not None:
                for proc in item.procs:
                    # An entry left to a reap under way keeps its name: that reap settles it
                    if _CHILDREN.unlink(proc.pid, proc._rr_child):
                        proc._rr_child = None
                _HELD.remove(item.request, self, item)
                item.request = None
            kept = self._give_back(item, discard)
        finally:
            # Closed (or lost to an error): the object is free again. A kept
            # item was released as it went idle, and may be out again by now
            if not kept:
                with self._cond:
                    self._returning.pop(id(item.value), None)

    def _take(self, timeout: Optional[float], request: Optional[int]) -> Tuple[_Item, bool]:
        """
        An idle item, or a new one made, its ``create()`` charged to ``request``.

        Args:
            timeout: Seconds to wait for a free item; None waits as long as it takes.
            request: The request ``create()`` is charged to, or None (start-up unpaid).

        Returns:
            The item, and whether it was made for this take.
        """
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._cond:
            while True:
                if self._closed:
                    raise RuntimeError(f'Pool "{self.name}" is closed')
                if self._idle:
                    return self._idle.pop(), False
                if self._count < self.max_items:
                    # Reserve the slot; the item is made outside the lock
                    self._count += 1
                    break
                remaining = None if deadline is None else deadline - time.monotonic()
                if (remaining is not None and remaining <= 0) or not self._cond.wait(remaining):
                    raise TimeoutError(f'Pool "{self.name}": no item free within {timeout} s')
        try:
            return self._make(request), True
        except BaseException:
            with self._cond:
                self._count -= 1
                self._cond.notify()
            raise

    def _make(self, request: Optional[int]) -> _Item:
        """
        Make an item, ``create()`` charged to ``request`` (None: to no request).

        It is made on a thread of its own, not on the metered pool: a caller
        that is itself a worker of that pool must never wait for a free one.
        No request is current there, so what ``create()`` starts is linked to
        a request only by the take; the CPU ``create()`` itself uses on that
        thread is booked to ``request``. With start-up unpaid (the default,
        ``RR_POOL_STARTUP_BILLED`` unset) and for an item made with no
        request (engine work: warming a pool in ``beginGlobal``), that is
        none.

        A ``create()`` still running after ``CONST_POOL_CREATE_SECONDS`` is
        named (logged once per pool, counted in ``pool_create_overruns``) and
        waited for: a slow legitimate load (a cold model download) is never
        failed. The item is handed over only once the CPU ``create()``
        used is booked, so the take's request carries it before the take
        returns.

        Args:
            request: The request ``create()`` is charged to, or None.
        """
        made: Future = Future()
        item: List[_Item] = []

        def make() -> None:
            procs: List[MeteredPopen] = []
            token = _CAPTURE.set(procs)
            try:
                item.append(_Item(self._create(), procs))
            except BaseException:
                # A create() that failed after starting processes: nothing
                # else holds them, so they are ended before its slot is freed
                try:
                    _close_procs(procs)
                except Exception:
                    pass
                raise
            finally:
                _CAPTURE.reset(token)

        # Start-up unpaid (``request`` None): an empty context, no request is
        # current while the item is made. Billed: the taker's own context, so
        # what create() books (a model's GPU) is the taker's request's too,
        # and the thread's CPU is booked to it
        context = contextvars.copy_context() if request is not None else contextvars.Context()
        metered = _metered(make, request, context)

        def maker_run() -> None:
            # _metered books create()'s CPU as it returns: the outcome is set after, never before
            try:
                metered()
            except BaseException as e:
                if not item:
                    made.set_exception(e)
                    return
                # The item was made and only its booking failed: the take still gets it
                made.set_result(item[0])
                from .engine import warning

                warning(f'Pool "{self.name}": booking the CPU create() used failed: {e}')
                return
            made.set_result(item[0])

        maker = threading.Thread(target=maker_run, name=f'rr-pool-{self.name}', daemon=True)
        maker.start()
        # The caller waits for the item, which burns no CPU, for so long
        try:
            return made.result(timeout=CONST_POOL_CREATE_SECONDS)
        except FutureTimeoutError:
            # Done after all: create() itself raised TimeoutError (on Python
            # 3.11+ the same class), its own failure, or it finished just as
            # the wait ran out. Its own outcome either way, no overrun
            if made.done():
                return made.result()
            # Named, never failed: a slow legitimate create() (a cold model
            # download) runs on, and the take waits for its item
            global pool_create_overruns
            pool_create_overruns += 1
            if not self._overrun_named:
                self._overrun_named = True
                from .engine import warning

                warning(
                    f'Pool "{self.name}": create() is still running after {CONST_POOL_CREATE_SECONDS} s; '
                    'waiting for it (counted in pool_create_overruns)'
                )
        return made.result()

    def _give_back(self, item: _Item, discard: bool) -> bool:
        """
        Keep a given-back item idle, or close it.

        Args:
            item: The item.
            discard: True to close it whatever its health.

        Returns:
            True when it was kept.
        """
        healthy = not discard and all(proc.poll() is None for proc in item.procs)
        if healthy and self._validate is not None:
            try:
                healthy = bool(self._validate(item.value))
            except Exception:
                healthy = False
        with self._cond:
            keep = healthy and not self._closed
            if keep:
                # Idle, it is the pool's again: the next get may take it at once
                self._idle.append(item)
                self._returning.pop(id(item.value), None)
            else:
                # The next request that needs one makes a new one
                self._count -= 1
            self._cond.notify()
        if not keep:
            # A give-back often runs in a node's close: a failing item is logged, never raised there
            try:
                _close_item(item)
            except Exception as e:
                from .engine import warning

                warning(f'Pool "{self.name}": closing an item failed: {e}')
        return keep

    def close(self, abandon: bool = False) -> None:
        """
        Close the idle items now; the items out close when they are put back.

        Args:
            abandon: Also close the items taken with no request and still out
                (see ``_retire``).
        """
        self._close_idle(self._retire(abandon))

    def _retire(self, abandon: bool = False) -> List[_Item]:
        """
        Hand nothing more out: a checkout still being made is refused as it ends.

        The items returned stay reserved (``_is_held``) until ``_close_idle`` has
        closed them: a pool of the same name cannot hand one out meanwhile.

        Args:
            abandon: Also take the items taken with no request and still out:
                after a ``beginGlobal`` that failed, nothing will give them back.
                An item a request holds still closes when it is put back.

        Returns:
            The items to close, for ``_close_idle``.
        """
        with self._cond:
            self._closed = True
            items, self._idle = self._idle, []
            if abandon:
                for item in [item for item in self._out.values() if item.request is None]:
                    del self._out[id(item.value)]
                    items.append(item)
            for item in items:
                self._returning[id(item.value)] = item
            self._cond.notify_all()
        return items

    def _close_idle(self, idle: List[_Item]) -> None:
        """
        Close the items ``_retire`` returned, then release them.

        Args:
            idle: The items.
        """
        for item in idle:
            # Each item on its own: one that fails to close must not leave the rest running
            try:
                _close_item(item)
            except Exception as e:
                from .engine import warning

                warning(f'Pool "{self.name}": closing an item failed: {e}')
            finally:
                with self._cond:
                    self._returning.pop(id(item.value), None)


class PoolScope:
    """Named pools: one scope per node global (``iglobal``) and one per node engine (``engine``)."""

    def __init__(self, shared: bool) -> None:
        """
        Args:
            shared: True for the node engine's scope, which every node global defines into.
        """
        self._shared = shared
        self._pools: Dict[str, ProcessPool] = {}
        self._closed: List[ProcessPool] = []  # Pools closed with items out: those still come back through put
        self._lock = threading.Lock()

    def define_pool(
        self,
        name: str,
        create: Callable[[], Any],
        max_items: int,
        *,
        validate: Optional[Callable[[Any], bool]] = None,
    ) -> None:
        """
        Define a named pool, in ``beginGlobal`` and nowhere else.

        A pool's items are made with their start-up unpaid (unless
        ``RR_POOL_STARTUP_BILLED`` is set), so a pool defined anywhere else (in
        a request, a thread of the node's own) would let a node run any work
        in ``create()`` charged to no request. rocketlib runs ``beginGlobal``
        inside ``_defining_pools``; nowhere else is.

        Args:
            name: The pool's name in this scope.
            create: Makes one item; the processes it starts belong to the item.
            max_items: The most items at once.
            validate: Checks an item as it is given back; False closes it.

        Raises:
            ValueError: The name is already defined on this node global, or an
                engine pool of this name has another ``max_items``.
            RuntimeError: Not in ``beginGlobal``.
        """
        window = _IN_BEGIN_GLOBAL.get()
        if window is None or not window[0]:
            raise RuntimeError(f'Pool "{name}": pools are defined in beginGlobal, and nowhere else')
        with self._lock:
            pool = self._pools.get(name)
            if pool is None:
                self._pools[name] = ProcessPool(name, create, max_items, validate)
            elif not self._shared:
                raise ValueError(f'Pool "{name}" is already defined on this node global')
            elif pool.max_items != max_items:
                raise ValueError(f'Engine pool "{name}" is defined with max_items={pool.max_items}')

    def get(self, name: str, timeout: Optional[float] = None) -> Any:
        """Take an item of the named pool; its processes are charged to the current request until ``put``."""
        with self._lock:
            pool = self._pools[name]
            retired = [p for p in self._closed if p.name == name]
        # An object still out of a closed pool of this name, or still being given
        # back to it (and closed), cannot be a new item: put could not tell the
        # two leases apart
        out_elsewhere = (lambda value: any(p._is_held(value) for p in retired)) if retired else None
        return pool.get(timeout, out_elsewhere=out_elsewhere)

    def put(self, name: str, item: Any, *, discard: bool = False) -> None:
        """Give an item back to the named pool, or to the pool of that name closed while it was out; ``discard`` closes it instead."""
        with self._lock:
            pool = self._pools.get(name)
            if pool is None or not pool._is_out(item):
                pool = next((p for p in self._closed if p.name == name and p._is_out(item)), pool)
        if pool is None:
            raise KeyError(name)
        pool.put(item, discard=discard)

    @contextmanager
    def pool(self, name: str, timeout: Optional[float] = None) -> Iterator[Any]:
        """``with scope.pool(name) as item:`` takes an item now and gives it back when the block ends."""
        item = self.get(name, timeout)
        try:
            yield item
        finally:
            self.put(name, item)

    def close(self, abandon: bool = False) -> None:
        """
        Close every pool of the scope: nothing more is taken, and the items out close as they come back.

        Args:
            abandon: Also close the items taken with no request and still out
                (``ProcessPool._retire``): a ``beginGlobal`` that failed. The
                pools an earlier close already closed are included: a
                ``beginGlobal`` that ended its global itself (its
                ``endGlobal`` closed the pools, without abandon) and then
                raised left out the items it took.
        """
        with self._lock:
            pools, self._pools = list(self._pools.values()), {}
            earlier = list(self._closed) if abandon else []
            self._closed.extend(pools)
            # Every pool stops handing out items before any item's teardown,
            # which may take a while: nothing is taken once the close has begun
            closing = pools + earlier
            idle = [pool._retire(abandon) for pool in closing]
        for pool, items in zip(closing, idle):
            pool._close_idle(items)


#: The node engine's pools, shared by every node global
_ENGINE_POOLS = PoolScope(shared=True)


# ============================================================================
# THE NODE API
# ============================================================================


class _NodePools:
    """The node engine's pools as one node type sees them: its pool names are its own."""

    def __init__(self, scope: PoolScope, namespace: str) -> None:
        self._scope = scope
        self._namespace = namespace

    def _key(self, name: str) -> str:
        """
        The engine-pool key for one of this node type's pool names.

        A pool name holds no ':' (the separator), so no name of one node type
        reads as another's key; an API with no node type reaches no engine
        pool (``ProcessApi.engine`` refuses it).

        Raises:
            ValueError: The name holds a ':'.
        """
        if not isinstance(name, str) or ':' in str.__str__(name):
            raise ValueError(f'Engine pool {name!r}: a pool name holds no ":"')
        return f'{self._namespace}:{str.__str__(name)}'

    def define_pool(
        self,
        name: str,
        create: Callable[[], Any],
        max_items: int,
        *,
        validate: Optional[Callable[[Any], bool]] = None,
    ) -> None:
        """``PoolScope.define_pool`` under this node type's name."""
        self._scope.define_pool(self._key(name), create, max_items, validate=validate)

    def get(self, name: str, timeout: Optional[float] = None) -> Any:
        """``PoolScope.get`` under this node type's name."""
        return self._scope.get(self._key(name), timeout)

    def put(self, name: str, item: Any, *, discard: bool = False) -> None:
        """``PoolScope.put`` under this node type's name."""
        self._scope.put(self._key(name), item, discard=discard)

    def pool(self, name: str, timeout: Optional[float] = None) -> Any:
        """``PoolScope.pool`` under this node type's name."""
        return self._scope.pool(self._key(name), timeout)


class ProcessApi:
    """``self.process``: the only way node code starts processes, threads and event loops."""

    def __init__(self) -> None:
        """
        An API with no node type: its engine pools are under no node type's name.

        A node global's own API comes from ``_process_api_of``, which names
        its node type (``nodes.<node>``) from the global's own module, so
        its engine pool names are its own. The name is never an argument:
        an API made for another node type's name would take that
        node type's engine-pool items.
        """
        self._iglobal = PoolScope(shared=False)
        self._namespace = ''

    @property
    def iglobal(self) -> PoolScope:
        """The pools owned by this node global (closed after its ``endGlobal``)."""
        return self._iglobal

    @property
    def engine(self) -> _NodePools:
        """
        The pools shared by every node global of this node type on this node engine (closed at shutdown).

        Raises:
            RuntimeError: This API names no node type (made directly, not a
                node global's ``self.process``): it reaches no engine pool.
        """
        if not self._namespace:
            raise RuntimeError(
                "Engine pools belong to a node type: this API names none (use a node global's self.process)"
            )
        return _NodePools(_ENGINE_POOLS, self._namespace)

    def run(
        self,
        *popenargs: Any,
        input: Any = None,
        capture_output: bool = False,
        timeout: Optional[float] = None,
        check: bool = False,
        **kwargs: Any,
    ) -> subprocess.CompletedProcess:
        """``subprocess.run``, with the child charged to the current request."""
        # subprocess.run's own checks: a conflicting option is refused, never overwritten
        if input is not None:
            if kwargs.get('stdin') is not None:
                raise ValueError('stdin and input arguments may not both be used.')
            kwargs['stdin'] = subprocess.PIPE
        if capture_output:
            if kwargs.get('stdout') is not None or kwargs.get('stderr') is not None:
                raise ValueError('stdout and stderr arguments may not be used with capture_output.')
            kwargs['stdout'] = subprocess.PIPE
            kwargs['stderr'] = subprocess.PIPE
        with MeteredPopen(*popenargs, **kwargs) as process:
            try:
                stdout, stderr = process.communicate(input, timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                process.kill()
                if os.name == 'nt':
                    # Windows reads the output on threads: it is collected after the kill
                    exc.stdout, exc.stderr = process.communicate()
                else:
                    # The output so far is already on the exception; a descendant
                    # may still hold the pipe open, so only the child is waited for
                    process.wait()
                raise
            except BaseException:
                process.kill()
                raise
            returncode = process.poll()
        if check and returncode:
            raise subprocess.CalledProcessError(returncode, process.args, output=stdout, stderr=stderr)
        return subprocess.CompletedProcess(process.args, returncode, stdout, stderr)

    def popen(self, *args: Any, **kwargs: Any) -> MeteredPopen:
        """``subprocess.Popen``, with the child charged to the current request."""
        return MeteredPopen(*args, **kwargs)

    @property
    def executor(self) -> MeteredExecutor:
        """The node engine's metered thread pool, shared by every node: its ``shutdown`` does nothing."""
        return _EXECUTOR

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future:
        """Run ``fn`` on the metered thread pool, charged to the current request."""
        return _EXECUTOR.submit(fn, *args, **kwargs)

    def new_executor(
        self, max_workers: Optional[int] = None, thread_name_prefix: str = 'rr-process'
    ) -> MeteredExecutor:
        """
        A metered thread pool of the caller's own: its own size, shut down by the caller.

        For code that needs a bounded pool, or cancels its queued work with
        ``shutdown(cancel_futures=True)``. Each item is charged to its
        submitter's request, as on the shared pool.
        """
        return MeteredExecutor(max_workers=max_workers, thread_name_prefix=thread_name_prefix)

    def thread(
        self, fn: Callable[..., Any], *args: Any, name: Optional[str] = None, daemon: bool = True, **kwargs: Any
    ) -> threading.Thread:
        """Start a thread running ``fn``, charged to the current request."""
        started = MeteredThread(fn, args=args, kwargs=kwargs, name=name, daemon=daemon)
        started.start()
        return started

    def run_async(self, coro: Any) -> Any:
        """
        Run a coroutine to completion on the calling thread (``asyncio.run``).

        The calling thread's request step already measures the loop itself;
        ``run_in_executor(None, ...)`` and ``asyncio.to_thread`` inside it go
        to the metered thread pool.
        """

        async def main() -> Any:
            asyncio.get_running_loop().set_default_executor(_SharedExecutor())
            return await coro

        return asyncio.run(main())

    def new_event_loop(self) -> asyncio.AbstractEventLoop:
        """
        ``asyncio.new_event_loop``, with each task's steps charged to its request and the metered thread pool as the loop's default executor.

        For a long-lived loop of the node's own (a listener's connection, a
        loop other threads hand coroutines to): each step of each task is
        booked to the request current where the task was made (for
        ``run_coroutine_threadsafe``, the submitter's), even on a thread that
        never ends; its ``run_in_executor(None, ...)`` and
        ``asyncio.to_thread`` go to the metered pool, and closing the loop
        leaves the shared pool running.
        """
        return new_event_loop()

    def close(self, abandon: bool = False) -> None:
        """
        Close this node global's pools.

        Args:
            abandon: Also close the items taken with no request and still out:
                after a ``beginGlobal`` that failed, nothing will give them back.
        """
        self._iglobal.close(abandon)


_api_lock = threading.Lock()


def _process_api_of(owner: Any) -> ProcessApi:
    """
    The ``ProcessApi`` of a node global, made on first use.

    rocketlib's alone: the node bases' ``self.process`` calls it, and
    it names the API's node type from the global's own module, so a node's
    engine pools are its own type's.

    Args:
        owner: The node global.

    Returns:
        Its API (one per node global).
    """
    api = owner.__dict__.get('_rr_process_api')
    if api is None:
        with _api_lock:
            api = owner.__dict__.get('_rr_process_api')
            if api is None:
                api = ProcessApi()
                api._namespace = '.'.join(type(owner).__module__.split('.')[:2])
                owner.__dict__['_rr_process_api'] = api
    return api
