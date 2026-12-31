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
The keeper of the boxes: containers that each run one published custom node for one IGlobal.

A pipeline and its engine stay where they are. In place of a custom node the engine loads a stand-in
(``ai/nodebox/standin.py``), which asks for a box over its task's channel::

    nodebox.take    {correlationId, node, settings}   {box, limits}, or the refusal's sentence
    nodebox.wait    {box}                             {state: starting}
                                                      {state: ready, host, port, certificate, key, theirs}
                                                      {state: failed, why}
                    {box, lost: true}                 the last once the box has ended, for a connection that was lost
    nodebox.drop    {box, why, bytes}                 {}
    nodebox.output  {box, text}                       {}; what the node printed, for its caller's log

The server starts the box (``Launcher.start_box``), sends it the node's bundle over the box's own link, hangs up, and
only then says where it is. An engine never holds a node's code, and the server never hears a box in which that code
has run. A box is lent once. It ends when it is dropped, when its engine is gone, at its longest life, or by itself.

A few empty boxes may wait for their first node (``RR_NODE_BOX_READY``): one that is taken leaves that list for good.

With no server left, a box nobody took ends after its ``seconds`` (the link line), one in use when its engine's
connection closes, any at the runtime's own limit; what is still there at the next start is swept by its label.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import socket
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Dict, List, Mapping, Optional, Set, Tuple, TypeVar

from ai.constants import (
    CONST_NODE_BOX_CPUS,
    CONST_NODE_BOX_IDLE,
    CONST_NODE_BOX_LOG_BYTES,
    CONST_NODE_BOX_MAX_LIFETIME,
    CONST_NODE_BOX_MAX_OUTPUT,
    CONST_NODE_BOX_MAX_REQUEST_OUTPUT,
    CONST_NODE_BOX_MEMORY,
    CONST_NODE_BOX_READY,
    CONST_NODE_BOX_READY_SECONDS,
    CONST_NODE_BOX_START_TIMEOUT,
)
from rocketlib import debug, warning
from rocketride import EVENT_TYPE

from . import credential_scrub
from .launcher.base import BoxSpec, Launch
from .task_channel import ChannelRefused, ChannelReply, register_channel_command
from .types import TaskError

if TYPE_CHECKING:
    from .task_control import TaskControl
    from .task_engine import TaskEngine
    from .task_server import TaskServer

T = TypeVar('T')

#: How many empty boxes a hosted server keeps waiting, where RR_NODE_BOX_READY says nothing
CONST_HOSTED_READY = 3

#: The stand-in's limits (``standin.LIMITS``) an operator may set, each by RR_NODE_BOX_<NAME>
CONST_STANDIN_LIMITS = ('calls', 'quiet', 'longest', 'drain')

#: The settings where a zero cannot work: every start, or every message, would fail. One there counts as unset
CONST_NEVER_ZERO = ('start_timeout', 'max_output', 'max_request_output')

#: Seconds ``nodebox.wait`` holds its answer back, so that a start is not asked about again and again, and how many of
#: one engine's questions are held at once, about starts and about what ended a box each: the others are answered at
#: once, and its channel stays free
CONST_WAIT_SECONDS = 4.0
CONST_WAITS_HELD = 3

#: After a start that failed, the same caller, node and configuration get no new box for this long, doubling
CONST_BACKOFF, CONST_BACKOFF_MOST = 5.0, 60.0

#: Seconds a stopping server waits for its boxes to end, and a box that was told to end before it is told again
CONST_STOP_SECONDS = 10.0
CONST_END_SECONDS = 30.0

#: Seconds the last reading of a box's CPU may take before the box is ended without it
CONST_LAST_READING_SECONDS = 3.0

#: Seconds what ended a box is remembered for a stand-in that has not asked yet
CONST_REMEMBERED = 600.0

#: What a stand-in may give as the reason of a drop
CONST_DROPS = ('idle', 'ended', 'stuck', 'start_failed', 'lost')

