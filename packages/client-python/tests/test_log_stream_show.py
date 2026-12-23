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

"""LogEventStream.show(): "show this time, and play forward". No server required.

The DVR session runs against a HARNESS client: canned chapters and segment
text stand in for the server's log reads, and ``push()`` stands in for the
connection's live events. The cases are the TypeScript client's
(``tests/log-stream-show.test.ts``), one for one: the one snapshot then the
later events, in order; a stream that never logged; a position before the
first run; a shown stream going live where its recording ends (where play()
pauses); a server that is not reachable yet; a later show replacing an
earlier one; a live event arriving while the session is still catching up
from the disk (it waits its turn); and which of the connection's events a
session takes as its own stream's.
"""

import asyncio
import copy
import json
import time

import pytest

from rocketride.log_stream import LogEventStream

PROJECT, SOURCE = 'myPipe', 'dropper_1'

#: A run that began 100 seconds ago: the times below are offsets from it.
BASE = time.time() - 100


class _HarnessLog:
    """The two log reads the session makes, served from memory."""

    def __init__(self, owner):
        self._owner = owner

    async def chapters(self, project_id, source, **scope):
        # The answer is what the server held when it was ASKED: a stalled
        # read that answers late still carries the older catalog
        reply = copy.deepcopy(self._owner.timeline)
        self._owner.read_log.append('chapters')
        await self._asked()
        return reply

    async def segment(self, project_id, source, segment, *, offset=0, **scope):
        text = self._owner.segments.get(segment, '')
        self._owner.read_log.append(f'segment {segment}')
        await self._asked()
        return {
            'segment': segment,
            'offset': offset,
            'data': text[offset:],
            'size': len(text),
            'nextOffset': None,
            'final': True,
        }

    async def _asked(self):
        """Count one read, wait out the stall when one is set (only this read waits), and refuse while unreachable."""
        self._owner.reads += 1
        held, self._owner.held = self._owner.held, None
        if held is not None:
            await held.wait()
        if self._owner.unreachable:
            raise ConnectionError('Not connected to server')


class HarnessClient:
    """What the session needs of a client, served from memory."""

    def __init__(self):
        #: The chapters read's answer.
        self.timeline = {'chapters': [], 'segments': [], 'horizonSeq': 0, 'completed': True}
        #: Raw JSONL per segment id (ASCII, so characters are bytes).
        self.segments = {}
        #: While True every server call fails, as before a connection exists.
        self.unreachable = False
        self.listeners = []
        #: Every monitor key registered, and every one released, in order.
        self.monitors = []
        self.released = []
        self.connect_listeners = []
        #: What the client's debug channel was told.
        self.debug = []
        #: While True the caller's own debug callback raises, as a broken ``on_debug_message`` would.
        self.debug_raises = False
        #: Every log read asked of the server (chapters and segments), answered or not.
        self.reads = 0
        #: The same reads by name, in the order asked: ``'chapters'``, or ``'segment <id>'``.
        self.read_log = []
        #: While True the server refuses a subscription: the client hands the count back and raises, so nothing is registered.
        self.refuse_monitors = False
        #: What the NEXT log read waits for (see ``stall``).
        self.held = None
        self.log = _HarnessLog(self)

    def stall(self):
        """Make the next log read (chapters or segment) hang until the returned event is set: a slow server answer, so a second call, or a live arrival, can overtake it."""
        self.held = asyncio.Event()
        return self.held

    async def add_monitor(self, key, types):
        """The client's ref-counted registration: recorded, and refused only when the server refuses the subscription (a client that is not connected keeps the key and subscribes it when it connects)."""
        if self.refuse_monitors:
            raise RuntimeError('the subscription was refused')
        self.monitors.append((dict(key), list(types)))

    async def remove_monitor(self, key, types):
        self.released.append((dict(key), list(types)))

    def subscribe_events(self, listener):
        self.listeners.append(listener)
        return lambda: self.listeners.remove(listener) if listener in self.listeners else None

    def subscribe_connected(self, listener):
        self.connect_listeners.append(listener)
        return lambda: self.connect_listeners.remove(listener) if listener in self.connect_listeners else None

    def reconnect(self):
        """The connection came back after a drop."""
        for listener in list(self.connect_listeners):
            listener()

    def debug_message(self, message):
        if self.debug_raises:
            raise RuntimeError('the debug callback failed')
        self.debug.append(message)

    def push(self, event, body):
        """One event arriving on the connection."""
        for listener in list(self.listeners):
            listener({'type': 'event', 'event': event, 'body': body})


def _line(event, seq, at, **extra):
    """One recorded event line."""
    body = {'project_id': PROJECT, 'source': SOURCE, 'runKind': 'dev', 'eventTime': BASE + at, 'logSeq': seq, **extra}
    return json.dumps({'type': 'event', 'event': event, 'body': body})


def _recorded_run():
    """A client holding ONE finished run: seq 1..6, a status at seq 1, 3 and 5 (done 0, 1, 2)."""
    client = HarnessClient()
    keyframe = {'type': 'keyframe', 'ver': 2, 'status': {}, 'byPipe': {}, 'openFrames': [], 'closedRecent': []}
    lines = [
        json.dumps(keyframe),
        _line('apaevt_status_update', 1, 0, completedCount=0),
        _line('output', 2, 1, output='started\n'),
        _line('apaevt_status_update', 3, 2, completedCount=1),
        _line('output', 4, 3, output='one done\n'),
        _line('apaevt_status_update', 5, 4, completedCount=2),
        _line('output', 6, 5, output='two done\n'),
    ]
    client.segments[0] = '\n'.join(lines) + '\n'
    client.timeline = {
        'chapters': [{'beginTime': BASE, 'beginSeq': 1, 'endTime': BASE + 5, 'outcome': 'ok'}],
        'segments': [{'id': 0, 'seq': 1, 'startTime': BASE, 'endTime': BASE + 5, 'chapterStart': True}],
        'horizonSeq': 0,
        'completed': True,
    }
    return client


def _live(seq, **extra):
    """A live event body of the dev stream, stamped now."""
    return {'project_id': PROJECT, 'source': SOURCE, 'runKind': 'dev', 'eventTime': time.time(), 'logSeq': seq, **extra}


def _seqs(items):
    """The seqs of the events delivered, in delivery order."""
    return [item['event']['body']['logSeq'] for item in items if 'event' in item]


async def _settle(seconds=0.05):
    """Let the delivery task run."""
    await asyncio.sleep(seconds)


async def _stalled(client, reader=None, seconds=30.0):
    """
    Wait until the read a ``stall()`` was set for has been asked.

    The stall belongs to the NEXT read, whoever asks it. A reader started
    with ``ensure_future`` asks its read a few loop turns later, and a short
    sleep does not wait that long (on Windows, a sleep under the clock's
    resolution returns after two turns): the test's own next read would take
    the stall instead.

    The wait is bounded, and it fails the test with the reason: a reader
    that ended without asking (it raised, or it answered from a cache it
    should not have had) never takes the stall.

    Args:
        client: The harness client whose stall is waited for.
        reader: The task expected to ask the read, when the test started one.
        seconds: How long to wait before failing.
    """
    deadline = asyncio.get_running_loop().time() + seconds
    while client.held is not None:
        if reader is not None and reader.done():
            if not reader.cancelled() and reader.exception() is not None:
                raise reader.exception()
            raise AssertionError('the reader ended without asking the read the stall was set for')
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f'no read was asked within {seconds} s: the stall was never taken')
        await asyncio.sleep(0)


# =============================================================================
# THE ONE CALL
# =============================================================================


