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
  the CPU the work used on that thread's own clock.
- An event loop (``run_async``) runs on the calling thread, whose request
  step is already measured; its default executor is the metered one.
- A pool (``iglobal``, ``engine``) keeps long-lived items (a worker process,
  a client holding one) made with no request; while a request holds an item,
  the item's processes are charged to it.

rocketlib does not import ``ai``: the engine's metrics module registers a
``ProcessMeter`` (``set_meter``) when it loads. Until one is registered,
everything here works and nothing is charged.
"""

import asyncio
import contextvars
import os
import subprocess
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterator, List, Optional, Protocol

import psutil


# ============================================================================
# CONSTANTS
# ============================================================================

#: Whether the platform reports a reaped child's CPU (Linux, macOS; not Windows)
HAS_WAIT4 = hasattr(os, 'wait4')

#: Seconds a pool item's processes get to end after a terminate before they are killed
CONST_POOL_ITEM_STOP_SECONDS = 5.0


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

    def restore(self, previous: Any, excluded_ms: float) -> None:
        """Put back what ``detach`` returned, and keep ``excluded_ms`` of this thread's CPU off its request."""
        ...

    def take_excluded(self) -> float:
        """The engine work (ms) this thread recorded since the last call, then zero."""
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

    def restore(self, previous: Any, excluded_ms: float) -> None:
        pass

    def take_excluded(self) -> float:
        return 0.0


_meter: ProcessMeter = _NoMeter()


def set_meter(meter: Optional[ProcessMeter]) -> None:
    """
    Register what charges requests (the engine's metrics module does, when it loads).

    Args:
        meter: The meter, or None to charge nothing.
    """
    global _meter
    _meter = meter if meter is not None else _NoMeter()


@contextmanager
def engine_work() -> Iterator[None]:
    """
    Run work that belongs to the engine, not to the request that happened to trigger it.

    A node global is built and ended inside whichever request first or last
    touches it, but it serves every control that shares it. Inside this
    block no request is current, so what it starts (threads, processes) is
    charged to no request, and the CPU it used on this thread is kept off
    the triggering request's stopwatch. That CPU stays in the engine's
    total: the owner's on a private engine, part of the rest a shared engine
    splits by share.
    """
    previous = _meter.detach()
    started = time.thread_time()
    try:
        yield
    finally:
        _meter.restore(previous, (time.thread_time() - started) * 1000.0)


# ============================================================================
# CPU OF A PROCESS
# ============================================================================


def subtree_cpu_ms(pid: int) -> Optional[float]:
    """
    The CPU a live process and its live descendants have used, including the descendants they reaped.

    Args:
        pid: The process.

    Returns:
        Milliseconds, or None when the process is gone or cannot be read.
    """
    # Step 1: the process and every live descendant
    try:
        root = psutil.Process(pid)
        processes = [root] + root.children(recursive=True)
    except (psutil.NoSuchProcess, psutil.AccessDenied):
        return None

    # Step 2: each one's running total, with the descendants it has reaped
    total = 0.0
    for process in processes:
        try:
            times = process.cpu_times()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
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