_NOT_STARTED = "The custom node's container could not be started. Try again in a few minutes."
_DELETED = 'This version of the custom node was deleted. Start the pipeline again.'


def _setting(name: str, default: float) -> float:
    """``RR_NODE_BOX_<NAME>``, where that is a number above zero, or a zero that can work; else ``default``."""
    try:
        value = float(os.environ.get(f'RR_NODE_BOX_{name.upper()}', ''))
    except ValueError:
        return default
    least = 1 if name in CONST_NEVER_ZERO else 0
    return value if least <= value < float('inf') else default


class NotLoaded(RuntimeError):
    """The box runs and the node could not be put in it; the message is the box's own, before any of the node's code ran."""


@dataclass(eq=False)
class NodeBox:
    """One box from its start to its end. ``control`` is None until somebody takes it."""

    box_id: str
    #: The server's and the stand-in's side of its link: a certificate, its key, and the box's own certificate
    certificate: str = field(repr=False)
    key: str = field(repr=False)
    theirs: str = field(repr=False)
    born: float = field(default_factory=time.monotonic)
    launching: Optional['asyncio.Task[Launch]'] = None
    launch: Optional[Launch] = None
    # Who has it
    engine: Optional['TaskEngine'] = None
    control: Optional['TaskControl'] = None
    held_back: Tuple[Any, ...] = ()  # what a failed start is remembered under
    taken: float = 0.0
    link_bytes: int = 0
    # How far it is
    ready: bool = False
    why: Optional[str] = None  # why it ends or ended, as it is counted
    said: str = ''  # the same in words for the caller
    told: float = 0.0  # when it was last told to end
    over: float = 0.0  # when it had ended
    reading: Optional['asyncio.Task[None]'] = None  # the last reading of its CPU, before it is ended
    changed: asyncio.Event = field(default_factory=asyncio.Event, repr=False)  # ready, or on its way out
    ended: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    #: What the node printed, as its stand-in passed it on (``nodebox.output``)
    output: asyncio.StreamReader = field(default_factory=asyncio.StreamReader, repr=False)

    @property
    def address(self) -> Tuple[str, int]:
        """Where to dial its host."""
        host, _, port = self.launch.address.rpartition(':')
        return host.strip('[]'), int(port)


