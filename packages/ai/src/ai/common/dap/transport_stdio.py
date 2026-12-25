"""
Stdio Transport Implementation for DAP Protocol.

This module provides a concrete stdio transport implementation for Debug Adapter Protocol
(DAP) communication. It extends the abstract TransportBase class with stdio-specific
functionality for communicating with subprocesses using a custom protocol.

The stdio transport handles subprocess communication patterns including:
- Custom protocol message parsing from stdout/stderr streams
- JSON command sending via stdin
- Automatic background stream monitoring
- Protocol message translation to DAP events
- Error handling and recovery
- Process lifecycle management
- Connection lifecycle event callbacks

Key Features:
- Production-ready subprocess stdio communication
- Custom protocol parsing ('>TYPE*field1*field2*...' format)
- JSON command interface via stdin
- Comprehensive error handling with customizable callbacks
- Protocol debugging support for development and troubleshooting
- Connection lifecycle callbacks (on_connected, on_disconnected)
- Background stream monitoring with asyncio
- Graceful process termination handling

Custom Protocol Support:
The transport recognizes and parses various message types:
- OBJ: Object processing status ('>OBJ*size_hex*object_name')
- CNT: Statistical counters ('>CNT*total*completed*failed*...')
- ERR: Error messages ('>ERR*error_text')
- WRN: Warning messages ('>WRN*warning_text')
- MET: Metrics data in JSON ('>MET*json_data')
- SVC: Service status ('>SVC*1_or_0')
- JOB: Job status ('>JOB*status_message')
- DBG: Pipeline trace ('>DBG*operation*pipeId*componentId*traceId*trace')
- DUMP: Crash dump written ('>DUMP*file_name')
- EXIT: Process exit ('>EXIT*exit_code_hex*exit_message'), believed only when the
  process really exits; the exit code is the operating system's
- CUT: A piece of one node line the engine's output sink cut ('>CUT*1*text' for a
  piece the sink ended, the line going on in the next piece of the stream;
  '>CUT*0*text' for the last piece), output as a line with a ``cut`` member

Usage Patterns:
    For background subprocess monitoring:
    ```python
    # Create subprocess
    process = await asyncio.create_subprocess_exec(
        'python',
        'task_engine.py',
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )

    # Setup transport
    transport = TransportStdio(process)
    transport.bind(
        on_debug_message=logger.debug,
        on_debug_protocol=protocol_logger.debug,
        on_receive=handle_protocol_message,
        on_connected=handle_process_connected,
        on_disconnected=handle_process_disconnected,
    )

    # Start monitoring (returns immediately, runs in background)
    await transport.connect()

    # Send commands
    await transport.send({'command': 'pause'})

    # Cleanup when done
    await transport.disconnect()
    ```

    For blocking subprocess monitoring:
    ```python
    # Create subprocess
    process = await asyncio.create_subprocess_exec(...)

    # Setup transport
    transport = TransportStdio()
    transport.bind(...)

    # Start monitoring (blocks until process exits)
    await transport.accept(process)
    ```

    For sending commands to subprocess:
    ```python
    await transport.send({'command': 'pause'})
    await transport.send({'command': 'resume', 'args': {'mode': 'fast'}})
    ```
"""

import codecs
import json
import asyncio
from typing import Callable, Dict, Any, Optional
from rocketride._json_numbers import dumps_json
from rocketride.core.redaction import traced
from ai.constants import CONST_EXIT_FRAME_WAIT_SECONDS, CONST_TRANSPORT_PROCESS_WAIT_TIMEOUT
from . import TransportBase

#: The frame the engine's output sink writes each piece of a node line it cut in: the sink ended the line itself, at
#: its longest line or after its partial wait (engLib/monitor/OutputSink.hpp). A '>' that starts a node line is
#: escaped by the sink, so no node text can write it
CUT_TAG = '>CUT*'
_CUT_PIECE_PREFIX = b'>CUT*1*'
_CUT_LAST_PREFIX = b'>CUT*0*'


