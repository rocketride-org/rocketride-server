"""
Task Metrics: Real-time resource utilization tracking for pipeline tasks.

This module provides comprehensive metrics collection for CPU and memory
resources during task execution. Metrics are sampled at configurable intervals
and accumulated for billing and monitoring purposes.

Features:
- Per-task CPU and memory tracking using psutil, or a runtime's own sampler
  (a container's ``docker stats``) when the task is not a local process
- Monitors entire process tree (parent + all children recursively)
- No GPU sampling: the status fields for GPU memory and utilization are deprecated and
  never set (GPU usage is billed from the timers ``ai.common.models`` reports)
- Thread-safe metrics accumulation via asyncio
- Automatic cleanup on task completion

Classes:
    TaskMetrics: Main metrics collector and accumulator
    MetricsSampler: What a runtime supplies when there is no local PID
"""

import asyncio
import hashlib
import math
import threading
import time
import uuid
import psutil
from collections import OrderedDict, deque
from dataclasses import dataclass, field, replace
from typing import (
    Any,
    Awaitable,
    Callable,
    Dict,
    List,
    NamedTuple,
    Optional,
    Protocol,
    Set,
    TYPE_CHECKING,
    Tuple,
    Union,
)
from rocketlib import debug, error, warning
from ai.llm_usage import (
    count_llm_names,
    is_llm_model_name,
    is_llm_overflow_name,
    is_llm_usage_name,
    llm_model_name_within,
)
from ai.constants import (
    CONST_METRICS_SAMPLE_INTERVAL,
    CONST_BILLING_REPORT_INTERVAL,
    CONST_COUNTER_MAX,
    CONST_METRICS_CLOSING_TIMEOUT,
    CONST_METRICS_STOP_TIMEOUT,
    CONST_METRICS_WINDOW_WAIT,
    CONST_TIMER_MAX,
    CONST_USAGE_FINAL_FLUSH_SECONDS,
    CONST_USAGE_RETRY_MAX_SECONDS,
)

if TYPE_CHECKING:
    from rocketride import TASK_STATUS


@dataclass
class TraceUsage:
    """
    The usage accumulated under one request tree, and the control it belongs to.

    One engine serves many controls; each request tree (one ``traceId``, shared
    by every pipe the request opens) belongs to exactly one of them, so
    per-trace usage is what attributes an engine's work to the paying controls
    (plan 8.2). Metering fills it (C.13).

    Attributes:
        control_key: The registry key of the control that owns the trace.
        timers: Accumulated milliseconds per resource key.
        counters: Accumulated counts per resource key.
        billing: Who pays (plan 8.3): the request's caller and their home team.
        address: The control's address (``developerId.pipeId.source``).
        rung: The rung the control resolved on.
        team: The answering publication's audience slot (``''`` for a sent pipeline).
        version: The answering artifact version (None for a sent pipeline).
        app_id: The app a spec run was started for (``''`` for none).
    """

    control_key: str
    timers: Dict[str, float] = field(default_factory=dict)
    counters: Dict[str, int] = field(default_factory=dict)
    billing: Any = None
    address: str = ''
    rung: str = ''
    team: str = ''
    version: Optional[int] = None
    app_id: str = ''


#: How long a closed bucket with no owner yet waits for its claim before it is dropped
CONST_ORPHAN_BUCKET_SECONDS = 60.0

#: How long a closed tree is remembered: a snapshot built before the tree
#: closed and sent after it carries an older, open copy of it, which must not
#: open the tree again (well past the owner's release grace, after which the
#: copy has no owner to be attributed to anyway)
CONST_CLOSED_TREE_SECONDS = 60.0

#: How long a tree whose binding the server ended waits for the engine's own
#: final copy of it (R327), counted from the end or from the last copy that
#: arrived since, whichever is later: past it, the tree is final with the
#: figures it has. The engine sends an open tree's copy at least every billing
#: report interval, so a tree still open there is not cut short
CONST_ENDED_TREE_SECONDS = 60.0

#: The request timers each report reads per control: the request's own thread
#: CPU and its child processes' CPU. Their sum is the request's measured CPU,
#: the weight a shared engine's CPU is split by (``_cpu_weight``): the billed
#: CPU is the engine's whole process tree, so a request whose work ran in a
#: program it started weighs by that program's CPU, not only by its threads'.
#: Both figures are reported from inside the engine process, so they are
#: weights only and charge nothing themselves: what is charged is the
#: server's own measurement. A control's measured CPU weighs only in a window
#: in which it had a request in flight; a window in which no request measured
#: any CPU is split by the server's own in-flight time instead
#: (``TaskMetrics.request_began``), never by an in-process hold
CONST_SPLIT_TIMERS = ('cpu_thread', 'cpu_child')


@dataclass(frozen=True)
class BillableMetrics:
    """
    The metric names a token may be billed for: exact names, and name prefixes.

    Attributes:
        names: The exact metric names.
        prefixes: The prefixes a metric name may start with; a name is only
            billable when something follows the prefix.
    """

    names: frozenset
    prefixes: Tuple[str, ...]


#: The allow-list (billing design, section 2): the only metric names a token
#: is ever billed for: CPU time (``cpu_compute``), the task
#: server's own reading of the engine's process tree, and GPU time and memory
#: (``gpu_compute``, ``gpu_memory``) from ``ai.common.models`` on the calling
#: request's context. CPU memory (``cpu_memory``) is MONITORING only, shown and
#: never priced: off the list, so a rate row for it prices nothing. No prefix is
#: billable: LLM and egress counts (``llm.*``, ``egress.*``) are ADVISORY,
#: never priced or debited, so no rate row can ever price them; a request's own LLM token
#: counts are shown to its caller (``CONST_ADVISORY_PREFIXES``, R520). Every other figure a node
#: reports is recorded and shown, never billed. The saas imports this
#: constant (its rates loader and rates admin), so its shape is stable
CONST_BILLABLE_METRICS = BillableMetrics(
    names=frozenset({'cpu_compute', 'gpu_compute', 'gpu_memory'}),
    prefixes=(),
)

#: The only figures of a request tree's own bucket that are priced, on every
#: engine: the GPU time and memory ``ai.common.models`` books on the calling
#: request's context. Everything else a tree carries is recorded, never priced
CONST_TREE_PRICED = ('gpu_compute', 'gpu_memory')

#: The counter names a request tree carries that its control's status shows
#: as usage not charged (``advisoryUsage``, R520): the LLM tokens the engine's
#: ``report_llm_tokens`` books per provider and model
#: (``llm.<kind>:<provider>:<model>``). The engine alone books ``llm.`` names
#: (``ai.web.metrics.CONST_ENGINE_PREFIXES``); none is on the billable list
CONST_ADVISORY_PREFIXES = ('llm.',)

#: How many pruned controls' shown figures an engine keeps aside, so a control
#: that holds the engine again shows what it showed before (F75, display
#: only); the oldest go first
CONST_CARRIED_CONTROLS_MAX = 1024


@dataclass(frozen=True)
class ProcessTreeReading:
    """
    One psutil reading of an engine's process tree, as ``TaskMetrics._read_process_tree`` took it.

    Attributes:
        cpu_percent: The main process's CPU percentage since its previous reading.
        memory_mb: Resident memory of the whole tree, in MB.
        root_cpu_s: The main process's running CPU total (user + system), in seconds.
        at: When the children were read (``time.time()``).
        children: Each child as ``((pid, start time), its running CPU total in seconds)``.
        seq: The order the reads were taken in (0: unnumbered); a reading older than the one applied is dropped.
    """

    cpu_percent: float
    memory_mb: float
    root_cpu_s: float
    at: float
    children: List[Tuple[Tuple[int, float], float]]
    seq: int = 0


