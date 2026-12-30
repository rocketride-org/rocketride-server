"""
The stand-in for a custom node that runs in a container of its own, a box.

It takes the node's place in the engine: every hook the engine calls runs in the box, and every call the node makes on
its ``self.instance`` runs here. The published folder of such a node holds its services.json, ``box.json`` and::

    IGlobal, IInstance = ai.nodebox.standin.make(folder)

The server owns the boxes (``modules/task/node_boxes.py``). The stand-in asks it over the task's channel: ``take`` lends
this IGlobal a box, ``wait`` says where it is once the node is in it, or what ended it, and ``drop`` gives it up. One
IGlobal (one caller, one node, one configuration) has a box of its own, which nobody else gets after it.

A box is given up ``idle`` seconds after the last open request ended. The next request gets a new one: ``beginGlobal``
runs again there, with the caller's connection as it is then. A request ends when the engine calls ``endInstance``,
which every stand-in has, and not when its object is freed: an error's traceback may hold that for long.
"""

import contextlib
import dataclasses
import hashlib
import json
import os
import socket
import threading
import time
import weakref
from functools import partial

import engLib
from rocketlib import CredentialRefused, IGlobalBase, IInstanceBase

from . import wire

#: What the server may set for a box, with the answer to ``take`` (RR_NODE_BOX_CALLS and so on): these are the defaults
LIMITS = {
    'calls': 32,  # calls in the box at once; the rest wait their turn
    'waiting': 16,  # calls of one IGlobal that wait as long as it takes, besides those that run
    'stall': 3,  # seconds the further ones wait after the box last began or ended a call; then they are refused
    'quiet': 600,  # seconds a call may neither answer nor call the engine: after that it is stuck
    'longest': 3600,  # seconds of one call in all; also beginGlobal, which may load a model
    'drain': 120,  # seconds the other calls in a box with a stuck one get to finish, and the node's endGlobal
    'idle': 60,  # seconds a box is kept after its last open request
    'start': 180,  # seconds for the box, and again for the node's own imports
    'output': 32 << 20,  # bytes of one message out of the box
    'total': 32 << 20,  # bytes one request takes out of the box, counted again from each object it opens
    'log': 256 << 10,  # bytes of what the node prints that are passed on
}
WAIT_SLACK_SECONDS = 30  # the server ends a start that takes too long; this only covers a server that does not answer
CONNECT_SECONDS = 20
HEARD = 2 << 20  # bytes of one message of what the node printed: the host sends 256 KB at a time
LOST = 'the connection to the custom node was lost'
_MAX_LOG = 8192

#: The calls that run or wait as long as it takes, in every box of one account in this engine: each holds one of the
#: engine's 64 threads, which all its callers share. At most HELD for an account, so that its nodes which hang leave
#: the other callers their threads
HELD = 48
_held, _gate = {}, threading.Condition()
#: The places this thread holds. A call that goes on into the pipeline's next custom node runs on the thread of the
#: first, so it is counted once for the account, however many nodes it is inside
_mine = threading.local()


def current(handle):
    """
    The object open on this request's pipe, or None. The only place the stand-in reaches an engine object record.

    Never the node's own pointer to it (``handle.currentObject``), which may still be set after an ``open`` that
    raised or a ``close`` that was taken over, when the object is gone. The pipe clears its own on every path and
    keeps the object alive until it does. The node's is only asked whether it is set, which
    reads nothing of the object, so a node that was never opened sees None, as in the engine.
    """
    if handle.currentObject is None:
        return None
    return handle.pipe.currentObject


def _plain(value):
    """Read-only values (a caller's parameters, a connection) as plain JSON values."""
    if hasattr(value, 'items'):
        return {name: _plain(item) for name, item in value.items()}
    return [_plain(item) for item in value] if isinstance(value, tuple) else value


