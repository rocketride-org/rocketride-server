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
Run-log type definitions for the RocketRide Python SDK.

A task's run log is ONE continuous JSONL event stream per identity
(``projectId.source.runKind``); individual runs are chapters (tracks) inside
it. Streams are addressed by the plain identity tuple — never by token.

Types:
    LogRunKind:        The two run kinds ('dev' | 'deploy').
    LogChapter:        One run (track) inside the continuum.
    LogActivitySpan:   One segment time range for the activity bar.
    LogChaptersResult: Response of ``client.log.chapters()``.
    LogStreamEntry:    One stream as ``client.log.streams()`` lists it.
    LogStreamsResult:  Response of ``client.log.streams()``.
    LogEvent:          One logged event line (stamped DAP event message).
    LogReadResult:     Response of ``client.log.read()``.
    LogSegmentResult:  Response of ``client.log.segment()`` (raw chunk).
    LogDeleteResult:   Response of ``client.log.delete()``.
    LogTraceSummary:   One trace summary at a session position.
    LogTracesResult:   Response of ``LogEventStream.get_traces()``.
    LogTraceDetail:    Response of ``LogEventStream.get_trace()``.
    FlowCall:          One component call, as ``flow_calls()`` pairs it.
    LogPlayItem:       Item delivered to the ``play()`` callback.
    LogSnapshot:       The state of a stream as of one position.
    LogShowItem:       Item delivered to the ``show()`` callback.
"""

from typing import Any, Dict, List, Literal, Optional

# TypedDict comes with NotRequired: on Python 3.10, typing's TypedDict takes typing_extensions' NotRequired as required
from typing_extensions import NotRequired, TypedDict

# The two run kinds — separate continua per task identity.
LogRunKind = Literal['dev', 'deploy']


class LogChapter(TypedDict, total=False):
    """One chapter (track) — a run inside the continuum."""

    # Run start (epoch seconds).
    beginTime: float
    # First continuum seq of the run.
    beginSeq: int
    # Run end (epoch seconds); None while the run is live.
    endTime: Optional[float]
    # 'ok' | 'error' | 'cancelled'; None while the run is live.
    outcome: Optional[str]
    # The run's trace level (None/'none' = tracing off; absent on chapters
    # recorded before the stamp existed).
    traceLevel: Optional[str]


class LogActivitySpan(TypedDict, total=False):
    """One activity span (segment time range) for the activity bar."""

    # Segment id — the raw segment fetch / DVR cache key.
    id: int
    # First continuum seq recorded in this segment.
    seq: int
    startTime: Optional[float]
    endTime: Optional[float]
    # A run begins within this span.
    chapterStart: bool


class LogChaptersResult(TypedDict, total=False):
    """Response of ``client.log.chapters()`` — the timeline in one read."""

    chapters: List[LogChapter]
    segments: List[LogActivitySpan]
    # Retained-window start (the horizon), epoch seconds.
    startTime: Optional[float]
    # Latest activity, epoch seconds.
    endTime: Optional[float]
    # First seq still retained after ring/age eviction.
    horizonSeq: int
    # True when no run is currently writing the stream.
    completed: bool


class LogStreamEntry(LogChaptersResult):
    """One stream as ``client.log.streams()`` lists it: its scope plus the chapters body."""

    teamId: str  # '' = your own tree
    teamName: str
    runKind: LogRunKind
    # Who owns the runs: 'user' (dev or @me deploy), 'team' or 'org' (an
    # org admin's view). Matches TASK_CONTROL.owner_kind.
    ownerKind: Literal['user', 'team', 'org']
    # The owner string to pass back as ``owner`` to the log verbs.
    owner: str
    # A pinned version's continuum (C.36): the version to pass back as ``version``
    # to the log verbs. Absent on the published version's continuum.
    version: NotRequired[int]


class LogStreamsResult(TypedDict):
    """Response of ``client.log.streams()``; never-logged scopes are absent."""

    streams: List[LogStreamEntry]


class LogEvent(TypedDict, total=False):
    """
    One logged event — a stamped DAP event message line.

    There is ONE representation of the continuum stamps: the BODY —
    ``body['eventTime']`` (epoch seconds, stamped at engine ingress) and
    ``body['logSeq']`` (catalog-seeded, strictly monotonic per stream),
    beside the ``project_id``/``source`` identity. The DAP envelope is pure
    protocol (its ``seq`` is per-connection bookkeeping); legacy v2
    segments that carried the stamps at the header are canonicalized into
    the body at decode.
    """

    type: str
    event: str
    body: Dict[str, Any]


class LogReadResult(TypedDict, total=False):
    """Response of ``client.log.read()``."""

    events: List[LogEvent]
    # Present when paged: pass as ``cursor`` to continue.
    nextSeq: int
    # Present when the request reached below the retention horizon.
    truncatedAtSeq: int


class LogDeleteResult(TypedDict, total=False):
    """Response of ``client.log.delete()``."""

    deletedSegments: int


class LogTraceSummary(TypedDict, total=False):
    """One trace (document) summary at the session position."""

    # Display id. For fold summaries this is the pipe SLOT (reused across
    # requests); for get_trace results it is the begin seq. Always pass
    # ``beginSeq`` (or a begin event's seq) to ``get_trace`` — that is the
    # trace's permanent identity.
    id: Any
    # The trace's begin-event continuum seq — its PERMANENT identity.
    beginSeq: int
    # Document/object name (the trace's display name).
    doc: str
    # Run start of this trace (epoch seconds).
    beginTime: float
    # Seconds from begin to close (closed traces only).
    elapsed: float
    # Number of component calls seen.
    calls: int
    # True while the trace is still in flight at the position.
    open: bool
    # Segment ids containing this trace's events (sparse expand list).
    touched: List[int]


class LogTracesResult(TypedDict, total=False):
    """Response of ``LogEventStream.get_traces()`` — state at the position."""

    # ALL in-flight traces at the position (bounded by real concurrency).
    open: List[LogTraceSummary]
    # The most recently completed traces before the position (≤ n).
    closed: List[LogTraceSummary]


class LogTraceDetail(TypedDict, total=False):
    """Response of ``LogEventStream.get_trace()`` — one trace's event set."""

    summary: LogTraceSummary
    # Every event belonging to this trace, seq-ordered, fully reconstructed.
    events: List[LogEvent]