def _finite(value: Any, most: float = CONST_TIMER_MAX) -> Optional[float]:
    """
    A figure of an engine snapshot as a finite, non-negative number within the engine's bound, or None.

    A snapshot is JSON, so a figure can be anything JSON carries; only a JSON
    number (an int or a float) that is finite, not negative and no larger
    than the engine can write is a figure (the engine writes no other:
    ``ai.web.metrics`` books milliseconds and counts that are non-negative,
    and holds every timer at ``CONST_TIMER_MAX`` and every counter at
    ``CONST_COUNTER_MAX``). NaN, infinity, a negative number, a number above
    the bound, text (numeric text included: ``"7e2"`` is not 700), null, a
    boolean or a container is None, never raised.

    A number above the bound is not held at the bound: the engine never
    wrote it, so nothing says how much of the bound was really measured, and
    a figure kept at its highest would stay at the bound for good. It is
    left out like any other value that is not a figure, and the last valid
    one stands (``_keep_last_valid``).

    Args:
        value: The figure as the snapshot carries it.
        most: The largest figure the engine can write under this kind of
            name: ``CONST_TIMER_MAX`` for a timer (the default, the smaller
            of the two), ``CONST_COUNTER_MAX`` for a counter.

    Returns:
        The figure, or None.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    # Compared as the snapshot carries it, before any conversion: an int is
    # compared exactly (a float would round one just above the bound down
    # onto it, and cannot hold a very large one at all), and NaN, infinity
    # and a negative number all fail the same test
    if not 0 <= value <= most:
        return None
    return float(value)


def _finite_figures(figures: Any, most: float = CONST_TIMER_MAX) -> Dict[str, float]:
    """
    A snapshot's figures by name, the ones that are not a figure (``_finite``) left out.

    Left out, never raised: a raise while one figure is read would leave the
    rest of the snapshot untaken, every later tree's copy with it.

    Args:
        figures: A ``{name: figure}`` map from a snapshot (anything else is no figures).
        most: The largest figure the engine can write in this map
            (``_finite``): a timer's bound by default, a counter's for counters.

    Returns:
        Finite figures within the bound, by name.
    """
    if not isinstance(figures, dict):
        return {}
    taken: Dict[str, float] = {}
    for name, value in figures.items():
        number = _finite(value, most)
        if number is not None:
            taken[str(name)] = number
    return taken


def _keep_last_valid(previous: Dict[str, float], figures: Any, most: float = CONST_TIMER_MAX) -> Dict[str, float]:
    """
    A running figure set replaced by a snapshot's, an invalid figure leaving the last valid one in place (R530).

    A snapshot is absolute: each valid figure replaces the one kept (it never
    adds to it), and a name the snapshot does not carry is no longer kept. A
    figure the snapshot carries that is not a figure (``_finite``: one above
    the engine's bound included) keeps the last valid value of that name, so
    a figure that turns invalid never takes back what it already measured
    and never adds what the engine did not measure. A figure map that is not
    a map at all (null included) is no figures: everything kept stays.

    Args:
        previous: The figures kept so far.
        figures: The snapshot's ``{name: figure}`` map (a caller passes ``{}``
            for a snapshot that carries none).
        most: The largest figure the engine can write in this map
            (``_finite``): a timer's bound by default, a counter's for counters.

    Returns:
        The figures to keep now.
    """
    if not isinstance(figures, dict):
        return dict(previous)
    kept = _finite_figures(figures, most)
    for name in figures:
        name = str(name)
        if name not in kept and name in previous:
            kept[name] = previous[name]
    return kept


def _whole_counts(counters: Any) -> Dict[str, int]:
    """
    A tree copy's counters as whole counts, the ones that are not a count the engine can write left out.

    Args:
        counters: The copy's counters.

    Returns:
        Counts by name, each at most ``CONST_COUNTER_MAX``.
    """
    return {name: int(number) for name, number in _finite_figures(counters, CONST_COUNTER_MAX).items()}


def _tokens(figure: float, rate: Any) -> float:
    """
    A figure at its rate, in tokens: never an amount that is not finite.

    A figure is bounded (``_finite``), a rate is whatever the rates table
    holds: their product can still overflow to infinity, or be NaN under a
    rate that is. Such an amount is charged to nobody and shown nowhere: it
    is 0 here, at every place a figure is priced, so it reaches no usage row
    and no status. A rate that is itself not usable (``_usable_rate``), or a
    product that is not finite, never gets this far for a debit: an owner
    line at it is not written at all, as a 0 would replace the cumulative row
    already posted.

    Args:
        figure: The measured figure (ms, GB-seconds or a count).
        rate: The rate, in tokens per unit of the figure.

    Returns:
        ``figure * rate``, or 0.0 when that is not a finite number.
    """
    # A rate that is not a number at all prices nothing either, and is never
    # raised: a raise here would stop the report that every other charge is in
    try:
        amount = float(figure) * float(rate)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    # Float products overflow to infinity without raising, so the amount itself is checked
    return amount if math.isfinite(amount) else 0.0


#: The rate each owner debit line is priced at (``TaskMetrics._prepare_report``): line description -> rate name.
_OWNER_LINE_RATES = {'cpu_utilization': 'cpu_compute', 'gpu_inference': 'gpu_compute', 'gpu_memory': 'gpu_memory'}


def _usable_rate(rate: Any) -> Optional[float]:
    """
    A rate a charge may be priced at: a finite number above 0.

    The rates table's column is a float, and holds NaN and infinity as
    readily as a price; text or nothing may come from a row written by hand.
    None of these is a price, and a charge at one is no charge: the caller
    treats it as a rate that cannot be read (no line, no post).

    Args:
        rate: The rate as the rates table gave it.

    Returns:
        The rate as a float, or None when it is not usable.
    """
    try:
        value = float(rate)
    except (TypeError, ValueError, OverflowError):
        return None
    return value if math.isfinite(value) and value > 0 else None


def _cpu_weight(figures: Dict[str, float]) -> float:
    """
    The CPU a request's figures measured, its weight in a shared engine's CPU split.

    Its threads' CPU plus its child processes' (``CONST_SPLIT_TIMERS``): the
    CPU that is split is the engine's whole process tree, children included,
    so each request weighs by all of the tree's CPU it accounts for.

    Args:
        figures: ``{timer: ms}`` for the split timers: a control's rise since
            the last report, or a tree's rise since it was last weighed. A
            timer that is missing or went down weighs nothing.

    Returns:
        The weight, in ms, never negative.
    """
    return sum(max(0.0, float(figures.get(name, 0.0))) for name in CONST_SPLIT_TIMERS)


def is_billable(name: str) -> bool:
    """
    Whether a metric name is on the allow-list (``CONST_BILLABLE_METRICS``).

    Args:
        name: The metric name, as a rate row or a metered figure names it.

    Returns:
        True for an exact listed name, or a name that starts with a listed
        prefix and has something after it.
    """
    if not isinstance(name, str):
        return False
    if name in CONST_BILLABLE_METRICS.names:
        return True
    return any(name.startswith(prefix) and len(name) > len(prefix) for prefix in CONST_BILLABLE_METRICS.prefixes)


#: The health line (plan 4.4): a report whose engine used more than this much
#: CPU (ms) and measured less than this share of it on its requests' threads
#: and children puts a ``cpu_measured`` line on the ops stream
CONST_HEALTH_MIN_ENGINE_MS = 1000.0
CONST_HEALTH_MIN_MEASURED = 0.5

#: The busy-window line (R106): a report in which the engine's busy CPU rose by
#: more than this much (ms) while the engine held no pipe for a request puts a
#: ``cpu_busy_unheld`` line on the ops stream. The busy window stayed open
#: longer than any pipe the engine held: a pipe nobody put back keeps it open,
#: and the engine's idle CPU then counts as busy
CONST_HEALTH_MIN_UNHELD_MS = 100.0

#: The status token fields a request's usage shows in (``TASK_TOKENS``); any
#: other metered name shows under ``custom``
CONST_STATUS_TOKEN_FIELDS = ('cpu_utilization', 'gpu_inference', 'gpu_memory')


def has_payer(usage: 'TraceUsage') -> bool:
    """
    Whether usage posted under this attribution reaches a ledger row: it names an org to charge.

    A user is attribution only: a run with no caller still pays. Usage with
    no org is charged to nobody (``UsageSink.post`` drops it).

    Args:
        usage: The attribution the usage would be posted under.

    Returns:
        True when the attribution names an org.
    """
    billing = usage.billing
    return billing is not None and bool(getattr(billing, 'org_id', ''))


@dataclass
class ControlUsage:
    """
    What one control's requests measured on this engine, since the engine started.

    Its share of a shared engine's CPU is split by its measured CPU (its
    requests' thread CPU plus their child processes', ``_cpu_weight``) at
    each billing report, in the windows it had a request in flight (by its
    in-flight time when no request measured any). ``closed`` holds the final
    figures of its finished trees; an open tree's running figures are read
    from ``TaskMetrics.traces``.

    Attributes:
        attribution: The paying unit, address, rung and publication its
            shares are posted under (its first tree's, or the control's own
            when a binding was admitted before any of its trees reached a
            snapshot).
        closed: ``cpu_thread`` / ``cpu_child`` ms of its closed trees.
        seen: The same figures as the last report split them.
        shown: The tokens posted under it, by status token field
            (``CONST_STATUS_TOKEN_FIELDS``): what its own status shows on a
            shared engine. Each post's amounts are added as they were
            posted, rounded as ``tokens_for`` rounds them (R235); a
            request's own figures post its GPU alone
            (``TaskMetrics._trace_priced``).
        shown_custom: The same, for every other metered name.
        advisory: The LLM tokens its requests' trees reported, by counter
            name (``llm.<kind>:<provider>:<model>``, booked by the engine's
            own ``report_llm_tokens``), for as long as the entry lives: what
            its own status shows as ``advisoryUsage`` (R520). Added when a
            tree is final (``_finalize_tree``) and when a late copy of it
            carries more (``_top_up``). Counts, never tokens: they only grow,
            and pricing never reads them.
        ended: Its control released this engine: the entry is dropped once
            everything it used is posted.
    """

    attribution: TraceUsage
    closed: Dict[str, float] = field(default_factory=dict)
    seen: Dict[str, float] = field(default_factory=dict)
    shown: Dict[str, float] = field(default_factory=dict)
    shown_custom: Dict[str, float] = field(default_factory=dict)
    advisory: Dict[str, int] = field(default_factory=dict)
    ended: bool = False


class SampleEnd(NamedTuple):
    """
    What a sample is held to when it is accumulated after a wait: taken as its reading ends, before the wait.

    Attributes:
        at: When it ends, epoch seconds.
        busy: Whether it was busy (``TaskMetrics._take_busy``).
        in_flight: Each control's in-flight milliseconds of the window up to then (``InFlightTime.window_ms``).
        weights: What each control's requests had measured up to then (``TaskMetrics._control_weights``).
    """

    at: float
    busy: bool
    in_flight: Dict[str, float]
    weights: Dict[str, float]


@dataclass
class InFlightTime:
    """
    One control's requests on this engine, as the server forwarded them and heard their answers.

    A request is IN FLIGHT from the moment the server sends one of its frames
    to the engine until the engine's answer comes back (``cmd_data``'s
    forward, ``cmd_submit``'s round trip, through
    ``TaskEngine.request_in_flight``), so these figures come from the
    server's own awaits, never from the engine process. An open pipe with no
    frame in flight is idle: a pipe the engine reaped without the server
    hearing, a released control's binding and a long-open pipe between its
    writes are all idle, with no word from the engine.

    Attributes:
        in_flight: The control's requests in flight now.
        since: When ``in_flight`` last changed or the figures were last
            brought up to date (``time.monotonic`` seconds).
        window_ms: Wall milliseconds since the last report during which the
            control had at least one request in flight: its measured CPU
            (thread and child) weighs in that report's split only when this
            is above 0, and it is the split weight of a window in which no
            request measured any CPU.
        measured_ms: The part of ``window_ms`` whose CPU a sample measured:
            ``window_ms`` as the last sample found it, less what a split took
            since. An engine's end with no sample of its own splits no more
            of ``window_ms`` than this.
        in_flight_ms: Wall milliseconds, since the engine started, during
            which the control had at least one request in flight: its CPU
            charge here is bounded by this times the engine's logical CPU
            count.
        charged_ms: The CPU milliseconds charged to the control here so far.
        requests: Bindings the server admitted since the last report, each
            one request (``open_binding``).
        attribution: Who the control is, as the server knew it when it
            admitted the control's binding: its requests are counted under
            it when the control is gone by the report.
    """

    in_flight: int = 0
    since: float = 0.0
    window_ms: float = 0.0
    measured_ms: float = 0.0
    in_flight_ms: float = 0.0
    charged_ms: float = 0.0
    requests: int = 0
    attribution: Optional['TraceUsage'] = None


@dataclass
class ReportWrites:
    """
    What one billing report worked out under the metrics lock, for its writes to send outside it.

    A report's figures are taken at once (``TaskMetrics._prepare_report``),
    so nothing it charged is charged again or lost whatever its writes do;
    its writes (``TaskMetrics._write_report``) may then wait on the ledger
    while sampling goes on.

    Attributes:
        lines: The ops lines to send, as ``(kind, body)``.
        debits: The owner's cumulative debit lines, as ``(resource,
            description, amount)``; empty when the engine writes none.
        context: The debit rows' audit context (None with no debit lines).
    """

    lines: List[Tuple[str, Dict[str, float]]] = field(default_factory=list)
    debits: List[Tuple[str, str, float]] = field(default_factory=list)
    context: Optional[Dict[str, Any]] = None


def usage_key(
    org_id: str,
    user_id: Optional[str],
    team_id: Optional[str],
    pipe: str,
    rung: Optional[str],
    publication: Optional[str],
    version: Optional[int],
    resource: str,
    app_id: Optional[str] = None,
) -> str:
    """
    The ledger key of one paying unit's usage through one publication (plan 8.2).

    The ledger matches a row by its key alone, so everything that makes two
    usages different rows is in it: who pays (the org), who is attributed (the
    user and the billing team), what answered (the pipe, the rung, the
    publication's audience slot and version), the app a spec run was started
    for, and the resource. The facts are hashed rather than spelled out, so
    the key has one length whatever the ids are; the readable facts live in
    the row's columns and context.

    The app is a fact only when there is one: usage with no app hashes
    exactly the eight facts it always did, so its key is the key the ledger
    already holds for it.

    Args:
        org_id: The paying org.
        user_id: The caller, or None for a run with no caller.
        team_id: The billing team, or None.
        pipe: ``developerId.pipeId``.
        rung: The rung that answered.
        publication: The publication's audience slot, or None for a spec run.
        version: The artifact version served, or None for a spec run.
        resource: The metered resource.
        app_id: The app the spec run was started for, or None.

    Returns:
        ``usage:`` and the SHA-256 of the facts: 70 characters.
    """
    facts: Tuple[Any, ...] = (org_id, user_id, team_id, pipe, rung, publication, version, resource)
    if app_id:
        facts += (app_id,)
    # A separator no id can contain keeps ('a', 'bc') and ('ab', 'c') apart
    text = '\x1f'.join('' if fact is None else str(fact) for fact in facts)
    return 'usage:' + hashlib.sha256(text.encode('utf-8')).hexdigest()


class UsageSink:
    """
    Where a request tree's usage leaves the engine host (plan 8.2, ALB seam 5).

    Every post is an INCREMENT to one ledger row per resource, written with
    the account's additive ``apply_usage``: a closed tree's GPU tokens
    (``TaskMetrics._trace_priced``) and a control's share of a shared
    engine's CPU. Requests are
    counted by the server, one per binding it admitted, and ride a control's
    CPU share at each report (``request_count`` n); a post that counts
    requests writes its row even with no tokens, so a request that used
    nothing billable is still counted. A post with neither tokens nor
    requests writes nothing. The row is the usage of ONE paying unit through
    ONE publication for as long as both exist; its
    key is ``usage_key``: a hash of the org, the user, the billing team, the
    pipe, the rung, the publication that answered (audience slot and version),
    the app a spec run was started for (when there is one) and the resource.
    Each row carries that app as ``app_id`` (None for none), the fact the
    account side pays an app's publisher from. There is no day in it: a control that expires and is
    started again adds to the same row, and the ledger's ``modified_at`` says
    when the row was last charged. The org pays; the user and the team
    attribute, and either may be absent: a run with no caller (a schedule, a
    run-now, a listener) has no user, an org-owned run no team either (plan
    8.3). Posting coalesces the increments of one row until ``flush`` (the
    billing report interval, and engine end): a buffered increment is
    dropped when the database confirms the write. Nothing here ever holds a
    row's total.

    Usage the ledger could not write is NEVER dropped (R308; dropping after a
    time is a money decision, and not made here). During an outage what waits
    stays bounded by the rows, not by the outage's length: a row holds at most
    one increment whose write went unanswered (retried under its own id, as
    it may have committed) and one open increment that every later post of
    the row merges into; the open one is sent only once the unanswered one is
    confirmed. Writes are retried with a backoff (the next flush, then every
    2, 4, 8 ... flushes, up to ``CONST_USAGE_RETRY_MAX_SECONDS``), one error
    line marks the outage's start and one line its recovery. An increment the
    ledger REFUSES for good (its validation: ``UsageRefusedError``, and
    nothing else) is logged once, dropped, and handed to the owner to name on
    the ops stream (``take_refused``). What is still unwritten when the engine ends is
    handed to the server process's carrier (``carry_unwritten``), which
    keeps retrying it.
    """

    def __init__(self, post: Optional[Callable[..., Any]] = None) -> None:
        """
        Args:
            post: The write, ``account.apply_usage`` by default (injectable for tests).
        """
        self._post = post
        # Open increments by ledger key, still taking posts: {key: {'increment_id', 'amount', 'request_count', 'row'}}
        self._pending: Dict[str, Dict[str, Any]] = {}
        # Increments sent and not confirmed, by increment id: at most one per ledger key (flush)
        self._unconfirmed: Dict[str, Dict[str, Any]] = {}
        # Increments the ledger refused for good, for the owner to name on the ops stream (take_refused)
        self._refused: List[Dict[str, Any]] = []
        # The outage, while writes fail: when it began (monotonic seconds) and the attempts that failed in it
        self._outage: Optional[Dict[str, float]] = None
        # Per-increment backoff after a failed write: {increment_id: {'backoff': flushes, 'skips': remaining}}.
        # Tracked per increment so one row that keeps failing never blocks or backs off other rows.
        self._retry: Dict[str, Dict[str, int]] = {}
        # Open-entry increment ids brought in via adopt() under an active outage
        self._adopted_outage_ids: Set[str] = set()

    def post(self, usage: 'TraceUsage', tokens: Dict[str, float], requests: int = 0) -> None:
        """
        Queue usage as increments to its ledger rows: a closed request tree's, or a control's share.

        Args:
            usage: The accumulator naming the paying unit, address and rung.
            tokens: Tokens per resource, already converted at the rates.
            requests: How many requests the usage counts, 0 unless said: a
                request is counted only where the server admitted its
                binding. ``TaskMetrics`` passes the bindings admitted for the
                control since the last report with its CPU share (or alone,
                with no tokens), and 0 for usage that counts no request (a
                closed tree's GPU). A resource
                whose amount is not positive still writes its row when this
                is positive, with amount 0.
        """
        billing = usage.billing
        # The org is the payer; without one there is nobody to charge. A user
        # is attribution only: a run with no caller still pays
        if not has_payer(usage):
            return
        user_id = getattr(billing, 'user_id', '') or None
        team_id = getattr(billing, 'team_id', '') or None
        pipe = '.'.join(usage.address.split('.')[:2]) if usage.address else ''
        app_id = usage.app_id or None
        for resource, amount in tokens.items():
            # A request counted is a row even with nothing to charge; a
            # negative amount would credit usage back, so it adds nothing
            amount = max(0.0, float(amount))
            if amount <= 0 and requests <= 0:
                continue
            # The paying unit is part of the key, so two orgs or two billing
            # teams never coalesce here and never share a row in the ledger
            # The app too: the same spec run for two apps is two rows
            key = usage_key(
                billing.org_id,
                user_id,
                team_id,
                pipe,
                usage.rung,
                usage.team or None,
                usage.version,
                resource,
                app_id,
            )
            pending = self._pending.get(key)
            if pending is None:
                pending = self._pending[key] = {
                    # The increment's own identity: the ledger refuses a second
                    # write of it, so a retry after an unanswered write is safe
                    'increment_id': uuid.uuid4().hex,
                    'amount': 0.0,
                    'request_count': 0,
                    'row': {
                        'org_id': billing.org_id,
                        'user_id': user_id,
                        'team_id': team_id,
                        'resource': resource,
                        'idempotency_key': key,
                        'description': resource,
                        # What the key hashes, readable: the publication
                        # breakdown groups the org's rows on these
                        'context': {
                            'address': usage.address,
                            'pipe': pipe,
                            'rung': usage.rung,
                            'team': usage.team or None,
                            'version': usage.version,
                            'app_id': app_id,
                        },
                    },
                }
                # The app the spec run was started for: the account side pays
                # its publisher from it. Passed only when there is one, so a
                # ledger that predates app attribution still takes the write
                if app_id:
                    pending['row']['app_id'] = app_id
            pending['amount'] += float(amount)
            pending['request_count'] += requests

    async def flush(self, force: bool = False) -> None:
        """
        Write what is waiting: fresh unanswered writes, open entries, then due failed retries, one ledger row at a time.

        A write that went unanswered is retried under its SAME increment id:
        the ledger records applied increment ids with the addition in one
        transaction and refuses a second write of one, so a write that
        committed but did not answer is never added twice (plan 8.2). An open
        entry is DETACHED before its write is awaited, so increments posted
        meanwhile start a new entry (a new increment id) and are never lost
        with it; a row whose earlier write is still unanswered keeps merging
        into its open entry, so each row holds at most one of each, however
        long an outage lasts.

        A failed write backs THAT increment off: the next flush, then after 2,
        4, 8 ... flushes, up to ``CONST_USAGE_RETRY_MAX_SECONDS``, moving it to
        the back of ``_unconfirmed``. A failed fresh write skips the other
        fresh writes of the pass, not the due retries; a failed retry ends the
        pass. Each increment backs off on its own, so during an outage the
        attempts grow with the number of rows. On later flushes, increments that
        have not failed yet (fresh unanswered writes and open entries for other
        rows) are written before due retries, so one row whose write keeps
        failing cannot block other rows in the sink or in the process-wide
        carrier. Its first failure is one error line for the whole outage, and
        the flush that writes every failed increment is one line saying it
        recovered. An increment the ledger refuses for good
        (``UsageRefusedError``: its validation would refuse every retry) is
        logged once and dropped, for the owner to name on the ops stream
        (``take_refused``). Nothing else is ever dropped: any other exception,
        a plain ``ValueError`` included, is a failed write, retried.

        Args:
            force: Try now whatever the backoff (the engine's end).
        """
        if not self._pending and not self._unconfirmed:
            return
        post = self._post
        if post is None:
            from ai.account import account

            post = account.apply_usage

        async def _drain_pending() -> bool:
            waiting = {pending['row']['idempotency_key'] for pending in self._unconfirmed.values()}
            for key in [key for key in self._pending if key not in waiting]:
                pending = self._pending.pop(key, None)
                if pending is None:
                    continue
                self._unconfirmed[pending['increment_id']] = pending
                if not await self._write(post, pending['increment_id'], pending):
                    return False
            return True

        # Snapshot existing retries before fresh writes run so a brand-new failure is not
        # retried in the same flush, and a failing fresh row does not starve existing retries.
        prior_retries = set(self._retry)
        fresh_failed = False

        # Step 1: unanswered writes that have not failed yet (e.g. adopted before an attempt)
        for increment_id, pending in list(self._unconfirmed.items()):
            if increment_id in self._retry:
                continue
            if not await self._write(post, increment_id, pending):
                fresh_failed = True
                break

        # Step 2: open entries for rows with no unanswered write
        if not fresh_failed and not await _drain_pending():
            fresh_failed = True

        # Step 3: previously failed writes whose per-increment backoff has elapsed,
        # in the rotation order maintained by _failed so newer lower-backoff failures
        # cannot starve older retries with higher backoff
        due = []
        for increment_id in list(self._unconfirmed):
            if increment_id not in prior_retries:
                continue
            state = self._retry.get(increment_id)
            if state is None:
                continue
            if state['skips'] > 0 and not force:
                state['skips'] -= 1
                continue
            due.append(increment_id)

        unblocked = False
        for increment_id in due:
            pending = self._unconfirmed.get(increment_id)
            if pending is None:
                continue
            if not await self._write(post, increment_id, pending):
                return
            unblocked = True

        # Step 4: a retry that just succeeded may have unblocked a row's open entry
        if unblocked and not await _drain_pending():
            return

        # Step 5: no increment is still failing: an outage is over
        if not self._retry:
            self._recovered()

    async def _write(self, post: Callable[..., Any], increment_id: str, pending: Dict[str, Any]) -> bool:
        """
        One increment's write: confirmed, refused for good, or failed.

        Args:
            post: The ledger write.
            increment_id: The increment's own id.
            pending: The increment (in ``_unconfirmed``).

        Returns:
            False when the write failed (the ledger could not be reached, or
            raised anything but ``UsageRefusedError``): the flush stops there
            and the increment is kept. True when it is confirmed, or refused
            for good and dropped.
        """
        # Here, not at import: the account package imports the edition's
        # implementation, which may import this module
        from ai.account.base import UsageRefusedError

        key = pending['row']['idempotency_key']
        timeout = max(CONST_BILLING_REPORT_INTERVAL, 1e-9)
        try:
            await asyncio.wait_for(
                post(
                    amount=pending['amount'],
                    request_count=pending['request_count'],
                    increment_id=increment_id,
                    **pending['row'],
                ),
                timeout=timeout,
            )
        except UsageRefusedError as e:
            # Refused for good (its validation): every retry would be refused
            # again, for the engine's life. Logged once, dropped, and handed
            # to the owner to name on the ops stream. Only this type: a plain
            # ValueError (a decode or a driver's validation error) may come
            # from a transient path, and is retried below with the rest
            self._unconfirmed.pop(increment_id, None)
            self._adopted_outage_ids.discard(increment_id)
            self._retry.pop(increment_id, None)
            self._refused.append(
                {
                    'key': key,
                    'incrementId': increment_id,
                    'orgId': pending['row'].get('org_id'),
                    'resource': pending['row'].get('resource'),
                    'amount': pending['amount'],
                    'requestCount': pending['request_count'],
                    'reason': str(e),
                }
            )
            error(
                f'[TaskMetrics] Usage increment {key} ({increment_id}) refused by the ledger and dropped: '
                f'{pending["amount"]} {pending["row"].get("resource")}, {pending["request_count"]} request(s): {e}'
            )
            return True
        except asyncio.TimeoutError:
            self._failed(key, increment_id, TimeoutError(f'ledger write timed out after {timeout:g} s'))
            return False
        except Exception as e:
            self._failed(key, increment_id, e)
            return False
        self._unconfirmed.pop(increment_id, None)
        self._adopted_outage_ids.discard(increment_id)
        self._retry.pop(increment_id, None)
        return True

    def _failed(self, key: str, increment_id: str, failure: Exception) -> None:
        """
        A write failed: back the next attempt off, and say so once per outage.

        Args:
            key: The row's ledger key.
            increment_id: The increment whose write failed.
            failure: What the write raised.
        """
        # Step 1: this increment's next wait, in flushes: the next one, then twice the last, up to the cap;
        # rotate it to the back so equal-backoff retries take turns instead of head-of-line blocking
        cap = max(1, int(CONST_USAGE_RETRY_MAX_SECONDS // max(CONST_BILLING_REPORT_INTERVAL, 1e-9)))
        prev = self._retry.get(increment_id, {'backoff': 0})['backoff']
        backoff = min(max(1, prev * 2), cap)
        self._retry[increment_id] = {'backoff': backoff, 'skips': backoff - 1}
        if increment_id in self._unconfirmed:
            self._unconfirmed[increment_id] = self._unconfirmed.pop(increment_id)

        # Step 2: one error line for the outage (unbilled usage until it ends: an operator must see it)
        if self._outage is None:
            self._outage = {'since': time.monotonic(), 'failures': 1}
            error(
                f'[TaskMetrics] Usage ledger writes are failing: increment {key} ({increment_id}) not written: '
                f'{failure}. Usage waiting to be written is kept, merged per ledger row, and retried with a '
                'backoff; nothing is dropped. One line follows when the writes recover'
            )
            return
        self._outage['failures'] += 1
        debug(f'[TaskMetrics] Usage ledger still failing (attempt {int(self._outage["failures"])}): {failure}')

    def _recovered(self) -> None:
        """Every failed increment went through: the backoff resets, and an outage that was on is reported over."""
        # An outage adopted from another sink is over only once its open entries are written too
        if self._adopted_outage_ids:
            return
        self._retry.clear()
        if self._outage is None:
            return
        outage, self._outage = self._outage, None
        warning(
            f'[TaskMetrics] Usage ledger writes recovered after {int(outage["failures"])} failed attempt(s) over '
            f'{time.monotonic() - outage["since"]:.0f} s: every failed increment is written'
        )

    def take_refused(self) -> List[Dict[str, Any]]:
        """
        The increments the ledger refused for good since the last call, for the owner's ops line.

        Returns:
            Each as ``{'key', 'incrementId', 'orgId', 'resource', 'amount', 'requestCount', 'reason'}``.
        """
        refused, self._refused = self._refused, []
        return refused

    def adopt(self, other: 'UsageSink') -> int:
        """
        Take every increment another sink still holds (an ended engine's), leaving it empty.

        Its unanswered writes keep their own ids (each may have committed);
        its open entries, never sent, merge into this sink's open entry of
        the same row. Each unanswered write keeps its own backoff, and an
        active outage (start time and failure count) is carried over or
        merged so one outage still pairs one start line with one recovery
        line.

        Args:
            other: The sink handing its increments on.

        Returns:
            How many increments were taken.
        """
        taken = len(other._unconfirmed) + len(other._pending)
        adopted_pending_ids: Set[str] = set()
        self._unconfirmed.update(other._unconfirmed)
        self._retry.update(other._retry)
        for key, pending in other._pending.items():
            mine = self._pending.get(key)
            if mine is None:
                self._pending[key] = pending
                adopted_pending_ids.add(pending['increment_id'])
            else:
                mine['amount'] += pending['amount']
                mine['request_count'] += pending['request_count']
                adopted_pending_ids.add(mine['increment_id'])
        other._unconfirmed, other._pending, other._retry = {}, {}, {}
        other._adopted_outage_ids.clear()
        if taken and other._outage is not None:
            self._adopted_outage_ids.update(adopted_pending_ids)
            if self._outage is None:
                self._outage = dict(other._outage)
            else:
                self._outage['since'] = min(self._outage['since'], other._outage['since'])
                self._outage['failures'] += other._outage['failures']
            other._outage = None
        return taken

    @property
    def waiting(self) -> bool:
        """Whether any increment is still to be written."""
        return bool(self._pending or self._unconfirmed)

    @property
    def pending(self) -> Dict[str, Dict[str, Any]]:
        """The OPEN increments, by ledger key: still taking posts, not yet sent."""
        return self._pending

    @property
    def unconfirmed(self) -> Dict[str, Dict[str, Any]]:
        """The increments sent but not confirmed written, by increment id: retried, at most one per ledger key."""
        return self._unconfirmed


#: The usage ended engines could not write by their end (R308): one sink for
#: the server process, retried on its own every billing report interval with
#: its own backoff until it is all written, so an engine's end drops none.
#: What it holds is bounded by the rows (one open entry each) and by the writes
#: that went unanswered (one per row per engine that ended during an outage)
_CARRIED: Optional[UsageSink] = None
_CARRIER_TASK: Optional[asyncio.Task] = None


def carry_unwritten(sink: UsageSink) -> int:
    """
    Hand what an ended engine's sink could not write to the server process's carrier, which keeps retrying it.

    Must be called on the server's event loop: the carrier's retries run as
    one task there, started when it has something to write.

    Args:
        sink: The ended engine's sink; it is left empty.

    Returns:
        How many increments were handed on.
    """
    global _CARRIED, _CARRIER_TASK
    if _CARRIED is None:
        _CARRIED = UsageSink(post=sink._post)
    taken = _CARRIED.adopt(sink)
    if taken:
        warning(
            f'[TaskMetrics] {taken} usage increment(s) not written by the end of their engine are carried on and retried'
        )
    if _CARRIED.waiting and (_CARRIER_TASK is None or _CARRIER_TASK.done()):
        _CARRIER_TASK = asyncio.get_running_loop().create_task(_drive_carried())
    return taken


async def _drive_carried() -> None:
    """Retry the carrier's increments every billing report interval (its own backoff applies) until all are written."""
    carried = _CARRIED
    while carried is not None and carried.waiting:
        await asyncio.sleep(CONST_BILLING_REPORT_INTERVAL)
        try:
            await carried.flush()
        except Exception as e:  # noqa: BLE001 - the carrier keeps going; flush logs each write's failure itself
            error(f'[TaskMetrics] Error retrying carried usage: {e}')
        # A refusal was logged as it happened; no engine is left to name it on an ops stream
        carried.take_refused()
        # A carrier replaced meanwhile (tests) is driven by its own task
        if carried is not _CARRIED:
            return


# A sampler's reading: (cpu_percent, memory_bytes), and the window's end when it is an average over a past window
SamplerReading = Union[Tuple[float, int], Tuple[float, int, Optional[float]]]


class MetricsSampler(Protocol):
    """CPU and memory of a task that is not a local process (a container)."""

    # The shortest interval the sampler can serve; a docker stats call takes about a second
    min_interval: float

    async def sample(self) -> Optional[SamplerReading]:
        """
        One reading.

        Returns:
            ``(cpu_percent, memory_bytes)`` — CPU percent summed over cores, the
            way psutil reports it — or None when nothing could be read. A reading
            averaged over a past window (a pod's) adds as a third item when that
            window ended, ``time.time()`` seconds or None when unknown: a window
            that ended before readiness is not billed.

        A sampler may also have ``async cpu_seconds() -> Optional[float]``: the
        CPU the container has used in all, a running total, or None when it
        cannot be read now. It bills in place of the percent: its difference
        between two readings is the CPU of that stretch up to the reading's
        moment, which a rate cannot say for the last stretch of a task. Two
        more attributes bound a total the task could alter: ``cpu_limit``, the
        cores its container can use at most, and ``last_window``, the newest
        ``(start, end, CPU seconds)`` measured outside the container, also when
        ``sample`` gave None for want of the memory.
        """
        ...


@dataclass
class BoxMeter:
    """
    The CPU of one box: a custom node's own container, which works for one control of this engine.

    Attributes:
        sampler: The box's CPU and memory, read from outside it.
        usage: Who the control is, as the server knew it when the box began to work for it.
        since: The end of the time read so far (``time.time``).
        began: When the box began to work for the control.
        cpu_ms: Read and not billed yet.
        reading: The task that reads the sampler; None once the box has ended.
        counted: The seconds of the container's own CPU counter read so far; 0 while none was read. A box
            is one caller's from its start to its end, so the whole count is that caller's.
        by_counter: Whether the box is read by that counter, settled by its first reading; never both ways.
        retried: Whether a first count that was empty has been asked for once more before a percentage is taken.
        unread_billed: The time up to the box's own end is billed (``bill_box_unread``); a reading asked
            for before that and answered after it adds nothing.
        cpus: The cores its container may use at most; None when nothing says, and nothing is held to it.
        started: When its container began at the earliest (``time.time``): its counter read zero then.
        read_at: When the newest reading that counted began; ``started`` before the first.
        asked: How many readings asked for at once (``read_box``) are under way. An ended box is kept until
            they are over, so what they read is counted.
        ended: When the box ended (``end_box``); None while it is read. No reading counts time after it.
    """

    sampler: MetricsSampler
    usage: Optional[TraceUsage]
    # The clock is looked up at each call, as everywhere else in this module
    since: float = field(default_factory=lambda: time.time())
    began: float = field(default_factory=lambda: time.time())
    cpu_ms: float = 0.0
    reading: Optional['asyncio.Task[None]'] = None
    counted: float = 0.0
    by_counter: Optional[bool] = None
    retried: bool = False
    unread_billed: bool = False
    cpus: Optional[float] = None
    started: float = field(default_factory=lambda: time.time())
    read_at: float = field(default_factory=lambda: time.time())
    asked: int = 0
    ended: Optional[float] = None


class TaskMetrics:
    """
    Real-time metrics collector for task resource utilization.

    Tracks CPU and memory usage with per-second sampling and provides
    accumulated totals for billing and monitoring. Monitors the main process
    and all its child processes (recursive). Metrics are collected in a
    background asyncio task and updated atomically.

    Attributes:
        pid (Optional[int]): Process ID to monitor (includes all children), or None with a sampler
        sample_interval (float): Seconds between samples (default: 1.0)
        _process (Optional[psutil.Process]): Process handle, or None with a sampler
        _sampler (Optional[MetricsSampler]): The runtime's sampler when there is no local PID
        _monitoring_task (Optional[asyncio.Task]): Background monitoring task
        _stop_monitoring (asyncio.Event): Signal to stop monitoring
        _metrics_lock (asyncio.Lock): Thread-safe metrics access
        _current (Dict): Current snapshot metrics
        _accumulated (Dict): Accumulated totals since start
    """

    def __init__(
        self,
        pid: Optional[int] = None,
        task_status: 'TASK_STATUS' = None,
        task_id: Optional[str] = None,
        client_id: Optional[str] = None,
        user_id: Optional[str] = None,
        team_id: Optional[str] = None,
        org_id: Optional[str] = None,
        app_id: Optional[str] = None,
        pipeline_name: Optional[str] = None,
        source_name: Optional[str] = None,
        sample_interval: Optional[float] = None,
        on_update_callback: Optional[Callable[[], None]] = None,
        attribute: Optional[Callable[[int], Optional['TraceUsage']]] = None,
        usage_sink: Optional['UsageSink'] = None,
        debit_remainder: bool = True,
        sampler: Optional[MetricsSampler] = None,
        ops: Optional[Callable[[str, Dict[str, Any]], Awaitable[None]]] = None,
        attribute_control: Optional[Callable[[str], Optional['TraceUsage']]] = None,
        own_pipes: bool = False,
        own_source: bool = False,
    ):
        """
        Initialize metrics collector for a process tree, or for a runtime's sampler.

        Monitors the specified process and all its child processes (recursive).
        Metrics are aggregated across the entire process tree and written
        directly into the provided task status (updates metrics and tokens in-place).

        Args:
            pid: Root process ID to monitor (includes all children); give this or ``sampler``
            task_status: Reference to TASK_STATUS to update in-place (metrics and tokens fields)
            task_id: Task identifier for billing reports
            client_id: Account/client identifier for billing reports
            user_id: User who owns the task (for per-user billing)
            team_id: Team the task belongs to (for per-team billing)
            org_id: Organisation the task belongs to (for per-org billing)
            app_id: The app a private engine's spec run was started for, or
                None: carried on the owner's debit rows
            sample_interval: Seconds between metric samples (default: from constants.CONST_METRICS_SAMPLE_INTERVAL)
            on_update_callback: Optional callback to invoke when metrics are updated
            debit_remainder: Whether the engine REMAINDER (what the engine
                used beyond what its callers were attributed) is debited to
                the identity above. False on a shared engine, which has no
                single owner to charge (see ``_report_to_billing_system``).
            sampler: CPU and memory from the runtime when the task has no local PID
                     (a container)
            ops: Puts a line on the engine's ops stream (``kind``, body): the
                health line, when a report measured too little of the engine's CPU
            attribute_control: Who a control that has no entry on this engine
                yet is (``_known_control``, when its requests are counted):
                the control's own attribution, or None when it is not known
            own_pipes: The engine takes pipes of its own (a listener's
                bindings, a scan's items), so busy CPU while no request holds a
                pipe is its own work, not a pipe nobody put back: no
                busy-window line (R106)
            own_source: A private engine runs its own source's run (a scan or
                a listener, ``TaskEngine._runs_own_source``): the run is in
                progress from service-up until it ends, so every sample after
                service-up is busy, a request in flight or not. False for every
                engine whose work arrives as requests the server forwards

        Raises:
            psutil.NoSuchProcess: If process does not exist
            ValueError: If neither or both of ``pid`` and ``sampler`` are given
        """
        if (pid is None) == (sampler is None):
            raise ValueError('TaskMetrics needs exactly one of pid and sampler')
        self.pid = pid
        self.task_id = task_id
        self.debit_remainder = debit_remainder
        # Unique per-run identifier for billing idempotency. task_id is a
        # display ID (e.g. "44568e99.dropper_1") that can repeat across runs
        # with the same token. The billing_run_id ensures each run gets its
        # own ledger rows even if the display task_id is reused.
        self.billing_run_id = str(uuid.uuid4())
        self.client_id = client_id
        self.user_id = user_id or ''
        self.team_id = team_id or ''
        self.org_id = org_id or ''
        self.app_id = app_id or ''
        self.pipeline_name = pipeline_name or ''
        self.source_name = source_name or ''
        self.sample_interval = sample_interval if sample_interval is not None else CONST_METRICS_SAMPLE_INTERVAL
        # A sampler that cannot serve the interval sets its own minimum
        if sampler is not None:
            self.sample_interval = max(self.sample_interval, sampler.min_interval)
        self._on_update_callback = on_update_callback
        # Controls whose shown tokens or advisory counts mutated since the last
        # engine status poll (covers post-completion >MET* and CPU-share settlements).
        self._dirty_controls: set[str] = set()

        # Per-trace accumulators: traceId -> the owning control and its
        # usage. Fresh with every engine start, like everything here.
        self.traces: Dict[int, TraceUsage] = {}
        # Who a tree belongs to, asked once per tree when its first bucket
        # arrives: the engine answers from the server's trace owners (a tree
        # nobody claimed is the engine's own work, metered engine-wide only)
        self._attribute = attribute
        # Who a control is, for one none of whose trees has reached a snapshot
        # yet: its admitted requests are counted under it (_known_control)
        self._attribute_control = attribute_control
        self._own_pipes = own_pipes
        self._own_source = own_source
        # Where a closed tree's usage goes (plan 8.2)
        self.usage_sink = usage_sink if usage_sink is not None else UsageSink()
        # Closed buckets whose owner was not known when they arrived (a
        # borrowed tool pipe's tree is claimed only once its response reaches
        # the server): kept until the claim lands, dropped after the grace
        self._orphans: Dict[int, Tuple[Dict[str, Any], float]] = {}
        # The trees whose final figures were taken, and (oldest first) when:
        # a late, older copy of one is ignored for CONST_CLOSED_TREE_SECONDS
        self._closed_trees: set = set()
        self._closed_order: deque = deque()
        # A tree is final only when the SERVER ended its binding (R327,
        # end_tree): the trees it ended, with when (the end, or the last copy
        # of the tree since, epoch seconds), and the trees whose copy the
        # engine marked closed. That mark alone closes nothing: it is reported
        # from inside the engine process, where node code can set it on any
        # tree (R299); it only says no later copy is coming
        self._ending: Dict[int, float] = {}
        self._engine_final: set = set()
        # Each final tree's figures as they were posted, while a late copy of
        # it can still arrive (the closed-tree window): the engine's real last
        # copy of a tree is the last copy it ever sends, so a copy after a
        # final one with more on it shows the copy that made the tree final
        # was not the engine's last (node code can forge one, R327), and what
        # it adds is booked then (_top_up), never dropped
        self._final_usage: Dict[int, TraceUsage] = {}
        # The shown figures of the controls a report pruned (F75): (shown, shown_custom, advisory) by key, the
        # most recent last, taken back when the control's entry is made again (_control). Keyed by the control's
        # key alone because that key is minted once per control, at random (mint_control_id, at its creation in
        # TaskServer), and never made again for another holder
        self._carried_shown: 'OrderedDict[str, Tuple[Dict[str, float], Dict[str, float], Dict[str, int]]]' = (
            OrderedDict()
        )
        # The LLM counts a tree whose pricing failed already showed on its
        # control, with when (R520): its late copy is claimed as a new tree, and
        # shows only what it adds (_finalize_advisory). Forgotten after the
        # closed-tree window, as _final_usage is (OrderedDict so expired entries pop in O(1))
        self._advisory_shown: 'OrderedDict[int, Tuple[float, Dict[str, int]]]' = OrderedDict()
        # What the sink has already posted per resource, so the engine owner's
        # cumulative debit never charges a caller's request a second time
        self._attributed: Dict[str, float] = {}
        # The debit lines an earlier report wrote with a positive amount: a
        # later report brings one to zero by writing a zero replacement
        self._debited: set = set()

        # The engine's own CPU as the node engine's snapshot reports it: its
        # busy CPU (while a pipe was out) and its children's, both running
        # totals in ms, and the highest of each a report has already counted
        # (a total can dip for one read; counting from the highest keeps the
        # dip out). Reported from inside the engine process, so it is a
        # diagnostic only (the health lines); what is billed is the server's
        # own measurement below
        self._engine_block: Dict[str, float] = {}
        self._seen_busy_ms: float = 0.0
        self._seen_children_ms: float = 0.0
        # Whether the engine block has its starting point: the first figures
        # received once the pipeline was up. Until then no health line is
        # judged (startup is never counted)
        self._cpu_started: bool = False

        # The server's own measurement of the engine's CPU (ms): the process
        # tree's CPU in the last sample, not yet accumulated, and since the
        # last report the CPU of the busy samples (a window's billable CPU)
        # and of the idle ones (never billed). A sample is busy when a
        # request the server forwarded to this engine was in flight during
        # it, or, on a private engine running its own source, whenever the
        # pipeline is up
        self._sample_cpu_ms: float = 0.0
        self._busy_cpu_ms: float = 0.0
        self._idle_cpu_ms: float = 0.0
        # The root process's CPU total (user + system, seconds) at the last sample
        self._root_cpu_s: Optional[float] = None
        # Per control: its requests in flight and admitted, from the server's own records
        self._in_flight: Dict[str, InFlightTime] = {}
        # Whether a request was in flight at any point since the last sample
        self._in_flight_seen: bool = False
        # When the last sample was taken (epoch seconds): the final sample at
        # the engine's end covers the interval since (stop_monitoring)
        self._last_sample_time: Optional[float] = None
        # The engine's end measured no CPU since the loop's last sample
        # (_final_sample): its split weighs only what that sample measured
        self._end_unmeasured: bool = False
        # The final sample is taken: the final report settles the run, and no sample adds to it any more
        self._final_taken: bool = False
        #: What each control's requests had measured at the end of the last sample of a pipeline
        #: that reported down (_close_gate): the time after it takes nothing from that.
        self._closing_weights: Dict[str, float] = {}
        # The container's running CPU total: its last reading and when that read began (None: the
        # next one is the baseline), the baseline's own two, and what the readings add up to since the gate opened
        self._odo_prev: Optional[float] = None
        self._odo_at: Optional[float] = None
        self._odo_base: Tuple[float, float] = (0.0, 0.0)
        self._odo_ms: float = 0.0
        # Core-seconds of the CPU limit that the windows below say the container did not use since the
        # baseline: a total the task altered never bills them (_add_total)
        self._unused_s: float = 0.0
        # The same since the last total that counted
        self._unused_new_s: float = 0.0
        # What the windows measured outside the container add up to, and where the last one ended:
        # a total the task altered never bills less (_note_window)
        self._floor_ms: float = 0.0
        self._window_end: float = 0.0
        # What was billed since the gate opened, by either: a total read after a stretch the rate billed adds the rest only
        self._billed_ms: float = 0.0
        # How many times the gate opened: a baseline read for an earlier opening is not this one's
        self._open_gen: int = 0
        # The loop took a busy flag for a tree read still out (a stop's sample must not lose it)
        self._busy_taken_by_loop: bool = False
        # The order psutil reads were taken in, and the last applied
        self._read_seq: int = 0
        self._applied_seq: int = 0
        # What closes the billing gate when the pipeline reports down: one last reading first. And when it
        # reported that, while the reading is out
        self._closing_task: Optional[asyncio.Task] = None
        self._billing_closes_at: Optional[float] = None
        # The reading that takes the baseline when the gate opens (kept so it is not collected)
        self._baseline_task: Optional[asyncio.Task] = None
        # The split timers (ms, the highest seen) of each open tree nobody has
        # claimed yet. With the closed ones waiting in _orphans, they are a
        # request's figures whose payer is not known yet: the tree weighs in
        # the split like a control, its share reserved until the claim lands
        # or the tree is given up
        self._unclaimed: Dict[int, Dict[str, float]] = {}
        # Full open buckets (all timers and counters, highest seen) for open
        # trees that arrived before their claim: dirty-trace snapshots omit
        # unchanged open traces once written, so adopting them once the claim
        # lands recovers every timer/counter without waiting for another copy.
        self._unclaimed_buckets: Dict[int, Dict[str, Any]] = {}
        # On a shared engine, per unclaimed tree: the split timers (thread and
        # child CPU) already weighed in a split, and the share of the split reserved for
        # it (ms), posted to its control when the claim lands. A tree given up
        # (no claim by its grace, or the engine's end) is charged to nobody:
        # it may be another caller's request whose claim was lost (a tool
        # call whose response never reached the server), so no other caller
        # pays for it (_give_up)
        self._weighed: Dict[int, Dict[str, float]] = {}
        self._reserved: Dict[int, float] = {}
        self._reserved_claims: Dict[int, Tuple[ControlUsage, str]] = {}
        # Per tree given up since the last split: the thread and child CPU (ms) it
        # measured that no split weighed. It weighs in the next split only, its
        # share charged to nobody, so the window's other callers never pay it
        self._given_up_weights: Dict[int, float] = {}
        # Highest split timers accounted for on each tree given up, kept for the
        # closed-tree window so a later copy with higher CPU weighs its rise
        # under _given_up_weights (charged to nobody) rather than onto other callers
        self._given_up_timers: Dict[int, Dict[str, float]] = {}
        # Per control on this engine: what its requests measured, the weights
        # of its share of a shared engine's CPU. A control that released the
        # engine is dropped once everything it used is posted; the time it
        # ended is kept while a late claim of one of its trees can still
        # arrive, or a split can still take its work, so an entry made again
        # for it is dropped too
        self._controls: Dict[str, ControlUsage] = {}
        self._ended: Dict[str, float] = {}
        # The controls that had a tree open at the last split
        self._open_controls: set = set()
        # A private engine's CPU, all its owner's: ms so far
        self._owner_cpu_ms: float = 0.0
        # A shared engine's CPU charged to its callers so far, in tokens, each
        # share at the rate it was posted at (the task's tokens show it). A
        # share with no org to charge is charged to nobody and is not in it
        self._shared_cpu_tokens: float = 0.0
        # The tokens posted to the callers for their requests and the usage
        # added for their controls, by status token field and by every other
        # metered name, each as posted (R235). A shared engine's token fields
        # show these: it has no owner to charge the rest. Usage with no org to
        # charge is in neither
        self._posted_fields: Dict[str, float] = {}
        self._posted_custom: Dict[str, float] = {}
        # The GPU token fields as _update_tokens last worked them out, before
        # the status's rounding: the owner's debit lines are built from these
        self._exact_tokens: Dict[str, float] = {}
        # The ops stream, and the health lines the last split found (sent by the report)
        self._ops = ops
        self._health: Optional[Dict[str, float]] = None
        self._unheld: Optional[Dict[str, float]] = None
        # The busy CPU the node engine counted while it held no pipe for a
        # request (a running total in its engine block), as the last report read it
        self._seen_unheld_ms: float = 0.0

        # The boxes of this engine's custom nodes, by id. One that ended stays until its CPU is billed
        self._boxes: Dict[str, BoxMeter] = {}
        # By control key: who it is, and the CPU (ms) its ended boxes read while no rate was usable
        self._boxes_unposted: Dict[str, Tuple[TraceUsage, float]] = {}

        # Process handle, or the runtime's sampler
        self._sampler = sampler
        self._process = psutil.Process(pid) if pid is not None else None

        # CPU core count for normalization
        self._cpu_count = psutil.cpu_count(logical=True) or 1

        # Monitoring control
        self._monitoring_task: Optional[asyncio.Task] = None
        self._stop_monitoring = asyncio.Event()
        # A periodic report's writes (the owner's debit, the usage sink's
        # flush, the ops lines), run beside the sampling loop so a slow ledger
        # never stops sampling; at most one at a time (_monitoring_loop)
        self._report_task: Optional[asyncio.Task] = None

        # Thread-safe metrics access
        self._metrics_lock = asyncio.Lock()

        # Reference to the task status (Pydantic model, updated in-place)
        self._status = task_status

        # Internal billing accumulators (not exposed to user)
        self._duration_seconds: float = 0.0
        self._sample_count: int = 0
        self._cpu_seconds: float = 0.0
        self._memory_mb_seconds: float = 0.0

        # The runtime sampler's raw CPU percent (summed over cores): its
        # sample's CPU is this percent of the interval
        self._cpu_percent_raw: float = 0.0

        # Each child process's running CPU total (seconds) at the previous
        # sample, by pid and start time (a pid the system hands to a new
        # child is a new child), and when that sample was taken (epoch seconds)
        self._child_cpu: Dict[Tuple[int, float], float] = {}
        # One thread reads the process tree at a time (_read_process_tree)
        self._process_read_lock = threading.Lock()
        self._last_child_sample: Optional[float] = None

        # Periodic billing report tracking (from constants)
        self._report_interval_seconds: float = CONST_BILLING_REPORT_INTERVAL
        self._last_report_time: float = time.time()

        # Track values at last report for delta calculation
        self._last_report_cpu_seconds: float = 0.0
        self._last_report_memory_mb_seconds: float = 0.0
        self._last_report_tokens_cpu: float = 0.0
        self._last_report_tokens_memory: float = 0.0
        self._last_report_tokens_gpu: float = 0.0
        self._last_report_tokens_gpu_inference: float = 0.0
        self._last_report_tokens_custom: dict[str, float] = {}

        # Billing gate: when True, billing accumulators and token updates are
        # suppressed until set_service_up(True) is called. Resource metrics
        # (peaks, averages) are still tracked so the dashboard shows live usage.
        self._billing_gated: bool = True
        # When the gate last opened (time.time()), None while it is closed: an
        # interval that the gate opened in is billed only from that moment
        self._billing_opened_at: Optional[float] = None
        # Whether a post-readiness CPU reading has been billed since the gate last opened
        self._billed_since_ready: bool = False

        # Subprocess-reported metrics (absolute snapshots from >MET* protocol)
        self._subprocess_counters: dict[str, float] = {}
        self._subprocess_timers: dict[str, float] = {}

    def set_service_up(self, value: bool) -> None:
        """Signal that the pipeline is ready (or no longer ready) to accept data.

        When the pipeline signals serviceUp, billing accumulation begins: the
        server's CPU samples count from here, so what the engine used before,
        starting up, is never charged. The sample it lands in counts only the
        time after it: its duration and, under a runtime's sampler, its CPU,
        what the container's running total added since then or a percent over
        that time (psutil's CPU is the tree's measured total since the last
        sample, taken whole). Resource metrics (peaks,
        averages) are tracked regardless of this flag. A report after the
        pipeline went down still charges what the engine used while it was up.
        """
        if value and self._closed:
            self._settle_closed()
        self._billing_closes_at = None
        if value:
            # Up again before the last reading of a down report was through: the gate stays open
            self._cancel_closing()
        if value and self._billing_gated:
            debug('[TaskMetrics] Pipeline ready — billing accumulation started')
            self._billing_opened_at = time.time()
            self._billed_since_ready = False
            # What the container used until now is startup's: its total at this moment is the baseline
            self._open_gen += 1
            self._odo_prev = self._odo_at = None
            # What the last run was billed beyond its windows is no debt of this one
            self._odo_ms = self._floor_ms = self._billed_ms = 0.0
            if self._has_odometer():
                try:
                    self._baseline_task = asyncio.ensure_future(self._take_baseline(self._open_gen))
                except RuntimeError:
                    # No event loop here: the first sample of the loop is the baseline
                    pass
        elif not value:
            self._billing_opened_at = None
            self._billed_since_ready = False
        self._billing_gated = not value

    def _settle_closed(self) -> None:
        """
        The pipeline is coming up again: split the CPU it used before it went down among those it ran for then.

        Left to the next report, it would be split among the callers of both
        runs. No CPU was measured after that run's last sample, so the
        in-flight time since then is dropped. A split that fails leaves the CPU
        to the next report, as a report that fails does.
        """
        try:
            self._bill_cpu()
        except Exception as e:  # noqa: BLE001 - the pipeline is up whatever the split did
            error(f'[TaskMetrics] Error splitting the engine CPU: {e}')
        now = time.monotonic()
        for record in self._in_flight.values():
            self._advance(record, now)
            record.window_ms = min(record.window_ms, record.measured_ms)

    def _cancel_closing(self) -> None:
        """Drop a last reading that was to close the gate: the pipeline came back."""
        task, self._closing_task = self._closing_task, None
        if task is not None and not task.done():
            task.cancel()

    def close_billing(self) -> None:
        """
        The pipeline reported down: take one last reading of what the task used, then close the billing gate.

        ``set_service_up(False)`` closes the gate at once, and the CPU used
        since the last sample, the tail of the run, was then never billed. Here
        the gate stays open for one reading (``sample_now``), and closes after
        it, so what the engine used up to its own report is billed and what it
        uses after (shutting down) is not, but for what it used until the
        reading was taken: a fraction of a second as a rule, as at the opening,
        and never more than ``CONST_METRICS_CLOSING_TIMEOUT``. The reading runs
        on a task: the caller is the engine's stdout reader, which waits for no
        runtime. ``stop_monitoring`` waits for it. Needs a running event loop.
        """
        if self._billing_gated or (self._closing_task is not None and not self._closing_task.done()):
            return
        self._billing_closes_at = time.time()
        self._closing_task = asyncio.ensure_future(self._close_billing(self._billing_closes_at))

    async def _close_billing(self, closes_at: float) -> None:
        """
        The reading, then the gate: closed whatever the reading did, unless the pipeline is up again.

        Args:
            closes_at: The down report's time (``_billing_closes_at``).
        """
        try:
            await self.sample_now()
        except asyncio.CancelledError:
            # The pipeline is up again (set_service_up cancelled this): the gate stays open
            raise
        except Exception as e:  # noqa: BLE001 - the tail is lost at worst, and the gate closes
            debug(f'[TaskMetrics] The last reading before the gate closed failed: {e}')
        # When the sample measured nothing: what the requests used since the one before it is no weight
        self._close_after(closes_at, {})

    def _close_gate(self, weights: Dict[str, float]) -> None:
        """
        Nothing after this is billed until the pipeline is up again.

        Args:
            weights: What each control's requests had measured at the end of the last sample (``_control_weights``).
        """
        self._billing_gated = True
        self._billing_opened_at = None
        self._closing_weights = weights

    def _close_after(self, closes_at: Optional[float], weights: Dict[str, float]) -> None:
        """
        Close the gate after a sample that was billed, when it began after the down report.

        Another one queued behind it would bill the shutdown. A gate that is
        closed already keeps the weights it closed with: a spawned engine still
        running at the final sample is read once more, and what its requests
        measured by then is the shutdown's too.

        Args:
            closes_at: The down report's time as the sample began (``_billing_closes_at``), None without one.
            weights: What each control's requests had measured at the sample's end.
        """
        if not self._billing_gated and closes_at is not None and closes_at == self._billing_closes_at:
            self._close_gate(weights)

    def _control_weights(self) -> Dict[str, float]:
        """What each control's requests measured since the last report, up to now: its split weight (ms) by control key."""
        opened = self._open_totals()
        weights: Dict[str, float] = {}
        for key, control in self._controls.items():
            running = opened.get(key, {})
            weights[key] = _cpu_weight(
                {
                    name: control.closed.get(name, 0.0) + running.get(name, 0.0) - control.seen.get(name, 0.0)
                    for name in CONST_SPLIT_TIMERS
                }
            )
        return weights

    @property
    def _closed(self) -> bool:
        """Whether the pipeline reported down and its last sample is over: no CPU is measured from there on."""
        return self._billing_gated and self._billing_closes_at is not None

    async def sample_now(self) -> None:
        """
        Take one billing sample now, covering the time since the last one, and keep the loop going.

        For the moments just before a task's end: the engine's down report
        (``close_billing``), and a stop signal (``TaskEngine.stop_task``), after
        which the task may not be there to read. A sample that bills nothing
        (the gate is closed, no reading, the process gone) leaves everything as
        it was. It waits ``CONST_METRICS_CLOSING_TIMEOUT`` for the runtime at most.
        """
        if self._billing_gated:
            return
        try:
            await asyncio.wait_for(self._sample_now(), CONST_METRICS_CLOSING_TIMEOUT)
        except asyncio.TimeoutError:
            debug('[TaskMetrics] The last reading did not finish in time: the tail is billed as far as seen')

    async def _sample_now(self) -> None:
        """One sample under the metrics lock, as the final sample takes it but without ending the run's sampling."""
        await self._baseline_read()
        async with self._metrics_lock:
            last = self._sample_start()
            if last is None or self._billing_gated or self._final_taken:
                return
            billed_to = await self._sample_since(last, final=False)
            if billed_to is not None:
                self._last_sample_time = billed_to

    async def _baseline_read(self) -> None:
        """Wait for a baseline still being read: it is the opening's, and no sample's total may take its place."""
        baseline = self._baseline_task
        if baseline is not None and not baseline.done():
            await asyncio.wait({baseline})

    def _sample_start(self) -> Optional[float]:
        """
        Where the next sample's interval starts: the last sample, or, for a runtime read by its running total, the gate opening.

        Returns:
            Epoch seconds, or None when no sample has been taken and none can start from the gate.
        """
        if self._last_sample_time is not None:
            return self._last_sample_time
        return self._billing_opened_at if self._has_odometer() else None

    def _has_odometer(self) -> bool:
        """Whether the runtime's sampler can read the container's running CPU total."""
        return self._sampler is not None and callable(getattr(self._sampler, 'cpu_seconds', None))

    async def _read_odometer(self) -> Optional[float]:
        """
        The container's running CPU total, in seconds.

        Returns:
            The reading, or None when the sampler has no total or it could not be read now.
        """
        if not self._has_odometer():
            return None
        try:
            return await self._sampler.cpu_seconds()
        except Exception as e:  # noqa: BLE001 - a reading that fails is a missing one
            debug(f'[TaskMetrics] The container CPU total could not be read: {e}')
            return None

    def _take_container_cpu(
        self, odo: Optional[float], began: float, rate_seconds: Optional[float], ended: Optional[float] = None
    ) -> bool:
        """
        Work out the CPU of one sample of a container with a running total (``_sample_cpu_ms``).

        The total bills: what it adds up to since the gate opened, less what was
        billed. A sample without one is billed by the sampler's percent, and the
        next total adds only what is beyond that, so no CPU is billed twice. A
        percent of a past window (a pod's) may hold CPU a total billed already:
        that sample is billed what the windows add up to beyond what was billed.
        The first total after an opening whose baseline could not be read is the
        baseline, and that sample is billed by the percent too.

        Args:
            odo: The container's CPU total in seconds, None when it could not be read.
            began: When its read began, epoch seconds.
            rate_seconds: The seconds the percent stands for, None when there is no percent for this sample.
            ended: When its read ended; None for now.

        Returns:
            Whether the sample was measured, by either.
        """
        self._sample_cpu_ms = 0.0
        if self._billing_gated:
            return rate_seconds is not None
        if odo is not None and self._billing_opened_at is not None and began < self._billing_opened_at:
            # Read for an earlier opening
            odo = None
        baseline = odo is not None and self._odo_prev is None
        if baseline and self._last_sample_time is not None and began < self._last_sample_time:
            # The time since this read is billed already (a stop's sample, by the percent): not a start to add from
            baseline, odo = False, None
        if baseline:
            self._odo_base = self._odo_prev, self._odo_at = odo, began
            self._unused_s = self._unused_new_s = 0.0
        window = getattr(self._sampler, 'last_window', None)
        # The average of a window that ends after the down report holds the shutdown's CPU; what it adds up to does not
        cut = window is not None and self._billing_closes_at is not None and window[1] > self._billing_closes_at
        if odo is not None and not baseline and self._add_total(odo, began, time.time() if ended is None else ended):
            due_ms = self._unbilled_ms()
        elif cut or (window is not None and rate_seconds is not None and self._odo_prev is not None and not baseline):
            # Nothing beyond it yet: no reading, and the next total has this time
            due_ms = self._unbilled_ms() or None
        elif rate_seconds is None:
            due_ms = None
        else:
            due_ms = self._cpu_percent_raw * rate_seconds * 10.0
        if due_ms is not None:
            self._billed_ms += due_ms
            self._sample_cpu_ms = due_ms
        if baseline:
            self._odo_ms = self._billed_ms
        return due_ms is not None

    def _unbilled_ms(self) -> float:
        """The CPU (ms) measured since the gate opened, by the total or by whole windows outside, not billed yet."""
        return max(0.0, max(self._odo_ms, self._floor_ms) - self._billed_ms)

    def _add_total(self, odo: float, began: float, ended: float) -> bool:
        """
        Add a reading of the running total to the run's: its difference from the last one.

        With a CPU limit from the sampler (a pod's, whose total the task could
        alter), the difference is at most what those cores could do from the
        start of the last read to the end of this one, and all of them
        together at most what they could do since the baseline: the reads' own time, which two
        differences share, counts once. Where a window measured outside covers
        the time, both are at most what that window says (``_unused_s``, and
        ``_unused_new_s`` of the time since the last read), so an altered total
        can add only in the time no window covers yet, and no more than the
        task could by really using its cores then. What is over that stays in
        the total for the next reading; no honest total is over it.
        Never this machine's cores: the container may run on a bigger one.

        Args:
            odo: The container's CPU total in seconds.
            began: When its read began, epoch seconds.
            ended: When its read ended.

        Returns:
            False for a total lower than the last, or, with a CPU limit, read before it: no reading, it arrived
            late or was altered.
        """
        cores = getattr(self._sampler, 'cpu_limit', None)
        if odo < self._odo_prev or (cores and began < self._odo_at):
            return False
        if cores:
            # A window's unused time counts up to the window's end, which may be after the read's
            late_s = max(0.0, self._window_end - ended)
            base, base_at = self._odo_base
            most = min(
                self._odo_prev + (ended - self._odo_at) * cores - max(0.0, self._unused_new_s - late_s * cores),
                base + (ended - base_at) * cores - max(0.0, self._unused_s - late_s * cores),
            )
            odo = min(odo, max(self._odo_prev, most))
        self._odo_ms += (odo - self._odo_prev) * 1000.0
        # The reading itself, not a sum: rounded up, the same total read again would be lower than the last
        self._odo_prev, self._odo_at = odo, began
        self._unused_new_s = 0.0
        return True

    def _note_window(self) -> None:
        """
        Add the window of the sampler's last reading to the CPU known from outside the container.

        Only whole windows inside the time that is billed count, each once, so
        what they add up to is never more than the task used. A window that
        began before the gate opened holds startup's CPU; one that overlaps the
        last (by more than the second the API's timestamps are rounded to) would
        count the overlap twice. Of one that ends after the pipeline's down
        report, what the shutdown could have used by the CPU limit does not
        count: all of it without a limit.

        What the container could have used in the window by its CPU limit and
        did not is kept too, for the time since the baseline that no window
        covered before: the most a total may add (``_add_total``).
        """
        window = getattr(self._sampler, 'last_window', None)
        if window is None or self._billing_opened_at is None:
            return
        start, end, cpu_s = window
        if end <= self._window_end:
            return
        cores = getattr(self._sampler, 'cpu_limit', None)
        if start >= max(self._billing_opened_at, self._window_end - 1.0):
            after_s = 0.0 if self._billing_closes_at is None else max(0.0, end - self._billing_closes_at)
            if after_s:
                self._floor_ms += max(0.0, cpu_s - after_s * cores) * 1000.0 if cores else 0.0
            else:
                self._floor_ms += cpu_s * 1000.0
        if cores and self._odo_prev is not None:
            fresh_s = end - max(start, self._window_end, self._odo_base[1])
            self._unused_s += max(0.0, fresh_s * cores - cpu_s)
            new_s = end - max(start, self._window_end, self._odo_at)
            self._unused_new_s += max(0.0, new_s * cores - cpu_s)
        self._window_end = end

    async def _take_baseline(self, generation: int) -> None:
        """
        When the gate opens: read the total once, so what the task used before is not billed.

        A read that fails is made once more at once: without a baseline, what the task uses until the
        next sample is billed by the percent, which in a pod may not say anything yet.

        Args:
            generation: The opening this baseline is for; one that the gate has closed and opened since is not it.
        """
        began = time.time()
        odo = await self._read_odometer()
        if odo is None:
            began = time.time()
            odo = await self._read_odometer()
        async with self._metrics_lock:
            if odo is not None and generation == self._open_gen and self._odo_prev is None:
                self._odo_base = self._odo_prev, self._odo_at = odo, began
                self._unused_s = self._unused_new_s = 0.0
                self._odo_ms = self._billed_ms

    def _ready_seconds(self, start: float, end: float) -> float:
        """
        The seconds of ``[start, end]`` after the billing gate opened, and before the pipeline reported down.

        Args:
            start: The start of the stretch, as ``time.time()``.
            end: Its end.

        Returns:
            The seconds, never below zero; zero while the gate is closed.
        """
        if self._billing_opened_at is None:
            return 0.0
        if self._billing_closes_at is not None:
            end = min(end, self._billing_closes_at)
        return max(0.0, end - max(start, self._billing_opened_at))

    def _scale_psutil_cpu(self, ready: float, elapsed: float) -> None:
        """Scale the first post-readiness psutil sample's CPU down to the ready portion of ``elapsed``."""
        if self._billed_since_ready:
            return
        if ready <= 0.0:
            self._sample_cpu_ms = 0.0
        elif ready < elapsed and elapsed > 0.0:
            self._sample_cpu_ms *= ready / elapsed

    def _ends_outside_run(self, reading: SamplerReading) -> bool:
        """
        Whether a reading is an average over a window that ended before the billing gate opened or after the down report.

        Args:
            reading: The sampler's reading.

        Returns:
            True only when the reading names its window's end, and it is not within the time that is billed.
        """
        window_end = reading[2] if len(reading) > 2 else None
        if window_end is None:
            return False
        opened_at, closes_at = self._billing_opened_at, self._billing_closes_at
        return (opened_at is not None and window_end < opened_at) or (closes_at is not None and window_end > closes_at)

    def _sample_cpu_memory(self) -> bool:
        """
        Sample current CPU and memory usage for the process tree.

        The main process's CPU is psutil's percentage, which compares against
        the previous call on the same ``Process`` object. A child's CPU is its
        running total (``cpu_times``) less the total it had at the previous
        sample: ``children()`` returns a new ``Process`` object every time, and
        a percentage read from a new object is always 0.0. A child is known by
        its pid and start time, so a new child that took the pid of one that
        exited is never measured against the old one's total. A child seen for
        the first time counts everything it has used if it started after the
        previous sample, and nothing otherwise (that sample is its baseline).
        Memory is summed across the whole tree. Updates the status metrics in
        place.

        What billing accumulates is the tree's CPU since the previous sample
        (``_sample_cpu_ms``): the main process's running total (user +
        system, ``cpu_times``) less the total it had then, plus every child's
        delta as above. The first sample is the main process's baseline. The
        dashboard's percentage includes the children too.

        Returns:
            Whether the main process was read. When it was not (it has exited,
            or access is denied), the sample records nothing: as a missing
            sampler reading, it is not billed, and a later sample that reads
            the process bills the gap.
        """
        return self._apply_process_tree(self._read_process_tree())

    def _read_process_tree(self) -> Optional[ProcessTreeReading]:
        """
        Read the process tree's CPU and memory from the operating system; nothing of this object's state changes.

        This is the slow half of a sample: walking the children takes about
        12 ms on Windows (psutil builds the whole system's parent map). The
        monitoring loop runs it on a worker thread, so the event loop is not
        held for it; ``_apply_process_tree`` then records the reading on the
        loop. One read at a time (``_process_read_lock``): psutil's percentage
        compares against the previous call on the same ``Process`` object.

        Returns:
            The reading, or None when the main process could not be read (it has exited, or access is denied).
        """
        with self._process_read_lock:
            self._read_seq += 1
            seq = self._read_seq
            try:
                # Step 1: the main process: its percentage for the dashboard, its
                # running CPU total for billing
                cpu_percent = self._process.cpu_percent(interval=None)
                memory_mb = self._process.memory_info().rss / (1024 * 1024)  # Resident Set Size
                root_times = self._process.cpu_times()
                root_total = float(root_times.user) + float(root_times.system)

                # Step 2: every child process (recursive): its running CPU total and its memory
                now = time.time()
                children: List[Tuple[Tuple[int, float], float]] = []
                try:
                    for child in self._process.children(recursive=True):
                        try:
                            times = child.cpu_times()
                            # Its own CPU only, never children_user / children_system on top: the
                            # walk is recursive, so a grandchild is measured live by its own deltas,
                            # and adding what its parent reaped would bill it a second time
                            total = float(times.user) + float(times.system)
                            children.append(((child.pid, child.create_time()), total))
                            memory_mb += child.memory_info().rss / (1024 * 1024)
                        except (psutil.NoSuchProcess, psutil.AccessDenied):
                            # Child died or no access - skip it
                            continue
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    # Main process died while getting children
                    pass
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                # Process died or no access
                return None
        return ProcessTreeReading(cpu_percent, memory_mb, root_total, now, children, seq)

    def _apply_process_tree(self, reading: Optional[ProcessTreeReading]) -> bool:
        """
        Record one reading of the process tree: the status figures, and the CPU that billing accumulates.

        Args:
            reading: What ``_read_process_tree`` returned.

        Returns:
            Whether there was a reading (see ``_sample_cpu_memory``).
        """
        if reading is None:
            return False
        if reading.seq and reading.seq < self._applied_seq:
            # Read before a reading that was applied first (a stop's sample while the loop read): its CPU is in that one
            return True
        self._applied_seq = max(self._applied_seq, reading.seq)

        # Step 1: the main process's CPU since the previous sample (the first sample is its baseline)
        root_previous, self._root_cpu_s = self._root_cpu_s, reading.root_cpu_s
        root_cpu_seconds = max(0.0, reading.root_cpu_s - root_previous) if root_previous is not None else 0.0

        # Step 2: every child's CPU as seconds used since the last sample
        now = reading.at
        last = self._last_child_sample
        child_cpu_seconds = 0.0
        seen: Dict[Tuple[int, float], float] = {}
        for identity, total in reading.children:
            previous = self._child_cpu.get(identity)
            if previous is not None:
                child_cpu_seconds += max(0.0, total - previous)
            elif last is not None and identity[1] >= last:
                # Started since the last sample: all it has used is new
                child_cpu_seconds += total
            seen[identity] = total
        self._child_cpu = seen
        self._last_child_sample = now
        child_percent = child_cpu_seconds / (now - last) * 100.0 if last is not None and now > last else 0.0

        # Step 3: normalize to 0-100% by the core count (a raw percent can
        # exceed 100% on a multi-core system)
        tree_percent = reading.cpu_percent + child_percent
        self._status.metrics.cpu_percent = tree_percent / self._cpu_count if self._cpu_count > 0 else tree_percent
        self._status.metrics.cpu_memory_mb = reading.memory_mb

        # Step 4: the tree's CPU since the last sample, in ms, for billing
        # (_accumulate_sample takes it)
        self._sample_cpu_ms += (root_cpu_seconds + child_cpu_seconds) * 1000.0
        return True

    def _apply_sampler_reading(self, reading: Optional[SamplerReading]) -> None:
        """
        Record one reading from the runtime's sampler, as _sample_cpu_memory does for psutil.

        Args:
            reading: ``(cpu_percent, memory_bytes)`` and maybe its window's end, or None to keep the last values.
        """
        if reading is None:
            return
        cpu_percent, memory_bytes = reading[:2]
        self._status.metrics.cpu_percent = cpu_percent / self._cpu_count if self._cpu_count > 0 else cpu_percent
        self._status.metrics.cpu_memory_mb = memory_bytes / (1024 * 1024)
        self._cpu_percent_raw = cpu_percent

    def _track_peaks(self) -> None:
        """Keep the current CPU and memory figures in the peaks: user-facing, whatever the billing gate."""
        self._status.metrics.peak_cpu_percent = max(
            self._status.metrics.peak_cpu_percent, self._status.metrics.cpu_percent
        )
        self._status.metrics.peak_cpu_memory_mb = max(
            self._status.metrics.peak_cpu_memory_mb, self._status.metrics.cpu_memory_mb
        )

    def _take_busy(self) -> bool:
        """
        Whether the sample that ends now was busy, taken at the sample's end.

        Busy: a request the server forwarded to this engine was in flight at
        some point since the last sample (``request_began``), or a private
        engine runs its own source. Taking it starts the next sample's flag
        from the requests in flight now, so a request that begins after this
        moment counts toward the next sample, never toward this one.

        Returns:
            Whether the sample was busy.
        """
        busy = self._in_flight_seen or self._own_source
        self._in_flight_seen = any(record.in_flight > 0 for record in self._in_flight.values())
        return busy

    def _end_sample(self) -> SampleEnd:
        """End a sample now that is accumulated later, after a wait: what comes from here on is the next one's."""
        now = time.monotonic()
        for record in self._in_flight.values():
            self._advance(record, now)
        in_flight = {key: record.window_ms for key, record in self._in_flight.items()}
        return SampleEnd(time.time(), self._take_busy(), in_flight, self._control_weights())

    def _accumulate_sample(
        self,
        interval: float,
        busy: Optional[bool] = None,
        in_flight: Optional[Dict[str, float]] = None,
        *,
        cpu_ready: bool = True,
    ) -> None:
        """
        Accumulate current sample into totals.

        Peaks are always tracked for dashboard visibility. Averages and
        billing accumulators are suppressed until the pipeline signals
        serviceUp (via set_service_up), so users are not charged for
        startup time (model loading, dependency installation).

        The sample's CPU is the server's own measurement: the process tree's
        CPU since the previous sample (``_sample_cpu_memory``), or under a
        runtime's sampler what its running total added
        (``_take_container_cpu``), or its percent over the interval when it
        has no total. It counts toward the
        window's billable CPU only when the sample was busy: a request the
        server forwarded to this engine was in flight at some point during
        it (``request_began``), or a private engine runs its own source
        (``own_source``). An idle sample's CPU is never billed, on any
        engine: an open pipe with nothing in flight is idle.

        Args:
            interval: The seconds to bill: the time since the last sample, from readiness on
            busy: Whether the sample was busy, when the caller took that at the
                sample's end (``_take_busy``) and awaited its reading afterwards:
                a request that began during the read is the next sample's. None
                takes it now, for a caller that awaited nothing since the end.
            in_flight: Each control's in-flight time at the sample's end
                (``SampleEnd``), when the caller awaited something since: the
                split's weights hold none of the wait. None measures it now.
        """
        # Step 1: the sample's CPU and whether it was busy, taken whether or
        # not billing has started, so startup CPU never reaches a later sample
        if self._sampler is not None and not self._has_odometer():
            self._sample_cpu_ms = self._cpu_percent_raw * interval * 10.0
        cpu_ms, self._sample_cpu_ms = max(0.0, self._sample_cpu_ms), 0.0
        if busy is None:
            busy = self._take_busy()
        # The in-flight time so far is time this sample measured the CPU of; none is once the last one is through
        if self._in_flight and not self._closed:
            now = time.monotonic()
            for key, record in self._in_flight.items():
                self._advance(record, now)
                record.measured_ms = (
                    record.window_ms if in_flight is None else min(in_flight.get(key, 0.0), record.window_ms)
                )
        self._end_unmeasured = False

        # Track peaks (user-facing — always, regardless of billing gate)
        self._track_peaks()

        # Billing accumulators and token updates — only after serviceUp
        if self._billing_gated:
            return
        if cpu_ready:
            self._billed_since_ready = True

        # Update billing accumulators (internal): every sample's CPU in the
        # totals, a busy one's in the window's billable CPU
        self._sample_count += 1
        self._duration_seconds += interval
        self._cpu_seconds += cpu_ms / 1000.0
        if busy:
            self._busy_cpu_ms += cpu_ms
        else:
            self._idle_cpu_ms += cpu_ms
        self._memory_mb_seconds += self._status.metrics.cpu_memory_mb * interval

        # No averages are computed here: the status body is summable (ALB
        # seam 3, plan 7.5), so avg_* stay on the frozen contract at 0 and
        # clients derive them from the totals.

        # Update tokens (user-facing billing)
        self._update_tokens()

    def _update_tokens(self) -> None:
        """
        Update cumulative token usage from resource accumulators.

        Rates are loaded from the DB-backed billing rates cache
        (Account.get_billing_rates) so admins can adjust pricing at
        runtime. All time-based metrics use milliseconds; memory
        metrics use GB-seconds.

        Calculates tokens from:
        - The server's own CPU measurement: a private engine's owner's CPU
          (billed, plus the current window's busy CPU not yet billed), or a
          shared engine's callers' shares as posted
        - The snapshot's GPU inference time (ms) and GPU memory (GB-sec) on a
          private engine; what was posted on a shared one
        - The usage posted under a metered name of its own, as posted

        No other figure in the snapshot makes tokens: a timer or counter a
        node reports is recorded (the dashboard reads the snapshot), never
        priced, whatever rate row its name matches. Memory is not charged.
        A shared engine has no owner to charge what its callers were not: its
        GPU and metered token fields are what was posted to them, as posted
        (R235), as its CPU field is their shares.
        """
        from ai.account import account

        rates = account.get_billing_rates()

        # CPU: the owner's server-measured CPU on a private engine, priced at
        # today's rate as its cumulative debit line is, with the window's busy
        # CPU so far; the callers' shares on a shared one, each at the rate it
        # was posted at. Memory is not charged
        if self.debit_remainder:
            cpu_tokens = _tokens(self._owner_cpu_ms + self._busy_cpu_ms, rates.get('cpu_compute', 0.0))
        else:
            cpu_tokens = self._shared_cpu_tokens
        memory_tokens = 0.0

        # GPU inference tokens (subprocess-reported timer in ms)
        gpu_inference_ms = self._subprocess_timers.get('gpu_compute', 0.0)
        gpu_inference_tokens = _tokens(gpu_inference_ms, rates.get('gpu_compute', 0.0))

        # GPU memory tokens — pro-rated by model size during actual inference
        # only (reported by model server or local-mode wrappers as GB-sec
        # in the 'gpu_memory' timer). Value is already in GB-sec (not ms).
        gpu_memory_gb_sec = self._subprocess_timers.get('gpu_memory', 0.0)
        gpu_memory_tokens = _tokens(gpu_memory_gb_sec, rates.get('gpu_memory', 0.0))

        # Every other metered name shows what was posted under it, each
        # amount rounded, on every engine: a snapshot figure is never priced
        custom_tokens = {name: round(tokens, 1) for name, tokens in self._posted_custom.items()}

        # A shared engine's GPU figures above are every holder's work: it
        # shows what was posted to each request's caller, so a figure nobody
        # was charged is never shown as one
        if not self.debit_remainder:
            gpu_inference_tokens = self._posted_fields.get('gpu_inference', 0.0)
            gpu_memory_tokens = self._posted_fields.get('gpu_memory', 0.0)

        # The owner's debit lines take these unrounded (_prepare_report): a
        # rounded figure less the exact amount posted to the callers would
        # round up again and charge the owner for the callers' usage
        self._exact_tokens = {'gpu_memory': gpu_memory_tokens, 'gpu_inference': gpu_inference_tokens}

        # Update status tokens in-place
        self._status.tokens.cpu_utilization = round(cpu_tokens, 1)
        self._status.tokens.cpu_memory = round(memory_tokens, 1)
        self._status.tokens.gpu_memory = round(gpu_memory_tokens, 1)
        self._status.tokens.gpu_inference = round(gpu_inference_tokens, 1)
        self._status.tokens.custom = custom_tokens
        self._status.tokens.total = round(
            self._status.tokens.cpu_utilization
            + self._status.tokens.cpu_memory
            + self._status.tokens.gpu_memory
            + self._status.tokens.gpu_inference
            + sum(custom_tokens.values()),
            1,
        )

    def merge_subprocess_metrics(self, metrics_dict: dict) -> None:
        """
        Ingest a subprocess billing snapshot received via the >MET* protocol.

        The payload is an **absolute snapshot** of the subprocess task metrics
        (accumulated across all pipes).  Each call replaces the previous
        snapshot rather than adding to it — the subprocess owns the running
        totals and the parent consumes them. The engine block's running totals
        are kept at their highest instead, like the request trees' figures;
        they feed the health lines only, never a charge.

        Args:
            metrics_dict: ``{"timers": {name: ms, ...}, "counters": {name: value, ...}, ...}``
        """
        # Only figures the engine can write are taken: one that is not a number, or is above the engine's
        # bound for its kind, is never raised, and leaves the last valid figure of its name in place (a GPU timer
        # that turns invalid never takes back the debit it made, and never makes one the engine did not measure)
        self._subprocess_timers = _keep_last_valid(self._subprocess_timers, metrics_dict.get('timers', {}))
        self._subprocess_counters = _keep_last_valid(
            self._subprocess_counters, metrics_dict.get('counters', {}), CONST_COUNTER_MAX
        )
        engine = _finite_figures(metrics_dict.get('engine'))
        if engine:
            # Snapshots can arrive out of order: an older one never takes the
            # engine's CPU back down, or a report in between would judge the
            # requests' figures (kept at their highest) against CPU the block
            # no longer shows
            for name, value in engine.items():
                self._engine_block[name] = max(value, self._engine_block.get(name, value))
            # The first figures once the pipeline is up are where the health
            # lines start: all it used before was starting up (node globals
            # loading models, installing dependencies, warming pools). The
            # node engine sends them at its first object's begin, before any
            # request has worked (_taskMetricsObjectBegin)
            if not self._billing_gated and not self._cpu_started:
                self._cpu_started = True
                self._seen_busy_ms = max(self._seen_busy_ms, self._engine_block.get('busy_cpu_ms', 0.0))
                self._seen_children_ms = max(self._seen_children_ms, self._engine_block.get('children_cpu_ms', 0.0))
                self._seen_unheld_ms = max(self._seen_unheld_ms, self._engine_block.get('unheld_busy_ms', 0.0))
        traces = metrics_dict.get('traces')
        self._merge_traces(traces if isinstance(traces, dict) else {})
        # After the trees: what they posted is what a shared engine's tokens show
        self._update_tokens()

        # Notify that metrics were updated
        if self._on_update_callback:
            self._on_update_callback()

    def _control(self, usage: TraceUsage) -> ControlUsage:
        """The control a tree belongs to, recorded with the tree's attribution on its first tree."""
        control = self._controls.get(usage.control_key)
        if control is None:
            control = self._controls[usage.control_key] = ControlUsage(
                attribution=usage, ended=usage.control_key in self._ended
            )
            # A control a report pruned after it released this engine shows, when it comes back, the figures it
            # showed before (display only: nothing here is charged), so what it sees never goes down (F75)
            carried = self._carried_shown.pop(usage.control_key, None)
            if carried is not None:
                control.shown, control.shown_custom, control.advisory = carried
        return control

    def release_control(self, control_key: str) -> None:
        """
        A control released this engine: its entry goes once everything it used is posted (``_prune_controls``).

        Args:
            control_key: The control's registry key.
        """
        self._ended[control_key] = time.time()
        control = self._controls.get(control_key)
        if control is not None:
            control.ended = True

    def hold_control(self, control_key: str) -> None:
        """
        A control holds this engine (again): its entry stays.

        Args:
            control_key: The control's registry key.
        """
        self._ended.pop(control_key, None)
        control = self._controls.get(control_key)
        if control is not None:
            control.ended = False

    def _record(self, control_key: str) -> InFlightTime:
        """
        One control's in-flight figures, created on first use.

        Args:
            control_key: The control's registry key.

        Returns:
            The control's figures.
        """
        record = self._in_flight.get(control_key)
        if record is None:
            record = self._in_flight[control_key] = InFlightTime(since=time.monotonic())
        return record

    def open_binding(self, control_key: str, attribution: Optional[TraceUsage] = None) -> None:
        """
        The server admitted a binding of a control on this engine (``TaskEngine.admit_binding``): one request of it.

        From the server's own records, never the engine process's: the
        binding is one request of the control, posted with its CPU share at
        the next report. Admitting a binding makes nothing busy; a request is
        billable CPU only while one of its frames is in flight
        (``request_began``).

        Args:
            control_key: The registry key of the control the binding runs under.
            attribution: Who the control is, as the server knows it now: the
                request is counted under it even when the control is gone by
                the report (a control released and unregistered meanwhile).
        """
        record = self._record(control_key)
        record.requests += 1
        if attribution is not None:
            record.attribution = attribution

    def request_began(self, control_key: str) -> None:
        """
        The server sent one of a control's frames to this engine and awaits the answer (``TaskEngine.request_in_flight``).

        The samples from now until the answer comes back are busy (their CPU
        is billable), and the control's in-flight time runs: the weight
        gate of its measured CPU, the fallback split weight and its
        per-control bound.

        Args:
            control_key: The registry key of the control the frame came through.
        """
        now = time.monotonic()
        record = self._record(control_key)
        self._advance(record, now)
        record.in_flight += 1
        self._in_flight_seen = True

    def request_ended(self, control_key: str) -> None:
        """
        The engine answered a frame ``request_began`` counted (or the send failed).

        Args:
            control_key: The registry key of the control the frame came through.
        """
        record = self._in_flight.get(control_key)
        if record is None or record.in_flight <= 0:
            return
        self._advance(record, time.monotonic())
        record.in_flight -= 1

    def control_in_flight(self, control_key: str) -> int:
        """
        The frames of one control this engine has not answered yet (``request_began`` less ``request_ended``).

        Args:
            control_key: The control's registry key.

        Returns:
            The count; 0 for a control with nothing in flight here.
        """
        record = self._in_flight.get(control_key)
        return max(0, record.in_flight) if record is not None else 0

    def active_control_keys(self) -> set[str]:
        """Registry keys of controls that currently have requests in flight."""
        return {key for key, record in self._in_flight.items() if record.in_flight > 0}

    def drain_dirty_control_keys(self) -> set[str]:
        """Pop and return registry keys whose shown tokens or advisory counts mutated."""
        dirty = set(self._dirty_controls)
        self._dirty_controls.clear()
        return dirty

    @staticmethod
    def _advance(record: InFlightTime, now: float) -> None:
        """
        Bring one control's in-flight figures up to ``now``.

        Wall time with at least one request in flight counts once, however
        many are: two requests of one control in flight for 1 s are 1000 ms.

        Args:
            record: The control's in-flight figures.
            now: ``time.monotonic`` seconds.
        """
        elapsed_ms = max(0.0, now - record.since) * 1000.0
        if record.in_flight > 0:
            record.window_ms += elapsed_ms
            record.in_flight_ms += elapsed_ms
        record.since = now

    def _read_window(self) -> Tuple[Dict[str, float], Dict[str, int]]:
        """
        Each control's in-flight milliseconds and admitted bindings since the last report, read but not yet taken.

        ``_take_window`` takes them once the report's charges are worked out,
        so a report that fails on the way leaves them for the next one. At an
        engine's end that measured no CPU since the loop's last sample, and
        once the last sample of a pipeline that reported down is through, a
        control's in-flight time counts only up to that sample: no CPU in the
        window was measured after it.

        Returns:
            ``(in_flight_ms, requests)`` by control key, each holding only the
            controls with a positive figure.
        """
        now = time.monotonic()
        in_flight_ms: Dict[str, float] = {}
        requests: Dict[str, int] = {}
        for key, record in self._in_flight.items():
            self._advance(record, now)
            unmeasured = self._end_unmeasured or self._closed
            window_ms = min(record.window_ms, record.measured_ms) if unmeasured else record.window_ms
            if window_ms > 0:
                in_flight_ms[key] = window_ms
            if record.requests > 0:
                requests[key] = record.requests
        return in_flight_ms, requests

    def _take_window(self, busy_ms: float, in_flight_ms: Dict[str, float], requests: Dict[str, int]) -> None:
        """
        Take what ``_read_window`` read, and the window's busy CPU, off the running figures.

        Only what was read is taken: anything added since stays for the next report.

        Args:
            busy_ms: The busy CPU the report charges.
            in_flight_ms: The in-flight milliseconds it read.
            requests: The admitted bindings it read.
        """
        self._busy_cpu_ms = max(0.0, self._busy_cpu_ms - busy_ms)
        self._idle_cpu_ms = 0.0
        for key, record in self._in_flight.items():
            record.window_ms = max(0.0, record.window_ms - in_flight_ms.get(key, 0.0))
            record.measured_ms = max(0.0, record.measured_ms - in_flight_ms.get(key, 0.0))
            record.requests = max(0, record.requests - requests.get(key, 0))

    def _window_room(self, control_key: str, in_flight_ms: Dict[str, float]) -> float:
        """
        How much CPU (ms) a control may be charged in one report's window (the per-control bound).

        A control's charge for a window is at most its in-flight wall time in
        that window times the engine's logical CPU count: no control can use
        more of the machine than every core for as long as one of its
        requests was in flight, so a forged split weight shifts at most that
        much onto it from a neighbour, and an idle open pipe adds nothing to
        it. The bound is the window's own, never carried over: time a
        control spent in flight in quiet windows does not let a later burst
        charge it beyond that burst's own window.

        Args:
            control_key: The control's registry key.
            in_flight_ms: Each control's in-flight milliseconds in the window (``_read_window``).

        Returns:
            Milliseconds, never negative; 0 for a control with no request in flight in the window.
        """
        return max(0.0, in_flight_ms.get(control_key, 0.0)) * self._cpu_count

    def _headroom(self, control_key: str, now: Optional[float] = None) -> float:
        """
        How much more CPU (ms) a control may be charged on this engine over its life.

        A tree's reserved share is posted when its claim lands
        (``_settle_claim``), after the window it was reserved in has been
        taken, so it is held to the control's cumulative bound: its
        cumulative in-flight wall time times the engine's logical CPU count,
        less what it has been charged here. A window's own shares are held to
        the window's bound (``_window_room``) and to this one too: a reserved
        share settled since the last split has used part of the control's
        bound over its life, and the window's share may not use it again.

        Args:
            control_key: The control's registry key.
            now: Optional ``time.monotonic()`` reading shared across a batch.

        Returns:
            Milliseconds, never negative; 0 for a control that never had a request in flight here.
        """
        record = self._in_flight.get(control_key)
        if record is None:
            return 0.0
        self._advance(record, time.monotonic() if now is None else now)
        return max(0.0, record.in_flight_ms * self._cpu_count - record.charged_ms)

    def _bounded(
        self,
        shares: Dict[str, float],
        weights: Dict[str, float],
        in_flight_ms: Optional[Dict[str, float]] = None,
        spread: bool = True,
    ) -> Dict[str, float]:
        """
        CPU shares held to the per-control bound, the excess moved to the controls with headroom or charged to nobody.

        Each control keeps what fits its room: for a window's split, the
        window's bound (``_window_room``, given its in-flight time) held to
        what is left of the cumulative one (``_headroom``); for a share
        settled outside a window, the cumulative one alone. With ``spread``,
        what is over goes to the other controls of the same split that still
        have room, in proportion to their weights, via weighted water-filling
        in O(N log N) until it is placed or no control has room left. What no
        control can take is charged to nobody, and so is all of the excess
        without ``spread``.

        Args:
            shares: CPU ms per control key, as the split computed them.
            weights: The controls' weights in that split.
            in_flight_ms: The window's in-flight milliseconds per control, for a window's split; None for a
                share settled outside a window.
            spread: Whether the excess goes to the split's other controls with room: True for a split of the
                window by in-flight time, False for shares of each control's own measured CPU, which never
                carry another control's.

        Returns:
            The bounded CPU ms per control key (the same keys).
        """
        now = time.monotonic()
        if in_flight_ms is not None:
            # The window's bound, and never more than what is left of the bound over the engine's life: a
            # reserved share settled since the last split (_settle_claim) has used part of that already
            room = {key: min(self._window_room(key, in_flight_ms), self._headroom(key, now)) for key in shares}
        else:
            room = {key: self._headroom(key, now) for key in shares}
        bounded: Dict[str, float] = {}
        excess = 0.0
        for key, ms in shares.items():
            take = min(max(0.0, ms), room[key])
            bounded[key] = take
            room[key] -= take
            excess += max(0.0, ms) - take
        if spread and excess > 1e-9:
            # Weighted water-filling in O(N log N): sort open controls by ascending
            # room / weight (using log difference to avoid float overflow across
            # extreme weight spans) and precompute right-to-left suffix weight sums
            # to avoid catastrophic cancellation during redistribution.
            open_items = [
                (key, room[key], w)
                for key in shares
                if room[key] > 1e-9 and (w := weights.get(key, 0.0)) > 0 and math.isfinite(w)
            ]
            if open_items:
                open_items.sort(key=lambda item: math.log(item[1]) - math.log(item[2]))
                m = len(open_items)
                suffix_w = [0.0] * m
                acc = 0.0
                for i in range(m - 1, -1, -1):
                    acc += open_items[i][2]
                    suffix_w[i] = acc
                for i in range(m):
                    if excess <= 1e-9:
                        break
                    total = suffix_w[i]
                    if total <= 0.0:
                        break
                    key, r_i, w_i = open_items[i]
                    if excess * (w_i / total) >= r_i:
                        bounded[key] += r_i
                        excess -= r_i
                    else:
                        for j in range(i, m):
                            k_j, r_j, w_j = open_items[j]
                            bounded[k_j] += min(excess * (w_j / total), r_j)
                        break
        return bounded

    def _prune_controls(self) -> None:
        """
        Forget the controls that released this engine once a report has posted everything they used.

        A long-lived shared engine would otherwise keep one entry per caller
        control it ever served. Called at every report, right after
        ``_bill_cpu`` when the report splits: a control with a tree open at
        the last split (``_open_controls``), a request in flight, or
        in-flight time or requests no split has taken yet (a window that waits
        for a reading), stays. The end of a control is remembered while a
        late claim of one of its trees can still land (an orphaned bucket's
        grace, then the closed-tree window), and while it has work no split
        has taken, so an entry that claim or that split makes again is
        dropped in turn. A pruned control's shown figures (its "so
        far" tokens and its usage not charged) are kept aside, so if it holds
        the engine again it shows them, never less (F75; display only, the
        most recent ``CONST_CARRIED_CONTROLS_MAX`` controls). An entry a
        claim rebuilds after that window is not marked ended, so it stays
        until the engine ends (one small entry; nothing in it is charged
        twice).
        """
        now = time.time()
        window = CONST_ORPHAN_BUCKET_SECONDS + CONST_CLOSED_TREE_SECONDS
        # A control with a request in flight, or in-flight time or requests not split yet, keeps its entry and figures
        busy = {
            key
            for key, record in self._in_flight.items()
            if record.in_flight > 0 or record.window_ms > 0 or record.requests > 0
        } | {key for _control, key in self._reserved_claims.values()}
        # And its end, so an entry the split that takes them makes (_known_control) is ended too
        for key in [key for key, ended in self._ended.items() if now - ended >= window and key not in busy]:
            del self._ended[key]
        for key in [
            key
            for key, control in self._controls.items()
            if control.ended and key not in self._open_controls and key not in busy
        ]:
            pruned = self._controls.pop(key)
            # What it showed, for if it holds the engine again (F75): the most recent ones only
            self._carried_shown[key] = (pruned.shown, pruned.shown_custom, pruned.advisory)
            self._carried_shown.move_to_end(key)
            while len(self._carried_shown) > CONST_CARRIED_CONTROLS_MAX:
                self._carried_shown.popitem(last=False)
        # In-flight figures go once nothing can read them again: no entry, nothing in flight or left to post, and
        # no late claim of one of the control's trees still to land (its end is remembered, _ended): a share
        # reserved for such a tree is held to the control's bound when the claim lands (_settle_claim), so the
        # control's in-flight total stays until then
        for key in [
            key
            for key, record in self._in_flight.items()
            if key not in self._controls
            and key not in self._ended
            and record.in_flight <= 0
            and record.window_ms <= 0
            and record.requests <= 0
        ]:
            del self._in_flight[key]

    @staticmethod
    def _status_tokens(priced: List[Tuple[str, str, float]]) -> Tuple[Dict[str, float], Dict[str, float]]:
        """
        Posted usage as the status token fields it shows in.

        GPU inference and GPU memory show in their own fields, every other
        metered name under ``custom``.

        Args:
            priced: The usage as ``_priced`` converted it for the post.

        Returns:
            ``(fields, custom)``: tokens by status field, and by metered name.
        """
        fields: Dict[str, float] = {}
        custom: Dict[str, float] = {}
        for name, _resource, amount in priced:
            if name == 'gpu_compute':
                fields['gpu_inference'] = fields.get('gpu_inference', 0.0) + amount
            elif name == 'gpu_memory':
                fields['gpu_memory'] = fields.get('gpu_memory', 0.0) + amount
            else:
                custom[name] = custom.get(name, 0.0) + amount
        return fields, custom

    def _show(self, control: ControlUsage, usage: TraceUsage, priced: List[Tuple[str, str, float]]) -> None:
        """
        Add usage just posted under a control to what the control's own status shows (R107), and the task's.

        The amounts are the ones posted (R235). Usage with no org to charge is
        charged to nobody and shows nowhere.

        Args:
            control: The control it was posted under.
            usage: The usage, as posted.
            priced: The same usage as ``_priced`` converted it for the post.
        """
        if not has_payer(usage):
            return
        fields, custom = self._status_tokens(priced)
        for name, tokens in fields.items():
            control.shown[name] = control.shown.get(name, 0.0) + tokens
            self._posted_fields[name] = self._posted_fields.get(name, 0.0) + tokens
        for name, tokens in custom.items():
            control.shown_custom[name] = control.shown_custom.get(name, 0.0) + tokens
            self._posted_custom[name] = self._posted_custom.get(name, 0.0) + tokens
        if fields or custom:
            self._dirty_controls.add(control.attribution.control_key)

    def add_box(
        self,
        box_id: str,
        sampler: Optional[MetricsSampler],
        control_key: str,
        cpus: Optional[float] = None,
        age: float = 0.0,
    ) -> None:
        """
        Bill a box's CPU to the control it works for, from now until ``end_box``.

        A box runs one custom node for one caller, so all of its CPU is that
        caller's: whether a request was in flight decides nothing, and it is
        never split. It is read from outside the box, as a container's is, and
        joins the engine's own CPU: on a shared engine in the control's
        usage, on a private one in the owner's line.

        What is read is held to the cores the box may use (``_read_box_once``):
        the sampler's own ``cpu_limit`` where it has one, else ``cpus``.

        Args:
            box_id: The box's id. One that is metered already stays as it is.
            sampler: The box's sampler (``Launch.metrics()``); None when its runtime has none.
            control_key: The registry key of the control the box works for.
            cpus: The cores a box may use at most, where the sampler does not say; None or 0 when nothing does.
            age: Seconds since the box's container was asked for: its counter began no earlier.
        """
        if box_id in self._boxes:
            return
        if sampler is None:
            warning(f'[TaskMetrics] box {box_id} has no sampler: its CPU is not billed')
            return
        # Asked now: the control may be gone when the box ends
        usage = self._attribute_control(control_key) if self._attribute_control is not None else None
        if usage is None and not self.debit_remainder:
            warning(f'[TaskMetrics] box {box_id} works for the unknown control {control_key}: its CPU is not billed')
        meter = self._boxes[box_id] = BoxMeter(sampler, usage)
        meter.cpus = getattr(sampler, 'cpu_limit', None) or cpus or None
        meter.started = meter.read_at = meter.began - max(0.0, age)
        meter.reading = asyncio.create_task(self._read_box(meter))

    def end_box(self, box_id: str) -> None:
        """
        Stop reading a box that ended or stopped working for its control, and bill what was read.

        The time since its last reading is not counted: ``read_box`` takes one
        more while the container is there. A reading asked for that way and
        still under way keeps the box here until it is over, and what it reads
        is counted then, once. Safe to call twice, and for a box that was never
        added.

        Args:
            box_id: The box's id.
        """
        meter = self._boxes.get(box_id)
        if meter is None or meter.reading is None:
            return
        meter.reading.cancel()
        meter.reading, meter.ended = None, time.time()
        try:
            self._bill_boxes()
        except Exception as e:
            # Kept, and billed by the next report
            debug(f'[TaskMetrics] The CPU of box {box_id} waits for the next report: {e}')

    async def read_box(self, box_id: str, unread_cpus: Optional[float] = None) -> bool:
        """
        Read a box once, now. Called before a box is told to end: its container, and its count, go with it.

        A last reading that does not come would leave the time since the one
        before it unread for good. With ``unread_cpus`` that time is counted as
        ``bill_box_unread`` counts it, also when this call is given up while
        it waits: no more than the box could have used, and never nothing.

        Args:
            box_id: The box's id; one that is not metered is not read.
            unread_cpus: For the last reading of a box: the CPUs it may use. None counts nothing for a reading
                that does not come, and leaves its time to the next.

        Returns:
            Whether the box was read up to now.
        """
        meter = self._boxes.get(box_id)
        if meter is None or meter.reading is None:
            return False
        read = False
        meter.asked += 1
        try:
            read = await self._read_box_once(meter, last=unread_cpus is not None)
        finally:
            if not read and unread_cpus is not None:
                self._count_unread(meter, unread_cpus)
            meter.asked -= 1
            if meter.reading is None and not meter.asked:
                # The box ended while it was read: it was kept for this, and goes with what was read
                try:
                    self._bill_boxes()
                except Exception as e:
                    debug(f'[TaskMetrics] The CPU of box {box_id} waits for the next report: {e}')
        return read

    def bill_box_unread(self, box_id: str, cpus: float) -> None:
        """
        Bill a box that ended by itself for the time since its last reading, as if it had used all the CPU it may.

        Nothing can read a container that is gone, and a node that ends itself just before each reading would
        otherwise run for nothing.

        Args:
            box_id: The box's id; one that is not metered is not billed.
            cpus: The CPUs a box may use.
        """
        meter = self._boxes.get(box_id)
        if meter is not None and meter.reading is not None:
            self._count_unread(meter, cpus)

    @staticmethod
    def _count_unread(meter: BoxMeter, cpus: float) -> None:
        """
        Count the time since a box's last reading as if it had used all of ``cpus``; no reading adds after it.

        Args:
            meter: The box's meter.
            cpus: The CPUs a box may use.
        """
        now = TaskMetrics._box_now(meter)
        meter.cpu_ms += max(0.0, now - meter.since) * max(0.0, cpus) * 1000.0
        meter.since = max(meter.since, now)
        # A reading still under way covers the same time: it adds nothing when it is answered
        meter.unread_billed = True

    @staticmethod
    def _box_now(meter: BoxMeter) -> float:
        """Up to when a reading of a box answered now counts: now, or the box's end when it has ended."""
        now = time.time()
        return now if meter.ended is None else min(now, meter.ended)

    async def _read_box(self, meter: BoxMeter) -> None:
        """
        Read a box's sampler until ``end_box`` cancels this.

        Args:
            meter: The box's meter.
        """
        # Its own counter may be read sooner than an average is made anew
        often = getattr(meter.sampler, 'count_interval', None) or meter.sampler.min_interval
        interval = max(self.sample_interval, often)
        while True:
            await asyncio.sleep(interval)
            await self._read_box_once(meter)

    async def _read_box_once(self, meter: BoxMeter, last: bool = False) -> bool:
        """
        One reading of a box.

        The container's own count of the CPU it has used, where its sampler
        reads one: what was added since the last reading is what is billed,
        whatever the time between the two. Else as for an engine in a
        container: a percentage is taken for the whole time since the last
        one, a missing one leaves its time to the next, and one averaged over
        a window that ended before the box was the control's bills nothing.

        Neither adds more than the box's cores could do (``BoxMeter.cpus``), as
        an engine's total does not (``_add_total``): a count at most what they
        could do from the start of the last reading to the end of this one,
        and all the counts together at most what they could do since the
        container began. What a count has over that stays in it for the next
        reading; no real count is over it. A percentage is at most all of
        the cores.

        A first count that is empty is asked for once more at the next
        reading before the box is read by percentage for good: a counter
        that was only late is not given up for the box's whole life.

        Args:
            meter: The box's meter.
            last: Whether no reading follows this one: an empty first count is then not waited for.

        Returns:
            Whether the time up to now is read, or counted already (``unread_billed``): False for a reading that
            did not come, whose time waits for the next.
        """
        count = getattr(meter.sampler, 'cpu_seconds', None)
        try:
            if count is not None and meter.by_counter is not False:
                asked = time.time()
                counted = await count()
                if counted is not None and not meter.unread_billed:
                    now = self._box_now(meter)
                    if meter.cpus:
                        most = min(
                            meter.counted + (now - meter.read_at) * meter.cpus, (now - meter.started) * meter.cpus
                        )
                        counted = min(counted, max(meter.counted, most))
                    meter.by_counter = True
                    meter.cpu_ms += max(0.0, counted - meter.counted) * 1000.0
                    meter.counted, meter.since = max(meter.counted, counted), max(meter.since, now)
                    # Two readings may overlap: one asked for first and answered last sets nothing back
                    meter.read_at = max(meter.read_at, asked)
                if meter.by_counter:
                    return counted is not None or meter.unread_billed
                if counted is None and not last and not meter.retried and not meter.unread_billed:
                    # Its time waits for the next reading, which counts it whichever way it reads
                    meter.retried = True
                    return False
            reading = await meter.sampler.sample()
        except Exception as e:
            debug(f'[TaskMetrics] A box could not be read: {e}')
            return False
        if meter.unread_billed:
            return True
        if reading is None or (len(reading) > 2 and reading[2] is not None and reading[2] <= meter.began):
            return False
        now = self._box_now(meter)
        # Percent of one core over these seconds, in milliseconds of CPU
        meter.by_counter = False
        percent = max(0.0, reading[0])
        if meter.cpus:
            percent = min(percent, meter.cpus * 100.0)
        meter.cpu_ms += percent * max(0.0, now - meter.since) * 10.0
        meter.since = max(meter.since, now)
        return True

    def _bill_boxes(self) -> None:
        """
        Count what was read of each box since the last time, once, and forget the boxes that ended and are read no more.

        A shared engine posts it to the box's control beside that control's
        share of the engine's CPU, and outside the bound on that share: it is
        not the engine's CPU. A private engine adds it to its owner's. With no
        usable rate nothing is taken, and the next report charges it: what an
        ended box leaves is kept by its control (``_boxes_unposted``), not
        with the box, so no box that has ended stays here.
        """
        from ai.account import account

        unposted = self._boxes_unposted
        rate = _usable_rate(account.get_billing_rates().get('cpu_compute')) if self._boxes or unposted else None
        if rate is not None:
            for control_key, (usage, ms) in list(unposted.items()):
                del unposted[control_key]
                self._post_cpu_share(self._control(usage), ms, rate, of_engine=False)
        for box_id, meter in list(self._boxes.items()):
            ended = meter.reading is None and not meter.asked
            if meter.cpu_ms > 0 and self.debit_remainder:
                self._owner_cpu_ms += meter.cpu_ms
            elif meter.cpu_ms > 0 and meter.usage is not None:
                if rate is not None:
                    self._post_cpu_share(self._control(meter.usage), meter.cpu_ms, rate, of_engine=False)
                elif not ended:
                    continue
                else:
                    kept = unposted.get(meter.usage.control_key)
                    unposted[meter.usage.control_key] = (meter.usage, meter.cpu_ms + (kept[1] if kept else 0.0))
            meter.cpu_ms = 0.0
            if ended:
                del self._boxes[box_id]

    def _post_cpu_share(
        self, control: ControlUsage, ms: float, rate: float, requests: int = 0, of_engine: bool = True
    ) -> None:
        """
        Post a control's share of a shared engine's CPU, and count it where the task and the control show it.

        A share the usage sink drops for want of an org is charged to nobody,
        so neither the task's tokens nor the control's status count it (R107).
        The share counts in the control's cumulative charge either way, which
        bounds a share settled outside a window (``_headroom``).

        Args:
            control: The control charged.
            ms: Its share, in ms.
            rate: The ``cpu_compute`` rate, tokens per ms.
            requests: The bindings the server admitted for the control since
                the last report, counted with the share.
            of_engine: Whether the CPU is the engine's; a box's is not, and leaves that bound as it is.
        """
        tokens = _tokens(ms, rate)
        self.usage_sink.post(control.attribution, {'tokens': tokens}, requests=requests)
        record = self._in_flight.get(control.attribution.control_key)
        if record is not None and of_engine:
            record.charged_ms += ms
        if has_payer(control.attribution):
            self._shared_cpu_tokens += tokens
            control.shown['cpu_utilization'] = control.shown.get('cpu_utilization', 0.0) + tokens
            if tokens:
                self._dirty_controls.add(control.attribution.control_key)

    def _post_requests(self, control_key: str, requests: int) -> None:
        """
        Post a control's requests with no CPU share: a row with amount 0, so each request is counted.

        Args:
            control_key: The control's registry key.
            requests: The bindings the server admitted for it since the last report.
        """
        control = self._known_control(control_key)
        if control is None:
            # Not silent: a count lost here is missing from the earnings' request counts (no money moves)
            warning(
                f'[TaskMetrics] {requests} request(s) of control {control_key} not counted: '
                'the control is not known and its admission named nobody'
            )
            return
        self.usage_sink.post(control.attribution, {'tokens': 0.0}, requests=requests)

    def _known_control(self, control_key: str) -> Optional[ControlUsage]:
        """
        A control's entry, made from its own attribution when it has none yet.

        A control whose binding opened before any of its trees reached a
        snapshot has no entry; the server knows who it is all the same: from
        the registry (``attribute_control``) while the control is there, or
        from what the server knew when it admitted the control's binding
        (``open_binding``), so a control released and unregistered before the
        report still has its requests counted.

        Args:
            control_key: The control's registry key.

        Returns:
            The entry, or None when nobody can say who the control is.
        """
        control = self._controls.get(control_key)
        if control is not None:
            return control
        usage = self._attribute_control(control_key) if self._attribute_control is not None else None
        if usage is None:
            record = self._in_flight.get(control_key)
            usage = record.attribution if record is not None else None
        return self._control(usage) if usage is not None else None

    def control_tokens(self, control_key: str) -> Optional[Dict[str, Any]]:
        """
        What one control was charged on this engine so far, in the status's token shape (R107).

        A shared engine's status shows each holder its own share: its
        requests' usage and its share of the engine's CPU, as posted to its
        usage rows (each at the rate it was posted at), never another
        holder's and never the engine's sum.

        Args:
            control_key: The control's registry key.

        Returns:
            A ``TASK_TOKENS`` body, or None when the control has nothing here.
        """
        control = self._controls.get(control_key)
        if control is None:
            return None
        body: Dict[str, Any] = {name: round(control.shown.get(name, 0.0), 1) for name in CONST_STATUS_TOKEN_FIELDS}
        body['cpu_memory'] = 0.0
        body['custom'] = {name: round(tokens, 1) for name, tokens in control.shown_custom.items()}
        body['total'] = round(
            sum(body[name] for name in CONST_STATUS_TOKEN_FIELDS) + sum(body['custom'].values()),
            1,
        )
        return body

    def _add_advisory(self, control: ControlUsage, counts: Dict[str, int]) -> None:
        """
        Add a tree's LLM token counts to what its control shows as usage not charged (R520).

        Only names under ``CONST_ADVISORY_PREFIXES``, and only positive
        counts: the figures only grow. A control holds at most
        ``CONST_LLM_MODEL_NAMES_MAX`` per-model names; past that a model counts
        under its provider's overflow (``ai.llm_usage``). Nothing here is
        priced or posted.

        Args:
            control: The tree's control.
            counts: Counts by counter name.
        """
        advisory_counts = TaskMetrics._advisory_counts(counts)
        if not advisory_counts:
            return
        advisory = control.advisory
        counts_state: Optional[List[int]] = None
        for name, count in advisory_counts.items():
            # Count existing per-model and per-provider overflow names at most once per batch
            if name not in advisory:
                if counts_state is None:
                    m_cnt, o_cnt = count_llm_names(advisory)
                    counts_state = [m_cnt, o_cnt]
                booked = llm_model_name_within(advisory, name, held=counts_state[0], overflow_held=counts_state[1])
                if booked not in advisory:
                    if is_llm_model_name(booked):
                        counts_state[0] += 1
                    elif is_llm_overflow_name(booked):
                        counts_state[1] += 1
            else:
                booked = llm_model_name_within(advisory, name)
            advisory[booked] = advisory.get(booked, 0) + count
        self._dirty_controls.add(control.attribution.control_key)

    @staticmethod
    def _advisory_counts(counters: Dict[str, Any]) -> Dict[str, int]:
        """
        The LLM token counts among a tree's counters: names under ``CONST_ADVISORY_PREFIXES``, positive whole counts.

        A figure that is not a finite number is skipped, never raised: these
        counts are shown, and must never stop what is billed.

        Args:
            counters: A tree's counters.

        Returns:
            Counts by name.
        """
        # Only a JSON number is a count (R530): text, numeric text included, is skipped.
        # Only 3-part llm.<kind>:<provider>:<model> names are advisory LLM counts so
        # arbitrary non-3-part llm.* keys cannot bypass CONST_LLM_MODEL_NAMES_MAX.
        return {
            name: int(number)
            for name, number in _finite_figures(counters, CONST_COUNTER_MAX).items()
            if name.startswith(CONST_ADVISORY_PREFIXES) and is_llm_usage_name(name) and number >= 1
        }

    def control_advisory(self, control_key: str) -> Optional[Dict[str, int]]:
        """
        The counts measured for one control on this engine so far, by counter name (R520).

        The LLM tokens its requests' trees reported, per provider and model
        (``ControlUsage.advisory``): shown, never charged. Each holder sees its
        own control's counts only, the engine's owner included, so nothing
        crosses an org.

        Args:
            control_key: The control's registry key.

        Returns:
            A copy of the counts, or None when the control has no entry here.
        """
        control = self._controls.get(control_key)
        return dict(control.advisory) if control is not None else None

    def all_control_advisory(self) -> Dict[str, Dict[str, int]]:
        """
        The counts of every control still on this engine, as ``control_advisory`` shows each.

        Read with ``all_control_tokens`` once the final report is through, so a
        control's status keeps its counts after the metrics are gone.

        Returns:
            ``{control_key: {counter name: count}}``.
        """
        return {key: dict(control.advisory) for key, control in self._controls.items()}

    def all_control_tokens(self) -> Dict[str, Dict[str, Any]]:
        """
        What every control still on this engine was charged here, as ``control_tokens`` shows each.

        Read once the final report is through, so a control's status keeps
        showing its share after the metrics are gone (R234).

        Returns:
            ``{control_key: TASK_TOKENS body}``.
        """
        return {key: self.control_tokens(key) for key in self._controls}

    def _open_totals(self) -> Dict[str, Dict[str, float]]:
        """
        The split timers of the open trees, summed per control in one pass over the trees.

        Returns:
            ``{control_key: {timer: ms}}`` for each control with an open tree.
        """
        totals: Dict[str, Dict[str, float]] = {}
        for usage in self.traces.values():
            sums = totals.setdefault(usage.control_key, {})
            for name in CONST_SPLIT_TIMERS:
                sums[name] = sums.get(name, 0.0) + float(usage.timers.get(name, 0.0))
        return totals

    def _engine_cpu_since_report(self) -> Optional[Tuple[float, float]]:
        """
        The CPU the engine block says the engine used since the last report: its busy CPU and its children's, in ms.

        A diagnostic only (the health lines): the block is reported from
        inside the engine process.

        Returns:
            ``(busy_ms, children_ms)``, or None when the node engine reports no
            busy CPU (an engine that predates the counter): no health line is
            judged then.
        """
        block = self._engine_block
        if 'busy_cpu_ms' not in block:
            return None
        busy = float(block.get('busy_cpu_ms', 0.0))
        children = float(block.get('children_cpu_ms', 0.0))
        used = (max(0.0, busy - self._seen_busy_ms), max(0.0, children - self._seen_children_ms))
        self._seen_busy_ms = max(self._seen_busy_ms, busy)
        self._seen_children_ms = max(self._seen_children_ms, children)
        return used

    def _unheld_since_report(self) -> float:
        """
        The busy CPU the node engine counted since the last report while it held no pipe for a request, in ms.

        Returns:
            Milliseconds; 0 when the node engine does not report the figure.
        """
        unheld = float(self._engine_block.get('unheld_busy_ms', 0.0))
        since = max(0.0, unheld - self._seen_unheld_ms)
        self._seen_unheld_ms = max(self._seen_unheld_ms, unheld)
        return since

    def _bill_cpu(self) -> None:
        """
        Charge the engine's CPU since the last report: all to the owner of a private engine, by measure on a shared one.

        What is charged is at most ``S``, the server's own measurement of the
        window: the engine's process-tree CPU in the samples that were busy
        (``_accumulate_sample``: a request the server forwarded to the engine
        was in flight, or a private engine runs its own source, a scan or a
        listener), from service-up on. Idle samples are never charged, an
        open pipe with nothing in flight included, and neither is the engine
        block, which is reported from inside the engine process and feeds the
        health lines only. A pod's running total is printed by a process
        inside the pod, which the task's code can alter: it bills no less than
        the metrics API measured outside (``_note_window``), and no more than
        that plus what the container's CPU limit allows in the time no
        measurement covers (``_add_total``).

        A private engine's owner pays all of ``S``. On a shared engine each
        control pays the CPU its own requests measured in the window: the
        thread CPU plus the CPU of the programs the request started
        (``cpu_thread`` + ``cpu_child``, ``_cpu_weight``: ``S`` is the whole
        process tree, so a request pays for its own children, never its
        neighbours), counted only for a control that had a request in flight
        in the window (a figure of a control with none is dropped: deltas are
        taken once, so it never weighs later either). With ``t`` a control's
        measured CPU and ``T`` the window's total (the controls', the trees
        nobody has claimed yet, and the trees given up since the last
        split), the control pays ``t * min(1, S / T)``: its own ``t`` when
        ``T <= S``, scaled down when ``T > S``, never up. What no request
        measured (``S - T`` when ``T < S``) is charged to nobody.

        A window in which no request measured any CPU is paid by the controls
        that had a request in flight in it, all of ``S`` split by their
        in-flight milliseconds in the window from the server's own records
        (``request_began``); a window with no request in flight is charged to
        nobody. A control with no weight in the window pays nothing.

        Each control's charge for the window is bounded by its in-flight wall
        time in that window times the engine's logical CPU count
        (``_bounded``, ``_window_room``). What is over a share of the
        control's own measured CPU is charged to nobody; what is over a share
        of the in-flight split goes to the window's other controls with room,
        by in-flight time, else to nobody. The window's charges never total
        more than ``S``. A tree nobody has claimed yet weighs in like a
        control, its share reserved until its claim lands (``_settle_claim``);
        a tree given up is charged to nobody (``_give_up``), never to another
        caller.

        At an engine's end that measured no CPU after the loop's last sample
        (a missing reading), ``S`` ends at that sample, and so does each
        control's in-flight time (``_read_window``): a request that ran only
        after it pays none of ``S``. A control's measured CPU then weighs in
        the share of its in-flight time in the window that the sample
        measured: the engine's snapshots do not say when in the window it
        was used.

        The bindings the server admitted for each control in the window are
        its requests, posted with its CPU share (``requests=n``), or alone
        with no tokens when it has no share (every control of a private
        engine). The health lines are noted for the report to send.

        The window (its busy CPU, in-flight time and admitted bindings) and
        what each control's requests measured in it are read first and taken
        only once its charges are worked out (``_take_window``, with each
        control's ``seen``): a failure on the way leaves all of it for the
        next report, split as it would have been, never lost.

        Residuals: on Windows, a child process that starts and exits between
        two samples is not measured, and on Linux a direct child reaped
        between two samples is not either (both under-charge); a request's
        thread CPU weighs as of the engine's last snapshot (sent at each
        object's end and every ``CONST_ENGINE_SNAPSHOT_INTERVAL`` seconds while
        a request is open), so at a window's edges a share trails the work by
        up to that, and where the engine cannot read a thread's CPU from
        another thread (it warns once) a running step weighs at its end only;
        and a node's in-process figures can raise its own caller's charge,
        within ``S`` and the per-control bound, and lower its neighbours' when
        they push ``T`` over ``S``.
        """
        from ai.account import account

        # A rate that is no positive finite number is no price (_usable_rate):
        # no share is posted at it, and the posting below never raises after
        # the window is taken, which would lose the window's charges and counts
        rate = _usable_rate(account.get_billing_rates().get('cpu_compute'))

        # Step 1: what each control measured since the last report: its closed
        # trees' final figures plus its open trees' running ones (a control
        # with a tree open is never dropped, _prune_controls). What each has
        # seen is committed with the window (commit_window), so a failure on
        # the way leaves the deltas for the next report as it leaves the window
        opened = self._open_totals()
        self._open_controls = set(opened)
        deltas: Dict[str, Dict[str, float]] = {}
        control_seen: Dict[str, Dict[str, float]] = {}
        for key, control in self._controls.items():
            running = opened.get(key, {})
            now = {name: control.closed.get(name, 0.0) + running.get(name, 0.0) for name in CONST_SPLIT_TIMERS}
            deltas[key] = {name: now[name] - control.seen.get(name, 0.0) for name in CONST_SPLIT_TIMERS}
            control_seen[key] = now

        def commit_window() -> None:
            # The window and what each control has seen of it, taken together; the
            # weights of the trees given up since the last split are this window's alone
            self._take_window(busy_ms, in_flight_ms, requests)
            for key, now in control_seen.items():
                self._controls[key].seen = now
            self._given_up_weights.clear()
            self._closing_weights = {}

        # Step 2: the window's billable CPU (the busy samples'), and the
        # controls' in-flight time and admitted bindings in it, all from the
        # server's own records: read now, taken below once the charges are
        # worked out
        busy_ms = self._busy_cpu_ms
        in_flight_ms, requests = self._read_window()
        # A control the server admitted a binding for, or forwarded a frame
        # of, is known by its own attribution, though none of its trees has
        # reached a snapshot yet
        for key in {*in_flight_ms, *requests}:
            if key not in deltas and self._known_control(key) is not None:
                deltas[key] = {name: 0.0 for name in CONST_SPLIT_TIMERS}

        # Step 3: the health lines, diagnostics only, from the engine block
        self._note_health(deltas)

        # Step 4: one payer (an isolated run, a listener, a scan) takes all of the
        # window's billable CPU; its requests are counted with no tokens
        if self.debit_remainder:
            commit_window()
            self._owner_cpu_ms += busy_ms
            for key, count in requests.items():
                self._post_requests(key, count)
            return

        # Step 5: a shared engine: each control pays what its own requests
        # measured, thread and child, scaled down when the window's weights
        # (the controls', the unclaimed trees' and the given-up trees')
        # together exceed S, never up: what no request measured is charged to
        # nobody. A tree nobody has claimed yet weighs in by what it measured
        # since it was last weighed: its share is reserved, posted to its
        # control when the claim lands (_settle_claim), or charged to nobody
        # when the tree is given up (_give_up)
        trees = self._unclaimed_trees()
        tree_weights: Dict[int, float] = {}
        tree_weighed: Dict[int, Dict[str, float]] = {}
        for trace_id, timers in trees.items():
            # Per split timer, so the claim counts each as seen under its own
            # name (_settle_claim); a figure never weighs below what it has
            seen = self._weighed.get(trace_id, {})
            now = {name: max(seen.get(name, 0.0), timers.get(name, 0.0)) for name in CONST_SPLIT_TIMERS}
            tree_weights[trace_id] = _cpu_weight({name: now[name] - seen.get(name, 0.0) for name in CONST_SPLIT_TIMERS})
            tree_weighed[trace_id] = now
        # A tree given up since the last split weighs by what it measured that
        # no split weighed, and its share is charged to nobody: left out, its
        # part of the window would be the other callers'
        given_up = sum(self._given_up_weights.values())
        # A control's measured CPU weighs only in a window it had a request in
        # flight in: a figure a node posts for a control with nothing in
        # flight moves no charge onto it. It weighs in the share of that time
        # a sample measured: all of it, but at an engine's end with no sample,
        # and after the last one of a pipeline that reported down. There it
        # weighs no less than it did at that sample, and more when a later
        # snapshot says so: snapshots trail the work, so what one adds may be
        # from before that sample
        measured_share = {key: min(1.0, ms / self._in_flight[key].window_ms) for key, ms in in_flight_ms.items()}
        weights = {
            key: max(_cpu_weight(delta) * measured_share[key], self._closing_weights.get(key, 0.0))
            if in_flight_ms.get(key, 0.0) > 0
            else 0.0
            for key, delta in deltas.items()
        }
        measured = sum(weights.values()) + sum(tree_weights.values()) + given_up > 0
        if not measured:
            # No request measured any CPU: the server's in-flight time
            # names the payers, and they pay all of S by it. A tree's request
            # is its control's, so the trees weigh nothing here
            weights = {key: in_flight_ms.get(key, 0.0) for key in deltas}
            tree_weights = {trace_id: 0.0 for trace_id in tree_weights}
        total_weight = sum(weights.values()) + sum(tree_weights.values()) + given_up
        # The ms charged per ms of weight: each one's own measured CPU, scaled
        # down only, or S over the window's in-flight time
        if total_weight <= 0:
            scale = 0.0
        elif measured:
            scale = min(1.0, busy_ms / total_weight)
        else:
            scale = busy_ms / total_weight
        shares = {key: weight * scale for key, weight in weights.items() if weight > 0 and total_weight > 0}
        # Each control's share held to this window's bound: its in-flight time
        # in the window times the cores. What is over a measured share is
        # charged to nobody (it is no other control's measured CPU); over an
        # in-flight share, it goes to the window's other controls with room
        shares = self._bounded(shares, weights, in_flight_ms, spread=not measured)

        # Step 6: the charges are worked out: the window is taken, then posted
        commit_window()
        for trace_id, weighed in tree_weighed.items():
            self._weighed[trace_id] = weighed
        for key in deltas:
            ms = shares.get(key, 0.0)
            count = requests.get(key, 0)
            if ms > 0 and rate is not None:
                self._post_cpu_share(self._controls[key], ms, rate, requests=count)
            elif count > 0:
                self._post_requests(key, count)
        # A control's requests with no entry and no attribution: not silent
        for key, count in requests.items():
            if key not in deltas:
                self._post_requests(key, count)
        # What each tree holds from this window: its reserved share, posted to
        # its claimer when the claim lands, charged to nobody if it never does
        for trace_id, weight in tree_weights.items():
            held = weight * scale if weight > 0 else 0.0
            if held > 0:
                self._reserved[trace_id] = self._reserved.get(trace_id, 0.0) + held

    def _note_health(self, deltas: Dict[str, Dict[str, float]]) -> None:
        """
        Note the health lines of the window for the report to send, from the engine block.

        Diagnostics only, never a charge: the engine block is reported from
        inside the engine process. Nothing is judged before the block's
        starting point (the first figures once the pipeline was up), nor by
        a node engine that reports no block.

        Args:
            deltas: What each control's requests measured in the window
                (``cpu_thread``, ``cpu_child``).
        """
        engine = self._engine_cpu_since_report()
        if engine is None:
            return
        unheld = self._unheld_since_report()
        if not self._cpu_started:
            return
        busy, children = engine
        used = busy + children

        # The busy window (R106): busy CPU the engine counted while it held no
        # pipe for a request. On an engine whose every pipe is a request's,
        # that is a pipe nobody put back keeping the window open, its idle CPU
        # counted as busy. A listener's or a scan's engine takes pipes of its
        # own, and is not judged
        if not self._own_pipes and unheld > CONST_HEALTH_MIN_UNHELD_MS:
            self._unheld = {'unheldBusyMs': round(unheld, 1), 'engineCpuMs': round(used, 1)}

        # How much of it the requests measured (their threads and children),
        # on any engine: a shape that measures little does most of its work
        # where no thread frame or child link reaches
        direct = sum(max(0.0, delta['cpu_child']) for delta in deltas.values())
        measured = direct + sum(max(0.0, delta['cpu_thread']) for delta in deltas.values())
        if used > CONST_HEALTH_MIN_ENGINE_MS and measured < used * CONST_HEALTH_MIN_MEASURED:
            self._health = {
                'engineCpuMs': round(used, 1),
                'measuredMs': round(measured, 1),
                'measured': round(measured / used, 3),
            }

    def _attribute_posted(self, usage: TraceUsage, tokens: Dict[str, float]) -> None:
        """
        Count tokens just posted to a caller as attributed: they come off a private engine's owner lines.

        Only usage the sink actually queues counts (``has_payer``, as
        ``UsageSink.post`` decides): usage it drops for want of an org is
        charged to nobody, so taking it off the owner too would leave it unpaid.

        Args:
            usage: The attribution the tokens were posted under.
            tokens: Tokens per resource, as posted.
        """
        if not has_payer(usage):
            return
        for resource, amount in tokens.items():
            self._attributed[resource] = self._attributed.get(resource, 0.0) + float(amount)

    def _less_attributed(self, totals: List[Tuple[str, str, float]]) -> List[Tuple[str, str, float]]:
        """
        The owner's debit lines with the sink-posted amounts removed per resource.

        Args:
            totals: ``(resource, description, amount)`` lines, cumulative.

        Returns:
            The same lines, each resource reduced by what callers were charged, never below zero.
        """
        remaining = dict(self._attributed)
        out: List[Tuple[str, str, float]] = []
        for resource, description, amount in totals:
            taken = min(amount, remaining.get(resource, 0.0))
            if taken > 0:
                remaining[resource] -= taken
            out.append((resource, description, round(amount - taken, 1)))
        return out

    async def _report_to_billing_system(self) -> None:
        """
        Write cumulative token usage to the credit ledger via ``account.apply_debit()``.

        Called every ``CONST_BILLING_REPORT_INTERVAL`` seconds and once on
        task completion.  Each resource gets its own UPSERT row keyed on
        ``task:{task_id}:{resource}`` — the amount is the cumulative total
        (not an incremental delta), so repeated calls update the row in-place.

        In OSS mode (no SaaS extension), ``account.apply_debit()`` is a no-op.

        The report's figures are worked out first (``_prepare_report``), then
        written (``_write_report``). The monitoring loop runs the two apart,
        the writes beside sampling (``_monitoring_loop``); the final report
        and the tests run them together here.
        """
        await self._write_report(self._prepare_report())

    def _prepare_report(self, *, bill_cpu: bool = True) -> ReportWrites:
        """
        Work out one billing report under the metrics lock: settle, split and post, and say what to write.

        Every charge is taken here, synchronously: the trees made final, the
        engine CPU split and posted to the usage sink (in memory), the task
        tokens, the health lines, and the owner's cumulative debit lines.
        Nothing here waits on the ledger.

        Args:
            bill_cpu: False while a reading is missing (a sampler's, or a
                process psutil cannot read): the gap's CPU is not in the window
                yet, so the window (and the controls that released the engine
                with work in it) waits for the first report after the next
                reading, which splits the gap over the controls it ran for, or
                for the engine's final report.

        Returns:
            The report's writes, for ``_write_report``.
        """
        writes = ReportWrites()

        # ── The engine's CPU since the last report ──────────────────────
        # The server's own measurement of the busy samples: all of it to a
        # private engine's owner (the line below), split across the controls
        # of a shared one (posted to their usage rows here)
        try:
            # Adopt any now-claimable unclaimed/orphan trees and retry any deferred CPU reservations
            self._adopt_orphans()
            self._settle_pending_reservations()
            # A tree the server ended whose wait for the engine's last copy is
            # over is final first: its GPU is posted, its figures its control's
            self._settle_trees()
            self._bill_boxes()
            if bill_cpu:
                self._bill_cpu()
            # Every report forgets a control that released the engine with
            # nothing left to post (never after a split that failed part way)
            self._prune_controls()
        except Exception as e:
            error(f'[TaskMetrics] Error splitting the engine CPU: {e}')
        finally:
            # Always prune expired closed-tree records and advisory baselines,
            # even if billing-rate lookup failed during _bill_cpu().
            self._prune_closed()
            self._prune_advisory_shown()

        # ── The task's tokens, as this report billed them ───────────────
        # The split moved the billed CPU: the status, the debit's context and
        # the final audit read the tokens, so they catch up now rather than
        # at the next snapshot or sample, which the final report never gets
        try:
            self._update_tokens()
        except Exception as e:
            error(f'[TaskMetrics] Error updating the task tokens: {e}')

        # ── The health lines (plan 4.4; the busy window, R106) ──────────
        health, self._health = self._health, None
        unheld, self._unheld = self._unheld, None
        writes.lines = [
            (kind, line) for kind, line in (('cpu_measured', health), ('cpu_busy_unheld', unheld)) if line is not None
        ]

        # ── Build cumulative token totals ────────────────────────────────
        # All values are already converted to tokens by _update_tokens().
        # Each entry is (resource_bucket, description, amount).
        # Infrastructure metrics (cpu, gpu) bill against 'tokens'; a metered
        # name of its own against its own resource bucket. Memory is not
        # charged.
        from ai.account import account

        # Rates that cannot be read price no owner line: the rows keep what
        # the last report wrote and the next report replaces them. Never
        # raised past here, so the usage writes (and, at the engine's end,
        # the carrier) still run
        try:
            rates: Optional[Dict[str, Any]] = account.get_billing_rates()
        except Exception as e:
            error(f'[TaskMetrics] Error reading the billing rates: the owner debit is not written this report: {e}')
            rates = None
        # A rate that is no positive finite number (the rates column is a float
        # and holds NaN and infinity) is read as one that cannot be read, line
        # by line: each owner line is a cumulative row that REPLACES the
        # stored one, so priced at such a rate it would take back charges
        # already posted. Its line is not written this report, and its row stands
        unpriced = {
            line for line, name in _OWNER_LINE_RATES.items() if rates is None or _usable_rate(rates.get(name)) is None
        }
        # A usable rate can still price a line out of range: a figure times it
        # that is not finite is no amount (_tokens makes it 0), and that 0 would
        # replace the row already debited just the same. Its line is not
        # written either; a line attribution brings to 0 still is
        owner_figures = {
            'cpu_utilization': self._owner_cpu_ms,
            'gpu_inference': self._subprocess_timers.get('gpu_compute', 0.0),
            'gpu_memory': self._subprocess_timers.get('gpu_memory', 0.0),
        }
        if rates is not None:
            unpriced |= {
                line
                for line, name in _OWNER_LINE_RATES.items()
                if not math.isfinite(float(owner_figures[line]) * (_usable_rate(rates.get(name)) or 0.0))
            }
        cpu_rate = _usable_rate(rates.get('cpu_compute')) if rates is not None else None
        owner_cpu = round(_tokens(self._owner_cpu_ms, cpu_rate or 0.0), 1)
        # Unrounded, as the callers' amounts are: the status's rounded figures
        # less them could round up to a line the owner never owed (APKhc)
        token_totals: list[tuple[str, str, float]] = [
            ('tokens', 'gpu_memory', self._exact_tokens.get('gpu_memory', 0.0)),
            ('tokens', 'gpu_inference', self._exact_tokens.get('gpu_inference', 0.0)),
        ]
        # Custom counters use the counter name as both resource and description
        for counter_name, counter_tokens in self._posted_custom.items():
            token_totals.append((counter_name, counter_name, counter_tokens))
        # A caller's request is charged once: what the usage sink posted to the
        # callers' usage rows (the trees' GPU time, a metered name's usage)
        # comes off the engine owner's cumulative debit, per resource
        # (dashboard totals above stay engine-wide). A metered name's line is
        # what was posted under it, so it always comes to zero. The CPU line
        # is the owner's whole: no request's row carries the CPU of an engine
        # with an owner, so the requests' GPU tokens, which share its 'tokens'
        # resource, come off the GPU lines only
        token_totals = [('tokens', 'cpu_utilization', owner_cpu)] + self._less_attributed(token_totals)
        token_totals = [total for total in token_totals if total[1] not in unpriced]
        # ── Debug logging ────────────────────────────────────────────────
        try:
            debug(
                f'[TaskMetrics] Billing report: task={self.task_id} total={self._status.tokens.total:.2f} resources={token_totals}'
            )
        except Exception:
            pass

        # ── Advance last-report tracking state ──────────────────────────
        # Record current accumulator values so the next report (or any
        # external consumer) can compute the delta accrued since this report.
        # This runs unconditionally — even in OSS mode (no org_id) — so that
        # internal tracking state stays consistent for tests and consumers.
        self._last_report_cpu_seconds = self._cpu_seconds
        self._last_report_memory_mb_seconds = self._memory_mb_seconds
        self._last_report_tokens_cpu = self._status.tokens.cpu_utilization
        self._last_report_tokens_memory = self._status.tokens.cpu_memory
        self._last_report_tokens_gpu = self._status.tokens.gpu_memory

        # ── Write to ledger via account.apply_debit() ────────────────────
        # The account singleton dispatches to the SaaS implementation (UPSERT
        # into credit_ledger) or the OSS no-op depending on the active edition.
        # A SHARED engine writes NO owner debit: it has no single owner. Its
        # server-measured busy CPU was split across its controls above, and a
        # request's GPU was posted to its own caller (_trace_priced). What no
        # control can carry (CPU over every control's bound) is charged to
        # nobody.
        if not self.debit_remainder or not self.org_id or not token_totals or rates is None:
            return writes
        writes.debits = token_totals
        writes.context = {
            'task_id': self.task_id,
            'pipeline': self.pipeline_name,
            'source': self.source_name,
            'client_id': self.client_id,
            'duration_seconds': round(self._duration_seconds, 1),
            'tokens_total': round(self._status.tokens.total, 2),
            # The app the engine's spec run was started for (None for
            # none), as the usage rows carry it
            'app_id': self.app_id or None,
        }
        return writes

    async def _write_report(self, writes: ReportWrites) -> None:
        """
        Send what one report worked out: its ops lines, then the owner's cumulative debit lines.

        Each failure is logged and the rest go on; a debit line that failed is
        replaced by the next report's (each is a cumulative total).

        Args:
            writes: The report's writes (``_prepare_report``).
        """
        for kind, line in writes.lines:
            if self._ops is None:
                break
            try:
                await self._ops(kind, line)
            except Exception as e:
                error(f'[TaskMetrics] Error sending the CPU health line {kind}: {e}')

        if not writes.debits:
            return
        try:
            from ai.account import account

            context = writes.context
            for resource, description, amount in writes.debits:
                # A line attribution brought to zero still REPLACES the row an
                # earlier report wrote, else the owner keeps paying what the
                # caller was charged meanwhile
                if amount <= 0 and description not in self._debited:
                    continue
                # Marked before the write: a positive write the ledger commits
                # and that is then cancelled (the stop's cancel of a report
                # still writing) or fails on its answer still gets its zero
                # replacement, never a stale row that bills the owner twice
                # (APKhi). A line never written takes a harmless zero then
                if amount > 0:
                    self._debited.add(description)
                idem_key = f'task:{self.billing_run_id}:{description}'
                await account.apply_debit(
                    org_id=self.org_id,
                    # Attribution only: a team- or org-owned run has no user,
                    # an org-owned one no team (plan 8.3)
                    user_id=self.user_id or None,
                    team_id=self.team_id or None,
                    resource=resource,
                    amount=amount,
                    idempotency_key=idem_key,
                    context=context,
                    description=description,
                    # Every keyword spelled out: the SaaS contract test reads
                    # this call to refuse a server pin whose ledger facade
                    # does not take app_id yet (test_debit_contract.py)
                    app_id=self.app_id or None,
                )
                # Cleared only once a zero replacement is through: one that
                # failed stays eligible for the next report
                if amount <= 0:
                    self._debited.discard(description)
        except Exception as e:
            # Unbilled usage until the next report replaces the row: an operator must see it
            error(f'[TaskMetrics] Error writing to billing ledger: {e}')

    async def _monitoring_loop(self) -> None:
        """
        Background monitoring loop.

        Samples CPU, memory, and GPU metrics at configured interval until
        stop signal is received. Updates are written directly into the
        status metrics dict and protected by metrics lock.

        A billing report due is worked out under the lock with the sample
        (``_prepare_report``: every charge taken there, once) and its writes
        go out on a task of their own (``_send_report``), so a slow ledger
        never stops sampling: a sample spanning a stall would count the
        stall's idle CPU as busy. One report's writes at a time: a report due
        while the last one's writes are still out waits for them, so a
        cumulative debit line is never overtaken by an older one and the
        sink has one flush at a time.
        """
        last_sample_time = time.time()

        # Initial CPU sample (requires two samples for percentage)
        if self._process is not None:
            try:
                self._process.cpu_percent(interval=None)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                return

        # Wait one interval before first real sample
        try:
            await asyncio.wait_for(self._stop_monitoring.wait(), timeout=self.sample_interval)
            return  # Stop signal received
        except asyncio.TimeoutError:
            pass  # Take the first sample

        while not self._stop_monitoring.is_set():
            current_time = time.time()
            # Whether this sample was busy, once taken ahead of an awaited read (None: not taken)
            busy = None

            try:
                # A runtime's sampler can take a second; read it before taking the lock
                reading = await self._sampler.sample() if self._sampler is not None else None
                # The container's running CPU total, read last: it bills, and the interval ends at it.
                # Before the gate opens nothing is billed, and the opening reads its own baseline
                await self._baseline_read()
                odo_began = time.time()
                odo = None if self._billing_gated else await self._read_odometer()
                # The interval ends when the reading that bills it arrives, so the read itself is counted.
                # The container may have ended during the read of a total that did not come: the percent
                # stands for the time up to its own arrival
                current_time = odo_began if odo is None else time.time()
                # Without a sampler the process tree is read with psutil, after the interval's end as
                # it always was, and on a worker thread: the walk over the children would hold the
                # event loop for about 12 ms a sample. Other tasks run during the read, so whether
                # the sample was busy is taken first: a request that begins during the read is the
                # next sample's, not this one's
                tree = None
                if self._sampler is None:
                    busy = self._take_busy()
                    self._busy_taken_by_loop = busy
                    try:
                        tree = await asyncio.to_thread(self._read_process_tree)
                    except asyncio.CancelledError:
                        # The stop cancelled the loop during the read: what was taken for this
                        # sample goes back, for the final sample that covers its interval
                        if busy:
                            self._in_flight_seen = True
                        self._busy_taken_by_loop = False
                        raise

                async with self._metrics_lock:
                    # A sample taken meanwhile (the last reading before a stop, or the gate's closing)
                    # has billed up to its own time
                    if self._last_sample_time is not None and self._last_sample_time > last_sample_time:
                        last_sample_time = self._last_sample_time
                    # Sample current metrics
                    prev_cpu_at = self._last_child_sample
                    if self._sampler is not None:
                        self._apply_sampler_reading(reading)
                        billed = reading is not None and not self._ends_outside_run(reading)
                        if self._has_odometer():
                            self._note_window()
                            # The percent stands for the time up to its arrival: what came during
                            # the total's read is the next total's
                            seconds = self._ready_seconds(last_sample_time, odo_began)
                            billed = self._take_container_cpu(
                                odo, odo_began, seconds if billed else None, ended=current_time
                            )
                    else:
                        billed = self._apply_process_tree(tree)
                        self._busy_taken_by_loop = False

                    # Accumulate into totals; a sampler with no reading, or a process
                    # psutil cannot read, left the last values in place, which are not
                    # billed again: the next reading bills the gap. So does a pod's
                    # reading averaged over a window that ended before readiness; its
                    # values are shown and kept in the peaks. Readiness may have come
                    # during the wait or the read: only the time after it is billed
                    if billed:
                        ready = self._ready_seconds(last_sample_time, current_time)
                        cpu_ready_reached = True
                        if self._sampler is None and tree is not None:
                            cpu_start = prev_cpu_at if prev_cpu_at is not None else last_sample_time
                            cpu_ready = self._ready_seconds(cpu_start, tree.at)
                            self._scale_psutil_cpu(cpu_ready, tree.at - cpu_start)
                            cpu_ready_reached = cpu_ready > 0.0
                        self._accumulate_sample(ready, busy, cpu_ready=cpu_ready_reached)
                        busy = None
                    elif reading is not None:
                        # Shown and kept in the peaks only: whether a request was in
                        # flight stays for the reading that bills this time
                        self._track_peaks()
                    # The engine's final sample covers what the next reading would have
                    self._last_sample_time = max(current_time, last_sample_time) if billed else last_sample_time

                    # A report is due (the interval since the last one) and the
                    # last one's writes are through: worked out now, written beside
                    sending = self._report_task is not None and not self._report_task.done()
                    time_since_last_report = current_time - self._last_report_time
                    if time_since_last_report >= self._report_interval_seconds and not sending:
                        # Updated whatever the report does, to avoid continuous retry
                        self._last_report_time = current_time
                        try:
                            writes = self._prepare_report(bill_cpu=billed)
                        except Exception as e:
                            # Log error but don't crash monitoring loop
                            debug(f'[TaskMetrics] Error preparing billing report: {e}')
                        else:
                            self._report_task = asyncio.create_task(self._send_report(writes))

                if billed:
                    last_sample_time = max(current_time, last_sample_time)

                # Notify that metrics were updated
                if self._on_update_callback:
                    self._on_update_callback()
            except Exception as e:
                # Catch any unexpected errors to keep monitoring loop alive
                debug(f'[TaskMetrics] Error in monitoring loop: {e}')
                last_sample_time = current_time  # Still update time to avoid tight loop

            # A sample taken as busy that billed nothing (the process could not be read, or the
            # sample failed): that a request was in flight stays for the reading that bills this time
            if busy:
                self._in_flight_seen = True

            # Wait for next sample
            try:
                await asyncio.wait_for(self._stop_monitoring.wait(), timeout=self.sample_interval)
                break  # Stop signal received
            except asyncio.TimeoutError:
                continue  # Continue monitoring

    async def _send_report(self, writes: ReportWrites) -> None:
        """
        A periodic report's writes, outside the metrics lock: the owner's debit, the usage sink's flush, the refusals.

        Args:
            writes: What the report worked out (``_prepare_report``).
        """
        try:
            await self._write_report(writes)
            await self.usage_sink.flush()
            await self._send_refused()
        except Exception as e:
            # Log error but don't crash monitoring: what is unwritten waits in the sink
            debug(f'[TaskMetrics] Error sending billing report: {e}')

    async def _finish_report_task(self) -> None:
        """
        Let a periodic report's writes still under way finish, for ``CONST_METRICS_STOP_TIMEOUT`` at most.

        Past that they are cancelled: a debit line not written is replaced by
        the final report's (a cumulative total), and an increment whose write
        was cut off stays unanswered under its own id, retried by the final
        flush without being added twice.
        """
        task, self._report_task = self._report_task, None
        if task is None or task.done():
            return
        done, _ = await asyncio.wait({task}, timeout=CONST_METRICS_STOP_TIMEOUT)
        if task in done:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    def _merge_traces(self, traces: Dict[str, Dict[str, Any]]) -> None:
        """
        Take the snapshot's per-tree buckets: cumulative running totals, kept at their highest.

        A tree is final when the server ended its binding (``end_tree``) and
        the engine's own final copy has arrived, or the wait for it is over
        (``_settle_trees``): its GPU is then converted at the rates and
        posted to the usage sink under its paying unit (plan 8.2), and it is
        dropped. The ``closed`` mark a copy carries closes nothing by itself
        (R327): the engine writes every snapshot from its own metrics module
        (R389), but node code runs in that process and can still reach the
        module's private state, so it only says no later copy of that tree
        will come. Nothing in a copy tells the engine's own mark from a
        forged one; a later copy does (the engine never sends a tree again
        after its real last copy), so a copy of a final tree that carries
        more than was posted is booked then (``_top_up``).

        Args:
            traces: ``{traceId: {'timers', 'counters', 'closed'}}`` from the engine.
        """
        self._adopt_orphans()
        for raw_id, bucket in traces.items():
            try:
                trace_id = int(raw_id)
            except (TypeError, ValueError):
                continue
            # A copy that is not a map carries no figures (R530)
            if not isinstance(bucket, dict):
                continue
            try:
                taken = self._take_bucket(trace_id, bucket)
            except Exception as e:  # noqa: BLE001 - one failing bucket must not drop later trees in this snapshot
                error(f'[TaskMetrics] Error ingesting request tree {trace_id}: {e}')
                continue
            if taken:
                self._unclaimed.pop(trace_id, None)
                self._unclaimed_buckets.pop(trace_id, None)
            elif bucket.get('closed') or trace_id in self._orphans:
                # Nobody has claimed the tree yet: its last copy waits for the
                # claim (a borrowed tool pipe's arrives with the tool
                # response). Forged on a tree a claim is still to come for,
                # the mark only starts that wait early (a claim later than
                # the grace then finds the tree given up: its reserved share
                # is charged to nobody, never to another caller). Open copies
                # arriving while the tree waits in _orphans still merge their
                # rising figures without resetting the orphan grace. Its figures
                # are running totals, as a claimed tree's are (_take_bucket):
                # each kept at its highest over what is held (an earlier
                # closed copy's, else its open figures so far), so a delayed
                # copy never lowers a figure a split already weighed, and a
                # figure of the copy that is not a figure leaves the held one
                earlier = self._orphans.get(trace_id)
                earlier_bucket = earlier[0] if earlier else self._unclaimed_buckets.get(trace_id)
                held = (
                    _finite_figures(earlier_bucket.get('timers'))
                    if earlier_bucket
                    else self._unclaimed.get(trace_id, {})
                )
                held_counts = (
                    _finite_figures(earlier_bucket.get('counters'), CONST_COUNTER_MAX) if earlier_bucket else {}
                )
                timers = _finite_figures(bucket.get('timers'))
                counts = _finite_figures(bucket.get('counters'), CONST_COUNTER_MAX)
                bucket = {
                    **bucket,
                    'timers': {k: max(timers.get(k, 0.0), held.get(k, 0.0)) for k in {*timers, *held}},
                    'counters': {k: max(counts.get(k, 0.0), held_counts.get(k, 0.0)) for k in {*counts, *held_counts}},
                }
                arrived = earlier[1] if (earlier and not bucket.get('closed')) else time.time()
                self._orphans[trace_id] = (bucket, arrived)
                self._unclaimed.pop(trace_id, None)
                self._unclaimed_buckets.pop(trace_id, None)
            else:
                # Keep the full open bucket (all timers + counters, at their highest)
                # so once the claim lands it is adopted even if the trace goes idle
                # and dirty-trace snapshots omit it until close.
                timers = _finite_figures(bucket.get('timers'))
                counts = _whole_counts(bucket.get('counters'))
                held = self._unclaimed.setdefault(trace_id, {})
                for name in CONST_SPLIT_TIMERS:
                    held[name] = max(timers.get(name, 0.0), held.get(name, 0.0))
                prev = self._unclaimed_buckets.get(trace_id)
                prev_timers = prev.get('timers', {}) if prev else {}
                prev_counts = prev.get('counters', {}) if prev else {}
                self._unclaimed_buckets[trace_id] = {
                    'timers': {k: max(timers.get(k, 0.0), prev_timers.get(k, 0.0)) for k in {*timers, *prev_timers}},
                    'counters': {k: max(counts.get(k, 0), prev_counts.get(k, 0)) for k in {*counts, *prev_counts}},
                    'closed': False,
                }
        # The trees the server ended whose final copy is in now
        self._settle_trees()

    def end_tree(self, trace_id: int) -> None:
        """
        The server ended the binding a request tree runs under (``TaskEngine.end_binding``): the tree is final (R327).

        From the server's own record of which tree a binding opened, never
        from the snapshot: a tree closes only here, so a ``closed`` mark a
        node forges on any tree closes nothing. The tree's figures are taken
        as final once the engine's own last copy of it has arrived (it marks
        that copy closed), or once ``CONST_ENDED_TREE_SECONDS`` pass with no
        copy of it, so figures still on their way are counted, once. A mark
        forged before the engine's last copy makes the tree final early, but
        drops nothing: that last copy, arriving after, is booked for what it
        adds (``_top_up``).

        Args:
            trace_id: The engine's bare traceId of the binding's tree.
        """
        # A tree already final (or given up) is done: an end that comes after is nothing
        if trace_id in self._closed_trees:
            return
        self._ending[trace_id] = max(time.time(), self._ending.get(trace_id, 0.0))
        # Adopt an open unclaimed bucket if its claim has now landed, so _settle_trees
        # can finalize it even if no further snapshot carries that idle trace.
        pending = self._unclaimed_buckets.get(trace_id)
        if pending is not None:
            try:
                self._take_bucket(trace_id, pending)
            except Exception as e:  # noqa: BLE001 - the binding's close goes on; an operator sees what failed
                error(f'[TaskMetrics] Error adopting unclaimed request tree {trace_id} at the end of its binding: {e}')
            finally:
                if trace_id in self.traces or trace_id in self._closed_trees:
                    self._unclaimed_buckets.pop(trace_id, None)
                    self._unclaimed.pop(trace_id, None)
        # Its last copy already in: final now (the rest wait for the next snapshot or report, _settle_trees).
        # The caller is a binding's close (end_binding): a failure here is
        # logged and never interrupts that close
        if trace_id in self.traces and trace_id in self._engine_final:
            try:
                self._finalize_tree(trace_id)
            except Exception as e:  # noqa: BLE001 - the binding's close goes on; an operator sees what failed
                error(f'[TaskMetrics] Error finalizing request tree {trace_id} at the end of its binding: {e}')

    def _settle_trees(self, final: bool = False) -> None:
        """
        Take the final figures of every tree the server ended that is ready: its last copy is in, or its wait is over.

        A tree the server ended that nobody has claimed yet waits for its
        claim (``_orphans``, ``_unclaimed``); one no copy of was ever seen is
        forgotten after the wait.

        Args:
            final: The engine is ending: no later copy can come, so every
                claimed tree is final now, the server's end or not.
        """
        now = time.time()
        if final:
            for trace_id in list(self.traces):
                self._finalize_tree(trace_id)
            return
        for trace_id, since in list(self._ending.items()):
            waited = now - since >= CONST_ENDED_TREE_SECONDS
            if trace_id in self.traces:
                if trace_id in self._engine_final or waited:
                    self._finalize_tree(trace_id)
            elif waited and trace_id not in self._orphans and trace_id not in self._unclaimed:
                del self._ending[trace_id]
                self._engine_final.discard(trace_id)

    def _finalize_tree(self, trace_id: int) -> None:
        """
        A claimed tree is final: post what ``_trace_priced`` charges for it, keep its split figures with its control, drop it.

        Its GPU figures at the rates, on every engine, counting no request
        (the server counts those, one per binding it admitted). Its split
        timers stay with its control for the shared engine's CPU split. Its
        figures as posted are kept while a late copy can arrive, so a copy
        with more on it is booked for what it adds (``_top_up``).

        Args:
            trace_id: The engine's bare traceId of a tree in ``traces``.
        """
        usage = self.traces.pop(trace_id, None)
        self._ending.pop(trace_id, None)
        self._engine_final.discard(trace_id)
        if usage is None:
            return
        control = self._control(usage)
        try:
            if trace_id in self._reserved:
                try:
                    self._settle_claim(trace_id, control, usage.control_key)
                except Exception as e:  # noqa: BLE001 - keep reservation and attribution for retry
                    error(f'[TaskMetrics] Error settling reserved CPU for finalized tree {trace_id}: {e}')
            priced = self._trace_priced(usage)
            tokens = self._by_resource(priced)
            self.usage_sink.post(usage, tokens, requests=0)
            self._show(control, usage, priced)
            self._attribute_posted(usage, tokens)
            # Its final split figures stay with its control for the reports to come
            for name in CONST_SPLIT_TIMERS:
                control.closed[name] = control.closed.get(name, 0.0) + float(usage.timers.get(name, 0.0))
            self._remember_closed(trace_id)
            # A copy of its own, so nothing else that holds the accumulator moves it
            self._final_usage[trace_id] = replace(usage, timers=dict(usage.timers), counters=dict(usage.counters))
        finally:
            # Last, after everything billable, and whether or not pricing could run (the rates can fail to
            # read): the LLM tokens it reported, shown on its control as usage not charged (R520). It skips
            # what it cannot read and never raises
            self._finalize_advisory(trace_id, control, usage)

    def _finalize_advisory(self, trace_id: int, control: ControlUsage, usage: TraceUsage) -> None:
        """
        Show a final tree's LLM counts on its control, once (R520), whether or not its pricing ran.

        When pricing ran, the tree is remembered with its figures
        (``_final_usage``) and a late copy adds only its increase (``_top_up``).
        When pricing failed, nothing of the billable bookkeeping is changed
        here: the tree is not remembered, so a late copy of it is claimed as a
        new tree, as it always was. Only for the counts shown, what this tree
        showed is kept (``_advisory_shown``, for the closed-tree window) so
        that new claim shows only its increase, never the counts twice.

        Args:
            trace_id: The engine's bare traceId.
            control: The tree's control.
            usage: The tree as it was made final.
        """
        now = time.time()
        # A late copy can arrive only within the closed-tree window: older baselines are forgotten
        self._prune_advisory_shown(now)
        counts = self._advisory_counts(usage.counters)
        _at, shown = self._advisory_shown.pop(trace_id, (now, {}))
        self._add_advisory(control, {name: count - shown.get(name, 0) for name, count in counts.items()})
        if trace_id not in self._final_usage:
            # Pricing failed: no figures were remembered for a late copy to top up from
            self._advisory_shown[trace_id] = (now, {**shown, **{n: max(c, shown.get(n, 0)) for n, c in counts.items()}})

    def _top_up(self, trace_id: int, bucket: Dict[str, Any]) -> None:
        """
        A copy of a tree already final: book what it adds to the billable figures, then to the counts shown (R327, R520).

        The counts shown come second and cannot stop the billable top-up: a
        figure they cannot read is skipped (``_advisory_counts``).

        Args:
            trace_id: The engine's bare traceId of a tree already final.
            bucket: The late copy (``{'timers', 'counters', 'closed'}``).
        """
        try:
            self._top_up_figures(trace_id, bucket)
        finally:
            self._top_up_advisory(trace_id, bucket)

    def _top_up_advisory(self, trace_id: int, bucket: Dict[str, Any]) -> None:
        """
        The LLM tokens a late copy carries beyond what its control already shows, once (R520): a count only rises.

        Args:
            trace_id: The engine's bare traceId of a tree already final.
            bucket: The late copy.
        """
        final = self._final_usage.get(trace_id)
        if final is None:
            return
        counts = self._advisory_counts(bucket.get('counters') or {})
        shown = self._advisory_counts(final.counters)
        rises = {name: count - shown.get(name, 0) for name, count in counts.items() if count > shown.get(name, 0)}
        if rises:
            self._add_advisory(self._control(final), rises)
            self._final_usage[trace_id] = replace(final, counters={**final.counters, **{n: counts[n] for n in rises}})

    def _top_up_figures(self, trace_id: int, bucket: Dict[str, Any]) -> None:
        """
        A copy of a tree already final: book what it carries beyond the figures posted, once (R327).

        The engine sends a tree's real last copy once and never sends the
        tree again, and nothing in a copy tells that copy from a forged one
        (``rocketlib.monitorMetrics`` takes no snapshot from node code since
        R389, but node code can still reach the metrics module's private
        state in the same process). A
        forged ``closed`` copy arriving before the server ends the binding
        makes the tree final at the end, before the engine's last copy is
        in; that copy arrives after, and what it adds (the GPU booked since
        the forged copy) is posted here to the same caller, at the rates now,
        instead of dropped. An older copy (built before the close, sent
        after) carries no more than was posted and adds nothing; a figure only
        ever rises, so each part is booked once. Its split timers' rise joins
        its control's closed figures for the next split.

        Args:
            trace_id: The engine's bare traceId of a final tree.
            bucket: The late copy (``{'timers', 'counters', 'closed'}``).
        """
        final = self._final_usage.get(trace_id)
        if final is None:
            # Given up: still weigh any rising split timers as given-up weight
            # (charged to nobody) so other callers of the window never pay for them
            given_up = self._given_up_timers.get(trace_id)
            if given_up is None:
                return
            timers = _finite_figures(bucket.get('timers'))
            rises = {name: timers.get(name, 0.0) - given_up.get(name, 0.0) for name in CONST_SPLIT_TIMERS}
            added_weight = _cpu_weight({name: ms for name, ms in rises.items() if ms > 0})
            if added_weight > 0:
                for name, ms in rises.items():
                    if ms > 0:
                        given_up[name] = timers[name]
                self._given_up_weights[trace_id] = self._given_up_weights.get(trace_id, 0.0) + added_weight
            return
        timers = _finite_figures(bucket.get('timers'))
        risen = {name: ms for name, ms in timers.items() if ms > float(final.timers.get(name, 0.0))}
        if not risen:
            return
        # What was posted for it and what it comes to now, both at today's
        # rates: the difference is what the copy adds. The risen figures are
        # kept only once priced, so a pricing failure leaves the next copy to
        # book them
        grown = replace(final, timers={**final.timers, **risen})
        before = {name: amount for name, _resource, amount in self._trace_priced(final)}
        added = [
            (name, resource, round(amount - before.get(name, 0.0), 4))
            for name, resource, amount in self._trace_priced(grown)
        ]
        added = [(name, resource, amount) for name, resource, amount in added if amount > 0]
        self._final_usage[trace_id] = grown
        control = self._control(grown)
        tokens = self._by_resource(added)
        if tokens:
            self.usage_sink.post(grown, tokens, requests=0)
            self._show(control, grown, added)
            self._attribute_posted(grown, tokens)
        for name in CONST_SPLIT_TIMERS:
            rise = float(grown.timers.get(name, 0.0)) - float(final.timers.get(name, 0.0))
            if rise > 0:
                control.closed[name] = control.closed.get(name, 0.0) + rise

    def _unclaimed_trees(self) -> Dict[int, Dict[str, float]]:
        """
        The split timers of the trees nobody has claimed yet, open or closed: a request's figures, its payer not yet known.

        Returns:
            ``{traceId: {timer: ms}}``.
        """
        trees = {trace_id: dict(held) for trace_id, held in self._unclaimed.items()}
        for trace_id, (bucket, _arrived) in self._orphans.items():
            timers = _finite_figures(bucket.get('timers'))
            trees[trace_id] = {name: timers.get(name, 0.0) for name in CONST_SPLIT_TIMERS}
        return trees

    def _settle_claim(self, trace_id: int, control: ControlUsage, key: str) -> None:
        """
        A tree's claim landed: post its reserved share to its control, and never weigh what was weighed again.

        Args:
            trace_id: The engine's bare traceId.
            control: The control that claimed it.
            key: That control's key.
        """
        # Its totals now count with its control's: what earlier splits
        # already weighed for it is counted as seen once, so retries never weigh it twice
        for name, ms in (self._weighed.pop(trace_id, None) or {}).items():
            control.seen[name] = control.seen.get(name, 0.0) + ms
        reserved = self._reserved.get(trace_id, 0.0)
        if reserved <= 0:
            self._reserved.pop(trace_id, None)
            self._reserved_claims.pop(trace_id, None)
            return
        # Retain claim attribution until settlement completes so a finalized tree
        # whose reservation fails during a rate outage can still retry later.
        self._reserved_claims[trace_id] = (control, key)
        # At the rate in force now, not the windows' it was reserved in; keep the
        # reservation pending if reading billing rates fails so a later report retries it.
        from ai.account import account

        # A rate that is no price (_usable_rate) posts nothing: the reserved share goes to nobody
        rate = _usable_rate(account.get_billing_rates().get('cpu_compute'))
        # Held to the control's bound like any share; what it cannot take is charged to nobody
        bounded = self._bounded({key: reserved}, {key: 1.0}).get(key, 0.0)
        if rate is not None and bounded > 0:
            self._post_cpu_share(control, bounded, rate)
        self._reserved.pop(trace_id, None)
        self._reserved_claims.pop(trace_id, None)

    def _settle_pending_reservations(self) -> None:
        """Retry CPU reservations whose earlier settlement failed (e.g. billing-rate outage)."""
        for trace_id in list(self._reserved):
            usage = self.traces.get(trace_id) or self._final_usage.get(trace_id)
            if usage is not None:
                control, key = self._control(usage), usage.control_key
            elif trace_id in self._reserved_claims:
                control, key = self._reserved_claims[trace_id]
            else:
                continue
            try:
                self._settle_claim(trace_id, control, key)
            except Exception as e:  # noqa: BLE001 - retry remaining reservations and keep this one pending
                error(f'[TaskMetrics] Error settling pending CPU reservation for trace {trace_id}: {e}')

    def _give_up(self, trace_id: int) -> None:
        """
        Nobody claimed a tree by its grace (or the engine is ending): the share reserved for it is charged to nobody.

        A tree nobody claimed may be another caller's request whose claim was
        lost (a tool call whose response never reached the server, so its
        ``traceId`` never named its caller), or the engine's own work: the
        server cannot tell which, so no caller pays for it. Charging it to the
        other controls of the windows it ran in (within their bound) would
        bill one caller for another caller's tool call. Its reserved share
        (its weight's part of those windows' busy and children's CPU) is
        dropped, as ``_bill_cpu`` charges CPU no control can carry to nobody.
        The CPU it measured (thread and child, ``_cpu_weight``) that no split
        has weighed yet (it ran in a window not split yet) still weighs in
        the next split, its share charged to nobody there too
        (``_given_up_weights``): left out, that window's CPU would be shared
        among its other callers alone.

        Called while the tree is still held (in ``_orphans`` or
        ``_unclaimed``), so its figures can be read.

        Args:
            trace_id: The engine's bare traceId.
        """
        if trace_id in self._orphans:
            timers = _finite_figures(self._orphans[trace_id][0].get('timers'))
        else:
            timers = self._unclaimed.get(trace_id, {})
        # What it measured, per split timer, beyond what a split already weighed
        seen = self._weighed.get(trace_id, {})
        unweighed = _cpu_weight({name: timers.get(name, 0.0) - seen.get(name, 0.0) for name in CONST_SPLIT_TIMERS})
        if unweighed > 0:
            self._given_up_weights[trace_id] = self._given_up_weights.get(trace_id, 0.0) + unweighed
        self._given_up_timers[trace_id] = {
            name: max(timers.get(name, 0.0), seen.get(name, 0.0)) for name in CONST_SPLIT_TIMERS
        }
        # What was held for it goes; an end the server sent for it is done
        self._reserved.pop(trace_id, None)
        self._reserved_claims.pop(trace_id, None)
        self._weighed.pop(trace_id, None)
        self._ending.pop(trace_id, None)
        self._engine_final.discard(trace_id)
        # A late copy of its bucket is a copy of a tree already settled: never taken, so never billed again
        self._remember_closed(trace_id)

    def _take_bucket(self, trace_id: int, bucket: Dict[str, Any]) -> bool:
        """
        Merge one tree's bucket into its accumulator, its figures kept at their highest.

        Nothing is posted here: a tree is final only when the server ended
        its binding (``end_tree``, ``_finalize_tree``). A copy the engine
        marked closed is noted as its last one (``_engine_final``), and a
        copy of a tree the server ended restarts that tree's wait for it.

        Args:
            trace_id: The engine's bare traceId.
            bucket: ``{'timers', 'counters', 'closed'}``.

        Returns:
            False when the tree has no owner yet (nothing taken); True when
            taken, or when the tree already closed (a late copy: only what it
            adds to the final figures is booked, ``_top_up``).
        """
        # Its final figures are already taken: this is an older copy, built
        # before the close and sent after it (snapshots have several
        # writers), or the engine's own last copy after a forged mark made the
        # tree final early. Taken, it would open the tree again, and its
        # figures would join its control's split on top of the final ones; so
        # only what it carries beyond them is booked (_top_up)
        if trace_id in self._closed_trees:
            self._top_up(trace_id, bucket)
            return True
        usage = self.traces.get(trace_id)
        claimed = usage is None
        if claimed:
            usage = self._attribute(trace_id) if self._attribute is not None else None
            if usage is None:
                return False
            self.traces[trace_id] = usage
            # The highest figures an unclaimed copy of it showed stay its own:
            # a delayed copy claimed now never takes them back down
            held = self._unclaimed.get(trace_id) or {}
            usage.timers = {
                **usage.timers,
                **{name: max(ms, float(usage.timers.get(name, 0.0))) for name, ms in held.items()},
            }
        # Running totals: snapshots can arrive out of order (several writers
        # send them), so an older one never takes a figure back down, which
        # the next report's CPU split would count again
        timers = _finite_figures(bucket.get('timers'))
        counters = _whole_counts(bucket.get('counters'))
        usage.timers = {k: max(timers.get(k, 0.0), float(usage.timers.get(k, 0.0))) for k in {*timers, *usage.timers}}
        usage.counters = {
            k: max(counters.get(k, 0), int(usage.counters.get(k, 0))) for k in {*counters, *usage.counters}
        }
        control = self._control(usage)
        if claimed or trace_id in self._reserved:
            try:
                self._settle_claim(trace_id, control, usage.control_key)
            except Exception as e:  # noqa: BLE001 - keep the bucket adopted and reservation pending for retry
                error(f'[TaskMetrics] Error settling reserved CPU for request tree {trace_id}: {e}')
        # The engine's last copy of the tree (a mark node code can forge: it
        # closes nothing, R327). An open copy after a marked one shows that
        # mark was not the last, so the end waits for the next one; a copy of
        # a tree the server ended means more may follow, so its wait starts
        # again
        if bucket.get('closed'):
            self._engine_final.add(trace_id)
        else:
            self._engine_final.discard(trace_id)
        if trace_id in self._ending:
            self._ending[trace_id] = max(self._ending[trace_id], time.time())
        return True

    def _prune_closed(self, now: Optional[float] = None) -> None:
        """Forget closed-tree records older than ``CONST_CLOSED_TREE_SECONDS``."""
        if not self._closed_order:
            return
        now = time.time() if now is None else now
        while self._closed_order and now - self._closed_order[0][0] >= CONST_CLOSED_TREE_SECONDS:
            forgotten = self._closed_order.popleft()[1]
            self._closed_trees.discard(forgotten)
            self._final_usage.pop(forgotten, None)
            self._given_up_timers.pop(forgotten, None)

    def _prune_advisory_shown(self, now: Optional[float] = None) -> None:
        """Forget advisory-shown baselines older than ``CONST_CLOSED_TREE_SECONDS`` in O(1) amortized."""
        if not self._advisory_shown:
            return
        now = time.time() if now is None else now
        while self._advisory_shown:
            at = next(iter(self._advisory_shown.values()))[0]
            if now - at < CONST_CLOSED_TREE_SECONDS:
                break
            self._advisory_shown.popitem(last=False)

    def _remember_closed(self, trace_id: int) -> None:
        """Remember a tree that is done (final, or given up) while a late copy could still arrive; forget older ones."""
        now = time.time()
        self._closed_trees.add(trace_id)
        self._closed_order.append((now, trace_id))
        self._prune_closed(now)

    def _adopt_orphans(self) -> None:
        """Attribute closed orphans and open unclaimed buckets whose claims have landed; drop expired closed orphans."""
        if self._orphans:
            now = time.time()
            for trace_id, (bucket, arrived) in list(self._orphans.items()):
                adopted = False
                try:
                    adopted = self._take_bucket(trace_id, bucket)
                except Exception as e:  # noqa: BLE001 - isolate per-bucket failures so incoming snapshots still ingest
                    error(f'[TaskMetrics] Error adopting closed orphan request tree {trace_id}: {e}')
                finally:
                    if trace_id in self.traces or trace_id in self._closed_trees:
                        self._orphans.pop(trace_id, None)
                if adopted:
                    self._orphans.pop(trace_id, None)
                elif trace_id in self._orphans and now - arrived > CONST_ORPHAN_BUCKET_SECONDS:
                    # Given up while still held, so what it measured unweighed is read
                    self._give_up(trace_id)
                    self._orphans.pop(trace_id, None)
        if self._unclaimed_buckets:
            for trace_id, bucket in list(self._unclaimed_buckets.items()):
                try:
                    self._take_bucket(trace_id, bucket)
                except Exception as e:  # noqa: BLE001 - isolate per-bucket failures so incoming snapshots still ingest
                    error(f'[TaskMetrics] Error adopting open unclaimed request tree {trace_id}: {e}')
                finally:
                    if trace_id in self.traces or trace_id in self._closed_trees:
                        self._unclaimed_buckets.pop(trace_id, None)
                        self._unclaimed.pop(trace_id, None)

    def tokens_for(self, usage: TraceUsage) -> Dict[str, float]:
        """
        One tree's usage as tokens per resource, at the current rates, as a closed tree posts it.

        A tree's own figures are priced for its GPU alone
        (``_trace_priced``): GPU inference and memory bill under ``tokens``
        like the engine totals, against the ``metrics_conversions`` row of
        their own name. Each metric's amount is rounded to 4 places before
        the sum (``_priced``), as the status shows it.

        Args:
            usage: The tree's accumulator.

        Returns:
            ``{resource: tokens}`` with only positive entries.
        """
        return self._by_resource(self._trace_priced(usage))

    def _trace_priced(self, usage: TraceUsage) -> List[Tuple[str, str, float]]:
        """
        What a request tree's own figures are charged: its GPU time and memory alone, on every engine.

        Every figure a tree's bucket carries is reported from inside the
        engine process, where node code runs. Its GPU figures
        (``CONST_TREE_PRICED``) are booked by ``ai.common.models`` on the
        calling request's own context (``metrics.add_time``), and nodes are
        approved, so they charge the request's caller, on a private engine
        and a shared one alike; ``metrics._add_time_to`` books no GPU onto a
        named tree, only the engine binds a context to a tree, and the
        engine writes each snapshot itself (R389), so no node can name a
        neighbour's tree for it. Every
        other figure (its hold, its bytes, a custom timer or counter) is
        recorded in the accumulator and never priced. On a private engine
        what a request posts comes off the owner's GPU lines
        (``_less_attributed``). The CPU (``_bill_cpu``) is not a tree's
        figure.

        Args:
            usage: The tree's accumulator.

        Returns:
            ``_priced``'s list for the tree's GPU figures.
        """
        gpu = TraceUsage(
            control_key=usage.control_key,
            timers={name: ms for name, ms in usage.timers.items() if name in CONST_TREE_PRICED},
            billing=usage.billing,
        )
        return self._priced(gpu)

    @staticmethod
    def _priced(usage: TraceUsage) -> List[Tuple[str, str, float]]:
        """
        Each metered name of one usage at the current rates, rounded as it is posted.

        The one conversion behind both the post (``tokens_for``) and what the
        status shows of it (``_show``), so a status never shows an amount no
        post carried (R235): each name's amount is rounded to 4 places, and
        one that rounds to nothing is charged nothing and shown nowhere. A
        name off the allow-list (``is_billable``) is never priced, whatever
        rate row matches it. Neither is a figure the engine cannot write
        (``_finite``: above its bound, or not a number), nor one at a rate
        that is no positive finite number (``_usable_rate``), nor one whose
        amount at the rate is not finite (``_tokens``). A GPU timer is posted under
        ``tokens``, every other metered name under its own resource.

        Args:
            usage: The tree's accumulator, or the usage added to a control.

        Returns:
            ``[(name, resource, tokens)]``, every amount positive and finite.
        """
        from ai.account import account

        rates = account.get_billing_rates()
        priced: List[Tuple[str, str, float]] = []

        def _add(name: str, resource: str, value: Any, most: float) -> None:
            """
            Price one figure and list it, when it is billable and comes to a positive, finite amount.

            Args:
                name: The metered name.
                resource: The resource it is posted under.
                value: The figure.
                most: The engine's bound for this kind of figure (``_finite``).
            """
            # Only a name on the allow-list with a usable rate of its own is
            # priced: a rate that is no positive finite number posts nothing
            if not is_billable(name):
                return
            rate = _usable_rate(rates.get(name))
            if rate is None:
                return
            # Checked here whatever built the usage: a figure above the
            # engine's bound was never measured, so it is charged nothing
            figure = _finite(value, most)
            if figure is None:
                return
            amount = round(_tokens(figure, rate), 4)
            if amount > 0:
                priced.append((name, resource, amount))

        for name, ms in usage.timers.items():
            _add(name, 'tokens' if name in ('gpu_compute', 'gpu_memory') else name, ms, CONST_TIMER_MAX)
        for name, count in usage.counters.items():
            _add(name, name, count, CONST_COUNTER_MAX)
        return priced

    @staticmethod
    def _by_resource(priced: List[Tuple[str, str, float]]) -> Dict[str, float]:
        """
        The amount posted per resource: the sum of its names' rounded amounts.

        Args:
            priced: ``_priced``'s list.

        Returns:
            ``{resource: tokens}``.
        """
        amounts: Dict[str, float] = {}
        for _name, resource, amount in priced:
            amounts[resource] = round(amounts.get(resource, 0.0) + amount, 4)
        return amounts

    def trace(self, trace_id: int, control_key: str) -> TraceUsage:
        """
        The accumulator of one request tree, created on first use for its control.

        A ``traceId`` is never reused within an engine, so the first control
        to name it owns it for the engine's life; a later call naming another
        control for the same id is a routing bug and is refused.

        Args:
            trace_id: The request tree's never-reused id (plan 7.4).
            control_key: The registry key of the control that owns it.

        Returns:
            TraceUsage: The trace's accumulator.

        Raises:
            ValueError: The trace already belongs to a different control.
        """
        usage = self.traces.get(trace_id)
        if usage is None:
            usage = self.traces[trace_id] = TraceUsage(control_key=control_key)
        elif usage.control_key != control_key:
            raise ValueError(f'trace {trace_id} belongs to another control')
        return usage

    def start_monitoring(self) -> None:
        """
        Start background metrics collection.

        Spawns an asyncio task that samples metrics at the configured interval.
        Resets all tracking variables and tokens for a fresh monitoring session.
        Safe to call multiple times (subsequent calls are no-ops).
        """
        if self._monitoring_task is None or self._monitoring_task.done():
            # Reset all tracking for new monitoring session
            self._last_report_time = time.time()
            self._last_report_cpu_seconds = 0.0
            self._last_report_memory_mb_seconds = 0.0
            self._last_report_tokens_cpu = 0.0
            self._last_report_tokens_memory = 0.0
            self._last_report_tokens_gpu = 0.0
            self._last_report_tokens_gpu_inference = 0.0
            self._last_report_tokens_custom = {}

            # The posted totals a shared engine's status shows (R235) belong
            # to the session they were posted in
            self._posted_fields = {}
            self._posted_custom = {}
            self._exact_tokens = {}
            self._final_taken = False

            # Reset subprocess metrics
            self._subprocess_counters = {}
            self._subprocess_timers = {}

            # Reset cumulative tokens in status
            self._status.tokens.cpu_utilization = 0.0
            self._status.tokens.cpu_memory = 0.0
            self._status.tokens.gpu_memory = 0.0
            self._status.tokens.gpu_inference = 0.0
            self._status.tokens.custom = {}
            self._status.tokens.total = 0.0

            # Start monitoring
            self._stop_monitoring.clear()
            self._monitoring_task = asyncio.create_task(self._monitoring_loop())

    async def stop_monitoring(self) -> None:
        """
        Stop background metrics collection.

        Signals the monitoring task to stop and waits for it to complete.
        Sends a final billing report for any remaining incremental usage.
        All metrics and tokens are preserved until start_monitoring() is called again.
        The last usage writes, and the hand-off of what they leave unwritten
        to the carrier, run whatever the final report does (``_final_flush``).
        """
        # The last reading before the gate closes is part of the run: it ends first (it keeps to its own timeout)
        closing = self._closing_task
        if closing is not None and not closing.done():
            await asyncio.wait({closing})
        if self._baseline_task is not None and not self._baseline_task.done():
            self._baseline_task.cancel()

        if self._monitoring_task and not self._monitoring_task.done():
            self._stop_monitoring.set()
            try:
                await asyncio.wait_for(self._monitoring_task, timeout=CONST_METRICS_STOP_TIMEOUT)
            except asyncio.TimeoutError:
                self._monitoring_task.cancel()
                try:
                    await self._monitoring_task
                except asyncio.CancelledError:
                    pass

        # The final report below bills what was read of the boxes: none is read after it
        for box_id in list(self._boxes):
            self.end_box(box_id)

        # A periodic report's writes still out finish first: the final
        # report's cumulative debit lines are the last ones written, and the
        # sink has one flush at a time
        await self._finish_report_task()

        # Send final billing report on shutdown (captures any remaining incremental
        # usage), and the last request increments with it
        async with self._metrics_lock:
            try:
                # The interval since the loop's last sample is billed as any other:
                # its busy CPU is the run's last work, never left unsampled
                await self._final_sample()
                # A closed bucket still waiting for its claim is attributed now,
                # before the owner's final report subtracts it
                self._adopt_orphans()
                # No claim can land after the final report: a tree still
                # unclaimed is given up, its reserved share charged to nobody
                for trace_id in {*self._orphans, *self._unclaimed}:
                    self._give_up(trace_id)
                self._orphans.clear()
                self._unclaimed.clear()
                self._unclaimed_buckets.clear()
                # No later copy can come either: every claimed tree is final now,
                # whether or not the server ended its binding (R327)
                self._settle_trees(final=True)
                await self._report_to_billing_system()
            except Exception as e:
                # What the sink holds is still written or carried on below: an operator must see what failed
                error(f'[TaskMetrics] Error in the final billing report: {e}')
            finally:
                await self._final_flush()

        # Audit the final frozen usage totals for this task
        await self._audit_task_usage()

    async def _final_flush(self) -> None:
        """
        The engine's last usage writes: tried at once whatever the backoff, then whatever is unwritten is carried on (R308).

        The writes get ``CONST_USAGE_FINAL_FLUSH_SECONDS``: an engine's end
        never waits on a ledger that is down. A write cut off by that wait
        stays unanswered under its own id, so carrying it on never adds it
        twice. What the sink still holds then goes to the server process's
        carrier (``carry_unwritten``), which retries it until written: the
        engine's end drops no usage. The hand-off comes before the refusals
        are named on the ops stream, whose delivery has no bound of its own:
        a stalled stream never keeps the unwritten usage in the engine.
        """
        try:
            await asyncio.wait_for(self.usage_sink.flush(force=True), CONST_USAGE_FINAL_FLUSH_SECONDS)
        except asyncio.TimeoutError:
            debug('[TaskMetrics] The last usage writes did not finish in time: what is unwritten is carried on')
        except Exception as e:
            error(f'[TaskMetrics] Error writing the last usage: {e}')
        if self.usage_sink.waiting:
            try:
                carry_unwritten(self.usage_sink)
            except Exception as e:
                # Kept in this sink, unwritten: an operator must see it
                error(f'[TaskMetrics] Usage not written by the end of the engine could not be carried on: {e}')
        await self._send_refused()

    async def _send_refused(self) -> None:
        """
        Name every increment the ledger refused for good on the ops stream (``usage_refused``), once each.

        The sink logged each and dropped it (``UsageSink._write``): this is
        the line operations watch for usage that was charged to nobody.
        """
        for refused in self.usage_sink.take_refused():
            if self._ops is None:
                continue
            try:
                await self._ops('usage_refused', refused)
            except Exception as e:
                error(f'[TaskMetrics] Error sending the refused usage line for {refused["key"]}: {e}')

    async def _final_sample(self) -> None:
        """
        One last sample at the engine's end, covering the interval since the monitoring loop's last one.

        Taken once, from the loop's last sample, or from the gate's opening
        when the loop took none and the runtime has a running total. A
        container's bills by that total, else by its percent
        (``_sample_container_since``), and no reading bills nothing; nor does a process psutil cannot read, as
        one that has already exited: an under-charge, never more. When this
        sample bills nothing, the final split also weighs no request's time
        after the loop's last sample (``_read_window``).
        """
        # A stop's sample may still wait for the lock: what it read after this would reach no report
        self._final_taken = True
        last = self._sample_start()
        self._last_sample_time = None
        if last is None:
            return
        try:
            await asyncio.wait_for(self._sample_since(last, final=True), CONST_METRICS_CLOSING_TIMEOUT)
        except asyncio.TimeoutError:
            # The final report still runs on what was sampled before
            debug('[TaskMetrics] The final sample did not finish in time: the tail is billed as far as seen')

    async def _sample_since(self, last: float, final: bool) -> Optional[float]:
        """
        One sample of the interval since ``last``, billed as the loop bills one.

        Args:
            last: Where the interval starts, epoch seconds.
            final: The engine's end: until the sample is accumulated, nothing after the loop's last one
                is measured. False for a sample in the middle of the run (``sample_now``).

        Returns:
            Where the time it billed ends, epoch seconds; None when it billed nothing (no reading was counted).
        """
        if final:
            # Until this sample is accumulated (which clears it), nothing after the loop's last one is measured
            self._end_unmeasured = True
        try:
            if self._sampler is not None:
                return await self._sample_container_since(last, final or self._billing_closes_at is not None)
            # As in the loop: readiness in this interval bills only the time after it
            now = time.time()
            closes_at = self._billing_closes_at
            interval = self._ready_seconds(last, now)
            # As in the loop: whether the sample was busy is taken before the read is awaited
            busy = self._take_busy() or self._busy_taken_by_loop
            prev_cpu_at = self._last_child_sample
            try:
                tree = await asyncio.to_thread(self._read_process_tree)
            except asyncio.CancelledError:
                # A stop or the pipeline's return cut this read short: the flag goes back
                if busy:
                    self._in_flight_seen = True
                raise
            if not self._apply_process_tree(tree):
                # Nothing billed: that a request was in flight stays for the reading that bills this time
                if busy:
                    self._in_flight_seen = True
                return None
            cpu_start = prev_cpu_at if prev_cpu_at is not None else last
            cpu_ready = self._ready_seconds(cpu_start, tree.at)
            self._scale_psutil_cpu(cpu_ready, tree.at - cpu_start)
            self._accumulate_sample(interval, busy, cpu_ready=cpu_ready > 0.0)
            self._close_after(closes_at, self._control_weights())
            return now
        except Exception as e:
            # The final report still runs on what was sampled before
            debug(f'[TaskMetrics] The {"final" if final else "last"} sample failed: {e}')
            return None

    async def _sample_container_since(self, last: float, closing: bool) -> Optional[float]:
        """
        ``_sample_since`` for a runtime's sampler: by its running total, or by its percent when that has none to add.

        The percent of a past window (a pod's) says nothing of the time after
        it, and part of the window may be billed already: only what the whole
        windows add up to beyond what was billed is billed here.

        A total the task could alter (one with a CPU limit to hold it to) is
        held to the newest window too, one the loop has not seen: at the end it
        is asked for beside the total, and waited for
        ``CONST_METRICS_WINDOW_WAIT``. Not before a stop signal, where the wait
        would only put the signal and the end's own reading off.

        Args:
            last: Where the interval starts, epoch seconds.
            closing: Whether no sample is billed after this one.

        Returns:
            Where the time it billed ends, epoch seconds; None when it billed nothing.
        """
        if self._billing_gated:
            return None
        look, odo, end, billed = None, None, None, False
        closes_at = self._billing_closes_at
        if closing and getattr(self._sampler, 'cpu_limit', None):
            look = asyncio.ensure_future(self._sampler.sample())
        began = time.time()
        try:
            odo = await self._read_odometer()
            # As in the loop: a request that begins from here on, during a wait, is the next sample's
            end = self._end_sample()
            if odo is not None and self._odo_prev is not None:
                if look is not None:
                    await asyncio.wait({look}, timeout=CONST_METRICS_WINDOW_WAIT)
                billed = self._bill_total(last, end, odo, began)
                if billed:
                    return end.at
            reading = await (self._sampler.sample() if look is None else look)
            self._apply_sampler_reading(reading)
            if self._has_odometer() and (reading is None or len(reading) > 2):
                # A pod's, with no window too: nothing says then which time its average is of. With no
                # reading at all the windows bill the same: the newest may have come without its memory
                billed = self._bill_windows(last, end, closing)
                return end.at if billed else None
            if reading is None:
                return None
            if self._ends_outside_run(reading):
                self._track_peaks()
                return None
            # The percent stands for the time up to its arrival, and so does the flag
            busy = end.busy
            end = self._end_sample()
            if self._has_odometer():
                # A total read here is a start to add from: the percent bills the time up to it
                self._take_container_cpu(odo, began, self._ready_seconds(last, end.at if odo is None else began))
            self._accumulate_sample(self._ready_seconds(last, end.at), busy or end.busy, end.in_flight)
            billed = True
            return end.at
        except asyncio.CancelledError:
            # The time for this sample is over: what was read by now bills, the total or the windows
            if end is None:
                end = self._end_sample()
            if odo is not None and self._odo_prev is not None:
                billed = self._bill_total(last, end, odo, began)
            if not billed and self._has_odometer():
                # Dropped because the pipeline is up again, it is not the last one any more
                billed = self._bill_windows(last, end, closing and closes_at == self._billing_closes_at)
            if billed:
                self._last_sample_time = end.at
            raise
        finally:
            if look is not None:
                look.cancel()
            if billed:
                self._close_after(closes_at, end.weights)
            elif end is not None and end.busy:
                # Nothing billed: that a request was in flight stays for the reading that bills this time
                self._in_flight_seen = True

    def _bill_total(self, last: float, end: SampleEnd, odo: float, began: float) -> bool:
        """
        Bill the interval ``[last, end]`` by a total, held to the newest window measured outside.

        Args:
            last: Where the interval starts, epoch seconds.
            end: The sample's end: when the total's read ended.
            odo: The total, in seconds.
            began: When its read began.

        Returns:
            Whether the total was a reading; when not, nothing is billed.
        """
        self._note_window()
        if not self._take_container_cpu(odo, began, None, ended=end.at):
            return False
        self._accumulate_sample(self._ready_seconds(last, end.at), end.busy, end.in_flight)
        return True

    def _bill_windows(self, last: float, end: SampleEnd, closing: bool) -> bool:
        """
        Bill the interval ``[last, end]`` without a total: what the windows measured outside have beyond what was billed.

        With no total to add from, the loop bills by the percent, and would
        bill the same window again: then only the last sample bills what the
        windows have left.

        Args:
            last: Where the interval starts, epoch seconds.
            end: The sample's end.
            closing: Whether no sample is billed after this one.

        Returns:
            Whether there was anything to bill; when not, the values are kept in the peaks only, as in the loop.
        """
        self._note_window()
        if self._odo_prev is None and not closing:
            self._track_peaks()
            return False
        self._sample_cpu_ms = self._unbilled_ms()
        self._billed_ms += self._sample_cpu_ms
        if not self._sample_cpu_ms:
            self._track_peaks()
            return False
        self._accumulate_sample(self._ready_seconds(last, end.at), end.busy, end.in_flight)
        return True

    async def _audit_task_usage(self) -> None:
        """
        Write a single audit log entry with the final frozen token totals
        for this task.  Called once at task completion after the last
        billing UPSERT has been written.

        No-op in OSS (account.audit is a no-op) or when there is no org.
        """
        if not self.org_id:
            return

        tokens = self._status.tokens
        total = tokens.total
        if total <= 0:
            return

        try:
            from ai.account import account

            # Build per-resource breakdown from the frozen token counters
            usage = {}
            if tokens.cpu_utilization > 0:
                usage['cpu_utilization'] = round(tokens.cpu_utilization, 2)
            if tokens.cpu_memory > 0:
                usage['cpu_memory'] = round(tokens.cpu_memory, 2)
            if tokens.gpu_memory > 0:
                usage['gpu_memory'] = round(tokens.gpu_memory, 2)
            if tokens.gpu_inference > 0:
                usage['gpu_inference'] = round(tokens.gpu_inference, 2)
            for key, val in (tokens.custom or {}).items():
                if val > 0:
                    usage[key] = round(val, 2)

            await account.audit(
                user_id=self.user_id,
                source='billing',
                reason='task_usage',
                request_data={
                    'task_id': self.task_id,
                    'pipeline': self.pipeline_name,
                    'source': self.source_name,
                    'duration_seconds': round(self._duration_seconds, 1),
                },
                response_data={
                    'tokens_total': round(total, 2),
                    'usage': usage,
                },
                org_id=self.org_id,
            )
        except Exception as e:
            debug(f'[TaskMetrics] Error writing usage audit: {e}')