def grant(server, kind):
    """
    The server's answer for the node's connection, as the wire carries it to the node; None when it declares none.

    The one place the stand-in asks. ``kind`` is the type the node's services.json declares, never a word from the
    container, and rocketlib names the node and the binding as the engine wrote them, so the server answers as it
    would a node in the engine: this caller's connection, or its refusal. A refusal is fixed text and goes to the
    node too, which raises it where it asks. The answer is returned and kept nowhere here; nothing logs it.

    Args:
        server: ``self.server`` of the stand-in's IGlobal (in beginGlobal) or of its IInstance.
        kind: The declared connection type.
    """
    if not kind:
        return None
    try:
        return {'type': kind, 'body': _plain(server.credentials(kind))}
    except CredentialRefused as e:
        return {'type': kind, 'refused': [e.code, str(e)]}


def _run_for_node(handle, method, args, kwargs, frame, ask=None):
    """Run a call the node made on its ``self.instance``, on the engine's own handle."""
    if method == wire.CREDENTIALS:
        if ask is None or args or kwargs:  # only from an IInstance, and never with a type, a node or a caller
            raise wire.NotForwarded(method)
        return ask()
    if method == wire.PATH:
        obj = current(handle)
        if obj is None:
            raise RuntimeError('path: no object is open on this request')
        return obj.path if obj.hasPath else ''
    if method in wire.READS:
        return getattr(handle, method)
    if method in wire.LOGS:  # into the job log, as the node's own warning() and error() are in the engine
        return getattr(engLib, method.partition('.')[2])(*(str(part)[:_MAX_LOG] for part in args[:8]))
    if method not in wire.FORWARDED:
        raise wire.NotForwarded(method)
    return getattr(handle, method)(*args, **kwargs)


def _ask(command, **arguments):
    """
    Ask the server over the task's channel, as the node's doors do. Not on the data server's own loop.

    Raises:
        RuntimeError: The refusal, in the server's words.
    """
    from rocketlib.doors import DoorError, _send

    try:
        return _send(command, arguments)[0]
    except DoorError as e:
        raise RuntimeError(str(e).removeprefix(f'{command}: ')) from None


class Box:
    """
    One box the server lent to an IGlobal.

    Args:
        node: The component's id, as the engine names it.
        binding: The request that asks (its ``correlationId``); '' for engine-level work.
        settings: A digest of the node's configuration: the server holds back a start that has just failed with it.

    Raises:
        RuntimeError: The server refused one, in its words.
    """

    host = port = link = None

    def __init__(self, node, binding, settings):
        who = {'correlationId': binding} if binding else {}
        said = _ask('nodebox.take', node=node, settings=settings, **who)
        self.name, self.limits = said['box'], {**LIMITS, **(said.get('limits') or {})}
        self.owner = str(said.get('owner') or '')  # the account its boxes are counted with
        self.tally = [0, 0]  # bytes over all its connections (wire.Channel.tally)
        self._why, self._asking = None, threading.Lock()

    def wait(self):
        """Wait until the server has put the node in it; raises with the reason when that failed."""
        end = time.monotonic() + self.limits['start'] + WAIT_SLACK_SECONDS
        while time.monotonic() < end:
            asked = time.monotonic()
            said = _ask('nodebox.wait', box=self.name)
            if said['state'] == 'ready':
                self.host, self.port = said['host'], said['port']
                self.link = wire.link(said['certificate'], said['key'], said['theirs'], False)
                return
            if said['state'] == 'failed':
                raise RuntimeError(said.get('why') or 'the custom node could not be started')
            # The server holds its answer back for a few of an engine's starts; the others ask less often
            time.sleep(0.05 if time.monotonic() - asked > 0.5 else 0.5)
        raise RuntimeError('the custom node did not start in time')

    def dial(self, serve, busy=True):
        """
        One more connection to it, with the limits of a request's calls.

        Args:
            serve: Runs what the node calls on this connection.
            busy: A call is under way in the box. A node busy in one long call answers no handshake meanwhile, so it
                gets as long as a call may be quiet; a box with no call in it gets a moment, and is then taken as gone.
        """
        sock = socket.create_connection((self.host, self.port), CONNECT_SECONDS)
        sock = wire.secure(sock, self.link, False, self.limits['quiet'] if busy else wire.LINK_SECONDS)
        channel = wire.Channel(sock, serve)
        channel.limit(self.limits['quiet'], self.limits['longest'])
        channel.takes, channel.tally = self.limits['output'], self.tally
        return channel

    def hear(self):
        """
        Pass what the node prints to the server, which writes it to this caller's log. On a thread, until the box ends.

        It crosses the link and not the container's own output, where a key the node printed would be kept.
        """
        left, channel = self.limits['log'], None

        def said(method, args, kwargs, frame):
            nonlocal left
            if method != 'output' or left <= 0:  # nothing more is read from it
                channel.close()
                raise wire.NotForwarded(method)
            text = str(args[0])[:left]
            left -= len(text)
            if text:
                _ask('nodebox.output', box=self.name, text=text)

        try:
            channel = self.dial(said, False)
            channel.limit(None)
            # Every byte of it is counted, whatever it says it carries: a text takes a few bytes for each character
            channel.takes, channel.left = HEARD, [8 * left + HEARD]
            channel.call('output')
        except Exception:  # the box ended, or the server no longer knows it
            pass
        finally:
            if channel:
                channel.close()

    def why(self):
        """What ended it, in words for a person; asked once, after a connection to it was lost."""
        with self._asking:
            if self._why is None:
                try:
                    self._why = _ask('nodebox.wait', box=self.name, lost=True).get('why') or LOST
                except RuntimeError:
                    self._why = LOST
            return self._why

    def drop(self, why):
        """Give it up. Never raises: the server also ends the boxes of an engine that is gone."""
        with contextlib.suppress(Exception):
            _ask('nodebox.drop', box=self.name, why=why, bytes=sum(self.tally))


