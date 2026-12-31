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
LogEventStream — the DVR session over one source continuum.

The PUBLIC replay/monitoring surface: consumers think in positions,
chapters, traces, and console — segments, keyframes, and deltas are
invisible internals (the codec lives in the internal ``_log_codec``
module and is never part of the SDK surface).

PROTOCOL (seed-then-stream): ``seek(pos)`` positions the session; the
``get_*()`` calls seed panels from state-at-position (each answer is "as
of seq S" — the watermark); ``play(speed, cb)`` then delivers
reconstructed events strictly AFTER the watermark, in order, paced by
speed (0 = as fast as possible, 1 = real time, 10 = 10x). Playing from a
past position AUTO-PINS on catching the wall clock — replay flows into
live with no seam. Live is not a separate mode: it is the position
pinned to now.

THE ONE CALL: ``show(pos, speed, cb)`` is the whole protocol in one verb,
"show this time, and play forward". It delivers one snapshot of the state
at the position, then every later event, whether or not a log exists
there: a stream that never logged, a position between two runs and a
server not reachable yet all simply deliver nothing until there is
something. The session hears its own stream's live events from the
client, so a host routes nothing in (``ingest_live`` remains for hosts
whose transport cannot give the session the client's events).

Usage:
    session = client.log.open_event_stream('proj-1', 'chat_1', 'dev')
    await session.seek('live')
    status = await session.get_status()
    await session.play(None, 0, lambda item: handle(item['event']))
    ...
    session.close_event_stream()
"""

from __future__ import annotations

import asyncio
import json
import math
import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Callable, Dict, List, Optional, Union

from ._log_codec import SegmentDecoder, fold_status_event as _fold_status_event, normalize_stamps
from .types.log import (
    LogEvent,
    LogPlayItem,
    LogShowItem,
    LogTraceDetail,
    LogTraceSummary,
    LogTracesResult,
)

if TYPE_CHECKING:
    from .client import RocketRideClient

# A position on the continuum: epoch seconds, or 'live' (pinned to now).
LogPosition = Union[float, str]


def _seq_of(ev: LogEvent) -> int:
    """The event's continuum seq — body.logSeq, the only place it lives."""
    return int((ev.get('body') or {}).get('logSeq') or 0)


def _time_of(ev: LogEvent) -> float:
    """The event's continuum emission time — body.eventTime."""
    return float((ev.get('body') or {}).get('eventTime') or 0.0)


# Timeline cache lifetime — chapters/segments are one small server read.
_TIMELINE_TTL_S = 5.0

# Max traces a get_traces() call may request (the recency-window contract).
_MAX_TRACES = 50

# Events delivered between event-loop yields when playing at speed 0.
_FLAT_OUT_BATCH = 250

# How long a failed read waits before it is made again, in seconds: show()
# reaching a position it could not read (the server is not reachable yet),
# and the delivery loop after a read that failed mid-delivery (the
# connection dropped).
_SHOW_RETRY_S = 1.0

# The least time, in seconds, between two catch-ups a gap in the wire's
# sequence asks for (see _catch_up).
#
# Why it exists: gaps are NORMAL on a healthy connection (the server records
# the run-begin and run-end markers and never sends them; an event it routes
# to no control still takes a seq; on an engine shared with another control
# every event of that control is a gap here), and each catch-up is two round
# trips (the catalog and the last segment). Unpaced, a stream whose wire
# skips seqs all the time would make two requests per event. The first gap
# is read at once; the next no sooner than this after it. A quarter of a
# second: short enough that a live log does not visibly lag, long enough to
# turn a burst of gaps into one read.
_CATCH_UP_S = 0.25

# How long, in seconds, after a run's end is delivered the disk is read once
# more, for the run-end marker the server records after it and never sends
# (see _arm_tail_read).
_TAIL_READ_S = 1.0

# Live-bucket split trigger (approx serialized bytes retained): crossing it
# reloads the catalog and SPLITS the bucket — events provably covered by a
# SEALED server segment (seq below the active segment's first seq) drop out
# (they are fetchable as real segments now); the still-buffered suffix stays.
# Residue is therefore at most the active segment (~16MB), so the trigger
# always frees the sealed portion — the bucket stays bounded through an
# arbitrarily long live watch.
_LIVE_BUCKET_SPLIT_BYTES = 24 * 1024 * 1024

# The live bucket's segment id — sorts AFTER every server segment id, so
# ordered walks (pump, trace collection) reach it last, exactly like the
# newest segment it conceptually is.
_LIVE_BUCKET_ID = 2**53

# Resident decoded-segment cap. Eviction is LEAST RECENTLY USED — every real
# access pattern (playback, seeded folds, trace expansion) touches the
# segments that matter for the current position, so recency tracks the
# needle without position math. Evicted segments re-materialize with one raw
# fetch (sealed segments are immutable).
_MAX_RESIDENT_SEGMENTS = 6


@dataclass
class _CachedSegment:
    """One cached (decoded) segment; the decoder persists for active growth."""

    id: int
    keyframe: Optional[Dict[str, Any]] = None
    events: List[LogEvent] = field(default_factory=list)
    decoder: SegmentDecoder = field(default_factory=SegmentDecoder)
    # Byte offset to continue fetching from (active segments grow).
    next_offset: Optional[int] = 0
    # True when the fetch reached the segment's end at fetch time.
    final: bool = False
    # The session's clock when the last read of this segment was ASKED: a
    # read asked after an event arrived holds everything recorded before
    # that event.
    checked_at: int = 0
    # The read of this segment in flight, if any: a second caller awaits it
    # instead of reading the same bytes and appending them twice.
    extending: Optional['asyncio.Future'] = None


class LogEventStream:
    """
    A stateful DVR session over one source continuum.

    Create via ``client.log.open_event_stream()``; dispose with
    ``close_event_stream()``. Everything is relative to the session's
    position — a seek re-anchors it, the ``get_*()`` reads seed panels as
    of it, and ``play()`` streams forward from it.

    OWNERSHIP: ONE generation, and the last transport call wins.

    The transport calls are ``seek(pos)``, ``show(pos)``, ``play(pos)``,
    ``play(None)`` (positionless: a resume), ``pause()`` and
    ``close_event_stream()``. Each takes the session's one generation the
    moment it is called (``_take()``). Whatever an earlier call still has in
    flight compares its own generation after every await and stops when it
    is no longer the newest, so a server answer that arrives late never
    positions, snapshots, starts or re-pins anything. The ``get_*()`` reads
    and ``ingest_live()`` take nothing.

    What each call does at once, before its first await::

        call         the position                   the delivery under way
        -----------  -----------------------------  ---------------------------------
        seek(pos)    unchanged until it is read     stopped; arrivals are kept
        show(pos)    unchanged until it is read     stopped; arrivals are kept
        play(pos)    unchanged until it is read     stopped; arrivals are kept
        play(None)   kept, watermark included       restarted: ONE loop, the new
                                                    callback and speed
        pause()      frozen where it is, unpinned   stopped
        close        (the session is unusable)      stopped

    and then, only if it is still the newest call: ``seek`` commits the
    position and delivers nothing (the next ``play()``/``show()`` does);
    ``show`` commits the position, sends its ONE snapshot and starts
    delivering, going live where the recording ends; ``play(pos)`` commits
    the position and starts delivering, pausing where a finished recording
    ends.

    What a call still in flight does when a later call lands on it. The
    later call is the column; every cell is pinned by a test in
    ``tests/test_log_stream_show.py``::

        in flight                  seek / show / play(pos)    play(None)               pause()                close
        -------------------------  -------------------------  -----------------------  ---------------------  ---------------
        a positioning read         commits nothing; a show    commits nothing: the     commits nothing: the   commits nothing
        (seek, show, play(pos))    or play(pos) then never    position stays where     position stays frozen
                                   starts                     the resume found it
        a show positioned (before  delivers no event          delivers no event        delivers no event      delivers no event
        or inside its snapshot
        handler)
        a show's retry (server     cancelled                  cancelled                cancelled              cancelled
        unreachable)
        a delivery (the history    stopped at once; arrivals  restarted with the new   stopped                stopped
        loop, live arrivals, a     are kept and belong to     callback
        read's retry)              the call that starts the
                                   next delivery

    A ``seek`` and a ``play(pos)`` have no window of their own after the
    position: a seek ends when it commits, and a play(pos) starts delivering
    in the same step.

    A read that fails is not a replacement: a show's positioning is tried
    again with the generation it took, and a delivery read is made again
    from the delivered watermark, each every second until it succeeds or a
    later call takes the transport.

    LIVE ARRIVALS: an arrival is delivered directly ONLY when the delivery
    loop has nothing left to deliver.

    Every arrival goes into the live bucket first. The delivery loop walks
    the recording in the CATALOG's order, from the segment that holds the
    next seq, and reaches the bucket LAST. Only when that walk has run out
    does the loop hand over (``_direct``), and from then on an arrival that
    is the very next seq goes straight to the callback. Until then an
    arrival waits its turn in the bucket, whatever the loop is doing: not
    started (a ``play()`` whose loop has made no read yet), reading (a
    positioning read, the history walk), pacing (timed playback), or
    waiting to make a failed read again. Delivered at once it would move the
    watermark past events the disk holds and the loop has not delivered yet,
    and those would never be delivered. Every transport call ends the direct
    state together with the delivery it stops (``_take()``), so the next
    loop starts with its own walk to finish.

    DISK FIRST: the disk is the record, the wire a faster copy of part of it.

    The server records every event before it sends it, and records more than
    it sends (the run-begin and run-end markers; whatever was sent while
    this connection was down). So the wire alone cannot be trusted to be
    complete:

    - in the direct state an arrival is delivered only when it is the very
      next seq. A gap sends the stream back to the delivery loop, which
      reads the disk up to that arrival, delivers what it finds, then the
      arrival;
    - a connection that comes back does the same without waiting for an
      arrival to reveal the gap (none may come: the run may have ended);
    - the loop itself delivers a bucket event across a gap only when the
      catalog and the last segment were read AFTER that event arrived: a
      read asked later holds everything recorded before it. It judges that
      on the catalog its own walk used, never on one stored meanwhile;
    - a run's end is followed by one more read of the disk a moment later:
      the run-end marker is recorded after the last event sent, so no
      arrival would ever reveal it.

    A gap the disk does not fill either (a seq the server gave an event it
    sent to no one) is then crossed. The disk reads a gap asks for are paced
    wherever the loop makes them (``_CATCH_UP_S``), so a wire that skips
    seqs constantly costs a read per interval; arrivals wait in the bucket
    meanwhile and nothing is lost. A stream that is live keeps its playback
    clock at now through a catch-up, so a paced playback (speed above 0)
    never holds a live event back by the time it sat idle.

    A CALLBACK THAT FAILS does not stop the stream: the failure is reported
    through the client's debug channel (``debug_message``) and delivery goes
    on with the next event.
    """

    def __init__(
        self,
        client: RocketRideClient,
        project_id: str,
        source: str,
        *,
        team_id: str = '',
        run_kind: str = '',
        owner: str = '',
        version: Optional[int] = None,
    ) -> None:
        """
        Bind the session to its client and stream identity.

        Args:
            client: The owning RocketRideClient.
            project_id: Pipeline project id.
            source: Source component id.
            team_id: A team id addresses that team's deploy continuum;
                omitted = the caller's own stream (see run_kind).
            run_kind: Teamless-scope selector: ''/'dev' = the caller's dev
                stream; 'deploy' = the caller's personal (@me) deploy
                stream. Ignored when team_id is set.
            owner: The run's owner as its task row carried it, passed back
                unchanged: the tree its log lives in (reads only; the live
                subscription keeps team_id / run_kind).
            version: A pinned run's version (its stream is its own).
        """
        self._client = client
        self._project_id = project_id
        self._source = source
        self._team_id = team_id
        self._run_kind = run_kind
        self._owner = owner
        self._version = version

        # Timeline (chapters + segment spans) cache.
        self._timeline: Optional[Dict[str, Any]] = None
        self._timeline_at = 0.0
        # Catalog reads as they were ASKED, and the newest one whose answer
        # is stored. Answers can arrive out of order (a slow one after a
        # later, faster one), and an older answer must never replace a
        # newer catalog.
        self._timeline_asked = 0
        self._timeline_stored = 0
        # Decoded-segment cache, keyed by segment id.
        self._cache: Dict[int, _CachedSegment] = {}
        # The LIVE BUCKET — incoming live events held as a segment like any
        # other: it sorts after every server segment, its span is its
        # events' seq range, and every read/walk iterates it uniformly. It
        # shrinks by SPLITTING: events the server provably holds (sealed
        # segments per the catalog, or a fetched active-segment prefix)
        # drop out; the still-buffered suffix remains.
        #
        # INVARIANT: the bucket is NEVER discarded. Nothing leaves it
        # except a PROVABLY server-backed prefix (sealed per a fresh
        # catalog, or bytes actually fetched from disk) and exact
        # duplicate arrivals — no size cap, no age cap, no drop-on-error.
        # Unbacked events outlive any failure short of closing the
        # session.
        self._live = _CachedSegment(id=_LIVE_BUCKET_ID, final=False)
        # Approximate serialized size of the bucket + split-in-flight guard.
        self._live_bytes = 0
        self._reconciling = False
        self._reconcile_task: Optional[asyncio.Task] = None
        # The session's own clock: one tick per arrival and per disk read
        # asked, so "this read was asked after that event arrived" is an
        # exact comparison (wall-clock times tie). The server records an
        # event before it sends it, so a read asked after an arrival holds
        # everything recorded before that arrival: that is what tells the
        # delivery loop whether it may deliver a bucket event across a gap
        # in the sequence, or must read the disk first (see DISK FIRST in
        # the class docstring).
        self._clock = 0
        # The clock when each bucket event arrived (beside _live.events).
        self._arrivals: List[int] = []
        # The clock when the stored catalog was asked for, and when it was
        # stored.
        self._catalog_asked_at = 0
        # The clock when the catalog was last declared stale (a reconnect, a
        # run's end, a failed read). Only a catalog ASKED after it counts as
        # fresh: an answer that was already on its way when the catalog was
        # declared stale is stored like any other (the catalog only moves
        # forward) but does not satisfy the declaration, so it cannot
        # quietly undo it.
        self._stale_at = 0
        self._catalog_stored_at = 0
        # When the last catch-up a gap asked for began (wall-clock seconds):
        # paces the ones a run of gaps asks for.
        self._caught_up_at = 0.0
        # Highest seq ever fetched from disk — arrivals at/below it are
        # already stored.
        self._max_disk_seq = 0

        # The DVR position (epoch seconds) and whether it is pinned to now.
        self._base_pos = 0.0
        self._pinned = False
        # Seed watermark: get_*() answers are as-of this seq; play > it.
        self._watermark = 0

        self._playing = False
        self._speed = 1.0
        self._callback: Optional[Callable[[LogPlayItem], None]] = None
        self._pump_task: Optional[asyncio.Task] = None
        # The stream's monitor registration with the client (ref-counted
        # there, so a reconnect subscribes it again and a caller's own
        # monitor on the same key cannot narrow it): whether the client
        # holds it, and the registration in flight.
        self._monitor_registered = False
        self._monitor_task: Optional[asyncio.Task] = None
        self._release_task: Optional[asyncio.Task] = None
        # Segments being fetched for the first time, by id: a second caller
        # awaits the same fetch instead of making a second copy.
        self._loading: Dict[int, 'asyncio.Future'] = {}
        # Segments whose fetch found nothing there, by id: the session clock
        # when that read was asked (see _next_event, the last span).
        self._empty_at: Dict[int, int] = {}
        # A run's end was delivered, so its run-end marker is due: the
        # server records that marker after the last event it sends and never
        # sends it, so no arrival will ever reveal it. One delayed disk read
        # fetches it (see _arm_tail_read).
        self._tail_due = False
        self._tail_task: Optional[asyncio.Task] = None
        # Async callbacks in flight (see _deliver): held so none is collected
        # before it finished.
        self._callback_tasks: set = set()
        self._closed = False

        # THE transport generation (see OWNERSHIP in the class docstring):
        # every transport call (seek, show, play with or without a position,
        # pause, close) takes a new one through _take(). Whatever an earlier
        # call still has in flight compares its own generation after every
        # await and stops when it is no longer the newest.
        self._generation = 0
        # Arrivals go straight to the callback (see LIVE ARRIVALS in the
        # class docstring). Set by the delivery loop alone, when its walk
        # has run out and it has delivered what the bucket held; cleared by
        # every transport call (_take()).
        self._direct = False
        # The pending retry of a show() whose position could not be read yet.
        self._retry_task: Optional[asyncio.Task] = None
        # show() keeps delivering past the end of the recording: where play()
        # pauses when a completed stream runs out, a shown stream goes live
        # there, so the next arrival (a new run) is delivered as it lands.
        # Set when a show has reached its position (before its snapshot, so
        # a show paused from its own snapshot handler is still a shown
        # stream when a play() resumes it) and cleared when a play(pos)
        # starts delivering; it stays as it is through seek(), pause() and a
        # positionless play().
        self._keep_watching = False
        # The session hears its own stream's live events from the client, so
        # no host has to route them in (a stub client without the hook is
        # fed through ingest_live, as before).
        subscribe = getattr(client, 'subscribe_events', None)
        self._unsubscribe: Optional[Callable[[], None]] = subscribe(self._hear) if callable(subscribe) else None
        # A connection that comes back may have missed events while it was
        # away, and none may ever arrive to reveal it (the run ended
        # meanwhile): the stream goes back to the disk on every reconnect
        connected = getattr(client, 'subscribe_connected', None)
        self._unsubscribe_connected: Optional[Callable[[], None]] = (
            connected(lambda: self._catch_up(True)) if callable(connected) else None
        )
        # The session owns its monitor registration: streaming needs
        # essentially every event class, and consumers should not have to
        # know that. Asked for now when a loop is running (as the TypeScript
        # session does in its constructor), else by the first positioning.
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            self._monitor_task = asyncio.ensure_future(self._register_monitor())

    def _monitor_key(self) -> Dict[str, Any]:
        """
        The monitor key for this stream's scope.

        Registration and deregistration MUST name the IDENTICAL key (the
        client ref-counts by it), so both build it here. The scope rides the
        key: a team stream keys the team's run; a teamless stream the
        caller's own run, with run_kind selecting dev vs the personal @me
        deploy continuum (dev is the default, so only 'deploy' rides); a
        pinned run publishes under its version.

        Returns:
            The key for ``add_monitor`` / ``remove_monitor``.
        """
        # The owner wins over team_id, as it does on the chapter and segment
        # reads: an org or team run is subscribed by its audience, which the
        # server takes in teamId; a user-owned run is the caller's own,
        # selected by run_kind, whatever team it was billed to
        owner = self._owner or ''
        if owner.startswith(('=org/', '=team/')):
            scope = owner
        elif owner:
            scope = ''
        else:
            scope = self._team_id
        key: Dict[str, Any] = {'project_id': self._project_id, 'source': self._source}
        if scope:
            key['team_id'] = scope
        elif self._run_kind == 'deploy':
            key['run_kind'] = 'deploy'
        if self._version is not None:
            key['version'] = self._version
        return key

    async def _register_monitor(self) -> None:
        """
        Register this stream's monitor (all event classes) with the client.

        Through the client's ref-counted ``add_monitor``, as the TypeScript
        session does: the client then subscribes the key again after every
        reconnect, and merges it with a caller's own monitor on the same key
        instead of being overwritten by it. Best-effort: a client without
        the call (a test stub) leaves the stream to its disk reads and to
        ``ingest_live``; a call that fails is made again by the next
        positioning.
        """
        add = getattr(self._client, 'add_monitor', None)
        if not callable(add) or self._monitor_registered or self._closed:
            return
        try:
            await add(self._monitor_key(), ['all'])
            self._monitor_registered = True
        except Exception:
            pass

    def _release_monitor(self) -> None:
        """Release the stream's monitor registration, once, after a registration still in flight has landed."""
        remove = getattr(self._client, 'remove_monitor', None)
        pending, self._monitor_task = self._monitor_task, None
        if not callable(remove) or (not self._monitor_registered and pending is None):
            return

        async def release() -> None:
            """Wait out the registration in flight, then hand the count back."""
            if pending is not None:
                try:
                    await pending
                except Exception:
                    pass
            if not self._monitor_registered:
                return
            self._monitor_registered = False
            try:
                await remove(self._monitor_key(), ['all'])
            except Exception:
                pass

        try:
            # Kept on the session: a task nothing refers to may be collected
            # before it has run
            self._release_task = asyncio.get_running_loop().create_task(release())
        except RuntimeError:
            # No running loop (a sync close): nothing can be awaited here, so
            # the client's bookkeeping keeps the count until it disconnects
            pass

    def _hear(self, message: Dict[str, Any]) -> None:
        """
        Take one of the client's events when it is this stream's.

        The connection carries every subscription's events, so the body must
        name this stream: its project and source, and its continuum. A
        scoped stream (a team's, an org's, or a deployment row's audience
        passed back) is that audience's deploy run, and a bare team id names
        that team's audience. A teamless stream is the caller's own run, dev
        unless ``run_kind`` says deploy, and never a team's or an org's
        publication: the same connection carries those too when a team
        stream is open on the same project and source. A pinned stream takes
        only its version's pinned run, and an unpinned one never a pinned
        run's. ``_ingest`` then drops what carries no continuum stamp and
        what it already holds.

        Args:
            message: An event message as the client received it.
        """
        body = message.get('body') if isinstance(message, dict) else None
        if self._closed or not isinstance(body, dict) or not isinstance(message.get('event'), str):
            return
        # The connection's feed is everyone's: the body must NAME this stream
        if not self._is_own(body, True):
            return
        self._ingest({'type': 'event', 'event': message['event'], 'body': body})

    def _is_own(self, body: Dict[str, Any], named: bool) -> bool:
        """
        Whether an event body is this stream's: THE test, for both doors (the client's own feed through ``_hear``, a host's through ``ingest_live``).

        A value an event carries as ``None`` reads as absent, in every field.

        Args:
            body: The event body.
            named: True when the body must NAME the stream (the client's
                feed carries every subscription's events). False for a
                host's feed, which is already the stream's own: a stamp the
                body does not carry is not tested, and one it does carry
                must agree, so an event of another continuum of the same
                project and source is refused there too.

        Returns:
            True when the event belongs to this stream.
        """
        project = body.get('project_id')
        if project is None:
            project = body.get('projectId')
        body_source = body.get('source')
        if (named or project is not None) and project != self._project_id:
            return False
        if (named or body_source is not None) and body_source != self._source:
            return False

        # The continuum, as _monitor_key subscribes it. A deploy run's
        # events name the audience of its publication; a dev run's name none
        owner = self._owner or ''
        if owner.startswith(('=org/', '=team/')):
            scope = owner
        elif owner:
            scope = ''
        else:
            scope = self._team_id
        audience = body.get('audience')
        audience = audience if isinstance(audience, str) else ''
        body_kind = body.get('runKind')
        if scope:
            # The scope is an audience as a row carried it, or a bare team id
            wanted = scope if scope.startswith(('=', '@')) else f'=team/{scope}'
            if (named or body_kind is not None) and body_kind != 'deploy':
                return False
            if (named or audience != '') and audience != wanted:
                return False
        else:
            if (body_kind == 'deploy') != (self._run_kind == 'deploy') and (named or body_kind is not None):
                return False
            # The caller's own run is never a team's or an org's publication
            if audience.startswith(('=team/', '=org/')):
                return False

        # A pinned run's stream is its own: the rung's published-version run
        # carries a version too, but never `pinned`. A server that stamps run
        # identity (it sends a `rung` with every task event) puts the version
        # on every copy of a published run's event, so on the client's feed a
        # body with a rung and NO version is another run's (a spec run on the
        # same connection) and is refused. A server that predates the stamps
        # sends neither, and the monitor's scope decides alone. A host's feed
        # is the stream's own and need not name it.
        body_version = body.get('version')
        if self._version is not None:
            if body_version is None:
                if named and body.get('rung') is not None:
                    return False
            elif body_version != self._version or body.get('pinned') is not True:
                return False
        elif body.get('pinned') is True:
            return False
        return True

    # =========================================================================
    # TIMELINE
    # =========================================================================

    async def get_chapters(self) -> List[Dict[str, Any]]:
        """
        The stream's chapters (runs) — begin/end/outcome per run.

        Returns:
            The chapters list (freshly fetched when the cache aged out).
        """
        self._assert_open()
        await self._refresh_timeline()
        self._assert_open()
        return list((self._timeline or {}).get('chapters', []))

    async def _refresh_timeline(self, force: bool = False) -> None:
        """Fetch/refresh the timeline (chapters + segment spans) when stale."""
        if (
            not force
            and self._timeline is not None
            and self._catalog_asked_at > self._stale_at
            and time.time() - self._timeline_at < _TIMELINE_TTL_S
        ):
            return
        # Two reads can be in flight at once (two transport calls, a bucket
        # split), and the slower answer may be the OLDER one: it is dropped,
        # so the catalog only ever moves forward. Its caller then reads the
        # newer catalog already stored.
        self._timeline_asked += 1
        asked = self._timeline_asked
        self._clock += 1
        asked_at = self._clock
        reply = await self._client.log.chapters(
            self._project_id,
            self._source,
            team_id=self._team_id,
            run_kind=self._run_kind,
            owner=self._owner,
            version=self._version,
        )
        if self._closed or asked < self._timeline_stored:
            return
        self._timeline_stored = asked
        self._timeline = reply
        self._timeline_at = time.time()
        self._catalog_asked_at = asked_at
        self._clock += 1
        self._catalog_stored_at = self._clock

    # =========================================================================
    # POSITION
    # =========================================================================

    async def _ensure_monitor(self) -> None:
        """
        Have the stream's monitor registered before a position is read.

        The registration asked for at construction is awaited when it is
        still in flight; one that failed, or was never asked (the session
        was built outside a running loop), is made now. Best-effort, as
        ``_register_monitor`` is.
        """
        if self._monitor_registered:
            return
        if self._monitor_task is None or self._monitor_task.done():
            self._monitor_task = asyncio.ensure_future(self._register_monitor())
        # Shielded: a caller cancelled mid-positioning leaves the
        # registration to finish for the next one
        await asyncio.shield(self._monitor_task)

    async def seek(self, pos: LogPosition) -> None:
        """
        Position the session. Subsequent ``get_*()`` calls answer as of
        this position; ``play()`` continues from it.

        A seek only positions: it stops the current delivery at once (events
        that arrive meanwhile are kept), and nothing is delivered until the
        next ``play()`` or ``show()``. A later transport call supersedes a
        seek still reading: it then positions nothing (see OWNERSHIP). Seeking
        before the first surviving segment span (for example, into a deleted or
        evicted range) succeeds without error or a truncation marker: seeded
        reads return empty state (``get_status()`` is ``None``,
        ``get_console()`` is ``[]``, ``get_traces()`` has empty
        ``open``/``closed`` lists) when no segments survive or when the first
        surviving segment starts a run, or that segment's opening keyframe
        state if it is a mid-run continuation.

        Args:
            pos: Epoch seconds, or 'live' to pin to now.
        """
        self._assert_open()
        generation = self._take()
        self._playing = False
        await self._reach(pos, generation)

    def _take(self) -> int:
        """
        Take the transport: THE entry of every transport call (see OWNERSHIP).

        Bumps the generation, so whatever an earlier call still has in flight
        (a positioning read, a show before its snapshot, a play before its
        start) finds itself stale after its next await and stops; cancels a
        show's pending retry; and cancels the delivery task (the history
        loop, or its wait before a read is made again), which would
        otherwise resume against the old position and move the watermark or
        fire a stale callback. Direct delivery of arrivals ends with the
        loop that earned it: the next loop has its own walk to finish first
        (see LIVE ARRIVALS).

        Returns:
            The generation the caller now owns.
        """
        self._stop_retry()
        self._stop_pump()
        self._stop_tail_read()
        self._direct = False
        self._generation += 1
        return self._generation

    async def _reach(self, pos: LogPosition, generation: int) -> bool:
        """
        Position the session at ``pos`` for the call that owns ``generation``.

        The position (pinned, base, watermark) is read first and COMMITTED in
        one step at the end, and only while ``generation`` is still the
        newest: a positioning that was still reading when any later transport
        call landed (a slow answer arriving late) commits nothing, so it can
        never move the position that call set or froze, replay or skip its
        events, or re-pin it to live.

        Args:
            pos: Epoch seconds, or 'live' to pin to now.
            generation: The generation the calling transport call took.

        Returns:
            True when the session was positioned; False when a later call
            (or a close) superseded this one.
        """
        await self._ensure_monitor()
        if generation != self._generation or self._closed:
            return False
        await self._refresh_timeline(force=True)
        if generation != self._generation or self._closed:
            return False

        live = pos == 'live'
        base = time.time() if live else float(pos)
        # ONE span decides both what is read and where the watermark's floor
        # is. A catalog stored while the segment was being read may put the
        # position in another span (the recording rolled): the floor of the
        # new span over the events of the old one would call an event at or
        # before the position a "later" one. The position is resolved again
        # until the span it was read from is still the one that covers it.
        span = self._covering_span(base)
        while True:
            seg = await self._ensure_segment(span['id']) if span is not None else None
            if generation != self._generation or self._closed:
                return False
            # "Nothing there" asked before the catalog this position was read
            # from (another reader's fetch, joined) may predate the span's
            # events: with it, the floor would make events at or before the
            # position "later" ones. Asked again, once
            if seg is None and span is not None and self._empty_at.get(span['id'], 0) < self._catalog_stored_at:
                seg = await self._ensure_segment(span['id'])
                if generation != self._generation or self._closed:
                    return False
            now = self._covering_span(base)
            if (now or {}).get('id') == (span or {}).get('id'):
                break
            span = now

        self._pinned = live
        self._base_pos = base
        # Everything before the covering segment is before the position, so
        # the watermark never falls below that segment's first seq minus
        # one: with no event of it at or before the position (a segment that
        # just rolled, a position before its first event) a watermark of 0
        # would replay every earlier segment as "later events". The floor is
        # the CATALOG's (the covering span), so it holds even when that
        # segment could not be materialised (one that rolled and holds
        # nothing yet)
        first = (span or {}).get('seq')
        floor = first - 1 if isinstance(first, int) else 0
        self._watermark = max(floor, self._last_seq_at_or_before(seg, float('inf') if live else base))
        return True

    def position(self) -> float:
        """The current position (epoch seconds); rides the wall clock when live."""
        return time.time() if self._pinned else self._base_pos

    # =========================================================================
    # SEEDED READS (state AS OF the position)
    # =========================================================================

    async def get_status(self) -> Optional[Dict[str, Any]]:
        """
        The full status snapshot at the position.

        Returns:
            The reconstructed status body, or None before the first status.
        """
        self._assert_open()
        pos = self.position()
        seg = await self._ensure_covering_segment(pos)
        # Start from the keyframe base, then replay interior status snapshots and deltas.
        status: Optional[Dict[str, Any]] = None
        kf_status = (seg.keyframe or {}).get('status') if seg else None
        if kf_status:
            status = dict(kf_status)
        for ev in self._events_through(seg, pos):
            status = _fold_status_event(status, ev)
        return status

    async def get_console(self, n: int) -> List[str]:
        """
        Console scrollback at the position (terminal semantics: the segment
        keyframe scrollback plus output printed since).

        After a mid-run segment seal (16 MB or 24-hour backstop), the keyframe
        scrollback holds at most the trailing 2,000 lines, truncates lines to
        400 characters without a marker, and normalizes line endings via
        ``splitlines()`` (preserving blank lines as ``''``). Use
        ``client.log.read(..., types=['output'])`` or ``client.log.segment()``
        to avoid the keyframe scrollback limits across seals (individual output
        events remain subject to event-level recording truncation caps).

        Args:
            n: Number of trailing lines wanted.

        Returns:
            The last ``n`` console lines as of the position.
        """
        self._assert_open()
        pos = self.position()
        seg = await self._ensure_covering_segment(pos)
        lines: List[str] = list(((seg.keyframe or {}).get('console') or {}).get('lines', [])) if seg else []
        for ev in self._events_through(seg, pos):
            if ev.get('event') == 'output' and ev.get('body'):
                for line in str(ev['body'].get('output', '')).split('\n'):
                    if line != '':
                        lines.append(line)
        return lines[-max(0, n) :] if n > 0 else []

    async def get_traces(self, n: int) -> LogTracesResult:
        """
        Trace state at the position: ALL in-flight traces plus the ``n``
        most recently completed (the sliding recency window).

        Args:
            n: Closed-window size; must be <= 50.

        Returns:
            Open + recently-closed trace summaries.

        Raises:
            ValueError: When ``n`` exceeds the window contract.
        """
        self._assert_open()
        if n > _MAX_TRACES:
            raise ValueError(f'get_traces: n must be <= {_MAX_TRACES}')
        pos = self.position()
        seg = await self._ensure_covering_segment(pos)
        open_map, closed, approx_begin = self._fold_traces(seg, pos)
        chapters = (self._timeline or {}).get('chapters') or []
        if open_map and chapters:
            for pid, entry in list(open_map.items()):
                ch = _chapter_for_trace(chapters, entry.get('beginSeq'), entry.get('beginTime'))
                ch_end = ch.get('endTime') if ch is not None else None
                if isinstance(ch_end, (int, float)) and not isinstance(ch_end, bool) and pos >= ch_end:
                    open_map.pop(pid, None)
                    done_entry = dict(entry)
                    done_entry['open'] = False
                    if entry.get('beginTime') is not None and pid not in approx_begin:
                        done_entry['elapsed'] = max(0.0, ch_end - entry['beginTime'])
                    closed.append(done_entry)
        return {'open': list(open_map.values()), 'closed': closed[-max(0, n) :] if n > 0 else []}

    async def get_trace(self, trace_id: int) -> LogTraceDetail:
        """
        One trace's complete event set (its call tree's raw material).

        IDENTITY CONTRACT: a trace is identified by its BEGIN event's
        continuum seq — monotonic and unique across normal runs, segment seals,
        and engine restarts (it may restart from 1 only after the stream is wiped with
        ``delete(..., all=True)``). The flow
        events' ``body.id`` is a pipe SLOT, reused across requests, and
        cannot name a trace. Resolution is deterministic and
        position-independent: locate the segment containing the seq (the
        span table carries each segment's first seq), find the begin
        event, then collect that slot's events forward until its matching
        ``end``, crossing segments and the live tail as needed. Fails when
        the seq has fallen below the retention horizon, or when no
        trace-begin event exists at that seq (a recycled slot id or a fold
        docId is NOT a trace identity).

        Args:
            trace_id: The trace's begin-event continuum seq.

        Returns:
            Summary + every event of the trace, seq-ordered.

        Raises:
            KeyError: When no trace begins at the seq (or it fell below
                the retention horizon).
        """
        self._assert_open()
        await self._refresh_timeline()
        spans = (self._timeline or {}).get('segments', [])

        # 1. The segment containing the begin: last span with firstSeq <= seq.
        begin_seg_id: Optional[int] = None
        for span in spans:
            span_id = span.get('id')
            span_seq = span.get('seq')
            if span_id is not None and isinstance(span_seq, int) and span_seq <= trace_id:
                begin_seg_id = span_id
        if begin_seg_id is None:
            raise KeyError(f'get_trace: trace {trace_id} is below the retention horizon')

        # 2. Find the begin event and its slot. A cached copy of the ACTIVE
        # segment goes stale (fetched once; live growth normally rides the
        # tail) — when the seq lies beyond what we hold, re-extend from the
        # stored offset: the writer spools every line before broadcasting,
        # so the disk always has it.
        begin_seg = await self._ensure_segment(begin_seg_id)
        if begin_seg is not None and begin_seg.events and _seq_of(begin_seg.events[-1]) < trace_id:
            await self._extend_segment(begin_seg)
        begin_event: Optional[LogEvent] = None
        if begin_seg is not None:
            idx = _first_seq_above(begin_seg.events, trace_id - 1)
            if idx < len(begin_seg.events):
                begin_event = begin_seg.events[idx]
        begin_body = (begin_event or {}).get('body') or {}
        if (
            begin_seg is None
            or begin_event is None
            or _seq_of(begin_event) != trace_id
            or begin_event.get('event') != 'apaevt_flow'
            or begin_body.get('op') != 'begin'
        ):
            # The bucket is the NEWEST segment: a begin not yet on disk (the
            # fetch raced the broadcast) is found there like anywhere else.
            tail_idx = _first_seq_above(self._live.events, trace_id - 1)
            tail_begin = self._live.events[tail_idx] if tail_idx < len(self._live.events) else None
            tail_body = (tail_begin or {}).get('body') or {}
            if (
                tail_begin is not None
                and _seq_of(tail_begin) == trace_id
                and tail_begin.get('event') == 'apaevt_flow'
                and tail_body.get('op') == 'begin'
            ):
                return await self._collect_trace(trace_id, tail_begin, tail_body, self._live.events, tail_idx, [])
            raise KeyError(f'get_trace: no trace begins at seq {trace_id}')

        # 3. Walk forward from the begin, crossing later segments in id order.
        later = [span['id'] for span in spans if span.get('id') is not None and span['id'] > begin_seg_id]
        return await self._collect_trace(
            trace_id, begin_event, begin_body, begin_seg.events, begin_seg.events.index(begin_event), later
        )

    async def _collect_trace(
        self,
        trace_id: int,
        begin_event: LogEvent,
        begin_body: Dict[str, Any],
        begin_list: List[LogEvent],
        begin_idx: int,
        later_seg_ids: List[int],
    ) -> LogTraceDetail:
        """
        Collect one trace's events from its begin forward: the begin's own
        list, then later segments, then the live tail — stopping at the
        slot's matching ``end`` (an in-flight trace has no end yet; return
        what exists).
        """
        slot = begin_body.get('id')
        # The request tree the begin belongs to: SSE lines correlate by it (a
        # slot is reused by the next request; a traceId never is)
        tree = begin_body.get('traceId')
        begin_control_id = begin_body.get('controlId')

        # Chapter bounds for this trace: a trace belongs to one run (chapter)
        # and must never cross into a subsequent run even if the original run
        # crashed before emitting an end event or a run-end marker.
        chapters = (self._timeline or {}).get('chapters') or []
        owning_chapter: Optional[Dict[str, Any]] = None
        next_chapter_seq: Optional[int] = None
        for ch_idx, ch in enumerate(chapters):
            ch_seq = ch.get('beginSeq')
            if isinstance(ch_seq, int) and not isinstance(ch_seq, bool) and ch_seq <= trace_id:
                owning_chapter = ch
                if ch_idx + 1 < len(chapters):
                    nxt_seq = chapters[ch_idx + 1].get('beginSeq')
                    next_chapter_seq = nxt_seq if isinstance(nxt_seq, int) and not isinstance(nxt_seq, bool) else None
                else:
                    next_chapter_seq = None

        ch_end = owning_chapter.get('endTime') if owning_chapter is not None else None
        chapter_end_time: Optional[float] = (
            float(ch_end) if isinstance(ch_end, (int, float)) and not isinstance(ch_end, bool) else None
        )

        events: List[LogEvent] = []
        state: Dict[str, Any] = {'stopped': False, 'open': True, 'end_time': None, 'calls': 0}

        def consume(source: List[LogEvent], from_idx: int) -> None:
            for i in range(from_idx, len(source)):
                if state['stopped']:
                    return
                ev = source[i]
                seq = _seq_of(ev)
                if seq < trace_id:
                    continue
                if next_chapter_seq is not None and seq >= next_chapter_seq:
                    state['stopped'] = True
                    state['open'] = False
                    if state['end_time'] is None and chapter_end_time is not None:
                        state['end_time'] = chapter_end_time
                    return
                body = ev.get('body') or {}
                ev_name = ev.get('event')
                if seq > trace_id and ev_name == 'apaevt_log_lifecycle':
                    action = body.get('action')
                    if action in ('run-end', 'run-begin'):
                        state['stopped'] = True
                        state['open'] = False
                        if action == 'run-end':
                            state['end_time'] = _time_of(ev)
                        elif state['end_time'] is None and chapter_end_time is not None:
                            state['end_time'] = chapter_end_time
                        return
                # In multi-control streams, ignore events from a different control.
                ev_control_id = body.get('controlId')
                if begin_control_id is not None and ev_control_id is not None and ev_control_id != begin_control_id:
                    continue
                # The trace's events: its flow ops (slot = body.id) and the
                # node's SSE narration in the same request tree (body.traceId)
                is_flow = ev_name == 'apaevt_flow' and body.get('id') == slot
                is_sse = ev_name == 'apaevt_sse' and tree is not None and body.get('traceId') == tree
                if not is_flow and not is_sse:
                    continue
                # A second begin on the same slot means the prior request ended
                # without emitting an end event; stop before stitching the next request.
                if is_flow and seq > trace_id and body.get('op') == 'begin':
                    state['stopped'] = True
                    state['open'] = False
                    return
                # Seq-dedupe across sources (a tail copy may duplicate disk).
                if events and _seq_of(events[-1]) >= seq:
                    continue
                events.append(ev)
                if is_flow and body.get('op') == 'enter':
                    state['calls'] += 1
                if is_flow and body.get('op') == 'end':
                    state['stopped'] = True
                    state['open'] = False
                    state['end_time'] = _time_of(ev)

        span_first_seq = {
            span['id']: span['seq']
            for span in (self._timeline or {}).get('segments', [])
            if span.get('id') is not None and isinstance(span.get('seq'), int) and not isinstance(span.get('seq'), bool)
        }
        consume(begin_list, begin_idx)
        for seg_id in later_seg_ids:
            if state['stopped']:
                break
            first_seq = span_first_seq.get(seg_id)
            if next_chapter_seq is not None and first_seq is not None and first_seq >= next_chapter_seq:
                break
            seg = await self._ensure_segment(seg_id)
            if seg is not None:
                consume(seg.events, 0)
        if not state['stopped']:
            consume(self._live.events, 0)

        if state['open'] and chapter_end_time is not None:
            state['open'] = False
            if state['end_time'] is None:
                state['end_time'] = chapter_end_time

        begin_time = _time_of(begin_event)
        summary: LogTraceSummary = {
            'id': trace_id,
            'doc': begin_body.get('component') or ((begin_body.get('pipes') or [None])[0]),
            'beginTime': begin_time,
            'calls': state['calls'],
            'open': state['open'],
        }
        if state['end_time'] is not None and begin_time is not None:
            summary['elapsed'] = max(0.0, state['end_time'] - begin_time)
        return {'summary': summary, 'events': events}

    # =========================================================================
    # TRANSPORT
    # =========================================================================

    async def play(self, pos: Optional[LogPosition], speed: float, cb: Callable[[LogPlayItem], None]) -> None:
        """
        Stream reconstructed events to ``cb``, in order, strictly after
        the seed watermark, paced by ``speed``. Auto-pins to live on
        catching the wall clock; while pinned, delivery follows arrival.

        Args:
            pos: Optional position to seek first (seconds | 'live' | None).
            speed: 0 = as fast as possible; 0.25/1/10 = time-scaled.
            cb: Receives ``{'event': ...}`` items.
        """
        self._assert_open()
        # Either form takes the transport (see OWNERSHIP): whatever an
        # earlier call still has in flight is superseded, a positionless
        # resume included, so a late answer never moves the position this
        # play delivers from.
        generation = self._take()
        if pos is None:
            # A resume: the position and the watermark stay as they are, and
            # THE delivery loop restarts with this callback and speed (a
            # shown stream stays one: it still goes live where its
            # recording ends)
            self._start_delivery(speed, cb)
            return
        # With a position it is the seed-then-stream protocol: the current
        # delivery stops at once, so an event that arrives while the
        # position is being read is kept for THIS play and never reaches the
        # callback it replaces. A later call that lands meanwhile owns the
        # transport: this play then starts nothing.
        self._playing = False
        if not await self._reach(pos, generation):
            return
        # It pauses where a completed recording ends
        self._keep_watching = False
        self._start_delivery(speed, cb)

    async def show(self, pos: LogPosition, speed: float, cb: Callable[[LogShowItem], None]) -> None:
        """
        Show this time, and play forward: the whole protocol in one call.

        Positions the session at ``pos``, delivers ONE snapshot of the state
        there (``{'snapshot': {'position', 'status'}}``), then every later
        event (``{'event': ...}``) in order, paced by ``speed``, rolling into
        live when it catches the wall clock. It works whether or not a log
        exists at the position:

        - a stream that has never logged, or a position before its first
          run, gives a snapshot with a None status and then the first run's
          events when one starts;
        - a position between two runs gives the state the earlier run ended
          in, then the next run's events when the playback clock reaches
          them;
        - where ``play()`` pauses at the end of a completed recording, a
          shown stream goes live there, and the next run is delivered as it
          starts;
        - a server that cannot be reached yet is tried again every second,
          and the snapshot arrives once it answers. Nothing is delivered
          before the snapshot; live events that arrive meanwhile are kept,
          and those after the position are delivered after it, in order;
        - a read that fails AFTER the snapshot (the connection dropped) is
          made again every second from the last event delivered: delivery
          resumes there, with no second snapshot.

        Any later transport call (``seek()``, ``show()``, ``play()``,
        ``pause()``, ``close_event_stream()``) replaces this one: nothing of
        it reaches its callback afterwards (see OWNERSHIP).

        Args:
            pos: Epoch seconds, or 'live' for now.
            speed: 0 = as fast as possible; 0.25/1/10 = time-scaled.
            cb: Receives one ``{'snapshot': ...}``, then ``{'event': ...}`` items.
        """
        self._assert_open()
        generation = self._take()
        # The current delivery stops at once: nothing of it reaches the new
        # callback, and what arrives meanwhile is kept for this show
        self._playing = False
        await self._show_from(generation, pos, speed, cb)

    async def _show_from(
        self, generation: int, pos: LogPosition, speed: float, cb: Callable[[LogShowItem], None]
    ) -> None:
        """
        One attempt of a show(): reach the position, deliver its snapshot and start delivery; on failure, try again later.

        Args:
            generation: The generation the show took; a retry keeps it.
            pos: The position to show.
            speed: The playback speed.
            cb: The show callback.
        """
        try:
            # A call that landed later owns the session now: this show ends
            # without touching it
            if not await self._reach(pos, generation):
                return
            status = await self.get_status()
        except asyncio.CancelledError:
            raise
        except Exception:
            # The position could not be read (the server is not reachable
            # yet): nothing is delivered, arrivals are kept, and the attempt
            # repeats
            if generation != self._generation or self._closed:
                return

            async def retry() -> None:
                """Wait, then make the next attempt of the same show."""
                await asyncio.sleep(_SHOW_RETRY_S)
                self._retry_task = None
                await self._show_from(generation, pos, speed, cb)

            self._retry_task = asyncio.get_running_loop().create_task(retry())
            return
        if generation != self._generation or self._closed:
            return
        # The session is a shown stream from here, before the snapshot: a
        # handler that pauses it leaves a stream the next play() still
        # follows past the end of its recording
        self._keep_watching = True
        self._deliver(cb, {'snapshot': {'position': self.position(), 'status': status}})
        # The snapshot handler may have replaced this show (a re-show, a pause, a close)
        if generation != self._generation or self._closed:
            return
        self._start_delivery(speed, cb)

    def _start_delivery(self, speed: float, cb: Callable[[Any], None]) -> None:
        """
        Start THE delivery loop at the current position, retiring any other.

        Args:
            speed: The playback speed.
            cb: Receives the ``{'event': ...}`` items.
        """
        self._speed = speed
        self._callback = cb
        self._playing = True
        # A new loop has its whole walk ahead of it: arrivals wait in the
        # bucket until it runs out (see LIVE ARRIVALS)
        self._direct = False
        # Exactly ONE delivery loop: a replay of play() (resume, speed
        # change) cancels any pump still awaiting a fetch.
        self._stop_pump()
        self._pump_task = asyncio.get_running_loop().create_task(self._pump())

    def pause(self) -> None:
        """
        Freeze the position (unpins live; a later play resumes here).

        Frozen means frozen: a show, play or seek still reaching a position
        when the pause lands is superseded, so its late answer never moves
        the position afterwards (nor starts delivery, nor re-pins to live);
        a show's pending retry and a delivery read's retry are dropped too.
        """
        self._take()
        self._base_pos = self.position()
        self._pinned = False
        self._playing = False

    def ingest_live(self, msg: LogEvent) -> None:
        """
        Feed one live event from the host's subscription. It is delivered
        to the callback immediately only when the delivery loop has nothing
        left to deliver AND it is the very next event (arrival then paces
        live delivery); otherwise it is retained and the loop delivers it in
        its turn (see LIVE ARRIVALS and DISK FIRST).

        A host's feed is the stream's own, so a body need not name the
        stream; but a stamp it does carry must agree with it (its project,
        source, run kind, audience, version): an event of another continuum
        is refused here as it is on the client's own feed.

        Args:
            msg: A stamped event message from the live feed.
        """
        body = msg.get('body') if isinstance(msg, dict) else None
        if self._closed or not isinstance(body, dict) or not self._is_own(body, False):
            return
        self._ingest(msg)

    def _ingest(self, msg: LogEvent) -> None:
        """
        Take one event that IS this stream's (see ``_is_own``) into the bucket.

        Args:
            msg: The event, from either door.
        """
        # The continuum stamps ride in the BODY (the DAP header seq is the
        # connection's protocol counter — meaningless here). An event without
        # body stamps is not a stamped task event; drop it.
        body = msg.get('body')
        if (
            self._closed
            or not isinstance(body, dict)
            # A seq is a whole number (the continuum counts events): anything
            # else is not a continuum stamp, in either SDK
            or not isinstance(body.get('logSeq'), int)
            or isinstance(body.get('logSeq'), bool)
            or not isinstance(body.get('eventTime'), (int, float))
            or isinstance(body.get('eventTime'), bool)
            or not math.isfinite(body['eventTime'])
        ):
            return
        seq = body['logSeq']
        # A duplicate of something already bucketed: nothing new.
        last = _seq_of(self._live.events[-1]) if self._live.events else 0
        if seq <= last:
            return
        self._live.events.append(msg)
        self._live_bytes += len(json.dumps(msg, separators=(',', ':')))
        self._clock += 1
        self._arrivals.append(self._clock)
        # LIVE MODE: deliver the arrival directly — the wire is ordered, so
        # arrival order IS delivery order. Only once the delivery loop has
        # handed over (_direct): while it still walks, paces or waits to
        # read again, the disk may hold events before this one, and the
        # loop delivers both in order when it reaches the bucket.
        if self._direct and self._playing and self._callback and seq > self._watermark:
            if seq == self._watermark + 1:
                self._watermark = seq
                self._deliver(self._callback, {'event': msg})
                # The callback may have taken the transport; when it did
                # not, a run that just ended still owes its recorded-only
                # marker
                if self._direct:
                    self._arm_tail_read(msg)
            else:
                # DISK FIRST: the wire skipped a seq, so the disk may hold
                # what it did not carry (events sent while the connection
                # was down, the log-only run markers). Back to the loop,
                # which reads the disk up to this arrival and then delivers
                # it from the bucket.
                self._catch_up(False)
        # Size backstop: past the threshold, split the bucket against a
        # fresh catalog (async — arrivals keep landing while it runs).
        if self._live_bytes > _LIVE_BUCKET_SPLIT_BYTES and not self._reconciling:
            self._reconciling = True
            try:
                self._reconcile_task = asyncio.get_running_loop().create_task(self._split_live_bucket())
            except RuntimeError:
                # No running loop (sync caller): retry on a later arrival.
                self._reconciling = False

    def _deliver(self, cb: Callable[[Any], None], item: Any) -> None:
        """
        Hand one item to a consumer's callback, and survive it.

        A callback that raises (or an async one whose coroutine does) is the
        consumer's failure, not the stream's: it is reported once through
        the client's debug channel (``debug_message``), and delivery goes on
        with the next event. The item counts as delivered: the watermark is
        already past it, so it is neither lost to a stalled loop nor
        delivered twice. An async callback is scheduled, not awaited: the
        stream does not wait for a consumer.

        Args:
            cb: The consumer's callback.
            item: The item to hand it.
        """

        def report(error: BaseException) -> None:
            """Tell the client's debug channel, best effort; the stream goes on."""
            # Best effort, the wording included: the debug channel ends in
            # the caller's own on_debug_message, and an exception's own
            # __str__ may raise. Neither may stop the stream the report says
            # goes on
            try:
                text = f'LogEventStream: the callback failed on an item and delivery goes on: {error}'
                debug = getattr(self._client, 'debug_message', None)
                if callable(debug):
                    debug(text)
                else:
                    print(text)
            except Exception:
                pass

        def settled(task: 'asyncio.Future') -> None:
            """An async callback finished: a failure of it is reported, never left unretrieved."""
            self._callback_tasks.discard(task)
            if not task.cancelled() and task.exception() is not None:
                report(task.exception())

        try:
            outcome = cb(item)
            if asyncio.iscoroutine(outcome) or isinstance(outcome, asyncio.Future):
                task = asyncio.ensure_future(outcome)
                self._callback_tasks.add(task)
                task.add_done_callback(settled)
        except Exception as error:
            report(error)

    def _catch_up(self, fresh: bool) -> None:
        """
        Leave direct delivery and go back to the delivery loop (DISK FIRST).

        The loop reads the disk from the delivered watermark, delivers what
        it finds and what the bucket holds, in order, and hands over to
        direct delivery again. Arrivals meanwhile wait in the bucket. The
        disk reads a gap asks for are paced wherever they are made, by the
        loop itself (see ``_pace_gap_read``): the first at once, the next no
        sooner than ``_CATCH_UP_S`` after it.

        The stream is LIVE here, so the playback clock is now: a paced
        playback (speed > 0) measures each event's wait from it. Left where
        the hand-over put it, the first event after ten quiet minutes would
        be held back ten minutes.

        Args:
            fresh: True when the catalog in hand cannot be trusted to list
                what was recorded since (the connection came back; a run
                just ended): it is read again, by this loop or by the one
                already under way.
        """
        # Said to whoever reads next, a loop already under way included: its
        # own hand-over reads the catalog and walks again when it changed. A
        # reconnect that lands while a loop is walking must not be lost with
        # the early return below (the segment that opened while the
        # connection was down would never be read)
        if fresh and not self._closed:
            self._clock += 1
            self._stale_at = self._clock
        if not self._direct or not self._playing or self._closed or self._callback is None:
            return
        self._direct = False
        self._base_pos = self.position()
        self._stop_pump()
        self._stop_tail_read()
        try:
            self._pump_task = asyncio.get_running_loop().create_task(self._pump())
        except RuntimeError:
            # No running loop (a sync caller fed the event): the stream stays
            # out of the direct state, and the next play() or show() reads
            # the disk
            self._playing = False

    def _arm_tail_read(self, delivered: Optional[LogEvent] = None) -> None:
        """
        After a run's end was delivered: read the disk once more, a moment later.

        The server records the run-end marker AFTER the last event it sends
        (the task's end), and never sends the marker. No later arrival
        reveals it, so without this a live stream would deliver it only with
        the next run or the next reconnect. One read, ``_TAIL_READ_S`` after
        the hand-over that follows the end; a marker not there yet is found
        by whichever of those comes first, as before.

        Args:
            delivered: The event just delivered, when there is one (the pump
                calls with none at its hand-over).
        """
        if delivered is not None and _is_run_end(delivered):
            self._tail_due = True
        if not self._tail_due or not self._direct or self._tail_task is not None:
            return

        async def read_later() -> None:
            """Wait, then go back to the disk for the marker."""
            await asyncio.sleep(_TAIL_READ_S)
            self._tail_task = None
            self._tail_due = False
            self._catch_up(True)

        try:
            self._tail_task = asyncio.get_running_loop().create_task(read_later())
        except RuntimeError:
            # No running loop: the next play(), show() or arrival reads the disk
            pass

    def _stop_tail_read(self) -> None:
        """Drop a pending tail read."""
        task, self._tail_task = self._tail_task, None
        if task is not None and not task.done() and task is not _current_task():
            task.cancel()

    def close_event_stream(self) -> None:
        """Dispose the session (stops playback, clears caches). A second call does nothing."""
        if self._closed:
            return
        if self._unsubscribe is not None:
            self._unsubscribe()
            self._unsubscribe = None
        if self._unsubscribe_connected is not None:
            self._unsubscribe_connected()
            self._unsubscribe_connected = None
        self._take()
        self._playing = False
        self._cache.clear()
        self._empty_at.clear()
        self._live.events = []
        self._arrivals = []
        self._live_bytes = 0
        self._closed = True
        # Release this session's monitor registration (ref-counted): once,
        # after any registration still in flight has landed
        self._release_monitor()

    async def _split_live_bucket(self) -> None:
        """
        Size-triggered bucket SPLIT: reload the catalog and drop the prefix
        the server provably holds — anything with seq below the ACTIVE
        segment's first seq lives in a sealed, cataloged segment and is
        fetchable as a real segment. The retained suffix is at most the
        active segment's worth of events.
        """
        try:
            await self._refresh_timeline(force=True)
            if self._closed:
                return
            spans = (self._timeline or {}).get('segments', [])
            cutoff = spans[-1].get('seq') if spans else None
            if not isinstance(cutoff, int):
                return
            self._drop_live_bucket_prefix(cutoff - 1)
        except Exception:
            # A failed catalog read leaves the bucket as-is; the next
            # arrival past the threshold retries.
            pass
        finally:
            self._reconciling = False

    def _drop_live_bucket_prefix(self, covered_seq: int) -> None:
        """Split operation: drop bucket events with seq <= covered_seq."""
        events = self._live.events
        from_idx = _first_seq_above(events, covered_seq)
        if from_idx == 0:
            return
        self._live.events = events[from_idx:]
        self._arrivals = self._arrivals[from_idx:]
        self._live_bytes = sum(len(json.dumps(e, separators=(',', ':'))) for e in self._live.events)

    # =========================================================================
    # PUMP (the delivery loop)
    # =========================================================================

    async def _pump(self) -> None:
        """
        Deliver events in order with speed pacing; pin or pause at the end.

        A read that fails mid-delivery (the connection dropped) is made again
        after ``_SHOW_RETRY_S``. The watermark only moves when an event is
        delivered, so delivery resumes exactly where it stopped: nothing is
        skipped, nothing is delivered twice, and no second snapshot is sent.
        A replacement (a new show, play or seek) cancels this task; a pause
        or a close ends the loop.
        """
        # A session built outside a running loop has never asked for its
        # monitor, and a resume (play(None)) reaches no position that would.
        # (One that was asked for and failed is the next positioning's.)
        if self._monitor_task is None and not self._monitor_registered:
            await self._ensure_monitor()
        delivered = 0
        while self._playing and not self._closed and self._callback is not None:
            try:
                nxt = await self._next_event()
                walked = self._timeline_stored
                if nxt is None:
                    await self._refresh_timeline()
            except asyncio.CancelledError:
                raise
            except Exception:
                # The retry reads the catalog again first: a segment that
                # failed because it is gone (trimmed) is no longer listed,
                # and the walk passes it instead of asking for it every
                # second for ever
                self._clock += 1
                self._stale_at = self._clock
                await asyncio.sleep(_SHOW_RETRY_S)
                continue
            if nxt is None:
                # The history walk ran out of buckets. A still-writing
                # stream means we caught the wall clock: flip to LIVE MODE —
                # from here arrivals deliver directly in ingest_live. A
                # completed stream simply ran out of disc: play() pauses at
                # the end, while a SHOWN stream (show()) goes live there
                # too: nothing recorded is left before now, so whatever
                # comes next (a new run) is an arrival, delivered as it lands.
                # (The timeline was refreshed with the read above.)
                # That read (or another caller's meanwhile) stored a newer
                # catalog than the one the walk used: it may list a segment
                # the walk never saw. The walk goes on, over that catalog
                if self._timeline_stored != walked:
                    continue
                if self._keep_watching or (self._timeline is not None and self._timeline.get('completed') is False):
                    # An arrival that landed in the bucket during the awaits
                    # above is delivered by the loop, in its turn and after
                    # whatever the disk holds before it: the walk goes on
                    if _first_seq_above(self._live.events, self._watermark) < len(self._live.events):
                        continue
                    # THE hand-over: nothing is left to deliver, so from
                    # here an arrival that is the very next event goes
                    # straight to the callback. No await separates the
                    # checks above from these lines, so no arrival falls
                    # into the seam.
                    self._pinned = True
                    self._base_pos = time.time()
                    self._direct = True
                    # A run whose end the loop just delivered still owes its marker
                    self._arm_tail_read()
                else:
                    # A finished recording ran out: paused there, exactly as
                    # pause() leaves a session (the TypeScript session calls
                    # its pause() here too)
                    self.pause()
                return

            event_time = _time_of(nxt)
            if self._speed > 0:
                # Pace by event-time delta scaled by speed; re-check state
                # after any real sleep (a pause may land mid-wait).
                delay = max(0.0, (event_time - self._base_pos) / self._speed)
                if delay > 0.004:
                    await asyncio.sleep(delay)
                    # Advance the playback clock past the wait so the
                    # re-checked delay converges to zero — without this the
                    # loop recomputes the same delay forever and timed
                    # playback stalls on the first inter-event gap.
                    self._base_pos = max(self._base_pos, event_time)
                    continue

            self._watermark = _seq_of(nxt)
            self._base_pos = max(self._base_pos, event_time)
            if _is_run_end(nxt):
                self._tail_due = True
            self._deliver(self._callback, {'event': nxt})

            # At speed 0, yield between batches so catch-up cannot starve
            # the event loop.
            delivered += 1
            if self._speed == 0 and delivered % _FLAT_OUT_BATCH == 0:
                await asyncio.sleep(0)

    async def _next_event(self) -> Optional[LogEvent]:
        """
        The next undelivered event (seq > watermark), reading forward as needed.

        1. The recording, in CATALOG order, from the span that holds
           watermark + 1. The cache only saves a fetch; it never decides the
           order: a session that showed live (the newest segment cached) and
           was then shown an earlier position holds segments with a hole
           between them, and walking the cache would jump the hole. A
           segment whose cached copy ran out is read again where it may hold
           more (see ``_may_hold_more``).
        2. The live bucket, last. Its next event is delivered at once when
           it is the very next seq. Across a gap it is delivered only on the
           evidence of THIS walk (DISK FIRST): the catalog the walk used was
           asked for after that event arrived, no newer catalog was stored
           while it walked, and the last segment was read after the event
           arrived. Otherwise the stale part is read again and the walk
           repeated, so whatever was recorded before the event is delivered
           before it. Those reads are paced (see ``_pace_gap_read``).

        Returns:
            The event, or None when nothing is left on disk or in the bucket.
        """
        # One pacing wait per call, however many reads the gap then takes
        paced = False
        while True:
            await self._refresh_timeline()
            # The catalog THIS walk uses: which answer it is, and when it was
            # asked for. Another caller (a bucket split, a host's
            # get_chapters) may store a newer one while the walk awaits; the
            # gap below is judged against the one the walk actually used
            walked = self._timeline_stored
            walked_asked_at = self._catalog_asked_at
            # When this walk began: an empty answer for the last span asked
            # before it was not this walk's read
            self._clock += 1
            walk_started_at = self._clock
            spans = [span for span in (self._timeline or {}).get('segments', []) if span.get('id') is not None]
            start = 0
            for i, span in enumerate(spans):
                first = span.get('seq')
                if isinstance(first, int) and first <= self._watermark + 1:
                    start = i
            # When the LAST segment was read (a catalog that lists none has
            # nothing to read, so nothing to miss)
            last_checked_at = float('inf')
            for i in range(start, len(spans)):
                seg_id = spans[i]['id']
                seg = await self._ensure_segment(seg_id)
                # An empty answer for a span the catalog shows FOLLOWED by
                # another has a time too. Asked before that catalog was
                # stored (a fetch another reader had on its way), it may
                # predate the span's events: the walk would pass them, and
                # they would be below the watermark for good. It is asked
                # again, once: the new answer is later than the catalog
                # The LAST span the same way, against the start of this walk:
                # an older "nothing there" there would hand over with a
                # recorded event still unread, until the next gap or reconnect
                empty_before = self._catalog_stored_at if i < len(spans) - 1 else walk_started_at
                if seg is None and self._empty_at.get(seg_id, 0) < empty_before:
                    seg = await self._ensure_segment(seg_id)
                if seg is None:
                    # A span whose segment holds nothing (trimmed, or not
                    # written yet) has nothing to deliver. For the LAST span
                    # that answer is still a read of the disk, with a time:
                    # one asked before the bucket's event arrived proves
                    # nothing about what was recorded before it
                    if i == len(spans) - 1:
                        last_checked_at = self._empty_at.get(seg_id, 0)
                    continue
                idx = _first_seq_above(seg.events, self._watermark)
                next_first = spans[i + 1].get('seq') if i + 1 < len(spans) else None
                more = self._may_hold_more(seg, next_first) if idx >= len(seg.events) else ''
                if more:
                    if more == 'gap' and not paced:
                        paced = True
                        await self._pace_gap_read()
                    await self._extend_segment(seg)
                    idx = _first_seq_above(seg.events, self._watermark)
                if i == len(spans) - 1:
                    last_checked_at = seg.checked_at
                if idx < len(seg.events):
                    # Touch on serve: the segment being played must stay
                    # most-recently-used, never the LRU victim
                    self._touch(seg)
                    return seg.events[idx]

            tail, arrived_at = self._bucket_next()
            if tail is not None and _seq_of(tail) == self._watermark + 1:
                return tail
            # Nothing next in the bucket, or a gap before it. A newer catalog
            # stored during the walk may list a segment this walk never saw:
            # walk that one
            if self._timeline_stored != walked:
                continue
            if tail is None:
                return None
            if walked_asked_at > arrived_at and last_checked_at > arrived_at:
                return tail
            if not paced:
                paced = True
                await self._pace_gap_read()
            # The catalog predates the arrival: read it again. (When only
            # the last segment does, the next walk reads it: _may_hold_more.)
            if walked_asked_at <= arrived_at:
                await self._refresh_timeline(force=True)

    async def _pace_gap_read(self) -> None:
        """
        Wait out the pacing of the disk reads a gap asks for (see ``_CATCH_UP_S``).

        A loop replaced while it waits is cancelled with its task, so there
        is nothing to return (the TypeScript loop, which is not a task,
        checks its epoch here instead).
        """
        wait = self._caught_up_at + _CATCH_UP_S - time.time()
        if wait > 0:
            await asyncio.sleep(wait)
        self._caught_up_at = time.time()

    def _bucket_next(self) -> 'tuple[Optional[LogEvent], int]':
        """The bucket's next undelivered event and the clock when it arrived, or ``(None, 0)``."""
        idx = _first_seq_above(self._live.events, self._watermark)
        if idx >= len(self._live.events):
            return None, 0
        return self._live.events[idx], self._arrivals[idx] if idx < len(self._arrivals) else 0

    def _may_hold_more(self, seg: _CachedSegment, next_first_seq: Optional[int]) -> str:
        """
        Whether the disk may hold more of a segment than its cached copy, which ran out.

        - A segment FOLLOWED by another in the catalog is sealed. Its copy
          is short only when it was read while it was still being written:
          it ends before the next span's first seq and was read before the
          catalog in hand arrived.
        - The LAST segment grows. With nothing waiting in the bucket it is
          read again every time (that read is how recorded events the wire
          never carried are found). With the very next seq waiting in the
          bucket nothing can lie between, and it is not read. With a bucket
          event waiting across a gap, only what was recorded BEFORE that
          event matters, and the server records an event before it sends
          it: a read asked after it arrived has it all.

        Args:
            seg: The cached segment, with nothing left above the watermark.
            next_first_seq: The first seq of the span after it, when there is one.

        Returns:
            ``''`` when the copy is complete; ``'grow'`` when it should be
            read again from where it ends; ``'gap'`` when that read is asked
            for by a gap in the arrivals (and is therefore paced).
        """
        if isinstance(next_first_seq, int):
            last_seq = _seq_of(seg.events[-1]) if seg.events else 0
            return 'grow' if last_seq < next_first_seq - 1 and seg.checked_at < self._catalog_stored_at else ''
        tail, arrived_at = self._bucket_next()
        if tail is None:
            return 'grow'
        if _seq_of(tail) == self._watermark + 1:
            return ''
        return 'gap' if seg.checked_at < arrived_at else ''

    # =========================================================================
    # SEGMENT MATERIALIZATION (internals — storage stays invisible)
    # =========================================================================

    def _covering_span(self, pos: float) -> Optional[Dict[str, Any]]:
        """
        The catalog span that covers ``pos``: the last one that starts at or before it, the first one for a position before them all.

        Args:
            pos: Epoch seconds.

        Returns:
            The span, or None when the catalog in hand lists none.
        """
        spans = [span for span in (self._timeline or {}).get('segments', []) if span.get('id') is not None]
        covering = spans[0] if spans else None
        for span in spans:
            if (span.get('startTime') or 0) <= pos:
                covering = span
        return covering

    async def _ensure_covering_segment(self, pos: float) -> Optional[_CachedSegment]:
        """Ensure the segment covering ``pos`` is cached; return it."""
        await self._refresh_timeline()
        covering = self._covering_span(pos)
        if covering is None:
            return None
        return await self._ensure_segment(covering['id'])

    def _touch(self, seg: _CachedSegment) -> None:
        """
        Move a segment to most-recently-used (dict order IS the LRU order).

        Only a segment the cache still holds: one evicted while its reader
        awaited a read is served from the reader's own reference, and is not
        put back.
        """
        if self._cache.get(seg.id) is not seg:
            return
        del self._cache[seg.id]
        self._cache[seg.id] = seg

    async def _ensure_segment(self, seg_id: int) -> Optional[_CachedSegment]:
        """
        Fetch + decode one segment (all chunks) into the cache (LRU-capped).

        ONE fetch per segment at a time: two callers that both miss the
        cache (the delivery loop and a ``get_trace``, a cancelled loop and
        its replacement) await the same fetch and get the same object.
        """
        cached = self._cache.get(seg_id)
        if cached is not None:
            self._touch(cached)
            return cached
        # A fetch already DONE is not joined: its done-callback (which takes it
        # out of _loading) may not have run yet, and awaiting a done future
        # does not yield, so a caller that asks again would get the same old
        # answer (as _extend_segment, which joins only a read in flight)
        fetching = self._loading.get(seg_id)
        if fetching is None or fetching.done():
            fetching = asyncio.ensure_future(self._fetch_segment(seg_id))
            self._loading[seg_id] = fetching
            fetching.add_done_callback(lambda task, seg_id=seg_id: self._fetched(seg_id, task))
        # Shielded: a caller cancelled mid-fetch (a loop a transport call
        # replaced) must not cancel the fetch another caller is awaiting
        return await asyncio.shield(fetching)

    def _fetched(self, seg_id: int, task: 'asyncio.Future') -> None:
        """A first fetch finished: it is no longer in flight, and a failure nobody awaited is not left unretrieved."""
        if self._loading.get(seg_id) is task:
            del self._loading[seg_id]
        if not task.cancelled():
            task.exception()

    async def _fetch_segment(self, seg_id: int) -> Optional[_CachedSegment]:
        """The first fetch of a segment (see ``_ensure_segment``)."""
        seg = _CachedSegment(id=seg_id)
        await self._extend_segment(seg)
        if seg.keyframe is None and not seg.events and seg.final:
            # Nothing there. WHEN that was read is kept: the walk needs it
            # for the last span (see _next_event)
            if not self._closed:
                self._empty_at[seg_id] = seg.checked_at
            return None
        self._empty_at.pop(seg_id, None)
        # Closed while it was fetched: nothing is cached for a dead session
        if self._closed:
            return seg
        self._cache[seg_id] = seg
        # LRU eviction: drop from the front of the dict until under the cap
        # (evicted segments re-materialize with one raw fetch).
        while len(self._cache) > _MAX_RESIDENT_SEGMENTS:
            self._cache.pop(next(iter(self._cache)))
        return seg

    async def _extend_segment(self, seg: _CachedSegment) -> None:
        """
        Continue fetching a segment from its stored offset (active growth).

        ONE read per segment at a time. Two reads from the same offset would
        both append what they got: the events twice, out of order for the
        seq-ordered search, and doubled console lines and traces.

        And every caller gets a read ASKED AFTER ITS CALL. A read already in
        flight was asked before this caller needed one, so it may predate
        what the caller is looking for (an event recorded since; the last
        event of a segment the catalog now shows as sealed). The caller
        waits that read out and then makes its own, or joins one a later
        caller started meanwhile. Joined blindly, the walk could pass a
        sealed segment on a read made before its last event was written,
        and that event would be below the watermark for good.
        """
        earlier = seg.extending
        if earlier is not None and not earlier.done():
            # Its failure is its own caller's; this one reads again
            try:
                await asyncio.shield(earlier)
            except asyncio.CancelledError:
                raise
            except Exception:
                pass
        # (A read that is done but not yet cleared was asked before this
        # call too: it is not joined either)
        reading = seg.extending
        if reading is None or reading.done():
            reading = asyncio.ensure_future(self._read_segment(seg))
            seg.extending = reading

            def read_done(task: 'asyncio.Future', seg: _CachedSegment = seg) -> None:
                """The read finished: none is in flight, and a failure nobody awaited is not left unretrieved."""
                if seg.extending is task:
                    seg.extending = None
                if not task.cancelled():
                    task.exception()

            reading.add_done_callback(read_done)
        # Shielded, as the first fetch is: one caller's cancellation is not
        # the other's
        await asyncio.shield(reading)

    async def _read_segment(self, seg: _CachedSegment) -> None:
        """One read of a segment from where its copy ends (see ``_extend_segment``)."""
        # The clock when this read is ASKED, kept only once it succeeded
        self._clock += 1
        asked_at = self._clock
        offset = seg.next_offset or 0
        while True:
            chunk = await self._client.log.segment(
                self._project_id,
                self._source,
                seg.id,
                team_id=self._team_id,
                run_kind=self._run_kind,
                owner=self._owner,
                version=self._version,
                offset=offset,
            )
            data = chunk.get('data') or ''
            for line in data.split('\n'):
                if not line.strip():
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if msg.get('type') == 'keyframe':
                    seg.keyframe = msg
                    seg.decoder.seed(msg)
                    continue
                decoded = normalize_stamps(seg.decoder.decode(msg))
                seq = _seq_of(decoded)
                if seq > self._max_disk_seq:
                    self._max_disk_seq = seq
                seg.events.append(decoded)
            seg.final = bool(chunk.get('final'))
            # A final chunk carries nextOffset=None; resume any later growth
            # of the active segment from the size we have consumed so far.
            next_offset = chunk.get('nextOffset')
            seg.next_offset = next_offset if next_offset is not None else chunk.get('size')
            if seg.final or next_offset is None:
                break
            offset = next_offset
        seg.checked_at = asked_at
        # Disk coverage advanced: split the bucket's now-covered prefix out —
        # the same operation as the size-triggered catalog split.
        self._drop_live_bucket_prefix(self._max_disk_seq)

    # =========================================================================
    # FOLDS (state-at-position, keyframe + interior)
    # =========================================================================

    def _events_through(self, seg: Optional[_CachedSegment], pos: float) -> List[LogEvent]:
        """All events of ``seg`` plus the live bucket, eventTime <= pos, ordered."""
        events = [e for e in seg.events if _time_of(e) <= pos] if seg else []
        # The bucket is the stream's newest segment — it participates in the
        # fold exactly like disk events (dedupe is structural: the bucket
        # holds only seqs beyond _max_disk_seq).
        last_disk = _seq_of(events[-1]) if events else 0
        for ev in self._live.events:
            if _time_of(ev) <= pos and _seq_of(ev) > last_disk:
                events.append(ev)
        return events

    def _fold_traces(self, seg: Optional[_CachedSegment], pos: float) -> tuple:
        """Fold open/closed trace state from the keyframe + interior <= pos."""
        open_map: Dict[Any, LogTraceSummary] = {}
        closed: List[LogTraceSummary] = []
        # Keys whose beginTime fell back to a component frame's enterTime (legacy keyframes lacking beginTime)
        approx_begin: set = set()

        # Seed from the keyframe: openTraces carries every in-flight trace
        # (including ones between frames); openFrames fills in older keyframes
        # written before openTraces existed; closedRecent maps into closed.
        for trace in (seg.keyframe or {}).get('openTraces', []) if seg else []:
            if trace.get('id') not in open_map:
                entry: LogTraceSummary = {
                    'id': trace['id'],
                    'beginSeq': trace.get('beginSeq'),
                    'doc': trace.get('doc'),
                    'beginTime': trace.get('beginTime'),
                    'open': True,
                    'touched': list(trace['touched']) if trace.get('touched') is not None else None,
                }
                if trace.get('calls') is not None:
                    entry['calls'] = trace['calls']
                open_map[trace['id']] = entry
        for frame in (seg.keyframe or {}).get('openFrames', []) if seg else []:
            if frame.get('id') not in open_map:
                begin_seq = frame.get('beginSeq')
                begin_time = frame.get('beginTime')
                has_begin_time = begin_time is not None
                entry = {
                    'id': frame['id'],
                    'beginSeq': begin_seq if begin_seq is not None else frame.get('enterSeq'),
                    'doc': frame.get('doc'),
                    'beginTime': begin_time if has_begin_time else frame.get('enterTime'),
                    'open': True,
                    'touched': list(frame['touched']) if frame.get('touched') is not None else None,
                }
                if frame.get('calls') is not None:
                    entry['calls'] = frame['calls']
                open_map[frame['id']] = entry
                if not has_begin_time:
                    approx_begin.add(frame['id'])
        for done in (seg.keyframe or {}).get('closedRecent', []) if seg else []:
            closed.append(
                {
                    'id': done.get('id'),
                    'beginSeq': done.get('beginSeq'),
                    'doc': done.get('doc'),
                    'beginTime': done.get('beginTime'),
                    'elapsed': done.get('elapsed'),
                    'calls': done.get('calls'),
                    'open': False,
                    'touched': done.get('touched'),
                }
            )

        # Replay interior flow, SSE and lifecycle events up to the position.
        for ev in self._events_through(seg, pos):
            event_name = ev.get('event')
            body = ev.get('body')
            if not isinstance(body, dict):
                continue
            if event_name == 'apaevt_sse':
                entry = open_map.get(body.get('pipeId'))
                if entry is not None and seg is not None:
                    if not entry.get('touched'):
                        entry['touched'] = []
                    if seg.id not in entry['touched']:
                        entry['touched'].append(seg.id)
                continue
            if event_name == 'apaevt_log_lifecycle':
                action = body.get('action')
                if action == 'run-begin':
                    open_map.clear()
                    closed.clear()
                    approx_begin.clear()
                elif action == 'run-end':
                    end_time = _time_of(ev)
                    for pid_key, entry in open_map.items():
                        done_entry = dict(entry)
                        done_entry['open'] = False
                        if entry.get('beginTime') is not None and pid_key not in approx_begin:
                            done_entry['elapsed'] = max(0.0, end_time - entry['beginTime'])
                        closed.append(done_entry)
                    open_map.clear()
                    approx_begin.clear()
                continue
            if event_name != 'apaevt_flow':
                continue
            pid = body.get('id')
            control_id = body.get('controlId')
            key: Any = (control_id, pid) if control_id is not None else pid
            op = body.get('op')
            # An interior event proves this trace touches the covering
            # segment — the keyframe's touched list predates it.
            entry = open_map.get(key)
            if entry is None and control_id is not None:
                entry = open_map.get(pid)
                if entry is not None:
                    key = pid
            if entry is not None and seg is not None:
                if not entry.get('touched'):
                    entry['touched'] = []
                if seg.id not in entry['touched']:
                    entry['touched'].append(seg.id)
            if op == 'begin':
                begin_key: Any = (control_id, pid) if control_id is not None else pid
                if entry is not None and key != begin_key:
                    open_map.pop(key, None)
                approx_begin.discard(key)
                approx_begin.discard(begin_key)
                open_map[begin_key] = {
                    'id': pid,
                    # The trace's PERMANENT identity — what get_trace resolves.
                    'beginSeq': _seq_of(ev),
                    'doc': body.get('component'),
                    'beginTime': _time_of(ev),
                    'calls': 0,
                    'open': True,
                    'touched': [seg.id] if seg else [],
                }
            elif op == 'enter':
                if entry is not None:
                    entry['calls'] = (entry.get('calls') or 0) + 1
            elif op == 'end':
                entry = open_map.pop(key, None)
                was_approx = key in approx_begin
                approx_begin.discard(key)
                if entry is not None:
                    done_entry = dict(entry)
                    done_entry['open'] = False
                    if entry.get('beginTime') is not None and not was_approx:
                        done_entry['elapsed'] = max(0.0, _time_of(ev) - entry['beginTime'])
                    closed.append(done_entry)
        return open_map, closed, approx_begin

    def _last_seq_at_or_before(self, seg: Optional[_CachedSegment], pos: float) -> int:
        """Highest seq at-or-before ``pos`` in the segment (0 when none)."""
        last = 0
        for ev in self._events_through(seg, pos):
            seq = _seq_of(ev)
            if seq > last:
                last = seq
        return last

    def _stop_retry(self) -> None:
        """Drop a pending show() retry."""
        if self._retry_task is not None and not self._retry_task.done():
            self._retry_task.cancel()
        self._retry_task = None

    def _stop_pump(self) -> None:
        """Cancel the delivery task if one is running (the loop itself, pausing at the end of a recording, just returns)."""
        task, self._pump_task = self._pump_task, None
        if task is not None and not task.done() and task is not _current_task():
            task.cancel()

    def _assert_open(self) -> None:
        """Reject use of a disposed session."""
        if self._closed:
            raise RuntimeError('LogEventStream is closed')


def _current_task() -> Optional['asyncio.Task']:
    """The task now running, or None outside a running loop (a sync caller)."""
    try:
        return asyncio.current_task()
    except RuntimeError:
        return None


def _chapter_for_trace(
    chapters: List[Dict[str, Any]],
    begin_seq: Any,
    begin_time: Any,
) -> Optional[Dict[str, Any]]:
    """Return the chapter that owns a trace identified by ``begin_seq`` or ``begin_time``."""
    owner: Optional[Dict[str, Any]] = None
    if isinstance(begin_seq, int) and not isinstance(begin_seq, bool):
        for ch in chapters:
            ch_seq = ch.get('beginSeq')
            if isinstance(ch_seq, int) and not isinstance(ch_seq, bool) and ch_seq <= begin_seq:
                owner = ch
        if owner is not None:
            return owner
    if isinstance(begin_time, (int, float)) and not isinstance(begin_time, bool):
        for ch in chapters:
            ch_time = ch.get('beginTime')
            if isinstance(ch_time, (int, float)) and not isinstance(ch_time, bool) and ch_time <= begin_time:
                owner = ch
    return owner


def _is_run_end(ev: LogEvent) -> bool:
    """Whether an event is a task's end: the last event the server SENDS of a run (the run-end marker it records afterwards is never sent)."""
    return ev.get('event') == 'apaevt_task' and (ev.get('body') or {}).get('action') == 'end'


def _first_seq_above(events: List[LogEvent], after_seq: int) -> int:
    """Index of the first event with body.logSeq > ``after_seq`` (ascending)."""
    # Manual binary search — avoids materializing a seq list on every call.
    lo, hi = 0, len(events)
    while lo < hi:
        mid = (lo + hi) // 2
        if _seq_of(events[mid]) <= after_seq:
            lo = mid + 1
        else:
            hi = mid
    return lo