@pytest.mark.full
def test_show_delivers_one_snapshot_of_the_position_then_every_later_event_in_order():
    async def body():
        session, items = LogEventStream(_recorded_run(), PROJECT, SOURCE), []
        await session.show(BASE + 2.5, 0, items.append)
        await _settle()
        # The snapshot comes first and is the state at the position: the status at seq 3
        assert abs(items[0]['snapshot']['position'] - (BASE + 2.5)) < 0.001
        assert items[0]['snapshot']['status']['completedCount'] == 1
        assert len([item for item in items if 'snapshot' in item]) == 1
        # Then only what came after it, in order, once each
        assert _seqs(items) == [4, 5, 6]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_show_of_a_stream_that_never_logged_gives_a_null_status_then_the_first_run_as_it_arrives():
    async def body():
        client = HarnessClient()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await session.show('live', 0, items.append)
        await _settle()
        assert len(items) == 1 and items[0]['snapshot']['status'] is None

        client.push('apaevt_task', _live(1, action='begin'))
        client.push('apaevt_status_update', _live(2, completedCount=0))
        assert _seqs(items) == [1, 2]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_show_of_a_position_before_the_first_run_gives_a_null_status_then_the_whole_run():
    async def body():
        session, items = LogEventStream(_recorded_run(), PROJECT, SOURCE), []
        await session.show(BASE - 50, 0, items.append)
        await _settle()
        assert items[0]['snapshot']['status'] is None
        assert _seqs(items) == [1, 2, 3, 4, 5, 6]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_show_goes_live_where_a_finished_recording_ends_so_the_next_run_is_delivered():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await session.show(BASE + 4.5, 0, items.append)
        await _settle()
        assert _seqs(items) == [6]

        # The next run starts: its events arrive on the connection
        client.push('apaevt_task', _live(7, action='begin'))
        client.push('output', _live(8, output='second run\n'))
        assert _seqs(items) == [6, 7, 8]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_show_keeps_trying_while_the_server_cannot_be_reached_and_delivers_nothing_before_the_snapshot():
    async def body():
        client = _recorded_run()
        client.unreachable = True
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await session.show(BASE + 2.5, 0, items.append)
        # An arrival while the position is still unread is kept, not delivered
        client.push('output', _live(7, output='while offline\n'))
        await _settle()
        assert items == []

        client.unreachable = False
        await _settle(1.3)
        assert items[0]['snapshot']['status']['completedCount'] == 1
        assert _seqs(items) == [4, 5, 6, 7]
        # The monitor was registered once, through the client's own bookkeeping: the retries add no second count
        assert client.monitors == [({'project_id': PROJECT, 'source': SOURCE}, ['all'])]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_later_show_replaces_an_earlier_one():
    async def body():
        client = _recorded_run()
        session, first, second = LogEventStream(client, PROJECT, SOURCE), [], []
        await session.show(BASE + 4.5, 0, first.append)
        await _settle()
        heard_by_first = len(first)

        await session.show(BASE - 50, 0, second.append)
        await _settle()
        client.push('output', _live(7, output='after the re-show\n'))

        assert len(first) == heard_by_first
        assert second[0]['snapshot']['status'] is None
        assert _seqs(second) == [1, 2, 3, 4, 5, 6, 7]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_superseded_show_never_moves_the_position_of_the_show_that_replaced_it():
    async def body():
        client = _recorded_run()
        session, first, second = LogEventStream(client, PROJECT, SOURCE), [], []

        # The first show is still reading its position when the second takes over
        release = client.stall()
        overtaken = asyncio.ensure_future(session.show(BASE - 50, 0, first.append))
        await _settle(0.01)
        await session.show(BASE + 4.5, 0, second.append)
        await _settle()
        # The first show's read answers only now: it must not re-position the session
        release.set()
        await overtaken
        await _settle()

        # Still live at the second show's position: an arrival is delivered, nothing replays
        client.push('output', _live(7, output='after the late answer\n'))
        assert first == []
        assert len([item for item in second if 'snapshot' in item]) == 1
        assert _seqs(second) == [6, 7]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_superseded_play_never_takes_the_transport_back_from_the_show_that_replaced_it():
    async def body():
        client = _recorded_run()
        session, played, shown = LogEventStream(client, PROJECT, SOURCE), [], []

        # The play is still reading its position when the show takes over
        release = client.stall()
        overtaken = asyncio.ensure_future(session.play(BASE - 50, 0, played.append))
        await _settle(0.01)
        await session.show(BASE + 4.5, 0, shown.append)
        await _settle()
        # The play's read answers only now: it must not start delivering
        release.set()
        await overtaken
        await _settle()

        client.push('output', _live(7, output='after the late answer\n'))
        assert played == []
        assert _seqs(shown) == [6, 7]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_pause_freezes_the_position_a_show_still_reaching_its_own_does_not_move_it_afterwards():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await session.seek(BASE + 2.5)

        # The show is still reading its position when the pause lands
        release = client.stall()
        pending = asyncio.ensure_future(session.show('live', 0, items.append))
        await _settle(0.01)
        session.pause()
        release.set()
        await pending
        await _settle()

        # Where the pause froze it, not pinned to now; and the show delivered nothing
        assert abs(session.position() - (BASE + 2.5)) < 0.001
        client.push('output', _live(7, output='while paused\n'))
        assert items == []
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_show_recovers_from_a_read_that_fails_after_the_snapshot_without_a_second_snapshot():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []

        def on_item(item):
            items.append(item)
            # The connection drops right after the snapshot is delivered
            if 'snapshot' in item:
                client.unreachable = True

        await session.show(BASE - 50, 0, on_item)
        await _settle()
        # What was already read is still delivered
        assert _seqs(items) == [1, 2, 3, 4, 5, 6]

        # The run keeps writing, and the connection comes back
        client.segments[0] += _line('output', 7, 6, output='after the drop\n') + '\n'
        client.unreachable = False
        await _settle(1.3)
        assert _seqs(items) == [1, 2, 3, 4, 5, 6, 7]
        assert len([item for item in items if 'snapshot' in item]) == 1
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_show_stops_at_pause_resumes_with_play_and_ends_at_close():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await session.show(BASE + 4.5, 0, items.append)
        await _settle()

        session.pause()
        client.push('output', _live(7, output='while paused\n'))
        assert _seqs(items) == [6]

        # A positionless play() resumes the shown stream where it stopped
        await session.play(None, 0, items.append)
        await _settle()
        assert _seqs(items) == [6, 7]
        client.push('output', _live(8, output='live again\n'))
        assert _seqs(items) == [6, 7, 8]

        session.close_event_stream()
        assert client.listeners == []
        client.push('output', _live(9, output='after close\n'))
        assert _seqs(items) == [6, 7, 8]

    asyncio.run(body())


# =============================================================================
# play() KEEPS ITS CONTRACT
# =============================================================================


@pytest.mark.full
def test_play_still_pauses_where_a_finished_recording_ends():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await session.play(BASE - 50, 0, items.append)
        await _settle()
        assert _seqs(items) == [1, 2, 3, 4, 5, 6]

        client.push('output', _live(7, output='a later run\n'))
        assert _seqs(items) == [1, 2, 3, 4, 5, 6]
        session.close_event_stream()

    asyncio.run(body())


# =============================================================================
# OWNERSHIP: THE LAST TRANSPORT CALL WINS (the matrix in the class docstring)
# =============================================================================

# ---- a positioning still reading, and the call that lands meanwhile ----


@pytest.mark.full
def test_a_later_seek_supersedes_a_seek_still_reading():
    async def body():
        client = _recorded_run()
        session = LogEventStream(client, PROJECT, SOURCE)
        release = client.stall()
        first = asyncio.ensure_future(session.seek(BASE - 50))
        await _settle(0.01)
        await session.seek(BASE + 2.5)
        release.set()
        await first
        assert abs(session.position() - (BASE + 2.5)) < 0.001
        assert (await session.get_status())['completedCount'] == 1
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_seek_supersedes_a_show_still_reaching_its_position():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        release = client.stall()
        overtaken = asyncio.ensure_future(session.show(BASE - 50, 0, items.append))
        await _settle(0.01)
        await session.seek(BASE + 2.5)
        release.set()
        await overtaken
        await _settle()
        assert items == []
        assert abs(session.position() - (BASE + 2.5)) < 0.001
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_positionless_play_supersedes_a_play_still_reaching_its_position_nothing_replays():
    async def body():
        client = _recorded_run()
        session, items, rewound, resumed = LogEventStream(client, PROJECT, SOURCE), [], [], []
        await session.show(BASE + 4.5, 0, items.append)
        await _settle()

        release = client.stall()
        overtaken = asyncio.ensure_future(session.play(BASE - 50, 0, rewound.append))
        await _settle(0.01)
        await session.play(None, 0, resumed.append)
        await _settle()
        # The rewinding play's read answers only now: the position must stay where the resume found it
        release.set()
        await overtaken
        await _settle()

        client.push('output', _live(7, output='after the late answer\n'))
        assert rewound == []
        assert _seqs(resumed) == [7]
        assert _seqs(items) == [6]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_pause_supersedes_a_play_still_reaching_its_position():
    async def body():
        client = _recorded_run()
        session, played = LogEventStream(client, PROJECT, SOURCE), []
        await session.seek(BASE + 2.5)
        release = client.stall()
        pending = asyncio.ensure_future(session.play(BASE - 50, 0, played.append))
        await _settle(0.01)
        session.pause()
        release.set()
        await pending
        await _settle()
        assert played == []
        assert abs(session.position() - (BASE + 2.5)) < 0.001
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_close_supersedes_a_show_still_reaching_its_position():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        release = client.stall()
        pending = asyncio.ensure_future(session.show(BASE - 50, 0, items.append))
        await _settle(0.01)
        session.close_event_stream()
        release.set()
        await pending
        await _settle()
        assert items == []

    asyncio.run(body())