class StandInGlobal(IGlobalBase):
    """The stand-in's IGlobal: it holds the box and the connection that keeps the node's own IGlobal alive."""

    HOOKS = ()  #: the hooks the real IInstance has, listed when the node was published
    _box = None
    _channel = None
    _limits = LIMITS
    _owner = ''  #: the account whose boxes this IGlobal's are counted with
    kind = None  #: the connection type the node's services.json declares, as the engine read it

    def beginGlobal(self):
        declared = (engLib.getServiceDefinition(self.glb.logicalType) or {}).get('credentials')
        self.kind = declared.get('type') if isinstance(declared, dict) else None
        self._starting = threading.Lock()
        self._running, self._holds, self._moved, self._dialed = 0, 0, time.monotonic(), time.monotonic()
        self._inside = threading.local()
        self._retired = []
        # Held for a moment only, and by a thread that may hold it already: a request's end is seen by the collector
        self._counting, self._open, self._timer = threading.RLock(), 0, None
        # Asked here, while the engine names the request that builds this caller's IGlobal, as a node in the engine asks
        self._start(grant(self.server, self.kind), getattr(self, '_rr_binding', None) or '')
        self._rest()

    def endGlobal(self):
        with self._counting:
            self._end_rest()
        try:
            if self._channel and not self._channel.closed:
                # Not the hour a call may take: the box is given up after it, and another caller may be waiting
                self._channel.limit(self._limits['drain'], self._limits['drain'])
                self._channel.call('endGlobal')
        finally:
            with self._counting:
                channel, box, self._channel, self._box = self._channel, self._box, None, None
            retired, self._retired = self._retired, []

            def give_up():
                # The box ends with its connection, after the server was told, which reads its CPU once more while
                # it is there
                if box:
                    box.drop('ended')
                if channel:
                    channel.close()
                for timer, end in retired:
                    timer.cancel()
                    end()

            # Not waited for: a pipeline that stops may have no channel to the server any more, and the server has
            # read its boxes before it stopped it. They end with this process's connections
            threading.Thread(target=give_up, daemon=True).start()

    # ---- open requests ----

    def _rest(self):
        """Start the wait after which a box nobody uses is given up."""
        with self._counting:
            self._end_rest()
            if self._open or not self._box:
                return
            timer = self._timer = threading.Timer(self._limits['idle'], lambda: self._idle(timer))
            timer.daemon = True
            timer.start()

    def _end_rest(self):
        if self._timer:
            self._timer.cancel()
        self._timer = None

    def _idle(self, timer):
        """No request was open for the whole wait: end the node and give the box up. The next request gets a new one."""
        with self._starting:
            with self._counting:
                if self._timer is not timer:  # a request came, or the IGlobal ended
                    return
                self._timer = None
                channel, box, self._channel, self._box = self._channel, self._box, None, None
        if not box:
            return
        try:
            channel.limit(box.limits['drain'], box.limits['drain'])
            channel.call('endGlobal')
        except wire.Lost:
            pass
        except Exception as e:
            engLib.warning(f'endGlobal of a custom node that was not in use: {type(e).__name__}: {e}'[:_MAX_LOG])
        finally:
            box.drop('idle')
            channel.close()

    def request_over(self):
        """One request less is open (the engine ended its IInstance)."""
        with self._counting:
            self._open -= 1
            self._rest()

    def connect(self, handle, ask=None, binding=''):
        """
        Open a request: a connection for one IInstance. ``request_over`` ends it.

        A box that was given up, or that ended while nobody used it, is replaced here and the request is answered,
        late: nothing of the request had reached the node. A request that was using one fails, and is never sent a
        second time.

        Args:
            handle: The IInstance's ``self.instance``.
            ask: The IInstance's own ``grant``. A new box gets the connection as it is now, asked for this request:
                the stand-in kept no copy of the first answer.
            binding: The request's ``correlationId``.
        """
        with self._counting:
            self._open += 1
            self._end_rest()
        try:
            return self._connect(handle, ask, binding)
        except BaseException:
            self.request_over()
            raise

    def _connect(self, handle, ask, binding):
        if not self._starting.acquire(blocking=False):
            # Behind a start, or a handshake the box has not answered yet: a wait like the one for a turn. With no call
            # in the box it is a start, and as many may wait as the box will hold: it holds no more threads than its
            # calls will. A box that answers no handshake with a call in it may be hung
            since = time.monotonic()
            with self._queued(self._limits['waiting'] + (self._running or self._limits['calls'])) as sure:
                # The further ones wait while the box goes on answering handshakes, which a busy node does slowly
                while not self._starting.acquire(timeout=-1 if sure else 0.2):
                    if time.monotonic() - max(since, self._dialed) > self._limits['stall']:
                        raise RuntimeError(
                            'the custom node is busy (it is starting or answers slowly, and requests wait for it): '
                            'try again later'
                        )
        try:
            for last in (False, True):
                with self._counting:  # a call that lost the box lets go of both at once, on its own thread
                    channel, box = self._channel, self._box
                if channel is None or box is None or not channel.alive():
                    if box and self._running:
                        box.why()  # asked before the server forgets the box: the calls in it are told the same
                    self._drop('lost')
                    self._start(ask and ask(), binding)
                    box = self._box
                try:
                    made = box.dial(partial(_run_for_node, handle, ask=ask), self._running)
                    self._dialed = time.monotonic()
                    return made, box
                except wire.Refused:  # not the box the server lent: given up, and no second try
                    self._drop('lost')
                    raise
                except OSError as e:  # refused: it ended since the look above, before this request was sent
                    why = (last or self._running) and box.why()  # as above, before it is dropped
                    self._drop('lost')
                    if last:
                        raise wire.Lost(why) from e
        finally:
            self._starting.release()

    def _room(self, most):
        """Whether one more thread may be held for this IGlobal, of ``most`` (with ``_gate`` held)."""
        return self._holds < most and (getattr(_mine, 'places', 0) > 0 or _held.get(self._owner, 0) < HELD)

    def _hold(self, count):
        self._holds += count
        had = getattr(_mine, 'places', 0)
        _mine.places = had + count
        if not (had and _mine.places):  # this thread's first place, or its last
            _held[self._owner] = _held.get(self._owner, 0) + count

    @contextlib.contextmanager
    def _queued(self, most):
        """
        Count this thread among those that wait, for a turn or for the box to start.

        A call that runs or waits holds one of the engine's threads, which every caller shares. Those of one IGlobal
        that may hold one as long as it takes are ``most``, and in all the boxes of its account HELD: a node that
        hangs, or several of one account, never hold every thread. A thread is counted once for its account, however
        many of the pipeline's custom nodes its call has gone into.

        Args:
            most: How many this IGlobal may hold, the calls that run among them.

        Yields:
            Whether this one may. One that may not waits only while the box goes on: a burst is answered, and a box
            that hangs holds no more threads than those.
        """
        with _gate:
            sure = self._room(most)
            self._hold(sure)
        try:
            yield sure
        finally:
            with _gate:
                self._hold(-sure)
                _gate.notify_all()

    @contextlib.contextmanager
    def turn(self):
        """
        One of the box's ``calls`` places, for the length of a call; waits for one, counted as ``_queued`` counts.

        A call beyond those that may wait as long as it takes is refused once the box has neither begun nor ended a
        call for ``stall`` seconds. A call the engine makes from inside another, on its thread, is part of that one
        and takes no place.
        """
        calls, stall = self._limits['calls'], self._limits['stall']
        most = calls + self._limits['waiting']
        depth = getattr(self._inside, 'depth', 0)
        if not depth:
            with _gate:
                sure = self._room(most)
                self._hold(sure)
                try:
                    while self._running >= calls or not (sure or self._room(most)):
                        left = self._moved + stall - time.monotonic()
                        if not sure and left <= 0:
                            said = f'{self._running} calls are running and more are waiting'
                            if self._running < calls:
                                said = "the account's other custom nodes are using every place"
                            raise RuntimeError(f'the custom node is busy ({said}): try again later')
                        _gate.wait(None if sure else left)
                except BaseException:
                    self._hold(-sure)
                    raise
                self._hold(not sure)
                self._running += 1
                self._moved = time.monotonic()
        self._inside.depth = depth + 1
        try:
            yield
        finally:
            self._inside.depth = depth
            if not depth:
                with _gate:
                    self._running -= 1
                    self._hold(-1)
                    self._moved = time.monotonic()
                    _gate.notify_all()

    def stuck(self, box, error):
        """
        A call in the box went over its time limit, and Python cannot end the thread that runs it.

        The caller alone fails. Later requests get a new box; this one is given up at once when no other call is in
        it, else after ``drain`` seconds, which the others have to finish.

        Returns:
            The error to raise.
        """
        box._why = box._why or str(error)  # known here: the server is not asked what ended it
        channel = self._forget(box)
        if channel:

            def end():
                box.drop('stuck')
                channel.close()

            if self._running <= 1:  # this call's own place
                end()
                return error
            timer = threading.Timer(box.limits['drain'], end)
            timer.daemon = True
            timer.start()
            with self._counting:
                self._retired = [(old, stop) for old, stop in self._retired if old.is_alive()] + [(timer, end)]
        return error

    def lost(self, box):
        """
        A call's connection ended. The box is gone with it unless the node's own IGlobal still answers: then only
        that connection was closed, by its request's end or by a frame it could not read, and the others go on.

        Returns:
            The error to raise, which says why.
        """
        with self._counting:
            channel = self._channel if box is self._box else None
        if channel is not None and channel.alive(0.2):  # a box that ended closes both at once
            return wire.Lost()
        why = box.why()
        channel = self._forget(box)
        if channel:
            box.drop('lost')
            channel.close()
        return wire.Lost(why)

    def _forget(self, box):
        """
        Stop using a box, if it is still the one in use. Never waits for a start: a new box may be on its way.

        Returns:
            Its connection, for the caller to close; None when another box has taken its place.
        """
        with self._counting:
            if box is not self._box or self._channel is None:
                return None
            channel, self._channel, self._box = self._channel, None, None
            return channel

    def _start(self, granted, binding):
        """Get a box with the node in it and run the node's beginGlobal there."""
        glb = self.glb
        settings = json.dumps(wire.encode(glb.connConfig, []), sort_keys=True)
        names = ('id', 'name', 'logicalType', 'physicalType', 'capabilities', 'controlId', 'connConfig')
        hello = {'proto': wire.PROTO, 'glb': {**{name: getattr(glb, name) for name in names}, 'schema': self._schema()}}
        with contextlib.suppress(Exception):  # what DocMetadata(self) names as the document's node
            hello['glb']['nodeId'] = str(self.IEndpoint.endpoint.jobConfig['nodeId'])
        box = self._box = Box(str(glb.id), str(binding or ''), hashlib.sha256(settings.encode()).hexdigest())
        if not self._holds:  # the same at every start; never moved while calls are counted with it
            self._owner = box.owner
        self._limits, hello['most'] = box.limits, box.limits['output']
        from ai.common.utils import outbound

        if outbound.current():  # the operator's proxy and certificates: every client the node builds takes them
            hello['outbound'] = dataclasses.asdict(outbound.current())
        try:
            box.wait()
            threading.Thread(target=box.hear, daemon=True).start()
            try:
                channel = self._channel = box.dial(partial(_run_for_node, None), False)
            except OSError as e:  # only here: an OSError out of a call is the author's own
                raise wire.Lost() from e
            channel.limit(box.limits['start'])
            channel.left = [box.limits['total']]  # hello, beginGlobal and endGlobal answer a few words
            said = channel.call('hello', [hello])
            hooks = said.get('hooks') if isinstance(said, dict) else None
            if not isinstance(hooks, list) or sorted(map(str, hooks)) != sorted(self.HOOKS):
                raise RuntimeError(f'the custom node has the hooks {hooks} and was published with {list(self.HOOKS)}')
            channel.limit(box.limits['longest'])
            # The connection goes with beginGlobal, to the box that proved its key, and never in a setting
            channel.call('beginGlobal', [granted] if granted else [])
            self._moved = time.monotonic()  # the calls that waited for it come now, and may wait for a place
        except wire.Lost as e:
            why = box.why()
            self._drop('start_failed')
            raise wire.Lost(why) from e
        except BaseException:
            self._drop('start_failed')
            raise

    def _drop(self, why):
        with self._counting:
            channel, box, self._channel, self._box = self._channel, self._box, None, None
        if box:
            box.drop(why)
        if channel:
            channel.close()


