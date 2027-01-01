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
One question's generation: its status events, its waits, its cancel, and the submit-then-poll helper.

The base makes a :class:`MediaJob` for each question and hands it to the node's ``generate``.
Everything that waits goes through it, so every wait sees the caller's cancel
(``self.instance.isRequestCancelled()``) and every wait tells the caller it is alive:

- ``with job.working('Generating the image'):`` around a blocking provider call. A worker sends a
  status event every interval and watches the cancel flag; the call itself stays on the call's thread.
- ``job.progress(step, total)``: real progress from a producer that reports it (pass it as ``on_step``).
- ``job.progress_bytes(done, total)``: real progress of a download, in bytes (a model's files on first use).
- ``job.is_cancelled``: the flag, for a producer that checks it (pass it as ``is_cancelled``).

Each event's ``message`` is the narrated sentence alone ("Generating the image: step 12 of 30."): the time
so far rides in its own field, ``elapsed``, so a sentence a caller shows never holds a number that stops
being true when the next event is not drawn.
- ``job.run_job(start, status, result)``: a provider job that is submitted, then polled.

The job also carries what the node reads and reports for its one call: ``job.settings``, the call's
settings, and ``job.book_tokens(...)``, the provider's usage booked on the LLM token counters.

On a cancel the job calls the node's cancel hook (``cancelGeneration``) and the abort callbacks of what
is open (an HTTP read), once, and the wait raises :class:`MediaCancelled`.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, List, Optional

from rocketlib import debug, warning
from rocketlib.config import ConfigView

from ai.common.egress_chat import sanitize_provider_message
from ai.common.llm_adapter import report_llm_tokens, turn_usage, usage_provider_name
from ai.common.util import ExplainedError

from .parts import JOB_STATES, JobState, MediaCancelled, MediaJobFailed, ProviderUnreachable

#: The SSE type every media node's status events carry.
STATUS_EVENT = 'media_status'

#: Seconds between two status events while a node waits (``MEDIA_STATUS_INTERVAL`` on the base).
STATUS_INTERVAL = 5.0

#: Seconds between two reads of the cancel flag inside a wait.
CANCEL_POLL = 0.25

#: Seconds between two status polls of a provider's job that is queued or working, by default.
JOB_POLL_INTERVAL = 5.0

#: Seconds between two tries of a provider that could not be reached.
UNREACHABLE_RETRY = 15.0

#: Seconds a provider may stay unreachable before the item fails: a job the provider reports as working
#: has no time limit, so this is what ends a wait on a provider that is gone.
UNREACHABLE_LIMIT = 180.0

#: The status words of the events, and the sentence each starts with; ``{kind}`` is the media kind.
#: ``loading`` is a model being made ready to run (read into memory here, or by a model server); a node
#: downloading its model's files says ``downloading`` with its own sentence and the bytes (``progress_bytes``).
_STATUS_WORDS = {
    'queued': "Waiting in the provider's queue for the {kind}",
    'loading': 'Loading the {kind} model',
    'generating': 'Generating the {kind}',
    'downloading': 'Downloading the {kind}',
    'storing': 'Storing the {kind}',
    'done': 'Done',
    'failed': 'Could not make the {kind}',
}

#: The units a byte count is said in, decimal as download sizes are given, the largest first.
_BYTE_UNITS = (('TB', 10**12), ('GB', 10**9), ('MB', 10**6), ('KB', 10**3))


def _bytes_words(done: Optional[int], total: int) -> str:
    """
    A download's progress in words, both counts in the total's unit: ``1.5 of 6.9 GB``; ``6.9 GB`` before any byte.

    Args:
        done: The bytes fetched so far; None or 0 before the first.
        total: The bytes in all (more than 0).

    Returns:
        The words.
    """
    unit, size = next(((name, size) for name, size in _BYTE_UNITS if total >= size), ('bytes', 1))
    if unit == 'bytes':
        return f'{done} of {total} bytes' if done else f'{total} bytes'
    return f'{done / size:.1f} of {total / size:.1f} {unit}' if done else f'{total / size:.1f} {unit}'


def _sentence(text: str) -> str:
    """The text ended as a sentence: a full stop unless it already ends with one, a question or an exclamation mark."""
    return text if text.endswith(('.', '?', '!')) else f'{text}.'


def _is_unreachable(error: BaseException) -> bool:
    """
    Whether a failed status or result call means the provider could not be asked, rather than an answer.

    A :class:`ProviderUnreachable`, a connection or timeout error, and a transport failure or a 429 / 5xx
    response from ``requests`` or ``httpx`` (the repo's retry rule, ``http_retry``) count. Anything else is
    the provider's answer, or the node's own bug, and fails the item at once.
    """
    if isinstance(error, (ProviderUnreachable, ConnectionError, TimeoutError)):
        return True
    from ai.common.utils.http_retry import is_transient_http_error

    return is_transient_http_error(error)


class MediaJob:
    """
    The generation of one question by one media node.

    Attributes:
        kind: The node's media kind (``'image'``, ``'audio'``, ``'video'``), named in every event.
        settings: The settings this call runs with: the node's settings view with the call's ``params`` over
            it. ``MediaBase.mediaAnswer`` sets it before ``generate`` is called; the node reads every setting
            from it. The job is one call's, so two calls on one instance never share it.
        model: The model this call uses, for the events; the node sets it (``job.model = call.model``).
        tokens: The usage the provider reported, for the answer's ``tokens``; the node sets it.
        stop_reason: The answer's stop reason when it is not ``end_turn`` (``'refusal'``); the node sets it.
    """

    def __init__(
        self,
        node: Any,
        kind: str,
        *,
        interval: float = STATUS_INTERVAL,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        """
        Start the job's clock and capture the binding its events go to.

        Args:
            node: The node instance (a ``MediaBase``): its ``instance``, ``logger()``, ``process`` and hooks.
            kind: The media kind.
            interval: Seconds between two status events while waiting.
            clock: The monotonic clock the waits read (a test passes a fake).
            sleep: The sleep the main-thread waits use (a test passes a fake that moves its clock).
        """
        self.kind = kind
        self.settings: Optional[ConfigView] = None
        self.model: Optional[str] = None
        self.tokens: Optional[Dict[str, Any]] = None
        self.stop_reason: Optional[str] = None
        self._node = node
        self._interval = max(float(interval), 0.01)
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.RLock()
        self._started = clock()
        self._last_event: Optional[float] = None
        self._status = 'generating'
        self._label: Optional[str] = None
        self._step: Optional[int] = None
        self._total: Optional[int] = None
        self._bytes_done: Optional[int] = None
        self._bytes_total: Optional[int] = None
        self._note: Optional[str] = None
        self._extra: Dict[str, Any] = {}
        self._aborts: List[Callable[[], None]] = []
        self._cancelled = False
        self._depth = 0
        self._stop: Optional[threading.Event] = None
        self._worker: Optional[threading.Thread] = None
        self._sender = node.logger()

    # ------------------------------------------------------------------
    # Cancel
    # ------------------------------------------------------------------

    def is_cancelled(self) -> bool:
        """
        Whether the caller cancelled this request: one read of the engine's flag, safe from any thread.

        Pass it to a producer that checks it (``is_cancelled=job.is_cancelled``). An engine without the
        flag answers False.
        """
        if self._cancelled:
            return True
        try:
            return bool(self._node.instance.isRequestCancelled())
        except AttributeError:
            return False

    def check_cancel(self) -> None:
        """
        Raise :class:`MediaCancelled` when the caller cancelled, after stopping what is open.

        Raises:
            MediaCancelled: The request was cancelled.
        """
        if self.is_cancelled():
            self.cancel()
            raise MediaCancelled('the request was cancelled')

    def cancel(self) -> None:
        """
        Stop everything this job has open, once: the abort callbacks (newest first), then the node's cancel hook.

        Called by the base when it sees the cancel flag; a node does not call it. Each callback and the hook
        runs at most once, possibly on the status worker's thread, and a failure in one is logged and does
        not stop the others.
        """
        with self._lock:
            if self._cancelled:
                return
            self._cancelled = True
            aborts, self._aborts = list(reversed(self._aborts)), []
        for abort in aborts:
            try:
                abort()
            except Exception as e:  # noqa: BLE001 - one abort failing must not keep the others from running
                debug(f'media: an abort on cancel failed: {type(e).__name__}')
        hook = getattr(self._node, 'cancelGeneration', None)
        if hook is not None:
            try:
                hook(self)
            except Exception as e:  # noqa: BLE001 - the provider's cancel is best effort; the request fails as cancelled anyway
                warning(f'media: the node cancel hook failed: {type(e).__name__}: {sanitize_provider_message(str(e))}')

    def on_cancel(self, abort: Callable[[], None]) -> Callable[[], None]:
        """
        Register a callback that stops something open (closes a stream) when the caller cancels.

        Args:
            abort: Called once, from any thread, if a cancel comes while it is registered; called at once
                when the job is already cancelled (a worker cancelled it while the thing was being opened).

        Returns:
            A function that unregisters it, for when the thing it stops is done.
        """
        with self._lock:
            cancelled = self._cancelled
            if not cancelled:
                self._aborts.append(abort)
        if cancelled:
            abort()

        def _remove() -> None:
            with self._lock:
                if abort in self._aborts:
                    self._aborts.remove(abort)

        return _remove

    # ------------------------------------------------------------------
    # Status events
    # ------------------------------------------------------------------

    def elapsed(self) -> float:
        """Seconds since the job began."""
        return max(0.0, self._clock() - self._started)

    def progress(self, step: int, total: Optional[int] = None) -> None:
        """
        Record real progress from the producer; it shows in the next status event.

        Pass it as a producer's step callback (``on_step=job.progress``). Cheap and non-blocking: it sends
        an event only when the interval has passed since the last one.

        Args:
            step: The step reached.
            total: The steps in all, when known.
        """
        with self._lock:
            self._step = int(step)
            if total is not None:
                self._total = int(total)
        self.tick()

    def progress_bytes(self, done: int, total: Optional[int] = None) -> None:
        """
        Record a download's real progress, in bytes; it shows in the next status event.

        Cheap and non-blocking, as :meth:`progress` is: a producer may report after every file or chunk, and an
        event goes out only when the interval has passed since the last one. The events carry the counts as
        ``bytesDone`` and ``bytesTotal``, and the sentence says them (``1.5 of 6.9 GB``).

        Args:
            done: The bytes fetched so far.
            total: The bytes in all, when known.
        """
        with self._lock:
            self._bytes_done = int(done)
            if total is not None:
                self._bytes_total = int(total)
        self.tick()

    def status(self, status: str, message: Optional[str] = None, *, note: Optional[str] = None, **extra: Any) -> None:
        """
        Change what the job is doing and say so at once.

        A new status starts with no progress: the steps and bytes of the last one are cleared, so the first
        event of a status says what is being done and no count yet.

        Args:
            status: ``'queued'``, ``'loading'``, ``'generating'``, ``'downloading'``, ``'storing'``, ``'done'`` or
                ``'failed'``.
            message: The sentence to show; None says the status's own words for this kind.
            note: A sentence the events add after the progress ("Later images start right away."); None adds none.
            **extra: More fields for this and the following events (``queuePosition``), replacing the last ones.
        """
        with self._lock:
            if status != self._status:
                self._step = self._total = None
                self._bytes_done = self._bytes_total = None
            self._status = status
            self._label = message
            self._note = note
            self._extra = dict(extra)
        self.emit()

    def tick(self) -> None:
        """Send a status event when the interval has passed since the last one."""
        with self._lock:
            due = self._last_event is None or self._clock() - self._last_event >= self._interval
        if due:
            self.emit()

    def message(self) -> str:
        """
        The sentence the next event carries: what the job does, then its progress, then the status's note.

        No time is in it: the time so far is the event's ``elapsed`` field, so the sentence stays true for as
        long as a caller shows it. ``Generating the image: step 12 of 30.``, ``Downloading the image model for
        its first use: 1.5 of 6.9 GB. Later images start right away.``
        """
        with self._lock:
            label = self._label or _STATUS_WORDS.get(self._status, self._status).format(kind=self.kind)
            step, total = self._step, self._total
            done, size, note = self._bytes_done, self._bytes_total, self._note
        if size and done:
            label = f'{label}: {_bytes_words(done, size)}'
        elif size:
            label = f'{label} ({_bytes_words(None, size)})'
        elif step is not None and total:
            label = f'{label}: step {step} of {total}'
        elif step is not None:
            label = f'{label}: step {step}'
        text = _sentence(label)
        return f'{text} {_sentence(note)}' if note else text

    def emit(self) -> None:
        """Send one status event now: kind, model, status, seconds elapsed, the sentence, progress and extras."""
        with self._lock:
            self._last_event = self._clock()
            data: Dict[str, Any] = dict(self._extra)
            data.update(
                kind=self.kind,
                model=self.model,
                status=self._status,
                elapsed=round(self.elapsed(), 1),
                message=self.message(),
                step=self._step,
                total=self._total,
                bytesDone=self._bytes_done,
                bytesTotal=self._bytes_total,
            )
        try:
            self._sender.sendSSE(STATUS_EVENT, **{k: v for k, v in data.items() if v is not None})
        except Exception as e:  # noqa: BLE001 - a lost status event must never fail the generation
            debug(f'media: status event not sent: {type(e).__name__}')

    # ------------------------------------------------------------------
    # Usage
    # ------------------------------------------------------------------

    def book_tokens(self, *, input_tokens: int, output_tokens: int, cache_read_tokens: int = 0) -> None:
        """
        Book the provider's reported usage on the LLM token counters, and hand it to the answer (``tokens``).

        The counters name this job's ``model`` and the node's provider as the LLM nodes name theirs
        (``usage_provider_name`` of the node's own name, ``settings.node.provider``): every Gemini media
        service books under ``gemini``, OpenAI Images under ``openai``.

        Args:
            input_tokens: The fresh input tokens (the cached ones apart).
            output_tokens: The output tokens, thinking included.
            cache_read_tokens: The input tokens read from the provider's cache.
        """
        with turn_usage() as read_usage:
            report_llm_tokens(
                input_tokens,
                output_tokens,
                model=self.model or '',
                provider=usage_provider_name(self.settings.node.provider),
                cache_read_tokens=cache_read_tokens,
            )
            self.tokens = read_usage()

    # ------------------------------------------------------------------
    # Waiting
    # ------------------------------------------------------------------

    @contextmanager
    def working(self, message: Optional[str] = None, status: str = 'generating') -> Iterator['MediaJob']:
        """
        Run a blocking wait inside: status events at the interval and a watch on the cancel flag, from a worker.

        The provider call stays on the caller's thread. When the flag turns True the worker calls the node's
        cancel hook and the abort callbacks at once, so a call that can be stopped stops; when the block ends
        after a cancel (normally or by the call's own exception) it raises :class:`MediaCancelled`. Blocks may
        nest: an inner one changes the status and puts the outer one's back as it ends.

        Args:
            message: The sentence the events say; None says the status's own words.
            status: The status the events carry (``'loading'`` around a local model's load).

        Raises:
            MediaCancelled: The caller cancelled during the block.
        """
        self.check_cancel()
        with self._lock:
            saved = (
                self._status,
                self._label,
                self._step,
                self._total,
                self._bytes_done,
                self._bytes_total,
                self._note,
                self._extra,
            )
            outer = self._depth == 0
            self._depth += 1
        try:
            self.status(status, message)
            if outer:
                self._stop = threading.Event()
                self._worker = self._node.process.thread(self._watch, self._stop, name='media-status')
            yield self
        except MediaCancelled:
            raise
        except BaseException as e:
            if self.is_cancelled():
                self.cancel()
                raise MediaCancelled('the request was cancelled') from e
            raise
        finally:
            with self._lock:
                self._depth -= 1
                if not outer:
                    (
                        self._status,
                        self._label,
                        self._step,
                        self._total,
                        self._bytes_done,
                        self._bytes_total,
                        self._note,
                        self._extra,
                    ) = saved
            if outer:
                stop, worker = self._stop, self._worker
                self._stop = self._worker = None
                if stop is not None:
                    stop.set()
                if worker is not None and worker is not threading.current_thread():
                    worker.join(timeout=5.0)
        self.check_cancel()

    def _watch(self, stop: threading.Event) -> None:
        """The worker of :meth:`working`: send events at the interval and cancel on the flag, until told to stop."""
        try:
            while not stop.wait(min(CANCEL_POLL, self._interval)):
                if self.is_cancelled():
                    self.cancel()
                    return
                self.tick()
        except Exception as e:  # noqa: BLE001 - the worker must end quietly; the call's own thread still sees the flag
            debug(f'media: the status worker stopped: {type(e).__name__}')

    def wait(self, seconds: float) -> None:
        """
        Wait on the call's own thread, reading the cancel flag between short sleeps and sending events at the interval.

        Args:
            seconds: How long to wait.

        Raises:
            MediaCancelled: The caller cancelled during the wait.
        """
        remaining = float(seconds)
        while True:
            self.check_cancel()
            if remaining <= 0:
                return
            piece = min(CANCEL_POLL, remaining)
            self._sleep(piece)
            remaining -= piece
            self.tick()

    # ------------------------------------------------------------------
    # Submit, then poll
    # ------------------------------------------------------------------

    def run_job(
        self,
        start: Callable[[], Any],
        status: Callable[[Any], Any],
        result: Callable[[Any], Any],
        *,
        cancel: Optional[Callable[[Any], None]] = None,
        message: Optional[str] = None,
        poll_interval: float = JOB_POLL_INTERVAL,
    ) -> Any:
        """
        Submit a provider job, wait for it with no time limit while the provider says it is working, and fetch its result.

        - ``start()`` submits once (never retried: a retry could submit twice) and returns the job's handle.
        - ``status(handle)`` returns a :class:`JobState` (or its state word). ``queued`` and ``working`` keep the
          wait going, however long; ``done`` ends it; ``failed`` and ``cancelled`` fail the item with a
          :class:`MediaJobFailed` carrying the provider's message, sanitized: the run log shows that
          message, the answer names only the type.
        - ``result(handle)`` returns what the node then hands on (bytes, a :class:`MediaUrl`, the reply).
        - A ``status`` or ``result`` call that cannot reach the provider is tried again every 15 seconds and
          said in the events; after 3 minutes without reaching it the item fails with our own sentence (an
          ``ExplainedError``), which the answer carries as written. Reaching it once starts the count again.
        - A cancel during the submission or the wait calls ``cancel(handle)`` (when given), the node's cancel
          hook, and raises :class:`MediaCancelled`. The whole call is one :meth:`working` block, so the status
          worker sees the cancel while ``start``, ``status`` or ``result`` blocks.

        Args:
            start: Submits the job; returns its handle.
            status: Reads the job's state.
            result: Fetches the finished job's output.
            cancel: Cancels the job at the provider, best effort.
            message: The sentence the events say while it works; None says the status's own words.
            poll_interval: Seconds between two status reads while the job is queued or working.

        Returns:
            What ``result`` returned.

        Raises:
            MediaJobFailed: The provider failed or cancelled the job; its message is the provider's, sanitized.
            ExplainedError: The provider could not be reached for 3 minutes (a ``provider_error``, in our own words).
            MediaCancelled: The caller cancelled.
        """
        # One working block from the submission to the result, so the status worker watches the cancel flag
        # (and calls the node's hook) while start, status or result blocks, with no outer block from the node
        with self.working(status='queued'):
            handle = start()
            # Registered before the block ends: a cancel the worker saw during start() cancels this job at once
            remove = self.on_cancel(lambda: cancel(handle)) if cancel is not None else (lambda: None)
            try:
                while True:
                    state = self._reach(lambda: status(handle), message)
                    if isinstance(state, str):
                        state = JobState(state)
                    if state.state not in JOB_STATES:
                        raise ValueError(f'a job state is one of {", ".join(JOB_STATES)}, got {state.state!r}')
                    if state.state == 'done':
                        break
                    if state.state == 'failed':
                        raise MediaJobFailed(sanitize_provider_message(state.message) or 'the provider failed the job')
                    if state.state == 'cancelled':
                        said = sanitize_provider_message(state.message)
                        raise MediaJobFailed(
                            f'the provider cancelled the job: {said}' if said else 'the provider cancelled the job'
                        )
                    self._show_state(state, message)
                    self.wait(poll_interval)
                return self._reach(lambda: result(handle), message)
            finally:
                remove()

    def _show_state(self, state: JobState, message: Optional[str]) -> None:
        """Carry a queued or working job's state into the events, saying a change of status at once."""
        word = 'queued' if state.state == 'queued' else 'generating'
        label = message if word == 'generating' else None
        if word != self._status or self._label != label or state.extra != self._extra:
            self.status(word, label, **state.extra)
        if state.step is not None:
            self.progress(state.step, state.total)

    def _reach(self, call: Callable[[], Any], message: Optional[str]) -> Any:
        """
        Call the provider, retrying every 15 seconds while it cannot be reached, for up to 3 minutes.

        Args:
            call: The status or result call.
            message: The working sentence to put back once the provider answers again.

        Returns:
            What the call returned.

        Raises:
            ExplainedError: The provider was not reached for 3 minutes: our own sentence, naming only the type of
                the last error, which stays its cause for the run log.
        """
        since: Optional[float] = None
        while True:
            self.check_cancel()
            try:
                answer = call()
            except Exception as e:
                if not _is_unreachable(e):
                    raise
                now = self._clock()
                since = now if since is None else since
                down = now - since
                if down >= UNREACHABLE_LIMIT:
                    raise ExplainedError(
                        f'the provider could not be reached for {int(UNREACHABLE_LIMIT // 60)} minutes ({type(e).__name__})'
                    ) from e
                self.status(
                    self._status,
                    f'Cannot reach the provider; trying again in {int(UNREACHABLE_RETRY)} s',
                    unreachableFor=int(down),
                )
                self.wait(UNREACHABLE_RETRY)
                continue
            if since is not None:
                self.status(self._status, message if self._status == 'generating' else None)
            return answer