# ---- a show past its position: the snapshot handler, and a pending retry ----


def _ignore(item):
    """A callback that keeps nothing."""


#: The calls that can replace a show, by name (a coroutine call is started as a task, as a handler would).
_REPLACEMENTS = {
    'seek(pos)': lambda session: asyncio.ensure_future(session.seek(BASE + 4.5)),
    'show(pos)': lambda session: asyncio.ensure_future(session.show(BASE + 4.5, 0, _ignore)),
    'play(pos)': lambda session: asyncio.ensure_future(session.play(BASE + 4.5, 0, _ignore)),
    'play(None)': lambda session: asyncio.ensure_future(session.play(None, 0, _ignore)),
    'pause()': lambda session: session.pause(),
    'close': lambda session: session.close_event_stream(),
}


@pytest.mark.full
def test_a_show_replaced_from_its_own_snapshot_handler_delivers_no_events_whichever_call_replaces_it():
    async def body():
        for name, replace in _REPLACEMENTS.items():
            session, items = LogEventStream(_recorded_run(), PROJECT, SOURCE), []

            def on_item(item, session=session, items=items, replace=replace):
                items.append(item)
                if 'snapshot' in item:
                    replace(session)

            await session.show(BASE - 50, 0, on_item)
            await _settle()
            # Only the snapshot reached the show's own callback
            assert (name, len(items), _seqs(items)) == (name, 1, [])
            if name != 'close':
                session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_pause_cancels_the_retry_of_a_show_that_could_not_reach_the_server():
    async def body():
        client = _recorded_run()
        client.unreachable = True
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await session.show(BASE + 2.5, 0, items.append)
        session.pause()
        client.unreachable = False
        reads = client.reads
        await _settle(1.3)
        assert items == []
        # Cancelled, not merely silenced: the retry asked the server nothing
        assert client.reads == reads
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_later_show_replaces_the_retry_of_a_show_that_could_not_reach_the_server():
    async def body():
        client = _recorded_run()
        client.unreachable = True
        session, first, second = LogEventStream(client, PROJECT, SOURCE), [], []
        await session.show(BASE + 2.5, 0, first.append)
        client.unreachable = False
        await session.show(BASE + 4.5, 0, second.append)
        # The second show has made its own reads and gone live
        await _settle()
        reads = client.reads
        await _settle(1.3)
        assert first == []
        assert len([item for item in second if 'snapshot' in item]) == 1
        assert _seqs(second) == [6]
        # The first show's retry never fired: nothing was read in its window
        assert client.reads == reads
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_every_other_call_cancels_that_retry_too_seek_play_and_close():
    async def body():
        shown = []
        for name in ('seek(pos)', 'play(pos)', 'play(None)', 'close'):
            client = _recorded_run()
            client.unreachable = True
            session, items = LogEventStream(client, PROJECT, SOURCE), []
            await session.show(BASE + 2.5, 0, items.append)
            # The server answers again, and another call takes the transport before the retry fires
            client.unreachable = False
            _REPLACEMENTS[name](session)
            shown.append((name, client, session, items))
        # Each replacement has made its own reads; the retry window follows
        await _settle()
        before = [client.reads for _, client, _, _ in shown]
        await _settle(1.3)
        for (name, client, session, items), reads in zip(shown, before):
            # Nothing reached the show's callback, and its retry asked the server nothing
            assert (name, items, client.reads - reads) == (name, [], 0)
            if name != 'close':
                session.close_event_stream()

    asyncio.run(body())


# ---- a delivery under way, and the call that lands on it ----


@pytest.mark.full
def test_a_later_show_replaces_a_delivery_whose_read_is_being_retried():
    async def body():
        client = _recorded_run()
        session, items, second = LogEventStream(client, PROJECT, SOURCE), [], []

        def on_item(item):
            items.append(item)
            if 'snapshot' in item:
                client.unreachable = True

        await session.show(BASE - 50, 0, on_item)
        await _settle()
        assert _seqs(items) == [1, 2, 3, 4, 5, 6]

        # The read is waiting to be made again when a new show takes over
        client.segments[0] += _line('output', 7, 6, output='after the drop\n') + '\n'
        client.unreachable = False
        await session.show(BASE + 4.5, 0, second.append)
        await _settle(1.3)
        assert _seqs(items) == [1, 2, 3, 4, 5, 6]
        assert len([item for item in second if 'snapshot' in item]) == 1
        assert _seqs(second) == [6, 7]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_play_that_replaces_a_live_show_stops_it_at_once_an_arrival_during_the_wait_is_the_plays():
    async def body():
        client = _recorded_run()
        session, items, played = LogEventStream(client, PROJECT, SOURCE), [], []
        await session.show('live', 0, items.append)
        await _settle()

        release = client.stall()
        pending = asyncio.ensure_future(session.play(BASE + 2.5, 0, played.append))
        await _settle(0.01)
        # The play is still reading its position: the arrival must not reach the show it replaced
        client.push('output', _live(7, output='during the wait\n'))
        assert _seqs(items) == []
        release.set()
        await pending
        await _settle()
        assert _seqs(items) == []
        assert _seqs(played) == [4, 5, 6, 7]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_seek_stops_delivery_until_the_next_play():
    async def body():
        client = _recorded_run()
        session, items, resumed = LogEventStream(client, PROJECT, SOURCE), [], []
        await session.show('live', 0, items.append)
        await _settle()

        await session.seek('live')
        client.push('output', _live(7, output='after the seek\n'))
        assert _seqs(items) == []

        # The next play() delivers what arrived meanwhile, then follows live
        await session.play(None, 0, resumed.append)
        await _settle()
        assert _seqs(resumed) == [7]
        client.push('output', _live(8, output='live again\n'))
        assert _seqs(resumed) == [7, 8]
        assert _seqs(items) == []
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_positionless_play_on_a_live_show_hands_delivery_to_the_new_callback():
    async def body():
        client = _recorded_run()
        session, items, resumed = LogEventStream(client, PROJECT, SOURCE), [], []
        await session.show(BASE + 4.5, 0, items.append)
        await _settle()

        await session.play(None, 0, resumed.append)
        await _settle()
        client.push('output', _live(7, output='to the new callback\n'))
        assert _seqs(resumed) == [7]
        assert _seqs(items) == [6]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_pause_cancels_the_retry_of_a_read_that_failed_mid_delivery():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []

        def on_item(item):
            items.append(item)
            if 'snapshot' in item:
                client.unreachable = True

        await session.show(BASE - 50, 0, on_item)
        await _settle()
        assert _seqs(items) == [1, 2, 3, 4, 5, 6]

        session.pause()
        client.segments[0] += _line('output', 7, 6, output='after the drop\n') + '\n'
        client.unreachable = False
        reads = client.reads
        await _settle(1.3)
        assert _seqs(items) == [1, 2, 3, 4, 5, 6]
        # The read's retry was cancelled with the delivery: nothing was asked again
        assert client.reads == reads
        session.close_event_stream()

    asyncio.run(body())


# ---- a pause from the snapshot handler, and two catalog answers out of order ----