#: Hooks the engine calls outside an object's open and close. No object is open in them, and the engine's pointer to
#: the last one may be stale, so the engine is not asked: the node sees None, as it does in a healthy engine.
NO_OBJECT = frozenset(['beginInstance', 'endInstance'])


class StandInInstance(IInstanceBase):
    """
    The stand-in's IInstance: every hook the engine calls runs in the box.

    The engine calls a hook only when the class defines it, so ``make`` gives a class exactly the hooks of the real
    one, and ``endInstance``. They are set after the class is made: rocketlib wraps the media hooks of a class body,
    and the real class has them wrapped.
    """

    _link = None  #: (channel, box), from the first hook on
    _seen = None  #: which object the node has a copy of
    _begun = False  #: beginInstance has been sent and has ended, well or not
    _number = None  #: the node's IInstance in the host, which further connections join
    _spare = None  #: further connections that no call is using
    _end = None  #: ends the request, once
    _links = None  #: every connection of the request
    _left = None  #: the bytes the request may still take out of the box (wire.Channel.left)
    _ask = None  #: asks the server for the node's connection with this request's own binding
    _refused = None  #: why the request got no connection to the box, when it got none

    def invoke(self, *args, **kwargs):
        # The base's control() ends here, for tools and for @invoke_function
        return _call(self, 'invoke', args, kwargs)