class ChildTable:
    """The child processes charged to a request, by pid (one per node engine: ``CHILDREN``)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_pid: Dict[int, _Child] = {}

    def link(self, pid: int, request: Optional[int], baseline: float = 0.0) -> None:
        """
        Charge a process to a request from now on; the request stays open until it is unlinked or reaped.

        Args:
            pid: The process.
            request: The request, or None to charge nothing.
            baseline: The process's running CPU total already used before the link.
        """
        if request is None:
            return
        started, _ = _process_state(pid)
        with self._lock:
            replaced = self._by_pid.get(pid)
            self._by_pid[pid] = _Child(request, baseline, started)
        _meter.hold(request)
        # An entry for a process that ended unseen, whose pid this one now has
        if replaced is not None:
            _meter.release(replaced.request)

    def unlink(self, pid: int) -> None:
        """
        Stop charging a process (a pool item given back): book what it used since the last read.

        Args:
            pid: The process.
        """
        with self._lock:
            child = self._by_pid.pop(pid, None)
        if child is None:
            return
        total = subtree_cpu_ms(pid)
        if total is not None and total > child.charged_ms:
            _meter.add_time_to(child.request, {'cpu_child': total - child.charged_ms})
        _meter.release(child.request)

    def reaped(self, pid: int, lifetime_ms: float) -> None:
        """
        A linked process was reaped: book the rest of its lifetime CPU and release its request.

        Args:
            pid: The process.
            lifetime_ms: Its whole CPU, with the descendants it waited for (``os.wait4``).
        """
        with self._lock:
            child = self._by_pid.pop(pid, None)
        if child is None:
            return
        if lifetime_ms > child.charged_ms:
            _meter.add_time_to(child.request, {'cpu_child': lifetime_ms - child.charged_ms})
        _meter.release(child.request)

    def sample(self) -> None:
        """
        Book what each linked process used since the last read; release one that ended unseen.

        Called before each periodic snapshot. A process that exited and was
        reaped by someone else, or sits unreaped, is unlinked here so its
        request can close. A pid that now names another process (the kernel
        reused it) is released without reading it.
        """
        with self._lock:
            linked = list(self._by_pid.items())
        for pid, child in linked:
            # Step 1: still the process that was linked?
            started, running = _process_state(pid)
            if started is None or (child.started is not None and abs(started - child.started) > 0.01):
                with self._lock:
                    gone = self._by_pid.get(pid) is child and self._by_pid.pop(pid, None) is not None
                if gone:
                    _meter.release(child.request)
                continue

            # Step 2: what it used since the last read
            total = subtree_cpu_ms(pid)
            if total is not None:
                with self._lock:
                    current = self._by_pid.get(pid) is child
                    delta = total - child.charged_ms if current else 0.0
                    if delta > 0:
                        child.charged_ms = total
                if delta > 0:
                    _meter.add_time_to(child.request, {'cpu_child': delta})

            # Step 3: a zombie's total is final: release its request
            if not running:
                # Only the entry read above: the pid may have been linked anew since
                with self._lock:
                    final = self._by_pid.get(pid) is child and self._by_pid.pop(pid, None) is not None
                if final:
                    _meter.release(child.request)


CHILDREN = ChildTable()

#: Set while a pool item is being made: the processes started then are part of the item
_CAPTURE: contextvars.ContextVar[Optional[List['MeteredPopen']]] = contextvars.ContextVar(
    'rr_process_capture', default=None
)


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

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """Start the child exactly as ``subprocess.Popen`` does, then link it."""
        super().__init__(*args, **kwargs)
        captured = _CAPTURE.get()
        if captured is not None:
            captured.append(self)
        else:
            CHILDREN.link(self.pid, _meter.current_request())

    def _try_wait(self, wait_flags: int):
        """The reap inside ``Popen.wait`` (subprocess 3.12 and 3.14), through ``os.wait4`` where it exists."""
        if not HAS_WAIT4:
            return super()._try_wait(wait_flags)
        try:
            pid, sts, usage = os.wait4(self.pid, wait_flags)
        except ChildProcessError:
            # The original's own handling: the child is gone and its status unknown
            CHILDREN.reaped(self.pid, 0.0)
            return self.pid, 0
        if pid == self.pid:
            CHILDREN.reaped(self.pid, (usage.ru_utime + usage.ru_stime) * 1000.0)
        return pid, sts

    def poll(self) -> Optional[int]:
        """``Popen.poll``, reaping through ``os.wait4`` where it exists."""
        if self.returncode is not None:
            return self.returncode
        if not HAS_WAIT4:
            returncode = super().poll()
            if returncode is not None:
                CHILDREN.unlink(self.pid)
            return returncode
        # The reap holds the Popen's own lock, as the original's does: a thread
        # inside wait() holds it, and that wait books the exit
        if not self._waitpid_lock.acquire(False):
            return None
        try:
            if self.returncode is not None:
                return self.returncode
            try:
                pid, sts, usage = os.wait4(self.pid, os.WNOHANG)
            except ChildProcessError:
                # Reaped outside this object: status unknown, as the original reports it
                CHILDREN.reaped(self.pid, 0.0)
                self.returncode = 0
                return self.returncode
            if pid == self.pid:
                CHILDREN.reaped(self.pid, (usage.ru_utime + usage.ru_stime) * 1000.0)
                self.returncode = os.waitstatus_to_exitcode(sts)
            return self.returncode
        finally:
            self._waitpid_lock.release()

    def wait(self, timeout: Optional[float] = None) -> int:
        """``Popen.wait``; without ``os.wait4`` the reap releases the request with what the last read saw."""
        returncode = super().wait(timeout)
        if not HAS_WAIT4:
            CHILDREN.unlink(self.pid)
        return returncode


# ============================================================================
# THREADS
# ============================================================================


def _metered(fn: Callable[..., Any], request: Optional[int], context: contextvars.Context) -> Callable[..., Any]:
    """
    Wrap ``fn`` to run in ``context`` and book the CPU it used on its thread to ``request``.

    Args:
        fn: The work.
        request: The request to charge, or None.
        context: The context it runs in (a copy of the starter's).

    Returns:
        The wrapped work.
    """

    def run(*args: Any, **kwargs: Any) -> Any:
        # Engine work an earlier item left on this pool thread is not this item's
        _meter.take_excluded()
        started = time.thread_time()
        try:
            return context.run(fn, *args, **kwargs)
        finally:
            # A node global built on this thread (engine work) is not the request's
            used = (time.thread_time() - started) * 1000.0 - _meter.take_excluded()
            if request is not None and used > 0:
                _meter.add_time_to(request, {'cpu_thread': used})

    return run


class MeteredExecutor(ThreadPoolExecutor):
    """A thread pool whose every item runs in its submitter's context and is charged to its request."""

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future:
        """Submit work charged to the current request."""
        return super().submit(_metered(fn, _meter.current_request(), contextvars.copy_context()), *args, **kwargs)

    def submit_detached(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future:
        """Submit work that belongs to no request: nothing it does is charged to one."""
        context = contextvars.Context()
        return super().submit(_metered(fn, None, context), *args, **kwargs)


class _SharedExecutor(ThreadPoolExecutor):
    """
    The metered executor as an event loop's default: the loop's shutdown leaves the shared pool running.

    A ``ThreadPoolExecutor`` because ``set_default_executor`` accepts nothing
    else; it never starts a thread of its own, since every submit goes to
    the shared pool.
    """

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future:
        return METERED_EXECUTOR.submit(fn, *args, **kwargs)

    def shutdown(self, wait: bool = True, *, cancel_futures: bool = False) -> None:
        pass


#: The node engine's one metered thread pool
METERED_EXECUTOR = MeteredExecutor(thread_name_prefix='rr-process')


def new_event_loop() -> asyncio.AbstractEventLoop:
    """
    ``asyncio.new_event_loop``, with the metered thread pool as the loop's default executor.

    ``run_in_executor(None, ...)`` and ``asyncio.to_thread`` on the loop go to
    the metered pool, charged to the request of the coroutine that called
    them; closing the loop leaves the shared pool running. It backs
    ``ProcessApi.new_event_loop``. The engine's own server loop
    (``ai.node.server_loop``) keeps asyncio's executor: data_conn's request
    steps run on it, and they must not share the node pool.
    """
    loop = asyncio.new_event_loop()
    loop.set_default_executor(_SharedExecutor())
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


class HeldItems:
    """Pool items out, by the request that took them (one per node engine: ``HELD``)."""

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

            warning(f'Pool "{pool.name}": an item was still out when its request ended; put back')
            # Each item on its own: a node thread may be putting the same item
            # back at this moment, and the request's close must still happen
            try:
                pool.put(item.value)
            except Exception as e:
                warning(f'Pool "{pool.name}": putting back an item of an ended request failed: {e}')


HELD = HeldItems()


def _close_item(item: _Item) -> None:
    """Close a pool item: its own ``close()`` if it has one, then end the processes it started."""
    close = getattr(item.value, 'close', None)
    if callable(close):
        try:
            close()
        except Exception:
            pass
    for proc in item.procs:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=CONST_POOL_ITEM_STOP_SECONDS)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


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
        self._count = 0  # items idle + out
        self._closed = False

    def get(self, timeout: Optional[float] = None) -> Any:
        """Take an item; its processes are charged to the current request until ``put``."""
        item = self._take(timeout)
        item.request = _meter.current_request()
        if item.request is not None:
            for proc in item.procs:
                CHILDREN.link(proc.pid, item.request, baseline=subtree_cpu_ms(proc.pid) or 0.0)
            HELD.add(item.request, self, item)
        with self._cond:
            self._out[id(item.value)] = item
        return item.value

    def put(self, value: Any, *, discard: bool = False) -> None:
        """Give an item back; ``discard`` closes it instead of keeping it."""
        with self._cond:
            item = self._out.pop(id(value), None)
        if item is None:
            raise ValueError(f'Pool "{self.name}": that item is not out of this pool')
        if item.request is not None:
            for proc in item.procs:
                CHILDREN.unlink(proc.pid)
            HELD.remove(item.request, self, item)
            item.request = None
        self._give_back(item, discard)

    def _take(self, timeout: Optional[float]) -> _Item:
        deadline = None if timeout is None else time.monotonic() + timeout
        with self._cond:
            while True:
                if self._closed:
                    raise RuntimeError(f'Pool "{self.name}" is closed')
                if self._idle:
                    return self._idle.pop()
                if self._count < self.max_items:
                    # Reserve the slot; the item is made outside the lock
                    self._count += 1
                    break
                remaining = None if deadline is None else deadline - time.monotonic()
                if (remaining is not None and remaining <= 0) or not self._cond.wait(remaining):
                    raise TimeoutError(f'Pool "{self.name}": no item free within {timeout} s')
        try:
            return self._make()
        except BaseException:
            with self._cond:
                self._count -= 1
                self._cond.notify()
            raise

    def _make(self) -> _Item:
        """Make an item with no request: its start-up is not charged to whichever request needed it first."""

        def make() -> _Item:
            procs: List[MeteredPopen] = []
            token = _CAPTURE.set(procs)
            try:
                return _Item(self._create(), procs)
            finally:
                _CAPTURE.reset(token)

        # The caller waits for the item, which burns no CPU
        return METERED_EXECUTOR.submit_detached(make).result()

    def _give_back(self, item: _Item, discard: bool) -> None:
        healthy = not discard and all(proc.poll() is None for proc in item.procs)
        if healthy and self._validate is not None:
            try:
                healthy = bool(self._validate(item.value))
            except Exception:
                healthy = False
        with self._cond:
            keep = healthy and not self._closed
            if keep:
                self._idle.append(item)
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

    def close(self) -> None:
        """Close the idle items now; the items out close when they are put back."""
        with self._cond:
            self._closed = True
            idle, self._idle = self._idle, []
            self._cond.notify_all()
        for item in idle:
            _close_item(item)


class PoolScope:
    """Named pools: one scope per node global (``iglobal``) and one per node engine (``engine``)."""

    def __init__(self, shared: bool) -> None:
        """
        Args:
            shared: True for the node engine's scope, which every node global defines into.
        """
        self._shared = shared
        self._pools: Dict[str, ProcessPool] = {}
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
        Define a named pool (in ``beginGlobal``).

        Args:
            name: The pool's name in this scope.
            create: Makes one item; the processes it starts belong to the item.
            max_items: The most items at once.
            validate: Checks an item as it is given back; False closes it.

        Raises:
            ValueError: The name is already defined on this node global, or an
                engine pool of this name has another ``max_items``.
        """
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
        return self._pools[name].get(timeout)

    def put(self, name: str, item: Any, *, discard: bool = False) -> None:
        """Give an item back to the named pool; ``discard`` closes it instead."""
        self._pools[name].put(item, discard=discard)

    @contextmanager
    def pool(self, name: str, timeout: Optional[float] = None) -> Iterator[Any]:
        """``with scope.pool(name) as item:`` takes an item now and gives it back when the block ends."""
        item = self.get(name, timeout)
        try:
            yield item
        finally:
            self.put(name, item)

    def close(self) -> None:
        """Close every pool of the scope."""
        with self._lock:
            pools, self._pools = list(self._pools.values()), {}
        for pool in pools:
            pool.close()


#: The node engine's pools, shared by every node global
ENGINE_POOLS = PoolScope(shared=True)


# ============================================================================
# THE NODE API
# ============================================================================


class _NodePools:
    """The node engine's pools as one node type sees them: its pool names are its own."""

    def __init__(self, scope: PoolScope, namespace: str) -> None:
        self._scope = scope
        self._namespace = namespace

    def _key(self, name: str) -> str:
        return f'{self._namespace}:{name}' if self._namespace else name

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

    def __init__(self, namespace: str = '') -> None:
        """
        Args:
            namespace: The node type's package (``nodes.<node>``): its engine pool names are its own.
        """
        self._iglobal = PoolScope(shared=False)
        self._namespace = namespace

    @property
    def iglobal(self) -> PoolScope:
        """The pools owned by this node global (closed after its ``endGlobal``)."""
        return self._iglobal

    @property
    def engine(self) -> _NodePools:
        """The pools shared by every node global of this node type on this node engine (closed at shutdown)."""
        return _NodePools(ENGINE_POOLS, self._namespace)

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
        if input is not None:
            kwargs['stdin'] = subprocess.PIPE
        if capture_output:
            kwargs['stdout'] = subprocess.PIPE
            kwargs['stderr'] = subprocess.PIPE
        with MeteredPopen(*popenargs, **kwargs) as process:
            try:
                stdout, stderr = process.communicate(input, timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                process.kill()
                exc.stdout, exc.stderr = process.communicate()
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
        """The node engine's metered thread pool."""
        return METERED_EXECUTOR

    def submit(self, fn: Callable[..., Any], /, *args: Any, **kwargs: Any) -> Future:
        """Run ``fn`` on the metered thread pool, charged to the current request."""
        return METERED_EXECUTOR.submit(fn, *args, **kwargs)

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
        ``asyncio.new_event_loop``, with the metered thread pool as the loop's default executor.

        For a long-lived loop of the node's own (a listener's connection, a
        loop other threads hand coroutines to): its ``run_in_executor(None,
        ...)`` and ``asyncio.to_thread`` go to the metered pool, and closing
        the loop leaves the shared pool running.
        """
        return new_event_loop()

    def close(self) -> None:
        """Close this node global's pools."""
        self._iglobal.close()


_api_lock = threading.Lock()


def process_api_of(owner: Any) -> ProcessApi:
    """
    The ``ProcessApi`` of a node global, made on first use.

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
                namespace = '.'.join(type(owner).__module__.split('.')[:2])
                api = owner.__dict__['_rr_process_api'] = ProcessApi(namespace)
    return api