@pytest.mark.full
def test_a_show_paused_from_its_own_snapshot_handler_is_still_a_shown_stream_the_play_that_resumes_it_goes_live():
    async def body():
        client = _recorded_run()
        session, items, resumed = LogEventStream(client, PROJECT, SOURCE), [], []

        def on_item(item):
            items.append(item)
            if 'snapshot' in item:
                session.pause()

        await session.show(BASE - 50, 0, on_item)
        await _settle()
        assert _seqs(items) == []

        # The resume delivers the recording and, where it ends, follows the next run
        await session.play(None, 0, resumed.append)
        await _settle()
        assert _seqs(resumed) == [1, 2, 3, 4, 5, 6]
        client.push('output', _live(7, output='the next run\n'))
        assert _seqs(resumed) == [1, 2, 3, 4, 5, 6, 7]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_an_older_catalog_answer_never_replaces_a_newer_one():
    async def body():
        client = _recorded_run()
        session = LogEventStream(client, PROJECT, SOURCE)
        # The first seek asks for the catalog while the stream holds one run, and is answered late
        release = client.stall()
        first = asyncio.ensure_future(session.seek(BASE + 2.5))
        await _settle(0.01)
        # A second run is recorded, and a second seek reads the newer catalog
        client.timeline['chapters'].append(
            {'beginTime': BASE + 50, 'beginSeq': 7, 'endTime': BASE + 55, 'outcome': 'ok'}
        )
        await session.seek(BASE + 2.5)
        release.set()
        await first
        assert len(await session.get_chapters()) == 2
        session.close_event_stream()

    asyncio.run(body())


# =============================================================================
# LIVE ARRIVALS: DIRECT ONLY WHEN THE LOOP HAS NOTHING LEFT TO DELIVER
# =============================================================================


def _record_more(client, seq):
    """One more recorded line the wire never carried: only a disk read finds it."""
    client.segments[0] += _line('output', seq, seq - 1, output=f'disk only {seq}\n') + '\n'


@pytest.mark.full
def test_an_arrival_while_a_failed_read_waits_to_be_made_again_is_delivered_after_what_the_disk_holds():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []

        def on_item(item):
            items.append(item)
            # The connection drops right after the snapshot, with seq 7 recorded but never sent
            if 'snapshot' in item:
                _record_more(client, 7)
                client.unreachable = True

        await session.show('live', 0, on_item)
        await _settle()
        # The read failed and waits; an arrival lands meanwhile: it is kept, 7 comes first
        client.push('output', _live(8, output='during the retry wait\n'))
        assert _seqs(items) == []

        client.unreachable = False
        await _settle(1.3)
        assert _seqs(items) == [7, 8]
        # Caught up: the next arrival is delivered as it lands
        client.push('output', _live(9, output='live\n'))
        assert _seqs(items) == [7, 8, 9]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_an_arrival_between_a_play_and_its_first_read_is_delivered_after_what_was_kept():
    async def body():
        client = _recorded_run()
        session, items, resumed = LogEventStream(client, PROJECT, SOURCE), [], []
        await session.show('live', 0, items.append)
        await _settle()
        # A seek stops delivery: 7 is kept
        await session.seek('live')
        client.push('output', _live(7, output='kept by the seek\n'))

        # The resume has started its loop, which has read nothing yet, when 8 lands
        await session.play(None, 0, resumed.append)
        client.push('output', _live(8, output='before the first read\n'))
        await _settle()
        assert _seqs(resumed) == [7, 8]
        client.push('output', _live(9, output='live\n'))
        assert _seqs(resumed) == [7, 8, 9]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_an_arrival_during_a_positioning_read_is_delivered_after_the_recording():
    async def body():
        client = _recorded_run()
        session, items, rewound = LogEventStream(client, PROJECT, SOURCE), [], []
        await session.show('live', 0, items.append)
        await _settle()

        # A rewinding show is still reading its position when 7 lands
        release = client.stall()
        pending = asyncio.ensure_future(session.show(BASE + 2.5, 0, rewound.append))
        await _settle(0.01)
        client.push('output', _live(7, output='during the positioning\n'))
        assert _seqs(rewound) == []
        release.set()
        await pending
        await _settle()
        assert _seqs(rewound) == [4, 5, 6, 7]
        assert _seqs(items) == []
        client.push('output', _live(8, output='live\n'))
        assert _seqs(rewound) == [4, 5, 6, 7, 8]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_an_arrival_during_the_history_walk_is_delivered_after_what_the_disk_holds():
    async def body():
        client = _recorded_run()
        session, items, stalls = LogEventStream(client, PROJECT, SOURCE), [], []

        def on_item(item):
            items.append(item)
            # Seq 7 is recorded but never sent, and the walk's read of it is slow
            if 'snapshot' in item:
                _record_more(client, 7)
                stalls.append(client.stall())

        await session.show('live', 0, on_item)
        await _settle(0.01)
        # The walk is still reading the disk when 8 lands
        client.push('output', _live(8, output='during the walk\n'))
        assert _seqs(items) == []
        stalls[0].set()
        await _settle()
        assert _seqs(items) == [7, 8]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_an_arrival_during_a_rewound_walk_waits_its_turn_behind_the_whole_recording():
    async def body():
        client = _recorded_run()
        session, items, stalls = LogEventStream(client, PROJECT, SOURCE), [], []

        def on_item(item):
            items.append(item)
            if 'snapshot' in item:
                stalls.append(client.stall())

        await session.show(BASE - 50, 0, on_item)
        await _settle(0.01)
        client.push('output', _live(7, output='during the walk\n'))
        # The recording is delivered from what was read; the arrival waits for the slow read
        assert 7 not in _seqs(items)
        stalls[0].set()
        await _settle()
        assert _seqs(items) == [1, 2, 3, 4, 5, 6, 7]
        session.close_event_stream()

    asyncio.run(body())


# =============================================================================
# WHICH OF THE CONNECTION'S EVENTS ARE THIS STREAM'S
# =============================================================================


def _taken(bodies, **scope):
    """Show a never-logged stream live and return the seqs it takes of the pushed bodies."""

    async def body():
        client = HarnessClient()
        session, items = LogEventStream(client, PROJECT, SOURCE, **scope), []
        await session.show('live', 0, items.append)
        await _settle()
        for pushed in bodies:
            client.push('output', pushed)
        # The seqs this stream takes are not consecutive (the others' were
        # refused), so the session reads the disk before it crosses the gaps
        await _settle()
        session.close_event_stream()
        return _seqs(items)

    return asyncio.run(body())


@pytest.mark.full
def test_a_dev_stream_takes_its_own_project_and_sources_dev_events_and_nothing_elses():
    unstamped = {'project_id': PROJECT, 'source': SOURCE, 'runKind': 'dev'}
    assert _taken(
        [
            _live(1),
            _live(2, project_id='otherPipe'),
            _live(3, source='chat_1'),
            _live(4, runKind='deploy', audience='=team/t1'),
            _live(5, version=3, pinned=True),
            # No eventTime/logSeq: not a continuum event
            unstamped,
            _live(6),
        ]
    ) == [1, 6]


@pytest.mark.full
def test_a_team_stream_takes_that_audiences_deploy_events_only():
    assert _taken(
        [
            _live(1),
            _live(2, runKind='deploy', audience='=team/t1'),
            _live(3, runKind='deploy', audience='=team/t2'),
            _live(4, runKind='deploy', audience='=team/t1'),
        ],
        team_id='=team/t1',
    ) == [2, 4]


@pytest.mark.full
def test_a_team_stream_named_by_its_bare_team_id_takes_that_teams_deploy_events():
    assert _taken(
        [
            _live(1),
            _live(2, runKind='deploy', audience='=team/t1'),
            _live(3, runKind='deploy', audience='=team/t2'),
            _live(4, runKind='deploy', audience='=user/u1'),
            _live(5, runKind='deploy', audience='=team/t1'),
        ],
        team_id='t1',
    ) == [2, 5]


@pytest.mark.full
def test_a_personal_deploy_stream_takes_the_callers_own_deploy_events_never_a_teams_or_an_orgs():
    assert _taken(
        [
            _live(1, runKind='deploy', audience='=user/u1'),
            _live(2, runKind='deploy', audience='=team/t1'),
            _live(3, runKind='deploy', audience='=org/o1'),
            _live(4),
            _live(5, runKind='deploy', audience='=user/u1'),
        ],
        run_kind='deploy',
    ) == [1, 5]


@pytest.mark.full
def test_a_pinned_stream_takes_its_versions_pinned_run_only():
    assert _taken(
        [
            _live(1, runKind='deploy', audience='=team/t1', version=3, pinned=True),
            _live(2, runKind='deploy', audience='=team/t1', version=3),
            _live(3, runKind='deploy', audience='=team/t1', version=4, pinned=True),
            _live(4, runKind='deploy', audience='=team/t1', version=3, pinned=True),
        ],
        team_id='=team/t1',
        version=3,
    ) == [1, 4]