def _over_with(channels, glb):
    for channel in channels:
        channel.close()
    glb.request_over()


def _call(self, method, args, kwargs):
    if method == 'endInstance':
        # The engine calls it as the request ends, whatever still holds the object. A request that never reached
        # the node starts no box for it
        try:
            return _send(self, method, args, kwargs) if self._number and method in self.IGlobal.HOOKS else None
        finally:
            if self._end:
                self._end()
    if not self._begun:
        # Tool calls an agent makes at the same time get one beginInstance, not one each. The same thread may come
        # back in: a node's beginInstance can call the engine, which calls this node
        with self.__dict__.setdefault('_first', threading.RLock()):
            if self._link is None:
                if self._refused:  # its other hooks are told the same at once: none waits for the box again
                    raise RuntimeError(self._refused)
                self._spare = []
                self._ask = _asker(weakref.ref(self))
                try:
                    channel, box = self.IGlobal.connect(self.instance, self._ask, self.caller.correlationId)
                except Exception as e:
                    self._refused = str(e)
                    raise
                self._left = channel.left = [box.limits['total']]
                # The request's connections, closed at its end: endInstance, or the object's own for a request the
                # engine dropped without one
                self._links = [channel]
                self._end = weakref.finalize(self, _over_with, self._links, self.IGlobal)
                self._end.atexit = False
                self._link = channel, box
                caller = self._caller
                # Of the call's parameters only this node's own: another node's are not for this container
                begin = None
                if caller is not None:
                    own = {node: sent for node, sent in caller.params.items() if node == str(self.IGlobal.glb.id)}
                    begin = {**caller._asdict(), 'params': _plain(own)}
                try:
                    self._number = _send(self, 'beginInstance', [begin], None)
                except BaseException:
                    if method == 'beginInstance':  # the engine drops a request whose beginInstance failed, unended
                        self._end()
                    raise
                finally:
                    self._begun = True
    if method == 'beginInstance':
        return None  # done above
    return _send(self, method, args, kwargs)


