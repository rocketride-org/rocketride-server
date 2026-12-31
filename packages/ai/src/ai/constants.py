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
RocketRide AI Configuration Constants.

Global configuration values for metrics, billing, and system tuning.
"""

import os
import sys

# =============================================================================
# Task data
# =============================================================================

# Every task's paths.base: <engine dir>/../data, which is /opt/data in the image.
CONST_TASK_DATA_PATH = os.path.abspath(os.path.join(os.path.dirname(sys.executable), '..', 'data'))

# The launch line: one JSON line the server writes to the
# engine's stdin at spawn, carrying what the task file must not (the egress
# token, a private engine's env values). Its JSON text, the newline not
# counted, is at most this many bytes: a line over it refuses the start. An
# env holds only the names the spec references (keys, prompts, PEM
# certificates), so 1 MiB is far above a real one. The engine
# (engLib/launch/launch.hpp) holds the same cap: a change to one is a change
# to both.
CONST_LAUNCH_LINE_MAX_BYTES = 1024 * 1024

# How long an engine started with --launch-line waits for the line on its
# stdin before it refuses to run. The server writes it right after spawn, so
# only a server that never writes it is waited on this long. The engine
# (engLib/launch/launch.hpp) holds the same value.
CONST_LAUNCH_LINE_TIMEOUT_MS = 10_000

# =============================================================================
# Metrics Sampling and Reporting Intervals
# =============================================================================
CONST_METRICS_SAMPLE_INTERVAL = 0.25  # seconds between metric samples (250ms)
CONST_BILLING_REPORT_INTERVAL = 15.0  # seconds between billing reports (15 seconds)
CONST_ENGINE_SNAPSHOT_INTERVAL = 5.0  # seconds between a node engine's snapshots while a request is open (split lag)
CONST_METRICS_STOP_TIMEOUT = 5.0  # seconds to wait for metrics monitoring to stop gracefully
CONST_METRICS_CLOSING_TIMEOUT = 5.0  # seconds a last CPU reading may take when a task ends (the end waits for it)
CONST_METRICS_SIGNAL_WAIT = 1.0  # seconds a stop signal waits for the CPU reading before it (the reading goes on)
CONST_METRICS_WINDOW_WAIT = 1.0  # seconds a task's last CPU total then waits for the figure measured outside it
# Usage the ledger could not write is retried with a backoff, never dropped: the longest wait between two
# retries during an outage (the waits double from one billing report interval up to this)
CONST_USAGE_RETRY_MAX_SECONDS = 300.0
# How long an engine's end waits for its last usage writes before it hands what is unwritten to the server
# process's carrier, which keeps retrying it
CONST_USAGE_FINAL_FLUSH_SECONDS = 5.0

# =============================================================================
# Billing API Configuration
# =============================================================================
CONST_BILLING_API_TIMEOUT = 10.0  # seconds timeout for HTTP requests to billing API

# Billing rates are loaded from the metrics_conversions DB table at startup
# and cached in Account._billing_rates. See Account.get_billing_rates().
# Admins manage rates via the Billing Rates page in the admin UI.

# =============================================================================
# Metric Figure Bounds
# =============================================================================
# One pair of bounds for both ends of a snapshot: the engine holds every
# figure it books at them (ai.web.metrics), and the task server takes no
# snapshot figure above them (ai.modules.task.task_metrics).

# The most a timer (ms) may book at once or hold in all: about 31 years. A
# larger figure is held at this bound, so no sum ever reaches infinity
CONST_TIMER_MAX = 1e12

# The most a counter may book at once or hold in all, and the largest whole
# number an event may hold: the largest integer a JSON reader keeps exactly.
# The engine writes each snapshot as JSON with 64-bit integers, so a larger
# one would stop every snapshot after it
CONST_COUNTER_MAX = 2**53

# =============================================================================
# Task Engine Configuration
# =============================================================================
CONST_DEFAULT_MAX_THREADS = 64  # default thread pool size for task execution
# The engine argument that asks for an isolated run: an engine of the caller's own, on the caller's threads and
# args. Passed on to the engine with the rest of the call's args
CONST_ISOLATED_ARG = '--isolated'
CONST_CANCEL_WAIT_TIMEOUT_SECONDS = 5  # seconds to wait for graceful task cancellation
CONST_STOP_WAIT_TIMEOUT = 30.0  # seconds TaskEngine.stop_task waits after its signals; then it lets go of the task
# The reason of a run the server's own stop ended, and of the TASK_ENGINE_UNAVAILABLE that refuses a start meanwhile
CONST_SHUTDOWN_REASON = 'shutdown'
CONST_STATUS_UPDATE_FREQ = 1.0  # seconds between status broadcast updates
CONST_MAX_READY_TIME = 5 * 60  # seconds to wait for task to become ready
CONST_READY_POLL_INTERVAL = 0.250  # seconds between readiness checks
CONST_SUBPROCESS_BUFFER_LIMIT = 16 * 1024 * 1024  # bytes for subprocess stdin/stdout/stderr buffers (16MB)
CONST_STATUS_UPDATE_CANCEL_TIMEOUT = 2.0  # seconds to wait for status update task cancellation
CONST_FAILURE_RECORD_TIMEOUT = 10.0  # seconds a shared engine's teardown waits for its deployment failure record
CONST_STATUS_HISTORY_LIMIT = 1000  # max error/warning messages retained per task in memory (was 50; see #1414)
# Characters of one message the task status keeps (each error and warning, the status line): a normal traceback is
# kept whole, a longer message keeps its beginning and its end around a marker naming how many characters were cut.
# The whole status rides on every status event and into the run log, so an uncapped message is sent again each time
CONST_STATUS_MESSAGE_CHARS = 8 * 1024
CONST_DEFAULT_TTL = 15 * 60  # default time-to-live for idle tasks in seconds (15 minutes)
CONST_ENGINE_IDLE_TTL = 15 * 60  # seconds an engine runs with no activity before it stops (policy default, 15 minutes)
# A hosted engine that runs published custom nodes (TaskEngine.limited): it holds a container of its own, so it is freed sooner
CONST_CUSTOM_NODE_IDLE_TTL = 5 * 60  # seconds it runs with no activity before it stops (5 minutes)
CONST_CUSTOM_NODE_REQUEST_TIMEOUT = 60 * 60  # seconds one request may run on it (1 hour, as its refusal says)
# bytes of one message it may send the server, and of those being handled before the next is read (32MB)
CONST_CUSTOM_NODE_WS_MAX_SIZE = 32 * 1024 * 1024
CONST_CUSTOM_NODE_WS_MESSAGES_PER_SECOND = 1000  # messages the server takes from it, on average
CONST_CUSTOM_NODE_WS_BURST_SECONDS = 2  # how many seconds' worth of them it may send at once
CONST_CUSTOM_NODE_WS_MAX_WAITING = 64  # messages being handled before the next is read
CONST_CUSTOM_NODE_WS_MAX_QUEUE = 1  # messages read from the socket ahead of the one being taken
CONST_CUSTOM_NODE_MAX_LIFETIME = 24 * 60 * 60  # seconds its container may live, by default (24 hours)
CONST_CUSTOM_NODE_MAX = 10  # how many run at once on the hosted engine; RR_CUSTOM_NODE_MAX
CONST_CUSTOM_NODE_RESERVED = 3  # how many of those only an org with priority takes; RR_CUSTOM_NODE_RESERVED
# A container of its own for one custom node and one caller (a box). Each number is a default: the variable named
# beside it replaces it. docs: operate/self-hosting/task-containers.md
CONST_NODE_BOX_MEMORY = '1g'  # RR_NODE_BOX_MEMORY
CONST_NODE_BOX_CPUS = '1'  # RR_NODE_BOX_CPUS
CONST_NODE_BOX_PIDS = 1024  # processes and threads; RR_NODE_BOX_PIDS
CONST_NODE_BOX_SCRATCH = '1g'  # the one folder it may write to; RR_NODE_BOX_SCRATCH
CONST_NODE_BOX_READY = 0  # empty ones kept waiting for a caller (hosted: 3); RR_NODE_BOX_READY
CONST_NODE_BOX_READY_SECONDS = 600  # how long one waits before it ends; RR_NODE_BOX_READY_SECONDS
CONST_NODE_BOX_IDLE = 60  # seconds one is kept after its last open request; RR_NODE_BOX_IDLE
CONST_NODE_BOX_MAX_LIFETIME = 4 * 60 * 60  # seconds one may live; RR_NODE_BOX_MAX_LIFETIME
CONST_NODE_BOX_START_TIMEOUT = 180  # seconds one may take to start; RR_NODE_BOX_START_TIMEOUT
CONST_NODE_BOX_MAX = 20  # how many run for callers at once on this server; RR_NODE_BOX_MAX
CONST_NODE_BOX_FREE_MAX = 5  # how many of those the orgs without priority share; RR_NODE_BOX_FREE_MAX
CONST_NODE_BOX_MAX_OUTPUT = 32 * 1024 * 1024  # bytes of one message it may send the engine; RR_NODE_BOX_MAX_OUTPUT
# bytes one request may take out of it, counted again from each object it opens; RR_NODE_BOX_MAX_REQUEST_OUTPUT
CONST_NODE_BOX_MAX_REQUEST_OUTPUT = 32 * 1024 * 1024
CONST_NODE_BOX_LOG_BYTES = 256 * 1024  # bytes of its output kept in the run's log; RR_NODE_BOX_LOG_BYTES
# The refusals of a start that a later try may not meet, and the seconds until a schedule or a listener tries again
CONST_CUSTOM_NODE_RETRY_REASONS = ('custom_node_slots', 'custom_node_start_failed')
CONST_CUSTOM_NODE_RETRY_SECONDS = 60.0
CONST_ENGINE_RESTART_BACKOFF = 5.0  # seconds before a crashed listener engine restarts; doubles per attempt
CONST_ENGINE_RESTART_MAX_PER_HOUR = 5  # listener restarts per listener control per rolling hour, then it stays stopped
CONST_TASK_CANCELLED_CODE = 'TASK_CANCELLED'  # DAP error code of a request the caller cancelled (pipe.cancel())
CONST_PIPE_RECLAIMED_CODE = 'PIPE_RECLAIMED'  # DAP error code of a frame for a pipe reclaimed while idle
CONST_ENGINE_CUT_CODE = 'ENGINE_CUT'  # a task's word for a request its own end cut: it may have run in part
CONST_CUT_PIPES_KEPT = 1000  # open pipes a withdrawal cut whose openers are still told why, the oldest going first
CONST_CUT_PIPE_SECONDS = 600.0  # how long each is kept
CONST_SUBMIT_INLINE_MAX = 1024 * 1024  # bytes: submit() data delivered inline in one request (plan 3.1)
CONST_WIRE_PROTOCOL = 2  # the wire protocol major this server speaks; the probe advertises it (plan 11.2)
# What the login answer names in `serverFeatures`. 'process': a whole small request runs in one rrext_process
# frame (cmd_data), and a request's SSE events reach the connection that opened it with no subscription,
# stamped with the request's own number. The SDKs share the name (FEATURE_ONE_FRAME)
CONST_SERVER_FEATURES = ('process', 'stream')  # 'stream': a pipe's data as rrext_write_stream frames (cmd_data)
CONST_ACCEPT_PROTOCOL_1 = (
    True  # a login with no `protocol` is protocol 1, translated at the connection (plan 11.3); False refuses it
)
CONST_TTL_CHECK = 60  # the longest the TTL monitor sleeps: it wakes at the earliest idle deadline, at most this late
CONST_TTL_MIN_SLEEP = 0.05  # the shortest the TTL monitor sleeps between passes, so a sub-second ttl cannot spin it

# =============================================================================
# Run Logging (per-task JSONL event continuum) Configuration
# =============================================================================
# Run-analytics slowest-completions list: the status body keeps this many
# of the run's slowest completions (insert-sorted, slowest first).
CONST_ANALYTICS_SLOWEST_DOCS = 10

# Sealed-segment size: the active spool segment seals at this many bytes
# (on a line boundary) and uploads as one immutable store object.
CONST_LOG_SEGMENT_BYTES = 16 * 1024 * 1024  # 16 MB

# Backstop seal: seal a non-empty active segment older than this many seconds
# even if under the size threshold (caps host-loss tail + store lag for
# low-volume long-lived streams at <= 1 object/day).
CONST_LOG_BACKSTOP_SEAL_SECONDS = 24 * 60 * 60  # 24 hours

# Retained bytes: the stored size a stream's sealed segments may add up to;
# past it the oldest segment is evicted (store + spool), and the newest sealed
# segment always stays. Every run end seals a segment whatever its size, so the
# budget is counted in bytes, never in segments.
CONST_LOG_RETAINED_BYTES = 1024 * 1024 * 1024  # 1 GB retained per stream

# Catalog length: the most segments a control file lists. It bounds the
# control file's own size (rewritten whole at every seal) for a stream of
# very many small runs, far above what the byte budget holds in full
# segments (64); the oldest segment is evicted past it.
CONST_LOG_SEGMENTS = 4096

# Chapters cap: newest-N run chapters kept in the control file (in addition
# to horizon trimming) so the control file stays small under rapid short runs.
CONST_LOG_CHAPTERS = 512

# Per-event payload cap: larger event payload fields are truncated with a
# marker before logging (metadata + timestamps always survive).
CONST_LOG_EVENT_PAYLOAD_BYTES = 64 * 1024  # 64 KB

# Stream history age (seconds), the same for every run: segments wholly older
# than this are evicted even when the stream is under its byte budget.
CONST_LOG_HISTORY_SECONDS = 30 * 24 * 60 * 60  # 30 days

# Status-event sampling: at most one apaevt_status_update is logged per this
# many seconds (coarse post-hoc metrics without bloating the log).
CONST_LOG_STATUS_SAMPLE_SECONDS = 5.0

# Graceful stop: the total time the server spends completing live runs'
# recordings (run-end, seal, upload) before it goes on stopping. A run not
# ended in the bound is closed as interrupted by its stream's next open.
CONST_LOG_STOP_SEAL_SECONDS = 10.0

# rrext_log read paging defaults (callers may lower, never raise).
CONST_LOG_READ_MAX_EVENTS = 2000
CONST_LOG_READ_MAX_BYTES = 4 * 1024 * 1024  # 4 MB

# rrext_log segment raw-fetch chunk ceiling: whole-line-aligned raw JSONL bytes
# per response. Sized well under the transport's 4 MB message budget because
# the chunk rides JSON-escaped inside the DAP envelope.
CONST_LOG_SEGMENT_FETCH_BYTES = 2 * 1024 * 1024  # 2 MB

# Segment keyframe bounds (DVR v2). The keyframe carries accumulated state so
# every segment folds standalone: recently-closed trace summaries, the console
# scrollback (terminal semantics — display truth at any position), and a
# sanity ceiling on open-frame entries (leak armor only; real concurrency is
# bounded by threadCount).
CONST_LOG_KF_CLOSED_TRACES = 50
CONST_LOG_KF_SCROLLBACK_LINES = 2000
CONST_LOG_KF_SCROLLBACK_LINE_CHARS = 400
CONST_LOG_KF_OPEN_CEILING = 4096

# =============================================================================
# Task Server Configuration
# =============================================================================
CONST_CLEANUP_DELAY_TIME = 5 * 60  # seconds grace period to keep completed tasks (5 minutes)
CONST_TEARDOWN_WAIT_TIMEOUT = 30.0  # seconds TaskServer.stop_task waits for a user stop's teardown; then cleanup has it
CONST_RELEASE_GLOBALS_TIMEOUT = 10.0  # seconds TaskEngine.release_globals waits for a child's release reply
CONST_CLEANUP_SLEEP_TIME = 1 * 60  # seconds between cleanup scans (1 minute)

# =============================================================================
# Web Server Configuration
# =============================================================================
CONST_AUTH_PENDING_TIMEOUT = 600  # seconds before an OAuth-pending connection is dropped (10 minutes)
CONST_MAX_PENDING_OAUTH_STATES = 500  # global cap on simultaneous OAuth state nonces
CONST_MAX_UNAUTHED_CONNS_PER_IP = 10  # max unauthenticated WebSocket connections per client IP
CONST_MAX_UNAUTHED_IPS = 10_000  # global cap on distinct IPs holding unauthenticated slots
CONST_AUTH_MAX_ATTEMPTS_PER_CONN = 5  # max rrext_account_authenticate calls per connection
CONST_DEFAULT_WEB_PORT = 5565  # default web server port
CONST_DEFAULT_WEB_HOST = 'localhost'  # default bind address (localhost only; use 0.0.0.0 in Docker/K8s)
CONST_WEB_WS_MAX_SIZE = 250 * 1024 * 1024  # maximum WebSocket message size in bytes (250MB)
# Seconds a stopping server waits for its open calls, then cancels them. With CONST_LOG_STOP_SEAL_SECONDS it stays
# under the 30 s Kubernetes gives a pod by default (terminationGracePeriodSeconds)
CONST_WEB_STOP_TIMEOUT_SECONDS = 15

# =============================================================================
# Data Connection Configuration
# =============================================================================
CONST_DATA_PIPE_TIMEOUT = 60.0  # seconds of inactivity before pipe is considered zombie
CONST_DATA_SHUTDOWN_TIMEOUT = 30.0  # seconds to wait for data connection shutdown
CONST_SPEND_CHECK_TIMEOUT = 10.0  # seconds a task waits for EaaS's answer, once connected
CONST_BILLING_UNAVAILABLE = 'Billing is unavailable right now; try again shortly'
# The server keeps one record of each paying org's credit (the credit watch) and reads the account again as
# the org comes due (AccountBase.spend_allow_seconds): soon while the org's credit is nearly gone, seldom while
# it has plenty. These two bound that wait. They also bound how long a task trusts an "allowed" answer before
# it asks again: the longest for an org the server watches (it tells the task when the org runs out), the
# shortest for a binding whose answer also carries a subscription.
CONST_SPEND_ALLOW_SECONDS = 5.0  # the shortest, and what an answer that names no time stands for
CONST_SPEND_ALLOW_MAX_SECONDS = 300.0  # the longest
# seconds between the server's passes over the orgs that pay for its open work; a pass reads only the orgs due
CONST_SPEND_SWEEP_SECONDS = 1.0
# The server's frame that tells a task its credit allows no longer stand (TaskEngine.forget_credit)
CONST_SPEND_STOP_COMMAND = 'rrext_spend_stop'
# seconds the server waits for a task to answer that frame before it gives the send up and sends it again
CONST_SPEND_STOP_TIMEOUT = 10.0
# seconds past an allow's window a task still opens pipes on it when EaaS's answer to the next question is late
CONST_SPEND_LATE_GRACE_SECONDS = 60.0
# seconds a closed binding's traceId still routes to its owner (a late event is
# stamped late; after the grace it goes to the ops stream, never to the next holder)
CONST_BINDING_GRACE_SECONDS = 5.0
# seconds a data operation waits for the source to bind `state.target`
CONST_DATA_OPEN_TARGET_WAIT = CONST_MAX_READY_TIME

# =============================================================================
# Task Channel (requests from a task to the engine over /task/data)
# =============================================================================
CONST_CHANNEL_CHUNK = 1024 * 1024  # bytes per frame; a larger reply is pulled in chunks
CONST_CHANNEL_MAX_INLINE = 64 * 1024 * 1024  # largest reply assembled in memory without a sink
# Seconds a task's request waits for the engine's connection: as long as the engine itself waits for a task to
# become ready. At 30 seconds a task gave up on an engine that was only busy (a test server whose log pipe
# was full answered 29 seconds late), and ended a start the engine was still waiting for
CONST_CHANNEL_CONNECT_TIMEOUT = float(CONST_MAX_READY_TIME)
CONST_CHANNEL_REQUEST_TIMEOUT = 30.0  # seconds for one exchange (a request, or one chunk read)
CONST_CHANNEL_HANDLER_TIMEOUT = 60.0  # seconds a command handler may run on the engine
CONST_CHANNEL_STREAM_IDLE = 60.0  # seconds an unread stream lives on the engine
CONST_CHANNEL_MAX_INFLIGHT = 8  # task requests in flight per connection
# Handlers of a task still finishing an operation past their answered deadline (a command registered with
# outlives_deadline): as many as may be in flight, so a task's store work stays within twice the in-flight cap
CONST_CHANNEL_MAX_OUTLIVING = 8
CONST_CHANNEL_DATA_WAIT = 5.0  # seconds _send_data waits for the signalled connection
CONST_CHANNEL_DIAL_LIMIT = 10  # dials per task per CONST_CHANNEL_DIAL_WINDOW
CONST_CHANNEL_DIAL_WINDOW = 60.0  # seconds
CONST_CHANNEL_REDIAL_DELAY = 5.0  # seconds before dialling again after a dial that failed

# =============================================================================
# Node state and files (self.state / self.files over the task channel, plan 5.7)
# =============================================================================
CONST_STATE_MAX_KEY_LENGTH = 512  # characters in a node's own state key
CONST_STATE_MAX_VALUE_BYTES = 512 * 1024  # bytes of one state value, as JSON
CONST_STATE_MAX_TTL_SECONDS = 7 * 24 * 3600  # the longest any state value lives without being written again
CONST_STATE_MAX_KEYS_PER_SCOPE = 64  # live state keys of one scope (a user, a team or an org), every node's together
CONST_STATE_FULL_PREFIXES_NAMED = 3  # key prefixes the refusal at the limit names, the largest first
CONST_STATE_MAX_LEASE_SECONDS = 300.0  # the longest a node may hold a state lock unreleased
CONST_STATE_MAX_ENTRIES = 100_000  # values the in-process (OSS) state store keeps

# =============================================================================
# The server bus: one server process's word to every other
# =============================================================================
CONST_SERVER_BUS_MAX_FIELD_LENGTH = 256  # characters of one payload field (a keyring row id) on the server bus
CONST_SERVER_BUS_MAX_SENDER_LENGTH = 64  # characters of the sending process's id in a server bus envelope
CONST_SERVER_BUS_MAX_MESSAGE_BYTES = 4096  # bytes of one received envelope a networked bus decodes

# =============================================================================
# Desktop (plan 9.1, Step 6b)
# =============================================================================
# The one app every agent (published pipe) tile opens, bound to its pipe with
# ?pipe=<address>: the Playground, which opens any pipe a caller can send to.
# Fixed here, never chosen per pipe and never checked (G2, 2026-11-21); a
# per-pipe host waits until a second host app exists.
CONST_PIPE_HOST_APP_ID = 'rocketride.playground'

# =============================================================================
# HTTP/Stream Configuration
# =============================================================================
CONST_HTTP_CHUNK_SIZE = 64 * 1024  # bytes per chunk for streaming data (64KB)
# A body sent with gzip is unpacked as it arrives and stopped once BOTH are
# passed: a small request that unpacks without end is an attack, while a large
# file that packs very well is still taken.
# A lane may hold the whole value in memory, so this floor is small
CONST_HTTP_UNPACK_MAX_BYTES = 1024 * 1024  # bytes a gzip body may always unpack to (1MB)
CONST_HTTP_UNPACK_MAX_RATIO = 100  # times the bytes received a gzip body may unpack to beyond that
# A form's fields are held in memory, so a gzip form may always unpack to this much only
CONST_HTTP_UNPACK_FORM_MAX_BYTES = 1024 * 1024  # bytes a gzip form may always unpack to (1MB)
# What a gzip form holds in memory at once (parts without a filename, and file parts up to 1MB, which
# Starlette keeps in memory) is bounded as well, whatever the ratio: data that packs 50 to 1 passes it
CONST_HTTP_UNPACK_FORM_HELD_MAX_BYTES = 16 * 1024 * 1024  # bytes a gzip form may hold in memory (16MB)
# Zero padding and empty members unpack to nothing, so no ratio stops them: a gzip body may carry this much
CONST_HTTP_UNPACK_EMPTY_MAX_BYTES = 64 * 1024  # bytes of padding and empty members in a gzip body (64KB)
# One write of unpacked data, the size an inline submit may have: the small pieces one
# chunk of a gzip body unpacks to are put together up to it, to save a round trip for each
CONST_HTTP_UNPACK_WRITE_BYTES = 1024 * 1024  # bytes of a gzip body put together into one write (1MB)
# A raw body without a usable length (gzip, chunks) is kept until it ends, so its object opens with its size:
# it may be as large as one message an SDK sends, and is refused (413) past that, its temporary file let go
CONST_HTTP_KEPT_MAX_BYTES = CONST_WEB_WS_MAX_SIZE  # bytes of a body without a length the server keeps (250MB)

# =============================================================================
# Chat/LLM Retry Configuration
# =============================================================================
CONST_CHAT_MAX_RETRIES = 5  # maximum network/API retry attempts
CONST_CHAT_BASE_DELAY = 1.0  # base delay in seconds for exponential backoff
CONST_CHAT_MAX_DELAY = 60.0  # maximum delay in seconds between retries

# =============================================================================
# Transport/DAP Configuration
# =============================================================================
CONST_TRANSPORT_PROCESS_WAIT_TIMEOUT = 5.0  # seconds to wait for process termination
# How long an >EXIT* line waits for the process to really exit. Node code runs
# inside the engine process and can print the line, so it proves nothing by
# itself. The engine writes a genuine one as its last line, then deinitializes
# (Python's finalization, every library its nodes loaded) and exits: about a
# second for an engine that loaded nothing, more for a real run, so the bound
# is the teardown's own wait for a process whose output closed. A process
# still running after it did not send the line, which is ignored. The wait
# runs on a task of its own, so the stream goes on being read meanwhile, and
# one exit line is judged at a time. A genuine line that loses the race is no
# loss: the exit closes the process's output, and the run ends on that, with
# its real exit code.
CONST_EXIT_FRAME_WAIT_SECONDS = 5.0

# How often an engine reports the lines it refused from its output, per kind
# of line. Node code can print refused lines as fast as it likes; each one
# reported would hand it the server log and the ops stream. The first is
# reported at once, then at most one summary per window carrying the count
# since the last report.
CONST_FRAME_REFUSAL_REPORT_SECONDS = 60.0

# =============================================================================
# Model Server Configuration
# =============================================================================
CONST_MODEL_SERVER_PORT = 5590  # default model server port
CONST_MODEL_SERVER_HOST = 'localhost'  # default bind address (localhost only; use 0.0.0.0 in Docker/K8s)
CONST_SCALE_UP_DRAIN_TIME_S = 30  # scale up if estimated drain time exceeds this (seconds)
CONST_SCALE_UP_DELAY_S = 15  # ...sustained for this long before acting (seconds)
CONST_SCALE_DOWN_DRAIN_TIME_S = 2  # scale down if drain time below this (seconds)
CONST_SCALE_DOWN_DELAY_S = 300  # ...sustained for this long (5 min)
CONST_REPLICA_MANAGER_INTERVAL_S = 10  # seconds between auto-scaling checks

# The format of an uploaded node package this server reads: the `contract` its .rrnode marker names
CONST_NODES_CONTRACT = 2