@pytest.mark.full
def test_a_host_feed_of_the_same_events_delivers_nothing_twice():
    async def body():
        client = HarnessClient()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await session.show('live', 0, items.append)
        await _settle()
        arrival = _live(1)
        client.push('output', arrival)
        session.ingest_live({'type': 'event', 'event': 'output', 'body': arrival})
        assert _seqs(items) == [1]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_host_feed_is_tested_as_the_clients_is_another_continuums_event_is_refused():
    async def body():
        client = HarnessClient()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await session.show('live', 0, items.append)
        await _settle()

        def feed(arrival):
            session.ingest_live({'type': 'event', 'event': 'output', 'body': arrival})

        # A team's deploy event, fed in by the host: its seq is far ahead of this dev stream's
        feed(_live(5, runKind='deploy', audience='=team/t1'))
        feed(_live(6, version=3, pinned=True))
        # The stream's own event: it must not read as a duplicate of the refused ones
        feed(_live(1))
        # A host's feed is the stream's own: a body that names no stream is taken
        feed({'eventTime': time.time(), 'logSeq': 2})
        assert _seqs(items) == [1, 2]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_pinned_stream_refuses_on_the_clients_feed_a_body_that_names_no_version():
    # It is another run's: the server stamps every control's copy with its version
    bodies = [
        _live(1, runKind='deploy', audience='=team/t1', rung='me'),
        _live(2, runKind='deploy', audience='=team/t1', rung='team', version=3, pinned=True),
    ]
    assert _taken(bodies, team_id='=team/t1', version=3) == [2]


@pytest.mark.full
def test_a_server_that_predates_the_stamps_sends_no_rung_and_a_pinned_stream_takes_its_events():
    # No rung and no version: the monitor scope decides, as before the stamps
    assert _taken([_live(1, runKind='deploy', audience='=team/t1')], team_id='=team/t1', version=3) == [1]


@pytest.mark.full
def test_a_hosts_feed_is_the_streams_own_a_pinned_stream_takes_an_unversioned_body_from_it():
    async def body():
        client = HarnessClient()
        session, items = LogEventStream(client, PROJECT, SOURCE, team_id='=team/t1', version=3), []
        await session.show('live', 0, items.append)
        await _settle()
        session.ingest_live({'type': 'event', 'event': 'output', 'body': _live(1, runKind='deploy')})
        assert _seqs(items) == [1]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_stamp_sent_as_none_reads_as_absent():
    # A pinned stream refuses a None version as it refuses none, and a None project_id falls back to projectId
    pinned = [_live(1, runKind='deploy', audience='=team/t1', rung='me', version=None)]
    assert _taken(pinned, team_id='=team/t1', version=3) == []
    fallback = [_live(1, project_id=None, projectId=PROJECT), _live(2, project_id=None, projectId='otherPipe')]
    assert _taken(fallback) == [1]


# =============================================================================
# DISK FIRST: THE CATALOG'S ORDER, AND THE WIRE NEVER TRUSTED TO BE COMPLETE
# =============================================================================

_KEYFRAME = json.dumps({'type': 'keyframe', 'ver': 2, 'status': {}, 'byPipe': {}, 'openFrames': [], 'closedRecent': []})


def _three_segments():
    """A finished run recorded over THREE segments: seq 1..3, 4..6 and 7..9, one event a second."""
    client = HarnessClient()
    spans = []
    for seg in range(3):
        first = seg * 3 + 1
        lines = [_line('output', first + i, first + i - 1, output=f'line {first + i}\n') for i in range(3)]
        client.segments[seg] = '\n'.join([_KEYFRAME, *lines]) + '\n'
        spans.append(
            {
                'id': seg,
                'seq': first,
                'startTime': BASE + first - 1,
                'endTime': BASE + first + 1,
                'chapterStart': seg == 0,
            }
        )
    client.timeline = {
        'chapters': [{'beginTime': BASE, 'beginSeq': 1, 'endTime': BASE + 8, 'outcome': 'ok'}],
        'segments': spans,
        'horizonSeq': 0,
        'completed': True,
    }
    return client


# ---- the catalog decides the order, never the cache ----


@pytest.mark.full
def test_a_session_shown_live_and_then_an_earlier_position_delivers_every_segment_between():
    async def body():
        client = _three_segments()
        session, scrubbed = LogEventStream(client, PROJECT, SOURCE), []
        # What the panes do on load: the live edge first (the newest segment is cached)
        await session.show('live', 0, _ignore)
        await _settle()
        # Then the user scrubs back into the FIRST segment, on the same session
        await session.show(BASE + 0.5, 0, scrubbed.append)
        await _settle()
        assert _seqs(scrubbed) == [2, 3, 4, 5, 6, 7, 8, 9]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_cached_copy_of_a_segment_that_was_still_being_written_is_read_again_where_it_ends():
    async def body():
        client = _three_segments()
        # The session reads the middle segment while it holds only its first event
        whole = client.segments[1]
        client.segments[1] = '\n'.join(whole.split('\n')[:2]) + '\n'
        client.timeline['segments'] = client.timeline['segments'][:2]
        session, items, again = LogEventStream(client, PROJECT, SOURCE), [], []
        await session.show(BASE + 3.5, 0, items.append)
        await _settle()
        assert _seqs(items) == []

        # It is written out and sealed, and a third segment follows
        client.segments[1] = whole
        client.timeline = _three_segments().timeline
        await session.show(BASE + 3.5, 0, again.append)
        await _settle()
        assert _seqs(again) == [5, 6, 7, 8, 9]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_position_in_a_segment_that_holds_nothing_before_it_replays_no_earlier_segment():
    async def body():
        client = _recorded_run()
        # The segment just rolled: the new one holds its keyframe and nothing else yet
        client.segments[1] = _KEYFRAME + '\n'
        client.timeline['segments'].append(
            {'id': 1, 'seq': 7, 'startTime': BASE + 50, 'endTime': BASE + 50, 'chapterStart': False}
        )
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        # The first segment is in the session's hands from an earlier look at it
        await session.show(BASE + 2.5, 0, _ignore)
        await _settle()
        await session.show('live', 0, items.append)
        await _settle()
        # Nothing of the first segment is "later" than now
        assert _seqs(items) == []
        client.push('output', _live(7, output='the next event\n'))
        assert _seqs(items) == [7]
        session.close_event_stream()

    asyncio.run(body())


# ---- the wire is never trusted to be complete ----