def _send(self, method, args, kwargs):
    channel, box = self._link
    more = {}
    obj = None if method in NO_OBJECT else current(self.instance)
    seen = None if obj is None else (obj.objectId, obj.name, obj.objectFailed)
    if seen != self._seen:
        more['obj'] = None if obj is None else wire.encode_entry(obj)
        self._seen = seen
    if method == 'open':
        self._left[0] = box.limits['total']
    if method in wire.IN_PLACE:
        more['back'] = True
    return _over(self, channel, box, method, args, kwargs, more)


def _over(self, first, box, method, args, kwargs, more):
    """
    Make the call on a connection no other thread is using, when the box has a place for it.

    The engine calls one IInstance from several threads when an agent uses its tools at the same time. A connection
    carries one call at a time, so each further call gets a connection of its own to the same IInstance in the host.
    """
    glb, channel, joined = self.IGlobal, None, False
    with glb.turn():
        try:
            if first.claim():
                channel = first
            else:
                try:
                    channel = self._spare.pop()
                    channel.claim()
                except IndexError:
                    try:
                        channel = box.dial(partial(_run_for_node, self.instance, ask=self._ask))
                    except OSError as e:  # only here: an OSError out of a call is the author's own
                        raise wire.Lost() from e
                    channel.claim()
                    channel.left = self._left
                    self._links.append(channel)
                    channel.call('attach', [self._number])
            joined = True
            if channel is not first and method not in NO_OBJECT:
                # Another call of the request is under way and may reach the node after this one: it brings the object
                obj = current(self.instance)
                more['obj'] = None if obj is None else wire.encode_entry(obj)
            return channel.call(method, args, kwargs, **more)
        except wire.Stuck as e:
            raise glb.stuck(box, e) from e
        except wire.Lost as e:
            raise glb.lost(box) from e
        finally:
            if channel is not None:
                channel.release()
                if channel is first:
                    pass
                elif joined and not channel.closed:
                    self._spare.append(channel)
                else:
                    channel.close()