class NodeBoxes:
    """The boxes of one server. Everything here runs on the server's loop, but for the link, which has threads."""

    def __init__(self, server: 'TaskServer') -> None:
        """
        Start with none.

        Args:
            server: The task server the boxes work for.
        """
        self._server = server
        self._waiting: List[NodeBox] = []  # empty, for whoever comes next; the oldest first
        self._taken: Dict[str, NodeBox] = {}  # by id, until the stand-in has let go of it
        self._running: Set[NodeBox] = set()  # every box that has not ended, of either kind
        self._failed: Dict[Tuple[Any, ...], Tuple[float, float]] = {}  # -> (no new box before, the wait after that)
        self._held: Dict[tuple, int] = {}  # (engine's id(), lost) -> how many of its waits of that kind are held
        self._works: Set['asyncio.Task[Any]'] = set()
        self._no_refill_before = 0.0
        self._stopping = False
        self._threads = ThreadPoolExecutor(max_workers=64, thread_name_prefix='node-box')

    # ---- what a stand-in asks ----

    async def take(self, engine: 'TaskEngine', arguments: Mapping[str, Any]) -> ChannelReply:
        """
        Lend a box, and start putting the node in it.

        Args:
            engine: The engine whose stand-in asks.
            arguments: ``correlationId`` (absent for engine-level work), ``node`` (the component's id, as the engine
                names it) and ``settings`` (a digest of its configuration).

        Returns:
            ``{box, limits, owner}``.

        Raises:
            ChannelRefused: With the sentence the caller is told.
        """
        control, caller = _asker(engine, arguments)
        node = _box_node(engine, arguments.get('node'))
        held_back = (
            control.key,
            str(getattr(caller, 'userId', '') or ''),
            str(((getattr(caller, 'organization', None) or {}) if caller else {}).get('id') or ''),
            str(node.get('nodeId') or ''),
            str(node.get('version') or ''),
            str(arguments.get('settings') or ''),
        )
        left = self._failed.get(held_back, (0.0, 0.0))[0] - time.monotonic()
        if left > 0:
            raise ChannelRefused(f'the custom node failed to start a moment ago: try again in {left:.0f} s')
        if self._stopping:
            raise ChannelRefused('the server is stopping')

        # From here to the end nothing is awaited: the place is taken with the box
        box = next((box for box in self._waiting if self._usable(box)), None)
        box_id = box.box_id if box else _new_id()

        async def stop(why: str) -> None:
            if box_id in self._taken:
                self.end(self._taken[box_id], why)

        try:
            self._server._require_node_box_room(control, box_id, stop)
            if box:
                self._waiting.remove(box)
            else:
                try:
                    box = self._new(box_id)
                except BaseException:  # no runtime for custom nodes on this server, or no box could be made
                    self._server.node_box_ended(control, box_id, 0.0, 'start_failed')
                    raise
        except TaskError as e:
            raise ChannelRefused(str(e)) from e
        box.engine, box.control, box.held_back, box.taken = engine, control, held_back, time.monotonic()
        self._taken[box.box_id] = box
        self._work(self._bring(box, node))
        self.refill()
        limits = {name: _setting(name, -1) for name in CONST_STANDIN_LIMITS}
        limits = {name: value for name, value in limits.items() if value > 0}
        limits['idle'] = _setting('idle', CONST_NODE_BOX_IDLE)
        limits['start'] = _setting('start_timeout', CONST_NODE_BOX_START_TIMEOUT)
        limits['output'] = int(_setting('max_output', CONST_NODE_BOX_MAX_OUTPUT))
        limits['total'] = int(_setting('max_request_output', CONST_NODE_BOX_MAX_REQUEST_OUTPUT))
        limits['log'] = int(_setting('log_bytes', CONST_NODE_BOX_LOG_BYTES))
        # Whose it is: the stand-in counts the engine's threads that one account's boxes hold
        owner = str(getattr(getattr(control, 'billing', None), 'org_id', None) or '')
        return ChannelReply(body={'box': box.box_id, 'limits': limits, 'owner': owner})

    async def wait(self, engine: 'TaskEngine', arguments: Mapping[str, Any]) -> ChannelReply:
        """
        Say how far a box is, within ``CONST_WAIT_SECONDS``.

        Args:
            engine: The engine whose stand-in asks; it is told of its own boxes only.
            arguments: ``box``, and ``lost`` after a connection to it was lost: the answer is then what ended it.
        """
        box = self._of(engine, arguments)
        if box is None:
            return ChannelReply(body={'state': 'failed', 'why': ''})
        lost = bool(arguments.get('lost'))
        change = box.ended if lost else box.changed
        held = (id(engine), lost)  # what ended a box is not answered early because the engine's starts are waiting
        if not change.is_set() and self._held.get(held, 0) < CONST_WAITS_HELD:
            self._held[held] = self._held.get(held, 0) + 1
            try:
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(change.wait(), CONST_WAIT_SECONDS)
            finally:
                self._held[held] -= 1
                if not self._held[held]:
                    del self._held[held]
        if box.why or lost:
            return ChannelReply(body={'state': 'failed', 'why': box.said})
        if not box.ready:
            return ChannelReply(body={'state': 'starting'})
        host, port = box.address
        link = {'certificate': box.certificate, 'key': box.key, 'theirs': box.theirs}
        return ChannelReply(body={'state': 'ready', 'host': host, 'port': port, **link})

    async def drop(self, engine: 'TaskEngine', arguments: Mapping[str, Any]) -> ChannelReply:
        """
        End a box its stand-in gives up, and forget it.

        Args:
            engine: The engine whose stand-in asks.
            arguments: ``box``, ``why`` (``CONST_DROPS``) and ``bytes`` (what crossed its link).
        """
        box = self._of(engine, arguments)
        if box is not None:
            why, sent = arguments.get('why'), arguments.get('bytes')
            box.link_bytes += sent if type(sent) is int and sent >= 0 else 0
            if why == 'start_failed':
                self._note_failure(box)
            elif why in ('idle', 'ended'):
                self._failed.pop(box.held_back, None)
            self.end(box, why if why in CONST_DROPS else 'ended')
            del self._taken[box.box_id]
            # Answered once its CPU was read: the stand-in then closes the connection, and the box ends by itself
            if box.reading is not None:
                await asyncio.wait({box.reading}, timeout=CONST_LAST_READING_SECONDS)
        return ChannelReply(body={})

    async def output(self, engine: 'TaskEngine', arguments: Mapping[str, Any]) -> ChannelReply:
        """
        Take what a box's node printed, for its caller's log. It comes over the link: a box's own output holds none.

        Args:
            engine: The engine whose stand-in passes it on.
            arguments: ``box`` and ``text``.
        """
        box, text = self._of(engine, arguments), arguments.get('text')
        if box is not None and isinstance(text, str) and box.launch is not None and box.launch.returncode is None:
            box.output.feed_data(text.encode('utf-8', 'replace'))
        return ChannelReply(body={})

    def _of(self, engine: 'TaskEngine', arguments: Mapping[str, Any]) -> Optional[NodeBox]:
        box = self._taken.get(str(arguments.get('box') or ''))
        return box if box is not None and box.engine is engine else None

    # ---- a box's life ----

    def _new(self, box_id: str) -> NodeBox:
        """Start an empty box; its container is made behind the caller, who may not await."""
        from ai.nodebox import wire

        launcher = self._server.custom_node_launcher()
        ours, theirs = wire.identity(), wire.identity()
        box = NodeBox(box_id, *ours, theirs[0])
        said = {'certificate': theirs[0], 'key': theirs[1], 'pipeline': ours[0]}
        said['seconds'] = _setting('ready_seconds', CONST_NODE_BOX_READY_SECONDS)
        spec = BoxSpec(box.box_id, json.dumps(said).encode() + b'\n', scrub=lambda text: self._scrubbed(box, text))
        self._running.add(box)
        box.launching = self._work(self._live(box, launcher.start_box(spec)))
        return box

    async def _live(self, box: NodeBox, start: Awaitable[Launch]) -> None:
        """Start a box's container, and see it to its end, whatever ends it."""
        readers: List['asyncio.Task[None]'] = []
        try:
            try:
                launch = await asyncio.wait_for(start, _setting('start_timeout', CONST_NODE_BOX_START_TIMEOUT))
            except Exception as e:
                warning(
                    f'[custom-node] box {box.box_id} did not start: {type(e).__name__}: {self._scrubbed(box, str(e))}'
                )
                self._no_refill_before = time.monotonic() + CONST_BACKOFF_MOST
                self.end(box, 'start_failed', _NOT_STARTED)
                return
            box.launch = launch
            readers = [
                asyncio.ensure_future(self._relay(box, stream))
                for stream in (launch.process.stdout, launch.process.stderr, box.output)
                if stream is not None
            ]
            if box.why:  # given up while it started
                self._kill(box)
            code = await launch.wait()
            box.output.feed_eof()
            if box.why is None:
                await self._explain(box, code)
            if readers:  # what it wrote last
                await asyncio.wait(readers, timeout=1)
        finally:
            for reader in readers:
                reader.cancel()
            if box.launch is not None:
                try:
                    await box.launch.cleanup()
                except Exception as e:  # the runtime keeps it among its leftovers and tries again
                    warning(f'[custom-node] box {box.box_id} could not be removed: {e}')
            self.end(box, 'server_stop' if self._stopping else 'lost')
            self._over(box)

    async def _explain(self, box: NodeBox, code: int) -> None:
        """Why a box ended that nobody told to end."""
        from ai.nodebox.wire import CUT

        lost = box.launch.lost
        metrics = getattr(box.engine, '_task_metrics', None)
        if metrics is not None and box.control is not None and not lost and box.engine.is_live:
            # It ended by itself, whatever code it chose, so nothing read it last: the time since its last reading
            # is counted in full. The boxes of an engine that stops were read as it was told to
            metrics.bill_box_unread(box.box_id, _cpus())
        if code in (137, -9) and await box.launch.oom_killed():
            memory = os.environ.get('RR_NODE_BOX_MEMORY', '').strip() or CONST_NODE_BOX_MEMORY
            self.end(box, 'oom', f'the custom node ran out of memory (its limit is {memory})')
        elif lost:
            self.end(box, 'lost')
        elif code == 0 or box.control is None:  # it was ended as usual, or nobody took it in time
            self.end(box, 'ended')
        elif code == CUT:
            self.end(box, 'engine_gone')
        else:
            self.end(box, f'exit:{code}', f'the custom node ended while it was in use (exit code {code})')

    async def _bring(self, box: NodeBox, node: Mapping[str, Any]) -> None:
        """Put the node in a box that was just taken, and let its stand-in know."""
        try:
            async with asyncio.timeout(_setting('start_timeout', CONST_NODE_BOX_START_TIMEOUT)):
                while box.launch is None and box.why is None:
                    await asyncio.sleep(0.02)
                if box.why is None:
                    self._meter(box)
                    await self._send_bundle(box, node)
        except NotLoaded as e:
            self._start_failed(box, f'The custom node could not be loaded: {e}'[:500])
        except TimeoutError:
            self._start_failed(box, 'The custom node did not start in time. Try again in a few minutes.')
        except Exception as e:
            from ai.account.store import StorageNotFoundError

            if box.why is None:
                warning(f'[custom-node] box {box.box_id} got no node: {type(e).__name__}: {e}')
            # A version may be deleted while a pipeline built with it sleeps: trying again never helps
            self._start_failed(box, _DELETED if isinstance(e, StorageNotFoundError) else _NOT_STARTED)
        else:
            if box.why is None:
                box.ready = True
                box.changed.set()
            elif box.why == 'start_failed':  # its container never started
                self._note_failure(box)

    async def _send_bundle(self, box: NodeBox, node: Mapping[str, Any]) -> None:
        """Send the node's bundle over the box's link, on a connection that is closed after it."""
        from ai.account.node_bundle import read_bundle
        from ai.nodebox import wire
        from ai.nodebox.host.bundled import FORMAT

        channel = None
        greeting = self._threads.submit(_greet, box)
        try:
            channel = await asyncio.wrap_future(greeting)

            async def call(method: str, argument: Any) -> Any:
                try:
                    return await self._thread(lambda: channel.call(method, [argument]))
                except (wire.Lost, wire.Stuck, wire.Malformed):
                    raise
                except Exception as e:  # the box's own words: it has the bundle at most, and none of its code has run
                    raise NotLoaded(str(e)) from e

            sent = node['box']
            await call('bundle', {'sha256': sent['sha256'], 'size': sent['size'], 'format': FORMAT})
            whole = False
            async for data in read_bundle(node):
                for start in range(0, len(data), wire.PIECE):
                    whole = await call('piece', data[start : start + wire.PIECE])
            if whole is not True:
                raise NotLoaded('its files did not arrive whole')
        finally:
            if channel is not None:
                channel.close()
            else:
                # Given up while the thread still dials: a connection it makes after this is closed there
                greeting.add_done_callback(_close_late)

    def end(self, box: NodeBox, why: str, said: str = '') -> None:
        """
        Tell a box to end; it is counted once it has. The first reason given is the one that counts.

        Args:
            box: The box.
            why: ``idle``, ``ended``, ``stuck``, ``oom``, ``exit:<n>``, ``lifetime``, ``start_failed``,
                ``engine_gone``, ``policy``, ``hours``, ``server_stop`` or ``lost``.
            said: The same for the caller whose request it fails, if there is one.
        """
        if box.why is None:
            box.why, box.said = why, said or _SAID.get(why, '')
            box.changed.set()
            self._server.node_box_ending(box.box_id)
            if box in self._waiting:
                self._waiting.remove(box)
            metrics = getattr(box.engine, '_task_metrics', None)
            if metrics is not None and box.launch is not None and box.launch.returncode is None:
                box.reading = self._work(self._read_and_kill(box, metrics))
                return
        # Told again while its last reading is under way: the reading ends it, within its few seconds. Ended
        # under it, the container would be gone before it was read
        if box.reading is None or box.reading.done():
            self._kill(box)

    async def read(self, engine: 'TaskEngine') -> None:
        """
        Read the CPU of an engine's boxes once more, before the engine is told to stop.

        Its stand-ins give their boxes up as it stops, and may no longer reach the server then.

        Args:
            engine: The engine that is about to stop.
        """
        metrics = getattr(engine, '_task_metrics', None)
        boxes = [box for box in self._taken.values() if box.engine is engine and box.why is None and box.launch]
        if metrics is None or not boxes:
            return
        readings = asyncio.gather(*(metrics.read_box(box.box_id) for box in boxes), return_exceptions=True)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(readings, CONST_LAST_READING_SECONDS)

    async def _read_and_kill(self, box: NodeBox, metrics: Any) -> None:
        """End a box after one last reading of its CPU: the count ends where the container does."""
        # A last reading that does not come leaves the time since the one before unread: it is counted in full then,
        # as for a box that ended by itself. Not as its engine stops: its boxes were read as it was told to
        unread = _cpus() if box.engine.is_live else None
        try:
            await asyncio.wait_for(metrics.read_box(box.box_id, unread), CONST_LAST_READING_SECONDS)
        except Exception as e:
            debug(f'[custom-node] box {box.box_id} was not read as it ended: {type(e).__name__}')
        finally:
            self._kill(box)

    def _kill(self, box: NodeBox) -> None:
        if box.launch is not None and box.launch.returncode is None and not box.ended.is_set():
            box.told = time.monotonic()
            with contextlib.suppress(ProcessLookupError):
                box.launch.kill()

    def _over(self, box: NodeBox) -> None:
        """A box has ended: count it, and give its place back once its container is gone."""
        box.over = time.monotonic()
        box.ended.set()
        self._running.discard(box)
        metrics = getattr(box.engine, '_task_metrics', None)
        if metrics is not None:
            metrics.end_box(box.box_id)
        seconds = box.over - box.taken if box.taken else 0.0
        launch, link_bytes = box.launch, box.link_bytes or None
        self._server.node_box_ended(box.control, box.box_id, seconds, box.why, link_bytes, launch is not None)
        if launch is not None:
            # Its place on the server stays taken until its container is gone: now, unless the runtime could not
            # remove it and goes on trying
            launch.when_removed(lambda: self._server.node_box_removed(box.box_id))

    def _start_failed(self, box: NodeBox, said: str) -> None:
        if box.why in (None, 'start_failed'):
            self._note_failure(box)
        self.end(box, 'start_failed', said)

    def _note_failure(self, box: NodeBox) -> None:
        """Hold back the next start of the same caller, node and configuration, once per box. The error is not kept."""
        if not box.held_back:
            return
        now = time.monotonic()
        self._failed = {key: kept for key, kept in self._failed.items() if kept[0] + CONST_BACKOFF_MOST > now}
        wait = self._failed.get(box.held_back, (0.0, CONST_BACKOFF))[1]
        self._failed[box.held_back] = now + wait, min(wait * 2, CONST_BACKOFF_MOST)
        box.held_back = ()

    # ---- the ready list, the cleanup pass and the stop ----

    def _wanted(self) -> int:
        from .task_engine import _is_saas_engine
        from .task_server import _node_box_limit

        if not self._server._starts_boxes():  # its custom nodes run in their task's own container: nobody takes one
            return 0
        wanted = int(_setting('ready', CONST_HOSTED_READY if _is_saas_engine() else CONST_NODE_BOX_READY))
        # Never more than may run for callers at once: each waiting one is a container too
        return min(wanted, _node_box_limit())

    def _usable(self, box: NodeBox, share: float = 0.95) -> bool:
        """Whether a waiting box has some of its time left: it ends by itself after ``ready_seconds``."""
        age = time.monotonic() - box.born
        return box.why is None and age < share * _setting('ready_seconds', CONST_NODE_BOX_READY_SECONDS)

    def refill(self) -> None:
        """Start as many empty boxes as are missing. One near its end is replaced before it goes."""
        if self._stopping or time.monotonic() < self._no_refill_before:
            return
        try:
            for _ in range(self._wanted() - sum(self._usable(box, 0.8) for box in self._waiting)):
                self._waiting.append(self._new(_new_id()))
        except Exception as e:  # no runtime: each run with a custom node says so itself
            debug(f'[custom-node] No box is kept ready: {e}')

    def cleanup(self) -> None:
        """End what has no reason to run any more, and keep the ready list full; the server's cleanup pass calls it."""
        now = time.monotonic()
        lifetime = _setting('max_lifetime', CONST_NODE_BOX_MAX_LIFETIME)
        for box in list(self._running):
            if box.why is not None:
                if box.told and now - box.told > CONST_END_SECONDS:
                    self._kill(box)
            elif box.engine is not None and box.engine.is_task_complete():
                self.end(box, 'engine_gone')
            elif box.control is not None and now - box.taken > lifetime:
                self.end(box, 'lifetime')
            elif box.control is None and not self._usable(box, 1.1):
                self.end(box, 'ended')
        for box in list(self._taken.values()):
            if box.ended.is_set() and (box.engine.is_task_complete() or now - box.over > CONST_REMEMBERED):
                del self._taken[box.box_id]
        self.refill()

    async def stop(self) -> None:
        """End every box as the server stops, and wait for that a moment."""
        self._stopping = True
        running = list(self._running)
        for box in running:
            self.end(box, 'server_stop')
            if box.launch is None and box.launching is not None:
                box.launching.cancel()  # its start gives back what it took
        lives = {box.launching for box in running if box.launching is not None}
        if lives:
            _, left = await asyncio.wait(lives, timeout=CONST_STOP_SECONDS)
            if left:
                warning(f'[custom-node] {len(left)} boxes had not ended when the server stopped')
        for work in list(self._works):
            work.cancel()
        self._threads.shutdown(wait=False, cancel_futures=True)

    # ---- small things ----

    def _work(self, work: Awaitable[T]) -> 'asyncio.Task[T]':
        task = asyncio.ensure_future(work)
        self._works.add(task)
        task.add_done_callback(self._works.discard)
        return task

    def _thread(self, call: Callable[[], T]) -> Awaitable[T]:
        return asyncio.get_running_loop().run_in_executor(self._threads, call)

    def _meter(self, box: NodeBox) -> None:
        """Have the box's CPU counted for the control it works for."""
        metrics = getattr(box.engine, '_task_metrics', None)
        if metrics is not None:
            # With the cores a box may use and its age: what is read of it is held to what those could do
            sampler, age = box.launch.metrics().get('sampler'), time.monotonic() - box.born
            metrics.add_box(box.box_id, sampler, box.control.key, _cpus(), age)

    def _scrubbed(self, box: NodeBox, text: str) -> str:
        """``text`` without the values of the control the box works for; the box was started before it had one."""
        return credential_scrub.mask_cut(text, [box.control.key]) if box.control is not None else text

    async def _relay(self, box: NodeBox, stream: asyncio.StreamReader) -> None:
        """What the box writes goes to its control's console and run log, up to a limit."""
        from .custom_node_control import relay_box_log

        async def say(line: str) -> None:
            if box.control is None:
                debug(f'[custom-node] box {box.box_id}: {line}')
                return
            event = box.engine.build_event('output', body={'category': 'console', 'output': f'{line}\n'})
            with contextlib.suppress(Exception):
                await box.engine._forward_task_event(
                    EVENT_TYPE.OUTPUT, event, to_holders=True, target_keys={box.control.key}
                )

        limit = int(_setting('log_bytes', CONST_NODE_BOX_LOG_BYTES))
        await relay_box_log(stream, lambda text: self._scrubbed(box, text), say, limit)