@pytest.mark.full
def test_a_gap_in_the_arrivals_sends_a_live_stream_back_to_the_disk():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await session.show('live', 0, items.append)
        await _settle()

        # The connection missed 7 and 8 (they are on disk); 9 arrives
        _record_more(client, 7)
        _record_more(client, 8)
        client.push('output', _live(9, output='after the gap\n'))
        # Not delivered across the gap
        assert _seqs(items) == []
        await _settle()
        assert _seqs(items) == [7, 8, 9]
        # Caught up: the very next arrival is delivered as it lands
        client.push('output', _live(10, output='live again\n'))
        assert _seqs(items) == [7, 8, 9, 10]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_an_arrival_during_that_catch_up_waits_in_the_bucket_and_is_delivered_in_order():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await session.show('live', 0, items.append)
        await _settle()

        _record_more(client, 7)
        _record_more(client, 8)
        # The catch-up's disk read is slow
        release = client.stall()
        client.push('output', _live(9, output='after the gap\n'))
        await _settle()
        client.push('output', _live(10, output='during the catch-up\n'))
        assert _seqs(items) == []
        release.set()
        await _settle()
        assert _seqs(items) == [7, 8, 9, 10]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_gap_the_disk_does_not_fill_either_is_crossed_once_the_disk_was_read_after_the_arrival():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        # What the disk was asked between the arrival and its delivery
        mark, asked = [0], []

        def on_item(item):
            if 'event' in item:
                asked[:] = client.read_log[mark[0] :]
            items.append(item)

        await session.show('live', 0, on_item)
        await _settle()
        mark[0] = len(client.read_log)
        # Seq 7 was given to an event sent to no one: neither the wire nor the disk has it
        client.push('output', _live(8, output='past a seq nobody holds\n'))
        assert _seqs(items) == []
        await _settle()
        assert _seqs(items) == [8]
        # The last segment and the catalog, each read once AFTER the arrival, and only then was the gap crossed
        # (As a set: a catalog that outlived its lifetime meanwhile adds a read of it, not a different kind)
        assert sorted(set(asked)) == ['chapters', 'segment 0']
        # Crossed, and live again: the very next arrival is delivered as it lands
        client.push('output', _live(9, output='live again\n'))
        assert _seqs(items) == [8, 9]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_run_of_gaps_is_paced_the_second_catch_up_waits_and_nothing_is_lost_meanwhile():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await session.show('live', 0, items.append)
        await _settle()
        client.push('output', _live(8, output='first gap\n'))
        await _settle()
        assert _seqs(items) == [8]

        # Another gap right after: its catch-up is not made at once
        reads = client.reads
        client.push('output', _live(10, output='second gap\n'))
        client.push('output', _live(11, output='behind it\n'))
        await _settle()
        assert _seqs(items) == [8]
        assert client.reads == reads
        # A quarter of a second after the first one began
        await _settle(0.4)
        assert _seqs(items) == [8, 10, 11]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_connection_that_comes_back_reads_the_disk_without_waiting_for_an_arrival():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await session.show('live', 0, items.append)
        await _settle()
        # The run's last events were recorded while the connection was down; nothing more will arrive
        _record_more(client, 7)
        _record_more(client, 8)
        client.reconnect()
        await _settle()
        assert _seqs(items) == [7, 8]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_live_stream_played_at_a_speed_above_0_delivers_a_catch_up_at_once_however_long_it_sat_idle():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await session.show('live', 1, items.append)
        await _settle()
        # The stream sits at the live edge with nothing arriving
        await _settle(0.6)
        # Then 8 arrives across a gap (7 is on disk)
        _record_more(client, 7)
        client.push('output', _live(8, output='after a quiet spell\n'))
        await _settle(0.15)
        # The playback clock of a live stream is now: the event is not held back by the time the stream sat idle
        assert _seqs(items) == [7, 8]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_catalog_stored_while_the_loop_walks_is_walked_too():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await session.show('live', 0, items.append)
        await _settle()

        # The recording rolled: 7, 8 and 9 are recorded in a NEW segment, which
        # the catalog the session holds does not list yet (an event is
        # recorded before it is sent, so 9 is on disk before it arrives)
        rolled = [_line('output', seq, seq - 1, output=f'rolled {seq}\n') for seq in (7, 8, 9)]
        client.segments[1] = '\n'.join([_KEYFRAME, *rolled]) + '\n'
        client.timeline['segments'].append(
            {'id': 1, 'seq': 7, 'startTime': BASE + 6, 'endTime': BASE + 8, 'chapterStart': False}
        )
        # 9 arrives across a gap, and the catch-up's read of the OLD last segment is slow
        release = client.stall()
        client.push('output', _live(9, output='after the gap\n'))
        await _settle()
        # While the walk waits, another reader of this session (a bucket split
        # does this) stores the catalog that lists the new segment, asked
        # after the arrival
        await session._refresh_timeline(force=True)
        release.set()
        await _settle()
        # The walk that was under way never saw the new segment; it is not taken as proof that nothing lies before 9
        assert _seqs(items) == [7, 8, 9]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_reconnect_that_lands_while_the_loop_is_walking_is_not_lost():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await session.show('live', 0, items.append)
        await _settle()

        # 8 arrives across a gap (7 and 8 are on disk), and the catch-up's read is slow
        _record_more(client, 7)
        _record_more(client, 8)
        release = client.stall()
        client.push('output', _live(8, output='after the gap\n'))
        await _settle()
        # While the loop waits the connection drops and comes back. Meanwhile
        # the recording rolled, and 9 and 10 were recorded in a new segment
        # and sent to no one
        rolled = [_line('output', seq, seq - 1, output=f'rolled {seq}\n') for seq in (9, 10)]
        client.segments[1] = '\n'.join([_KEYFRAME, *rolled]) + '\n'
        client.timeline['segments'].append(
            {'id': 1, 'seq': 9, 'startTime': BASE + 8, 'endTime': BASE + 9, 'chapterStart': False}
        )
        client.reconnect()
        release.set()
        await _settle()
        # No arrival will ever reveal 9 and 10: the loop under way reads the catalog again before it hands over
        assert _seqs(items) == [7, 8, 9, 10]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_read_already_in_flight_is_not_taken_for_a_read_of_a_segment_sealed_after_it_was_asked():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await session.show('live', 0, items.append)
        await _settle()

        # Another reader of the session asks for the last segment, and the answer is slow
        release = client.stall()
        other = asyncio.ensure_future(session._extend_segment(session._cache[0]))
        await _stalled(client, other)
        # Then 7 is recorded in it, it is sealed, and the next segment opens at 8
        _record_more(client, 7)
        rolled = [_line('output', seq, seq - 1, output=f'rolled {seq}\n') for seq in (8, 9)]
        client.segments[1] = '\n'.join([_KEYFRAME, *rolled]) + '\n'
        client.timeline['segments'].append(
            {'id': 1, 'seq': 8, 'startTime': BASE + 7, 'endTime': BASE + 8, 'chapterStart': False}
        )
        # The connection comes back: the loop reads the new catalog and walks, while that read is still out
        client.reconnect()
        await _settle()
        release.set()
        await other
        await _settle()
        # The slow read was asked before 7 was written: the walk reads the segment itself before it passes it
        assert _seqs(items) == [7, 8, 9]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_an_empty_answer_for_the_last_segment_has_a_time_too():
    async def body():
        client = _recorded_run()
        # The recording rolled: a second segment is listed, and nothing is written to it yet
        client.timeline['segments'].append(
            {'id': 1, 'seq': 7, 'startTime': BASE + 6, 'endTime': BASE + 6, 'chapterStart': False}
        )
        session = LogEventStream(client, PROJECT, SOURCE)
        await session.show('live', 0, _ignore)
        await _settle()
        session.pause()

        # Another reader asks for that segment while it is still empty, and the answer is slow
        release = client.stall()
        other = asyncio.ensure_future(session._ensure_segment(1))
        await _stalled(client, other)
        # 7, 8 and 9 are recorded; only 9 reaches this connection
        rolled = [_line('output', seq, seq - 1, output=f'rolled {seq}\n') for seq in (7, 8, 9)]
        client.segments[1] = '\n'.join([_KEYFRAME, *rolled]) + '\n'
        client.push('output', _live(9, output='after the gap\n'))
        # The catalog is read after the arrival, and the stream resumes while the slow answer is still out
        await session._refresh_timeline(force=True)
        resumed = []
        await session.play(None, 0, resumed.append)
        await _settle()
        release.set()
        await other
        await _settle()
        # One asked before the arrival does not prove the gap empty
        assert _seqs(resumed) == [7, 8, 9]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_catalog_answer_that_was_on_its_way_when_the_connection_came_back_does_not_undo_the_reconnect():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await session.show('live', 0, items.append)
        await _settle()

        # 8 arrives across a gap (7 and 8 are on disk), and the catch-up's read of the segment is slow
        _record_more(client, 7)
        _record_more(client, 8)
        release_segment = client.stall()
        client.push('output', _live(8, output='after the gap\n'))
        await _stalled(client)
        # Another reader asks for the catalog, and that answer is slow too: it is the catalog as it is NOW
        release_catalog = client.stall()
        other = asyncio.ensure_future(session._refresh_timeline(force=True))
        await _stalled(client, other)
        # The connection drops and comes back. Meanwhile the recording rolled:
        # 9 and 10 were recorded in a new segment and sent to no one
        rolled = [_line('output', seq, seq - 1, output=f'rolled {seq}\n') for seq in (9, 10)]
        client.segments[1] = '\n'.join([_KEYFRAME, *rolled]) + '\n'
        client.timeline['segments'].append(
            {'id': 1, 'seq': 9, 'startTime': BASE + 8, 'endTime': BASE + 9, 'chapterStart': False}
        )
        client.reconnect()
        # The old catalog arrives AFTER the reconnect, then the segment
        release_catalog.set()
        await other
        release_segment.set()
        await _settle()
        # It was asked before the reconnect: stored, but not taken for a fresh one
        assert _seqs(items) == [7, 8, 9, 10]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_an_empty_answer_for_a_span_that_is_no_longer_the_last_is_asked_again():
    async def body():
        client = _recorded_run()
        # The recording rolled: a second segment is listed, and nothing is written to it yet
        client.timeline['segments'].append(
            {'id': 1, 'seq': 7, 'startTime': BASE + 6, 'endTime': BASE + 6, 'chapterStart': False}
        )
        session = LogEventStream(client, PROJECT, SOURCE)
        await session.show('live', 0, _ignore)
        await _settle()
        session.pause()

        # Another reader asks for that segment while it is still empty, and the answer is slow
        release = client.stall()
        other = asyncio.ensure_future(session._ensure_segment(1))
        await _stalled(client, other)
        # 7 is recorded in it, it is sealed, and a third segment opens with 8 and 9
        client.segments[1] = '\n'.join([_KEYFRAME, _line('output', 7, 6, output='in the second segment\n')]) + '\n'
        rolled = [_line('output', seq, seq - 1, output=f'rolled {seq}\n') for seq in (8, 9)]
        client.segments[2] = '\n'.join([_KEYFRAME, *rolled]) + '\n'
        client.timeline['segments'].append(
            {'id': 2, 'seq': 8, 'startTime': BASE + 7, 'endTime': BASE + 8, 'chapterStart': False}
        )
        # The session reads the catalog that lists the third segment, and the stream resumes while the slow answer is still out
        await session._refresh_timeline(force=True)
        resumed = []
        await session.play(None, 0, resumed.append)
        await _settle()
        release.set()
        await other
        await _settle()
        # "Nothing there" was asked before 7 was written: the walk asks again before it goes on to the third segment
        assert _seqs(resumed) == [7, 8, 9]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_position_is_read_from_the_span_that_covers_it_when_the_read_ends():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await _settle(0.02)
        # The seek's catalog read, and then its segment read, are both slow
        release_catalog = client.stall()
        seeking = asyncio.ensure_future(session.seek(BASE + 50))
        await _stalled(client, seeking)
        release_segment = client.stall()
        release_catalog.set()
        await _stalled(client, seeking)
        # The recording rolled meanwhile: 7 was recorded at BASE + 40, BEFORE the position, in a new segment
        client.segments[1] = '\n'.join([_KEYFRAME, _line('output', 7, 40, output='before the position\n')]) + '\n'
        client.timeline['segments'].append(
            {'id': 1, 'seq': 7, 'startTime': BASE + 40, 'endTime': BASE + 40, 'chapterStart': False}
        )
        await session._refresh_timeline(force=True)
        release_segment.set()
        await seeking
        await session.play(None, 0, items.append)
        await _settle()
        # 7 is part of the state AT the position, never an event after it
        assert _seqs(items) == []
        session.close_event_stream()

    asyncio.run(body())