def _asker(made):
    """
    What answers the node when its IInstance asks for its connection: the server, asked by this request's stand-in.

    Args:
        made: A weak reference to the stand-in's IInstance: a connection must not keep its request's object alive.
    """

    def ask():
        self = made()
        return None if self is None else grant(self.server, self.IGlobal.kind)

    return ask


def _hook(name):
    def hook(self, *args, **kwargs):
        return _call(self, name, args, kwargs)

    hook.__name__ = name
    return hook


def make(folder):
    """
    The stand-in of one node: the classes its published folder gives the engine.

    Args:
        folder: The node's folder, which holds ``box.json`` with the node's ``hooks``.

    Returns:
        ``(IGlobal, IInstance)``.
    """
    with open(os.path.join(folder, 'box.json'), encoding='utf-8') as file:
        hooks = json.load(file)['hooks']
    if not (isinstance(hooks, list) and all(isinstance(name, str) and name in wire.HOOK_NAMES for name in hooks)):
        # The list was printed by a process that ran the node's code, and each name becomes a method here
        raise RuntimeError('box.json names something that is not a hook of the engine: publish the node again')
    made = type('IGlobal', (StandInGlobal,), {'HOOKS': tuple(hooks)}), type('IInstance', (StandInInstance,), {})
    for name in (*hooks, 'endInstance'):  # the last whatever the node has: it is how a request is known to be over
        setattr(made[1], name, _hook(name))
    return made