class TransportStdio(TransportBase):
    """
    Stdio transport implementation for DAP protocol communication with subprocesses.

    This class provides a concrete stdio transport that extends TransportBase
    with subprocess-specific functionality. It handles the custom protocol used
    by task engines, automatic stream monitoring, JSON command sending, and
    connection lifecycle event callbacks.

    Features:
    - Custom protocol message parsing from subprocess streams
    - JSON command interface via subprocess stdin
    - Background stream monitoring with asyncio tasks
    - Connection lifecycle callbacks (on_connected, on_disconnected)
    - Protocol-level debugging and message tracing
    - Graceful process termination handling
    - Safe callback handling through base class wrapper methods

    The class handles subprocess communication:
    - connect(): Starts background monitoring and returns immediately
    - accept(): Monitors subprocess streams until process exits (blocking)
    - send(): Sends JSON commands to subprocess via stdin
    - Automatic protocol message parsing and DAP event generation

    Connection Lifecycle Events:
    - Successful process attachment triggers on_connected with process info
    - Process termination triggers on_disconnected with exit status
    - Stream errors trigger on_disconnected with error details
    - Enables higher-level code to respond to process state changes

    Custom Protocol Processing:
    The transport automatically parses the custom protocol messages and converts
    them to structured DAP events through the on_receive callback. This provides
    a standardized interface for handling subprocess communication.

    Example Usage:
        ```python
        # Background monitoring (non-blocking)
        process = await asyncio.create_subprocess_exec(...)
        transport = TransportStdio(process)
        transport.bind(...)
        await transport.connect()  # Returns immediately
        # Process monitored in background

        # Blocking monitoring
        transport = TransportStdio()
        transport.bind(...)
        await transport.accept(process)  # Blocks until process exits
        ```
    """

    # Where an exit line's code is read, when not from the process (set_exit_source); set on the
    # class, so a transport built without __init__ reads the process
    _exit_source: Optional[Any] = None
    # An exit line whose code the exit source did not have in time, kept for settle_exit(); set on
    # the class, so a transport built without __init__ keeps none
    _held_exit: Optional[str] = None

    #: The teardown this transport is running, or None between closes. Declared on the class as
    #: well as set in ``__init__`` so a subclass that skips the parent init -- the doubles for the
    #: message parser do -- reads None rather than raising when ``disconnect()`` is called on it.
    _drain_task: Optional[asyncio.Task] = None

    #: The task that ASKED for the teardown in flight, or None between closes. The teardown may not
    #: wait for it: a stream task whose stream closed reports that through ``_transport_disconnected``,
    #: the owner's own teardown runs on that call and reaches ``disconnect()``, so that task is parked
    #: on the teardown it asked for. Declared on the class as well, like ``_drain_task``, so a double
    #: that skips this init reads None instead of raising.
    _drain_asked_by: Optional[asyncio.Task] = None

    #: Whether THIS close has already reported itself (the state reset and ``on_disconnected``).
    #: The tail can be reached twice -- once by the body, once by the ``finally`` that covers a
    #: cancellation -- and the owner's run-end chain must not be run twice. Declared on the class
    #: as well, like the fields above, so a double that skips ``__init__`` reads False.
    _close_reported: bool = False

    def __init__(self, subprocess: Optional[asyncio.subprocess.Process] = None) -> None:
        """
        Initialize the stdio transport.

        The transport must be bound with callback functions using bind()
        before it can be used for communication.

        Args:
            subprocess (Optional[asyncio.subprocess.Process]): Optional subprocess
                for use with connect(). If provided, connect() will monitor this
                process. If not provided, use accept() with a subprocess instance.
        """
        super().__init__()
        self._process = subprocess
        self._drain_task: Optional[asyncio.Task] = None
        self._drain_asked_by: Optional[asyncio.Task] = None
        self._stdout_task: Optional[asyncio.Task] = None
        self._stderr_task: Optional[asyncio.Task] = None
        # The exit line being judged, while it waits for the process's real exit (_exit_frame)
        self._exit_judging: Optional[asyncio.Task] = None
        # What masks every line this transport logs (set_scrub); None logs lines as they are
        self._scrub: Optional[Callable[[str], str]] = None

    def set_scrub(self, scrub: Optional[Callable[[str], str]]) -> None:
        """
        Mask every line this transport logs (its debug and protocol lines, the disconnect reason) with ``scrub``.

        The engine's lines are logged here before the server reads them as events: a malformed line, an
        unknown control line, a received event at the protocol level and the exit message all quote what the
        engine printed, which may be a credential a fetch handed out.

        Args:
            scrub: Text in, masked text out; None logs lines as they are.
        """
        self._scrub = scrub

    def _scrubbed(self, text: Any) -> Any:
        """``text`` through the scrub; a scrub that fails withholds the line rather than logging it unmasked."""
        scrub = getattr(self, '_scrub', None)
        if scrub is None or not isinstance(text, str):
            return text
        try:
            return scrub(text)
        except Exception:
            return '<withheld: the text could not be masked>'

    def _debug_message(self, message: str) -> None:
        """A debug line, masked (:meth:`set_scrub`)."""
        if self._on_caller_debug_message:
            super()._debug_message(self._scrubbed(message))

    def _debug_protocol(self, message: str) -> None:
        """A protocol line, masked (:meth:`set_scrub`)."""
        if self._on_caller_debug_protocol:
            super()._debug_protocol(self._scrubbed(message))

    async def _transport_disconnected(self, reason: Optional[str] = None, has_error: bool = False) -> None:
        """The disconnect, its reason masked (:meth:`set_scrub`): it quotes the exit message."""
        await super()._transport_disconnected(self._scrubbed(reason), has_error)

    async def connect(self, timeout: Optional[float] = None) -> None:
        """
        Start monitoring the subprocess and return immediately.

        This method starts background monitoring of the subprocess streams
        and returns immediately, following the same pattern as other transports.
        The subprocess monitoring runs in background tasks until the process
        terminates or disconnect() is called.

        Args:
            timeout: Optional timeout in ms (ignored; for API compatibility with DAPClient.connect).

        Raises:
            ValueError: If subprocess is not a valid process instance
            ConnectionError: If subprocess monitoring setup fails

        Example:
            ```python
            transport = TransportStdio(subprocess)
            transport.bind(...)
            await transport.connect()  # Returns immediately
            # Subprocess is now being monitored in background
            ```
        """
        if not isinstance(self._process, asyncio.subprocess.Process):
            raise ValueError('Stdio transport requires asyncio.subprocess.Process instance')

        try:
            self._debug_message('Starting subprocess stdio monitoring')
            self._connected = True

            # Get process info for connection callback
            process_info = f'subprocess_pid_{self._process.pid}' if self._process.pid else 'subprocess_unknown'

            # Start stream monitoring tasks in background
            if self._process.stdout:
                self._stdout_task = asyncio.create_task(self._read_stream(self._process.stdout, 'stdout'))
                self._debug_message('Started stdout monitoring task')

            if self._process.stderr:
                self._stderr_task = asyncio.create_task(self._read_stream(self._process.stderr, 'stderr'))
                self._debug_message('Started stderr monitoring task')

            if not self._stdout_task and not self._stderr_task:
                raise ConnectionError('No stdout or stderr streams available for monitoring')

            # Trigger on_connected callback
            await self._transport_connected(process_info)

        except Exception as e:
            self._debug_message(f'Failed to start subprocess monitoring: {e}')

            # Trigger disconnected callback with error
            await self._transport_disconnected(f'Connect failed: {e}', has_error=True)
            raise ConnectionError(f'Stdio connect failed: {e}')

    async def accept(self, process: asyncio.subprocess.Process) -> None:
        """
        Accept a subprocess instance and start monitoring until process exits.

        This method accepts the subprocess, starts monitoring its streams,
        and blocks until the subprocess terminates. This is designed for
        server-style usage where the transport manages the subprocess lifecycle
        by blocking until completion.

        Connection lifecycle callbacks will be triggered:
        - on_connected: When subprocess monitoring begins successfully
        - on_disconnected: When subprocess terminates or monitoring fails

        Args:
            process (asyncio.subprocess.Process): The subprocess to monitor.
                                                 Must have stdin, stdout, and stderr available.

        Raises:
            ValueError: If process is not a valid subprocess instance
            ConnectionError: If subprocess monitoring setup fails

        Example:
            ```python
            # Create subprocess
            process = await asyncio.create_subprocess_exec(...)

            transport = TransportStdio()
            transport.bind(...)

            # Start monitoring (blocks until process exits)
            await transport.accept(process)
            print('Process has terminated')
            ```

        Note:
            This method blocks until the subprocess terminates.
            It handles all stream monitoring during the process lifetime.
            Use connect() if you want non-blocking background monitoring.
        """
        # Store the process for this accept session
        self._process = process

        if not isinstance(self._process, asyncio.subprocess.Process):
            raise ValueError('Stdio transport requires asyncio.subprocess.Process instance')

        try:
            self._debug_message('Accepting subprocess for stdio monitoring')
            self._connected = True

            # Get process info for connection callback
            process_info = f'subprocess_pid_{self._process.pid}' if self._process.pid else 'subprocess_unknown'

            # TRIGGER ON_CONNECTED CALLBACK
            await self._transport_connected(process_info)

            # Start stream monitoring tasks
            tasks = []

            if self._process.stdout:
                self._stdout_task = asyncio.create_task(self._read_stream(self._process.stdout, 'stdout'))
                tasks.append(self._stdout_task)
                self._debug_message('Started stdout monitoring task')

            if self._process.stderr:
                self._stderr_task = asyncio.create_task(self._read_stream(self._process.stderr, 'stderr'))
                tasks.append(self._stderr_task)
                self._debug_message('Started stderr monitoring task')

            if not tasks:
                raise ConnectionError('No stdout or stderr streams available for monitoring')

            # Wait for subprocess to complete and all monitoring tasks to finish
            await self._process.wait()
            self._debug_message(f'Subprocess terminated with exit code: {self._process.returncode}')

            # Wait for monitoring tasks to complete
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
                self._debug_message('All stream monitoring tasks completed')

        except Exception as e:
            self._debug_message(f'Failed to accept subprocess: {e}')
            # Trigger disconnected callback with error
            await self._transport_disconnected(f'Accept failed: {e}', has_error=True)
            raise ConnectionError(f'Stdio accept failed: {e}')

        finally:
            # Mark as disconnected and cleanup
            self._connected = False
            self._process = None
            self._stdout_task = None
            self._stderr_task = None

    def disconnect(self) -> asyncio.Task:
        """
        Initiate a graceful disconnect and return the Task.

        The base declares this return, and documents the two shapes callers use:

            transport.disconnect()          # fire-and-forget
            await transport.disconnect()    # wait for the whole teardown

        This transport was an ``async def`` returning None, which made the first shape a
        coroutine nobody awaited: the subprocess was never terminated, the stream tasks were
        never cancelled, and the only sign was an un-awaited-coroutine warning. A client that
        holds this transport through the base reaches it by that declaration
        (``ConnectionMixin._internal_disconnect``), so the declaration is what has to be true.

        ``_draining`` is set synchronously, before any suspension, so it reads True from the moment
        the close begins rather than once the task happens to be scheduled. It is the flag and not
        an accessor because this base has none: the reader of that flag is the client package's own
        drain logic, which is where an accessor for it belongs.

        Safe to call more than once, which the base also asks for, and this is what makes that
        true: a second call while the first teardown is still running returns THAT task rather
        than starting another, so two callers cannot terminate the same subprocess twice and
        either of them can await the one teardown that is happening.

        Connection lifecycle callbacks will be triggered:
        - on_disconnected: Called with graceful disconnection reason

        Example:
            ```python
            # Graceful shutdown
            try:
                await transport.disconnect()
            except Exception as e:
                logger.error(f'Error during disconnect: {e}')
            ```

        Note:
            After disconnection, the transport cannot be used for communication
            until a new subprocess is accepted via accept() or connect().
            The on_disconnected callback will be triggered.

        Returns:
            asyncio.Task: the teardown, already running.
        """
        self._draining = True
        if self._drain_task is None or self._drain_task.done():
            # Who asked, read here because this half runs in the CALLER's task: the teardown below
            # must neither wait for that task nor cancel it (see ``_do_disconnect``). Recorded only
            # when a teardown is started, so a second caller joining the one in flight is not
            # mistaken for the one it is waiting on.
            self._drain_asked_by = asyncio.current_task()
            self._drain_task = asyncio.create_task(self._do_disconnect())
        return self._drain_task

    async def _report_close(self, reason: str, has_error: bool) -> None:
        """
        Reset the transport's state and report the close, once per close.

        This is the part a cancellation must never skip: until ``_transport_disconnected`` runs,
        the owner has not been told the run ended -- no ``on_disconnected``, so no terminal state,
        no final status and no run-log close -- and the transport still claims to be connected.

        Args:
            reason: What to tell the owner the close was.
            has_error: Whether the close is being reported as a failure.
        """
        if self._close_reported:
            return
        # Set BEFORE the await, so a second caller arriving while the report is in flight does not
        # start a second one
        self._close_reported = True
        self._connected = False
        self._process = None
        self._stdout_task = None
        self._stderr_task = None
        self._debug_message(
            f'Disconnected stdio transport: {reason}' if has_error else 'Successfully disconnected stdio transport'
        )
        await self._transport_disconnected(reason, has_error=has_error)

    def _close_report_read(self, finish: Any) -> None:
        """Read the shielded report's outcome, so a failure is logged rather than left unretrieved."""
        if finish.cancelled():
            return
        error = finish.exception()
        if error is not None:
            self._debug_message(f'The close report failed after a cancellation: {error}')

    async def _do_disconnect(self) -> None:
        """
        Stop monitoring, cancel the stream tasks, terminate the subprocess, and report it.

        The body ``disconnect()`` runs as a task. A transport that is already disconnected has
        nothing to do here, so a close that arrives twice is not an error.

        The task that asked for the close is left strictly alone, which is what keeps this from
        deadlocking; ``_drain_asked_by`` says why.
        """
        try:
            if not self._connected:
                return

            # This close has not reported itself yet; the previous one's flag says nothing about it
            self._close_reported = False
            self._debug_message('Disconnecting stdio transport')

            # Cancel monitoring tasks -- except the one that asked for this close, which is
            # neither cancelled nor waited for. Waiting for it is a two-way wait: it is parked on
            # this task, and awaiting a task makes the waiter its canceller, so the cancel below
            # travels back into THIS task (it shows as state 'cancelling') and the pair never
            # moves. Cancelling it is worse than the wait: the owner's teardown is running on that
            # task -- the stream closed, it called ``_transport_disconnected``, and the chain from
            # there writes the run's terminal state, sends the final status and closes the run log
            # -- so a cancel would trade a stuck close for a run that never properly ends. It needs
            # neither: it has already left its read loop, and this teardown is what it waits for.
            for label, stream_task in (('stderr', self._stderr_task), ('stdout', self._stdout_task)):
                if stream_task is None or stream_task.done():
                    continue
                if stream_task is self._drain_asked_by:
                    self._debug_message(f'Left the {label} monitoring task alone: it asked for this close')
                    continue
                stream_task.cancel()
                try:
                    await stream_task
                except asyncio.CancelledError:
                    pass
                self._debug_message(f'Cancelled {label} monitoring task')

            # Terminate subprocess if still running
            if self._process and self._process.returncode is None:
                self._debug_message('Terminating subprocess')
                self._process.terminate()
                try:
                    await asyncio.wait_for(self._process.wait(), timeout=CONST_TRANSPORT_PROCESS_WAIT_TIMEOUT)
                except asyncio.TimeoutError:
                    self._debug_message('Subprocess termination timeout, killing')
                    self._process.kill()
                    await self._process.wait()

            await self._report_close('Disconnected by request', has_error=False)

        except Exception as e:
            # Log error but don't re-raise to ensure cleanup completes
            self._debug_message(f'Error during stdio disconnect: {e}')
            await self._report_close(f'Disconnect error: {e}', has_error=True)

        finally:
            # Whatever happened, including the early return above, the identity goes: a stale one
            # would have the NEXT close skip a task that is not waiting for it at all.
            self._drain_asked_by = None

            # A cancellation reaches this task through its own callers: `disconnect()` hands back
            # THIS task and a caller awaits it bare, so cancelling that caller cancels the future
            # it is parked on, which is this task. `CancelledError` is a BaseException, so neither
            # branch above catches it and the tail would be skipped -- leaving the transport
            # claiming to be connected and the owner never told the run ended. So the tail runs
            # here instead, in a task of its own behind `shield`, which the cancellation cannot
            # reach; the cancellation is NOT swallowed and goes on to the caller, whose own
            # semantics are unchanged. `_connected` still True with nothing reported is precisely
            # the state of a body that began and did not finish.
            if self._connected and not self._close_reported:
                finish = asyncio.ensure_future(self._report_close('Disconnected while closing', has_error=True))
                finish.add_done_callback(self._close_report_read)
                await asyncio.shield(finish)

    async def send(self, message: Dict[str, Any]) -> None:
        """
        Send a JSON command to the subprocess via stdin.

        This method sends JSON-serialized commands to the subprocess through
        its stdin stream. The subprocess must be designed to read and parse
        JSON commands from stdin for this communication to work.

        Args:
            message (Dict[str, Any]): The command to send. Must be JSON-serializable.
                                     Will be sent as JSON followed by newline.

        Raises:
            ConnectionError: If not connected or stdin not available
            Exception: If sending fails due to broken pipe or other errors

        JSON Command Format:
        Commands are sent as JSON objects followed by a newline delimiter:
        ```
        {'command': 'pause'}
        {'command': 'resume', 'args': {'mode': 'fast'}}
        ```

        Example Usage:
            ```python
            # Send simple command
            await transport.send({'command': 'pause'})

            # Send command with arguments
            await transport.send({'command': 'resume', 'args': {'mode': 'fast'}})

            # Send shutdown command
            await transport.send({'command': 'shutdown', 'graceful': True})
            ```

        Error Handling:
        All sending errors are logged via the debug message callback with detailed error
        information before being re-raised to the caller.
        """
        # Check if we're connected before sending
        if not self.is_connected():
            raise ConnectionError('Stdio transport is not connected. Call connect() or accept() first.')

        if not self._process or not self._process.stdin:
            raise ConnectionError('Subprocess stdin not available for sending commands')

        try:
            # Log outgoing message for protocol debugging (a credential.get reply's body withheld, then masked):
            # built only while the protocol level is on (_debug_protocol_on)
            if self._debug_protocol_on():
                self._debug_protocol(traced('SEND', message))

            # Serialize message to JSON with newline delimiter
            json_content = dumps_json(message, separators=(',', ':'))
            message_bytes = (json_content + '\n').encode('utf-8')

            # Send to subprocess stdin
            self._process.stdin.write(message_bytes)
            await self._process.stdin.drain()

        except Exception as e:
            # Log send failures with detailed error information for debugging
            self._debug_message(f'Failed to send message to subprocess: {e}')
            raise

    async def _read_stream(self, stream: asyncio.StreamReader, stream_name: str) -> None:
        """
        Asynchronously read and process lines from a subprocess stream.

        This method runs as a background task, continuously reading from the
        specified stream until EOF. Each line is processed through the message
        handler to convert custom protocol messages into structured events.

        Args:
            stream (asyncio.StreamReader): The stream to read from (stdout or stderr)
            stream_name (str): Human-readable name for logging ("stdout" or "stderr")

        Error Handling:
            - Individual decode errors are logged and skipped
            - Stream reading continues even if message processing fails
            - EOF conditions trigger appropriate shutdown sequences
            - Connection lifecycle callbacks are triggered for disconnection
        """
        # Setup for termination handling
        exc = None
        cancelled = False

        try:
            self._debug_message(f'Starting to read {stream_name} stream')
            # Incremental UTF-8 decoder across >CUT*1* .. >CUT*0* pieces so a
            # multi-byte character split by the sink's 64 KiB cap or 200 ms
            # flush reassembles intact instead of failing UTF-8 decode.
            cut_decoder = codecs.getincrementaldecoder('utf-8')(errors='replace')

            while not stream.at_eof():
                try:
                    line = await stream.readline()
                except (ValueError, asyncio.LimitOverrunError) as line_exc:
                    # Line over the reader limit (readline already dropped it) —
                    # skip rather than let it kill the whole task.
                    self._debug_message(f'Skipping oversized line on {stream_name} (exceeds reader limit): {line_exc}')
                    continue

                if not line:
                    self._debug_message(f'EOF reached on {stream_name} stream')
                    break

                try:
                    # Decode and process the message. Only the line end is
                    # stripped: a frame starts in column 0, as the engine's
                    # monitor writes every one. An indented '>' line (the
                    # log's continuation of a multi-line message) is output.
                    # A piece of a node line the sink cut loses only the
                    # newline the sink ended it with: the node's line goes on
                    # in the next piece, and a value the cut split is read
                    # across the two, its blanks included
                    if line.startswith(_CUT_PIECE_PREFIX):
                        payload = line[len(_CUT_PIECE_PREFIX) :].removesuffix(b'\n')
                        data_str = f'>CUT*1*{cut_decoder.decode(payload, final=False)}'
                    elif line.startswith(_CUT_LAST_PREFIX):
                        payload = line[len(_CUT_LAST_PREFIX) :].removesuffix(b'\n')
                        data_str = f'>CUT*0*{cut_decoder.decode(payload, final=True)}'
                    else:
                        data_str = line.decode('utf-8', errors='replace').rstrip()
                    await self._process_message(stream_name, data_str)

                except Exception as e:
                    self._debug_message(f'Error processing {stream_name} message: {e}')
                    continue

            trailing = cut_decoder.decode(b'', final=True)
            if trailing:
                try:
                    await self._process_message(stream_name, f'>CUT*0*{trailing}')
                except Exception as e:
                    self._debug_message(f'Error processing trailing {stream_name} message: {e}')

            # Output a trace message
            self._debug_message(f'{stream_name} reading completed')

        except asyncio.CancelledError:
            # Output a trace message
            cancelled = True
            self._debug_message(f'{stream_name} reading cancelled')

        except Exception as e:
            # Save the exception for later handling
            exc = e

            # Output a trace message
            self._debug_message(f'Unexpected error reading {stream_name}: {e}')

        finally:
            # Only stdout generates shutdown sequence to avoid duplicates
            if stream_name == 'stdout':
                # An exit line read on the way is judged before the end of the
                # stream ends the run: an engine can exit right behind
                # its exit line (on Linux a crash's abort() follows its crash
                # frame at once), and ending the run first would drop the
                # exit the line reported, leaving only the operating system's
                # signal. The judge is bounded by CONST_EXIT_FRAME_WAIT_SECONDS.
                # Not when the reader was cancelled: that is disconnect(),
                # which terminates the process only once this reader is done,
                # so the judge would wait out its bound on a process nobody
                # has stopped yet
                judging = self._exit_judging
                if not cancelled and judging is not None and not judging.done():
                    try:
                        await asyncio.wait_for(asyncio.shield(judging), CONST_EXIT_FRAME_WAIT_SECONDS + 1)
                    except (asyncio.TimeoutError, asyncio.CancelledError):
                        self._debug_message('The end of stdout did not wait longer for its exit line to be judged')
                    except Exception as e:
                        self._debug_message(f'Judging the exit line failed: {e}')

                self._debug_message('Generating shutdown sequence for stdout')

                try:
                    # Send synthetic shutdown messages
                    await self._process_message(stream_name, '>SVC*0')

                except Exception as e:
                    self._debug_message(f'Error during shutdown sequence: {e}')

                # Signal disconnection
                if exc is not None:
                    await self._transport_disconnected(f'{stream_name} read error: {exc}', has_error=True)
                else:
                    await self._transport_disconnected(f'{stream_name} terminated', has_error=False)
            else:
                # Output a trace message
                self._debug_message(f'Finished reading {stream_name} stream')

    def set_exit_source(self, source: Any) -> None:
        """
        Read an exit line's code from ``source`` (its ``wait()`` and ``returncode``), not from the process.

        For a process that carries another's stdio: ``kubectl attach`` carries
        a pod's and returns 0 whatever the pod did, so the pod's own code is
        the one its exit line is judged by.

        Args:
            source: What ends with the task and knows its code, such as its launch.
        """
        self._exit_source = source

    async def _real_exit_code(self) -> Optional[int]:
        """
        The process's return code, once it exits within CONST_EXIT_FRAME_WAIT_SECONDS.

        The return code is read rather than the wait's result: asyncio's wait
        also waits for the process's pipes to close, which a child process
        that inherited them can hold open after the process itself exited.
        An exit source (set_exit_source) is read in place of the process.

        Returns:
            Optional[int]: The return code from the operating system, or None
            while the process is still running (or no process is known).
        """
        process = self._exit_source or self._process
        if process is None:
            return None
        if process.returncode is None:
            try:
                await asyncio.wait_for(process.wait(), timeout=CONST_EXIT_FRAME_WAIT_SECONDS)
            except asyncio.TimeoutError:
                pass
        return process.returncode

    async def _exit_frame(self, channel: str, message: str) -> None:
        """
        Handle an exit line: '>EXIT*exit_code_hex*exit_message[*place]'.

        Code running inside the process (a node) can print any line, so the
        line claims the process is ending and proves nothing. A genuine one
        is the engine's last line before it exits, so the process is given
        CONST_EXIT_FRAME_WAIT_SECONDS to do so. When it exits, the outcome is
        the operating system's return code: the exit code and whether the
        exit is an error come from it, never from the text. The text gives
        the exit message, and its Crash code marks a crash only when the
        return code is a failure. A process still running after the bound
        did not send the line: it is reported (``apaevt_exit_ignored``) and
        changes nothing. With an exit source whose code comes late (a pod's
        comes with the cluster's watch), a line whose process has ended was
        that process's last one: it is kept, and settle_exit() reports it
        with the code.

        Args:
            channel: The stream that carried the line ('stdout' or 'stderr').
            message: The line.
        """
        # Step 1: whether the process really ended, and how, from the operating system
        exit_code = await self._real_exit_code()
        if exit_code is None:
            if self._exit_source is not None and self._process is not None and self._process.returncode is not None:
                self._debug_message(f'Kept an exit line on {channel}: its code is not known yet')
                self._held_exit = message
                return
            self._debug_message(f'Ignored an exit line on {channel}: the process is still running')
            await self._transport_receive(
                {'type': 'event', 'event': 'apaevt_exit_ignored', 'body': {'channel': channel}}
            )
            return

        # Steps 2 and 3: the exit, with the operating system's code
        exit_message = await self._report_exit(message, exit_code)

        # Step 4: the process is gone; on_disconnected ends the run
        await self._transport_disconnected(
            f'Process exited: {exit_message} (code: {exit_code})', has_error=(exit_code != 0)
        )

    async def settle_exit(self) -> None:
        """
        Report the exit line _exit_frame kept for its code, once the run has ended.

        The line's process had ended when it was judged, so the line was its
        last one; only the exit source's code was late. The code is read once,
        without waiting: the caller has waited for the task's end. A code still
        unknown reports nothing, and the run ends as one without an exit line.
        """
        message, self._held_exit = self._held_exit, None
        if message is None or self._exit_source is None or self._exit_source.returncode is None:
            return
        await self._report_exit(message, self._exit_source.returncode)

    async def _report_exit(self, message: str, exit_code: int) -> str:
        """
        Report an exit line as the exit, with the operating system's ``exit_code``.

        Args:
            message: The line.
            exit_code: The return code of the process, or of its exit source.

        Returns:
            str: The exit message the line gave.
        """
        # Step 2: the text names the exit, and a crash the engine's handlers caught
        parts = message.split('*', 3)
        exit_message = parts[2] if len(parts) >= 3 else 'Incomplete exit message'
        crash = len(parts) == 4 and parts[1] == 'Crash' and exit_code != 0

        # Step 3: the exit, with the operating system's code
        await self._transport_receive(
            {
                'type': 'event',
                'event': 'apaevt_exit',
                'body': {'exitCode': exit_code, 'message': exit_message, 'crash': crash},
            }
        )
        if crash:
            await self._transport_receive(
                {
                    'type': 'event',
                    'event': 'output',
                    'body': {'category': 'console', 'output': f'Unexpected termination: {exit_message}\n'},
                }
            )
        return exit_message

    async def _process_message(self, channel: str, message: Optional[str]) -> None:
        """
        Process and translate a single message from the subprocess custom protocol.

        This method implements the core protocol translation that converts the
        subprocess's custom stdio protocol into structured DAP-compatible events.
        It handles various message types with robust error handling.

        Args:
            channel (str): Source stream identifier ("stdout" or "stderr")
            message (Optional[str]): The raw message content, or None for end-of-stream

        Protocol Message Types:
        - '>OBJ*size_hex*object_name' - Object processing status
        - '>CNT*total*completed*failed*...' - Statistical counters
        - '>ERR*error_text' - Error messages
        - '>WRN*warning_text' - Warning messages
        - '>MET*json_data' - Metrics data in JSON
        - '>SVC*1_or_0' - Service status
        - '>JOB*status_message' - Job status
        - '>DBG*operation*pipeId*componentId*traceId*trace' - Pipeline trace
        - '>DL*json_data' - pip install info
        - '>USR**json' - User data for prompting
        - '>SSE*json' - Real-time node-to-UI message (pipe_id + traceId + type + optional data)
        - '>GLB*json' - An IGlobal slot was built, marked for release or ended (for the engine's registry only)
        - '>DUMP*file_name' - Crash dump written
        - '>EXIT*exit_code_hex*exit_message' - Process exit (code Crash: the engine caught a crash), see _exit_frame
        - '>CUT*1*text' / '>CUT*0*text' - A piece of a node line the engine's output sink cut, and its last piece
        """
        if message is None:
            return

        # Parse object status messages: '>OBJ*size_hex*object_name'
        if message.startswith('>OBJ*'):
            try:
                parts = message.split('*', 2)
                if len(parts) >= 3:
                    _, s_size, name = parts
                    size = int(s_size, 16)
                    await self._transport_receive(
                        {'type': 'event', 'event': 'apaevt_status_object', 'body': {'object': name, 'size': size}}
                    )
                else:
                    await self._transport_receive(
                        {
                            'type': 'event',
                            'event': 'output',
                            'body': {'category': 'console', 'output': f'Incomplete OBJ message: {message}\n'},
                        }
                    )
            except (ValueError, IndexError) as e:
                self._debug_message(f'Malformed OBJ message: {message}, error: {e}')
                await self._transport_receive(
                    {
                        'type': 'event',
                        'event': 'output',
                        'body': {'category': 'console', 'output': f'Malformed OBJ message: {message}\n'},
                    }
                )

        # Parse comprehensive statistics: '>CNT*total_size*total_count*completed_size*...'
        elif message.startswith('>CNT*'):
            try:
                parts = message.split('*')
                if len(parts) >= 11:
                    (
                        _,
                        s_totalSize,
                        s_totalCount,
                        s_completedSize,
                        s_completedCount,
                        s_failedSize,
                        s_failedCount,
                        s_wordsSize,
                        s_wordsCount,
                        s_rateSize,
                        s_rateCount,
                    ) = parts[:11]

                    await self._transport_receive(
                        {
                            'type': 'event',
                            'event': 'apaevt_status_counts',
                            'body': {
                                'totalSize': int(s_totalSize, 16),
                                'totalCount': int(s_totalCount, 16),
                                'completedSize': int(s_completedSize, 16),
                                'completedCount': int(s_completedCount, 16),
                                'failedSize': int(s_failedSize, 16),
                                'failedCount': int(s_failedCount, 16),
                                'wordsSize': int(s_wordsSize, 16),
                                'wordsCount': int(s_wordsCount, 16),
                                'rateSize': int(s_rateSize, 16),
                                'rateCount': int(s_rateCount, 16),
                            },
                        }
                    )
                else:
                    await self._transport_receive(
                        {
                            'type': 'event',
                            'event': 'output',
                            'body': {'category': 'console', 'output': f'Incomplete CNT message: {message}\n'},
                        }
                    )
            except (ValueError, IndexError) as e:
                self._debug_message(f'Malformed CNT message: {message}, error: {e}')
                await self._transport_receive(
                    {
                        'type': 'event',
                        'event': 'output',
                        'body': {'category': 'console', 'output': f'Malformed CNT message: {message}\n'},
                    }
                )

        # Parse error messages: '>ERR*error_message'
        elif message.startswith('>ERR*'):
            try:
                parts = message.split('*', 1)
                msg = parts[1] if len(parts) >= 2 else 'Empty error message'
                await self._transport_receive(
                    {'type': 'event', 'event': 'apaevt_status_error', 'body': {'message': msg}}
                )
            except IndexError:
                await self._transport_receive(
                    {'type': 'event', 'event': 'apaevt_status_error', 'body': {'message': 'Malformed error message'}}
                )

        # Parse warning messages: '>WRN*warning_message'
        elif message.startswith('>WRN*'):
            try:
                parts = message.split('*', 1)
                msg = parts[1] if len(parts) >= 2 else 'Empty warning message'
                await self._transport_receive(
                    {'type': 'event', 'event': 'apaevt_status_warning', 'body': {'message': msg}}
                )
            except IndexError:
                await self._transport_receive(
                    {
                        'type': 'event',
                        'event': 'apaevt_status_warning',
                        'body': {'message': 'Malformed warning message'},
                    }
                )

        # Parse metrics messages: '>MET*json_data'
        elif message.startswith('>DL*'):
            try:
                parts = message.split('*', 1)
                if len(parts) >= 2:
                    _, json_str = parts

                    download_info = json.loads(json_str)
                    message_info = {
                        'name': download_info.get('name', ''),
                        'status': download_info.get('status', ''),
                        'error': download_info.get('error', []),
                    }
                    await self._transport_receive(
                        {'type': 'event', 'event': 'apaevt_status_download', 'body': {'info': message_info}}
                    )
                else:
                    await self._transport_receive(
                        {
                            'type': 'event',
                            'event': 'output',
                            'body': {'category': 'console', 'output': f'Incomplete DL message: {message}\n'},
                        }
                    )
            # RecursionError, not a ValueError, is what json.loads raises for JSON nested past its depth limit
            except (json.JSONDecodeError, RecursionError, IndexError) as e:
                self._debug_message(f'Malformed DL message: {message}, error: {e}')
                await self._transport_receive(
                    {
                        'type': 'event',
                        'event': 'output',
                        'body': {'category': 'console', 'output': f'Malformed DL message: {message}\n'},
                    }
                )

        # Parse user messages: '>USR*json' (bare list, or {'traceId': int, 'notes': [...]})
        elif message.startswith('>USR*'):
            try:
                parts = message.split('*', 1)
                if len(parts) > 1:
                    jsonmessage = parts[1]
                    value = json.loads(jsonmessage)
                else:
                    value = []
                if isinstance(value, dict):
                    if 'notes' not in value or not isinstance(value['notes'], list):
                        raise ValueError('USR object must contain a list in "notes"')
                    body: Dict[str, Any] = {'notes': value['notes']}
                    if 'traceId' in value:
                        body['traceId'] = value['traceId']
                else:
                    body = {'notes': value}
                await self._transport_receive({'type': 'event', 'event': 'apaevt_status_user', 'body': body})
            # RecursionError, not a ValueError, is what json.loads raises for JSON nested past its depth limit
            except (ValueError, RecursionError, IndexError) as e:
                self._debug_message(f'Malformed USR message: {message}, error: {e}')
                await self._transport_receive(
                    {
                        'type': 'event',
                        'event': 'output',
                        'body': {'category': 'console', 'output': f'Malformed USR message: {message}\n'},
                    }
                )

        # Parse metrics messages: '>MET*json_data'
        elif message.startswith('>MET*'):
            try:
                parts = message.split('*', 1)
                if len(parts) >= 2:
                    _, json_str = parts
                    metrics = json.loads(json_str)
                    await self._transport_receive(
                        {'type': 'event', 'event': 'apaevt_status_metrics', 'body': {'metrics': metrics}}
                    )
                else:
                    await self._transport_receive(
                        {
                            'type': 'event',
                            'event': 'output',
                            'body': {'category': 'console', 'output': f'Incomplete MET message: {message}\n'},
                        }
                    )
            # RecursionError, not a ValueError, is what json.loads raises for JSON nested past its depth limit
            except (json.JSONDecodeError, RecursionError, IndexError) as e:
                self._debug_message(f'Malformed MET message: {message}, error: {e}')
                await self._transport_receive(
                    {
                        'type': 'event',
                        'event': 'output',
                        'body': {'category': 'console', 'output': f'Malformed MET message: {message}\n'},
                    }
                )

        # Parse info messages: '>INF*json_data'
        elif message.startswith('>INF*'):
            try:
                parts = message.split('*', 1)
                if len(parts) >= 2:
                    _, json_str = parts
                    info = json.loads(json_str)
                    await self._transport_receive(
                        {'type': 'event', 'event': 'apaevt_status_info', 'body': {'info': info}}
                    )
                else:
                    await self._transport_receive(
                        {
                            'type': 'event',
                            'event': 'output',
                            'body': {'category': 'console', 'output': f'Incomplete INF message: {message}\n'},
                        }
                    )
            # RecursionError, not a ValueError, is what json.loads raises for JSON nested past its depth limit
            except (json.JSONDecodeError, RecursionError, IndexError) as e:
                self._debug_message(f'Malformed INF message: {message}, error: {e}')
                await self._transport_receive(
                    {
                        'type': 'event',
                        'event': 'output',
                        'body': {'category': 'console', 'output': f'Malformed INF message: {message}\n'},
                    }
                )

        # Parse service status messages: '>SVC*status_flag'
        elif message.startswith('>SVC*'):
            try:
                parts = message.split('*', 1)
                if len(parts) >= 2:
                    _, s_status = parts
                    status = bool(int(s_status))
                    await self._transport_receive(
                        {'type': 'event', 'event': 'apaevt_status_state', 'body': {'service': status}}
                    )
                else:
                    await self._transport_receive(
                        {
                            'type': 'event',
                            'event': 'output',
                            'body': {'category': 'console', 'output': f'Incomplete SVC message: {message}\n'},
                        }
                    )
            except (ValueError, IndexError) as e:
                self._debug_message(f'Malformed SVC message: {message}, error: {e}')
                await self._transport_receive(
                    {
                        'type': 'event',
                        'event': 'output',
                        'body': {'category': 'console', 'output': f'Malformed SVC message: {message}\n'},
                    }
                )

        # Parse channel signals: '>CHN*state' or '>CHN*state*connection_id'
        elif message.startswith('>CHN*'):
            parts = message.split('*')
            await self._transport_receive(
                {
                    'type': 'event',
                    'event': 'apaevt_channel',
                    'body': {'state': parts[1], 'id': parts[2] if len(parts) > 2 else None},
                }
            )

        # Parse job status messages: '>JOB*status_message'. A BARE '>JOB'
        # (no delimiter) is the empty status — the engine's monitorStatus('')
        # only appends '*text' when there is text, and nodes use the empty
        # form to CLEAR the status line, so it forwards as an empty message
        # rather than falling through to the unknown-control branch.
        elif message.startswith('>JOB*') or message == '>JOB':
            try:
                parts = message.split('*', 1)
                status = parts[1] if len(parts) >= 2 else ''
                await self._transport_receive(
                    {'type': 'event', 'event': 'apaevt_status_message', 'body': {'message': status}}
                )
            except IndexError:
                await self._transport_receive(
                    {'type': 'event', 'event': 'apaevt_status_message', 'body': {'message': 'Malformed job message'}}
                )

        # Parse pipeline trace messages:
        # '>DBG*operation*pipeId*componentId*traceId*trace'
        # (ints hex). pipeId is the reusable pipe SLOT; traceId identifies the
        # request tree that produced the line (every pipe of one tree shares it).
        # No engine-wide pipe count rides the line: a holder of a shared engine
        # must not learn it.
        elif message.startswith('>DBG*'):
            try:
                _, op, pipe_id, component_id, trace_id, trace_str = message.split('*', 5)

                # Attempt to get the data trace
                trace = {}
                try:
                    trace = json.loads(trace_str)
                except Exception:
                    pass

                # Output it
                await self._transport_receive(
                    {
                        'type': 'event',
                        'event': 'apaevt_trace',
                        'body': {
                            'op': op.lower(),
                            'pipeId': int(pipe_id, 16),
                            'componentId': component_id,
                            'traceId': int(trace_id, 16),
                            'trace': trace,
                        },
                    }
                )
            except (ValueError, IndexError) as e:
                self._debug_message(f'Malformed DBG message: {message}, error: {e}')
                await self._transport_receive(
                    {
                        'type': 'event',
                        'event': 'output',
                        'body': {'category': 'console', 'output': f'Malformed DBG message: {message}\n'},
                    }
                )

        # Parse exit status messages: '>EXIT*exit_code_hex*exit_message'.
        # The line is a claim, not the exit: _exit_frame believes it only
        # when the process really exits. It waits for that on a task of its
        # own, so the stream goes on being read: a forged line repeated every
        # few seconds would otherwise stall the reader until the engine's
        # output pipe filled and every holder's work blocked. One exit line is
        # judged at a time; another arriving meanwhile is a repeat or a
        # forgery, and the one in flight already settles the exit
        elif message.startswith('>EXIT*'):
            if self._exit_judging is None or self._exit_judging.done():
                self._exit_judging = asyncio.create_task(self._exit_frame(channel, message))
            else:
                self._debug_message(f'Ignored an exit line on {channel}: one is already being judged')

        # Parse crash dump notices: '>DUMP*file_name' (the name may hold '*')
        elif message.startswith('>DUMP*'):
            await self._transport_receive(
                {
                    'type': 'event',
                    'event': 'output',
                    'body': {'category': 'console', 'output': f'Crash dump: {message.split("*", 1)[1]}\n'},
                }
            )

        # Parse SSE messages: '>SSE*{"pipeId": N, "traceId": N, "type": "...", "data": {...}}'
        elif message.startswith('>SSE*'):
            try:
                parts = message.split('*', 1)
                payload = json.loads(parts[1]) if len(parts) > 1 else {}
                await self._transport_receive(
                    {
                        'type': 'event',
                        'event': 'apaevt_sse',
                        'body': payload,
                    }
                )
            except Exception as e:
                self._debug_message(f'Malformed SSE message: {message}, error: {e}')

        # Parse IGlobal slot announcements: '>GLB*{"action": "built" | "releasing" | "ended", "controlId": ...,
        # "incarnation": 7, ...}' (IPythonGlobalBase::announceSlot; the registry reads and checks the fields). The
        # line names controls, so it is for the engine's own registry
        # (TaskEngine, global_slots) and a malformed one is dropped, never echoed as output: on a shared engine
        # an output line reaches other holders
        elif message.startswith('>GLB*'):
            try:
                payload = json.loads(message.split('*', 1)[1])
                if not isinstance(payload, dict):
                    raise ValueError('not an object')
                await self._transport_receive({'type': 'event', 'event': 'apaevt_global_slot', 'body': payload})
            # RecursionError, not a ValueError, is what json.loads raises for JSON nested past its depth limit
            except (ValueError, RecursionError, IndexError) as e:
                self._debug_message(f'Malformed GLB message dropped: {e}')

        # Parse the pieces of a node line the engine's output sink cut:
        # '>CUT*1*text' is a piece the sink ended itself (at its longest line,
        # or after its partial wait), the node's line going on in the next
        # piece of this stream; '>CUT*0*text' is the last piece, which the
        # node's own newline ended. Each is output as a line of its own, as the
        # engine cut it; the 'cut' member tells the server's masking which
        # pieces belong together (credential_scrub.mask_event takes it off
        # before anything keeps or sends the event). A form of the frame this
        # reader does not know is output as a plain line
        elif message.startswith(CUT_TAG):
            category = 'stderr' if channel == 'stderr' else 'console'
            parts = message.split('*', 2)
            if len(parts) == 3 and parts[1] in ('0', '1'):
                # The last piece ends where the node ended its line, so it is
                # stripped as a plain line is; a piece that goes on keeps its blanks
                goes_on = parts[1] == '1'
                text = parts[2] if goes_on else parts[2].rstrip()
                body = {'category': category, 'output': f'{text}\n', 'cut': goes_on}
            else:
                body = {'category': category, 'output': f'{message.rstrip()}\n'}
            await self._transport_receive({'type': 'event', 'event': 'output', 'body': body})

        # Handle unknown control messages starting with '>'
        elif message.startswith('>'):
            self._debug_message(f'Unknown control message: {message}')
            await self._transport_receive(
                {
                    'type': 'event',
                    'event': 'output',
                    'body': {'category': 'console', 'output': f'Unknown control: {message}\n'},
                }
            )

        # Handle regular console output (non-control messages). The originating
        # channel is preserved as the output category so downstream consumers
        # (e.g. the run-log Log page) can distinguish engine diagnostics on
        # stderr from ordinary console prints on stdout.
        else:
            category = 'stderr' if channel == 'stderr' else 'console'
            await self._transport_receive(
                {'type': 'event', 'event': 'output', 'body': {'category': category, 'output': f'{message}\n'}}
            )