class FlowCall(TypedDict):
    """
    One component call of a trace, as ``flow_calls()`` pairs it from ``apaevt_flow`` enter and leave events.

    Every key is always present; a value the events did not carry is None.
    """

    # The pipe slot (the flow body's ``id``), None when the event has none.
    pipe: Optional[int]
    # The component called, as the pipeline names it (e.g. ``llm_openai_1``).
    component: str
    # The lane or ``invoke`` (a control call, such as an agent's model or tool call).
    lane: str
    # The invoke's type, e.g. ``IInvokeLLM.Ask`` (``full`` trace level only).
    type: Optional[str]
    # When the call was entered and left (epoch seconds); ``end`` is None while it is open.
    start: float
    end: Optional[float]
    # ``end - start``; None while the call is open.
    seconds: Optional[float]
    # ``continue``, ``skip`` or ``error``; None while the call is open, or when its leave was cut
    # for size (``truncated``).
    result: Optional[str]
    # The error text of a call whose result is ``error``.
    error: Optional[str]
    # The token use an invoke's answer reports (an agent's model calls: ``input``, ``output``,
    # ``cache_read``, ``cache_creation``, ``model``; with ``calls`` and ``breakdown`` when it made
    # several model calls). ``full`` trace level only. Always None for a pipeline's own LLM node
    # on a lane: its tokens ride on the answers lane, in the next component's enter.
    tokens: Optional[Dict[str, Any]]
    # True when the server cut the call's trace data for size (the run log cuts an event over
    # 64 KB, the live stream a payload over 1 MB), so ``type`` and ``tokens`` may be missing.
    truncated: bool


class LogPlayItem(TypedDict, total=False):
    """Items delivered to the ``play()`` callback."""

    # One reconstructed event, delivered in seq order.
    event: LogEvent


class LogSnapshot(TypedDict):
    """The state of a stream as of one position: what a view shows for that moment before any later event arrives."""

    # The position shown (epoch seconds; the wall clock for 'live').
    position: float
    # The full task-status snapshot at the position. None when the stream
    # holds none there: it has never logged, or the position is before the
    # first status of the first run.
    status: Optional[Dict[str, Any]]


class LogShowItem(TypedDict, total=False):
    """
    Items delivered to the ``show()`` callback.

    Exactly ONE item carries ``snapshot`` (the state at the position shown)
    and it comes first; every later item carries ``event``.
    """

    snapshot: LogSnapshot
    event: LogEvent


class LogSegmentResult(TypedDict, total=False):
    """
    Response of ``client.log.segment()`` — one whole-line-aligned chunk of a
    segment's raw JSONL. Repeat with ``nextOffset`` until ``final``.
    """

    # Segment id within the stream.
    segment: int
    # Byte offset this chunk starts at.
    offset: int
    # Raw JSONL text — every chunk ends on a line boundary, parse standalone.
    data: str
    # Total segment size in bytes (grows while the segment is active).
    size: int
    # Pass back as ``offset`` to continue; None when exhausted.
    nextOffset: Optional[int]
    # True when this chunk reached the end of the segment.
    final: bool