def test_a_fetch_that_is_done_but_not_yet_collected_is_not_joined():
    async def body():
        client = _recorded_run()
        client.timeline['segments'].append(
            {'id': 1, 'seq': 7, 'startTime': BASE + 6, 'endTime': BASE + 6, 'chapterStart': False}
        )
        client.segments[1] = '\n'.join([_KEYFRAME, _line('output', 7, 6, output='written since\n')]) + '\n'
        session = LogEventStream(client, PROJECT, SOURCE)
        # An older fetch that found nothing, DONE, whose done-callback has not run yet
        done = asyncio.get_running_loop().create_future()
        done.set_result(None)
        session._loading[1] = done
        # The caller that asks again gets a read of its own, not the old answer
        seg = await session._ensure_segment(1)
        assert seg is not None
        assert [event['body']['logSeq'] for event in seg.events] == [7]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_seek_joined_to_an_older_empty_answer_for_its_span_asks_again():
    async def body():
        client = _recorded_run()
        # The recording rolled: a second segment is listed, and nothing is written to it yet
        client.timeline['segments'].append(
            {'id': 1, 'seq': 7, 'startTime': BASE + 50, 'endTime': BASE + 50, 'chapterStart': False}
        )
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await _settle(0.02)
        # Another reader asks for that segment while it is still empty, and the answer is slow
        release = client.stall()
        other = asyncio.ensure_future(session._ensure_segment(1))
        await _stalled(client, other)
        # 7 and 8 are recorded in it, both before the position the seek asks for
        rolled = [_line('output', seq, 45 + seq, output=f'rolled {seq}\n') for seq in (7, 8)]
        client.segments[1] = '\n'.join([_KEYFRAME, *rolled]) + '\n'
        seeking = asyncio.ensure_future(session.seek(BASE + 60))
        await _settle()
        release.set()
        await other
        await seeking
        await session.play(None, 0, items.append)
        await _settle()
        # 7 and 8 are the state AT the position, never events after it
        assert _seqs(items) == []
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_an_older_empty_answer_for_the_last_span_is_asked_again_before_the_walk_hands_over():
    async def body():
        client = _recorded_run()
        # The recording rolled: a second segment is listed, and nothing is written to it yet
        client.timeline['segments'].append(
            {'id': 1, 'seq': 7, 'startTime': BASE + 6, 'endTime': BASE + 6, 'chapterStart': False}
        )
        session = LogEventStream(client, PROJECT, SOURCE)
        await session.show('live', 0, _ignore)
        await _settle()
        session.pause()
        # Another reader asks for that segment while it is still empty, and the answer is slow
        release = client.stall()
        other = asyncio.ensure_future(session._ensure_segment(1))
        await _stalled(client, other)
        # 7 is recorded and sent to no one: no arrival will reveal it
        client.segments[1] = '\n'.join([_KEYFRAME, _line('output', 7, 6, output='recorded, never sent\n')]) + '\n'
        resumed = []
        await session.play(None, 0, resumed.append)
        await _settle()
        release.set()
        await other
        await _settle()
        assert _seqs(resumed) == [7]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_segment_evicted_while_its_reader_waited_is_not_put_back_by_the_touch():
    async def body():
        client = _recorded_run()
        session = LogEventStream(client, PROJECT, SOURCE)
        await session.show('live', 0, _ignore)
        await _settle()
        seg = session._cache.pop(0)
        # No KeyError, and nothing re-enters the cache
        session._touch(seg)
        assert 0 not in session._cache
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_runs_end_is_followed_by_one_more_read_of_the_disk_for_the_run_end_marker():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await session.show('live', 0, items.append)
        await _settle()
        # The task's end is the last event the server sends of a run
        client.segments[0] += _line('apaevt_task', 7, 6, action='end') + '\n'
        client.push('apaevt_task', _live(7, action='end'))
        assert _seqs(items) == [7]
        # The run-end marker is recorded after it and never sent: no arrival will ever reveal it
        _record_more(client, 8)
        await _settle(1.2)
        assert _seqs(items) == [7, 8]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_two_reads_of_one_segment_at_once_append_what_was_recorded_once():
    async def body():
        client = _recorded_run()
        session = LogEventStream(client, PROJECT, SOURCE)
        await session.show('live', 0, _ignore)
        await _settle()
        seg = session._cache[0]
        _record_more(client, 7)
        # The first read is slow; a second caller asks for the same segment meanwhile
        release = client.stall()
        first = asyncio.ensure_future(session._extend_segment(seg))
        second = asyncio.ensure_future(session._extend_segment(seg))
        await _stalled(client)
        release.set()
        await asyncio.gather(first, second)
        assert [event['body']['logSeq'] for event in seg.events] == [1, 2, 3, 4, 5, 6, 7]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_seq_is_a_whole_number_a_boolean_is_not_a_continuum_stamp():
    async def body():
        client = HarnessClient()
        session, items = LogEventStream(client, PROJECT, SOURCE), []
        await session.show('live', 0, items.append)
        await _settle()
        # True == 1 in Python: it must not pass for the stream's first seq
        client.push('output', _live(True, output='not an event of the continuum\n'))
        assert _seqs(items) == []
        client.push('output', _live(1, output='the first event\n'))
        assert _seqs(items) == [1]
        session.close_event_stream()

    asyncio.run(body())


# ---- a callback that fails ----