#: What the caller of a request reads when its box ended for one of these reasons
_SAID = {
    'lifetime': 'the custom node had run for as long as one may and was stopped: send the request again',
    'policy': 'custom nodes were switched off for this account while the request ran',
    'hours': 'the hours custom nodes may run for this account today were used up while the request ran',
    'server_stop': 'the server is stopping',
    'start_failed': _NOT_STARTED,
}


def _cpus() -> float:
    """The CPUs a box may use: ``RR_NODE_BOX_CPUS``, as its runtime limits it."""
    try:
        return float(os.environ.get('RR_NODE_BOX_CPUS', '').strip() or CONST_NODE_BOX_CPUS)
    except ValueError:
        return 1.0


def _new_id() -> str:
    return f'rr-box-{uuid.uuid4().hex[:12]}'


def _close_late(greeting: 'Future[Any]') -> None:
    """Close the connection of a ``_greet`` nobody waits for any more, if it made one."""
    if not greeting.cancelled() and greeting.exception() is None:
        greeting.result().close()


def _greet(box: NodeBox) -> Any:
    """
    The server's one connection to a box, tried until its host listens. Run on a thread.

    A box that proves another key is not tried again.
    """
    from ai.nodebox import wire

    def nothing(method: str, *_: Any) -> None:
        raise wire.NotForwarded(method)

    link = wire.link(box.certificate, box.key, box.theirs, False)
    end = time.monotonic() + _setting('start_timeout', CONST_NODE_BOX_START_TIMEOUT)
    while box.why is None and time.monotonic() < end:
        try:
            channel = wire.Channel(wire.secure(socket.create_connection(box.address, 5), link, False), nothing)
        except OSError:
            # A port may accept before the host listens behind it, and closes the connection then
            time.sleep(0.02)
            continue
        channel.limit(end - time.monotonic())
        channel.takes = wire.PIECE  # its answers are a word long
        return channel
    raise wire.Lost('the box ended, or did not listen in time')


