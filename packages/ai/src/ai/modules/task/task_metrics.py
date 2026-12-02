"""
Task Metrics: Real-time resource utilization tracking for pipeline tasks.

This module provides comprehensive metrics collection for CPU, memory, and GPU
resources during task execution. Metrics are sampled at configurable intervals
and accumulated for billing and monitoring purposes.

Features:
- Per-task CPU and memory tracking using psutil, or a runtime's own sampler
  (a container's ``docker stats``) when the task is not a local process
- Monitors entire process tree (parent + all children recursively)
- Per-process GPU memory tracking using nvidia-ml-py (NVIDIA GPUs only)
- Thread-safe metrics accumulation via asyncio
- Automatic cleanup on task completion

Classes:
    TaskMetrics: Main metrics collector and accumulator
    MetricsSampler: What a runtime supplies when there is no local PID
"""

import asyncio
import hashlib
import math
import time
import uuid
import psutil
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Protocol, TYPE_CHECKING, Tuple
from rocketlib import debug, error
from ai.constants import (
    CONST_METRICS_SAMPLE_INTERVAL,
    CONST_BILLING_REPORT_INTERVAL,
    CONST_METRICS_STOP_TIMEOUT,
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
        team: The answering publication's audience slot (``''`` on a dev run).
        version: The answering artifact version (None on a dev run).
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

#: The request timers the engine's CPU is split by on a shared engine: the
#: request's own thread CPU, its child processes' CPU, and its pipe hold (the
#: weight only when no request measured any thread CPU)
CONST_SPLIT_TIMERS = ('cpu_thread', 'cpu_child', 'hold_time')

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

    Its share of the engine's CPU is split by these figures at each billing
    report. ``closed`` holds the final figures of its finished trees; an
    open tree's running figures are read from ``TaskMetrics.traces``.

    Attributes:
        attribution: The paying unit, address, rung and publication its
            shares are posted under (its first tree's, or the control's own
            when usage was added for it before any request).
        closed: ``cpu_thread`` / ``cpu_child`` / ``hold_time`` ms of its closed trees.
        seen: The same figures as the last report split them.
        timers: Usage added for the control from outside the engine's
            snapshot (``add_control_usage``), not yet posted.
        counters: The same, for counters.
        shown: The tokens posted under it, by status token field
            (``CONST_STATUS_TOKEN_FIELDS``): what its own status shows on a
            shared engine. Each request's amounts are added as they were
            posted, rounded as ``tokens_for`` rounds them (R235).
        shown_custom: The same, for every other name priced in tokens (a
            name posted in another resource, minutes of video say, shows in
            neither).
        ended: Its control released this engine: the entry is dropped once
            everything it used is posted.
    """

    attribution: TraceUsage
    closed: Dict[str, float] = field(default_factory=dict)
    seen: Dict[str, float] = field(default_factory=dict)
    timers: Dict[str, float] = field(default_factory=dict)
    counters: Dict[str, float] = field(default_factory=dict)
    shown: Dict[str, float] = field(default_factory=dict)
    shown_custom: Dict[str, float] = field(default_factory=dict)
    ended: bool = False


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


#: The resource a plain (float) rate charges in, and the one the task's token
#: total and the engine's own lines (CPU, GPU) count
CONST_TOKEN_RESOURCE = 'tokens'

#: The engine's own metrics: the status shows them as token fields and the
#: owner's debit writes them as token lines, so they are priced in tokens only
CONST_TOKEN_METRICS = frozenset({'cpu_compute', 'cpu_memory', 'gpu_compute', 'gpu_memory'})


def rate_map(rates: Optional[Mapping[str, Any]]) -> Dict[str, Tuple[str, float]]:
    """
    The billing rates as ``{metric: (resource, per_unit)}``, from either shape ``get_billing_rates`` returns.

    A number prices its metric in tokens (a rate table that names no
    resource); a ``(resource, per_unit)`` pair prices it in that resource
    (``AccountBase.get_billing_rates`` documents both). Only a usable rate
    is kept: a positive, finite per-unit figure with a text resource. A
    metric left out has no rate: its figures are recorded (the metrics
    snapshot, the task's counters) and never charged, which is also what an
    entry of any other shape gets, rather than a guess at what it meant.

    Args:
        rates: ``account.get_billing_rates()``.

    Returns:
        ``{metric: (resource, per_unit)}``.
    """
    out: Dict[str, Tuple[str, float]] = {}
    for metric, value in (rates or {}).items():
        if isinstance(value, (tuple, list)):
            if len(value) != 2 or not isinstance(value[0], (str, type(None))):
                continue
            resource, per_unit = value[0] or CONST_TOKEN_RESOURCE, value[1]
        else:
            resource, per_unit = CONST_TOKEN_RESOURCE, value
        try:
            per_unit = float(per_unit)
        except (TypeError, ValueError):
            continue
        if not (math.isfinite(per_unit) and per_unit > 0):
            continue
        # The engine's own lines are token lines on both paths: priced in
        # anything else they would leave the token total yet ride a token line
        if metric in CONST_TOKEN_METRICS and resource != CONST_TOKEN_RESOURCE:
            continue
        out[str(metric)] = (resource, per_unit)
    return out


def _billing_rates() -> Dict[str, Tuple[str, float]]:
    """The account's current billing rates as ``rate_map`` reads them."""
    from ai.account import account

    return rate_map(account.get_billing_rates())


def _tokens_per_unit(rates: Dict[str, Tuple[str, float]], metric: str) -> float:
    """
    The tokens one unit of an engine metric costs: its rate when priced in tokens, else nothing.

    Args:
        rates: The map ``rate_map`` built.
        metric: One of ``CONST_TOKEN_METRICS``.

    Returns:
        Tokens per unit, 0.0 when the metric has no token rate.
    """
    resource, per_unit = rates.get(metric, (CONST_TOKEN_RESOURCE, 0.0))
    return per_unit if resource == CONST_TOKEN_RESOURCE else 0.0


class UsageSink:
    """
    Where a request tree's usage leaves the engine host (plan 8.2, ALB seam 5).

    The unit of accounting is ONE REQUEST: when a tree closes, its tokens per
    resource and ``request_count`` 1 are an INCREMENT to one ledger row,
    written with the account's additive ``apply_usage``. The row is the usage
    of ONE paying unit through ONE publication for as long as both exist; its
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
    billing report interval, and engine end), an optimisation only: a buffered
    increment is dropped when the database confirms the write, and a failed
    write rides the next flush. Nothing here ever holds a row's total.
    """

    def __init__(self, post: Optional[Callable[..., Any]] = None) -> None:
        """
        Args:
            post: The write, ``account.apply_usage`` by default (injectable for tests).
        """
        self._post = post
        # Pending increments by ledger key: {key: {'amount', 'request_count', 'row'}}
        self._pending: Dict[str, Dict[str, Any]] = {}
        self._unconfirmed: Dict[str, Dict[str, Any]] = {}

    def post(self, usage: 'TraceUsage', tokens: Dict[str, float], requests: int = 1) -> None:
        """
        Queue usage as increments to its ledger rows: a closed request tree's, or a control's share.

        Args:
            usage: The accumulator naming the paying unit, address and rung.
            tokens: The amount per resource, already converted at the rates:
                tokens under ``'tokens'``, another resource's own units
                (minutes of video, say) under its own key.
            requests: How many requests the usage counts: 1 for a closed
                tree, 0 for a control's share of the engine's CPU posted at
                a report, which is not a request of its own.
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
            if amount <= 0:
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

    async def flush(self) -> None:
        """
        Write every increment not yet confirmed.

        Each open entry is DETACHED before its write is awaited, so increments
        posted meanwhile start a new entry (a new increment id) and are never
        lost with the old one. A write that fails stays UNCONFIRMED and is
        retried first on the next flush, with the same increment id: the
        ledger records applied increment ids with the addition in one
        transaction and refuses a second write of one, so a write that
        committed but did not answer is never added twice (plan 8.2).
        """
        if not self._pending and not self._unconfirmed:
            return
        post = self._post
        if post is None:
            from ai.account import account

            post = account.apply_usage
        # Step 1: the earlier failures first, then the open entries detached
        for key in list(self._pending):
            pending = self._pending.pop(key, None)
            if pending is not None:
                self._unconfirmed[pending['increment_id']] = pending
        # Step 2: one write per increment; confirmed ones are forgotten
        for increment_id, pending in list(self._unconfirmed.items()):
            try:
                await post(
                    amount=pending['amount'],
                    request_count=pending['request_count'],
                    increment_id=increment_id,
                    **pending['row'],
                )
            except Exception as e:
                # Unbilled usage until the retry lands: an operator must see it
                error(
                    f'[TaskMetrics] Usage increment {pending["row"]["idempotency_key"]} ({increment_id}) not '
                    f'written, retried on the next flush: {e}'
                )
                continue
            self._unconfirmed.pop(increment_id, None)

    @property
    def pending(self) -> Dict[str, Dict[str, Any]]:
        """The OPEN increments, by ledger key: still taking posts, not yet sent."""
        return self._pending

    @property
    def unconfirmed(self) -> Dict[str, Dict[str, Any]]:
        """The increments sent but not confirmed written, by increment id: retried on the next flush."""
        return self._unconfirmed


class MetricsSampler(Protocol):
    """CPU and memory of a task that is not a local process (a container)."""

    # The shortest interval the sampler can serve; a docker stats call takes about a second
    min_interval: float

    async def sample(self) -> Optional[Tuple[float, int]]:
        """
        One reading.

        Returns:
            ``(cpu_percent, memory_bytes)`` — CPU percent summed over cores, the
            way psutil reports it — or None when nothing could be read.
        """
        ...


class TaskMetrics:
    """
    Real-time metrics collector for task resource utilization.

    Tracks CPU, memory, and GPU usage with per-second sampling and provides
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
                     (a container); the GPU half then reads zero
            ops: Puts a line on the engine's ops stream (``kind``, body): the
                health line, when a report measured too little of the engine's CPU
            attribute_control: Who pays for usage added to a control that has
                no request on this engine yet (``add_control_usage``): the
                control's own attribution, or None when it is not known
            own_pipes: The engine takes pipes of its own (a listener's
                bindings, a scan's items), so busy CPU while no request holds a
                pipe is its own work, not a pipe nobody put back: no
                busy-window line (R106)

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

        # Per-trace accumulators: traceId -> the owning control and its
        # usage. Fresh with every engine start, like everything here.
        self.traces: Dict[int, TraceUsage] = {}
        # Who a tree belongs to, asked once per tree when its first bucket
        # arrives: the engine answers from the server's trace owners (a tree
        # nobody claimed is the engine's own work, metered engine-wide only)
        self._attribute = attribute
        # Who a control is, for usage added to one with no request here yet
        # (a listener's own-loop provider calls through the egress proxy)
        self._attribute_control = attribute_control
        self._own_pipes = own_pipes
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
        # What the sink has already posted per resource, so the engine owner's
        # cumulative debit never charges a caller's request a second time
        self._attributed: Dict[str, float] = {}
        # The debit lines an earlier report wrote with a positive amount: a
        # later report brings one to zero by writing a zero replacement
        self._debited: set = set()
        # The task's metrics priced in a resource other than tokens, cumulative
        # like the status's custom tokens: {(metric, resource): amount}. Kept
        # here, not in the status: the status's token fields and total count
        # tokens only, and minutes of video are not tokens
        self._resource_totals: Dict[Tuple[str, str], float] = {}
        # Per rated metric, the line it charges now: (resource, the units the
        # line began at, the units and amount it was last priced at). A rate
        # moved to another resource mid-run starts a new line (its own debit
        # key) at the units the old one was last priced at, so no unit is
        # charged in both resources and none is handed back
        self._segments: Dict[str, Tuple[str, float, float, float]] = {}
        # What a metric's earlier lines carry, per resource, once it moved on:
        # {(metric, resource): amount}, still posted under their own keys
        self._carried: Dict[Tuple[str, str], float] = {}

        # The engine's own CPU, from the node engine's snapshot: its busy CPU
        # (while a pipe was out) and its children's, both running totals in
        # ms, and the highest of each a report has already counted (a total
        # can dip for one read; counting from the highest keeps the dip out)
        self._engine_block: Dict[str, float] = {}
        self._seen_busy_ms: float = 0.0
        self._seen_children_ms: float = 0.0
        # Whether the engine's CPU has its starting point: the first figures
        # received once the pipeline was up. Until then no report charges any
        # CPU (startup is never charged)
        self._cpu_started: bool = False
        # On a shared engine: the child CPU charged to requests directly that
        # the engine's children total has not shown yet, ms
        self._children_ahead_ms: float = 0.0
        # The split timers (ms, the highest seen) of each open tree nobody has
        # claimed yet. With the closed ones waiting in _orphans, they are a
        # request's figures whose payer is not known yet: its child CPU is
        # held out of the split until the claim lands (then charged to that
        # request directly) or the tree is given up
        self._unclaimed: Dict[int, Dict[str, float]] = {}
        # That held child CPU, as the last report counted it
        self._held_children_ms: float = 0.0
        # On a shared engine, per unclaimed tree: the thread CPU and hold
        # already weighed in a split, and the share of the split reserved for
        # it (ms), posted to its control when the claim lands
        self._weighed: Dict[int, Dict[str, float]] = {}
        self._reserved: Dict[int, float] = {}
        # Per unclaimed tree on a shared engine: its child CPU as the reports
        # counted it. What a window held for it (its reserved share and its
        # children's CPU, ms) is noted one of two ways (R238): with no other
        # unclaimed tree in that window, its other parties are the window's
        # controls alone, so each control's part is noted at once, summed per
        # control (_owed: it grows with the controls, not with the reports);
        # beside other unclaimed trees it is noted by window (_held), with the
        # window's parties (_windows), and split when the tree is given up
        self._held_child_counted: Dict[int, float] = {}
        self._owed: Dict[int, Dict[str, float]] = {}
        self._held: Dict[int, Dict[int, float]] = {}
        # The parties of each window where unclaimed trees overlapped, kept
        # while a tree still holds CPU from it, with their weights in that
        # window's split: the controls, and the trees nobody had claimed yet
        # (a tree claimed since counts as its control). A tree given up is
        # split over them (_give_up), whenever their claims land
        self._windows: Dict[int, Dict[str, Dict[Any, float]]] = {}
        self._window_seq: int = 0
        # Per control on this engine: what its requests measured, the weights
        # of its share of a shared engine's CPU. A control that released the
        # engine is dropped once everything it used is posted; the time it
        # ended is kept while a late claim of one of its trees can still
        # arrive, so an entry made again for it is dropped too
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
        # name priced in tokens, each as posted (R235). A shared engine's
        # token fields show these: it has no owner to charge the rest. Usage
        # with no org to charge, and usage posted in another resource (minutes
        # of video, say), is in neither
        self._posted_fields: Dict[str, float] = {}
        self._posted_custom: Dict[str, float] = {}
        # The ops stream, and the health lines the last split found (sent by the report)
        self._ops = ops
        self._health: Optional[Dict[str, float]] = None
        self._unheld: Optional[Dict[str, float]] = None
        # The busy CPU the node engine counted while it held no pipe for a
        # request (a running total in its engine block), as the last report read it
        self._seen_unheld_ms: float = 0.0

        # Process handle, or the runtime's sampler
        self._sampler = sampler
        self._process = psutil.Process(pid) if pid is not None else None

        # CPU core count for normalization
        self._cpu_count = psutil.cpu_count(logical=True) or 1

        # Monitoring control
        self._monitoring_task: Optional[asyncio.Task] = None
        self._stop_monitoring = asyncio.Event()

        # Thread-safe metrics access
        self._metrics_lock = asyncio.Lock()

        # Reference to the task status (Pydantic model, updated in-place)
        self._status = task_status

        # Internal billing accumulators (not exposed to user)
        self._duration_seconds: float = 0.0
        self._sample_count: int = 0
        self._cpu_seconds: float = 0.0
        self._memory_mb_seconds: float = 0.0
        self._gpu_memory_mb_seconds: float = 0.0

        # Raw CPU percent (unnormalized) for billing calculations
        self._cpu_percent_raw: float = 0.0

        # Each child process's running CPU total (seconds) at the previous
        # sample, by pid and start time (a pid the system hands to a new
        # child is a new child), and when that sample was taken (epoch seconds)
        self._child_cpu: Dict[Tuple[int, float], float] = {}
        self._last_child_sample: Optional[float] = None

        # GPU detection using pynvml (required for accurate per-process billing)
        self._gpu_available: bool = False
        self._gpu_count: int = 0
        self._pynvml_available: bool = False
        self._gpu_baseline_memory_mb: list[float] = []  # Baseline memory per GPU at start

        # Periodic billing report tracking (from constants)
        self._report_interval_seconds: float = CONST_BILLING_REPORT_INTERVAL
        self._last_report_time: float = time.time()

        # Track values at last report for delta calculation
        self._last_report_cpu_seconds: float = 0.0
        self._last_report_memory_mb_seconds: float = 0.0
        self._last_report_gpu_memory_mb_seconds: float = 0.0
        self._last_report_tokens_cpu: float = 0.0
        self._last_report_tokens_memory: float = 0.0
        self._last_report_tokens_gpu: float = 0.0
        self._last_report_tokens_gpu_inference: float = 0.0
        self._last_report_tokens_custom: dict[str, float] = {}

        # Billing gate: when True, billing accumulators and token updates are
        # suppressed until set_service_up(True) is called. Resource metrics
        # (peaks, averages) are still tracked so the dashboard shows live usage.
        self._billing_gated: bool = True

        # Subprocess-reported metrics (absolute snapshots from >MET* protocol)
        self._subprocess_counters: dict[str, float] = {}
        self._subprocess_timers: dict[str, float] = {}

        # Detect GPU capabilities using pynvml
        self._detect_gpu()

    def _detect_gpu(self) -> None:
        """
        Detect available NVIDIA GPUs using pynvml.

        Uses NVIDIA Management Library (NVML) to detect GPU count. This is required
        for accurate per-process GPU memory billing. If pynvml is not available or
        no GPUs are found, GPU billing will be disabled for this task.
        """
        try:
            import pynvml

            # Initialize NVML
            pynvml.nvmlInit()

            # Get GPU count
            self._gpu_count = pynvml.nvmlDeviceGetCount()
            self._gpu_available = self._gpu_count > 0
            self._pynvml_available = True

            if self._gpu_available:
                # Get driver version
                driver_version = pynvml.nvmlSystemGetDriverVersion()

                # Capture baseline memory for each GPU (for fallback billing)
                for gpu_index in range(self._gpu_count):
                    try:
                        handle = pynvml.nvmlDeviceGetHandleByIndex(gpu_index)
                        mem_info = pynvml.nvmlDeviceGetMemoryInfo(handle)
                        baseline_mb = float(mem_info.used // (1024 * 1024))
                        self._gpu_baseline_memory_mb.append(baseline_mb)
                    except Exception:
                        self._gpu_baseline_memory_mb.append(0.0)

                # Log GPU detection for debugging
                debug(f'[TaskMetrics] Detected {self._gpu_count} NVIDIA GPU(s) for billing')
                debug(f'[TaskMetrics] NVIDIA Driver Version: {driver_version}')
                debug(f'[TaskMetrics] GPU baseline memory: {self._gpu_baseline_memory_mb} MB')

        except ImportError:
            # pynvml not available - GPU billing will be disabled
            debug('[TaskMetrics] NVidia management library not installed')
            self._gpu_available = False
            self._gpu_count = 0
            self._pynvml_available = False

        except Exception as e:
            # NVML initialization failed - GPU billing will be disabled
            debug(f'[TaskMetrics] GPU detection failed: {e}')
            self._gpu_available = False
            self._gpu_count = 0
            self._pynvml_available = False

    def set_service_up(self, value: bool) -> None:
        """Signal that the pipeline is ready (or no longer ready) to accept data.

        When the pipeline signals serviceUp, billing accumulation begins.
        Resource metrics (peaks, averages) are tracked regardless of this flag.
        The engine's own CPU starts from the first figures received once the
        pipeline is up (``merge_subprocess_metrics``): what it used before,
        starting up, is never charged. A report after the pipeline went down
        still charges what the engine used while it was up.
        """
        if value and self._billing_gated:
            debug('[TaskMetrics] Pipeline ready — billing accumulation started')
        self._billing_gated = not value

    def _sample_cpu_memory(self) -> None:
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

        The dashboard figure includes the children. The raw figure billing
        accumulates (``_cpu_percent_raw``) stays the main process alone, which
        is all it has ever counted, since a child's percentage always read 0.0.
        """
        try:
            # Step 1: the main process
            cpu_percent = self._process.cpu_percent(interval=None)
            mem_info = self._process.memory_info()
            memory_mb = mem_info.rss / (1024 * 1024)  # Resident Set Size

            # Step 2: every child process (recursive), CPU as seconds used since the last sample
            now = time.time()
            last = self._last_child_sample
            child_cpu_seconds = 0.0
            seen: Dict[Tuple[int, float], float] = {}
            try:
                for child in self._process.children(recursive=True):
                    try:
                        times = child.cpu_times()
                        total = (
                            times.user
                            + times.system
                            + getattr(times, 'children_user', 0.0)
                            + getattr(times, 'children_system', 0.0)
                        )
                        created = child.create_time()
                        identity = (child.pid, created)
                        previous = self._child_cpu.get(identity)
                        if previous is not None:
                            child_cpu_seconds += max(0.0, total - previous)
                        elif last is not None and created >= last:
                            # Started since the last sample: all it has used is new
                            child_cpu_seconds += total
                        seen[identity] = total
                        memory_mb += child.memory_info().rss / (1024 * 1024)
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        # Child died or no access - skip it
                        continue
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                # Main process died while getting children
                pass
            self._child_cpu = seen
            self._last_child_sample = now
            child_percent = child_cpu_seconds / (now - last) * 100.0 if last is not None and now > last else 0.0

            # Step 3: normalize to 0-100% by the core count (a raw percent can
            # exceed 100% on a multi-core system)
            tree_percent = cpu_percent + child_percent
            self._status.metrics.cpu_percent = tree_percent / self._cpu_count if self._cpu_count > 0 else tree_percent
            self._status.metrics.cpu_memory_mb = memory_mb

            # Step 4: the raw vCPU figure billing accumulates: the main process alone
            self._cpu_percent_raw = cpu_percent

        except (psutil.NoSuchProcess, psutil.AccessDenied):
            # Process died or no access
            pass

    def _apply_sampler_reading(self, reading: Optional[Tuple[float, int]]) -> None:
        """
        Record one reading from the runtime's sampler, as _sample_cpu_memory does for psutil.

        Args:
            reading: ``(cpu_percent, memory_bytes)``, or None to keep the last values.
        """
        if reading is None:
            return
        cpu_percent, memory_bytes = reading
        self._status.metrics.cpu_percent = cpu_percent / self._cpu_count if self._cpu_count > 0 else cpu_percent
        self._status.metrics.cpu_memory_mb = memory_bytes / (1024 * 1024)
        self._cpu_percent_raw = cpu_percent

    def _sample_gpu(self) -> None:
        """
        Sample current GPU memory usage (per-process tree, across all GPUs).

        Queries all available NVIDIA GPUs using pynvml and sums memory for the main process
        and all its children (recursive). A pipeline may spawn child processes that use GPUs,
        and may use multiple GPUs, so we aggregate memory usage from all GPUs where our
        process tree is found.

        If pynvml is not available or fails, GPU memory is set to 0 (no GPU billing).
        """
        if not self._pynvml_available or self._process is None:
            # No pynvml - GPU billing disabled (warning already logged at init).
            # No local PID (a container) - nothing to match against NVML's processes.
            self._status.metrics.gpu_memory_mb = 0.0
            return

        try:
            import pynvml

            # Build set of PIDs to track (main process + all children)
            pids_to_track = {self.pid}
            try:
                for child in self._process.children(recursive=True):
                    try:
                        pids_to_track.add(child.pid)
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        continue
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                # Main process died while getting children
                pass

            # Query all GPUs and sum memory for our process tree
            total_gpu_memory_mb = 0.0

            for gpu_index in range(self._gpu_count):
                try:
                    # Get handle for this GPU
                    handle = pynvml.nvmlDeviceGetHandleByIndex(gpu_index)
                    compute_procs = pynvml.nvmlDeviceGetComputeRunningProcesses(handle)

                    # Sum per-process memory for our process tree
                    gpu_memory_this_gpu = 0.0
                    found_our_process = False

                    for proc in compute_procs:
                        if proc.pid in pids_to_track:
                            found_our_process = True
                            if proc.usedGpuMemory is not None:
                                # Per-process memory available (Linux, Windows TCC)
                                gpu_memory_this_gpu += float(proc.usedGpuMemory // (1024 * 1024))

                    # If we found our process but got no memory (all returned None)
                    # Check if this is a driver limitation or genuinely zero usage
                    if found_our_process and gpu_memory_this_gpu == 0.0:
                        # Check if ANY process has memory reporting
                        driver_supports_memory = any(p.usedGpuMemory is not None for p in compute_procs)

                        if not driver_supports_memory:
                            # Driver limitation (Windows WDDM) - use fallback
                            if not hasattr(self, '_logged_fallback_billing'):
                                debug('[TaskMetrics] WARNING: Driver does not support per-process GPU memory')
                                debug('[TaskMetrics] Using total GPU memory minus baseline (approximation)')
                                self._logged_fallback_billing = True

                            # Fallback: total GPU memory - baseline
                            mem_info = pynvml.nvmlDeviceGetMemoryInfo(handle)
                            current_total_mb = float(mem_info.used // (1024 * 1024))
                            baseline_mb = (
                                self._gpu_baseline_memory_mb[gpu_index]
                                if gpu_index < len(self._gpu_baseline_memory_mb)
                                else 0.0
                            )
                            gpu_memory_this_gpu = max(0.0, current_total_mb - baseline_mb)
                        # else: driver supports it, our process truly has 0 memory

                    total_gpu_memory_mb += gpu_memory_this_gpu

                except Exception:
                    # This GPU failed, continue to next one
                    continue

            self._status.metrics.gpu_memory_mb = total_gpu_memory_mb

        except Exception as e:
            # NVML sampling failed - log error once but don't crash
            if not hasattr(self, '_logged_sampling_error'):
                debug(f'[TaskMetrics] WARNING: GPU sampling failed: {e}')
                self._logged_sampling_error = True
            self._status.metrics.gpu_memory_mb = 0.0

    def _accumulate_sample(self, interval: float) -> None:
        """
        Accumulate current sample into totals.

        Peaks are always tracked for dashboard visibility. Averages and
        billing accumulators are suppressed until the pipeline signals
        serviceUp (via set_service_up), so users are not charged for
        startup time (model loading, dependency installation).

        Args:
            interval: Time elapsed since last sample (seconds)
        """
        # Track peaks (user-facing — always, regardless of billing gate)
        self._status.metrics.peak_cpu_percent = max(
            self._status.metrics.peak_cpu_percent, self._status.metrics.cpu_percent
        )
        self._status.metrics.peak_cpu_memory_mb = max(
            self._status.metrics.peak_cpu_memory_mb, self._status.metrics.cpu_memory_mb
        )
        self._status.metrics.peak_gpu_memory_mb = max(
            self._status.metrics.peak_gpu_memory_mb, self._status.metrics.gpu_memory_mb
        )

        # Billing accumulators and token updates — only after serviceUp
        if self._billing_gated:
            return

        # Update billing accumulators (internal)
        # Use raw CPU percent (unnormalized) for accurate vCPU-seconds billing
        self._sample_count += 1
        self._duration_seconds += interval
        self._cpu_seconds += self._cpu_percent_raw * interval / 100.0
        self._memory_mb_seconds += self._status.metrics.cpu_memory_mb * interval

        if self._gpu_available:
            self._gpu_memory_mb_seconds += self._status.metrics.gpu_memory_mb * interval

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
        - OS-level resource usage (CPU ms, memory GB-sec, GPU memory GB-sec)
        - Subprocess-reported GPU inference timing (from >MET* protocol, ms)
        - Subprocess-reported timers/counters with matching DB rate keys

        A timer or counter whose rate names another resource (``rate_map``)
        is converted into that resource's units and kept in
        ``_resource_totals``, out of the status's tokens and their total. One
        with no rate is recorded only (the subprocess snapshot) and charged
        nothing.

        A shared engine has no owner to charge what its callers were not: its
        GPU and metered token fields are what was posted to them in tokens, as
        posted (R235), as its CPU field is their shares.
        """
        rates = _billing_rates()

        # OS-level: convert accumulators to rate-table units. Once the node
        # engine reports its own CPU, the figures are what the reports bill:
        # the owner's CPU on a private engine, the callers' shares on a shared
        # one, and no memory (not charged); the psutil sample stays the
        # dashboard's CPU percent only. The owner's ms are priced at today's
        # rate, as its cumulative debit line is; the callers' shares are the
        # tokens they were posted as, each at its own report's rate
        shared_tokens = 0.0
        if 'busy_cpu_ms' in self._engine_block:
            cpu_ms = self._owner_cpu_ms
            shared_tokens = self._shared_cpu_tokens
            memory_gb_sec = 0.0
        else:
            cpu_ms = self._cpu_seconds * 1000.0
            memory_gb_sec = self._memory_mb_seconds / 1024.0

        # OS-level token charges (rate is tokens-per-unit from DB)
        cpu_tokens = cpu_ms * _tokens_per_unit(rates, 'cpu_compute') + shared_tokens
        memory_tokens = memory_gb_sec * _tokens_per_unit(rates, 'cpu_memory')

        # GPU inference tokens (subprocess-reported timer in ms)
        gpu_inference_ms = self._subprocess_timers.get('gpu_compute', 0.0)
        gpu_inference_tokens = gpu_inference_ms * _tokens_per_unit(rates, 'gpu_compute')

        # GPU memory tokens — pro-rated by model size during actual inference
        # only (reported by model server or local-mode wrappers as GB-sec
        # in the 'gpu_memory' timer). Value is already in GB-sec (not ms).
        gpu_memory_gb_sec = self._subprocess_timers.get('gpu_memory', 0.0)
        gpu_memory_tokens = gpu_memory_gb_sec * _tokens_per_unit(rates, 'gpu_memory')

        # Subprocess-reported timers and counters: apply any matching DB rate
        # Skip 'gpu_compute' (already handled above) and 'gpu_memory'
        # (already handled above).
        _handled_timers = {'gpu_compute', 'gpu_memory'}
        custom_tokens: dict[str, float] = {}
        resource_totals: Dict[Tuple[str, str], float] = {}

        def _carry(name: str, resource: str, amount: float) -> None:
            # A line the metric leaves keeps its amount, under its own resource
            if amount:
                self._carried[(name, resource)] = self._carried.get((name, resource), 0.0) + amount

        def _price(name: str, value: float) -> None:
            entry = rates.get(name)
            segment = self._segments.get(name)

            if entry is None:
                # Step 1a: no rate (none, deleted, or 0): recorded, never charged. A
                # line already priced keeps its amount, and the units used meanwhile
                # are never priced later: a rate given again starts from here
                if segment is not None:
                    _carry(name, segment[0], segment[3])
                    self._segments[name] = (segment[0], value, value, 0.0)
            else:
                # Step 1b: the line this rate charges. A rate changed within one
                # resource re-prices the line's units since it began (the run's
                # start, a move, or the end of a spell with no rate) at today's
                # rate, as every cumulative line does. A move to another resource
                # leaves the old line its amount and begins the new one at the
                # units that amount covered, so no unit is charged twice
                resource, per_unit = entry
                if segment is None:
                    begins = 0.0
                elif segment[0] != resource:
                    _carry(name, segment[0], segment[3])
                    begins = segment[2]
                else:
                    begins = segment[1]
                self._segments[name] = (resource, begins, value, max(value - begins, 0.0) * per_unit)

            # Step 2: every line the metric has: what earlier lines carry, and the
            # current one added to its resource's (a rate moved back adds on)
            lines = {
                line_resource: carried for (metric, line_resource), carried in self._carried.items() if metric == name
            }
            if entry is not None:
                resource, _, _, amount = self._segments[name]
                lines[resource] = lines.get(resource, 0.0) + amount
            for line_resource, line_amount in lines.items():
                if line_resource == CONST_TOKEN_RESOURCE:
                    custom_tokens[name] = round(line_amount, 1)
                else:
                    # Another resource's units (minutes of video, say): finer than
                    # a tenth, which is a token's rounding, not a minute's
                    resource_totals[(name, line_resource)] = round(line_amount, 4)

        for timer_name, timer_ms in self._subprocess_timers.items():
            if timer_name in _handled_timers:
                continue
            _price(timer_name, timer_ms)
        for counter_name, counter_value in self._subprocess_counters.items():
            _price(counter_name, counter_value)
        self._resource_totals = resource_totals

        # A shared engine's figures above are every holder's work, posted per
        # request with each amount rounded: it shows what was posted, so a
        # figure no request was charged (2,500 requests at 0.00004 tokens) is
        # never shown as one
        if not self.debit_remainder:
            gpu_inference_tokens = self._posted_fields.get('gpu_inference', 0.0)
            gpu_memory_tokens = self._posted_fields.get('gpu_memory', 0.0)
            custom_tokens = {name: round(tokens, 1) for name, tokens in self._posted_custom.items()}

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
        are kept at their highest instead, like the request trees' figures.

        Args:
            metrics_dict: ``{"timers": {name: ms, ...}, "counters": {name: value, ...}, ...}``
        """
        self._subprocess_timers = {str(k): float(v) for k, v in metrics_dict.get('timers', {}).items()}
        self._subprocess_counters = {str(k): float(v) for k, v in metrics_dict.get('counters', {}).items()}
        engine = metrics_dict.get('engine')
        if engine:
            # Snapshots can arrive out of order: an older one never takes the
            # engine's CPU back down, or a report in between would split the
            # requests' figures (kept at their highest) against CPU the block
            # no longer shows, and the next window's callers would pay for it
            for name, value in engine.items():
                name, value = str(name), float(value)
                self._engine_block[name] = max(value, self._engine_block.get(name, value))
            # The first figures once the pipeline is up are where its CPU
            # starts: all it used before was starting up (node globals loading
            # models, installing dependencies, warming pools), never charged.
            # The node engine sends them at its first object's begin, before
            # any request has worked (taskMetricsObjectBegin)
            if not self._billing_gated and not self._cpu_started:
                self._cpu_started = True
                self._seen_busy_ms = max(self._seen_busy_ms, self._engine_block.get('busy_cpu_ms', 0.0))
                self._seen_children_ms = max(self._seen_children_ms, self._engine_block.get('children_cpu_ms', 0.0))
                self._seen_unheld_ms = max(self._seen_unheld_ms, self._engine_block.get('unheld_busy_ms', 0.0))
        self._merge_traces(metrics_dict.get('traces') or {})
        # After the trees: what they posted is what a shared engine's tokens show
        self._update_tokens()

        # Notify that metrics were updated
        if self._on_update_callback:
            self._on_update_callback()

    def add_control_usage(
        self,
        control_key: str,
        timers: Optional[Dict[str, float]] = None,
        counters: Optional[Dict[str, float]] = None,
    ) -> bool:
        """
        Add usage that does not arrive in the node engine's snapshot to a control (the egress proxy's).

        The next billing report converts it at the rates, as it does a
        request's timers and counters, and posts it under the control's
        paying unit with ``requests=0``. A control this engine has not yet
        seen a request of (a listener whose own loop calls its provider, R90)
        is booked under the control's own attribution (``attribute_control``);
        the usage is dropped only when nobody can say who the control is.

        Args:
            control_key: The control's registry key.
            timers: Milliseconds (or GB-s) per metric name.
            counters: Counts per metric name.

        Returns:
            True when booked; False when dropped (the control is not known).
        """
        control = self._controls.get(control_key)
        if control is None:
            usage = self._attribute_control(control_key) if self._attribute_control is not None else None
            if usage is None:
                debug(f'[TaskMetrics] Usage for control {control_key} dropped: the control is not known')
                return False
            control = self._control(usage)
        for name, value in (timers or {}).items():
            control.timers[name] = control.timers.get(name, 0.0) + float(value)
        for name, value in (counters or {}).items():
            control.counters[name] = control.counters.get(name, 0.0) + float(value)
        return True

    def _control(self, usage: TraceUsage) -> ControlUsage:
        """The control a tree belongs to, recorded with the tree's attribution on its first tree."""
        control = self._controls.get(usage.control_key)
        if control is None:
            control = self._controls[usage.control_key] = ControlUsage(
                attribution=usage, ended=usage.control_key in self._ended
            )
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

    def _prune_controls(self) -> None:
        """
        Forget the controls that released this engine once a report has posted everything they used.

        A long-lived shared engine would otherwise keep one entry per caller
        control it ever served. Called right after ``_bill_cpu``: a control
        with a tree open at that split (``_open_controls``), or usage added
        and not yet posted, stays. The end of a control is remembered while a
        late claim of one of its trees can still land (an orphaned bucket's
        grace, then the closed-tree window), so an entry that claim makes
        again is dropped in turn. Two consequences, both display-only: a
        pruned control that holds the engine again starts its "so far"
        tokens at 0 (everything before was posted), and an entry a claim
        rebuilds after that window is not marked ended, so it stays until the
        engine ends (one small entry; nothing in it is charged twice).
        """
        now = time.time()
        window = CONST_ORPHAN_BUCKET_SECONDS + CONST_CLOSED_TREE_SECONDS
        for key in [key for key, ended in self._ended.items() if now - ended >= window]:
            del self._ended[key]
        # A control a window still names, or a tree still owes a part to, keeps its entry: its part of a tree given
        # up later is not posted yet
        windowed = {key for parties in self._windows.values() for key in parties['controls']}
        windowed.update(key for owed in self._owed.values() for key in owed)
        for key in [
            key
            for key, control in self._controls.items()
            if control.ended
            and key not in self._open_controls
            and key not in windowed
            and not control.timers
            and not control.counters
        ]:
            del self._controls[key]

    @staticmethod
    def _status_tokens(priced: List[Tuple[str, str, float]]) -> Tuple[Dict[str, float], Dict[str, float]]:
        """
        Posted usage as the status token fields it shows in.

        GPU inference and GPU memory show in their own fields, every other
        name priced in tokens under ``custom``. A name posted in another
        resource (minutes of video, say) shows in none: the fields and their
        total count tokens only.

        Args:
            priced: The usage as ``_priced`` converted it for the post.

        Returns:
            ``(fields, custom)``: tokens by status field, and by metered name.
        """
        fields: Dict[str, float] = {}
        custom: Dict[str, float] = {}
        for name, resource, amount in priced:
            if resource != CONST_TOKEN_RESOURCE:
                continue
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

    def _post_cpu_share(self, control: ControlUsage, ms: float, rate: float) -> None:
        """
        Post a control's share of a shared engine's CPU, and count it where the task and the control show it.

        A share the usage sink drops for want of an org is charged to nobody,
        so neither the task's tokens nor the control's status count it (R107).

        Args:
            control: The control charged.
            ms: Its share, in ms.
            rate: The ``cpu_compute`` rate, tokens per ms.
        """
        tokens = ms * rate
        self.usage_sink.post(control.attribution, {'tokens': tokens}, requests=0)
        if has_payer(control.attribution):
            self._shared_cpu_tokens += tokens
            control.shown['cpu_utilization'] = control.shown.get('cpu_utilization', 0.0) + tokens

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
        The CPU the engine used since the last report: its busy CPU and its children's, in ms.

        Returns:
            ``(busy_ms, children_ms)``, or None when the node engine reports no
            busy CPU (an engine that predates the counter): billing then keeps
            the process-tree sample.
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

    def _bill_cpu(self) -> bool:
        """
        Charge the engine's CPU since the last report: all to the owner of a private engine, split on a shared one.

        On a shared engine each control is charged its own child processes'
        CPU, plus a share of the rest in proportion to its requests' thread
        CPU (their hold time when no request measured any). A control with
        no request in the window has no weight and is charged nothing; CPU
        with nobody to split it is charged to nobody. CPU from before the
        pipeline came up (its starting point, ``set_service_up``) is charged
        to nobody either. Usage added with ``add_control_usage`` is posted
        here too, and the health lines (plan 4.4, and the busy window of
        R106) are noted for the report to send.

        Returns:
            True when the engine's CPU was billed from its own figures; False
            when the node engine reports none (billing keeps the sample).
        """
        rate = _tokens_per_unit(_billing_rates(), 'cpu_compute')

        # Step 1: what each control measured since the last report: its closed
        # trees' final figures plus its open trees' running ones (a control
        # with a tree open is never dropped, _prune_controls)
        opened = self._open_totals()
        self._open_controls = set(opened)
        deltas: Dict[str, Dict[str, float]] = {}
        for key, control in self._controls.items():
            running = opened.get(key, {})
            now = {name: control.closed.get(name, 0.0) + running.get(name, 0.0) for name in CONST_SPLIT_TIMERS}
            deltas[key] = {name: now[name] - control.seen.get(name, 0.0) for name in CONST_SPLIT_TIMERS}
            control.seen = now

        # Step 2: usage added from outside the snapshot, at the rates (each
        # metric under the resource its rate names)
        for control in self._controls.values():
            if control.timers or control.counters:
                extra = TraceUsage(
                    control_key=control.attribution.control_key,
                    timers=control.timers,
                    counters={name: int(value) for name, value in control.counters.items()},
                    billing=control.attribution.billing,
                )
                priced = self._priced(extra)
                tokens = self._by_resource(priced)
                if tokens:
                    self.usage_sink.post(control.attribution, tokens, requests=0)
                    self._show(control, extra, priced)
                control.timers, control.counters = {}, {}

        # Step 3: the engine's own CPU since the last report; before its
        # starting point it is startup, taken as seen and never charged
        engine = self._engine_cpu_since_report()
        if engine is None:
            return False
        unheld = self._unheld_since_report()
        if not self._cpu_started:
            return True
        busy, children = engine
        used = busy + children

        # Step 3a: the busy window (R106), a diagnostic only: busy CPU the
        # engine counted while it held no pipe for a request. On an engine
        # whose every pipe is a request's, that is a pipe nobody put back
        # keeping the window open, its idle CPU counted as busy. A listener's
        # or a scan's engine takes pipes of its own, and is not judged
        if not self._own_pipes and unheld > CONST_HEALTH_MIN_UNHELD_MS:
            self._unheld = {'unheldBusyMs': round(unheld, 1), 'engineCpuMs': round(used, 1)}

        # Step 4: how much of it the requests measured (their threads and
        # children), on any engine: a shape that measures little does most of
        # its work where no stopwatch or child link reaches
        direct = sum(max(0.0, delta['cpu_child']) for delta in deltas.values())
        measured = direct + sum(max(0.0, delta['cpu_thread']) for delta in deltas.values())
        if used > CONST_HEALTH_MIN_ENGINE_MS and measured < used * CONST_HEALTH_MIN_MEASURED:
            self._health = {
                'engineCpuMs': round(used, 1),
                'measuredMs': round(measured, 1),
                'measured': round(measured / used, 3),
            }

        # Step 5: one payer (a @spec run, a listener, a scan) takes all of the
        # engine's CPU that counts: its own CPU while at least one pipe was out
        # (rule 4, on a private listener engine too: its connection loop
        # between bindings is not charged) and all of its children's
        if self.debit_remainder:
            self._owner_cpu_ms += used
            return True

        # Step 6: a shared engine: each control's own children directly, the
        # rest by thread-CPU share (hold-time share when none was measured).
        # The rest is the busy CPU and the children's CPU no request was
        # charged directly. A child's CPU can reach its request's figures
        # before the engine's children total (read at most once a second):
        # what the requests were charged ahead of the total is carried and
        # taken off the children's CPU of the reports to come, so the split
        # never charges it again, and never takes it off the busy CPU. The
        # children of a tree nobody has claimed yet are a request's too: their
        # CPU is held out until the claim lands, when it is charged directly
        # and leaves what is held, or the tree is given up (the engine's own
        # work, charged to the callers of the windows it ran in: _give_up)
        trees = self._unclaimed_trees()
        held_children = sum(timers.get('cpu_child', 0.0) for timers in trees.values())
        unlinked = children - direct - (held_children - self._held_children_ms) - self._children_ahead_ms
        self._held_children_ms = held_children
        self._children_ahead_ms = max(0.0, -unlinked)
        rest = busy + max(0.0, unlinked)
        # A tree nobody has claimed yet weighs in the split like a control,
        # by what it measured since it was last weighed: its share is
        # reserved, posted to its control when the claim lands
        # (_settle_claim), or charged to this window's callers when the tree
        # is given up (_give_up). Its child CPU held this window is counted
        # the same way
        tree_deltas: Dict[int, Dict[str, float]] = {}
        tree_children: Dict[int, float] = {}
        for trace_id, timers in trees.items():
            weighed = self._weighed.setdefault(trace_id, {})
            tree_deltas[trace_id] = {
                name: max(0.0, timers.get(name, 0.0) - weighed.get(name, 0.0)) for name in ('cpu_thread', 'hold_time')
            }
            for name in ('cpu_thread', 'hold_time'):
                weighed[name] = max(weighed.get(name, 0.0), timers.get(name, 0.0))
            counted = self._held_child_counted.get(trace_id, 0.0)
            tree_children[trace_id] = max(0.0, timers.get('cpu_child', 0.0) - counted)
            self._held_child_counted[trace_id] = max(counted, timers.get('cpu_child', 0.0))
        weights = {key: max(0.0, delta['cpu_thread']) for key, delta in deltas.items()}
        tree_weights = {trace_id: delta['cpu_thread'] for trace_id, delta in tree_deltas.items()}
        if sum(weights.values()) + sum(tree_weights.values()) <= 0:
            weights = {key: max(0.0, delta['hold_time']) for key, delta in deltas.items()}
            tree_weights = {trace_id: delta['hold_time'] for trace_id, delta in tree_deltas.items()}
        total_weight = sum(weights.values()) + sum(tree_weights.values())
        for key, delta in deltas.items():
            ms = max(0.0, delta['cpu_child']) + (rest * weights[key] / total_weight if total_weight > 0 else 0.0)
            if ms > 0 and rate > 0:
                self._post_cpu_share(self._controls[key], ms, rate)
        # What each tree holds from this window (its reserved share and its children's CPU): a tree given up is
        # the engine's own work, split over the other parties of the windows it ran in (_give_up), never over a
        # later window's. With no other unclaimed tree weighed here those parties are this window's controls
        # alone and never change, so each control's part is noted now, summed per control (_owed); beside other
        # unclaimed trees, whose claims may land later, it is noted by window with the window's parties (R238)
        self._window_seq += 1
        window = self._window_seq
        controls = {key: weight for key, weight in weights.items() if weight > 0}
        weighed = {trace_id: weight for trace_id, weight in tree_weights.items() if weight > 0}
        control_total = sum(controls.values())
        noted = False
        for trace_id, weight in tree_weights.items():
            share = rest * weight / total_weight if weight > 0 and total_weight > 0 else 0.0
            if share > 0:
                self._reserved[trace_id] = self._reserved.get(trace_id, 0.0) + share
            held = share + tree_children.get(trace_id, 0.0)
            if held <= 0:
                continue
            if any(other != trace_id for other in weighed):
                self._held.setdefault(trace_id, {})[window] = held
                noted = True
            elif control_total > 0:
                owed = self._owed.setdefault(trace_id, {})
                for key, control_weight in controls.items():
                    owed[key] = owed.get(key, 0.0) + held * control_weight / control_total
        if noted:
            self._windows[window] = {'controls': controls, 'trees': weighed}
        return True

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
            # Tokens keep their tenth; another resource's units keep the
            # precision _update_tokens gave them
            places = 1 if resource == CONST_TOKEN_RESOURCE else 4
            out.append((resource, description, round(amount - taken, places)))
        return out

    async def _report_to_billing_system(self) -> None:
        """
        Write cumulative token usage to the credit ledger via ``account.apply_debit()``.

        Called every ``CONST_BILLING_REPORT_INTERVAL`` seconds and once on
        task completion.  Each line gets its own UPSERT row keyed on
        ``task:{run}:{line}`` (a token line's name; another resource's line
        adds ``:{resource}``) — the amount is the cumulative total
        (not an incremental delta), so repeated calls update the row in-place.

        In OSS mode (no SaaS extension), ``account.apply_debit()`` is a no-op.
        """
        # ── The engine's CPU since the last report ──────────────────────
        # Charged from the node engine's own figures: all of it to a private
        # engine's owner (the line below), split across the controls of a
        # shared one (posted to their usage rows here)
        try:
            from_engine = self._bill_cpu()
            # Everything a control that released the engine used is posted
            # now: its entry goes (never after a split that failed part way)
            self._prune_controls()
        except Exception as e:
            error(f'[TaskMetrics] Error splitting the engine CPU: {e}')
            from_engine = False

        # ── The task's tokens, as this report billed them ───────────────
        # The split moved the billed CPU: the status, the debit's context and
        # the final audit read the tokens, so they catch up now rather than
        # at the next snapshot or sample, which the final report never gets
        if from_engine:
            try:
                self._update_tokens()
            except Exception as e:
                error(f'[TaskMetrics] Error updating the task tokens: {e}')

        # ── The health lines (plan 4.4; the busy window, R106) ──────────
        health, self._health = self._health, None
        unheld, self._unheld = self._unheld, None
        for kind, line in (('cpu_measured', health), ('cpu_busy_unheld', unheld)):
            if line is not None and self._ops is not None:
                try:
                    await self._ops(kind, line)
                except Exception as e:
                    error(f'[TaskMetrics] Error sending the CPU health line {kind}: {e}')

        # ── Build cumulative totals per line ────────────────────────────
        # All values are already converted by _update_tokens(). Each entry is
        # (resource_bucket, description, amount). Infrastructure metrics (cpu,
        # gpu) bill against 'tokens'; a custom timer or counter bills against
        # the resource its rate names ('tokens' for a plain rate), under its
        # own name. Memory is not charged; a metric with no rate has no line.
        if from_engine:
            owner_cpu = round(self._owner_cpu_ms * _tokens_per_unit(_billing_rates(), 'cpu_compute'), 1)
        else:
            owner_cpu = self._status.tokens.cpu_utilization
        token_totals: list[tuple[str, str, float]] = [
            (CONST_TOKEN_RESOURCE, 'gpu_memory', self._status.tokens.gpu_memory),
            (CONST_TOKEN_RESOURCE, 'gpu_inference', self._status.tokens.gpu_inference),
        ]
        # A custom metric's name is its line's description (and debit key)
        for counter_name, counter_tokens in self._status.tokens.custom.items():
            token_totals.append((CONST_TOKEN_RESOURCE, counter_name, counter_tokens))
        # Priced in another resource: that resource's line, never in the token total
        for (metric, resource), units in self._resource_totals.items():
            token_totals.append((resource, metric, units))
        # A caller's request is charged once: what the usage sink posted to the
        # callers' usage rows (hold time, bytes, the trees' GPU time, media
        # length) comes off the engine owner's cumulative debit, per resource
        # (dashboard totals above stay engine-wide). The CPU line is the
        # owner's whole: no request's row carries the CPU of an engine with an
        # owner, so the requests' tokens, which share its 'tokens' resource,
        # come off the GPU and custom token lines only
        token_totals = [(CONST_TOKEN_RESOURCE, 'cpu_utilization', owner_cpu)] + self._less_attributed(token_totals)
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
        self._last_report_gpu_memory_mb_seconds = self._gpu_memory_mb_seconds
        self._last_report_tokens_cpu = self._status.tokens.cpu_utilization
        self._last_report_tokens_memory = self._status.tokens.cpu_memory
        self._last_report_tokens_gpu = self._status.tokens.gpu_memory

        # ── Write to ledger via account.apply_debit() ────────────────────
        # The account singleton dispatches to the SaaS implementation (UPSERT
        # into credit_ledger) or the OSS no-op depending on the active edition.
        # A SHARED engine writes NO owner debit: it has no single owner. Its
        # CPU was split across its controls above (each one's own child
        # processes, then the rest by thread-CPU share), and each request's
        # GPU rides its own usage row (plan 8.3). What no control can carry
        # (CPU in a window no request ran in) is charged to nobody.
        if not self.debit_remainder or not self.org_id or not token_totals:
            return

        try:
            from ai.account import account

            context = {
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
            for resource, description, amount in token_totals:
                # A token line is keyed by its name, as it always was; another
                # resource's by its name and resource, so a metric whose rate
                # moved resources never writes one resource's total over the
                # other's under one key (150 tokens, then 2.5 minutes of audio)
                line = description if resource == CONST_TOKEN_RESOURCE else f'{description}:{resource}'
                # A line attribution brought to zero still REPLACES the row an
                # earlier report wrote, else the owner keeps paying what the
                # caller was charged meanwhile
                if amount <= 0 and line not in self._debited:
                    continue
                idem_key = f'task:{self.billing_run_id}:{line}'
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
                # Bookkept only once the write is through: a zero replacement
                # that failed stays eligible for the next report
                if amount > 0:
                    self._debited.add(line)
                else:
                    self._debited.discard(line)
        except Exception as e:
            # Unbilled usage until the next report replaces the row: an operator must see it
            error(f'[TaskMetrics] Error writing to billing ledger: {e}')

    async def _monitoring_loop(self) -> None:
        """
        Background monitoring loop.

        Samples CPU, memory, and GPU metrics at configured interval until
        stop signal is received. Updates are written directly into the
        status metrics dict and protected by metrics lock.
        """
        last_sample_time = time.time()

        # Initial CPU sample (requires two samples for percentage)
        if self._process is not None:
            try:
                self._process.cpu_percent(interval=None)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                return

        # Wait one interval before first real sample
        await asyncio.sleep(self.sample_interval)

        while not self._stop_monitoring.is_set():
            current_time = time.time()

            try:
                # A runtime's sampler can take a second; read it before taking the lock
                reading = await self._sampler.sample() if self._sampler is not None else None
                # The interval ends when the reading arrives, so the read itself is counted
                current_time = time.time()
                interval = current_time - last_sample_time

                async with self._metrics_lock:
                    # Sample current metrics
                    if self._sampler is not None:
                        self._apply_sampler_reading(reading)
                    else:
                        self._sample_cpu_memory()
                    self._sample_gpu()

                    # Accumulate into totals; a sampler with no reading left the last
                    # values in place, which are not billed again
                    if self._sampler is None or reading is not None:
                        self._accumulate_sample(interval)

                    # Check if 5 minutes have elapsed since last billing report
                    time_since_last_report = current_time - self._last_report_time
                    if time_since_last_report >= self._report_interval_seconds:
                        try:
                            await self._report_to_billing_system()
                            await self.usage_sink.flush()
                            self._last_report_time = current_time
                        except Exception as e:
                            # Log error but don't crash monitoring loop
                            debug(f'[TaskMetrics] Error sending billing report: {e}')
                            # Still update report time to avoid continuous retry
                            self._last_report_time = current_time

                last_sample_time = current_time

                # Notify that metrics were updated
                if self._on_update_callback:
                    self._on_update_callback()
            except Exception as e:
                # Catch any unexpected errors to keep monitoring loop alive
                debug(f'[TaskMetrics] Error in monitoring loop: {e}')
                last_sample_time = current_time  # Still update time to avoid tight loop

            # Wait for next sample
            try:
                await asyncio.wait_for(self._stop_monitoring.wait(), timeout=self.sample_interval)
                break  # Stop signal received
            except asyncio.TimeoutError:
                continue  # Continue monitoring

    def _merge_traces(self, traces: Dict[str, Dict[str, Any]]) -> None:
        """
        Take the snapshot's per-tree buckets: cumulative while a tree is open, final when it closed.

        A closed tree is converted to tokens at the rates and posted to the
        usage sink as one request of its paying unit (plan 8.2), then dropped.

        Args:
            traces: ``{traceId: {'timers', 'counters', 'closed'}}`` from the engine.
        """
        self._adopt_orphans()
        for raw_id, bucket in traces.items():
            try:
                trace_id = int(raw_id)
            except (TypeError, ValueError):
                continue
            if self._take_bucket(trace_id, bucket):
                self._unclaimed.pop(trace_id, None)
            elif bucket.get('closed'):
                # Nobody has claimed the tree yet: a closed bucket waits for
                # the claim (a borrowed tool pipe's arrives with the tool
                # response)
                self._orphans[trace_id] = (bucket, time.time())
                self._unclaimed.pop(trace_id, None)
            elif trace_id not in self._orphans:
                # An open one comes again with the next snapshot; until then
                # its figures so far are kept, at their highest
                timers = bucket.get('timers') or {}
                held = self._unclaimed.setdefault(trace_id, {})
                for name in CONST_SPLIT_TIMERS:
                    held[name] = max(float(timers.get(name, 0.0)), held.get(name, 0.0))

    def _unclaimed_trees(self) -> Dict[int, Dict[str, float]]:
        """
        The split timers of the trees nobody has claimed yet, open or closed: a request's figures, its payer not yet known.

        Returns:
            ``{traceId: {timer: ms}}``.
        """
        trees = {trace_id: dict(held) for trace_id, held in self._unclaimed.items()}
        for trace_id, (bucket, _arrived) in self._orphans.items():
            timers = bucket.get('timers') or {}
            trees[trace_id] = {name: float(timers.get(name, 0.0)) for name in CONST_SPLIT_TIMERS}
        return trees

    def _settle_claim(self, trace_id: int, control: ControlUsage, key: str) -> None:
        """
        A tree's claim landed: post its reserved share to its control, and never weigh what was weighed again.

        In every window it ran in, it is its control from now on: a tree of
        that window given up later is split with that control (_give_up).

        Args:
            trace_id: The engine's bare traceId.
            control: The control that claimed it.
            key: That control's key.
        """
        # Its totals now count with its control's: what earlier splits
        # already weighed for it is counted as seen, so it is not weighed twice
        for name, ms in (self._weighed.pop(trace_id, None) or {}).items():
            control.seen[name] = control.seen.get(name, 0.0) + ms
        self._held.pop(trace_id, None)
        self._owed.pop(trace_id, None)
        self._held_child_counted.pop(trace_id, None)
        for parties in self._windows.values():
            weight = parties['trees'].pop(trace_id, None)
            if weight is not None:
                parties['controls'][key] = parties['controls'].get(key, 0.0) + weight
        self._forget_windows()
        reserved = self._reserved.pop(trace_id, 0.0)
        if reserved <= 0:
            return
        # At the rate in force now, not the windows' it was reserved in
        rate = _tokens_per_unit(_billing_rates(), 'cpu_compute')
        if rate > 0:
            self._post_cpu_share(control, reserved, rate)

    def _give_up(self, trace_id: int) -> None:
        """
        Nobody will claim a tree: it is the engine's own work, split over the other parties of the windows it ran in.

        What each window held for it (the share reserved for it and its
        children's CPU) is split over that window's other parties by their
        weights in that window (_bill_cpu), never over a later window's, whose
        parties were not there. A control is charged its part now. A tree
        nobody has claimed yet takes its part into its reserved share (its
        claimer pays it) and into what that window holds for it (split again
        if it is given up too). A tree claimed since counts as its control
        (_settle_claim), so when a claim lands does not change who pays. A
        window with no other party charges it to nobody, as _bill_cpu charges
        CPU with nobody to split it. Its children's CPU leaves the held total
        without coming back as CPU no request was charged.

        Args:
            trace_id: The engine's bare traceId.
        """
        # Step 1: what was held for it, and its place in the held child total and in every window, go
        self._reserved.pop(trace_id, None)
        self._weighed.pop(trace_id, None)
        self._held_children_ms = max(0.0, self._held_children_ms - self._held_child_counted.pop(trace_id, 0.0))
        held = self._held.pop(trace_id, None) or {}
        for parties in self._windows.values():
            parties['trees'].pop(trace_id, None)
        # A late copy of its bucket is a copy of a tree already settled: never taken, so never billed again
        self._remember_closed(trace_id)

        # Step 2: what its windows alone with controls noted they owe, then each overlapping window's part split
        # over its other parties: the controls' parts owed now, the trees' carried
        owed: Dict[str, float] = dict(self._owed.pop(trace_id, None) or {})
        for window, ms in held.items():
            parties = self._windows.get(window)
            total = sum(parties['controls'].values()) + sum(parties['trees'].values()) if parties else 0.0
            if ms <= 0 or total <= 0:
                continue
            for key, weight in parties['controls'].items():
                owed[key] = owed.get(key, 0.0) + ms * weight / total
            for other, weight in parties['trees'].items():
                part = ms * weight / total
                self._reserved[other] = self._reserved.get(other, 0.0) + part
                carried = self._held.setdefault(other, {})
                carried[window] = carried.get(window, 0.0) + part
        self._forget_windows()

        # Step 3: the controls are charged their parts, at the rate in force now (not the window's: a rate that
        # changed since moves only this late part, as a claim's reserved share does in _settle_claim)
        if not owed:
            return
        rate = _tokens_per_unit(_billing_rates(), 'cpu_compute')
        if rate <= 0:
            return
        for key, ms in owed.items():
            if ms > 0:
                self._post_cpu_share(self._controls[key], ms, rate)

    def _forget_windows(self) -> None:
        """Forget the windows no unclaimed tree holds CPU from any more."""
        held = {window for windows in self._held.values() for window in windows}
        for window in [window for window in self._windows if window not in held]:
            del self._windows[window]

    def _take_bucket(self, trace_id: int, bucket: Dict[str, Any]) -> bool:
        """
        Merge one tree's bucket into its accumulator; post and drop it when closed.

        Args:
            trace_id: The engine's bare traceId.
            bucket: ``{'timers', 'counters', 'closed'}``.

        Returns:
            False when the tree has no owner yet (nothing taken); True when
            taken, or when the tree already closed (a late copy, ignored).
        """
        # Its final figures are already taken: this is an older copy, built
        # before the close and sent after it (snapshots have several
        # writers). Taken, it would open the tree again, and its figures would
        # join its control's split on top of the final ones
        if trace_id in self._closed_trees:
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
        timers = {str(k): float(v) for k, v in (bucket.get('timers') or {}).items()}
        counters = {str(k): int(v) for k, v in (bucket.get('counters') or {}).items()}
        usage.timers = {k: max(timers.get(k, 0.0), float(usage.timers.get(k, 0.0))) for k in {*timers, *usage.timers}}
        usage.counters = {
            k: max(counters.get(k, 0), int(usage.counters.get(k, 0))) for k in {*counters, *usage.counters}
        }
        control = self._control(usage)
        if claimed:
            self._settle_claim(trace_id, control, usage.control_key)
        if bucket.get('closed'):
            priced = self._priced(usage)
            tokens = self._by_resource(priced)
            self.usage_sink.post(usage, tokens)
            self._show(control, usage, priced)
            for resource, amount in tokens.items():
                self._attributed[resource] = self._attributed.get(resource, 0.0) + float(amount)
            # Its final split figures stay with its control for the reports to come
            for name in CONST_SPLIT_TIMERS:
                control.closed[name] = control.closed.get(name, 0.0) + float(usage.timers.get(name, 0.0))
            self.traces.pop(trace_id, None)
            self._remember_closed(trace_id)
        return True

    def _remember_closed(self, trace_id: int) -> None:
        """Remember a tree that is done (taken closed, or given up) while a late copy could still arrive; forget older ones."""
        now = time.time()
        self._closed_trees.add(trace_id)
        self._closed_order.append((now, trace_id))
        while now - self._closed_order[0][0] >= CONST_CLOSED_TREE_SECONDS:
            self._closed_trees.discard(self._closed_order.popleft()[1])

    def _adopt_orphans(self) -> None:
        """Attribute the closed buckets that arrived before their claim; drop those past the grace."""
        if not self._orphans:
            return
        now = time.time()
        for trace_id, (bucket, arrived) in list(self._orphans.items()):
            if self._take_bucket(trace_id, bucket):
                self._orphans.pop(trace_id, None)
            elif now - arrived > CONST_ORPHAN_BUCKET_SECONDS:
                self._orphans.pop(trace_id, None)
                self._give_up(trace_id)

    def tokens_for(self, usage: TraceUsage) -> Dict[str, float]:
        """
        One tree's usage as an amount per resource, at the current rates.

        The same conversion ``_update_tokens`` applies engine-wide: a timer
        or counter bills only against a ``metrics_conversions`` row of its
        own name, under the resource that rate names (``rate_map``): a plain
        rate, and every GPU rate, under ``tokens``; a rate naming another
        resource (minutes of video, say) under that resource, in its units.
        A metric with no rate is not charged. Each metric's amount is rounded
        to 4 places before the sum (``_priced``), as the status shows it.

        Args:
            usage: The tree's accumulator.

        Returns:
            ``{resource: amount}`` with only positive entries.
        """
        return self._by_resource(self._priced(usage))

    @staticmethod
    def _priced(usage: TraceUsage) -> List[Tuple[str, str, float]]:
        """
        Each metered name of one usage at the current rates, in the resource its rate names, rounded as it is posted.

        The one conversion behind both the post (``tokens_for``) and what the
        status shows of it (``_show``), so a status never shows an amount no
        post carried (R235): each name's amount is rounded to 4 places, and
        one that rounds to nothing is charged nothing and shown nowhere. A
        name is priced in the resource ``rate_map`` reads for it: ``tokens``
        for a plain rate (every GPU rate is one), another resource's own
        units (minutes of video, say) for a rate that names it. A name with
        no rate is not priced: never posted, never shown.

        Args:
            usage: The tree's accumulator, or the usage added to a control.

        Returns:
            ``[(name, resource, amount)]``, every amount positive.
        """
        rates = _billing_rates()
        priced: List[Tuple[str, str, float]] = []

        def _add(name: str, value: float) -> None:
            entry = rates.get(name)
            if entry is None:
                return
            resource, per_unit = entry
            amount = round(float(value) * per_unit, 4)
            if amount > 0:
                priced.append((name, resource, amount))

        for name, ms in usage.timers.items():
            _add(name, ms)
        for name, count in usage.counters.items():
            _add(name, count)
        return priced

    @staticmethod
    def _by_resource(priced: List[Tuple[str, str, float]]) -> Dict[str, float]:
        """
        The amount posted per resource: the sum of its names' rounded amounts.

        Args:
            priced: ``_priced``'s list.

        Returns:
            ``{resource: amount}``: tokens under ``tokens``, another
            resource's own units under its own key.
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
            self._last_report_gpu_memory_mb_seconds = 0.0
            self._last_report_tokens_cpu = 0.0
            self._last_report_tokens_memory = 0.0
            self._last_report_tokens_gpu = 0.0
            self._last_report_tokens_gpu_inference = 0.0
            self._last_report_tokens_custom = {}

            # The posted totals a shared engine's status shows (R235) belong
            # to the session they were posted in
            self._posted_fields = {}
            self._posted_custom = {}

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
            self._resource_totals = {}
            self._segments = {}
            self._carried = {}

            # Start monitoring
            self._stop_monitoring.clear()
            self._monitoring_task = asyncio.create_task(self._monitoring_loop())

    async def stop_monitoring(self) -> None:
        """
        Stop background metrics collection.

        Signals the monitoring task to stop and waits for it to complete.
        Sends a final billing report for any remaining incremental usage.
        All metrics and tokens are preserved until start_monitoring() is called again.
        """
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

        # Send final billing report on shutdown (captures any remaining incremental
        # usage), and the last request increments with it
        async with self._metrics_lock:
            # A closed bucket still waiting for its claim is attributed now,
            # before the owner's final report subtracts it
            self._adopt_orphans()
            # No claim can land after the final report: a tree still unclaimed
            # is the engine's own work, and the child CPU held and the share
            # reserved for it go to the callers of the windows it ran in
            for trace_id in {*self._orphans, *self._unclaimed}:
                self._give_up(trace_id)
            self._orphans.clear()
            self._unclaimed.clear()
            await self._report_to_billing_system()
            await self.usage_sink.flush()

        # Audit the final frozen usage totals for this task
        await self._audit_task_usage()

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