@pytest.mark.full
def test_a_callback_that_raises_loses_nothing_and_stops_nothing():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []

        def on_item(item):
            items.append(item)
            if 'snapshot' in item or item['event']['body']['logSeq'] == 3:
                raise RuntimeError('the consumer failed')

        await session.show(BASE - 50, 0, on_item)
        await _settle()
        # Every event reached the callback, the one that raised included
        assert _seqs(items) == [1, 2, 3, 4, 5, 6]
        # And the stream is still alive at the live edge
        client.push('output', _live(7, output='still delivering\n'))
        assert _seqs(items) == [1, 2, 3, 4, 5, 6, 7]
        # Reported through the client's debug channel, once per failure
        assert len([message for message in client.debug if 'the consumer failed' in message]) == 2
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_a_debug_callback_that_raises_while_the_failure_is_reported_stops_nothing_either():
    async def body():
        client = _recorded_run()
        client.debug_raises = True
        session, items = LogEventStream(client, PROJECT, SOURCE), []

        def on_item(item):
            items.append(item)
            if 'event' in item and item['event']['body']['logSeq'] == 3:
                raise RuntimeError('the consumer failed')

        await session.show(BASE - 50, 0, on_item)
        await _settle()
        assert _seqs(items) == [1, 2, 3, 4, 5, 6]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_an_exception_that_cannot_even_be_put_into_words_stops_nothing():
    class Wordless(Exception):
        def __str__(self):
            raise RuntimeError('no words')

    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []

        def on_item(item):
            items.append(item)
            if 'event' in item and item['event']['body']['logSeq'] == 3:
                raise Wordless()

        await session.show(BASE - 50, 0, on_item)
        await _settle()
        assert _seqs(items) == [1, 2, 3, 4, 5, 6]
        session.close_event_stream()

    asyncio.run(body())


@pytest.mark.full
def test_an_async_callback_is_run_and_one_that_raises_is_reported_the_same_way():
    async def body():
        client = _recorded_run()
        session, items = LogEventStream(client, PROJECT, SOURCE), []

        async def on_item(item):
            items.append(item)
            if 'event' in item and item['event']['body']['logSeq'] == 3:
                raise RuntimeError('the async consumer failed')

        await session.show(BASE - 50, 0, on_item)
        await _settle()
        # The coroutine each call returns is scheduled, never dropped
        assert _seqs(items) == [1, 2, 3, 4, 5, 6]
        assert len([message for message in client.debug if 'the async consumer failed' in message]) == 1
        session.close_event_stream()

    asyncio.run(body())


# ---- the monitor registration ----


@pytest.mark.full
def test_the_monitor_is_registered_through_the_clients_ref_count_and_released_once():
    async def body():
        client = _recorded_run()
        session = LogEventStream(client, PROJECT, SOURCE)
        await _settle(0.01)
        # At construction, as the TypeScript session does, by the client's own ref-counted call
        assert client.monitors == [({'project_id': PROJECT, 'source': SOURCE}, ['all'])]
        # A show adds no second count
        await session.show('live', 0, _ignore)
        await _settle()
        assert len(client.monitors) == 1

        session.close_event_stream()
        session.close_event_stream()
        await _settle(0.01)
        assert client.released == client.monitors
        assert client.connect_listeners == []

    asyncio.run(body())


@pytest.mark.full
def test_a_monitor_the_server_refused_is_never_released():
    async def body():
        client = _recorded_run()
        client.refuse_monitors = True
        session = LogEventStream(client, PROJECT, SOURCE)
        await _settle(0.01)
        session.close_event_stream()
        await _settle(0.01)
        # That count would be another holder of the key
        assert client.released == []

    asyncio.run(body())


@pytest.mark.full
def test_a_monitor_the_server_refused_is_asked_for_again_by_the_next_positioning():
    async def body():
        client = _recorded_run()
        client.refuse_monitors = True
        session = LogEventStream(client, PROJECT, SOURCE)
        await _settle(0.01)
        assert client.monitors == []
        # The server takes it this time
        client.refuse_monitors = False
        await session.seek('live')
        assert len(client.monitors) == 1
        session.close_event_stream()
        await _settle(0.01)
        assert client.released == client.monitors

    asyncio.run(body())


@pytest.mark.full
def test_a_session_built_outside_a_loop_registers_its_monitor_with_its_first_position():
    client = _recorded_run()
    session = LogEventStream(client, PROJECT, SOURCE)
    assert client.monitors == []

    async def body():
        await session.seek('live')
        assert len(client.monitors) == 1
        session.close_event_stream()
        await _settle(0.01)
        assert client.released == client.monitors

    asyncio.run(body())


@pytest.mark.full
def test_a_scoped_and_pinned_streams_monitor_key_names_its_audience_and_its_version():
    async def body():
        client = HarnessClient()
        session = LogEventStream(client, PROJECT, SOURCE, team_id='=team/t1', version=3)
        personal = LogEventStream(client, PROJECT, SOURCE, run_kind='deploy')
        await _settle(0.01)
        assert [key for key, _ in client.monitors] == [
            {'project_id': PROJECT, 'source': SOURCE, 'team_id': '=team/t1', 'version': 3},
            {'project_id': PROJECT, 'source': SOURCE, 'run_kind': 'deploy'},
        ]
        session.close_event_stream()
        personal.close_event_stream()

    asyncio.run(body())


def test_get_chapters_rejects_after_close_without_issuing_rpcs():
    async def body():
        # Cold closed session: no chapters RPC sent
        cold_client = _recorded_run()
        cold = LogEventStream(cold_client, PROJECT, SOURCE)
        cold.close_event_stream()
        with pytest.raises(RuntimeError, match='LogEventStream is closed'):
            await cold.get_chapters()
        assert cold_client.read_log == []

        # Warm closed session: cached timeline does not bypass closed guard
        warm_client = _recorded_run()
        warm = LogEventStream(warm_client, PROJECT, SOURCE)
        assert len(await warm.get_chapters()) == 1
        warm.close_event_stream()
        with pytest.raises(RuntimeError, match='LogEventStream is closed'):
            await warm.get_chapters()
        assert warm_client.read_log == ['chapters']

        # Close during an in-flight refresh: late reply does not populate _timeline and call rejects
        inflight_client = _recorded_run()
        release = inflight_client.stall()
        inflight = LogEventStream(inflight_client, PROJECT, SOURCE)
        task = asyncio.ensure_future(inflight.get_chapters())
        await _stalled(inflight_client, task)
        inflight.close_event_stream()
        release.set()
        with pytest.raises(RuntimeError, match='LogEventStream is closed'):
            await task
        assert inflight._timeline is None

    asyncio.run(body())


def test_flow_calls_pairs_an_agent_runs_calls_with_their_time_and_tokens():
    # The same events and rows as flowCalls in tests/log-stream-show.test.ts
    from rocketride import flow_calls

    def flow(op, component, t, trace=None, trace_id='n.e.1'):
        body = {'id': 3, 'traceId': trace_id, 'op': op, 'component': component, 'eventTime': t, 'trace': trace or {}}
        return {'type': 'event', 'event': 'apaevt_flow', 'body': body}

    ask = {'lane': 'invoke', 'data': {'param': {'type': 'IInvokeLLM.Ask'}}}
    tokens = {'input': 100, 'output': 20}
    answered = {'result': 'continue', 'data': {'result': {'tokens': tokens}}}
    capped = {'truncated': True}
    cut = {'__truncated': True}
    events = [
        flow('enter', 'agent_1', 10.0, capped),
        flow('enter', 'llm_1', 10.5, ask),
        flow('enter', 'tool_1', 10.75, {'lane': 'invoke'}),
        flow('enter', 'tool_1', 10.75, {'lane': 'invoke'}),
        flow('leave', 'tool_1', 11.0, {'result': 'continue'}),
        flow('leave', 'llm_1', 12.0, answered),
        flow('leave', 'tool_1', 12.5, {'result': 'error', 'error': 'boom', 'data': cut}),
        flow('enter', 'llm_1', 13.0, ask),
        flow('leave', 'llm_1', 13.5, {'result': 'continue'}, 'n.e.2'),
        flow('leave', 'agent_1', 14.0, {'lane': 'questions', 'result': 'continue'}),
    ]

    def row(component, lane, start, end=None, result=None, **rest):
        seconds = None if end is None else end - start
        out = {'pipe': 3, 'component': component, 'lane': lane, 'type': None, 'start': start, 'end': end}
        return {**out, 'seconds': seconds, 'result': result, 'error': None, 'tokens': None, 'truncated': False, **rest}

    assert flow_calls(events) == [
        row('agent_1', 'questions', 10.0, 14.0, 'continue', truncated=True),
        row('llm_1', 'invoke', 10.5, 12.0, 'continue', type='IInvokeLLM.Ask', tokens=tokens),
        row('tool_1', 'invoke', 10.75, 12.5, 'error', error='boom', truncated=True),
        row('tool_1', 'invoke', 10.75, 11.0, 'continue'),
        row('llm_1', 'invoke', 13.0, type='IInvokeLLM.Ask'),
    ]