def _asker(engine: 'TaskEngine', arguments: Mapping[str, Any]) -> Tuple['TaskControl', Any]:
    """
    The control and the caller of the request that asks, from the server's own record of it (``credential.get``'s rule).

    Raises:
        ChannelRefused: The engine holds no such request, or engine-level work on it belongs to no one control.
    """
    from .node_credentials import _control_of

    try:
        return _control_of(engine, arguments)
    except ChannelRefused:
        if arguments.get('correlationId'):
            raise ChannelRefused('the request that needs the custom node has ended') from None
        raise ChannelRefused('the custom node cannot start: the server cannot tell whose it would be') from None


def _box_node(engine: 'TaskEngine', component: Any) -> Dict[str, Any]:
    """
    The version of the node a stand-in stands for: the one its engine was built with.

    Args:
        engine: The engine.
        component: The component's id, as the engine names it.

    Raises:
        ChannelRefused: The component is none of the engine's custom nodes that run in boxes.
    """
    nodes = getattr(engine, 'box_nodes', None) or {}
    for one in (engine._pipeline or {}).get('components') or []:
        if component and str(one.get('id') or '') == component:
            node = nodes.get(str(one.get('provider') or '').lower())
            if node is not None:
                return node
    raise ChannelRefused('this pipeline has no such custom node')


async def _take(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    return await task._server.node_boxes.take(task, arguments)


async def _wait(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    return await task._server.node_boxes.wait(task, arguments)


async def _drop(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    return await task._server.node_boxes.drop(task, arguments)


async def _output(task: 'TaskEngine', arguments: Dict[str, Any], data: Optional[bytes]) -> ChannelReply:
    return await task._server.node_boxes.output(task, arguments)


register_channel_command('nodebox.take', _take)
register_channel_command('nodebox.wait', _wait)
register_channel_command('nodebox.drop', _drop)
register_channel_command('nodebox.output', _output)
